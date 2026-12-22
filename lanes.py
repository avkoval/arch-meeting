"""Two lanes: a fast one that draws, a slow one that thinks (review 2026-12-14-lanes-provider D6–D12, model chapter
`lanes`; a trial, off by default).

Each lane works in its own copy of the workspace (``.arch-meeting/lanes/<lane>/ws``, the same folder every run so its
session can be resumed). When a run finishes, the writer moves the files it changed into the workspace, one by one,
only when nobody changed them there meanwhile, and only inside the lane's part of the board.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
import time
from pathlib import Path

import yaml

from meeting_types import DomainError

LANES = ("draw", "think")
LOCAL = ("127.0.0.1", "::1", "localhost")
DEADLINE = (10, 120)                     # the draw lane's deadline in seconds: from, to
DEFAULTS = {"draw": {"deadline_s": 30, "quiet": 4, "batch": 3},
            "think": {"quiet": 20, "batch": 30}}
MODELS = {"claude": {"draw": "haiku", "think": "opus"}, "codex": {"draw": None, "think": None}}
EFFORT = {"codex": {"draw": "low", "think": "high"}}
NAMES = {"draw": "Малює", "think": "Думає"}
PREFIX = {"draw": "d", "think": "k"}
PUBLIC = ("variants", "sections", "advice.yaml", "board.yaml", "transcript.md")   # what a lane copy holds
WRITER = threading.Lock()                # one writer for both lanes


def copy_dir(ws: Path, lane: str) -> Path:
    return ws / ".arch-meeting" / "lanes" / lane / "ws"


def journal(ws: Path) -> Path:
    return ws / ".arch-meeting" / "lanes.jsonl"


# --- set-agent-lanes -------------------------------------------------------------------------------------------------

def lane_config(lane: str, provider: str, settings: dict | None, deadline_s=None) -> dict:
    """A lane's model (per provider, settings agent.lanes.<lane>.<provider> first), effort, pace and deadline."""
    chosen = (((settings or {}).get("agent") or {}).get("lanes") or {}).get(lane) or {}
    model = chosen.get(provider) if isinstance(chosen, dict) else None
    cfg = {**DEFAULTS[lane], "model": model or MODELS.get(provider, {}).get(lane)}
    if EFFORT.get(provider, {}).get(lane):
        cfg["effort"] = EFFORT[provider][lane]
    if lane == "draw" and deadline_s is not None:
        try:
            cfg["deadline_s"] = min(DEADLINE[1], max(DEADLINE[0], int(deadline_s)))
        except (TypeError, ValueError):
            raise DomainError("invalid", "the deadline is a number of seconds") from None
    return cfg


def decide_set_lanes(state: dict, command: dict) -> list[dict]:
    """state: mode (one | two), provider, settings, processed_until, draw/think cursors; command: lanes, deadline_s,
    client."""
    if command.get("client") and command["client"] not in LOCAL:
        raise DomainError("forbidden", "lanes are set only from this computer")
    mode = command.get("lanes")
    if mode not in ("one", "two"):
        raise DomainError("invalid", "lanes are one or two")
    if mode == "one":
        if state.get("mode") != "two":
            return []
        draw, think = int(state.get("draw_until") or 0), int(state.get("think_until") or 0)
        event = {"type": "agent/lanes-set", "lanes": "one", "processed_until": draw}
        if think < draw:
            event["not_thought_over"] = f"t-{think + 1}…t-{draw}"
        return [event]
    if state.get("mode") == "two" and command.get("deadline_s") is None:
        return []
    until = int(state.get("processed_until") or 0)
    provider = state.get("provider") or "claude"
    return [{"type": "agent/lanes-set", "lanes": "two",
             "draw": {**lane_config("draw", provider, state.get("settings"), command.get("deadline_s")),
                      "processed_until": state.get("draw_until", until) if state.get("mode") == "two" else until},
             "think": {**lane_config("think", provider, state.get("settings")),
                       "processed_until": state.get("think_until", until) if state.get("mode") == "two" else until}}]


# --- the lane copy ---------------------------------------------------------------------------------------------------

def _digest(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _public_files(root: Path) -> dict[str, str]:
    out = {}
    for name in PUBLIC:
        p = root / name
        if p.is_file():
            out[name] = _digest(p)
        elif p.is_dir():
            for f in p.rglob("*"):
                if f.is_file():
                    out[f.relative_to(root).as_posix()] = _digest(f)
    return out


def sync(ws: Path, lane: str) -> dict[str, str]:
    """The lane copy made equal to the workspace's public files; returns the version (hash) of each file it starts
    from, which the writer compares with the workspace afterwards."""
    dst = copy_dir(ws, lane)
    dst.mkdir(parents=True, exist_ok=True)
    base = _public_files(ws)
    for rel in _public_files(dst):
        if rel not in base:
            (dst / rel).unlink(missing_ok=True)
    for rel, digest in base.items():
        target = dst / rel
        if _digest(target) != digest:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ws / rel, target)
    return base


def changed(ws: Path, lane: str, base: dict[str, str]) -> list[str]:
    """The files a run changed in its copy: written, added or removed."""
    now = _public_files(copy_dir(ws, lane))
    return sorted(rel for rel in set(base) | set(now) if base.get(rel) != now.get(rel) and rel != "transcript.md")


# --- publish-lane-edits ----------------------------------------------------------------------------------------------

def _variant_of(rel: str) -> str | None:
    parts = rel.split("/")
    return parts[1] if len(parts) > 2 and parts[0] == "variants" else None


def in_part(lane: str, rel: str, ws: Path) -> bool:
    """The lane's part of the board (D8): draw — as-is-live and the sections; think — advice and proposal or
    alternative variants (new ones, or ones that are proposals in the workspace), never as-is-live or a baseline."""
    vid = _variant_of(rel)
    if lane == "draw":
        return vid == "as-is-live" or rel.startswith("sections/")
    if rel == "advice.yaml":
        return True
    if not vid or vid == "as-is-live":
        return False
    meta = ws / "variants" / vid / "variant.yaml"
    if not meta.exists():
        return True                      # a new variant of its own
    try:
        kind = (yaml.safe_load(meta.read_text(encoding="utf-8")) or {}).get("kind")
    except yaml.YAMLError:
        return False
    return kind in ("proposal", "alternative")


def _order(path: Path) -> list[str]:
    try:
        board = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return []
    return list(board.get("order") or []) if isinstance(board, dict) else []


def write_whole(path: Path, data: bytes) -> None:
    """A file written whole and at once: the board and the stage never read half of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def publish(ws: Path, lane: str, run: str, base: dict[str, str]) -> list[dict]:
    """lane/publish: the writer moves a finished run's edits into the workspace. A file the host (or the other lane)
    changed meanwhile stops the whole run; a file outside the lane's part is refused, the rest is published.
    board.yaml is merged: only new ids in `order` are taken."""
    src = copy_dir(ws, lane)
    with WRITER:
        files = changed(ws, lane, base)
        board = "board.yaml" in files
        files = [f for f in files if f != "board.yaml"]
        refused = [f for f in files if not in_part(lane, f, ws)]
        mine = [f for f in files if f not in refused]
        conflicts = [f for f in mine if _digest(ws / f) != base.get(f)]
        events = []
        if conflicts:
            events.append({"type": "lane/edits-conflicted", "lane": lane, "run": run, "files": conflicts,
                           "published": "nothing"})
        else:
            for f in mine:
                if (src / f).is_file():
                    write_whole(ws / f, (src / f).read_bytes())
                else:
                    (ws / f).unlink(missing_ok=True)
            new_ids = [v for v in _order(src / "board.yaml") if v not in _order(ws / "board.yaml")] if board else []
            if new_ids:
                text = (ws / "board.yaml").read_text(encoding="utf-8")
                order = _order(ws / "board.yaml") + new_ids
                line = f"order: [{', '.join(order)}]"
                text = re.sub(r"(?m)^order:.*$", line, text, count=1) if re.search(r"(?m)^order:", text) \
                    else text.rstrip("\n") + "\n" + line + "\n"
                write_whole(ws / "board.yaml", text.encode("utf-8"))
            if mine or new_ids:
                events.append({"type": "lane/edits-published", "lane": lane, "run": run,
                               "files": mine + (["board.yaml (order)"] if new_ids else [])})
        if refused:
            other = "the think lane's part" if lane == "draw" else "the draw lane's part"
            events.append({"type": "lane/edits-refused", "lane": lane, "run": run, "files": refused, "reason": other})
    for e in events:
        with journal(ws).open("a", encoding="utf-8") as f:
            f.write(json.dumps({**e, "at": time.strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False) + "\n")
    return events


def discard(ws: Path, lane: str, run: str) -> dict:
    """The edits of a failed, stopped or late run never reach the workspace; the next sync overwrites the copy."""
    event = {"type": "lane/edits-discarded", "lane": lane, "run": run, "workspace": "unchanged"}
    with journal(ws).open("a", encoding="utf-8") as f:
        f.write(json.dumps({**event, "at": time.strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False) + "\n")
    return event


# --- show-agent-lanes ------------------------------------------------------------------------------------------------

def _lines(n: int) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return "рядок"
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return "рядки"
    return "рядків"


def lanes_view(lanes: dict, last_line: int, journal_rows: list[dict] | None = None) -> list[dict]:
    """One line per lane for the panel. lanes: {lane: status} with model, running, run, seconds, processed_until."""
    rows = journal_rows or []
    out = []
    for lane in LANES:
        st = lanes.get(lane) or {}
        behind = max(0, last_line - int(st.get("processed_until") or 0))
        run = f"{PREFIX[lane]}-{st.get('run') or 0}"
        what = (f"запуск {run} триває" if st.get("running")
                else f"запуск {run} за {st.get('seconds')} с" if st.get("seconds") is not None else "ще не запускалась")
        text = f"{NAMES[lane]} · {st.get('model') or 'default'} · {what} · " + \
            ("все опрацьовано" if not behind else f"відстає на {behind} {_lines(behind)}")
        out.append({"lane": lane, "text": text,
                    "conflicts": sum(r.get("lane") == lane and r["type"] == "lane/edits-conflicted" for r in rows),
                    "over_deadline": int(st.get("over_deadline") or 0), "error": st.get("error")})
    return out
