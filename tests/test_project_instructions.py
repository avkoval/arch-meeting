"""Project instructions for the agent and forbidden terms (review 2026-12-22): agent.instructions of the project's
settings reaches every agent call that writes or advises; agent.forbidden_terms makes `arch-meeting check` warn."""

import contextlib
import json
import sys

import pytest

import arch_meeting
import lanes as ln
import project as pj
import providers as pv
from conftest import scenario
from meeting_types import DomainError

RULE = "Сторона виконавця — одна команда: не називати компаній."


def with_agent_settings(project, block: str):
    settings = project / ".arch-meeting-settings.yaml"
    settings.write_text(settings.read_text() + block)


@pytest.fixture
def linked(ws, project, monkeypatch):
    """A workspace linked to a project whose settings name meetings/AGENTS.md; claude and codex 'installed'."""
    (project / "meetings").mkdir()
    (project / "meetings" / "AGENTS.md").write_text(RULE + "\n", encoding="utf-8")
    with_agent_settings(project, "agent:\n  instructions: meetings/AGENTS.md\n")
    arch_meeting.init_workspace(ws, "architecture")
    arch_meeting.board_set(ws, "project", str(project))
    monkeypatch.setattr(arch_meeting.shutil, "which", lambda name: f"/usr/bin/{name}")
    return ws


def agent_for(ws, project, **kw):
    return arch_meeting.Agent(ws, "sonnet", [], lambda: None, enabled=True, runner=False, project=project,
                              settings=pj.read_settings(project), **kw)


def option(cmd, name):
    return cmd[cmd.index(name) + 1]


# --- use-project-instructions --------------------------------------------------------------------------------------

@scenario("use-project-instructions", "a Claude run gets the project instructions after AGENTS.md and the meeting type's instructions")
def test_claude_gets_project_instructions(linked, project):
    text = option(agent_for(linked, project)._command(), "--append-system-prompt")
    assert text.startswith("# arch-meeting agent")
    assert text.index("# agents/architecture.md") < text.index("# Project instructions (meetings/AGENTS.md)") \
        < text.index(RULE)


@scenario("use-project-instructions", "a Codex run gets the same project instructions as its developer instructions")
def test_codex_gets_project_instructions(linked, project):
    agent = agent_for(linked, project)
    agent.provider = "codex"
    dev = next(a for a in agent._command() if a.startswith("developer_instructions="))
    assert "# agents/architecture.md" in dev and "# Project instructions (meetings/AGENTS.md)" in dev and RULE in dev


@scenario("use-project-instructions", "both lanes, the second opinion and prepare get the project instructions too")
def test_lanes_review_prepare(linked, project, monkeypatch):
    lanes = arch_meeting.LaneSet(linked, [], lambda: None, pj.read_settings(project), project, runner=False)
    assert all(RULE in lanes.lanes[lane].instructions() for lane in ln.LANES)
    extra = pj.project_instructions(project, pj.read_settings(project))
    assert option(pv.review_command("claude", None, extra), "--append-system-prompt") == extra
    assert RULE in next(a for a in pv.review_command("codex", None, extra) if a.startswith("developer_instructions="))
    seen = {}                                                # the second opinion passes them to its command
    real = pv.review_command
    monkeypatch.setattr(arch_meeting.pv, "review_command",
                        lambda who, model, extra="": seen.update(extra=extra) or [sys.executable, "-c", "print('{}')"])
    agent = agent_for(linked, project)
    agent._review({"id": "rv-7", "variant": "example", "provider": "claude"})
    assert RULE in seen["extra"]
    monkeypatch.setattr(arch_meeting.pv, "review_command", real)
    (project / ".arch-meeting").mkdir(exist_ok=True)
    (project / ".arch-meeting" / "index.md").write_text("# Project index: acme-portal\n", encoding="utf-8")
    captured = {}
    monkeypatch.setattr(arch_meeting, "run_streaming",
                        lambda cmd, *a, **k: captured.update(cmd=cmd) or ("", "no answer", False))
    with contextlib.suppress(DomainError):                  # the fake run answers nothing: prepare fails, fine
        arch_meeting.prepare_baseline(linked, project, pj.read_settings(project))
    assert RULE in json.dumps(captured["cmd"], ensure_ascii=False)


@scenario("use-project-instructions", "a workspace outside the project folder gets them as well, through its project link")
def test_workspace_outside_project(linked, project):
    assert not linked.is_relative_to(project)
    found = pj.find_project(linked, None, arch_meeting.read_yaml(linked / "board.yaml", {}))
    assert found == project.resolve() and RULE in agent_for(linked, found).instructions()


@scenario("use-project-instructions", "a change to the file reaches the next run without a restart")
def test_edit_reaches_next_run(linked, project):
    agent = agent_for(linked, project)
    assert RULE in agent.instructions()
    (project / "meetings" / "AGENTS.md").write_text("Сторона виконавця — «команда порталу».\n", encoding="utf-8")
    assert "Сторона виконавця — «команда порталу»." in agent.instructions() and RULE not in agent.instructions()


@scenario("use-project-instructions", "a missing instructions file stops the run, the panel says why, the items wait")
def test_missing_file_stops_run(linked, project):
    agent = agent_for(linked, project)
    (project / "meetings" / "AGENTS.md").unlink()
    arch_meeting.append_jsonl(linked / "requests.jsonl", {"id": "r-43", "text": "Що з фронтендом?"})
    agent._step()
    assert agent.error == ("not-found: agent.instructions meetings/AGENTS.md does not exist "
                           "(arch-meeting setup PROJECT --check)")
    assert [r["id"] for r in agent.pending()] == ["r-43"] and agent.fails == 1


@scenario("use-project-instructions", "a meeting without a project, or a project without agent.instructions, runs as before")
def test_without_project_instructions(ws, project):
    arch_meeting.init_workspace(ws, "architecture")
    plain = arch_meeting.Agent(ws, "sonnet", [], lambda: None, runner=False).instructions()
    assert "# agents/architecture.md" in plain and "Project instructions" not in plain
    assert "Project instructions" not in agent_for(ws, project).instructions()       # settings without agent:


# --- check-project-settings ----------------------------------------------------------------------------------------

def settings_check(project):
    return pj.check(project, tickets=lambda tracker: [])


@scenario("check-project-settings", "the project instructions file and the forbidden terms are reported")
def test_check_reports_instructions(project):
    (project / "meetings").mkdir()
    (project / "meetings" / "AGENTS.md").write_text("x" * 2048, encoding="utf-8")
    with_agent_settings(project, "agent:\n  instructions: meetings/AGENTS.md\n  forbidden_terms: [Acme Delivery, "
                                 "Northwind]\n")
    event = settings_check(project)
    assert event["type"] == "settings/checked"
    assert event["agent"] == {"instructions": "meetings/AGENTS.md (2 KB)", "forbidden_terms": 2}


@scenario("check-project-settings", "a missing instructions file is named")
def test_check_missing_instructions(project):
    with_agent_settings(project, "agent:\n  instructions: meetings/AGENTS.md\n")
    event = settings_check(project)
    assert event["type"] == "settings/check-failed"
    assert "agent.instructions: meetings/AGENTS.md does not exist" in event["reason"]


@scenario("check-project-settings", "an instructions file outside the project is refused")
def test_check_outside_project(project):
    with_agent_settings(project, "agent:\n  instructions: ../other/AGENTS.md\n")
    assert "agent.instructions: ../other/AGENTS.md is outside the project" in settings_check(project)["reason"]


@scenario("check-project-settings", "forbidden terms are a list of words")
def test_check_terms_list(project):
    with_agent_settings(project, "agent:\n  forbidden_terms: Northwind\n")
    assert "agent.forbidden_terms must be a list, e.g. [Northwind]" in settings_check(project)["reason"]


# --- warn-forbidden-terms ------------------------------------------------------------------------------------------

@pytest.fixture
def termed(ws, project):
    with_agent_settings(project, "agent:\n  forbidden_terms: [Acme Delivery, Northwind]\n")
    arch_meeting.init_workspace(ws, "architecture")
    arch_meeting.board_set(ws, "project", str(project))
    return ws


def check_lines(ws, capsys):
    code = arch_meeting.check(ws)
    return code, [line for line in capsys.readouterr().out.splitlines() if "not for the customer" in line]


@scenario("warn-forbidden-terms", "arch-meeting check names each forbidden term with the file and line where it stands")
def test_check_names_terms(termed, capsys):
    (termed / "advice.yaml").write_text("".join(f"# {n}\n" for n in range(1, 99))
                                        + "- text: за фронтенд відповідає Northwind, за бекенд — Acme Delivery\n",
                                        encoding="utf-8")
    v = termed / "variants" / "proposal-a"
    v.mkdir(parents=True)
    (v / "variant.yaml").write_text("id: proposal-a\ntitle: Пропозиція A\nkind: proposal\n", encoding="utf-8")
    (v / "02-containers.puml").write_text("@startuml\n" + "' -\n" * 12
                                          + 'rectangle "Портал (Next.js, Northwind)" as web\n@enduml\n',
                                          encoding="utf-8")
    code, lines = check_lines(termed, capsys)
    assert lines == ["WARN  advice.yaml:99: Northwind, Acme Delivery — not for the customer's screen",
                     "WARN  variants/proposal-a/02-containers.puml:14: Northwind — not for the customer's screen"]
    assert code == 0                                         # a warning, not an error


@scenario("warn-forbidden-terms", "case does not matter; the transcript and the requests are not checked")
def test_case_and_private_files(termed, capsys):
    (termed / "sections").mkdir(exist_ok=True)
    (termed / "sections" / "decisions.yaml").write_text("- id: i-1\n  text: x\n- id: i-2\n"
                                                        "  text: Фронтенд веде NORTHWIND\n", encoding="utf-8")
    (termed / "transcript.md").write_text("[10:00] Them: Northwind здасть фронтенд у березні\n", encoding="utf-8")
    arch_meeting.append_jsonl(termed / "requests.jsonl", {"id": "r-1", "text": "Що робить Northwind?"})
    assert check_lines(termed, capsys)[1] == [
        "WARN  sections/decisions.yaml:4: Northwind — not for the customer's screen"]


@scenario("warn-forbidden-terms", "without forbidden terms nothing is checked")
def test_without_terms(ws, project, capsys):
    arch_meeting.init_workspace(ws, "architecture")
    arch_meeting.board_set(ws, "project", str(project))
    (ws / "advice.yaml").write_text("- text: за фронтенд відповідає Northwind\n", encoding="utf-8")
    code, lines = check_lines(ws, capsys)
    assert lines == [] and code == 0


# --- take-inbox (answer to Q2) -------------------------------------------------------------------------------------

@scenario("take-inbox", "the first take of a session carries the project instructions")
def test_first_take_carries_instructions(linked, project):
    agent = agent_for(linked, project)
    sid = agent.attach("claude-code", host="127.0.0.1")
    arch_meeting.append_transcript(linked, [{"t": "10:00", "who": "Them", "text": "Хто веде фронтенд?"}])
    taken = agent.take(sid)
    assert taken["project_instructions"] == f"# Project instructions (meetings/AGENTS.md)\n\n{RULE}\n"
    assert [l["text"] for l in taken["lines"]] == ["Хто веде фронтенд?"]


@scenario("take-inbox", "a later take of the same session does not repeat them")
def test_later_take_does_not_repeat(linked, project):
    agent = agent_for(linked, project)
    sid = agent.attach("claude-code", host="127.0.0.1")
    assert "project_instructions" in agent.take(sid)
    arch_meeting.append_transcript(linked, [{"t": "10:01", "who": "Me", "text": "Бекенд порталу."}])
    assert "project_instructions" not in agent.take(sid)
    agent.detach(sid)
    assert "project_instructions" in agent.take(agent.attach("codex", host="127.0.0.1"))    # a new session: again
