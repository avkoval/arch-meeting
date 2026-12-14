"""The customer stage (review 2026-12-14-provenance-stage, model chapter `stage`).

The host puts one view on /stage — a diagram of a variant or a board section — and shares that window. The stage shows
the last *published revision*: a copy of the public board (no sources, evidence, advice, transcript or paths) that is
written to ``.arch-meeting/stage/rev-N/`` only when every diagram rendered, so a half-written or broken edit never
reaches the customer.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import yaml

import language as lg
import meeting_types as mt
from meeting_types import DomainError

LOCAL = ("127.0.0.1", "::1", "localhost")
CAPTION_S, HIGHLIGHT_S = 6, 4


def folder(ws: Path) -> Path:
    return ws / ".arch-meeting" / "stage"


# --- select-stage-view ---------------------------------------------------------------------------------------------

def selected(ws: Path) -> dict | None:
    path = ws / ".arch-meeting" / "stage.yaml"
    try:
        st = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return None
    return st.get("view") if isinstance(st, dict) and isinstance(st.get("view"), dict) else None


def select(ws: Path, data: dict, view: dict, client: str | None = None) -> list[dict]:
    """stage/select: the host puts a diagram or a section on the stage; browsing the board does not change it."""
    if client and client not in LOCAL:
        raise DomainError("forbidden", "the stage is chosen only from this computer")
    if view.get("section"):
        if not any(s["id"] == view["section"] for s in data["sections"]):
            raise DomainError("not-found", f"no section {view['section']}")
        view = {"section": view["section"]}
    else:
        v = next((v for v in data["variants"] if v["id"] == view.get("variant")), None)
        if v is None or not any(d["file"] == view.get("diagram") for d in v["diagrams"]):
            raise DomainError("not-found", f"no diagram {view.get('variant')}/{view.get('diagram')}")
        view = {"variant": v["id"], "diagram": view["diagram"]}
    if view == selected(ws):
        return []
    path = ws / ".arch-meeting" / "stage.yaml"
    path.parent.mkdir(exist_ok=True)
    path.write_text(yaml.safe_dump({"view": view}, allow_unicode=True), encoding="utf-8")
    return [{"type": "stage/selected", "view": view}]


# --- publish-stage-revision ----------------------------------------------------------------------------------------

def public(data: dict) -> dict:
    """The public board: what a revision holds (D7). Items keep their text, fields, status and agreement label;
    sources, evidence, offers and who added them are left out; diagrams keep title, badge and render key."""
    sections = []
    lang = data.get("language") or lg.DEFAULT
    for s in lg.relabel(data["sections"], lang):     # the customer sees the meeting's language (D4)
        keep = ("id", "text", "at", "status", "label", "agreed", *mt.SECTIONS.get(s["id"], {}).get("fields", []))
        sections.append({"id": s["id"], "title": s["title"],
                         "items": [{k: i[k] for k in keep if i.get(k) not in (None, "", [])} for i in s["items"]]})
    variants = [{"id": v["id"], "title": v["title"], "kind": v["kind"], "status": v["status"],
                 "summary": v["summary"], "pros": v["pros"], "cons": v["cons"], "questions": v["questions"],
                 "diagrams": [{"file": d["file"], "title": d["title"], "badge": d.get("badge"), "key": d["key"]}
                              for d in v["diagrams"]]} for v in data["variants"]]
    return {"title": data["title"], "sections": sections, "variants": variants, "language": lang}


def latest(ws: Path) -> tuple[int, dict | None]:
    revs = sorted((int(p.name[4:]) for p in folder(ws).glob("rev-*") if p.name[4:].isdigit()), reverse=True)
    for n in revs:
        try:
            return n, json.loads((folder(ws) / f"rev-{n}" / "public.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
    return 0, None


def changes(old: dict | None, new: dict) -> list[str]:
    """What differs between two revisions: ``variant/file`` of a redrawn diagram, ``section/item`` of a new or
    changed item."""
    if old is None or old.get("language", lg.DEFAULT) != new.get("language", lg.DEFAULT):
        return []                       # a new language relabels everything; nothing new was said
    before = {f"{v['id']}/{d['file']}": d["key"] for v in old["variants"] for d in v["diagrams"]}
    items = {f"{s['id']}/{i['id']}": i for s in old["sections"] for i in s["items"]}
    out = [f"{v['id']}/{d['file']}" for v in new["variants"] for d in v["diagrams"]
           if before.get(f"{v['id']}/{d['file']}") != d["key"]]
    out += [f"{s['id']}/{i['id']}" for s in new["sections"] for i in s["items"]
            if items.get(f"{s['id']}/{i['id']}") != i]
    return out


def publish(ws: Path, data: dict, svg: dict[str, str]) -> list[dict]:
    """stage/publish: ``data`` is a loaded and rendered board (every diagram has ``ok``/``error``); ``svg`` maps
    render keys to SVG text. A revision is written only when every diagram rendered (D6)."""
    failed = [f"{v['id']}/{d['file']}: {d.get('error') or 'not rendered'}"
              for v in data["variants"] for d in v["diagrams"] if not d.get("ok")]
    n, last = latest(ws)
    if failed:
        return [{"type": "stage/publish-failed", "kept": n, "error": "; ".join(failed)[:400],
                 "panel": f"на екрані лишається версія {n}" if n else "на екран ще нічого не опубліковано"}]
    snap = public(data)
    if last is not None and {k: v for k, v in last.items() if k not in ("revision", "changed")} == snap:
        return []
    changed = changes(last, snap)
    n += 1
    rev = folder(ws) / f"rev-{n}"
    tmp = folder(ws) / f".rev-{n}.tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    (tmp / "svg").mkdir(parents=True)
    for v in snap["variants"]:
        for d in v["diagrams"]:
            (tmp / "svg" / f"{d['key']}.svg").write_text(svg[d["key"]], encoding="utf-8")
    (tmp / "public.json").write_text(json.dumps({**snap, "revision": n, "changed": changed}, ensure_ascii=False),
                                     encoding="utf-8")
    tmp.rename(rev)                     # the stage never sees a revision half-written
    return [{"type": "stage/revision-published", "revision": n, "folder": str(rev.relative_to(ws)),
             "changed": changed}]


# --- show-stage, highlight-stage-changes ---------------------------------------------------------------------------

def stage_view(ws: Path) -> dict:
    """What /stage shows: the selected view from the last published revision, its caption and highlight."""
    n, snap = latest(ws)
    view = selected(ws)
    lang = (snap or {}).get("language") or lg.DEFAULT
    out = {"revision": n, "title": (snap or {}).get("title", ""), "kind": "title", "caption": None,
           "highlight": False, "language": lang}
    if not snap or not view:
        return out
    changed = snap.get("changed") or []
    if view.get("section"):
        sec = next((s for s in snap["sections"] if s["id"] == view["section"]), None)
        if sec:
            new = [i for i in sec["items"] if f"{sec['id']}/{i['id']}" in changed]
            out.update(kind="section", section=sec,
                       caption=f"{lg.LABELS[lang]['recorded']} {new[-1]['text']}" if new else None)
        return out
    v = next((v for v in snap["variants"] if v["id"] == view["variant"]), None)
    d = next((d for d in (v or {}).get("diagrams", []) if d["file"] == view["diagram"]), None)
    if d:
        out.update(kind="diagram", variant=v["title"], diagram=d,
                   highlight=f"{v['id']}/{d['file']}" in changed)
    return out


def svg_path(ws: Path, revision: int, key: str) -> Path | None:
    p = folder(ws) / f"rev-{int(revision)}" / "svg" / f"{key}.svg"
    return p if key.isalnum() and p.is_file() else None
