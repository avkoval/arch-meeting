"""Chapter `capture` (review 2026-12-16): choose the window, «Знімок», the capture process, keeping changed frames
only (step 1); the agent sees the frames, the panel shows and deletes them (step 2). Fake `xdotool`, `import` and `maim` are put first on PATH; a screenshot is a
copy of fake/screen.png."""

import json
import os
import shutil
import stat
import sys
import time
import zipfile

import pytest
import yaml
from PIL import Image
from starlette.testclient import TestClient

import arch_meeting
import capture as cap
import meeting_types as mt
import processes as px
import providers as pv
import stage
from conftest import scenario
from meeting_types import DomainError

LOCALHOST = ("127.0.0.1", 50000)
TITLE = "Meet – acme-arch – Chromium"

FAKE_XDOTOOL = """#!/usr/bin/env python
import os, sys
d = os.environ["FAKE_DIR"]
open(d + "/xdotool-calls.log", "a").write(" ".join(sys.argv[1:]) + "\\n")
if sys.argv[1] == "selectwindow":
    print(77594631)                         # 0x4a00007
elif sys.argv[1] == "getwindowname":
    if os.path.exists(d + "/window-gone"):
        sys.exit(1)
    print("Meet – acme-arch – Chromium")
"""

FAKE_SHOT = """#!/usr/bin/env python
import os, shutil, sys
d = os.environ["FAKE_DIR"]
open(d + "/shot-calls.log", "a").write(os.path.basename(sys.argv[0]) + " " + " ".join(sys.argv[1:]) + "\\n")
shutil.copy(d + "/screen.png", sys.argv[-1])
"""


def screen(path, white=0):
    """A 160×90 black screenshot with the first `white` pixels white (160×90 is the compared size: no scaling)."""
    img = Image.new("L", (160, 90))
    img.putdata([255] * white + [0] * (160 * 90 - white))
    img.save(path)


@pytest.fixture
def fake(tmp_path, monkeypatch):
    d = tmp_path / "fake"
    d.mkdir()
    for name, body in (("xdotool", FAKE_XDOTOOL), ("import", FAKE_SHOT), ("maim", FAKE_SHOT)):
        (d / name).write_text(body)
        (d / name).chmod((d / name).stat().st_mode | stat.S_IEXEC)
    screen(d / "screen.png")
    monkeypatch.setenv("PATH", f"{d}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_DIR", str(d))
    monkeypatch.setattr(cap, "os_name", lambda: "linux")
    return d


@pytest.fixture
def cws(ws, fake):
    arch_meeting.init_workspace(ws, "architecture")
    yield ws
    try:
        px.terminate(ws, "capture", wait=5)
    except DomainError:
        pass


def chosen(ws):
    cap.write_window(ws, {"window": "0x4a00007", "title": TITLE, "tool": "xdotool selectwindow"})


def lines(ws, n):
    arch_meeting.append_transcript(ws, [{"t": "10:00", "who": "Me", "text": f"рядок {i}"} for i in range(n)])


def frames_log(ws, *events):
    for e in events:
        arch_meeting.append_jsonl(ws / cap.LOG, e)


def wait_for(cond, timeout=15.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if cond():
            return True
        time.sleep(0.1)
    raise AssertionError("condition not met in time")


# --- choose-capture-window -----------------------------------------------------------------------------------------

@scenario("choose-capture-window", "on Linux the host clicks the meeting window once; its id and title are kept")
def test_choose_window_on_linux(cws):
    events = arch_meeting.choose_window(cws)
    assert events == [{"type": "capture/window-chosen", "window": "0x4a00007", "title": TITLE,
                       "tool": "xdotool selectwindow", "written_to": ".arch-meeting/capture.yaml"}]
    assert cap.read_window(cws) == {"window": "0x4a00007", "title": TITLE, "tool": "xdotool selectwindow"}
    assert "вибрано вікно зустрічі «Meet" in arch_meeting.read_jsonl(cws / "log.jsonl")[-1]["text"]


@scenario("choose-capture-window", "without a capture tool the panel says what to install")
def test_choose_without_xdotool(cws, monkeypatch):
    monkeypatch.setattr(arch_meeting.shutil, "which", lambda name: None)
    with pytest.raises(DomainError) as e:
        arch_meeting.choose_window(cws)
    assert str(e.value) == ("not-found: xdotool not found (pacman -S xdotool), or set capture.command in the project "
                            "settings")


@scenario("choose-capture-window", "the window is chosen only from this computer")
def test_choose_remote(cws, fake):
    with pytest.raises(DomainError) as e:
        arch_meeting.choose_window(cws, client="192.0.2.7")
    assert e.value.category == "forbidden"
    assert not (fake / "xdotool-calls.log").exists()          # nobody was asked to click


# --- take-screenshot -----------------------------------------------------------------------------------------------

@scenario("take-screenshot", "one shot of the chosen window, stamped with the transcript line it was taken at")
def test_one_shot(cws):
    chosen(cws)
    lines(cws, 140)
    frames_log(cws, *({"type": "screen/captured", "frame": f"s-{n}"} for n in range(1, 7)))
    events = arch_meeting.shoot_screen(cws, at="2026-12-16 10:03:12")
    assert events == [{"type": "screen/captured", "frame": "s-7", "file": "screens/2026-12-16_10.03.12.png",
                       "at": "2026-12-16 10:03:12", "line": "t-140", "by": "host", "stable": True,
                       "command": "import -window 0x4a00007 screens/2026-12-16_10.03.12.png"}]
    assert (cws / "screens" / "2026-12-16_10.03.12.png").is_file()
    assert arch_meeting.capture_frames(cws)["s-7"]["line"] == "t-140"


@scenario("take-screenshot", "a manual shot is kept even when nothing changed on the screen")
def test_manual_shot_kept(cws, fake):
    chosen(cws)
    (cws / "screens").mkdir()
    shutil.copy(fake / "screen.png", cws / "screens" / "2026-12-16_10.03.12.png")
    frames_log(cws, {"type": "screen/captured", "frame": "s-7", "file": "screens/2026-12-16_10.03.12.png"})
    e = arch_meeting.shoot_screen(cws, at="2026-12-16 10:03:20")[0]
    assert (e["frame"], e["by"], e["stable"]) == ("s-8", "host", True)
    assert list(arch_meeting.capture_frames(cws)) == ["s-7", "s-8"]


@scenario("take-screenshot", "the settings may name another capture command")
def test_settings_command(cws, project, fake):
    settings = project / ".arch-meeting-settings.yaml"
    settings.write_text(settings.read_text() + "capture:\n  command: 'maim -i {window} {file}'\n")
    arch_meeting.board_set(cws, "project", str(project))
    chosen(cws)
    e = arch_meeting.shoot_screen(cws, at="2026-12-16 10:03:12")[0]
    assert e["command"] == "maim -i 0x4a00007 screens/2026-12-16_10.03.12.png"
    assert (fake / "shot-calls.log").read_text().startswith("maim -i 0x4a00007 ")


@scenario("take-screenshot", "a shot with no window chosen asks for one")
def test_shot_without_window(cws):
    with pytest.raises(DomainError) as e:
        arch_meeting.shoot_screen(cws)
    assert str(e.value) == "not-found: no window chosen; use «Вибрати вікно»"


# --- start-capture -------------------------------------------------------------------------------------------------

@scenario("start-capture", "the capture process shoots the chosen window every 5 seconds")
def test_start_capture(cws):
    chosen(cws)
    events = arch_meeting.start_capture(cws)
    e = events[0]
    assert (e["type"], e["every_s"], e["pid_file"]) == ("capture/started", 5, ".arch-meeting/capture.pid")
    assert px.read_record(cws, "capture")["pid"] == e["pid"] and px.alive(e["pid"], "capture")
    wait_for(lambda: "s-1" in arch_meeting.capture_frames(cws))
    assert arch_meeting.capture_frames(cws)["s-1"]["by"] == "capture"
    assert cap.view(cap.read_window(cws), px.snapshot(cws, "capture"), arch_meeting.capture_frames(cws))["state"] == \
        f"стежить за «{TITLE}» кожні 5 с"


@scenario("start-capture", "the interval comes from the settings or the command line")
def test_start_interval_from_settings(cws, project):
    settings = project / ".arch-meeting-settings.yaml"
    settings.write_text(settings.read_text() + "capture:\n  every_s: 10\n")
    arch_meeting.board_set(cws, "project", str(project))
    chosen(cws)
    assert arch_meeting.start_capture(cws)[0]["every_s"] == 10
    arch_meeting.stop_capture(cws)
    assert arch_meeting.start_capture(cws, every_s=3)[0]["every_s"] == 3


@scenario("start-capture", "a second capture process for the same workspace is refused")
def test_second_capture(cws):
    chosen(cws)
    pid = arch_meeting.start_capture(cws)[0]["pid"]
    with pytest.raises(DomainError) as e:
        arch_meeting.start_capture(cws)
    assert str(e.value) == f"conflict: capture already runs (pid {pid})"


@scenario("start-capture", "without a chosen window the start asks for one")
def test_start_without_window(cws):
    with pytest.raises(DomainError) as e:
        arch_meeting.start_capture(cws)
    assert str(e.value) == "not-found: no window chosen; use «Вибрати вікно»"


# --- stop-capture --------------------------------------------------------------------------------------------------

@scenario("stop-capture", "the host stops the capture; frames already taken stay")
def test_stop_capture(cws, fake):
    chosen(cws)
    (cws / "screens").mkdir()
    shutil.copy(fake / "screen.png", cws / "screens" / "2026-12-16_10.01.00.png")    # the window shows it still
    frames_log(cws, {"type": "screen/captured", "frame": "s-9", "file": "screens/2026-12-16_10.01.00.png"})
    pid = arch_meeting.start_capture(cws)[0]["pid"]
    wait_for(lambda: "getwindowname" in fake.joinpath("xdotool-calls.log").read_text()
             if fake.joinpath("xdotool-calls.log").exists() else False)
    events = arch_meeting.stop_capture(cws)
    assert events == [{"type": "capture/stopped", "by": "host", "pid": pid, "frames": 9}]
    assert not px.alive(pid, "capture") and (cws / "screens" / "2026-12-16_10.01.00.png").is_file()


@scenario("stop-capture", "a closed window stops the capture and the panel says so")
def test_window_gone(cws, fake):
    chosen(cws)
    pid = arch_meeting.start_capture(cws)[0]["pid"]
    (fake / "window-gone").touch()                           # the call ends while capture runs
    wait_for(lambda: not px.alive(pid, "capture"))
    view = cap.view(cap.read_window(cws), px.snapshot(cws, "capture"), {})
    assert view["error"] == "вікно зустрічі закрито — виберіть вікно знову" and not view["on"]
    log = arch_meeting.read_jsonl(cws / "log.jsonl")[-1]
    assert log["who"] == "capture" and log["text"].endswith("вікно зустрічі закрито — виберіть вікно знову")


# --- keep-changed-frames -------------------------------------------------------------------------------------------

def tick(given, **command):
    fr = cap.frames(given)
    return cap.decide_tick({"last": list(fr.values())[-1] if fr else None, "last_frame": cap.last_number(fr)},
                           command)


@scenario("keep-changed-frames", "a frame is kept only when the window looks different from the last kept frame")
def test_unchanged_skipped():
    given = [{"type": "screen/captured", "frame": "s-3", "file": "screens/2026-12-16_10.01.00.png"}]
    assert tick(given, at="2026-12-16 10:01:05", changed=0.004) == [
        {"type": "capture/tick-skipped", "reason": "unchanged", "threshold": "1%"}]


@scenario("keep-changed-frames", "a changed frame is kept and stamped with the transcript line")
def test_changed_kept():
    given = [{"type": "screen/captured", "frame": "s-3"}]
    assert tick(given, at="2026-12-16 10:01:10", changed=0.12, line=131) == [
        {"type": "screen/captured", "frame": "s-4", "file": "screens/2026-12-16_10.01.10.png",
         "at": "2026-12-16 10:01:10", "line": "t-131", "by": "capture", "stable": False}]


@scenario("keep-changed-frames", "a frame becomes stable when the window has not changed for 6 seconds")
def test_becomes_stable():
    given = [{"type": "screen/captured", "frame": "s-4", "at": "2026-12-16 10:01:10", "stable": False}]
    assert tick(given, at="2026-12-16 10:01:16", changed=0.002) == [{"type": "screen/frame-stable", "frame": "s-4"}]
    assert tick(given, at="2026-12-16 10:01:15", changed=0.002)[0]["type"] == "capture/tick-skipped"


@scenario("keep-changed-frames", "while someone draws, intermediate frames are replaced, not piled up")
def test_replaced_while_drawing():
    given = [{"type": "screen/captured", "frame": "s-4", "at": "2026-12-16 10:01:10", "stable": False}]
    e = tick(given, at="2026-12-16 10:01:15", changed=0.03)[0]
    assert (e["type"], e["frame"], e["replaced"], e["stable"]) == ("screen/captured", "s-4", True, False)
    assert cap.frames(given + [e])["s-4"]["file"] == "screens/2026-12-16_10.01.15.png"


def test_ticks_keep_replace_and_remove_files(cws, fake):
    """The capture process's shots against real images: kept, stable, a new frame, the replaced file removed."""
    chosen(cws)
    shot = lambda at: arch_meeting.capture_tick(cws, "0x4a00007", cap.COMMANDS["linux"], f"2026-12-16 {at}")
    assert shot("10:01:00")[0]["frame"] == "s-1"
    assert shot("10:01:06") == [{"type": "screen/frame-stable", "frame": "s-1"}]
    screen(fake / "screen.png", white=1728)                  # 12 % of the pixels change
    assert shot("10:01:10")[0]["frame"] == "s-2"
    screen(fake / "screen.png", white=2160)                  # still drawing: 3 % more
    assert shot("10:01:15")[0]["replaced"] is True
    assert sorted(p.name for p in (cws / "screens").iterdir()) == ["2026-12-16_10.01.00.png",
                                                                    "2026-12-16_10.01.15.png"]
    assert not (cws / ".arch-meeting" / "capture-tick.png").exists()


def test_panel_buttons_and_shot(cws):
    """The panel offers «Вибрати вікно»; with a window chosen, «Знімок» and «Стежити за вікном»; the shot works."""
    with TestClient(arch_meeting.make_app(cws, "sonnet", [], False), client=LOCALHOST) as client:
        page = client.get("/").text
        assert "Вибрати вікно" in page and "Стежити за вікном" not in page
        chosen(cws)                                          # e.g. by `capture --choose`: the board redraws
        wait_for(lambda: "Стежити за вікном" in client.get("/").text)
        page = client.get("/").text
        assert "Знімок" in page and "Стежити за вікном" in page and f"вікно «{TITLE}», не стежить" in page
        assert client.post("/control/capture-shot").status_code == 204
    assert "s-1" in arch_meeting.capture_frames(cws)
    assert yaml.safe_load((cws / cap.WINDOW).read_text())["window"] == "0x4a00007"


# --- agent-sees-frames ---------------------------------------------------------------------------------------------

def stable_frames(ws, *frames):
    """Stable frames (id, time, line) with 2554×1349 screenshots, as the capture process leaves them."""
    (ws / "screens").mkdir(exist_ok=True)
    for frame, at, line in frames:
        file = cap.frame_file(f"2026-12-16 {at}")
        Image.new("RGB", (2554, 1349), "white").save(ws / file)
        frames_log(ws, {"type": "screen/captured", "frame": frame, "file": file, "at": f"2026-12-16 {at}",
                        "line": line, "by": "capture", "stable": False},
                   {"type": "screen/frame-stable", "frame": frame})


def headless(ws):
    """The board's agent with a CLI that answers at once; the prompt it got is in .arch-meeting/last-prompt.txt."""
    agent = arch_meeting.Agent(ws, "sonnet", [], lambda: None, enabled=True, runner=False)
    reply = {"type": "result", "is_error": False, "result": "ок", "session_id": "s-1"}
    agent._command = lambda: [sys.executable, "-c", f"import sys; sys.stdin.read(); print({json.dumps(reply)!r})"]
    return agent


def prompt(ws):
    return (ws / ".arch-meeting" / "last-prompt.txt").read_text(encoding="utf-8")


@pytest.fixture
def aws(ws):
    arch_meeting.init_workspace(ws, "architecture")
    lines(ws, 140)
    return ws


@scenario("agent-sees-frames", "a run gets the new stable frames with their times, at most two, scaled down")
def test_run_gets_frames(aws):
    stable_frames(aws, ("s-4", "10:01:10", "t-131"), ("s-5", "10:02:40", "t-137"), ("s-6", "10:03:12", "t-140"))
    agent = headless(aws)
    lines(aws, 1)                                            # t-141
    agent._run()
    text = prompt(aws)
    assert "screen s-6 at 10:03:12 (after t-140): screens/2026-12-16_10.03.12.png" in text
    assert "screen s-5 at 10:02:40 (after t-137)" in text and "screen s-4 at" not in text
    assert "older frames: open them if needed: s-4 screens/2026-12-16_10.01.10.png" in text
    with Image.open(aws / ".arch-meeting" / "frames" / "s-6.png") as copy:
        assert max(copy.size) == 1600
    run = arch_meeting.read_jsonl(aws / ".arch-meeting" / "runs.jsonl")[-1]
    assert run["frames"] == ["s-5", "s-6"] and run["frames_named"] == ["s-4"]


def test_codex_gets_frames_as_images(aws):
    stable_frames(aws, ("s-6", "10:03:12", "t-140"))
    agent = headless(aws)
    agent.provider, agent.frames = "codex", agent.new_frames()
    assert "s-6 at 10:03:12 (after t-140): screens/2026-12-16_10.03.12.png — attached to this prompt" in \
        agent._prompt([], [], agent.frames)
    cmd = pv.codex_command("codex", "i", None, None, images=["/ws/.arch-meeting/frames/s-6.png"])
    assert cmd[-2:] == ["--image=/ws/.arch-meeting/frames/s-6.png", "-"]


@scenario("agent-sees-frames", "what the agent takes from a frame cites it as a source")
def test_frame_cited_as_source(aws):
    stable_frames(aws, ("s-6", "10:03:12", "t-140"))
    stored = mt.add_item("architecture", "decisions", {"text": "Черга між API і складом", "based_on": ["t-140", "s-6"]})
    assert stored["sources"] == ["t-140", "s-6"]
    (aws / "sections").mkdir(exist_ok=True)
    (aws / "sections" / "decisions.yaml").write_text(yaml.safe_dump([stored], allow_unicode=True), encoding="utf-8")
    item = next(s for s in arch_meeting.load(aws)["sections"] if s["id"] == "decisions")["items"][0]
    line, screen_ = item["sources"]
    assert (line["line"], line["who"]) == ("t-140", "Me")
    assert (screen_["screen"], screen_["at"], screen_["text"]) == ("s-6", "10:03:12", "екран 10:03:12")


@scenario("agent-sees-frames", "a stable frame starts a run by itself when nobody speaks, within the agent's pace")
def test_frame_starts_run(aws):
    agent = headless(aws)
    agent.processed = 140
    assert not agent._due()
    stable_frames(aws, ("s-7", "10:03:30", "t-140"))
    assert agent._due() and not agent.lines
    agent._run()
    assert arch_meeting.read_jsonl(aws / ".arch-meeting" / "runs.jsonl")[-1]["frames"] == ["s-7"]
    assert any("знімків екрана: 1" in e.get("text", "") for e in arch_meeting.read_jsonl(aws / "log.jsonl"))
    assert not agent._due()
    agent.auto = False                                       # «Авто» off: frames wait like lines
    stable_frames(aws, ("s-8", "10:04:00", "t-140"))
    assert not agent._due()


@scenario("agent-sees-frames", "a frame is given to the agent once")
def test_frame_given_once(aws):
    stable_frames(aws, ("s-5", "10:02:40", "t-137"), ("s-6", "10:03:12", "t-140"))
    headless(aws)._run()
    lines(aws, 1)                                            # t-142
    agent = headless(aws)                                    # a restarted agent process reads agent.yaml
    agent._run()
    assert "New screen frames" not in prompt(aws) and "frames" not in \
        arch_meeting.read_jsonl(aws / ".arch-meeting" / "runs.jsonl")[-1]


# --- show-captured-frames ------------------------------------------------------------------------------------------

@scenario("show-captured-frames", "the panel shows the capture state and the latest frames as thumbnails")
def test_panel_thumbnails(cws, fake):
    chosen(cws)
    (cws / "screens").mkdir()
    shutil.copy(fake / "screen.png", cws / "screens" / "2026-12-16_10.03.12.png")    # the window shows it still
    frames_log(cws, {"type": "screen/captured", "frame": "s-6", "file": "screens/2026-12-16_10.03.12.png",
                     "at": "2026-12-16 10:03:12", "stable": False}, {"type": "screen/frame-stable", "frame": "s-6"})
    arch_meeting.start_capture(cws)
    view = cap.view(cap.read_window(cws), px.snapshot(cws, "capture"), arch_meeting.capture_frames(cws))
    assert view["state"] == f"стежить за «{TITLE}» кожні 5 с"
    assert view["thumbs"] == [{"frame": "s-6", "at": "10:03:12", "stable": True}]
    with TestClient(arch_meeting.make_app(cws, "sonnet", [], False), client=LOCALHOST) as client:
        page = client.get("/").text
        assert "Знімок" in page and "Не стежити" in page and 'src="/screen/s-6.png?10:03:12"' in page
        assert client.get("/screen/s-6.png").headers["content-type"] == "image/png"
        assert client.post("/screen/s-6/delete").status_code == 204                  # ✕ on the thumbnail
        assert arch_meeting.capture_frames(cws)["s-6"]["deleted"]
    with TestClient(arch_meeting.make_app(cws, "sonnet", [], False), client=("192.0.2.7", 50000)) as remote:
        assert remote.get("/screen/s-6.png").status_code == 403


@scenario("show-captured-frames", "frames are private, like the transcript; never on the stage or in the export")
def test_frames_private(aws, tmp_path):
    stable_frames(aws, ("s-6", "10:03:12", "t-140"))
    stored = mt.add_item("architecture", "decisions", {"text": "Черга", "sources": ["t-140", "s-6"]})
    (aws / "sections" / "decisions.yaml").write_text(yaml.safe_dump([stored], allow_unicode=True), encoding="utf-8")
    page, _ = arch_meeting.export_html(aws, sources=True)
    assert "screens/" not in page and "екран 10:03:12" not in page
    arch_meeting.export_bundle(aws, tmp_path / "b.zip")
    assert not [n for n in zipfile.ZipFile(tmp_path / "b.zip").namelist() if "screen" in n]
    public = json.dumps(stage.public(arch_meeting.load(aws)), ensure_ascii=False)
    assert "s-6" not in public and "screens/" not in public


# --- delete-frame --------------------------------------------------------------------------------------------------

@scenario("delete-frame", "the host deletes a frame that should not be kept; the file is removed, references say so")
def test_delete_frame(aws):
    stable_frames(aws, ("s-6", "10:03:12", "t-140"))
    stored = mt.add_item("architecture", "decisions", {"text": "Черга", "sources": ["t-140", "s-6"]})
    (aws / "sections" / "decisions.yaml").write_text(yaml.safe_dump([stored], allow_unicode=True), encoding="utf-8")
    headless(aws).frame_copy(arch_meeting.capture_frames(aws)["s-6"])           # the agent's copy exists
    events = arch_meeting.delete_frame(aws, "s-6")
    assert events == [{"type": "screen/frame-deleted", "frame": "s-6", "file": "screens/2026-12-16_10.03.12.png",
                       "file_removed": True, "sources_show": "s-6 (видалено)"}]
    assert not (aws / "screens" / "2026-12-16_10.03.12.png").exists()
    assert not (aws / ".arch-meeting" / "frames" / "s-6.png").exists()
    item = next(s for s in arch_meeting.load(aws)["sections"] if s["id"] == "decisions")["items"][0]
    assert item["sources"][1]["text"] == "s-6 (видалено)"
    assert headless(aws).new_frames() == []                  # nor does the agent get it
    with TestClient(arch_meeting.make_app(aws, "sonnet", [], False), client=LOCALHOST) as client:
        assert client.get("/screen/s-6.png").status_code == 404


@scenario("delete-frame", "the agent cannot delete a frame")
def test_agent_cannot_delete(aws):
    stable_frames(aws, ("s-6", "10:03:12", "t-140"))
    with pytest.raises(DomainError) as e:
        arch_meeting.delete_frame(aws, "s-6", by="agent run 9")
    assert e.value.category == "forbidden" and (aws / "screens" / "2026-12-16_10.03.12.png").is_file()
