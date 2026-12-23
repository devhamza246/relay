"""Mask payment card numbers, API keys and obvious secrets before anything is stored, sent to a model or posted to Slack."""
from __future__ import annotations

import re

# A run of digit groups, however they are separated. People type an expiry date or a security code right after the number, so
# the card is looked for inside the run instead of expecting the run to be the card.
_DIGIT_RUN = re.compile(r"\d(?:[\s.\-\u2010-\u2015]{0,3}\d){12,}")
_CARD_LENGTHS = (16, 15, 14, 13, 19, 18, 17)  # most common first
_KEYWORD = r"\b(password|passcode|cvv2?|cvc2?|pin)\b"
_SECRET = re.compile(_KEYWORD + r"((?:\s+(?:code|number))?\s*(?:is\s*:?|:|=)\s*)(\S+)", re.I)
_BARE_CODE = re.compile(r"\b(passcode|cvv2?|cvc2?|pin)\b((?:\s+(?:code|number))?\s+)(\d{3,8})\b", re.I)
_BARE_PASSWORD = re.compile(r"\b(password)(\s+)(?=\S*\d)(?=\S*[a-z])(\S{4,})", re.I)
_NOT_A_SECRET = frozenset("a an the not no still never now being too wrong incorrect invalid expired lost forgotten rejected missing on in "
                          "for".split())
_API_KEY = re.compile(r"sk-ant-[A-Za-z0-9_-]{10,}")


def _luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def _mask_cards(m: re.Match) -> str:
    run = m.group()
    at = [i for i, ch in enumerate(run) if ch.isdigit()]  # position of every digit in the run
    digits = "".join(run[i] for i in at)
    starts = [i for i in range(len(at)) if i == 0 or at[i] - at[i - 1] > 1]  # first digit of every group
    group_end = {}
    for start, following in zip(starts, [*starts[1:], len(at)]):
        group_end.update(dict.fromkeys(range(start, following), following))

    def card_at(start: int) -> int | None:
        """The end of a card that begins at this digit: it stops where a group stops, or just before a glued-on security code."""
        for length in _CARD_LENGTHS:
            end = start + length
            if end > len(at) or not _luhn(digits[start:end]):
                continue
            whole_run = length == len(at)
            if whole_run or (digits[start] in "23456" and group_end[end - 1] - end in (0, 3, 4)):
                return end
        return None

    out, copied, position = [], 0, 0
    for start in starts:
        if start < position or (end := card_at(start)) is None:
            continue
        out += [run[copied:at[start]], f"[card ending {digits[end - 4:end]} removed]"]
        copied, position = at[end - 1] + 1, end
    return "".join(out) + run[copied:]


def _mask_secret(m: re.Match) -> str:
    said_in_words = ":" not in m.group(2) and "=" not in m.group(2)
    if said_in_words and m.group(3).lower().strip(".,!?") in _NOT_A_SECRET:  # "my password is not working"
        return m.group()
    return f"{m.group(1)}{m.group(2)}[removed]"


def redact(text: str) -> str:
    text = _API_KEY.sub("[api key removed]", text)  # first: a key typed into the chat must not be kept
    text = _DIGIT_RUN.sub(_mask_cards, text)
    text = _SECRET.sub(_mask_secret, text)
    for rx in (_BARE_CODE, _BARE_PASSWORD):
        text = rx.sub(lambda m: f"{m.group(1)}{m.group(2)}[removed]", text)
    return text
