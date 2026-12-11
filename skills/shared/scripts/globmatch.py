#!/usr/bin/env python3
"""Shared glob matching with the exact semantics frozen at process_check.

Spec-tree projections (spec_tree.py), the strict declared-scope check
(process_check.py) and any future consumer must agree on one glob language;
this module is that single definition.  Moved verbatim from process_check.py
so matching at split time cannot drift from matching at implementation time.
"""
from __future__ import annotations

import functools
import re
from typing import Iterable, Optional

_MULTI_STAR_RE = re.compile(r"\*{3,}")
_MULTI_DOUBLESTAR_DIR_RE = re.compile(r"(?:^|(?<=/))(?:\*\*/){2,}")
_TRAILING_DOUBLESTAR_RE = re.compile(r"(?:^|(?<=/))(?:\*\*/)+\*\*\Z")
_CC_SPECIAL = set(r"\[]^-&~|")


def _escape_cc(char: str) -> str:
    return ("\\" + char) if char in _CC_SPECIAL else char


def _translate_char_class(raw_class: str, negated: bool) -> str:
    """Translate a POSIX glob [...] / [!...] body into a regex that never matches '/'."""
    parts = []
    k = 0
    length = len(raw_class)
    while k < length:
        if k + 2 < length and raw_class[k + 1] == "-":
            lo, hi = raw_class[k], raw_class[k + 2]
            if ord(lo) <= ord(hi):
                parts.append(_escape_cc(lo) + "-" + _escape_cc(hi))
            k += 3
            continue
        parts.append(_escape_cc(raw_class[k]))
        k += 1
    body = "".join(parts)
    if negated:
        return "[^/" + body + "]"
    if not body:
        # Empty / inverted positive character class matches nothing.
        return "(?!.)"
    return "(?!/)" + "[" + body + "]"


def _normalize_glob(pattern: str) -> str:
    """Collapse consecutive redundant '**/' and '**' segments to prevent ReDoS."""
    normalized = _MULTI_STAR_RE.sub("**", pattern)
    normalized = _MULTI_DOUBLESTAR_DIR_RE.sub("**/", normalized)
    normalized = _TRAILING_DOUBLESTAR_RE.sub("**", normalized)
    return normalized


@functools.lru_cache(maxsize=1024)
def glob_to_regex(pattern: str) -> re.Pattern:
    normalized = _normalize_glob(pattern)
    index, length, out = 0, len(normalized), []
    while index < length:
        char = normalized[index]
        if normalized.startswith("**/", index):
            out.append("(?:.*/)?")
            index += 3
        elif normalized.startswith("**", index):
            out.append(".*")
            index += 2
        elif char == "*":
            out.append("[^/]*")
            index += 1
        elif char == "?":
            out.append("[^/]")
            index += 1
        elif char == "[":
            j = index + 1
            negated = False
            if j < length and normalized[j] in ("!", "^"):
                negated = True
                j += 1
            start = j
            if j < length and normalized[j] == "]":
                j += 1
            while j < length and normalized[j] != "]":
                j += 1
            if j >= length:
                out.append(re.escape("["))
                index += 1
            else:
                out.append(_translate_char_class(normalized[start:j], negated))
                index = j + 1
        else:
            out.append(re.escape(char))
            index += 1
    return re.compile("".join(out) + r"\Z")


def match_any(path: str, patterns: Optional[Iterable[str]]) -> Optional[str]:
    for pattern in patterns or []:
        pattern = str(pattern).strip()
        if not pattern:
            continue
        if glob_to_regex(pattern).match(path) or (pattern.endswith("/") and path.startswith(pattern)):
            return pattern
    return None


def is_concrete_path(pattern: str) -> bool:
    """True when a declared-scope entry names one exact path, not a glob."""
    value = str(pattern).strip()
    return bool(value) and not any(char in value for char in "*?[") and not value.endswith("/")
