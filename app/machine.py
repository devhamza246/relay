"""The support conversation as an explicit state machine (plain code, no graph framework).

    message -> redact -> [already escalated?] -> triage -> ESCALATION CHECK -> route
    route: negative feedback | order tool | ticket tool | small talk | retrieve -> gated cited answer -> low confidence

Conversation states: open, awaiting_order_id, offered_human, escalated (terminal for the bot).
``handle`` is a generator of events: {"type": "status"|"token"|"done", ...}.
"""
from __future__ import annotations

import copy
import logging
import queue
import re
import threading
import time
import uuid
from typing import Iterator

from . import prompts, rules
from .citations import SentenceSplitter, check_sentence
from .config import Settings
from .helpdesk import DemoHelpdesk, HelpdeskTicket, display_name, priority_for
from .llm import (AllowanceExhausted, LiveGate, LLMError, OwnKeyError, ReplayMiss, RuleEngine, Usage, format_transcript,
                  template_summary, utc_day)
from .redact import redact
from .retrieval import Retriever
from .sessions import new_state
from .slack import SlackClient, build_payload
from .store import Store, ticket_code

OFFER = "Would you like me to pass this to a human support agent?"
UNKNOWN = "I don't know the answer to that from our help center, so I won't guess. " + OFFER
FEEDBACK = "Sorry that didn't help. You can rephrase the question, or I can pass this to a human support agent. Which would you like?"
NOT_RECORDED = ("This public demo replays recorded model answers and never calls the paid API, and that question was not recorded. "
                "Try one of the suggested questions, or switch the engine to \"Rule-based\" to type anything.")
ALLOWANCE_USED = {
    "global": ("Today's live allowance for this demo is used up, so I can't answer new questions until tomorrow (UTC). "
               "The recorded examples still work: try one of the suggested buttons, or add your own Anthropic key on the demo page."),
    "visitor": ("You've used today's live allowance for this demo, so I can't answer new questions for you until tomorrow (UTC). "
                "The recorded examples still work: try one of the suggested buttons, or add your own Anthropic key on the demo page."),
}
KEY_FAILED = ("I couldn't get an answer using your Anthropic key. Check that it is valid and has credit, or remove it to use "
              "the demo's own allowance.")
SMALLTALK_REPLY = "Hi, I'm Relay, the Fernwick Goods support assistant. Ask me about orders, returns, billing, your account or our products."
THANKS_REPLY = "You're welcome. Is there anything else I can help with?"
ASK_ORDER = "I can check that. What is the order number? It looks like FW-12345."
TICKET_LIMIT = "I can't open more tickets for you right now. The ones I already opened still stand. " + OFFER
DECLINED = "No problem. Ask me anything else whenever you're ready."
SAFETY_FIRST = "Your safety comes first: if anyone is in danger, contact your local emergency services. "
HANDOFF_LEAD = {
    "billing_dispute": "A billing problem needs a person, so I'm handing this over.",
    "legal": "This needs a person on our team, so I'm handing it over.",
    "angry": "I'm sorry about this experience. I'm handing you to a person.",
    "human_request": "Sure, I'm handing you to a person.",
    "repeat_failure": "I haven't managed to answer this, so I'm handing you to a person.",
    "security": "Account security needs a person, so I'm handing this over.",
    "safety": SAFETY_FIRST + "I'm handing this to a person.",
}


log = logging.getLogger("relay")


class Machine:
    def __init__(self, settings: Settings, store: Store, sessions, retriever: Retriever, engines: dict, slack: SlackClient,
                 helpdesk=None):
        self.helpdesk = helpdesk or DemoHelpdesk()
        self.s, self.store, self.sessions, self.retriever = settings, store, sessions, retriever
        self.engines, self.slack = engines, slack
        self.rules_engine = engines.get("rules") or RuleEngine()

    def start(self, customer: str, engine: str) -> str:
        sid = str(uuid.uuid4())
        self.store.create_conversation(sid, customer, engine)
        self.sessions.save(sid, new_state(customer, engine))
        return sid

    def handle(self, sid: str, text: str, visitor: str = "", own_key: str = "", message_id: str = "") -> Iterator[dict]:
        with self.sessions.lock(sid):
            state = self.sessions.load(sid)
            if state is None:
                raise KeyError(sid)
            last = state.get("last")
            if message_id and last and last["message_id"] == message_id:  # a retry of a message that did go through
                yield {"type": "token", "text": last["done"]["text"]}
                yield last["done"]
                return
            turn = _Turn(self, sid, state, redact(text.strip()), visitor, own_key, message_id)
            yield from turn.run()

    def run(self, sid: str, text: str, visitor: str = "", own_key: str = "", message_id: str = "") -> dict:
        """Non-streaming convenience for tests and evals: the final event, plus timings."""
        start, first, done = time.perf_counter(), None, {}
        for event in self.handle(sid, text, visitor, own_key, message_id):
            if event["type"] == "token" and first is None:
                first = (time.perf_counter() - start) * 1000
            if event["type"] == "done":
                done = event
        done["first_token_ms"] = round(first or 0.0, 1)
        done["total_ms"] = round((time.perf_counter() - start) * 1000, 1)
        return done


class _Speculation:
    """Retrieval and the answer stream start while model triage is still running, so the customer does not wait for one after
    the other. Nothing is shown until the escalation check has passed; if triage routes elsewhere, the draft is discarded."""

    def __init__(self, search, threshold: float, engine, message: str, previous: str):
        self.usage: list[Usage] = []
        self.found = None
        self.error: Exception | None = None
        self._queue: queue.Queue = queue.Queue()
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._work, args=(search, threshold, engine, message, previous), daemon=True)
        self._thread.start()

    def _work(self, search, threshold, engine, message, previous) -> None:
        try:
            self.found = search()
            self._ready.set()
            if self.found.confidence >= threshold:
                for delta in engine.stream_answer(message, self.found.hits, previous, self.usage):
                    self._queue.put(delta)
        except Exception as exc:  # re-raised on the turn's own thread
            self.error = exc
            self._queue.put(exc)
        finally:
            self._ready.set()
            self._queue.put(None)

    def retrieval(self):
        self._ready.wait()
        if self.found is None:
            raise self.error
        return self.found

    def deltas(self) -> Iterator[str]:
        while (item := self._queue.get()) is not None:
            if isinstance(item, Exception):
                raise item
            yield item

    def discard(self) -> list[Usage]:
        """Wait for the unused draft to finish so its cost is still reported."""
        self._thread.join(timeout=30)
        return self.usage


class _Turn:
    def __init__(self, machine: Machine, sid: str, state: dict, message: str, visitor: str = "", own_key: str = "",
                 message_id: str = ""):
        self.m, self.sid, self.state, self.message = machine, sid, state, message
        self.visitor, self.message_id = visitor, message_id
        self.engine = machine.engines.get(state["engine"]) or machine.rules_engine
        self.used_own_key = False
        if hasattr(self.engine, "gate"):  # a model engine: work on a per-message copy
            if own_key:
                self.engine, self.used_own_key = self.engine.with_key(own_key), True
            else:  # shares the client, cassette and budget
                self.engine = copy.copy(self.engine)
                self.engine.gate = LiveGate(machine.sessions, visitor, machine.s.visitor_live_per_day)
        self.usage: list[Usage] = []
        self.notes: list[str] = []
        self.reply = ""
        self.meta: dict = {}
        self.draft: _Speculation | None = None
        self.started = time.perf_counter()

    # -- plumbing -------------------------------------------------------------------------------------------------
    def say(self, text: str) -> Iterator[dict]:
        piece = (" " if self.reply else "") + text
        self.reply += piece
        yield {"type": "token", "text": piece}

    def finish(self, outcome: str, **extra) -> Iterator[dict]:
        if self.draft:  # started, then not used: still account for it
            self.usage.extend(self.draft.discard())
            self.notes.append("A speculative draft answer was discarded.")
            self.draft = None
        self.state["turns"] += 1
        engine = self.engine.name
        called = any(u.input_tokens and not u.cached for u in self.usage)
        if engine == "live" and not called and any(u.cached for u in self.usage):
            engine = "recorded"  # everything in this reply came from the cassette
        if self.used_own_key:
            self.meta["own_key"] = True  # the fact only; the key itself is never part of any record
        data = {"outcome": outcome, "state": self.state["state"], "failed_answers": self.state["failed"],
                "engine": engine, **self.meta, **extra}
        self.m.store.set_state(self.sid, self.state["state"])
        self.m.store.add_message(self.sid, "assistant", self.reply, {
            **data, "usage": [u.to_dict() for u in self.usage], "notes": self.notes,
            "latency_ms": round((time.perf_counter() - self.started) * 1000, 1)})
        done = {"type": "done", "text": self.reply, "notes": self.notes, "usage": [u.to_dict() for u in self.usage], **data}
        self.state["last"] = {"message_id": self.message_id, "done": done} if self.message_id else None
        self.m.sessions.save(self.sid, self.state)
        yield done

    def run(self) -> Iterator[dict]:
        self.m.store.add_message(self.sid, "customer", self.message)
        if self.state["state"] == "escalated":
            yield from self.after_handoff()
            return

        yield {"type": "status", "text": "Reading your message"}
        if self.engine.name != "rules" and self.looks_like_a_question():
            self.draft = self.speculate()
        triage = self.triage()
        self.meta["triage"] = triage

        # 1. Escalation rules come first.
        reasons = self.reasons(triage)
        offered = self.state["state"] == "offered_human"
        if offered and rules.AFFIRM.match(self.message):
            reasons.append("human_request")
        if reasons:
            reason = min(reasons, key=rules.ESCALATION_REASONS.index)
            self.meta["signals"] = sorted(set(reasons))
            yield from self.escalate(reason)
            return
        if offered and rules.DECLINE.match(self.message):
            self.state["state"] = "open"
            yield from self.say(DECLINED)
            yield from self.finish("smalltalk")
            return

        # 2. "That didn't help" counts as a failed answer.
        if triage["intent"] == "negative_feedback" or rules.NEGATIVE_FEEDBACK.search(self.message):
            yield from self.failed(FEEDBACK, "feedback")
            return

        # 3. Tools.
        order = self.order_id()
        if triage["intent"] == "create_ticket" or rules.CREATE_TICKET.search(self.message):
            yield from self.open_ticket(triage)
            return
        awaiting = self.state["state"] == "awaiting_order_id"
        if order and (awaiting or triage["intent"] == "order_status"):
            yield from self.order_status(order)
            return
        if triage["intent"] == "order_status":
            self.state["state"] = "awaiting_order_id"
            yield from self.say(ASK_ORDER)
            yield from self.finish("need_order_id")
            return

        if rules.SMALLTALK.match(self.message) or triage["intent"] == "smalltalk":
            self.state["state"] = "open"
            thanks = self.message.lower().startswith(("thank", "cheers", "great", "perfect", "awesome"))
            yield from self.say(THANKS_REPLY if thanks else SMALLTALK_REPLY)
            yield from self.finish("smalltalk")
            return

        # 4. Answer from the help center.
        yield from self.answer()

    def order_id(self) -> str | None:
        return rules.order_id(self.message, bare=self.state["state"] == "awaiting_order_id")

    def over_daily_limit(self, kind: str, per_day: int) -> bool:
        return bool(self.visitor) and per_day > 0 and self.m.sessions.day_hit(f"{kind}:{self.visitor}", utc_day().isoformat()) > per_day

    # -- drafting -------------------------------------------------------------------------------------------------
    def looks_like_a_question(self) -> bool:
        """Cheap lexical pre-check: only then is it worth drafting an answer before triage has finished."""
        declining = self.state["state"] == "offered_human" and (rules.AFFIRM.match(self.message) or rules.DECLINE.match(self.message))
        return (rules.classify(self.message)["intent"] == "question" and not declining
                and not rules.escalation_signals(self.message) and not self.order_id())

    def previous_question(self) -> str:
        """A very short follow-up ("what about Canada?") is searched together with the previous question."""
        follow_up = len(self.message.split()) <= 5 and self.message.lower().startswith(("and ", "what about", "how about", "what if"))
        return self.state["previous_question"] if follow_up else ""

    def threshold(self) -> float:
        return self.m.s.confidence_threshold if self.engine.name == "rules" else self.m.s.model_confidence_floor

    def speculate(self) -> _Speculation:
        previous = self.previous_question()
        query = f"{previous} {self.message}".strip()
        return _Speculation(lambda: self.m.retriever.search(query, k=self.m.s.retrieval_k), self.threshold(), self.engine,
                            self.message, previous)

    def reasons(self, triage: dict) -> list[str]:
        """Reasons to involve a person. Lexical signals always count; the model's triage can add to them."""
        found = rules.escalation_signals(self.message)
        if triage["intent"] in rules.ESCALATION_REASONS:
            found.append(triage["intent"])
        if triage["sentiment"] == "angry":
            found.append("angry")
        return found

    # -- steps ----------------------------------------------------------------------------------------------------
    def triage(self) -> dict:
        try:
            data, usage = self.engine.triage(self.message)
            self.usage.append(usage)
            return {"intent": data["intent"], "sentiment": data["sentiment"], "urgency": data["urgency"], "source": usage.model}
        except (LLMError, KeyError, TypeError) as exc:
            if isinstance(exc, OwnKeyError):
                self.notes.append("Your Anthropic key could not be used: rule-based triage was used.")
            elif isinstance(exc, AllowanceExhausted):
                self.notes.append("Live allowance used up: rule-based triage was used.")
            elif not isinstance(exc, ReplayMiss):
                self.notes.append("Model triage was unavailable; rule-based triage was used.")
            return {**rules.classify(self.message), "source": "rule-based"}

    def answer(self) -> Iterator[dict]:
        yield {"type": "status", "text": "Searching the help center"}
        draft, self.draft = self.draft or self.speculate(), None
        found = draft.retrieval()
        self.meta["confidence"] = found.confidence
        self.meta["retrieved"] = [{"slug": h.slug, "similarity": h.similarity} for h in found.hits]
        if found.confidence < self.threshold():
            yield from self.failed(UNKNOWN, "low_confidence")
            return

        sources = {i: f"{h.title}. {h.text}" for i, h in enumerate(found.hits, 1)}
        splitter, cited, dropped, text = SentenceSplitter(), [], [], []
        first_model_text = None

        def release(sentences: list[str]) -> Iterator[dict]:
            for sentence in sentences:
                if sentence.strip().startswith(prompts.NO_ANSWER):
                    continue
                verdict = check_sentence(sentence, sources, self.message)
                if verdict.ok:
                    cited.extend(n for n in verdict.cited if n not in cited)
                    yield from self.say(sentence)
                else:
                    dropped.append({"sentence": sentence, "reason": verdict.reason})

        try:
            for delta in draft.deltas():
                first_model_text = first_model_text or round((time.perf_counter() - self.started) * 1000, 1)
                text.append(delta)
                yield from release(splitter.feed(delta))
            yield from release(splitter.flush())
        except ReplayMiss:
            self.usage.extend(draft.usage)
            yield from self.say(NOT_RECORDED)
            yield from self.finish("not_recorded")
            return
        except AllowanceExhausted as exc:  # not the customer's failure: it does not count towards a handoff
            self.usage.extend(draft.usage)
            self.meta["allowance"] = exc.scope
            yield from self.say(ALLOWANCE_USED[exc.scope])
            yield from self.finish("allowance_used")
            return
        except OwnKeyError as exc:  # not the customer's failure either
            self.notes.append(f"Call with your key failed ({exc}).")
            if not self.reply:
                self.usage.extend(draft.usage)
                yield from self.say(KEY_FAILED)
                yield from self.finish("key_error")
                return
        except LLMError as exc:
            self.notes.append(f"The answer model failed ({exc}).")
            if not self.reply:
                yield from self.failed("I couldn't produce an answer just now. " + OFFER, "model_error")
                return

        self.usage.extend(draft.usage)
        self.meta["model_first_token_ms"] = first_model_text
        self.meta["dropped_sentences"] = dropped
        if not self.reply:
            yield from self.failed(UNKNOWN, "no_answer" if "".join(text).strip().startswith(prompts.NO_ANSWER) else "uncited")
            return
        self.state["state"] = "open"
        self.state["previous_question"] = self.message
        citations = [{"n": n, "kind": "article", "slug": found.hits[n - 1].slug, "title": found.hits[n - 1].title} for n in sorted(cited)]
        yield from self.finish("answered", citations=citations)

    def failed(self, reply: str, why: str) -> Iterator[dict]:
        self.state["failed"] += 1
        self.meta["failure"] = why
        if self.state["failed"] >= self.m.s.max_failed_answers:
            yield from self.escalate("repeat_failure")
            return
        self.state["state"] = "offered_human"
        yield from self.say(reply)
        yield from self.finish("unknown")

    def order_status(self, order: str) -> Iterator[dict]:
        yield {"type": "status", "text": f"Looking up order {order}"}
        record = self.m.store.order(order, self.state["customer"])
        self.meta["tool"] = {"name": "order_status", "order": order, "found": bool(record)}
        if record is None:
            self.meta["failure"] = "order_not_found"
            self.state["state"] = "awaiting_order_id"
            self.state["failed"] += 1
            if self.state["failed"] >= self.m.s.max_failed_answers:
                yield from self.escalate("repeat_failure")
                return
            yield from self.say(f"I can't find order {order} on your account. Please check the number, or ask me for a human agent.")
            yield from self.finish("unknown")
            return
        self.state.update(state="open", failed=0)  # that worked. A cited answer does not reset the count: it may not have helped
        items = ", ".join(record["items"])
        yield from self.say(f"Order {record['id']} ({items}, ${record['total']}) is {record['status']} [1].")
        for sentence in re.split(r"(?<=[.!?])\s+", record["detail"].strip()):
            yield from self.say(f"{sentence.rstrip('.')} [1].")
        yield from self.finish("order_status", citations=[
            {"n": 1, "kind": "order", "slug": record["id"], "title": f"Order system (mock): {record['id']}", "record": record}])

    def file_helpdesk(self, code: str, kind: str, reason: str, urgency: str, subject: str, transcript: list[dict]) -> dict:
        """Create the ticket in the helpdesk. Never raises: a helpdesk problem must not stop a handoff."""
        customer = self.state["customer"]
        ticket = HelpdeskTicket(code=code, subject=subject, body=format_transcript(transcript), priority=priority_for(reason, urgency),
                                tags=["relay", reason or kind], email=customer, name=display_name(customer))
        try:
            return {**self.m.helpdesk.create(ticket).as_dict(), "code": code}
        except Exception:  # adapters should not raise; this is the last line of defence
            log.exception("helpdesk adapter raised")
            return {"status": "failed", "system": self.m.helpdesk.mode, "id": "", "url": "", "detail": "The helpdesk adapter failed.", "code": code}

    def open_ticket(self, triage: dict) -> Iterator[dict]:
        opened = sum(t["kind"] == "request" for t in self.m.store.tickets(self.sid))
        if opened >= self.m.s.max_tickets_per_conversation or self.over_daily_limit("ticket", self.m.s.visitor_tickets_per_day):
            self.state["state"] = "offered_human"
            yield from self.say(TICKET_LIMIT)
            yield from self.finish("ticket_limit")
            return
        ticket_id = self.m.store.create_ticket(self.sid, "request", triage["urgency"], self.message,
                                               format_transcript(self.m.store.messages(self.sid)))
        code = ticket_code(ticket_id)
        self.meta["helpdesk"] = self.file_helpdesk(code, "request", "", triage["urgency"], self.message,
                                                   self.transcript())
        self.state["state"] = "open"
        self.meta["tool"] = {"name": "create_ticket", "ticket": code}
        yield from self.say(f"I opened ticket {code} with your message [1].")
        yield from self.finish("ticket_created", ticket=code, citations=[
            {"n": 1, "kind": "ticket", "slug": code, "title": f"Ticket {code}"}])

    def escalate(self, reason: str) -> Iterator[dict]:
        yield {"type": "status", "text": "Preparing the handoff"}
        yield from self.say(HANDOFF_LEAD[reason])
        transcript = self.transcript()
        summary = self.summary(transcript, reason)
        triage = self.meta.get("triage", {})
        urgency = "high" if reason not in ("human_request", "repeat_failure") else triage.get("urgency", "normal")
        sentiment = "angry" if "angry" in self.meta.get("signals", []) else triage.get("sentiment", "neutral")
        ticket_id = self.m.store.create_ticket(self.sid, "handoff", urgency, f"{reason}: {self.message}", format_transcript(transcript))
        code = ticket_code(ticket_id)
        self.meta["helpdesk"] = self.file_helpdesk(code, "handoff", reason, urgency, f"{reason}: {self.message}", transcript)
        hd = self.meta["helpdesk"]
        ref = f"{hd['system']} {hd['id']}" if hd["status"] == "created" else ""
        delivery, detail = self.alert(ticket_id, reason, summary, transcript, urgency, sentiment, ref)
        self.state.update(state="escalated", ticket_id=ticket_id, alerted=self.meta.get("signals", [reason]))
        yield from self.say(f"Your ticket is {code}. The agent gets this conversation and a summary, so you won't need to repeat yourself.")
        yield from self.finish("escalated", ticket=code, reason=reason, handoff={"delivery": delivery, "detail": detail})

    def transcript(self) -> list[dict]:
        return [{"role": m["role"], "text": m["text"]} for m in self.m.store.messages(self.sid)]

    def summary(self, transcript: list[dict], reason: str) -> dict:
        try:
            summary, usage = self.engine.summarize(transcript, reason)
            self.usage.append(usage)
            return {k: str(summary[k]) for k in ("summary", "suspected_intent", "next_step")}
        except (LLMError, KeyError, TypeError):
            self.notes.append("Template summary used (no model summary available).")
            return template_summary(transcript, reason)

    def alert(self, ticket_id: int, reason: str, summary: dict, transcript: list[dict], urgency: str, sentiment: str,
              helpdesk: str = "") -> tuple[str, str]:
        """Record a handoff on the ticket, then tell Slack: a Slack failure loses nothing."""
        payload = build_payload(ticket=ticket_code(ticket_id), reason=reason, urgency=urgency, sentiment=sentiment,
                                customer=self.state["customer"], summary=summary, transcript=transcript, helpdesk=helpdesk)
        handoff_id = self.m.store.create_handoff(self.sid, ticket_id, reason, summary, payload)
        if self.m.slack.mode == "webhook" and self.over_daily_limit("handoff", self.m.s.visitor_handoffs_per_day):
            log.warning("Slack handoff not sent: one visitor reached the daily limit")
            delivery, detail = "throttled", "This visitor's daily Slack limit is reached; the ticket is still open."
        else:
            delivery, detail = self.m.slack.deliver(payload)
        self.m.store.set_delivery(handoff_id, delivery, detail)
        return delivery, detail

    def after_handoff(self) -> Iterator[dict]:
        """A person has the conversation: the bot only passes messages on. Something serious that was not part of the handoff
        (a fire, a stolen account) must not wait in the ticket, so it alerts again, once per reason."""
        ticket_id, code = self.state["ticket_id"], ticket_code(self.state["ticket_id"])
        self.m.store.append_to_ticket(ticket_id, self.message)
        triage = self.meta["triage"] = self.triage()
        alerted = self.state.get("alerted", [])
        new = [r for r in rules.SERIOUS_REASONS if r in self.reasons(triage) and r not in alerted]
        if not new:
            yield from self.say(f"A human agent has this conversation under ticket {code}. I've added your message to it.")
            yield from self.finish("with_human", ticket=code)
            return
        self.meta["signals"] = new
        reason, transcript = new[0], self.transcript()
        self.m.store.raise_ticket(ticket_id, "high")
        delivery, detail = self.alert(ticket_id, reason, self.summary(transcript, reason), transcript, "high", triage["sentiment"])
        self.state["alerted"] = [*alerted, *new]
        yield from self.say((SAFETY_FIRST if reason == "safety" else "") + f"I've marked ticket {code} as urgent and added your message to it.")
        yield from self.finish("with_human", ticket=code, reason=reason, handoff={"delivery": delivery, "detail": detail})
