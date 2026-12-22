"""Screen capture (chapter `capture`, review 2026-12-16): screenshots of the call window for the agent.

The host chooses the meeting window once (.arch-meeting/capture.yaml). «Знімок» takes one frame by hand; the capture
process (`arch-meeting capture WS --start`) takes one every few seconds and keeps it only when the window looks
different from the last kept frame. Frames are PNG files in screens/ of the workspace; screens.jsonl is their log
(screen/captured, screen/frame-stable, screen/frame-deleted) and the frame list is a fold over it. Each agent run gets
the new stable frames once (agent-sees-frames); only the host deletes a frame.

The `decide_*` functions and `frames` are pure; the rest runs the window and screenshot tools.
"""

from __future__ import annotations

import datetime
import re
import shlex
import subprocess
import sys
from pathlib import Path

import yaml
from PIL import Image, ImageChops

import processes as px
from meeting_types import DomainError

FOLDER = "screens"
LOG = "screens.jsonl"
WINDOW = f"{px.STATE}/capture.yaml"
EVERY_S = 5                # seconds between the capture process's shots
THRESHOLD = 0.01           # share of changed pixels that makes a new frame
STABLE_S = 6               # seconds without change after which a frame is stable
AGENT_FRAMES = 2           # at most this many new frames go to one agent run as images; older ones are named
AGENT_PX = 1600            # the longer side of the copy the agent gets
THUMBS = 6                 # thumbnails in the panel
NO_WINDOW = "no window chosen; use «Вибрати вікно»"
WINDOW_GONE = "вікно зустрічі закрито — виберіть вікно знову"
COMMANDS = {"linux": "import -window {window} {file}", "macos": "screencapture -x -l {window} {file}"}
WINDOW_ID = re.compile(r"(0x[0-9a-fA-F]+|[0-9]+)")


def os_name() -> str:
    return "macos" if sys.platform == "darwin" else "linux"


def _seconds(stamp: str) -> float:
    return datetime.datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S").timestamp()


def frame_file(at: str) -> str:
    """screens/2026-12-16_10.03.12.png for a shot taken at 2026-12-16 10:03:12."""
    return f"{FOLDER}/{at[:10]}_{at[11:].replace(':', '.')}.png"


def argv(template: str, window: str, file: str) -> list[str]:
    """The capture command as an argument list: no shell, {window} and {file} filled in."""
    return [w.replace("{window}", window).replace("{file}", file) for w in shlex.split(template)]


# --- decide: choose-capture-window, take-screenshot, start-capture, stop-capture, keep-changed-frames --------------

def decide_choose(state: dict, command: dict) -> list[dict]:
    """state: xdotool (on PATH); command: picked {id, title} or none yet, client. Called once before the host is asked
    to click (refusals come first) and once with the window picked."""
    px._local(command.get("client"))
    if not state.get("xdotool"):
        raise DomainError("not-found", "xdotool not found (pacman -S xdotool), or set capture.command in the project "
                                       "settings")
    picked = command.get("picked")
    if not picked:
        return []
    if not WINDOW_ID.fullmatch(str(picked.get("id"))):
        raise DomainError("invalid", f"not a window id: {picked.get('id')}")
    return [{"type": "capture/window-chosen", "window": str(picked["id"]), "title": picked.get("title") or "",
             "tool": "xdotool selectwindow"}]


def decide_shoot(state: dict, command: dict) -> list[dict]:
    """state: window, last_frame (number of the last frame), line (last transcript line), command (template);
    command: at, client. A manual shot is kept even when nothing changed."""
    px._local(command.get("client"))
    if not state.get("window"):
        raise DomainError("not-found", NO_WINDOW)
    at, file = command["at"], frame_file(command["at"])
    return [{"type": "screen/captured", "frame": f"s-{state.get('last_frame', 0) + 1}", "file": file, "at": at,
             "line": f"t-{state['line']}" if state.get("line") else None, "by": "host", "stable": True,
             "command": shlex.join(argv(state["command"], state["window"], file))}]


def decide_start(state: dict, command: dict) -> list[dict]:
    """state: pid, alive, window; command: every_s (from the command line or the settings), client."""
    px._local(command.get("client"))
    if state.get("alive"):
        raise DomainError("conflict", f"capture already runs (pid {state['pid']})")
    if not state.get("window"):
        raise DomainError("not-found", NO_WINDOW)
    try:
        every = max(1, int(command.get("every_s") or EVERY_S))
    except (TypeError, ValueError):
        raise DomainError("invalid", "the interval is a number of seconds") from None
    return [{"type": "capture/started", "every_s": every, "window": state["window"]}]


def decide_stop(state: dict, command: dict) -> list[dict]:
    """state: pid, alive, last_frame; command: reason (window gone, from the capture process itself), client."""
    if command.get("reason") == "window gone":
        return [{"type": "capture/stopped", "by": "capture", "panel": WINDOW_GONE}]
    px._local(command.get("client"))
    if not state.get("alive"):
        raise DomainError("not-found", "capture does not run")
    return [{"type": "capture/stopped", "by": "host", "pid": state["pid"], "frames": state.get("last_frame", 0)}]


def decide_tick(state: dict, command: dict) -> list[dict]:
    """The capture process's shot. state: last (the last kept frame), last_frame; command: at, changed (share of
    changed pixels against the last kept frame), line. While the window keeps changing, the unstable frame is
    replaced instead of piling up; once it has not changed for STABLE_S seconds it is stable."""
    last, at = state.get("last"), command["at"]
    if last is None or command["changed"] >= THRESHOLD:
        line = f"t-{command['line']}" if command.get("line") else None
        shot = {"type": "screen/captured", "file": frame_file(at), "at": at, "line": line, "by": "capture",
                "stable": False}
        if last is not None and not last.get("stable", True):
            return [{**shot, "frame": last["frame"], "replaced": True}]
        return [{**shot, "frame": f"s-{state.get('last_frame', 0) + 1}"}]
    if not last.get("stable", True) and _seconds(at) - _seconds(last["at"]) >= STABLE_S:
        return [{"type": "screen/frame-stable", "frame": last["frame"]}]
    return [{"type": "capture/tick-skipped", "reason": "unchanged", "threshold": f"{THRESHOLD:.0%}"}]


def decide_delete(state: dict, command: dict) -> list[dict]:
    """state: frames; command: frame, by (host, or an agent run), client."""
    px._local(command.get("client"))
    if command.get("by", "host") != "host":
        raise DomainError("forbidden", "only the host deletes a frame")
    f = state["frames"].get(command.get("frame"))
    if not f or f.get("deleted"):
        raise DomainError("not-found", f"no frame {command.get('frame')}")
    return [{"type": "screen/frame-deleted", "frame": f["frame"], "file": f.get("file"), "file_removed": True,
             "sources_show": f"{f['frame']} (видалено)"}]


# --- read model: the frames, from screens.jsonl ------------------------------------------------------------------

def frames(log: list[dict]) -> dict[str, dict]:
    """Frame id → its latest record, in the order frames were first taken. A captured event without `stable` (a
    manual shot) counts as stable."""
    out: dict[str, dict] = {}
    for e in log:
        if e.get("type") == "screen/captured" and e.get("frame"):
            out[e["frame"]] = {"stable": True, **{k: v for k, v in e.items() if k not in ("type", "replaced")}}
        elif e.get("type") == "screen/frame-stable" and e.get("frame") in out:
            out[e["frame"]]["stable"] = True
        elif e.get("type") == "screen/frame-deleted" and e.get("frame") in out:
            out[e["frame"]]["deleted"] = True
    return out


def live(fr: dict[str, dict]) -> list[dict]:
    """The frames not deleted, oldest first."""
    return [f for f in fr.values() if not f.get("deleted")]


def for_agent(fr: dict[str, dict], sent: set[str]) -> list[dict]:
    """Stable frames no run has been given yet, oldest first."""
    return [f for f in live(fr) if f.get("stable", True) and f["frame"] not in sent]


def last_number(fr: dict[str, dict]) -> int:
    return max((int(f[2:]) for f in fr if f[2:].isdigit()), default=0)


def view(window: dict, snap: dict, fr: dict[str, dict]) -> dict:
    """What the panel and `capture --status` say. window: capture.yaml; snap: the capture process's pid record,
    alive, status, log_tail; fr: the frames. Thumbnails: the latest frames, newest first."""
    rec, status, title = snap.get("record"), snap.get("status") or {}, window.get("title")
    shown = live(fr)
    base = {"window": window.get("window"), "title": title, "on": False, "frames": len(shown), "pid": None,
            "error": None, "thumbs": [{"frame": f["frame"], "at": (f.get("at") or "")[11:], "stable": f.get("stable")}
                                      for f in shown[::-1][:THUMBS]]}
    if snap.get("alive"):
        return {**base, "on": True, "pid": rec["pid"], "state": f"стежить за «{title}» кожні {rec.get('every_s')} с"}
    if rec:
        return {**base, "state": f"стеження зупинилося: {px._reason(snap.get('log_tail'))}"}
    return {**base, "error": status.get("error"),
            "state": f"вікно «{title}», не стежить" if window.get("window") else "вікно не вибрано"}


# --- effects: the chosen window, the tools ------------------------------------------------------------------------

def read_window(ws: Path) -> dict:
    try:
        data = yaml.safe_load((ws / WINDOW).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def write_window(ws: Path, event: dict) -> None:
    (ws / px.STATE).mkdir(exist_ok=True)
    (ws / WINDOW).write_text(yaml.safe_dump({k: event[k] for k in ("window", "title", "tool")}, allow_unicode=True),
                             encoding="utf-8")


def _run(args: list[str], timeout: float, cwd: Path | None = None) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout, cwd=cwd)
    except FileNotFoundError:
        raise DomainError("not-found", f"{args[0]} not found") from None
    except subprocess.TimeoutExpired:
        raise DomainError("failed", f"{args[0]} did not finish within {timeout:.0f} s") from None


def pick_window(timeout: float = 120) -> dict:
    """Linux: the host clicks the meeting window (xdotool selectwindow)."""
    run = _run(["xdotool", "selectwindow"], timeout)
    if run.returncode or not run.stdout.strip().isdigit():
        raise DomainError("failed", run.stderr.strip() or "no window picked")
    wid = hex(int(run.stdout.strip()))
    return {"id": wid, "title": window_title(wid) or ""}


def window_title(window: str) -> str | None:
    """The window's title, or None when the window is gone."""
    run = _run(["xdotool", "getwindowname", window], 10)
    return run.stdout.strip() if run.returncode == 0 else None


def shoot(args: list[str], cwd: Path, file: Path) -> None:
    """Run the capture command in the workspace; it must write `file`."""
    run = _run(args, 30, cwd)
    if run.returncode or not file.is_file():
        raise DomainError("failed", f"{args[0]}: {run.stderr.strip() or 'no screenshot written'}")


def scaled(src: Path, dst: Path, longest: int = AGENT_PX) -> Path:
    """A copy whose longer side is at most `longest` pixels (made once)."""
    if not dst.is_file():
        dst.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(src) as img:
            img.thumbnail((longest, longest))
            img.save(dst)
    return dst


def changed_share(a: Path, b: Path, size: tuple[int, int] = (160, 90)) -> float:
    """Share of pixels that differ visibly between two screenshots, compared downscaled and in grey."""
    with Image.open(a) as x, Image.open(b) as y:
        diff = ImageChops.difference(x.convert("L").resize(size), y.convert("L").resize(size))
    return sum(diff.histogram()[16:]) / (size[0] * size[1])
