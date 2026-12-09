"""Diagrams next to the event model (review examples/em-browser/review-2026-12-03-diagrams.org).

Attached diagrams come from the model's ``diagrams:`` section, written in any diagram language whose tool is installed
(D1, D8, D11); derived diagrams are drawn from the model itself: the context map (D4), each slice's sequence (D5), a
mind map (Q2). Everything is rendered here, at generation time, by local commands to cleaned SVG; the page never runs a
diagram library. ``em-browser tools`` says which formats render on this computer (D12).
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import screens

FORMATS = {
    "plantuml": {"tools": ["plantuml"], "ext": (".puml", ".plantuml", ".pu"), "name": "PlantUML",
                 "hint": "Arch: pacman -S plantuml; macOS: brew install plantuml"},
    "d2": {"tools": ["d2"], "ext": (".d2",), "name": "D2",
           "hint": "Arch: pacman -S d2; macOS: brew install d2"},
    "graphviz": {"tools": ["dot"], "ext": (".dot", ".gv"), "name": "Graphviz",
                 "hint": "Arch: pacman -S graphviz; macOS: brew install graphviz"},
    "mermaid": {"tools": ["mmdc", "drawio"], "ext": (".mmd", ".mermaid"), "name": "Mermaid",
                "hint": "npm install -g @mermaid-js/mermaid-cli, or install draw.io desktop"},
    "drawio": {"tools": ["drawio"], "ext": (".drawio",), "name": "draw.io",
               "hint": "Arch: AUR drawio-desktop; macOS: brew install --cask drawio"},
}
TIMEOUTS = {"drawio": 60, "mmdc": 60}       # these start a browser engine; the others answer in well under 10 s
TIMEOUT = 10
KINDS = ("sequence", "activity", "state", "component", "c4", "deployment", "mindmap", "context", "other")
MESSAGE = re.compile(r"(?<![\w./-])([a-z][a-z0-9-]*/[a-z][a-z0-9-]*)(?![\w/.-])")
_versions: dict[str, str | None] = {}


# --- tools -------------------------------------------------------------------------------------------------------

def tool_path(tool: str) -> str | None:
    """A tool's command: ``ARCH_MEETING_<TOOL>`` (empty means missing), then PATH, then draw.io's macOS app."""
    override = os.environ.get(f"ARCH_MEETING_{tool.upper().replace('.', '')}")
    if override is not None:
        return override or None
    if tool == "plantuml":
        return screens.plantuml()
    found = shutil.which(tool)
    if not found and tool == "drawio":
        found = shutil.which("draw.io")
        mac = Path("/Applications/draw.io.app/Contents/MacOS/draw.io")
        if not found and sys.platform == "darwin" and mac.exists():
            found = str(mac)
    return found


def version(tool: str) -> str | None:
    if tool not in _versions:
        path = tool_path(tool)
        flag = {"plantuml": "-version", "dot": "-V"}.get(tool, "--version")
        found = None
        if path:
            try:
                run = subprocess.run([path, flag], capture_output=True, text=True, timeout=20)
                found = next(iter(re.findall(r"\d+(?:\.\d+)+", run.stdout + run.stderr)), None)
            except (OSError, subprocess.TimeoutExpired):
                found = None
        _versions[tool] = found
    return _versions[tool]


def renderer(fmt: str) -> str | None:
    """The tool that renders a format here, or None."""
    return next((t for t in FORMATS[fmt]["tools"] if tool_path(t)), None)


def tools(versions: bool = True) -> list[dict]:
    """list-diagram-tools: each format, its tool and version, whether it renders here, how to install it. Versions
    start each tool once (PlantUML a JVM, draw.io a whole app), so only `em-browser tools` asks for them."""
    listed = []
    for fmt, spec in FORMATS.items():
        tool = renderer(fmt)
        entry = {"format": fmt, "name": spec["name"], "tool": tool or spec["tools"][0], "installed": bool(tool),
                 "version": version(tool) if tool and versions else None}
        if tool and tool != spec["tools"][0]:
            entry["via"] = tool
        if not tool:
            entry["hint"] = spec["hint"]
        listed.append(entry)
    return listed


def available() -> list[str]:
    return [t["format"] for t in tools(versions=False) if t["installed"]]


def summary_line() -> str:
    """``diagrams: plantuml, d2, mermaid (via drawio); missing: graphviz`` — for the reviewer's start and agents."""
    listed = tools(versions=False)
    ok = [t["format"] + (f" (via {t['via']})" if t.get("via") else "") for t in listed if t["installed"]]
    missing = [t["format"] for t in listed if not t["installed"]]
    return f"diagrams: {', '.join(ok) or 'none'}; missing: {', '.join(missing) or 'none'}"


# --- rendering ---------------------------------------------------------------------------------------------------

def clean_drawio_svg(svg: str) -> str:
    """draw.io keeps its labels as HTML in foreignObject: keep that, but nothing that loads or runs anything."""
    svg = re.sub(r"<\?xml.*?\?>|<!DOCTYPE[^>]*>|<!--.*?-->", "", svg, flags=re.DOTALL)
    svg = re.sub(r"<(script|iframe|object|embed|link|meta|style)\b.*?(</\1\s*>|/>)", "", svg,
                 flags=re.DOTALL | re.IGNORECASE)
    svg = re.sub(r"<(img|image|video|audio|source)\b[^>]*>", "", svg, flags=re.IGNORECASE)
    svg = re.sub(r"\son[a-zA-Z]+\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+)", "", svg)
    svg = re.sub(r"\s(?:xlink:)?(?:href|src)\s*=\s*(\"(?!#)[^\"]*\"|'(?!#)[^']*')", "", svg)
    svg = re.sub(r"url\(\s*['\"]?(?!#)[^)]*\)", "none", svg)
    return svg.strip()


def _cache(root: Path | None, fmt: str, source: str) -> Path | None:
    if root is None:
        return None
    return Path(root) / ".arch-meeting" / "cache" / "diagrams" / (
        hashlib.sha256(f"{fmt}\n{source}".encode()).hexdigest() + ".svg")


def plantuml_failed(svg: str) -> bool:
    """PlantUML draws its errors (a missing include, a syntax error) as a picture with its version banner."""
    return bool(re.search(r"PlantUML version \d", svg))


def _run(fmt: str, tool: str, path: str, source: str) -> tuple[str | None, str | None]:
    """(svg, error) from one local command."""
    timeout = TIMEOUTS.get(tool, TIMEOUT)
    try:
        if tool in ("mmdc", "drawio"):          # these work on files
            with tempfile.TemporaryDirectory() as folder:
                ext = {"mermaid": ".mmd", "drawio": ".drawio"}[fmt]
                src, out = Path(folder) / f"diagram{ext}", Path(folder) / "diagram.svg"
                src.write_text(source, encoding="utf-8")
                argv = ([path, "-i", str(src), "-o", str(out)] if tool == "mmdc"
                        else [path, "-x", "-f", "svg", "-o", str(out), str(src)])
                run = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
                svg = out.read_text(encoding="utf-8") if out.exists() else ""
        else:
            argv = {"plantuml": [path, "-tsvg", "-pipe"], "d2": [path, "-", "-"], "dot": [path, "-Tsvg"]}[tool]
            run = subprocess.run(argv, input=source + "\n", capture_output=True, text=True, timeout=timeout)
            svg = run.stdout
    except subprocess.TimeoutExpired:
        return None, f"{tool} took longer than {timeout} s"
    except OSError as exc:
        return None, f"{tool} could not be started: {exc}"
    if tool == "plantuml" and (run.returncode or plantuml_failed(svg)):
        lines = [line.strip() for line in run.stderr.splitlines() if line.strip()]
        where = f"line {lines[1]}: " if len(lines) > 2 and lines[0] == "ERROR" and lines[1].isdigit() else ""
        reason = lines[2] if where else next(iter(lines), f"exit code {run.returncode}")
        return None, f"PlantUML could not read the diagram: {where}{reason}"
    if "<svg" not in svg:
        first = next((line.strip() for line in run.stderr.splitlines() if line.strip()
                      and not line.strip().startswith("at ")), f"exit code {run.returncode}")
        return None, f"{FORMATS[fmt]['name']} could not read the diagram: {first}"
    return (clean_drawio_svg(svg) if tool == "drawio" else screens.clean_svg(svg)), None


_INCLUDE = re.compile(r"^[ \t]*!include(?:_once)?[ \t]+([^<\s][^\s!]*)[ \t]*$", re.MULTILINE)


def inline_includes(text: str, base: Path, depth: int = 0) -> str:
    """PlantUML gets the source on stdin or from a temporary folder, so a local ``!include _style.iuml`` is read here,
    relative to the diagram's own folder; library includes (``<C4/C4>``), URLs and missing files stay for PlantUML."""
    def one(m: re.Match) -> str:
        name = m.group(1)
        if depth > 5 or "://" in name:
            return m.group(0)
        path = base / name
        try:
            body = path.read_text(encoding="utf-8")
        except OSError:
            return m.group(0)
        return inline_includes(re.sub(r"(?m)^[ \t]*@(start|end)\w*.*$", "", body), path.parent, depth + 1)
    return _INCLUDE.sub(one, text)


def render(fmt: str, text: str, root: Path | None) -> dict:
    """A diagram as SVG: ``{svg, source, error, format, tool, cached}``; on failure the source is shown."""
    source = text.strip("\n")
    result = {"svg": None, "source": source, "error": None, "format": fmt, "tool": None, "cached": False}
    if fmt not in FORMATS:
        return {**result, "error": f"format is one of {', '.join(FORMATS)}"}
    cached = _cache(root, fmt, source)
    if cached is not None and cached.exists():
        return {**result, "svg": cached.read_text(encoding="utf-8"), "cached": True}
    tool = renderer(fmt)
    if not tool:
        names = " or ".join(FORMATS[fmt]["tools"])
        return {**result, "error": f"{FORMATS[fmt]['name']} needs {names}, not found here ({FORMATS[fmt]['hint']})"}
    svg, error = _run(fmt, tool, tool_path(tool), source)
    if error:
        return {**result, "tool": tool, "error": error}
    if cached is not None:
        cached.parent.mkdir(parents=True, exist_ok=True)
        cached.write_text(svg, encoding="utf-8")
    return {**result, "svg": svg, "tool": tool}


def render_plantuml_batch(texts: dict[str, str], root: Path | None) -> dict[str, dict]:
    """Many PlantUML diagrams with one JVM: the cached ones are read, the rest rendered together (sequences of every
    slice would otherwise start Java once per slice)."""
    results, missing = {}, {}
    for key, text in texts.items():
        source = text.strip("\n")
        cached = _cache(root, "plantuml", source)
        if cached is not None and cached.exists():
            results[key] = {"svg": cached.read_text(encoding="utf-8"), "source": source, "error": None,
                            "format": "plantuml", "tool": None, "cached": True}
        else:
            missing[key] = source
    path = tool_path("plantuml")
    if len(missing) > 1 and path:
        with tempfile.TemporaryDirectory() as folder:
            names = {key: Path(folder) / f"d{i}.puml" for i, key in enumerate(missing)}
            for key, file in names.items():
                file.write_text(missing[key] + "\n", encoding="utf-8")
            try:
                subprocess.run([path, "-tsvg", *map(str, names.values())], capture_output=True, text=True,
                               timeout=TIMEOUT + 2 * len(names))
            except (OSError, subprocess.TimeoutExpired):
                pass
            for key, file in names.items():
                svg_file = file.with_suffix(".svg")
                if svg_file.exists() and "<svg" in (svg := svg_file.read_text(encoding="utf-8")) \
                        and not plantuml_failed(svg):
                    svg = screens.clean_svg(svg)
                    cached = _cache(root, "plantuml", missing[key])
                    if cached is not None:
                        cached.parent.mkdir(parents=True, exist_ok=True)
                        cached.write_text(svg, encoding="utf-8")
                    results[key] = {"svg": svg, "source": missing[key], "error": None, "format": "plantuml",
                                    "tool": "plantuml", "cached": False}
    for key, source in missing.items():      # one at a time: no batch, or what the batch could not draw (its error)
        if key not in results:
            results[key] = render("plantuml", source, root)
    return results


def derived_enabled() -> bool:
    """Derived diagrams are drawn unless ARCH_MEETING_DERIVED_DIAGRAMS=0 (the test suite builds hundreds of pages)."""
    return os.environ.get("ARCH_MEETING_DERIVED_DIAGRAMS", "1") != "0"


# --- attached diagrams (D1, D3) -----------------------------------------------------------------------------------

def format_of(entry: dict) -> str | None:
    """``format:``, else the file extension, else what an inline text looks like (D8)."""
    if entry.get("format"):
        return str(entry["format"])
    name = str(entry.get("file") or "")
    if name:
        return next((fmt for fmt, spec in FORMATS.items() if name.endswith(spec["ext"])), None)
    text = str(entry.get("source") or "").lstrip()
    if not text:
        return None
    if re.match(r"@start", text):
        return "plantuml"
    if text.startswith("<mxfile") or text.startswith("<mxGraphModel"):
        return "drawio"
    if re.match(r"(strict\s+)?(di)?graph\b[^{\n]*\{", text):
        return "graphviz"
    if re.match(r"(graph|flowchart)\s+(TD|TB|BT|RL|LR)\b|(sequenceDiagram|classDiagram|stateDiagram|erDiagram|"
                r"gantt|pie|mindmap|journey|C4Context)\b", text):
        return "mermaid"
    return "d2"


def known_messages(slices: dict) -> set[str]:
    names = set()
    for s in slices.values():
        names.update(str(x) for x in [s.get("command"), *(s.get("events") or [])] if x)
    return names


def stale_names(text: str, known: set[str]) -> list[str]:
    """Message-like names (context/name) in a diagram's text that the model does not have: a hint, not a check."""
    return sorted({m for m in MESSAGE.findall(text) if m not in known})


def attached(data: dict, root: Path | None) -> tuple[list[dict], list[str]]:
    """Every entry of the diagrams section, rendered, with the cards it is about and its warnings."""
    section = data.get("diagramsSection") or {}
    model_dir = Path(data.get("modelDir") or ".")
    slices, screens_used = data["slices"], {s.get("screen") for s in data["slices"].values()}
    chapters = {c["id"] for c in data["chapters"]}
    known = known_messages(slices)
    result, warnings = [], []
    for did, entry in section.items():
        entry = entry if isinstance(entry, dict) else {}
        item = {"id": str(did), "title": str(entry.get("title") or did), "kind": str(entry.get("kind") or "other"),
                "format": format_of(entry), "about": [], "image": None, "rendered": None, "stale": [],
                "file": entry.get("file")}
        for ref in entry.get("about") or []:
            kind, _, name = str(ref).partition(":")
            exists = {"slice": name in slices, "chapter": name in chapters, "screen": name in screens_used}.get(kind)
            if exists:
                item["about"].append({"kind": kind, "name": name})
            else:
                warnings.append(f"diagram {did}: {kind} {name} is not in the model")
        image = entry.get("image")
        if isinstance(image, str) and re.match(r"https?://", image):
            item["image"] = image
        text, error = None, None
        if entry.get("file"):
            try:
                import em_browser
                path = em_browser.confine(model_dir / str(entry["file"]), root)
                text = path.read_text(encoding="utf-8")
            except em_browser.OutsideProject:
                error = "outside project"
            except OSError as exc:
                error = f"diagram file not readable: {exc}"
        elif isinstance(entry.get("source"), str):
            text = entry["source"]
        if error:
            item["rendered"] = {"svg": None, "source": "", "error": error}
        elif text is not None:
            if item["format"] is None:
                item["rendered"] = {"svg": None, "source": text, "error": f"format is one of {', '.join(FORMATS)}"}
            else:
                item["rendered"] = render(item["format"], text, root)
            item["stale"] = stale_names(text, known)
        elif not item["image"]:
            warnings.append(f"diagram {did}: needs a file, a source or an image link")
        result.append(item)
    return result, warnings


# --- derived diagrams (D4, D5, Q2) -------------------------------------------------------------------------------

def context_of(message: str) -> str:
    return message.split("/", 1)[0] if "/" in message else message


def contexts(slices: dict) -> tuple[dict, list[dict], dict]:
    """(contexts {name: {commands, events, external}}, flows [{from, to, via}], read models {name: [contexts]})."""
    found: dict[str, dict] = {}
    producer: dict[str, str] = {}

    def box(name):
        return found.setdefault(name, {"commands": [], "events": [], "external": False})
    for s in slices.values():
        if s.get("type") == "state-view":
            continue
        if s.get("command"):
            ctx = box(context_of(s["command"]))
            ctx["commands"].append(s["command"])
            ctx.setdefault("kinds", set()).add(s.get("type"))
        for ev in s.get("events") or []:
            box(context_of(ev))["events"].append(ev)
            producer.setdefault(ev, context_of(ev))
    reads = {}
    for s in slices.values():
        if s.get("type") == "state-view" and s.get("read_model"):
            reads.setdefault(s["read_model"], set()).update(context_of(e) for e in s.get("events") or [])
    flows = []
    for s in slices.values():
        if s.get("type") == "automation" and s.get("command"):
            target = context_of(s["command"])
            for source in sorted(reads.get(s.get("read_model"), set())):
                if source != target:
                    flows.append({"from": source, "to": target, "via": f"{s['id']} (automation)"})
        if s.get("type") == "translation" and s.get("command"):
            source = context_of(s["command"])
            for ev in s.get("events") or []:
                if context_of(ev) != source:
                    flows.append({"from": source, "to": context_of(ev), "via": s["id"]})
    for c in found.values():
        # an external system: every command of the context comes in through a translation (an adapter)
        c["external"] = c.pop("kinds", set()) == {"translation"}
        c["commands"] = list(dict.fromkeys(c["commands"]))
        c["events"] = list(dict.fromkeys(c["events"]))
    shared = {rm: sorted(cs) for rm, cs in reads.items() if len(cs) > 1}
    return found, list({(f["from"], f["to"], f["via"]): f for f in flows}.values()), shared


def _key(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", name)


def _q(text: str) -> str:
    return '"' + str(text).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _counts(c: dict) -> str:
    parts = [f"{len(c['commands'])} command{'s' * (len(c['commands']) != 1)}" if c["commands"] else "",
             f"{len(c['events'])} event{'s' * (len(c['events']) != 1)}" if c["events"] else ""]
    return " · ".join(p for p in parts if p)


def context_map_d2(slices: dict, detail: bool = True) -> str:
    """The context map in D2; ``detail`` lists every command and event, else each context shows its counts (the
    whole model would be too tall to read)."""
    found, flows, shared = contexts(slices)
    lines = ["direction: right"]
    for name, c in found.items():
        title = name + (" (external)" if c["external"] else "")
        if not detail:
            lines.append(f"{_key(name)}: \"{title}\\n{_counts(c)}\""
                         + (" {style.stroke-dash: 4}" if c["external"] else ""))
            continue
        lines.append(f"{_key(name)}: {{")
        lines.append(f"  label: {_q(title)}")
        if c["external"]:
            lines.append("  style.stroke-dash: 4")
        for i, cmd in enumerate(c["commands"]):
            lines.append(f"  c{i}: {_q(cmd)} {{style.fill: \"#A7C7E7\"}}")
        for i, ev in enumerate(c["events"]):
            lines.append(f"  e{i}: {_q(ev)} {{style.fill: \"#F5A65B\"}}")
        lines.append("}")
    for rm, cs in shared.items():
        lines.append(f"rm_{_key(rm)}: {_q(rm)} {{style.fill: \"#C5E8A0\"}}")
        lines += [f"{_key(c)} -> rm_{_key(rm)}" for c in cs if c in found]
    lines += [f"{_key(f['from'])} -> {_key(f['to'])}: {_q(f['via'])}" for f in flows
              if f["from"] in found and f["to"] in found]
    return "\n".join(lines) + "\n"


def context_map_plantuml(slices: dict, detail: bool = True) -> str:
    found, flows, shared = contexts(slices)
    lines = ["@startuml", "left to right direction", "skinparam shadowing false"]
    for name, c in found.items():
        style = " #line.dashed" if c["external"] else ""
        if not detail:
            label = name + (" (external)" if c["external"] else "") + "\\n" + _counts(c)
            lines.append(f"rectangle {_q(label)} as ctx_{_key(name)}{style}")
            continue
        lines.append(f"rectangle {_q(name + (' (external)' if c['external'] else ''))} as ctx_{_key(name)}{style} {{")
        lines += [f"  rectangle {_q(cmd)} as ctx_{_key(name)}_c{i} #A7C7E7" for i, cmd in enumerate(c["commands"])]
        lines += [f"  rectangle {_q(ev)} as ctx_{_key(name)}_e{i} #F5A65B" for i, ev in enumerate(c["events"])]
        lines.append("}")
    for rm, cs in shared.items():
        lines.append(f"rectangle {_q(rm)} as rm_{_key(rm)} #C5E8A0")
        lines += [f"ctx_{_key(c)} --> rm_{_key(rm)}" for c in cs if c in found]
    lines += [f"ctx_{_key(f['from'])} --> ctx_{_key(f['to'])} : {f['via']}" for f in flows
              if f["from"] in found and f["to"] in found]
    return "\n".join(lines + ["@enduml"]) + "\n"


def context_map(slices: dict, root: Path | None) -> dict:
    """D10: drawn with D2 when it is installed, else with PlantUML."""
    if renderer("d2"):
        return render("d2", context_map_d2(slices), root)
    return render("plantuml", context_map_plantuml(slices), root)


def _fields(message: dict, skip=(), limit: int = 2) -> str:
    fields = [(k, v) for k, v in message.items() if k not in ("type", "cli", *skip)]
    shown = ", ".join(f"{k} {screens._show(v)}" for k, v in fields[:limit])
    return f" ({shown}{', …' if len(fields) > limit else ''})" if fields else ""


def sequence_text(s: dict) -> str:
    """derive-slice-sequence: a slice as a PlantUML sequence, from its first successful scenario; refusals as alt."""
    p = lambda name: _q(name)
    lines = ["@startuml", "skinparam shadowing false", "hide footbox"]
    kind = s.get("type")
    scenarios = [sc for sc in (s.get("gwt") or []) if isinstance(sc, dict)]
    ok = next((sc for sc in scenarios if not sc.get("then_error") and isinstance(sc.get("when"), dict)), None)
    refusals = [sc for sc in scenarios if sc.get("then_error")]
    if kind == "state-view":
        rm, screen = s.get("read_model") or s["id"], s.get("screen")
        example = next((sc.get("then") for sc in s.get("gt") or [] if isinstance(sc, dict) and sc.get("then")), None)
        for ev in s.get("events") or []:
            lines.append(f"{p(context_of(ev))} -> {p(rm)} : {ev}")
        if screen:
            shown = _fields(example) if isinstance(example, dict) else ""
            lines.append(f"{p(rm)} -> {p(screen)} : {rm}{shown}")
    elif s.get("command"):
        cmd, ctx = s["command"], context_of(s["command"])
        if kind == "automation":
            rm = s.get("read_model") or "todo list"
            lines += [f"participant {p(rm)}", f"participant processor", f"{p(rm)} -> processor : todo",
                      f"processor -> {p(ctx)} : {cmd}"]
            caller = "processor"
        elif kind == "translation":
            lines += ["participant external", f"external -> {p(ctx)} : {cmd}"]
            caller = "external"
        else:
            screen = s.get("screen") or "client"
            lines.insert(3, "actor User")
            when = ok["when"] if ok else {}
            lines += [f"User -> {p(screen)} : {cmd}{_fields(when)}", f"{p(screen)} -> {p(ctx)} : {cmd}"]
            caller = screen
        events = ok.get("then") if ok and isinstance(ok.get("then"), list) else []
        when_keys = set((ok or {}).get("when", {}) or {})
        produced = [e for e in events if isinstance(e, dict) and e.get("type")] or [
            {"type": e} for e in s.get("events") or []]
        for ev in produced:
            lines.append(f"{p(ctx)} -> {p(ctx)} : {ev['type']}{_fields(ev, skip=tuple(when_keys))}")
        for i, sc in enumerate(refusals):
            lines.append(f"{'alt' if i == 0 else 'else'} {sc.get('name', 'refused')}")
            lines.append(f"  {p(ctx)} --> {p(caller)} : rejected: {str(sc['then_error']).split(':', 1)[0]}")
        if refusals:
            lines.append("end")
    return "\n".join(lines + ["@enduml"]) + "\n"


def mindmap_text(data: dict) -> str:
    """derive-model-mindmap: chapters, slices and their messages; a slice for later says so."""
    lines = ["@startmindmap", f"* {data['title']}"]
    for chapter in data["chapters"]:
        lines.append(f"** {data['titles'].get(chapter['id'], chapter['id'])}")
        for sid in chapter["slices"]:
            s = data["slices"][sid]
            lines.append(f"*** {sid}{' (later)' if s.get('_later') else ''}")
            messages = ([s.get("read_model")] if s.get("type") == "state-view"
                        else [s.get("command"), *(s.get("events") or [])])
            lines += [f"**** {m}" for m in messages if m]
    return "\n".join(lines + ["@endmindmap"]) + "\n"


def views(data: dict, root: Path | None) -> dict:
    """Everything the Diagrams view, the slice panels and the chapter index show."""
    items, warnings = attached(data, root)
    result = {"attached": items, "warnings": warnings, "tools": tools(versions=False), "contextMap": None,
              "chapterMaps": {},
              "mindmap": None, "sequences": {}}
    if not derived_enabled():
        return result
    slices = data["slices"]
    maps = {"": slices}
    if len(data["chapters"]) > 1:
        maps.update({c["id"]: {sid: slices[sid] for sid in c["slices"]} for c in data["chapters"]})
    texts = {"mindmap": mindmap_text(data)}
    texts.update({f"seq:{sid}": sequence_text(s) for sid, s in slices.items()
                  if not s.get("_proposal") or s["_proposal"].get("kind") != "proposed"})
    with_d2 = bool(renderer("d2"))
    if not with_d2:
        texts.update({f"map:{c}": context_map_plantuml(own, detail=bool(c)) for c, own in maps.items()})
    drawn = render_plantuml_batch(texts, root)
    for chapter, own in maps.items():
        shown = (render("d2", context_map_d2(own, detail=bool(chapter)), root) if with_d2
                 else drawn[f"map:{chapter}"])
        if chapter:
            result["chapterMaps"][chapter] = shown
        else:
            result["contextMap"] = shown
    result["mindmap"] = drawn["mindmap"]
    result["sequences"] = {key[4:]: r for key, r in drawn.items() if key.startswith("seq:")}
    return result


def cli(argv: list[str]) -> int:
    """``em-browser tools [--json]``: the diagram formats that render on this computer."""
    import argparse
    import json
    ap = argparse.ArgumentParser(prog="em-browser tools",
                                 description="Which diagram formats render on this computer, with which tool.")
    ap.add_argument("--json", action="store_true", help="print the list as JSON (for agents)")
    a = ap.parse_args(argv[1:] if argv and argv[0] == "tools" else argv)
    listed = tools()
    if a.json:
        print(json.dumps({"tools": listed, "formats_available": [t["format"] for t in listed if t["installed"]]},
                         indent=2))
        return 0
    for t in listed:
        if t["installed"]:
            print(f"{t['format']:9} {t['tool']} {t['version'] or ''}".rstrip())
        else:
            print(f"{t['format']:9} missing — {t['hint']}")
    return 0
