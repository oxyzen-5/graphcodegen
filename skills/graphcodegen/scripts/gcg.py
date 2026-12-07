#!/usr/bin/env python3
"""Thin client for a running graphcodegen server (default http://127.0.0.1:8765).

Usage: gcg.py <command> [args]   (set GCG_URL to use another server)

  up                                  is the server running? start it in the background if not
  projects                            list projects
  show <slug>                         the graph as an indented outline (id, status, title, owned files)
  node <slug> <node_id>               one node in full (spec, links, contract, owns)
  new <name> <description>            create a project; Claude plans the graph (waits for the job)
  import <name> <path> [--copy]       import existing code (in place unless --copy); waits for the scan
  edit <slug> <node_id> [--title T] [--spec S | --spec-file F] [--links id,id,...]
  add <slug> <parent_id> <title> [spec]
  rm <slug> <node_id>                 delete a node and its subtree
  expand <slug> <node_id>             plan subnodes of a node (waits)
  generate <slug> <node_id> [--request TEXT | --request-file F]
                                      generate node + subtree; waits until review/failed. With a request:
                                      make that one change, and propose card text describing it
  spec-updates <slug> <run_id>        the card text a change-request run proposes (saved on accept)
  run <slug> <run_id> [--diff]        show a run (tests, summary, files; --diff prints the diff)
  runs <slug>                         list runs
  accept|reject|fix|retest <slug> <run_id>   decide on a run awaiting review (fix/retest wait)
  accept <slug> <run_id> --spec <node_id> <file>   accept, saving that file as the node's text instead
  search <slug> <question>            which nodes is this about?
  rescan <slug>                       re-read nodes whose code changed by hand (waits)
  mermaid <slug>                      print the graph as Mermaid
  export <slug> <folder>              export code (git) + graph to a folder
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request

BASE = os.environ.get("GCG_URL", "http://127.0.0.1:8765").rstrip("/")
VENV_BIN = os.path.expanduser("~/.venvs/graphcodegen/bin/graphcodegen")


def call(method: str, path: str, body: dict | None = None, *, raw: bool = False, timeout: float = 60):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            text = resp.read().decode()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode()
        try:
            detail = json.loads(detail).get("detail", detail)
        except Exception:  # noqa: BLE001
            pass
        sys.exit(f"HTTP {exc.code}: {detail}")
    except urllib.error.URLError as exc:
        sys.exit(f"cannot reach graphcodegen at {BASE} ({exc.reason}); run: gcg.py up")
    return text if raw else json.loads(text)


def wait_job(job: dict, poll: float = 3) -> dict:
    seen = 0
    while job["status"] == "running":
        time.sleep(poll)
        job = call("GET", f"/api/jobs/{job['id']}")
        for msg in job.get("progress", [])[seen:]:
            print("  ..", msg, file=sys.stderr)
        seen = len(job.get("progress", []))
    if job["status"] == "failed":
        sys.exit(f"job {job['kind']} failed: {job['error']}")
    return job


def wait_run(slug: str, run: dict, poll: float = 5) -> dict:
    seen = 0
    while run["status"] == "running" or run.get("testing"):
        for msg in run.get("progress", [])[seen:]:
            print("  ..", msg, file=sys.stderr)
        seen = len(run.get("progress", []))
        time.sleep(poll)
        run = call("GET", f"/api/projects/{slug}/runs/{run['id']}")
    return run


def print_run(run: dict, diff: bool = False) -> None:
    print(f"run {run['id']}  node={run['node_id']}  status={run['status']}  fix_attempts={run.get('fix_attempts', 0)}")
    if run.get("error"):
        print("error:", run["error"])
    if run.get("request"):
        print("request:", run["request"])
    if run.get("summary"):
        print("summary:", run["summary"])
    if run.get("files"):
        print("files:", ", ".join(run["files"]))
    for u in run.get("spec_updates") or []:
        print(f"proposed text for {u['id']}: {u['spec']}")
    for key in ("out_of_scope", "check_errors", "hand_touched", "blocked_by", "spec_skipped"):
        if run.get(key):
            print(f"{key}:", json.dumps(run[key]))
    t = run.get("tests")
    if t:
        print(f"tests: {t['status']}  passed={t['passed']} failed={t['failed']} errors={t['errors']}  {t.get('summary', '')}")
        if t["status"] in ("failed", "error"):
            print(t.get("output", "")[-3000:])
    if diff:
        print(run.get("diff", ""))


def outline(view: dict) -> None:
    nodes = {n["id"]: n for n in view["nodes"]}

    def walk(nid: str, depth: int) -> None:
        n = nodes[nid]
        flags = []
        if n.get("hand_edited"):
            flags.append("hand-edited")
        if n.get("pending_below"):
            flags.append(f"{n['pending_below']} pending below")
        links = ",".join(link["to"] for link in n.get("links", []))
        extra = (f"  uses[{links}]" if links else "") + (f"  ({'; '.join(flags)})" if flags else "")
        print(f"{'  ' * depth}- {n['id']} [{n['status']}] {n['title']}{extra}")
        for c in n["children"]:
            walk(c, depth + 1)

    p = view["project"]
    print(f"{p['name']} ({p['slug']})  code: {view.get('code_dir')}  files: {view.get('code_files')}"
          + (f"  in-place branch: {view.get('branch')}" if view.get("in_place") else ""))
    if view.get("active_run"):
        r = view["active_run"]
        print(f"ACTIVE RUN {r['id']} on {r['node_id']}: {r['status']}")
    if view.get("new_files"):
        print("new files (not owned by any node):", ", ".join(view["new_files"]))
    walk(view["root"], 0)


def flag(args: list[str], name: str, default=None):
    if name in args:
        i = args.index(name)
        val = args[i + 1]
        del args[i : i + 2]
        return val
    return default


def main(argv: list[str]) -> None:
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__)
        return
    cmd, a = argv[0], argv[1:]

    if cmd == "up":
        try:
            call("GET", "/api/projects", timeout=3)
            print(f"graphcodegen is running at {BASE}")
            return
        except SystemExit:
            pass
        exe = VENV_BIN if os.path.exists(VENV_BIN) else shutil.which("graphcodegen")
        if not exe:
            sys.exit("graphcodegen is not installed (expected ~/.venvs/graphcodegen); see the repo README Setup")
        log = os.path.expanduser("~/.graphcodegen/serve.log")
        os.makedirs(os.path.dirname(log), exist_ok=True)
        subprocess.Popen([exe, "serve", *a], stdout=open(log, "a"), stderr=subprocess.STDOUT, start_new_session=True)
        for _ in range(30):
            time.sleep(1)
            try:
                call("GET", "/api/projects", timeout=2)
                print(f"started graphcodegen at {BASE} (log: {log})")
                return
            except SystemExit:
                continue
        sys.exit(f"server did not come up; see {log}")

    elif cmd == "projects":
        for p in call("GET", "/api/projects"):
            print(f"{p['slug']}\t{p['name']}\t{'in-place' if p['in_place'] else 'workspace'}\t{p['code_dir']}")
    elif cmd == "show":
        outline(call("GET", f"/api/projects/{a[0]}"))
    elif cmd == "node":
        view = call("GET", f"/api/projects/{a[0]}")
        node = next((n for n in view["nodes"] if n["id"] == a[1]), None)
        if not node:
            sys.exit(f"no node {a[1]!r}")
        print(json.dumps(node, indent=2))
    elif cmd == "new":
        res = call("POST", "/api/projects", {"name": a[0], "description": " ".join(a[1:])})
        wait_job(res["job"])
        outline(call("GET", f"/api/projects/{res['slug']}"))
    elif cmd == "import":
        copy = "--copy" in a
        a = [x for x in a if x != "--copy"]
        res = call("POST", "/api/projects/import", {"name": a[0], "path": os.path.abspath(os.path.expanduser(a[1])), "work_on_copy": copy})
        wait_job(res["job"])
        outline(call("GET", f"/api/projects/{res['slug']}"))
    elif cmd == "edit":
        body: dict = {}
        if (t := flag(a, "--title")) is not None:
            body["title"] = t
        if (s := flag(a, "--spec")) is not None:
            body["spec"] = s
        if (f := flag(a, "--spec-file")) is not None:
            body["spec"] = open(f).read()
        if (links := flag(a, "--links")) is not None:
            body["links"] = [{"to": x.strip(), "kind": "uses"} for x in links.split(",") if x.strip()]
        print(json.dumps(call("PATCH", f"/api/projects/{a[0]}/nodes/{a[1]}", body)))
    elif cmd == "add":
        print(json.dumps(call("POST", f"/api/projects/{a[0]}/nodes", {"parent": a[1], "title": a[2], "spec": " ".join(a[3:])})))
    elif cmd == "rm":
        print(json.dumps(call("DELETE", f"/api/projects/{a[0]}/nodes/{a[1]}")))
    elif cmd == "expand":
        wait_job(call("POST", f"/api/projects/{a[0]}/nodes/{a[1]}/expand")["job"])
        outline(call("GET", f"/api/projects/{a[0]}"))
    elif cmd == "generate":
        request = flag(a, "--request")
        if (f := flag(a, "--request-file")) is not None:
            request = open(f).read()
        run = call("POST", f"/api/projects/{a[0]}/nodes/{a[1]}/generate", {"request": request} if request else None)
        print_run(wait_run(a[0], run))
    elif cmd == "spec-updates":
        print(json.dumps(call("GET", f"/api/projects/{a[0]}/runs/{a[1]}").get("spec_updates", []), indent=2))
    elif cmd == "run":
        print_run(call("GET", f"/api/projects/{a[0]}/runs/{a[1]}"), diff="--diff" in a)
    elif cmd == "runs":
        for r in call("GET", f"/api/projects/{a[0]}/runs"):
            t = r.get("tests") or {}
            print(f"{r['id']}\t{r['node_id']}\t{r['status']}\ttests={t.get('status', '-')}")
    elif cmd in ("accept", "reject", "fix", "retest"):
        specs = {}
        while "--spec" in a:
            i = a.index("--spec")
            specs[a[i + 1]] = open(a[i + 2]).read()
            del a[i : i + 3]
        run = call("POST", f"/api/projects/{a[0]}/runs/{a[1]}/{cmd}", {"specs": specs} if specs else None)
        print_run(wait_run(a[0], run) if cmd in ("fix", "retest") else run)
    elif cmd == "search":
        print(json.dumps(call("POST", f"/api/projects/{a[0]}/search", {"q": " ".join(a[1:])}, timeout=300), indent=2))
    elif cmd == "rescan":
        wait_job(call("POST", f"/api/projects/{a[0]}/rescan-changed")["job"])
        outline(call("GET", f"/api/projects/{a[0]}"))
    elif cmd == "mermaid":
        print(call("GET", f"/api/projects/{a[0]}/export/mermaid", raw=True))
    elif cmd == "export":
        print(json.dumps(call("POST", f"/api/projects/{a[0]}/export", {"path": os.path.abspath(os.path.expanduser(a[1]))}), indent=2))
    else:
        sys.exit(f"unknown command {cmd!r}; see gcg.py --help")


if __name__ == "__main__":
    main(sys.argv[1:])
