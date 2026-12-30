"""Translate Codex rollout records into the same handoff consumed by Claude."""

import json
import os
import re
from pathlib import Path

from .privacy import sanitize
from .source import Event, Session, blocks, records, string


def arguments(value) -> dict:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {"input": value}
    return value if isinstance(value, dict) else {}


class CodexAdapter:
    def locate(self, cwd: Path) -> Path:
        root = Path(os.environ.get("CODEX_HOME") or "~/.codex").expanduser() / "sessions"
        paths = sorted(root.rglob("*.jsonl"), key=lambda p: (p.stat().st_mtime_ns, p.name),
                       reverse=True)
        for path in paths:
            for _, record in records(path):
                if record and record.get("type") == "session_meta":
                    meta = record.get("payload")
                    directory = string(meta.get("cwd")) if isinstance(meta, dict) else None
                    if directory and Path(directory).resolve() == cwd.resolve():
                        return path
                    break
        raise FileNotFoundError(f"No Codex session for {cwd} under {root}")

    def load(self, path: Path) -> Session:
        session = Session([], [], [])
        fallback = []
        for line, record in records(path):
            if not record:
                session.notices.append(f"Unreadable record at line {line}.")
                continue
            data = record.get("payload")
            if not isinstance(data, dict):
                continue
            kind = data.get("type")
            if record.get("type") == "compacted":
                session.active.append(Event(line, None, None, "summary", [],
                                            string(data.get("message")) or "Compaction"))
            if record.get("type") == "event_msg" and kind == "user_message":
                fallback.append(Event(line, None, None, "user", sanitize(blocks(data.get("message")))))
            if record.get("type") != "response_item":
                continue
            role = data.get("role")
            if kind == "message" and role in ("user", "assistant"):
                content = [{"type": "text", "text": part["text"]}
                           for part in blocks(data.get("content"))
                           if isinstance(part.get("text"), str)]
                if role == "user" and content and content[0]["text"].startswith(
                    ("<environment_context>", "# AGENTS.md instructions")
                ):
                    continue
            elif kind in ("function_call", "custom_tool_call"):
                role = "assistant"
                name = data.get("name")
                args = arguments(data.get("arguments", data.get("input")))
                if name in ("exec_command", "shell_command", "shell"):
                    name = "Shell"
                    command = args.get("cmd", args.get("command"))
                    if isinstance(command, list):
                        command = " ".join(map(str, command))
                    args["command"] = command
                content = [{"type": "tool_use", "name": name, "id": data.get("call_id"),
                            "input": args}]
            elif kind in ("function_call_output", "custom_tool_call_output"):
                role = "user"
                output = data.get("output")
                result = {"type": "tool_result", "tool_use_id": data.get("call_id"),
                          "content": output}
                if isinstance(output, str):
                    exit_match = re.search(r"Process exited with code (-?\d+)", output)
                    if exit_match:
                        result["exit_code"] = int(exit_match[1])
                    if "Process running with session ID" in output:
                        result["content"] = "Running in background\n" + output
                content = [result]
            else:
                continue
            session.active.append(Event(line, None, None, role, sanitize(content)))
        if fallback and not any(event.role == "user" and any(block["type"] == "text"
                                for block in event.blocks) for event in session.active):
            session.active.extend(fallback)
            session.active.sort(key=lambda event: event.line)
        return session
