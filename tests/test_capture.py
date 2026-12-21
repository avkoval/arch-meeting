"""Chapter `capture` (review 2026-12-16), step 1 of its implementation order: choose the window, «Знімок», the capture
process and keeping changed frames only. Fake `xdotool`, `import` and `maim` are put first on PATH; a screenshot is a
copy of fake/screen.png."""

import os
import shutil
import stat
import time

import pytest
import yaml
from PIL import Image
from starlette.testclient import TestClient

import arch_meeting
import capture as cap
import processes as px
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
    assert cap.view(cap.read_window(cws), px.snapshot(cws, "capture"), 1)["state"] == \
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
    view = cap.view(cap.read_window(cws), px.snapshot(cws, "capture"), 0)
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
