"""Agent providers: Codex next to Claude Code, a second opinion (review 2026-12-14-lanes-provider, batch 4a)."""

import json
import os
import stat
import sys
import time
from pathlib import Path

import pytest
import yaml

import arch_meeting
import grading
import processes as px
import providers as pv
from conftest import scenario
from meeting_types import DomainError

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def both(monkeypatch):
    """Both providers installed, whatever this computer has."""
    monkeypatch.setattr(pv, "installed", lambda p: True)
    monkeypatch.setattr(arch_meeting.shutil, "which", lambda name: f"/usr/bin/{name}")


@pytest.fixture
def codex_home(tmp_path, monkeypatch):
    home = tmp_path / "codex-home"
    monkeypatch.setenv("CODEX_HOME", str(home))
    return home


def agent_yaml(ws) -> dict:
    return yaml.safe_load((ws / ".arch-meeting" / "agent.yaml").read_text(encoding="utf-8")) or {}


def set_agent(ws, **values):
    path = ws / ".arch-meeting" / "agent.yaml"
    path.parent.mkdir(exist_ok=True)
    st = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
    path.write_text(yaml.safe_dump({**(st or {}), **values}, allow_unicode=True), encoding="utf-8")


def ask(ws, rid="r-31", text="Додай чергу між API і складом"):
    arch_meeting.append_jsonl(ws / "requests.jsonl", {"id": rid, "text": text})


def log(ws) -> str:
    return (ws / "log.jsonl").read_text(encoding="utf-8")


def runs(ws) -> list[dict]:
    return arch_meeting.read_jsonl(ws / ".arch-meeting" / "runs.jsonl")


def codex_lines(thread="th-9", answer="Додав чергу", usage=None, error=None) -> str:
    out = [{"type": "thread.started", "thread_id": thread}, {"type": "turn.started"}]
    if error:
        out.append({"type": "turn.failed", "error": {"message": error}})
    else:
        out.append({"type": "item.completed", "item": {"type": "agent_message", "text": answer,
                                                         "phase": "final_answer"}})
        out.append({"type": "turn.completed", "usage": usage or {"input_tokens": 1000, "cached_input_tokens": 0,
                                                                 "output_tokens": 10}})
    return "\n".join(json.dumps(e, ensure_ascii=False) for e in out)


def printing(text: str):
    return lambda: [sys.executable, "-c", f"import sys; sys.stdin.read(); print({text!r})"]


def variant(ws, vid, kind="proposal"):
    folder = ws / "variants" / vid
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "variant.yaml").write_text(f"id: {vid}\ntitle: {vid}\nkind: {kind}\nstatus: draft\n", encoding="utf-8")
    (folder / "10-queue.d2").write_text("# title: Черга\nAPI -> Черга\nЧерга -> Склад\n", encoding="utf-8")
    return folder


# --- choose-agent-provider -------------------------------------------------------------------------------------------

@scenario("choose-agent-provider", "the host switches the meeting to Codex; the run under way finishes with Claude")
def test_switch_during_run(ws, both):
    arch_meeting.init_workspace(ws, "feature")
    ask(ws)
    agent = arch_meeting.Agent(ws, "sonnet", [], lambda: None, enabled=True, runner=False)
    assert agent.provider == "claude"
    reply = {"type": "result", "result": "ok", "session_id": "s-1", "total_cost_usd": 0.1}
    switch = ("import sys, arch_meeting; from pathlib import Path; sys.stdin.read(); "
              f"arch_meeting.choose_provider(Path({str(ws)!r}), 'codex'); print({json.dumps(reply)!r})")
    agent._command = lambda: [sys.executable, "-c", switch]
    agent._run()
    assert agent.error is None and agent.provider == "codex" and agent.session is None
    st = agent_yaml(ws)
    assert st["provider"] == "codex" and st["sessions"] == {"claude": "s-1", "codex": None}
    assert runs(ws)[-1]["provider"] == "claude"
    assert "агент на цій зустрічі: Codex (з наступного запуску)" in log(ws)


@scenario("choose-agent-provider", "a meeting without a choice uses the project's provider, else claude")
def test_project_default(ws):
    arch_meeting.init_workspace(ws, "feature")
    assert arch_meeting.Agent(ws, None, [], lambda: None, runner=False,
                              settings={"agent": {"provider": "codex"}}).provider == "codex"
    assert arch_meeting.Agent(ws, None, [], lambda: None, runner=False).provider == "claude"


@scenario("choose-agent-provider", "serve --provider sets the provider for this meeting")
def test_serve_provider(ws, both):
    arch_meeting.init_workspace(ws, "feature")
    events = arch_meeting.choose_provider(ws, "codex", by="serve", settings={"agent": {"provider": "claude"}})
    assert events == [{"type": "agent/provider-chosen", "provider": "codex", "by": "serve"}]
    assert agent_yaml(ws)["provider"] == "codex"


@scenario("choose-agent-provider", "a provider that is not installed is refused and the meeting keeps its provider")
def test_not_installed(ws, monkeypatch):
    arch_meeting.init_workspace(ws, "feature")
    monkeypatch.setattr(pv, "installed", lambda p: p == "claude")
    with pytest.raises(DomainError) as e:
        arch_meeting.choose_provider(ws, "codex")
    assert str(e.value) == "not-found: Codex (codex) not found"
    assert arch_meeting.Agent(ws, None, [], lambda: None, runner=False).provider == "claude"


@scenario("choose-agent-provider", "an unknown provider is refused")
def test_unknown_provider():
    with pytest.raises(DomainError) as e:
        pv.decide_choose({"provider": "claude", "installed": {"claude": True}}, {"provider": "gemini"})
    assert str(e.value) == "invalid: provider must be claude or codex"


@scenario("choose-agent-provider", "a Codex-only project never runs Claude, whatever the meeting chose before")
def test_codex_only_project(ws, both, monkeypatch):
    arch_meeting.init_workspace(ws, "feature")
    set_agent(ws, provider="claude")
    only = {"agent": {"provider": "codex"}}
    with pytest.raises(DomainError) as e:
        arch_meeting.choose_provider(ws, "claude", settings=only)
    assert str(e.value) == "forbidden: this project allows only Codex (codex) (agent.provider in the project settings)"
    assert arch_meeting.Agent(ws, None, [], lambda: None, runner=False, settings=only).provider == "codex"
    assert pv.reviewer("claude", only) == ("codex", None)
    monkeypatch.setattr(pv, "installed", lambda p: p == "claude")
    with pytest.raises(DomainError) as e:
        arch_meeting.start_agent(ws, "host", settings=only)
    assert str(e.value) == "not-found: Codex (codex) not found"


def test_serve_banner_codex_only(ws):
    arch_meeting.init_workspace(ws, "feature")
    set_agent(ws, provider="claude")
    lines = arch_meeting.serve_banner(ws, {"agent": {"provider": "codex"}}, "sonnet", "http://127.0.0.1:8790/")
    assert lines == ["agent: Codex (codex), model codex default (this project allows only Codex)",
                     "attach a session: codex mcp add arch-meeting --url http://127.0.0.1:8790/mcp"]
    lines = arch_meeting.serve_banner(ws, {}, "sonnet", "http://127.0.0.1:8790/")
    assert lines[0] == "agent: Claude Code (claude), model sonnet" and len(lines) == 3


@scenario("choose-agent-provider", "the provider is chosen only from this computer")
def test_choose_forbidden():
    with pytest.raises(DomainError) as e:
        pv.decide_choose({"installed": {"codex": True}}, {"provider": "codex", "client": "192.0.2.7"})
    assert e.value.category == "forbidden"


# --- run-provider-batch ----------------------------------------------------------------------------------------------

@scenario("run-provider-batch", "a Codex run works in the workspace with the same inbox, instructions and check")
def test_codex_command(ws, both):
    arch_meeting.init_workspace(ws, "architecture")
    ask(ws)
    agent = arch_meeting.Agent(ws, "sonnet", [], lambda: None, runner=False, settings={"agent": {"provider": "codex"}})
    cmd = agent._command()
    assert cmd[:3] == ["/usr/bin/codex", "exec", "--json"] and "resume" not in cmd and cmd[-1] == "-"
    assert 'sandbox_mode="workspace-write"' in cmd and 'approval_policy="never"' in cmd
    instructions = next(c for c in cmd if c.startswith("developer_instructions="))
    assert "C1 system context and C2 containers by default" in json.loads(instructions.split("=", 1)[1])
    assert "--model" not in cmd                       # Codex's own configured model
    prompt = agent._prompt(agent.pending(), [])
    assert "Додай чергу між API і складом" in prompt and "arch-meeting check ." in prompt


@scenario("run-provider-batch", "a resumed Codex run continues the meeting's Codex session")
def test_codex_resume(ws, both):
    arch_meeting.init_workspace(ws, "feature")
    set_agent(ws, provider="codex", sessions={"codex": "th-9"})
    cmd = arch_meeting.Agent(ws, None, [], lambda: None, runner=False)._command()
    assert cmd[1:4] == ["exec", "resume", "th-9"]


@scenario("run-provider-batch", "each provider keeps its own session; after a switch back the Claude session is told what it missed")
def test_switch_back(ws):
    arch_meeting.init_workspace(ws, "feature")
    arch_meeting.append_transcript(ws, [{"t": "00:00", "who": "Them", "text": f"рядок {i}"} for i in range(1, 264)])
    set_agent(ws, provider="claude", sessions={"claude": "s-5", "codex": "th-9"},
              handled={"claude": 240, "codex": 262}, processed_until=262)
    agent = arch_meeting.Agent(ws, "sonnet", [], lambda: None, runner=False)
    assert agent.session == "s-5" and len(agent.lines) == 1
    prompt = agent._prompt([], agent.lines)
    assert "lines 241–262 were handled by another agent; the board files have the result" in prompt


@scenario("run-provider-batch", "Codex writes only in the workspace; the project and the sources are read-only by its sandbox")
def test_codex_sandbox(ws, both, tmp_path):
    arch_meeting.init_workspace(ws, "feature")
    agent = arch_meeting.Agent(ws, None, [tmp_path / "docs"], lambda: None, runner=False,
                               settings={"agent": {"provider": "codex"}})
    cmd = agent._command()
    assert 'sandbox_mode="workspace-write"' in cmd and "--add-dir" not in cmd
    assert not any("dangerously" in c or "danger-full-access" in c for c in cmd)


@scenario("run-provider-batch", "a Codex run has no network, so the prompt says the tracker is not reachable this way")
def test_codex_no_tracker(project):
    ws = project / "meetings" / "m"
    arch_meeting.init_workspace(ws, "feature")
    settings = {"agent": {"provider": "codex"},
                "tracker": {"kind": "gitlab", "project": "acme/portal", "access": "cli", "cli": "glab"}}
    agent = arch_meeting.Agent(ws, None, [], lambda: None, runner=False, project=project, settings=settings)
    prompt = agent._prompt([], [])
    assert "tracker: not reachable from this agent; use the project index" in prompt and "glab" not in prompt


@scenario("run-provider-batch", "a Codex session whose context window is full is dropped; the next run starts a new one")
def test_codex_context_full(ws, codex_home):
    arch_meeting.init_workspace(ws, "feature")
    ask(ws)
    set_agent(ws, provider="codex", sessions={"codex": "th-9"})
    agent = arch_meeting.Agent(ws, None, [], lambda: None, enabled=True, runner=False)
    agent._command = printing(codex_lines(error="context window exceeded for this model"))
    agent._run()
    assert agent.session is None and agent.fresh and agent.fails == 0 and agent.pending()
    assert agent_yaml(ws)["sessions"]["codex"] is None


@scenario("run-provider-batch", "a Codex run records its tokens; its cost is unknown unless the settings give a price")
def test_codex_tokens(ws, codex_home):
    arch_meeting.init_workspace(ws, "feature")
    rollout = codex_home / "sessions" / "2026" / "12" / "14" / "rollout-2026-12-14T20-00-00-th-9.jsonl"
    rollout.parent.mkdir(parents=True)
    rollout.write_text(json.dumps({"type": "event_msg", "payload": {"type": "token_count", "info": {
        "last_token_usage": {"input_tokens": 15231, "output_tokens": 33}}}}, separators=(",", ":")) + "\n",
        encoding="utf-8")
    set_agent(ws, provider="codex")
    agent = arch_meeting.Agent(ws, None, [], lambda: None, enabled=True, runner=False)
    ask(ws, "r-31")
    agent._command = printing(codex_lines(usage={"input_tokens": 41000, "cached_input_tokens": 30000,
                                                 "output_tokens": 900}))
    agent._run()
    ask(ws, "r-32")
    agent._command = printing(codex_lines(usage={"input_tokens": 52000, "cached_input_tokens": 40000,
                                                 "output_tokens": 1800}))
    agent._run()
    last = runs(ws)[-1]
    assert last["provider"] == "codex" and last["cost_usd"] is None and last["context"] == 15231
    assert last["session_tokens"] == {"input": 52000, "cached": 40000, "output": 1800}
    assert last["tokens"] == {"input": 11000, "cached": 10000, "output": 900}
    assert agent.session == "th-9" and agent.context == 15231


@scenario("run-provider-batch", "a blocked provider is not replaced by the other one; the runner waits and the host decides")
def test_blocked_provider_waits(ws, both):
    arch_meeting.init_workspace(ws, "feature")
    ask(ws, "r-40")
    agent = arch_meeting.Agent(ws, "sonnet", [], lambda: None, enabled=True, runner=False)
    agent._command = printing(json.dumps({"type": "result", "is_error": True, "result": "usage limit reached",
                                          "session_id": "s-1"}))
    for _ in range(3):
        agent._run()
    assert agent.provider == "claude" and agent.fails == 3 and 30 < agent.retry_at - time.time() <= 40
    assert "provider" not in agent_yaml(ws)
    assert "Невдалий запуск підряд: 3 (claude); наступна спроба через 40 с; агента можна перемкнути на панелі" \
        in log(ws)


@scenario("run-provider-batch", "without Codex installed a Codex run fails like a run without Claude Code")
def test_codex_missing(ws, monkeypatch):
    arch_meeting.init_workspace(ws, "feature")
    ask(ws, "r-1")
    set_agent(ws, provider="codex")
    monkeypatch.setattr(arch_meeting.shutil, "which", lambda name: None)
    monkeypatch.setattr(pv, "installed", lambda p: False)
    agent = arch_meeting.Agent(ws, None, [], lambda: None, enabled=True, runner=False)
    agent._step()
    assert agent.error == "Codex (codex) not found" and agent.fails == 1 and agent.pending()
    assert 5 < agent.retry_at - time.time() <= 10


# --- show-agent-usage, show-agent-process ----------------------------------------------------------------------------

@scenario("show-agent-usage", "a meeting with Codex runs shows their tokens next to the known cost")
def test_usage_codex_tokens():
    v = px.usage_view([{"run": 30, "provider": "claude", "cost_usd": 1.40},
                       {"run": 31, "provider": "codex", "tokens": {"input": 52000, "output": 1800}, "cost_usd": None}],
                      2, 0, 300, False)
    assert v["meeting"] == "зустріч: $1.40 + codex 54 тис. токенів"


@scenario("show-agent-process", "the panel names the provider and offers the other one after failures")
def test_process_offers_other():
    snap = {"record": {"pid": 41190, "at": "2026-12-14 14:00:00"}, "alive": True,
            "status": {"state": "waiting", "fails": 3, "next_try_at": "2026-12-14 14:40:10"}}
    v = px.agent_view(snap, provider="claude", offer="Codex")
    assert v["agent"] == "claude · невдалих запусків підряд: 3 · наступна спроба о 14:40:10"
    assert v["provider_switch"] == {"value": "claude", "offer": "Codex"}


# --- ask-second-opinion ----------------------------------------------------------------------------------------------

@scenario("ask-second-opinion", "the host asks the other provider to review the variant that is open")
def test_ask_review(ws, both):
    arch_meeting.init_workspace(ws, "architecture")
    variant(ws, "proposal-queue")
    events = arch_meeting.ask_review(ws, "proposal-queue", "127.0.0.1")
    assert events == [{"type": "review/asked", "review": "rv-1", "variant": "proposal-queue", "provider": "codex",
                       "model": None}]
    line = arch_meeting.read_jsonl(ws / "requests.jsonl")[-1]
    assert line["kind"] == "review" and line["variant"] == "proposal-queue"
    assert arch_meeting.Agent(ws, None, [], lambda: None, runner=False).pending() == []    # not a meeting request


@scenario("ask-second-opinion", "a Codex-only project gets its second opinion from Codex, even with Claude installed")
def test_ask_review_codex_only(ws, both):
    arch_meeting.init_workspace(ws, "architecture")
    variant(ws, "proposal-queue")
    settings = {"agent": {"provider": "codex", "second_opinion": {"codex": "gpt-5-codex"}}}
    events = arch_meeting.ask_review(ws, "proposal-queue", settings=settings)
    assert events[0]["provider"] == "codex" and events[0]["model"] == "gpt-5-codex"


@scenario("ask-second-opinion", "a review of a variant that is not there is refused")
def test_ask_review_missing(ws, both):
    arch_meeting.init_workspace(ws, "architecture")
    with pytest.raises(DomainError) as e:
        arch_meeting.ask_review(ws, "proposal-x")
    assert str(e.value) == "not-found: no variant proposal-x"


@scenario("ask-second-opinion", "a second review of the same variant waits for the first")
def test_ask_review_twice(ws, both):
    arch_meeting.init_workspace(ws, "architecture")
    variant(ws, "proposal-queue")
    arch_meeting.ask_review(ws, "proposal-queue")
    with pytest.raises(DomainError) as e:
        arch_meeting.ask_review(ws, "proposal-queue")
    assert str(e.value) == "conflict: a review of proposal-queue is already under way"


@scenario("ask-second-opinion", "without the other provider the same provider reviews with a stronger model")
def test_review_same_provider(ws, monkeypatch):
    arch_meeting.init_workspace(ws, "architecture")
    variant(ws, "proposal-queue")
    monkeypatch.setattr(pv, "installed", lambda p: p == "claude")
    events = arch_meeting.ask_review(ws, "proposal-queue", settings={"agent": {"model": "opus"}})
    assert (events[0]["provider"], events[0]["model"]) == ("claude", "fable")
    assert pv.review_label("claude", "fable") == "Друга думка (Claude fable)"


@scenario("ask-second-opinion", "the settings name the second-opinion model per provider")
def test_review_model_from_settings(ws, monkeypatch):
    arch_meeting.init_workspace(ws, "architecture")
    variant(ws, "proposal-queue")
    monkeypatch.setattr(pv, "installed", lambda p: p == "claude")
    settings = {"agent": {"second_opinion": {"claude": "opus", "codex": "codex default"}}}
    events = arch_meeting.ask_review(ws, "proposal-queue", settings=settings)
    assert (events[0]["provider"], events[0]["model"]) == ("claude", "opus")


@scenario("ask-second-opinion", "a review is asked only from this computer")
def test_ask_review_forbidden(ws, both):
    arch_meeting.init_workspace(ws, "architecture")
    variant(ws, "proposal-queue")
    with pytest.raises(DomainError) as e:
        arch_meeting.ask_review(ws, "proposal-queue", "192.0.2.7")
    assert e.value.category == "forbidden"


# --- run-second-opinion ----------------------------------------------------------------------------------------------

FINDINGS = {"findings": [{"kind": "risk", "text": "Черга без DLQ: збій споживача губить замовлення"},
                         {"kind": "question", "text": "Хто читає замовлення під час переключення кластера?"}]}


def reviewing(ws, monkeypatch, answer: str, provider="codex"):
    arch_meeting.init_workspace(ws, "architecture")
    variant(ws, "proposal-queue")
    monkeypatch.setattr(pv, "installed", lambda p: provider == "codex" or p == provider)
    arch_meeting.ask_review(ws, "proposal-queue")
    out = codex_lines(answer=answer) if provider == "codex" else json.dumps({"result": answer, "session_id": "x"})
    monkeypatch.setattr(pv, "review_command", lambda who, model, extra="": [sys.executable, "-c",
                                                                  f"import sys; sys.stdin.read(); print({out!r})"])
    agent = arch_meeting.Agent(ws, "sonnet", [], lambda: None, enabled=True, runner=False)
    return agent, agent.reviews()[0]


@scenario("run-second-opinion", "the other provider reads the variant once and its findings become advice about it")
def test_review_writes_advice(ws, monkeypatch):
    agent, r = reviewing(ws, monkeypatch, json.dumps(FINDINGS, ensure_ascii=False))
    event = agent._review(r)
    assert event["type"] == "review/finished" and event["advice"] == 2
    advice = arch_meeting.load(ws)["advice"]
    assert [(a["kind"], a["variant"], a["by"]) for a in advice][:2] == [
        ("question", "proposal-queue", "codex · друга думка"), ("risk", "proposal-queue", "codex · друга думка")]
    assert agent.reviews() == [] and "Друга думка (Codex) про proposal-queue: зауважень 2" in log(ws)


@scenario("run-second-opinion", "the reviewer cannot write; only the runner writes its findings, as advice")
def test_reviewer_read_only(ws, monkeypatch):
    monkeypatch.setattr(pv.shutil, "which", lambda name: f"/usr/bin/{name}")
    claude = pv.review_command("claude", "fable")
    assert claude[claude.index("--allowedTools") + 1:claude.index("--disallowedTools")] == ["Read", "Glob", "Grep"]
    assert {"Write", "Edit", "Bash"} <= set(claude) and "--no-session-persistence" in claude
    codex = pv.review_command("codex", None)
    assert 'sandbox_mode="read-only"' in codex and "--ephemeral" in codex
    agent, r = reviewing(ws, monkeypatch, json.dumps(FINDINGS, ensure_ascii=False))
    before = (ws / "variants" / "proposal-queue" / "variant.yaml").read_text(encoding="utf-8")
    agent._review(r)
    assert (ws / "variants" / "proposal-queue" / "variant.yaml").read_text(encoding="utf-8") == before


@scenario("run-second-opinion", "a review has its own short session and moves neither the meeting's session nor its line cursor")
def test_review_keeps_session(ws, monkeypatch):
    agent, r = reviewing(ws, monkeypatch, json.dumps(FINDINGS, ensure_ascii=False))
    set_agent(ws, sessions={"claude": "s-5"}, processed_until=300)
    agent.refresh()
    agent._review(r)
    st = agent_yaml(ws)
    assert st["sessions"]["claude"] == "s-5" and st["processed_until"] == 300 and agent.session == "s-5"


@scenario("run-second-opinion", "a review runs beside the meeting's runs, not after them")
def test_review_beside_run(ws, monkeypatch):
    agent, r = reviewing(ws, monkeypatch, json.dumps(FINDINGS, ensure_ascii=False))
    agent.running = True                              # run 41 is under way
    assert agent.start_reviews() == [r["id"]]
    for _ in range(100):
        if not agent.reviews():
            break
        time.sleep(0.05)
    assert agent.reviews() == [] and len(arch_meeting.load(ws)["advice"]) == 2


@scenario("run-second-opinion", "a review that gives no readable findings writes nothing and says so in the log")
def test_review_unreadable(ws, monkeypatch):
    agent, r = reviewing(ws, monkeypatch, "not JSON")
    event = agent._review(r)
    assert event["type"] == "review/failed" and event["error"] == "the answer has no findings"
    assert arch_meeting.load(ws)["advice"] == [] and agent.reviews() == []
    assert "Друга думка (Codex) про proposal-queue: відповідь без зауважень у потрібному форматі" in log(ws)


@scenario("run-second-opinion", "at most five findings are written, the reviewer is asked to rank them")
def test_review_at_most_five(ws, monkeypatch):
    nine = {"findings": [{"kind": "risk", "text": f"Ризик {i}"} for i in range(1, 10)]}
    agent, r = reviewing(ws, monkeypatch, "```json\n" + json.dumps(nine, ensure_ascii=False) + "\n```",
                         provider="claude")
    assert agent._review(r)["advice"] == 5
    assert "most important first" in pv.review_prompt(ws, {"id": "proposal-queue", "diagrams": []})


# --- replay-meeting: a token limit for Codex -------------------------------------------------------------------------

FAKE_CODEX = """#!/usr/bin/env python
import json, os, sys
from pathlib import Path
sys.stdin.read()
n = Path(os.environ["FAKE_COUNT"])
k = int(n.read_text()) + 1 if n.exists() else 1
n.write_text(str(k))
print(json.dumps({"type": "thread.started", "thread_id": "th-1"}))
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "ok", "phase": "final_answer"}}))
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": k * 12_000_000, "cached_input_tokens": 0,
                                                      "output_tokens": 0}}))
"""


@scenario("replay-meeting", "a provider that reports no cost stops at the token limit instead")
def test_replay_token_limit(tmp_path, monkeypatch, codex_home):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    exe = bin_dir / "codex"
    exe.write_text(FAKE_CODEX, encoding="utf-8")
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_COUNT", str(tmp_path / "count"))
    f = tmp_path / "fx"
    f.mkdir()
    (f / "transcript.md").write_text("".join(f"[00:0{i}] Them: Рішення {i}\n" for i in range(1, 4)), encoding="utf-8")
    (f / "expect.yaml").write_text(yaml.safe_dump({"type": "feature", "checkpoint_timeout": 30, "checkpoints": [
        {"after_line": 1}, {"after_line": 2}, {"after_line": 3}]}), encoding="utf-8")
    event, fx = grading.start(f, model=None, tmp=tmp_path, provider="codex", max_tokens=20_000_000)
    assert event["provider"] == "codex" and event["max_tokens"] == 20_000_000
    agent = arch_meeting.Agent(Path(event["workspace"]), None, [], lambda: None, enabled=True, runner=True,
                               settings={"agent": {"provider": "codex"}})
    result = grading.replay(event, fx, agent, poll=0.05)
    assert result["stopped"] == "tokens 24.0M are past --max-tokens 20M" and len(result["checkpoints"]) == 1
    assert grading.summary(result)["summary"].endswith("24.0M tokens · stopped: tokens 24.0M are past --max-tokens 20M")
