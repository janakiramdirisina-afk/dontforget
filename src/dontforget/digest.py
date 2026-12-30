"""Build a prioritized workspace and conversation ledger."""

import json
import os
import re
import subprocess
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from .privacy import redact
from .source import Session, blocks

TEST = re.compile(
    r"\b(?:tests?\.(?:py|sh)|test[-_]\w+|tox|nox|pytest|py\.test|unittest|vitest|jest|rspec|ctest|"
    r"(?:npm|pnpm|yarn|bun|cargo|go|dotnet|uv|mix|swift)\s+(?:run\s+)?test|"
    r"make\s+(?:\S+\s+)*test|mvn\s+(?:\S+\s+)*test|gradle\s+test)\b",
    re.I,
)
EXIT = re.compile(r"\bexit(?:ed with)?(?:\s+(?:code|status))?\s*[:=]?\s*(-?\d+)\b", re.I)
EXIT_HEADER = re.compile(r"^\s*(?:command )?exit(?:ed with)?\s+(?:code|status)\s*[:=]?\s*(-?\d+)\b", re.I)
DIAGNOSTIC = re.compile(
    r"assert|exception|traceback|\b\w*error\b|\bFAIL(?:ED|URE)?\b|panic:", re.I
)
FILE_TOOLS = {"Read": "read", "Edit": "modified", "MultiEdit": "modified",
              "NotebookEdit": "modified", "Write": "modified"}
SHELL_TOOLS = {"Bash", "Shell", "Terminal"}


def as_text(value) -> str:
    if isinstance(value, str):
        return value
    return "\n".join(
        block["text"] for block in blocks(value)
        if block.get("type") == "text" and isinstance(block.get("text"), str)
    )


def preview(text: str, limit: int = 100) -> str:
    flat = " ".join(text.split()).replace("|", "¦")
    return flat[:limit] + ("…" if len(flat) > limit else "")


@dataclass
class Entry:
    section: str
    text: str
    priority: int
    stub: str = ""
    line: int | None = None


def pointer(line: int, tool: str, status: str, summary: str, omitted: int) -> str:
    return f"[line {line} | {preview(tool, 40)} | {status} | {preview(summary)} | {omitted} chars omitted]"


def evidence(output: str) -> tuple[str, int]:
    lines = output.splitlines(keepends=True)
    tail = max(0, len(lines) - 15)
    kept = [line for index, line in enumerate(lines) if index >= tail or DIAGNOSTIC.search(line)]
    return "".join(kept).rstrip("\r\n"), sum(map(len, lines)) - sum(map(len, kept))


def git_entries(cwd: Path) -> list[Entry]:
    entries = []
    for name, arguments in (("git status --short", ["status", "--short", "--untracked-files=all"]),
                            ("git diff --stat", ["diff", "--stat"]),
                            ("git diff --cached --stat", ["diff", "--cached", "--stat"])):
        try:
            result = subprocess.run(
                ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", *arguments],
                cwd=cwd, capture_output=True, text=True, errors="replace", timeout=5,
                env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
            )
        except (OSError, subprocess.TimeoutExpired):
            entries.append(Entry("Live Git", f"{name} unavailable", 0))
            continue
        if result.returncode:
            if "not a git repository" in result.stderr.lower():
                break
            entries.append(Entry("Live Git", f"{name} failed ({result.returncode}).", 0))
            continue
        output = redact(result.stdout.rstrip()) or "(empty)"
        entries.append(Entry("Live Git", f"{name}\n{output}", 0,
                             f"{name} | rerun in the workspace | {len(output)} chars omitted"))
    return entries


def ledger(session: Session, cwd: Path | None) -> list[Entry]:
    entries = defaultdict(list)
    humans = []
    replies = []
    summaries = []
    calls = {}
    results = {}
    historical = []
    files = {}
    tests = []

    for event in session.active:
        if event.role == "notification":
            entries["Background work"].append(Entry(
                "Background work", f"[line {event.line}] {preview(as_text(event.blocks), 240)}",
                0, line=event.line))
        if event.summary:
            summaries.append((event.line, redact(event.summary)))
        has_results = any(block.get("type") == "tool_result" for block in event.blocks)
        if event.role == "user" and not has_results:
            text = as_text(event.blocks)
            if text:
                humans.append((event.line, text))
        for block in event.blocks:
            kind = block.get("type")
            if kind == "tool_use" and event.role == "assistant":
                call_id = block.get("id")
                calls[call_id if isinstance(call_id, str) else (event.line, len(calls))] = (event.line, block)
            elif kind == "tool_result" and isinstance(block.get("tool_use_id"), str):
                results[block["tool_use_id"]] = (event.line, block, event.result_metadata or {})
            elif kind == "text" and event.role == "assistant" and isinstance(block.get("text"), str):
                replies.append((event.line, block["text"]))

    for call_id, (line, block) in calls.items():
        tool = block.get("name")
        tool = tool if isinstance(tool, str) else "unknown tool"
        args = block.get("input")
        args = args if isinstance(args, dict) else {}
        detail = json.dumps(args, ensure_ascii=False)
        command = args.get("command")
        command = command if isinstance(command, str) else detail
        label = command if tool in SHELL_TOOLS else detail
        if tool in ("Agent", "Task"):
            label = str(args.get("description") or args.get("prompt") or detail)
        if call_id not in results:
            stub = pointer(line, tool, "pending", label, len(detail))
            entries["Pending tools"].append(Entry(
                "Pending tools", f"[line {line}] {tool} pending\n{detail}", 0, stub, line))
            continue

        result_line, result, meta = results.pop(call_id)
        output = as_text(result.get("content"))
        if tool in SHELL_TOOLS and not output:
            output = "\n".join(as_text(meta.get(key)) for key in ("stdout", "stderr")).strip("\n")
        exit_code = next(
            (meta_or_block[key] for meta_or_block in (result, meta)
             for key in ("exitCode", "exit_code", "returncode", "statusCode")
             if isinstance(meta_or_block.get(key), int) and not isinstance(meta_or_block[key], bool)),
            None,
        )
        if exit_code is None and tool in SHELL_TOOLS:
            match = EXIT_HEADER.match(output)
            if match is None and (result.get("is_error") or meta.get("interrupted")):
                match = EXIT.search(output)
            exit_code = int(match[1]) if match else None
        failed = bool(result.get("is_error") or meta.get("interrupted") or exit_code)
        status = f"exit {exit_code}" if exit_code is not None else ("failed" if failed else "completed")
        if meta.get("interrupted"):
            status += ", interrupted"
        job = meta.get("backgroundTaskId") or meta.get("background_task_id")
        launch = tool in SHELL_TOOLS or tool in ("Agent", "Task")
        if launch and not failed and (args.get("run_in_background") or job or
                                      re.search(r"running in (?:the )?background", output, re.I)):
            status = "background launch, verify current state"
            entries["Background work"].append(Entry(
                "Background work", f"[lines {line}, {result_line}] {preview(label)} "
                f"({status}, ID {job or 'unknown'}) {preview(output)}", 0, line=result_line))
            continue
        path = args.get("file_path") or args.get("notebook_path") or args.get("path")
        if not failed and tool in FILE_TOOLS and isinstance(path, str):
            action = FILE_TOOLS[tool]
            if tool == "Write" and (meta.get("type") in ("create", "created") or
                                    output.startswith(("File created", "Created file"))):
                action = "created"
            files.setdefault((path, action), line)
        omitted = len(output) or len(json.dumps(result, ensure_ascii=False))
        stub = pointer(result_line, tool, status, f"call line {line}: {label}", omitted)
        history_entry = Entry("Earlier events", stub, 4, line=result_line)
        if failed or (tool in SHELL_TOOLS and TEST.search(command)):
            selected, skipped = evidence(output)
            exit_label = status
            if tool in SHELL_TOOLS and exit_code is None:
                exit_label += ", exit code unavailable"
            if tool not in SHELL_TOOLS:
                command = f"{tool} {preview(label)}"
            body = f"[lines {line}, {result_line}] {command}\n{exit_label}"
            if selected:
                body += "\n" + selected
            if skipped:
                body += "\n" + pointer(result_line, tool, status, "more command output", skipped)
            command_entry = Entry("Command evidence", body, 0, stub, result_line)
            if failed:
                entries["Command evidence"].append(command_entry)
            if tool in SHELL_TOOLS and TEST.search(command):
                tests.append((result_line, command_entry, history_entry, failed))
        else:
            historical.append(history_entry)

    if tests:
        newest = max(tests, key=lambda item: item[0])
        for test in tests:
            if test is not newest and not test[3]:
                historical.append(test[2])
        latest_test = newest[1]
        latest_test.text = "Most recent test\n" + latest_test.text
        if not newest[3]:
            entries["Command evidence"].append(latest_test)

    for _result_id, (line, result, _meta) in results.items():
        output = as_text(result.get("content"))
        historical.append(Entry("Earlier events", pointer(
            line, "tool result", "unmatched", "call unavailable", len(output)), 4, line=line))

    def add_turns(turns, section, pinned, priority):
        for index, (line, text) in enumerate(turns):
            stub = pointer(line, section, "excerpt", text, len(text))
            if index in pinned:
                entries[section].append(Entry(section, f"[line {line}]\n{text}", priority, stub, line))
            else:
                historical.append(Entry("Earlier events", stub, 4, line=line))

    add_turns(humans, "User prompts", {0, *range(max(0, len(humans) - 3), len(humans))}, 0)
    add_turns(replies, "Assistant updates", set(range(max(0, len(replies) - 3), len(replies))), 2)
    if summaries:
        line, summary = max(summaries)
        entries["Compaction"].append(Entry(
            "Compaction", f"[line {line}]\n{summary}", 1,
            pointer(line, "compaction", "excerpt", summary, len(summary)), line))

    order = ("Pending tools", "Background work", "User prompts", "File ledger", "Live Git", "Command evidence",
             "Transcript notices", "Compaction", "Assistant updates", "Off-branch records",
             "Earlier events")
    for (path, action), line in files.items():
        entries["File ledger"].append(Entry("File ledger", f"{action} {path} [line {line}]", 0, line=line))
    if cwd is not None:
        entries["Live Git"] = git_entries(cwd)
    for notice in session.notices:
        entries["Transcript notices"].append(Entry("Transcript notices", notice, 1))
    off_branch = sorted(
        (event for event in session.abandoned if event.role in ("user", "assistant", "summary")),
        key=lambda event: event.line,
    )
    if off_branch:
        lines = [event.line for event in off_branch]
        active_nodes = {event.node for event in session.active if event.node}
        starts = [event.line for event in session.abandoned if event.parent in active_nodes]
        locations = ", ".join(map(str, starts[:5]))
        hint = f" Branch starts at {locations}. Use dontforget tree FILE --forks." if starts else ""
        entries["Off-branch records"].append(Entry(
            "Off-branch records", f"{len(lines)} record(s) across lines {lines[0]}–{lines[-1]}.{hint}", 3,
            line=lines[-1]))
        for event in off_branch[-2:]:
            details = []
            for block in event.blocks:
                if block.get("type") == "tool_use":
                    args = block.get("input")
                    args = args if isinstance(args, dict) else {}
                    detail = args.get("command") or args.get("file_path") or args.get("notebook_path")
                    details.append(f"{block.get('name', 'tool')} {detail or ''}".rstrip())
                elif block.get("type") == "tool_result":
                    outcome = "failed result" if block.get("is_error") else "tool result"
                    details.append(f"{outcome}: {as_text(block.get('content'))}")
            description = ", ".join(details) or as_text(event.blocks) or event.role
            entries["Off-branch records"].append(Entry(
                "Off-branch records", pointer(event.line, event.role, "off branch",
                                              description, len(json.dumps(event.blocks, ensure_ascii=False))),
                3, line=event.line))
    entries["Earlier events"] = sorted(historical, key=lambda entry: entry.line)
    return [entry for section in order for entry in entries[section]]
