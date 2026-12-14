"""Agent context limit, retries and run cost (review 2026-12-14-agent-context-cost)."""

import json
import sys
import time

import pytest
import yaml
from starlette.testclient import TestClient

import arch_meeting
import processes as px
import project as pj
from conftest import scenario
from meeting_types import DomainError

LOCALHOST = ("127.0.0.1", 50000)


def headless(ws, reply: dict, **kw):
    """An agent whose `claude -p` answers with ``reply``."""
    agent = arch_meeting.Agent(ws, "sonnet", [], lambda: None, enabled=True, runner=False, **kw)
    agent._command = answering(reply)
    return agent


def answering(reply: dict):
    return lambda: [sys.executable, "-c", f"import sys; sys.stdin.read(); print({json.dumps(reply)!r})"]


def usage(tokens: int) -> dict:
    return {"input_tokens": 4, "cache_read_input_tokens": tokens - 1004, "cache_creation_input_tokens": 1000,
            "output_tokens": 0}


def ask(ws, rid="r-12", text="Що з експортом?"):
    arch_meeting.append_jsonl(ws / "requests.jsonl", {"id": rid, "text": text})


def log(ws) -> str:
    return (ws / "log.jsonl").read_text(encoding="utf-8")


def runs(ws) -> list[dict]:
    return arch_meeting.read_jsonl(ws / ".arch-meeting" / "runs.jsonl")


# --- run-agent-batch: retries and backoff (D1–D3) -------------------------------------------------------------------

@scenario("run-agent-batch", "a new session that is also too long keeps its items waiting and says what is too large")
def test_fresh_session_too_long_waits(project):
    ws = project / "meetings" / "m"
    arch_meeting.init_workspace(ws, "feature")
    pj.build_index(project, tickets=lambda t, limit=200: [], summarise=lambda b, model="haiku": {})
    ask(ws)
    agent = headless(ws, {"type": "result", "is_error": True, "result": "Prompt is too long",
                          "terminal_reason": "blocking_limit", "session_id": "s-new"},
                     project=project, settings=pj.read_settings(project))
    agent._run()                                                   # a new session: no session before the run
    assert agent.session is None and agent.fails == 1 and 5 < agent.retry_at - time.time() <= 10
    assert agent.pending() and not agent._due()                    # the request waits, with backoff
    assert "Новий запит не вміщується: індекс" in log(ws) and "рядків 0, запитів 1" in log(ws)


@scenario("run-agent-batch", "a blocking limit that does not say the prompt is too long waits, and the session is kept")
def test_other_blocking_limit_keeps_session(ws):
    arch_meeting.init_workspace(ws, "feature")
    ask(ws)
    agent = headless(ws, {"type": "result", "is_error": True, "result": "usage limit reached",
                          "terminal_reason": "blocking_limit", "session_id": "s-1"})
    agent.session = "s-1"
    agent._run()
    assert agent.session == "s-1" and agent.fails == 1 and not agent._due()
    assert not arch_meeting.context_full({"terminal_reason": "blocking_limit", "result": "usage limit reached"})


@scenario("run-agent-batch", "without Claude Code the run says what is missing and the next try waits as after a failed run")
def test_missing_claude_backs_off(ws, monkeypatch):
    arch_meeting.init_workspace(ws, "feature")
    ask(ws, "r-1")
    agent = arch_meeting.Agent(ws, "sonnet", [], lambda: None, enabled=True, runner=False)
    monkeypatch.setattr(arch_meeting.shutil, "which", lambda name: None)
    agent._step()
    assert agent.error == "Claude Code (claude) not found" and not agent.running
    assert agent.fails == 1 and 5 < agent.retry_at - time.time() <= 10 and not agent._due()
    assert [r["id"] for r in agent.pending()] == ["r-1"]
    assert "Claude Code (claude) not found" in log(ws) and "наступна спроба через" in log(ws)


# --- run-agent-batch: the meeting's context limit (D5) ---------------------------------------------------------------

@scenario("run-agent-batch", "the context limit the host set for the meeting replaces the project default")
def test_meeting_limit_replaces_default(ws):
    arch_meeting.init_workspace(ws, "feature")
    arch_meeting.set_context_limit(ws, 200)
    ask(ws, "r-18")
    agent = headless(ws, {"type": "result", "is_error": False, "result": "ок", "session_id": "s-1",
                          "usage": usage(214_000)}, settings={"agent": {"max_context_k": 300}})
    agent.session = "s-1"
    agent._run()
    assert agent.error is None and agent.session is None and "досяг ліміту 200 тис." in log(ws)


@scenario("run-agent-batch", "a session already past a lowered limit is not resumed; the next run starts a new one")
def test_lowered_limit_not_resumed(ws):
    arch_meeting.init_workspace(ws, "feature")
    agent = headless(ws, {"type": "result", "is_error": False, "result": "ок", "session_id": "s-6",
                          "usage": usage(20_000)})
    agent.session, agent.context = "s-5", 240_000
    arch_meeting.set_context_limit(ws, 200)
    agent.refresh()
    ask(ws, "r-30")
    seen = []
    command = agent._command
    agent._command = lambda: seen.append(agent.session) or command()
    agent._run()
    assert seen == [None] and agent.session == "s-6"             # the run started without --resume


# --- run-agent-batch: run cost (D6) ----------------------------------------------------------------------------------

def run_with(agent, ws, reply):
    agent._command = answering(reply)
    ask(ws, f"r-{len(runs(ws)) + 40}")
    agent._run()


@scenario("run-agent-batch", "every run records its cost as the growth of the session total")
def test_cost_is_growth_of_session_total(ws):
    arch_meeting.init_workspace(ws, "feature")
    agent = headless(ws, {})
    run_with(agent, ws, {"type": "result", "is_error": False, "result": "ок", "session_id": "s-5",
                         "total_cost_usd": 3.10, "usage": usage(170_000)})
    run_with(agent, ws, {"type": "result", "is_error": False, "result": "ок", "session_id": "s-5",
                         "total_cost_usd": 3.31, "usage": usage(177_900)})
    last = runs(ws)[-1]
    assert last["cost_usd"] == pytest.approx(0.21) and last["session_cost_usd"] == 3.31
    assert last["session"] == "s-5" and last["context"] == 177_900 and last["run"] == 2


@scenario("run-agent-batch", "the first run of a new session counts its whole total")
def test_new_session_counts_whole_total(ws):
    arch_meeting.init_workspace(ws, "feature")
    agent = headless(ws, {})
    run_with(agent, ws, {"type": "result", "is_error": False, "result": "ок", "session_id": "s-5",
                         "total_cost_usd": 3.31})
    run_with(agent, ws, {"type": "result", "is_error": False, "result": "ок", "session_id": "s-6",
                         "total_cost_usd": 0.42})
    assert runs(ws)[-1]["cost_usd"] == pytest.approx(0.42)
    assert px.run_cost(0.30, 3.31) == 0.30                             # a total below the last one seen
    assert px.run_cost(None, 3.31) is None


@scenario("run-agent-batch", "a failed run that reports a cost is counted too")
def test_failed_run_cost_counted(ws):
    arch_meeting.init_workspace(ws, "feature")
    agent = headless(ws, {})
    run_with(agent, ws, {"type": "result", "is_error": False, "result": "ок", "session_id": "s-6",
                         "total_cost_usd": 0.42})
    run_with(agent, ws, {"type": "result", "is_error": True, "result": "API Error: 529", "session_id": "s-6",
                         "total_cost_usd": 0.47})
    last = runs(ws)[-1]
    assert last["cost_usd"] == pytest.approx(0.05) and last["error"] == "API Error: 529"


# --- show-agent-process (D4) -----------------------------------------------------------------------------------------

@scenario("show-agent-process", "after failed runs the panel says how many failed in a row and when the next try starts")
def test_view_next_try():
    v = px.agent_view({"record": {"pid": 41190, "at": "2026-12-14 14:00:05"}, "alive": True,
                       "status": {"state": "waiting", "fails": 3, "next_try_at": "2026-12-14 14:31:40"}})
    assert v["agent"] == "невдалих запусків підряд: 3 · наступна спроба о 14:31:40"
    assert v["buttons"] == ["Обробити розмову зараз", "Пауза", "Зупинити агента"]


def test_status_carries_the_next_try(ws):
    arch_meeting.init_workspace(ws, "feature")
    ask(ws)
    agent = headless(ws, {"type": "result", "is_error": True, "result": "API Error: 529", "session_id": "s-1"})
    agent._run()
    st = agent.status()
    assert st["fails"] == 1 and st["next_try_at"] and st["session"] is True


# --- set-context-limit (D5) ------------------------------------------------------------------------------------------

@scenario("set-context-limit", "the host lowers the context limit for the running meeting")
def test_set_context_limit(project):
    ws = project / "meetings" / "m"
    arch_meeting.init_workspace(ws, "feature")
    settings = project / pj.SETTINGS
    before = settings.read_text(encoding="utf-8")
    events = arch_meeting.set_context_limit(ws, 200)
    assert events == [{"type": "agent/context-limit-set", "limit_k": 200}]
    assert yaml.safe_load((ws / ".arch-meeting" / "agent.yaml").read_text())["context_limit_k"] == 200
    assert settings.read_text(encoding="utf-8") == before
    assert "ліміт контексту на цю зустріч: 200 тис." in log(ws)


@scenario("set-context-limit", "a new meeting starts from the project default, not from the last meeting's slider")
def test_new_meeting_uses_default(tmp_path):
    first, second = tmp_path / "2026-12-14", tmp_path / "2026-12-15"
    arch_meeting.init_workspace(first, "feature")
    arch_meeting.init_workspace(second, "feature")
    arch_meeting.set_context_limit(first, 200)
    settings = {"agent": {"max_context_k": 300}}
    make = lambda w: arch_meeting.Agent(w, "sonnet", [], lambda: None, runner=False, settings=settings)
    assert make(first).limit_k() == 200 and make(second).limit_k() == 300


@scenario("set-context-limit", "values outside the range are brought to the nearest limit")
def test_context_limit_clamped(ws):
    arch_meeting.init_workspace(ws, "feature")
    assert arch_meeting.set_context_limit(ws, 20)[0]["limit_k"] == 100
    assert arch_meeting.set_context_limit(ws, 5000)[0]["limit_k"] == 800
    assert arch_meeting.set_context_limit(ws, 260)[0]["limit_k"] == 250       # to the slider's step
    assert arch_meeting.set_context_limit(ws, 250) == []                      # unchanged: no event
    with pytest.raises(DomainError):
        arch_meeting.set_context_limit(ws, "lots")


@scenario("set-context-limit", "the limit is set only from this computer")
def test_context_limit_local_only(ws):
    arch_meeting.init_workspace(ws, "feature")
    with pytest.raises(DomainError) as e:
        arch_meeting.set_context_limit(ws, 200, client="192.0.2.7")
    assert e.value.category == "forbidden"


def test_context_limit_route(ws):
    arch_meeting.init_workspace(ws, "feature")
    with TestClient(arch_meeting.make_app(ws, "sonnet", [], False), client=LOCALHOST) as c:
        r = c.post("/control/context-limit", json={"ctxk": 450}, headers={"datastar-request": "true"})
        assert r.status_code == 200 and '"ctxk":450' in r.text.replace(" ", "")
        assert 'step="50"' in c.get("/").text and "ctxk: 450" in c.get("/").text


# --- show-agent-usage (D7) -------------------------------------------------------------------------------------------

@scenario("show-agent-usage", "the panel shows the session's context against the limit")
def test_usage_session():
    v = px.usage_view([], 22, 184_000, 300, True)
    assert v["session"] == "сесія: 184 тис. токенів з 300"
    assert v["slider"] == {"value": 300, "from": 100, "to": 800, "step": 50}


@scenario("show-agent-usage", "after the session is closed the panel shows an empty new session")
def test_usage_new_session():
    assert px.usage_view([], 14, 0, 300, False)["session"] == "сесія: нова"


@scenario("show-agent-usage", "the meeting's cost is the sum of the recorded runs")
def test_usage_meeting_cost():
    lines = [{"run": 1, "cost_usd": 1.20}, {"run": 2, "cost_usd": 0.80}, {"run": 3, "cost_usd": 0.05,
                                                                          "error": "exit code 1"}]
    assert px.usage_view(lines, 3, 0, 300, False)["meeting"] == "зустріч: $2.05"
    assert px.usage_view([], 0, 0, 300, False)["meeting"] is None


@scenario("show-agent-usage", "a meeting with runs from before costs were recorded shows a lower bound and how many runs it covers")
def test_usage_partial():
    lines = [{"run": 13, "cost_usd": None}, {"run": 14, "cost_usd": 0.60}, {"run": 15, "cost_usd": 0.40}]
    assert px.usage_view(lines, 15, 0, 300, False)["meeting"] == "зустріч: від $1.00 (2 з 15 запусків)"


@scenario("show-agent-usage", "the context and the cost are on the private panel only, never on the board tabs or the export")
def test_usage_private_only(ws):
    arch_meeting.init_workspace(ws, "feature")
    arch_meeting.append_jsonl(arch_meeting.state_dir(ws) / "runs.jsonl", {"run": 1, "cost_usd": 0.21})
    with TestClient(arch_meeting.make_app(ws, "sonnet", [], False), client=LOCALHOST) as c:
        html = c.get("/").text
    side = html[html.index('id="side"'):] if 'id="side"' in html else html
    assert "зустріч: $0.21" in side
    page, _ = arch_meeting.export_html(ws)
    assert "$0.21" not in page and "сесія:" not in page and "тис. токенів" not in page
