"""Two lanes: a fast one that draws, a slow one that thinks (review 2026-12-14-lanes-provider, batch 4b)."""

import json
import os
import sys
import time
from pathlib import Path

import pytest
import yaml
from starlette.testclient import TestClient

import arch_meeting
import grading
import lanes as ln
import processes as px
import stage
from conftest import scenario
from meeting_types import DomainError

LOCALHOST = ("127.0.0.1", 50000)
OK = {"type": "result", "result": "ok", "session_id": "s-x", "total_cost_usd": 0.01}


def agent_yaml(ws) -> dict:
    return yaml.safe_load((ws / ".arch-meeting" / "agent.yaml").read_text(encoding="utf-8")) or {}


def set_agent(ws, **values):
    path = ws / ".arch-meeting" / "agent.yaml"
    path.parent.mkdir(exist_ok=True)
    st = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
    path.write_text(yaml.safe_dump({**(st or {}), **values}, allow_unicode=True), encoding="utf-8")


def heard(ws, n, start=1):
    arch_meeting.append_transcript(ws, [{"t": "00:00", "who": "Them", "text": f"рядок {i}"}
                                        for i in range(start, start + n)])


def log(ws) -> str:
    return (ws / "log.jsonl").read_text(encoding="utf-8")


def two(ws, **kw):
    arch_meeting.set_lanes(ws, "two", **kw)
    return {lane: arch_meeting.Agent(ws, "sonnet", [], lambda: None, enabled=True, runner=False, lane=lane)
            for lane in ln.LANES}


def script(body: str, reply: dict | None = None) -> list[str]:
    """A fake CLI run in the lane's copy (its cwd): ``body`` is Python run there, then it answers like Claude Code."""
    return [sys.executable, "-c", "import sys, os, json, time; from pathlib import Path; sys.stdin.read()\n" + body
            + f"\nprint({json.dumps(json.dumps(reply or OK))})"]


LIVE = "# title: Контейнери\n# level: C2\n# system: Склад\nAPI -> Черга\n"


def live(ws):
    folder = ws / "variants" / "as-is-live"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "variant.yaml").write_text("id: as-is-live\ntitle: AS-IS live\nkind: as-is\nstatus: draft\n",
                                         encoding="utf-8")
    (folder / "02-containers.d2").write_text(LIVE, encoding="utf-8")


# --- set-agent-lanes -------------------------------------------------------------------------------------------------

@scenario("set-agent-lanes", "the host turns on two lanes; each gets its model, the draw lane its deadline")
def test_two_lanes_on(ws):
    arch_meeting.init_workspace(ws)
    set_agent(ws, processed_until=180)
    [e] = arch_meeting.set_lanes(ws, "two", "127.0.0.1")
    assert e["draw"] == {"model": "haiku", "deadline_s": 30, "quiet": 4, "batch": 3, "processed_until": 180}
    assert e["think"] == {"model": "opus", "quiet": 20, "batch": 30, "processed_until": 180}
    st = agent_yaml(ws)
    assert st["lanes"]["mode"] == "two" and st["lanes"]["draw"]["model"] == "haiku"
    assert "дві лінії: малює haiku (до 30 с), думає opus" in log(ws)


@scenario("set-agent-lanes", "Codex lanes use the model Codex is configured with, at low and high reasoning effort")
def test_codex_lanes(ws, monkeypatch):
    arch_meeting.init_workspace(ws)
    set_agent(ws, provider="codex")
    [e] = arch_meeting.set_lanes(ws, "two")
    assert (e["draw"]["model"], e["draw"]["effort"]) == (None, "low")
    assert (e["think"]["model"], e["think"]["effort"]) == (None, "high")
    monkeypatch.setattr(arch_meeting.shutil, "which", lambda name: f"/usr/bin/{name}")
    draw = arch_meeting.Agent(ws, "sonnet", [], lambda: None, runner=False, lane="draw")
    cmd = draw._command()
    assert 'model_reasoning_effort="low"' in cmd and "--model" not in cmd and draw.model_name() == "codex default"


@scenario("set-agent-lanes", "the project settings can name the lane models per provider")
def test_lane_models_from_settings(ws):
    arch_meeting.init_workspace(ws)
    settings = {"agent": {"lanes": {"draw": {"claude": "sonnet"}, "think": {"claude": "opus"}}}}
    [e] = arch_meeting.set_lanes(ws, "two", settings=settings)
    assert (e["draw"]["model"], e["think"]["model"]) == ("sonnet", "opus")


@scenario("set-agent-lanes", "back to one lane, the runner continues from the draw lane's cursor and the think lane's backlog is dropped")
def test_back_to_one(ws):
    arch_meeting.init_workspace(ws)
    arch_meeting.set_lanes(ws, "two")
    st = agent_yaml(ws)
    st["lanes"]["draw"]["processed_until"], st["lanes"]["think"]["processed_until"] = 260, 231
    set_agent(ws, lanes=st["lanes"])
    [e] = arch_meeting.set_lanes(ws, "one")
    assert e == {"type": "agent/lanes-set", "lanes": "one", "processed_until": 260, "not_thought_over": "t-232…t-260"}
    assert agent_yaml(ws)["processed_until"] == 260 and agent_yaml(ws)["lanes"]["mode"] == "one"
    assert "одна лінія; не обдумано: t-232…t-260" in log(ws)


@scenario("set-agent-lanes", "a deadline outside 10–120 s is brought to the nearest limit")
def test_deadline_clamped(ws):
    arch_meeting.init_workspace(ws)
    [e] = arch_meeting.set_lanes(ws, "two", deadline_s=5)
    assert e["draw"]["deadline_s"] == 10
    [e] = arch_meeting.set_lanes(ws, "two", deadline_s=500)
    assert e["draw"]["deadline_s"] == 120


@scenario("set-agent-lanes", "lanes are set only from this computer")
def test_lanes_forbidden(ws):
    arch_meeting.init_workspace(ws)
    with pytest.raises(DomainError) as e:
        arch_meeting.set_lanes(ws, "two", "192.0.2.7")
    assert e.value.category == "forbidden"


# --- run-lane-batch --------------------------------------------------------------------------------------------------

@scenario("run-lane-batch", "the draw lane takes the new lines at once and works in its own copy of the workspace")
def test_draw_in_copy(ws, monkeypatch):
    arch_meeting.init_workspace(ws)
    lanes = two(ws)
    heard(ws, 3)
    draw = lanes["draw"]
    assert draw._due()                                          # three lines fill the draw lane's batch
    draw._command = lambda: script("Path('cwd.txt').write_text(os.getcwd())")
    draw._run()
    copy = ln.copy_dir(ws, "draw")
    assert Path((copy / "cwd.txt").read_text()) == copy and (copy / "board.yaml").is_file()
    assert not (ws / "cwd.txt").exists() and draw.processed == 3
    prompt = (ws / ".arch-meeting" / "last-prompt.txt").read_text(encoding="utf-8")
    assert "you draw: as-is-live and section items; advice and new variants are the other lane's" in prompt
    assert f"Workspace (your cwd): {copy}" in prompt and "deadline of 30 s" in prompt
    monkeypatch.setattr(arch_meeting.shutil, "which", lambda name: f"/usr/bin/{name}")
    assert draw._command.__name__ == "<lambda>" and "haiku" in arch_meeting.Agent._command(draw)


@scenario("run-lane-batch", "the think lane runs at its own pace on its own cursor, at the same time as the draw lane")
def test_think_pace(ws):
    arch_meeting.init_workspace(ws)
    heard(ws, 212)
    set_agent(ws, processed_until=212)
    lanes = two(ws)
    st = agent_yaml(ws)
    st["lanes"]["think"]["processed_until"] = 182
    set_agent(ws, lanes=st["lanes"])
    think = lanes["think"]
    think.refresh()
    lanes["draw"].running = True                                # the draw lane works meanwhile
    old = time.time() - 21
    os.utime(ws / "transcript.md", (old, old))
    assert len(think.lines) == 30 and think._due()
    prompt = think._prompt([], think.lines)
    assert "you think: advice, gaps and new proposal variants; do not redraw as-is-live" in prompt
    assert "t-183 " in prompt and "t-212 " in prompt and think.model == "opus"


@scenario("run-lane-batch", "each lane keeps its own session and context limit")
def test_lane_sessions(ws):
    arch_meeting.init_workspace(ws)
    lanes = two(ws)
    heard(ws, 3)
    reply = {**OK, "session_id": "s-d1", "usage": {"input_tokens": 61000}}
    lanes["draw"]._command = lambda: script("", reply)
    lanes["draw"]._run()
    think = lanes["think"]
    think.refresh()
    think.run_now = True
    think._command = lambda: script("", {**OK, "session_id": "s-k1", "usage": {"input_tokens": 305000}})
    think._run()
    st = agent_yaml(ws)["lanes"]
    assert st["draw"]["sessions"]["claude"] == "s-d1" and st["think"]["sessions"]["claude"] is None
    assert think.session is None and think.rolled


@scenario("run-lane-batch", "a typed request goes to the draw lane unless the host marks it for thinking")
def test_requests_by_lane(ws):
    arch_meeting.init_workspace(ws)
    lanes = two(ws)
    arch_meeting.append_jsonl(ws / "requests.jsonl", {"id": "r-50", "text": "Додай Redis між API і базою"})
    arch_meeting.append_jsonl(ws / "requests.jsonl", {"id": "r-51", "text": "Які ризики має ця схема?",
                                                       "lane": "think"})
    assert [r["id"] for r in lanes["draw"].pending()] == ["r-50"]
    assert [r["id"] for r in lanes["think"].pending()] == ["r-51"]
    with TestClient(arch_meeting.make_app(ws, "sonnet", [], False), client=LOCALHOST) as c:
        c.post("/ask", json={"ask": "А чому не Kafka?", "think": True})
    assert arch_meeting.read_jsonl(ws / "requests.jsonl")[-1]["lane"] == "think"


@scenario("run-lane-batch", "a draw run past its deadline is stopped, its edits are discarded and its batch waits, halved")
def test_draw_deadline(ws):
    arch_meeting.init_workspace(ws)
    live(ws)
    lanes = two(ws)
    heard(ws, 6)
    draw = lanes["draw"]
    draw.deadline = 1
    draw._command = lambda: script("Path('variants/as-is-live/02-containers.d2').write_text('half'); time.sleep(5)")
    draw._run()
    assert draw.error == "не вклалась у 1 с" and draw.next_chunk == 3 and draw.processed == 0 and draw.fails == 1
    assert (ws / "variants" / "as-is-live" / "02-containers.d2").read_text(encoding="utf-8") == LIVE
    assert "Швидка лінія не вклалась у 1 с; правки відкинуто, рядки чекають" in log(ws)
    assert arch_meeting.read_jsonl(ln.journal(ws))[-1]["type"] == "lane/edits-discarded"
    draw.retry_at = 0
    draw._command = lambda: script("")
    draw._run()
    assert draw.processed == 3                                   # the halved batch


@scenario("run-lane-batch", "a failed run of one lane does not stop the other")
def test_lanes_independent(ws):
    arch_meeting.init_workspace(ws)
    lanes = two(ws)
    think = lanes["think"]
    think.fails, think.retry_at = 2, time.time() + 40
    heard(ws, 3)
    assert lanes["draw"]._due() and not think._due()


@scenario("run-lane-batch", "with one lane the runner is the one it is today")
def test_one_lane(ws):
    arch_meeting.init_workspace(ws)
    arch_meeting.append_jsonl(ws / "requests.jsonl", {"id": "r-1", "text": "x"})
    main = arch_meeting.Agent(ws, "sonnet", [], lambda: None, enabled=True, runner=False)
    draw = arch_meeting.Agent(ws, "sonnet", [], lambda: None, enabled=True, runner=False, lane="draw")
    assert main._due() and not draw._due() and main.cwd == ws
    arch_meeting.set_lanes(ws, "two")
    main.refresh()
    assert not main._due()                                       # the lanes have it now


# --- publish-lane-edits ----------------------------------------------------------------------------------------------

def edit_copy(ws, lane, files: dict):
    base = ln.sync(ws, lane)
    for rel, text in files.items():
        p = ln.copy_dir(ws, lane) / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return base


@scenario("publish-lane-edits", "the writer moves a finished run's edits into the workspace, file by file")
def test_publish(ws):
    arch_meeting.init_workspace(ws)
    live(ws)
    base = edit_copy(ws, "draw", {"variants/as-is-live/02-containers.d2": LIVE + "Черга -> Склад\n",
                                  "sections/decisions.yaml": "- {id: i-1, text: Черга, status: open}\n"})
    events = ln.publish(ws, "draw", "d-14", base)
    assert events == [{"type": "lane/edits-published", "lane": "draw", "run": "d-14",
                       "files": ["sections/decisions.yaml", "variants/as-is-live/02-containers.d2"]}]
    assert "Черга -> Склад" in (ws / "variants" / "as-is-live" / "02-containers.d2").read_text(encoding="utf-8")
    assert not list(ws.rglob(".*.tmp"))


@scenario("publish-lane-edits", "a file the host changed while the run worked is not overwritten; the batch waits for a fresh copy")
def test_conflict(ws):
    arch_meeting.init_workspace(ws)
    lanes = two(ws)
    heard(ws, 3)
    draw = lanes["draw"]
    host = str(ws / "sections" / "decisions.yaml")
    draw._command = lambda: script(
        "Path('sections/decisions.yaml').write_text('- {id: i-1, text: агент, status: open}\\n')\n"
        f"Path({host!r}).write_text('- {{id: i-3, text: хост, status: dropped}}\\n')")
    draw._run()
    assert "хост" in (ws / "sections" / "decisions.yaml").read_text(encoding="utf-8")
    assert draw.processed == 0 and draw.fails == 0
    assert agent_yaml(ws)["lanes"]["draw"]["run_now"] is True             # again at once, from a fresh copy
    assert arch_meeting.read_jsonl(ln.journal(ws))[-1]["type"] == "lane/edits-conflicted"
    assert "файли змінено, поки працював запуск (sections/decisions.yaml)" in log(ws)


@scenario("publish-lane-edits", "a file outside the lane's part of the board is refused, the rest is published")
def test_refused(ws):
    arch_meeting.init_workspace(ws)
    live(ws)
    base = edit_copy(ws, "draw", {"variants/as-is-live/02-containers.d2": LIVE + "A -> B\n",
                                  "advice.yaml": "- {kind: risk, text: x}\n"})
    events = ln.publish(ws, "draw", "d-19", base)
    assert [e["type"] for e in events] == ["lane/edits-published", "lane/edits-refused"]
    assert events[1]["files"] == ["advice.yaml"] and events[1]["reason"] == "the think lane's part"
    assert (ws / "advice.yaml").read_text(encoding="utf-8") == "[]\n"


@scenario("publish-lane-edits", "the think lane may add a proposal variant and advice, never redraw as-is-live")
def test_think_part(ws):
    arch_meeting.init_workspace(ws)
    live(ws)
    order = (ws / "board.yaml").read_text(encoding="utf-8").replace("order: [example]", "order: [example, proposal-cache]")
    base = edit_copy(ws, "think", {
        "variants/proposal-cache/variant.yaml": "id: proposal-cache\ntitle: Кеш\nkind: proposal\nstatus: draft\n",
        "variants/proposal-cache/10-cache.d2": "API -> Redis\n", "advice.yaml": "- {kind: risk, text: кеш}\n",
        "variants/as-is-live/02-containers.d2": "A -> B\n", "board.yaml": order})
    events = ln.publish(ws, "think", "k-8", base)
    assert events[0]["files"] == ["advice.yaml", "variants/proposal-cache/10-cache.d2",
                                  "variants/proposal-cache/variant.yaml", "board.yaml (order)"]
    assert events[1]["files"] == ["variants/as-is-live/02-containers.d2"] and events[1]["reason"] == "the draw lane's part"
    assert [v["id"] for v in arch_meeting.load(ws)["variants"]] == ["example", "proposal-cache", "as-is-live"]


@scenario("publish-lane-edits", "the edits of a failed or stopped run never reach the workspace")
def test_failed_run_discarded(ws):
    arch_meeting.init_workspace(ws)
    live(ws)
    lanes = two(ws)
    heard(ws, 3)
    draw = lanes["draw"]
    draw._command = lambda: [sys.executable, "-c", "import sys; from pathlib import Path; sys.stdin.read(); "
                             "Path('variants/as-is-live/02-containers.d2').write_text('x'); sys.exit(1)"]
    draw._run()
    assert draw.error and (ws / "variants" / "as-is-live" / "02-containers.d2").read_text(encoding="utf-8") == LIVE
    assert arch_meeting.read_jsonl(ln.journal(ws))[-1]["type"] == "lane/edits-discarded"


# --- show-agent-lanes ------------------------------------------------------------------------------------------------

@scenario("show-agent-lanes", "with two lanes the panel shows each lane, its model, its last run and how far behind it is")
def test_lanes_view():
    rows = ln.lanes_view({"draw": {"model": "haiku", "run": 21, "seconds": 9, "processed_until": 240},
                          "think": {"model": "opus", "run": 9, "running": True, "processed_until": 211}}, 240)
    assert [r["text"] for r in rows] == ["Малює · haiku · запуск d-21 за 9 с · все опрацьовано",
                                         "Думає · opus · запуск k-9 триває · відстає на 29 рядків"]


@scenario("show-agent-lanes", "conflicts and discarded runs are counted per lane")
def test_lanes_counts():
    rows = ln.lanes_view({"draw": {"over_deadline": 1}}, 0,
                         [{"type": "lane/edits-conflicted", "lane": "draw", "run": "d-18"},
                          {"type": "lane/edits-discarded", "lane": "draw", "run": "d-16"}])
    assert (rows[0]["conflicts"], rows[0]["over_deadline"]) == (1, 1)


@scenario("show-agent-lanes", "with one lane the panel stays as it is")
def test_one_lane_panel(ws):
    arch_meeting.init_workspace(ws)
    with TestClient(arch_meeting.make_app(ws, "sonnet", [], False), client=LOCALHOST) as c:
        page = c.get("/").text
        assert "Лінії:" in page and "Малює ·" not in page and "подумати" not in page
        arch_meeting.set_lanes(ws, "two")
        px.write_status(ws, "agent", {"state": "waiting", "lanes": {"draw": {"model": "haiku", "run": 1, "seconds": 7}}})
        c.app.state.bump()
        page = c.get("/").text
        assert "Малює · haiku · запуск d-1 за 7 с" in page and "подумати" in page


# --- publish-stage-revision, start-grade, replay-meeting, show-grade-report ------------------------------------------

@scenario("publish-stage-revision", "with two lanes the stage is published after the writer, while the think lane still runs")
def test_stage_while_think_runs(ws, monkeypatch):
    arch_meeting.init_workspace(ws)
    monkeypatch.setattr(arch_meeting, "render_all", lambda data, ws_: [
        d.update(ok=True, error=None) or arch_meeting.SVG.setdefault(d["key"], "<svg/>")
        for v in data["variants"] for d in v["diagrams"]])
    app = arch_meeting.make_app(ws, "sonnet", [], False)
    old = time.time() - 5
    for p in [*(ws / "variants").rglob("*"), *(ws / "sections").rglob("*")]:
        os.utime(p, (old, old))
    px.write_status(ws, "agent", {"state": "running", "lanes": {"think": {"running": True}}})
    app.state.bump()
    app.state.publish_stage()
    assert stage.latest(ws)[0] == 1


@pytest.fixture
def claude_and_codex(monkeypatch):
    monkeypatch.setattr(grading.shutil, "which", lambda name: f"/usr/bin/{name}")


@scenario("start-grade", "a grade names its provider and lanes, so two grades of the same fixture can be compared")
def test_grade_provider_lanes(tmp_path, claude_and_codex):
    fx = Path(__file__).parent / "fixtures" / "grade" / "order-queue"
    event, _ = grading.start(fx, model=None, tmp=tmp_path, provider="codex", lanes="two")
    assert (event["provider"], event["lanes"], event["max_tokens"]) == ("codex", "two", 20_000_000)
    ws = Path(event["workspace"])
    set_agent(ws, provider="codex")
    [e] = arch_meeting.set_lanes(ws, "two")
    assert (e["draw"]["effort"], e["think"]["effort"]) == ("low", "high")


class Clock:
    def __init__(self):
        self.t = 0.0
        self.hooks = []

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s
        for at, fn in list(self.hooks):
            if self.t >= at:
                fn()
                self.hooks.remove((at, fn))


class Lanes:
    """Two lanes as replay sees them: draw done, think still running until the clock says otherwise."""

    def __init__(self, ws):
        self.ws, self.run_now, self.think, self.stopped = ws, False, True, False
        self.wake = type("W", (), {"set": lambda s: None})()

    @property
    def running(self):
        return self.think

    lines = []

    def pending(self):
        return []

    def save(self, *k):
        pass

    def stop(self):
        self.stopped = True


def fixture(tmp_path, n=3):
    f = tmp_path / "fx"
    f.mkdir()
    (f / "transcript.md").write_text("".join(f"[00:0{i}] Them: рядок {i}\n" for i in range(1, n + 1)), encoding="utf-8")
    (f / "expect.yaml").write_text(yaml.safe_dump({"type": "architecture", "checkpoint_timeout": 300,
                                                   "checkpoints": [{"after_line": n}]}), encoding="utf-8")
    return f


@scenario("replay-meeting", "with two lanes the agent is idle when both lanes and the writer are")
def test_replay_waits_for_think(tmp_path, claude_and_codex):
    event, fx = grading.start(fixture(tmp_path), tmp=tmp_path, lanes="two")
    clock, agent = Clock(), Lanes(Path(event["workspace"]))
    clock.hooks.append((40, lambda: setattr(agent, "think", False)))
    result = grading.replay(event, fx, agent, clock=clock, sleep=clock.sleep)
    assert result["checkpoints"][0]["timed_out"] is False and result["seconds"] >= 40
    s = arch_meeting.LaneSet(Path(event["workspace"]), [], lambda: None, runner=False)
    s.lanes["think"].running = True
    assert s.running and not s.lanes["draw"].running


@scenario("show-grade-report", "the report counts redraws, so a steadier stage can be told from a busier one")
def test_report_redraws(tmp_path, claude_and_codex):
    event, fx = grading.start(fixture(tmp_path), tmp=tmp_path, lanes="two")
    ws = Path(event["workspace"])
    event["models"] = {"draw": "haiku", "think": "opus"}
    clock, agent = Clock(), Lanes(ws)
    d = ws / "variants" / "as-is-live" / "02-containers.d2"

    def draw(text, run):
        d.parent.mkdir(parents=True, exist_ok=True)
        d.write_text(text, encoding="utf-8")
        arch_meeting.append_jsonl(ws / ".arch-meeting" / "runs.jsonl", {"run": run, "lane": "draw", "seconds": 8,
                                                                         "cost_usd": 0.02})
    clock.hooks += [(12, lambda: draw("A\n", "d-1")), (20, lambda: draw("A -> B\n", "d-2")),
                    (30, lambda: draw("A -> B -> C\n", "d-3")),
                    (40, lambda: (arch_meeting.append_jsonl(ws / ".arch-meeting" / "runs.jsonl",
                                                            {"run": "k-1", "lane": "think", "seconds": 30}),
                                  setattr(agent, "think", False)))]
    result = grading.replay(event, fx, agent, clock=clock, sleep=clock.sleep)
    s = grading.summary(result)
    assert result["redraws"] == 2 and result["first_visual_s"] == 12
    assert s["runs_per_lane"] == {"draw": 3, "think": 1} and "two lanes (haiku / opus)" in s["summary"]


@scenario("show-grade-report", "the comparison names provider and lanes, and gives tokens where a cost is unknown")
def test_compare_lanes():
    base = {"fixture": "order-queue", "planned": 4, "checkpoints": [{"passed": True}] * 4}
    g1 = {**base, "grade": "g-1", "provider": "claude", "lanes": "one", "model": "sonnet", "first_visual_s": 30,
          "redraws": 3, "runs": [{"seconds": 114, "cost_usd": 0.51}]}
    g8 = {**base, "grade": "g-8", "provider": "claude", "lanes": "two", "models": {"draw": "haiku", "think": "opus"},
          "first_visual_s": 11, "redraws": 5, "runs": [{"seconds": 140, "cost_usd": 0.92}]}
    g9 = {**base, "grade": "g-9", "provider": "codex", "lanes": "one", "first_visual_s": 41, "redraws": 2,
          "checkpoints": [{"passed": True}] * 3 + [{"passed": False}],
          "runs": [{"seconds": 180, "cost_usd": None, "tokens": {"input": 2_000_000, "output": 100_000}}]}
    rows = grading.compare([g1, g8, g9])
    assert list(rows[0]) == ["grade", "provider", "lanes", "model", "checkpoints", "first visual", "redraws",
                             "seconds", "cost"]
    assert rows[1]["model"] == "haiku / opus" and rows[2]["cost"] == "2.1M tokens" and rows[2]["checkpoints"] == "3/4"


# --- the shared state is never read half-written ----------------------------------------------------------------------

@pytest.mark.parametrize("write", [
    lambda ws: arch_meeting.Agent(ws, None, [], lambda: None, runner=False).save("processed_until"),
    lambda ws: arch_meeting.set_agent_paused(ws, True),
    lambda ws: arch_meeting.set_context_limit(ws, 200),
    lambda ws: arch_meeting.choose_provider(ws, "claude", by="serve"),
    lambda ws: arch_meeting.set_lanes(ws, "two"),
], ids=["save", "pause", "context limit", "provider", "lanes"])
def test_agent_yaml_is_replaced_whole(tmp_path, monkeypatch, write):
    """A reader that opened the file before the write still has the old state in full. Rewriting it in place gave the
    runner an empty state: on 2026-12-22 it sent the agent every old request and the first 60 lines, twice."""
    monkeypatch.setattr(arch_meeting.pv, "installed", lambda p: True)
    arch_meeting.init_workspace(tmp_path)
    set_agent(tmp_path, processed_until=683, done=["r-1"])
    path = tmp_path / ".arch-meeting" / "agent.yaml"
    before = path.read_text(encoding="utf-8")
    inode = path.stat().st_ino
    with path.open(encoding="utf-8") as reader:
        write(tmp_path)
        assert reader.read() == before
    assert path.stat().st_ino != inode
    assert agent_yaml(tmp_path)["done"] == ["r-1"]
