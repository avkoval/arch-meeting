"""Meeting series (review 2026-12-16-series-open-items D1–D3, D7, model chapter `series`).

A meetings home is a folder with ``arch-meetings.yaml`` (the fixed tag list) holding series folders. A series is one
topic (daily, lms, acme-arch) with ``series.yaml`` (type, project, language, solo, tags) and one dated workspace per
meeting (``2026-12-16_10.00``). A new meeting takes its settings from the previous one; a command-line option wins and
becomes the series' default. A folder already used for several meetings becomes a series with ``--adopt``.
"""

from __future__ import annotations

import datetime
import json
import re
import shutil
from pathlib import Path

import yaml

import language as lg
import meeting_types as mt
from meeting_types import DomainError

HOME_FILE = "arch-meetings.yaml"
SERIES_FILE = "series.yaml"
SETTINGS = ".arch-meeting-settings.yaml"
TAG = re.compile(r"[a-z0-9а-яіїєґ]+(?:-[a-z0-9а-яіїєґ]+)*")
CARRIED_FROM_PREVIOUS = ("type", "project", "language", "solo", "participants")


def _read(path: Path) -> dict:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def _check_tags(tags: list[str]) -> None:
    for t in tags:
        if not TAG.fullmatch(t):
            raise DomainError("invalid", "a tag is lower-case letters, digits and hyphens (e.g. architecture, "
                                         "data-export)")


# --- create-meetings-home --------------------------------------------------------------------------------------------

def find_home(start: Path) -> Path | None:
    """The nearest folder at or above ``start`` that is a meetings home."""
    for d in [start, *start.parents]:
        if (d / HOME_FILE).is_file():
            return d
    return None


def home_tags(home: Path | None) -> list[str]:
    return [str(t) for t in (_read(home / HOME_FILE).get("tags") or [])] if home else []


def decide_create_home(state: dict, command: dict) -> list[dict]:
    """state: home (the folder), inside (a home at or above it, or None); command: tags."""
    if state.get("inside"):
        where = "already a meetings home" if state["inside"] == state["home"] else \
            f"inside the meetings home {state['inside']}"
        raise DomainError("conflict", f"{state['home']} is {where}")
    tags = list(dict.fromkeys(command.get("tags") or []))
    _check_tags(tags)
    return [{"type": "home/created", "home": state["home"], "written_to": str(Path(state["home"]) / HOME_FILE),
             "tags": tags}]


def create_home(home: Path, tags: list[str]) -> list[dict]:
    home = home.expanduser().resolve()
    inside = find_home(home)
    events = decide_create_home({"home": str(home), "inside": str(inside) if inside else None}, {"tags": tags})
    home.mkdir(parents=True, exist_ok=True)
    (home / HOME_FILE).write_text(
        "# arch-meeting home: the series in this folder share one list of open items and this tag list.\n"
        + yaml.safe_dump({"tags": events[0]["tags"]}, allow_unicode=True, default_flow_style=None), encoding="utf-8")
    return events


# --- new-meeting -----------------------------------------------------------------------------------------------------

def meetings(folder: Path) -> list[Path]:
    """The series' meeting folders, oldest first (their names sort by date and time)."""
    if not folder.is_dir():
        return []
    return sorted((d for d in folder.iterdir() if d.is_dir() and (d / "board.yaml").is_file()), key=lambda d: d.name)


def meeting_name(at: datetime.datetime, taken: set[str]) -> str:
    name = at.strftime("%Y-%m-%d_%H.%M")
    n = 1
    while (name if n == 1 else f"{name}-{n}") in taken:
        n += 1
    return name if n == 1 else f"{name}-{n}"


def _previous_settings(board: dict) -> dict:
    return {"type": mt.meeting_type_of(board), "project": board.get("project"), "language": lg.language_of(board),
            "solo": bool(board.get("solo")), "participants": board.get("participants")}


def decide_new(state: dict, command: dict) -> list[dict]:
    """state: series (folder), name, is_project, is_meeting, conf (series.yaml or None), previous (the previous
    meeting's board settings or None), taken (meeting folder names), home, home_tags, at;
    command: type, project, tags, language, solo (each optional)."""
    folder = Path(state["series"])
    if state.get("is_project"):
        raise DomainError("conflict", f"{folder} is the project, not a series (e.g. arch-meeting new "
                                      f"{folder.parent}/meetings/{folder.name} --project {folder})")
    if state.get("is_meeting"):
        raise DomainError("conflict", f"{folder} is one meeting, not a series (arch-meeting new {folder} --adopt)")
    conf, previous = state.get("conf"), state.get("previous")
    given = {k: command[k] for k in ("type", "project", "language", "solo") if command.get(k) not in (None, False)}
    chosen, from_previous = {}, []
    for key in CARRIED_FROM_PREVIOUS:
        if key in given:
            chosen[key] = given[key]
        elif previous is not None and previous.get(key) is not None:
            chosen[key] = previous.get(key)
            from_previous.append(key)
        elif conf and conf.get(key) is not None:
            chosen[key] = conf[key]
    if not chosen.get("type"):
        raise DomainError("invalid", f"a new series needs --type ({' '.join(mt.TYPES)})")
    if chosen["type"] not in mt.TYPES:
        raise DomainError("invalid", f"type must be one of {' '.join(mt.TYPES)}")
    chosen.setdefault("language", lg.DEFAULT)
    chosen["solo"] = bool(chosen.get("solo")) and chosen["type"] == "architecture"
    home = state.get("home")
    tags = list(dict.fromkeys(command.get("tags") or (conf or {}).get("tags") or []))
    if home:
        _check_tags(tags)
        unknown = [t for t in tags if t not in state.get("home_tags", [])]
        if unknown:
            raise DomainError("invalid", f"{', '.join(unknown)} is not in the tag list "
                                         f"({', '.join(state.get('home_tags') or [])}); add it with "
                                         f"arch-meeting home {home} --tag {unknown[0]}")
    else:
        tags = []
    ws = folder / meeting_name(state["at"], set(state.get("taken") or []))
    events = []
    if conf is None:
        e = {"type": "series/created", "series": folder.name, "written_to": str(folder / SERIES_FILE),
             "meeting_type": chosen["type"], "project": chosen.get("project"), "language": chosen["language"],
             "solo": chosen["solo"], "home": home, "tags": tags}
        if not home:
            e["note"] = (f"no meetings home above {folder}: tags and the shared list are off "
                         "(arch-meeting home DIR)")
        events.append(e)
    events.append({"type": "meeting/started", "series": folder.name, "workspace": str(ws),
                   "language": chosen["language"], "solo": chosen["solo"],
                   "participants": chosen.get("participants"), "tags": tags,
                   **({"from_previous": from_previous} if previous is not None else {})})
    events.append({"type": "meeting/type-chosen", "meeting_type": chosen["type"]})
    if chosen.get("project"):
        events.append({"type": "meeting/project-linked", "project": str(chosen["project"])})
    return events


def _series_state(folder: Path, at: datetime.datetime) -> dict:
    found = meetings(folder)
    home = find_home(folder.parent)
    previous = _read(found[-1] / "board.yaml") if found else None
    return {"series": str(folder), "is_project": (folder / SETTINGS).is_file(),
            "is_meeting": (folder / "board.yaml").is_file(),
            "conf": _read(folder / SERIES_FILE) if (folder / SERIES_FILE).is_file() else None,
            "previous": _previous_settings(previous) if previous is not None else None,
            "taken": [p.name for p in folder.iterdir()] if folder.is_dir() else [],
            "home": str(home) if home else None, "home_tags": home_tags(home), "at": at}


def _write_series(folder: Path, values: dict) -> None:
    conf = _read(folder / SERIES_FILE)
    conf.update({k: v for k, v in values.items() if v is not None})
    (folder / SERIES_FILE).write_text(
        "# arch-meeting series: one topic, one dated workspace per meeting (arch-meeting new FOLDER).\n"
        + yaml.safe_dump(conf, allow_unicode=True, sort_keys=False, default_flow_style=None), encoding="utf-8")


def new_meeting(folder: Path, options: dict, at: datetime.datetime | None = None) -> list[dict]:
    """meeting/new: the series folder (created with the first meeting), the meeting's workspace, its board.yaml."""
    import arch_meeting as am
    folder = folder.expanduser().resolve()
    options = dict(options)
    if options.get("project"):
        options["project"] = str(Path(options["project"]).expanduser().resolve())
    events = decide_new(_series_state(folder, at or datetime.datetime.now()), options)
    started = next(e for e in events if e["type"] == "meeting/started")
    meeting_type = next(e for e in events if e["type"] == "meeting/type-chosen")["meeting_type"]
    project = next((e["project"] for e in events if e["type"] == "meeting/project-linked"), None)
    folder.mkdir(parents=True, exist_ok=True)
    _write_series(folder, {"type": meeting_type, "project": project, "language": started["language"],
                           "solo": started["solo"], "tags": started["tags"]})
    ws = Path(started["workspace"])
    am.init_workspace(ws, meeting_type)
    stamp = (at or datetime.datetime.now()).strftime("%d.%m.%Y")
    am.board_set(ws, "subtitle", f"{folder.name} · {stamp}")
    if project:
        am.board_set(ws, "project", project)
    if started["language"] != lg.DEFAULT:
        am.board_set(ws, "language", started["language"])
    if started["solo"]:
        am.board_set(ws, "solo", True)
    if started.get("participants"):
        am.board_set(ws, "participants", started["participants"])
    took = ", ".join(started.get("from_previous") or []) or "—"
    am.append_jsonl(ws / "log.jsonl", {"at": am.now(), "who": "people",
                                       "text": f"нова зустріч серії {folder.name}; з попередньої: {took}"})
    return events


def resolve_workspace(path: Path) -> tuple[Path, dict | None]:
    """The workspace `serve` opens: a meeting folder as it is, a series folder's latest meeting."""
    if (path / "board.yaml").is_file() or not path.is_dir():
        return path, None
    found = meetings(path)
    if not found:
        if (path / SERIES_FILE).is_file():
            raise DomainError("not-found", f"no meeting in {path} yet (arch-meeting new {path})")
        return path, None
    return found[-1], {"type": "meeting/opened", "workspace": str(found[-1]), "live": True}


# --- adopt-meeting-folder --------------------------------------------------------------------------------------------

def _first_at(folder: Path) -> datetime.datetime:
    """When the meeting began: the first line of its activity log, else when board.yaml was written."""
    try:
        with open(folder / "log.jsonl", encoding="utf-8") as f:
            for line in f:
                try:
                    return datetime.datetime.strptime(str(json.loads(line).get("at"))[:16], "%Y-%m-%d %H:%M")
                except (json.JSONDecodeError, ValueError, AttributeError):
                    continue
    except FileNotFoundError:
        pass
    return datetime.datetime.fromtimestamp((folder / "board.yaml").stat().st_mtime)


def decide_adopt(state: dict, command: dict | None = None) -> list[dict]:
    """state: folder, meeting (has board.yaml), running (agent / listen processes alive), first_at, files, board."""
    folder = Path(state["folder"])
    if not state.get("meeting"):
        raise DomainError("conflict", f"{folder} is not one meeting (no board.yaml); nothing to adopt")
    if state.get("running"):
        raise DomainError("conflict", "stop the agent and listening first (arch-meeting agent WS --stop; listen WS "
                                      "--stop)")
    board = state.get("board") or {}
    settings = _previous_settings(board)
    to = folder / meeting_name(state["first_at"], set(state.get("files") or []))
    return [{"type": "series/created", "series": folder.name, "meeting_type": settings["type"],
             "written_to": str(folder / SERIES_FILE), "home": None, "tags": [], "project": settings["project"],
             "language": settings["language"], "solo": settings["solo"]},
            {"type": "meeting/moved", "from": str(folder), "to": str(to), "files": list(state.get("files") or [])}]


def adopt_plan(folder: Path) -> list[dict]:
    import processes as px
    folder = folder.expanduser().resolve()
    meeting = (folder / "board.yaml").is_file()
    state = {"folder": str(folder), "meeting": meeting,
             "running": [p for p in ("agent", "listen") if meeting and px.snapshot(folder, p)["alive"]],
             "first_at": _first_at(folder) if meeting else None,
             "files": sorted(p.name for p in folder.iterdir()) if folder.is_dir() else [],
             "board": _read(folder / "board.yaml")}
    events = decide_adopt(state)
    home = find_home(folder.parent)
    events[0]["home"] = str(home) if home else None
    return events


def adopt(folder: Path, plan: list[dict]) -> list[dict]:
    """Moves the folder's content into its first dated meeting and writes series.yaml."""
    folder = folder.expanduser().resolve()
    moved = plan[1]
    to = Path(moved["to"])
    to.mkdir()
    for name in moved["files"]:
        shutil.move(str(folder / name), str(to / name))
    created = plan[0]
    _write_series(folder, {"type": created["meeting_type"], "project": created["project"],
                           "language": created["language"], "solo": created["solo"], "tags": created["tags"]})
    return plan
