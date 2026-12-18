"""What may never become a stored query completion.

A completion is shown to other visitors, so a query that may carry personal or account data is dropped when mining.
The text is already normalised (``normalize_query``). ``looks_private`` is True for text that:

- contains ``@`` (an email address or a handle);
- contains ``http`` or ``www.`` (a link);
- has 6 or more digits in a row, or 7 or more digits once the spaces, dashes, dots, parentheses and ``+`` between
  digits are ignored (phone, card and account numbers, however they are written);
- is longer than 64 characters or has more than 8 words (a pasted sentence, not a search).

The rules are deliberately blunt: a false drop only costs one completion, a false keep may leak a person's data.
"""

from __future__ import annotations

import re

MAX_CHARS = 64
MAX_WORDS = 8
_DIGIT_RUN = 6
_DIGITS_WITH_SEPARATORS = 7
_NUMBER = re.compile(r"\d(?:[ \-.()+]*\d)*")


def looks_private(text: str) -> bool:
    if "@" in text or "http" in text or "www." in text:
        return True
    if len(text) > MAX_CHARS or len(text.split()) > MAX_WORDS:
        return True
    if re.search(rf"\d{{{_DIGIT_RUN},}}", text):
        return True
    return any(sum(ch.isdigit() for ch in run) >= _DIGITS_WITH_SEPARATORS for run in _NUMBER.findall(text))
