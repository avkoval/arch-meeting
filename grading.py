"""Grading the agent on scripted meetings (review 2026-12-14 D9, model chapter `grading`).

A fixture folder holds ``transcript.md`` (lines in the board's ``[time] who: text`` form), optionally
``requests.jsonl`` (``{"at_line": 18, "text": …}``) and a seed ``workspace/``, and ``expect.yaml``::

    type: architecture             # meeting type of the replay workspace (when there is no seed)
    checkpoint_timeout: 300        # seconds the agent has to become idle at a checkpoint
    pause: {from_line: 20, to_line: 26}     # the agent is paused while these lines arrive (a delayed run)
    checkpoints:
      - after_line: 12
        must: [{section: decisions, text: Solr}, {variant: as-is-live, diagram_has: Solr}]
        must_not: [{anywhere: true, text: Keycloak}]
        latency: [{line: 7, text: Solr}]      # recorded pace: seconds from line 7 to "Solr" on the board

``arch-meeting grade FIXTURE`` copies the seed into a temporary folder and runs the real agent runner there, with no
project and no tracker; the fixture folder is never written to. Checks are text matches, no model judges (D8).
"""

from __future__ import annotations

import datetime
import json
import re
import shutil
import tempfile
import time
from pathlib import Path

import yaml

from meeting_types import DomainError

TIMEOUT = 300           # seconds per checkpoint (D9)
MAX_COST = 30.0         # dollars; about 10× a synthetic grade (review 2026-12-14-c4-grading, question 3)
MAX_TOKENS = 20_000_000  # for a provider that reports no cost (Codex; review 2026-12-14-lanes-provider D4)


# --- start-grade -------------------------------------------------------------------------------------------------

def _seconds(stamp: str) -> float:
    parts = [float(p) for p in re.findall(r"\d+(?:\.\d+)?", stamp)][-3:]
    total = 0.0
    for p in parts:
        total = total * 60 + p
    return total


def load_fixture(folder: Path) -> dict:
    """The fixture as data; refused when it cannot give a fair grade (start-grade)."""
    folder = Path(folder)
    expect_file = folder / "expect.yaml"
    if not expect_file.is_file():
        raise DomainError("invalid", "expect.yaml not found in the fixture")
    expect = yaml.safe_load(expect_file.read_text(encoding="utf-8")) or {}
    from arch_meeting import LINE, read_jsonl
    lines = []
    for raw in (folder / "transcript.md").read_text(encoding="utf-8").splitlines():
        if m := LINE.match(raw.strip()):
            lines.append({"t": m.group(1), "who": m.group(2).strip(), "text": m.group(3), "s": _seconds(m.group(1))})
    requests = read_jsonl(folder / "requests.jsonl")
    checkpoints = expect.get("checkpoints") or []
    if not checkpoints:
        raise DomainError("invalid", "expect.yaml has no checkpoints")
    for cp in checkpoints:
        after = int(cp["after_line"])
        if after > len(lines):
            raise DomainError("invalid", f"checkpoint after line {after}: the transcript has {len(lines)} lines")
        for item in (cp.get("must") or []) + (cp.get("must_not") or []) + (cp.get("latency") or []):
            if item.get("line") and int(item["line"]) > after:          # no evidence from the future
                raise DomainError("invalid", f"checkpoint after line {after} refers to line {item['line']}")
    return {"name": folder.name, "folder": folder, "lines": lines, "requests": requests, "checkpoints": checkpoints,
            "type": expect.get("type") or "architecture", "pause": expect.get("pause"),
            "timeout": float(expect.get("checkpoint_timeout") or TIMEOUT)}


def start(folder: Path, pace: str = "accelerated", model: str | None = "sonnet", max_cost: float = MAX_COST,
          tmp: Path | None = None, provider: str = "claude", max_tokens: int = MAX_TOKENS,
          lanes: str = "one") -> tuple[dict, dict]:
    """grade/start: the fixture checked, its seed copied to an isolated workspace. Returns (event, fixture)."""
    import providers as pv
    fixture = load_fixture(folder)
    if provider not in pv.PROVIDERS:
        raise DomainError("invalid", "provider must be claude or codex")
    if not shutil.which(provider):
        raise DomainError("not-found", f"{pv.NAMES[provider]} not found")
    import arch_meeting
    root = Path(tempfile.mkdtemp(prefix="arch-meeting-grade-", dir=tmp))
    ws = root / "ws"
    seed = Path(folder) / "workspace"
    if seed.is_dir():
        shutil.copytree(seed, ws)
    else:
        arch_meeting.init_workspace(ws, fixture["type"])
    (ws / "transcript.md").unlink(missing_ok=True)
    (ws / "requests.jsonl").unlink(missing_ok=True)
    grade = f"g-{datetime.datetime.now():%Y-%m-%d-%H%M%S}"
    event = {"type": "grade/started", "grade": grade, "fixture": fixture["name"], "pace": pace, "model": model,
             "provider": provider, "lanes": lanes, "max_cost_usd": max_cost, "max_tokens": max_tokens, "workspace": str(ws), "lines": len(fixture["lines"]),
             "requests": len(fixture["requests"]), "checkpoints": len(fixture["checkpoints"]),
             "project": "none", "tracker": "none"}
    return event, fixture


# --- check-checkpoint --------------------------------------------------------------------------------------------

def board(ws: Path) -> dict:
    """What a checkpoint looks at: section items, variant texts and diagram sources, advice."""
    import arch_meeting
    data = arch_meeting.load(ws)
    variants = {}
    for v in data["variants"]:
        meta = (Path(v["folder"]) / "variant.yaml")
        variants[v["id"]] = {"meta": meta.read_text(encoding="utf-8") if meta.is_file() else "",
                             "diagrams": {d["file"]: d["text"] for d in v["diagrams"]}}
    return {"sections": {s["id"]: s["items"] for s in data["sections"]}, "variants": variants,
            "advice": data["advice"]}


def _found(b: dict, e: dict) -> list[tuple[str, str]]:
    """(place, text) of everything on the board that matches one expectation; ``text`` may be a list of spellings
    of the same fact (5 серверів, п’ять серверів), any of which counts."""
    wanted = e.get("text") or e.get("diagram_has") or ""
    if isinstance(wanted, list):
        return next((hits for w in wanted if (hits := _found(b, {**e, "text": w, "diagram_has": None}))), [])
    text = str(wanted).casefold()
    hits = []
    if e.get("section") or e.get("anywhere"):
        for sid, items in b["sections"].items():
            if e.get("section") and sid != e["section"]:
                continue
            hits += [(sid, i["text"]) for i in items if text in str(i.get("text", "")).casefold()
                     and (not e.get("status") or i.get("status", "open") == e["status"])]
    if e.get("variant") or e.get("anywhere"):
        for vid, v in b["variants"].items():
            if e.get("variant") and vid != e["variant"]:
                continue
            sources = list(v["diagrams"].items()) + ([] if e.get("diagram_has") else [("variant.yaml", v["meta"])])
            hits += [(f"{vid}/{name}", e.get("text") or e.get("diagram_has")) for name, body in sources
                     if text in body.casefold()]
    if e.get("advice") or e.get("anywhere"):
        kind = e.get("advice") if isinstance(e.get("advice"), str) else None
        hits += [("advice", a.get("text", "")) for a in b["advice"]
                 if (not kind or a.get("kind") == kind) and text in str(a.get("text", "")).casefold()]
    return hits


def check(b: dict, checkpoint: dict) -> list[str]:
    """grade/check: the failed checks of one checkpoint (empty = passed)."""
    failures = []
    for e in checkpoint.get("must") or []:
        if not _found(b, e):
            where = e.get("section") or e.get("variant") or ("advice" if e.get("advice") else "the board")
            wanted = e.get("text") or e.get("diagram_has")
            wanted = " | ".join(wanted) if isinstance(wanted, list) else wanted
            failures.append(f'{where} has no "{wanted}"')
    for e in checkpoint.get("must_not") or []:
        for place, found in _found(b, e)[:1]:
            failures.append(f'{place} has "{found}", which must not be there{" yet" if e.get("anywhere") else ""}')
    return failures


# --- replay-meeting ----------------------------------------------------------------------------------------------

def _runs(ws: Path) -> list[dict]:
    from arch_meeting import read_jsonl, state_dir
    return read_jsonl(state_dir(ws) / "runs.jsonl")


def _diagram_versions(ws: Path) -> dict:
    import hashlib
    import diagrams
    exts = {e for spec in diagrams.FORMATS.values() for e in spec["ext"]}
    return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in (ws / "variants").rglob("*")
            if p.is_file() and p.suffix in exts} if (ws / "variants").exists() else {}


def _diagram_times(ws: Path) -> dict:
    return {str(p): p.stat().st_mtime for p in (ws / "variants").rglob("*") if p.is_file()} \
        if (ws / "variants").exists() else {}


def replay(event: dict, fixture: dict, agent, clock=time.monotonic, sleep=time.sleep, poll: float = 1.0) -> dict:
    """replay-meeting: releases the fixture's lines into the workspace the ``agent`` (a running Agent) works in,
    checks each checkpoint, stops on the cost limit. Returns the grade's result for the report."""
    import arch_meeting
    ws = Path(event["workspace"])
    lines, cps, pause = fixture["lines"], fixture["checkpoints"], fixture.get("pause") or {}
    requests = {int(r["at_line"]): r for r in fixture["requests"]}
    t0, released = clock(), 0
    before = _diagram_times(ws)
    versions = _diagram_versions(ws)
    result = {**{k: event.get(k) for k in ("grade", "fixture", "pace", "model", "provider", "lanes", "models",
                                            "max_cost_usd", "max_tokens", "workspace")}, "redraws": 0,
              "checkpoints": [], "planned": len(cps), "latency": [], "first_visual_s": None, "stopped": None}
    watch: list[dict] = []

    def cost() -> float:
        return sum(r.get("cost_usd") or 0 for r in _runs(ws))

    def over() -> str | None:
        """The grade's limit: dollars, or tokens for a provider that reports no cost."""
        spent, used = cost(), tokens(_runs(ws))
        if spent > event["max_cost_usd"]:
            return f"cost ${spent:.2f} is past --max-cost ${event['max_cost_usd']:g}"
        if event.get("max_tokens") and used > event["max_tokens"]:
            return f"tokens {used / 1e6:.1f}M are past --max-tokens {event['max_tokens'] / 1e6:g}M"
        return None

    def look():
        if result["first_visual_s"] is None and _diagram_times(ws) != before:
            result["first_visual_s"] = round(clock() - t0)
        for path, digest in _diagram_versions(ws).items():     # a redraw: a diagram changed after its first version
            if path in versions and versions[path] != digest:
                result["redraws"] += 1
            versions[path] = digest
        if watch:
            b = board(ws)
            for w in list(watch):
                if _found(b, {"anywhere": True, "text": w["text"]}):
                    result["latency"].append({"line": w["line"], "shown_after_s": round(clock() - w["at"])})
                    watch.remove(w)

    def release(n: int):
        if pause.get("from_line") == n:
            arch_meeting.set_agent_paused(ws, True)
        if n in requests:
            arch_meeting.append_jsonl(ws / "requests.jsonl", {"id": f"r-{n}", "at": arch_meeting.now(),
                                                              "text": requests[n]["text"], "tab": requests[n].get("tab")})
        line = lines[n - 1]
        arch_meeting.append_transcript(ws, [{"t": line["t"], "who": line["who"], "text": line["text"]}])
        if pause.get("to_line") == n:
            arch_meeting.set_agent_paused(ws, False)

    def idle() -> bool:
        return not agent.running and not agent.lines and not agent.pending()

    for number, cp in enumerate(cps, 1):
        for w in cp.get("latency") or []:
            watch.append({"line": int(w["line"]), "text": w["text"], "at": None})
        while released < int(cp["after_line"]):
            released += 1
            if event["pace"] == "recorded":          # each line at its transcript time
                wait = lines[released - 1]["s"] - lines[0]["s"] - (clock() - t0)
                while wait > 0:
                    sleep(min(wait, poll))
                    look()
                    wait = lines[released - 1]["s"] - lines[0]["s"] - (clock() - t0)
            release(released)
            for w in watch:
                if w["line"] == released and w["at"] is None:
                    w["at"] = clock()
        agent.run_now = True
        agent.save("run_now")
        agent.wake.set()
        deadline, timed_out = clock() + fixture["timeout"], False
        sleep(poll)
        while not idle():
            look()
            if over():
                break
            if clock() > deadline:
                timed_out = True
                break
            sleep(poll)
        look()
        if stopped := over():
            result["stopped"] = stopped
            break
        failures = check(board(ws), cp)
        result["checkpoints"].append({"checkpoint": number, "after_line": int(cp["after_line"]),
                                      "passed": not failures, "failures": failures, "timed_out": timed_out})
    agent.stop()
    result["runs"] = [{k: r.get(k) for k in ("run", "lane", "seconds", "cost_usd", "tokens", "error")}
                      for r in _runs(ws)]
    result["seconds"] = round(clock() - t0)
    return result


def tokens(runs: list[dict]) -> int:
    return sum((r["tokens"].get("input") or 0) + (r["tokens"].get("output") or 0)
               for r in runs if isinstance(r.get("tokens"), dict))


# --- show-grade-report -------------------------------------------------------------------------------------------

def summary(result: dict) -> dict:
    """The report's numbers: checkpoints passed, runs, agent seconds, cost, exit code."""
    cps = result["checkpoints"]
    if isinstance(cps, int):          # a report saved before 0.8.0: the summary had replaced the list
        cps = [{"passed": i < (result.get("passed") or 0)} for i in range(cps)]
    passed = sum(c["passed"] for c in cps)
    total = result.get("planned") or len(cps)
    runs = result.get("runs") or []
    seconds = sum(r.get("seconds") or 0 for r in runs)
    cost = sum(r.get("cost_usd") or 0 for r in runs)
    used = tokens(runs)
    known = any(r.get("cost_usd") is not None for r in runs) or not used
    spent = f"${cost:.2f}" if known else f"{used / 1e6:.1f}M tokens"
    who = f"codex · {result.get('model') or 'codex default'}" if result.get("provider") == "codex" \
        else result.get("model") or "default"
    if result.get("lanes") == "two":
        models = result.get("models") or {}
        who += f" · two lanes ({models.get('draw') or 'default'} / {models.get('think') or 'default'})"
    per_lane = {lane: sum(r.get("lane") == lane for r in runs) for lane in ("draw", "think")}
    line = (f"{result['fixture']} · {who} · {passed}/{total} checkpoints · "
            f"{len(runs)} runs{' (draw ' + str(per_lane['draw']) + ', think ' + str(per_lane['think']) + ')' if result.get('lanes') == 'two' else ''}"
            f" · {seconds:.0f} s · {spent}")
    if result.get("stopped"):
        line += f" · stopped: {result['stopped']}"
    return {"summary": line, "passed": passed, "checkpoints": total, "seconds": seconds, "cost_usd": round(cost, 6),
            "cost": spent, "tokens": used, "redraws": result.get("redraws"),
            "runs_per_lane": per_lane if result.get("lanes") == "two" else None,
            "first_visual_s": result.get("first_visual_s"),
            "exit_code": 0 if passed == total and not result.get("stopped") else 1}


def save(result: dict, folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{result['grade']}.json"
    s = summary(result)
    s["checkpoints_passed"] = f"{s.pop('passed')}/{s.pop('checkpoints')}"    # the result keeps its checkpoint list
    path.write_text(json.dumps({**result, **s}, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def compare(reports: list[dict]) -> list[dict]:
    """``arch-meeting grade --compare``: two or more grades of a fixture, one row each."""
    rows = []
    for r in reports:
        s = summary(r)
        models = r.get("models") or {}
        model = (f"{models.get('draw') or 'default'} / {models.get('think') or 'default'}" if r.get("lanes") == "two"
                 else r.get("model") or ("codex default" if r.get("provider") == "codex" else "default"))
        rows.append({"grade": r["grade"], "provider": r.get("provider") or "claude", "lanes": r.get("lanes") or "one",
                     "model": model, "checkpoints": f"{s['passed']}/{s['checkpoints']}",
                     "first visual": r.get("first_visual_s"), "redraws": r.get("redraws"),
                     "seconds": round(s["seconds"]), "cost": s["cost"]})
    return rows


def run(folder: Path, pace: str, model: str | None, max_cost: float, out: Path, provider: str = "claude",
        max_tokens: int = MAX_TOKENS, lanes: str = "one") -> int:
    """The CLI: start, replay with a real agent runner, save and print the report."""
    import arch_meeting
    event, fixture = start(folder, pace, model, max_cost, provider=provider, max_tokens=max_tokens, lanes=lanes)
    print(f"grade {event['grade']}: {event['fixture']}, {event['lines']} lines, {event['checkpoints']} checkpoints, "
          f"{pace}, {provider}, {'two lanes' if lanes == 'two' else 'model ' + (model or 'default')}, max ${max_cost:g}"
          f"\nworkspace {event['workspace']}",
          flush=True)
    settings = {"agent": {"provider": provider, **({"codex_model": model} if provider == "codex" and model else {})}}
    ws = Path(event["workspace"])
    if lanes == "two":                   # the lanes' own models (set-agent-lanes); --model is for one lane
        arch_meeting.choose_provider(ws, provider, by="serve", settings=settings)
        [lanes_set] = arch_meeting.set_lanes(ws, "two", settings=settings)
        event["models"] = {lane: lanes_set[lane].get("model") or (
            f"codex default · {lanes_set[lane].get('effort')}" if provider == "codex" else None)
            for lane in ("draw", "think")}
        agent = arch_meeting.LaneSet(ws, [], lambda: None, settings)
    else:
        agent = arch_meeting.Agent(ws, model, [], lambda: None, enabled=True, runner=True, settings=settings)
    result = replay(event, fixture, agent)
    path = save(result, out)
    s = summary(result)
    for c in result["checkpoints"]:
        mark = "ok  " if c["passed"] else "FAIL"
        print(f"{mark} checkpoint {c['checkpoint']} (after line {c['after_line']})"
              f"{' — timed out' if c['timed_out'] else ''}")
        for f in c["failures"]:
            print(f"       {f}")
    for lat in result["latency"]:
        print(f"latency: line {lat['line']} shown after {lat['shown_after_s']} s")
    print(s["summary"])
    print(f"report {path}\nworkspace kept: {event['workspace']}")
    return s["exit_code"]
