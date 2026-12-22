"""The board's inbox over MCP (review 2026-12-04, chapter `attach`, D10).

An interactive Claude Code or Codex session connects with
``claude mcp add --transport http arch-meeting http://127.0.0.1:8790/mcp`` and takes the agent inbox instead of the
headless runner. Streamable HTTP, JSON responses only (no server-initiated stream), local connections only. The
protocol part is small enough to keep here without an SDK: initialize, ping, tools/list, tools/call, and DELETE to end
the session.
"""

from __future__ import annotations

import json

from meeting_types import DomainError

PROTOCOL = "2025-06-18"

TOOLS = [
    {"name": "inbox_next",
     "description": "Take the new meeting transcript lines and typed requests (the board stops giving them to the "
                    "headless agent while you are attached). Waits up to `wait` seconds when nothing is new. Answer "
                    "each request with give_advice(kind=answer, answers=<id>) and then mark_handled. The first "
                    "answer may carry `project_instructions`: the project's rules for everything you write to the "
                    "board; follow them for the whole session.",
     "inputSchema": {"type": "object", "properties": {"wait": {"type": "integer", "minimum": 0, "maximum": 120,
                                                               "default": 30}}}},
    {"name": "board_state",
     "description": "The workspace folder, meeting type, its sections, the variants, the project and its index file. "
                    "Variant and diagram files are edited directly in the workspace, as described in AGENTS.md.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "give_advice",
     "description": "Add one advice item to the private agent panel. kind: suggestion, risk, question, argument, "
                    "answer or gap; a gap needs evidence (path:L42, document section or ticket).",
     "inputSchema": {"type": "object", "required": ["kind", "text"], "properties": {
         "kind": {"type": "string", "enum": ["suggestion", "risk", "question", "argument", "answer", "gap"]},
         "text": {"type": "string"}, "variant": {"type": "string"}, "answers": {"type": "string"},
         "evidence": {"type": "array", "items": {"type": "string"}}}}},
    {"name": "add_section_item",
     "description": "Add one item to a board section of the meeting type (decisions, action-items, tickets, …). "
                    "Sections are visible to the customer when the screen is shared.",
     "inputSchema": {"type": "object", "required": ["section", "text"], "properties": {
         "section": {"type": "string"}, "text": {"type": "string"}, "at": {"type": "string"},
         "evidence": {"type": "array", "items": {"type": "string"}},
         "sources": {"type": "array", "items": {"type": "string"},
                     "description": "transcript lines (t-41) and requests (r-7) the item comes from"},
         "possible_confirmation": {"type": "array", "items": {"type": "string"},
                                   "description": "decisions/action items: a line that may show agreement; the host "
                                                  "confirms"},
         "decided_by": {"type": "string", "enum": ["speaker"],
                        "description": "solo meetings only: a decision the speaker stated themselves"},
         "fields": {"type": "object", "description": "section fields: owner, due, person, ticket, said, "
                                                     "tracker_state, title, description, links, screen, kind"}}}},
    {"name": "mark_handled",
     "description": "Mark requests you took with inbox_next as handled.",
     "inputSchema": {"type": "object", "required": ["requests"],
                     "properties": {"requests": {"type": "array", "items": {"type": "string"}}}}},
    {"name": "detach",
     "description": "Give the inbox back to the headless agent; requests you took and did not handle return to it.",
     "inputSchema": {"type": "object", "properties": {}}},
]


def _result(rid, result):
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def _error(rid, code: int, message: str):
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


def _text(data, is_error: bool = False) -> dict:
    body = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=1)
    return {"content": [{"type": "text", "text": body}], "isError": is_error}


def handle(message: dict, session: str | None, host: str | None, board) -> tuple[dict | None, str | None]:
    """One JSON-RPC message → (response or None for a notification, session id to send back).

    ``board`` is the server's facade: attach(client, name, host) -> session, take(session, wait), state(),
    give_advice(item, by), add_item(section, item, by), mark_handled(session, ids), detach(session, by), touch(session).
    """
    rid, method = message.get("id"), message.get("method")
    params = message.get("params") or {}
    if method == "initialize":
        info = params.get("clientInfo") or {}
        try:
            session = board.attach(str(info.get("name") or "client"), str(info.get("version") or ""), host)
        except DomainError as exc:
            return _error(rid, -32000, str(exc)), None
        return _result(rid, {"protocolVersion": params.get("protocolVersion") or PROTOCOL,
                             "capabilities": {"tools": {"listChanged": False}},
                             "serverInfo": {"name": "arch-meeting", "version": "0.3.0"},
                             "instructions": "You are attached to a live meeting board. Loop: inbox_next → act → "
                                             "mark_handled. Read board_state first."}), session
    if rid is None:                       # notifications: initialized, cancelled …
        return None, session
    if method == "ping":
        return _result(rid, {}), session
    if not board.known(session):
        return _error(rid, -32001, "forbidden: not the attached session (initialize first)"), session
    board.touch(session)
    if method == "tools/list":
        return _result(rid, {"tools": TOOLS}), session
    if method != "tools/call":
        return _error(rid, -32601, f"unknown method {method}"), session
    name, args = params.get("name"), params.get("arguments") or {}
    by = f"session {session}"
    try:
        if name == "inbox_next":
            out = board.take(session, max(0, min(120, int(args.get("wait", 30)))))
        elif name == "board_state":
            out = board.state()
        elif name == "give_advice":
            out = board.give_advice(args, by)
        elif name == "add_section_item":
            item = {"text": args.get("text"), "at": args.get("at"), "evidence": args.get("evidence"),
                    "sources": args.get("sources"), "possible_confirmation": args.get("possible_confirmation"),
                    "decided_by": args.get("decided_by"), **(args.get("fields") or {})}
            out = board.add_item(str(args.get("section") or ""), item, by)
        elif name == "mark_handled":
            out = board.mark_handled(session, [str(r) for r in args.get("requests") or []])
        elif name == "detach":
            out = board.detach(session, "session")
        else:
            return _error(rid, -32602, f"unknown tool {name}"), session
    except DomainError as exc:
        return _result(rid, _text(str(exc), True)), session
    return _result(rid, _text(out)), session
