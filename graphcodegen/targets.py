"""Target stacks: conventions the planner and generator follow for generated apps."""

from __future__ import annotations

TARGETS: dict[str, str] = {
    "python-fastapi": """Target stack: Python 3.10+ (code and tests must also run on 3.10: e.g. datetime.fromisoformat
rejects a trailing "Z" before 3.11, and there is no tomllib or typing.Self), FastAPI, Pydantic v2, SQLAlchemy 2.0 with SQLite for persistence,
pytest for tests. Server-rendered or static HTML pages are allowed for UI nodes (Jinja2 templates or
files under app/static/); no JavaScript build step.

Code layout:
- app/main.py creates the FastAPI instance and includes every feature router.
- app/<top_level_key>/ is the package for each top-level node (its key is the last segment of the
  node id, e.g. node app.tasks -> app/tasks/). Subnodes live in modules inside their top-level package.
- app/core/ holds shared settings, the database engine/session and base models.
- tests/ holds pytest tests; requirements.txt at the repository root lists dependencies.
- Run with: uvicorn app.main:app --reload""",
}


def target_brief(target: str) -> str:
    return TARGETS.get(target, f"Target stack: {target}.")
