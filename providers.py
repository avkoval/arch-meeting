"""Agent providers: Claude Code or Codex, chosen by the host (review 2026-12-14-lanes-provider D1–D5, model chapter
`providers`).

The runner never switches the provider by itself. Each provider keeps its own session in agent.yaml (``sessions``);
the same inbox, prompt, instructions and ``arch-meeting check`` apply to both. A second opinion is one read-only run of
the other provider (or of the same one with a stronger model) whose findings the runner writes as advice.
"""

from __future__ import annotations

import glob
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from meeting_types import DomainError

PROVIDERS = ("claude", "codex")
DEFAULT = "claude"
NAMES = {"claude": "Claude Code (claude)", "codex": "Codex (codex)"}
LABELS = {"claude": "Claude", "codex": "Codex"}
STRONGEST = {"claude": "fable", "codex": None}     # a second opinion from the same provider (question 5)
LOCAL = ("127.0.0.1", "::1", "localhost")
REVIEW_MAX = 5                                     # findings written as advice per review
REVIEW_TIMEOUT = 300


def installed(provider: str) -> bool:
    return bool(shutil.which(provider))


def project_default(settings: dict | None) -> str:
    p = ((settings or {}).get("agent") or {}).get("provider")
    return p if p in PROVIDERS else DEFAULT


def allowed(settings: dict | None) -> tuple[str, ...]:
    """The providers a project lets see its code and documents: a project whose agent.provider is codex never sends
    anything to Claude (closed-source repositories where Claude is not allowed) — not the meeting, the second opinion,
    the index summaries, the ticket list or setup --agent."""
    return ("codex",) if project_default(settings) == "codex" else PROVIDERS


def in_force(chosen: str | None, settings: dict | None) -> str:
    """The provider a run uses: the meeting's choice when the project allows it, else the project's."""
    return chosen if chosen in allowed(settings) else project_default(settings)


# --- choose-agent-provider -----------------------------------------------------------------------------------------

def decide_choose(state: dict, command: dict) -> list[dict]:
    """state: provider in force (agent.yaml, else the project's), installed ({provider: bool}), allowed (providers);
    command: provider, by (host | serve), client."""
    if command.get("client") and command["client"] not in LOCAL:
        raise DomainError("forbidden", "the provider is chosen only from this computer")
    provider = command.get("provider")
    if provider not in PROVIDERS:
        raise DomainError("invalid", "provider must be claude or codex")
    if provider not in state.get("allowed", PROVIDERS):
        raise DomainError("forbidden", f"this project allows only {', '.join(NAMES[p] for p in state['allowed'])} "
                                       "(agent.provider in the project settings)")
    if not (state.get("installed") or {}).get(provider):
        raise DomainError("not-found", f"{NAMES[provider]} not found")
    if provider == state.get("provider"):
        return []
    return [{"type": "agent/provider-chosen", "provider": provider, "by": command.get("by") or "host"}]


# --- run-provider-batch: the Codex command line and its output ------------------------------------------------------

def toml_string(text: str) -> str:
    """A TOML basic string for ``codex -c key=value`` (JSON string escapes are valid TOML)."""
    return json.dumps(text, ensure_ascii=False)


def codex_command(exe: str, instructions: str, model: str | None, session: str | None,
                  sandbox: str = "workspace-write", effort: str | None = None, ephemeral: bool = False,
                  images: list[str] = ()) -> list[str]:
    """``codex exec`` reads the prompt from stdin; the instructions go with every run as developer instructions, so a
    resumed session gets the meeting type's current ones. The sandbox lets it write only in its cwd (the workspace)."""
    cmd = [exe, "exec"] + (["resume", session] if session else [])
    cmd += ["--json", "--skip-git-repo-check", "-c", f'sandbox_mode="{sandbox}"', "-c", 'approval_policy="never"',
            "-c", f"developer_instructions={toml_string(instructions)}"]
    if effort:
        cmd += ["-c", f'model_reasoning_effort="{effort}"']
    if model:
        cmd += ["--model", model]
    if ephemeral:
        cmd += ["--ephemeral"]
    cmd += [f"--image={i}" for i in images]       # `=`: the option takes several values and would swallow "-"
    return cmd + ["-"]


def parse_codex(out: str) -> dict:
    """Codex's JSON lines as the runner's result: session_id (the thread), result (the final answer), is_error,
    tokens (the thread's running totals) and context_tokens (the last request's input, from the session file)."""
    res: dict = {"provider": "codex", "is_error": False}
    answer, messages, errors = None, [], []
    for line in (out or "").splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        t = ev.get("type")
        if t == "thread.started":
            res["session_id"] = ev.get("thread_id")
        elif t == "item.completed" and (ev.get("item") or {}).get("type") == "agent_message":
            messages.append(ev["item"].get("text") or "")
            if ev["item"].get("phase") == "final_answer":
                answer = ev["item"].get("text")
        elif t == "turn.completed":
            u = ev.get("usage") or {}
            res["tokens"] = {"input": u.get("input_tokens"), "cached": u.get("cached_input_tokens"),
                             "output": u.get("output_tokens")}
        elif t in ("turn.failed", "error"):
            errors.append(str((ev.get("error") or {}).get("message") or ev.get("message") or t))
    res["result"] = answer if answer is not None else (messages[-1] if messages else None)
    if errors:
        res["is_error"], res["result"] = True, errors[-1]
    elif "session_id" not in res:
        res["is_error"], res["result"] = True, "no thread started"
    if res.get("session_id"):
        res["context_tokens"] = codex_context(res["session_id"])
    return res


def codex_context(thread: str, home: Path | None = None) -> int:
    """The input tokens of the session's last request: Codex keeps them in its session file (last_token_usage)."""
    home = home or Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    files = sorted(glob.glob(str(home / "sessions" / "**" / f"rollout-*{thread}.jsonl"), recursive=True))
    if not files:
        return 0
    last = 0
    with open(files[-1], encoding="utf-8") as f:
        for line in f:
            if '"token_count"' in line:
                m = re.search(r'"last_token_usage":\{"input_tokens":(\d+)', line)
                if m:
                    last = int(m.group(1))
    return last


def codex_context_full(text: str) -> bool:
    t = (text or "").lower()
    return "context window" in t or "context_length" in t or "context length" in t


def run_tokens(total: dict | None, previous: dict | None) -> dict | None:
    """Codex reports the thread's running token totals; a run used their growth (a new thread: the whole total)."""
    if not total:
        return None
    if not previous or (total.get("input") or 0) < (previous.get("input") or 0):
        return dict(total)
    return {k: (total.get(k) or 0) - (previous.get(k) or 0) for k in ("input", "cached", "output")}


# --- ask-second-opinion, run-second-opinion -------------------------------------------------------------------------

def reviewer(provider: str, settings: dict | None, has=None) -> tuple[str, str | None]:
    """Who gives the second opinion: the other provider when installed and the project allows it, else the same one
    with a stronger model (agent.second_opinion in the settings names the model per provider)."""
    has = has or installed
    provider = in_force(provider, settings)
    other = next(p for p in PROVIDERS if p != provider)
    chosen = ((settings or {}).get("agent") or {}).get("second_opinion") or {}
    who = other if has(other) and other in allowed(settings) else provider
    model = chosen.get(who) if isinstance(chosen, dict) else None
    if model in (None, "", "codex default"):
        model = None if who == other else STRONGEST.get(who)
    return who, model


def review_label(who: str, model: str | None) -> str:
    return f"Друга думка ({LABELS[who]}{' ' + model if model else ''})"


def decide_ask_review(state: dict, command: dict) -> list[dict]:
    """state: variants (ids), reviews under way (variant ids), provider, reviewer (who, model), installed;
    command: variant, client."""
    if command.get("client") and command["client"] not in LOCAL:
        raise DomainError("forbidden", "a review is asked only from this computer")
    variant = command.get("variant")
    if variant not in state.get("variants", []):
        raise DomainError("not-found", f"no variant {variant}")
    if variant in state.get("under_way", []):
        raise DomainError("conflict", f"a review of {variant} is already under way")
    who, model = state["reviewer"]
    if not (state.get("installed") or {}).get(who):
        raise DomainError("not-found", f"{NAMES[who]} not found")
    return [{"type": "review/asked", "review": state.get("next_id") or "rv-1", "variant": variant, "provider": who,
             "model": model}]


def review_prompt(ws: Path, variant: dict) -> str:
    files = ", ".join(d["file"] for d in variant.get("diagrams", [])) or "none"
    return (f"You are giving a second opinion on one architecture variant of a live meeting. Workspace: {ws}. "
            f"Variant folder: {variant['id']}/ (variant.yaml and diagrams: {files}). The meeting transcript is "
            "transcript.md, the other variants are the sibling folders. Read what you need; do not change any file.\n\n"
            "Find what the variant misses or gets wrong: risks, unanswered questions, contradictions with what was "
            "said or with the to-be requirements, simpler alternatives. Rank them, most important first.\n\n"
            "Answer with JSON only, no prose: {\"findings\": [{\"kind\": \"risk|question|suggestion|argument\", "
            "\"text\": \"one sentence in Ukrainian\"}]}")


def parse_findings(text: str | None) -> list[dict]:
    """The reviewer's ranked findings from its answer (JSON, possibly inside a code fence); at most REVIEW_MAX."""
    if not text:
        return []
    m = re.search(r"\{.*\}", text, re.S)
    try:
        data = json.loads(m.group(0)) if m else None
    except json.JSONDecodeError:
        data = None
    items = (data or {}).get("findings") if isinstance(data, dict) else None
    out = []
    for f in items or []:
        if isinstance(f, dict) and str(f.get("text") or "").strip():
            kind = f.get("kind") if f.get("kind") in ("risk", "question", "suggestion", "argument") else "suggestion"
            out.append({"kind": kind, "text": str(f["text"]).strip()})
    return out[:REVIEW_MAX]


def review_command(who: str, model: str | None, extra: str = "") -> list[str]:
    """A read-only one-off run: Claude with read tools only, Codex in the read-only sandbox without a saved session.
    `extra`: the project's instructions (agent.instructions), since the findings become advice on the board."""
    exe = shutil.which(who)
    if not exe:
        raise RuntimeError(f"{NAMES[who]} not found")
    if who == "codex":
        return codex_command(exe, "You review; you never change files." + (f"\n\n{extra}" if extra else ""), model,
                             None, sandbox="read-only", ephemeral=True)
    cmd = [exe, "-p", "--output-format", "json", "--allowedTools", "Read", "Glob", "Grep",
           "--disallowedTools", "Write", "Edit", "Bash", "NotebookEdit",
           "--strict-mcp-config", "--mcp-config", '{"mcpServers": {}}', "--no-session-persistence"]
    return cmd + (["--append-system-prompt", extra] if extra else []) + (["--model", model] if model else [])


def ask(provider: str, prompt: str, claude_args: list[str], model: str | None = None, cwd: Path | None = None,
        timeout: int = 300, effort: str | None = None) -> str | None:
    """One headless read-only run outside a meeting (index summaries, setup --agent, the ticket list); its final
    answer, or None when the provider is not installed. Codex runs in the read-only sandbox without a saved session
    and with its configured model; Claude gets ``claude_args`` (its tools) and ``model``."""
    exe = shutil.which(provider)
    if not exe:
        return None
    if provider == "codex":
        cmd = codex_command(exe, "You answer the request; you never change files.", None, None, sandbox="read-only",
                            effort=effort, ephemeral=True)
    else:
        cmd = [exe, "-p", "--output-format", "json", *(["--model", model] if model else []), *claude_args]
    run = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=timeout, cwd=cwd)
    if provider == "codex":
        res = parse_codex(run.stdout)
        return "" if res["is_error"] else res.get("result") or ""
    return json.loads(run.stdout).get("result") or ""


# --- progress of a one-off run (prepare-baseline) --------------------------------------------------------------------

VERBS = {"Read": "reads", "Write": "writes", "Edit": "edits", "Glob": "looks for", "Grep": "searches",
         "Bash": "runs"}


def streaming(provider: str, cmd: list[str]) -> list[str]:
    """The same run, printing its events as they happen: Claude Code needs stream-json (and --verbose for it); Codex
    already prints JSON lines with --json."""
    if provider == "codex" or "--output-format" not in cmd:
        return cmd
    cmd = list(cmd)
    cmd[cmd.index("--output-format") + 1] = "stream-json"
    return cmd[:1] + ["--verbose"] + cmd[1:]


def _short(text: str, ws: str | None = None, project: str | None = None) -> str:
    """A path or a command as the host reads it: workspace paths relative, the project by its folder name, leading
    `cd …&&` and `X=… ;` dropped."""
    text = str(text).strip().splitlines()[0] if str(text).strip() else ""
    text = re.sub(r"^(?:\s*(?:cd\s+(?:\"[^\"]*\"|'[^']*'|\S+)(?:\s+2>/dev/null)?\s*(?:&&|;)|[A-Za-z_]\w*=\S+\s*;?)\s*)+",
                  "", text)
    if ws:
        text = text.replace(ws.rstrip("/") + "/", "").replace(ws.rstrip("/"), ".")
    if project:
        text = text.replace(project.rstrip("/"), Path(project).name)
    return text if len(text) <= 90 else text[:87] + "…"


def progress_line(provider: str, line: str, ws: str | None = None, project: str | None = None) -> list[str]:
    """What one streamed event says about the work: the files read and written, the commands run."""
    try:
        ev = json.loads(line)
    except (json.JSONDecodeError, TypeError):
        return []
    out = []
    if provider == "codex":
        item = ev.get("item") or {}
        if ev.get("type") == "item.started" and item.get("type") == "command_execution":
            cmd = re.sub(r"^\S*(zsh|bash|sh) -l?c '(.*)'$", r"\2", str(item.get("command") or ""))
            out.append(f"runs {_short(cmd, ws, project)}")
        elif ev.get("type") == "item.completed" and item.get("type") == "file_change":
            out += [f"writes {_short(c.get('path'), ws, project)}" for c in item.get("changes") or []]
        return out
    if ev.get("type") != "assistant":
        return []
    for block in (ev.get("message") or {}).get("content") or []:
        if block.get("type") != "tool_use":
            continue
        name, args = block.get("name"), block.get("input") or {}
        what = args.get("file_path") or args.get("command") or args.get("pattern") or args.get("path") or ""
        out.append(f"{VERBS.get(name, name.lower() if name else 'uses')} {_short(what, ws, project)}".rstrip())
    return out


def result_of(provider: str, out: str) -> str:
    """The streamed output reduced to what the runner parses: Claude Code's last `result` event."""
    if provider == "codex":
        return out
    for line in reversed((out or "").splitlines()):
        if '"type"' in line and '"result"' in line:
            try:
                if json.loads(line).get("type") == "result":
                    return line
            except json.JSONDecodeError:
                continue
    return out
