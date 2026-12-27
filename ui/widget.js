/* Relay chat widget. Drop-in: <script src="https://your-host/widget.js" data-api="https://your-host" defer></script>
   No dependencies. All model and customer text is inserted with textContent, never as HTML. */
(function () {
  "use strict";
  var script = document.currentScript;
  var API = ((script && script.dataset.api) || "").replace(/\/$/, "");
  var session = null, busy = false, options = {};
  var SLOW_MS = 5000, GIVE_UP_MS = 45000;
  var current = null;  // the request in flight, so "New chat" can cancel it
  var ownKey = "";  // the visitor's own API key: this variable only, never written to browser storage

  var host = document.createElement("div");
  var root = host.attachShadow({ mode: "open" });
  root.innerHTML =
    "<style>" +
    ":host{all:initial}*{box-sizing:border-box;font-family:Archivo,system-ui,-apple-system,Segoe UI,Roboto,sans-serif}" +
    ".launch{position:fixed;right:20px;bottom:20px;z-index:2147483000;background:#ffc400;color:#0d1624;border:2px solid #0d1624;border-radius:3px;padding:12px 20px;min-height:48px;font-size:16px;font-weight:700;font-stretch:90%;cursor:pointer;box-shadow:4px 4px 0 #0d1624}" +
    ".launch:hover{background:#0d1624;color:#ffc400}" +
    ".panel{position:fixed;right:20px;bottom:20px;z-index:2147483001;width:400px;max-width:calc(100vw - 24px);height:620px;max-height:calc(100vh - 40px);display:none;flex-direction:column;background:#f6f7f3;color:#0d1624;border-radius:3px;overflow:hidden;box-shadow:6px 6px 0 #0d1624;border:2px solid #0d1624}" +
    ".panel.open{display:flex}" +
    "header{background:#0d1624;color:#f6f7f3;padding:12px 14px;display:flex;align-items:center;gap:8px;border-bottom:5px solid #ffc400}" +
    "header b{flex:1;font-size:19px;font-weight:800;font-stretch:72%}header small{display:block;font-weight:500;font-stretch:100%;opacity:.8;font-size:12.5px}" +
    "header button{background:transparent;border:1px solid rgba(246,247,243,.6);color:#f6f7f3;border-radius:3px;padding:6px 10px;min-height:32px;cursor:pointer;font-size:13px;font-weight:600}" +
    "header button:hover{background:#ffc400;border-color:#ffc400;color:#0d1624}" +
    ".log{flex:1;overflow-y:auto;padding:14px;display:flex;flex-direction:column;gap:12px;background:#e9ece6}" +
    ".msg{max-width:90%;padding:10px 13px;font-size:15px;line-height:1.45;white-space:pre-wrap;overflow-wrap:anywhere}" +
    ".me{align-self:flex-end;background:#0d1624;color:#f6f7f3;border-radius:10px 10px 2px 10px}" +
    ".bot{align-self:flex-start;background:#fff;border:1px solid #b4bbb3;border-left:5px solid #0d1624;border-radius:2px 10px 10px 2px}" +
    ".status{font-size:13px;color:#4f5a68}" +
    ".cite{display:inline-block;vertical-align:baseline;margin:0 2px;padding:0 6px;border-radius:3px;background:#ffc400;color:#0d1624;font-size:12px;font-weight:800;border:0;cursor:pointer}" +
    ".sources{margin-top:9px;border-top:1px solid #d6dad4;padding-top:7px;display:flex;flex-direction:column;gap:4px}" +
    ".sources button{text-align:left;background:none;border:0;padding:2px 0;color:#0d1624;font-size:13px;cursor:pointer;text-decoration:underline;text-underline-offset:3px}" +
    ".excerpt{font-size:13px;background:#e9ece6;border-left:3px solid #ffc400;padding:7px 9px;color:#1f2a3a;white-space:pre-wrap}" +
    ".tag{display:inline-block;margin-top:7px;font-size:12px;font-weight:600;color:#4f5a68;background:#e9ece6;border-radius:2px;padding:1px 7px}" +
    ".tag.warn{background:#ffc400;color:#0d1624;font-weight:700}" +
    ".nohelp{display:block;margin-top:7px;background:none;border:0;padding:2px 0;font-size:13px;color:#4f5a68;cursor:pointer;text-decoration:underline;text-underline-offset:3px}" +
    "form{display:flex;gap:8px;padding:10px;border-top:2px solid #0d1624;background:#f6f7f3}" +
    "input{flex:1;min-width:0;border:2px solid #0d1624;border-radius:3px;padding:10px;min-height:44px;font-size:16px;color:#0d1624;background:#fff}" +
    "form button{background:#ffc400;color:#0d1624;border:2px solid #0d1624;border-radius:3px;padding:0 16px;font-size:15px;font-weight:700;cursor:pointer}" +
    "form button:hover:not(:disabled){background:#0d1624;color:#ffc400}" +
    "form button:disabled{opacity:.55;cursor:default}" +
    "form button{min-width:76px;display:inline-flex;align-items:center;justify-content:center}" +
    "button:focus-visible,input:focus-visible{outline:3px solid #0d1624;outline-offset:2px;box-shadow:0 0 0 5px #ffc400}" +
    ".spin{display:inline-block;width:14px;height:14px;border:3px solid currentColor;border-right-color:transparent;border-radius:50%;animation:turn .8s linear infinite;vertical-align:-2px}" +
    ".typing{display:inline-flex;gap:4px;margin-right:8px;vertical-align:middle}.typing i{width:7px;height:7px;border-radius:50%;background:#0d1624;animation:bob 1.1s ease-in-out infinite}" +
    ".typing i:nth-child(2){animation-delay:.15s}.typing i:nth-child(3){animation-delay:.3s}" +
    ".pending{display:block;margin-top:2px}.slow{display:block;margin-top:6px;font-size:13px;color:#8a5a00}" +
    ".bot.error{border-color:#b82a15;background:#fdf1ef}" +
    ".retry{display:block;margin-top:9px;background:#0d1624;color:#f6f7f3;border:0;border-radius:3px;padding:7px 14px;min-height:36px;font-size:14px;font-weight:600;cursor:pointer}" +
    ".panel.open{transform-origin:100% 100%;animation:panel-in .28s cubic-bezier(.22,1,.36,1)}" +
    ".launch{animation:launch-in .32s cubic-bezier(.22,1,.36,1);transition:transform .08s,box-shadow .08s,background .15s,color .15s}" +
    ".launch:active{transform:translate(4px,4px);box-shadow:0 0 0 #0d1624}" +
    "form button:active:not(:disabled){transform:translateY(1px)}" +
    ".msg{animation:msg-in .3s cubic-bezier(.22,1,.36,1) backwards}.me{transform-origin:100% 100%}.bot{transform-origin:0 100%}" +
    ".cite{animation:pop .4s cubic-bezier(.22,1,.36,1) backwards}.sources,.excerpt,.nohelp,.tag{animation:fade-up .35s cubic-bezier(.22,1,.36,1) .1s backwards}" +
    ".tag.warn{animation:stamp .5s cubic-bezier(.22,1.3,.36,1) .15s backwards}.bot.error{animation:shake .38s cubic-bezier(.22,1,.36,1)}" +
    "@keyframes panel-in{from{opacity:0;transform:translateY(14px) scale(.97)}}@keyframes launch-in{from{opacity:0;transform:translateY(10px)}}" +
    "@keyframes msg-in{from{opacity:0;transform:translateY(8px)}}@keyframes fade-up{from{opacity:0;transform:translateY(5px)}}" +
    "@keyframes pop{0%{opacity:0;transform:scale(.5)}60%{opacity:1;transform:scale(1.2)}100%{transform:none}}" +
    "@keyframes stamp{from{opacity:0;transform:scale(1.35)}}@keyframes shake{20%{transform:translateX(-5px)}45%{transform:translateX(4px)}70%{transform:translateX(-2px)}100%{transform:none}}" +
    "@keyframes turn{to{transform:rotate(360deg)}}@keyframes bob{0%,80%,100%{opacity:.35;transform:none}40%{opacity:1;transform:translateY(-3px)}}" +
    "@media (prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}" +
    "</style>" +
    '<button class="launch" type="button">Chat with support</button>' +
    '<section class="panel" role="dialog" aria-label="Support chat">' +
    '<header><b>Relay support<small></small></b><button type="button" data-a="new">New chat</button><button type="button" data-a="close" aria-label="Close chat">Close</button></header>' +
    '<div class="log" aria-live="polite"></div>' +
    '<form><input type="text" maxlength="1000" placeholder="Ask about orders, returns, billing..." aria-label="Message"><button type="submit">Send</button></form>' +
    "</section>";

  var $ = function (s) { return root.querySelector(s); };
  var panel = $(".panel"), log = $(".log"), input = $("input"), send = $("form button");

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }
  function scroll() { log.scrollTop = log.scrollHeight; }
  function open() { panel.classList.add("open"); $(".launch").style.display = "none"; if (!log.childNodes.length) greet(); input.focus(); }
  function close() {
    var focused = panel.contains(root.activeElement);
    panel.classList.remove("open"); $(".launch").style.display = "";
    if (focused) $(".launch").focus();  // keyboard users stay where they were, not at the top of the page
  }
  function greet() { log.appendChild(el("div", "msg bot", "Hi, I'm Relay, the Fernwick Goods support assistant. I answer from our help center, check your orders, and pass you to a person when I should.")); }
  function reset(next) {
    if (current) current.cancel();
    options = next || options; session = null; log.textContent = ""; greet();
    window.dispatchEvent(new CustomEvent("relay:reset"));
  }

  function setBusy(value) {
    busy = value; send.disabled = value; send.setAttribute("aria-busy", String(value));
    send.textContent = ""; send.appendChild(value ? el("span", "spin") : document.createTextNode("Send"));
    send.setAttribute("aria-label", value ? "Sending" : "Send");
    window.dispatchEvent(new CustomEvent("relay:busy", { detail: { busy: value } }));
  }
  function typing() {
    var dots = el("span", "typing"); dots.setAttribute("aria-hidden", "true");
    for (var i = 0; i < 3; i++) dots.appendChild(el("i"));
    return dots;
  }

  function request(path, body, extra, signal) {
    var headers = { "Content-Type": "application/json" };
    if (extra) Object.keys(extra).forEach(function (k) { headers[k] = extra[k]; });
    return fetch(API + path, { method: "POST", headers: headers, body: JSON.stringify(body), signal: signal })
      .then(function (r) {
        if (r.ok) return r;
        return r.json().catch(function () { return {}; }).then(function (d) {
          var error = new Error(typeof d.detail === "string" ? d.detail : "Request failed (" + r.status + ")");
          error.status = r.status; throw error;
        });
      });
  }
  function ensureSession(signal) {
    if (session) return Promise.resolve(session);
    return request("/api/sessions", { customer: options.customer || "", engine: options.engine || "" }, null, signal)
      .then(function (r) { return r.json(); }).then(function (d) { session = d.session_id; return session; });
  }

  function showSource(box, citation) {
    var old = box.querySelector(".excerpt");
    if (old) { var same = old.dataset.n === String(citation.n); old.remove(); if (same) return; }
    var excerpt = el("div", "excerpt"); excerpt.dataset.n = citation.n;
    excerpt.appendChild(el("span", "spin")); excerpt.appendChild(document.createTextNode(" Loading the source..."));
    box.appendChild(excerpt); scroll();
    if (citation.kind === "article") {
      var slow = setTimeout(function () { excerpt.appendChild(el("span", "slow", "This is taking longer than usual.")); }, SLOW_MS);
      fetch(API + "/api/articles/" + encodeURIComponent(citation.slug))
        .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); }).finally(function () { clearTimeout(slow); })
        .then(function (a) { excerpt.textContent = a.title + "\n" + a.body; scroll(); })
        .catch(function () { excerpt.textContent = "Could not load the article. Click the source again to retry."; excerpt.dataset.n = ""; });
    } else if (citation.kind === "order" && citation.record) {
      var o = citation.record;
      excerpt.textContent = o.id + " | " + o.status + " | placed " + o.placed + "\n" + o.items.join(", ") + " | $" + o.total + "\n" + o.detail;
    } else { excerpt.textContent = citation.title; }
  }

  function render(bubble, done) {
    var citations = done.citations || [], byN = {};
    citations.forEach(function (c) { byN[c.n] = c; });
    var box = el("div", "sources"), body = el("div");
    done.text.split(/(\[\d+\])/).forEach(function (part) {
      var m = /^\[(\d+)\]$/.exec(part), c = m && byN[m[1]];
      if (!c) { body.appendChild(document.createTextNode(part)); return; }
      var chip = el("button", "cite", m[1]); chip.type = "button"; chip.title = c.title;
      chip.onclick = function () { showSource(box, c); }; body.appendChild(chip);
    });
    bubble.textContent = ""; bubble.appendChild(body);
    if (citations.length) {
      citations.forEach(function (c) {
        var b = el("button", "", "[" + c.n + "] " + c.title); b.type = "button"; b.onclick = function () { showSource(box, c); }; box.appendChild(b);
      });
      bubble.appendChild(box);
    }
    if (done.outcome === "escalated") {
      var sent = done.handoff && done.handoff.delivery === "sent";
      bubble.appendChild(el("span", "tag warn", "Handed to a human · " + done.ticket + (sent ? " · Slack alerted" : " · Slack alert simulated (demo)")));
    }
    var engineLabel = { rules: "rule-based offline engine", recorded: "recorded model answer", live: "live model" }[done.engine];
    var written = (done.usage || []).filter(function (u) { return u.role === "answer" && /^claude-/.test(u.model); }).pop();
    if (written) engineLabel = (written.cached ? "recorded model answer" : "live model") + " · " + modelName(written.model);
    if (done.outcome === "answered") {
      bubble.appendChild(el("span", "tag", engineLabel));
      var no = el("button", "nohelp", "That didn't help"); no.type = "button";
      no.onclick = function () { no.remove(); submit("That didn't help."); }; bubble.appendChild(no);
    }
  }

  function readStream(response, onEvent) {
    var reader = response.body.getReader(), decoder = new TextDecoder(), buffer = "";
    function pump() {
      return reader.read().then(function (chunk) {
        if (chunk.done) return;
        buffer += decoder.decode(chunk.value, { stream: true });
        var parts = buffer.split("\n\n"); buffer = parts.pop();
        parts.forEach(function (part) {
          var line = part.split("\n").filter(function (l) { return l.indexOf("data: ") === 0; })[0];
          if (line) onEvent(JSON.parse(line.slice(6)));
        });
        return pump();
      });
    }
    return pump();
  }

  // "claude-sonnet-5-6" -> "Claude Sonnet 5.6"
  function modelName(id) {
    var parts = id.split("-");
    return "Claude " + parts[1].charAt(0).toUpperCase() + parts[1].slice(1) + " " + parts.slice(2).join(".");
  }

  // A retry repeats the ID, so the server does not act twice on a message that did arrive.
  function newId() { return Date.now().toString(36) + "-" + Math.random().toString(36).slice(2); }

  function submit(text, messageId) {
    text = (text || "").trim(); messageId = messageId || newId();
    if (!text || busy) return Promise.resolve();
    open(); setBusy(true);
    var mine = el("div", "msg me", text); log.appendChild(mine);
    var bubble = el("div", "msg bot"), answer = el("span"), pending = el("span", "pending"), status = el("span", "status", "Sending...");
    pending.setAttribute("role", "status"); pending.appendChild(typing()); pending.appendChild(status);
    bubble.appendChild(answer); bubble.appendChild(pending); log.appendChild(bubble); scroll();
    var started = performance.now(), first = null, reply = "", finished = false, cancelled = false, timedOut = false;
    var abort = new AbortController();
    var slow = setTimeout(function () {
      pending.appendChild(el("span", "slow", "This is taking longer than usual. Still working...")); scroll();
    }, SLOW_MS);
    var giveUp = setTimeout(function () { timedOut = true; abort.abort(); }, GIVE_UP_MS);
    function settle() { clearTimeout(slow); clearTimeout(giveUp); current = null; setBusy(false); }
    current = { cancel: function () { cancelled = true; abort.abort(); settle(); } };

    function fail(message, retryable) {
      bubble.textContent = message; bubble.classList.add("error"); bubble.setAttribute("role", "alert");
      if (retryable) {
        var again = el("button", "retry", "Try again"); again.type = "button";
        again.onclick = function () { if (busy) return; mine.remove(); bubble.remove(); submit(text, messageId); };
        bubble.appendChild(again);
      }
      window.dispatchEvent(new CustomEvent("relay:failed"));
    }

    return ensureSession(abort.signal)
      .then(function (sid) {
        return request("/api/sessions/" + sid + "/messages", { text: text, message_id: messageId }, ownKey ? { "X-Anthropic-Key": ownKey } : null, abort.signal);
      })
      .then(function (response) {
        return readStream(response, function (event) {
          if (cancelled) return;
          if (event.type === "status" && !reply) status.textContent = event.text + "...";
          if (event.type === "token") {
            if (first === null) { first = performance.now() - started; status.textContent = ""; }
            reply += event.text; answer.textContent = reply; scroll();
          }
          if (event.type === "done") {
            finished = true; clearTimeout(slow); render(bubble, event); scroll();
            event.browser = { first_token_ms: first, total_ms: performance.now() - started };
            window.dispatchEvent(new CustomEvent("relay:done", { detail: { session: session, event: event } }));
          }
          if (event.type === "error") { finished = true; fail(event.text, true); }
        });
      })
      .then(function () { if (!finished && !cancelled) fail("The reply was interrupted.", true); })
      .catch(function (error) {
        if (cancelled || finished) return;
        if (error.status === 404) session = null;
        if (timedOut) fail("The reply took too long, so I stopped waiting.", true);
        else if (error.status) fail(error.message, error.status !== 400 && error.status !== 422);
        else fail("I can't reach support right now. Check your connection.", true);
      })
      .then(function () { if (!cancelled) { settle(); scroll(); } });
  }

  $(".launch").onclick = open;
  root.querySelector('[data-a="close"]').onclick = close;
  root.querySelector('[data-a="new"]').onclick = function () { reset(); };
  panel.addEventListener("keydown", function (e) { if (e.key === "Escape") { e.stopPropagation(); close(); } });
  $("form").onsubmit = function (e) { e.preventDefault(); if (busy) return; var t = input.value; input.value = ""; submit(t); };

  function mount() { document.body.appendChild(host); }
  if (document.body) mount(); else document.addEventListener("DOMContentLoaded", mount);

  window.RelayWidget = {
    open: open, close: close, reset: reset,
    send: function (text) { return submit(text); },
    configure: function (next) { options = next; },
    setKey: function (key) { ownKey = (key || "").trim(); },
    busy: function () { return busy; },
    isOpen: function () { return panel.classList.contains("open"); },
    element: function (name) { return name === "panel" ? panel : $(".launch"); },
    subtitle: function (text) { $("header small").textContent = text; }
  };
})();
