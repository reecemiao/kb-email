"""Filter-on-ingest: strip secrets before anything reaches raw/, the wiki or the work files Copilot reads."""

from __future__ import annotations

import re

from kbmail.workspace import Workspace

# Where the name of a secret may start: not inside another word ("spin", "opinion"), but after `_`, `-` or `.`
# (DB_PASSWORD, spring.datasource.password), at a camelCase hump (adminPassword) and next to Chinese text.
_START = r"(?:(?<![A-Za-z0-9])|(?-i:(?<=[a-z0-9])(?=[A-Z])))"
_PW = rf"(?:{_START}(?:pass(?:word|wd|code|phrase)|pwd|pw|pin)|密码|密碼|口令)"
_KEY = rf"{_START}(?:(?:api|access|secret)[ _-]?key|(?:client[ _-]?)?secret|token)"
_SUFFIX = r"(?:\s?\d{1,2}|\s?\([^()\n]{1,40}\))?"  # Password 2, Password (temporary)
_CLOSE = r"[\"'*_`]{0,3}"  # the closing quote or emphasis of "password": x and **Password**: x
# `:`, `=`, `is:` or `->`, with the emphasis that ends right after it: **Password:** x
_SEP = r"(?:\s+is)?[ \t]*(?:[-=]>|[:=\uff1a\uff1d])(?:[\"'*_`]{1,3}(?=\s))?+"

_QUOTED = r"""(?:'[^'\n]+'|"[^"\n]+")"""
_WORD = r"[!-:<-~]+"  # printable ASCII except `;`
# Not a value: text that is redacted already, a table pipe, or Markdown markup standing alone (`- `, `## `, `****`).
_SKIP = r"(?![\"'*_`]*\[REDACTED|\||[-#>*+=_~]+(?:\s|$))"
# Not a plain word: it has a digit, or a symbol that isn't just the punctuation of the sentence ("required.").
_ODD = r"(?=[!-:<-~]*(?:[0-9!#-&*+=@^~]|[!-/:-@\[-`{-~][!-:<-~]*[A-Za-z0-9]))"
_NEXT_LINE = r"[ \t\r]*\n\s*+"
_LINE_END = r"(?=[ \t\r]*(?:\n|$))"

_PATTERNS = [
    # `password: x`, `Password=x;` (connection strings), `"password": "x"`, `**Password:** x`, `DB_PASSWORD=x`
    (rf"(?i)({_PW}{_SUFFIX}{_CLOSE}{_SEP}[ \t]*+){_SKIP}(?:{_QUOTED}|{_WORD})", r"\1[REDACTED]"),
    # The value on the next line: a weaker link, so it must not look like the start of an ordinary sentence
    (
        rf"(?i)({_PW}{_SUFFIX}{_CLOSE}{_SEP}{_NEXT_LINE}){_SKIP}(?:{_QUOTED}|{_ODD}{_WORD}|{_WORD}{_LINE_END})",
        r"\1[REDACTED]",
    ),
    # `password is x`: weaker too ("the password is required" keeps its text)
    (rf"(?i)({_PW}{_CLOSE}(?:\s+is\s+|\s*[是为]\s*)){_SKIP}(?:{_QUOTED}|{_ODD}{_WORD})", r"\1[REDACTED]"),
    # `Password x` as a line of its own, or on two lines: how Outlook's plain text renders a table
    (
        rf"(?im)^([^\w\n]*(?:\w+[ \t]+){{0,2}}{_PW}{_SUFFIX}{_CLOSE}(?:[ \t]++|{_NEXT_LINE}))"
        rf"{_SKIP}(?!https?://){_ODD}[!-:<-~]{{4,}}(?=[ \t\r]*$)",
        r"\1[REDACTED]",
    ),
    (
        rf"(?i)({_KEY}{_CLOSE}{_SEP}(?:[ \t]*+|{_NEXT_LINE}(?=\S*\d))){_SKIP}['\"]?[A-Za-z0-9_\-./+=]{{8,}}['\"]?",
        r"\1[REDACTED]",
    ),
    (r"\bAKIA[0-9A-Z]{16}\b", "[REDACTED-AWS-KEY]"),
    (r"\b(ghp|gho|ghu|ghs|github_pat)_[A-Za-z0-9_]{20,}\b", "[REDACTED-GITHUB-TOKEN]"),
    (r"\bsk-[A-Za-z0-9_\-]{20,}\b", "[REDACTED-API-KEY]"),
    (r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b", "[REDACTED-SLACK-TOKEN]"),
    (r"(?i)\bbearer\s+[A-Za-z0-9_\-.=]{20,}", "Bearer [REDACTED]"),
    (r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}", "[REDACTED-JWT]"),
    (r"(?i)\b(authorization\s*[:=]\s*basic)\s+[A-Za-z0-9+/]{8,}={0,2}", r"\1 [REDACTED]"),
    # credentials in URLs: https://user:secret@host
    (r"(?i)\b([a-z][a-z0-9+.\-]*://[^/\s:@]+):(?!\[REDACTED\]@)[^/\s@]+@", r"\1:[REDACTED]@"),
    # Azure storage / service bus connection strings and SAS signatures
    (r"(?i)\b(AccountKey|SharedAccessKey)\s*=\s*[A-Za-z0-9+/]{20,}={0,2}", r"\1=[REDACTED]"),
    (r"(?i)([?&]sig=)[A-Za-z0-9%+/=]{10,}", r"\1[REDACTED]"),
    (r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", "[REDACTED-PRIVATE-KEY]"),
]

# Card numbers: 13-19 digits, optionally grouped by spaces or dashes. The match never includes the
# characters around it, so "card 4111 ... 1111 exp" keeps its spaces.
_CARD = re.compile(r"(?<![\d.])\d(?:[ -]?\d){12,18}(?![\d])")
# Issuer prefixes: Diners 30/36/38, Amex 34/37, JCB 35, Visa 4, Mastercard 2/5, Discover/UnionPay 6.
_CARD_PREFIX = re.compile(r"^(?:3[0-8]|[2456])")
# An ungrouped run of digits is only a card when the text around it says so. Order numbers, tracking
# ids and ticket numbers pass the Luhn check about one time in ten and must not be lost.
_CARD_CONTEXT = re.compile(r"(?i)(card|credit|visa|master|amex|american express|jcb|diners|discover|unionpay)")
_CARD_CONTEXT_CHARS = 40


def _luhn(digits: str) -> bool:
    d = [int(c) for c in digits if c.isdigit()]
    if not 13 <= len(d) <= 19:
        return False
    s = 0
    for i, n in enumerate(reversed(d)):
        if i % 2:
            n *= 2
            n -= 9 if n > 9 else 0
        s += n
    return s % 10 == 0


def _is_card(m: re.Match, text: str) -> bool:
    raw = m.group(0)
    digits = re.sub(r"\D", "", raw)
    if not _luhn(digits) or not _CARD_PREFIX.match(digits):
        return False
    if raw != digits:  # written in groups (4111 1111 1111 1111, 3782-822463-10005)
        return True
    return bool(_CARD_CONTEXT.search(text, max(0, m.start() - _CARD_CONTEXT_CHARS), m.start()))


# ---------------------------------------------------------------- Markdown tables

_ROW = re.compile(r"^\s*\|.*\|\s*$")
_RULE = re.compile(r"^\s*\|(?:\s*:?-+:?\s*\|)+\s*$")
_CELL_PREFIX = r"^(?:[\w./-]+\s+){0,3}[\w./-]*?"  # Initial password, DB_PASSWORD
_PW_CELL = re.compile(rf"(?i){_CELL_PREFIX}{_PW}{_SUFFIX}$")
_KEY_CELL = re.compile(rf"(?i){_CELL_PREFIX}{_KEY}$")
_KEY_VALUE = re.compile(r"(?=\S*\d)[A-Za-z0-9_\-./+=]{16,}")
_ODD_WORD = re.compile(rf"{_ODD}{_WORD}")


def _hides(cell: str, column: re.Pattern, sure: bool) -> bool:
    """Whether a table cell holds the secret its label or column title announces. `sure` = one word is enough;
    otherwise it must look like a password, because the cell may be another title."""
    value = cell.strip()
    if not value or re.match(_SKIP + r"\S", value) is None:
        return False
    if column is _KEY_CELL:
        return bool(_KEY_VALUE.fullmatch(value))
    one_word = not re.search(r"\s", value)
    return (one_word and (sure or bool(_ODD_WORD.fullmatch(value)))) or (sure and bool(_ODD_WORD.search(value)))


def _redact_tables(text: str) -> tuple[str, int]:
    """Secrets in Markdown tables, where no `:` announces them: the cell after "Password", and the column below it."""
    if "|" not in text:
        return text, 0
    lines, count = text.split("\n"), 0
    columns: dict[int, re.Pattern] = {}
    for i, line in enumerate(lines):
        if not _ROW.match(line):
            columns = {}
            continue
        if _RULE.match(line):
            continue
        header = i + 1 < len(lines) and bool(_RULE.match(lines[i + 1]))
        if header:
            columns = {}
        cells = re.split(r"(?<!\\)\|", line)  # the first and last are outside the outer pipes
        hide = {k for k, column in columns.items() if k < len(cells) - 1 and _hides(cells[k], column, sure=k > 1)}
        for k in range(1, len(cells) - 1):
            name = cells[k].replace("\\", "").strip(" \t*_`:\uff1a")
            column = next((c for c in (_PW_CELL, _KEY_CELL) if c.match(name)), None)
            if column is None:
                continue
            hide.discard(k)
            # In the header row the cell after a later title is usually the next title ("Password | Expires").
            if k + 1 < len(cells) - 1 and _hides(cells[k + 1], column, sure=not header or k == 1):
                hide.add(k + 1)
            if header:
                columns[k] = column
        for k in hide:
            cells[k] = re.sub(r"\S.*\S|\S", "[REDACTED]", cells[k], count=1)
        if hide:
            lines[i] = "|".join(cells)
            count += len(hide)
    return "\n".join(lines), count


# ---------------------------------------------------------------- entry points


def redact(text: str, extra_patterns: list[str] | None = None) -> tuple[str, int]:
    text, count = _redact_tables(text)

    def sub(pattern, repl, s, flags=re.S):
        nonlocal count
        new, n = re.subn(pattern, repl, s, flags=flags)
        count += n
        return new

    for pattern, repl in _PATTERNS:
        text = sub(pattern, repl, text)

    def card(m: re.Match) -> str:
        nonlocal count
        if _is_card(m, text):
            count += 1
            return "[REDACTED-CARD]"
        return m.group(0)

    text = _CARD.sub(card, text)
    for pattern in extra_patterns or []:
        text = sub(pattern, "[REDACTED]", text)
    return text, count


def redact_for_copilot(ws: Workspace, text: str) -> str:
    """Mail text for a work file Copilot reads: the built-in patterns plus the user's `privacy.extra_patterns`."""
    return redact(text, ws.cfg("privacy.extra_patterns", []))[0]


def secret_lines(text: str) -> list[int]:
    """Numbers of the lines on which redact() finds something, for `kbmail git check`."""
    hidden, _ = _redact_tables(text)
    found = {n for n, (a, b) in enumerate(zip(text.split("\n"), hidden.split("\n"), strict=True), 1) if a != b}
    starts = [m.start() for pattern, _ in _PATTERNS for m in re.finditer(pattern, hidden, re.S)]
    starts += [m.start() for m in _CARD.finditer(hidden) if _is_card(m, hidden)]
    return sorted(found | {hidden.count("\n", 0, i) + 1 for i in starts})
