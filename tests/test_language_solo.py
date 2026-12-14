"""Meeting language, solo mode, the prepared baseline and the source bundle (review
2026-12-14-language-solo-prepare-bundle, batch 5)."""

import json
import sys
import zipfile
from pathlib import Path

import pytest
import yaml

import arch_meeting
import language as lg
import meeting_types as mt
import project as pj
import stage
from conftest import scenario
from meeting_types import DomainError


def board(ws) -> dict:
    return yaml.safe_load((ws / "board.yaml").read_text(encoding="utf-8")) or {}


def log(ws) -> str:
    p = ws / "log.jsonl"
    return p.read_text(encoding="utf-8") if p.exists() else ""


def items(ws, section, rows):
    (ws / "sections").mkdir(exist_ok=True)
    (ws / "sections" / f"{section}.yaml").write_text(yaml.safe_dump(rows, allow_unicode=True), encoding="utf-8")


@pytest.fixture
def recorder(monkeypatch, tmp_path):
    """voice-to-clip as seen by start_listening: the command it is started with and the recording's meta.json."""
    seen = {"popen": None, "folder": None}
    rec = tmp_path / "rec"
    rec.mkdir()

    def meta(**m):
        (rec / "meta.json").write_text(json.dumps(m), encoding="utf-8")
        seen["folder"] = str(rec)

    def popen(cmd, **kw):
        seen["popen"] = cmd
        seen["folder"] = str(rec)

    monkeypatch.setattr(arch_meeting.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(arch_meeting, "recording_folder", lambda: seen["folder"])
    monkeypatch.setattr(arch_meeting.subprocess, "Popen", popen)
    monkeypatch.setattr(arch_meeting.time, "sleep", lambda s: None)
    monkeypatch.setattr(arch_meeting.px, "spawn", lambda ws, name, args: {"pid": 41207})
    seen["meta"] = meta
    return seen


# --- choose-meeting-language -----------------------------------------------------------------------------------------

@scenario("choose-meeting-language", "a new meeting is in English from the start")
def test_init_english(tmp_path):
    ws = tmp_path / "acme-review"
    assert arch_meeting.main(["init", str(ws), "--language", "en"]) == 0
    assert board(ws)["language"] == "en" and arch_meeting.load(ws)["language"] == "en"


@scenario("choose-meeting-language", "a board without a language is Ukrainian, as before")
def test_default_uk(ws):
    arch_meeting.init_workspace(ws)
    assert "language" not in board(ws) and arch_meeting.load(ws)["language"] == "uk"


@scenario("choose-meeting-language", "the host changes the language on the panel; what is already on the board is not translated")
def test_change_language(ws):
    arch_meeting.init_workspace(ws, "feature")
    items(ws, "decisions", [{"id": "i-2", "text": "Черга на RabbitMQ", "status": "open"}])
    events = arch_meeting.choose_language(ws, "en", "127.0.0.1")
    assert events == [{"type": "meeting/language-chosen", "language": "en"}]
    assert board(ws)["language"] == "en" and board(ws)["type"] == "feature"
    assert yaml.safe_load((ws / "sections" / "decisions.yaml").read_text(encoding="utf-8"))[0]["text"] == \
        "Черга на RabbitMQ"
    assert "мова зустрічі: en (з наступного запису і запуску агента)" in log(ws)


@scenario("choose-meeting-language", "an unknown language is refused")
def test_unknown_language(ws):
    arch_meeting.init_workspace(ws)
    with pytest.raises(DomainError) as e:
        arch_meeting.choose_language(ws, "de")
    assert str(e.value) == "invalid: language must be uk or en"


@scenario("choose-meeting-language", "the language is chosen only from this computer")
def test_language_forbidden(ws):
    arch_meeting.init_workspace(ws)
    with pytest.raises(DomainError) as e:
        arch_meeting.choose_language(ws, "en", "192.0.2.7")
    assert e.value.category == "forbidden"


# --- listen-in-language, listen-solo ---------------------------------------------------------------------------------

@scenario("listen-in-language", "a new recording is started in the meeting's language")
def test_record_in_language(ws, recorder):
    arch_meeting.init_workspace(ws)
    arch_meeting.choose_language(ws, "en")
    events = arch_meeting.start_listening(ws, "record")
    assert recorder["popen"] == ["voice-to-clip", "--meeting", "--language", "en"]
    assert events[0]["started"] == "voice-to-clip --meeting --language en"


@scenario("listen-in-language", "attaching follows the recording's own language and says when it differs from the meeting's")
def test_attach_other_language(ws, recorder):
    arch_meeting.init_workspace(ws)
    arch_meeting.choose_language(ws, "en")
    recorder["meta"](mode="meeting", language="uk")
    events = arch_meeting.start_listening(ws, "attach")
    assert recorder["popen"] is None and events[0]["recording_language"] == "uk"
    assert "запис ведеться мовою uk, зустріч — en; розпізнавання не змінюється" in log(ws)


@scenario("listen-solo", "a solo recording takes the microphone only")
def test_record_solo(ws, recorder):
    arch_meeting.init_workspace(ws)
    arch_meeting.set_solo(ws, True)
    arch_meeting.start_listening(ws, "record")
    assert recorder["popen"] == ["voice-to-clip", "--listen", "--language", "uk"]


@scenario("listen-solo", "attaching to a two-channel recording keeps its Me and Them labels")
def test_attach_two_channels_solo(ws, recorder):
    arch_meeting.init_workspace(ws)
    arch_meeting.set_solo(ws, True)
    recorder["meta"](mode="meeting", language="uk")
    events = arch_meeting.start_listening(ws, "attach")
    assert events[0]["channels"] == ["Me", "Them"]
    assert "запис двоканальний: рядки Them лишаються Them" in log(ws)
    listener = arch_meeting.Listener(ws, "attach")
    lines = listener.parse(json.dumps({"n": 1, "who": "them", "start": 0, "text": "Так, черга"}))
    assert lines[0]["who"] == "Them"


# --- write-in-language, think-aloud-run ------------------------------------------------------------------------------

@scenario("write-in-language", "an English meeting gets everything the agent writes in English, the advice and its answer included")
def test_prompt_english(ws):
    arch_meeting.init_workspace(ws)
    arch_meeting.choose_language(ws, "en")
    prompt = arch_meeting.Agent(ws, None, [], lambda: None, runner=False)._prompt([], [])
    assert ("Meeting language: en — write diagram labels, variant texts, section items, advice and your one-line "
            "answer in English") in prompt


@scenario("write-in-language", "a Ukrainian meeting's prompt says nothing new")
def test_prompt_ukrainian(ws):
    arch_meeting.init_workspace(ws)
    prompt = arch_meeting.Agent(ws, None, [], lambda: None, runner=False)._prompt([], [])
    assert "Meeting language" not in prompt and "Solo session" not in prompt


@scenario("think-aloud-run", "a solo run is told it hears one person thinking aloud and may ask them questions in advice")
def test_prompt_solo(ws):
    arch_meeting.init_workspace(ws)
    arch_meeting.set_solo(ws, True)
    agent = arch_meeting.Agent(ws, None, [], lambda: None, runner=False)
    assert "Solo session: one person thinking aloud (Me); decisions they state are theirs — write decided_by: " \
           "speaker" in agent._prompt([], [])
    assert "decided_by: speaker" in agent.instructions() and "advice of kind `question`" in agent.instructions()


@scenario("think-aloud-run", "a decision the speaker states is theirs, with its lines; the agent's own idea stays a proposal")
def test_speaker_label(ws):
    arch_meeting.init_workspace(ws)
    arch_meeting.set_solo(ws, True)
    added = [mt.append_item(ws, "architecture", "decisions", {"text": "Черга на RabbitMQ", "decided_by": "speaker",
                                              "sources": ["t-8"]}),
             mt.append_item(ws, "architecture", "decisions", {"text": "Окрема БД для звітів", "sources": ["t-9"]})]
    assert added[0]["decided_by"] == "speaker" and "decided_by" not in added[1]
    sec = next(s for s in arch_meeting.load(ws)["sections"] if s["id"] == "decisions")
    assert [(i["label"], [s["ref"] for s in i["sources"]]) for i in sec["items"]] == [
        ("рішення автора", ["t-8"]), ("пропозиція", ["t-9"])]


@scenario("think-aloud-run", "decided_by is used only in a solo meeting; with a customer only the host confirms")
def test_decided_by_outside_solo(ws, capsys):
    arch_meeting.init_workspace(ws)
    mt.append_item(ws, "architecture", "decisions", {"text": "Черга на RabbitMQ", "decided_by": "speaker", "sources": ["t-8"]})
    sec = next(s for s in arch_meeting.load(ws)["sections"] if s["id"] == "decisions")
    assert sec["items"][0]["label"] == "пропозиція"
    arch_meeting.check(ws)
    assert "i-1: decided_by: speaker outside a solo meeting" in capsys.readouterr().out


# --- set-solo-mode ---------------------------------------------------------------------------------------------------

@scenario("set-solo-mode", "an architecture meeting becomes a solo session; variants, sections and instructions stay")
def test_set_solo(ws):
    arch_meeting.init_workspace(ws)
    events = arch_meeting.set_solo(ws, True, "127.0.0.1")
    assert events == [{"type": "meeting/solo-set", "solo": True, "sections": ["variants", "decisions", "action-items"]}]
    data = arch_meeting.load(ws)
    assert board(ws)["solo"] is True and data["solo"] and data["meeting_type"] == "architecture"
    assert [s["id"] for s in data["sections"]] == ["decisions", "action-items"]


@scenario("set-solo-mode", "solo is an option of the architecture meeting only")
def test_solo_architecture_only(ws):
    arch_meeting.init_workspace(ws, "daily")
    with pytest.raises(DomainError) as e:
        arch_meeting.set_solo(ws, True)
    assert str(e.value) == "invalid: solo is an option of the architecture meeting"


@scenario("set-solo-mode", "solo is set only from this computer")
def test_solo_forbidden(ws):
    arch_meeting.init_workspace(ws)
    with pytest.raises(DomainError) as e:
        arch_meeting.set_solo(ws, True, "192.0.2.7")
    assert e.value.category == "forbidden"


# --- show-in-language ------------------------------------------------------------------------------------------------

@scenario("show-in-language", "the export of an English meeting has English labels and section titles")
def test_export_english(ws):
    arch_meeting.init_workspace(ws)
    arch_meeting.choose_language(ws, "en")
    mt.append_item(ws, "architecture", "action-items", {"text": "Send the export spec", "owner": "PM", "due": "2026-12-20",
                                        "sources": ["t-3"]})
    mt.append_item(ws, "architecture", "decisions", {"text": "Queue on RabbitMQ", "sources": ["t-4"]})
    page, _ = arch_meeting.export_html(ws)
    for label in ("Contents", "Variant", "Status", "General remarks", "Download remarks", "Decisions",
                  "Action items", "proposal", "owner:"):
        assert label in page, label
    assert '<html lang="en">' in page
    for uk in ("Зміст", "Загальні зауваження", "пропозиція", "відповідальний"):
        assert uk not in page, uk


@scenario("show-in-language", "the confirmed-decisions page of an English meeting is in English")
def test_confirmed_english(ws):
    arch_meeting.init_workspace(ws)
    arch_meeting.choose_language(ws, "en")
    items(ws, "decisions", [{"id": "i-5", "text": "Queue on RabbitMQ", "status": "open",
                             "agreement": {"at": "14:31", "by": "host"}}])
    page = arch_meeting.export_confirmed(ws)
    assert "Confirmed decisions" in page and "Queue on RabbitMQ" in page and "Погоджені" not in page
    items(ws, "decisions", [])
    assert "No confirmed decisions." in arch_meeting.export_confirmed(ws)


@scenario("show-in-language", "the stage of an English meeting labels proposals and agreements in English")
def test_stage_english(ws):
    arch_meeting.init_workspace(ws, "feature")
    arch_meeting.choose_language(ws, "en")
    items(ws, "decisions", [{"id": "i-4", "text": "One database", "status": "open"}])
    data = arch_meeting.load(ws)
    stage.select(ws, data, {"section": "decisions"})
    stage.publish(ws, data, {})
    items(ws, "decisions", [{"id": "i-4", "text": "One database", "status": "open"},
                            {"id": "i-5", "text": "Queue on RabbitMQ", "status": "open",
                             "agreement": {"at": "14:31", "by": "host"}}])
    stage.publish(ws, arch_meeting.load(ws), {})
    view = stage.stage_view(ws)
    assert [i["label"] for i in view["section"]["items"]] == ["proposal", "agreed 14:31"]
    assert view["section"]["title"] == "Decisions" and view["caption"] == "Recorded: Queue on RabbitMQ"
    html = arch_meeting.env.get_template("stage_view.html").render(s=view, L=lg.labels("en"))
    assert "agreed 14:31" in html and "пропозиція" not in html


@scenario("show-in-language", "a Ukrainian meeting's export is unchanged")
def test_export_ukrainian(ws):
    arch_meeting.init_workspace(ws)
    page, _ = arch_meeting.export_html(ws)
    assert '<html lang="uk">' in page and "Зміст" in page and "Варіант" in page and "Статус" in page


# --- prepare-baseline ------------------------------------------------------------------------------------------------

CONTEXT = "# title: Контекст\n# level: C1\n# system: Портал\n# source: docs/architecture.md\nКористувач -> Портал\n"
CONTAINERS = "# title: Контейнери\n# level: C2\n# system: Портал\n# source: docker-compose.yml\nВеб -> API\nAPI -> БД\n"


def drawing(vid="as-is-prepared", context=CONTEXT, also: dict | None = None, containers=CONTAINERS) -> list[str]:
    """A fake one-off run: writes the prepared variant (and, if asked, other files) and answers like Claude Code."""
    files = {f"variants/{vid}/variant.yaml": yaml.safe_dump(
        {"id": vid, "kind": "as-is", "status": "draft", "title": "AS-IS — з документації",
         "sources": ["docs/architecture.md", "docker-compose.yml", "#212"]}, allow_unicode=True),
        f"variants/{vid}/01-context.d2": context, f"variants/{vid}/02-containers.d2": containers, **(also or {})}
    script = ("import sys, json; from pathlib import Path; sys.stdin.read()\n"
              f"for k, v in json.loads({json.dumps(json.dumps(files))}).items():\n"
              "    p = Path(k); p.parent.mkdir(parents=True, exist_ok=True); p.write_text(v, encoding='utf-8')\n"
              "print(json.dumps({'type': 'result', 'result': 'ok', 'session_id': 'x', 'total_cost_usd': 0.4}))")
    return [sys.executable, "-c", script]


@pytest.fixture
def indexed(project):
    ws = project / "meetings" / "m"
    arch_meeting.init_workspace(ws)
    pj.build_index(project, tickets=lambda t, limit=200: [], summarise=lambda b, model="haiku": {})
    return ws, project, pj.read_settings(project)


@scenario("prepare-baseline", "one run draws the AS-IS from the project index into a new baseline, each element with its sources")
def test_prepare(indexed):
    ws, project, settings = indexed
    [e] = arch_meeting.prepare_baseline(ws, project, settings, "sonnet", command=drawing())
    assert e["type"] == "baseline/prepared" and e["variant"] == "as-is-prepared" and e["kind"] == "as-is"
    assert e["diagrams"] == ["01-context.d2", "02-containers.d2"] and e["levels"] == ["C1", "C2"]
    assert e["sources"] == ["docs/architecture.md", "docker-compose.yml", "#212"] and e["provider"] == "claude"
    assert board(ws)["order"][0] == "as-is-prepared"
    assert arch_meeting.read_jsonl(ws / ".arch-meeting" / "runs.jsonl")[-1]["run"] == "prepare"


@scenario("prepare-baseline", "an existing baseline is kept; a repeat prepares a new one next to it")
def test_prepare_again(indexed):
    ws, project, settings = indexed
    arch_meeting.prepare_baseline(ws, project, settings, command=drawing())
    first = (ws / "variants" / "as-is-prepared" / "01-context.d2").read_text(encoding="utf-8")
    [e] = arch_meeting.prepare_baseline(ws, project, settings, command=drawing("as-is-prepared-2"))
    assert e["variant"] == "as-is-prepared-2" and e["kept"] == ["as-is-prepared"]
    assert (ws / "variants" / "as-is-prepared" / "01-context.d2").read_text(encoding="utf-8") == first


@scenario("prepare-baseline", "the run may write only its new variant; anything else it changed is put back and named")
def test_prepare_restores(indexed):
    ws, project, settings = indexed
    before = (ws / "board.yaml").read_text(encoding="utf-8")
    [e] = arch_meeting.prepare_baseline(ws, project, settings, command=drawing(
        also={"sections/decisions.yaml": "- {id: i-1, text: x}\n", "notes.txt": "temp"}))
    assert e["type"] == "baseline/prepared" and e["restored"] == ["notes.txt", "sections/decisions.yaml"]
    assert (ws / "sections" / "decisions.yaml").read_text(encoding="utf-8") == "[]\n"
    assert not (ws / "notes.txt").exists()
    assert (ws / "board.yaml").read_text(encoding="utf-8").startswith(before.split("order:")[0])


@scenario("prepare-baseline", "without a linked project or its index there is nothing to draw from")
def test_prepare_no_index(ws):
    arch_meeting.init_workspace(ws)
    with pytest.raises(DomainError) as e:
        arch_meeting.prepare_baseline(ws, None)
    assert str(e.value) == ("not-found: no project index (arch-meeting index PROJECT, then serve or init with "
                            "--project)")


@scenario("prepare-baseline", "a run that leaves no rendering diagram fails and leaves no half baseline")
def test_prepare_bad_diagram(indexed):
    ws, project, settings = indexed
    broken = "# title: Контекст\nA -> {\n"
    [e] = arch_meeting.prepare_baseline(ws, project, settings, command=drawing(context=broken, containers=broken))
    assert e["type"] == "baseline/prepare-failed" and e["folder"] == "removed" and "as-is-prepared/" in e["error"]
    assert not (ws / "variants" / "as-is-prepared").exists()


@scenario("prepare-baseline", "during the meeting the customer's corrections go to as-is-live, based on the prepared baseline")
def test_prepare_instructions(ws):
    arch_meeting.init_workspace(ws)
    text = arch_meeting.Agent(ws, None, [], lambda: None, runner=False).instructions()
    assert "its `based_on` is the prepared baseline" in text and "never edit it" in text


# --- export-source-bundle --------------------------------------------------------------------------------------------

def variant(ws, vid, files: dict, kind="proposal", status="draft"):
    folder = ws / "variants" / vid
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "variant.yaml").write_text(f"id: {vid}\ntitle: {vid}\nkind: {kind}\nstatus: {status}\n"
                                         "sources: [/home/user/acme/notes.md]\n", encoding="utf-8")
    for name, body in files.items():
        (folder / name).write_text(body, encoding="utf-8")


FLOW = "' title: Обробка\n@startuml\nA -> B\n@enduml\n"


def bundle_ws(ws):
    arch_meeting.init_workspace(ws)
    (ws / "variants" / "example").rename(ws / "variants" / "as-is")
    (ws / "variants" / "as-is" / "variant.yaml").write_text("id: as-is\ntitle: AS-IS\nkind: as-is\nstatus: draft\n",
                                                             encoding="utf-8")
    (ws / "board.yaml").write_text("title: Огляд\ntype: architecture\n", encoding="utf-8")
    variant(ws, "proposal-queue", {"10-inside.d2": "# title: Всередині\nAPI -> Черга\n", "20-flow.puml": FLOW})
    return ws


def names(z: Path) -> list[str]:
    with zipfile.ZipFile(z) as f:
        return sorted(f.namelist())


@scenario("export-source-bundle", "the bundle holds the export page and the diagram sources of the exported variants")
def test_bundle(ws, tmp_path):
    bundle_ws(ws)
    b = arch_meeting.export_bundle(ws, tmp_path / "out.zip")
    assert names(tmp_path / "out.zip") == ["README.txt", "index.html", "sources/as-is/01-context.d2",
                                           "sources/proposal-queue/10-inside.d2", "sources/proposal-queue/20-flow.puml"]
    with zipfile.ZipFile(tmp_path / "out.zip") as f:
        text = "".join(f.read(n).decode() for n in f.namelist())
    assert "variant.yaml" not in " ".join(names(tmp_path / "out.zip")) and "/home/user/acme" not in text
    assert [f for f, _ in b["files"]][:2] == ["index.html", "README.txt"]


@scenario("export-source-bundle", "the bundle follows the same variant filters as the page")
def test_bundle_filters(ws, tmp_path):
    bundle_ws(ws)
    variant(ws, "as-is-live", {"01-live.d2": "A -> B\n"}, kind="as-is")
    variant(ws, "proposal-kafka", {"10-k.d2": "A -> K\n"}, status="rejected")
    b = arch_meeting.export_bundle(ws, tmp_path / "out.zip", skip=["as-is-live"])
    assert b["variants"] == ["as-is", "proposal-queue"]
    assert not any("live" in n or "kafka" in n for n in names(tmp_path / "out.zip"))


@scenario("export-source-bundle", "a workspace file a diagram includes goes with it at the same relative path")
def test_bundle_include(ws, tmp_path):
    bundle_ws(ws)
    (ws / "variants" / "common").mkdir()
    (ws / "variants" / "common" / "style.iuml").write_text("skinparam monochrome true\n", encoding="utf-8")
    (ws / "variants" / "proposal-queue" / "20-flow.puml").write_text(
        "@startuml\n!include ../common/style.iuml\nA -> B\n@enduml\n", encoding="utf-8")
    arch_meeting.export_bundle(ws, tmp_path / "out.zip")
    assert "sources/common/style.iuml" in names(tmp_path / "out.zip")


@scenario("export-source-bundle", "an include from outside the workspace is not copied and is named")
def test_bundle_outside_include(ws, tmp_path):
    bundle_ws(ws)
    (ws / "variants" / "proposal-queue" / "20-flow.puml").write_text(
        "@startuml\n!include ~/plantuml/acme.puml\nA -> B\n@enduml\n", encoding="utf-8")
    b = arch_meeting.export_bundle(ws, tmp_path / "out.zip")
    assert ("proposal-queue/20-flow.puml includes ~/plantuml/acme.puml from outside the workspace: not in the bundle"
            in b["warnings"])


@scenario("export-source-bundle", "the host sees every file and the lines that look private before sending")
def test_bundle_review(ws, tmp_path, capsys):
    bundle_ws(ws)
    (ws / "variants" / "proposal-queue" / "10-inside.d2").write_text(
        "# title: Всередині\nAPI -> Черга\n# TODO уточнити ліцензію\nЧерга -> Склад\n"
        "note: see /home/user/acme/notes.md\n", encoding="utf-8")
    assert arch_meeting.main(["export", str(ws), "--bundle", "-o", str(tmp_path / "out.zip")]) == 0
    out = capsys.readouterr().out
    assert "sources/proposal-queue/10-inside.d2  (" in out and "index.html  (" in out
    assert "review: proposal-queue/10-inside.d2:3 comment" in out
    assert "review: proposal-queue/10-inside.d2:5 local path" in out
    assert "review: proposal-queue/10-inside.d2:1" not in out          # the title header is not private


@scenario("export-source-bundle", "a diagram that does not render is still in the bundle, its source is what can be fixed")
def test_bundle_broken(ws, tmp_path):
    bundle_ws(ws)
    (ws / "variants" / "proposal-queue" / "10-inside.d2").write_text("A -> {\n", encoding="utf-8")
    b = arch_meeting.export_bundle(ws, tmp_path / "out.zip")
    assert "sources/proposal-queue/10-inside.d2" in names(tmp_path / "out.zip")
    assert ("proposal-queue/10-inside.d2: not rendered, the page leaves it out, the source is in the bundle"
            in b["warnings"])


@scenario("export-source-bundle", "the README says which tool renders each format")
def test_bundle_readme(ws, tmp_path):
    bundle_ws(ws)
    arch_meeting.export_bundle(ws, tmp_path / "out.zip")
    with zipfile.ZipFile(tmp_path / "out.zip") as f:
        readme = f.read("README.txt").decode()
    assert ".d2 — D2 (d2)" in readme and ".puml — PlantUML (plantuml)" in readme


@scenario("show-in-language", "the stage of an English meeting labels proposals and agreements in English")
def test_stage_language_switch_is_not_news(ws):
    arch_meeting.init_workspace(ws, "feature")
    items(ws, "decisions", [{"id": "i-4", "text": "One database", "status": "open"}])
    stage.select(ws, arch_meeting.load(ws), {"section": "decisions"})
    stage.publish(ws, arch_meeting.load(ws), {})
    arch_meeting.choose_language(ws, "en")
    [e] = stage.publish(ws, arch_meeting.load(ws), {})
    assert e["changed"] == [] and stage.stage_view(ws)["caption"] is None
    assert stage.stage_view(ws)["section"]["items"][0]["label"] == "proposal"


STREAM = [
    {"type": "system", "subtype": "init"},
    {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read",
                                                   "input": {"file_path": "{ws}/README.md"}}]}},
    {"type": "assistant", "message": {"content": [{"type": "text", "text": "Малюю контекст"},
                                                  {"type": "tool_use", "name": "Write",
                                                   "input": {"file_path": "{ws}/variants/as-is-prepared/01-context.d2"}}]}},
    {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash",
                                                   "input": {"command": "arch-meeting check ."}}]}},
]


@scenario("prepare-baseline", "the terminal shows what the run is doing while it works, and the result at the end")
def test_prepare_progress(indexed):
    ws, project, settings = indexed
    cmd = drawing()
    events = "\n".join(json.dumps(e).replace("{ws}", str(ws)) for e in STREAM)
    cmd[2] = cmd[2].replace("print(json.dumps({'type': 'result'",
                            f"print({events!r}, flush=True); time.sleep(1.2)\nprint(json.dumps({{'type': 'result'")
    cmd[2] = "import time\n" + cmd[2]
    printed = []
    [e] = arch_meeting.prepare_baseline(ws, project, settings, "sonnet", command=cmd, progress=printed.append,
                                        heartbeat=1)
    assert e["type"] == "baseline/prepared"
    assert printed[0].startswith("prepare: as-is-prepared by claude (sonnet), project index ")
    steps = [p.split(" ", 3)[-1] for p in printed[1:-1]]
    assert steps[:3] == ["reads README.md", "writes variants/as-is-prepared/01-context.d2", "runs arch-meeting check ."]
    assert "still working…" in steps
    assert printed[-1].startswith("done in ") and "2 diagrams, 3 sources, $0.40" in printed[-1]


@scenario("prepare-baseline", "the terminal shows what the run is doing while it works, and the result at the end")
def test_streaming_flags_and_codex_progress():
    import providers as pv
    assert pv.streaming("claude", ["claude", "-p", "--output-format", "json"]) == \
        ["claude", "--verbose", "-p", "--output-format", "stream-json"]
    assert pv.streaming("codex", ["codex", "exec", "--json"]) == ["codex", "exec", "--json"]
    run = json.dumps({"type": "item.started", "item": {"type": "command_execution",
                                                        "command": "/usr/bin/zsh -lc 'arch-meeting check .'"}})
    wrote = json.dumps({"type": "item.completed", "item": {"type": "file_change",
                                                           "changes": [{"path": "/w/variants/x/01.d2", "kind": "add"}]}})
    assert pv.progress_line("codex", run, "/w") == ["runs arch-meeting check ."]
    assert pv.progress_line("codex", wrote, "/w") == ["writes variants/x/01.d2"]
