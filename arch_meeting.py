#!/usr/bin/env python
"""arch-meeting: a live architecture-discussion board.

A workspace folder holds architecture variants (``variants/<id>/variant.yaml`` plus diagram files in any format
``diagrams.py`` renders). The server shows one tab per variant, compares two side by side, zooms a diagram, and
pushes every change of the workspace to all open pages over Datastar SSE. A sidebar sends requests to an AI agent
(Claude Code headless, one resumed session) and follows the meeting transcript from voice-to-clip; the agent answers
into ``advice.yaml`` and proposes changes as new variant folders. See AGENTS.md.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from pathlib import Path

import yaml
from jinja2 import Environment, FileSystemLoader, select_autoescape

import diagrams

HERE = Path(__file__).resolve().parent
UI = HERE / "arch_meeting_ui"
INSTRUCTIONS = HERE / "AGENTS.md"
STATE = ".arch-meeting"
STATUSES = ("draft", "discussed", "preferred", "rejected")
KINDS = ("as-is", "to-be", "proposal", "alternative")
TITLE = re.compile(r"^\s*(?:'|#|%%|//)\s*title:\s*(.+?)\s*$")
EXT = {ext: fmt for fmt, spec in diagrams.FORMATS.items() for ext in spec["ext"]}


def now() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def read_yaml(path: Path, default):
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except yaml.YAMLError as exc:
        if isinstance(default, dict):
            return {"__error__": f"{path.name}: {exc}"}
        return [{"text": f"{path.name} не читається: {exc}", "kind": "risk"}]
    return default if data is None else data


def read_jsonl(path: Path) -> list[dict]:
    out = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    except FileNotFoundError:
        pass
    return [o for o in out if isinstance(o, dict)]


def append_jsonl(path: Path, item: dict) -> None:
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(item, ensure_ascii=False) + "\n")


def state_dir(ws: Path) -> Path:
    d = ws / STATE
    d.mkdir(exist_ok=True)
    if not (d / ".gitignore").exists():
        (d / ".gitignore").write_text("*\n")
    return d


# --- workspace ---------------------------------------------------------------------------------------------------

def diagram_title(path: Path, text: str) -> str:
    for line in text.splitlines()[:3]:
        if m := TITLE.match(line):
            return m.group(1)
    return path.stem


def _list(meta: dict, key: str) -> list[str]:
    value = meta.get(key)
    if isinstance(value, list):
        return [str(x) for x in value]
    return [str(value)] if value else []


def load_variant(folder: Path) -> dict:
    meta = read_yaml(folder / "variant.yaml", {})
    if not isinstance(meta, dict):
        meta = {"__error__": "variant.yaml is not a mapping"}
    found = []
    for p in sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in EXT):
        text = p.read_text(encoding="utf-8", errors="replace")
        fmt = EXT[p.suffix.lower()]
        found.append({"file": p.name, "path": str(p), "format": fmt, "title": diagram_title(p, text), "text": text,
                      "key": hashlib.sha256(f"{fmt}\0{text}".encode()).hexdigest()[:20]})
    mtimes = [p.stat().st_mtime for p in [folder, *folder.iterdir()]]
    return {
        "id": folder.name, "title": str(meta.get("title") or folder.name), "kind": str(meta.get("kind") or "proposal"),
        "status": str(meta.get("status") or "draft"), "summary": str(meta.get("summary") or "").strip(),
        "based_on": meta.get("based_on"), "pros": _list(meta, "pros"), "cons": _list(meta, "cons"),
        "questions": _list(meta, "questions"), "changes": _list(meta, "changes"), "sources": _list(meta, "sources"),
        "error": meta.get("__error__"), "diagrams": found, "updated": max(mtimes), "folder": str(folder),
    }


def load(ws: Path) -> dict:
    board = read_yaml(ws / "board.yaml", {})
    board = board if isinstance(board, dict) else {}
    vdir = ws / "variants"
    folders = {p.name: p for p in vdir.iterdir() if p.is_dir() and not p.name.startswith(".")} if vdir.exists() else {}
    order = [v for v in (board.get("order") or []) if v in folders]
    order += sorted((v for v in folders if v not in order), key=lambda v: folders[v].stat().st_ctime)
    advice = read_yaml(ws / "advice.yaml", [])
    advice = [a for a in advice if isinstance(a, dict)] if isinstance(advice, list) else []
    return {
        "title": board.get("title") or ws.name, "subtitle": board.get("subtitle") or "",
        "variants": [load_variant(folders[v]) for v in order], "advice": advice,
        "log": read_jsonl(ws / "log.jsonl")[-60:][::-1],
    }


# --- rendering ---------------------------------------------------------------------------------------------------

SVG: dict[str, str] = {}
ERRORS: dict[str, str] = {}
_render_lock = threading.Lock()


def render_all(data: dict, ws: Path) -> None:
    """Every diagram of the workspace to SVG (memory + disk cache); a failed one keeps its error."""
    with _render_lock:
        todo = [d for v in data["variants"] for d in v["diagrams"] if d["key"] not in SVG and d["key"] not in ERRORS]
        puml = {d["key"]: d["text"] for d in todo if d["format"] == "plantuml"}
        results = diagrams.render_plantuml_batch(puml, ws) if puml else {}
        for d in todo:
            if d["format"] != "plantuml":
                results[d["key"]] = diagrams.render(d["format"], d["text"], ws)
        for key, r in results.items():
            if r.get("svg"):
                SVG[key] = r["svg"]
            else:
                ERRORS[key] = r.get("error") or "not rendered"
    for v in data["variants"]:
        for d in v["diagrams"]:
            d["ok"] = d["key"] in SVG
            d["error"] = ERRORS.get(d["key"])


def check(ws: Path) -> int:
    data = load(ws)
    render_all(data, ws)
    bad = 0
    for v in data["variants"]:
        if v["error"]:
            bad += 1
            print(f"ERROR {v['id']}/variant.yaml: {v['error']}")
        if v["kind"] not in KINDS:
            print(f"WARN  {v['id']}: kind '{v['kind']}' is not one of {', '.join(KINDS)}")
        for d in v["diagrams"]:
            if d["ok"]:
                print(f"ok    {v['id']}/{d['file']}  ({d['title']})")
            else:
                bad += 1
                print(f"ERROR {v['id']}/{d['file']}: {d['error']}")
    print(f"{len(data['variants'])} variants, {sum(len(v['diagrams']) for v in data['variants'])} diagrams, "
          f"{bad} errors")
    return 1 if bad else 0


env = Environment(loader=FileSystemLoader(UI / "templates"), autoescape=select_autoescape(["html"]))
env.globals.update(
    KIND_LABEL={"as-is": "AS-IS", "to-be": "TO-BE (ТЗ)", "proposal": "Пропозиція", "alternative": "Альтернатива"},
    STATUS_LABEL={"draft": "чернетка", "discussed": "обговорено", "preferred": "обрано", "rejected": "відхилено"},
    ADVICE_LABEL={"suggestion": "порада", "risk": "ризик", "question": "питання", "argument": "аргумент",
                  "answer": "відповідь"},
    STATUSES=STATUSES,
    fresh=lambda ts, seconds=180: time.time() - ts < seconds,
)


# --- the agent ---------------------------------------------------------------------------------------------------

class Agent:
    """Runs Claude Code headless in the workspace, one run at a time, on typed requests and new transcript lines."""

    TRANSCRIPT_QUIET = 12      # seconds of silence before transcript-only lines start a run
    TRANSCRIPT_BATCH = 10      # or this many new lines

    def __init__(self, ws: Path, model: str | None, sources: list[Path], on_change, enabled: bool = True):
        self.ws, self.model, self.sources, self.on_change, self.enabled = ws, model, sources, on_change, enabled
        st = read_yaml(state_dir(ws) / "agent.yaml", {})
        st = st if isinstance(st, dict) else {}
        self.session = st.get("session")
        self.done: set[str] = set(st.get("done") or [])
        self.lines: list[dict] = []         # transcript lines not yet given to the agent
        self.last_line = 0.0
        self.running = False
        self.started = None
        self.error = None
        self.last = None
        self.auto = True                    # transcript lines start runs by themselves
        self.wake = threading.Event()
        self.proc: subprocess.Popen | None = None
        threading.Thread(target=self._loop, daemon=True).start()

    def save(self):
        (state_dir(self.ws) / "agent.yaml").write_text(
            yaml.safe_dump({"session": self.session, "done": sorted(self.done)}, allow_unicode=True), encoding="utf-8")

    def pending(self) -> list[dict]:
        return [r for r in read_jsonl(self.ws / "requests.jsonl") if r.get("id") not in self.done]

    def heard(self, lines: list[dict]) -> None:
        self.lines.extend(lines)
        self.last_line = time.time()
        self.wake.set()

    def view(self) -> dict:
        return {"enabled": self.enabled, "running": self.running, "error": self.error, "last": self.last,
                "pending": len(self.pending()), "heard": len(self.lines), "session": bool(self.session),
                "auto": self.auto, "started": self.started, "model": self.model or "default"}

    def _due(self) -> bool:
        if not self.enabled or self.running:
            return False
        if self.pending():
            return True
        if self.lines and self.auto:
            return len(self.lines) >= self.TRANSCRIPT_BATCH or time.time() - self.last_line > self.TRANSCRIPT_QUIET
        return False

    def _loop(self):
        while True:
            self.wake.wait(5)
            self.wake.clear()
            if self._due():
                try:
                    self._run()
                except Exception as exc:          # keep the loop alive whatever happens
                    self.error = f"{type(exc).__name__}: {exc}"
                    self.running = False
                    self.on_change()

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()

    def reset(self):
        self.session = None
        self.save()

    def _prompt(self, requests: list[dict], lines: list[dict]) -> str:
        data = load(self.ws)
        variants = "\n".join(f"- {v['id']} [{v['kind']}, {v['status']}] {v['title']} — diagrams: "
                             f"{', '.join(d['file'] for d in v['diagrams']) or 'none'}" for v in data["variants"])
        parts = [f"Time: {now()}", f"Workspace (your cwd): {self.ws}",
                 f"Source material (read-only): {', '.join(map(str, self.sources)) or 'none'}",
                 f"Diagram formats that render here: {', '.join(diagrams.available())}",
                 f"Variants now:\n{variants or '(none)'}"]
        if requests:
            parts.append("Requests typed by the people in the meeting (handle every one):\n" + "\n".join(
                f"- [{r['id']}] {r.get('at', '')} (open tab: {r.get('tab') or '-'}"
                f"{', comparing ' + ' vs '.join(map(str, r['compare'])) if r.get('compare') else ''}): {r['text']}"
                for r in requests))
        if lines:
            parts.append("New meeting transcript lines (Me = our side, Them = the customer):\n" + "\n".join(
                f"[{l.get('t', '')}] {l.get('who', '?')}: {l.get('text', '')}" for l in lines))
        parts.append("Do the work in the workspace files now (see your instructions), run `arch-meeting check .` if "
                     "you touched diagrams, then answer with ONE short line in Ukrainian saying what you changed.")
        return "\n\n".join(parts)

    def _command(self) -> list[str]:
        exe = shutil.which("claude")
        if not exe:
            raise RuntimeError("claude is not on PATH")
        allowed = ["Read", "Write", "Edit", "Glob", "Grep", "Bash(arch-meeting:*)", "Bash(plantuml:*)", "Bash(d2:*)",
                   "Bash(dot:*)", "Bash(cp:*)", "Bash(mkdir:*)", "Bash(ls:*)", "Bash(pandoc:*)", "Bash(rg:*)"]
        cmd = [exe, "-p", "--output-format", "json", "--permission-mode", "acceptEdits",
               "--allowedTools", *allowed, "--strict-mcp-config", "--mcp-config", '{"mcpServers": {}}',
               "--append-system-prompt", INSTRUCTIONS.read_text(encoding="utf-8")]
        for s in self.sources:
            cmd += ["--add-dir", str(s)]
        if self.model:
            cmd += ["--model", self.model]
        if self.session:
            cmd += ["--resume", self.session]
        return cmd

    def _run(self):
        requests, lines = self.pending(), self.lines[:]
        self.lines = self.lines[len(lines):]
        self.running, self.error, self.started = True, None, now()
        what = ", ".join(filter(None, [f"запитів: {len(requests)}" if requests else "",
                                       f"рядків розмови: {len(lines)}" if lines else ""]))
        append_jsonl(self.ws / "log.jsonl", {"at": now(), "who": "runner", "text": f"Агент працює ({what})"})
        self.on_change()
        prompt = self._prompt(requests, lines)
        (state_dir(self.ws) / "last-prompt.txt").write_text(prompt, encoding="utf-8")
        self.proc = subprocess.Popen(self._command(), cwd=self.ws, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True)
        try:
            out, err = self.proc.communicate(prompt, timeout=900)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            out, err = "", "timeout after 900 s"
        code = self.proc.returncode
        (state_dir(self.ws) / "last-run.json").write_text(out or err or "", encoding="utf-8")
        result = None
        try:
            res = json.loads(out)
            result = res.get("result")
            self.session = res.get("session_id") or self.session
            if res.get("is_error"):
                self.error = str(result or res.get("subtype"))
        except (json.JSONDecodeError, TypeError):
            self.error = (err or out or f"exit code {code}").strip()[-400:]
            if self.session and "session" in (err or "").lower():
                self.session = None          # a stale session: the next run starts fresh
        if code != 0 and not self.error:
            self.error = f"exit code {code}: {(err or '').strip()[-300:]}"
        if self.error:
            self.lines = lines + self.lines  # the transcript lines go again with the next run
        else:
            self.done.update(r["id"] for r in requests)
        self.save()
        self.last = now()
        self.running = False
        append_jsonl(self.ws / "log.jsonl", {"at": now(), "who": "agent", "error": bool(self.error),
                                             "text": (result or self.error or "(без відповіді)").strip()[:1500]})
        self.on_change()


# --- following the meeting -----------------------------------------------------------------------------------------

class Listener:
    """Follows the voice-to-clip meeting transcript and hands new lines to the agent."""

    def __init__(self, ws: Path, agent: Agent, on_change):
        self.ws, self.agent, self.on_change = ws, agent, on_change
        self.on = False
        self.status = "вимкнено"
        self.recent: list[dict] = []
        st = read_yaml(state_dir(ws) / "listen.yaml", {})
        st = st if isinstance(st, dict) else {}
        self.cursor = int(st.get("cursor") or 0)
        self.folder = st.get("folder")

    def view(self) -> dict:
        return {"on": self.on, "status": self.status, "recent": self.recent[-8:], "cursor": self.cursor,
                "available": bool(shutil.which("voice-to-clip"))}

    def _vtc(self, *args, timeout=90) -> subprocess.CompletedProcess:
        return subprocess.run(["voice-to-clip", "meeting", *args], capture_output=True, text=True, timeout=timeout)

    def start(self, record: bool) -> str:
        if not shutil.which("voice-to-clip"):
            return "voice-to-clip не знайдено"
        if "recording" not in self._vtc("status", timeout=20).stdout:
            if not record:
                return "Запис не йде: натисніть «Записувати і слухати»"
            subprocess.Popen(["voice-to-clip", "--meeting"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
            for _ in range(15):
                time.sleep(1)
                if "recording" in self._vtc("status", timeout=20).stdout:
                    break
        folder = self._vtc("path", timeout=20).stdout.strip()
        if folder != self.folder:              # another meeting: from its beginning
            self.folder, self.cursor = folder, 0
        if not self.on:
            self.on = True
            threading.Thread(target=self._loop, daemon=True).start()
        self.status = "слухаю"
        self.on_change()
        return ""

    def stop(self, stop_recording: bool = False):
        self.on = False
        self.status = "вимкнено"
        if stop_recording:
            self._vtc("stop", timeout=20)
        self.on_change()

    def _save(self):
        (state_dir(self.ws) / "listen.yaml").write_text(yaml.safe_dump({"cursor": self.cursor, "folder": self.folder}),
                                                        encoding="utf-8")

    def parse(self, stdout: str) -> list[dict]:
        new = []
        for raw in stdout.splitlines():
            raw = raw.strip()
            if m := re.match(r"^cursor:\s*(\d+)", raw):
                self.cursor = max(self.cursor, int(m.group(1)))
                continue
            if m := re.match(r"^status:\s*(\w+)", raw):
                self.status = "слухаю" if m.group(1) == "recording" else "запис зупинено"
                continue
            try:
                item = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not isinstance(item, dict):
                continue
            if isinstance(item.get("cursor"), int):
                self.cursor = max(self.cursor, item["cursor"])
            if isinstance(item.get("status"), str) and "text" not in item:
                self.status = "слухаю" if item["status"] == "recording" else "запис зупинено"
            if "text" not in item:
                continue
            self.cursor = max(self.cursor, int(item.get("n") or 0))
            start = float(item.get("start") or 0)
            new.append({"t": f"{int(start // 60):02d}:{int(start % 60):02d}",
                        "who": {"me": "Me", "them": "Them"}.get(str(item.get("who")), str(item.get("who") or "?")),
                        "text": str(item["text"]).strip()})
        return new

    def _loop(self):
        while self.on:
            try:
                run = self._vtc("tail", "--since", str(self.cursor), "--wait", "20", "--json", timeout=60)
            except subprocess.TimeoutExpired:
                continue
            if not self.on:
                break
            new = self.parse(run.stdout)
            if new:
                self.recent = (self.recent + new)[-30:]
                self._save()
                with (self.ws / "transcript.md").open("a", encoding="utf-8") as f:
                    f.writelines(f"[{l['t']}] {l['who']}: {l['text']}\n" for l in new)
                self.agent.heard(new)
                self.on_change()
            elif run.returncode != 0:
                self.status = f"помилка voice-to-clip: {(run.stderr or '').strip()[:160]}"
                self.on_change()
                time.sleep(5)


# --- server ------------------------------------------------------------------------------------------------------

def make_app(ws: Path, model: str | None, sources: list[Path], agent_on: bool):
    from datastar_py.starlette import DatastarResponse, read_signals
    from datastar_py.starlette import ServerSentEventGenerator as SSE
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import FileResponse, HTMLResponse, Response
    from starlette.routing import Route
    from watchfiles import awatch

    rev = {"n": 0, "view": None, "view_n": -1}
    lock = asyncio.Lock()

    def bump():
        rev["n"] += 1

    agent = Agent(ws, model, sources, bump, enabled=agent_on)
    listener = Listener(ws, agent, bump)

    def build_view() -> dict:
        data = load(ws)
        render_all(data, ws)
        data["agent"] = agent.view()
        data["listen"] = listener.view()
        data["pending"] = agent.pending()
        return data

    async def view() -> dict:
        async with lock:
            if rev["view_n"] != rev["n"]:
                n = rev["n"]
                rev["view"] = await asyncio.to_thread(build_view)
                rev["view_n"] = n
            return rev["view"]

    def fragments(data: dict) -> list:
        return [SSE.patch_elements(env.get_template(name).render(**data))
                for name in ("tabs.html", "panels.html", "side.html")]

    async def page(request: Request):
        data = await view()
        ids = [v["id"] for v in data["variants"]] or [""]
        tobe = next((v["id"] for v in data["variants"] if v["kind"] == "to-be"), ids[0])
        prop = next((v["id"] for v in data["variants"] if v["kind"] == "proposal"), ids[min(1, len(ids) - 1)])
        asset_rev = int(max(f.stat().st_mtime for f in (UI / "static").iterdir()))
        return HTMLResponse(env.get_template("page.html").render(**data, first=ids[0], left=tobe, right=prop,
                                                                 asset_rev=asset_rev))

    async def updates(request: Request):
        async def stream():
            seen = -1
            last_beat = time.time()
            while not await request.is_disconnected():
                if seen != rev["n"]:
                    seen = rev["n"]
                    for ev in fragments(await view()):
                        yield ev
                    last_beat = time.time()
                elif time.time() - last_beat > 15:
                    yield SSE.patch_signals({"beat": int(time.time())})
                    last_beat = time.time()
                await asyncio.sleep(0.4)
        return DatastarResponse(stream())

    async def svg(request: Request):
        body = SVG.get(request.path_params["key"])
        if body is None:
            return Response("not rendered", status_code=404)
        return Response(body, media_type="image/svg+xml", headers={"Cache-Control": "max-age=31536000, immutable"})

    async def static(request: Request):
        name = request.path_params["name"]
        path = UI / "static" / name
        if "/" in name or not path.is_file():
            return Response(status_code=404)
        return FileResponse(path, headers={"Cache-Control": "no-cache"})

    async def ask(request: Request):
        signals = await read_signals(request) or {}
        text = str(signals.get("ask") or "").strip()
        if not text:
            return DatastarResponse(SSE.patch_signals({"flash": "Порожній запит"}))
        append_jsonl(ws / "requests.jsonl", {
            "id": uuid.uuid4().hex[:8], "at": now(), "tab": signals.get("tab"), "text": text,
            "compare": [signals.get("left"), signals.get("right")] if signals.get("cmp") else None})
        agent.wake.set()
        bump()
        return DatastarResponse(SSE.patch_signals({"ask": "", "flash": "Надіслано агенту"}))

    async def hear(request: Request):
        """Transcript lines typed or scripted on this computer (a test, or the fallback when voice-to-clip fails)."""
        if request.client and request.client.host not in ("127.0.0.1", "::1"):
            return Response(status_code=403)
        body = await request.json()
        lines = [{"t": str(l.get("t") or time.strftime("%M:%S")), "who": str(l.get("who") or "Them"),
                  "text": str(l.get("text") or "").strip()} for l in body.get("lines", []) if l.get("text")]
        if lines:
            listener.recent = (listener.recent + lines)[-30:]
            with (ws / "transcript.md").open("a", encoding="utf-8") as f:
                f.writelines(f"[{l['t']}] {l['who']}: {l['text']}\n" for l in lines)
            agent.heard(lines)
            bump()
        return Response(f"{len(lines)} lines\n")

    async def set_status(request: Request):
        vid, status = request.path_params["vid"], request.path_params["status"]
        path = ws / "variants" / vid / "variant.yaml"
        if status not in STATUSES or not path.is_file() or "/" in vid or vid.startswith("."):
            return Response(status_code=400)
        text = path.read_text(encoding="utf-8")
        if re.search(r"(?m)^status:.*$", text):
            text = re.sub(r"(?m)^status:.*$", f"status: {status}", text, count=1)
        else:
            text = text.rstrip("\n") + f"\nstatus: {status}\n"
        path.write_text(text, encoding="utf-8")
        append_jsonl(ws / "log.jsonl", {"at": now(), "who": "people", "text": f"{vid}: статус → {status}"})
        bump()
        return DatastarResponse([])

    async def control(request: Request):
        what = request.path_params["what"]
        msg = ""
        if what in ("listen", "record"):
            msg = await asyncio.to_thread(listener.start, what == "record")
        elif what in ("unlisten", "stoprecord"):
            await asyncio.to_thread(listener.stop, what == "stoprecord")
        elif what == "agent-on":
            agent.enabled = True
            agent.wake.set()
        elif what == "agent-off":
            agent.enabled = False
        elif what == "agent-stop":
            agent.stop()
        elif what == "agent-reset":
            agent.reset()
            msg = "Наступний запуск агента почне нову сесію"
        elif what == "agent-now":
            agent.last_line = 0
            agent.wake.set()
        elif what in ("auto-on", "auto-off"):
            agent.auto = what == "auto-on"
            agent.wake.set()
        else:
            return Response(status_code=404)
        bump()
        return DatastarResponse(SSE.patch_signals({"flash": msg}) if msg else [])

    async def watcher():
        async for _changes in awatch(ws, watch_filter=lambda _c, p: f"/{STATE}" not in p
                                     and not p.endswith(("~", ".swp", "#")) and "/.#" not in p):
            bump()

    async def ticker():                  # the "fresh" badges and the agent's running time go stale by themselves
        while True:
            await asyncio.sleep(30)
            bump()

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        tasks = [asyncio.create_task(watcher()), asyncio.create_task(ticker())]
        yield
        for t in tasks:
            t.cancel()

    routes = [Route("/", page), Route("/updates", updates), Route("/svg/{key}.svg", svg),
              Route("/static/{name}", static), Route("/ask", ask, methods=["POST"]),
              Route("/status/{vid}/{status}", set_status, methods=["POST"]),
              Route("/control/{what}", control, methods=["POST"]), Route("/hear", hear, methods=["POST"])]
    app = Starlette(routes=routes, lifespan=lifespan)
    app.state.agent, app.state.listener = agent, listener
    return app


# --- command line --------------------------------------------------------------------------------------------------

def init_workspace(ws: Path) -> None:
    v = ws / "variants" / "example"
    v.mkdir(parents=True, exist_ok=True)
    if not (ws / "board.yaml").exists():
        (ws / "board.yaml").write_text("title: Архітектура\nsubtitle: ''\norder: [example]\n", encoding="utf-8")
    if not (ws / "advice.yaml").exists():
        (ws / "advice.yaml").write_text("[]\n", encoding="utf-8")
    if not (v / "variant.yaml").exists():
        (v / "variant.yaml").write_text("id: example\ntitle: Приклад\nkind: proposal\nstatus: draft\nsummary: |\n"
                                        "  Опис варіанту.\npros: []\ncons: []\nquestions: []\nsources: []\n",
                                        encoding="utf-8")
        (v / "01-context.d2").write_text("# title: Контекст\nКористувач -> Портал: HTTPS\nПортал -> БД\n",
                                         encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="arch-meeting", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="run the board (http://127.0.0.1:PORT)")
    s.add_argument("workspace", type=Path)
    s.add_argument("--port", type=int, default=8790)
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--open", action="store_true")
    s.add_argument("--model", default=os.environ.get("ARCH_MEETING_MODEL", "sonnet"),
                   help="Claude model for the agent (default: sonnet, or ARCH_MEETING_MODEL)")
    s.add_argument("--source", type=Path, action="append", default=[],
                   help="read-only source folder for the agent, repeatable (default: the workspace's parent)")
    s.add_argument("--no-agent", action="store_true", help="start with the agent paused")
    c = sub.add_parser("check", help="render every diagram; exit 1 on errors")
    c.add_argument("workspace", type=Path)
    a = sub.add_parser("ask", help="queue a request for the agent of the board")
    a.add_argument("workspace", type=Path)
    a.add_argument("text")
    a.add_argument("--tab", default=None)
    h = sub.add_parser("hear", help="send transcript lines to the running board's agent (test / fallback)")
    h.add_argument("lines", nargs="+", help='"[mm:ss] Them: text" or plain text (then --who)')
    h.add_argument("--who", default="Them")
    h.add_argument("--port", type=int, default=8790)
    i = sub.add_parser("init", help="create an empty workspace")
    i.add_argument("workspace", type=Path)
    args = ap.parse_args(argv)
    if args.cmd == "hear":
        import urllib.request
        lines = []
        for raw in args.lines:
            m = re.match(r"^\[(\d{1,2}:\d{2})\]\s*(\w+)\s*:\s*(.+)$", raw, re.DOTALL)
            lines.append({"t": m.group(1), "who": m.group(2), "text": m.group(3)} if m else {"who": args.who, "text": raw})
        req = urllib.request.Request(f"http://127.0.0.1:{args.port}/hear", method="POST",
                                     data=json.dumps({"lines": lines}).encode(), headers={"Content-Type": "application/json"})
        print(urllib.request.urlopen(req).read().decode().strip())
        return 0
    ws = args.workspace.expanduser().resolve()
    if args.cmd == "init":
        init_workspace(ws)
        print(ws)
        return 0
    if not ws.is_dir():
        ap.error(f"{ws} is not a folder (arch-meeting init {ws})")
    if args.cmd == "check":
        return check(ws)
    if args.cmd == "ask":
        append_jsonl(ws / "requests.jsonl", {"id": uuid.uuid4().hex[:8], "at": now(), "tab": args.tab,
                                             "text": args.text})
        return 0
    import uvicorn
    sources = [p.expanduser().resolve() for p in args.source] or [ws.parent]
    app = make_app(ws, args.model, sources, not args.no_agent)
    url = f"http://{args.host}:{args.port}/"
    print(f"arch-meeting: {url}  workspace {ws}  agent model {args.model}  {diagrams.summary_line()}")
    if args.open:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning", timeout_graceful_shutdown=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
