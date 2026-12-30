"""Source adapter contract and Claude Code JSONL reader."""

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator, Protocol

from .privacy import sanitize


@dataclass
class Event:
    line: int
    node: str | None
    parent: str | None
    role: str
    blocks: list[dict]
    summary: str | None = None
    result_metadata: dict | None = None


@dataclass
class Session:
    active: list[Event]
    abandoned: list[Event]
    notices: list[str]
    workers: dict[str, "Session"] = field(default_factory=dict)
    links: dict[str, int] = field(default_factory=dict)


class SourceAdapter(Protocol):
    """Translate source records to chronological, line-indexed events."""

    def locate(self, cwd: Path) -> Path: ...
    def load(self, path: Path) -> Session: ...


def records(path: Path, start: int = 1, end: int | None = None) -> Iterator[tuple[int, dict | None]]:
    with path.open(encoding="utf-8", errors="replace") as transcript:
        for line, text in enumerate(transcript, 1):
            if line >= start:
                try:
                    record = json.loads(text)
                except (ValueError, RecursionError):
                    record = None
                yield line, record if isinstance(record, dict) else None
            if line == end:
                break


def string(value) -> str | None:
    return value if isinstance(value, str) and value else None


def blocks(value) -> list[dict]:
    if isinstance(value, str):
        return [{"type": "text", "text": value}]
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    return []


class ClaudeCodeAdapter:
    def project(self, cwd: Path) -> Path:
        config = Path(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude").expanduser()
        return config / "projects" / str(cwd.resolve()).replace("/", "-")

    def locate(self, cwd: Path) -> Path:
        project = self.project(cwd)
        candidates = [path for path in project.glob("*.jsonl") if path.is_file() and not path.is_symlink()]
        if not candidates:
            raise FileNotFoundError(f"No top-level Claude Code sessions in {project}")
        return max(candidates, key=lambda path: (path.stat().st_mtime_ns, path.name)).resolve()

    def load(self, path: Path) -> Session:
        worker_file = "subagents" in path.parts
        workers = {}
        links = {}
        events = []
        summaries = []
        notices = []
        invalid = []
        for line, record in records(path):
            if record is None:
                invalid.append(line)
                continue
            worker = string(record.get("agentId")) or "unknown"
            inline = record.get("isSidechain") and not worker_file
            role = record.get("type")
            node = string(record.get("uuid"))
            parent = string(record.get("parentUuid"))
            if record.get("subtype") == "compact_boundary" and parent is None:
                parent = string(record.get("logicalParentUuid"))
            summary = None
            if role == "summary" or record.get("subtype") == "compact_boundary":
                summary = string(record.get("summary")) or string(record.get("content"))
                if not inline:
                    summaries.append(Event(line, None, string(record.get("leafUuid")), "summary", [],
                                           summary or "Compaction boundary"))
            if role == "user" and record.get("isCompactSummary"):
                role = "summary"
                message = record.get("message")
                if isinstance(message, dict):
                    summary = "\n".join(
                        item["text"] for item in blocks(message.get("content"))
                        if item.get("type") == "text" and isinstance(item.get("text"), str)
                    )
            if role == "user" and (record.get("isMeta") or record.get("isSynthetic")):
                role = "internal"
            message = record.get("message")
            content = blocks(message.get("content")) if isinstance(message, dict) else []
            metadata = record.get("toolUseResult")
            if isinstance(metadata, dict) and string(metadata.get("agentId")):
                links[metadata["agentId"]] = line
            if role in ("user", "internal") and any(
                isinstance(item.get("text"), str) and item["text"].lstrip().startswith("<task-notification>")
                for item in content
            ):
                role = "notification"
            if not node and role not in ("user", "assistant", "notification") and not record.get("isCompactSummary"):
                continue
            if role in ("user", "assistant") and not content:
                notices.append(f"No recognized message content at line {line}.")
            for item in content:
                if item.get("type") not in ("text", "thinking", "redacted_thinking", "tool_result", "tool_use"):
                    notices.append(f"Additional content at line {line}. Inspect with dontforget show.")
                    break
            target = workers.setdefault(worker, []) if inline else events
            target.append(Event(line, node, parent, role if isinstance(role, str) else "",
                                sanitize(content), summary,
                                sanitize(metadata) if isinstance(metadata, dict) else None))

        if invalid:
            notices.append(f"{len(invalid)} unreadable record(s), first at line {invalid[0]}.")

        session = reconstruct(events, summaries, notices)
        session.workers = {key: reconstruct(group, [], []) for key, group in workers.items()}
        session.links = links
        return session


def reconstruct(events: list[Event], summaries: list[Event], notices: list[str]) -> Session:
    by_node = {}
    for event in events:
        if event.node:
            if event.node in by_node:
                notices.append(f"Repeated record ID at line {event.line}. Check the tree.")
            by_node[event.node] = event
    leaf = next((event for event in reversed(events) if event.node and
                 event.role in ("user", "assistant", "summary", "notification", "internal")), None)
    if leaf is None:
        active = events
    else:
        active = []
        visited = set()
        current = leaf
        while current is not None and current.node not in visited:
            active.append(current)
            visited.add(current.node)
            if current.parent and current.parent not in by_node:
                notices.append(f"Missing parent at line {current.line}. Earlier ancestry is unavailable.")
            current = by_node.get(current.parent)
        if current is not None:
            notices.append(f"Parent cycle at line {current.line}.")
        active.reverse()
        active.extend(event for event in events if not event.node and event.role == "notification")
        if any(event.node is None and event.role in ("user", "assistant") for event in events):
            notices.append("Unlinked conversation records appear in the off-branch index.")
    active_lines = {event.line for event in active}
    active_nodes = {event.node for event in active}
    abandoned = [event for event in events if event.line not in active_lines]
    active.extend(event for event in summaries if event.parent is None or event.parent in active_nodes)
    return Session(active, abandoned, notices)
