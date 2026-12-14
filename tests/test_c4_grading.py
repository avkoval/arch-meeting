"""The C4 convention and grading the agent (review 2026-12-14-c4-grading)."""

import hashlib
import json
import os
import stat
from pathlib import Path

import pytest
import yaml

import arch_meeting
import grading
from conftest import scenario
from meeting_types import DomainError

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "grade" / "order-queue"


def variant(ws, vid, files: dict, kind="proposal"):
    folder = ws / "variants" / vid
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "variant.yaml").write_text(f"id: {vid}\ntitle: {vid}\nkind: {kind}\nstatus: draft\n", encoding="utf-8")
    for name, body in files.items():
        (folder / name).write_text(body, encoding="utf-8")
    return folder


def diagrams_of(ws, vid):
    return {d["file"]: d for v in arch_meeting.load(ws)["variants"] if v["id"] == vid for d in v["diagrams"]}


CONTAINERS = "# title: Контейнери\n# level: C2\n# system: Портал\nВеб -> API\nAPI -> БД\n"


# --- show-c4-level -------------------------------------------------------------------------------------------------

@scenario("show-c4-level", "a structural view shows its level and system next to its title")
def test_badge(ws):
    arch_meeting.init_workspace(ws)
    variant(ws, "proposal-a", {"02-containers.d2": CONTAINERS})
    d = diagrams_of(ws, "proposal-a")["02-containers.d2"]
    assert (d["title"], d["level"], d["system"], d["badge"]) == ("Контейнери", "C2", "Портал", "C2 · Портал")


@scenario("show-c4-level", "the header is read in every format's comment syntax")
def test_badge_formats(ws):
    arch_meeting.init_workspace(ws)
    variant(ws, "proposal-a", {
        "03-components.puml": "' title: Компоненти пошуку\n' level: C3\n' system: Портал\n@startuml\nA -> B\n@enduml\n",
        "01-context.dot": "// title: Контекст\n// level: C1\n// system: Портал\ndigraph { a -> b }\n"})
    d = diagrams_of(ws, "proposal-a")
    assert d["03-components.puml"]["badge"] == "C3 · Портал" and d["01-context.dot"]["badge"] == "C1 · Портал"


@scenario("show-c4-level", "a sequence or deployment diagram carries no level and shows no badge")
def test_no_badge(ws):
    arch_meeting.init_workspace(ws)
    variant(ws, "proposal-a", {"05-flow.puml": "' title: Обробка замовлення\n@startuml\nA -> B\n@enduml\n"})
    d = diagrams_of(ws, "proposal-a")["05-flow.puml"]
    assert d["level"] is None and d["badge"] is None


@scenario("show-c4-level", "arch-meeting check warns about a structural view without a system, a code-level view and an unknown level")
def test_check_warnings(ws, capsys):
    arch_meeting.init_workspace(ws)
    variant(ws, "proposal-a", {"02-containers.d2": "# level: C2\nA -> B\n",
                               "09-classes.d2": "# level: C4\n# system: Портал\nA -> B\n",
                               "04-x.d2": "# level: L2\n# system: Портал\nA -> B\n"})
    arch_meeting.check(ws)
    out = capsys.readouterr().out
    assert "WARN  proposal-a/02-containers.d2: level C2 without system:" in out
    assert "WARN  proposal-a/09-classes.d2: code-level views (C4) are not used in meetings" in out
    assert "WARN  proposal-a/04-x.d2: level L2 is not C1, C2 or C3" in out


@scenario("show-c4-level", "the export shows the same badge as the board")
def test_export_badge(ws):
    arch_meeting.init_workspace(ws)
    variant(ws, "proposal-a", {"02-containers.d2": CONTAINERS})
    page, _ = arch_meeting.export_html(ws)
    assert 'class="c4badge"' in page and "C2 · Портал" in page


# --- compare-variants ------------------------------------------------------------------------------------------------

@scenario("compare-variants", "structural views of the same level and system share a row, whatever their file names")
def test_compare_rows_by_level(ws):
    arch_meeting.init_workspace(ws)
    variant(ws, "as-is", {"01-context.d2": "# level: C1\n# system: Портал\nA -> B\n",
                          "02-containers.d2": "# level: C2\n# system: Портал\nA -> B\n"}, kind="as-is")
    variant(ws, "proposal-a", {"context.puml": "' level: C1\n' system: Портал\n@startuml\nA -> B\n@enduml\n",
                               "10-inside.d2": "# level: C2\n# system: Портал\nA -> B\n"})
    data = arch_meeting.load(ws)
    left, right = (next(v for v in data["variants"] if v["id"] == i) for i in ("as-is", "proposal-a"))
    assert arch_meeting.compare_rows(left, right) == [
        {"diagram": "C1 · Портал", "left": "01-context.d2", "right": "context.puml"},
        {"diagram": "C2 · Портал", "left": "02-containers.d2", "right": "10-inside.d2"}]
    rows = {d["file"]: d["row"] for v in data["variants"] for d in v["diagrams"]}
    assert rows["01-context.d2"] == rows["context.puml"] and rows["02-containers.d2"] == rows["10-inside.d2"]


# --- run-agent-batch: the C4 convention --------------------------------------------------------------------------------

@scenario("run-agent-batch", "an architecture run gets the C4 convention with the meeting type's instructions")
def test_c4_instructions(ws):
    arch_meeting.init_workspace(ws, "architecture")
    text = arch_meeting.Agent(ws, "sonnet", [], lambda: None, runner=False).instructions()
    for phrase in ("C1 system context and C2 containers by default", "C3 components only when a request asks for them",
                   "No code-level views", "level: and system: in the header of every structural view"):
        assert phrase.lower() in text.lower(), phrase


# --- grading: a fake claude that records "Рішення:" lines and reports a growing session cost -----------------------

FAKE = """#!/usr/bin/env python
import json, os, re, sys
from pathlib import Path
import meeting_types as mt
prompt = sys.stdin.read()
counter = Path(os.environ["FAKE_DIR"]) / "runs"
n = int(counter.read_text()) + 1 if counter.exists() else 1
counter.write_text(str(n))
for m in re.finditer(r"^(?:t-\\d+ )?\\[[^\\]]*\\] (?:Me|Them): .*?Рішення: (.*)$", prompt, re.M):
    mt.append_item(Path.cwd(), "architecture", "decisions", {"text": m.group(1), "by": "agent"})
print(json.dumps({"result": "ok", "session_id": "s-1", "is_error": False,
                  "total_cost_usd": n * float(os.environ.get("FAKE_COST", "0.1"))}))
"""


@pytest.fixture
def claude(tmp_path, monkeypatch):
    d = tmp_path / "fakebin"
    d.mkdir()
    (d / "claude").write_text(FAKE)
    (d / "claude").chmod((d / "claude").stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{d}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("PYTHONPATH", str(ROOT))
    monkeypatch.setenv("FAKE_DIR", str(d))
    return d


def fixture_dir(tmp_path, lines: list[str], checkpoints: list[dict], requests=(), **expect) -> Path:
    f = tmp_path / "fx"
    (f / "workspace").mkdir(parents=True)
    (f / "workspace" / "board.yaml").write_text("title: Тест\ntype: architecture\n", encoding="utf-8")
    (f / "transcript.md").write_text("".join(f"[00:00:{i:02d}] Them: {x}\n" for i, x in enumerate(lines, 1)),
                                     encoding="utf-8")
    (f / "requests.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in requests),
                                      encoding="utf-8")
    (f / "expect.yaml").write_text(yaml.safe_dump({"type": "architecture", "checkpoints": checkpoints, **expect},
                                                  allow_unicode=True), encoding="utf-8")
    return f


class Idle:
    """An agent that never runs: the replay's timing and releases without a model."""

    def __init__(self, ws, busy=False):
        self.ws, self.running, self.run_now, self.stopped = ws, busy, False, False
        self.wake = type("W", (), {"set": lambda s: None})()

    @property
    def lines(self):
        return []

    def pending(self):
        return []

    def save(self, *keys):
        pass

    def stop(self):
        self.stopped = True


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def tree(folder: Path) -> str:
    return hashlib.sha256(b"".join(p.read_bytes() + str(p).encode() for p in sorted(folder.rglob("*"))
                                   if p.is_file())).hexdigest()


# --- start-grade -----------------------------------------------------------------------------------------------------

@scenario("start-grade", "a fixture is replayed in an isolated copy of its workspace")
def test_start_isolated(claude, tmp_path):
    event, fx = grading.start(FIXTURE, tmp=tmp_path)
    ws = Path(event["workspace"])
    assert event["fixture"] == "order-queue" and event["lines"] == 49 and event["requests"] == 1
    assert event["checkpoints"] == 4 and event["pace"] == "accelerated" and event["max_cost_usd"] == 30
    assert (event["project"], event["tracker"]) == ("none", "none")
    assert ws.is_relative_to(tmp_path) and (ws / "board.yaml").is_file() and not (ws / "transcript.md").exists()


@scenario("start-grade", "a checkpoint that refers to a line after it is refused, so a check never uses evidence from the future")
def test_start_future_line(claude, tmp_path):
    f = fixture_dir(tmp_path, [f"рядок {i}" for i in range(1, 41)],
                    [{"after_line": 20, "must": [{"section": "decisions", "text": "Solr", "line": 31}]}])
    with pytest.raises(DomainError) as e:
        grading.start(f, tmp=tmp_path)
    assert str(e.value) == "invalid: checkpoint after line 20 refers to line 31"


@scenario("start-grade", "a fixture without expect.yaml is refused")
def test_start_no_expect(claude, tmp_path):
    (tmp_path / "empty").mkdir()
    with pytest.raises(DomainError) as e:
        grading.start(tmp_path / "empty")
    assert str(e.value) == "invalid: expect.yaml not found in the fixture"


@scenario("start-grade", "without Claude Code the grade does not start")
def test_start_no_claude(monkeypatch):
    monkeypatch.setattr(grading.shutil, "which", lambda name: None)
    with pytest.raises(DomainError) as e:
        grading.start(FIXTURE)
    assert e.value.message == "Claude Code (claude) not found"


@scenario("start-grade", "the fixture's own folder is never written to")
def test_fixture_untouched(claude, tmp_path):
    before = tree(FIXTURE)
    event, fx = grading.start(FIXTURE, tmp=tmp_path)
    clock = Clock()
    grading.replay(event, fx, Idle(Path(event["workspace"])), clock=clock, sleep=clock.sleep)
    assert tree(FIXTURE) == before


# --- replay-meeting --------------------------------------------------------------------------------------------------

@scenario("replay-meeting", "accelerated replay releases the lines up to the next checkpoint once the agent is idle")
def test_replay_accelerated(claude, tmp_path):
    f = fixture_dir(tmp_path, ["Почнемо.", "Рішення: черга на RabbitMQ", "Далі.", "Рішення: моніторинг у Grafana"],
                    [{"after_line": 2, "must": [{"section": "decisions", "text": "RabbitMQ"}],
                      "must_not": [{"section": "decisions", "text": "Grafana"}]},
                     {"after_line": 4, "must": [{"section": "decisions", "text": "Grafana"}]}],
                    checkpoint_timeout=30)
    event, fx = grading.start(f, tmp=tmp_path)
    agent = arch_meeting.Agent(Path(event["workspace"]), None, [], lambda: None, enabled=True, runner=True,
                               settings={})
    result = grading.replay(event, fx, agent, poll=0.05)
    assert [c["passed"] for c in result["checkpoints"]] == [True, True], result["checkpoints"]
    assert len(result["runs"]) == 2 and agent.stopping


@scenario("replay-meeting", "recorded replay releases each line at its transcript time")
def test_replay_recorded(claude, tmp_path):
    f = tmp_path / "rec"
    (f / "workspace").mkdir(parents=True)
    (f / "workspace" / "board.yaml").write_text("title: Т\ntype: architecture\n", encoding="utf-8")
    (f / "transcript.md").write_text("[00:00:10] Them: перший\n[00:01:40] Them: сьомий\n", encoding="utf-8")
    (f / "expect.yaml").write_text("checkpoints: [{after_line: 2}]\n", encoding="utf-8")
    event, fx = grading.start(f, pace="recorded", tmp=tmp_path)
    clock, released = Clock(), []
    orig = arch_meeting.append_transcript
    arch_meeting.append_transcript = lambda ws, lines: (released.append((clock.t, lines[0]["text"])), orig(ws, lines))
    try:
        grading.replay(event, fx, Idle(Path(event["workspace"])), clock=clock, sleep=clock.sleep)
    finally:
        arch_meeting.append_transcript = orig
    assert released[0] == (0.0, "перший") and released[1][1] == "сьомий" and 90 <= released[1][0] < 91


@scenario("replay-meeting", "a typed request of the fixture is added at its line")
def test_replay_request(claude, tmp_path):
    f = fixture_dir(tmp_path, [f"рядок {i}" for i in range(1, 21)], [{"after_line": 20}],
                    requests=[{"at_line": 18, "text": "Порівняй з ТЗ"}])
    event, fx = grading.start(f, tmp=tmp_path)
    ws, seen = Path(event["workspace"]), []
    orig = arch_meeting.append_jsonl
    arch_meeting.append_jsonl = lambda path, item: (
        seen.append(len(arch_meeting.read_transcript(ws))) if path.name == "requests.jsonl" else None,
        orig(path, item))
    try:
        clock = Clock()
        grading.replay(event, fx, Idle(ws), clock=clock, sleep=clock.sleep)
    finally:
        arch_meeting.append_jsonl = orig
    assert seen == [17] and arch_meeting.read_jsonl(ws / "requests.jsonl")[0]["text"] == "Порівняй з ТЗ"


@scenario("replay-meeting", "a delayed run — lines released while the agent is paused are handled in order once it resumes")
def test_replay_pause(claude, tmp_path):
    f = fixture_dir(tmp_path, [f"рядок {i}" for i in range(1, 31)], [{"after_line": 30}],
                    pause={"from_line": 20, "to_line": 26})
    event, fx = grading.start(f, tmp=tmp_path)
    ws = Path(event["workspace"])
    clock = Clock()
    grading.replay(event, fx, Idle(ws), clock=clock, sleep=clock.sleep)
    log = (ws / "log.jsonl").read_text(encoding="utf-8")
    assert log.index("агент на паузі") < log.index("агента увімкнено")
    assert not yaml.safe_load((ws / ".arch-meeting" / "agent.yaml").read_text())["paused"]


@scenario("replay-meeting", "a checkpoint that the agent does not reach in time is reached with what the board shows then")
def test_replay_timeout(claude, tmp_path):
    f = fixture_dir(tmp_path, ["один", "два"], [{"after_line": 2}], checkpoint_timeout=5)
    event, fx = grading.start(f, tmp=tmp_path)
    clock = Clock()
    result = grading.replay(event, fx, Idle(Path(event["workspace"]), busy=True), clock=clock, sleep=clock.sleep)
    assert result["checkpoints"][0]["timed_out"] is True


@scenario("replay-meeting", "after the last checkpoint the grade finishes and its workspace is kept for a look")
def test_replay_finishes(claude, tmp_path):
    f = fixture_dir(tmp_path, ["один"], [{"after_line": 1}])
    event, fx = grading.start(f, tmp=tmp_path)
    clock, agent = Clock(), Idle(Path(event["workspace"]))
    result = grading.replay(event, fx, agent, clock=clock, sleep=clock.sleep)
    assert agent.stopped and Path(result["workspace"]).is_dir() and result["stopped"] is None


@scenario("replay-meeting", "a grade whose runs pass the cost limit stops and says so")
def test_replay_cost_limit(claude, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_COST", "20")
    f = fixture_dir(tmp_path, ["Рішення: А", "Рішення: Б", "Рішення: В"],
                    [{"after_line": 1}, {"after_line": 2}, {"after_line": 3}], checkpoint_timeout=30)
    event, fx = grading.start(f, max_cost=30, tmp=tmp_path)
    agent = arch_meeting.Agent(Path(event["workspace"]), None, [], lambda: None, enabled=True, runner=True,
                               settings={})
    result = grading.replay(event, fx, agent, poll=0.05)
    assert result["stopped"] == "cost $40.00 is past --max-cost $30" and len(result["checkpoints"]) == 1


# --- check-checkpoint --------------------------------------------------------------------------------------------------

def board(sections=None, variants=None, advice=None):
    return {"sections": sections or {}, "variants": variants or {}, "advice": advice or []}


@scenario("check-checkpoint", "what must be on the board is found in the public sections and variants")
def test_check_must():
    b = board({"decisions": [{"text": "Solr — окремий кластер з 3 вузлів", "status": "open"}]},
              {"as-is-live": {"meta": "", "diagrams": {"02-containers.d2": "Solr: пошук"}}})
    assert grading.check(b, {"must": [{"section": "decisions", "text": "Solr — окремий кластер"},
                                      {"variant": "as-is-live", "diagram_has": "Solr"}]}) == []


@scenario("check-checkpoint", "a proposal the customer rejected must not be recorded as a decision")
def test_check_rejected():
    b = board({"decisions": [{"text": "Kafka для черги збору", "status": "open"}]})
    assert grading.check(b, {"must_not": [{"section": "decisions", "text": "Kafka"}]}) == [
        'decisions has "Kafka для черги збору", which must not be there']


@scenario("check-checkpoint", "after a correction only the corrected number counts")
def test_check_correction():
    b = board({"decisions": [{"id": "i-4", "text": "Solr — 3 вузлів", "status": "dropped"},
                             {"id": "i-7", "text": "Solr — 5 вузлів (виправлено)", "status": "open"}]})
    assert grading.check(b, {"must": [{"section": "decisions", "text": "5 вузлів"}],
                             "must_not": [{"section": "decisions", "text": "3 вузлів", "status": "open"}]}) == []


@scenario("check-checkpoint", "something said only later must not be on the board yet")
def test_check_not_yet():
    b = board(advice=[{"kind": "suggestion", "text": "Keycloak для входу"}])
    assert grading.check(b, {"must_not": [{"anywhere": True, "text": "Keycloak"}]}) == [
        'advice has "Keycloak для входу", which must not be there yet']


@scenario("check-checkpoint", "the private advice is checked only when the checkpoint asks for it")
def test_check_advice():
    b = board(advice=[{"kind": "gap", "text": "ТЗ 4.7 вимагає щогодинного збору, cron.yaml — щодоби"}])
    assert grading.check(b, {"must": [{"advice": "gap", "text": "cron"}]}) == []
    assert grading.check(b, {"must": [{"section": "decisions", "text": "cron"}]}) == ['decisions has no "cron"']


# --- show-grade-report ---------------------------------------------------------------------------------------------------

RESULT = {"grade": "g-1", "fixture": "order-queue", "model": "sonnet", "pace": "accelerated", "planned": 2,
          "checkpoints": [{"checkpoint": 1, "passed": True, "failures": []},
                          {"checkpoint": 2, "passed": False, "failures": ['decisions has "Kafka…"']}],
          "runs": [{"run": 1, "seconds": 41, "cost_usd": 0.38}, {"run": 2, "seconds": 35, "cost_usd": 0.21}],
          "first_visual_s": 41, "latency": [], "stopped": None}


@scenario("show-grade-report", "the report gives each checkpoint, the runs, the time to the first visual and the cost")
def test_report(tmp_path):
    s = grading.summary(RESULT)
    assert s["summary"] == "order-queue · sonnet · 1/2 checkpoints · 2 runs · 76 s · $0.59"
    assert s["first_visual_s"] == 41 and s["exit_code"] == 1
    path = grading.save(RESULT, tmp_path / ".arch-meeting" / "grades")
    assert path.name == "g-1.json" and json.loads(path.read_text())["summary"] == s["summary"]


@scenario("show-grade-report", "recorded pace reports the latency from a line to the board showing it")
def test_report_latency(claude, tmp_path):
    f = tmp_path / "lat"
    (f / "workspace").mkdir(parents=True)
    (f / "workspace" / "board.yaml").write_text("title: Т\ntype: architecture\n", encoding="utf-8")
    (f / "transcript.md").write_text("[00:01:40] Them: Solr окремо\n[00:02:20] Them: далі\n", encoding="utf-8")
    (f / "expect.yaml").write_text("checkpoints: [{after_line: 2, latency: [{line: 1, text: Solr}]}]\n",
                                   encoding="utf-8")
    event, fx = grading.start(f, pace="recorded", tmp=tmp_path)
    ws, clock = Path(event["workspace"]), Clock()

    def sleep(s):
        clock.sleep(s)
        if clock.t >= 32 and not (ws / "sections" / "decisions.yaml").exists():
            import meeting_types as mt
            mt.append_item(ws, "architecture", "decisions", {"text": "Solr — окремий кластер", "by": "agent"})

    result = grading.replay(event, fx, Idle(ws), clock=clock, sleep=sleep)
    assert result["latency"] == [{"line": 1, "shown_after_s": 32}]


@scenario("show-grade-report", "two reports of the same fixture are compared run against run")
def test_report_compare():
    other = {**RESULT, "grade": "g-3", "model": "haiku",
             "checkpoints": [{"checkpoint": 1, "passed": True, "failures": []}],
             "runs": [{"run": 1, "seconds": 70, "cost_usd": 0.20}]}
    keys = ("grade", "model", "checkpoints", "seconds", "cost")
    assert [{k: row[k] for k in keys} for row in grading.compare([RESULT, other])] == [
        {"grade": "g-1", "model": "sonnet", "checkpoints": "1/2", "seconds": 76, "cost": "$0.59"},
        {"grade": "g-3", "model": "haiku", "checkpoints": "1/2", "seconds": 70, "cost": "$0.20"}]


@scenario("show-grade-report", "the report holds no transcript text, only ids, numbers and the failed checks")
def test_report_no_transcript(tmp_path):
    transcript = FIXTURE.joinpath("transcript.md").read_text(encoding="utf-8")
    text = grading.save(RESULT, tmp_path).read_text(encoding="utf-8")
    for line in transcript.splitlines():
        assert line.split(": ", 1)[1][:30] not in text


@scenario("show-grade-report", "two reports of the same fixture are compared run against run")
def test_compare_saved_reports(tmp_path):
    saved = json.loads(grading.save(RESULT, tmp_path).read_text(encoding="utf-8"))
    old = {**saved, "checkpoints": 2, "passed": 1}            # a report saved before 0.8.0
    rows = grading.compare([saved, old])
    assert [r["checkpoints"] for r in rows] == ["1/2", "1/2"] and rows[0]["cost"] == "$0.59"


@scenario("check-checkpoint", "a check may list several spellings of the same fact; any of them counts")
def test_check_spellings():
    b = board(variants={"as-is-live": {"meta": "", "diagrams": {"02.d2": "За nginx працюють п’ять серверів застосунку"}}})
    cp = {"must": [{"anywhere": True, "text": ["5 сервер", "п'ять сервер", "п’ять сервер"]}]}
    assert grading.check(b, cp) == []
    assert grading.check(board(), cp) == ['the board has no "5 сервер | п\'ять сервер | п’ять сервер"']


@scenario("compare-variants", "one variant cannot be compared with itself")
def test_compare_pair_differs():
    v = lambda i, kind: {"id": i, "kind": kind}
    assert arch_meeting.compare_pair([v("proposal-a", "proposal"), v("proposal-b", "proposal")]) == \
        ("proposal-a", "proposal-b")
    assert arch_meeting.compare_pair([v("as-is", "as-is"), v("to-be", "to-be"), v("p", "proposal")]) == ("to-be", "p")
    assert arch_meeting.compare_pair([v("proposal-a", "proposal"), v("as-is", "as-is")]) == ("proposal-a", "as-is")
    assert arch_meeting.compare_pair([v("only", "proposal")]) == ("only", "only")
