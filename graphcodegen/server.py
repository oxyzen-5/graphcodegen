"""HTTP API + static UI."""

from __future__ import annotations

import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Callable

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse
from starlette.background import BackgroundTask
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .generator import ActiveRunError, Generator
from .export import ExportError, export_project, export_zip
from .handedits import apply_spec, node_changes, propose_spec
from .search import search as search_nodes
from .importer import ImportError_, create_imported_project, expand_imported_node, list_files, rescan_changed, scan_project
from .summary import SUMMARY_DIR, new_files
from .llm import LLM
from .models import Graph, Link
from .planner import expand_node, plan_app
from .store import Project, Workspace
from .testrun import TestRunner

STATIC = Path(__file__).parent / "static"


class Jobs:
    """Background jobs for planning calls (generation has its own persisted runs)."""

    def __init__(self) -> None:
        self._jobs: dict[str, dict] = {}
        self._lock = threading.Lock()

    def start(self, kind: str, fn: Callable[..., object], *, background: bool = True, progress: bool = False) -> dict:
        """Run fn in a job. With progress=True, fn receives a callback whose messages the job keeps."""
        job = {
            "id": uuid.uuid4().hex[:12], "kind": kind, "status": "running", "error": None, "result": None,
            "started": time.time(), "progress": [],
        }  # fmt: skip
        if progress:
            plain = fn
            fn = lambda: plain(lambda msg: job["progress"].append(msg))  # noqa: E731
        with self._lock:
            self._jobs[job["id"]] = job

        def run() -> None:
            try:
                result = fn()
                job["result"] = result if isinstance(result, dict) else None
                job["status"] = "done"
            except Exception as exc:  # noqa: BLE001
                job["status"] = "failed"
                job["error"] = str(exc)

        if background:
            threading.Thread(target=run, daemon=True).start()
        else:
            run()
        return job

    def get(self, job_id: str) -> dict:
        with self._lock:
            if job_id not in self._jobs:
                raise KeyError(job_id)
            job = dict(self._jobs[job_id])
        job["progress"] = job["progress"][-20:]
        return job


class NewProject(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(min_length=1, max_length=4000)


class NodePatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=120)
    spec: str | None = Field(default=None, max_length=8000)
    # Full replacement of the node's "uses" links when given.
    links: list[Link] | None = Field(default=None, max_length=50)


class ImportRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    path: str = Field(min_length=1, max_length=4096)
    # Work on a copy in the workspace instead of in the folder itself.
    work_on_copy: bool = False


class ExportRequest(BaseModel):
    path: str = Field(min_length=1, max_length=4096)


class SearchRequest(BaseModel):
    q: str = Field(min_length=1, max_length=1000)


class SpecUpdate(BaseModel):
    spec: str = Field(min_length=1, max_length=8000)


class GenerateRequest(BaseModel):
    # Optional one-off change for this run ("Request a change"); empty = generate from the specs as they are.
    request: str = Field("", max_length=4000)


class AcceptRequest(BaseModel):
    # node id -> spec text, as edited in review, replacing the run's proposed spec updates.
    specs: dict[str, str] = Field(default_factory=dict)


class NewNode(BaseModel):
    parent: str
    title: str = Field(min_length=1, max_length=120)
    spec: str = Field(default="", max_length=8000)


def graph_view(graph: Graph, hand: dict[str, list[str]] | None = None) -> dict:
    """Graph JSON plus derived status fields for the UI."""
    hand = hand or {}
    statuses = {n.id: n.status() for n in graph.nodes}
    nodes = []
    for n in graph.nodes:
        below = [d.id for d in graph.subtree(n.id)[1:]]
        nodes.append(
            {
                **n.model_dump(),
                "status": statuses[n.id],
                "pending_below": sum(1 for d in below if statuses[d] != "generated"),
                "hand_edited": hand.get(n.id, []),
            }
        )
    return {"project": graph.project.model_dump(), "root": graph.root, "nodes": nodes}


def validate_links(graph: Graph, node_id: str, links: list[Link]) -> list[Link]:
    """Dedupe, and reject links to missing nodes or to the node itself."""
    out: list[Link] = []
    seen: set[str] = set()
    for link in links:
        if link.to == node_id:
            raise HTTPException(400, "a node cannot use itself")
        if not graph.has(link.to):
            raise HTTPException(400, f"no node {link.to!r} to link to")
        if link.to not in seen:
            seen.add(link.to)
            out.append(Link(to=link.to, kind=link.kind.strip() or "uses"))
    return out


def create_app(
    workspace: Workspace, llm: LLM, *, background: bool = True, tester: TestRunner | None = None
) -> FastAPI:
    app = FastAPI(title="graphcodegen", docs_url="/api/docs")
    jobs = Jobs()
    generator = Generator(llm, tester)

    def project_or_404(slug: str) -> Project:
        try:
            return workspace.project(slug)
        except KeyError:
            raise HTTPException(404, f"no project {slug!r}") from None

    def node_or_404(graph: Graph, node_id: str):
        try:
            return graph.get(node_id)
        except KeyError:
            raise HTTPException(404, f"no node {node_id!r}") from None

    @app.get("/api/projects")
    def list_projects() -> list[dict]:
        out = []
        for m in workspace.list_projects():
            project = workspace.project(m.slug)
            # Summary for the home page: how many nodes are in each status, when the graph last changed,
            # and whether a generation is running or waiting for review.
            counts = {"draft": 0, "generated": 0, "stale": 0, "failed": 0}
            try:
                for n in project.load().nodes:
                    counts[n.status()] += 1
                updated = project.graph_path.stat().st_mtime
            except (OSError, ValueError):
                updated = None
            active = generator.active_run(project)
            out.append({**m.model_dump(), "in_place": project.in_place, "code_dir": str(project.app_dir),
                        "counts": counts, "nodes": sum(counts.values()), "updated": updated,
                        "run": active.status if active else None})
        out.sort(key=lambda p: p["updated"] or 0, reverse=True)
        return out

    @app.delete("/api/projects/{slug}")
    def delete_project(slug: str) -> dict:
        """Remove a project from the list; its code is kept (in place: untouched; otherwise moved aside)."""
        project = project_or_404(slug)
        with project.lock:
            active = generator.active_run(project)
            if active and generator.is_working(active):
                raise HTTPException(409, "a generation is running for this app; wait for it to finish, then reject it")
            generator.discard_active(project)
            kept = workspace.remove_project(project)
        return {"slug": slug, "kept_code": str(kept) if kept else None}

    @app.post("/api/projects", status_code=201)
    def new_project(body: NewProject) -> dict:
        project = workspace.create_project(body.name.strip(), body.description.strip())
        job = jobs.start("plan", lambda: plan_app(project, llm), background=background)
        return {"slug": project.slug, "job": job}

    @app.post("/api/projects/import", status_code=201)
    def import_project(body: ImportRequest) -> dict:
        """Import an existing codebase (in place, or as a copy), then scan it into nodes in a job."""
        try:
            project = create_imported_project(workspace, body.name.strip(), Path(body.path.strip()), copy=body.work_on_copy)
        except (ImportError_, OSError) as exc:
            raise HTTPException(400, str(exc)) from None
        except Exception as exc:  # noqa: BLE001 - e.g. git clone failing
            raise HTTPException(400, f"could not copy {body.path}: {exc}") from None
        if project.restored:
            job = jobs.start("import", lambda: {"restored": True}, background=False)
        else:
            job = jobs.start("import", lambda emit: scan_project(project, llm, emit), background=background, progress=True)
        return {"slug": project.slug, "job": job, "restored": project.restored}

    @app.post("/api/projects/{slug}/search")
    def search(slug: str, body: SearchRequest) -> dict:
        """Ask Claude which nodes a question or wanted change is about (uses a code search too)."""
        project = project_or_404(slug)
        return search_nodes(project, body.q.strip(), llm)

    @app.post("/api/projects/{slug}/export")
    def export_to_folder(slug: str, body: ExportRequest) -> dict:
        """Save the code (a git repository with history) and the graph to a folder."""
        project = project_or_404(slug)
        try:
            return export_project(project, Path(body.path.strip()))
        except (ExportError, OSError) as exc:
            raise HTTPException(400, str(exc)) from None

    @app.get("/api/projects/{slug}/export.zip")
    def export_download(slug: str) -> FileResponse:
        project = project_or_404(slug)
        archive = export_zip(project)
        return FileResponse(
            archive, media_type="application/zip", filename=f"{slug}.zip",
            background=BackgroundTask(shutil.rmtree, archive.parent, ignore_errors=True),
        )  # fmt: skip

    @app.post("/api/projects/{slug}/plan")
    def replan(slug: str) -> dict:
        project = project_or_404(slug)
        with project.lock:
            imported = project.load().project.imported_from
        if imported:  # re-scan the code instead of planning from the description
            return {"job": jobs.start("import", lambda emit: scan_project(project, llm, emit), background=background, progress=True)}
        return {"job": jobs.start("plan", lambda: plan_app(project, llm), background=background)}

    @app.get("/api/projects/{slug}")
    def get_project(slug: str) -> dict:
        project = project_or_404(slug)
        with project.lock:
            graph = project.load()
            view = graph_view(graph, node_changes(project, graph))
            # Where the generated code lives, so the UI can tell people where to find it.
            view["code_dir"] = str(project.app_dir.resolve())
            listed = list_files(project.app_dir)
            view["code_files"] = len(listed)
            view["in_place"] = project.in_place
            view["branch"] = project.branch if project.in_place else None
            view["summary_dir"] = str(project.app_dir.resolve() / SUMMARY_DIR) if project.in_place else None
            view["new_files"] = new_files(project, graph, listed)
        active = generator.active_run(project)
        view["active_run"] = active.model_dump() if active else None
        return view

    @app.post("/api/projects/{slug}/rescan-changed")
    def rescan(slug: str) -> dict:
        """Re-read only the nodes whose code changed since their text last matched it."""
        project = project_or_404(slug)
        return {"job": jobs.start("rescan", lambda emit: rescan_changed(project, llm, emit), background=background, progress=True)}

    @app.get("/api/projects/{slug}/export/mermaid", response_class=PlainTextResponse)
    def export_mermaid(slug: str) -> PlainTextResponse:
        project = project_or_404(slug)
        with project.lock:
            text = project.load().to_mermaid()
        return PlainTextResponse(text, headers={"Content-Disposition": f'inline; filename="{slug}.mmd"'})

    @app.patch("/api/projects/{slug}/nodes/{node_id}")
    def patch_node(slug: str, node_id: str, body: NodePatch) -> dict:
        project = project_or_404(slug)
        with project.lock:
            graph = project.load()
            node = node_or_404(graph, node_id)
            if body.title is not None:
                node.title = body.title.strip()
            if body.spec is not None:
                node.spec = body.spec
            if body.links is not None:
                node.links = validate_links(graph, node.id, body.links)
            node.failed = False
            project.save(graph)
            return {"id": node.id, "status": node.status(), "links": [link.model_dump() for link in node.links]}

    @app.post("/api/projects/{slug}/nodes", status_code=201)
    def add_node(slug: str, body: NewNode) -> dict:
        project = project_or_404(slug)
        with project.lock:
            graph = project.load()
            node_or_404(graph, body.parent)
            node = graph.add_child(body.parent, body.title.strip(), body.spec)
            node.planned = True
            project.save(graph)
            return {"id": node.id}

    @app.delete("/api/projects/{slug}/nodes/{node_id}")
    def delete_node(slug: str, node_id: str) -> dict:
        project = project_or_404(slug)
        with project.lock:
            graph = project.load()
            node_or_404(graph, node_id)
            try:
                removed = graph.remove_subtree(node_id)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from None
            project.save(graph)
            return {"removed": removed}

    @app.post("/api/projects/{slug}/nodes/{node_id}/expand")
    def expand(slug: str, node_id: str) -> dict:
        project = project_or_404(slug)
        with project.lock:
            graph = project.load()
            node_or_404(graph, node_id)
        if graph.project.imported_from:
            fn = lambda emit: expand_imported_node(project, node_id, llm, emit)  # noqa: E731
            return {"job": jobs.start("expand", fn, background=background, progress=True)}
        return {"job": jobs.start("expand", lambda: expand_node(project, node_id, llm), background=background)}

    @app.post("/api/projects/{slug}/nodes/{node_id}/spec-from-code")
    def spec_from_code(slug: str, node_id: str) -> dict:
        """Start a job asking Claude for a spec that describes the node's hand edits."""
        project = project_or_404(slug)
        with project.lock:
            node_or_404(project.load(), node_id)
        return {"job": jobs.start("spec", lambda: propose_spec(project, node_id, llm), background=background)}

    @app.post("/api/projects/{slug}/nodes/{node_id}/adopt-spec")
    def adopt_spec(slug: str, node_id: str, body: SpecUpdate) -> dict:
        """Use a spec that describes the current code: acknowledges the node's hand edits."""
        project = project_or_404(slug)
        with project.lock:
            node_or_404(project.load(), node_id)
            graph = apply_spec(project, node_id, body.spec)
            return {"id": node_id, "status": graph.get(node_id).status()}

    @app.post("/api/projects/{slug}/nodes/{node_id}/generate", status_code=202)
    def generate(slug: str, node_id: str, body: GenerateRequest | None = None) -> dict:
        project = project_or_404(slug)
        with project.lock:
            node_or_404(project.load(), node_id)
        try:
            run = generator.start(project, node_id, request=body.request if body else "", background=background)
        except (ActiveRunError, ValueError) as exc:  # ValueError: an in-place folder with uncommitted changes
            raise HTTPException(409, str(exc)) from None
        return generator.get_run(project, run.id).model_dump()

    @app.get("/api/projects/{slug}/runs")
    def runs(slug: str) -> list[dict]:
        project = project_or_404(slug)
        return [r.model_dump(exclude={"diff"}) for r in generator.list_runs(project)]

    @app.get("/api/projects/{slug}/runs/{run_id}")
    def get_run(slug: str, run_id: str) -> dict:
        project = project_or_404(slug)
        try:
            return generator.get_run(project, run_id).model_dump()
        except KeyError:
            raise HTTPException(404, f"no run {run_id!r}") from None

    @app.post("/api/projects/{slug}/runs/{run_id}/{action}")
    def decide(slug: str, run_id: str, action: str, body: AcceptRequest | None = None) -> dict:
        project = project_or_404(slug)
        actions = {
            "accept": lambda: generator.accept(project, run_id, body.specs if body else None),
            "reject": lambda: generator.reject(project, run_id),
            "retest": lambda: generator.retest(project, run_id, background=background),
            "fix": lambda: generator.fix(project, run_id, background=background),
        }
        if action not in actions:
            raise HTTPException(404, "unknown action")
        try:
            run = actions[action]()
        except KeyError:
            raise HTTPException(404, f"no run {run_id!r}") from None
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        return generator.get_run(project, run.id).model_dump()

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str) -> dict:
        try:
            return jobs.get(job_id)
        except KeyError:
            raise HTTPException(404, "no such job") from None

    @app.get("/api/fs/dirs")
    def list_dirs(request: Request, path: str = "~", hidden: bool = False) -> dict:
        """Subfolders of a folder, for the import form's folder browser. Folder names only (no file contents),
        and only for requests from this computer, since it shows the local disk."""
        if not request.client or request.client.host not in ("127.0.0.1", "::1", "localhost", "testclient"):
            raise HTTPException(403, "the folder browser only works from this computer")
        folder = Path(path or "~").expanduser()
        try:
            folder = folder.resolve(strict=True)
        except OSError:
            raise HTTPException(404, f"no folder {path}") from None
        if not folder.is_dir():
            raise HTTPException(400, f"{path} is not a folder")
        dirs = []
        try:
            entries = sorted(folder.iterdir(), key=lambda p: p.name.lower())
        except PermissionError:
            raise HTTPException(403, f"no permission to read {folder}") from None
        for p in entries:
            if not hidden and p.name.startswith("."):
                continue
            try:
                if not p.is_dir():
                    continue
                dirs.append({"name": p.name, "git": (p / ".git").exists(),
                             "graph": (p / "graphcodegen_summary").is_dir()})
            except OSError:
                continue
        return {"path": str(folder), "parent": str(folder.parent) if folder.parent != folder else None,
                "home": str(Path.home()), "git": (folder / ".git").exists(), "dirs": dirs}

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    @app.middleware("http")
    async def revalidate_ui(request, call_next):
        # The UI is a few small unbundled files: make browsers revalidate so upgrades show up at once.
        response = await call_next(request)
        if request.url.path == "/" or request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
