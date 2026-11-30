"""Helpers for open-vocabulary object search ("find my keys").

Pure text utilities with no heavy dependencies so they can be unit tested
without YOLO, torch or a camera.
"""

from __future__ import annotations

import re

MAX_TARGET_WORDS = 4

_ARTICLES = r"(?:my|the|a|an|any|some|that|this|our|your)"

_PATTERNS = (
    re.compile(
        rf"^(?:please\s+)?(?:(?:can|could|will)\s+you\s+)?"
        rf"(?:find|look\s+for|search\s+for|locate|spot)\s+(?:me\s+)?"
        rf"(?:{_ARTICLES}\s+)?(?P<target>.+)$"
    ),
    re.compile(
        rf"^(?:please\s+)?where\s+(?:is|are)\s+"
        rf"(?:{_ARTICLES}\s+)(?P<target>.+)$"
    ),
    re.compile(
        rf"^(?:please\s+)?(?:do|can)\s+you\s+see\s+"
        rf"(?:{_ARTICLES}\s+)(?P<target>.+)$"
    ),
)

_TRAILING_NOISE = re.compile(
    r"\s+(?:please|for me|in front of me|in front of you|here|around me|"
    r"in the room|in this room|nearby|right now)$"
)

# Targets that are not objects (so "find out ..." is not an object search).
_REJECT_FIRST_WORDS = {
    "out", "me", "you", "it", "something", "anything", "everything",
    "what", "who", "how", "why", "when", "where", "memory", "history",
}


def extract_search_target(command: str) -> str | None:
    """Return the object name from a search request, or None.

    >>> extract_search_target("find my water bottle")
    'water bottle'
    """
    text = re.sub(r"[^a-z0-9' ]+", " ", str(command or "").lower())
    text = re.sub(r"\s+", " ", text).strip()

    for pattern in _PATTERNS:
        match = pattern.match(text)
        if not match:
            continue

        target = match.group("target").strip()
        # Strip trailing filler repeatedly ("... here please").
        previous = None
        while previous != target:
            previous = target
            target = _TRAILING_NOISE.sub("", target).strip()

        words = target.split()
        if not words or len(words) > MAX_TARGET_WORDS:
            return None
        if words[0] in _REJECT_FIRST_WORDS:
            return None
        return target

    return None


def parse_vocabulary(raw: str) -> list[str]:
    """Parse a comma-separated list of object names, de-duplicated."""
    seen: list[str] = []
    for item in str(raw or "").split(","):
        name = item.strip().lower()
        if name and name not in seen:
            seen.append(name)
    return seen
