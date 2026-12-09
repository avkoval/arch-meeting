"""Model check: which scenarios of model/event-model.yaml have a passing test (tests/, @scenario markers).

Run: uv run --group dev python -m dev.model_check [--slices id,id]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent


class Collect:
    def __init__(self):
        self.results: dict[tuple[str, str], str] = {}

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_makereport(self, item, call):
        outcome = yield
        report = outcome.get_result()
        marker = item.get_closest_marker("scenario")
        if marker and (report.when == "call" or report.outcome != "passed"):
            key = tuple(marker.args)
            if report.outcome != "passed" or key not in self.results:
                self.results[key] = report.outcome


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--slices", default="", help="only these slice ids (comma-separated)")
    args = ap.parse_args(argv)
    collect = Collect()
    pytest.main(["-q", "-p", "no:cacheprovider", str(ROOT / "tests")], plugins=[collect])
    model = yaml.safe_load((ROOT / "model" / "event-model.yaml").read_text(encoding="utf-8"))
    wanted = {s.strip() for s in args.slices.split(",") if s.strip()}
    known = {(s["id"], sc["name"]) for s in model["slices"] for sc in (s.get("gwt") or []) + (s.get("gt") or [])}
    bad = 0
    print()
    for s in model["slices"]:
        if wanted and s["id"] not in wanted:
            continue
        names = [sc["name"] for sc in (s.get("gwt") or []) + (s.get("gt") or [])]
        status = [collect.results.get((s["id"], n)) for n in names]
        passed = sum(st == "passed" for st in status)
        mark = "✓" if passed == len(names) else ("✗" if any(st == "failed" for st in status) else "·")
        if mark == "✗" or (wanted and mark != "✓"):
            bad += 1
        print(f"{mark} {s['id']:28} {passed}/{len(names)}")
        for n, st in zip(names, status):
            if st != "passed" and (wanted or st == "failed"):
                print(f"    {st or 'no test'}: {n}")
    stray = sorted(k for k in collect.results if k not in known)
    for k in stray:
        bad += 1
        print(f"? test names a scenario the model does not have: {k[0]} / {k[1]}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
