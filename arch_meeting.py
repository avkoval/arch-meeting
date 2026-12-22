#!/usr/bin/env python
"""arch-meeting: a live architecture-discussion board.

A workspace folder holds architecture variants (``variants/<id>/variant.yaml`` plus diagram files in any format
``diagrams.py`` renders). The server shows one tab per variant, compares two side by side, zooms a diagram, and
pushes every change of the workspace to all open pages over Datastar SSE. A sidebar sends requests to an AI agent
(Claude Code headless, one resumed session) and follows the meeting transcript from voice-to-clip; the agent answers
into ``advice.yaml`` and proposes changes as new variant folders. See AGENTS.md.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import datetime
import hashlib
import importlib.metadata
import json
import os
import re
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from pathlib import Path
from urllib.parse import quote

import yaml
from jinja2 import Environment, FileSystemLoader, select_autoescape

import capture as cap
import diagrams
import stage
import mcp_inbox
import meeting_types as mt
import processes as px
import language as lg
import meet
import lanes as ln
import project as pj
import providers as pv
import series as sr
from meeting_types import DomainError

HERE = Path(__file__).resolve().parent
UI = HERE / "arch_meeting_ui"
INSTRUCTIONS = HERE / "AGENTS.md"
TYPE_INSTRUCTIONS = HERE / "agents"
ADVICE_KINDS = ("suggestion", "risk", "question", "argument", "answer", "gap")
LOCAL = ("127.0.0.1", "::1", "localhost")
STATE = ".arch-meeting"
STATUSES = ("draft", "discussed", "preferred", "rejected")
KINDS = ("as-is", "to-be", "proposal", "alternative")
TITLE = re.compile(r"^\s*(?:'|#|%%|//)\s*title:\s*(.+?)\s*$")
HEADER = re.compile(r"^\s*(?:'|#|%%|//)\s*(level|system):\s*(.+?)\s*$")   # C4 convention (review 2026-12-14 D18)
C4_LEVELS = ("C1", "C2", "C3")
EXT = {ext: fmt for fmt, spec in diagrams.FORMATS.items() for ext in spec["ext"]}


def now() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def read_yaml(path: Path, default):
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except yaml.YAMLError as exc:
        if isinstance(default, dict):
            return {"__error__": f"{path.name}: {exc}"}
        return [{"text": f"{path.name} не читається: {exc}", "kind": "risk"}]
    return default if data is None else data


def read_jsonl(path: Path) -> list[dict]:
    out = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    except FileNotFoundError:
        pass
    return [o for o in out if isinstance(o, dict)]


def append_jsonl(path: Path, item: dict) -> None:
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(item, ensure_ascii=False) + "\n")


def state_dir(ws: Path) -> Path:
    d = ws / STATE
    d.mkdir(exist_ok=True)
    if not (d / ".gitignore").exists():
        (d / ".gitignore").write_text("*\n")
    return d


# --- workspace ---------------------------------------------------------------------------------------------------

def diagram_title(path: Path, text: str) -> str:
    for line in text.splitlines()[:3]:
        if m := TITLE.match(line):
            return m.group(1)
    return path.stem


def diagram_c4(text: str) -> dict:
    """The C4 level and system named in a diagram's header lines (``# level: C2``, ``# system: Портал``)."""
    found = {"level": None, "system": None}
    for line in text.splitlines()[:6]:
        if m := HEADER.match(line):
            found[m.group(1)] = m.group(2)
    level, system = found["level"], found["system"]
    badge = f"{level} · {system}" if level in C4_LEVELS and system else (level if level in C4_LEVELS else None)
    return {"level": level, "system": system, "badge": badge}


def c4_warnings(variant: str, d: dict) -> list[str]:
    """What `check` says about a structural view that breaks the C4 convention; warnings only (D4)."""
    level = d.get("level")
    if not level:
        return []
    if level.upper() == "C4":
        return [f"{variant}/{d['file']}: code-level views (C4) are not used in meetings"]
    if level not in C4_LEVELS:
        return [f"{variant}/{d['file']}: level {level} is not C1, C2 or C3"]
    if not d.get("system"):
        return [f"{variant}/{d['file']}: level {level} without system:"]
    return []


def row_key(d: dict) -> str:
    """The comparison row of a diagram: «C2 · Портал» for a structural view, else its file name without extension."""
    return d.get("badge") or Path(d["file"]).stem


def compare_pair(variants: list[dict]) -> tuple[str, str]:
    """The pair Compare opens with: the to-be (else the first variant) and the first proposal that is not it, else the
    next variant; never one variant with itself."""
    ids = [v["id"] for v in variants] or [""]
    left = next((v["id"] for v in variants if v["kind"] == "to-be"), ids[0])
    right = next((v["id"] for v in variants if v["kind"] == "proposal" and v["id"] != left),
                 next((i for i in ids if i != left), left))
    return left, right


def compare_rows(left: dict, right: dict) -> list[dict]:
    """Two variants side by side: diagrams of the same level and system (else of the same name) on one row."""
    keys = list(dict.fromkeys([row_key(d) for d in left["diagrams"]] + [row_key(d) for d in right["diagrams"]]))
    side = lambda v, k: next((d["file"] for d in v["diagrams"] if row_key(d) == k), None)
    return [{"diagram": k, "left": side(left, k), "right": side(right, k)} for k in keys]


def _list(meta: dict, key: str) -> list[str]:
    value = meta.get(key)
    if isinstance(value, list):
        return [str(x) for x in value]
    return [str(value)] if value else []


def load_variant(folder: Path) -> dict:
    meta = read_yaml(folder / "variant.yaml", {})
    if not isinstance(meta, dict):
        meta = {"__error__": "variant.yaml is not a mapping"}
    found = []
    for p in sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in EXT):
        text = p.read_text(encoding="utf-8", errors="replace")
        fmt = EXT[p.suffix.lower()]
        drawn = diagrams.inline_includes(text, folder) if fmt == "plantuml" else text
        found.append({"file": p.name, "path": str(p), "format": fmt, "title": diagram_title(p, text), "text": text,
                      "drawn": drawn, "key": hashlib.sha256(f"{fmt}\0{drawn}".encode()).hexdigest()[:20],
                      **diagram_c4(text)})
    mtimes = [p.stat().st_mtime for p in [folder, *folder.iterdir()]]
    return {
        "id": folder.name, "title": str(meta.get("title") or folder.name), "kind": str(meta.get("kind") or "proposal"),
        "status": str(meta.get("status") or "draft"), "summary": str(meta.get("summary") or "").strip(),
        "based_on": meta.get("based_on"), "pros": _list(meta, "pros"), "cons": _list(meta, "cons"),
        "questions": _list(meta, "questions"), "changes": _list(meta, "changes"), "sources": _list(meta, "sources"),
        "error": meta.get("__error__"), "diagrams": found, "updated": max(mtimes), "folder": str(folder),
    }


def load(ws: Path) -> dict:
    board = read_yaml(ws / "board.yaml", {})
    board = board if isinstance(board, dict) else {}
    vdir = ws / "variants"
    folders = {p.name: p for p in vdir.iterdir() if p.is_dir() and not p.name.startswith(".")} if vdir.exists() else {}
    order = [v for v in (board.get("order") or []) if v in folders]
    order += sorted((v for v in folders if v not in order), key=lambda v: folders[v].stat().st_ctime)
    advice = read_yaml(ws / "advice.yaml", [])
    advice = [a for a in advice if isinstance(a, dict)] if isinstance(advice, list) else []
    meeting_type = mt.meeting_type_of(board)
    if meeting_type not in mt.TYPES:
        meeting_type = mt.DEFAULT_TYPE
    roots = [ws] + ([Path(p)] if (p := project_of(ws, board)) else [])
    variants = [load_variant(folders[v]) for v in order]
    rows = list(dict.fromkeys(row_key(d) for v in variants for d in v["diagrams"]))
    for v in variants:                   # compare mode orders both columns by the same rows (D3)
        for d in v["diagrams"]:
            d["row"] = rows.index(row_key(d))
    return {
        "title": board.get("title") or ws.name, "subtitle": board.get("subtitle") or "",
        "variants": variants, "advice": advice,
        "log": read_jsonl(ws / "log.jsonl")[-60:][::-1],
        "meeting_type": meeting_type, "type_label": mt.TYPES[meeting_type]["label"],
        "sections": mt.board_sections(ws, meeting_type, roots, read_transcript(ws),
                                      solo=bool(board.get("solo")) and meeting_type == "architecture",
                                      frames=capture_frames(ws)),
        "board": board, "language": lg.language_of(board),
        "solo": bool(board.get("solo")) and meeting_type == "architecture",
    }


PROJECTS: dict[str, str | None] = {}     # workspace -> project folder, set by `serve --project` or found on load


def project_of(ws: Path, board: dict | None = None) -> str | None:
    key = str(ws)
    if key not in PROJECTS:
        try:
            found = pj.find_project(ws, None, board)
        except DomainError:
            found = None
        PROJECTS[key] = str(found) if found else None
    return PROJECTS[key]


def give_advice(ws: Path, item: dict, by: str, variants: list[str] | None = None) -> dict:
    """advice/give: validate one advice item and put it at the top of advice.yaml (newest first)."""
    kind = str(item.get("kind") or "")
    if kind not in ADVICE_KINDS:
        raise DomainError("invalid", "kind must be " + ", ".join(ADVICE_KINDS[:-1]) + " or " + ADVICE_KINDS[-1])
    text = str(item.get("text") or "").strip()
    if not text:
        raise DomainError("invalid", "advice needs text")
    evidence = item.get("evidence") or []
    evidence = [str(e) for e in evidence] if isinstance(evidence, list) else [str(evidence)]
    if kind == "gap" and not evidence:
        raise DomainError("invalid", "a gap names at least one file, document or ticket as evidence")
    variant = item.get("variant") or None
    if variant is not None and variants is not None and variant not in variants:
        raise DomainError("not-found", f"no variant {variant}")
    entry = {"at": now()[:16], "variant": variant, "kind": kind, "text": text, "by": by}
    if evidence:
        entry["evidence"] = evidence
    if item.get("answers"):
        entry["answers"] = str(item["answers"])
    if item.get("request"):
        entry["request"] = str(item["request"])
    path = ws / "advice.yaml"
    old = read_yaml(path, [])
    old = old if isinstance(old, list) else []
    path.write_text(yaml.safe_dump([entry] + old, allow_unicode=True, sort_keys=False, width=1000), encoding="utf-8")
    return {"type": "advice/given", **entry}


# --- rendering ---------------------------------------------------------------------------------------------------

SVG: dict[str, str] = {}
ERRORS: dict[str, str] = {}
_render_lock = threading.Lock()


def render_all(data: dict, ws: Path) -> None:
    """Every diagram of the workspace to SVG (memory + disk cache); a failed one keeps its error."""
    with _render_lock:
        todo = [d for v in data["variants"] for d in v["diagrams"] if d["key"] not in SVG and d["key"] not in ERRORS]
        puml = {d["key"]: d["drawn"] for d in todo if d["format"] == "plantuml"}
        results = diagrams.render_plantuml_batch(puml, ws) if puml else {}
        for d in todo:
            if d["format"] != "plantuml":
                results[d["key"]] = diagrams.render(d["format"], d["drawn"], ws)
        for key, r in results.items():
            if r.get("svg"):
                SVG[key] = r["svg"]
            else:
                ERRORS[key] = r.get("error") or "not rendered"
    for v in data["variants"]:
        for d in v["diagrams"]:
            d["ok"] = d["key"] in SVG
            d["error"] = ERRORS.get(d["key"])


def check(ws: Path) -> int:
    data = load(ws)
    render_all(data, ws)
    bad = 0
    for v in data["variants"]:
        if v["error"]:
            bad += 1
            print(f"ERROR {v['id']}/variant.yaml: {v['error']}")
        if v["kind"] not in KINDS:
            print(f"WARN  {v['id']}: kind '{v['kind']}' is not one of {', '.join(KINDS)}")
        for d in v["diagrams"]:
            for w in c4_warnings(v["id"], d):
                print(f"WARN  {w}")
            if d["ok"]:
                print(f"ok    {v['id']}/{d['file']}  ({d['title']})")
            else:
                bad += 1
                print(f"ERROR {v['id']}/{d['file']}: {d['error']}")
    for a in data["advice"]:
        if a.get("kind") and a["kind"] not in ADVICE_KINDS:
            print(f"WARN  advice.yaml: kind '{a['kind']}' is not one of {', '.join(ADVICE_KINDS)}")
        if a.get("kind") == "gap" and not a.get("evidence"):
            bad += 1
            print(f"ERROR advice.yaml: a gap without evidence: {str(a.get('text'))[:60]}")
    for sec in data["sections"]:
        if sec["error"]:
            bad += 1
            print(f"ERROR sections/{sec['error']}")
        for i in sec["items"]:
            if sec["id"] in mt.AGREED and not i["sources"] and i.get("by") != "host":
                print(f"WARN  sections/{sec['id']}.yaml: {i['id']} has no sources")
            if i.get("decided_by") == "speaker" and not data["solo"]:
                print(f"WARN  sections/{sec['id']}.yaml: {i['id']}: decided_by: speaker outside a solo meeting")
            if mt.SECTIONS.get(sec["id"], {}).get("evidence") and not i["evidence"]:
                bad += 1
                print(f"ERROR sections/{sec['id']}.yaml: {i['id']} needs evidence")
    for line in forbidden_term_warnings(ws):
        print(line)
    print(f"{data['meeting_type']} meeting, {len(data['variants'])} variants, "
          f"{sum(len(v['diagrams']) for v in data['variants'])} diagrams, "
          f"{sum(len(s['items']) for s in data['sections'])} section items, {bad} errors")
    return 1 if bad else 0


def forbidden_terms(ws: Path) -> list[str]:
    folder = project_of(ws, read_yaml(ws / "board.yaml", {}) or None)
    try:
        return pj.forbidden_terms(pj.read_settings(Path(folder))) if folder else []
    except DomainError:
        return []


def forbidden_term_warnings(ws: Path) -> list[str]:
    """warn-forbidden-terms: where agent.forbidden_terms of the linked project stand on the board — sections,
    variants (variant.yaml and diagram sources) and advice; the transcript and the requests are not checked."""
    terms = forbidden_terms(ws)
    if not terms:
        return []
    files = [ws / "advice.yaml", *sorted((ws / "sections").glob("*.yaml")),
             *sorted(p for p in (ws / "variants").rglob("*") if p.is_file()
                     and (p.name == "variant.yaml" or p.suffix in EXT))]
    out = []
    for path in files:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        out += [f"WARN  {path.relative_to(ws)}:{n}: {', '.join(found)} — not for the customer's screen"
                for n, found in pj.term_hits(text, terms)]
    return out


env = Environment(loader=FileSystemLoader(UI / "templates"), autoescape=select_autoescape(["html"]))
env.globals.update(
    L=lg.labels("uk"),                   # the board's own interface; customer-visible pages pass their language's
    KIND_LABEL={"as-is": "AS-IS", "to-be": "TO-BE (ТЗ)", "proposal": "Пропозиція", "alternative": "Альтернатива"},
    STATUS_LABEL={"draft": "чернетка", "discussed": "обговорено", "preferred": "обрано", "rejected": "відхилено"},
    ADVICE_LABEL={"suggestion": "порада", "risk": "ризик", "question": "питання", "argument": "аргумент",
                  "answer": "відповідь", "gap": "розбіжність"},
    ITEM_LABEL={"open": "відкрито", "done": "виконано", "dropped": "знято"},
    TYPES=mt.TYPES, ITEM_STATUSES=mt.ITEM_STATUSES,
    advice_id=meet.advice_id, STATUSES=STATUSES,
    fresh=lambda ts, seconds=180: time.time() - ts < seconds,
)


# --- static export -------------------------------------------------------------------------------------------------

EXPORT_CSS = """
body.export { background: var(--bg); }
.xlayout { display: grid; grid-template-columns: 290px minmax(0, 1fr); }
.toc { position: sticky; top: 46px; align-self: start; max-height: calc(100vh - 46px); overflow-y: auto;
       padding: 10px 14px; border-right: 1px solid var(--line); background: var(--panel); }
.toc h2 { font-size: 15px; margin: 6px 0; }
.toc ol { padding-left: 20px; margin: 4px 0 12px; } .toc li { margin: 6px 0; font-size: 14px; }
.toc a { color: var(--fg); text-decoration: none; } .toc a:hover { color: var(--accent); }
.xmain { padding: 14px 22px 80px; min-width: 0; }
.xintro { margin-bottom: 14px; }
.xcat { border-collapse: collapse; width: 100%; background: var(--panel); margin-bottom: 26px; font-size: 14px; }
.xcat th, .xcat td { border: 1px solid var(--line); padding: 5px 9px; text-align: left; }
.xcat tr.st-rejected td { opacity: .6; }
.xvariant { border-top: 2px solid var(--line); padding-top: 14px; margin-top: 28px; scroll-margin-top: 50px; }
.xn { color: var(--muted); }
.xst { font-size: 12px; border-radius: 10px; padding: 1px 8px; background: var(--chip); }
.xst.st-preferred { background: var(--ok); color: #fff; } .xst.st-rejected { background: var(--bad); color: #fff; }
.qnum { list-style: none; padding-left: 0 !important; } .qnum li { margin: 4px 0; }
.remark { margin-top: 14px; } .remark label { font-weight: 600; font-size: 14px; display: block; margin-bottom: 4px; }
.small { font-size: 12px; }
@media (max-width: 1000px) { .xlayout { grid-template-columns: 1fr; } .toc { position: static; max-height: none; } }
@media print {
  .top .tools, .toc, .remark, .srcbox, figcaption .btn, .zbar { display: none !important; }
  .top { position: static; } .xlayout { grid-template-columns: 1fr; }
  .xvariant { break-before: page; } .fig { break-inside: avoid; } .fig img { max-height: none; }
  .figs { grid-template-columns: 1fr !important; }
}
"""


def _download_js(title: str, generated: str, variants: list[dict], L: dict | None = None) -> str:
    """The expression behind \"Завантажити зауваження\": every non-empty remark in one Markdown file."""
    L = L or lg.labels("uk")
    slug = re.sub(r"[^\w-]+", "-", title.lower()).strip("-")[:60] or "architecture"
    adds = ""
    for v in variants:
        heading = json.dumps(f"{v['n']}. {v['title']}", ensure_ascii=False)
        adds += f"add({heading}, $r{v['n']}); "
    return ("(() => { const nl = String.fromCharCode(10); "
            f"const head = [{json.dumps('# ' + L['remarks_heading'] + ': ' + title, ensure_ascii=False)}, '', "
            f"{json.dumps(L['remarks_doc'].format(title=title, generated=generated), ensure_ascii=False)}, '']; "
            "const parts = [...head]; const add = (h, t) => t && t.trim() && parts.push('## ' + h, '', t.trim(), ''); "
            f"{adds}add({json.dumps(L['general_remarks'], ensure_ascii=False)}, $rg); "
            f"if (parts.length == head.length) {{ alert({json.dumps(L['no_remarks'], ensure_ascii=False)}); return; }} "
            "const a = document.createElement('a'); "
            "a.href = URL.createObjectURL(new Blob([parts.join(nl)], {type: 'text/markdown;charset=utf-8'})); "
            f"a.download = {json.dumps(L['remarks_file'] + '-' + slug + '.md', ensure_ascii=False)}; a.click(); }})()")


def export_html(ws: Path, only: list[str] | None = None, skip: list[str] | None = None,
                include_rejected: bool = False, sources: bool = False) -> tuple[str, list[str]]:
    """One self-contained page for the customer: the variants, their diagrams, numbered questions and a remarks form;
    no advice, log, transcript or agent controls. Returns the page and warnings."""
    data = load(ws)
    render_all(data, ws)
    warnings = []
    board = read_yaml(ws / "board.yaml", {})
    board = board if isinstance(board, dict) else {}
    chosen = _chosen(data["variants"], only, skip, include_rejected)
    for n, v in enumerate(chosen, 1):
        v["n"] = n
        kept = []
        for d in v["diagrams"]:
            if d["ok"]:
                d["uri"] = "data:image/svg+xml;base64," + base64.b64encode(SVG[d["key"]].encode()).decode()
                kept.append(d)
            else:
                warnings.append(f"{v['id']}/{d['file']}: not rendered, left out ({d['error']})")
        v["diagrams"] = kept
    sections = []
    named = [x for x in only or [] if any(sec["id"] == x for sec in data["sections"])]
    for sec in data["sections"]:          # D3: sections are the shareable part; dropped items are left out
        if sec["id"] in (skip or []) or (named and sec["id"] not in named):
            continue
        items = [i for i in sec["items"] if i["status"] != "dropped"]
        if items:
            sections.append({**sec, "items": items})
    L = lg.labels(data["language"])
    sections = lg.relabel(sections, data["language"])
    generated = datetime.datetime.now().strftime("%d.%m.%Y %H:%M")
    title = str(board.get("export_title") or data["title"])
    page = env.get_template("export.html").render(
        title=title, subtitle=board.get("export_subtitle", data["subtitle"]), intro=str(board.get("export_intro") or "").strip(),
        variants=chosen, ids={v["id"] for v in chosen}, titles={v["id"]: v["title"] for v in chosen},
        sections=sections, type_label=data["type_label"], meeting_type=data["meeting_type"],
        generated=generated, sources=sources, L=L,
        css=(UI / "static" / "app.css").read_text(encoding="utf-8"), export_css=EXPORT_CSS,
        datastar=(UI / "static" / "datastar.js").read_text(encoding="utf-8"),
        store_key="am-remarks:" + hashlib.sha256((title + generated).encode()).hexdigest()[:12],
        download_js=_download_js(title, generated, chosen, L))
    return page, warnings


# --- export-source-bundle (review language-solo-prepare-bundle D9, D10) ----------------------------------------------

INCLUDE = {".puml": re.compile(r"^\s*!include(?:sub|_many|_once)?\s+([^\s<>!]+)", re.M),
           ".plantuml": re.compile(r"^\s*!include(?:sub|_many|_once)?\s+([^\s<>!]+)", re.M),
           ".pu": re.compile(r"^\s*!include(?:sub|_many|_once)?\s+([^\s<>!]+)", re.M),
           ".d2": re.compile(r"(?:\.\.\.|:\s*)@([\w./~-]+)")}
COMMENT = {".d2": ("#",), ".puml": ("'", "/'"), ".plantuml": ("'", "/'"), ".pu": ("'", "/'"),
           ".dot": ("//", "#", "/*"), ".gv": ("//", "#", "/*"), ".mmd": ("%%",), ".mermaid": ("%%",)}
LOCAL_PATH = re.compile(r"(/home/|/Users/|~/|[A-Z]:\\)")
HEADER_LINE = re.compile(r"^\s*(?:#|'|//|%%)\s*(title|level|system|kind)\s*:", re.I)


def _includes(path: Path) -> list[str]:
    rx = INCLUDE.get(path.suffix)
    if not rx:
        return []
    text = path.read_text(encoding="utf-8", errors="replace")
    out = []
    for m in rx.finditer(text):
        target = m.group(1).split("!")[0]
        if path.suffix == ".d2" and not target.endswith(".d2"):
            target += ".d2"
        out.append(target)
    return out


def _review_lines(rel: str, path: Path) -> list[str]:
    """Lines the host should look at before sending: comments and local paths (never changed, only named)."""
    marks = COMMENT.get(path.suffix, ())
    out = []
    for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        if HEADER_LINE.match(line):
            continue
        if LOCAL_PATH.search(line):
            out.append(f"review: {rel}:{n} local path")
        elif marks and line.lstrip().startswith(marks):
            out.append(f"review: {rel}:{n} comment")
    return out


def export_bundle(ws: Path, out: Path, only: list[str] | None = None, skip: list[str] | None = None,
                  include_rejected: bool = False) -> dict:
    """`arch-meeting export WS --bundle`: a ZIP with the export page, the diagram sources of the exported variants,
    the workspace files they include and a README; variant.yaml, advice, transcript and logs stay out."""
    import zipfile
    page, warnings = export_html(ws, only, skip, include_rejected)
    data = load(ws)
    render_all(data, ws)
    chosen = _chosen(data["variants"], only, skip, include_rejected)
    base = ws / "variants"
    files: dict[str, Path] = {}
    review: list[str] = []
    formats: set[str] = set()

    def add(path: Path, owner: str):
        rel = path.resolve().relative_to(base.resolve()).as_posix()
        if rel in files:
            return
        files[rel] = path
        review.extend(_review_lines(rel, path))
        for target in _includes(path):
            inc = Path(target).expanduser() if target.startswith("~") else path.parent / target
            try:
                inc.resolve().relative_to(base.resolve())
            except ValueError:
                warnings.append(f"{owner} includes {target} from outside the workspace: not in the bundle")
                continue
            if inc.is_file():
                add(inc, owner)
            else:
                warnings.append(f"{owner} includes {target}, which is missing")

    for v in chosen:
        for d in v["diagrams"]:
            owner = f"{v['id']}/{d['file']}"
            add(Path(d["path"]), owner)
            formats.add(Path(d["file"]).suffix)
            if not d["ok"]:
                warnings.append(f"{owner}: not rendered, the page leaves it out, the source is in the bundle")
    L = lg.labels(data["language"])
    readme = [L["bundle_readme"], "", L["bundle_tools"]]
    for spec in diagrams.FORMATS.values():
        hit = [e for e in spec["ext"] if e in formats]
        if hit:
            readme.append(f"  {', '.join(hit)} — {spec['name']} ({', '.join(spec['tools'])})")
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("index.html", page)
        z.writestr("README.txt", "\n".join(readme) + "\n")
        for rel, path in sorted(files.items()):
            z.write(path, f"sources/{rel}")
    listing = [("index.html", len(page.encode())), ("README.txt", len("\n".join(readme)) + 1)] + \
        [(f"sources/{rel}", path.stat().st_size) for rel, path in sorted(files.items())]
    return {"type": "meeting/bundle-exported", "file": str(out), "files": listing,
            "variants": [v["id"] for v in chosen], "warnings": warnings, "review": review, "readme": readme}


def _chosen(variants: list[dict], only: list[str] | None, skip: list[str] | None, include_rejected: bool) -> list[dict]:
    """The variants an export takes: --only, --skip and rejected ones only with --include-rejected (or named)."""
    return [v for v in variants
            if (not only or v["id"] in only) and v["id"] not in (skip or [])
            and (include_rejected or v["status"] != "rejected" or (only and v["id"] in only))]


def confirmed_decisions(sections: list[dict]) -> dict:
    """export-confirmed-decisions: confirmed, not dropped decisions and action items with the time they were said;
    no sources, evidence or advice."""
    out = {"decisions": [], "action_items": [], "proposals": 0}
    for sec in sections:
        if sec["id"] not in mt.AGREED:
            continue
        for i in sec["items"]:
            if i["status"] == "dropped":
                continue
            if not i.get("agreed"):
                out["proposals"] += 1
                continue
            row = {"text": i["text"], "said": i.get("at") or ""}
            row.update({k: i[k] for k in ("owner", "due") if i.get(k)})
            out["decisions" if sec["id"] == "decisions" else "action_items"].append(row)
    return out


def export_confirmed(ws: Path) -> str:
    """`arch-meeting export WS --confirmed`: one page with the confirmed decisions and action items."""
    data = load(ws)
    board = data["board"]
    return env.get_template("confirmed.html").render(
        title=str(board.get("export_title") or data["title"]), summary=confirmed_decisions(data["sections"]),
        generated=datetime.datetime.now().strftime("%d.%m.%Y %H:%M"), L=lg.labels(data["language"]),
        css=(UI / "static" / "app.css").read_text(encoding="utf-8"))


# --- the agent inbox files ---------------------------------------------------------------------------------------

LINE = re.compile(r"^\[([^\]]*)\]\s*([^:]+?):\s?(.*)$")


def append_transcript(ws: Path, lines: list[dict]) -> None:
    """transcript.md is the only way heard lines reach the agent (review 2026-12-09 D1)."""
    with (ws / "transcript.md").open("a", encoding="utf-8") as f:
        f.writelines(f"[{l.get('t', '')}] {l.get('who', '?')}: {l.get('text', '')}\n" for l in lines)


def read_transcript(ws: Path) -> list[dict]:
    try:
        raw = (ws / "transcript.md").read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    out = []
    for line in raw:
        if not line.strip():
            continue
        m = LINE.match(line)
        out.append({"t": m.group(1), "who": m.group(2), "text": m.group(3)} if m else {"t": "", "who": "?", "text": line})
    return out


@contextlib.contextmanager
def state_lock(ws: Path):
    """agent.yaml is shared by the board and the agent process: read-merge-write under one lock."""
    import fcntl
    with (state_dir(ws) / "agent.lock").open("w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def write_state(path: Path, st: dict) -> None:
    """agent.yaml and listen.yaml are read without the lock, every second: a file cut short by a write in progress
    reads as an empty state, and the agent gets the meeting's first lines and all old requests again."""
    ln.write_whole(path, yaml.safe_dump(st, allow_unicode=True).encode("utf-8"))


# --- the agent ---------------------------------------------------------------------------------------------------

class Agent:
    """Runs Claude Code headless in the workspace, one run at a time, on typed requests and new transcript lines.

    In the agent process (``runner=True``) it takes the inbox from requests.jsonl and transcript.md and runs; on the
    board (``runner=False``) the same object only reads and changes the shared state in agent.yaml (pace, pause,
    session) and serves an attached MCP session."""

    TRANSCRIPT_QUIET = 12      # default: seconds of silence before transcript-only lines start a run
    TRANSCRIPT_BATCH = 10      # default: or this many new lines; both are set on the board and kept in agent.yaml

    CHUNK = 60                 # at most this many transcript lines per run; older ones go first

    LANE_KEYS = ("session", "sessions", "handled", "index_sent", "runs", "processed_until", "run_now")

    def __init__(self, ws: Path, model: str | None, sources: list[Path], on_change, enabled: bool | None = None,
                 project: Path | None = None, settings: dict | None = None, runner: bool = True,
                 lane: str | None = None):
        self.ws, self.model, self.sources, self.on_change, self.runner = ws, model, sources, on_change, runner
        self.project, self.settings = project, settings or {}
        self.lane = lane                     # None: the one runner; draw | think: a lane (review lanes-provider D6)
        self.cwd = ln.copy_dir(ws, lane) if lane else ws
        self.effort, self.deadline, self.next_chunk, self.over_deadline = None, None, None, 0
        self.lanes_mode = "one"
        st = read_yaml(state_dir(ws) / "agent.yaml", {})
        st = st if isinstance(st, dict) else {}
        self.index_pending = None
        self.quiet, self.batch = self.TRANSCRIPT_QUIET, self.TRANSCRIPT_BATCH
        self.pace_by_host = bool(st.get("pace_by_host"))
        if "quiet" not in st and "batch" not in st:
            self.type_pace(self.meeting_type())
        self.refresh(st)
        if "processed_until" not in st and not lane:   # a workspace from before the inbox files: lines heard are old
            self.processed = len(read_transcript(ws))
            self.save("processed_until")
        if enabled is not None:
            self.enabled = enabled
        self.running = False
        self.started = None
        self.error = None
        self.last = None
        self.stopping = False
        self.attached: dict | None = None   # an interactive session that has the inbox (D10), board side
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.proc: subprocess.Popen | None = None
        self.fails, self.retry_at = 0, 0.0   # failed runs in a row and when the next try may start
        self.context = 0                     # tokens the session's last request carried
        self.contexts: dict[str, int] = {}   # the same per provider, for a switch back (review lanes-provider D3)
        self.reviewing: set[str] = set()     # second opinions under way in this process
        self.prompt_index_kb = None          # the size of the project index the last prompt carried in full
        self.frames: list[dict] = []         # the screen frames of the current run
        threading.Thread(target=self._loop, daemon=True).start()
        if not lane:                         # second opinions belong to the main runner
            threading.Thread(target=self._review_loop, daemon=True).start()

    def refresh(self, st: dict | None = None) -> None:
        """The shared state as agent.yaml has it now: the board and the agent process both change it."""
        if st is None:
            st = read_yaml(state_dir(self.ws) / "agent.yaml", {})
            st = st if isinstance(st, dict) else {}
        lanes = st.get("lanes") if isinstance(st.get("lanes"), dict) else {}
        self.lanes_mode = lanes.get("mode", "one")
        src = (lanes.get(self.lane) or {}) if self.lane else st      # a lane keeps its own session and cursor
        provider = pv.in_force(st.get("provider"), self.settings)   # a Codex-only project never runs Claude
        if getattr(self, "provider", provider) != provider:
            self.contexts[self.provider] = getattr(self, "context", 0)
            self.context = self.contexts.get(provider, 0)
        self.provider = provider              # chosen by the host, never by the runner (review lanes-provider D1)
        self.sessions = dict(src.get("sessions") or {})
        if not self.sessions and src.get("session"):    # agent.yaml from before providers: a Claude session
            self.sessions = {"claude": src["session"]}
        self.session = self.sessions.get(self.provider)
        self.handled = dict(src.get("handled") or {})   # per provider: processed_until after its last good run
        self.index_sent = src.get("index_sent")     # mtime of the index the current session has seen
        self.done: set[str] = set(st.get("done") or [])
        self.frames_sent: set[str] = set(st.get("frames_sent") or [])     # screen frames a run was given
        self.pace_by_host = bool(st.get("pace_by_host"))
        if "quiet" in st or "batch" in st:
            self.set_pace(st.get("quiet", self.quiet), st.get("batch", self.batch))
        self.run_no = int(src.get("runs") or 0)
        self.processed = int(src.get("processed_until") or 0)
        self.enabled = not st.get("paused", False)
        self.auto = st.get("auto", True)           # transcript lines start runs by themselves
        self.run_now = bool(src.get("run_now")) or (self.lane == "draw" and bool(st.get("run_now")))
        if self.lane:                              # the lane's model, effort, pace and deadline (set-agent-lanes)
            self.model = src.get("model")
            self.effort, self.deadline = src.get("effort"), src.get("deadline_s")
            self.quiet, self.batch = int(src.get("quiet") or self.quiet), int(src.get("batch") or self.batch)
        self.context_limit_k = st.get("context_limit_k")   # the host's slider for this meeting (review 2026-12-14 D5)

    def save(self, *keys: str) -> None:
        """Write the named fields (all when none are named) into agent.yaml, keeping what the other process wrote."""
        self.sessions[self.provider] = self.session
        values = {"session": self.session, "sessions": dict(self.sessions), "handled": dict(self.handled),
                  "done": sorted(self.done), "quiet": self.quiet, "batch": self.batch,
                  "pace_by_host": self.pace_by_host, "runs": self.run_no, "index_sent": self.index_sent,
                  "processed_until": self.processed, "paused": not self.enabled, "auto": self.auto,
                  "run_now": self.run_now, "context_limit_k": self.context_limit_k,
                  "frames_sent": sorted(self.frames_sent)}
        path = state_dir(self.ws) / "agent.yaml"
        with state_lock(self.ws):
            st = read_yaml(path, {})
            st = st if isinstance(st, dict) else {}
            keys = set(keys or values)
            if "session" in keys:
                keys |= {"sessions"}
            if "processed_until" in keys:
                keys |= {"handled"}
            if "done" in keys:                  # requests handled by anyone: the set only grows
                values["done"] = sorted(set(st.get("done") or []) | self.done)
            if "frames_sent" in keys:           # so does the set of frames given to a run
                values["frames_sent"] = sorted(set(st.get("frames_sent") or []) | self.frames_sent)
            for k in keys:
                if self.lane and k in self.LANE_KEYS:
                    st.setdefault("lanes", {}).setdefault(self.lane, {})[k] = values[k]
                elif self.lane and k in ("quiet", "batch", "pace_by_host"):
                    continue                    # a lane's pace is its own, set with the lanes
                else:
                    st[k] = values[k]
            if self.lane == "draw" and "run_now" in keys and not self.run_now:
                st["run_now"] = False           # the host's «Обробити розмову зараз» is taken by the draw lane
            write_state(path, st)

    def meeting_type(self) -> str:
        board = read_yaml(self.ws / "board.yaml", {})
        t = mt.meeting_type_of(board if isinstance(board, dict) else {})
        return t if t in mt.TYPES else mt.DEFAULT_TYPE

    def set_pace(self, quiet, batch, by_host: bool = False) -> dict:
        """How soon transcript lines alone start a run: after ``quiet`` seconds of silence (1–60) or ``batch`` lines
        (1–30), whichever comes first."""
        with contextlib.suppress(TypeError, ValueError):
            self.quiet = min(60, max(1, int(quiet)))
        with contextlib.suppress(TypeError, ValueError):
            self.batch = min(30, max(1, int(batch)))
        if by_host:
            self.pace_by_host = True
        return {"type": "agent/pace-set", "quiet": self.quiet, "batch": self.batch,
                "by": "host" if by_host else "type default"}

    def type_pace(self, meeting_type: str) -> dict | None:
        """The meeting type brings its default pace, unless the host has set the pace by hand."""
        if self.pace_by_host or meeting_type not in mt.TYPES:
            return None
        pace = mt.TYPES[meeting_type]["pace"]
        return {**self.set_pace(pace["quiet"], pace["batch"]), "from": "type default"}

    def pending(self) -> list[dict]:
        taken = self.attached["requests"] if self.attached else set()
        return [r for r in read_jsonl(self.ws / "requests.jsonl") if r.get("id") not in self.done
                and r.get("id") not in taken and r.get("kind") != "review"
                and (not self.lane or (r.get("lane") == "think") == (self.lane == "think"))]

    def reviews(self) -> list[dict]:
        """Second opinions asked and not finished (review/asked in requests.jsonl)."""
        return [r for r in read_jsonl(self.ws / "requests.jsonl") if r.get("kind") == "review"
                and r.get("id") not in self.done]

    @property
    def lines(self) -> list[dict]:
        """Transcript lines after processed_until: what no run (and no attached session) has seen yet."""
        return read_transcript(self.ws)[self.processed:]

    def new_frames(self) -> list[dict]:
        """Stable screen frames no run has seen; they go to the one runner, or to the draw lane of two."""
        return cap.for_agent(capture_frames(self.ws), self.frames_sent) if self.lane in (None, "draw") else []

    def _shown(self, path: Path) -> str:
        """A path as the run sees it: relative to its cwd, absolute outside it (a lane's copy)."""
        return str(path.relative_to(self.cwd)) if path.is_relative_to(self.cwd) else str(path)

    def last_line(self) -> float:
        try:
            return (self.ws / "transcript.md").stat().st_mtime
        except FileNotFoundError:
            return 0.0

    def view(self) -> dict:
        a = self.attached
        return {"enabled": self.enabled, "pending": len(self.pending()), "heard": len(self.lines),
                "session": bool(self.session), "auto": self.auto, "model": self.model_name(),
                "provider": self.provider,
                "quiet": self.quiet, "batch": self.batch,
                "attached": {"session": a["session"], "client": a["client"], "at": a["at"][11:16],
                             "last_call": a["last_call"][11:16] if a.get("last_call") else None}
                if a else None}

    def marker(self) -> Path:
        return state_dir(self.ws) / "attached.yaml"

    def _due(self) -> bool:
        if not self.enabled or self.running or self.attached or self.marker().exists():
            return False
        if (self.lanes_mode == "two") != bool(self.lane):
            return False
        if time.time() < self.retry_at and not self.run_now:      # after a failed run, unless the host asks now
            return False
        if self.pending():
            return True
        if (self.auto or self.run_now) and self.new_frames():    # a new picture, even when nobody speaks (D5)
            return True
        lines = self.lines
        if lines and (self.auto or self.run_now):
            return self.run_now or len(lines) >= self.batch or time.time() - self.last_line() > self.quiet
        return False

    def _loop(self):
        while not self.stopping:
            self.wake.wait(1)
            self.wake.clear()
            if self.attached and time.time() - self.attached["last_seen"] > self.SILENT:
                self.detach(self.attached["session"], "silent")
            if not self.runner:
                continue
            with contextlib.suppress(Exception):
                self.refresh()
            if self._due():
                self._step()

    def _review_loop(self):
        """Second opinions start from their own loop: the run loop is busy while a run works."""
        while not self.stopping:
            time.sleep(1)
            if self.runner:
                with contextlib.suppress(Exception):
                    self.start_reviews()

    def start_reviews(self) -> list[str]:
        """run-second-opinion: each asked review in its own thread, beside the meeting's runs, not after them."""
        if not self.enabled or self.attached:
            return []
        started = []
        for r in self.reviews():
            if r["id"] not in self.reviewing:
                self.reviewing.add(r["id"])
                threading.Thread(target=self._review, args=(r,), daemon=True).start()
                started.append(r["id"])
        return started

    def _step(self):
        """One run; an exception before or around the CLI (no claude, a broken workspace) counts as a failed run and
        waits like one (review 2026-12-14 D3); the items stay in the inbox."""
        try:
            self._run()
        except Exception as exc:          # keep the loop alive whatever happens
            self.error = str(exc) if isinstance(exc, (RuntimeError, DomainError)) else f"{type(exc).__name__}: {exc}"
            self.running = False
            self._backoff()
            append_jsonl(self.ws / "log.jsonl", {"at": now(), "who": "runner", "error": True, "text": self.error})
            self._log_backoff()
            self.on_change()

    def _backoff(self):
        """The same error again at once is likely: wait 10 s, 20 s … 5 min."""
        self.fails += 1
        self.retry_at = time.time() + min(300, 10 * 2 ** (self.fails - 1))

    def _log_backoff(self, what: str = ""):
        """The runner waits with the same provider; the host may switch (review lanes-provider D1)."""
        other = next(p for p in pv.PROVIDERS if p != self.provider)
        append_jsonl(self.ws / "log.jsonl", {"at": now(), "who": "runner", "text":
                     f"{what}Невдалий запуск підряд: {self.fails} ({self.provider}); наступна спроба через "
                     f"{self.retry_at - time.time():.0f} с"
                     + ("; агента можна перемкнути на панелі" if pv.installed(other) else "")})

    def stop(self):
        """The agent process is asked to end (SIGTERM): the current run is killed and its items stay in the inbox."""
        self.stopping = True
        self.wake.set()
        if self.proc and self.proc.poll() is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(self.proc.pid, signal.SIGTERM)

    def reset(self):
        self.session = None
        self.index_sent = None
        self.save("session", "index_sent")

    # --- attached session (chapter `attach`) ---------------------------------------------------------------------

    SILENT = 600              # a session without calls for 10 minutes is detached by the board
    MAX_CONTEXT_K = 300       # a session past this many thousand tokens is replaced (settings: agent.max_context_k)

    def attach(self, client: str, name: str = "", host: str | None = None) -> str:
        if host and host not in LOCAL:
            raise DomainError("forbidden", "the inbox is open only to this computer")
        with self.lock:
            if self.attached:
                raise DomainError("conflict", f"session {self.attached['session']} ({self.attached['client']}) is "
                                              "attached")
            sid = "s-" + uuid.uuid4().hex[:6]
            self.attached = {"session": sid, "client": client, "name": name, "at": now(), "last_call": None,
                             "last_seen": time.time(), "requests": set(), "instructed": False}
            self.marker().write_text(yaml.safe_dump({"session": sid, "client": client, "at": self.attached["at"]}),
                                     encoding="utf-8")
        st = px.read_status(self.ws, "agent")
        running = self.running or st.get("state") == "running"
        headless = f"paused after run {st.get('run') or self.run_no}" if running else "paused"
        append_jsonl(self.ws / "log.jsonl", {"at": now(), "who": "runner",
                                             "text": f"Підключена сесія {client} ({sid}); headless — {headless}"})
        self.on_change()
        return sid

    def known(self, session: str | None) -> bool:
        return bool(self.attached and session and self.attached["session"] == session)

    def touch(self, session: str) -> None:
        if self.known(session):
            self.attached["last_seen"] = time.time()
            self.attached["last_call"] = now()

    def take(self, session: str, wait: int = 0) -> dict:
        """inbox/take: the new lines and requests go to the attached session only."""
        if not self.known(session):
            raise DomainError("forbidden", "the inbox is taken only by the attached session")
        deadline = time.time() + wait
        while True:
            with self.lock:
                self.refresh()
                requests = self.pending()
                lines = self.lines
                if lines:
                    self.processed += len(lines)
                    self.save("processed_until")
                self.attached["requests"].update(r["id"] for r in requests)
            if requests or lines or time.time() >= deadline:
                break
            time.sleep(0.5)
            self.touch(session)
        if requests or lines:
            append_jsonl(self.ws / "log.jsonl", {"at": now(), "who": "runner", "text":
                         f"Сесія {session} взяла: запитів {len(requests)}, рядків розмови {len(lines)}"})
            self.on_change()
        taken = {"type": "inbox/taken", "session": session, "meeting_type": self.meeting_type(),
                 "requests": [{"id": r["id"], "at": r.get("at"), "text": r.get("text"),
                               "context": {"tab": r.get("tab"), "compare": r.get("compare")}} for r in requests],
                 "lines": lines}
        if not self.attached["instructed"]:  # the project's rules once per session (review project-instructions Q2)
            own = pj.project_instructions(self.project, self.settings)
            if own:
                taken["project_instructions"] = own
            self.attached["instructed"] = True
        return taken

    def mark_handled(self, session: str, ids: list[str]) -> dict:
        if not self.known(session):
            raise DomainError("forbidden", "not the attached session")
        missing = [i for i in ids if i not in self.attached["requests"]]
        if missing:
            raise DomainError("not-found", f"not taken by this session: {', '.join(missing)}")
        with self.lock:
            self.refresh()
            self.done.update(ids)
            self.attached["requests"].difference_update(ids)
            self.save("done")
        self.on_change()
        return {"type": "request/handled", "requests": ids, "by": f"session {session}"}

    def detach(self, session: str | None, reason: str = "host") -> dict:
        with self.lock:
            if not self.attached or (session and self.attached["session"] != session):
                raise DomainError("not-found", "no such session")
            sid, back = self.attached["session"], sorted(self.attached["requests"])
            self.attached = None
            self.marker().unlink(missing_ok=True)
        text = {"silent": "no calls for 10 min", "host": "відключено з панелі", "session": "сесія відключилась"}
        append_jsonl(self.ws / "log.jsonl", {"at": now(), "who": "runner", "text":
                     f"Сесія {sid}: {text.get(reason, reason)}; повернуто в чергу: {len(back)}; headless — далі"})
        self.wake.set()
        self.on_change()
        return {"type": "session/detached", "session": sid, "back_in_inbox": back, "headless": "resumed",
                "reason": reason}

    # --- headless run ------------------------------------------------------------------------------------------

    def _prompt(self, requests: list[dict], lines: list[dict], frames: list[dict] = ()) -> str:
        data = load(self.ws)
        self.prompt_index_kb = None
        variants = "\n".join(f"- {v['id']} [{v['kind']}, {v['status']}] {v['title']} — diagrams: "
                             f"{', '.join(d['file'] for d in v['diagrams']) or 'none'}" for v in data["variants"])
        sections = "\n".join(f"- sections/{sec['id']}.yaml ({sec['title']}): {len(sec['items'])} items"
                             for sec in data["sections"])
        extra = [lg.prompt_line(data["language"])]
        if data["solo"]:
            extra.append("Solo session: one person thinking aloud (Me); decisions they state are theirs — write "
                         "decided_by: speaker on such a decision item; ask clarifying questions as advice of kind "
                         "question")
        if self.lane == "draw":
            extra.append("Lane: you draw: as-is-live and section items; advice and new variants are the other "
                         "lane's. Be quick: your run has a deadline of " f"{self.deadline or 30} s.")
        elif self.lane == "think":
            extra.append("Lane: you think: advice, gaps and new proposal variants; do not redraw as-is-live and do "
                         "not write section items — the draw lane does that.")
        parts = [f"Time: {now()}", f"Workspace (your cwd): {self.cwd}", *filter(None, extra),
                 f"Meeting type: {data['meeting_type']} ({data['type_label']}) — follow agents/{data['meeting_type']}.md "
                 "in your instructions",
                 f"Source material (read-only): {', '.join(map(str, self.sources)) or 'none'}",
                 f"Diagram formats that render here: {', '.join(diagrams.available())}",
                 f"Board sections now:\n{sections or '(none)'}",
                 f"Variants now:\n{variants or '(none)'}"]
        if self.project:
            index = self.project / pj.STATE / "index.md"
            tools = pj.agent_tools(self.settings.get("tracker"))
            t = self.settings.get("tracker") or {}
            if self.provider == "codex":      # its sandbox has no network (review lanes-provider question 1)
                parts.append(f"Project: {self.project} (read-only for you). tracker: not reachable from this agent; "
                             "use the project index.")
            else:
                parts.append(f"Project: {self.project} (read-only for you). Tracker: {t.get('kind') or 'none'} "
                             f"{t.get('project') or ''}, read-only through: {', '.join(tools['allowed']) or 'none'}.")
            if index.is_file():
                # once per session, and again when it changes: the session keeps it, a resumed run need not resend
                stamp = f"{index.stat().st_mtime:.0f}"
                if not self.session or self.index_sent != stamp:
                    parts.append(f"Project index ({index}):\n" + index.read_text(encoding="utf-8"))
                    self.index_pending = stamp
                    self.prompt_index_kb = round(index.stat().st_size / 1024)
                else:
                    parts.append(f"Project index: {index} — unchanged since you read it earlier in this session; "
                                 "re-read the file when you need it.")
            else:
                parts.append(f"No project index yet (arch-meeting index {self.project}).")
        mine = self.handled.get(self.provider)
        if self.session and mine is not None and mine < self.processed:
            parts.append(f"lines {mine + 1}–{self.processed} were handled by another agent; the board files have the "
                         "result (read transcript.md for what was said)")
        if not self.session and self.processed:
            parts.append(f"This is a new session for a meeting already under way (the earlier one was closed to keep "
                         f"the context small). What was said so far is in transcript.md (its first {self.processed} "
                         "lines are handled) and on the board files; read them when you need them, do not re-handle "
                         "them.")
        if requests:
            parts.append("Requests typed by the people in the meeting (handle every one):\n" + "\n".join(
                f"- [{r['id']}] {r.get('at', '')} (open tab: {r.get('tab') or '-'}"
                f"{', comparing ' + ' vs '.join(map(str, r['compare'])) if r.get('compare') else ''}): {r['text']}"
                for r in requests))
        if lines:
            parts.append("New meeting transcript lines (t-N = line N of transcript.md, cite it in `sources`; "
                         "Me = our side, Them = the call's audio):\n" + "\n".join(
                f"t-{self.processed + n} [{l.get('t', '')}] {l.get('who', '?')}: {l.get('text', '')}"
                for n, l in enumerate(lines, 1)))
        if frames:                           # agent-sees-frames: the newest as images, older ones by name
            given, older = frames[-cap.AGENT_FRAMES:], frames[:-cap.AGENT_FRAMES]
            how = "attached to this prompt" if self.provider == "codex" else "read the scaled copy"
            parts.append("New screen frames: what the call's window showed (shared screens, drawings). Draw what you "
                         "see into the variants and sections and cite the frame (s-N) in `sources` next to the "
                         "transcript lines:\n" + "\n".join(
                f"screen {f['frame']} at {f['at'][11:]}{' (after ' + f['line'] + ')' if f.get('line') else ''}: "
                f"{self._shown(self.ws / f['file'])} — {how}"
                + ("" if self.provider == "codex" else f" {self._shown(self.frame_copy(f))}") for f in given)
                + ("\nolder frames: open them if needed: " + ", ".join(
                    f"{f['frame']} {self._shown(self.ws / f['file'])}" for f in older) if older else ""))
        parts.append("Do the work in the workspace files now (see your instructions), run `arch-meeting check .` if "
                     "you touched diagrams or sections, then answer with ONE short line in Ukrainian saying what you "
                     "changed.")
        return "\n\n".join(parts)

    def frame_copy(self, frame: dict) -> Path:
        """The copy of a frame the agent gets, scaled to AGENT_PX."""
        return cap.scaled(self.ws / frame["file"], state_dir(self.ws) / "frames" / f"{frame['frame']}.png")

    def limit_k(self) -> int:
        """The context limit in force: the host's slider for this meeting, else the project default, else 300."""
        k = self.context_limit_k or (self.settings.get("agent") or {}).get("max_context_k") or self.MAX_CONTEXT_K
        return int(k)

    def max_context(self) -> int:
        return self.limit_k() * 1000

    def instructions(self) -> str:
        """AGENTS.md (common), the meeting type's own instructions, then the project's (agent.instructions), read
        for every call so an edit reaches the next run; a missing project file refuses the run."""
        meeting_type = self.meeting_type()
        text = INSTRUCTIONS.read_text(encoding="utf-8")
        typed = TYPE_INSTRUCTIONS / f"{meeting_type}.md"
        if typed.is_file():
            text += f"\n\n# agents/{meeting_type}.md\n\n" + typed.read_text(encoding="utf-8")
        own = pj.project_instructions(self.project, self.settings)
        return f"{text}\n\n{own}" if own else text

    def model_name(self) -> str:
        if self.lane:
            return self.model or ("codex default" if self.provider == "codex" else "default")
        if self.provider == "codex":
            return (self.settings.get("agent") or {}).get("codex_model") or "codex default"
        return self.model or "default"

    def _command(self) -> list[str]:
        if self.provider == "codex":
            exe = shutil.which("codex")
            if not exe:
                raise RuntimeError("Codex (codex) not found")
            model = self.model if self.lane else (self.settings.get("agent") or {}).get("codex_model")
            return pv.codex_command(exe, self.instructions(), model, self.session, effort=self.effort,
                                    images=[str(self.frame_copy(f)) for f in self.frames[-cap.AGENT_FRAMES:]])
        exe = shutil.which("claude")
        if not exe:
            raise RuntimeError("Claude Code (claude) not found")
        allowed = ["Read", "Write", "Edit", "Glob", "Grep", "Bash(arch-meeting:*)", "Bash(plantuml:*)", "Bash(d2:*)",
                   "Bash(dot:*)", "Bash(cp:*)", "Bash(mkdir:*)", "Bash(ls:*)", "Bash(pandoc:*)", "Bash(rg:*)",
                   "Bash(git log:*)", "Bash(git show:*)", "Bash(git grep:*)"]
        tools = pj.agent_tools(self.settings.get("tracker"))
        allowed += tools["allowed"]
        cmd = [exe, "-p", "--output-format", "json", "--permission-mode", "acceptEdits", "--allowedTools", *allowed]
        frame_dirs = [d for d in (self.ws / cap.FOLDER, state_dir(self.ws) / "frames")
                      if self.cwd != self.ws and d.is_dir()]          # a lane reads the frames from the workspace
        denied = read_only_rules(self.sources + frame_dirs, self.ws)
        if denied:
            cmd += ["--disallowedTools", *denied]
        if not tools["mcp"]:
            cmd += ["--strict-mcp-config", "--mcp-config", '{"mcpServers": {}}']
        cmd += ["--append-system-prompt", self.instructions()]
        for s in self.sources + frame_dirs:
            cmd += ["--add-dir", str(s)]
        if self.model:
            cmd += ["--model", self.model]
        if self.session:
            cmd += ["--resume", self.session]
        return cmd

    def _run(self):
        if self.session and self.context >= self.max_context():   # past a limit lowered on the panel: not resumed
            self.session, self.index_sent, self.context = None, None, 0
            self.save("session", "index_sent")
        chunk = min(self.CHUNK, self.next_chunk or self.CHUNK)      # halved after a late draw run (D10)
        requests, lines, start = self.pending(), self.lines[:chunk], self.processed
        self.frames = self.new_frames()
        resumed, prov = bool(self.session), self.provider
        base = ln.sync(self.ws, self.lane) if self.lane else None   # the lane's copy, as the workspace is now
        self.running, self.error, self.started, self.started_at = True, None, now(), time.time()
        self.run_no += 1
        if self.run_now:
            self.run_now = False
            self.save("run_now")
        what = ", ".join(filter(None, [f"запитів: {len(requests)}" if requests else "",
                                       f"рядків розмови: {len(lines)}" if lines else "",
                                       f"знімків екрана: {len(self.frames)}" if self.frames else ""]))
        append_jsonl(self.ws / "log.jsonl", {"at": now(), "who": "runner", "text": f"Агент працює ({what})"})
        self.on_change()
        prompt = self._prompt(requests, lines, self.frames)
        (state_dir(self.ws) / "last-prompt.txt").write_text(prompt, encoding="utf-8")
        self.proc = subprocess.Popen(self._command(), cwd=self.cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True, start_new_session=True)
        limit = (self.deadline or 30) if self.lane == "draw" else 900
        late = False
        try:
            out, err = self.proc.communicate(prompt, timeout=limit)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(self.proc.pid, signal.SIGKILL)
            out, err = self.proc.communicate()
            err, late = f"timeout after {limit} s", self.lane == "draw"
        code = self.proc.returncode
        (state_dir(self.ws) / "last-run.json").write_text(out or err or "", encoding="utf-8")
        result, self.fresh, self.rolled, too_large, res = None, False, False, None, None
        if self.stopping:
            self.error = "the agent was stopped"
        else:
            try:
                res = self._parse(prov, out, err)
                result = res.get("result")
                self.session = res.get("session_id") or self.session
                self.context = context_tokens(res) or self.context
                if res.get("is_error"):
                    self.error = str(result or res.get("subtype"))
                    if context_full(res) and resumed:
                        self.session = None      # resuming it can only fail again: the next run starts a new one
                        self.fresh = True
                    elif context_full(res):      # even a new session cannot take this prompt: wait, say why (D1)
                        self.session = None
                        too_large = ", ".join(filter(None, [
                            f"індекс {self.prompt_index_kb} КБ" if self.prompt_index_kb else "",
                            f"рядків {len(lines)}", f"запитів {len(requests)}"]))
                elif self.session and self.context >= self.max_context():
                    self.session = None          # every resumed run pays for the whole context again
                    self.rolled = True
            except (json.JSONDecodeError, TypeError):
                self.error = (err or out or f"exit code {code}").strip()[-400:]
                if self.session and "session" in (err or "").lower():
                    self.session = None          # a stale session: the next run starts fresh
            if code != 0 and not self.error:
                self.error = f"exit code {code}: {(err or '').strip()[-300:]}"
        if late:                             # the draw lane's deadline: its edits are dropped, its batch halved
            self.error = f"не вклалась у {limit} с"
            self.next_chunk = max(1, len(lines) // 2)
            self.over_deadline += 1
            append_jsonl(self.ws / "log.jsonl", {"at": now(), "who": "runner", "text":
                         f"Швидка лінія не вклалась у {limit} с; правки відкинуто, рядки чекають"})
        conflict = False
        if self.lane:                        # one writer moves the run's edits into the workspace (D7)
            if self.error:
                ln.discard(self.ws, self.lane, f"{ln.PREFIX[self.lane]}-{self.run_no}")
            else:
                events = ln.publish(self.ws, self.lane, f"{ln.PREFIX[self.lane]}-{self.run_no}", base)
                conflict = any(e["type"] == "lane/edits-conflicted" for e in events)
                for e in events:
                    if e["type"] != "lane/edits-published":
                        append_jsonl(self.ws / "log.jsonl", {"at": now(), "who": "runner", "text":
                                     f"{ln.NAMES[self.lane]}: " + (
                                         f"файли змінено, поки працював запуск ({', '.join(e['files'])}); правки не "
                                         "внесено, запуск повториться" if e["type"] == "lane/edits-conflicted" else
                                         f"не своя частина дошки, не внесено: {', '.join(e['files'])}")})
                if not conflict:
                    self.next_chunk = None
        self._record_run(res, code, prov)
        self.last_seconds = round(time.time() - self.started_at)
        if self.error and not self.fresh:
            self._backoff()
        else:
            self.fails, self.retry_at = 0, 0.0
        if not self.error and not conflict:  # a failed run leaves its requests and lines in the inbox
            self.done.update(r["id"] for r in requests)
            self.frames_sent.update(f["frame"] for f in self.frames)     # a frame goes to the agent once
            self.processed = start + len(lines)
            self.handled[prov] = self.processed
            if self.index_pending:
                self.index_sent, self.index_pending = self.index_pending, None
        if not self.session:
            self.index_sent = None
            self.context = 0
        with self.lock:
            done, session, index_sent, processed, runs, handled = (self.done, self.session, self.index_sent,
                                                                   self.processed, self.run_no, self.handled)
            frames_sent = self.frames_sent
            self.refresh()                   # the board may have changed the pace, the pause or the provider meanwhile
            self.done |= done
            self.frames_sent |= frames_sent
            self.handled.update(handled)
            self.sessions[prov] = session    # the run's own provider keeps the session, even after a switch
            self.session = self.sessions.get(self.provider)
            self.index_sent = index_sent if self.provider == prov else None
            self.run_no = runs
            self.processed = max(self.processed, processed)
            self.save("session", "done", "runs", "index_sent", "processed_until", "frames_sent")
            if conflict:                     # nothing was published: the same items again, at once, on a fresh copy
                self.run_now = True
                self.save("run_now")
        self.last = now()
        self.running = False
        append_jsonl(self.ws / "log.jsonl", {"at": now(), "who": "agent", "error": bool(self.error),
                                             "text": (result or self.error or "(без відповіді)").strip()[:1500]})
        if self.fresh:
            append_jsonl(self.ws / "log.jsonl", {"at": now(), "who": "runner", "text":
                         "Контекст сесії заповнено; наступний запуск почне нову сесію"})
        elif self.rolled:
            append_jsonl(self.ws / "log.jsonl", {"at": now(), "who": "runner", "text":
                         f"Контекст сесії досяг ліміту {self.max_context() // 1000} тис. токенів; наступний запуск "
                         "почне нову сесію"})
        elif self.error:
            self._log_backoff(f"Новий запит не вміщується: {too_large}; " if too_large else "")
        self.on_change()

    @staticmethod
    def _parse(provider: str, out: str, err: str) -> dict:
        """The CLI's answer as one result: Claude Code prints one JSON object, Codex JSON lines."""
        if provider != "codex":
            return json.loads(out)
        res = pv.parse_codex(out)
        if res["is_error"] and not res.get("session_id") and res["result"] == "no thread started":
            res["result"] = (err or out or "no output").strip()[-400:]
        return res

    def _review(self, r: dict) -> dict:
        """run-second-opinion: one read-only run of the reviewer; its ranked findings become advice about the variant.
        A one-off session: the meeting's session and line cursor do not move (review lanes-provider D5)."""
        who, model, variant = r.get("provider") or "codex", r.get("model"), r.get("variant")
        started, res, error, findings = time.time(), {}, None, []
        try:
            data = load(self.ws)
            v = next((v for v in data["variants"] if v["id"] == variant), None)
            if v is None:
                raise RuntimeError(f"no variant {variant}")
            if who not in pv.allowed(self.settings):
                raise RuntimeError(f"this project allows only {', '.join(pv.allowed(self.settings))}")
            extra = pj.project_instructions(self.project, self.settings)       # its findings become advice
            proc = subprocess.run(pv.review_command(who, model, extra), cwd=self.ws, input=pv.review_prompt(self.ws, v),
                                  capture_output=True, text=True, timeout=pv.REVIEW_TIMEOUT, start_new_session=True)
            res = self._parse(who, proc.stdout, proc.stderr)
            if res.get("is_error"):
                raise RuntimeError(str(res.get("result")))
            findings = pv.parse_findings(res.get("result"))
            if not findings:
                error = "the answer has no findings"
        except subprocess.TimeoutExpired:
            error = f"timeout after {pv.REVIEW_TIMEOUT} s"
        except (RuntimeError, DomainError, OSError, json.JSONDecodeError) as exc:
            error = str(exc)[:300]
        by = f"{who} · друга думка"
        for f in findings:
            give_advice(self.ws, {**f, "variant": variant}, by)
        with self.lock:
            self.refresh()
            self.done.add(r["id"])
            self.save("done")
        self.reviewing.discard(r["id"])
        total = res.get("total_cost_usd")
        append_jsonl(state_dir(self.ws) / "runs.jsonl", {
            "run": r["id"], "at": now(), "seconds": round(time.time() - started), "provider": who,
            "session": None, "context": None, "session_cost_usd": None,
            "cost_usd": round(float(total), 6) if isinstance(total, (int, float)) else None,
            **({"tokens": res["tokens"]} if res.get("tokens") else {}), "error": error})
        label = pv.review_label(who, model)
        append_jsonl(self.ws / "log.jsonl", {"at": now(), "who": "runner", "error": bool(error), "text":
                     f"{label} про {variant}: зауважень {len(findings)}" if not error else
                     f"{label} про {variant}: відповідь без зауважень у потрібному форматі"
                     if error == "the answer has no findings" else f"{label} про {variant}: {error}"})
        self.on_change()
        event = {"type": "review/finished", "review": r["id"], "advice": len(findings),
                 "seconds": round(time.time() - started)}
        return {**event, "type": "review/failed", "error": error} if error else event

    def _record_run(self, res: dict | None, code, provider: str = "claude") -> None:
        """One line per run in runs.jsonl, failed runs included: its context and what it cost (D6); a Codex run
        records its tokens, its cost is unknown (review lanes-provider D4)."""
        res = res if isinstance(res, dict) else {}
        session = res.get("session_id")
        total = res.get("total_cost_usd")
        total = float(total) if isinstance(total, (int, float)) else None
        previous, previous_tokens = None, None
        for line in read_jsonl(state_dir(self.ws) / "runs.jsonl"):
            if session and line.get("session") == session and line.get("session_cost_usd") is not None:
                previous = line["session_cost_usd"]
            if session and line.get("session") == session and line.get("session_tokens"):
                previous_tokens = line["session_tokens"]
        row = {"run": f"{ln.PREFIX[self.lane]}-{self.run_no}" if self.lane else self.run_no, "at": now(),
               "seconds": round(time.time() - getattr(self, "started_at", time.time())), "lane": self.lane,
               "provider": provider, "session": session, "context": context_tokens(res) if res else None,
               "session_cost_usd": total, "cost_usd": px.run_cost(total, previous),
               "error": (self.error or "")[:200] or None}
        if self.frames:                      # given as images; older ones only named
            row["frames"] = [f["frame"] for f in self.frames[-cap.AGENT_FRAMES:]]
            row["frames_named"] = [f["frame"] for f in self.frames[:-cap.AGENT_FRAMES]]
        if res.get("tokens"):
            row.update(session_tokens=res["tokens"], tokens=pv.run_tokens(res["tokens"], previous_tokens))
        append_jsonl(state_dir(self.ws) / "runs.jsonl", row)

    def status(self) -> dict:
        """agent.status.json: what the board shows about the agent process."""
        return {"state": "running" if self.running else "waiting", "run": self.run_no, "started": self.started,
                "last": self.last, "error": self.error, "context": self.context, "session": bool(self.session),
                "model": self.model_name(), "processed_until": self.processed, "running": self.running,
                "seconds": getattr(self, "last_seconds", None), "over_deadline": self.over_deadline,
                "fails": self.fails, "next_try_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.retry_at))
                if self.fails and self.retry_at else None, "pid": os.getpid()}


def context_full(res: dict) -> bool:
    """The prompt no longer fits the model's context window. Only Claude Code's "Prompt is too long" says so; another
    blocking limit (a usage limit) is an ordinary failure that keeps the session (review 2026-12-14 D2)."""
    if res.get("provider") == "codex":
        return pv.codex_context_full(str(res.get("result")))
    return "prompt is too long" in str(res.get("result")).lower()


def context_tokens(res: dict) -> int:
    """The size of the session's context: what the last model request of the run carried."""
    if res.get("provider") == "codex":
        return int(res.get("context_tokens") or 0)
    usage = res.get("usage") or {}
    last = (usage.get("iterations") or [usage])[-1]
    return sum(int(last.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens",
                                                "cache_creation_input_tokens", "output_tokens"))


def read_only_rules(sources: list[Path], ws: Path) -> list[str]:
    """Claude Code deny rules that keep the project read-only for the agent (D8). When the workspace lies inside a
    source folder, every sibling on the way down to it is denied instead of the whole folder."""
    rules: list[str] = []

    def deny(path: Path, folder: bool):
        target = f"/{path}/**" if folder else f"/{path}"
        rules.extend(f"{tool}({target})" for tool in ("Edit", "Write", "NotebookEdit"))

    for src in sources:
        src, ws_r = src.resolve(), ws.resolve()
        if ws_r == src or src in ws_r.parents:
            here = src
            for part in ws_r.relative_to(src).parts:
                for child in sorted(here.iterdir()):
                    if child.name != part:
                        deny(child, child.is_dir())
                here = here / part
        elif ws_r not in src.parents:
            deny(src, True)
    return list(dict.fromkeys(rules))


# --- following the meeting -----------------------------------------------------------------------------------------

class Listener:
    """The listening process: follows a voice-to-clip recording and appends its lines to transcript.md; it never
    calls the agent (review 2026-12-09 D1). Cursor, recording folder and mode in listen.yaml, state in
    listen.status.json."""

    def __init__(self, ws: Path, mode: str = "attach"):
        self.ws, self.mode = ws, mode
        self.on = False
        self.error = None
        st = read_yaml(state_dir(ws) / "listen.yaml", {})
        st = st if isinstance(st, dict) else {}
        self.cursor = int(st.get("cursor") or 0)
        self.folder = st.get("folder")
        self.recent: list[dict] = list(px.read_status(ws, "listen").get("recent") or [])

    def _vtc(self, *args, timeout=90) -> subprocess.CompletedProcess:
        return vtc(*args, timeout=timeout)

    def follow(self, folder: str | None) -> None:
        """Another recording than the one this workspace followed: from its first line."""
        if folder != self.folder:
            self.folder, self.cursor = folder, 0
        self._save()

    def parse(self, stdout: str) -> list[dict]:
        new = []
        for raw in stdout.splitlines():
            raw = raw.strip()
            if m := re.match(r"^cursor:\s*(\d+)", raw):
                self.cursor = max(self.cursor, int(m.group(1)))
                continue
            if re.match(r"^status:\s*(\w+)", raw):
                continue
            try:
                item = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not isinstance(item, dict):
                continue
            if isinstance(item.get("cursor"), int):
                self.cursor = max(self.cursor, item["cursor"])
            if "text" not in item:
                continue
            self.cursor = max(self.cursor, int(item.get("n") or 0))
            start = float(item.get("start") or 0)
            new.append({"t": f"{int(start // 60):02d}:{int(start % 60):02d}",
                        "who": {"me": "Me", "them": "Them"}.get(str(item.get("who")), str(item.get("who") or "?")),
                        "text": str(item["text"]).strip()})
        return new

    def _save(self):
        write_state(state_dir(self.ws) / "listen.yaml",
                    {"cursor": self.cursor, "folder": self.folder, "mode": self.mode})

    def status(self) -> dict:
        return {"state": "listening" if self.on else "stopped", "mode": self.mode, "recording": self.folder,
                "cursor": self.cursor, "recent": self.recent[-8:], "error": self.error, "pid": os.getpid()}

    def receive(self, stdout: str) -> list[dict]:
        """One tail's output: new lines to transcript.md, the cursor and the status file."""
        new = self.parse(stdout)
        if new:
            append_transcript(self.ws, new)
            self.recent = (self.recent + new)[-8:]
            self.error = None
        self._save()
        px.write_status(self.ws, "listen", self.status())
        return new

    def run(self) -> None:
        self.on = True
        px.write_status(self.ws, "listen", self.status())
        while self.on:
            try:
                run = self._vtc("tail", "--since", str(self.cursor), "--wait", "20", "--json", timeout=60)
            except subprocess.TimeoutExpired:
                continue
            if not self.on:
                break
            self.receive(run.stdout)
            if run.returncode != 0 and not run.stdout.strip():
                self.error = f"voice-to-clip tail failed: {(run.stderr or '').strip()[:160]}; retrying in 5 s"
                print(self.error, flush=True)
                px.write_status(self.ws, "listen", self.status())
                time.sleep(5)


def vtc(*args, timeout=90) -> subprocess.CompletedProcess:
    return subprocess.run(["voice-to-clip", "meeting", *args], capture_output=True, text=True, timeout=timeout)


def recording_folder() -> str | None:
    """The folder of the voice-to-clip recording that runs now, or None."""
    try:
        if "recording" not in vtc("status", timeout=20).stdout:
            return None
        return vtc("path", timeout=20).stdout.strip() or None
    except (OSError, subprocess.TimeoutExpired):
        return None


# --- the processes (chapter `processes`): the same code for the CLI and the panel --------------------------------

def _log_events(ws: Path, events: list[dict], who: str = "people") -> None:
    words = {"agent/process-started": "агента запущено", "agent/process-stopped": "агента зупинено",
             "agent/paused": "агент на паузі", "agent/resumed": "агента увімкнено",
             "listening/started": "слухання запущено", "listening/stopped": "слухання зупинено",
             "capture/window-chosen": "вибрано вікно зустрічі", "capture/started": "стежу за вікном зустрічі",
             "capture/stopped": "не стежу за вікном зустрічі", "screen/captured": "знімок екрана",
             "screen/frame-deleted": "видалено знімок екрана"}
    for e in events:
        extra = {"agent/process-started": f" (pid {e.get('pid')})",
                 "capture/window-chosen": f" «{e.get('title')}»", "capture/started": f" кожні {e.get('every_s')} с",
                 "capture/stopped": f": {e['panel']}" if e.get("panel") else f" (знімків: {e.get('frames')})",
                 "screen/captured": f" {e.get('frame')}", "screen/frame-deleted": f" {e.get('frame')}",
                 "listening/started": f" ({e.get('mode')}, з рядка {e.get('since')})",
                 "listening/stopped": f" (рядок {e.get('last_line')}, запис {'зупинено' if e.get('recording') == 'stopped' else 'триває'})"}
        append_jsonl(ws / "log.jsonl", {"at": now(), "who": who, "text": words.get(e["type"], e["type"])
                                        + extra.get(e["type"], "")})


def agent_args(model: str | None, sources: list[Path], project: Path | None) -> list[str]:
    out = ["--model", model] if model else []
    for s in sources:
        out += ["--source", str(s)]
    return out + (["--project", str(project)] if project else [])


def start_agent(ws: Path, by: str = "host", client: str | None = None, model: str | None = None,
                sources: list[Path] | None = None, project: Path | None = None,
                settings: dict | None = None) -> list[dict]:
    snap = px.snapshot(ws, "agent")
    st = read_yaml(state_dir(ws) / "agent.yaml", {})
    processed = int((st if isinstance(st, dict) else {}).get("processed_until") or 0)
    total = len(read_transcript(ws))
    provider = pv.in_force((st if isinstance(st, dict) else {}).get("provider"), settings)
    state = {"pid": (snap["record"] or {}).get("pid"), "alive": snap["alive"], "provider": provider,
             "installed": pv.installed(provider),
             "catch_up": {"from": processed + 1, "until": total} if isinstance(st, dict) and "processed_until" in st
             and total > processed else None}
    events = px.decide_agent_start(state, {"by": by, "client": client})
    if events:
        rec = px.spawn(ws, "agent", ["agent", str(ws), "--run", "--by", by, *agent_args(model, sources or [], project)])
        events[0]["pid"] = rec["pid"]
        _log_events(ws, events)
    return events


def stop_agent(ws: Path, client: str | None = None) -> list[dict]:
    snap = px.snapshot(ws, "agent")
    events = px.decide_agent_stop({"pid": (snap["record"] or {}).get("pid"), "alive": snap["alive"]},
                                  {"client": client})
    px.terminate(ws, "agent")
    _log_events(ws, events)
    return events


def set_agent_paused(ws: Path, paused: bool, client: str | None = None) -> list[dict]:
    path = state_dir(ws) / "agent.yaml"
    with state_lock(ws):
        st = read_yaml(path, {})
        st = st if isinstance(st, dict) else {}
        events = px.decide_set_paused({"paused": bool(st.get("paused"))}, {"paused": paused, "client": client})
        if events:
            st["paused"] = paused
            write_state(path, st)
    _log_events(ws, events)
    return events


def set_context_limit(ws: Path, limit_k, client: str | None = None, default_k: int = Agent.MAX_CONTEXT_K) -> list[dict]:
    """The panel's slider: the context limit for this meeting, kept in agent.yaml; the project settings keep their
    default (review 2026-12-14 D5)."""
    path = state_dir(ws) / "agent.yaml"
    with state_lock(ws):
        st = read_yaml(path, {})
        st = st if isinstance(st, dict) else {}
        events = px.decide_set_context_limit({"limit_k": st.get("context_limit_k") or default_k},
                                             {"limit_k": limit_k, "client": client})
        if events:
            st["context_limit_k"] = events[0]["limit_k"]
            write_state(path, st)
    for e in events:
        append_jsonl(ws / "log.jsonl", {"at": now(), "who": "people",
                                        "text": f"ліміт контексту на цю зустріч: {e['limit_k']} тис. токенів"})
    return events


def choose_provider(ws: Path, provider: str, client: str | None = None, by: str = "host",
                    settings: dict | None = None) -> list[dict]:
    """choose-agent-provider: Claude Code or Codex for this meeting, kept in agent.yaml; the run under way finishes
    with its provider, the next run uses the new one (review lanes-provider D1)."""
    path = state_dir(ws) / "agent.yaml"
    with state_lock(ws):
        st = read_yaml(path, {})
        st = st if isinstance(st, dict) else {}
        state = {"provider": pv.in_force(st.get("provider"), settings), "allowed": pv.allowed(settings),
                 "installed": {p: pv.installed(p) for p in pv.PROVIDERS}}
        events = pv.decide_choose(state, {"provider": provider, "client": client, "by": by})
        if events or by == "serve":
            st["provider"] = provider
            write_state(path, st)
    for e in events:
        append_jsonl(ws / "log.jsonl", {"at": now(), "who": "people", "text":
                     f"агент на цій зустрічі: {pv.LABELS[e['provider']]} (з наступного запуску)"})
    return events


def ask_review(ws: Path, variant: str, client: str | None = None, settings: dict | None = None) -> list[dict]:
    """ask-second-opinion: the request goes through requests.jsonl, so the agent process runs it."""
    st = read_yaml(state_dir(ws) / "agent.yaml", {})
    st = st if isinstance(st, dict) else {}
    done = set(st.get("done") or [])
    reviews = [r for r in read_jsonl(ws / "requests.jsonl") if r.get("kind") == "review"]
    provider = pv.in_force(st.get("provider"), settings)
    state = {"variants": [v["id"] for v in load(ws)["variants"]],
             "under_way": [r.get("variant") for r in reviews if r.get("id") not in done],
             "reviewer": pv.reviewer(provider, settings), "next_id": f"rv-{len(reviews) + 1}",
             "installed": {p: pv.installed(p) for p in pv.PROVIDERS}}
    events = pv.decide_ask_review(state, {"variant": variant, "client": client})
    for e in events:
        append_jsonl(ws / "requests.jsonl", {"id": e["review"], "kind": "review", "at": now(), "variant": e["variant"],
                                             "provider": e["provider"], "model": e["model"]})
        append_jsonl(ws / "log.jsonl", {"at": now(), "who": "people", "text":
                     f"{pv.review_label(e['provider'], e['model'])} про {e['variant']}: запитано"})
    return events


def set_lanes(ws: Path, mode: str, client: str | None = None, settings: dict | None = None,
              deadline_s=None) -> list[dict]:
    """set-agent-lanes: one lane (the runner as before) or two (draw and think), kept in agent.yaml; back to one, the
    runner continues from the draw lane's cursor (review lanes-provider D6, D11)."""
    path = state_dir(ws) / "agent.yaml"
    with state_lock(ws):
        st = read_yaml(path, {})
        st = st if isinstance(st, dict) else {}
        lanes = st.get("lanes") if isinstance(st.get("lanes"), dict) else {}
        state = {"mode": lanes.get("mode", "one"), "provider": pv.in_force(st.get("provider"), settings),
                 "settings": settings, "processed_until": int(st.get("processed_until") or 0)}
        for lane in ln.LANES:
            if (lanes.get(lane) or {}).get("processed_until") is not None:
                state[f"{lane}_until"] = int(lanes[lane]["processed_until"])
        events = ln.decide_set_lanes(state, {"lanes": mode, "client": client, "deadline_s": deadline_s})
        for e in events:
            if e["lanes"] == "two":
                fresh = state["mode"] != "two"
                st["lanes"] = {"mode": "two", **{lane: {**({} if fresh else lanes.get(lane) or {}), **e[lane]}
                                                 for lane in ln.LANES}}
            else:
                st["lanes"] = {**lanes, "mode": "one"}
                st["processed_until"] = e["processed_until"]
            write_state(path, st)
    for e in events:
        text = (f"дві лінії: малює {e['draw'].get('model') or 'default'} (до {e['draw']['deadline_s']} с), думає "
                f"{e['think'].get('model') or 'default'}" if e["lanes"] == "two" else
                "одна лінія" + (f"; не обдумано: {e['not_thought_over']}" if e.get("not_thought_over") else ""))
        append_jsonl(ws / "log.jsonl", {"at": now(), "who": "people", "text": text})
    return events


class LaneSet:
    """The two lanes seen as one runner (grading waits for both lanes and the writer; review lanes-provider D12)."""

    def __init__(self, ws: Path, sources: list[Path], on_change, settings: dict | None = None,
                 project: Path | None = None, enabled: bool | None = True, runner: bool = True):
        self.ws = ws
        self.lanes = {lane: Agent(ws, None, sources, on_change, enabled=enabled, project=project, settings=settings,
                                  runner=runner, lane=lane) for lane in ln.LANES}
        self.wake = _Wake([a.wake for a in self.lanes.values()])

    @property
    def running(self) -> bool:
        return any(a.running for a in self.lanes.values()) or ln.WRITER.locked()

    @property
    def lines(self) -> list[dict]:
        return max((a.lines for a in self.lanes.values()), key=len)

    def pending(self) -> list[dict]:
        return [r for a in self.lanes.values() for r in a.pending()]

    @property
    def run_now(self) -> bool:
        return any(a.run_now for a in self.lanes.values())

    @run_now.setter
    def run_now(self, value: bool) -> None:
        for a in self.lanes.values():
            a.run_now = value

    def save(self, *keys: str) -> None:
        for a in self.lanes.values():
            a.save(*keys)

    def stop(self) -> None:
        for a in self.lanes.values():
            a.stop()

    def status(self) -> dict:
        return {lane: a.status() for lane, a in self.lanes.items()}


class _Wake:
    def __init__(self, events):
        self.events = events

    def set(self):
        for e in self.events:
            e.set()


def usage(ws: Path, agent: "Agent", status: dict) -> dict:
    """The private panel's session size and meeting cost (show-agent-usage)."""
    return px.usage_view(read_jsonl(state_dir(ws) / "runs.jsonl"), agent.run_no, int(status.get("context") or 0),
                         agent.limit_k(), bool(agent.session))


def board_set(ws: Path, key: str, value) -> None:
    """One top-level line of board.yaml, keeping the rest of the file as written."""
    path = ws / "board.yaml"
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    line = f"{key}: {yaml.safe_dump(value, default_flow_style=True, allow_unicode=True, width=1_000_000).strip().removesuffix('...').strip()}"
    if re.search(rf"(?m)^{key}:.*$", text):
        text = re.sub(rf"(?m)^{key}:.*$", line, text, count=1)
    else:
        text = (text.rstrip("\n") + "\n" if text.strip() else "") + line + "\n"
    path.write_text(text, encoding="utf-8")


def choose_language(ws: Path, language: str, client: str | None = None) -> list[dict]:
    """choose-meeting-language: uk or en in board.yaml; from the next recording and the next agent run; nothing on
    the board is translated (review language-solo-prepare-bundle D1)."""
    board = read_yaml(ws / "board.yaml", {})
    board = board if isinstance(board, dict) else {}
    events = lg.decide_choose({"language": lg.language_of(board), "set": "language" in board},
                              {"language": language, "client": client})
    for e in events:
        board_set(ws, "language", e["language"])
        append_jsonl(ws / "log.jsonl", {"at": now(), "who": "people", "text":
                     f"мова зустрічі: {e['language']} (з наступного запису і запуску агента)"})
    return events


def set_solo(ws: Path, solo: bool, client: str | None = None) -> list[dict]:
    """set-solo-mode: an architecture meeting with one person thinking aloud (review language-solo-prepare-bundle D5)."""
    if client and client not in LOCAL:
        raise DomainError("forbidden", "solo is set only from this computer")
    board = read_yaml(ws / "board.yaml", {})
    board = board if isinstance(board, dict) else {}
    if solo and mt.meeting_type_of(board) != "architecture":
        raise DomainError("invalid", "solo is an option of the architecture meeting")
    if bool(board.get("solo")) == solo:
        return []
    board_set(ws, "solo", bool(solo))
    append_jsonl(ws / "log.jsonl", {"at": now(), "who": "people",
                                    "text": "один, вголос: так" if solo else "один, вголос: ні"})
    return [{"type": "meeting/solo-set", "solo": bool(solo), "sections": list(mt.TYPES["architecture"]["sections"])}]


def recording_meta(folder: str | None) -> dict:
    """The recording's own language and mode (voice-to-clip writes meta.json in its folder)."""
    try:
        meta = json.loads((Path(folder) / "meta.json").read_text(encoding="utf-8")) if folder else {}
    except (OSError, json.JSONDecodeError):
        meta = {}
    return meta if isinstance(meta, dict) else {}


def start_listening(ws: Path, mode: str, client: str | None = None) -> list[dict]:
    snap = px.snapshot(ws, "listen")
    st = read_yaml(state_dir(ws) / "listen.yaml", {})
    st = st if isinstance(st, dict) else {}
    present = bool(shutil.which("voice-to-clip"))
    state = {"pid": (snap["record"] or {}).get("pid"), "alive": snap["alive"], "voice_to_clip": present,
             "recording": recording_folder() if present and not snap["alive"] else None,
             "folder": st.get("folder"), "cursor": st.get("cursor")}
    events = px.decide_listening_start(state, {"mode": mode, "client": client})
    board = read_yaml(ws / "board.yaml", {})
    board = board if isinstance(board, dict) else {}
    lang, solo = lg.language_of(board), bool(board.get("solo"))
    if mode == "record":                 # the meeting's language; solo records the microphone only (D2, D6)
        cmd = ["voice-to-clip", "--listen" if solo else "--meeting", "--language", lang]
        events[0]["started"] = " ".join(cmd)
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        for _ in range(15):
            time.sleep(1)
            if folder := recording_folder():
                events[0]["recording"] = folder
                break
        else:
            raise DomainError("failed", "voice-to-clip did not start recording within 15 s")
    else:                                # attaching follows the recording as it is
        meta = recording_meta(events[0].get("recording"))
        notes = []
        if meta.get("language") and meta["language"] != lang:
            events[0]["recording_language"] = meta["language"]
            notes.append(f"запис ведеться мовою {meta['language']}, зустріч — {lang}; розпізнавання не змінюється")
        if solo and meta.get("mode") == "meeting":
            events[0]["channels"] = ["Me", "Them"]
            notes.append("запис двоканальний: рядки Them лишаються Them")
        events[0]["notes"] = notes
    rec = px.spawn(ws, "listen", ["listen", str(ws), "--run", "--mode", mode])
    events[0]["pid"] = rec["pid"]
    _log_events(ws, events)
    for note in events[0].get("notes") or []:
        append_jsonl(ws / "log.jsonl", {"at": now(), "who": "listen", "text": note})
    return events


def stop_listening(ws: Path, stop_recording: bool = False, client: str | None = None) -> list[dict]:
    snap = px.snapshot(ws, "listen")
    st = read_yaml(state_dir(ws) / "listen.yaml", {})
    events = px.decide_listening_stop({"pid": (snap["record"] or {}).get("pid"), "alive": snap["alive"],
                                       "cursor": (st if isinstance(st, dict) else {}).get("cursor")},
                                      {"stop_recording": stop_recording, "client": client})
    px.terminate(ws, "listen")
    if stop_recording:
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            vtc("stop", timeout=20)
    _log_events(ws, events)
    return events


def run_agent_process(ws: Path, model: str | None, sources: list[Path], project: Path | None, settings: dict,
                      by: str) -> int:
    """`arch-meeting agent WS --run`: the agent process itself (started detached by --start, the panel or serve)."""
    snap = px.snapshot(ws, "agent")
    if snap["alive"] and snap["record"]["pid"] != os.getpid():
        print(f"conflict: the agent already runs (pid {snap['record']['pid']})", file=sys.stderr)
        return 1
    px.claim(ws, "agent", by=by)
    agent: Agent | None = None

    lanes: dict = {}

    def changed():
        if agent:
            px.write_status(ws, "agent", {**agent.status(), **({"lanes": lanes["set"].status()} if lanes else {})})

    agent = Agent(ws, model, sources, changed, project=project, settings=settings, runner=False)

    def stop(*_):
        agent.stop()
        if lanes:
            lanes["set"].stop()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    changed()
    print(f"agent: pid {os.getpid()}, workspace {ws}, model {model or 'default'}", flush=True)
    agent.runner = True
    try:
        while not agent.stopping:
            time.sleep(0.5)
            if agent.lanes_mode == "two" and not lanes:          # two lanes switched on (set-agent-lanes)
                lanes["set"] = LaneSet(ws, sources, changed, settings, project, enabled=None)
                changed()
            elif agent.lanes_mode != "two" and lanes:
                lanes.pop("set").stop()
                changed()
        while agent.running or (lanes and lanes["set"].running):  # killed runs log themselves as failed
            time.sleep(0.1)
    finally:
        px.paths(ws, "agent")["status"].unlink(missing_ok=True)
        px.release(ws, "agent")
    print("agent: stopped", flush=True)
    return 0


def run_listen_process(ws: Path, mode: str) -> int:
    """`arch-meeting listen WS --run`: the listening process itself."""
    snap = px.snapshot(ws, "listen")
    if snap["alive"] and snap["record"]["pid"] != os.getpid():
        print(f"conflict: listening already runs (pid {snap['record']['pid']})", file=sys.stderr)
        return 1
    px.claim(ws, "listen", mode=mode)
    listener = Listener(ws, mode)

    def end(*_):
        listener.on = False
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, end)
    signal.signal(signal.SIGINT, end)
    try:
        listener.follow(recording_folder())
        print(f"listen: pid {os.getpid()}, {mode}, recording {listener.folder}, from line {listener.cursor + 1}",
              flush=True)
        listener.run()
    finally:
        listener.on = False
        px.write_status(ws, "listen", listener.status())
        px.release(ws, "listen")
        print("listen: stopped", flush=True)
    return 0


# --- screen capture (chapter capture) -------------------------------------------------------------------------------

def capture_settings(ws: Path) -> dict:
    """capture.command and capture.every_s of the linked project's settings."""
    folder = project_of(ws, read_yaml(ws / "board.yaml", {}) or None)
    try:
        c = pj.read_settings(Path(folder)).get("capture") if folder else None
    except DomainError:
        c = None
    return c if isinstance(c, dict) else {}


def capture_frames(ws: Path) -> dict[str, dict]:
    return cap.frames(read_jsonl(ws / cap.LOG))


def choose_window(ws: Path, client: str | None = None) -> list[dict]:
    state = {"xdotool": bool(shutil.which("xdotool"))}
    cap.decide_choose(state, {"client": client})          # refusals before the host is asked to click
    events = cap.decide_choose(state, {"client": client, "picked": cap.pick_window()})
    cap.write_window(ws, events[0])
    events[0]["written_to"] = cap.WINDOW
    _log_events(ws, events)
    return events


def shoot_screen(ws: Path, client: str | None = None, at: str | None = None) -> list[dict]:
    template = capture_settings(ws).get("command") or cap.COMMANDS[cap.os_name()]
    with state_lock(ws):                 # the capture process numbers frames too
        events = cap.decide_shoot({"window": cap.read_window(ws).get("window"),
                                   "last_frame": cap.last_number(capture_frames(ws)),
                                   "line": len(read_transcript(ws)), "command": template},
                                  {"at": at or now(), "client": client})
        e = events[0]
        (ws / cap.FOLDER).mkdir(exist_ok=True)
        cap.shoot(shlex.split(e["command"]), ws, ws / e["file"])
        append_jsonl(ws / cap.LOG, e)
    _log_events(ws, events)
    return events


# --- the Meet chat (chapter `meet`) -----------------------------------------------------------------------------------

def meet_events(ws: Path) -> list[dict]:
    return read_jsonl(state_dir(ws) / meet.LOG)


def meet_sending(ws: Path) -> dict:
    return {**meet.OFF, **read_yaml(state_dir(ws) / meet.SETTINGS, {})}


def meet_state(ws: Path) -> dict:
    return meet.state_of(meet_events(ws), meet_sending(ws))


def meet_append(ws: Path, events: list[dict]) -> list[dict]:
    for e in events:
        append_jsonl(state_dir(ws) / meet.LOG, e)
    return events


def meet_set_sending(ws: Path, command: dict) -> list[dict]:
    with state_lock(ws):
        events = meet.decide_set_sending(meet_state(ws), {**command, "at": now()})
        settings = {k: events[0][k] for k in ("enabled", "auto", "kinds", "from") if k in events[0]}
        if settings["auto"]:             # what stands on the board now is never sent by itself (D4)
            settings["seen"] = {ref: i["origin"] for ref, i in meet.auto_items(load(ws)).items()}
        write_state(state_dir(ws) / meet.SETTINGS, settings)
    auto = [lg.MEET["uk"]["auto"][k] for k in settings["kinds"]] if settings["auto"] else []
    append_jsonl(ws / "log.jsonl", {"at": now(), "who": "people", "text":
                                    f"надсилання в чат Meet {'увімкнено' if settings['enabled'] else 'вимкнено'}"
                                    + (f"; автоматично: {', '.join(auto)}" if auto else "")})
    return events


def meet_auto(ws: Path, before: dict[str, dict]) -> tuple[list[dict], dict[str, dict]]:
    """auto-send-to-meet, one look at the board: a new item is queued when two looks in a row found it the same (the
    agent may be writing the file). An item met while no call is linked is not kept for later. Returns the events and
    this look."""
    items = meet.auto_items(load(ws))
    with state_lock(ws):
        settings = meet_sending(ws)
        if not settings["auto"]:
            return [], items
        seen, events = dict(settings.get("seen") or {}), []
        new, rewritten = meet.auto_new(items, seen, settings["kinds"])
        ready = [r for r in new if before.get(r) == items[r]]
        for ref in ready:
            events += meet_append(ws, meet.decide_auto({**meet_state(ws), "terms": forbidden_terms(ws)},
                                                       {"item": ref, **items[ref], "at": now()}))
        if ready or rewritten:
            seen.update({r: items[r]["origin"] for r in ready + rewritten})
            write_state(state_dir(ws) / meet.SETTINGS, {**settings, "seen": seen})
    return events, items


def meet_cancel(ws: Path, message: str) -> list[dict]:
    with state_lock(ws):
        return meet_append(ws, meet.decide_cancel(meet_state(ws), {"message": message}))


def meet_preview(ws: Path, ref: str) -> dict:
    return meet.preview(load(ws), capture_frames(ws), ref)


def meet_picture(ws: Path, body: bytes) -> str:
    """The PNG the board's page made of a diagram, kept until it is sent; its name is its content's."""
    if len(body) > meet.MAX_PICTURE or not body.startswith(b"\x89PNG\r\n\x1a\n"):
        raise DomainError("invalid", f"картинка має бути PNG до {meet.MAX_PICTURE // 1_000_000} МБ")
    folder = state_dir(ws) / "meet"
    folder.mkdir(exist_ok=True)
    name = f"{hashlib.sha1(body).hexdigest()[:16]}.png"
    (folder / name).write_bytes(body)
    return name


def meet_send(ws: Path, command: dict, png: str = "") -> list[dict]:
    """The picture is what the preview of this item says, never a path from the page; `png` names the diagram's PNG."""
    seen = meet_preview(ws, command["item"])
    if seen["picture"]:
        file = seen["source"].get("file") or (f"{STATE}/meet/{png}" if re.fullmatch(r"[0-9a-f]{16}\.png", png) else "")
        if not file or not (ws / file).is_file():
            raise DomainError("not-found", "картинку не підготовлено; відкрийте перегляд ще раз")
        command = {**command, "picture": seen["picture"], "file": file, "says": seen["source"].get("says")}
    with state_lock(ws):
        return meet_append(ws, meet.decide_send({**meet_state(ws), "terms": forbidden_terms(ws)},
                                                {**command, "at": now()}))


def meet_extension(ws: Path, body: dict) -> tuple[dict, list[dict]]:
    """One word from the extension: the call it stands in, the result of the last message; the answer is the next
    message. What it does not name it does not change."""
    code = meet.pairing_code()
    if not secrets.compare_digest(str(body.get("token")), code):
        raise DomainError("forbidden", "wrong pairing code")
    with state_lock(ws):
        events = []
        if isinstance(body.get("result"), dict):          # also when sending was switched off meanwhile
            r = {k: body["result"].get(k) for k in ("message", "seen_in_chat", "error")}
            events += meet_append(ws, meet.decide_deliver(meet_state(ws), {**r, "at": now()}))
        events += meet_append(ws, meet.decide_link({**meet_state(ws), "code": code}, body))
        state, m = meet_state(ws), None
        if state["link"] and not body.get("left") and (m := meet.next_message(state, now())):
            taken = meet_append(ws, meet.decide_deliver(state, {"message": m["message"], "at": now(),
                                                                "meeting_code": state["link"]["meeting_code"]}))
            events += taken
            m = m if taken else None
    if not m:
        return {"message": None}, events
    message = {"id": m["message"], "text": m["text"]}
    if m.get("picture"):                 # a file deleted meanwhile: the extension reports that it got no picture
        with contextlib.suppress(OSError):
            message["picture"] = {"name": m["picture"], "data": ""}
            message["picture"]["data"] = base64.b64encode((ws / m["file"]).read_bytes()).decode()
    return {"message": message}, events


def meet_overdue(ws: Path, silent_s: float) -> list[dict]:
    age = lambda at: time.time() - time.mktime(time.strptime(at, "%Y-%m-%d %H:%M:%S"))
    with state_lock(ws):
        return meet_append(ws, meet.overdue(meet_state(ws), silent_s, age))


def start_capture(ws: Path, every_s: int | None = None, client: str | None = None) -> list[dict]:
    snap = px.snapshot(ws, "capture")
    events = cap.decide_start({"pid": (snap["record"] or {}).get("pid"), "alive": snap["alive"],
                               "window": cap.read_window(ws).get("window")},
                              {"every_s": every_s or capture_settings(ws).get("every_s"), "client": client})
    rec = px.spawn(ws, "capture", ["capture", str(ws), "--run", "--every", str(events[0]["every_s"])])
    events[0].update(pid=rec["pid"], pid_file=str(px.paths(ws, "capture")["pid"].relative_to(ws)))
    _log_events(ws, events)
    return events


def stop_capture(ws: Path, client: str | None = None) -> list[dict]:
    snap = px.snapshot(ws, "capture")
    events = cap.decide_stop({"pid": (snap["record"] or {}).get("pid"), "alive": snap["alive"],
                              "last_frame": cap.last_number(capture_frames(ws))}, {"client": client})
    px.terminate(ws, "capture")
    _log_events(ws, events)
    return events


def delete_frame(ws: Path, frame: str, by: str = "host", client: str | None = None) -> list[dict]:
    with state_lock(ws):
        fr = capture_frames(ws)
        events = cap.decide_delete({"frames": fr}, {"frame": frame, "by": by, "client": client})
        (ws / fr[frame]["file"]).unlink(missing_ok=True)
        (state_dir(ws) / "frames" / f"{frame}.png").unlink(missing_ok=True)     # the agent's copy
        append_jsonl(ws / cap.LOG, events[0])
    _log_events(ws, events)
    return events


def capture_tick(ws: Path, window: str, template: str, at: str | None = None) -> list[dict]:
    """One shot of the capture process: taken into .arch-meeting/ (the board does not redraw for it), kept in
    screens/ only when decide_tick says so."""
    tmp = state_dir(ws) / "capture-tick.png"
    cap.shoot(cap.argv(template, window, str(tmp)), ws, tmp)
    with state_lock(ws):
        fr = capture_frames(ws)
        last = (cap.live(fr) or [None])[-1]
        old = ws / last["file"] if last else None
        events = cap.decide_tick({"last": last, "last_frame": cap.last_number(fr)},
                                 {"at": at or now(), "line": len(read_transcript(ws)),
                                  "changed": cap.changed_share(tmp, old) if old and old.is_file() else 1.0})
        for e in events:
            if e["type"] == "screen/captured":
                (ws / cap.FOLDER).mkdir(exist_ok=True)
                tmp.replace(ws / e["file"])
                if e.get("replaced") and old != ws / e["file"]:
                    old.unlink(missing_ok=True)
            if e["type"].startswith("screen/"):
                append_jsonl(ws / cap.LOG, e)
    tmp.unlink(missing_ok=True)
    return events


def run_capture_process(ws: Path, every_s: int) -> int:
    """`arch-meeting capture WS --run`: the capture process itself; ends by itself when the window is gone."""
    snap = px.snapshot(ws, "capture")
    if snap["alive"] and snap["record"]["pid"] != os.getpid():
        print(f"conflict: capture already runs (pid {snap['record']['pid']})", file=sys.stderr)
        return 1
    window = cap.read_window(ws)
    template = capture_settings(ws).get("command") or cap.COMMANDS[cap.os_name()]
    px.claim(ws, "capture", every_s=every_s)
    status = {"state": "capturing", "every_s": every_s, "window": window.get("window"), "error": None}
    px.write_status(ws, "capture", status)

    def end(*_):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, end)
    signal.signal(signal.SIGINT, end)
    print(f"capture: pid {os.getpid()}, window {window.get('window')} «{window.get('title')}», every {every_s} s",
          flush=True)
    try:
        while True:
            if cap.window_title(window["window"]) is None:
                events = cap.decide_stop({}, {"reason": "window gone"})
                status["error"] = events[0]["panel"]
                _log_events(ws, events, "capture")
                break
            try:
                capture_tick(ws, window["window"], template)
            except DomainError as exc:
                print(f"capture: {exc}", flush=True)
            time.sleep(every_s)
    finally:
        px.write_status(ws, "capture", {**status, "state": "stopped"})
        px.release(ws, "capture")
        print(f"capture: {status['error'] or 'stopped'}", flush=True)      # the last line is the panel's reason
    return 0


# --- server ------------------------------------------------------------------------------------------------------

def make_app(ws: Path, model: str | None, sources: list[Path], agent_on: bool, project: Path | None = None,
             settings: dict | None = None):
    """The board. With ``agent_on`` it starts the agent process when none runs (D5); stopping the board stops
    neither the agent nor listening."""
    from datastar_py.starlette import DatastarResponse, read_signals
    from datastar_py.starlette import ServerSentEventGenerator as SSE
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response
    from starlette.routing import Route
    from watchfiles import awatch

    rev = {"n": 0, "view": None, "view_n": -1}
    lock = asyncio.Lock()

    def bump():
        rev["n"] += 1

    PROJECTS[str(ws)] = str(project) if project else None
    (state_dir(ws) / "attached.yaml").unlink(missing_ok=True)     # an MCP session does not outlive the board
    agent = Agent(ws, model, sources, bump, project=project, settings=settings, runner=False)
    indexing = {"on": False, "msg": ""}
    stage_state = {"error": None, "seen": -1}
    startup = {"msg": ""}
    meet_seen = {"at": time.time()}      # the browser extension's last word
    if agent_on:
        try:
            start_agent(ws, "serve", model=model, sources=sources, project=project, settings=settings)
        except DomainError as exc:
            startup["msg"] = f"агента не запущено: {exc.message or exc}"

    def build_view() -> dict:
        data = load(ws)
        render_all(data, ws)
        agent.refresh()
        a = agent.view()
        other = next(p for p in pv.PROVIDERS if p != agent.provider)
        data["agent"] = {**a, **px.agent_view(px.snapshot(ws, "agent"), paused=not a["enabled"],
                                              waiting={"requests": a["pending"], "lines": a["heard"]},
                                              provider=agent.provider,
                                              offer=pv.LABELS[other] if pv.installed(other)
                                              and other in pv.allowed(agent.settings) else None)}
        status = px.snapshot(ws, "agent").get("status") or {}
        data["usage"] = usage(ws, agent, status)
        data["lanes"] = {"mode": agent.lanes_mode,
                         "rows": ln.lanes_view(status.get("lanes") or {}, len(read_transcript(ws)),
                                               read_jsonl(ln.journal(ws))) if agent.lanes_mode == "two" else []}
        data["stage"] = {"view": stage.selected(ws), "revision": stage.latest(ws)[0], "error": stage_state["error"]}
        if startup["msg"] and data["agent"]["state"] in ("none", "died"):
            data["agent"]["error"] = startup["msg"]
        data["listen"] = {**px.listening_view(px.snapshot(ws, "listen")),
                          "available": bool(shutil.which("voice-to-clip"))}
        data["capture"] = {**cap.view(cap.read_window(ws), px.snapshot(ws, "capture"), capture_frames(ws)),
                           "available": bool(shutil.which("xdotool"))}
        data["meet"] = {**meet.view(meet_events(ws), meet_sending(ws)), "code": meet.pairing_code()}
        data["pending"] = agent.pending()
        who, rmodel = pv.reviewer(agent.provider, agent.settings)
        data["review"] = {"label": pv.review_label(who, rmodel), "available": pv.installed(who),
                          "under_way": [r.get("variant") for r in agent.reviews()]}
        data["project"] = pj.project_status(project)
        data["indexing"] = dict(indexing)
        return data

    def local(request: Request) -> bool:
        return not request.client or request.client.host in LOCAL

    class Board:                         # what the MCP tools may do (mcp_inbox.handle)
        attach, known, touch, take, mark_handled = agent.attach, agent.known, agent.touch, agent.take, agent.mark_handled

        @staticmethod
        def detach(session, by):
            return agent.detach(session, by)

        @staticmethod
        def state():
            data = load(ws)
            return {"workspace": str(ws), "meeting_type": data["meeting_type"], "type_label": data["type_label"],
                    "sections": [{"id": x["id"], "title": x["title"], "items": len(x["items"])}
                                 for x in data["sections"]],
                    "variants": [{"id": v["id"], "kind": v["kind"], "status": v["status"], "title": v["title"]}
                                 for v in data["variants"]],
                    "project": str(project) if project else None,
                    "index": str(project / pj.STATE / "index.md") if project else None,
                    "instructions": [str(INSTRUCTIONS), str(TYPE_INSTRUCTIONS / f"{data['meeting_type']}.md")]}

        @staticmethod
        def give_advice(item, by):
            out = give_advice(ws, item, by, [v["id"] for v in load(ws)["variants"]])
            bump()
            return out

        @staticmethod
        def add_item(section, item, by):
            out = mt.append_item(ws, agent.meeting_type(), section, {**item, "by": by})
            bump()
            return out

    async def view() -> dict:
        async with lock:
            if rev["view_n"] != rev["n"]:
                n = rev["n"]
                rev["view"] = await asyncio.to_thread(build_view)
                rev["view_n"] = n
            return rev["view"]

    def fragments(data: dict) -> list:
        return [SSE.patch_elements(env.get_template(name).render(**data))
                for name in ("tabs.html", "panels.html", "side.html")]

    async def page(request: Request):
        data = await view()
        ids = [v["id"] for v in data["variants"]] or [""]
        tobe, prop = compare_pair(data["variants"])
        asset_rev = int(max(f.stat().st_mtime for f in (UI / "static").iterdir()))
        first = ids[0] if data["variants"] else (data["sections"][0]["id"] if data["sections"] else "")
        return HTMLResponse(env.get_template("page.html").render(**data, first=first, left=tobe, right=prop,
                                                                 asset_rev=asset_rev, quiet=agent.quiet,
                                                                 batch=agent.batch, ctxk=agent.limit_k()))

    closing = threading.Event()          # set on Ctrl-C: the open pages' streams end before uvicorn's grace period

    async def updates(request: Request):
        async def stream():
            seen = -1
            last_beat = time.time()
            while not closing.is_set() and not await request.is_disconnected():
                if seen != rev["n"]:
                    seen = rev["n"]
                    for ev in fragments(await view()):
                        yield ev
                    last_beat = time.time()
                elif time.time() - last_beat > 15:
                    yield SSE.patch_signals({"beat": int(time.time())})
                    last_beat = time.time()
                await asyncio.sleep(0.4)
        return DatastarResponse(stream())

    async def svg(request: Request):
        body = SVG.get(request.path_params["key"])
        if body is None:
            return Response("not rendered", status_code=404)
        return Response(body, media_type="image/svg+xml", headers={"Cache-Control": "max-age=31536000, immutable"})

    async def static(request: Request):
        name = request.path_params["name"]
        path = UI / "static" / name
        if "/" in name or not path.is_file():
            return Response(status_code=404)
        return FileResponse(path, headers={"Cache-Control": "no-cache"})

    async def screen_png(request: Request):
        """A frame for the panel's thumbnails: private like the transcript, so only to this computer."""
        if not local(request):
            return Response(status_code=403)
        f = capture_frames(ws).get(request.path_params["frame"])
        if not f or f.get("deleted") or not (ws / f["file"]).is_file():
            return Response(status_code=404)
        return FileResponse(ws / f["file"], headers={"Cache-Control": "private, max-age=3600"})

    async def screen_delete(request: Request):
        try:
            delete_frame(ws, request.path_params["frame"], "host", request.client.host if request.client else None)
        except DomainError as exc:
            return DatastarResponse(SSE.patch_signals({"flash": str(exc)}))
        bump()
        return DatastarResponse([])

    async def ask(request: Request):
        signals = await read_signals(request) or {}
        text = str(signals.get("ask") or "").strip()
        if not text:
            return DatastarResponse(SSE.patch_signals({"flash": "Порожній запит"}))
        append_jsonl(ws / "requests.jsonl", {
            "id": uuid.uuid4().hex[:8], "at": now(), "tab": signals.get("tab"), "text": text,
            "compare": [signals.get("left"), signals.get("right")] if signals.get("cmp") else None,
            **({"lane": "think"} if signals.get("think") else {})})     # «подумати»: the think lane (D9)
        bump()
        return DatastarResponse(SSE.patch_signals({"ask": "", "think": False, "flash": "Надіслано агенту"}))

    async def review(request: Request):
        """ask-second-opinion: the panel's «Друга думка» about the open variant tab."""
        if not local(request):
            return Response(status_code=403)
        signals = await read_signals(request) or {}
        try:
            events = ask_review(ws, str(signals.get("tab") or ""), request.client.host if request.client else None,
                                agent.settings)
            msg = f"{pv.review_label(events[0]['provider'], events[0]['model'])}: запитано"
        except DomainError as exc:
            msg = str(exc)
        bump()
        return DatastarResponse(SSE.patch_signals({"flash": msg}))

    async def hear(request: Request):
        """Transcript lines typed or scripted on this computer (a test, or the fallback when voice-to-clip fails)."""
        if request.client and request.client.host not in ("127.0.0.1", "::1"):
            return Response(status_code=403)
        body = await request.json()
        lines = [{"t": str(l.get("t") or time.strftime("%M:%S")), "who": str(l.get("who") or "Them"),
                  "text": str(l.get("text") or "").strip()} for l in body.get("lines", []) if l.get("text")]
        if lines:
            append_transcript(ws, lines)
            bump()
        return Response(f"{len(lines)} lines\n")

    async def export(request: Request):
        page, _warnings = await asyncio.to_thread(export_html, ws)
        name = f"{ws.name}-{datetime.date.today().isoformat()}.html"
        return HTMLResponse(page, headers={"Content-Disposition": f'attachment; filename="{name}"'})

    async def export_confirmed_page(request: Request):
        page = await asyncio.to_thread(export_confirmed, ws)
        name = f"{ws.name}-рішення-{datetime.date.today().isoformat()}.html"
        return HTMLResponse(page, headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"})

    async def set_status(request: Request):
        vid, status = request.path_params["vid"], request.path_params["status"]
        path = ws / "variants" / vid / "variant.yaml"
        if status not in STATUSES or not path.is_file() or "/" in vid or vid.startswith("."):
            return Response(status_code=400)
        text = path.read_text(encoding="utf-8")
        if re.search(r"(?m)^status:.*$", text):
            text = re.sub(r"(?m)^status:.*$", f"status: {status}", text, count=1)
        else:
            text = text.rstrip("\n") + f"\nstatus: {status}\n"
        path.write_text(text, encoding="utf-8")
        append_jsonl(ws / "log.jsonl", {"at": now(), "who": "people", "text": f"{vid}: статус → {status}"})
        bump()
        return DatastarResponse([])

    async def choose_type(request: Request):
        try:
            event = mt.choose_type(request.path_params["type"], request.client.host if request.client else None)
            await asyncio.to_thread(mt.write_type, ws, event["meeting_type"])
        except DomainError as exc:
            return DatastarResponse(SSE.patch_signals({"flash": str(exc)}))
        agent.refresh()
        pace = agent.type_pace(event["meeting_type"])
        if pace:
            agent.save("quiet", "batch")
        append_jsonl(ws / "log.jsonl", {"at": now(), "who": "people",
                                        "text": f"тип зустрічі → {event['meeting_type']}"})
        bump()
        signals = {"flash": f"Тип зустрічі: {mt.TYPES[event['meeting_type']]['label']}"}
        if pace:
            signals.update(quiet=agent.quiet, batch=agent.batch)
        return DatastarResponse(SSE.patch_signals(signals))

    async def mark(request: Request):
        if not local(request):
            return Response(status_code=403)
        try:
            await asyncio.to_thread(mt.mark_item, ws, request.path_params["section"], request.path_params["item"],
                                    request.path_params["status"])
        except DomainError as exc:
            return DatastarResponse(SSE.patch_signals({"flash": str(exc)}))
        bump()
        return DatastarResponse([])

    async def confirm(request: Request):
        """«Погоджено» on one item, «Погодити запропоновані» for every item with an agent-cited confirmation,
        «Скасувати» to withdraw (review 2026-12-14 provenance D2)."""
        if not local(request):
            return Response(status_code=403)
        section, item = request.path_params["section"], request.path_params.get("item")
        withdraw = request.url.path.startswith("/unconfirm/")
        try:
            if item:
                items = [item]
            else:
                items = [i["id"] for sec in mt.board_sections(ws, agent.meeting_type(), [ws], read_transcript(ws))
                         if sec["id"] == section for i in sec["items"] if i["offer"]]
            await asyncio.to_thread(mt.confirm_items, ws, section, items, "host", None, withdraw,
                                    request.client.host if request.client else None)
        except DomainError as exc:
            return DatastarResponse(SSE.patch_signals({"flash": str(exc)}))
        bump()
        return DatastarResponse([])

    async def evidence(request: Request):
        """An evidence file (inside the workspace or the project) as numbered text, the cited line marked."""
        ref = request.query_params.get("ref", "")
        roots = [ws] + ([project] if project else [])
        view = mt.evidence_view(ref, roots)
        if not view["link"]:
            return Response("not inside the workspace or the project", status_code=404)
        path = Path(ref.rsplit(":", 1)[0] if re.search(r":L?\d+$", ref) else ref).expanduser()
        path = next((p for p in ([path] if path.is_absolute() else [r / path for r in roots]) if p.is_file()), None)
        text = path.read_text(encoding="utf-8", errors="replace").splitlines() if path else []
        import html as _html
        rows = "".join(f'<tr id="L{n}"{" class=hit" if n == view["line"] else ""}><td>{n}</td>'
                       f"<td><pre>{_html.escape(line)}</pre></td></tr>" for n, line in enumerate(text, 1))
        return HTMLResponse(f'<!doctype html><meta charset="utf-8"><title>{_html.escape(view["text"])}</title>'
                            '<style>body{font:13px monospace;margin:0}td{padding:0 8px;vertical-align:top}'
                            'td:first-child{color:#888;text-align:right}pre{margin:0;white-space:pre-wrap}'
                            '.hit{background:#fff3b0}</style>'
                            f'<h3 style="padding:6px 8px">{_html.escape(view["text"])}</h3><table>{rows}</table>'
                            + (f'<script>location.hash="L{view["line"]}"</script>' if view["line"] else ""))

    async def mcp(request: Request):
        host = request.client.host if request.client else None
        if host and host not in LOCAL:
            return Response(status_code=403)
        session = request.headers.get("mcp-session-id")
        if request.method == "DELETE":
            with contextlib.suppress(DomainError):
                agent.detach(session, "session")
            return Response(status_code=204)
        if request.method == "GET":
            return Response(status_code=405, headers={"Allow": "POST, DELETE"})
        try:
            body = await request.json()
        except (json.JSONDecodeError, ValueError):
            return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}},
                                status_code=400)
        batch = body if isinstance(body, list) else [body]
        out = []
        for message in batch:
            response, session = await asyncio.to_thread(mcp_inbox.handle, message, session, host, Board)
            if response is not None:
                out.append(response)
        headers = {"Mcp-Session-Id": session} if session else {}
        if not out:
            return Response(status_code=202, headers=headers)
        return JSONResponse(out if isinstance(body, list) else out[0], headers=headers)

    def rebuild_index():
        indexing.update(on=True, msg="індексую…")
        bump()
        try:
            event = pj.build_index(project, log=lambda m: (indexing.update(msg=m), bump()))
            indexing["msg"] = f"індекс: {event['documents']} документів, {event['summarised']} нових описів"
        except Exception as exc:                 # shown on the panel, the board keeps running
            indexing["msg"] = f"індекс не зібрано: {exc}"
        indexing["on"] = False
        bump()

    async def control(request: Request):
        what = request.path_params["what"]
        msg = ""
        if not local(request):
            return Response(status_code=403)
        client = request.client.host if request.client else None
        actions = {"listen": lambda: start_listening(ws, "attach", client),
                   "record": lambda: start_listening(ws, "record", client),
                   "unlisten": lambda: stop_listening(ws, False, client),
                   "stoprecord": lambda: stop_listening(ws, True, client),
                   "capture-choose": lambda: choose_window(ws, client),
                   "capture-shot": lambda: shoot_screen(ws, client),
                   "capture-start": lambda: start_capture(ws, None, client),
                   "capture-stop": lambda: stop_capture(ws, client),
                   "agent-start": lambda: start_agent(ws, "host", client, model, sources, project, settings),
                   "agent-kill": lambda: stop_agent(ws, client),
                   "agent-on": lambda: set_agent_paused(ws, False, client),
                   "agent-off": lambda: set_agent_paused(ws, True, client)}
        if what in actions:
            try:
                events = await asyncio.to_thread(actions[what])
                if what == "capture-choose":         # replaces the «click the window» hint
                    msg = f"Вибрано вікно «{events[0]['title']}»"
            except DomainError as exc:
                msg = str(exc)
        elif what in ("lanes-one", "lanes-two"):
            try:
                set_lanes(ws, what[6:], client, agent.settings)
            except DomainError as exc:
                msg = str(exc)
            agent.refresh()
        elif what in ("lang-uk", "lang-en"):
            try:
                choose_language(ws, what[5:], client)
            except DomainError as exc:
                msg = str(exc)
        elif what in ("solo-on", "solo-off"):
            try:
                set_solo(ws, what == "solo-on", client)
            except DomainError as exc:
                msg = str(exc)
        elif what in ("provider-claude", "provider-codex"):
            try:
                choose_provider(ws, what.split("-", 1)[1], client, "host", agent.settings)
            except DomainError as exc:
                msg = str(exc)
            agent.refresh()
        elif what == "agent-reset":
            agent.reset()
            msg = "Наступний запуск агента почне нову сесію"
        elif what == "agent-now":
            agent.run_now = True
            agent.save("run_now")
        elif what == "pace":
            signals = await read_signals(request) or {}
            agent.refresh()
            agent.set_pace(signals.get("quiet"), signals.get("batch"), by_host=True)
            agent.save("quiet", "batch", "pace_by_host")
            bump()
            return DatastarResponse(SSE.patch_signals({"quiet": agent.quiet, "batch": agent.batch}))
        elif what == "context-limit":
            signals = await read_signals(request) or {}
            try:
                set_context_limit(ws, signals.get("ctxk"), client,
                                  (agent.settings.get("agent") or {}).get("max_context_k") or agent.MAX_CONTEXT_K)
            except DomainError as exc:
                msg = str(exc)
            agent.refresh()
            bump()
            return DatastarResponse(SSE.patch_signals({"ctxk": agent.limit_k(), "flash": msg}))
        elif what == "detach":
            with contextlib.suppress(DomainError):
                agent.detach(None, "host")
        elif what == "index":
            if not project:
                msg = "Проєкт не підключено (arch-meeting serve WS --project PROJECT)"
            elif not indexing["on"]:
                threading.Thread(target=rebuild_index, daemon=True).start()
        elif what in ("auto-on", "auto-off"):
            agent.auto = what == "auto-on"
            agent.save("auto")
        else:
            return Response(status_code=404)
        bump()
        return DatastarResponse(SSE.patch_signals({"flash": msg}) if msg else [])

    def publish_stage() -> None:
        """publish-stage-revision: after an agent run or a host edit, once the files have settled and no run is
        writing, a checked copy of the public board goes to the stage (review 2026-12-14 provenance-stage D6)."""
        st = px.read_status(ws, "agent")
        if stage_state["seen"] == rev["n"] or (st.get("state") == "running" and not st.get("lanes")):
            return                       # with two lanes only the writer changes the workspace, file by file (D12)
        touched = [p.stat().st_mtime for d in ("variants", "sections") if (ws / d).is_dir()
                   for p in (ws / d).rglob("*") if p.is_file()]
        if touched and time.time() - max(touched) < 1.0:
            return                       # still being written
        stage_state["seen"] = rev["n"]
        data = load(ws)
        render_all(data, ws)
        events = stage.publish(ws, data, SVG)
        error = next((e["error"] for e in events if e["type"] == "stage/publish-failed"), None)
        for e in events:
            if e["type"] == "stage/revision-published" or error != stage_state["error"]:
                append_jsonl(ws / "log.jsonl", {"at": now(), "who": "stage", "error": bool(error), "text":
                             f"на екрані версія {e['revision']}" if not error else f"{e['panel']}: {error}"})
        if events and (error != stage_state["error"] or not error):
            stage_state["error"] = error
            bump()

    async def stage_publisher():
        while True:
            await asyncio.sleep(1.5)
            with contextlib.suppress(Exception):
                await asyncio.to_thread(publish_stage)

    def stage_fragment() -> str:
        view = stage.stage_view(ws)
        return env.get_template("stage_view.html").render(s=view, L=lg.labels(view.get("language") or "uk"))

    async def stage_page(request: Request):
        if not local(request):
            return Response(status_code=403)
        data = load(ws)
        return HTMLResponse(env.get_template("stage.html").render(
            body=stage_fragment(), title=data["title"], lang=data["language"],
            asset_rev=int(max(f.stat().st_mtime for f in (UI / "static").iterdir()))))

    async def stage_updates(request: Request):
        if not local(request):
            return Response(status_code=403)

        async def stream():
            seen = None
            while not closing.is_set() and not await request.is_disconnected():
                key = (stage.latest(ws)[0], json.dumps(stage.selected(ws), sort_keys=True))
                if key != seen:
                    seen = key
                    yield SSE.patch_elements(stage_fragment())
                await asyncio.sleep(0.5)
        return DatastarResponse(stream())

    async def stage_svg(request: Request):
        if not local(request):
            return Response(status_code=403)
        path = stage.svg_path(ws, request.path_params["rev"], request.path_params["key"])
        if path is None:
            return Response("not published", status_code=404)
        return Response(path.read_text(encoding="utf-8"), media_type="image/svg+xml",
                        headers={"Cache-Control": "max-age=31536000, immutable"})

    async def stage_select(request: Request):
        """«На екран» on a diagram or a section (select-stage-view)."""
        if not local(request):
            return Response(status_code=403)
        pp = request.path_params
        view = {"section": pp["sid"]} if "sid" in pp else {"variant": pp["vid"], "diagram": pp["file"]}
        try:
            events = await asyncio.to_thread(stage.select, ws, load(ws), view, request.client.host
                                             if request.client else None)
        except DomainError as exc:
            return DatastarResponse(SSE.patch_signals({"flash": str(exc)}))
        for e in events:
            what = e["view"].get("section") or f"{e['view']['variant']}/{e['view']['diagram']}"
            append_jsonl(ws / "log.jsonl", {"at": now(), "who": "people", "text": f"на екрані: {what}"})
        bump()
        return DatastarResponse(SSE.patch_signals({"flash": "Показано на екрані"}))

    def own_page(request: Request) -> bool:
        """The board's own page on this computer: a page of another site can post to 127.0.0.1 as well, and its message
        would reach the customer's chat."""
        host = request.headers.get("host", "")
        origin = request.headers.get("origin")
        return (local(request) and host.rsplit(":", 1)[0] in LOCAL
                and origin in (None, f"http://{host}"))

    async def meet_host(request: Request):
        """The card's switches, «Надіслати в Meet» (the preview), «Надіслати» and «Не надсилати»."""
        if not own_page(request):
            return Response(status_code=403)
        pp, out = request.path_params, {}
        try:
            if "on" in pp:
                switch = "auto" if request.url.path.startswith("/meet/auto/") else "enabled"
                await asyncio.to_thread(meet_set_sending, ws, {switch: pp["on"] == "on"})
            elif "kind" in pp:           # the last kind taken away ends automatic sending
                kinds = [k for k in meet_sending(ws)["kinds"] if k != pp["kind"]] + [pp["kind"]] * (pp["add"] == "on")
                await asyncio.to_thread(meet_set_sending, ws, {"auto": bool(kinds), "kinds": kinds})
            elif "message" in pp:
                await asyncio.to_thread(meet_cancel, ws, pp["message"])
            elif "ref" in pp:
                seen = await asyncio.to_thread(meet_preview, ws, pp["ref"])
                sent = any(m["item"] == pp["ref"] and m["status"] == "sent" for m in meet_state(ws)["messages"].values())
                src = seen.get("source") or {}
                out = {"meetitem": pp["ref"], "meettext": seen["text"], "meetsent": sent, "meeterr": "", "meetpng": "",
                       "meetwarn": seen.get("warning", ""), "meetpic": f"/svg/{src['svg']}.svg" if "svg" in src else
                       f"/screen/{pp['ref']}.png" if "file" in src else ""}
            else:
                s = await read_signals(request) or {}
                await asyncio.to_thread(meet_send, ws, {"item": str(s.get("meetitem") or ""), "text": s.get("meettext"),
                                                        "again": bool(s.get("meetsent"))}, str(s.get("meetpng") or ""))
                out = {"meetitem": "", "meetpic": "", "meetpng": ""}
        except DomainError as exc:
            out = {"meeterr": exc.message} if request.url.path == "/meet/send" else {"flash": str(exc)}
        bump()
        return DatastarResponse(SSE.patch_signals(out) if out else [])

    async def meet_png(request: Request):
        if not own_page(request):
            return Response(status_code=403)
        if int(request.headers.get("content-length") or meet.MAX_PICTURE + 1) > meet.MAX_PICTURE:
            return Response("too big", status_code=413)
        try:
            return Response(await asyncio.to_thread(meet_picture, ws, await request.body()))
        except DomainError as exc:
            return Response(exc.message, status_code=400)

    async def meet_tab(request: Request):
        """The browser extension: its background page asks every second or so while the host is in a call."""
        if not local(request):
            return Response(status_code=403)
        try:
            body = await request.json()
            answer, events = await asyncio.to_thread(meet_extension, ws, body if isinstance(body, dict) else {})
        except (json.JSONDecodeError, ValueError):
            return JSONResponse({"error": "not JSON"}, status_code=400)
        except DomainError as exc:
            return JSONResponse({"error": exc.message}, status_code=403 if exc.category == "forbidden" else 409)
        meet_seen["at"] = time.time()
        if events:
            bump()
        return JSONResponse(answer)

    async def meet_clock():
        look: dict[str, dict] = {}
        while True:
            await asyncio.sleep(2)
            events = []
            with contextlib.suppress(OSError, ValueError, TypeError):      # a file being written; the next look
                if (state_dir(ws) / meet.LOG).exists():
                    events += await asyncio.to_thread(meet_overdue, ws, time.time() - meet_seen["at"])
                if meet_sending(ws)["auto"]:
                    sent, look = await asyncio.to_thread(meet_auto, ws, look)
                    events += sent
            if events:
                bump()

    async def watcher():
        async for _changes in awatch(ws, watch_filter=lambda _c, p: (f"/{STATE}/" not in p
                                                                     or p.endswith((".status.json", ".pid", "/capture.yaml")))
                                     and not p.endswith(("~", ".swp", "#")) and "/.#" not in p):
            bump()

    async def ticker():                  # the "fresh" badges and the agent's running time go stale by themselves
        while True:
            await asyncio.sleep(30)
            bump()

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        tasks = [asyncio.create_task(watcher()), asyncio.create_task(ticker()), asyncio.create_task(stage_publisher()),
                 asyncio.create_task(meet_clock())]
        yield
        for t in tasks:
            t.cancel()

    routes = [Route("/", page), Route("/updates", updates), Route("/svg/{key}.svg", svg),
              Route("/static/{name}", static), Route("/ask", ask, methods=["POST"]),
              Route("/review", review, methods=["POST"]),
              Route("/status/{vid}/{status}", set_status, methods=["POST"]),
              Route("/control/{what}", control, methods=["POST"]), Route("/hear", hear, methods=["POST"]),
              Route("/export", export), Route("/type/{type}", choose_type, methods=["POST"]),
              Route("/item/{section}/{item}/{status}", mark, methods=["POST"]), Route("/evidence", evidence),
              Route("/confirm/{section}/{item}", confirm, methods=["POST"]),
              Route("/confirm/{section}", confirm, methods=["POST"]),
              Route("/unconfirm/{section}/{item}", confirm, methods=["POST"]),
              Route("/export/confirmed", export_confirmed_page),
              Route("/stage", stage_page), Route("/stage/updates", stage_updates),
              Route("/stage/svg/{rev:int}/{key}.svg", stage_svg),
              Route("/stage/select/variant/{vid}/{file}", stage_select, methods=["POST"]),
              Route("/stage/select/section/{sid}", stage_select, methods=["POST"]),
              Route("/screen/{frame}.png", screen_png),
              Route("/screen/{frame}/delete", screen_delete, methods=["POST"]),
              Route("/meet/sending/{on}", meet_host, methods=["POST"]),
              Route("/meet/auto/{on}", meet_host, methods=["POST"]),
              Route("/meet/kind/{kind}/{add}", meet_host, methods=["POST"]),
              Route("/meet/cancel/{message}", meet_host, methods=["POST"]),
              Route("/meet/preview/{ref:path}", meet_host, methods=["POST"]),
              Route("/meet/picture", meet_png, methods=["POST"]),
              Route("/meet/send", meet_host, methods=["POST"]), Route("/meet/extension", meet_tab, methods=["POST"]),
              Route("/mcp", mcp, methods=["GET", "POST", "DELETE"])]
    app = Starlette(routes=routes, lifespan=lifespan)
    app.state.agent = agent
    app.state.publish_stage, app.state.bump = publish_stage, bump
    app.state.closing = closing
    return app


def _print_events(events: list[dict]) -> None:
    for e in events:
        print(" ".join([e["type"], *(f"{k}={v}" for k, v in e.items() if k != "type")]))


def agent_command(ws: Path, args, sources: list[Path], project: Path | None, settings: dict) -> int:
    if args.run:
        return run_agent_process(ws, args.model, sources, project, settings, args.by)
    try:
        if args.start:
            events = start_agent(ws, "cli", model=args.model, sources=sources, project=project, settings=settings)
        elif args.stop:
            events = stop_agent(ws)
        elif args.pause or args.resume:
            events = set_agent_paused(ws, args.pause)
        else:
            st = read_yaml(state_dir(ws) / "agent.yaml", {})
            st = st if isinstance(st, dict) else {}
            processed = int(st.get("processed_until") or 0)
            view = px.agent_view(px.snapshot(ws, "agent"), paused=bool(st.get("paused")),
                                 waiting={"requests": len([r for r in read_jsonl(ws / "requests.jsonl")
                                                           if r.get("id") not in set(st.get("done") or [])
                                                           and r.get("kind") != "review"]),
                                          "lines": max(0, len(read_transcript(ws)) - processed)})
            print(f"agent: {view['agent']}" + (f"  pid {view['pid']}" if view["pid"] else "")
                  + f"  waiting: {view['waiting']['requests']} requests, {view['waiting']['lines']} lines"
                  + f"  log {px.paths(ws, 'agent')['log']}")
            return 0
    except DomainError as exc:
        print(f"ERROR {exc}", file=sys.stderr)
        return 1
    _print_events(events)
    return 0


def listen_command(ws: Path, args) -> int:
    if args.run:
        return run_listen_process(ws, args.mode)
    try:
        if args.attach or args.record:
            events = start_listening(ws, "record" if args.record else "attach")
        elif args.stop:
            events = stop_listening(ws, args.stop_recording)
        else:
            view = px.listening_view(px.snapshot(ws, "listen"))
            print(f"listen: {view['listening']}" + (f"  pid {view['pid']}" if view["pid"] else "")
                  + (f"  line {view['cursor']}" if view["cursor"] else "")
                  + (f"  last: {view['last']}" if view["last"] else "") + f"  log {px.paths(ws, 'listen')['log']}")
            return 0
    except DomainError as exc:
        print(f"ERROR {exc}", file=sys.stderr)
        return 1
    _print_events(events)
    return 0


def capture_command(ws: Path, args) -> int:
    if args.run:
        return run_capture_process(ws, args.every)
    try:
        if args.choose:
            print("Клацніть на вікні зустрічі…", file=sys.stderr)
            events = choose_window(ws)
        elif args.shot:
            events = shoot_screen(ws)
        elif args.start:
            events = start_capture(ws, args.every)
        elif args.stop:
            events = stop_capture(ws)
        else:
            view = cap.view(cap.read_window(ws), px.snapshot(ws, "capture"), capture_frames(ws))
            print(f"capture: {view['state']}" + (f"  pid {view['pid']}" if view["pid"] else "")
                  + f"  frames {view['frames']}" + (f"  ({view['error']})" if view["error"] else "")
                  + f"  log {px.paths(ws, 'capture')['log']}")
            return 0
    except DomainError as exc:
        print(f"ERROR {exc}", file=sys.stderr)
        return 1
    _print_events(events)
    return 0


def app_version() -> str:
    try:
        return importlib.metadata.version("arch-meeting")
    except importlib.metadata.PackageNotFoundError:
        return "dev"


def serve_banner(ws: Path, settings: dict | None, model: str | None, url: str) -> list[str]:
    """What `serve` says about the agent: the provider in force and its model, and how to attach a session of a
    provider the project allows (a Codex-only project never names Claude)."""
    st = read_yaml(state_dir(ws) / "agent.yaml", {})
    provider = pv.in_force((st if isinstance(st, dict) else {}).get("provider"), settings)
    shown = ((settings or {}).get("agent") or {}).get("codex_model") or "codex default" if provider == "codex" \
        else model or "default"
    only = " (this project allows only Codex)" if pv.allowed(settings) == ("codex",) else ""
    out = [f"agent: {pv.NAMES[provider]}, model {shown}{only}"]
    attach = {"claude": f"claude mcp add --transport http arch-meeting {url}mcp",
              "codex": f"codex mcp add arch-meeting --url {url}mcp"}
    out += [f"attach a session: {attach[p]}" for p in pv.allowed(settings)]
    return out


def new_command(args, ap) -> int:
    """`arch-meeting new SERIES`: a new dated meeting, or with --adopt the folder's content as the first one."""
    folder = args.series.expanduser().resolve()
    try:
        if args.adopt:
            plan = sr.adopt_plan(folder)
            moved = plan[1]
            print(f"{folder} becomes the series {folder.name}; these move into {moved['to']}:")
            for name in moved["files"]:
                print(f"  {name}")
            if not args.yes and input("move them? [y/N] ").strip().lower() not in ("y", "yes"):
                print("nothing moved")
                return 1
            sr.adopt(folder, plan)
            print(f"{moved['to']}  (the first meeting of {folder.name}; next: arch-meeting new {folder})")
            return 0
        events = sr.new_meeting(folder, {"type": args.type, "project": args.project, "tags": args.tag,
                                         "language": args.language, "solo": args.solo})
    except DomainError as exc:
        ap.error(str(exc))
    started = next(e for e in events if e["type"] == "meeting/started")
    kind = next(e for e in events if e["type"] == "meeting/type-chosen")["meeting_type"]
    for e in events:
        if e["type"] == "series/created" and e.get("note"):
            print(f"note  {e['note']}", file=sys.stderr)
    took = f"; from the previous meeting: {', '.join(started['from_previous'])}" if started.get("from_previous") \
        else ""
    print(f"{started['workspace']}  ({kind}, series {started['series']}{took})")
    if args.serve:
        return main(["serve", started["workspace"]] + (["--open"] if args.open else []))
    return 0


def setup_command(args) -> int:
    project = args.project.expanduser().resolve()
    if not project.is_dir():
        print(f"ERROR {project} is not a folder", file=sys.stderr)
        return 1
    if args.check:
        try:
            event = pj.check(project, clone=args.clone)
        except DomainError as exc:
            print(f"ERROR {exc}", file=sys.stderr)
            return 1
        for c in event["code"]:
            print(f"code  {c['name']}: {c['path']}  ({'clone' if c['cloned'] else c['from']})")
        t = event["tracker"] or {}
        if t:
            print(f"tracker {t.get('kind')} {t.get('project', '')} via {t.get('access')}: "
                  f"{'?' if event['open_tickets'] is None else event['open_tickets']} open tickets")
        a = event.get("agent") or {}
        if a:
            print("agent " + ", ".join(filter(None, [f"instructions {a['instructions']}" if a.get("instructions") else "",
                                                     f"forbidden terms {a['forbidden_terms']}"
                                                     if a.get("forbidden_terms") else ""])))
        if event["type"] == "settings/check-failed":
            print(f"FAILED {event['reason']}", file=sys.stderr)
            return 1
        print("ok")
        return 0
    provider = args.provider
    if not provider:
        try:
            provider = pv.project_default(pj.read_settings(project))
        except DomainError:
            provider = pv.DEFAULT
    print("scanning the repository, CLIs" + (" and MCP servers…" if provider == "claude" else "…"), file=sys.stderr)
    found = pj.scan(project, provider)
    if args.agent:
        print(f"asking a headless agent ({pv.NAMES[provider]}) to fill the gaps…", file=sys.stderr)
        found["agent"] = pj.agent_help(project, found, provider)
    d = pj.draft(found)
    path = pj.write_draft(project, d)
    print(path)
    for q in d["questions"]:
        print(f"?     {q}")
    print(f"next: review the file, then arch-meeting setup {project} --check")
    return 0


# --- command line --------------------------------------------------------------------------------------------------

# --- prepare-baseline (review language-solo-prepare-bundle D8) ------------------------------------------------------

PREPARE_TIMEOUT = 900


def _files(ws: Path) -> dict[str, bytes]:
    """The workspace's own files (not .arch-meeting), to put back what a prepare run changed outside its folder."""
    out = {}
    for p in ws.rglob("*"):
        rel = p.relative_to(ws)
        if p.is_file() and rel.parts[0] != STATE:
            out[str(rel)] = p.read_bytes()
    return out


def run_streaming(cmd: list[str], cwd: Path, prompt: str, timeout: float, on_line, heartbeat: float = 15,
                  on_quiet=None) -> tuple[str, str, bool]:
    """Run a CLI, passing each stdout line to ``on_line`` as it comes; ``on_quiet`` after ``heartbeat`` seconds
    without one. Returns stdout, stderr and whether the deadline killed it."""
    import queue
    proc = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, start_new_session=True)
    lines: queue.Queue = queue.Queue()
    err: list[str] = []

    def read():
        for x in proc.stdout:
            lines.put(x)
        lines.put(None)                  # the end of the output

    threading.Thread(target=read, daemon=True).start()
    threading.Thread(target=lambda: err.extend(proc.stderr), daemon=True).start()
    with contextlib.suppress(BrokenPipeError):
        proc.stdin.write(prompt)
        proc.stdin.close()
    out, deadline, last = [], time.time() + timeout, time.time()
    while True:
        try:
            line = lines.get(timeout=1)
        except queue.Empty:              # nothing new this second
            if time.time() > deadline:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
                return "".join(out), "".join(err), True
            if on_quiet and time.time() - last > heartbeat:
                on_quiet()
                last = time.time()
            continue
        if line is None:
            break
        out.append(line)
        on_line(line)
        last = time.time()
    proc.wait()
    return "".join(out), "".join(err), False


def prepare_baseline(ws: Path, project: Path | None, settings: dict | None = None, model: str | None = None,
                     command: list[str] | None = None, progress=None, heartbeat: float = 15) -> list[dict]:
    """`arch-meeting prepare WS`: one run of the meeting's provider draws the AS-IS from the project index into a new
    baseline variant; it may write only that folder. ``command`` replaces the CLI (tests)."""
    index = project / pj.STATE / "index.md" if project else None
    if not index or not index.is_file():
        raise DomainError("not-found", "no project index (arch-meeting index PROJECT, then serve or init with --project)")
    data = load(ws)
    taken = {v["id"] for v in data["variants"]}
    vid = "as-is-prepared"
    n = 1
    while vid in taken or (ws / "variants" / vid).exists():
        n += 1
        vid = f"as-is-prepared-{n}"
    lang = data["language"]
    title = (f"AS-IS — from documentation ({datetime.date.today().isoformat()})" if lang == "en"
             else f"AS-IS — з документації ({datetime.date.today().isoformat()})")
    agent = Agent(ws, model, [project], lambda: None, runner=False, project=project, settings=settings or {})
    agent.stopping = True                 # a one-off run: no loop, no meeting session
    agent.session = None
    prompt = "\n\n".join(filter(None, [
        f"Time: {now()}", f"Workspace (your cwd): {ws}", lg.prompt_line(lang),
        f"Project (read-only): {project}", f"Project index ({index}):\n" + index.read_text(encoding="utf-8"),
        f"Before the meeting, draw the system AS-IS from the index and the project's documents and code. Create ONLY "
        f"the folder variants/{vid}/ with variant.yaml (id: {vid}, kind: as-is, status: draft, title: {title!r}, a "
        "summary, and `sources` listing every document, file and ticket you used) and two D2 diagrams following the "
        "C4 convention: 01-context.d2 (level: C1) and 02-containers.d2 (level: C2), each with title, level and system "
        "header lines and a comment naming the source of every element. Draw only what the sources show; mark a "
        "guess dashed with «?». Do not touch any other file. Run `arch-meeting check .`, then answer with one line."]))
    before = _files(ws)
    started = time.time()
    say = progress or (lambda text: None)
    stamp = lambda: time.strftime("%M:%S", time.gmtime(time.time() - started))
    say(f"prepare: {vid} by {agent.provider} ({agent.model_name()}), project index "
        f"{round(index.stat().st_size / 1024)} KB")
    cmd = pv.streaming(agent.provider, command or agent._command())

    def on_line(line):
        for what in pv.progress_line(agent.provider, line, str(ws), str(project)):
            say(f"  {stamp()} {what}")

    out, err, late = run_streaming(cmd, ws, prompt, PREPARE_TIMEOUT, on_line, heartbeat,
                                   on_quiet=lambda: say(f"  {stamp()} still working…"))
    out = pv.result_of(agent.provider, out)
    if late:
        err = f"timeout after {PREPARE_TIMEOUT} s"
    restored = []
    after = _files(ws)
    folder = f"variants/{vid}/"
    for rel in sorted(set(before) | set(after)):
        if rel.startswith(folder) or before.get(rel) == after.get(rel):
            continue
        if rel in before:
            (ws / rel).parent.mkdir(parents=True, exist_ok=True)
            (ws / rel).write_bytes(before[rel])
        else:
            (ws / rel).unlink(missing_ok=True)
        restored.append(rel)
    data = load(ws)
    render_all(data, ws)
    v = next((v for v in data["variants"] if v["id"] == vid), None)
    drawn = [d for d in (v or {}).get("diagrams", []) if d["ok"]]
    seconds = round(time.time() - started)
    if not drawn:
        failed = [f"{vid}/{d['file']}: {d['error']}" for d in (v or {}).get("diagrams", []) if not d["ok"]]
        error = "; ".join(failed) or (err or "").strip()[-300:] or "no diagram was drawn"
        shutil.rmtree(ws / "variants" / vid, ignore_errors=True)
        say(f"failed after {seconds} s: {error}")
        append_jsonl(ws / "log.jsonl", {"at": now(), "who": "runner", "error": True,
                                        "text": f"Базову схему не підготовлено: {error}"})
        return [{"type": "baseline/prepare-failed", "variant": vid, "error": error, "folder": "removed",
                 "restored": restored}]
    board = read_yaml(ws / "board.yaml", {})
    order = list((board if isinstance(board, dict) else {}).get("order") or [])
    if vid not in order:
        board_set(ws, "order", [vid, *order])
    meta = read_yaml(ws / "variants" / vid / "variant.yaml", {})
    meta = meta if isinstance(meta, dict) else {}
    with contextlib.suppress(json.JSONDecodeError, TypeError, ValueError):
        res = agent._parse(agent.provider, out, err)
        total = res.get("total_cost_usd")
        append_jsonl(state_dir(ws) / "runs.jsonl", {
            "run": "prepare", "at": now(), "seconds": seconds, "provider": agent.provider, "session": None,
            "context": None, "session_cost_usd": None,
            "cost_usd": round(float(total), 6) if isinstance(total, (int, float)) else None,
            **({"tokens": res["tokens"]} if res.get("tokens") else {}), "error": None})
    event = {"type": "baseline/prepared", "variant": vid, "kind": meta.get("kind"), "title": meta.get("title"),
             "diagrams": [d["file"] for d in drawn], "levels": [d.get("level") for d in drawn if d.get("level")],
             "sources": _list(meta, "sources"), "provider": agent.provider, "seconds": seconds,
             "kept": sorted(i for i in taken if i.startswith("as-is-prepared")), "restored": restored}
    cost = next((r.get("cost_usd") for r in reversed(read_jsonl(state_dir(ws) / "runs.jsonl"))
                 if r.get("run") == "prepare"), None)
    say(f"done in {seconds} s: {len(drawn)} diagrams, {len(event['sources'])} sources"
        + (f", ${cost:.2f}" if isinstance(cost, (int, float)) else "")
        + (f"; put back: {', '.join(restored)}" if restored else ""))
    append_jsonl(ws / "log.jsonl", {"at": now(), "who": "runner", "text":
                 f"Підготовлено базову схему {vid}: діаграм {len(drawn)}, джерел {len(event['sources'])}"
                 + (f"; повернуто змінені поза нею файли: {', '.join(restored)}" if restored else "")})
    return [event]


def init_workspace(ws: Path, meeting_type: str = mt.DEFAULT_TYPE) -> None:
    ws.mkdir(parents=True, exist_ok=True)
    if not (ws / "board.yaml").exists():
        order = "order: [example]\n" if meeting_type == "architecture" else ""
        (ws / "board.yaml").write_text(f"title: {mt.TYPES[meeting_type]['label']}\nsubtitle: ''\n{order}",
                                       encoding="utf-8")
    if not (ws / "advice.yaml").exists():
        (ws / "advice.yaml").write_text("[]\n", encoding="utf-8")
    mt.write_type(ws, meeting_type)
    if meeting_type != "architecture":
        return
    v = ws / "variants" / "example"
    v.mkdir(parents=True, exist_ok=True)
    if not (v / "variant.yaml").exists():
        (v / "variant.yaml").write_text("id: example\ntitle: Приклад\nkind: proposal\nstatus: draft\nsummary: |\n"
                                        "  Опис варіанту.\npros: []\ncons: []\nquestions: []\nsources: []\n",
                                        encoding="utf-8")
        (v / "01-context.d2").write_text("# title: Контекст\nКористувач -> Портал: HTTPS\nПортал -> БД\n",
                                         encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="arch-meeting", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="run the board (http://127.0.0.1:PORT)")
    s.add_argument("workspace", type=Path)
    s.add_argument("--port", type=int, default=8790)
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--open", action="store_true")
    s.add_argument("--model", default=os.environ.get("ARCH_MEETING_MODEL", "sonnet"),
                   help="Claude model for the agent (default: sonnet, or ARCH_MEETING_MODEL); Codex uses agent.codex_model")
    s.add_argument("--source", type=Path, action="append", default=[],
                   help="read-only source folder for the agent, repeatable (default: the workspace's parent)")
    s.add_argument("--no-agent", action="store_true", help="do not start the agent process (it may run already)")
    s.add_argument("--provider", choices=pv.PROVIDERS, help="the agent for this meeting: claude or codex (default: "
                   "agent.provider in the project settings, else claude)")
    s.add_argument("--project", type=Path, help="project repository with .arch-meeting-settings.yaml (default: "
                                                 "`project` in board.yaml, else the nearest parent with the file)")
    g = sub.add_parser("agent", help="the agent as its own process: start, stop, pause, status")
    g.add_argument("workspace", type=Path)
    act = g.add_mutually_exclusive_group(required=True)
    for flag in ("--start", "--stop", "--status", "--pause", "--resume", "--run"):
        act.add_argument(flag, action="store_true", help="the process itself (started by --start)" if flag == "--run"
                         else None)
    g.add_argument("--model", default=os.environ.get("ARCH_MEETING_MODEL", "sonnet"))
    g.add_argument("--source", type=Path, action="append", default=[])
    g.add_argument("--project", type=Path)
    g.add_argument("--by", default="cli", help=argparse.SUPPRESS)
    pr = sub.add_parser("prepare", help="before the call: draw the AS-IS from the project index as a new baseline")
    pr.add_argument("workspace", type=Path)
    pr.add_argument("--model", help="the model (default: the meeting's, ARCH_MEETING_MODEL or sonnet)")
    pr.add_argument("--source", type=Path, action="append", default=[], help=argparse.SUPPRESS)
    pr.add_argument("--project", type=Path)
    li = sub.add_parser("listen", help="listening as its own process: attach to the recording, record, stop, status")
    li.add_argument("workspace", type=Path)
    act = li.add_mutually_exclusive_group(required=True)
    act.add_argument("--attach", action="store_true", help="follow the voice-to-clip recording that runs now")
    act.add_argument("--record", action="store_true", help="start a new recording and follow it from its first line")
    act.add_argument("--stop", action="store_true", help="stop following; the recording goes on")
    act.add_argument("--status", action="store_true")
    act.add_argument("--run", action="store_true", help="the process itself (started by --attach or --record)")
    li.add_argument("--stop-recording", action="store_true", help="with --stop: end the recording too")
    li.add_argument("--mode", default="attach", choices=["attach", "record"], help=argparse.SUPPRESS)
    cp = sub.add_parser("capture", help="screenshots of the meeting window for the agent: choose, shot, start, stop")
    cp.add_argument("workspace", type=Path)
    act = cp.add_mutually_exclusive_group(required=True)
    act.add_argument("--choose", action="store_true", help="click the meeting window once (Google Meet, Slack, …)")
    act.add_argument("--shot", action="store_true", help="one screenshot now")
    act.add_argument("--start", action="store_true", help="a screenshot every few seconds, kept when the window changed")
    act.add_argument("--stop", action="store_true")
    act.add_argument("--status", action="store_true")
    act.add_argument("--run", action="store_true", help="the process itself (started by --start)")
    cp.add_argument("--every", type=int, help="with --start: seconds between shots (default: capture.every_s of the "
                                              "project settings, else 5)")
    c = sub.add_parser("check", help="render every diagram; exit 1 on errors")
    c.add_argument("workspace", type=Path)
    a = sub.add_parser("ask", help="queue a request for the agent of the board")
    a.add_argument("workspace", type=Path)
    a.add_argument("text")
    a.add_argument("--tab", default=None)
    h = sub.add_parser("hear", help="send transcript lines to the running board's agent (test / fallback)")
    h.add_argument("lines", nargs="+", help='"[mm:ss] Them: text" or plain text (then --who)')
    h.add_argument("--who", default="Them")
    h.add_argument("--port", type=int, default=8790)
    e = sub.add_parser("export", help="one static HTML page for the customer: variants and diagrams, no agent output")
    e.add_argument("workspace", type=Path)
    e.add_argument("-o", "--output", type=Path, help="default: WORKSPACE-NAME-DATE.html next to the workspace")
    e.add_argument("--only", default="", help="comma-separated variant ids, in board order")
    e.add_argument("--skip", default="", help="comma-separated variant or section ids to leave out")
    e.add_argument("--include-rejected", action="store_true", help="keep variants marked rejected")
    e.add_argument("--sources", action="store_true", help="list each variant's source documents (internal paths)")
    e.add_argument("--confirmed", action="store_true", help="only the confirmed decisions and action items")
    e.add_argument("--bundle", action="store_true",
                   help="a ZIP: the page plus the editable diagram sources; review the listed lines before sending")
    e.add_argument("--open", action="store_true")
    i = sub.add_parser("init", help="create an empty workspace")
    i.add_argument("workspace", type=Path)
    i.add_argument("--type", default=mt.DEFAULT_TYPE, choices=list(mt.TYPES), help="meeting type (default architecture)")
    i.add_argument("--project", type=Path, help="the project repository the meeting is about (has its settings)")
    i.add_argument("--language", choices=lg.LANGUAGES, help="the meeting's language (default uk)")
    i.add_argument("--solo", action="store_true", help="one person thinking aloud (architecture meetings only)")
    h = sub.add_parser("home", help="make a folder the meetings home: its series share one tag list and open items")
    h.add_argument("home", type=Path)
    h.add_argument("--tag", action="append", default=[], help="a tag of the fixed list, repeatable (architecture, …)")
    n = sub.add_parser("new", help="a new meeting of a series: SERIES/<date>_<time>, settings from the previous one")
    n.add_argument("series", type=Path, help="the topic's folder, e.g. ~/meetings/daily")
    n.add_argument("--type", choices=list(mt.TYPES), help="meeting type (needed for a new series)")
    n.add_argument("--project", type=Path, help="the project repository the series is about")
    n.add_argument("--tag", action="append", default=[], help="a topic tag of the series, from the home's list")
    n.add_argument("--language", choices=lg.LANGUAGES, help="the meeting's language")
    n.add_argument("--solo", action="store_true", help="one person thinking aloud (architecture only)")
    n.add_argument("--adopt", action="store_true", help="turn a folder used for several meetings into a series; its "
                   "content becomes the first dated meeting")
    n.add_argument("--yes", action="store_true", help="with --adopt: move without asking")
    n.add_argument("--serve", action="store_true", help="serve the new meeting")
    n.add_argument("--open", action="store_true", help="with --serve: open the browser")
    u = sub.add_parser("setup", help="draft or check .arch-meeting-settings.yaml of a project repository")
    u.add_argument("project", type=Path)
    u.add_argument("--agent", action="store_true", help="also ask a headless agent to fill what the scan could not")
    u.add_argument("--provider", choices=pv.PROVIDERS, help="the project's agent (default: agent.provider of existing "
                   "settings, else claude); codex: Claude is never called for this project")
    u.add_argument("--check", action="store_true", help="check the settings: folders, clones, the tracker answers")
    u.add_argument("--clone", action="store_true", help="with --check: clone code folders missing on this computer")
    x = sub.add_parser("index", help="build PROJECT/.arch-meeting/index.md, the brief given to every agent run")
    x.add_argument("project", type=Path)
    x.add_argument("--no-summaries", action="store_true", help="titles and headings only, no model calls")
    gr = sub.add_parser("grade", help="replay a scripted meeting through the real agent and check it (costs money)")
    gr.add_argument("fixture", type=Path, nargs="?", help="fixture folder: transcript.md, expect.yaml, [workspace/]")
    gr.add_argument("--recorded", action="store_true", help="release lines at their transcript times (latency)")
    gr.add_argument("--model", help="the model (default: sonnet for claude, Codex's configured model for codex)")
    gr.add_argument("--provider", choices=pv.PROVIDERS, default="claude", help="the agent to grade (default claude)")
    gr.add_argument("--lanes", choices=["one", "two"], default="one", help="two: the draw and think lanes (a trial)")
    gr.add_argument("--max-cost", type=float, default=30.0, help="stop above this many dollars (default 30)")
    gr.add_argument("--max-tokens", type=float, default=20e6,
                    help="stop above this many tokens, for a provider that reports no cost (default 20M)")
    gr.add_argument("--compare", nargs="+", metavar="GRADE", help="print saved grades side by side")
    gr.add_argument("--out", type=Path, default=Path(".arch-meeting") / "grades", help="where reports go")
    args = ap.parse_args(argv)
    if args.cmd == "grade":
        import grading
        if args.compare:
            reports = [json.loads((args.out / f"{g}.json").read_text(encoding="utf-8")) for g in args.compare]
            for row in grading.compare(reports):
                print("  ".join(f"{k}: {v}" for k, v in row.items()))
            return 0
        if not args.fixture:
            ap.error("grade needs a fixture folder (or --compare GRADE …)")
        try:
            model = args.model or (os.environ.get("ARCH_MEETING_MODEL", "sonnet") if args.provider == "claude" else None)
            return grading.run(args.fixture, "recorded" if args.recorded else "accelerated", model,
                               args.max_cost, args.out, args.provider, int(args.max_tokens), args.lanes)
        except DomainError as exc:
            print(f"arch-meeting grade: {exc}", file=sys.stderr)
            return 2
    if args.cmd == "setup":
        return setup_command(args)
    if args.cmd == "home":
        try:
            event = sr.create_home(args.home, args.tag)[0]
        except DomainError as exc:
            ap.error(str(exc))
        print(f"{event['written_to']}  tags: {' '.join(event['tags']) or 'none yet (arch-meeting home DIR --tag t)'}")
        return 0
    if args.cmd == "new":
        return new_command(args, ap)
    if args.cmd == "index":
        project = args.project.expanduser().resolve()
        try:
            event = pj.build_index(project, summaries=not args.no_summaries,
                                   log=lambda m: print(f"  {m}", file=sys.stderr))
        except DomainError as exc:
            print(f"ERROR {exc}", file=sys.stderr)
            return 1
        print(f"{project / event['file']}: {event['documents']} documents ({event['summarised']} summarised, "
              f"{event['reused']} reused), {event['modules']} code modules, "
              f"{'no' if event['tickets'] is None else event['tickets']} tickets, {event['size_kb']} KB"
              + (f", {event['shortened']} shortened" if event["shortened"] else ""))
        for u_ in event["updated"]:
            print(f"updated {u_}")
        if event["warning"]:
            print(f"WARN  {event['warning']}", file=sys.stderr)
        return 0
    if args.cmd == "hear":
        import urllib.request
        lines = []
        for raw in args.lines:
            m = re.match(r"^\[(\d{1,2}:\d{2})\]\s*(\w+)\s*:\s*(.+)$", raw, re.DOTALL)
            lines.append({"t": m.group(1), "who": m.group(2), "text": m.group(3)} if m else {"who": args.who, "text": raw})
        req = urllib.request.Request(f"http://127.0.0.1:{args.port}/hear", method="POST",
                                     data=json.dumps({"lines": lines}).encode(), headers={"Content-Type": "application/json"})
        print(urllib.request.urlopen(req).read().decode().strip())
        return 0
    ws = args.workspace.expanduser().resolve()
    if args.cmd != "init":
        try:
            ws, opened = sr.resolve_workspace(ws)      # a series folder: its latest meeting
        except DomainError as exc:
            ap.error(str(exc))
        if opened and args.cmd == "serve":
            print(f"series {ws.parent.name}: the latest meeting {ws.name}")
    if args.cmd == "init":
        init_workspace(ws, args.type)
        if args.project:
            project = args.project.expanduser().resolve()
            text = (ws / "board.yaml").read_text(encoding="utf-8")
            if not re.search(r"(?m)^project:", text):
                (ws / "board.yaml").write_text(text.rstrip("\n") + f"\nproject: {project}\n", encoding="utf-8")
        try:
            if args.language:
                choose_language(ws, args.language)
            if args.solo:
                set_solo(ws, True)
        except DomainError as exc:
            ap.error(str(exc))
        print(f"{ws}  ({args.type}{', ' + args.language if args.language else ''}{', solo' if args.solo else ''})")
        return 0
    if not ws.is_dir():
        ap.error(f"{ws} is not a folder (arch-meeting init {ws})")
    if args.cmd == "check":
        return check(ws)
    if args.cmd == "export":
        split = lambda text: [x.strip() for x in text.split(",") if x.strip()]
        if args.bundle:
            name = f"{ws.name}-{datetime.date.today().isoformat()}.zip"
            out = (args.output or ws.parent / name).expanduser().resolve()
            b = export_bundle(ws, out, split(args.only) or None, split(args.skip), args.include_rejected)
            for f, size in b["files"]:
                print(f"  {f}  ({size} B)")
            for w in b["warnings"]:
                print(f"WARN  {w}", file=sys.stderr)
            for r in b["review"]:
                print(r)
            print(f"{out}  — review the files above before sending")
            return 0
        if args.confirmed:
            page, warnings = export_confirmed(ws), []
        else:
            page, warnings = export_html(ws, split(args.only) or None, split(args.skip), args.include_rejected,
                                         args.sources)
        name = f"{ws.name}-{'рішення-' if args.confirmed else ''}{datetime.date.today().isoformat()}.html"
        out = (args.output or ws.parent / name).expanduser().resolve()
        out.write_text(page, encoding="utf-8")
        for w in warnings:
            print(f"WARN  {w}", file=sys.stderr)
        print(f"{out}  ({len(page) // 1024} KB)")
        if args.open:
            webbrowser.open(out.as_uri())
        return 0
    if args.cmd == "ask":
        append_jsonl(ws / "requests.jsonl", {"id": uuid.uuid4().hex[:8], "at": now(), "tab": args.tab,
                                             "text": args.text})
        return 0
    if args.cmd == "listen":
        return listen_command(ws, args)
    if args.cmd == "capture":
        return capture_command(ws, args)
    board = read_yaml(ws / "board.yaml", {})
    try:
        project = pj.find_project(ws, args.project, board if isinstance(board, dict) else {})
        settings = pj.read_settings(project) if project else {}
    except DomainError as exc:
        ap.error(str(exc))
    sources = [p.expanduser().resolve() for p in args.source]
    if project:
        sources += pj.sources(project, settings)
    sources = list(dict.fromkeys(sources)) or [ws.parent]
    if args.cmd == "agent":
        return agent_command(ws, args, sources, project, settings)
    if args.cmd == "prepare":
        try:
            events = prepare_baseline(ws, project, settings, args.model or os.environ.get("ARCH_MEETING_MODEL", "sonnet"),
                                      progress=lambda text: print(text, flush=True))
        except DomainError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        _print_events(events)
        return 0 if events[0]["type"] == "baseline/prepared" else 1
    import uvicorn
    if args.provider:
        try:
            choose_provider(ws, args.provider, by="serve", settings=settings)
        except DomainError as exc:
            ap.error(str(exc))
    app = make_app(ws, args.model, sources, not args.no_agent, project, settings)
    url = f"http://{args.host}:{args.port}/"
    print(f"arch-meeting {app_version()}: {url}  workspace {ws}  {diagrams.summary_line()}")
    if project:
        tools = pj.agent_tools(settings.get("tracker"))
        print(f"project {project}  sources {len(sources)}  tracker {', '.join(tools['allowed']) or 'none'}")
    for line in serve_banner(ws, settings, args.model, url):
        print(line)
    if args.open:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    class Server(uvicorn.Server):
        def handle_exit(self, sig, frame):
            app.state.closing.set()      # without it the streams hang until the grace period cancels them
            super().handle_exit(sig, frame)

    with contextlib.suppress(KeyboardInterrupt):   # uvicorn re-raises Ctrl-C once it has shut down cleanly
        Server(uvicorn.Config(app, host=args.host, port=args.port, log_level="warning",
                              timeout_graceful_shutdown=2)).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
