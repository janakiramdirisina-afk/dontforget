"""Command-line entry point."""

import argparse
import json
import sys
from pathlib import Path

from .codex import CodexAdapter
from .digest import ledger
from .explore import catalog, changed_paths, page, project_entries, search, text_lines, tree
from .privacy import redact, sanitize
from .render import render
from .source import ClaudeCodeAdapter, SourceAdapter, records


def positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return number


def span(value: str) -> tuple[int, int]:
    try:
        first, last = map(positive, value.split("-"))
    except (ValueError, argparse.ArgumentTypeError):
        raise argparse.ArgumentTypeError("expected START-END with positive line numbers") from None
    if first > last:
        raise argparse.ArgumentTypeError("START must be less than or equal to END")
    return first, last


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="dontforget")
    commands = root.add_subparsers(dest="command", required=True)
    digest = commands.add_parser("digest", help="Summarize the selected Claude Code or Codex session")
    digest.add_argument("--source", choices=("claude", "codex"), default="claude")
    digest.add_argument("--cwd", type=Path, default=Path.cwd())
    digest.add_argument("--session", type=Path)
    digest.add_argument("--max-chars", type=positive, help="Override the adaptive digest size")
    digest.add_argument("--format", choices=("md", "json"), default="md")
    index = commands.add_parser("index", help="List all session logs, workers and artifacts")
    find = commands.add_parser("search", help="Find text or file paths across the project logs")
    terms = find.add_mutually_exclusive_group(required=True)
    terms.add_argument("query", nargs="?")
    terms.add_argument("--changed", action="store_true", help="Trace Git changes to matching records")
    for command in (index, find):
        command.add_argument("--cwd", type=Path, default=Path.cwd())
        command.add_argument("--project", type=Path, help="Explicit Claude project log directory")
    branch = commands.add_parser("tree", help="Explore parent links in a session or worker log")
    branch.add_argument("session", type=Path)
    branch.add_argument("--forks", action="store_true", help="List only forks and their child lines")
    branch.add_argument("--from-line", type=positive, help="Show this record and its descendants")
    for command in (index, find, branch):
        command.add_argument("--offset", type=int, default=0)
        command.add_argument("--limit", type=positive, default=30)
    show = commands.add_parser("show", help="Read redacted source records by physical line")
    show.add_argument("session", type=Path)
    target = show.add_mutually_exclusive_group(required=True)
    target.add_argument("--line", type=positive)
    target.add_argument("--lines", type=span)
    show.add_argument("--raw", action="store_true", help="Retain thinking blocks; still redact secrets")
    show.add_argument("--chars", type=span, help="1-based character range within each filtered line")
    return root


def main(argv: list[str] | None = None, *, adapter: SourceAdapter | None = None) -> int:
    root = parser()
    args = root.parse_args(argv)
    try:
        if args.command == "show":
            start, end = args.lines or (args.line, args.line)
            last = 0
            path = args.session.expanduser()
            if path.suffix == ".jsonl":
                lines = records(path, start, end)
            else:
                lines = text_lines(path, start, end)
            for line, record in lines:
                last = line
                if isinstance(record, dict):
                    value = json.dumps(sanitize(record, raw=args.raw), ensure_ascii=True)
                elif record is None:
                    value = "[unreadable JSON record]"
                else:
                    value = record
                if args.chars:
                    first, final = args.chars
                    value = f"[{first}-{final} of {len(value)}] " + value[first - 1:final]
                print(f"{line}\t{value}")
            if last < end:
                raise ValueError(f"Requested line {end} is past end of file")
        elif args.command in ("index", "search", "tree"):
            if args.offset < 0:
                raise ValueError("--offset must be nonnegative")
            if args.command == "tree":
                rows = tree(args.session.expanduser(), args.from_line, args.forks)
            else:
                project = (args.project.expanduser().resolve() if args.project
                           else ClaudeCodeAdapter().project(args.cwd.expanduser()))
                if not project.is_dir():
                    raise NotADirectoryError(project)
                if args.command == "index":
                    rows = catalog(project)
                else:
                    queries = changed_paths(args.cwd.expanduser()) if args.changed else [args.query]
                    rows = search(project, queries)
            page(rows, args.offset, args.limit)
        else:
            cwd = args.cwd.expanduser().resolve()
            if not cwd.is_dir():
                raise NotADirectoryError(cwd)
            if adapter is None:
                adapter = CodexAdapter() if args.source == "codex" else ClaudeCodeAdapter()
            path = args.session.expanduser().resolve() if args.session else adapter.locate(cwd)
            session = adapter.load(path)
            entries = ledger(session, cwd)
            if isinstance(adapter, ClaudeCodeAdapter):
                entries.extend(project_entries(path, session, adapter))
            sys.stdout.write(render(path, entries, args.format, args.max_chars))
    except (OSError, ValueError) as error:
        root.exit(1, f"dontforget: {redact(str(error))}\n")
    return 0
