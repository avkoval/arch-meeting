"""Meeting series: a home with its tag list, one dated workspace per meeting, --adopt (review 2026-12-16, step 1)."""

import datetime
from pathlib import Path

import pytest
import yaml

import arch_meeting
import series as sr
from conftest import scenario
from meeting_types import DomainError

AT = datetime.datetime(2026, 12, 16, 10, 0)


def board(ws: Path) -> dict:
    return yaml.safe_load((ws / "board.yaml").read_text(encoding="utf-8"))


@pytest.fixture
def home(tmp_path):
    h = tmp_path / "meetings"
    sr.create_home(h, ["architecture", "lms", "export"])
    return h


# --- create-meetings-home --------------------------------------------------------------------------------------------

@scenario("create-meetings-home", "a meetings home is a folder with the fixed tag list for every series in it")
def test_create_home(tmp_path):
    events = sr.create_home(tmp_path / "meetings", ["architecture", "auth", "export"])
    assert events == [{"type": "home/created", "home": str(tmp_path / "meetings"),
                       "written_to": str(tmp_path / "meetings" / sr.HOME_FILE),
                       "tags": ["architecture", "auth", "export"]}]
    assert sr.home_tags(tmp_path / "meetings") == ["architecture", "auth", "export"]


@scenario("create-meetings-home", "a home inside another home is refused")
def test_home_inside_home(home):
    with pytest.raises(DomainError) as e:
        sr.create_home(home / "lms", [])
    assert e.value.category == "conflict" and f"is inside the meetings home {home}" in str(e.value)


@scenario("create-meetings-home", "a tag is one lower-case word or words joined by hyphens")
def test_tag_format(tmp_path):
    with pytest.raises(DomainError) as e:
        sr.create_home(tmp_path / "meetings", ["Архітектура вимог"])
    assert str(e.value) == ("invalid: a tag is lower-case letters, digits and hyphens "
                            "(e.g. architecture, data-export)")
    sr.create_home(tmp_path / "m2", ["архітектура", "data-export", "c4"])


# --- new-meeting -----------------------------------------------------------------------------------------------------

@scenario("new-meeting", "the first meeting of a new topic creates the series and its first dated workspace")
def test_new_series(home, tmp_path):
    project = tmp_path / "lms-repo"
    project.mkdir()
    events = sr.new_meeting(home / "lms", {"type": "feature", "project": project, "tags": ["lms"]}, at=AT)
    assert [e["type"] for e in events] == ["series/created", "meeting/started", "meeting/type-chosen",
                                           "meeting/project-linked"]
    created, started = events[0], events[1]
    assert created["series"] == "lms" and created["meeting_type"] == "feature" and created["tags"] == ["lms"]
    assert created["language"] == "uk" and created["project"] == str(project)
    ws = home / "lms" / "2026-12-16_10.00"
    assert started["workspace"] == str(ws)
    assert board(ws)["type"] == "feature" and board(ws)["project"] == str(project)
    assert yaml.safe_load((home / "lms" / sr.SERIES_FILE).read_text())["tags"] == ["lms"]


@scenario("new-meeting", "the next meeting of the series takes type, project, language, solo and participants from the previous one")
def test_next_meeting(home, tmp_path):
    project = tmp_path / "acme-cms"
    project.mkdir()
    sr.new_meeting(home / "daily", {"type": "daily", "project": project}, at=AT - datetime.timedelta(days=1))
    prev = home / "daily" / "2026-12-15_10.00"
    arch_meeting.board_set(prev, "participants", [{"name": "Олексій Коваль", "side": "us"},
                                                  {"name": "Яніна", "side": "partner"}])
    (prev / "sections" / "blockers.yaml").write_text("- {id: i-1, text: Старий блокер, status: open}\n")
    events = sr.new_meeting(home / "daily", {}, at=AT)
    started = events[0]
    assert started["type"] == "meeting/started" and started["workspace"] == str(home / "daily" / "2026-12-16_10.00")
    assert started["from_previous"] == ["type", "project", "language", "solo", "participants"]
    assert events[1:] == [{"type": "meeting/type-chosen", "meeting_type": "daily"},
                          {"type": "meeting/project-linked", "project": str(project)}]
    ws = home / "daily" / "2026-12-16_10.00"
    assert board(ws)["participants"][1] == {"name": "Яніна", "side": "partner"}
    assert yaml.safe_load((ws / "sections" / "blockers.yaml").read_text()) == []      # a clean board


@scenario("new-meeting", "an option given on the command line wins over the previous meeting and updates the series")
def test_option_wins(home):
    sr.new_meeting(home / "daily", {"type": "daily"}, at=AT - datetime.timedelta(days=1))
    events = sr.new_meeting(home / "daily", {"language": "en"}, at=AT)
    assert events[0]["language"] == "en" and "language" not in events[0]["from_previous"]
    assert board(home / "daily" / "2026-12-16_10.00")["language"] == "en"
    assert yaml.safe_load((home / "daily" / sr.SERIES_FILE).read_text())["language"] == "en"


@scenario("new-meeting", "two meetings started in the same minute get a suffix")
def test_same_minute(home):
    sr.new_meeting(home / "daily", {"type": "daily"}, at=AT)
    events = sr.new_meeting(home / "daily", {}, at=AT)
    assert events[0]["workspace"] == str(home / "daily" / "2026-12-16_10.00-2")


@scenario("new-meeting", "serve on a series folder opens its latest meeting")
def test_serve_series(home):
    sr.new_meeting(home / "daily", {"type": "daily"}, at=AT - datetime.timedelta(days=1))
    sr.new_meeting(home / "daily", {}, at=AT)
    ws, event = sr.resolve_workspace(home / "daily")
    assert ws == home / "daily" / "2026-12-16_10.00"
    assert event == {"type": "meeting/opened", "workspace": str(ws), "live": True}
    meeting = home / "daily" / "2026-12-15_10.00"
    assert sr.resolve_workspace(meeting) == (meeting, None)      # a meeting folder is served as it is


@scenario("new-meeting", "a series outside a meetings home works, without tags and without the shared list")
def test_series_without_home(tmp_path):
    events = sr.new_meeting(tmp_path / "spike", {"type": "architecture", "tags": ["x"]}, at=AT)
    assert events[0]["home"] is None and events[0]["tags"] == []
    assert "no meetings home above" in events[0]["note"] and "arch-meeting home DIR" in events[0]["note"]


@scenario("new-meeting", "a folder that is itself one meeting is refused with the command that turns it into a series")
def test_meeting_folder_refused(tmp_path):
    old = tmp_path / "acme-arch"
    arch_meeting.init_workspace(old, "architecture")
    with pytest.raises(DomainError) as e:
        sr.new_meeting(old, {}, at=AT)
    assert str(e.value) == f"conflict: {old} is one meeting, not a series (arch-meeting new {old} --adopt)"


@scenario("new-meeting", "the project folder itself is refused as a series")
def test_project_refused(tmp_path):
    project = tmp_path / "acme"
    project.mkdir()
    (project / ".arch-meeting-settings.yaml").write_text("project: acme\n")
    with pytest.raises(DomainError) as e:
        sr.new_meeting(project, {"type": "generic"}, at=AT)
    assert str(e.value) == (f"conflict: {project} is the project, not a series "
                            f"(e.g. arch-meeting new {project.parent}/meetings/acme --project {project})")


@scenario("new-meeting", "a series without a type, and without a previous meeting to take it from, is refused")
def test_new_series_needs_type(home):
    with pytest.raises(DomainError) as e:
        sr.new_meeting(home / "lms", {}, at=AT)
    assert str(e.value) == ("invalid: a new series needs --type "
                            "(architecture generic daily feature demo estimate incident)")
    assert not (home / "lms").exists()


def test_topic_tag_must_be_in_the_list(home):
    with pytest.raises(DomainError) as e:
        sr.new_meeting(home / "lms", {"type": "feature", "tags": ["arch"]}, at=AT)
    assert e.value.category == "invalid" and "arch is not in the tag list" in str(e.value)


# --- adopt-meeting-folder --------------------------------------------------------------------------------------------

@scenario("adopt-meeting-folder", "a folder used for several meetings becomes a series; its content becomes the first dated meeting")
def test_adopt(tmp_path):
    old = tmp_path / "acme-arch"
    arch_meeting.init_workspace(old, "architecture")
    (old / "transcript.md").write_text("[14:02] Me: Почнімо.\n")
    (old / "log.jsonl").write_text('{"at": "2026-12-10 14:02:11", "who": "people", "text": "x"}\n')
    plan = sr.adopt_plan(old)
    assert plan[1]["to"] == str(old / "2026-12-10_14.02") and "transcript.md" in plan[1]["files"]
    events = sr.adopt(old, plan)
    assert events[0] == {"type": "series/created", "series": "acme-arch", "meeting_type": "architecture",
                         "written_to": str(old / sr.SERIES_FILE), "home": None, "tags": [], "project": None,
                         "language": "uk", "solo": False}
    assert events[1]["type"] == "meeting/moved"
    first = old / "2026-12-10_14.02"
    assert (first / "transcript.md").read_text() == "[14:02] Me: Почнімо.\n"
    assert board(first)["type"] == "architecture" and not (old / "board.yaml").exists()
    assert sr.resolve_workspace(old)[0] == first
    assert sr.new_meeting(old, {}, at=AT)[0]["workspace"] == str(old / "2026-12-16_10.00")


@scenario("adopt-meeting-folder", "a folder with a running agent or listening process is refused until they stop")
def test_adopt_refused_while_running(tmp_path):
    old = tmp_path / "acme-arch"
    arch_meeting.init_workspace(old, "architecture")
    with pytest.raises(DomainError) as e:
        sr.decide_adopt({"folder": str(old), "meeting": True, "running": ["agent"], "first_at": AT,
                         "files": ["board.yaml"], "board": {"type": "architecture"}})
    assert str(e.value) == "conflict: stop the agent and listening first (arch-meeting agent WS --stop; listen WS --stop)"


def test_adopt_needs_a_meeting_folder(home):
    sr.new_meeting(home / "daily", {"type": "daily"}, at=AT)
    with pytest.raises(DomainError) as e:
        sr.adopt_plan(home / "daily")
    assert e.value.category == "conflict"


def test_cli_new_and_home(tmp_path, capsys):
    h = tmp_path / "meetings"
    assert arch_meeting.main(["home", str(h), "--tag", "architecture"]) == 0
    assert arch_meeting.main(["new", str(h / "daily"), "--type", "daily"]) == 0
    out = capsys.readouterr().out
    assert str(h / "daily") in out and "daily" in out
    assert len([p for p in (h / "daily").iterdir() if p.is_dir()]) == 1
