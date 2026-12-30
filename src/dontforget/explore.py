"""Small, pageable views over local project files. No persistent index."""

import json
import os
import re
import subprocess
from collections import defaultdict
from itertools import islice
from pathlib import Path

from .digest import Entry, as_text, ledger, preview
from .privacy import redact, sanitize
from .source import ClaudeCodeAdapter, Session, blocks, records, string


def files(root: Path):
    """List regular files only. Never follow links out of a project."""
    def fail(error):
        raise error

    for directory, folders, names in os.walk(root, onerror=fail):
        base = Path(directory)
        folders[:] = sorted(name for name in folders if not (base / name).is_symlink())
        for name in sorted(names):
            path = base / name
            if not path.is_symlink() and path.is_file():
                yield path


def kind(path: Path) -> str:
    if "tool-results" in path.parts:
        return "output"
    if path.suffix == ".jsonl":
        return "worker" if "subagents" in path.parts else "log"
    return "artifact"


def catalog(root: Path):
    for path in files(root):
        try:
            size = path.stat().st_size
        except OSError as error:
            yield f"Unavailable {path}: {error}"
            continue
        yield f"{kind(path)}  {size} bytes  {path}"


def page(rows, offset: int, limit: int):
    for index, row in enumerate(islice(rows, offset, offset + limit + 1)):
        if index == limit:
            print(f"More results available with --offset {offset + limit}")
            break
        print(redact(row))


def text_lines(path: Path, start=1, end=None):
    """Track private-key boundaries even when the selection starts inside one."""
    with path.open(encoding="utf-8", errors="replace") as stream:
        private = False
        for line, value in enumerate(stream, 1):
            if "\0" in value:
                raise ValueError(f"Binary file, inspect locally: {path}")
            if re.search(r"-----BEGIN [^-]*PRIVATE KEY-----", value):
                private = True
            if line >= start:
                yield line, "[REDACTED]" if private else redact(value.rstrip("\r\n"))
            if re.search(r"-----END [^-]*PRIVATE KEY-----", value):
                private = False
            if line == end:
                break


def describe(record: dict) -> str:
    message = record.get("message") or record.get("payload")
    content = blocks(message.get("content")) if isinstance(message, dict) else []
    parts = []
    for block in content:
        args = block.get("input")
        if block.get("type") == "tool_use" and isinstance(args, dict):
            detail = args.get("file_path") or args.get("command") or args.get("description")
            parts.append(f"{block.get('name')} {detail or ''} ({block.get('id')})")
        elif block.get("type") == "tool_result":
            state = "error" if block.get("is_error") else "result"
            parts.append(f"{state} ({block.get('tool_use_id')})")
        elif isinstance(block.get("text"), str):
            parts.append(block["text"])
    role = record.get("type", "unknown")
    if record.get("isSidechain"):
        role = f"worker {record.get('agentId', '?')} {role}"
    return preview(f"{role} {' '.join(parts) or record.get('summary', '')}", 130)


def tree(path: Path, start: int | None, forks: bool = False):
    """Display every physical line once, including disconnected nodes and cycles."""
    nodes = {}
    rows = {}
    for line, record in records(path):
        if record is None:
            rows[line] = (None, "unreadable record")
            continue
        node = string(record.get("uuid"))
        if node:
            nodes[node] = line
        parent = string(record.get("parentUuid")) or string(record.get("logicalParentUuid"))
        rows[line] = (parent, describe(sanitize(record)))
    children = defaultdict(list)
    for line, (parent, _) in rows.items():
        children[nodes.get(parent)].append(line)
    if start is not None and start not in rows:
        raise ValueError(f"No line {start}")
    visited = set()
    roots = [start] if start else children[None] + list(rows)
    for root in roots:
        stack = [(root, 0)]
        while stack:
            line, depth = stack.pop()
            if line in visited:
                continue
            visited.add(line)
            parent, label = rows[line]
            previous = nodes.get(parent, "missing" if parent else "root")
            indent = "  " * min(depth, 6)
            if forks:
                if len(children[line]) > 1:
                    paths = ", ".join(f"L{child}" for child in children[line])
                    yield f"L{line} -> {paths}  {label}"
            else:
                yield f"{indent}L{line} <- {previous}  {label}"
            stack.extend((child, depth + 1) for child in reversed(children[line]))


def changed_paths(cwd: Path) -> list[str]:
    """Include staged, unstaged, untracked and both sides of renamed paths."""
    try:
        result = subprocess.run(
            ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "status",
             "--porcelain=v1", "-z", "--untracked-files=all"],
            cwd=cwd, capture_output=True, text=True, errors="replace", timeout=10,
        )
    except subprocess.TimeoutExpired as error:
        raise ValueError("Git status timed out") from error
    if result.returncode:
        raise ValueError(result.stderr.strip())
    names = []
    rows = iter(result.stdout.split("\0"))
    for row in rows:
        if row:
            names.append(row[3:])
            if "R" in row[:2] or "C" in row[:2]:
                names.append(next(rows))
    return names


def search(root: Path, queries: list[str]):
    """Search sanitized records and report the closest preceding prompt on that path."""
    if not queries:
        yield "No changed paths."
        return
    pattern = re.compile("|".join(re.escape(query) for query in queries), re.I)
    for path in files(root):
        try:
            if path.suffix != ".jsonl":
                for line, text in text_lines(path):
                    if pattern.search(text):
                        yield f"{path}:{line}  {preview(text)}"
                continue
            prompts = {}
            for line, record in records(path):
                if record is None:
                    yield f"{path}:{line}  unreadable record"
                    continue
                clean = sanitize(record)
                prompt = prompts.get(string(record.get("parentUuid")))
                message = clean.get("message")
                internal = clean.get("isMeta") or clean.get("isCompactSummary") or clean.get("isSynthetic")
                if isinstance(message, dict) and clean.get("type") == "user" and not internal:
                    content = blocks(message.get("content"))
                    if as_text(content) and not any(b.get("type") == "tool_result" for b in content):
                        prompt = line
                node = string(record.get("uuid"))
                if node:
                    prompts[node] = prompt
                match = pattern.search(json.dumps(clean, ensure_ascii=False))
                if match:
                    context = f" (prompt L{prompt})" if prompt else ""
                    yield f"{path}:{line}{context}  {preview(match[0])} | {describe(clean)}"
        except (ValueError, OSError) as error:
            yield f"Skipped {path}: {error}"


def worker_summary(label: str, worker: Session, link: int | None = None) -> Entry:
    entries = ledger(worker, None)
    alerts = [entry for entry in entries if entry.section in
              ("Pending tools", "Background work", "Command evidence", "Transcript notices")]
    details = alerts or [entry for entry in entries if entry.section in
                         ("Assistant updates", "File ledger", "User prompts")][-1:]
    summary = f"{label} | {len(worker.active)} selected, {len(worker.abandoned)} other records"
    if link:
        summary += f" | main result L{link}"
    if alerts:
        summary += f" | {len(alerts)} items to check"
    for entry in details[:2]:
        summary += f" | {entry.section} {preview(entry.text, 120)}"
    return Entry("Workers", redact(summary), 0 if alerts else 2)


def project_entries(path: Path, session: Session, adapter: ClaudeCodeAdapter) -> list[Entry]:
    """Only read workers belonging to this session. Other logs are opened on demand."""
    entries = []
    for worker_id, group in session.workers.items():
        entries.append(worker_summary(f"inline {worker_id}", group, session.links.get(worker_id)))
    sidecar = path.with_suffix("")
    outputs = 0
    if sidecar.is_dir() and not sidecar.is_symlink():
        for file in files(sidecar):
            if kind(file) != "worker":
                outputs += 1
                continue
            label = str(file.relative_to(path.parent))
            link = session.links.get(file.stem.removeprefix("agent-"))
            try:
                entries.append(worker_summary(label, adapter.load(file), link))
            except OSError as error:
                entries.append(Entry("Workers", redact(f"{label} unavailable: {error}"), 0))
    others = [file for file in path.parent.glob("*.jsonl")
              if file != path and not file.is_symlink() and file.is_file()]
    summary = (f"{len(others)} other top-level logs, {len(entries)} workers, "
               f"{outputs} other session files. DIR = {path.parent}")
    guide = (f"{summary}\ndontforget index --project DIR | dontforget tree FILE [--forks | --from-line N] "
             "| dontforget search --changed | dontforget search TEXT | dontforget show FILE --line N")
    return [Entry("Explore", redact(guide), 0, "dontforget index | dontforget tree FILE"), *entries]
