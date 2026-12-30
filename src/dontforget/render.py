"""Apply the character ceiling to the serialized handoff."""

import json
from collections import defaultdict
from pathlib import Path

from .digest import Entry
from .privacy import redact


def render(path: Path, entries: list[Entry], output_format: str, budget: int | None) -> str:
    source = redact(str(path))
    if budget is None:
        # Allocate more room to sessions with more actionable evidence.
        pinned = sum(min(len(entry.text), 2500) + 60 for entry in entries if entry.priority == 0)
        budget = min(16000, 3200 + pinned)
    # Remove low-priority history before replacing pinned evidence with pointers.
    changes = []
    for priority in (4, 3, 2, 1, 0):
        group = [index for index, entry in enumerate(entries) if entry.priority == priority]
        if priority == 0:
            keep = {"Pending tools": 3, "User prompts": 2, "Explore": 1}
            group.sort(key=lambda index: keep.get(entries[index].section, 0))
        # Shrink the largest entries first within a priority tier.
        for index in sorted(group, key=lambda i: len(entries[i].text), reverse=True):
            entry = entries[index]
            if entry.stub and len(entry.stub) < len(entry.text):
                changes.append((index, entry.stub))
        changes.extend((index, "") for index in group)

    def serialize(count: int) -> str:
        replacements = dict(changes[:count])
        sections = defaultdict(list)
        dropped = []
        for index, entry in enumerate(entries):
            value = replacements.get(index, entry.text)
            if not value:
                dropped.append(entry)
            elif output_format == "json":
                sections[entry.section].append({"line": entry.line, "text": value})
            else:
                sections[entry.section].append(value)
        notice = ""
        if dropped:
            lines = [entry.line for entry in dropped if entry.line is not None]
            notice = f"Budget omitted {len(dropped)} items. dontforget tree FILE."
            if lines:
                notice += f" Inspect source lines {min(lines)}–{max(lines)}."
            if any(entry.section == "Workers" for entry in dropped):
                notice += " Workers omitted. Use dontforget index."
            if any(entry.section == "Live Git" for entry in dropped):
                notice += " Rerun git status --short and git diff --stat."
        if output_format == "json":
            result = {"session": source, "sections": sections}
            if notice:
                result["omissions"] = notice
            return json.dumps(result, ensure_ascii=False, separators=(",", ":")) + "\n"
        parts = [f"# Session handoff\n\nSession: {source}"]
        parts.extend(f"## {heading}\n\n" + "\n\n".join(items)
                     for heading, items in sections.items())
        if notice:
            parts.append(notice)
        return "\n\n".join(parts) + "\n"

    full = serialize(0)
    if len(full) <= budget:
        return full
    last = serialize(len(changes))
    if len(last) > budget:
        message = "Budget too small for handoff. Increase --max-chars."
        fallback = json.dumps({"omissions": message}) if output_format == "json" else message
        if len(fallback) > budget:
            raise ValueError(message)
        return fallback
    lo, hi = 1, len(changes)
    while lo < hi:
        middle = (lo + hi) // 2
        if len(serialize(middle)) <= budget:
            hi = middle
        else:
            lo = middle + 1
    return serialize(lo)
