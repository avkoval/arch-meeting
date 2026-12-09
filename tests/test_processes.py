"""Chapter `processes` and the rewritten listening slices (review 2026-12-09): the agent and listening as their own
processes. Real processes run against a fake `claude` and a fake `voice-to-clip` put first on PATH."""

import json
import os
import stat
import time
from pathlib import Path

import pytest
import yaml
from starlette.testclient import TestClient

import arch_meeting
import processes as px
from conftest import scenario
from meeting_types import DomainError

LOCALHOST = ("127.0.0.1", 50000)

FAKE_CLAUDE = """#!/usr/bin/env python
import json, os, sys, time
prompt = sys.stdin.read()
with open(os.environ["FAKE_DIR"] + "/claude-prompts.log", "a") as f:
    f.write(prompt + "\\n=====\\n")
time.sleep(float(os.environ.get("FAKE_CLAUDE_SLEEP", "0")))
print(json.dumps({"result": "готово", "session_id": "sess-1", "is_error": False}))
"""

FAKE_VTC = """#!/usr/bin/env python
import json, os, sys, time
d = os.environ["FAKE_DIR"]
args = sys.argv[1:]
with open(d + "/vtc-calls.log", "a") as f:
    f.write(" ".join(args) + "\\n")
rec = os.path.join(d, "recording")
if args[:1] == ["--meeting"]:
    open(rec, "w").write(os.path.join(d, "rec-new"))
elif args[1:2] == ["status"]:
    print("recording" if os.path.exists(rec) else "idle")
elif args[1:2] == ["path"]:
    print(open(rec).read() if os.path.exists(rec) else "")
elif args[1:2] == ["stop"]:
    os.path.exists(rec) and os.remove(rec)
elif args[1:2] == ["tail"]:
    since = int(args[args.index("--since") + 1])
    lines = []
    if os.path.exists(d + "/lines.jsonl"):
        lines = [json.loads(l) for l in open(d + "/lines.jsonl") if l.strip()]
    new = [l for l in lines if l["n"] > since]
    for l in new:
        print(json.dumps(l, ensure_ascii=False))
    if not new:
        time.sleep(0.3)
"""


@pytest.fixture
def fake(tmp_path, monkeypatch):
    """A folder with fake `claude` and `voice-to-clip` first on PATH; any process left in a workspace is stopped."""
    d = tmp_path / "fake"
    d.mkdir()
    for name, body in (("claude", FAKE_CLAUDE), ("voice-to-clip", FAKE_VTC)):
        (d / name).write_text(body)
        (d / name).chmod((d / name).stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{d}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_DIR", str(d))
    workspaces = []
    yield type("Fake", (), {"dir": d, "workspaces": workspaces,
                            "record": lambda folder="rec-1": (d / "recording").write_text(str(d / folder)),
                            "lines": lambda rows: (d / "lines.jsonl").write_text(
                                "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)),
                            "calls": lambda: (d / "vtc-calls.log").read_text() if (d / "vtc-calls.log").exists() else "",
                            "prompts": lambda: (d / "claude-prompts.log").read_text()
                            if (d / "claude-prompts.log").exists() else ""})
    for w in workspaces:
        for name in px.NAMES:
            try:
                px.terminate(w, name, wait=5)
            except DomainError:
                pass


@pytest.fixture
def mws(ws, fake):
    arch_meeting.init_workspace(ws, "generic")
    fake.workspaces.append(ws)
    return ws


def wait_for(cond, timeout=15.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if cond():
            return True
        time.sleep(0.1)
    raise AssertionError("condition not met in time")


def agent_state(ws) -> dict:
    return yaml.safe_load((ws / ".arch-meeting" / "agent.yaml").read_text()) or {}


def ask(ws, rid, text="q"):
    arch_meeting.append_jsonl(ws / "requests.jsonl", {"id": rid, "at": arch_meeting.now(), "text": text})


def done(ws, rid) -> bool:
    try:
        return rid in (agent_state(ws).get("done") or [])
    except FileNotFoundError:
        return False


# --- start-agent-process -------------------------------------------------------------------------------------------

@scenario("start-agent-process", "the host starts the agent as its own process")
def test_start_agent(mws):
    events = arch_meeting.start_agent(mws, "host")
    assert events[0]["type"] == "agent/process-started" and events[0]["by"] == "host"
    rec = px.read_record(mws, "agent")
    assert rec["pid"] == events[0]["pid"] and px.alive(rec["pid"], "agent")
    wait_for(lambda: px.read_status(mws, "agent").get("state") == "waiting")
    assert px.paths(mws, "agent")["log"].is_file()
    assert "агента запущено" in arch_meeting.read_jsonl(mws / "log.jsonl")[-1]["text"]


@scenario("start-agent-process", "serve starts the agent when none runs, and leaves a running one alone")
def test_serve_starts_agent_once(mws):
    with TestClient(arch_meeting.make_app(mws, "sonnet", [], True), client=LOCALHOST):
        pid = px.read_record(mws, "agent")["pid"]
    assert px.alive(pid, "agent")
    assert arch_meeting.start_agent(mws, "serve") == []
    assert px.read_record(mws, "agent")["pid"] == pid


@scenario("start-agent-process", "an agent started after a pause catches up on what was heard meanwhile")
def test_start_catches_up(mws, monkeypatch):
    arch_meeting.append_transcript(mws, [{"t": f"00:0{i}", "who": "Them", "text": str(i)} for i in range(3)])
    arch_meeting.Agent(mws, None, [], lambda: None, runner=False)          # cursor at line 3: older lines are old
    arch_meeting.append_transcript(mws, [{"t": f"00:1{i}", "who": "Me", "text": str(i)} for i in range(4)])
    monkeypatch.setattr(px, "spawn", lambda *a, **k: {"pid": 4242})
    events = arch_meeting.start_agent(mws, "host")
    assert events[0]["catch_up"] == {"from": 4, "until": 7}


@scenario("start-agent-process", "a second agent for the same workspace is refused")
def test_second_agent(mws):
    pid = arch_meeting.start_agent(mws, "host")[0]["pid"]
    with pytest.raises(DomainError) as e:
        arch_meeting.start_agent(mws, "host")
    assert str(e.value) == f"conflict: the agent already runs (pid {pid})"


@scenario("start-agent-process", "a stale pid file does not block the start")
def test_stale_pid(mws, monkeypatch):
    px.paths(mws, "agent")["pid"].parent.mkdir(exist_ok=True)
    px.paths(mws, "agent")["pid"].write_text(json.dumps({"pid": 2 ** 22 + 7, "at": "2026-12-09 14:00:00"}))
    monkeypatch.setattr(px, "spawn", lambda *a, **k: {"pid": 41302})
    events = arch_meeting.start_agent(mws, "host")
    assert events[0]["replaced_stale"] == 2 ** 22 + 7 and events[0]["pid"] == 41302


@scenario("start-agent-process", "without Claude Code the agent is not started and the panel says what is missing")
def test_start_without_claude(mws, monkeypatch):
    monkeypatch.setattr(arch_meeting.shutil, "which", lambda name: None)
    with pytest.raises(DomainError) as e:
        arch_meeting.start_agent(mws, "host")
    assert e.value.message == "Claude Code (claude) not found" and px.read_record(mws, "agent") is None
    html = TestClient(arch_meeting.make_app(mws, "sonnet", [], True), client=LOCALHOST).get("/").text
    assert "агента не запущено: Claude Code (claude) not found" in html


@scenario("start-agent-process", "the agent is started only from this computer")
def test_start_remote(mws):
    with pytest.raises(DomainError) as e:
        arch_meeting.start_agent(mws, "host", client="192.0.2.7")
    assert e.value.category == "forbidden"
    with TestClient(arch_meeting.make_app(mws, "sonnet", [], False), client=("192.0.2.7", 1)) as c:
        assert c.post("/control/agent-start").status_code == 403


# --- stop-agent-process --------------------------------------------------------------------------------------------

@scenario("stop-agent-process", "the host stops the agent; listening goes on and lines wait in transcript.md")
def test_stop_agent_listening_goes_on(mws, fake):
    fake.record()
    arch_meeting.start_listening(mws, "attach")
    pid = arch_meeting.start_agent(mws, "host")[0]["pid"]
    events = arch_meeting.stop_agent(mws)
    assert events == [{"type": "agent/process-stopped", "pid": pid}] and not px.alive(pid, "agent")
    fake.lines([{"n": 1, "who": "them", "start": 5, "text": "А старі файли?"}])
    wait_for(lambda: "А старі файли?" in (mws / "transcript.md").read_text(encoding="utf-8")
             if (mws / "transcript.md").exists() else False)
    assert px.snapshot(mws, "listen")["alive"]
    assert len(arch_meeting.Agent(mws, None, [], lambda: None, runner=False).lines) == 1


@scenario("stop-agent-process", "a run in progress is stopped and its items go back to the inbox")
def test_stop_during_run(mws, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_SLEEP", "30")
    arch_meeting.start_agent(mws, "host")
    ask(mws, "r-21")
    wait_for(lambda: px.read_status(mws, "agent").get("state") == "running")
    arch_meeting.stop_agent(mws)
    log = arch_meeting.read_jsonl(mws / "log.jsonl")
    assert any(e.get("error") and e["text"] == "the agent was stopped" for e in log)
    assert not done(mws, "r-21")
    assert [r["id"] for r in arch_meeting.Agent(mws, None, [], lambda: None, runner=False).pending()] == ["r-21"]


@scenario("stop-agent-process", "stopping the board does not stop the agent")
def test_board_stop_keeps_agent(mws):
    with TestClient(arch_meeting.make_app(mws, "sonnet", [], True), client=LOCALHOST):
        pid = px.read_record(mws, "agent")["pid"]
    time.sleep(0.5)
    assert px.alive(pid, "agent")


@scenario("stop-agent-process", "stopping when no agent runs is refused")
def test_stop_no_agent(mws):
    with pytest.raises(DomainError) as e:
        arch_meeting.stop_agent(mws)
    assert e.value.category == "not-found"


# --- pause-agent ---------------------------------------------------------------------------------------------------

@scenario("pause-agent", "the host pauses the agent; the process stays and starts no runs, items wait")
def test_pause(mws):
    pid = arch_meeting.start_agent(mws, "host")[0]["pid"]
    assert arch_meeting.set_agent_paused(mws, True) == [{"type": "agent/paused"}]
    assert agent_state(mws)["paused"] is True
    ask(mws, "r-24")
    time.sleep(2)
    assert px.alive(pid, "agent") and not done(mws, "r-24")


@scenario("pause-agent", "a run in progress finishes; the pause applies to the next one")
def test_pause_during_run(mws, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_SLEEP", "2")
    arch_meeting.start_agent(mws, "host")
    ask(mws, "r-24")
    wait_for(lambda: px.read_status(mws, "agent").get("state") == "running")
    arch_meeting.set_agent_paused(mws, True)
    ask(mws, "r-25")
    wait_for(lambda: done(mws, "r-24"))
    time.sleep(1.5)
    assert not done(mws, "r-25")


@scenario("pause-agent", "the host resumes; the lines and requests that waited go to the next run")
def test_resume(mws, fake):
    arch_meeting.start_agent(mws, "host")
    arch_meeting.set_agent_paused(mws, True)
    ask(mws, "r-25")
    arch_meeting.append_transcript(mws, [{"t": "18:17", "who": "Me", "text": "Тоді S3 одразу."}])
    time.sleep(1.5)
    assert not done(mws, "r-25")
    assert arch_meeting.set_agent_paused(mws, False) == [{"type": "agent/resumed"}]
    wait_for(lambda: done(mws, "r-25"))
    assert "[r-25]" in fake.prompts() and "Тоді S3 одразу." in fake.prompts()


@scenario("pause-agent", "the pause holds when the agent process is restarted")
def test_pause_holds(mws):
    arch_meeting.start_agent(mws, "host")
    arch_meeting.set_agent_paused(mws, True)
    arch_meeting.stop_agent(mws)
    arch_meeting.start_agent(mws, "host")
    ask(mws, "r-26")
    time.sleep(1.5)
    assert not done(mws, "r-26")
    with TestClient(arch_meeting.make_app(mws, "sonnet", [], False), client=LOCALHOST) as c:
        assert "на паузі" in c.get("/").text


@scenario("pause-agent", "pausing an agent that is already paused is refused")
def test_pause_twice(mws):
    arch_meeting.set_agent_paused(mws, True)
    with pytest.raises(DomainError) as e:
        arch_meeting.set_agent_paused(mws, True)
    assert str(e.value) == "conflict: the agent is paused already"


# --- show-agent-process --------------------------------------------------------------------------------------------

REC = {"pid": 41190, "at": "2026-12-09 14:00:05"}


@scenario("show-agent-process", "the panel shows the running agent, its last run and what waits for it")
def test_view_running():
    v = px.agent_view({"record": REC, "alive": True, "status": {"state": "waiting", "run": 13,
                                                                "last": "2026-12-09 14:21:40"}},
                      waiting={"requests": 1, "lines": 0})
    assert v["agent"] == "працює з 14:00 · останній запуск 14:21" and v["waiting"] == {"requests": 1, "lines": 0}
    assert v["buttons"] == ["Пауза", "Зупинити агента"]


@scenario("show-agent-process", "a paused agent is shown with what waits and a button to resume")
def test_view_paused():
    v = px.agent_view({"record": REC, "alive": True, "status": {}}, paused=True, waiting={"requests": 1, "lines": 0})
    assert v["agent"] == "на паузі" and v["buttons"] == ["Увімкнути", "Зупинити агента"]


@scenario("show-agent-process", "with the agent stopped the panel counts the lines and requests that wait")
def test_view_stopped(mws):
    arch_meeting.Agent(mws, None, [], lambda: None, runner=False)
    arch_meeting.append_transcript(mws, [{"t": "00:01", "who": "Them", "text": str(i)} for i in range(40)])
    ask(mws, "r-23")
    with TestClient(arch_meeting.make_app(mws, "sonnet", [], False), client=LOCALHOST) as c:
        html = c.get("/").text
    assert "агент не запущено" in html and "чекають: запитів 1, рядків розмови 40" in html
    assert "Запустити агента" in html


@scenario("show-agent-process", "a board started while the agent runs finds it by the pid file and shows its state file")
def test_view_after_board_restart(mws, monkeypatch):
    v = px.agent_view({"record": REC, "alive": True, "status": {"state": "running", "run": 15}})
    assert v["agent"] == "працює з 14:00 · запуск 15 триває" and v["pid"] == 41190
    monkeypatch.setenv("FAKE_CLAUDE_SLEEP", "30")
    pid = arch_meeting.start_agent(mws, "host")[0]["pid"]
    ask(mws, "r-27")
    wait_for(lambda: px.read_status(mws, "agent").get("state") == "running")
    with TestClient(arch_meeting.make_app(mws, "sonnet", [], True), client=LOCALHOST) as c:   # a new board
        html = c.get("/").text
    assert "триває" in html and px.read_record(mws, "agent")["pid"] == pid


@scenario("show-agent-process", "an agent process that died is shown as stopped, with the last line of its log")
def test_view_died():
    v = px.agent_view({"record": REC, "alive": False, "status": {},
                       "log_tail": "Traceback (most recent call last):\n  File \"x.py\", line 1\nKeyError: session"})
    assert v["agent"] == "агент зупинився: KeyError: session" and v["buttons"] == ["Запустити агента"]


# --- start-listening -----------------------------------------------------------------------------------------------

def listen_yaml(ws, **st):
    (ws / ".arch-meeting").mkdir(exist_ok=True)
    (ws / ".arch-meeting" / "listen.yaml").write_text(yaml.safe_dump(st))


@scenario("start-listening", "attach follows the recording that is running, from the line where this workspace stopped")
def test_attach_continues(mws, fake):
    fake.record("2026-12-09_10.00")
    listen_yaml(mws, folder=str(fake.dir / "2026-12-09_10.00"), cursor=180)
    events = arch_meeting.start_listening(mws, "attach")
    assert events[0]["since"] == 181 and events[0]["mode"] == "attach" and px.read_record(mws, "listen")
    wait_for(lambda: "tail --since 180" in fake.calls())


@scenario("start-listening", "attach to a recording new to this workspace starts from its first line; the agent catches up")
def test_attach_new_recording(mws, fake):
    fake.record("2026-12-09_10.00")
    listen_yaml(mws, folder=str(fake.dir / "2026-12-08_15.00"), cursor=412)
    events = arch_meeting.start_listening(mws, "attach")
    assert events[0]["since"] == 1 and events[0]["recording"] == str(fake.dir / "2026-12-09_10.00")
    wait_for(lambda: "tail --since 0" in fake.calls())


@scenario("start-listening", "record starts a new voice-to-clip recording and follows it from its first line")
def test_record(mws, fake):
    events = arch_meeting.start_listening(mws, "record")
    assert "--meeting" in fake.calls() and events[0]["mode"] == "record" and events[0]["since"] == 1
    assert events[0]["recording"] == str(fake.dir / "rec-new")


@scenario("start-listening", "attach with no recording running says how to start one")
def test_attach_no_recording(mws):
    with pytest.raises(DomainError) as e:
        arch_meeting.start_listening(mws, "attach")
    assert str(e.value) == "not-found: no recording; use «Записувати і слухати» or arch-meeting listen WS --record"


@scenario("start-listening", "record while a recording runs is refused; attach to it instead")
def test_record_while_recording(mws, fake):
    fake.record()
    with pytest.raises(DomainError) as e:
        arch_meeting.start_listening(mws, "record")
    assert str(e.value) == "conflict: a recording is running; use --attach"


@scenario("start-listening", "a second listening process for the same workspace is refused")
def test_second_listening(mws, fake):
    fake.record()
    pid = arch_meeting.start_listening(mws, "attach")[0]["pid"]
    with pytest.raises(DomainError) as e:
        arch_meeting.start_listening(mws, "attach")
    assert str(e.value) == f"conflict: listening already runs (pid {pid})"


@scenario("start-listening", "without voice-to-clip the start says what is missing")
def test_listen_without_vtc(mws, monkeypatch):
    monkeypatch.setattr(arch_meeting.shutil, "which", lambda name: None)
    with pytest.raises(DomainError) as e:
        arch_meeting.start_listening(mws, "attach")
    assert e.value.message == "voice-to-clip not found"


@scenario("start-listening", "listening is started only from this computer")
def test_listen_remote(mws):
    with pytest.raises(DomainError) as e:
        arch_meeting.start_listening(mws, "attach", client="192.0.2.7")
    assert e.value.category == "forbidden"


# --- stop-listening ------------------------------------------------------------------------------------------------

@scenario("stop-listening", "the host stops following; the recording goes on and the agent keeps the lines already written")
def test_stop_listening(mws, fake):
    fake.record()
    fake.lines([{"n": 1, "who": "me", "start": 1, "text": "Перший рядок"}])
    pid = arch_meeting.start_listening(mws, "attach")[0]["pid"]
    wait_for(lambda: (mws / "transcript.md").exists())
    events = arch_meeting.stop_listening(mws)
    assert events == [{"type": "listening/stopped", "pid": pid, "last_line": 1, "recording": "kept"}]
    assert "meeting stop" not in fake.calls() and (fake.dir / "recording").exists()
    assert "Перший рядок" in (mws / "transcript.md").read_text(encoding="utf-8")


@scenario("stop-listening", "stop with the recording ends the voice-to-clip recording as well")
def test_stop_listening_and_recording(mws, fake):
    arch_meeting.start_listening(mws, "record")
    events = arch_meeting.stop_listening(mws, stop_recording=True)
    assert events[0]["recording"] == "stopped" and "meeting stop" in fake.calls()
    assert not (fake.dir / "recording").exists()


@scenario("stop-listening", "stopping listening does not stop the agent")
def test_stop_listening_keeps_agent(mws, fake):
    fake.record()
    arch_meeting.start_listening(mws, "attach")
    pid = arch_meeting.start_agent(mws, "host")[0]["pid"]
    arch_meeting.stop_listening(mws)
    assert px.alive(pid, "agent")


@scenario("stop-listening", "stopping when not listening is refused")
def test_stop_not_listening(mws):
    with pytest.raises(DomainError) as e:
        arch_meeting.stop_listening(mws)
    assert e.value.category == "not-found"


# --- show-listening-status -----------------------------------------------------------------------------------------

LREC = {"pid": 41207, "at": "2026-12-09 14:02:10", "mode": "attach"}


@scenario("show-listening-status", "while listening the panel shows the mode, since when and the last line heard")
def test_listening_view_on():
    v = px.listening_view({"record": LREC, "alive": True, "status": {
        "mode": "attach", "recent": [{"t": "12:00", "who": "Them", "text": "And who maintains it?"}]}})
    assert v["listening"] == "слухаю поточний запис з 14:02" and v["last"] == "Them: And who maintains it?"
    assert v["buttons"] == ["Не слухати", "Зупинити запис"]


@scenario("show-listening-status", "when not listening it offers both ways to start")
def test_listening_view_off(mws):
    v = px.listening_view({"record": None, "alive": False, "status": {}})
    assert v["listening"] == "не слухаю" and v["buttons"] == ["Слухати поточний запис", "Записувати і слухати"]
    with TestClient(arch_meeting.make_app(mws, "sonnet", [], False), client=LOCALHOST) as c:
        html = c.get("/").text
    assert "не слухаю" in html and "Слухати поточний запис" in html and "Записувати і слухати" in html


@scenario("show-listening-status", "a board started while listening runs finds it by the pid file and shows its state file")
def test_listening_view_after_board_restart(mws, fake):
    fake.record()
    fake.lines([{"n": 1, "who": "them", "start": 3, "text": "And the old files?"}])
    arch_meeting.start_listening(mws, "attach")
    wait_for(lambda: px.read_status(mws, "listen").get("cursor") == 1)
    with TestClient(arch_meeting.make_app(mws, "sonnet", [], False), client=LOCALHOST) as c:
        html = c.get("/").text
    assert "слухаю поточний запис з" in html and "And the old files?" in html


@scenario("show-listening-status", "a listening process that died is shown as stopped, with the last line of its log")
def test_listening_view_died():
    v = px.listening_view({"record": LREC, "alive": False, "status": {},
                           "log_tail": "listen: pid 41207\nvoice-to-clip: recording stopped"})
    assert v["listening"] == "слухання зупинилося: voice-to-clip: recording stopped"
    assert v["buttons"] == ["Слухати поточний запис", "Записувати і слухати"]


# --- follow-transcript (new scenarios) -----------------------------------------------------------------------------

@scenario("follow-transcript", "the listening process writes the lines to transcript.md and nowhere else; it does not call the agent")
def test_listener_writes_transcript(ws):
    listener = arch_meeting.Listener(ws)
    listener.cursor = 122
    new = listener.receive(json.dumps({"n": 123, "who": "me", "start": 1097, "text": "Then S3 from the start."}))
    assert new == [{"t": "18:17", "who": "Me", "text": "Then S3 from the start."}]
    assert (ws / "transcript.md").read_text(encoding="utf-8") == "[18:17] Me: Then S3 from the start.\n"
    status = px.read_status(ws, "listen")
    assert status["cursor"] == 123 and status["recent"][-1]["text"] == "Then S3 from the start."
    assert not hasattr(listener, "agent")


@scenario("follow-transcript", "listening keeps going while the board is restarted")
def test_listening_survives_board(mws, fake):
    fake.record()
    pid = arch_meeting.start_listening(mws, "attach")[0]["pid"]
    with TestClient(arch_meeting.make_app(mws, "sonnet", [], False), client=LOCALHOST) as c:
        c.get("/")
    fake.lines([{"n": 1, "who": "them", "start": 2, "text": "And the old files?"}])
    wait_for(lambda: (mws / "transcript.md").exists() and "old files" in (mws / "transcript.md").read_text())
    assert px.alive(pid, "listen")


# --- run-agent-batch (new scenarios) -------------------------------------------------------------------------------

@scenario("run-agent-batch", "the agent works without listening, on requests from the board alone")
def test_agent_without_listening(mws, fake):
    arch_meeting.start_agent(mws, "host")
    with TestClient(arch_meeting.make_app(mws, "sonnet", [], False), client=LOCALHOST) as c:
        c.post("/ask", json={"ask": "Порівняй варіанти", "tab": "decisions"}, headers={"datastar-request": "true"})
    rid = arch_meeting.read_jsonl(mws / "requests.jsonl")[-1]["id"]
    wait_for(lambda: done(mws, rid))
    assert "Порівняй варіанти" in fake.prompts() and px.read_record(mws, "listen") is None


@scenario("run-agent-batch", "the agent process takes transcript lines from transcript.md after processed_until")
def test_lines_after_processed_until(mws, fake):
    arch_meeting.append_transcript(mws, [{"t": "00:01", "who": "Them", "text": t} for t in ("a", "b")])
    agent = arch_meeting.Agent(mws, None, [], lambda: None, runner=False)       # processed_until: 2
    arch_meeting.append_transcript(mws, [{"t": "00:02", "who": "Me", "text": t} for t in ("c", "d", "e")])
    assert [l["text"] for l in agent.lines] == ["c", "d", "e"]
    agent._run()
    assert agent_state(mws)["processed_until"] == 5 and agent.lines == []
    prompt = fake.prompts()
    assert "Me: c" in prompt and "Me: e" in prompt and "Them: a" not in prompt
