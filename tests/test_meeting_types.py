from pathlib import Path

import pytest
import yaml

import arch_meeting
import meeting_types as mt
from conftest import ROOT, scenario
from meeting_types import DomainError

MODEL = yaml.safe_load((ROOT / "model" / "event-model.yaml").read_text(encoding="utf-8"))
SLICES = {s["id"]: s for s in MODEL["slices"]}


def gt(slice_id, name):
    return next(sc for sc in SLICES[slice_id]["gt"] if sc["name"] == name)


# --- meeting-types -------------------------------------------------------------------------------------------------

@scenario("meeting-types", "the built-in types, each with its board sections")
def test_builtin_types():
    expected = gt("meeting-types", "the built-in types, each with its board sections")["then"]["types"]
    assert mt.meeting_types()["types"] == expected


@scenario("meeting-types", "the project's default type is offered first")
def test_default_type_first():
    assert mt.meeting_types("daily")["first"] == "daily"


# --- choose-meeting-type -------------------------------------------------------------------------------------------

@scenario("choose-meeting-type", "the type is chosen when the workspace is created")
def test_type_at_init(ws):
    assert arch_meeting.main(["init", str(ws), "--type", "daily"]) == 0
    assert yaml.safe_load((ws / "board.yaml").read_text())["type"] == "daily"
    assert sorted(p.stem for p in (ws / "sections").glob("*.yaml")) == sorted(
        ["people", "blockers", "tickets", "decisions", "action-items"])
    assert not (ws / "variants").exists()


@scenario("choose-meeting-type", "the host changes the type on the page; items already written stay in their section files")
def test_change_type_keeps_items(ws):
    mt.write_type(ws, "generic")
    mt.append_item(ws, "generic", "decisions", {"text": "Експорт лише у CSV"})
    event = mt.write_type(ws, "feature")
    assert event["meeting_type"] == "feature"
    sections = {s["id"]: s for s in mt.board_sections(ws, "feature")}
    assert [i["text"] for i in sections["decisions"]["items"]] == ["Експорт лише у CSV"]
    assert not sections["decisions"]["extra"]          # decisions is a feature section too
    assert sections["agenda"]["extra"]                 # generic-only section kept and shown as extra


@scenario("choose-meeting-type", "a workspace written before meeting types is an architecture meeting")
def test_old_workspace_is_architecture(ws):
    (ws / "board.yaml").write_text("title: Old\norder: [as-is]\n")
    (ws / "variants" / "as-is").mkdir(parents=True)
    (ws / "variants" / "as-is" / "variant.yaml").write_text("kind: as-is\n")
    assert arch_meeting.load(ws)["meeting_type"] == "architecture"


@scenario("choose-meeting-type", "an unknown type is refused")
def test_unknown_type():
    with pytest.raises(DomainError) as e:
        mt.choose_type("retro")
    assert e.value.category == "invalid"
    assert "architecture, generic, daily, feature, demo, estimate or incident" in str(e.value)


@scenario("choose-meeting-type", "the type is changed only from this computer")
def test_type_from_other_computer():
    with pytest.raises(DomainError) as e:
        mt.choose_type("daily", client="192.0.2.7")
    assert e.value.category == "forbidden"


# --- add-section-item ----------------------------------------------------------------------------------------------

@scenario("add-section-item", "the agent records an action item heard in the talk")
def test_action_item(ws):
    mt.write_type(ws, "generic")
    out = mt.append_item(ws, "generic", "action-items", {"text": "Надіслати вимоги до експорту", "owner": "Олена",
                                                         "due": "2026-12-11", "at": "12:40", "based_on": ["t-70"],
                                                         "by": "agent run 12"})
    assert out["type"] == "section/item-added" and out["owner"] == "Олена" and out["status"] == "open"
    stored = yaml.safe_load((ws / "sections" / "action-items.yaml").read_text())
    assert stored[0]["due"] == "2026-12-11" and stored[0]["by"] == "agent run 12"


@scenario("add-section-item", "on a daily, a ticket named in the talk is checked against the tracker")
def test_ticket_mismatch(ws):
    mt.write_type(ws, "daily")
    mt.append_item(ws, "daily", "tickets", {"text": "#212", "ticket": "#212", "said": "closed",
                                            "tracker_state": "in review"})
    item = {s["id"]: s for s in mt.board_sections(ws, "daily")}["tickets"]["items"][0]
    assert item["mismatch"] is True


@scenario("add-section-item", "on a feature meeting a constraint found in the code is recorded with its place")
def test_code_constraint(ws):
    out = mt.append_item(ws, "feature", "code-constraints", {
        "text": "Експорт будується синхронно в запиті", "evidence": ["~/dev/acme-portal/src/export/views.py:L88"]})
    assert out["evidence"] == ["~/dev/acme-portal/src/export/views.py:L88"]
    with pytest.raises(DomainError) as e:
        mt.append_item(ws, "feature", "code-constraints", {"text": "без підстави"})
    assert e.value.category == "invalid"


@scenario("add-section-item", "a proposed ticket is written on the board, never created in the tracker")
def test_proposed_ticket(ws):
    out = mt.append_item(ws, "feature", "proposed-tickets", {"title": "Асинхронний експорт CSV",
                                                             "description": "…", "links": ["#212"]})
    assert out["text"] == "Асинхронний експорт CSV" and out["links"] == ["#212"]
    # nothing here can reach a tracker: the module has no tracker calls
    assert "subprocess" not in Path(mt.__file__).read_text()


@scenario("add-section-item", "a section that the meeting type does not have is refused")
def test_unknown_section(ws):
    with pytest.raises(DomainError) as e:
        mt.append_item(ws, "daily", "variants", {"text": "x"})
    assert e.value.category == "not-found"
    assert "people, blockers, tickets, decisions, action-items" in str(e.value)


@scenario("add-section-item", "an item without text is refused")
def test_item_without_text(ws):
    with pytest.raises(DomainError) as e:
        mt.append_item(ws, "generic", "decisions", {"text": ""})
    assert e.value.category == "invalid"


# --- mark-section-item ---------------------------------------------------------------------------------------------

@scenario("mark-section-item", "the host marks an action item done")
def test_mark_done(ws):
    added = mt.append_item(ws, "generic", "action-items", {"text": "x", "owner": "Олена"})
    out = mt.mark_item(ws, "action-items", added["item"], "done")
    assert out == {"type": "section/item-marked", "section": "action-items", "item": added["item"], "status": "done"}
    assert yaml.safe_load((ws / "sections" / "action-items.yaml").read_text())[0]["status"] == "done"


@scenario("mark-section-item", "a wrong item is dropped, not deleted")
def test_mark_dropped(ws):
    added = mt.append_item(ws, "generic", "decisions", {"text": "x"})
    mt.mark_item(ws, "decisions", added["item"], "dropped")
    items = yaml.safe_load((ws / "sections" / "decisions.yaml").read_text())
    assert len(items) == 1 and items[0]["status"] == "dropped"


@scenario("mark-section-item", "an id is unique only inside its section, so the same id in another section is left as it is")
def test_mark_same_id_other_section(ws):
    first = mt.append_item(ws, "generic", "action-items", {"text": "x"})["item"]
    second = mt.append_item(ws, "generic", "decisions", {"text": "y"})["item"]
    assert first == second
    out = mt.mark_item(ws, "decisions", second, "done")
    assert out == {"type": "section/item-marked", "section": "decisions", "item": second, "status": "done"}
    assert yaml.safe_load((ws / "sections" / "decisions.yaml").read_text())[0]["status"] == "done"
    assert yaml.safe_load((ws / "sections" / "action-items.yaml").read_text())[0]["status"] == "open"


@scenario("mark-section-item", "the agent cannot mark an item")
def test_agent_cannot_mark(ws):
    added = mt.append_item(ws, "generic", "action-items", {"text": "x"})
    with pytest.raises(DomainError) as e:
        mt.mark_item(ws, "action-items", added["item"], "done", by="agent run 13")
    assert e.value.category == "forbidden"


@scenario("mark-section-item", "an unknown status is refused")
def test_mark_unknown_status(ws):
    added = mt.append_item(ws, "generic", "action-items", {"text": "x"})
    with pytest.raises(DomainError) as e:
        mt.mark_item(ws, "action-items", added["item"], "maybe")
    assert str(e.value) == "invalid: status must be open, done or dropped"


# --- show-board-sections -------------------------------------------------------------------------------------------

@scenario("show-board-sections", "each section of the type is a tab with its items in the order they were said")
def test_sections_in_order(ws):
    mt.write_type(ws, "generic")
    mt.append_item(ws, "generic", "decisions", {"text": "Експорт лише у CSV", "at": "12:10"})
    mt.append_item(ws, "generic", "decisions", {"text": "Без XLSX у першій версії", "at": "12:31"})
    sections = mt.board_sections(ws, "generic")
    assert [s["id"] for s in sections] == ["agenda", "decisions", "action-items", "risks", "open-questions"]
    assert [i["at"] for i in sections[1]["items"]] == ["12:10", "12:31"]


@scenario("show-board-sections", "an architecture meeting keeps its variant tabs first, then its sections")
def test_architecture_tabs(ws):
    arch_meeting.init_workspace(ws, "architecture")
    data = arch_meeting.load(ws)
    assert [v["id"] for v in data["variants"]] + [s["id"] for s in data["sections"]] == \
        ["example", "decisions", "action-items"]
    html = arch_meeting.env.get_template("tabs.html").render(**data, fresh=lambda *_: False)
    assert html.index("example") < html.index("Рішення") < html.index("Доручення")


@scenario("show-board-sections", "done and dropped items stay visible, dropped ones struck through")
def test_dropped_struck(ws):
    added = mt.append_item(ws, "generic", "action-items", {"text": "x"})
    mt.mark_item(ws, "action-items", added["item"], "dropped")
    item = mt.board_sections(ws, "generic")[2]["items"][0]
    assert item["status"] == "dropped" and item["struck"] is True


@scenario("show-board-sections", "a ticket said to be in another state than the tracker shows is flagged")
def test_ticket_flag(ws):
    mt.append_item(ws, "daily", "tickets", {"text": "#212", "ticket": "#212", "said": "closed",
                                            "tracker_state": "in review"})
    item = {s["id"]: s for s in mt.board_sections(ws, "daily")}["tickets"]["items"][0]
    assert item["flag"] == "сказано «закрито», у трекері — in review"


@scenario("show-board-sections", "an item's evidence opens as a link; paths outside the project are shown as text")
def test_evidence_links(ws, project):
    mt.append_item(ws, "feature", "code-constraints", {"text": "x", "evidence": [
        str(project / "src/export/views.py") + ":L88", "/etc/hostname:L1", "ТЗ 4.7"]})
    items = {s["id"]: s for s in mt.board_sections(ws, "feature", [ws, project])}["code-constraints"]["items"]
    ev = items[0]["evidence"]
    assert ev[0]["link"] is True and ev[0]["text"] == "src/export/views.py:L88"
    assert ev[1]["link"] is False and ev[2] == {"text": "ТЗ 4.7", "link": False}
