"""Screens: a pop-up per screen with a PlantUML Salt mockup or a sketch drawn from the model (chapter `screens`;
review 2026-11-30, D7–D10).

A screen is shared by slices, so its description lives in the model's top-level ``screens:`` section::

    screens:
      catalogue:
        mockup: |                 # PlantUML Salt; the same text renders in Org (#+begin_src plantuml)
          @startsalt
          ...
        mockup_file: screens/catalogue.puml   # or a file inside the project
        image: https://…          # optional link

Mockups are rendered by the local ``plantuml`` only (never a server on the network), cached by the hash of their text
in ``.em-browser/cache/mockups/``, cleaned of scripts and outside links, and stopped after 10 s.
"""

from __future__ import annotations

import datetime
import hashlib
import os
import re
import shutil
import subprocess
from pathlib import Path

TIMEOUT = 10.0
NOT_FOUND = "PlantUML not found (Arch: pacman -S plantuml)"


def plantuml() -> str | None:
    return os.environ.get("ARCH_MEETING_PLANTUML") or shutil.which("plantuml")


def clean_svg(svg: str) -> str:
    """The SVG without anything that could run or reach out: scripts, event handlers, foreignObject, outside links."""
    svg = re.sub(r"<\?xml.*?\?>|<!DOCTYPE[^>]*>|<\?plantuml.*?\?>|<!--.*?-->", "", svg, flags=re.DOTALL)
    svg = re.sub(r"<script\b.*?</script\s*>|<script\b[^>]*/>", "", svg, flags=re.DOTALL | re.IGNORECASE)
    svg = re.sub(r"<foreignObject\b.*?</foreignObject\s*>", "", svg, flags=re.DOTALL | re.IGNORECASE)
    svg = re.sub(r"\son[a-zA-Z]+\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+)", "", svg)
    svg = re.sub(r"\s(?:xlink:)?href\s*=\s*(\"(?!#)[^\"]*\"|'(?!#)[^']*')", "", svg)
    return svg.strip()


def render(text: str, root: Path | None) -> dict:
    """A mockup as SVG: ``{svg, source, error, cached}``; on failure ``svg`` is None and the source is shown."""
    source = text.strip("\n")
    result = {"svg": None, "source": source, "error": None, "cached": False}
    cache = None
    if root is not None:
        cache = Path(root) / ".arch-meeting" / "cache" / "mockups"
        cached = cache / f"{hashlib.sha256(source.encode()).hexdigest()}.svg"
        if cached.exists():
            return {**result, "svg": cached.read_text(encoding="utf-8"), "cached": True}
    command = plantuml()
    if not command:
        return {**result, "error": NOT_FOUND}
    try:
        run = subprocess.run([command, "-tsvg", "-pipe"], input=source + "\n", capture_output=True, text=True,
                             timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        return {**result, "error": f"PlantUML took longer than {TIMEOUT:g} s"}
    except OSError as exc:
        return {**result, "error": f"PlantUML could not be started: {exc}"}
    if run.returncode != 0 or "<svg" not in run.stdout:
        first = next((line.strip() for line in run.stderr.splitlines() if line.strip()
                      and not line.strip().startswith("at ")), f"exit code {run.returncode}")
        return {**result, "error": f"PlantUML could not read the mockup: {first}"}
    svg = clean_svg(run.stdout)
    if cache is not None:
        cache.mkdir(parents=True, exist_ok=True)
        (cache / f"{hashlib.sha256(source.encode()).hexdigest()}.svg").write_text(svg, encoding="utf-8")
    return {**result, "svg": svg}


def mockup_text(entry: dict, model_dir: Path, root: Path | None) -> tuple[str | None, str | None]:
    """The mockup of a ``screens:`` entry, inline or from ``mockup_file`` inside the project; (text, error)."""
    if isinstance(entry.get("mockup"), str) and entry["mockup"].strip():
        return entry["mockup"], None
    if isinstance(entry.get("mockup_file"), str):
        import em_browser
        try:
            path = em_browser.confine(model_dir / entry["mockup_file"], root)
            return path.read_text(encoding="utf-8"), None
        except em_browser.OutsideProject:
            return None, f"outside project: {entry['mockup_file']}"
        except OSError as exc:
            return None, f"mockup file not readable: {exc}"
    return None, None


def _kind(value) -> str:
    if isinstance(value, bool):
        return "checkbox"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, (datetime.date, datetime.datetime)):
        return "date"
    if isinstance(value, list):
        return "list"
    return "text"


def _show(value) -> str:
    if isinstance(value, list):
        return ", ".join(_show(v) for v in value)
    if isinstance(value, dict):
        return ", ".join(f"{k} {_show(v)}" for k, v in value.items())
    if isinstance(value, str) and "\n" in value:
        return " ↵ ".join(line.strip() for line in value.splitlines() if line.strip())
    if isinstance(value, bool) or value is None:
        return {True: "yes", False: "no", None: "—"}[value]
    return str(value)


LONG = 80  # characters of a value shown in a sketch; the full text is on hover


def _cell(value) -> dict:
    text = _show(value)
    return {"text": text if len(text) <= LONG else text[:LONG - 1] + "…", "full": text if len(text) > LONG else None}


def _example(shows_read_model: str, slices: dict):
    return next((sc.get("then") for s in slices.values() if s.get("read_model") == shows_read_model
                 for sc in s.get("gt") or [] if sc.get("then") is not None), None)


def _records(example):
    """(columns, rows) when the example is a list of records, else None."""
    if isinstance(example, dict) and len(example) == 1:
        example = next(iter(example.values()))
    if isinstance(example, list) and example and all(isinstance(r, dict) for r in example):
        columns = list(dict.fromkeys(k for r in example for k in r if k != "type"))
        return columns, [[r.get(c) for c in columns] for r in example]
    return None


def _web_view(read_model: str, example) -> dict:
    view = {"read_model": read_model, "kind": "table", "columns": [], "rows": []}
    records = _records(example)
    if records:
        view["columns"], rows = records
        view["rows"] = [[_cell(v) for v in r] for r in rows]
    elif isinstance(example, dict) and len(example) == 1 and isinstance(next(iter(example.values())), list):
        view.update(kind="list", columns=[next(iter(example))], rows=[[_cell(v)] for v in next(iter(example.values()))])
    elif isinstance(example, dict):
        # Review 2026-12-02 (screen sketches) D3: one record is fields and values, not a one-row table.
        view.update(kind="fields", columns=["field", "value"], rows=[[_cell(k), _cell(v)] for k, v in example.items()])
    elif isinstance(example, list):
        view.update(kind="list", columns=[read_model], rows=[[_cell(v)] for v in example])
    return view


def _cli_of(scenario: dict) -> str | None:
    for part in (scenario.get("when"), scenario.get("params")):
        if isinstance(part, dict) and isinstance(part.get("cli"), str):
            return part["cli"]
    return None


def _outcome(scenario: dict) -> tuple[str, str] | None:
    """(kind, line): what the user sees after a command — its first event in words, or the refusal."""
    if scenario.get("then_error"):
        error = str(scenario["then_error"])
        return "error:" + error.split(":", 1)[0].strip(), f"error: {error}"
    events = scenario.get("then")
    if not isinstance(events, list):
        return None
    if not events:
        return "nothing", "(nothing changes)"
    event = events[0] if isinstance(events[0], dict) else {}
    words = humanize(event.get("type", "")).lower()
    detail = next(((k, v) for k, v in event.items() if k != "type"), None)
    line = words + (f" ({detail[0]} {_show(detail[1])})" if detail else "")
    return "event:" + str(event.get("type")), line if len(line) <= LONG else line[:LONG - 1] + "…"


def _terminal_lines(sends: list[dict], shows: list[dict], slices: dict) -> list[dict]:
    """Review 2026-12-02 (screen sketches) D2, D6: a terminal session — each command line, then each distinct outcome
    once; a read model's command line, then its example as output."""
    lines: list[dict] = []
    for send in sends:
        scenarios = [sc for s in slices.values() if s.get("command") == send["command"] for sc in s.get("gwt") or []
                     if isinstance(sc.get("when"), dict) and sc["when"].get("type") == send["command"]]
        groups: dict[str, list[dict]] = {}
        first = next((_cli_of(sc) for sc in scenarios if _cli_of(sc)), None)
        for sc in scenarios:
            groups.setdefault(_cli_of(sc) or first or "", []).append(sc)
        if not groups:
            groups[""] = []
        seen: set[str] = set()
        for cli, group in groups.items():
            if cli:
                lines.append({"kind": "command", "text": f"$ {cli}"})
            else:
                fields = list(dict.fromkeys(k for sc in group for k in sc["when"] if k not in ("type", "cli")))
                lines.append({"kind": "command", "text": "  ".join([send["command"], *fields])})
            for sc in group:
                out = _outcome(sc)
                if out and out[0] not in seen:
                    seen.add(out[0])
                    lines.append({"kind": "error" if out[0].startswith("error:") else "output", "text": out[1]})
    for show in shows:
        scenarios = [sc for s in slices.values() if s.get("read_model") == show["read_model"] for sc in s.get("gt") or []]
        cli = next((_cli_of(sc) for sc in scenarios if _cli_of(sc)), None)
        lines.append({"kind": "command", "text": f"$ {cli}" if cli else show["read_model"]})
        example = _example(show["read_model"], slices)
        records = _records(example)
        if records:
            columns, rows = records
            cells = [[str(c) for c in columns]] + [[_cell(v)["text"] for v in r] for r in rows]
            widths = [max(len(row[i]) for row in cells) for i in range(len(columns))]
            lines += [{"kind": "output", "text": "  ".join(c.ljust(w) for c, w in zip(row, widths)).rstrip()}
                      for row in cells]
        elif isinstance(example, dict):
            lines += [{"kind": "output", "text": f"{k}: {_cell(v)['text']}"} for k, v in example.items()]
        elif isinstance(example, list):
            lines += [{"kind": "output", "text": _cell(v)["text"]} for v in example]
    return lines


def screen_kind(entry: dict, sends: list[dict], shows: list[dict], slices: dict) -> str:
    """Review 2026-12-02 (screen sketches) D1: `kind` in the screens section wins; otherwise a screen is a terminal
    screen when at least half of its commands and read models have a command line in their scenarios."""
    if entry.get("kind") in ("web", "terminal"):
        return entry["kind"]
    parts = ([[sc for s in slices.values() if s.get("command") == x["command"] for sc in s.get("gwt") or []]
              for x in sends] +
             [[sc for s in slices.values() if s.get("read_model") == x["read_model"] for sc in s.get("gt") or []]
              for x in shows])
    with_cli = sum(any(_cli_of(sc) for sc in scenarios) for scenarios in parts)
    return "terminal" if parts and with_cli * 2 >= len(parts) else "web"


def sketch(sends: list[dict], shows: list[dict], slices: dict, kind: str = "web") -> dict:
    """D10: forms for the commands a screen sends, tables or lists for the read models it shows; a terminal screen
    gets a terminal session instead."""
    if kind == "terminal":
        return {"kind": "terminal", "lines": _terminal_lines(sends, shows, slices), "forms": [], "views": []}
    forms = []
    for send in sends:
        fields: dict[str, str] = {}
        for s in slices.values():
            if s.get("command") != send["command"]:
                continue
            for sc in s.get("gwt") or []:
                when = sc.get("when")
                if isinstance(when, dict) and when.get("type") == send["command"]:
                    for key, value in when.items():
                        if key not in ("type", "cli"):
                            fields.setdefault(str(key), _kind(value))
        forms.append({"command": send["command"], "button": humanize(send["command"]),
                      "inputs": [{"name": k, "kind": v} for k, v in fields.items()]})
    views = [_web_view(show["read_model"], _example(show["read_model"], slices)) for show in shows]
    return {"kind": "web", "forms": forms, "views": views}


def humanize(name: str) -> str:
    return " ".join(w[:1].upper() + w[1:] for w in re.split(r"[/\-_\s]+", str(name)) if w)


def views(data: dict, root: Path | None) -> list[dict]:
    """Every screen of the model, with what it sends and shows, its mockup (rendered), proposal and sketch."""
    slices = data["slices"]
    section = data.get("screensSection") or {}
    proposed = data.get("proposedScreens") or {}
    names = list(dict.fromkeys([s["screen"] for s in slices.values() if s.get("screen")] + list(section)))
    model_dir = Path(data.get("modelDir") or ".")
    result = []
    for name in names:
        users = [s for s in slices.values() if s.get("screen") == name]
        sends = [{"command": s["command"], "slice": s["id"]} for s in users
                 if s.get("command") and s.get("type") != "state-view"]
        shows = [{"read_model": s["read_model"], "slice": s["id"]} for s in users
                 if s.get("read_model") and s.get("type") == "state-view"]
        entry = section.get(name) if isinstance(section.get(name), dict) else {}
        image = entry.get("image") or next((s.get("screen_image") for s in users if s.get("screen_image")), None)
        image = image if isinstance(image, str) and re.match(r"https?://", image) else None
        text, error = mockup_text(entry, model_dir, root)
        mockup = render(text, root) if text else ({"svg": None, "source": "", "error": error, "cached": False}
                                                  if error else None)
        proposal = None
        if name in proposed and isinstance(proposed[name].get("mockup"), str):
            proposal = {"by": proposed[name]["by"], **render(proposed[name]["mockup"], root)}
        tabs = (["proposed"] if proposal else []) + (["mockup"] if mockup else []) + ["sketch"]
        result.append({"name": name, "target": f"screen:{name}", "chapter": users[0]["_chapter"] if users else None,
                       "channels": list(dict.fromkeys(c for s in users for c in s.get("channels") or [])),
                       "sends": sends, "shows": shows, "image": image, "mockup": mockup, "proposal": proposal,
                       "sketch": sketch(sends, shows, slices, screen_kind(entry, sends, shows, slices)),
                       "tabs": tabs})
    return result
