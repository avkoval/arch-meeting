"""Chapter `meet` (review 2026-12-22-meet-chat), step 2: the switch, the linked call, the preview, the button, the
delivery and the marks on the items — text only."""

import json
import re

import pytest
import yaml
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
    assert meet.decide_deliver(s, {"message": "m-2", "at": "10:21:15"})[0]["type"] == "meet/message-taken"


@scenario("deliver-meet-message", "a chat box that is not found fails the message and names the reason")
def test_deliver_no_box():
    events = meet.decide_deliver(state(ON, LINKED, queued()), {"message": "m-1", "error": "chat box not found"})
    assert events[-1] == {"type": "meet/message-failed", "message": "m-1", "reason": "chat box not found"}


@scenario("deliver-meet-message", "a message taken without a result is failed as unknown and never repeated by itself")
def test_deliver_unknown():
    s = state(ON, LINKED, queued(), {"type": "meet/message-taken", "message": "m-1", "at": "10:31:00"})
    assert meet.next_message(s) is None
    [e] = meet.decide_deliver(s, {"message": "m-1", "timeout": "15 s"})
    assert e == {"type": "meet/message-failed", "message": "m-1", "reason": meet.UNKNOWN}
    after = {**s, **meet.evolve(s, e)}
    assert meet.next_message(after) is None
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
