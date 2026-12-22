"""Project settings, the project index and the tracker (review 2026-12-04, chapter `project`).

The project repository holds ``.arch-meeting-settings.yaml`` (committed, no secrets, D4) and optionally
``.arch-meeting-settings.local.yaml`` (git-ignored: this computer's paths, D8 amendment). ``arch-meeting setup`` drafts
the settings from what it finds (D5), ``--check`` proves them, ``arch-meeting index`` writes
``PROJECT/.arch-meeting/index.md`` (D7). The tracker is read through its CLI when it is logged in, else through an
MCP server (D6); both read-only.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path

import yaml

import providers as pv
from meeting_types import TYPES, DomainError

SETTINGS = ".arch-meeting-settings.yaml"
LOCAL = ".arch-meeting-settings.local.yaml"
STATE = ".arch-meeting"
TRACKERS = ("youtrack", "gitlab", "github", "jira")
DOC_EXT = {".org", ".md", ".txt", ".rst", ".adoc", ".docx"}
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".arch-meeting", ".em-browser", "dist", "build",
             "target", ".idea", ".mypy_cache", ".pytest_cache"}
SECRET = re.compile(r"(glpat-|ghp_|gho_|github_pat_|xox[bcdp]-|sk-[A-Za-z0-9]|AKIA[0-9A-Z]{12}|-----BEGIN [A-Z ]*PRIVATE KEY"
                    r"|eyJ[A-Za-z0-9_-]{10,}\.)|^\s*(token|password|passwd|secret|api_key|apikey)\s*:\s*\S",
                    re.IGNORECASE | re.MULTILINE)
CLI = {"gitlab": "glab", "github": "gh", "jira": "jira"}
CLI_READ_TOOLS = {
    "glab": ["Bash(glab issue view:*)", "Bash(glab issue list:*)", "Bash(glab mr view:*)", "Bash(glab mr list:*)"],
    "gh": ["Bash(gh issue view:*)", "Bash(gh issue list:*)", "Bash(gh pr view:*)", "Bash(gh pr list:*)"],
    "jira": ["Bash(jira issue view:*)", "Bash(jira issue list:*)"],
}
CLI_WRITE = {"glab": ["glab issue create", "glab issue update", "glab issue note", "glab issue close"],
             "gh": ["gh issue create", "gh issue edit", "gh issue comment", "gh issue close"],
             "jira": ["jira issue create", "jira issue edit", "jira issue comment", "jira issue move"]}
MCP_READ_TOOLS = {   # per tracker kind; `mcp_read_tools` in the settings overrides them
    "youtrack": ["get_issue", "search_issues", "get_project", "get_issue_history", "get_sprint", "get_agile_board"],
    "github": ["get_issue", "list_issues", "search_issues", "get_pull_request", "list_pull_requests"],
    "gitlab": ["get_issue", "list_issues", "search_issues", "get_merge_request", "list_merge_requests"],
    "jira": ["getJiraIssue", "searchJiraIssuesUsingJql", "getVisibleJiraProjects"],
}


def now() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M")


def mcp_key(server: str) -> str:
    """The server's name as it appears in tool names: `claude.ai YouTrack` -> `claude_ai_YouTrack`."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", server)


# --- settings --------------------------------------------------------------------------------------------------------

def read_settings(project: Path) -> dict:
    """The settings with this computer's overrides applied; raises not-found / invalid."""
    path = project / SETTINGS
    if not path.is_file():
        raise DomainError("not-found", f"no {SETTINGS} (arch-meeting setup {project})")
    text = path.read_text(encoding="utf-8")
    if SECRET.search(text):
        raise DomainError("invalid", f"secrets do not belong in {SETTINGS}; use the tool's own login")
    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        raise DomainError("invalid", f"{SETTINGS}: {exc}") from exc
    if not isinstance(data, dict):
        raise DomainError("invalid", f"{SETTINGS} is not a mapping")
    local = {}
    if (project / LOCAL).is_file():
        local = yaml.safe_load((project / LOCAL).read_text(encoding="utf-8")) or {}
    tracker = data.get("tracker")
    if tracker is not None and not isinstance(tracker, dict):
        raise DomainError("invalid", f"tracker must be a block with kind, project, access, e.g.\n"
                                     f"tracker:\n  kind: {tracker if tracker in TRACKERS else 'youtrack'}\n"
                                     "  project: ODT            # YouTrack/Jira project key, or GitLab/GitHub path\n"
                                     "  access: mcp             # or cli\n"
                                     "  mcp_server: claude.ai YouTrack   # as `claude mcp list` prints it")
    if tracker and tracker.get("kind") not in TRACKERS:
        raise DomainError("invalid", f"tracker kind must be {', '.join(TRACKERS)}")
    if isinstance(local, dict) and isinstance(local.get("agent"), dict):   # e.g. a computer where only Codex is allowed
        data["agent"] = {**(data.get("agent") if isinstance(data.get("agent"), dict) else {}), **local["agent"]}
    data["code"] = code_entries(project, data.get("code"), local.get("code") if isinstance(local, dict) else None)
    data["docs"], data["docs_errors"] = doc_groups(data.get("docs"))
    return data


def doc_groups(raw) -> tuple[list[dict], list[str]]:
    """`docs` entries as {path, label, priority, order}, most authoritative first, and the problems found.
    A plain folder name is a group labelled by the folder, after every labelled group, in the listed order."""
    entries, errors, seen = [], [], set()
    raw = raw if isinstance(raw, list) else ([] if raw is None else [raw])
    for n, entry in enumerate(raw):
        if isinstance(entry, dict):
            path = str(entry.get("path") or "").strip()
            if not path:
                errors.append(f"docs entry {n + 1}: path is missing")
                continue
            label, priority = entry.get("label", path), entry.get("priority")
            if not isinstance(label, str):
                errors.append(f"docs {path}: label must be text")
                label = str(label)
            if priority is not None and (isinstance(priority, bool) or not isinstance(priority, int)):
                errors.append(f"docs {path}: priority must be a whole number")
                priority = None
        else:
            path, label, priority = str(entry).strip(), str(entry).strip(), None
        if path in seen:
            errors.append(f"docs: {path} is listed twice")
            continue
        seen.add(path)
        entries.append({"path": path, "label": label, "priority": priority, "order": n})
    last = max((e["priority"] for e in entries if e["priority"] is not None), default=0) + 1
    for e in entries:
        if e["priority"] is None:
            e["priority"] = last
    return sorted(entries, key=lambda e: (e["priority"], e["order"])), errors


def code_entries(project: Path, code, overrides) -> list[dict]:
    """Each code folder as {name, path (resolved), repo, from, cloned, exists} (D8 amendment)."""
    overrides = overrides if isinstance(overrides, dict) else {}
    out = []
    for n, entry in enumerate(code if code is not None else ["."]):
        entry = {"path": entry} if isinstance(entry, str) else dict(entry or {})
        name = str(entry.get("name") or (Path(str(entry.get("path") or ".")).name if entry.get("path") not in
                                         (None, ".") else project.name) or f"code-{n + 1}")
        raw, source = str(entry.get("path") or "."), SETTINGS
        if name in overrides:
            raw, source = str(overrides[name]), LOCAL
        path = Path(raw).expanduser()
        path = path if path.is_absolute() else project / path
        clone = project / STATE / "repos" / name
        cloned = False
        if not path.exists() and clone.is_dir():
            path, cloned = clone, True
        out.append({"name": name, "path": path.resolve(), "repo": entry.get("repo"), "from": source,
                    "cloned": cloned, "exists": path.exists()})
    return out


def sources(project: Path, settings: dict) -> list[Path]:
    """The folders the agent may read: document folders and code folders that exist."""
    found = [(project / d["path"]).resolve() for d in settings.get("docs") or [] if (project / d["path"]).is_dir()]
    found += [c["path"] for c in settings.get("code") or [] if c["exists"]]
    return list(dict.fromkeys(found))


def find_project(ws: Path, explicit: Path | None = None, board: dict | None = None) -> Path | None:
    """link-project: --project, else `project` in board.yaml, else the nearest parent with a settings file."""
    named = explicit or ((ws / Path(str(board["project"])).expanduser()) if board and board.get("project") else None)
    if named is not None:
        named = named.expanduser().resolve()
        if not (named / SETTINGS).is_file():
            raise DomainError("not-found", f"no {SETTINGS} (arch-meeting setup {named})")
        return named
    for parent in [ws, *ws.parents]:
        if (parent / SETTINGS).is_file():
            return parent
    return None


# --- tracker ---------------------------------------------------------------------------------------------------------

def logged_in(cli: str) -> bool:
    if not shutil.which(cli):
        return False
    args = {"glab": ["glab", "auth", "status"], "gh": ["gh", "auth", "status"], "jira": ["jira", "me"]}[cli]
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=20).returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        return False


def mcp_servers() -> dict[str, bool]:
    """`claude mcp list` → {server name: connected}."""
    if not shutil.which("claude"):
        return {}
    try:
        out = subprocess.run(["claude", "mcp", "list"], capture_output=True, text=True, timeout=90).stdout
    except (subprocess.TimeoutExpired, OSError):
        return {}
    servers = {}
    for line in out.splitlines():
        if m := re.match(r"^(.+?):\s+\S.*\s-\s+(.*)$", line.strip()):
            servers[m.group(1)] = "connected" in m.group(2).lower()
    return servers


def agent_tools(tracker: dict | None) -> dict:
    """The read-only tracker tools a run may use (D6): `allowed` names, `refused` actions, whether MCP is needed."""
    if not tracker or not tracker.get("kind"):
        return {"allowed": [], "refused": [], "mcp": False}
    if tracker.get("access") == "mcp" and tracker.get("mcp_server"):
        key = mcp_key(str(tracker["mcp_server"]))
        names = tracker.get("mcp_read_tools") or MCP_READ_TOOLS.get(tracker["kind"], [])
        return {"allowed": [f"mcp__{key}__{t}" for t in names], "refused": ["every other tool of " + key],
                "mcp": True}
    cli = tracker.get("cli") or CLI.get(tracker["kind"])
    return {"allowed": list(CLI_READ_TOOLS.get(cli, [])), "refused": list(CLI_WRITE.get(cli, [])), "mcp": False}


def _cli_tickets(tracker: dict, limit: int = 200) -> list[dict]:
    cli, project = tracker.get("cli") or CLI.get(tracker["kind"]), str(tracker.get("project") or "")
    if cli == "glab":
        args = ["glab", "issue", "list", "-P", str(min(limit, 100)), "-O", "json"] + (["-R", project] if project else [])
    elif cli == "gh":
        args = ["gh", "issue", "list", "-L", str(limit), "--state", "open", "--json", "number,title,state,assignees"] \
            + (["-R", project] if project else [])
    elif cli == "jira":
        args = ["jira", "issue", "list", "-p", project, "--plain", "--no-headers", "--columns",
                "key,summary,status,assignee", "-q", "statusCategory != Done"]
    else:
        raise DomainError("invalid", f"no command-line tool for {tracker['kind']}; use access: mcp")
    if not shutil.which(cli):
        raise DomainError("not-found", f"{cli} not found")
    run = subprocess.run(args, capture_output=True, text=True, timeout=60)
    if run.returncode != 0:
        message = (run.stderr or run.stdout or f"exit code {run.returncode}").strip().splitlines()
        hint = {"glab": "glab auth login", "gh": "gh auth login", "jira": "jira init"}[cli]
        raise DomainError("check-failed", f"{cli}: {message[-1] if message else ''} ({hint})")
    if cli == "jira":
        rows = [line.split("\t") for line in run.stdout.splitlines() if line.strip()]
        return [{"id": r[0], "title": r[1] if len(r) > 1 else "", "state": r[2] if len(r) > 2 else "",
                 "assignee": r[3] if len(r) > 3 else ""} for r in rows]
    data = json.loads(run.stdout or "[]")
    out = []
    for i in data:
        who = i.get("assignees") or []
        who = ", ".join(a.get("username") or a.get("login") or "" for a in who if isinstance(a, dict))
        num = i.get("iid") or i.get("number")
        out.append({"id": f"#{num}", "title": i.get("title", ""), "state": str(i.get("state", "")).lower(),
                    "assignee": who})
    return out


MCP_LIST_CALL = {   # the exact call that lists open tickets, per tracker kind (a model run must not improvise it)
    "youtrack": "search_issues with project='{project}', query='#Unresolved', max_results=100 (then skip=100 for "
                "the next page)",
    "jira": "searchJiraIssuesUsingJql with jql='project = {project} AND statusCategory != Done', maxResults=100",
    "github": "list_issues for {project} with state=open, perPage=100",
    "gitlab": "list_issues for project {project} with state=opened, per_page=100",
}


def _mcp_tickets(tracker: dict, limit: int = 200, attempts: int = 2, provider: str = "claude") -> list[dict]:
    """Open tickets through an MCP server: a small headless Claude run limited to the server's read tools, told the
    exact call to make; retried once, because a run can fail to load a deferred tool. A Codex-only project has no
    such run (Codex runs without network), so its tracker is read with the command-line tool."""
    if provider != "claude":
        raise DomainError("forbidden", f"{tracker.get('mcp_server')}: the ticket list through MCP needs Claude Code, "
                                       "and this project uses Codex only; use access: cli")
    exe = shutil.which("claude")
    if not exe:
        raise DomainError("not-found", "claude not found")
    tools = agent_tools(tracker)["allowed"]
    key = mcp_key(str(tracker.get("mcp_server")))
    call = MCP_LIST_CALL.get(tracker["kind"], "the tool that lists issues").format(project=tracker.get("project"))
    prompt = (f"Call the MCP tool mcp__{key}__{call}. If the tool is deferred, load it with ToolSearch first; it is "
              f"available in this session. Collect at most {limit} issues. Answer with JSON only: a list of objects "
              '{"id": "KEY-41", "title": "...", "state": "...", "assignee": "..."} (assignee null when none). '
              "No prose. If the tool returns an error, answer with the error text instead of JSON.")
    detail = ""
    for _ in range(attempts):
        run = subprocess.run([exe, "-p", "--output-format", "json", "--model", "sonnet",
                              "--allowedTools", "ToolSearch", *tools],
                             input=prompt, capture_output=True, text=True, timeout=300)
        try:
            result = json.loads(run.stdout).get("result") or ""
        except (json.JSONDecodeError, AttributeError):
            detail = (run.stderr or run.stdout or "").strip()[-200:]
            continue
        found = re.search(r"\[.*\]", result, re.DOTALL)
        try:
            data = json.loads(found.group(0)) if found else None
        except json.JSONDecodeError:
            data = None
        if isinstance(data, list) and (data or "[]" in result.replace(" ", "")):
            if data or not re.search(r"cannot|can't|unable|error|не вдалося", result, re.IGNORECASE):
                return [{k: "" if t.get(k) is None else str(t.get(k)) for k in ("id", "title", "state", "assignee")}
                        for t in data if isinstance(t, dict)]
        detail = result.strip().splitlines()[0][:200] if result.strip() else "empty answer"
    raise DomainError("check-failed", f"{tracker.get('mcp_server')}: no ticket list ({detail})")


def open_tickets(tracker: dict | None, limit: int = 200, provider: str = "claude") -> list[dict]:
    if not tracker or not tracker.get("kind"):
        return []
    if tracker.get("access") == "mcp":
        return _mcp_tickets(tracker, limit, provider=provider)
    return _cli_tickets(tracker, limit)


# --- setup: draft (D5) -------------------------------------------------------------------------------------------------

def remote_tracker(remote: str | None) -> dict | None:
    if not remote:
        return None
    m = re.match(r"^(?:\w+://)?(?:[^@/]+@)?([^:/]+)[:/](?:\d+/)?(.+?)(?:\.git)?/?$", remote.strip())
    if not m:
        return None
    host, path = m.group(1).lower(), m.group(2)
    if host == "github.com":
        return {"kind": "github", "project": path}
    if "gitlab" in host:
        return {"kind": "gitlab", "project": path, "host": host}
    return None


def draft(found: dict) -> dict:
    """settings/draft from what the scan found (pure). `found`: remote, tools, logged_in, mcp_servers (name ->
    connected), commit_ids, doc_folders, agent (optional dict from --agent)."""
    tools, logged = set(found.get("tools") or []), set(found.get("logged_in") or found.get("tools") or [])
    servers = found.get("mcp_servers") or {}
    servers = {s: True for s in servers} if isinstance(servers, list) else servers
    ids = found.get("commit_ids") or []
    keys = sorted({re.match(r"([A-Z][A-Z0-9]+)-\d+", i).group(1) for i in ids if re.match(r"[A-Z][A-Z0-9]+-\d+", i)})

    def server_for(kind: str) -> tuple[str | None, bool]:
        words = {"youtrack": ["youtrack"], "github": ["github"], "gitlab": ["gitlab"], "jira": ["jira", "atlassian"]}
        for name, ok in servers.items():
            if any(w in name.lower() for w in words[kind]):
                return name, ok
        return None, False

    tracker, alternative, reasons = None, None, {}
    from_remote = remote_tracker(found.get("remote"))
    if keys:
        kind = "jira" if (server_for("jira")[0] or "jira" in tools) and not server_for("youtrack")[0] else "youtrack"
        tracker = {"kind": kind, "project": keys[0]}
        reasons["tracker"] = f"ticket ids in commit messages: {', '.join(ids[:3])}"
    elif from_remote:
        tracker = {k: v for k, v in from_remote.items() if k != "host"}
        reasons["tracker"] = f"git remote {found.get('remote')}"
    if tracker:
        cli = CLI.get(tracker["kind"])
        server, connected = server_for(tracker["kind"])
        cli_ok = cli in tools and cli in logged
        if cli_ok:
            tracker.update(access="cli", cli=cli)
            if server:
                alternative = {"access": "mcp", "mcp_server": server}
        elif server and connected:
            tracker.update(access="mcp", mcp_server=server)
            if cli in tools:
                alternative = {"access": "cli", "cli": cli}
        elif cli in tools:
            tracker.update(access="cli", cli=cli)
        elif server:
            tracker.update(access="mcp", mcp_server=server)
    agent = found.get("agent") or {}
    if not tracker and agent.get("tracker"):
        tracker = agent["tracker"]
        reasons["tracker"] = "; ".join(agent.get("reasons", {}).get("tracker", [])) if isinstance(
            agent.get("reasons", {}).get("tracker"), list) else agent.get("reasons", {}).get("tracker", "agent")
    docs = list(found.get("doc_folders") or agent.get("docs") or [])
    to_confirm = ["default_type"] + (["tracker"] if agent.get("tracker") and tracker is agent.get("tracker") else [])
    questions = list(agent.get("questions") or [])
    if not tracker:
        questions.append("Де зберігаються тікети проєкту? (youtrack | gitlab | github | jira)")
    if not docs:
        questions.append("У яких папках лежать документи проєкту (ТЗ, оцінки, рішення)?")
    settings = {"project": found.get("name") or "project", "default_type": agent.get("default_type") or "generic",
                "docs": docs, "code": [{"name": found.get("name") or "project", "path": "."}], "tracker": tracker,
                "index": {"max_kb": 30, "exclude": ["**/node_modules", "*.pdf"]}}
    if found.get("provider") == "codex":
        settings["agent"] = {"provider": "codex"}
    return {"type": "settings/drafted", "settings": settings, "tracker": tracker, "docs": docs,
            "alternative": alternative, "reasons": reasons, "to_confirm": to_confirm,
            "questions": questions, "helper": "agent" if agent else "scan"}


def scan(project: Path, provider: str = "claude") -> dict:
    """What the setup finds in the repository and on this computer."""
    def git(*args):
        try:
            run = subprocess.run(["git", "-C", str(project), *args], capture_output=True, text=True, timeout=20)
            return run.stdout if run.returncode == 0 else ""
        except (OSError, subprocess.TimeoutExpired):
            return ""
    remote = (git("remote", "get-url", "origin") or git("remote").split("\n")[0]).strip() or None
    if remote and "://" not in remote and "@" not in remote:
        remote = git("remote", "get-url", remote).strip() or None
    ids = list(dict.fromkeys(re.findall(r"\b[A-Z][A-Z0-9]{1,9}-\d+\b", git("log", "-300", "--format=%s %b"))))
    tools = [c for c in ("glab", "gh", "jira") if shutil.which(c)]
    folders = []
    for d in sorted(p for p in project.iterdir() if p.is_dir() and p.name not in SKIP_DIRS and not
                    p.name.startswith(".")):
        docs = [f for f in d.rglob("*") if f.suffix.lower() in DOC_EXT and not set(f.parts) & SKIP_DIRS]
        if len(docs) >= 2:
            folders.append(d.name)
    return {"name": project.name, "remote": remote, "commit_ids": ids[:20], "tools": tools,
            "logged_in": [c for c in tools if logged_in(c)], "doc_folders": folders, "provider": provider,
            "mcp_servers": mcp_servers() if provider == "claude" else {}}


def agent_help(project: Path, found: dict, provider: str = "claude") -> dict:
    """--agent: one headless run of the project's provider reads README / CLAUDE.md / AGENTS.md and fills what the scan
    could not, with reasons."""
    prompt = (
        "You help configure the meeting tool for the project in the current folder. Read README*, CLAUDE.md, "
        "AGENTS.md and the top-level folders (do not change anything). What a scan already found:\n"
        f"{json.dumps(found, ensure_ascii=False)}\n\nAnswer with JSON only:\n"
        '{"tracker": {"kind": "youtrack|gitlab|github|jira", "project": "KEY or group/name", "access": "cli|mcp", '
        '"cli": "...", "mcp_server": "..."} or null, "docs": ["folders with requirements, estimates, decisions"], '
        '"default_type": "' + "|".join(TYPES) + '", '
        '"reasons": {"tracker": ["file:line that shows it"], "docs": ["..."]}, '
        '"questions": ["what you could not find out, in Ukrainian"]}')
    try:
        result = pv.ask(provider, prompt, ["--allowedTools", "Read", "Glob", "Grep", "Bash(ls:*)",
                                           "--strict-mcp-config", "--mcp-config", '{"mcpServers": {}}'],
                        model="sonnet", cwd=project, timeout=600)
        return json.loads(re.search(r"\{.*\}", result, re.DOTALL).group(0))
    except (json.JSONDecodeError, AttributeError, TypeError, subprocess.TimeoutExpired, OSError):
        return {}


def settings_text(d: dict) -> str:
    """The drafted settings as YAML with the reasons, the alternatives and the open questions as comments."""
    s = d["settings"]
    lines = ["# arch-meeting project settings: committed with the repository, never tokens or passwords.",
             "# This computer's paths go to .arch-meeting-settings.local.yaml (git-ignored), e.g.",
             "#   code: {backend: ~/work/acme/backend}",
             "# Check with: arch-meeting setup . --check", ""]
    lines.append(yaml.safe_dump({"project": s["project"]}, allow_unicode=True).strip())
    lines.append(f"default_type: {s['default_type']}    # ПЕРЕВІРТЕ: {' | '.join(TYPES)}")
    lines.append(yaml.safe_dump({"docs": s["docs"]}, allow_unicode=True, default_flow_style=None).strip())
    lines.append("code:                     # name, path (relative, absolute or ~), repo to clone when missing")
    for c in s["code"]:
        lines.append(f"  - {{name: {c['name']}, path: {c['path']}}}")
    if s["tracker"]:
        lines.append("tracker:" + (f"                  # {d['reasons']['tracker']}" if d["reasons"].get("tracker")
                                   else ""))
        for k, v in s["tracker"].items():
            lines.append(f"  {k}: {v}" + ("    # ПЕРЕВІРТЕ" if "tracker" in d["to_confirm"] and k == "kind" else ""))
        if d.get("alternative"):
            alt = ", ".join(f"{k}: {v}" for k, v in d["alternative"].items())
            lines.append(f"  # також можливо: {alt}")
    else:
        lines.append("tracker: null")
    lines.append(yaml.safe_dump({"index": s["index"]}, allow_unicode=True, default_flow_style=None).strip())
    if s.get("agent"):
        lines.append("agent:")
        lines.append(f"  provider: {s['agent']['provider']}    # only Codex sees this project; Claude is never called")
    if d["questions"]:
        lines.append("")
        lines += [f"# ? {q}" for q in d["questions"]]
    return "\n".join(lines) + "\n"


def write_draft(project: Path, d: dict) -> Path:
    """An existing settings file is never overwritten; the draft goes next to it as .new."""
    path = project / SETTINGS
    if path.exists():
        path = project / (SETTINGS + ".new")
    path.write_text(settings_text(d), encoding="utf-8")
    ignore = project / ".gitignore"
    if (project / ".git").exists():
        old = ignore.read_text(encoding="utf-8") if ignore.exists() else ""
        if LOCAL not in old:
            ignore.write_text(old.rstrip("\n") + ("\n" if old.strip() else "") + LOCAL + "\n", encoding="utf-8")
    return path


# --- setup --check ----------------------------------------------------------------------------------------------------

# --- project instructions and forbidden terms (review 2026-12-22) ----------------------------------------------------

def instructions_file(project: Path, settings: dict) -> tuple[str, Path] | None:
    """agent.instructions as written and the file it names, or None when it is not set; it must stay in the project."""
    rel = (settings.get("agent") or {}).get("instructions")
    if not rel:
        return None
    path = (project / str(rel)).resolve()
    if not path.is_relative_to(project.resolve()):
        raise DomainError("invalid", f"agent.instructions: {rel} is outside the project")
    return str(rel), path


def project_instructions(project: Path | None, settings: dict) -> str:
    """The text of agent.instructions under a heading naming the file, read now; "" when none is set. A missing file
    refuses the run: the file keeps the customer's view right (D3)."""
    found = instructions_file(project, settings) if project else None
    if not found:
        return ""
    rel, path = found
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        raise DomainError("not-found", f"agent.instructions {rel} does not exist (arch-meeting setup PROJECT --check)"
                          ) from None
    return f"# Project instructions ({rel})\n\n{text}"


def forbidden_terms(settings: dict) -> list[str]:
    terms = (settings.get("agent") or {}).get("forbidden_terms") or []
    return [str(t) for t in terms if str(t).strip()] if isinstance(terms, list) else []


def term_hits(text: str, terms: list[str]) -> list[tuple[int, list[str]]]:
    """(line number, the terms in the order they stand) for every line holding a forbidden term; case-insensitive."""
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        low = line.lower()
        found = sorted((low.find(t.lower()), t) for t in terms if t.lower() in low)
        if found:
            out.append((n, [t for _at, t in found]))
    return out


def check(project: Path, clone: bool = False, tickets=None) -> dict:
    """settings/checked or settings/check-failed with every reason; a secret in the file refuses the check."""
    settings = read_settings(project)
    tickets = tickets or (lambda t: open_tickets(t, provider=pv.project_default(settings)))
    reasons = list(settings.get("docs_errors") or [])
    for d in settings["docs"]:
        if not (project / d["path"]).is_dir():
            reasons.append(f"docs: {d['path']} does not exist")
    everything = documents(project, settings, exclude=[])
    for pattern in (settings.get("index") or {}).get("exclude") or []:
        if everything and all(_excluded(str(f.relative_to(project)), [pattern]) for f, _g in everything):
            reasons.append(f"index.exclude: {pattern} excludes every document")
    for c in settings["code"]:
        if c["exists"]:
            continue
        target = project / STATE / "repos" / c["name"]
        if clone and c.get("repo"):
            target.parent.mkdir(parents=True, exist_ok=True)
            run = subprocess.run(["git", "clone", "--depth", "1", str(c["repo"]), str(target)], capture_output=True,
                                 text=True, timeout=600)
            if run.returncode == 0:
                c.update(path=target.resolve(), cloned=True, exists=True)
                continue
            reasons.append(f"code {c['name']}: git clone failed: {run.stderr.strip()[-200:]}")
        elif c.get("repo"):
            reasons.append(f"code {c['name']}: {c['path']} does not exist (arch-meeting setup {project} --check "
                           f"--clone)")
        else:
            reasons.append(f"code {c['name']}: {c['path']} does not exist and has no repo to clone")
    agent = settings.get("agent") if isinstance(settings.get("agent"), dict) else {}
    shown = {}
    try:
        found = instructions_file(project, settings)
        if found and not found[1].is_file():
            reasons.append(f"agent.instructions: {found[0]} does not exist")
        elif found:
            shown["instructions"] = f"{found[0]} ({max(1, round(found[1].stat().st_size / 1024))} KB)"
    except DomainError as exc:
        reasons.append(exc.message)
    terms = agent.get("forbidden_terms")
    if terms is not None and not isinstance(terms, list):
        reasons.append(f"agent.forbidden_terms must be a list, e.g. [{terms}]")
    elif terms:
        shown["forbidden_terms"] = len(forbidden_terms(settings))
    tracker = settings.get("tracker")
    count = None
    if tracker and tracker.get("kind"):
        try:
            count = len(tickets(tracker))
        except DomainError as exc:
            reasons.append(exc.message or str(exc))
        except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
            reasons.append(f"tracker: {exc}")
    result = {"project": str(project), "tracker": tracker, "open_tickets": count, "docs": len(settings["docs"]),
              "code": [{"name": c["name"], "path": str(c["path"]), "from": c["from"], "cloned": c["cloned"]}
                       for c in settings["code"]], "at": now(), **({"agent": shown} if shown else {})}
    event = {"type": "settings/check-failed", **result, "reason": "; ".join(reasons)} if reasons else \
        {"type": "settings/checked", **result}
    state = project / STATE
    state.mkdir(exist_ok=True)
    if not (state / ".gitignore").exists():
        (state / ".gitignore").write_text("*\n")
    (state / "settings-check.json").write_text(json.dumps(event, ensure_ascii=False, indent=1), encoding="utf-8")
    return event


# --- index (D7) -----------------------------------------------------------------------------------------------------

def glob_regex(pattern: str) -> re.Pattern:
    """gitignore-like globbing: `*` and `?` stay inside one folder name, `**` spans any number of folders (also none);
    a pattern without `/` matches a file or folder name anywhere; a match on a folder covers everything inside it."""
    pattern = pattern.strip().lstrip("/")
    anchored = "/" in pattern.rstrip("/")
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out, i = out + "(?:[^/]+/)*", i + 3
        elif pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pattern[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif pattern[i] == "?":
            out, i = out + "[^/]", i + 1
        elif pattern[i] == "[":
            end = pattern.find("]", i + 1)
            if end == -1:
                out, i = out + re.escape("["), i + 1
            else:
                out, i = out + "[" + pattern[i + 1:end].replace("!", "^", 1) + "]", end + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    return re.compile(("^" if anchored else r"(?:^|.*/)") + out.rstrip("/") + r"(?:/.*)?$")


def _excluded(rel: str, patterns: list[str]) -> bool:
    rel = Path(rel).as_posix()
    return any(glob_regex(p).match(rel) for p in patterns if str(p).strip())


def documents(project: Path, settings: dict, exclude: list[str] | None = None) -> list[tuple[Path, dict]]:
    """Every document of the document groups, with its group, most authoritative group first."""
    exclude = list((settings.get("index") or {}).get("exclude") or []) if exclude is None else exclude
    found, seen = [], set()
    for group in settings.get("docs") or []:
        base = project / group["path"]
        if not base.is_dir():
            continue
        for f in sorted(base.rglob("*")):
            if f.is_file() and f.suffix.lower() in DOC_EXT and not set(f.relative_to(project).parts) & SKIP_DIRS:
                if f not in seen and not _excluded(str(f.relative_to(project)), exclude):
                    seen.add(f)
                    found.append((f, group))
    return found


def doc_text(path: Path) -> str:
    if path.suffix.lower() == ".docx":
        if not shutil.which("pandoc"):
            return ""
        run = subprocess.run(["pandoc", "-t", "plain", str(path)], capture_output=True, text=True, timeout=60)
        return run.stdout
    return path.read_text(encoding="utf-8", errors="replace")


def outline(path: Path, text: str) -> dict:
    """Title and the top headings of a document, without a model."""
    title, heads = None, []
    for line in text.splitlines():
        if m := re.match(r"^#\+TITLE:\s*(.+)$", line, re.IGNORECASE):
            title = title or m.group(1).strip()
        elif m := re.match(r"^(\*{1,2}|#{1,2})\s+(.+)$", line):
            heads.append(m.group(2).strip())
    title = title or (heads[0] if heads else path.stem)
    first = next((l.strip() for l in text.splitlines() if l.strip() and not l.startswith(("#", "*", ":"))), "")
    return {"title": title, "headings": heads[:8], "first": first[:200]}


def summarise(batch: list[tuple[str, str]], model: str = "haiku", provider: str = "claude") -> dict[str, str]:
    """One line per document from a small model of the project's provider (Codex: its configured model at low
    effort); {} when the provider is not there or fails."""
    if not batch:
        return {}
    parts = "\n\n".join(f"=== {rel} ===\n{text[:6000]}" for rel, text in batch)
    prompt = ("For each document below write ONE line (at most 25 words) saying what it is and what it decides or "
              "requires, in the document's language. Answer with JSON only: {\"path\": \"line\", …}.\n\n" + parts)
    try:
        result = pv.ask(provider, prompt, ["--strict-mcp-config", "--mcp-config", '{"mcpServers": {}}',
                                           "--allowedTools", ""], model=model, effort="low")
        data = json.loads(re.search(r"\{.*\}", result, re.DOTALL).group(0))
        return {str(k): str(v).strip() for k, v in data.items()}
    except (json.JSONDecodeError, AttributeError, TypeError, subprocess.TimeoutExpired, OSError):
        return {}


_summarise = summarise          # build_index's own `summarise` argument hides the function


def code_modules(entry: dict) -> list[dict]:
    root = Path(entry["path"])
    if not root.is_dir():
        return []
    out = []
    for d in sorted(p for p in root.iterdir() if p.is_dir() and p.name not in SKIP_DIRS and not p.name.startswith(".")):
        exts: dict[str, int] = {}
        files = 0
        for f in d.rglob("*"):
            if f.is_file() and not set(f.relative_to(root).parts) & SKIP_DIRS:
                files += 1
                if f.suffix:
                    exts[f.suffix] = exts.get(f.suffix, 0) + 1
                if files > 5000:
                    break
        if files:
            readme = next((f for f in d.iterdir() if f.name.lower().startswith("readme")), None)
            first = ""
            if readme and readme.is_file():
                first = next((l.strip("# ").strip() for l in readme.read_text(errors="replace").splitlines()
                              if l.strip()), "")[:120]
            out.append({"module": d.name, "files": files, "lang": max(exts, key=exts.get) if exts else "",
                        "readme": first})
    return out


def pull_clones(settings: dict) -> list[str]:
    """Clones made for the meetings are brought up to date; a developer's checkout is never touched."""
    updated = []
    for c in settings.get("code") or []:
        if c.get("cloned") and c["exists"]:
            run = subprocess.run(["git", "-C", str(c["path"]), "pull", "--ff-only"], capture_output=True, text=True,
                                 timeout=300)
            if run.returncode == 0:
                updated.append(f"{c['name']} (git pull --ff-only)")
    return updated


def build_index(project: Path, summaries: bool = True, tickets=None, summarise=None,
                log=lambda _msg: None) -> dict:
    """index/built: PROJECT/.arch-meeting/index.md; only changed documents are summarised again. Summaries and the
    ticket list use the project's provider (agent.provider)."""
    settings = read_settings(project)
    provider = pv.project_default(settings)
    tickets = tickets or (lambda t: open_tickets(t, provider=provider))
    summarise = summarise or (lambda batch: _summarise(batch, provider=provider))
    state = project / STATE
    state.mkdir(exist_ok=True)
    if not (state / ".gitignore").exists():
        (state / ".gitignore").write_text("*\n")
    updated = pull_clones(settings)
    cache_path = state / "index-cache.json"
    try:
        cache = json.loads(cache_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        cache = {}
    docs = []
    todo = []
    for f, group in documents(project, settings):
        rel = str(f.relative_to(project))
        text = doc_text(f)
        sha = hashlib.sha256(text.encode()).hexdigest()[:16]
        entry = cache.get(rel) if cache.get(rel, {}).get("sha") == sha else None
        if entry is None:
            entry = {"sha": sha, **outline(f, text), "summary": None}
        if entry.get("summary") is None:     # also an unchanged document left without a summary by --no-summaries
            todo.append((rel, text))         # or by a failed model call: summarised on the next full build
        docs.append({"rel": rel, "mtime": f.stat().st_mtime, "label": group["label"],
                     "priority": group["priority"], **entry})
    summarised = 0
    if summaries and todo:
        for start in range(0, len(todo), 10):
            log(f"summaries {start + 1}–{min(start + 10, len(todo))} of {len(todo)}")
            got = summarise(todo[start:start + 10])
            for d in docs:
                if d["rel"] in got:
                    d["summary"] = got[d["rel"]]
                    summarised += 1
    for d in docs:
        cache[d["rel"]] = {k: d[k] for k in ("sha", "title", "headings", "first", "summary")}
    cache = {k: v for k, v in cache.items() if any(d["rel"] == k for d in docs)}
    cache_path.write_text(json.dumps(cache, ensure_ascii=False, indent=0), encoding="utf-8")
    warning, ticket_list = None, None
    try:
        ticket_list = tickets(settings.get("tracker")) if settings.get("tracker") else None
    except (DomainError, OSError, subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
        warning = f"трекер недоступний: тікети не увійшли ({getattr(exc, 'message', '') or exc})"
    modules = [(c, code_modules(c)) for c in settings["code"] if c["exists"]]
    max_kb = int((settings.get("index") or {}).get("max_kb") or 30)
    shortened = 0
    # D3: the lowest-priority groups are shortened first, the oldest document first within a group
    oldest_first = sorted(docs, key=lambda d: (-d["priority"], d["mtime"]))
    while True:
        text = index_text(project, settings, docs, modules, ticket_list, warning, shortened)
        if len(text.encode()) <= max_kb * 1024 or shortened >= len(docs):
            break
        shortened = min(len(docs), shortened + max(1, len(docs) // 20))
        for d in oldest_first[:shortened]:
            d["short"] = True
    (state / "index.md").write_text(text, encoding="utf-8")
    event = {"type": "index/built", "project": str(project), "file": ".arch-meeting/index.md",
             "documents": len(docs), "summarised": summarised, "reused": len(docs) - len(todo),
             "modules": sum(len(m) for _c, m in modules), "tickets": None if ticket_list is None else len(ticket_list),
             "size_kb": round(len(text.encode()) / 1024), "shortened": shortened, "updated": updated,
             "warning": warning, "at": now()}
    (state / "index.json").write_text(json.dumps(event, ensure_ascii=False, indent=1), encoding="utf-8")
    return event


def index_text(project, settings, docs, modules, tickets, warning, shortened) -> str:
    out = [f"# Project index: {settings.get('project') or project.name}", "",
           f"Built {now()} by `arch-meeting index`. Paths are relative to {project}. Open the full file when a detail "
           "matters; this is a map, not the content.", ""]
    if shortened:
        out += [f"Note: {shortened} документів — лише назви й заголовки (index.max_kb).", ""]
    labels = []
    for g in settings.get("docs") or []:            # one section per label, most authoritative first (D2)
        if g["label"] not in labels:
            labels.append(g["label"])
    if not docs:
        out += ["## Documents", "", "- (none)"]
    for label in labels:
        group = [d for d in docs if d.get("label") == label]
        if not group:
            continue
        out += [f"## {label}", ""]
        for d in group:
            line = f"- `{d['rel']}` — {d['title']}"
            if not d.get("short"):
                line += f": {d['summary'] or d['first']}" if (d.get("summary") or d.get("first")) else ""
                if d["headings"]:
                    line += f" [{'; '.join(d['headings'][:6])}]"
            out.append(line)
        out.append("")
    glossary = [d["rel"] for d in docs if any(re.search(r"glossar|глосар|термін", h, re.IGNORECASE)
                                              for h in d["headings"] + [d["title"]])]
    if glossary:
        out += ["", "## Glossary", "", *[f"- see `{g}`" for g in glossary]]
    out += ["", "## Code", ""]
    for c, mods in modules:
        out.append(f"### {c['name']} — {c['path']}" + (" (clone for the meetings)" if c.get("cloned") else ""))
        out += [f"- `{m['module']}/` {m['files']} files, mostly {m['lang']}" + (f" — {m['readme']}" if m["readme"]
                                                                                  else "") for m in mods]
        out.append("")
    t = settings.get("tracker") or {}
    out += [f"## Open tickets ({t.get('kind', 'no tracker')} {t.get('project', '')})".rstrip(), ""]
    if warning:
        out.append(f"- {warning}")
    for tk in tickets or []:
        out.append(f"- {tk['id']} [{tk['state']}] {tk['title']}" + (f" — {tk['assignee']}" if tk.get("assignee")
                                                                    else ""))
    return "\n".join(out) + "\n"


def days(n: int) -> str:
    """1 день, 3 дні, 5 днів, 21 день."""
    if n % 10 == 1 and n % 100 != 11:
        return f"{n} день"
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return f"{n} дні"
    return f"{n} днів"


# --- read model: project-status ----------------------------------------------------------------------------------------

def project_status(project: Path | None, at: datetime.datetime | None = None) -> dict | None:
    if project is None:
        return None
    at = at or datetime.datetime.now()
    state = project / STATE
    view = {"project": project.name, "path": str(project), "tracker": None, "index": None, "index_warning": None,
            "buttons": ["Оновити індекс"]}
    try:
        settings = read_settings(project)
        t = settings.get("tracker") or {}
        if t.get("kind"):
            via = f"MCP {t.get('mcp_server')}" if t.get("access") == "mcp" else (t.get("cli") or CLI.get(t["kind"]))
            name = {"youtrack": "YouTrack", "gitlab": "GitLab", "github": "GitHub", "jira": "Jira"}.get(t["kind"],
                                                                                                         t["kind"])
            view["tracker"] = f"{name} ({via})"
    except DomainError as exc:
        view["tracker"] = f"помилка: {exc.message}"
    try:
        checked = json.loads((state / "settings-check.json").read_text(encoding="utf-8"))
        if checked.get("type") == "settings/check-failed":
            view["tracker"] = f"помилка: {checked['reason']}"
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    try:
        built = json.loads((state / "index.json").read_text(encoding="utf-8"))
        age = at - datetime.datetime.strptime(built["at"], "%Y-%m-%d %H:%M")
        hours, minutes = int(age.total_seconds() // 3600), int(age.total_seconds() % 3600 // 60)
        ago = f"{days(age.days)} тому" if age.days >= 1 else (f"{hours} год {minutes} хв тому" if hours else
                                                              f"{minutes} хв тому")
        tickets = f", {built['tickets']} тікетів" if built.get("tickets") is not None else ""
        view["index"] = f"{built['documents']} документів{tickets}, {ago}"
        if age.days >= 1:
            view["index_warning"] = f"індексу {days(age.days)} — варто оновити"
        if built.get("warning"):
            view["index_warning"] = built["warning"]
    except (FileNotFoundError, json.JSONDecodeError, KeyError, ValueError):
        view["index_warning"] = "індексу ще немає"
    return view
