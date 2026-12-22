"""Meeting types and board sections (review 2026-12-04, chapter `meeting-types`).

A meeting has a type; the type names the board sections (one YAML list per section in ``sections/<id>.yaml``,
oldest first) and the agent's instructions (``agents/<type>.md``). The agent adds items, the host marks them
open / done / dropped (D2). Every function here takes and returns plain data; the server and the MCP tools call them.
"""

from __future__ import annotations

import datetime
import hashlib
import re
from pathlib import Path

import yaml

ITEM_STATUSES = ("open", "done", "dropped")
DEFAULT_TYPE = "architecture"

# Section id -> title on the board and the fields an item may carry besides text/at/evidence/by/status/based_on.
SECTIONS = {
    "variants": {"title": "Варіанти"},
    "agenda": {"title": "Порядок денний"},
    "decisions": {"title": "Рішення"},
    "action-items": {"title": "Доручення", "fields": ["owner", "due"]},
    "risks": {"title": "Ризики"},
    "open-questions": {"title": "Питання"},
    "people": {"title": "Учасники", "fields": ["person", "done", "next", "blockers"]},
    "blockers": {"title": "Блокери", "fields": ["person", "ticket"]},
    "tickets": {"title": "Тікети", "fields": ["ticket", "said", "tracker_state"]},
    "acceptance-criteria": {"title": "Критерії приймання"},
    "gaps": {"title": "Розбіжності", "fields": [], "evidence": True},
    "code-constraints": {"title": "Обмеження коду", "evidence": True},
    "proposed-tickets": {"title": "Пропоновані тікети", "fields": ["title", "description", "links"]},
    "remarks": {"title": "Зауваження", "fields": ["screen", "kind"]},
    "accepted": {"title": "Прийнято"},
    "defects": {"title": "Дефекти", "fields": ["screen", "ticket"]},
    "scope": {"title": "Обсяг робіт"},
    "assumptions": {"title": "Припущення"},
    "out-of-scope": {"title": "Поза обсягом"},
    "timeline": {"title": "Хронологія"},
    "impact": {"title": "Наслідки"},
    "causes": {"title": "Причини"},
    "actions": {"title": "Заходи", "fields": ["owner", "due"]},
}

TYPES = {
    "architecture": {"label": "Архітектура", "sections": ["variants", "decisions", "action-items"],
                     "pace": {"quiet": 12, "batch": 10}},
    "generic": {"label": "Загальна зустріч",
                "sections": ["agenda", "decisions", "action-items", "risks", "open-questions"],
                "pace": {"quiet": 8, "batch": 6}},
    "daily": {"label": "Щоденна зустріч", "sections": ["people", "blockers", "tickets", "decisions", "action-items"],
              "pace": {"quiet": 4, "batch": 3}},
    "feature": {"label": "Обговорення функції",
                "sections": ["acceptance-criteria", "open-questions", "gaps", "code-constraints", "proposed-tickets",
                             "decisions"],
                "pace": {"quiet": 8, "batch": 6}},
    "demo": {"label": "Демонстрація / приймання", "sections": ["remarks", "accepted", "defects", "decisions", "action-items"],
             "pace": {"quiet": 6, "batch": 4}},
    "estimate": {"label": "Оцінка / пресейл",
                 "sections": ["scope", "assumptions", "out-of-scope", "risks", "open-questions"],
                 "pace": {"quiet": 10, "batch": 8}},
    "incident": {"label": "Розбір інциденту", "sections": ["timeline", "impact", "causes", "decisions", "actions"],
                 "pace": {"quiet": 8, "batch": 6}},
}


class DomainError(Exception):
    """A refused command: ``category`` is invalid, not-found, conflict or forbidden; the message says why."""

    def __init__(self, category: str, message: str = ""):
        super().__init__(f"{category}: {message}" if message else category)
        self.category, self.message = category, message


def _one_of(values) -> str:
    values = list(values)
    return ", ".join(values[:-1]) + " or " + values[-1]


# --- read model: meeting-types -------------------------------------------------------------------------------------

def meeting_types(default_type: str | None = None) -> dict:
    """The built-in types with their sections and pace; the project's default type first."""
    types = [{"type": t, "label": spec["label"], "sections": list(spec["sections"]), "pace": dict(spec["pace"])}
             for t, spec in TYPES.items()]
    if default_type in TYPES:
        types.sort(key=lambda t: t["type"] != default_type)
    return {"types": types, "first": types[0]["type"]}


# --- command: meeting/choose-type ----------------------------------------------------------------------------------

def meeting_type_of(board: dict) -> str:
    """A board.yaml without `type` is an architecture meeting (written before meeting types)."""
    return str(board.get("type") or DEFAULT_TYPE)


def choose_type(meeting_type: str, client: str | None = None) -> dict:
    if client and client not in ("127.0.0.1", "::1", "localhost"):
        raise DomainError("forbidden", "the type is changed only from this computer")
    if meeting_type not in TYPES:
        raise DomainError("invalid", f"type must be {_one_of(TYPES)}")
    return {"type": "meeting/type-chosen", "meeting_type": meeting_type,
            "sections": [s for s in TYPES[meeting_type]["sections"] if s != "variants"]}


def write_type(ws: Path, meeting_type: str) -> dict:
    """Record the type in board.yaml (keeping the rest of the file as written) and create its empty section files."""
    event = choose_type(meeting_type)
    path = ws / "board.yaml"
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    if re.search(r"(?m)^type:.*$", text):
        text = re.sub(r"(?m)^type:.*$", f"type: {meeting_type}", text, count=1)
    else:
        text = (text.rstrip("\n") + "\n" if text.strip() else "") + f"type: {meeting_type}\n"
    path.write_text(text, encoding="utf-8")
    created = []
    for section in event["sections"]:
        f = ws / "sections" / f"{section}.yaml"
        if not f.exists():
            f.parent.mkdir(exist_ok=True)
            f.write_text("[]\n", encoding="utf-8")
            created.append(section)
    return {**event, "written_to": "board.yaml", "sections_created": created}


# --- section items ---------------------------------------------------------------------------------------------------

def item_id(section: str, item: dict) -> str:
    """The item's own `id`, else a stable one from its section and text (the agent writes YAML by hand)."""
    if item.get("id"):
        return str(item["id"])
    return "h" + hashlib.sha1(f"{section}\0{item.get('text') or item.get('title') or ''}".encode()).hexdigest()[:7]


def read_section(ws: Path, section: str) -> tuple[list[dict], str | None]:
    path = ws / "sections" / f"{section}.yaml"
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return [], None
    except yaml.YAMLError as exc:
        return [], f"{path.name}: {exc}"
    if data is None:
        return [], None
    if not isinstance(data, list):
        return [], f"{path.name}: not a list"
    return [i for i in data if isinstance(i, dict)], None


def add_item(meeting_type: str, section: str, item: dict, existing: list[dict] | None = None) -> dict:
    """Validate one new item for a section of the meeting type; returns the item as it is stored."""
    spec = TYPES.get(meeting_type)
    if spec is None:
        raise DomainError("invalid", f"type must be {_one_of(TYPES)}")
    allowed = [s for s in spec["sections"] if s != "variants"]
    if section not in allowed:
        raise DomainError("not-found", f"a {meeting_type} meeting has {', '.join(allowed)}")
    text = str(item.get("text") or item.get("title") or "").strip()
    if not text:
        raise DomainError("invalid", "an item needs text")
    evidence = item.get("evidence") or []
    evidence = [str(e) for e in evidence] if isinstance(evidence, list) else [str(evidence)]
    if SECTIONS[section].get("evidence") and not evidence:
        raise DomainError("invalid", f"an item of {section} names at least one file, document or ticket as evidence")
    stored = {"text": text}
    for key in ("at", "by", *SECTIONS[section].get("fields", [])):
        if item.get(key) not in (None, "", []):
            stored[key] = item[key]
    sources = refs(item.get("sources") or item.get("based_on"))        # review 2026-12-14 provenance D1
    if sources:
        stored["sources"] = sources
    if section in AGREED and refs(item.get("possible_confirmation")):
        stored["possible_confirmation"] = refs(item["possible_confirmation"])
    if section == "decisions" and item.get("decided_by") == "speaker":     # solo (language-solo-prepare-bundle D7)
        stored["decided_by"] = "speaker"
    if evidence:
        stored["evidence"] = evidence
    stored["status"] = "open"
    stored["id"] = item.get("id") or f"i-{len(existing or []) + 1}"
    taken = {item_id(section, i) for i in existing or []}
    while stored["id"] in taken:
        stored["id"] = f"i-{int(str(stored['id']).split('-')[-1]) + 1}" if re.match(r"i-\d+$", stored["id"]) \
            else stored["id"] + "-2"
    return stored


AGREED = ("decisions", "action-items")   # sections whose items are proposals until the host confirms them


def refs(value) -> list[str]:
    """Source references as strings: t-41 (a transcript line), r-7 (a request), s-6 (a screen frame), a document or
    file reference."""
    if not value:
        return []
    return [str(v).strip() for v in (value if isinstance(value, list) else [value]) if str(v).strip()]


def source_view(ref: str, transcript: list[dict], frames: dict[str, dict] | None = None) -> dict:
    """One source as the host sees it: a transcript line with its time and channel, a request, a screen frame (the
    capture chapter's frames by id) or a document."""
    if m := re.fullmatch(r"t-(\d+)", ref):
        n = int(m.group(1))
        line = transcript[n - 1] if 0 < n <= len(transcript) else {}
        who = line.get("who") if line.get("who") in ("Me", "Them") else "unknown"
        return {"ref": ref, "line": ref, "who": who, "t": line.get("t", ""),
                "text": f"{line.get('t') or ref} {who}"}
    if ref in (frames or {}):
        f = frames[ref]
        if f.get("deleted"):
            return {"ref": ref, "screen": ref, "deleted": True, "text": f"{ref} (видалено)"}
        at = (f.get("at") or "")[11:]
        return {"ref": ref, "screen": ref, "at": at, "text": f"екран {at}"}
    if re.fullmatch(r"r-[\w-]+", ref):
        return {"ref": ref, "request": ref, "text": f"запит {ref}"}
    return {"ref": ref, "doc": ref, "text": ref}


def confirm_items(ws: Path, section: str, items: list[str], by: str = "host", evidence: list[str] | None = None,
                  withdraw: bool = False, client: str | None = None, at: str | None = None) -> list[dict]:
    """decision/confirm: the host confirms decisions or action items (one or several), or withdraws a confirmation.
    Agreement is kept on the item apart from its status (review 2026-12-14 provenance D2)."""
    if client and client not in ("127.0.0.1", "::1", "localhost"):
        raise DomainError("forbidden", "items are confirmed only from this computer")
    if by != "host":
        raise DomainError("forbidden", "only the host confirms a decision")
    if section not in AGREED:
        raise DomainError("invalid", "only decisions and action items are confirmed")
    stored, error = read_section(ws, section)
    if error:
        raise DomainError("conflict", error)
    by_id = {item_id(section, i): i for i in stored}
    for item in items:
        if item not in by_id:
            raise DomainError("not-found", f"no item {item} in {section}")
    at = at or datetime.datetime.now().strftime("%H:%M")
    events = []
    for item in items:
        i = by_id[item]
        i.setdefault("id", item)
        if withdraw:
            if i.pop("agreement", None):
                events.append({"type": "decision/confirmation-withdrawn", "section": section, "item": item})
        elif not i.get("agreement"):
            proof = refs(evidence) or refs(i.get("possible_confirmation"))
            i["agreement"] = {"by": "host", "at": at, **({"evidence": proof} if proof else {})}
            events.append({"type": "decision/confirmed", "section": section, "item": item, "by": "host", "at": at,
                           "evidence": proof})
    if events:
        (ws / "sections" / f"{section}.yaml").write_text(
            yaml.safe_dump(stored, allow_unicode=True, sort_keys=False, width=1000), encoding="utf-8")
    return events


def append_item(ws: Path, meeting_type: str, section: str, item: dict) -> dict:
    items, error = read_section(ws, section)
    if error:
        raise DomainError("conflict", error)
    stored = add_item(meeting_type, section, item, items)
    path = ws / "sections" / f"{section}.yaml"
    path.parent.mkdir(exist_ok=True)
    entry = yaml.safe_dump([stored], allow_unicode=True, sort_keys=False, width=1000)
    old = path.read_text(encoding="utf-8") if path.exists() else ""
    if not items and old.strip() in ("", "[]"):
        path.write_text(entry, encoding="utf-8")
    else:                                   # append: the file stays oldest first and keeps its comments
        path.write_text(old.rstrip("\n") + "\n" + entry, encoding="utf-8")
    return {"type": "section/item-added", "section": section, "item": stored["id"], **stored}


def mark_item(ws: Path, section: str, item: str, status: str, by: str = "host") -> dict:
    """The host marks an item open, done or dropped; the agent cannot (D2). Ids are unique only inside a section."""
    if by != "host":
        raise DomainError("forbidden", "only the host marks an item")
    if status not in ITEM_STATUSES:
        raise DomainError("invalid", f"status must be {_one_of(ITEM_STATUSES)}")
    path = ws / "sections" / f"{section}.yaml"
    items, error = read_section(ws, section) if section in SECTIONS else ([], None)
    for i in [] if error else items:
        if item_id(section, i) == item:
            i["status"] = status
            i.setdefault("id", item)
            path.write_text(yaml.safe_dump(items, allow_unicode=True, sort_keys=False, width=1000), encoding="utf-8")
            return {"type": "section/item-marked", "section": section, "item": item, "status": status}
    raise DomainError("not-found", f"no item {item} in {section}")


# --- read model: board-sections ------------------------------------------------------------------------------------

STATE_WORDS = {"closed": "закрито", "done": "виконано", "open": "відкрито", "in review": "на перевірці",
               "in progress": "в роботі"}


def _same_state(said: str, tracker: str) -> bool:
    norm = lambda s: re.sub(r"[\s_-]+", " ", str(s).strip().lower())
    said, tracker = norm(said), norm(tracker)
    closed = {"closed", "done", "fixed", "resolved", "закрито", "закрив", "закрила", "виконано", "зроблено"}
    return said == tracker or (said in closed and tracker in closed)


def evidence_view(ref: str, roots: list[Path]) -> dict:
    """`path:L42` inside the project or workspace is a link; anything else (ТЗ 4.7, #212) is text."""
    m = re.match(r"^(.+?)(?::L?(\d+))?$", ref.strip())
    raw, line = (m.group(1), m.group(2)) if m else (ref, None)
    path = Path(raw).expanduser()
    for root in roots:
        candidate = path if path.is_absolute() else root / path
        try:
            rel = candidate.resolve().relative_to(root.resolve())
        except (ValueError, OSError):
            continue
        if candidate.is_file():
            return {"text": f"{rel}" + (f":L{line}" if line else ""), "link": True,
                    "href": f"/evidence?ref={ref}", "line": int(line) if line else None}
    return {"text": ref, "link": False}


def board_sections(ws: Path, meeting_type: str, roots: list[Path] | None = None,
                   transcript: list[dict] | None = None, solo: bool = False,
                   frames: dict[str, dict] | None = None) -> list[dict]:
    """The section tabs of the meeting type with their items in the order they were said (D2); decisions and action
    items carry «пропозиція» / «погоджено HH:MM» and their sources (review 2026-12-14 provenance)."""
    roots = roots or [ws]
    transcript = transcript or []
    spec = TYPES.get(meeting_type, TYPES[DEFAULT_TYPE])
    present = {p.stem for p in (ws / "sections").glob("*.yaml")} if (ws / "sections").is_dir() else set()
    order = [s for s in spec["sections"] if s != "variants"]
    order += sorted(s for s in present if s not in order and s in SECTIONS)   # kept from an earlier type (D1)
    out = []
    for section in order:
        items, error = read_section(ws, section)
        shown = []
        for i in items:
            status = i.get("status") if i.get("status") in ITEM_STATUSES else "open"
            view = {**i, "id": item_id(section, i), "status": status, "struck": status == "dropped",
                    "text": str(i.get("text") or i.get("title") or ""),
                    "evidence": [evidence_view(str(e), roots) for e in (i.get("evidence") or [])
                                 if isinstance(i.get("evidence"), list)],
                    "sources": [source_view(r, transcript, frames)
                                for r in refs(i.get("sources") or i.get("based_on"))],
                    "offer": [source_view(r, transcript, frames) for r in refs(i.get("possible_confirmation"))]
                    if section in AGREED and not i.get("agreement") else []}
            if section in AGREED:
                agreed = i.get("agreement") if isinstance(i.get("agreement"), dict) else None
                view["agreed"] = bool(agreed)
                view["agreed_at"] = agreed.get("at", "") if agreed else None
                # solo (review language-solo-prepare-bundle D7): a decision the speaker stated is theirs
                speaker = solo and section == "decisions" and i.get("decided_by") == "speaker" and not agreed
                view["label_key"] = "agreed" if agreed else "speaker" if speaker else "proposal"
                view["label"] = (f"погоджено {agreed.get('at', '')}".strip() if agreed
                                 else "рішення автора" if speaker else "пропозиція")
            if section == "tickets" and i.get("said") and i.get("tracker_state"):
                view["mismatch"] = not _same_state(i["said"], i["tracker_state"])
                if view["mismatch"]:
                    said = STATE_WORDS.get(str(i["said"]).lower(), i["said"])
                    view["flag"] = f"сказано «{said}», у трекері — {i['tracker_state']}"
            shown.append(view)
        out.append({"id": section, "title": SECTIONS.get(section, {}).get("title", section), "items": shown,
                    "error": error, "extra": section not in spec["sections"]})
    return out
