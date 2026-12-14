import json
import os
import time

import pytest
import yaml
from starlette.testclient import TestClient

import arch_meeting
import diagrams
import meeting_types as mt
import project as pj
from conftest import scenario
from meeting_types import DomainError

LOCALHOST = ("127.0.0.1", 50000)


def make_agent(ws, **kw):
    agent = arch_meeting.Agent(ws, "sonnet", kw.pop("sources", []), lambda: None, enabled=False, runner=False, **kw)
    agent.runs = []
    agent._run = lambda: agent.runs.append(time.time())
    return agent


def heard(ws, *texts, ago=0.0):
    arch_meeting.append_transcript(ws, [{"t": f"00:{i:02d}", "who": "Them", "text": x} for i, x in enumerate(texts)])
    stamp = time.time() - ago
    os.utime(ws / "transcript.md", (stamp, stamp))


def app_for(ws, project=None):
    settings = pj.read_settings(project) if project else None
    sources = pj.sources(project, settings) if project else []
    return arch_meeting.make_app(ws, "sonnet", sources, False, project, settings)


def mcp(client, method, params=None, session=None, rid=1):
    headers = {"Mcp-Session-Id": session} if session else {}
    r = client.post("/mcp", json={"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}},
                    headers=headers)
    return r, (r.json() if r.content else None)


def call(client, session, tool, **args):
    _r, body = mcp(client, "tools/call", {"name": tool, "arguments": args}, session)
    content = body["result"]["content"][0]["text"]
    return body["result"]["isError"], (content if body["result"]["isError"] else json.loads(content))


def attach(client, name="claude-code"):
    r, body = mcp(client, "initialize", {"protocolVersion": "2025-06-18", "clientInfo": {"name": name}})
    return r.headers.get("mcp-session-id"), body


# --- run-agent-batch (new scenarios) -------------------------------------------------------------------------------

@scenario("run-agent-batch", "lines alone start a run after the pause set on the board")
def test_run_after_pause(ws):
    agent = make_agent(ws)
    agent.enabled = True
    agent.set_pace(4, 10, by_host=True)
    heard(ws, "a", "b", ago=3)
    assert agent._due() is False
    os.utime(ws / "transcript.md", (time.time() - 5, time.time() - 5))
    assert agent._due() is True


@scenario("run-agent-batch", "lines alone start a run once the batch is full, even while people still talk")
def test_run_on_full_batch(ws):
    agent = make_agent(ws)
    agent.enabled = True
    agent.set_pace(12, 3, by_host=True)
    heard(ws, "a", "b")
    assert agent._due() is False
    heard(ws, "c")
    assert agent._due() is True


@scenario("run-agent-batch", "the run gets the instructions of the meeting type and the project index")
def test_run_type_and_index(project):
    ws = project / "meetings" / "daily"
    arch_meeting.init_workspace(ws, "daily")
    pj.build_index(project, tickets=lambda t, limit=200: [], summarise=lambda b, model="haiku": {})
    settings = pj.read_settings(project)
    agent = make_agent(ws, project=project, settings=settings, sources=pj.sources(project, settings))
    assert "## Daily meeting" in agent.instructions() and "# arch-meeting agent" in agent.instructions()
    prompt = agent._prompt([], [{"t": "00:01", "who": "Them", "text": "x"}])
    assert "Meeting type: daily" in prompt and "# Project index: acme-portal" in prompt
    cmd = agent._command()
    assert cmd[cmd.index("--append-system-prompt") + 1] == agent.instructions()
    assert [cmd[i + 1] for i, a in enumerate(cmd) if a == "--add-dir"] == [str(s) for s in agent.sources]


@scenario("run-agent-batch", "the tracker is open to the run read-only, through the access the settings name")
def test_run_tracker_read_only(project):
    settings = pj.read_settings(project)
    (project / "ws").mkdir()
    agent = make_agent(project / "ws", project=project, settings=settings, sources=pj.sources(project, settings))
    cmd = agent._command()
    start = cmd.index("--allowedTools") + 1
    allowed = cmd[start:next(i for i in range(start, len(cmd)) if cmd[i].startswith("--"))]
    assert "Bash(glab issue view:*)" in allowed and "Bash(glab issue list:*)" in allowed
    assert not any(word in a for a in allowed for word in ("create", "update", "note", "close"))
    assert "--strict-mcp-config" in cmd                      # CLI access: no MCP servers for the run
    assert pj.agent_tools(settings["tracker"])["refused"][:3] == ["glab issue create", "glab issue update",
                                                                   "glab issue note"]
    mcp_tracker = {"kind": "youtrack", "access": "mcp", "mcp_server": "claude.ai YouTrack", "project": "ACP"}
    assert pj.agent_tools(mcp_tracker)["allowed"][0] == "mcp__claude_ai_YouTrack__get_issue"


@scenario("run-agent-batch", "an edit in the project's code or documents is refused; the workspace is the only place the agent writes")
def test_run_project_read_only(project):
    ws = project / "meetings" / "m1"
    ws.mkdir(parents=True)
    rules = arch_meeting.read_only_rules([project], ws)
    assert f"Edit(/{project}/src/**)" in rules and f"Write(/{project}/docs/**)" in rules
    assert f"Edit(/{project}/.arch-meeting-settings.yaml)" in rules
    assert not any(str(ws) in r for r in rules) and not any(r.endswith(f"/{project}/**)") for r in rules)
    outside = arch_meeting.read_only_rules([project], project.parent / "elsewhere")
    assert outside == [f"Edit(/{project}/**)", f"Write(/{project}/**)", f"NotebookEdit(/{project}/**)"]


@scenario("run-agent-batch", "while a session is attached the headless runner does not start")
def test_run_waits_while_attached(ws):
    agent = make_agent(ws)
    agent.enabled = True
    arch_meeting.append_jsonl(ws / "requests.jsonl", {"id": "r-13", "text": "x"})
    agent.attach("claude-code")
    assert agent._due() is False
    agent.detach(None)
    assert [r["id"] for r in agent.pending()] == ["r-13"]
    assert agent._due() is True         # detached: the headless runner takes the request again


# --- set-agent-pace ------------------------------------------------------------------------------------------------

@scenario("set-agent-pace", "the host shortens the pause before lines alone start a run")
def test_pace_route(ws):
    arch_meeting.init_workspace(ws)
    with TestClient(app_for(ws), client=LOCALHOST) as c:
        r = c.post("/control/pace", json={"quiet": 4, "batch": 3}, headers={"datastar-request": "true"})
        assert r.status_code == 200
    st = yaml.safe_load((ws / ".arch-meeting" / "agent.yaml").read_text())
    assert (st["quiet"], st["batch"], st["pace_by_host"]) == (4, 3, True)


@scenario("set-agent-pace", "the pace is kept when the server restarts")
def test_pace_kept(ws):
    agent = make_agent(ws)
    agent.set_pace(4, 3, by_host=True)
    agent.save()
    again = make_agent(ws)
    assert (again.quiet, again.batch) == (4, 3)


@scenario("set-agent-pace", "values outside the range are brought to the nearest limit")
def test_pace_clamped(ws):
    agent = make_agent(ws)
    agent.set_pace(0, 99)
    assert (agent.quiet, agent.batch) == (1, 30)


@scenario("set-agent-pace", "the meeting type brings its default pace")
def test_pace_from_type(ws):
    arch_meeting.init_workspace(ws, "daily")
    agent = make_agent(ws)
    assert (agent.quiet, agent.batch) == (4, 3)
    out = agent.type_pace("demo")
    assert out["from"] == "type default" and (agent.quiet, agent.batch) == (6, 4)


@scenario("set-agent-pace", "a pace the host set is kept when the type changes")
def test_pace_host_wins(ws):
    agent = make_agent(ws)
    agent.set_pace(6, 5, by_host=True)
    assert agent.type_pace("architecture") is None and (agent.quiet, agent.batch) == (6, 5)


# --- show-agent-panel ----------------------------------------------------------------------------------------------

def _page(ws):
    with TestClient(app_for(ws), client=LOCALHOST) as c:
        return c.get("/").text


@scenario("show-agent-panel", "the A key hides the panel; the browser remembers it, so a reload keeps it hidden")
def test_panel_key(ws):
    arch_meeting.init_workspace(ws)
    html = _page(ws)
    assert "localStorage.getItem('am-side') != '0'" in html and "localStorage.setItem('am-side'" in html
    assert "'AaФф'.includes(evt.key)" in html and "$_side = !$_side" in html


@scenario("show-agent-panel", "the key does nothing while a text field has the focus or a diagram is zoomed")
def test_panel_key_ignored_in_fields(ws):
    arch_meeting.init_workspace(ws)
    html = _page(ws)
    assert "!$zoom && !evt.ctrlKey" in html and "['TEXTAREA', 'INPUT', 'SELECT'].includes(evt.target.tagName)" in html


@scenario("show-agent-panel", "the panel shows the pace as a slider for the pause and a field for the lines")
def test_panel_pace(ws):
    arch_meeting.init_workspace(ws)
    agent = make_agent(ws)
    agent.set_pace(4, 3, by_host=True)
    agent.save()
    html = _page(ws)
    assert "quiet: 4, batch: 3" in html
    assert 'type="range" min="1" max="60" data-bind:quiet' in html and 'type="number" min="1" max="30"' in html


# --- give-advice (new scenarios) -----------------------------------------------------------------------------------

@scenario("give-advice", "a gap between what is said and the documents, code or tickets is raised with its evidence")
def test_gap(ws):
    out = arch_meeting.give_advice(ws, {"kind": "gap", "text": "The harvest job is scheduled once a day.",
                                        "evidence": ["deploy/cron.yaml:L14", "ТЗ 4.7"]}, "agent run 3")
    assert out["kind"] == "gap" and out["evidence"] == ["deploy/cron.yaml:L14", "ТЗ 4.7"]
    assert yaml.safe_load((ws / "advice.yaml").read_text())[0]["kind"] == "gap"


@scenario("give-advice", "a gap without evidence is refused")
def test_gap_without_evidence(ws):
    with pytest.raises(DomainError) as e:
        arch_meeting.give_advice(ws, {"kind": "gap", "text": "The code does not allow this."}, "agent")
    assert str(e.value) == "invalid: a gap names at least one file, document or ticket as evidence"


@scenario("give-advice", "an attached session gives advice the same way as a headless run")
def test_advice_from_session(ws):
    arch_meeting.init_workspace(ws)
    with TestClient(app_for(ws), client=LOCALHOST) as c:
        session, _ = attach(c)
        err, out = call(c, session, "give_advice", kind="risk", text="Two teams own the same database.")
    assert not err and out["by"] == f"session {session}"
    assert yaml.safe_load((ws / "advice.yaml").read_text())[0]["text"] == "Two teams own the same database."


@scenario("give-advice", "an unknown kind is refused")
def test_unknown_advice_kind(ws):
    with pytest.raises(DomainError) as e:
        arch_meeting.give_advice(ws, {"kind": "opinion", "text": "x"}, "agent")
    assert str(e.value) == "invalid: kind must be suggestion, risk, question, argument, answer or gap"


# --- follow-transcript (new scenario) ------------------------------------------------------------------------------

@scenario("follow-transcript", "two boards follow the same recording, each from its own cursor")
def test_two_boards(tmp_path):
    boards = []
    for name, since in (("arch", 120), ("feature", 95)):
        w = tmp_path / name
        w.mkdir()
        listener = arch_meeting.Listener(w)
        listener.cursor = since
        boards.append(listener)
    new = boards[1].parse(json.dumps({"n": 96, "who": "them", "start": 12, "text": "Then the export must be in CSV."}))
    boards[1]._save()
    assert new[0]["who"] == "Them" and boards[1].cursor == 96 and boards[0].cursor == 120
    assert yaml.safe_load((tmp_path / "feature" / ".arch-meeting" / "listen.yaml").read_text())["cursor"] == 96
    assert not (tmp_path / "arch" / ".arch-meeting" / "listen.yaml").exists()


# --- choose-meeting-type route, mark route -------------------------------------------------------------------------

def test_type_and_mark_routes(ws):
    arch_meeting.init_workspace(ws)
    with TestClient(app_for(ws), client=LOCALHOST) as c:
        assert c.post("/type/daily", headers={"datastar-request": "true"}).status_code == 200
        assert yaml.safe_load((ws / "board.yaml").read_text())["type"] == "daily"
        item = mt.append_item(ws, "daily", "action-items", {"text": "x"})["item"]
        assert c.post(f"/item/action-items/{item}/done").is_success
        assert "Доручення" in c.get("/").text
    assert yaml.safe_load((ws / "sections" / "action-items.yaml").read_text())[0]["status"] == "done"
    with TestClient(app_for(ws), client=("192.0.2.7", 1)) as c:
        assert c.post(f"/item/action-items/{item}/open").status_code == 403
        assert "forbidden" in c.post("/type/generic", headers={"datastar-request": "true"}).text


# --- attach-session ------------------------------------------------------------------------------------------------

@scenario("attach-session", "an interactive session connects over MCP and takes over the inbox")
def test_attach(ws):
    arch_meeting.init_workspace(ws)
    app = app_for(ws)
    with TestClient(app, client=LOCALHOST) as c:
        session, body = attach(c)
        assert session and body["result"]["serverInfo"]["name"] == "arch-meeting"
        _r, tools = mcp(c, "tools/list", session=session, rid=2)
        assert {t["name"] for t in tools["result"]["tools"]} >= {"inbox_next", "give_advice", "add_section_item",
                                                                  "mark_handled", "board_state", "detach"}
        assert app.state.agent.view()["attached"]["client"] == "claude-code"
        assert yaml.safe_load((ws / ".arch-meeting" / "attached.yaml").read_text())["session"] == session


@scenario("attach-session", "attaching while a headless run works waits for the run to finish")
def test_attach_during_run(ws):
    agent = make_agent(ws)
    agent.running, agent.run_no = True, 10
    agent.attach("codex")
    log = arch_meeting.read_jsonl(ws / "log.jsonl")[-1]["text"]
    assert "headless — paused after run 10" in log


@scenario("attach-session", "a second session is refused while one is attached")
def test_second_session(ws):
    arch_meeting.init_workspace(ws)
    with TestClient(app_for(ws), client=LOCALHOST) as c:
        first, _ = attach(c)
        _session, body = attach(c, "codex")
    assert body["error"]["message"] == f"conflict: session {first} (claude-code) is attached"


@scenario("attach-session", "a connection from another computer is refused")
def test_attach_remote(ws):
    arch_meeting.init_workspace(ws)
    with TestClient(app_for(ws), client=("192.0.2.7", 1)) as c:
        r, _ = mcp(c, "initialize")
    assert r.status_code == 403


# --- take-inbox ----------------------------------------------------------------------------------------------------

@scenario("take-inbox", "the session takes the new lines and requests, with the open tab and the meeting type")
def test_take(ws):
    arch_meeting.init_workspace(ws, "feature")
    app = app_for(ws)
    with TestClient(app, client=LOCALHOST) as c:
        session, _ = attach(c)
        arch_meeting.append_transcript(ws, [{"t": "01:20", "who": "Them", "text": "a"},
                                            {"t": "01:21", "who": "Me", "text": "b"}])
        arch_meeting.append_jsonl(ws / "requests.jsonl", {"id": "r-14", "text": "q", "tab": "decisions"})
        err, out = call(c, session, "inbox_next", wait=0)
    assert not err and out["meeting_type"] == "feature"
    assert [l["text"] for l in out["lines"]] == ["a", "b"]
    assert out["requests"][0]["id"] == "r-14" and out["requests"][0]["context"]["tab"] == "decisions"
    assert app.state.agent.lines == []


@scenario("take-inbox", "with nothing new the call waits up to the given seconds, then returns empty")
def test_take_waits(ws):
    arch_meeting.init_workspace(ws)
    with TestClient(app_for(ws), client=LOCALHOST) as c:
        session, _ = attach(c)
        start = time.time()
        err, out = call(c, session, "inbox_next", wait=1)
    assert not err and out["lines"] == [] and out["requests"] == [] and time.time() - start >= 1


@scenario("take-inbox", "the inbox is taken only by the attached session")
def test_take_other_session(ws):
    arch_meeting.init_workspace(ws)
    with TestClient(app_for(ws), client=LOCALHOST) as c:
        attach(c)
        _r, body = mcp(c, "tools/call", {"name": "inbox_next", "arguments": {}}, "s-999999")
    assert body["error"]["message"].startswith("forbidden")


# --- mark-handled --------------------------------------------------------------------------------------------------

@scenario("mark-handled", "the session marks a request handled after answering it")
def test_mark_handled(ws):
    arch_meeting.init_workspace(ws)
    app = app_for(ws)
    with TestClient(app, client=LOCALHOST) as c:
        session, _ = attach(c)
        arch_meeting.append_jsonl(ws / "requests.jsonl", {"id": "r-14", "text": "q"})
        call(c, session, "inbox_next", wait=0)
        call(c, session, "give_advice", kind="answer", text="a", answers="r-14")
        err, out = call(c, session, "mark_handled", requests=["r-14"])
    assert not err and out == {"type": "request/handled", "requests": ["r-14"], "by": f"session {session}"}
    assert "r-14" in yaml.safe_load((ws / ".arch-meeting" / "agent.yaml").read_text())["done"]


@scenario("mark-handled", "a request that was not taken by the session is refused")
def test_mark_not_taken(ws):
    arch_meeting.init_workspace(ws)
    with TestClient(app_for(ws), client=LOCALHOST) as c:
        session, _ = attach(c)
        err, out = call(c, session, "mark_handled", requests=["r-15"])
    assert err and out == "not-found: not taken by this session: r-15"


# --- detach-session ------------------------------------------------------------------------------------------------

@scenario("detach-session", "the session detaches; requests it took and did not handle go back to the inbox")
def test_detach(ws):
    arch_meeting.init_workspace(ws)
    app = app_for(ws)
    with TestClient(app, client=LOCALHOST) as c:
        session, _ = attach(c)
        for rid in ("r-14", "r-16"):
            arch_meeting.append_jsonl(ws / "requests.jsonl", {"id": rid, "text": "q"})
        call(c, session, "inbox_next", wait=0)
        call(c, session, "mark_handled", requests=["r-14"])
        err, out = call(c, session, "detach")
    assert not err and out["back_in_inbox"] == ["r-16"] and out["headless"] == "resumed"
    assert [r["id"] for r in app.state.agent.pending()] == ["r-16"]


@scenario("detach-session", "a session silent for 10 minutes is detached by the board")
def test_detach_silent(ws):
    agent = arch_meeting.Agent(ws, "sonnet", [], lambda: None, enabled=False, runner=False)
    sid = agent.attach("claude-code")
    agent.attached["last_seen"] = time.time() - 601
    agent.wake.set()
    for _ in range(30):
        if agent.attached is None:
            break
        time.sleep(0.1)
    assert agent.attached is None
    assert f"Сесія {sid}: no calls for 10 min" in arch_meeting.read_jsonl(ws / "log.jsonl")[-1]["text"]


@scenario("detach-session", "the host detaches a session from the agent panel")
def test_detach_by_host(ws):
    arch_meeting.init_workspace(ws)
    app = app_for(ws)
    with TestClient(app, client=LOCALHOST) as c:
        attach(c)
        assert c.post("/control/detach").is_success
    assert app.state.agent.attached is None
    assert "відключено з панелі" in arch_meeting.read_jsonl(ws / "log.jsonl")[-1]["text"]


# --- show-attached-session -----------------------------------------------------------------------------------------

@scenario("show-attached-session", "the agent panel shows who has the inbox and when it last took items")
def test_show_attached(ws):
    arch_meeting.init_workspace(ws)
    with TestClient(app_for(ws), client=LOCALHOST) as c:
        session, _ = attach(c)
        call(c, session, "inbox_next", wait=0)
        html = c.get("/").text
    assert "Підключена сесія <b>claude-code</b> з" in html and "останній виклик" in html and "Відключити" in html


@scenario("show-attached-session", "with no session the headless runner is shown as before")
def test_show_headless(ws):
    arch_meeting.init_workspace(ws)
    html = _page(ws)
    assert "Підключена сесія" not in html and "Нова сесія" in html


# --- export-meeting-summary (new scenarios) ------------------------------------------------------------------------

@scenario("export-meeting-summary", "the export of a daily lists its action items with owner, due date and status")
def test_export_daily(ws):
    arch_meeting.init_workspace(ws, "daily")
    item = mt.append_item(ws, "daily", "action-items", {"text": "Надіслати вимоги", "owner": "Олена",
                                                        "due": "2026-12-11"})["item"]
    mt.mark_item(ws, "action-items", item, "done")
    page, _ = arch_meeting.export_html(ws)
    assert 'id="sec-action-items"' in page and "Олена" in page and "2026-12-11" in page and "виконано" in page
    assert '<table class="xcat">' not in page


@scenario("export-meeting-summary", "every section of the type is exported; dropped items and private advice are left out")
def test_export_demo(ws):
    arch_meeting.init_workspace(ws, "demo")
    mt.append_item(ws, "demo", "defects", {"text": "Кнопка експорту не реагує"})
    dropped = mt.append_item(ws, "demo", "defects", {"text": "Помилково записано"})["item"]
    mt.mark_item(ws, "defects", dropped, "dropped")
    arch_meeting.give_advice(ws, {"kind": "gap", "text": "Приватна порада", "evidence": ["x"]}, "agent")
    page, _ = arch_meeting.export_html(ws)
    assert "Кнопка експорту не реагує" in page
    assert "Помилково записано" not in page and "Приватна порада" not in page


@scenario("export-meeting-summary", "a section can be left out of one export")
def test_export_skip(ws):
    arch_meeting.init_workspace(ws, "feature")
    mt.append_item(ws, "feature", "code-constraints", {"text": "Синхронний експорт", "evidence": ["x.py:L1"]})
    mt.append_item(ws, "feature", "decisions", {"text": "Лише CSV"})
    page, _ = arch_meeting.export_html(ws, skip=["code-constraints"])
    assert "Синхронний експорт" not in page and "Лише CSV" in page


@scenario("run-agent-batch", "a resumed run gets the index path, not the text again, until the index is rebuilt")
def test_index_sent_once_per_session(project):
    ws = project / "meetings" / "m"
    arch_meeting.init_workspace(ws, "feature")
    pj.build_index(project, tickets=lambda t, limit=200: [], summarise=lambda b, model="haiku": {})
    agent = make_agent(ws, project=project, settings=pj.read_settings(project))
    assert "# Project index: acme-portal" in agent._prompt([], [])          # new session: the full index
    agent.session, agent.index_sent, agent.index_pending = "sess-1", agent.index_pending, None
    assert "unchanged since you read it" in agent._prompt([], [])        # resumed: only the path
    import os
    index = project / ".arch-meeting" / "index.md"
    os.utime(index, (index.stat().st_mtime + 10, index.stat().st_mtime + 10))
    assert "# Project index: acme-portal" in agent._prompt([], [])          # rebuilt: sent again
    agent.reset()
    assert agent.index_sent is None



def headless(ws, reply: dict):
    """An agent whose `claude -p` answers with ``reply``."""
    import json
    import sys
    agent = arch_meeting.Agent(ws, "sonnet", [], lambda: None, enabled=True, runner=False)
    agent._command = lambda: [sys.executable, "-c", f"import sys; sys.stdin.read(); print({json.dumps(reply)!r})"]
    return agent


@scenario("run-agent-batch", "a session whose context is full is dropped; the next run starts a new session")
def test_context_full_drops_session(ws):
    arch_meeting.init_workspace(ws, "feature")
    arch_meeting.append_jsonl(ws / "requests.jsonl", {"id": "r-12", "text": "Що з експортом?"})
    agent = headless(ws, {"type": "result", "is_error": True, "result": "Prompt is too long",
                          "terminal_reason": "blocking_limit", "session_id": "full-1"})
    agent.session = "full-1"
    agent._run()
    assert agent.error == "Prompt is too long" and agent.session is None and agent.index_sent is None
    assert agent.pending() and agent._due()                        # the request waits; a new session at once
    assert "нову сесію" in (ws / "log.jsonl").read_text(encoding="utf-8")


def usage(tokens: int) -> dict:
    return {"input_tokens": 4, "cache_read_input_tokens": tokens - 1004, "cache_creation_input_tokens": 1000,
            "output_tokens": 0, "iterations": [{"input_tokens": 4, "cache_read_input_tokens": tokens - 1004,
                                                "cache_creation_input_tokens": 1000, "output_tokens": 0}]}


@scenario("run-agent-batch", "a session past the context limit is closed after its run, to keep each run cheap")
def test_context_limit_closes_session(ws):
    arch_meeting.init_workspace(ws, "feature")
    arch_meeting.append_jsonl(ws / "requests.jsonl", {"id": "r-12", "text": "Що з експортом?"})
    agent = headless(ws, {"type": "result", "is_error": False, "result": "ок", "session_id": "s-1",
                          "usage": usage(120_000)})
    agent.settings = {"agent": {"max_context_k": 200}}
    agent._run()
    assert agent.session == "s-1" and agent.context == 120_000 and agent.status()["context"] == 120_000
    arch_meeting.append_jsonl(ws / "requests.jsonl", {"id": "r-13", "text": "А імпорт?"})
    agent._command = headless(ws, {"type": "result", "is_error": False, "result": "ок", "session_id": "s-1",
                                   "usage": usage(205_000)})._command
    agent._run()
    assert agent.error is None and agent.session is None and agent.context == 0 and not agent.pending()
    assert "досяг ліміту 200 тис." in (ws / "log.jsonl").read_text(encoding="utf-8")
    assert arch_meeting.context_tokens({"usage": usage(205_000)}) == 205_000
    assert make_agent(ws).max_context() == 300_000                            # the default


@scenario("run-agent-batch", "a new session for a meeting under way is told where the earlier part is")
def test_new_session_mid_meeting(ws):
    arch_meeting.init_workspace(ws, "feature")
    agent = make_agent(ws)
    assert "already under way" not in agent._prompt([], [])                  # the meeting has just begun
    agent.processed = 240
    assert "already under way" in agent._prompt([], []) and "first 240 lines" in agent._prompt([], [])
    agent.session = "s-2"
    assert "already under way" not in agent._prompt([], [])

@scenario("run-agent-batch", "after a failed run the next try waits, longer after each failure in a row")
def test_failed_run_backs_off(ws):
    arch_meeting.init_workspace(ws, "feature")
    arch_meeting.append_jsonl(ws / "requests.jsonl", {"id": "r-12", "text": "Що з експортом?"})
    agent = headless(ws, {"type": "result", "is_error": True, "result": "API Error: 529", "session_id": "s-1"})
    agent._run()
    first = agent.retry_at - time.time()
    assert agent.fails == 1 and 5 < first <= 10 and not agent._due()
    agent._run()
    assert agent.fails == 2 and agent.retry_at - time.time() > first
    agent.run_now = True
    assert agent._due()                                           # the host's "run now" does not wait
    agent._command = headless(ws, {"type": "result", "is_error": False, "result": "ок", "session_id": "s-1"})._command
    agent._run()
    assert agent.fails == 0 and agent.retry_at == 0 and not agent.pending()

# --- diagrams: local includes, PlantUML errors -----------------------------------------------------------------------

@pytest.mark.skipif(not diagrams.renderer("plantuml"), reason="plantuml not installed")
def test_plantuml_include_and_error(ws):
    arch_meeting.init_workspace(ws)
    folder = ws / "variants" / "example"
    (folder / "_style.iuml").write_text("skinparam shadowing false\n", encoding="utf-8")
    (folder / "10-inc.puml").write_text("@startuml\n!include _style.iuml\nA -> B\n@enduml\n", encoding="utf-8")
    (folder / "11-bad.puml").write_text("@startuml\n!include _missing.iuml\nA -> B\n@enduml\n", encoding="utf-8")
    data = arch_meeting.load(ws)
    arch_meeting.render_all(data, ws)
    shown = {d["file"]: d for v in data["variants"] for d in v["diagrams"]}
    assert shown["10-inc.puml"]["ok"] and "!include" in shown["10-inc.puml"]["text"]
    assert not shown["11-bad.puml"]["ok"] and "cannot include _missing.iuml" in shown["11-bad.puml"]["error"]
    assert arch_meeting.check(ws) == 1
