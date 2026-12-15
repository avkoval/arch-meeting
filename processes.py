"""The agent and listening as their own processes (chapter `processes`, review 2026-12-09).

The board, the agent and listening never call each other: listening appends to transcript.md, the board appends to
requests.jsonl, the agent reads both after its cursor. Each process keeps a pid file in .arch-meeting/ (pid, start
time, how it was started), a log and, for the agent and listening, a status file; a restarted board finds them there.

The `decide_*` functions are pure (state + command → events or DomainError); the views are pure read models over what
the files say; `spawn`, `claim`, `terminate` and `snapshot` are the file and process effects around them.
"""

from __future__ import annotations

import contextlib
import datetime
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import providers as pv
from meeting_types import DomainError

STATE = ".arch-meeting"
LOCAL = ("127.0.0.1", "::1", "localhost")
NAMES = ("agent", "listen")


def _now() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def paths(ws: Path, name: str) -> dict[str, Path]:
    d = ws / STATE
    return {"pid": d / f"{name}.pid", "status": d / f"{name}.status.json", "log": d / f"{name}.log"}


# --- decide: start-agent-process, stop-agent-process, pause-agent, start-listening, stop-listening -----------------

def _local(client: str | None) -> None:
    if client and client not in LOCAL:
        raise DomainError("forbidden", "only from this computer")


def decide_agent_start(state: dict, command: dict) -> list[dict]:
    """state: pid, alive, provider (in force), installed (its command on PATH), catch_up {from, until} or None;
    command: by (host | serve | cli), client."""
    _local(command.get("client"))
    if state.get("alive"):
        if command.get("by") == "serve":
            return []
        raise DomainError("conflict", f"the agent already runs (pid {state['pid']})")
    if not state.get("installed"):
        raise DomainError("not-found", f"{pv.NAMES[state.get('provider') or pv.DEFAULT]} not found")
    event = {"type": "agent/process-started", "by": command.get("by") or "host"}
    if state.get("pid"):
        event["replaced_stale"] = state["pid"]
    if state.get("catch_up"):
        event["catch_up"] = state["catch_up"]
    return [event]


def decide_agent_stop(state: dict, command: dict) -> list[dict]:
    """state: pid, alive; command: client."""
    _local(command.get("client"))
    if not state.get("alive"):
        raise DomainError("not-found", "no agent runs")
    return [{"type": "agent/process-stopped", "pid": state["pid"]}]


def decide_set_paused(state: dict, command: dict) -> list[dict]:
    """state: paused; command: paused (true = pause, false = resume), client."""
    _local(command.get("client"))
    if command.get("paused"):
        if state.get("paused"):
            raise DomainError("conflict", "the agent is paused already")
        return [{"type": "agent/paused"}]
    return [{"type": "agent/resumed"}] if state.get("paused") else []


CONTEXT_LIMIT_K = (100, 800, 50)       # the panel's context-limit slider: from, to, step (review 2026-12-14 D5)


def decide_set_context_limit(state: dict, command: dict) -> list[dict]:
    """state: limit_k in force; command: limit_k, client. The limit holds for this meeting only (agent.yaml); the
    project settings keep their default."""
    _local(command.get("client"))
    low, high, step = CONTEXT_LIMIT_K
    try:
        k = int(command.get("limit_k"))
    except (TypeError, ValueError):
        raise DomainError("invalid", "the context limit is a number of thousand tokens") from None
    k = min(high, max(low, round(k / step) * step))
    return [] if k == state.get("limit_k") else [{"type": "agent/context-limit-set", "limit_k": k}]


def run_cost(total: float | None, previous: float | None) -> float | None:
    """What one run cost: Claude Code's total_cost_usd is the running total of the session, so a run costs its
    growth; the first run of a session (or a total below the last one seen) costs the whole total."""
    if total is None:
        return None
    if previous is None or total < previous:
        return round(total, 6)
    return round(total - previous, 6)


def usage_view(runs: list[dict], total_runs: int, context: int, limit_k: int, session: bool) -> dict:
    """The private panel's line about the session's size and the meeting's cost (review 2026-12-14 D7).
    runs: the lines of runs.jsonl; total_runs: runs counted in agent.yaml."""
    low, high, step = CONTEXT_LIMIT_K
    text = (f"сесія: {round(context / 1000)} тис. токенів з {limit_k}" if session and context
            else "сесія: нова")
    costs = [r["cost_usd"] for r in runs if r.get("cost_usd") is not None]
    tokens = sum((r["tokens"].get("input") or 0) + (r["tokens"].get("output") or 0)
                 for r in runs if r.get("provider") == "codex" and isinstance(r.get("tokens"), dict))
    meeting = None
    if costs:
        codex_runs = sum(r.get("provider") == "codex" for r in runs)
        total, covered = sum(costs), max(total_runs, len(runs)) - codex_runs
        meeting = (f"зустріч: ${total:.2f}" if len(costs) >= covered
                   else f"зустріч: від ${total:.2f} ({len(costs)} з {covered} запусків)")
    if tokens:                      # Codex reports tokens, not dollars (review lanes-provider D4)
        meeting = f"{meeting + ' + ' if meeting else 'зустріч: '}codex {round(tokens / 1000)} тис. токенів"
    return {"session": text, "meeting": meeting, "slider": {"value": limit_k, "from": low, "to": high, "step": step}}


def decide_listening_start(state: dict, command: dict) -> list[dict]:
    """state: pid, alive, voice_to_clip (on PATH), recording (folder of the running recording or None), folder and
    cursor (where this workspace stopped); command: mode (attach | record), client."""
    _local(command.get("client"))
    mode = command.get("mode")
    if mode not in ("attach", "record"):
        raise DomainError("invalid", "mode is attach or record")
    if not state.get("voice_to_clip"):
        raise DomainError("not-found", "voice-to-clip not found")
    if state.get("alive"):
        raise DomainError("conflict", f"listening already runs (pid {state['pid']})")
    recording = state.get("recording")
    if mode == "attach" and not recording:
        raise DomainError("not-found", "no recording; use «Записувати і слухати» or arch-meeting listen WS --record")
    if mode == "record" and recording:
        raise DomainError("conflict", "a recording is running; use --attach")
    same = mode == "attach" and recording == state.get("folder")
    return [{"type": "listening/started", "mode": mode, "recording": recording,
             "since": int(state.get("cursor") or 0) + 1 if same else 1}]


def decide_listening_stop(state: dict, command: dict) -> list[dict]:
    """state: pid, alive, cursor; command: stop_recording, client."""
    _local(command.get("client"))
    if not state.get("alive"):
        raise DomainError("not-found", "not listening")
    return [{"type": "listening/stopped", "pid": state["pid"], "last_line": int(state.get("cursor") or 0),
             "recording": "stopped" if command.get("stop_recording") else "kept"}]


# --- read models: show-agent-process, show-listening-status --------------------------------------------------------

def _hhmm(stamp: str | None) -> str:
    return (stamp or "")[11:16]


def _reason(log_tail: str | None) -> str:
    lines = [line.strip() for line in (log_tail or "").splitlines() if line.strip()]
    return lines[-1] if lines else "причина невідома"


def agent_view(snap: dict, paused: bool = False, waiting: dict | None = None, provider: str | None = None,
               offer: str | None = None) -> dict:
    """What the panel says about the agent process. snap: pid record (pid, at), alive, status (agent.status.json),
    log_tail; provider in force and the other one to offer when it is installed (review lanes-provider D1)."""
    waiting = waiting or {"requests": 0, "lines": 0}
    rec, status = snap.get("record"), snap.get("status") or {}
    base = {"waiting": waiting, "pid": None, "state": "none", "running": False, "error": status.get("error"),
            "provider_switch": {"value": provider or "claude", "offer": offer}}
    if rec and not snap.get("alive"):
        return {**base, "state": "died", "agent": f"агент зупинився: {_reason(snap.get('log_tail'))}",
                "buttons": ["Запустити агента"]}
    if not rec:
        return {**base, "agent": "агент не запущено", "buttons": ["Запустити агента"], "error": None}
    pid = rec["pid"]
    if paused:
        return {**base, "state": "paused", "pid": pid, "agent": "на паузі", "buttons": ["Увімкнути", "Зупинити агента"]}
    text = f"працює з {_hhmm(rec.get('at'))}"
    running = status.get("state") == "running"
    buttons = ["Пауза", "Зупинити агента"]
    if running:
        text += f" · запуск {status.get('run')} триває"
    elif status.get("fails") and status.get("next_try_at"):     # after failed runs: when the next try starts (D4)
        text = (f"{provider + ' · ' if provider else ''}невдалих запусків підряд: {status['fails']} · "
                f"наступна спроба о {status['next_try_at'][-8:]}")
        buttons = ["Обробити розмову зараз", *buttons]
    elif status.get("last"):
        text += f" · останній запуск {_hhmm(status['last'])}"
    return {**base, "state": "running" if running else "waiting", "pid": pid, "running": running, "agent": text,
            "started": status.get("started"), "buttons": buttons}


def listening_view(snap: dict) -> dict:
    """What the panel says about listening. snap: pid record (pid, at, mode), alive, status (listen.status.json:
    state, mode, cursor, recent, error), log_tail."""
    rec, status = snap.get("record"), snap.get("status") or {}
    start = ["Слухати поточний запис", "Записувати і слухати"]
    recent = status.get("recent") or []
    base = {"on": False, "pid": None, "recent": recent, "last": None, "cursor": status.get("cursor"),
            "error": None}
    if rec and not snap.get("alive"):
        return {**base, "listening": f"слухання зупинилося: {_reason(snap.get('log_tail'))}", "buttons": start}
    if not rec:
        return {**base, "listening": "не слухаю", "buttons": start}
    mode = status.get("mode") or rec.get("mode")
    what = "записую і слухаю" if mode == "record" else "слухаю поточний запис"
    last = recent[-1] if recent else None
    return {**base, "on": True, "pid": rec["pid"], "listening": f"{what} з {_hhmm(rec.get('at'))}",
            "last": f"{last['who']}: {last['text']}" if last else None, "error": status.get("error"),
            "buttons": ["Не слухати", "Зупинити запис"]}


# --- effects: pid files, spawning, stopping --------------------------------------------------------------------------

def alive(pid: int, name: str) -> bool:
    """The pid runs and is an arch-meeting process of this kind (a reused pid of another program is not ours)."""
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError, OverflowError):
        return False
    try:
        cmd = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
    except OSError:
        return True                      # no /proc (macOS): trust the signal
    words = [w.decode(errors="replace") for w in cmd]
    with contextlib.suppress(OSError):
        if Path(f"/proc/{pid}/stat").read_text().split(") ", 1)[1].startswith("Z"):
            return False
    return any("arch_meeting" in w or "arch-meeting" in w for w in words) and name in words


def read_record(ws: Path, name: str) -> dict | None:
    try:
        rec = json.loads(paths(ws, name)["pid"].read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return rec if isinstance(rec, dict) and isinstance(rec.get("pid"), int) else None


def read_status(ws: Path, name: str) -> dict:
    try:
        data = json.loads(paths(ws, name)["status"].read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def write_status(ws: Path, name: str, data: dict) -> None:
    path = paths(ws, name)["status"]
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def log_tail(ws: Path, name: str, lines: int = 5) -> str:
    try:
        return "\n".join(paths(ws, name)["log"].read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])
    except OSError:
        return ""


def snapshot(ws: Path, name: str) -> dict:
    rec = read_record(ws, name)
    is_alive = bool(rec) and alive(rec["pid"], name)
    return {"record": rec, "alive": is_alive, "status": read_status(ws, name),
            "log_tail": log_tail(ws, name) if rec and not is_alive else ""}


def claim(ws: Path, name: str, **extra) -> dict:
    """The process writes its own pid file and removes it when it ends."""
    rec = {"pid": os.getpid(), "at": _now(), **extra}
    path = paths(ws, name)["pid"]
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    return rec


def release(ws: Path, name: str) -> None:
    rec = read_record(ws, name)
    if rec and rec["pid"] == os.getpid():
        paths(ws, name)["pid"].unlink(missing_ok=True)


def spawn(ws: Path, name: str, args: list[str], wait: float = 10) -> dict:
    """Start `arch-meeting <args>` detached (its own session: a stopped board or terminal does not take it down) and
    wait for its pid file. A process that exits first is reported with its log."""
    log = paths(ws, name)["log"]
    log.parent.mkdir(exist_ok=True)
    stale = read_record(ws, name)
    if stale:
        paths(ws, name)["pid"].unlink(missing_ok=True)
    with log.open("a", encoding="utf-8") as out:
        out.write(f"--- {_now()} start: arch-meeting {' '.join(args)}\n")
        out.flush()
        proc = subprocess.Popen([sys.executable, "-m", "arch_meeting", *args], cwd=ws, stdin=subprocess.DEVNULL,
                                stdout=out, stderr=subprocess.STDOUT, start_new_session=True,
                                env={**os.environ, "PYTHONPATH": os.pathsep.join(
                                    filter(None, [str(Path(__file__).resolve().parent),
                                                  os.environ.get("PYTHONPATH")]))})
    threading.Thread(target=proc.wait, daemon=True).start()      # reaped when it ends: no zombie under the board
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        rec = read_record(ws, name)
        if rec and rec["pid"] == proc.pid:
            return rec
        if proc.poll() is not None:
            raise DomainError("failed", f"{name} exited at once: {_reason(log_tail(ws, name))}")
        time.sleep(0.1)
    proc.terminate()
    raise DomainError("failed", f"{name} did not start within {wait:.0f} s; see {log}")


def terminate(ws: Path, name: str, wait: float = 15) -> int:
    """SIGTERM to the process (it finishes its own clean-up), SIGKILL when it does not end in time."""
    rec = read_record(ws, name)
    if not rec or not alive(rec["pid"], name):
        raise DomainError("not-found", f"no {name} process")
    pid = rec["pid"]
    os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline and alive(pid, name):
        time.sleep(0.1)
    if alive(pid, name):
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)
    paths(ws, name)["pid"].unlink(missing_ok=True)
    return pid
