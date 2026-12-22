"""Sending chosen items to the chat of the Google Meet call (chapter `meet`, review 2026-12-22-meet-chat).

The host switches it on for one meeting (.arch-meeting/meet.yaml) and sends an item from its preview. The browser
extension (extension/) stands in the host's own Meet tab, asks the board for the next message, types it into the chat
and reports the result. .arch-meeting/meet.jsonl is the log; `state_of` folds it. A message is never repeated by
itself: a wrong or a double one in a customer's chat cannot be taken back.

Automatic sending takes only items that appear while it is on and the call is linked: `seen` in meet.yaml holds every
item it must not send (what stood on the board when it was switched on, and what it has dealt with since).

`state_of`, `text_of`, `auto_items`, `auto_new`, `view` and the `decide_*` functions are pure.
"""

from __future__ import annotations

import datetime
import hashlib
import os
import re
import secrets
from pathlib import Path

import language as lg
import project as pj
from meeting_types import DomainError

LOG = "meet.jsonl"
SETTINGS = "meet.yaml"
KINDS = ("question", "suggestion", "risk", "argument", "answer", "gap", "agreed-decision", "action-item")
MEETING_CODE = re.compile(r"[a-z]{3}-[a-z]{4}-[a-z]{3}")
SILENT_S = 15              # without a word from the extension: the tab is gone, a taken message has no result
MAX_TEXT = 4000            # what Meet's own chat box takes (trial of 2026-12-22)
PICTURE_S = 60             # attaching and uploading a picture takes longer than typing
MAX_PICTURE = 10_000_000   # bytes
WAIT_S = 30                # a message nobody has taken by then is failed, so it cannot appear much later
DELAY_S = 10               # an automatic message waits this long for «Не надсилати»
UNKNOWN = "unknown: check the chat before sending again"
OFF = {"enabled": False, "auto": False, "kinds": []}


def pairing_code() -> str:
    """One code per computer, so the extension is paired once; other pages in the browser do not know it."""
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "arch-meeting"
    path = base / "meet-code"
    try:
        return path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        base.mkdir(parents=True, exist_ok=True)
        with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
            f.write(secrets.token_hex(8))
        return path.read_text(encoding="utf-8").strip()


# --- state ------------------------------------------------------------------------------------------------------------

def evolve(state: dict, e: dict) -> dict:
    kind = e["type"].removeprefix("meet/")
    if kind == "sending-set":
        return {**state, "sending": {k: e[k] for k in ("enabled", "auto", "kinds", "from") if k in e}}
    if kind == "tab-linked":
        return {**state, "link": {k: e[k] for k in ("meeting_code", "chat", "pictures") if k in e}}
    if kind == "tab-unlinked":
        return {**state, "link": None}
    if kind.startswith("message-") and e.get("message"):
        messages = state["messages"]
        old = messages.get(e["message"], {})
        fields = {k: v for k, v in e.items() if k != "type"}
        return {**state, "messages": {**messages, e["message"]: {**old, **fields, "status": kind[8:]}}}
    return state


def state_of(events: list[dict], sending: dict | None = None) -> dict:
    state = {"sending": sending or OFF, "link": None, "messages": {}}
    for e in events:
        state = evolve(state, e)
    return state


def _host_only(command: dict) -> None:
    if command.get("by", "host") != "host":
        raise DomainError("forbidden", "only the host sends to the chat")


# --- set-meet-sending, link-meet-tab ----------------------------------------------------------------------------------

def decide_set_sending(state: dict, command: dict) -> list[dict]:
    """command: enabled, auto, kinds (each optional: what is not named stays), at, by."""
    _host_only(command)
    old = state["sending"]
    enabled = bool(command.get("enabled", old["enabled"]))
    auto = bool(command.get("auto", old["auto"] and enabled))
    kinds = list(command.get("kinds", old["kinds"]))
    if auto and not enabled:
        raise DomainError("conflict", "спершу увімкніть надсилання")
    if auto and (not kinds or set(kinds) - set(KINDS)):
        raise DomainError("invalid", f"automatic sending needs kinds: {', '.join(KINDS)}")
    return [{"type": "meet/sending-set", "enabled": enabled, "auto": auto, "kinds": kinds,
             **({"from": command["at"]} if auto else {}), "written_to": f".arch-meeting/{SETTINGS}"}]


def decide_link(state: dict, command: dict) -> list[dict]:
    """state also has `code` (the pairing code); command: token, meeting_code, chat (available | disabled), browser,
    pictures (false: the open chat is Meet's own, which takes none; an extension from before pictures does not say); or
    left: true when the host has left the call."""
    link, code = state["link"], command.get("meeting_code")
    if not command.get("left") and not secrets.compare_digest(str(command.get("token")), state["code"]):
        raise DomainError("forbidden", "wrong pairing code")
    if not MEETING_CODE.fullmatch(str(code)):
        raise DomainError("invalid", "not a meeting code")
    if command.get("left"):
        return [{"type": "meet/tab-unlinked", "meeting_code": code}] if link and link["meeting_code"] == code else []
    if not state["sending"]["enabled"]:
        raise DomainError("conflict", "sending is off on the board")
    if link and link["meeting_code"] != code:
        raise DomainError("conflict", f"the board is linked to {link['meeting_code']}")
    chat = "available" if command.get("chat") == "available" else "disabled"
    now = {"meeting_code": code, "chat": chat, **({"pictures": bool(command["pictures"])} if "pictures" in command else {})}
    if link == now:
        return []
    return [{"type": "meet/tab-linked", **now,
             **({"browser": command["browser"]} if command.get("browser") else {})}]


# --- preview-meet-message ---------------------------------------------------------------------------------------------

def advice_id(a: dict) -> str:
    """The advice item's own `id`, else a stable one from what it says: the agent writes advice.yaml by hand."""
    if re.fullmatch(r"[\w-]+", str(a.get("id") or "")):
        return str(a["id"])
    return "a-" + hashlib.sha1("\0".join(str(a.get(k)) for k in ("at", "variant", "kind", "text")).encode()).hexdigest()[:7]


def text_of(section: str | None, item: dict, lang: str) -> str:
    """The message for an advice item (section None) or a section item as the board shows it: its kind and text, an
    action item also with owner and date. Evidence, sources and the author stay on the board."""
    words = lg.MEET[lang]
    if section is None:
        name = words["advice"].get(item.get("kind"), words["advice"]["suggestion"])
    elif section == "decisions":
        name = words["proposal"] if item.get("label_key") == "proposal" else words["decision"]
    elif section == "action-items":
        name = words["action"]
    else:
        name = item["section_title"]
    owner, due = ("" if str(item.get(k) or "?") == "?" else str(item[k]) for k in ("owner", "due"))
    if lang == "uk":
        due = re.sub(r"^(\d{4})-(\d\d)-(\d\d)$", r"\3.\2.\1", due)
    tail = ", ".join(filter(None, [owner, due and f"{words['until']} {due}"])) if section == "action-items" else ""
    return f"{name}: {str(item.get('text') or '').strip()}" + (f" — {tail}" if tail else "")


def preview(data: dict, frames: dict[str, dict], ref: str) -> dict:
    """What would be sent for a reference: a frame (s-6), a diagram (variant/file), an advice or a section item.
    `picture` is its name in the chat; `source` says where the board has it (an svg key or a file)."""
    words = lg.MEET[data["language"]]
    if (f := frames.get(ref)) and not f.get("deleted"):
        return {"text": f"{words['screen']} {f['at'][-8:][:5]}", "picture": f"{ref}.png", "source": {"file": f["file"]},
                "warning": "знімок екрана може містити зайве; перегляньте його"}
    for v in data["variants"]:
        for d in v["diagrams"]:
            if ref == f"{v['id']}/{d['file']}":
                return {"text": d["title"], "picture": f"{Path(d['file']).stem}.png", "source": {"svg": d["key"], "says": d["text"]}}
    section, item = find(data, ref)
    return {"text": text_of(section, item, data["language"]), "picture": None}


def find(data: dict, ref: str) -> tuple[str | None, dict]:
    """The item behind a reference: an advice id, or section/item. `data` is the board as `load` gives it."""
    section, _, item = ref.rpartition("/")
    if not section:
        for a in data["advice"]:
            if advice_id(a) == item:
                return None, a
    for sec in lg.relabel(data["sections"], data["language"]):
        if sec["id"] == section:
            for i in sec["items"]:
                if i["id"] == item:
                    return section, {**i, "section_title": sec["title"]}
    raise DomainError("not-found", f"no item {ref}")


# --- auto-send-to-meet, cancel-meet-message ---------------------------------------------------------------------------

def auto_items(data: dict) -> dict[str, dict]:
    """Every item of the board by reference: its kind for automatic sending (None: not by itself, such as a decision
    the host has not confirmed), its message, and `origin`, which an advice item keeps when the agent rewrites it."""
    lang, out = data["language"], {}
    mark = lg.MEET[lang]["assistant"]
    for a in data["advice"]:
        kind = a.get("kind") if a.get("at") and a.get("kind") in KINDS else None    # no time: not written by the agent
        out[advice_id(a)] = {"kind": kind, "text": f"{mark} {text_of(None, a, lang)}",
                             "origin": "|".join(str(a.get(k)) for k in ("at", "variant", "kind"))}
    for sec in lg.relabel(data["sections"], lang):
        for i in sec["items"]:
            kind = {"decisions": "agreed-decision" if i.get("agreed") else None,
                    "action-items": "action-item"}.get(sec["id"]) if i["status"] == "open" else None
            out[f"{sec['id']}/{i['id']}"] = {"kind": kind, "origin": "", "text":
                                             f"{mark} {text_of(sec['id'], {**i, 'section_title': sec['title']}, lang)}"}
    return out


def auto_new(items: dict[str, dict], seen: dict[str, str], kinds: list[str]) -> tuple[list[str], list[str]]:
    """The items of the chosen kinds not dealt with yet: (new ones, rewritten ones). An advice item is a rewrite when
    one with the same time, tab and kind was dealt with and is no longer on the board: its first text may already be
    in the chat."""
    fresh = [r for r, i in items.items() if i["kind"] in kinds and r not in seen]
    gone = {origin for r, origin in seen.items() if origin and r not in items}
    return [r for r in fresh if items[r]["origin"] not in gone], [r for r in fresh if items[r]["origin"] in gone]


def _later(at: str, seconds: int) -> str:
    form = "%Y-%m-%d %H:%M:%S" if len(at) > 8 else "%H:%M:%S"
    return (datetime.datetime.strptime(at, form) + datetime.timedelta(seconds=seconds)).strftime(form)


def decide_auto(state: dict, command: dict) -> list[dict]:
    """command: item, kind, text (with the assistant's mark), at. What a person would be refused is held for the host."""
    sending, link = state["sending"], state["link"]
    if not (sending["enabled"] and sending["auto"] and command["kind"] in sending["kinds"]
            and link and link["chat"] == "available"):
        return []
    if any(m.get("item") == command["item"] for m in state["messages"].values()):
        return []
    try:
        [queued] = decide_send(state, {k: command[k] for k in ("item", "text", "at")})
    except DomainError as exc:
        return [{"type": "meet/message-held", "item": command["item"], "reason": exc.message}]
    return [{**queued, "by": "auto", "not_before": _later(command["at"], DELAY_S)}]


def decide_cancel(state: dict, command: dict) -> list[dict]:
    _host_only(command)
    m = state["messages"].get(command["message"])
    if not m:
        raise DomainError("not-found", f"no message {command['message']}")
    if m["status"] != "queued":
        raise DomainError("conflict", "запізно: повідомлення вже передано в чат")
    return [{"type": "meet/message-cancelled", "message": m["message"], "item": m["item"]}]


# --- send-to-meet, deliver-meet-message -------------------------------------------------------------------------------

def decide_send(state: dict, command: dict) -> list[dict]:
    """state also has `terms` (agent.forbidden_terms); command: item, text, picture (its name in the chat) and file
    (where the board keeps it), says (the diagram's source: a term in the picture counts too), again, at, by."""
    _host_only(command)
    link, text = state["link"], str(command.get("text") or "").strip()
    if not state["sending"]["enabled"] or not link:
        raise DomainError("conflict", "дзвінок не підключено: відкрийте його у браузері з розширенням")
    if link["chat"] != "available":
        raise DomainError("conflict", f"у дзвінку {link['meeting_code']} не знайдено поле чату: відкрийте панель чату в Meet")
    if not text:
        raise DomainError("invalid", "порожнє повідомлення")
    if command.get("picture") and "pictures" not in link:         # it would type the title and leave the picture out
        raise DomainError("conflict", "розширення застаріле й не надсилає картинок: оновіть його на сторінці розширень "
                                      "браузера й перезавантажте вкладку Meet")
    if command.get("picture") and not link["pictures"]:
        raise DomainError("conflict", "цей чат Meet не приймає картинок: покажіть діаграму кнопкою «На екран»")
    if len(text) > MAX_TEXT:
        raise DomainError("invalid", f"повідомлення довше за {MAX_TEXT} знаків: {len(text)}")
    hits = [t for _n, found in pj.term_hits(f"{text}\n{command.get('says') or ''}", state.get("terms") or []) for t in found]
    if hits:
        raise DomainError("conflict", f"{', '.join(dict.fromkeys(hits))} — not for the customer's screen")
    earlier = [m for m in state["messages"].values() if m.get("item") == command["item"]]
    if any(m["status"] in ("queued", "taken") for m in earlier):
        raise DomainError("conflict", "це повідомлення вже надсилається")
    if any(m["status"] == "sent" for m in earlier) and not command.get("again"):
        raise DomainError("conflict", "це вже є в чаті")
    return [{"type": "meet/message-queued", "message": f"m-{len(state['messages']) + 1}", "item": command["item"],
             "by": "host", "text": text, "meeting_code": link["meeting_code"],
             **{k: command[k] for k in ("picture", "file") if command.get(k)},
             **({"at": command["at"]} if command.get("at") else {})}]


def decide_deliver(state: dict, command: dict) -> list[dict]:
    """The extension takes a message (nothing but `message` in the command) and later reports it: seen_in_chat, error,
    or a timeout when no report came. command: message, meeting_code, at."""
    m = state["messages"].get(command["message"])
    if not m:
        raise DomainError("not-found", f"no message {command['message']}")
    if command.get("meeting_code") and command["meeting_code"] != m.get("meeting_code"):
        raise DomainError("conflict", f"{m['message']} is for another call")
    if m["status"] not in ("queued", "taken") or (m.get("not_before") and command.get("at", "") < m["not_before"]):
        return []
    at = {"at": command["at"]} if command.get("at") else {}
    taken = [{"type": "meet/message-taken", "message": m["message"], **at}] if m["status"] == "queued" else []
    if command.get("seen_in_chat"):
        return [*taken, {"type": "meet/message-sent", "message": m["message"], **at}]
    if command.get("timeout"):
        return [*taken, {"type": "meet/message-failed", "message": m["message"], "reason": UNKNOWN}]
    if command.get("error"):
        return [*taken, {"type": "meet/message-failed", "message": m["message"], "reason": str(command["error"])[:200]}]
    return taken


def next_message(state: dict, at: str) -> dict | None:
    """The oldest message whose time has come, one at a time: nothing new while one is being typed."""
    messages = state["messages"].values()
    if any(m["status"] == "taken" for m in messages):
        return None
    return next((m for m in messages if m["status"] == "queued" and m.get("not_before", "") <= at), None)


def overdue(state: dict, silent_s: float, age_s) -> list[dict]:
    """What time decides: a tab that no longer asks is gone; a message without a result is unknown; one that nobody
    took is given up. silent_s: since the extension's last word; age_s(at): seconds since that stamp."""
    out = []
    patience = lambda m: PICTURE_S if m.get("picture") else SILENT_S
    busy = [patience(m) for m in state["messages"].values() if m["status"] == "taken"]
    if state["link"] and silent_s > max([SILENT_S, *busy]):
        out.append({"type": "meet/tab-unlinked", "meeting_code": state["link"]["meeting_code"]})
    for m in state["messages"].values():
        if m["status"] == "taken" and age_s(m["at"]) > patience(m):
            out.append({"type": "meet/message-failed", "message": m["message"], "reason": UNKNOWN})
        elif m["status"] == "queued" and age_s(m.get("not_before") or m["at"]) > WAIT_S:
            out.append({"type": "meet/message-failed", "message": m["message"], "reason": "дзвінок не відповів"})
    return out


# --- show-meet-messages -----------------------------------------------------------------------------------------------

def view(events: list[dict], sending: dict | None = None) -> dict:
    """The card and the mark on each item (its latest message)."""
    state = state_of(events, sending)
    s, link = state["sending"], state["link"]
    items = {e["item"]: f"затримано: {e['reason']}" for e in events if e["type"] == "meet/message-held"}
    for m in state["messages"].values():
        at = str(m.get("at") or "")[-8:][:5]
        wait = f"піде в чат о {m['not_before'][-8:]}" if m.get("not_before") else "надсилається…"
        items[m["item"]] = {"sent": f"у чаті {at}", "queued": wait, "taken": "надсилається…", "cancelled": "скасовано",
                            "failed": f"не надіслано: {m.get('reason')}"}.get(m["status"], "")
    card = {"enabled": s["enabled"]}
    if s["enabled"]:
        card.update(call=link["meeting_code"] if link else None, chat=link["chat"] if link else None,
                    auto=[lg.MEET["uk"]["auto"][k] for k in s["kinds"]] if s["auto"] else [])
    waiting = [{"id": m["message"], "text": m["text"], "at": m["not_before"][-8:]}
               for m in state["messages"].values() if m["status"] == "queued" and m.get("not_before")]
    return {"card": card, "buttons_on_items": s["enabled"], "items": items, "waiting": waiting,
            "kinds": [{"id": k, "label": lg.MEET["uk"]["auto"][k], "on": k in s["kinds"]} for k in KINDS]}
