# dontforget

**TL;DR** Switch between Claude Code and Codex without starting over. Ask the receiving agent to continue, and dontforget gives it a short summary and a way to look up the details.

dontforget reads local session logs and Git changes to show what you asked for, what changed, which commands failed, and what may still be unfinished. The receiving agent can look through earlier conversations, delegated tasks, and saved command output as needed. dontforget runs locally with Python 3.11+ and makes no AI calls.

## Set up in VS Code

On macOS or Linux, use VS Code’s **Git: Clone** command to download a copy of this repository. Open the downloaded **dontforget** folder in VS Code and run this in its terminal with Python 3.11 or newer.

```sh
python3.11 install_skills.py
```

Keep that folder on the machine where your agent sessions are saved. If you move the folder, run the installer again so the skill can find it.

Reload VS Code, open the project you were coding in, and start a new chat with the agent taking over.

- **Codex** — `$dontforget Continue where Claude Code left off.`
- **Claude Code** — `/dontforget Continue where Codex left off.`

The receiving agent reads the summary and checks your current files before continuing.

## How dontforget resumes Claude Code work in Codex

```mermaid
%%{init: {'themeVariables': {'fontSize': '11px'}, 'flowchart': {'nodeSpacing': 30, 'rankSpacing': 40, 'padding': 20}}}%%
flowchart TD
    A["Open Codex in the project<br/>Ask $dontforget to continue"] --> B["SKILL.md guides Codex<br/>cli.py runs dontforget digest"]
    B --> C["source.py reads Claude session<br/>& follows its active branch<br/>(current conversation path)"]
    B --> D["explore.py finds subagents<br/>(delegated workers)<br/>source.py reads their records"]
    C --> E["privacy.py masks secrets &<br/>filters thinking blocks<br/>(internal notes)"]
    D --> E
    E --> F["digest.py summarizes requests,<br/>tool results & pending work<br/>explore.py adds worker notes"]
    G["Git reports current<br/>file changes"] --> F
    F --> H["render.py trims the digest<br/>to a length limit<br/>Codex reads it"]
    H --> Q{"What else does<br/>Codex need?"}
    Q -->|A cited line| S["dontforget show FILE --line N<br/>Read record or saved output"]
    Q -->|Another session<br/>or worker| I["dontforget index<br/>List available files"]
    Q -->|An earlier<br/>conversation path| T["dontforget tree FILE<br/>Follow lines in that path"]
    Q -->|A file or command<br/>mention| R["dontforget search TEXT<br/>Find matching records"]
    S --> Q
    I --> Q
    T --> Q
    R --> Q
    Q -->|Ready to continue| Z["Check current files &<br/>unfinished work<br/>Resume the task"]
```

In the reverse direction, Claude Code runs `dontforget digest --source codex` to pick up work from Codex.

| What the skill can find | How it helps the receiving agent |
| --- | --- |
| Recent requests, failures, and unfinished work | Understand the task and see where to pick up. |
| Earlier sessions and conversation branches | Recover a decision or explore an approach the previous agent set aside. |
| Delegated work and saved command output | Check what another agent found or read the exact error. |
| References to changed files | Compare Git changes with what the earlier session says about them. |

## Optional terminal use

Codex and Claude Code use these commands as directed by the skill. To run them yourself, use `python3.11 -m pip install .` from the downloaded dontforget folder in a Python environment. Then run the commands from your coding project.

| Command | What it does |
| --- | --- |
| `dontforget digest` | Summarizes the latest Claude Code session. |
| `dontforget digest --source codex` | Summarizes the latest Codex session. |
| `dontforget index` | Lists Claude sessions, delegated tasks, and saved output. |
| `dontforget tree FILE --forks` | Shows where a conversation branched. |
| `dontforget search --changed` | Finds records that mention changed files. |
| `dontforget show FILE --line 42` | Reads a specific log entry. |

Use `--session FILE` with `digest` to choose a specific session, or `--cwd DIR` to point it at another project. See `dontforget --help` for the full command list.
