"""Every test names the model scenario it proves: ``@scenario("slice-id", "scenario name")``.

``python -m dev.model_check`` runs the tests and lists, per slice of model/event-model.yaml, which scenarios have a
passing test.
"""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def scenario(slice_id: str, name: str):
    return pytest.mark.scenario(slice_id, name)


def pytest_configure(config):
    config.addinivalue_line("markers", "scenario(slice, name): the model scenario a test proves")


@pytest.fixture
def ws(tmp_path):
    import arch_meeting
    w = tmp_path / "ws"
    w.mkdir()
    arch_meeting.PROJECTS.pop(str(w), None)
    return w


def git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                   env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.org", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@example.org", "HOME": str(cwd), "PATH": "/usr/bin:/bin"})


@pytest.fixture
def project(tmp_path):
    """A small project repository with documents, code and settings (GitLab via glab)."""
    p = tmp_path / "acme-portal"
    (p / "docs").mkdir(parents=True)
    (p / "plan").mkdir()
    (p / "src" / "export").mkdir(parents=True)
    (p / "docs" / "tz.org").write_text("#+TITLE: Технічне завдання\n* Пошук\nПовнотекстовий пошук.\n* Експорт\nCSV.\n")
    (p / "docs" / "api.md").write_text("# API\n## Endpoints\nGET /datasets\n")
    (p / "plan" / "estimate.org").write_text("* Оцінка\n120 год.\n")
    (p / "src" / "export" / "views.py").write_text("def export(request):\n" + "    pass\n" * 100)
    (p / ".arch-meeting-settings.yaml").write_text(
        "project: acme-portal\ndefault_type: daily\ndocs: [docs, plan]\ncode:\n  - {name: portal, path: .}\n"
        "tracker:\n  kind: gitlab\n  project: acme/portal\n  access: cli\n  cli: glab\n"
        "index:\n  max_kb: 30\n  exclude: ['**/node_modules', '*.pdf']\n")
    git("init", "-q", cwd=p)
    return p
