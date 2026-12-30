import json
import os
import subprocess

import pytest

from dontforget.cli import main
from dontforget.source import ClaudeCodeAdapter


def event(role, node, parent, content, **extra):
    return {"type": role, "uuid": node, "parentUuid": parent,
            "message": {"content": content}, **extra}


def call(name, call_id, **args):
    return {"type": "tool_use", "name": name, "id": call_id, "input": args}


def result(call_id, content, **extra):
    return {"type": "tool_result", "tool_use_id": call_id, "content": content, **extra}


def text(value):
    return {"type": "text", "text": value}


@pytest.fixture
def transcript(tmp_path):
    def write(*events):
        path = tmp_path / "session.jsonl"
        path.write_text("".join(json.dumps(item) + "\n" for item in events), encoding="utf-8")
        return path

    return write


def digest(path, capsys, *args):
    assert main(["digest", "--cwd", str(path.parent), "--session", str(path), *args]) == 0
    return capsys.readouterr().out


def test_active_rewind_pending_and_tool_result_disambiguation(transcript, capsys):
    path = transcript(
        event("user", "a", None, "Keep the public API.\nExactly as written."),
        event("assistant", "b", "a", [call("Read", "read", file_path="src/a.py")]),
        event("user", "c", "b", [result("read", "FULL FILE SNAPSHOT"), text("tool metadata")]),
        event("assistant", "d", "c", [call("Bash", "pending", command="make check")]),
        event("user", "e", "d", [result("pending", "result from abandoned branch")]),
        event("assistant", "f", "e", "Abandoned detail " * 80),
        event("user", "g", "d", [text("New direction"), text("Use the existing helper.")]),
        event("assistant", "h", "g", "Continuing after rewind"),
        event("user", "sidecar", "h", "Sidechain detail", isSidechain=True),
        {"type": "file-history-snapshot", "uuid": "later", "parentUuid": "sidecar"},
    )
    output = json.loads(digest(path, capsys, "--format", "json"))
    sections = output["sections"]
    assert next(iter(sections)) == "Pending tools"
    assert "make check" in sections["Pending tools"][0]["text"]
    assert [entry["text"] for entry in sections["User prompts"]] == [
        "[line 1]\nKeep the public API.\nExactly as written.",
        "[line 7]\nNew direction\nUse the existing helper.",
    ]
    assert sections["File ledger"][0]["text"] == "read src/a.py [line 2]"
    assert len(sections["Off-branch records"]) <= 3
    assert sections["Assistant updates"] == [{"line": 8, "text": "[line 8]\nContinuing after rewind"}]
    assert all(word not in str(output) for word in ("FULL FILE SNAPSHOT", "Sidechain detail", "tool metadata"))


def test_failure_tail_latest_test_and_compaction(transcript, capsys):
    log = "\n".join(["AssertionError: expected phase 3", *[f"noise {i}" for i in range(30)], "final tail"])
    path = transcript(
        event("user", "a", None, "Fix phase"),
        event("assistant", "b", "a", [call("Bash", "first", command="python -m pytest bad.py")]),
        event("user", "c", "b", [result("first", ["ignored", text(log)], is_error=True)],
              toolUseResult={"exitCode": 1}),
        event("assistant", "d", "c", [call("Bash", "second", command="pytest good.py")]),
        event("user", "e", "d", [result("second", "4 passed", exit_code=0)]),
        {"type": "summary", "leafUuid": "e", "summary": "Phase fix ready for review"},
    )
    output = digest(path, capsys)
    for expected in ("AssertionError: expected phase 3", "final tail", "exit 1", "exit 0",
                     "Most recent test", "4 passed", "Phase fix ready for review", "chars omitted"):
        assert expected in output
    assert "noise 0\n" not in output


@pytest.mark.parametrize("output_format", ["md", "json"])
def test_budget_removes_old_turns_before_pinned_evidence(transcript, capsys, output_format):
    events = [event("user", "start", None, "Preserve exact constraint Ω.")]
    for index in range(60):
        events.append(event("assistant", str(index), events[-1]["uuid"], "Old prose " * 1000))
    events.append(event("assistant", "last", "59", [call("Bash", "pending", command="make check")]))
    path = transcript(*events)
    for budget in (220, 450, 800):
        output = digest(path, capsys, "--format", output_format, "--max-chars", str(budget))
        assert len(output) <= budget
        if output_format == "json":
            json.loads(output)
        if budget >= 450:
            assert "Preserve exact constraint Ω." in output
            assert "make check" in output
            assert "omitted" in output
        assert "Old prose " * 20 not in output


@pytest.mark.parametrize("raw", [False, True])
def test_show_line_strips_thinking_and_redacts_credentials(transcript, capsys, raw):
    path = transcript(
        event("user", "a", None, "other record"),
        event("assistant", "b", "a", [
            {"type": "thinking", "thinking": "PRIVATE THOUGHT"},
            text("Authorization: Bearer sensitive-123\nPASSWORD='two words'"),
            call("Bash", "id", command="echo ghp_12345678901234567890"),
        ]),
    )
    assert main(["show", str(path), "--line", "2", *(["--raw"] if raw else [])]) == 0
    out = capsys.readouterr().out
    assert out.startswith("2\t")
    assert len(out.splitlines()) == 1
    assert ("PRIVATE THOUGHT" in out) is raw
    assert all(secret not in out for secret in (
        "other record", "sensitive-123", "two words", "ghp_12345678901234567890"))
    assert "[REDACTED]" in out


def test_digest_redacts_before_rendering(transcript, capsys):
    path = transcript(
        event("user", "a", None, "Use API_KEY=plain-secret"),
        event("assistant", "b", "a", [call("Bash", "run", command="pytest")]),
        event("user", "c", "b", [result("run", "AssertionError: token=leaked-value", is_error=True)]),
    )
    out = digest(path, capsys)
    assert "plain-secret" not in out
    assert "leaked-value" not in out
    assert "AssertionError: token=[REDACTED]" in out


def test_show_range_counts_malformed_lines(transcript, capsys):
    path = transcript(event("user", "a", None, "first"))
    with path.open("a") as handle:
        handle.write('broken\n{"type": "summary", "summary": "third"}\n')
    main(["show", str(path), "--lines", "2-3"])
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("2\t")
    assert lines[1].startswith("3\t")
    assert "third" in lines[1]


def test_session_discovery_excludes_nested_artifacts(tmp_path, monkeypatch):
    cwd = tmp_path / "workspace"
    cwd.mkdir()
    config = tmp_path / "claude"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    project = config / "projects" / str(cwd.resolve()).replace("/", "-")
    subagents = project / "newer" / "subagents"
    subagents.mkdir(parents=True)
    for file, stamp in [(project / "older.jsonl", 1), (project / "newer.jsonl", 2),
                        (subagents / "agent.jsonl", 3)]:
        file.touch()
        os.utime(file, (stamp, stamp))
    assert ClaudeCodeAdapter().locate(cwd) == project / "newer.jsonl"


def test_file_ledger_deduplicates_and_includes_live_git(transcript, capsys):
    path = transcript(
        event("user", "a", None, "Create file"),
        event("assistant", "b", "a", [call("Write", "create", file_path="app.py")]),
        event("user", "c", "b", [result("create", "ok")], toolUseResult={"type": "create"}),
        event("assistant", "d", "c", [call("Edit", "edit", file_path="app.py")]),
        event("user", "e", "d", [result("edit", "ok")]),
        event("assistant", "f", "e", [call("Edit", "edit2", file_path="app.py")]),
        event("user", "g", "f", [result("edit2", "ok")]),
    )
    subprocess.run(["git", "init", "-q", str(path.parent)], check=True)
    (path.parent / "app.py").write_text("print(42)\n")
    output = digest(path, capsys)
    assert output.count("created app.py") == 1
    assert output.count("modified app.py") == 1
    assert "?? app.py" in output
    assert "git diff --stat" in output


def test_worker_logs_and_tree_navigation(transcript, capsys):
    path = transcript(
        event("user", "a", None, "Repair parser"),
        event("assistant", "b", "a", [call("Agent", "worker", description="Review parser")]),
        event("user", "c", "b", [result("worker", "launched")], toolUseResult={"agentId": "w"}),
        event("assistant", "d", "c", "old direction"),
        event("user", "e", "c", "Keep API"),
        event("assistant", "f", "e", [call("Read", "same", file_path="main.py")]),
        event("assistant", "g", "f", [call("Bash", "job", command="check-inline")],
              agentId="side", isSidechain=True),
    )
    folder = path.with_suffix("") / "subagents"
    folder.mkdir(parents=True)
    agent = folder / "agent-w.jsonl"
    agent.write_text("\n".join(json.dumps(item) for item in [
        event("user", "u", None, "Review parser", isSidechain=True),
        event("assistant", "v", "u", [call("Bash", "same", command="pytest")], isSidechain=True),
        event("user", "w", "v", [result("same", "Exit code 2\nAPI_KEY=hidden", is_error=True)],
              isSidechain=True),
    ]))
    output = digest(path, capsys)
    assert "main.py" in output and "Read pending" in output
    assert "inline side" in output and "check-inline" in output
    assert "session/subagents/agent-w.jsonl" in output
    assert "main result L3" in output and "exit 2" in output and "hidden" not in output
    main(["tree", str(path), "--forks"])
    assert "L3 -> L4, L5" in capsys.readouterr().out
    main(["tree", str(path), "--from-line", "5"])
    subtree = capsys.readouterr().out
    assert "Keep API" in subtree and "L7" in subtree and "old direction" not in subtree
    main(["show", str(agent), "--line", "3"])
    assert "hidden" not in capsys.readouterr().out


def test_artifacts_secrets_and_paging(transcript, capsys):
    path = transcript(event("user", "u", None, "one"))
    folder = path.with_suffix("") / "tool-results"
    folder.mkdir(parents=True)
    output = folder / "huge.txt"
    output.write_text("Cookie: session=secret42\n-----BEGIN PRIVATE KEY-----\nprivate-body\n"
                      "-----END PRIVATE KEY-----\nfailed assertion in file.py\n")
    (folder / "link").symlink_to(output)
    main(["index", "--project", str(path.parent), "--limit", "1"])
    assert "--offset 1" in capsys.readouterr().out
    main(["index", "--project", str(path.parent), "--offset", "1"])
    listing = capsys.readouterr().out
    assert "huge.txt" in listing and "/link" not in listing
    main(["show", str(output), "--lines", "1-3"])
    shown = capsys.readouterr().out
    assert "secret42" not in shown and "private-body" not in shown
    main(["show", str(output), "--line", "3"])
    assert "private-body" not in capsys.readouterr().out
    main(["show", str(output), "--line", "5", "--chars", "1-6"])
    assert capsys.readouterr().out.endswith("failed\n")
    main(["search", "file.py", "--project", str(path.parent)])
    assert "huge.txt:5" in capsys.readouterr().out


def test_git_trace_across_rewound_and_other_sessions(tmp_path, capsys, monkeypatch):
    cwd = tmp_path / "workspace"
    cwd.mkdir()
    subprocess.run(["git", "init", "-q", str(cwd)], check=True)
    (cwd / "app.py").write_text("new")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    project = ClaudeCodeAdapter().project(cwd)
    project.mkdir(parents=True)
    for name in ("a.jsonl", "b.jsonl"):
        (project / name).write_text("\n".join(json.dumps(row) for row in [
            event("user", "1", None, "Fix the bug"),
            event("assistant", "2", "1", [call("Edit", "m", file_path="app.py")]),
            event("user", "3", "1", "Different task"),
            event("assistant", "4", "3", [{"type": "thinking", "thinking": "app.py"}]),
        ]))
    main(["search", "--changed", "--cwd", str(cwd)])
    matches = capsys.readouterr().out
    assert "a.jsonl:2 (prompt L1)" in matches and "b.jsonl:2 (prompt L1)" in matches
    assert "jsonl:4" not in matches
    main(["digest", "--cwd", str(cwd)])
    assert "1 other top-level logs" in capsys.readouterr().out


def test_background_launch_is_not_a_finished_test(transcript, capsys):
    path = transcript(
        event("user", "a", None, "Test"),
        event("assistant", "b", "a", [call("Bash", "id", command="pytest", run_in_background=True)]),
        event("user", "c", "b", [result("id", "started")], toolUseResult={"backgroundTaskId": "b123"}),
        event("user", "d", "c", "<task-notification>finished b123</task-notification>", isMeta=True),
    )
    output = digest(path, capsys)
    assert "verify current state" in output and "finished b123" in output
    assert "Most recent test" not in output


def test_codex_rollout_discovery_and_output(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    folder = tmp_path / "sessions" / "2026" / "12"
    folder.mkdir(parents=True)
    path = folder / "rollout.jsonl"
    rows = [
        ("session_meta", {"cwd": str(tmp_path)}),
        ("response_item", {"role": "user", "type": "message",
                           "content": [{"type": "input_text", "text": "Fix tests"}]}),
        ("response_item", {"type": "function_call", "name": "exec_command", "call_id": "t",
                           "arguments": json.dumps({"cmd": "pytest"})}),
        ("response_item", {"type": "function_call_output", "call_id": "t",
                           "output": "Process exited with code 1\nAssertionError: bad"}),
    ]
    path.write_text("\n".join(json.dumps({"type": kind, "payload": data}) for kind, data in rows))
    main(["digest", "--source", "codex", "--cwd", str(tmp_path)])
    output = capsys.readouterr().out
    assert "Fix tests" in output and "exit 1" in output and "AssertionError: bad" in output


def test_adaptive_digest_and_independent_tree(transcript, capsys):
    messages = [event("user", str(i), str(i - 1) if i else None, str(i) + "x" * 2500)
                for i in range(4)]
    path = transcript(*messages)
    expanded = digest(path, capsys)
    assert 10_000 < len(expanded) <= 16_000
    assert all(row["message"]["content"] in expanded for row in messages)
    short = digest(path, capsys, "--max-chars", "500")
    assert len(short) <= 500 and "omitted" in short
    main(["tree", str(path)])
    assert "L4 <- 3" in capsys.readouterr().out


def test_tree_handles_cycles_missing_parents_and_malformed_lines(transcript, capsys):
    path = transcript(
        event("user", "a", "b", "loop start"),
        event("assistant", "b", "a", "loop end"),
        event("user", "c", "missing", "unlinked"),
    )
    with path.open("a") as handle:
        handle.write("broken\n")
    main(["tree", str(path)])
    output = capsys.readouterr().out
    assert len(output.splitlines()) == 4
    assert "L3 <- missing" in output and "L4 <- root" in output
