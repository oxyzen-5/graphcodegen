"""Review-time pytest runs, the fix loop, and link editing."""

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from graphcodegen.generator import Generator
from graphcodegen.llm import FakeLLM
from graphcodegen.planner import plan_app
from graphcodegen.server import create_app
from graphcodegen.store import Workspace
from graphcodegen.testrun import TestRunner, parse_pytest

TESTER = TestRunner(python=sys.executable, timeout=120)


def buggy_then_fixed_agent():
    """First pass writes a bug its own test catches; the follow-up pass fixes it."""
    calls = []

    def agent(prompt, cwd, emit):
        calls.append(prompt)
        fixed = "FOLLOW-UP PASS" in prompt
        (cwd / "calc.py").write_text(f"def add(a, b):\n    return a {'+' if fixed else '-'} b\n")
        (cwd / "tests").mkdir(exist_ok=True)
        (cwd / "tests/test_calc.py").write_text(
            "import sys, pathlib\nsys.path.insert(0, str(pathlib.Path(__file__).parents[1]))\n"
            "from calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n"
        )
        return {"nodes": [{"id": "app.storage", "files": ["calc.py"], "contract": "add(a, b)"}], "summary": "calc"}

    return agent, calls


def test_failing_tests_then_fix_then_accept(tmp_path: Path):
    project = Workspace(tmp_path / "home").create_project("Demo", "calc")
    plan_app(project, FakeLLM())
    agent, calls = buggy_then_fixed_agent()
    gen = Generator(FakeLLM(agent_fn=agent), TESTER)

    run = gen.get_run(project, gen.start(project, "app.storage", background=False).id)
    assert run.status == "review"
    assert run.tests.status == "failed" and run.tests.failed == 1
    assert "assert -1 == 5" in run.tests.output

    run = gen.get_run(project, gen.fix(project, run.id, background=False).id)
    assert "assert -1 == 5" in calls[-1]
    assert run.status == "review" and run.fix_attempts == 1
    assert run.tests.status == "passed" and run.tests.passed == 1
    assert sorted(run.files) == ["calc.py", "tests/test_calc.py"]
    with pytest.raises(ValueError, match="nothing to fix"):
        gen.fix(project, run.id, background=False)

    run = gen.get_run(project, gen.retest(project, run.id, background=False).id)
    assert run.tests.status == "passed" and not run.testing

    gen.accept(project, run.id)
    assert "a + b" in (project.app_dir / "calc.py").read_text()
    assert project.load().get("app.storage").owns == ["calc.py", "tests/test_calc.py"]


def test_no_tests_is_skipped(tmp_path: Path):
    project = Workspace(tmp_path / "home").create_project("Demo", "x")
    plan_app(project, FakeLLM())
    gen = Generator(FakeLLM(), TESTER)
    run = gen.get_run(project, gen.start(project, "app.storage", background=False).id)
    assert run.tests.status == "skipped"


def test_parse_pytest_summaries():
    r = parse_pytest("...\n===== 2 failed, 40 passed, 1 error in 1.2s =====\n", 1)
    assert (r.status, r.passed, r.failed, r.errors) == ("failed", 40, 2, 1)
    assert r.summary == "2 failed, 40 passed, 1 error in 1.2s"
    assert parse_pytest("3 passed in 0.1s", 0).status == "passed"
    assert parse_pytest("no tests ran in 0.01s", 5).status == "skipped"
    assert parse_pytest("ImportError while loading conftest", 4).status == "error"


def test_link_editing_and_fix_over_http(tmp_path: Path):
    agent, _ = buggy_then_fixed_agent()
    c = TestClient(create_app(Workspace(tmp_path / "home"), FakeLLM(agent_fn=agent), background=False, tester=TESTER))
    slug = c.post("/api/projects", json={"name": "Shop", "description": "x"}).json()["slug"]

    url = f"/api/projects/{slug}/nodes/app.items.create_item"
    links = [{"to": "app.storage"}, {"to": "app.storage"}, {"to": "app.items.list_items", "kind": "calls"}]
    res = c.patch(url, json={"links": links})
    assert res.status_code == 200
    assert res.json()["links"] == [{"to": "app.storage", "kind": "uses"}, {"to": "app.items.list_items", "kind": "calls"}]
    assert c.patch(url, json={"links": [{"to": "app.items.create_item"}]}).status_code == 400
    assert c.patch(url, json={"links": [{"to": "nope"}]}).status_code == 400
    assert c.patch(url, json={"links": []}).json()["links"] == []

    run = c.post(f"/api/projects/{slug}/nodes/app.storage/generate").json()
    assert run["tests"]["status"] == "failed"
    fixed = c.post(f"/api/projects/{slug}/runs/{run['id']}/fix").json()
    assert fixed["tests"]["status"] == "passed" and fixed["status"] == "review"
    assert c.post(f"/api/projects/{slug}/runs/{run['id']}/bogus").status_code == 404
    assert c.post(f"/api/projects/{slug}/runs/{run['id']}/accept").json()["status"] == "accepted"
    assert c.post(f"/api/projects/{slug}/runs/{run['id']}/retest").status_code == 409
