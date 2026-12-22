"""Sources and agreement, the customer stage (review 2026-12-14-provenance-stage)."""

import json
from pathlib import Path

import pytest
import yaml
from starlette.testclient import TestClient

import arch_meeting
import meeting_types as mt
import processes as px
import stage
from conftest import scenario
from meeting_types import DomainError

LOCALHOST = ("127.0.0.1", 50000)
ROOT = Path(__file__).resolve().parent.parent


def said(ws, *lines):
    arch_meeting.append_transcript(ws, [{"t": t, "who": who, "text": text} for t, who, text in lines])


def items(ws, section, meeting_type="architecture"):
    return {i["id"]: i for s in mt.board_sections(ws, meeting_type, [ws], arch_meeting.read_transcript(ws))
            if s["id"] == section for i in s["items"]}


def meeting(ws):
    arch_meeting.init_workspace(ws, "architecture")
    said(ws, ("00:03:02", "Me", "Пропонуємо чергу на RabbitMQ."), ("00:03:14", "Them", "Так, домовились."))
    return mt.append_item(ws, "architecture", "decisions", {"text": "Черга замовлень на RabbitMQ",
                                                            "based_on": ["t-1", "t-2"], "by": "agent"})


# --- add-section-item / propose-variant: sources ---------------------------------------------------------------------

@scenario("add-section-item", "an item keeps the lines and requests it comes from, each line with its speaker")
def test_item_sources(ws):
    arch_meeting.init_workspace(ws, "architecture")
    said(ws, ("00:03:02", "Me", "Пропонуємо чергу на RabbitMQ."), ("00:03:14", "Them", "Так, домовились."))
    e = mt.append_item(ws, "architecture", "decisions", {"text": "Черга замовлень на RabbitMQ",
                                                         "based_on": ["t-1", "t-2", "r-3"]})
    assert e["sources"] == ["t-1", "t-2", "r-3"] and "agreement" not in e
    view = items(ws, "decisions")[e["item"]]
    assert [(s.get("line"), s.get("who"), s.get("request")) for s in view["sources"]] == [
        ("t-1", "Me", None), ("t-2", "Them", None), (None, None, "r-3")]


@scenario("add-section-item", "an agent item without sources is kept and arch-meeting check warns about it")
def test_item_without_sources_warns(ws, capsys):
    arch_meeting.init_workspace(ws, "architecture")
    e = mt.append_item(ws, "architecture", "decisions", {"text": "Моніторинг у Grafana", "by": "agent run 5"})
    arch_meeting.check(ws)
    assert f"WARN  sections/decisions.yaml: {e['item']} has no sources" in capsys.readouterr().out
    mt.append_item(ws, "architecture", "decisions", {"text": "Від ведучого", "by": "host"})
    arch_meeting.check(ws)
    assert "i-2 has no sources" not in capsys.readouterr().out


@scenario("propose-variant", "a proposed variant keeps the lines and requests it comes from")
def test_variant_sources(ws):
    arch_meeting.init_workspace(ws, "architecture")
    folder = ws / "variants" / "proposal-queue"
    folder.mkdir(parents=True)
    (folder / "variant.yaml").write_text("id: proposal-queue\ntitle: Черга\nkind: proposal\nstatus: draft\n"
                                         "based_on: as-is-live\nsources: [t-30, r-30]\n", encoding="utf-8")
    v = next(v for v in arch_meeting.load(ws)["variants"] if v["id"] == "proposal-queue")
    assert v["sources"] == ["t-30", "r-30"]
    assert "`sources` may hold t-N, r-N and s-N" in (ROOT / "AGENTS.md").read_text(encoding="utf-8")


def test_prompt_numbers_lines(ws):
    arch_meeting.init_workspace(ws, "architecture")
    agent = arch_meeting.Agent(ws, "sonnet", [], lambda: None, runner=False)
    said(ws, ("00:00:01", "Them", "перший"), ("00:00:02", "Me", "другий"))
    prompt = agent._prompt([], agent.lines)
    assert "t-1 [00:00:01] Them: перший" in prompt and "t-2 [00:00:02] Me: другий" in prompt


# --- show-provenance -----------------------------------------------------------------------------------------------

@scenario("show-provenance", "a decision the host has not confirmed is shown as a proposal, with its lines and speakers")
def test_proposal_label(ws):
    e = meeting(ws)
    i = items(ws, "decisions")[e["item"]]
    assert i["label"] == "пропозиція" and not i["agreed"]
    assert " · ".join(s["text"] for s in i["sources"]) == "00:03:02 Me · 00:03:14 Them"


@scenario("show-provenance", "lines the agent cites as a possible confirmation are offered to the host, not counted as agreement")
def test_offer(ws):
    arch_meeting.init_workspace(ws, "architecture")
    said(ws, ("00:03:02", "Me", "Пропонуємо."), ("00:03:14", "Them", "Так."))
    e = mt.append_item(ws, "architecture", "decisions", {"text": "Черга", "sources": ["t-1"],
                                                         "possible_confirmation": ["t-2"]})
    i = items(ws, "decisions")[e["item"]]
    assert i["label"] == "пропозиція" and [(s["ref"], s["who"]) for s in i["offer"]] == [("t-2", "Them")]
    with TestClient(arch_meeting.make_app(ws, "sonnet", [], False), client=LOCALHOST) as c:
        html = c.get("/").text
    assert "можливе підтвердження: t-2 (Them)" in html and "Погодити запропоновані (1)" in html


@scenario("show-provenance", "a confirmed decision shows who confirmed it and when")
def test_confirmed_label(ws):
    e = meeting(ws)
    mt.confirm_items(ws, "decisions", [e["item"]], evidence=["t-2"], at="14:20")
    i = items(ws, "decisions")[e["item"]]
    assert i["label"] == "погоджено 14:20" and i["agreed"] and i["status"] == "open" and i["offer"] == []


@scenario("show-provenance", "agreement and status are separate — a confirmed decision can still be dropped later")
def test_agreement_and_status(ws):
    e = meeting(ws)
    mt.confirm_items(ws, "decisions", [e["item"]], at="14:20")
    mt.mark_item(ws, "decisions", e["item"], "dropped")
    i = items(ws, "decisions")[e["item"]]
    assert i["label"] == "погоджено 14:20" and i["status"] == "dropped"


@scenario("show-provenance", "Them means the call's audio, not the customer — a line from a partner on the call is still Them")
def test_them_is_channel(ws):
    arch_meeting.init_workspace(ws, "architecture")
    said(ws, ("00:06:58", "Them", "Партнер: Keycloak вже є."))
    e = mt.append_item(ws, "architecture", "decisions", {"text": "Keycloak пізніше", "sources": ["t-1"]})
    i = items(ws, "decisions")[e["item"]]
    assert i["sources"][0]["text"] == "00:06:58 Them" and "замовник" not in json.dumps(i, ensure_ascii=False).lower()


# --- confirm-decision ----------------------------------------------------------------------------------------------

@scenario("confirm-decision", "the host confirms one decision")
def test_confirm_one(ws):
    e = meeting(ws)
    events = mt.confirm_items(ws, "decisions", [e["item"]], evidence=["t-2"], at="14:20")
    assert events == [{"type": "decision/confirmed", "section": "decisions", "item": e["item"], "by": "host",
                       "at": "14:20", "evidence": ["t-2"]}]
    stored = yaml.safe_load((ws / "sections" / "decisions.yaml").read_text())[0]
    assert stored["agreement"] == {"by": "host", "at": "14:20", "evidence": ["t-2"]}


@scenario("confirm-decision", "the host confirms several agent-cited confirmations at once")
def test_confirm_offered(ws):
    arch_meeting.init_workspace(ws, "architecture")
    said(ws, *[("00:00:%02d" % n, "Them", "так") for n in range(1, 40)])
    a = mt.append_item(ws, "architecture", "decisions", {"text": "А", "possible_confirmation": ["t-19"]})
    b = mt.append_item(ws, "architecture", "decisions", {"text": "Б", "possible_confirmation": ["t-33"]})
    mt.append_item(ws, "architecture", "decisions", {"text": "В"})
    with TestClient(arch_meeting.make_app(ws, "sonnet", [], False), client=LOCALHOST) as c:
        assert c.post("/confirm/decisions", headers={"datastar-request": "true"}).status_code < 300
    got = {k: v["agreed"] for k, v in items(ws, "decisions").items()}
    assert got == {a["item"]: True, b["item"]: True, "i-3": False}
    stored = {i["id"]: i for i in yaml.safe_load((ws / "sections" / "decisions.yaml").read_text())}
    assert stored[a["item"]]["agreement"]["evidence"] == ["t-19"] and stored[b["item"]]["agreement"]["evidence"] == ["t-33"]


@scenario("confirm-decision", "an action item is confirmed the same way")
def test_confirm_action_item(ws):
    arch_meeting.init_workspace(ws, "architecture")
    e = mt.append_item(ws, "architecture", "action-items", {"text": "Налаштувати чергу", "owner": "адміністратор"})
    assert mt.confirm_items(ws, "action-items", [e["item"]])[0]["type"] == "decision/confirmed"
    assert items(ws, "action-items")[e["item"]]["agreed"]


@scenario("confirm-decision", "items of other sections carry no agreement")
def test_confirm_other_section(ws):
    arch_meeting.init_workspace(ws, "daily")
    with pytest.raises(DomainError) as e:
        mt.confirm_items(ws, "blockers", ["i-1"])
    assert str(e.value) == "invalid: only decisions and action items are confirmed"


@scenario("confirm-decision", "the host withdraws a confirmation")
def test_withdraw(ws):
    e = meeting(ws)
    mt.confirm_items(ws, "decisions", [e["item"]])
    assert mt.confirm_items(ws, "decisions", [e["item"]], withdraw=True) == [
        {"type": "decision/confirmation-withdrawn", "section": "decisions", "item": e["item"]}]
    assert items(ws, "decisions")[e["item"]]["label"] == "пропозиція"


@scenario("confirm-decision", "the agent cannot confirm a decision")
def test_agent_cannot_confirm(ws):
    e = meeting(ws)
    with pytest.raises(DomainError) as x:
        mt.confirm_items(ws, "decisions", [e["item"]], by="agent run 7")
    assert str(x.value) == "forbidden: only the host confirms a decision"


@scenario("confirm-decision", "an unknown item is refused")
def test_confirm_unknown(ws):
    meeting(ws)
    with pytest.raises(DomainError) as x:
        mt.confirm_items(ws, "decisions", ["i-99"])
    assert str(x.value) == "not-found: no item i-99 in decisions"


@scenario("confirm-decision", "confirming an item that is already confirmed changes nothing")
def test_confirm_twice(ws):
    e = meeting(ws)
    mt.confirm_items(ws, "decisions", [e["item"]], at="14:20")
    assert mt.confirm_items(ws, "decisions", [e["item"]], at="15:00") == []
    assert items(ws, "decisions")[e["item"]]["label"] == "погоджено 14:20"


@scenario("confirm-decision", "a decision is confirmed only from this computer")
def test_confirm_local_only(ws):
    e = meeting(ws)
    with pytest.raises(DomainError) as x:
        mt.confirm_items(ws, "decisions", [e["item"]], client="192.0.2.7")
    assert x.value.category == "forbidden"
    with TestClient(arch_meeting.make_app(ws, "sonnet", [], False), client=("192.0.2.7", 5)) as c:
        assert c.post(f"/confirm/decisions/{e['item']}").status_code == 403


# --- export-confirmed-decisions --------------------------------------------------------------------------------------

def two_decisions(ws):
    arch_meeting.init_workspace(ws, "architecture")
    a = mt.append_item(ws, "architecture", "decisions", {"text": "Черга замовлень на RabbitMQ", "at": "00:03:14",
                                                         "sources": ["t-19"], "evidence": ["ТЗ 4.2"]})
    b = mt.append_item(ws, "architecture", "decisions", {"text": "Kafka не використовуємо", "at": "00:02:51"})
    return a["item"], b["item"]


@scenario("export-confirmed-decisions", "the summary lists confirmed decisions with the time they were said, and nothing else")
def test_confirmed_summary(ws):
    a, _b = two_decisions(ws)
    mt.confirm_items(ws, "decisions", [a])
    out = arch_meeting.confirmed_decisions(arch_meeting.load(ws)["sections"])
    assert out["decisions"] == [{"text": "Черга замовлень на RabbitMQ", "said": "00:03:14"}] and out["proposals"] == 1


@scenario("export-confirmed-decisions", "a confirmed decision that was dropped later is left out")
def test_confirmed_dropped(ws):
    a, _b = two_decisions(ws)
    mt.confirm_items(ws, "decisions", [a])
    mt.mark_item(ws, "decisions", a, "dropped")
    assert arch_meeting.confirmed_decisions(arch_meeting.load(ws)["sections"])["decisions"] == []


@scenario("export-confirmed-decisions", "the summary has no sources, evidence or advice")
def test_confirmed_page_private_free(ws):
    a, _b = two_decisions(ws)
    mt.confirm_items(ws, "decisions", [a], evidence=["t-19"])
    arch_meeting.give_advice(ws, {"kind": "risk", "text": "Ризик черги"}, "agent", [])
    page = arch_meeting.export_confirmed(ws)
    assert "Черга замовлень на RabbitMQ" in page and "Kafka" not in page
    assert "t-19" not in page and "ТЗ 4.2" not in page and "Ризик черги" not in page
    out = ws.parent / "out.html"
    assert arch_meeting.main(["export", str(ws), "--confirmed", "-o", str(out)]) == 0 and "RabbitMQ" in out.read_text()


@scenario("export-confirmed-decisions", "the existing discussion export still has every variant and the open questions")
def test_discussion_export_marks_proposals(ws):
    a, _b = two_decisions(ws)
    mt.confirm_items(ws, "decisions", [a], at="14:20")
    page, _ = arch_meeting.export_html(ws)
    assert "Kafka не використовуємо" in page and "пропозиція" in page and "погоджено 14:20" in page
    assert "Приклад" in page                                 # the variant


# --- select-stage-view -----------------------------------------------------------------------------------------------

def with_diagram(ws):
    arch_meeting.init_workspace(ws, "architecture")
    return arch_meeting.load(ws)


@scenario("select-stage-view", "the host puts a diagram on the stage")
def test_select_diagram(ws):
    data = with_diagram(ws)
    assert stage.select(ws, data, {"variant": "example", "diagram": "01-context.d2"}) == [
        {"type": "stage/selected", "view": {"variant": "example", "diagram": "01-context.d2"}}]
    assert yaml.safe_load((ws / ".arch-meeting" / "stage.yaml").read_text())["view"]["diagram"] == "01-context.d2"


@scenario("select-stage-view", "the host puts a section on the stage, also in a meeting with no variants")
def test_select_section_daily(ws):
    arch_meeting.init_workspace(ws, "daily")
    assert stage.select(ws, arch_meeting.load(ws), {"section": "decisions"})[0]["view"] == {"section": "decisions"}


@scenario("select-stage-view", "browsing other tabs on the board does not change the stage")
def test_browsing_keeps_stage(ws):
    with_diagram(ws)
    with TestClient(arch_meeting.make_app(ws, "sonnet", [], False), client=LOCALHOST) as c:
        c.post("/stage/select/variant/example/01-context.d2", headers={"datastar-request": "true"})
        before = (ws / ".arch-meeting" / "stage.yaml").read_text()
        c.get("/")
        c.post("/ask", json={"ask": "x", "tab": "decisions"}, headers={"datastar-request": "true"})
    assert (ws / ".arch-meeting" / "stage.yaml").read_text() == before


@scenario("select-stage-view", "an unknown view is refused")
def test_select_unknown(ws):
    data = with_diagram(ws)
    with pytest.raises(DomainError) as e:
        stage.select(ws, data, {"variant": "no-such", "diagram": "x.d2"})
    assert e.value.category == "not-found"


@scenario("select-stage-view", "the stage is chosen only from this computer")
def test_select_local_only(ws):
    data = with_diagram(ws)
    with pytest.raises(DomainError) as e:
        stage.select(ws, data, {"section": "decisions"}, client="192.0.2.7")
    assert e.value.category == "forbidden"


# --- publish-stage-revision ------------------------------------------------------------------------------------------

def rendered(ws, broken=None):
    data = arch_meeting.load(ws)
    svg = {}
    for v in data["variants"]:
        for d in v["diagrams"]:
            d["ok"] = d["file"] != broken
            d["error"] = None if d["ok"] else "syntax error (line 3)"
            svg[d["key"]] = f"<svg><!-- {d['file']} --></svg>"
    return data, svg


@scenario("publish-stage-revision", "after an agent run the public board is copied, rendered and published as a new revision")
def test_publish_revision(ws):
    with_diagram(ws)
    assert stage.publish(ws, *rendered(ws))[0]["revision"] == 1
    (ws / "variants" / "example" / "01-context.d2").write_text("# title: Контекст\nA -> B -> C\n", encoding="utf-8")
    mt.append_item(ws, "architecture", "decisions", {"text": "Черга на RabbitMQ"})
    e = stage.publish(ws, *rendered(ws))[0]
    assert e["revision"] == 2 and e["changed"] == ["example/01-context.d2", "decisions/i-1"]
    assert (ws / ".arch-meeting" / "stage" / "rev-2" / "public.json").is_file()
    assert stage.publish(ws, *rendered(ws)) == []                     # nothing new: no revision


@scenario("publish-stage-revision", "a diagram that does not render keeps the last good revision on the stage and tells the host")
def test_publish_failed(ws):
    with_diagram(ws)
    stage.publish(ws, *rendered(ws))
    (ws / "variants" / "example" / "01-context.d2").write_text("broken", encoding="utf-8")
    e = stage.publish(ws, *rendered(ws, broken="01-context.d2"))
    assert e == [{"type": "stage/publish-failed", "kept": 1, "error": "example/01-context.d2: syntax error (line 3)",
                  "panel": "на екрані лишається версія 1"}]
    assert stage.latest(ws)[0] == 1


@scenario("publish-stage-revision", "an edit still being written is not published half-done")
def test_no_publish_while_running(ws, monkeypatch):
    import os
    import time
    with_diagram(ws)
    monkeypatch.setattr(arch_meeting, "render_all", lambda data, ws_: [
        d.update(ok=True, error=None) or arch_meeting.SVG.setdefault(d["key"], "<svg/>")
        for v in data["variants"] for d in v["diagrams"]])
    app = arch_meeting.make_app(ws, "sonnet", [], False)
    old = time.time() - 5
    for p in (ws / "variants").rglob("*"):
        os.utime(p, (old, old))
    px.write_status(ws, "agent", {"state": "running", "run": 9})
    app.state.bump()
    app.state.publish_stage()
    assert stage.latest(ws)[0] == 0                                  # a run is writing
    px.write_status(ws, "agent", {"state": "waiting", "run": 9})
    (ws / "variants" / "example" / "01-context.d2").write_text("# title: Контекст\nA -> B\n", encoding="utf-8")
    app.state.bump()
    app.state.publish_stage()
    assert stage.latest(ws)[0] == 0                                  # a file changed less than a second ago
    for p in [*(ws / "variants").rglob("*"), *(ws / "sections").rglob("*")]:
        os.utime(p, (old, old))
    app.state.bump()
    app.state.publish_stage()
    assert stage.latest(ws)[0] == 1


@scenario("publish-stage-revision", "a revision holds only public fields")
def test_revision_public_only(ws):
    with_diagram(ws)
    said(ws, ("00:05:10", "Them", "секретна репліка"))
    mt.append_item(ws, "architecture", "decisions", {"text": "Черга", "sources": ["t-1"], "evidence": ["src/x.py:L3"],
                                                     "possible_confirmation": ["t-1"], "by": "agent run 4"})
    arch_meeting.give_advice(ws, {"kind": "risk", "text": "Приватна порада"}, "agent", [])
    stage.publish(ws, *rendered(ws))
    rev = ws / ".arch-meeting" / "stage" / "rev-1"
    text = (rev / "public.json").read_text(encoding="utf-8")
    for private in ("t-1", "src/x.py", "секретна", "Приватна порада", "agent run 4", "sources", "evidence"):
        assert private not in text, private
    assert sorted(p.name for p in rev.iterdir()) == ["public.json", "svg"]


@scenario("publish-stage-revision", "a host edit on the board is published too")
def test_host_edit_published(ws):
    with_diagram(ws)
    e = mt.append_item(ws, "architecture", "decisions", {"text": "Черга"})
    stage.publish(ws, *rendered(ws))
    mt.mark_item(ws, "decisions", e["item"], "dropped")
    assert stage.publish(ws, *rendered(ws))[0] == {
        "type": "stage/revision-published", "revision": 2, "folder": ".arch-meeting/stage/rev-2",
        "changed": ["decisions/i-1"]}


# --- show-stage ------------------------------------------------------------------------------------------------------

@scenario("show-stage", "the stage shows the selected diagram from the last published revision, and nothing of the board around it")
def test_stage_diagram(ws):
    data = with_diagram(ws)
    (ws / "variants" / "example" / "01-context.d2").write_text("# title: Контекст\n# level: C1\n# system: Портал\n"
                                                                "A -> B\n", encoding="utf-8")
    stage.publish(ws, *rendered(ws))
    stage.select(ws, data, {"variant": "example", "diagram": "01-context.d2"})
    arch_meeting.give_advice(ws, {"kind": "risk", "text": "Приватна порада"}, "agent", [])
    with TestClient(arch_meeting.make_app(ws, "sonnet", [], False), client=LOCALHOST) as c:
        html = c.get("/stage").text
        svg = c.get(f"/stage/svg/1/{stage.stage_view(ws)['diagram']['key']}.svg")
    assert "Контекст" in html and "C1 · Портал" in html and svg.status_code == 200
    for absent in ("Приватна порада", "Журнал", "Запит агенту", "01-context.d2", "чернетка", "джерело"):
        assert absent not in html, absent


@scenario("show-stage", "a section on the stage shows its items with owners and dates, proposals marked, without sources")
def test_stage_section(ws):
    data = with_diagram(ws)
    said(ws, ("00:03:50", "Them", "Наш адміністратор"))
    mt.append_item(ws, "architecture", "action-items", {"text": "Налаштувати чергу", "owner": "адміністратор",
                                                        "due": "2026-12-21", "sources": ["t-1"]})
    stage.publish(ws, *rendered(ws))
    stage.select(ws, data, {"section": "action-items"})
    html = arch_meeting.env.get_template("stage_view.html").render(s=stage.stage_view(ws))
    assert "Налаштувати чергу" in html and "адміністратор" in html and "2026-12-21" in html
    assert "пропозиція" in html and "00:03:50" not in html and "джерела" not in html


@scenario("show-stage", "a newly recorded decision shows a short caption")
def test_stage_caption(ws):
    data = with_diagram(ws)
    stage.select(ws, data, {"section": "decisions"})
    stage.publish(ws, *rendered(ws))
    mt.append_item(ws, "architecture", "decisions", {"text": "Черга замовлень на RabbitMQ"})
    stage.publish(ws, *rendered(ws))
    assert stage.stage_view(ws)["caption"] == "Зафіксовано: Черга замовлень на RabbitMQ"


@scenario("show-stage", "proposals and confirmed items are marked on the stage as on the board")
def test_stage_labels(ws):
    data = with_diagram(ws)
    a = mt.append_item(ws, "architecture", "decisions", {"text": "Черга замовлень на RabbitMQ"})
    mt.append_item(ws, "architecture", "decisions", {"text": "Моніторинг у Grafana"})
    mt.confirm_items(ws, "decisions", [a["item"]], at="14:20")
    stage.publish(ws, *rendered(ws))
    stage.select(ws, data, {"section": "decisions"})
    got = [(i["text"], i["label"]) for i in stage.stage_view(ws)["section"]["items"]]
    assert got == [("Черга замовлень на RabbitMQ", "погоджено 14:20"), ("Моніторинг у Grafana", "пропозиція")]


@scenario("show-stage", "with nothing selected the stage shows the meeting title only")
def test_stage_title_only(ws):
    with_diagram(ws)
    (ws / "board.yaml").write_text("title: Обробка замовлень\ntype: architecture\norder: [example]\n", encoding="utf-8")
    stage.publish(ws, *rendered(ws))
    v = stage.stage_view(ws)
    assert v["kind"] == "title" and v["title"] == "Обробка замовлень"


@scenario("show-stage", "the stage is served only to this computer")
def test_stage_local_only(ws):
    with_diagram(ws)
    with TestClient(arch_meeting.make_app(ws, "sonnet", [], False), client=("192.0.2.7", 5)) as c:
        assert c.get("/stage").status_code == 403 and c.get("/stage/updates").status_code == 403


# --- highlight-stage-changes ---------------------------------------------------------------------------------------

@scenario("highlight-stage-changes", "a diagram that changed in the new revision is highlighted for a few seconds")
def test_highlight(ws):
    data = with_diagram(ws)
    stage.select(ws, data, {"variant": "example", "diagram": "01-context.d2"})
    stage.publish(ws, *rendered(ws))
    (ws / "variants" / "example" / "01-context.d2").write_text("# title: Контекст\nA -> B -> C\n", encoding="utf-8")
    stage.publish(ws, *rendered(ws))
    s = stage.stage_view(ws)
    assert s["highlight"] is True
    html = arch_meeting.env.get_template("stage_view.html").render(s=s)
    assert 'class="fig changed"' in html
    assert "animation: stagechange 4s" in (ROOT / "arch_meeting_ui" / "static" / "app.css").read_text()


@scenario("highlight-stage-changes", "the zoom the host set stays when the diagram is redrawn")
def test_zoom_kept(ws):
    data = with_diagram(ws)
    stage.select(ws, data, {"variant": "example", "diagram": "01-context.d2"})
    stage.publish(ws, *rendered(ws))
    first = arch_meeting.env.get_template("stage_view.html").render(s=stage.stage_view(ws))
    (ws / "variants" / "example" / "01-context.d2").write_text("# title: Контекст\nA -> B -> C\n", encoding="utf-8")
    stage.publish(ws, *rendered(ws))
    second = arch_meeting.env.get_template("stage_view.html").render(s=stage.stage_view(ws))
    zoom = "data-class:zoomed=\"$zoom == 'stage'\""
    assert zoom in first and zoom in second                     # the zoom lives in page signals, not in the patch
    stage_page = (ROOT / "arch_meeting_ui" / "templates" / "stage.html").read_text()
    assert "zoom: ''" in stage_page and "zoom:" not in second


@scenario("highlight-stage-changes", "an unchanged view is not highlighted")
def test_no_highlight(ws):
    data = with_diagram(ws)
    stage.select(ws, data, {"variant": "example", "diagram": "01-context.d2"})
    stage.publish(ws, *rendered(ws))
    mt.append_item(ws, "architecture", "decisions", {"text": "Інше"})
    stage.publish(ws, *rendered(ws))
    assert stage.stage_view(ws)["highlight"] is False
