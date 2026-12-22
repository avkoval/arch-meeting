"""Chapter `meet` (review 2026-12-22-meet-chat), steps 2–4: the switch, the linked call, the preview, the button,
the delivery, the marks on the items, automatic sending and «Не надсилати»; step 4: diagrams and screen frames as pictures."""

import base64
import io
import json
import re

import pytest
import yaml
from PIL import Image
from starlette.testclient import TestClient

import arch_meeting
import meet
from conftest import scenario
from meeting_types import DomainError

LOCALHOST = ("127.0.0.1", 50000)
CALL = "abc-defg-hij"
CODE = "the pairing code shown on the panel"
QUESTION = "Чи черга обов'язкова з першого етапу?"
ON = {"type": "meet/sending-set", "enabled": True, "auto": False, "kinds": []}
LINKED = {"type": "meet/tab-linked", "meeting_code": CALL, "chat": "available"}


def queued(message="m-1", item="a-12", **more):
    return {"type": "meet/message-queued", "message": message, "item": item, "text": "Питання: …",
            "meeting_code": CALL, "at": "2026-12-22 10:31:00", **more}


def state(*events, **more):
    return {**meet.state_of(list(events)), "code": CODE, **more}


def refused(category, decide, *args):
    with pytest.raises(DomainError) as e:
        decide(*args)
    assert e.value.category == category
    return e.value


# --- set-meet-sending -------------------------------------------------------------------------------------------------

@scenario("set-meet-sending", "the host switches the integration on for this meeting; automatic sending stays off")
def test_switch_on():
    assert meet.decide_set_sending(state(), {"enabled": True}) == [
        {"type": "meet/sending-set", "enabled": True, "auto": False, "kinds": [],
         "written_to": ".arch-meeting/meet.yaml"}]


@scenario("set-meet-sending", "the host switches automatic sending on for questions and agreed decisions")
def test_auto_on():
    [e] = meet.decide_set_sending(state(ON), {"auto": True, "kinds": ["question", "agreed-decision"], "at": "10:20:00"})
    assert (e["enabled"], e["auto"], e["kinds"], e["from"]) == (True, True, ["question", "agreed-decision"], "10:20:00")


@scenario("set-meet-sending", "automatic sending without a kind is refused")
def test_auto_without_kind():
    refused("invalid", meet.decide_set_sending, state(ON), {"auto": True, "kinds": []})


@scenario("set-meet-sending", "automatic sending cannot be on while the integration is off")
def test_auto_while_off():
    refused("conflict", meet.decide_set_sending, state(), {"enabled": False, "auto": True, "kinds": ["question"]})


@scenario("set-meet-sending", "a new meeting of the series starts with the integration off")
def test_new_meeting_starts_off(tmp_path):
    import series as sr
    first = sr.new_meeting(tmp_path / "acme-arch", {"type": "architecture"})
    ws = arch_meeting.Path(next(e["workspace"] for e in first if e["type"] == "meeting/started"))
    arch_meeting.meet_set_sending(ws, {"enabled": True})
    second = sr.new_meeting(tmp_path / "acme-arch", {})
    ws2 = arch_meeting.Path(next(e["workspace"] for e in second if e["type"] == "meeting/started"))
    assert arch_meeting.meet_state(ws)["sending"]["enabled"]
    assert not arch_meeting.meet_state(ws2)["sending"]["enabled"]
    [e] = arch_meeting.meet_set_sending(ws2, {"enabled": True})
    assert (e["enabled"], e["auto"], e["kinds"]) == (True, False, [])


@scenario("set-meet-sending", "only the host changes it, on this computer; the agent cannot")
def test_agent_cannot_switch():
    refused("forbidden", meet.decide_set_sending, state(), {"enabled": True, "by": "agent run 9"})


def test_switching_off_also_ends_automatic_sending():
    auto = {**ON, "auto": True, "kinds": ["question"]}
    [e] = meet.decide_set_sending(state(auto), {"enabled": False})
    assert (e["enabled"], e["auto"]) == (False, False)


# --- link-meet-tab ----------------------------------------------------------------------------------------------------

@scenario("link-meet-tab", "the host pairs the extension once and the open call is linked")
def test_link():
    link = {"token": CODE, "meeting_code": CALL, "chat": "available"}
    assert meet.decide_link(state(ON), link) == [LINKED]
    assert meet.decide_link(state(ON, LINKED), link) == []           # it asks every second; one event


@scenario("link-meet-tab", "Firefox links the same way as Vivaldi, Chrome and Chromium")
def test_link_firefox():
    assert meet.decide_link(state(ON), {"token": CODE, "meeting_code": CALL, "chat": "available",
                                        "browser": "firefox"}) == [{**LINKED, "browser": "firefox"}]


@scenario("link-meet-tab", "a call whose chat is closed to this participant is linked and says so")
def test_link_closed_chat():
    [e] = meet.decide_link(state(ON), {"token": CODE, "meeting_code": CALL, "chat": "disabled"})
    assert e == {**LINKED, "chat": "disabled"}
    refused("conflict", meet.decide_send, state(ON, e), {"item": "a-12", "text": "Питання"})


@scenario("link-meet-tab", "the host leaves the call and the link ends")
def test_leave():
    assert meet.decide_link(state(ON, LINKED), {"meeting_code": CALL, "left": True}) == [
        {"type": "meet/tab-unlinked", "meeting_code": CALL}]


@scenario("link-meet-tab", "a second call does not take over a linked one")
def test_second_call():
    refused("conflict", meet.decide_link, state(ON, LINKED), {"token": CODE, "meeting_code": "xyz-abcd-efg"})


@scenario("link-meet-tab", "a page without the pairing code is refused")
def test_wrong_code():
    refused("forbidden", meet.decide_link, state(ON), {"token": "wrong", "meeting_code": CALL})
    refused("forbidden", meet.decide_link, state(ON), {"meeting_code": CALL})


# --- preview-meet-message ---------------------------------------------------------------------------------------------

def board(ws, advice=(), language="uk", **sections):
    (ws / "sections").mkdir(exist_ok=True)
    (ws / "board.yaml").write_text(yaml.safe_dump({"type": "architecture", "language": language}))
    (ws / "advice.yaml").write_text(yaml.safe_dump(list(advice), allow_unicode=True))
    for name, items in sections.items():
        (ws / "sections" / f"{name.replace('_', '-')}.yaml").write_text(yaml.safe_dump(items, allow_unicode=True))


@scenario("preview-meet-message", "an advice item becomes its kind and text; evidence, sources and author stay private")
def test_preview_advice(ws):
    board(ws, [{"id": "a-12", "kind": "question", "text": QUESTION, "evidence": ["docs/requirements.org:L42"],
                "sources": ["t-140"], "by": "agent run 9"}])
    assert arch_meeting.meet_preview(ws, "a-12") == {"text": f"Питання: {QUESTION}", "picture": None}


@scenario("preview-meet-message", "a decision the host has not confirmed is marked as a proposal")
def test_preview_proposal(ws):
    board(ws, decisions=[{"id": "i-3", "text": "Черга між API і складом"}])
    assert arch_meeting.meet_preview(ws, "decisions/i-3")["text"] == "Пропозиція рішення: Черга між API і складом"


@scenario("preview-meet-message", "a confirmed decision and an action item with its owner and date")
def test_preview_confirmed_and_action(ws):
    board(ws, decisions=[{"id": "i-3", "text": "Черга між API і складом", "agreement": {"by": "host", "at": "10:24"}}],
          action_items=[{"id": "i-5", "text": "Описати API складу", "owner": "Денис", "due": "2026-12-29"},
                        {"id": "i-6", "text": "Перевірити NFS", "owner": "?", "due": "?"}])
    assert [arch_meeting.meet_preview(ws, r)["text"] for r in ("decisions/i-3", "action-items/i-5", "action-items/i-6")] \
        == ["Рішення: Черга між API і складом", "Доручення: Описати API складу — Денис, до 29.12.2026",
            "Доручення: Перевірити NFS"]


@scenario("preview-meet-message", "in an English meeting the labels are English")
def test_preview_english(ws):
    board(ws, [{"id": "a-13", "kind": "risk", "text": "The queue has no owner"}], language="en")
    assert arch_meeting.meet_preview(ws, "a-13")["text"] == "Risk: The queue has no owner"


def test_advice_without_an_id_gets_a_stable_one_and_an_unknown_item_is_refused(ws):
    item = {"at": "2026-12-22 10:15", "kind": "question", "text": QUESTION}
    board(ws, [item])
    ref = meet.advice_id(item)
    assert re.fullmatch(r"a-[0-9a-f]{7}", ref) and ref == meet.advice_id(dict(item))
    assert arch_meeting.meet_preview(ws, ref)["text"].endswith(QUESTION)
    assert meet.advice_id({**item, "id": "x') || alert(1"}).startswith("a-")
    refused("not-found", arch_meeting.meet_preview, ws, "decisions/i-99")


def png(size=(4, 4)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, "white").save(out, "PNG")
    return out.getvalue()


def with_pictures(ws, source="# title: Черга і склад\na -> b\n"):
    """A board with one diagram and one screen frame."""
    board(ws, [{"id": "a-12", "kind": "question", "text": QUESTION}])
    v = ws / "variants" / "proposal-queue"
    v.mkdir(parents=True)
    (v / "variant.yaml").write_text("id: proposal-queue\ntitle: Черга\nkind: proposal\n")
    (v / "10-inside.d2").write_text(source)
    (ws / "screens").mkdir()
    (ws / "screens" / "2026-12-22_10.03.12.png").write_bytes(png())
    (ws / "screens.jsonl").write_text("".join(json.dumps({"frame": "s-6", **e}) + "\n" for e in (
        {"type": "screen/captured", "file": "screens/2026-12-22_10.03.12.png", "at": "2026-12-22 10:03:12", "line": 1},
        {"type": "screen/frame-stable"})))


@scenario("preview-meet-message", "a diagram is offered as a PNG with its title")
def test_preview_diagram(ws):
    with_pictures(ws)
    seen = arch_meeting.meet_preview(ws, "proposal-queue/10-inside.d2")
    assert (seen["text"], seen["picture"]) == ("Черга і склад", "10-inside.png") and "warning" not in seen


@scenario("preview-meet-message", "a screen frame is private, so the preview warns before it is sent")
def test_preview_frame(ws):
    with_pictures(ws)
    seen = arch_meeting.meet_preview(ws, "s-6")
    assert (seen["text"], seen["picture"], seen["warning"]) == (
        "Екран 10:03", "s-6.png", "знімок екрана може містити зайве; перегляньте його")
    arch_meeting.delete_frame(ws, "s-6")
    refused("not-found", arch_meeting.meet_preview, ws, "s-6")


# --- send-to-meet -----------------------------------------------------------------------------------------------------

@scenario("send-to-meet", "the host sends an advice item as previewed")
def test_send():
    assert meet.decide_send(state(ON, LINKED), {"item": "a-12", "text": f"Питання: {QUESTION}"}) == [
        {"type": "meet/message-queued", "message": "m-1", "item": "a-12", "by": "host",
         "text": f"Питання: {QUESTION}", "meeting_code": CALL}]


@scenario("send-to-meet", "the host's edit goes to the chat; the advice on the board does not change")
def test_send_edited(ws):
    board(ws, [{"id": "a-12", "kind": "question", "text": QUESTION}])
    before = (ws / "advice.yaml").read_text()
    arch_meeting.meet_set_sending(ws, {"enabled": True})
    arch_meeting.meet_append(ws, [LINKED])
    [e] = arch_meeting.meet_send(ws, {"item": "a-12", "text": "Денисе, чи потрібна черга одразу?"})
    assert e["text"] == "Денисе, чи потрібна черга одразу?"
    assert (ws / "advice.yaml").read_text() == before


@scenario("send-to-meet", "a diagram goes with its picture")
def test_send_diagram(ws):
    with_pictures(ws)
    arch_meeting.meet_set_sending(ws, {"enabled": True})
    arch_meeting.meet_append(ws, [{**LINKED, "pictures": True}])
    ref = "proposal-queue/10-inside.d2"
    refused("not-found", arch_meeting.meet_send, ws, {"item": ref, "text": "Черга і склад"})
    refused("not-found", arch_meeting.meet_send, ws, {"item": ref, "text": "Черга і склад"}, "../../board.yaml")
    [e] = arch_meeting.meet_send(ws, {"item": ref, "text": "Черга і склад"}, arch_meeting.meet_picture(ws, png()))
    assert (e["item"], e["text"], e["picture"], e["by"]) == (ref, "Черга і склад", "10-inside.png", "host")
    assert (ws / e["file"]).read_bytes() == png()
    refused("invalid", arch_meeting.meet_picture, ws, b"<svg/>")


def test_a_term_inside_the_diagram_stops_it_and_meets_own_chat_takes_no_picture(ws, monkeypatch):
    with_pictures(ws, "# title: Черга\na: Northwind\n")
    arch_meeting.meet_set_sending(ws, {"enabled": True})
    arch_meeting.meet_append(ws, [LINKED])
    name, ref = arch_meeting.meet_picture(ws, png()), "proposal-queue/10-inside.d2"
    assert "застаріле" in str(refused("conflict", arch_meeting.meet_send, ws, {"item": ref, "text": "Черга"}, name))
    arch_meeting.meet_append(ws, [{**LINKED, "pictures": True}])
    monkeypatch.setattr(arch_meeting, "forbidden_terms", lambda ws: ["Northwind"])
    assert "Northwind" in str(refused("conflict", arch_meeting.meet_send, ws, {"item": ref, "text": "Черга"}, name))
    monkeypatch.setattr(arch_meeting, "forbidden_terms", lambda ws: [])
    own = meet.decide_link(state(ON, LINKED), {"token": CODE, "meeting_code": CALL, "chat": "available",
                                               "pictures": False})
    assert own == [{**LINKED, "pictures": False}]
    arch_meeting.meet_append(ws, own)
    assert "не приймає картинок" in str(refused("conflict", arch_meeting.meet_send, ws, {"item": ref, "text": "Черга"},
                                                name))
    assert arch_meeting.meet_send(ws, {"item": "a-12", "text": "Питання"})


@scenario("send-to-meet", "a forbidden term stops the message until the text is changed")
def test_send_forbidden_term():
    s = state(ON, LINKED, terms=["Northwind"])
    e = refused("conflict", meet.decide_send, s, {"item": "a-14", "text": "Ризик: фронтенд northwind запізнюється"})
    assert "Northwind — not for the customer's screen" in str(e)
    assert meet.decide_send(s, {"item": "a-14", "text": "Ризик: фронтенд запізнюється"})


@scenario("send-to-meet", "an item already sent is sent again only when the host says so")
def test_send_again():
    s = state(ON, LINKED, queued(), {"type": "meet/message-sent", "message": "m-1"})
    refused("conflict", meet.decide_send, s, {"item": "a-12", "text": "Питання"})
    assert meet.decide_send(s, {"item": "a-12", "text": "Питання", "again": True})[0]["message"] == "m-2"
    refused("conflict", meet.decide_send, state(ON, LINKED, queued()), {"item": "a-12", "text": "x", "again": True})


@scenario("send-to-meet", "without a linked call nothing is queued for later")
def test_send_without_call():
    refused("conflict", meet.decide_send, state(ON), {"item": "a-12", "text": "Питання"})


def test_send_too_long_or_empty():
    refused("invalid", meet.decide_send, state(ON, LINKED), {"item": "a-12", "text": "x" * 4001})
    refused("invalid", meet.decide_send, state(ON, LINKED), {"item": "a-12", "text": "  "})


@scenario("send-to-meet", "the agent and an attached session cannot send")
def test_agent_cannot_send():
    refused("forbidden", meet.decide_send, state(ON, LINKED), {"item": "a-12", "text": "Питання", "by": "agent run 9"})


# --- auto-send-to-meet ------------------------------------------------------------------------------------------------

AUTO = {**ON, "auto": True, "kinds": ["question"], "from": "10:20:00"}


@scenario("auto-send-to-meet", "a new question is queued with ten seconds for the host to stop it")
def test_auto_queues():
    text = "[асистент] Питання: Хто веде довідник складів?"
    [e] = meet.decide_auto(state(AUTO, LINKED, queued()), {"item": "a-15", "kind": "question", "text": text,
                                                           "at": "10:21:05"})
    assert (e["type"], e["message"], e["by"], e["text"], e["not_before"]) == (
        "meet/message-queued", "m-2", "auto", text, "10:21:15")
    assert meet.decide_auto(state(AUTO, LINKED, queued("m-1", "a-15")), {"item": "a-15", "kind": "question",
                                                                         "text": text, "at": "10:21:05"}) == []


@pytest.fixture
def auto(ws, monkeypatch):
    """A board linked to a call; `auto(kinds)` switches automatic sending on, `auto.look()` is the board's look."""
    old = {"at": "2026-12-22 10:15", "kind": "question", "text": "Який обсяг на добу?"}

    class Auto:
        def __call__(self, kinds, advice=(old,), **more):
            board(ws, advice, **more)
            arch_meeting.meet_set_sending(ws, {"enabled": True})
            arch_meeting.meet_append(ws, [LINKED])
            arch_meeting.meet_set_sending(ws, {"auto": True, "kinds": kinds})
            return self

        def look(self):
            _events, before = arch_meeting.meet_auto(ws, {})
            return arch_meeting.meet_auto(ws, before)[0]
    a = Auto()
    a.old = old
    return a


@scenario("auto-send-to-meet", "in an English meeting the mark of an automatic message is English")
def test_auto_english(ws, auto):
    auto(["question"], language="en")
    board(ws, [{"at": "2026-12-22 10:21", "kind": "question", "text": "Who owns the warehouse list?"}, auto.old],
          language="en")
    [e] = auto.look()
    assert e["text"] == "[assistant] Question: Who owns the warehouse list?" and e["by"] == "auto"


@scenario("auto-send-to-meet", "a kind the host did not choose is not sent")
def test_auto_other_kind(ws, auto):
    auto(["question"])
    board(ws, [{"at": "2026-12-22 10:22", "kind": "risk", "text": "Черга без власника"}, auto.old])
    assert auto.look() == []
    assert meet.decide_auto(state(AUTO, LINKED), {"item": "a-16", "kind": "risk", "text": "x", "at": "10:22:00"}) == []


@scenario("auto-send-to-meet", "items from before automatic sending was switched on are not sent")
def test_auto_not_the_backlog(ws, auto):
    auto(["question"])
    assert auto.look() == []
    arch_meeting.meet_set_sending(ws, {"auto": False})
    board(ws, [{"at": "2026-12-22 10:30", "kind": "question", "text": "Поки вимкнено"}, auto.old])
    arch_meeting.meet_set_sending(ws, {"auto": True})
    assert auto.look() == []


@scenario("auto-send-to-meet", "a decision goes automatically only after the host confirms it")
def test_auto_decision(ws, auto):
    auto(["agreed-decision"])
    item = {"id": "i-3", "text": "Черга між API і складом"}
    board(ws, [auto.old], decisions=[item])
    assert auto.look() == []
    board(ws, [auto.old], decisions=[{**item, "agreement": {"by": "host", "at": "10:24"}}])
    [e] = auto.look()
    assert (e["item"], e["text"]) == ("decisions/i-3", "[асистент] Рішення: Черга між API і складом")
    assert auto.look() == []


@scenario("auto-send-to-meet", "an item with a forbidden term is held for the host")
def test_auto_held(ws, auto, monkeypatch):
    monkeypatch.setattr(arch_meeting, "forbidden_terms", lambda ws: ["Northwind"])
    auto(["question"])
    new = {"id": "a-17", "at": "2026-12-22 10:25", "kind": "question", "text": "Коли Northwind здасть фронтенд?"}
    board(ws, [new, auto.old])
    assert auto.look() == [{"type": "meet/message-held", "item": "a-17",
                            "reason": "Northwind — not for the customer's screen"}]
    assert auto.look() == []
    assert meet.view(arch_meeting.meet_events(ws))["items"]["a-17"].startswith("затримано: Northwind")
    [e] = arch_meeting.meet_send(ws, {"item": "a-17", "text": "Коли буде фронтенд?"})       # the host rewords it
    assert e["by"] == "host" and meet.view(arch_meeting.meet_events(ws))["items"]["a-17"] == "надсилається…"


def test_advice_the_agent_rewrites_is_not_sent_twice(ws, auto):
    auto(["question"])
    first = {"at": "2026-12-22 10:25", "kind": "question", "text": "Хто веде довідник?"}
    board(ws, [first, auto.old])
    assert len(auto.look()) == 1
    board(ws, [{**first, "text": "Хто веде довідник складів і з якого дня?"}, auto.old])
    assert auto.look() == []
    board(ws, [{**first, "text": "Зовсім інше питання?"}, {**first, "text": "Хто веде довідник складів і з якого дня?"},
               auto.old])
    assert [e["text"] for e in auto.look()] == []                    # still tied to the first one's rewrite: not sure, not sent
    board(ws, [{**first, "at": "2026-12-22 10:26", "text": "Наступне питання?"}, auto.old])
    assert len(auto.look()) == 1


def test_an_item_still_being_written_or_unreadable_waits(ws, auto):
    auto(["question", "risk"])
    new = {"at": "2026-12-22 10:25", "kind": "question", "text": "Хто веде"}
    board(ws, [new, auto.old])
    _e, look = arch_meeting.meet_auto(ws, {})
    board(ws, [{**new, "text": "Хто веде довідник?"}, auto.old])
    events, look = arch_meeting.meet_auto(ws, look)
    assert events == []
    assert [e["text"] for e in arch_meeting.meet_auto(ws, look)[0]] == ["[асистент] Питання: Хто веде довідник?"]
    (ws / "advice.yaml").write_text("- {at: '2026-12-22 10:30', kind: question, text: 'x")
    assert auto.look() == []                                         # «advice.yaml не читається» is not a risk to send


def test_items_met_without_a_call_are_not_kept_for_later(ws, auto):
    auto(["question"])
    arch_meeting.meet_append(ws, [{"type": "meet/tab-unlinked", "meeting_code": CALL}])
    board(ws, [{"at": "2026-12-22 10:25", "kind": "question", "text": "Без дзвінка"}, auto.old])
    assert auto.look() == []
    arch_meeting.meet_append(ws, [LINKED])
    assert auto.look() == []


# --- cancel-meet-message ----------------------------------------------------------------------------------------------

@scenario("cancel-meet-message", "the host stops an automatic message before it leaves")
def test_cancel():
    s = state(AUTO, LINKED, queued("m-2", "a-15", by="auto", not_before="10:21:15"))
    [e] = meet.decide_cancel(s, {"message": "m-2", "at": "10:21:09"})
    assert e == {"type": "meet/message-cancelled", "message": "m-2", "item": "a-15"}
    after = meet.evolve(s, e)
    assert meet.next_message(after, "10:22:00") is None
    assert meet.decide_auto(after, {"item": "a-15", "kind": "question", "text": "x", "at": "10:22:00"}) == []


@scenario("cancel-meet-message", "a message the extension has taken cannot be stopped")
def test_cancel_too_late():
    refused("conflict", meet.decide_cancel, state(AUTO, LINKED, queued("m-2"), {"type": "meet/message-taken",
                                                                                "message": "m-2"}), {"message": "m-2"})


# --- deliver-meet-message ---------------------------------------------------------------------------------------------

@scenario("deliver-meet-message", "the extension types the message into the call's chat and reports it sent")
def test_deliver():
    events = meet.decide_deliver(state(ON, LINKED, queued()),
                                 {"message": "m-1", "seen_in_chat": True, "at": "10:31:04"})
    assert [e["type"] for e in events] == ["meet/message-taken", "meet/message-sent"] and events[1]["at"] == "10:31:04"


@scenario("deliver-meet-message", "an automatic message waits until its ten seconds are over")
def test_deliver_waits():
    s = state(ON, LINKED, queued("m-2", not_before="10:21:15"))
    assert meet.decide_deliver(s, {"message": "m-2", "at": "10:21:09"}) == []
    assert meet.next_message(s, "10:21:09") is None and meet.next_message(s, "10:21:15")["message"] == "m-2"
    by_hand = {**s, "messages": {**s["messages"], "m-3": {"message": "m-3", "status": "queued"}}}
    assert meet.next_message(by_hand, "10:21:09")["message"] == "m-3"        # it does not wait for the automatic one
    assert meet.decide_deliver(s, {"message": "m-2", "at": "10:21:15"})[0]["type"] == "meet/message-taken"


@scenario("deliver-meet-message", "a chat box that is not found fails the message and names the reason")
def test_deliver_no_box():
    events = meet.decide_deliver(state(ON, LINKED, queued()), {"message": "m-1", "error": "chat box not found"})
    assert events[-1] == {"type": "meet/message-failed", "message": "m-1", "reason": "chat box not found"}


@scenario("deliver-meet-message", "a message taken without a result is failed as unknown and never repeated by itself")
def test_deliver_unknown():
    s = state(ON, LINKED, queued(), {"type": "meet/message-taken", "message": "m-1", "at": "10:31:00"})
    assert meet.next_message(s, "9") is None
    [e] = meet.decide_deliver(s, {"message": "m-1", "timeout": "15 s"})
    assert e == {"type": "meet/message-failed", "message": "m-1", "reason": meet.UNKNOWN}
    after = {**s, **meet.evolve(s, e)}
    assert meet.next_message(after, "9") is None
    assert meet.decide_deliver(after, {"message": "m-1", "seen_in_chat": True}) == []


@scenario("deliver-meet-message", "a message queued for one call is not delivered to another")
def test_deliver_other_call():
    s = state(ON, LINKED, queued(), {"type": "meet/tab-unlinked", "meeting_code": CALL},
              {**LINKED, "meeting_code": "xyz-abcd-efg"})
    refused("conflict", meet.decide_deliver, s, {"message": "m-1", "meeting_code": "xyz-abcd-efg"})


def test_time_ends_a_silent_link_and_gives_up_messages():
    s = state(ON, LINKED, queued(), queued("m-2", "a-13"), {"type": "meet/message-taken", "message": "m-1", "at": "x"})
    assert meet.overdue(s, 5, lambda at: 10) == []
    events = meet.overdue(s, 20, lambda at: 40)
    assert [(e["type"], e.get("message")) for e in events] == [
        ("meet/tab-unlinked", None), ("meet/message-failed", "m-1"), ("meet/message-failed", "m-2")]


def test_a_picture_gets_more_time():
    s = state(ON, LINKED, queued(picture="10-inside.png"), {"type": "meet/message-taken", "message": "m-1", "at": "x"})
    assert meet.overdue(s, 40, lambda at: 40) == []
    assert [e["type"] for e in meet.overdue(s, 61, lambda at: 61)] == ["meet/tab-unlinked", "meet/message-failed"]


# --- show-meet-messages -----------------------------------------------------------------------------------------------

@scenario("show-meet-messages", "with the integration off the board looks as it does today")
def test_view_off():
    v = meet.view([])
    assert v["card"] == {"enabled": False} and v["buttons_on_items"] is False


@scenario("show-meet-messages", "the card names the linked call and what is sent automatically")
def test_view_card():
    v = meet.view([{**ON, "auto": True, "kinds": ["question"]}, LINKED])
    assert v["card"] == {"enabled": True, "call": CALL, "chat": "available", "auto": ["питання"]}
    assert v["buttons_on_items"] is True


@scenario("show-meet-messages", "every item shows what happened to it")
def test_view_items():
    v = meet.view([ON, queued(), {"type": "meet/message-sent", "message": "m-1", "at": "2026-12-22 10:31:04"},
                   queued("m-2", "a-15"),
                   {"type": "meet/message-failed", "message": "m-2", "reason": "chat box not found"},
                   {"type": "meet/message-held", "item": "a-17", "reason": "Northwind — not for the customer's screen"}])
    assert v["items"] == {"a-12": "у чаті 10:31", "a-15": "не надіслано: chat box not found",
                          "a-17": "затримано: Northwind — not for the customer's screen"}


@pytest.fixture
def client(ws, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    board(ws, [{"id": "a-12", "kind": "question", "text": QUESTION}], decisions=[{"id": "i-3", "text": "Черга"}])
    with TestClient(arch_meeting.make_app(ws, "sonnet", [], False), base_url="http://127.0.0.1:8790",
                    client=LOCALHOST, headers={"datastar-request": "true"}) as c:
        yield c


def ask(client, **more):
    return client.post("/meet/extension", json={"token": meet.pairing_code(), "meeting_code": CALL,
                                                "chat": "available", **more})


@scenario("show-meet-messages", "the messages are private; the stage and the export do not show them")
def test_messages_are_private(client, ws):
    client.post("/meet/sending/on")
    ask(client)
    client.post("/meet/send", json={"meetitem": "decisions/i-3", "meettext": "Рішення: таємний-рядок"})
    assert arch_meeting.meet_state(ws)["messages"]["m-1"]["text"] == "Рішення: таємний-рядок"
    assert "надсилається" in client.get("/").text
    for page in ("/export", "/stage", "/export/confirmed"):
        text = client.get(page).text
        assert "таємний-рядок" not in text and "Надіслати в Meet" not in text and "надсилається" not in text


def test_from_the_button_to_the_chat(client, ws):
    assert "Надіслати в Meet" not in client.get("/").text
    client.post("/meet/sending/on")
    assert ask(client).json() == {"message": None}
    signals = json.loads(re.search(r"signals (\{.*\})", client.post("/meet/preview/a-12").text)[1])
    assert (signals["meetitem"], signals["meettext"]) == ("a-12", f"Питання: {QUESTION}")
    client.post("/meet/send", json={"meetitem": "a-12", "meettext": f"Питання: {QUESTION}"})
    message = ask(client).json()["message"]
    assert message == {"id": "m-1", "text": f"Питання: {QUESTION}"}
    assert ask(client).json() == {"message": None}                       # taken once
    ask(client, result={"message": "m-1", "seen_in_chat": True})
    assert "у чаті" in client.get("/").text
    ask(client, left=True)
    assert arch_meeting.meet_state(ws)["link"] is None
    log = [json.loads(x)["type"] for x in (ws / ".arch-meeting" / "meet.jsonl").read_text().splitlines()]
    assert log == ["meet/tab-linked", "meet/message-queued", "meet/message-taken", "meet/message-sent",
                   "meet/tab-unlinked"]


def test_other_pages_and_other_computers_cannot_send(client, ws):
    client.post("/meet/sending/on")
    ask(client)
    body = {"meetitem": "a-12", "meettext": "чуже"}
    assert client.post("/meet/send", json=body, headers={"origin": "https://evil.example"}).status_code == 403
    assert client.post("/meet/sending/off", headers={"origin": "https://evil.example"}).status_code == 403
    assert client.post("/meet/send", json=body, headers={"host": "evil.example:8790"}).status_code == 403
    assert client.post("/meet/extension", json={"token": "wrong", "meeting_code": CALL}).status_code == 403
    assert client.post("/meet/extension", json={"meeting_code": CALL, "left": True}).status_code == 403
    assert arch_meeting.meet_state(ws)["messages"] == {} and arch_meeting.meet_state(ws)["link"]
    with TestClient(arch_meeting.make_app(ws, "sonnet", [], False), client=("192.0.2.7", 1)) as remote:
        assert remote.post("/meet/send", json=body).status_code == 403


def test_automatic_sending_from_the_card(client, ws):
    client.post("/meet/sending/on")
    ask(client)
    client.post("/meet/kind/question/on")
    s = arch_meeting.meet_sending(ws)
    assert s["auto"] and s["kinds"] == ["question"] and list(s["seen"]) == ["a-12", "decisions/i-3"]
    arch_meeting.meet_append(ws, [queued("m-1", "a-15", by="auto", not_before="2999-01-01 10:21:15")])
    client.app.state.bump()
    page = client.get("/").text
    assert "Піде в чат Meet" in page and "/meet/cancel/m-1" in page
    assert ask(client).json() == {"message": None}
    assert client.post("/meet/cancel/m-1", headers={"origin": "https://evil.example"}).status_code == 403
    client.post("/meet/cancel/m-1")
    assert "Піде в чат Meet" not in client.get("/").text and "скасовано" in json.dumps(
        meet.view(arch_meeting.meet_events(ws)), ensure_ascii=False)
    client.post("/meet/kind/question/off")
    assert not arch_meeting.meet_sending(ws)["auto"] and arch_meeting.meet_sending(ws)["enabled"]


def test_a_picture_from_the_page_to_the_extension(ws, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    with_pictures(ws)
    with TestClient(arch_meeting.make_app(ws, "sonnet", [], False), base_url="http://127.0.0.1:8790", client=LOCALHOST,
                    headers={"datastar-request": "true"}) as client:
        client.post("/meet/sending/on")
        ask(client, pictures=True)
        assert client.get("/").text.count("Надіслати в Meet</button>") == 3              # advice, diagram, frame
        assert client.post("/meet/picture", content=png(), headers={"origin": "https://evil.example"}).status_code == 403
        assert client.post("/meet/picture", content=b"x").status_code == 400
        name = client.post("/meet/picture", content=png()).text
        client.post("/meet/send", json={"meetitem": "proposal-queue/10-inside.d2", "meettext": "Черга", "meetpng": name})
        message = ask(client, pictures=True).json()["message"]
        assert (message["picture"]["name"], base64.b64decode(message["picture"]["data"])) == ("10-inside.png", png())
        ask(client, pictures=True, result={"message": "m-1", "error": "чат не прийняв картинку"})
        client.post("/meet/send", json={"meetitem": "s-6", "meettext": "Екран 10:03"})
        assert ask(client, pictures=True).json()["message"]["picture"]["name"] == "s-6.png"
