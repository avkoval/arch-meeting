import datetime
import json

import pytest
import yaml

import project as pj
from conftest import git, scenario
from meeting_types import DomainError

TICKETS = [{"id": f"#{n}", "title": f"T{n}", "state": "opened", "assignee": ""} for n in range(37)]


def fake_tickets(tracker, limit=200):
    return TICKETS


def no_tracker(tracker, limit=200):
    raise DomainError("check-failed", "trackers unreachable")


# --- draft-project-settings ----------------------------------------------------------------------------------------

@scenario("draft-project-settings", "the setup finds the tracker from the git remote and the installed tool")
def test_draft_gitlab():
    d = pj.draft({"name": "acme-portal", "remote": "git@gitlab.example.org:acme/portal.git", "tools": ["glab"],
                  "doc_folders": ["docs", "plan"]})
    assert d["tracker"] == {"kind": "gitlab", "project": "acme/portal", "access": "cli", "cli": "glab"}
    assert d["docs"] == ["docs", "plan"] and d["settings"]["code"] == [{"name": "acme-portal", "path": "."}]
    assert d["settings"]["default_type"] == "generic" and d["to_confirm"] == ["default_type"]


@scenario("draft-project-settings", "ticket ids in commit messages and a connected MCP server point to YouTrack")
def test_draft_youtrack():
    d = pj.draft({"commit_ids": ["ACP-41", "ACP-57"], "mcp_servers": {"claude.ai YouTrack": True}, "tools": []})
    assert d["tracker"] == {"kind": "youtrack", "project": "ACP", "access": "mcp", "mcp_server": "claude.ai YouTrack"}


@scenario("draft-project-settings", "with both an MCP server and a command-line tool the one that needs no extra login is chosen")
def test_draft_prefers_logged_in():
    d = pj.draft({"remote": "git@github.com:example/portal.git", "tools": ["gh"], "logged_in": ["gh"],
                  "mcp_servers": {"github": False}})
    assert d["tracker"]["access"] == "cli" and d["tracker"]["cli"] == "gh"
    assert d["alternative"] == {"access": "mcp", "mcp_server": "github"}


@scenario("draft-project-settings", "with --agent a headless run reads README and CLAUDE.md and fills what the scan could not, with reasons")
def test_draft_agent():
    agent = {"tracker": {"kind": "jira", "project": "ACP", "access": "cli", "cli": "jira"},
             "reasons": {"tracker": ["README.md:L12 links to Jira"]}, "docs": ["docs"]}
    d = pj.draft({"remote": None, "tools": [], "agent": agent})
    assert d["helper"] == "agent" and d["tracker"]["kind"] == "jira"
    assert d["reasons"]["tracker"] == "README.md:L12 links to Jira" and "tracker" in d["to_confirm"]
    assert "ПЕРЕВІРТЕ" in pj.settings_text(d)


def fake_cli(folder, name, body):
    """An executable `name` on PATH that runs ``body`` (Python); it also records that it was called."""
    exe = folder / name
    exe.write_text(f"#!/usr/bin/env python\nimport sys, pathlib\n"
                   f"pathlib.Path({str(folder / (name + '.called'))!r}).write_text(' '.join(sys.argv[1:]))\n{body}")
    exe.chmod(0o755)


CODEX_ANSWER = ("import json, re\nprompt = sys.stdin.read()\n"
                "answer = {p: 'codex: ' + p for p in re.findall(r'=== (.+?) ===', prompt)} or "
                "{'tracker': None, 'docs': ['docs'], 'questions': []}\n"
                "print(json.dumps({'type': 'thread.started', 'thread_id': 'th-1'}))\n"
                "print(json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', "
                "'phase': 'final_answer', 'text': json.dumps(answer)}}))\n")


@pytest.fixture
def codex_only_path(tmp_path, monkeypatch):
    """Codex and Claude both on PATH; Claude only records that it was called."""
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    fake_cli(bin_, "codex", CODEX_ANSWER)
    fake_cli(bin_, "claude", "print('{\"result\": \"[]\"}')\n")
    monkeypatch.setenv("PATH", f"{bin_}:/usr/bin:/bin")
    return bin_


@scenario("draft-project-settings", "setup of a Codex-only project asks Codex, skips `claude mcp list` and writes the provider")
def test_draft_codex_only(project, codex_only_path, monkeypatch):
    monkeypatch.setattr(pj, "logged_in", lambda cli: False)
    found = pj.scan(project, "codex")
    found["agent"] = pj.agent_help(project, found, "codex")
    assert found["mcp_servers"] == {} and found["agent"]["docs"] == ["docs"]
    assert 'sandbox_mode="read-only"' in (codex_only_path / "codex.called").read_text()
    assert not (codex_only_path / "claude.called").exists()
    d = pj.draft(found)
    assert d["settings"]["agent"] == {"provider": "codex"}
    assert yaml.safe_load(pj.settings_text(d))["agent"] == {"provider": "codex"}


@scenario("draft-project-settings", "what neither the scan nor the agent knows is left as a question in the file")
def test_draft_questions():
    d = pj.draft({"remote": None, "tools": [], "commit_ids": []})
    assert d["tracker"] is None
    assert "# ? Де зберігаються тікети проєкту? (youtrack | gitlab | github | jira)" in pj.settings_text(d)


@scenario("draft-project-settings", "an existing settings file is not overwritten; the draft goes next to it")
def test_draft_not_overwritten(project):
    before = (project / pj.SETTINGS).read_text()
    path = pj.write_draft(project, pj.draft({"name": "acme-portal", "tools": []}))
    assert path.name == ".arch-meeting-settings.yaml.new" and (project / pj.SETTINGS).read_text() == before
    assert yaml.safe_load(path.read_text())["project"] == "acme-portal"
    assert pj.LOCAL in (project / ".gitignore").read_text()


# --- check-project-settings ----------------------------------------------------------------------------------------

@scenario("check-project-settings", "the check reads one open ticket through the configured access")
def test_check_ok(project):
    event = pj.check(project, tickets=fake_tickets)
    assert event["type"] == "settings/checked" and event["open_tickets"] == 37
    assert event["tracker"]["access"] == "cli" and event["docs"] == 2


@scenario("check-project-settings", "a tracker that does not answer fails the check with the tool's message")
def test_check_tracker_fails(project, monkeypatch):
    class Run:
        returncode, stdout, stderr = 1, "", "not authenticated"
    monkeypatch.setattr(pj.shutil, "which", lambda c: "/usr/bin/" + c)
    monkeypatch.setattr(pj.subprocess, "run", lambda *a, **k: Run())
    event = pj.check(project)
    assert event["type"] == "settings/check-failed"
    assert event["reason"] == "glab: not authenticated (glab auth login)"


@scenario("check-project-settings", "a token or password in the settings file is refused, the file is in the repository")
def test_check_secret(project):
    with (project / pj.SETTINGS).open("a") as f:
        f.write("token: glpat-abcdefghijklmnop\n")
    with pytest.raises(DomainError) as e:
        pj.check(project, tickets=fake_tickets)
    assert e.value.category == "invalid" and "secrets do not belong" in str(e.value)


@scenario("check-project-settings", "a folder that does not exist is named")
def test_check_missing_folder(project):
    text = (project / pj.SETTINGS).read_text().replace("docs: [docs, plan]", "docs: [docs, specs]")
    (project / pj.SETTINGS).write_text(text)
    event = pj.check(project, tickets=fake_tickets)
    assert event["type"] == "settings/check-failed" and event["reason"] == "docs: specs does not exist"


def _backend_settings(project, tmp_path, repo=True):
    backend = tmp_path / "upstream-backend"
    backend.mkdir()
    (backend / "api").mkdir()
    (backend / "api" / "models.py").write_text("class Dataset: pass\n")
    git("init", "-q", cwd=backend)
    git("add", ".", cwd=backend)
    git("commit", "-qm", "init", cwd=backend)
    text = (project / pj.SETTINGS).read_text().replace(
        "  - {name: portal, path: .}\n",
        "  - {name: portal, path: .}\n  - {name: backend, path: ../acme-backend"
        + (f", repo: '{backend}'" if repo else "") + "}\n")
    (project / pj.SETTINGS).write_text(text)
    return backend


@scenario("check-project-settings", "code in another folder is found through the local override of this computer")
def test_check_local_override(project, tmp_path):
    backend = _backend_settings(project, tmp_path)
    (project / pj.LOCAL).write_text(f"code: {{backend: {backend}}}\n")
    event = pj.check(project, tickets=fake_tickets)
    code = {c["name"]: c for c in event["code"]}
    assert event["type"] == "settings/checked"
    assert code["backend"]["path"] == str(backend) and code["backend"]["from"] == pj.LOCAL


@scenario("check-project-settings", "code that is not on this computer is cloned for the meetings, read-only")
def test_check_clone(project, tmp_path):
    _backend_settings(project, tmp_path)
    event = pj.check(project, clone=True, tickets=fake_tickets)
    code = {c["name"]: c for c in event["code"]}
    assert event["type"] == "settings/checked"
    assert code["backend"]["cloned"] is True
    assert code["backend"]["path"] == str((project / ".arch-meeting" / "repos" / "backend").resolve())
    assert (project / ".arch-meeting" / "repos" / "backend" / "api" / "models.py").is_file()


@scenario("check-project-settings", "missing code without a repo address is named, the rest of the check goes on")
def test_check_missing_code(project, tmp_path):
    _backend_settings(project, tmp_path, repo=False)
    event = pj.check(project, tickets=fake_tickets)
    assert event["type"] == "settings/check-failed" and event["open_tickets"] == 37
    assert "code backend:" in event["reason"] and "has no repo to clone" in event["reason"]


# --- link-project --------------------------------------------------------------------------------------------------

@scenario("link-project", "the workspace names its project; the project's folders become the agent's read-only sources")
def test_link_named(project, tmp_path):
    ws = tmp_path / "meetings" / "m1"
    ws.mkdir(parents=True)
    found = pj.find_project(ws, project)
    assert found == project.resolve()
    assert pj.sources(found, pj.read_settings(found)) == [project / "docs", project / "plan", project]


@scenario("link-project", "without --project the nearest parent folder with a settings file is the project")
def test_link_parent(project):
    ws = project / "meetings" / "2026-12-04-daily"
    ws.mkdir(parents=True)
    assert pj.find_project(ws) == project


@scenario("link-project", "without any project the board works as before, with --source folders only")
def test_link_none(tmp_path):
    ws = tmp_path / "meetings" / "arch"
    ws.mkdir(parents=True)
    assert pj.find_project(ws) is None


@scenario("link-project", "a folder without settings is refused with the command that creates them")
def test_link_without_settings(tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    with pytest.raises(DomainError) as e:
        pj.find_project(tmp_path, other)
    assert e.value.category == "not-found" and f"arch-meeting setup {other}" in str(e.value)


# --- build-project-index -------------------------------------------------------------------------------------------

def fake_summarise(batch, model="haiku"):
    fake_summarise.calls.append([rel for rel, _ in batch])
    return {rel: f"summary of {rel}" for rel, _ in batch}


@pytest.fixture(autouse=True)
def _reset_calls():
    fake_summarise.calls = []


@scenario("build-project-index", "the first build summarises every document in one line and lists modules and open tickets")
def test_index_first(project):
    event = pj.build_index(project, tickets=fake_tickets, summarise=fake_summarise)
    assert (event["documents"], event["summarised"], event["tickets"]) == (3, 3, 37)
    assert event["modules"] >= 1
    text = (project / ".arch-meeting" / "index.md").read_text()
    assert "`docs/tz.org` — Технічне завдання: summary of docs/tz.org [Пошук; Експорт]" in text
    assert "- #3 [opened] T3" in text and "`src/`" in text


@scenario("build-project-index", "a second build summarises only the documents that changed")
def test_index_incremental(project):
    pj.build_index(project, tickets=fake_tickets, summarise=fake_summarise)
    (project / "docs" / "tz.org").write_text("#+TITLE: ТЗ\n* Пошук\nЗмінено.\n")
    (project / "docs" / "new-api.md").write_text("# New API\n")
    fake_summarise.calls = []
    event = pj.build_index(project, tickets=fake_tickets, summarise=fake_summarise)
    assert (event["documents"], event["summarised"], event["reused"]) == (4, 2, 2)
    assert sorted(fake_summarise.calls[0]) == ["docs/new-api.md", "docs/tz.org"]


@scenario("build-project-index", "an index over the size limit keeps headings only for the oldest documents and says so")
def test_index_size_limit(project):
    for n in range(120):
        (project / "docs" / f"doc-{n:03}.md").write_text(f"# Document {n}\n" + "word " * 40 + "\n")
    text = (project / pj.SETTINGS).read_text().replace("max_kb: 30", "max_kb: 8")
    (project / pj.SETTINGS).write_text(text)
    event = pj.build_index(project, tickets=fake_tickets, summarise=fake_summarise)
    assert event["size_kb"] <= 8 and event["shortened"] > 0
    assert f"Note: {event['shortened']} документів — лише назви й заголовки" in \
        (project / ".arch-meeting" / "index.md").read_text()


@scenario("build-project-index", "a tracker that does not answer leaves the tickets out and the rest is built")
def test_index_tracker_down(project):
    event = pj.build_index(project, tickets=no_tracker, summarise=fake_summarise)
    assert event["tickets"] is None and event["documents"] == 3
    assert event["warning"].startswith("трекер недоступний: тікети не увійшли")


@scenario("build-project-index", "the index is git-ignored; it may hold ticket text")
def test_index_gitignored(project):
    pj.build_index(project, tickets=fake_tickets, summarise=fake_summarise)
    assert (project / ".arch-meeting" / ".gitignore").read_text() == "*\n"


@scenario("build-project-index", "a clone made for the meetings is brought up to date before indexing; a checkout of the developer is not")
def test_index_pulls_clones(project, tmp_path):
    upstream = _backend_settings(project, tmp_path)
    pj.check(project, clone=True, tickets=fake_tickets)
    (upstream / "api" / "jobs.py").write_text("def harvest(): pass\n")
    git("add", ".", cwd=upstream)
    git("commit", "-qm", "jobs", cwd=upstream)
    event = pj.build_index(project, tickets=fake_tickets, summarise=fake_summarise)
    assert event["updated"] == ["backend (git pull --ff-only)"]
    assert (project / ".arch-meeting" / "repos" / "backend" / "api" / "jobs.py").is_file()


@scenario("build-project-index", "files the settings exclude are not read")
def test_index_exclude(project):
    (project / "docs" / "scan.pdf").write_text("pdf")
    (project / "docs" / "node_modules").mkdir()
    (project / "docs" / "node_modules" / "x.md").write_text("# x\n")
    names = [str(p.relative_to(project)) for p, _group in pj.documents(project, pj.read_settings(project))]
    assert names == ["docs/api.md", "docs/tz.org", "plan/estimate.org"]


# --- show-project-status -------------------------------------------------------------------------------------------

def _built(project, at, **extra):
    (project / ".arch-meeting").mkdir(exist_ok=True)
    (project / ".arch-meeting" / "index.json").write_text(json.dumps(
        {"at": at, "documents": 85, "tickets": 37, **extra}))


@scenario("show-project-status", "the agent panel shows the project, the tracker and the age of the index")
def test_status(project):
    _built(project, "2026-12-04 09:10")
    view = pj.project_status(project, datetime.datetime(2026, 12, 4, 12, 0))
    assert view["project"] == "acme-portal" and view["tracker"] == "GitLab (glab)"
    assert view["index"] == "85 документів, 37 тікетів, 2 год 50 хв тому" and view["buttons"] == ["Оновити індекс"]


@scenario("show-project-status", "an index older than a day is flagged")
def test_status_old_index(project):
    _built(project, "2026-12-01 09:10")
    view = pj.project_status(project, datetime.datetime(2026, 12, 4, 12, 0))
    assert view["index_warning"] == "індексу 3 дні — варто оновити"


@scenario("show-project-status", "a failed settings check is shown with its reason")
def test_status_check_failed(project):
    (project / ".arch-meeting").mkdir(exist_ok=True)
    (project / ".arch-meeting" / "settings-check.json").write_text(json.dumps(
        {"type": "settings/check-failed", "reason": "glab: not authenticated (glab auth login)"}))
    assert pj.project_status(project)["tracker"] == "помилка: glab: not authenticated (glab auth login)"


def test_tracker_as_one_word_is_explained(project):
    text = (project / pj.SETTINGS).read_text()
    head, _sep, _rest = text.partition("tracker:")
    (project / pj.SETTINGS).write_text(head + "tracker: youtrack\n")
    with pytest.raises(DomainError) as e:
        pj.read_settings(project)
    assert e.value.category == "invalid" and "kind: youtrack" in str(e.value) and "mcp_server" in str(e.value)


# --- document groups (review 2026-12-07) ---------------------------------------------------------------------------

def _docs(project, block):
    text = (project / pj.SETTINGS).read_text().replace("docs: [docs, plan]\n", block)
    (project / pj.SETTINGS).write_text(text)


def _groups(project, groups):
    for folder, files in groups.items():
        (project / folder).mkdir(exist_ok=True)
        for name, body in files.items():
            (project / folder / name).write_text(body)


@scenario("check-project-settings", "labelled document groups are checked field by field")
def test_check_group_fields(project):
    _groups(project, {"customer-requirements": {"tz.org": "* ТЗ\n"}, "other-docs": {"a.md": "# A\n"}})
    _docs(project, "docs:\n  - {path: customer-requirements, label: Вимоги Замовника, priority: 1}\n"
                   "  - {path: other-docs, label: 7, priority: high}\n  - {path: other-docs}\n")
    event = pj.check(project, tickets=fake_tickets)
    assert event["type"] == "settings/check-failed"
    assert event["reason"] == ("docs other-docs: label must be text; docs other-docs: priority must be a whole "
                               "number; docs: other-docs is listed twice")


@scenario("check-project-settings", "an exclude pattern that leaves no document to index is named")
def test_check_exclude_everything(project):
    _groups(project, {"meetings": {"a.org": "* a\n", "b.org": "* b\n"}})
    _docs(project, "docs: [meetings]\n")
    text = (project / pj.SETTINGS).read_text().replace("exclude: ['**/node_modules', '*.pdf']",
                                                       "exclude: ['**/*', '*.pdf']")
    (project / pj.SETTINGS).write_text(text)
    event = pj.check(project, tickets=fake_tickets)
    assert event["type"] == "settings/check-failed" and event["reason"] == "index.exclude: **/* excludes every document"


@scenario("link-project", "labelled document groups and plain folder names are both sources")
def test_link_groups(project):
    _groups(project, {"customer-requirements": {"tz.org": "* ТЗ\n"}, "meetings": {"a.org": "* a\n"}})
    _docs(project, "docs:\n  - {path: customer-requirements, label: Вимоги Замовника, priority: 1}\n  - meetings\n")
    assert pj.sources(project, pj.read_settings(project)) == [project / "customer-requirements",
                                                             project / "meetings", project]


@scenario("build-project-index", "** in an exclude pattern spans folders and nothing more")
def test_globstar(project):
    rels = ["meetings/a.org", "meetings/call.evidence/shot.md", "meetings/x/call.evidence/n.md", "meetings/call.txt",
            "meetings/x/call.txt"]
    for rel in rels:
        (project / rel).parent.mkdir(parents=True, exist_ok=True)
        (project / rel).write_text("x\n")
    _docs(project, "docs: [meetings]\n")
    text = (project / pj.SETTINGS).read_text().replace("exclude: ['**/node_modules', '*.pdf']",
                                                       "exclude: ['**/*.evidence/*', 'meetings/*.txt']")
    (project / pj.SETTINGS).write_text(text)
    found = [str(f.relative_to(project)) for f, _g in pj.documents(project, pj.read_settings(project))]
    assert found == ["meetings/a.org", "meetings/x/call.txt"]
    assert pj._excluded("a/node_modules/b/c.md", ["**/node_modules"]) and pj._excluded("x/y.pdf", ["*.pdf"])
    assert not pj._excluded("docs/a.org", ["**/*.evidence/*"])


@scenario("build-project-index", "each document group is a section of the index, the most authoritative first")
def test_sections_by_priority(project):
    _groups(project, {"customer-requirements": {"tz.org": "* ТЗ\n"}, "other-docs": {"a.md": "# A\n"},
                      "meetings": {"m.org": "* M\n"}})
    _docs(project, "docs:\n  - meetings\n  - {path: other-docs, label: Наші документи, priority: 3}\n"
                   "  - {path: customer-requirements, label: Вимоги Замовника, priority: 1}\n")
    pj.build_index(project, tickets=fake_tickets, summarise=fake_summarise)
    text = (project / ".arch-meeting" / "index.md").read_text()
    heads = [l[3:] for l in text.splitlines() if l.startswith("## ")]
    assert heads[:3] == ["Вимоги Замовника", "Наші документи", "meetings"] and "Documents" not in heads


@scenario("build-project-index", "plain folder names keep working, one section per folder in the listed order")
def test_plain_sections(project):
    pj.build_index(project, tickets=fake_tickets, summarise=fake_summarise)
    text = (project / ".arch-meeting" / "index.md").read_text()
    assert [l[3:] for l in text.splitlines() if l.startswith("## ")][:2] == ["docs", "plan"]


@scenario("build-project-index", "over the size limit the lowest-priority groups are shortened first, the customer's requirements last")
def test_shortening_order(project):
    import os
    _groups(project, {"customer-requirements": {f"req-{n:02}.md": f"# Вимога {n}\n" + "".join(f"## Розділ вимог номер {k}\n" for k in range(6))
                                                for n in range(30)},
                      "other-docs": {f"note-{n:02}.md": f"# Нотатка {n}\n" + "".join(f"## Розділ нотатки номер {k}\n" for k in range(6))
                                     for n in range(30)}})
    for f in (project / "customer-requirements").iterdir():     # the customer's documents are the oldest
        os.utime(f, (1_000_000, 1_000_000))
    _docs(project, "docs:\n  - {path: customer-requirements, label: Вимоги Замовника, priority: 1}\n"
                   "  - {path: other-docs, label: Наші документи, priority: 3}\n")
    text = (project / pj.SETTINGS).read_text().replace("max_kb: 30", "max_kb: 12")
    (project / pj.SETTINGS).write_text(text)
    event = pj.build_index(project, tickets=lambda t, limit=200: [], summarise=fake_summarise)
    index = (project / ".arch-meeting" / "index.md").read_text()
    assert 0 < event["shortened"] <= 30
    req = [l for l in index.splitlines() if l.startswith("- `customer-requirements/") and ".md` — " in l]
    notes = [l for l in index.splitlines() if l.startswith("- `other-docs/") and ".md` — " in l]
    assert req and all(": summary of" in l for l in req), [l[:80] for l in req if ": summary of" not in l][:3]
    assert any(": summary of" not in l for l in notes)           # shortened


def test_plain_and_mixed_lists_normalise():
    plain, errors = pj.doc_groups(["docs", "plan"])
    assert not errors and [(g["path"], g["label"], g["priority"]) for g in plain] == [("docs", "docs", 1),
                                                                                    ("plan", "plan", 1)]
    mixed, errors = pj.doc_groups(["meetings", {"path": "c", "label": "Вимоги", "priority": 1},
                                   {"path": "o", "label": "Наші", "priority": 3}])
    assert not errors and [(g["path"], g["priority"]) for g in mixed] == [("c", 1), ("o", 3), ("meetings", 4)]


@scenario("build-project-index", "a Codex-only project is summarised by Codex, and an MCP tracker is not read through Claude")
def test_index_codex_only(project, codex_only_path):
    text = (project / pj.SETTINGS).read_text()
    text = text.replace("  access: cli\n  cli: glab\n", "  access: mcp\n  mcp_server: claude.ai GitLab\n")
    (project / pj.SETTINGS).write_text(text + "agent:\n  provider: codex\n")
    event = pj.build_index(project)
    assert event["summarised"] == 3 and event["tickets"] is None
    assert "needs Claude Code, and this project uses Codex only; use access: cli" in event["warning"]
    assert "codex: docs/tz.org" in (project / ".arch-meeting" / "index.md").read_text()
    assert 'model_reasoning_effort="low"' in (codex_only_path / "codex.called").read_text()
    assert not (codex_only_path / "claude.called").exists()


def test_local_settings_choose_codex(project):
    (project / pj.LOCAL).write_text("agent:\n  provider: codex\n")
    assert pj.read_settings(project)["agent"] == {"provider": "codex"}


@scenario("build-project-index", "a full build summarises the documents an earlier build left without a summary")
def test_full_build_after_no_summaries(project):
    first = pj.build_index(project, summaries=False, tickets=fake_tickets, summarise=fake_summarise)
    assert first["summarised"] == 0 and fake_summarise.calls == []
    second = pj.build_index(project, tickets=fake_tickets, summarise=fake_summarise)
    assert (second["summarised"], second["reused"]) == (3, 0)
    assert "summary of docs/tz.org" in (project / ".arch-meeting" / "index.md").read_text()
    third = pj.build_index(project, tickets=fake_tickets, summarise=fake_summarise)
    assert (third["summarised"], third["reused"]) == (0, 3)
