#!/usr/bin/env python3
"""preview-notice: one notice and one plan request per commit of main.

    python3 tests/preview_notice.py

Loads roles/preview_notice/files/preview-notice as it is installed and runs
its check against a local git repository standing in for GitHub (the file
protocol replaces HTTPS here, and only here), a local HTTP server standing in
for ntfy, and a script standing in for the broker's request command. Checks
the silent cases, the notice's content, a rewritten main, retries after a
failure, and that nothing from the repository runs: no checkout, no hook.
Offline.
"""
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "roles/preview_notice/files/preview-notice")

sys.dont_write_bytecode = True
loader = importlib.machinery.SourceFileLoader("preview_notice", SCRIPT)
spec = importlib.util.spec_from_loader("preview_notice", loader)
pn = importlib.util.module_from_spec(spec)
loader.exec_module(pn)
pn.PROTOCOL = "file"

FAILED = []


def expect(what, condition, detail=""):
    print(("ok   " if condition else "FAIL ") + what + (f": {detail}" if not condition and detail else ""))
    if not condition:
        FAILED.append(what)


class Ntfy(BaseHTTPRequestHandler):
    posts = []
    status = 200

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        Ntfy.posts.append({"title": self.headers["Title"], "priority": self.headers["Priority"],
                           "tags": self.headers.get("Tags", ""), "click": self.headers.get("Click", ""),
                           "body": body})
        self.send_response(Ntfy.status)
        self.end_headers()

    def log_message(self, *args):
        pass


GIT_ENV = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}


def sh(*args, cwd=None):
    return subprocess.run(args, cwd=cwd, env=GIT_ENV, check=True, capture_output=True, text=True).stdout.strip()


class Upstream:
    """A work tree whose main plays GitHub's."""

    def __init__(self, path):
        self.path = path
        sh("git", "init", "--quiet", "-b", "main", path)
        self.write({"README.md": "x\n", "site.yml": "---\n",
                    "group_vars/all/defaults.yml": "local_schema_required: 1\n",
                    "roles/coolify/tasks/main.yml": "---\n"})
        self.commit("first")

    def write(self, files, mode="a"):
        for name, text in files.items():
            full = os.path.join(self.path, name)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, mode) as handle:
                handle.write(text)

    def commit(self, message, files=None):
        if files:
            self.write(files)
        sh("git", "add", "-A", cwd=self.path)
        sh("git", "commit", "--quiet", "-m", message, cwd=self.path)
        return self.head()

    def head(self):
        return sh("git", "rev-parse", "HEAD", cwd=self.path)

    def rewrite(self):
        """A force-push: main loses its last commit and gets another."""
        sh("git", "reset", "--quiet", "--hard", "HEAD~1", cwd=self.path)
        return self.commit("rewritten", {"roles/coolify/tasks/main.yml": "# other\n"})


def main():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Ntfy)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    ntfy = f"http://127.0.0.1:{server.server_port}/topic"

    with tempfile.TemporaryDirectory() as tmp:
        upstream = Upstream(os.path.join(tmp, "upstream"))
        state = os.path.join(tmp, "state")
        os.makedirs(state)
        applied = os.path.join(tmp, "applied")
        requests = os.path.join(tmp, "requests")
        broker = os.path.join(tmp, "broker")
        with open(broker, "w") as handle:
            handle.write("#!/bin/sh\n"
                         "[ -e \"$0.fail\" ] && { echo 'broker down' >&2; exit 3; }\n"
                         f"echo \"$*\" >> {requests}\n"
                         "echo ap_1\n")
        os.chmod(broker, 0o755)
        config = {
            "repo_url": "file://" + upstream.path,
            "branch": "main",
            "ntfy_url": ntfy,
            "plan_request": [broker, "preview.apply.plan", "--sha", "{sha}"],
            "applied_file": applied,
            "host": "preview-host",
        }

        def run():
            path = os.path.join(tmp, "config.json")
            with open(path, "w") as handle:
                json.dump(config, handle)
            return pn.check(pn.load_config(path), state)

        def requested():
            try:
                with open(requests) as handle:
                    return handle.read().split("\n")[:-1]
            except FileNotFoundError:
                return []

        def notices():
            return list(Ntfy.posts)

        # Settings: HTTPS only, no credential in the URL.
        pn.PROTOCOL = "https"
        for url, good in (("https://github.com/o/r.git", True), ("http://github.com/o/r.git", False),
                          ("https://user:tok@github.com/o/r.git", False), ("git@github.com:o/r.git", False),
                          ("file:///srv/r", False)):
            path = os.path.join(tmp, "config.json")
            with open(path, "w") as handle:
                json.dump({"repo_url": url}, handle)
            try:
                pn.load_config(path)
                result = True
            except pn.Failure:
                result = False
            expect(f"repo_url {url} {'accepted' if good else 'refused'}", result == good)
        pn.PROTOCOL = "file"

        # 1. First run, nothing applied yet: silent, remembers main.
        first = upstream.head()
        expect("first run exits 0", run() == 0)
        expect("first run: no notice", notices() == [])
        expect("first run: no request", requested() == [])
        repo = os.path.join(state, "repo.git")
        expect("a bare repository, no checkout", sh("git", "--git-dir", repo, "rev-parse", "--is-bare-repository") == "true"
               and sorted(os.listdir(state)) == ["repo.git", "state.json"])
        expect("no hook kept", os.listdir(os.path.join(repo, "hooks")) == [])

        # A hook planted in the bare repository is never run by a fetch.
        marker = os.path.join(tmp, "hook-ran")
        hook = os.path.join(repo, "hooks", "reference-transaction")
        with open(hook, "w") as handle:
            handle.write(f"#!/bin/sh\ntouch {marker}\n")
        os.chmod(hook, 0o755)

        # 2. A merge that touches a role: one notice, one request.
        sha = upstream.commit("coolify", {"roles/coolify/tasks/main.yml": "# change\n"})
        expect("merge exits 0", run() == 0)
        posts = notices()
        expect("merge: one notice", len(posts) == 1, posts)
        expect("merge: one request for its SHA", requested() == [f"preview.apply.plan --sha {sha}"], requested())
        if posts:
            body = posts[0]["body"]
            expect("notice: count and SHA", f"1 commit on main not applied, up to {sha[:12]} ({sha})" in body, body)
            expect("notice: areas", "Areas: coolify." in body, body)
            expect("notice: no migration", "No migration." in body, body)
            expect("notice: says the plan was requested", "Plan requested (preview.apply.plan): ap_1" in body, body)
            expect("notice: title", posts[0]["title"] == "preview-host: 1 change to apply", posts[0])
            expect("notice: default priority", posts[0]["priority"] == "default", posts[0])
        expect("no hook ran", not os.path.exists(marker))

        # 3. Again, nothing new: nothing at all.
        expect("rerun exits 0", run() == 0)
        expect("rerun: still one notice", len(notices()) == 1)
        expect("rerun: still one request", len(requested()) == 1)

        # 4. Only files the playbook does not apply: silent.
        upstream.commit("docs", {"README.md": "more\n", "tests/a.py": "#\n", ".github/workflows/c.yml": "#\n",
                                 "LICENSE": "x\n", "local.example.yml": "#\n", "AGENTS.md": "#\n"})
        expect("docs exits 0", run() == 0)
        expect("docs: no notice", len(notices()) == 1, notices())
        expect("docs: no request", len(requested()) == 1, requested())

        # 5. Two merges at once, one of them a migration; the applied file
        #    says what this host runs: counted from there.
        with open(applied, "w") as handle:
            handle.write(first + "\n")
        upstream.write({"group_vars/all/defaults.yml": "local_schema_required: 2  # README, Versions\n"}, "w")
        upstream.commit("schema")
        sha = upstream.commit("site", {"site.yml": "# x\n", "roles/ci_host/tasks/main.yml": "---\n"})
        expect("migration exits 0", run() == 0)
        posts = notices()
        expect("migration: one more notice", len(posts) == 2, posts)
        expect("migration: one more request", requested()[-1:] == [f"preview.apply.plan --sha {sha}"]
               and len(requested()) == 2, requested())
        if len(posts) == 2:
            body = posts[1]["body"]
            expect("migration: counted from the applied commit", "4 commits on main not applied" in body, body)
            expect("migration: every area", "Areas: ci_host, coolify, group_vars, site.yml." in body, body)
            expect("migration: says so", "Migration: local_schema 1 → 2" in body, body)
            expect("migration: high priority", posts[1]["priority"] == "high", posts[1])
            expect("migration: no ignored file in the areas", "README" not in body and "tests" not in body, body)

        # 6. Everything applied: nothing pending, silent.
        with open(applied, "w") as handle:
            handle.write(sha + "\n")
        upstream.commit("docs again", {"README.md": "y\n"})
        expect("applied exits 0", run() == 0)
        expect("applied: no notice", len(notices()) == 2)

        # 7. The broker is down: the notice says so once, the request is
        #    retried alone until it works.
        open(broker + ".fail", "w").close()
        sha = upstream.commit("tunnel", {"roles/cloudflare_tunnel/tasks/main.yml": "---\n"})
        expect("broker down fails", _fails(run))
        posts = notices()
        expect("broker down: one notice", len(posts) == 3, posts)
        if len(posts) == 3:
            expect("broker down: the notice says it", "The plan request failed" in posts[2]["body"], posts[2]["body"])
        expect("broker down: still failing, no new notice", _fails(run) and len(notices()) == 3)
        os.remove(broker + ".fail")
        expect("broker back exits 0", run() == 0)
        expect("broker back: one request", requested()[-1:] == [f"preview.apply.plan --sha {sha}"]
               and len(requested()) == 3, requested())
        expect("broker back: no new notice", len(notices()) == 3)
        expect("broker back: then quiet", run() == 0 and len(requested()) == 3 and len(notices()) == 3)

        # 8. ntfy is down: the request is made once, the notice retried.
        Ntfy.status = 500
        sha = upstream.commit("access", {"roles/preview_access/tasks/main.yml": "---\n"})
        expect("ntfy down fails", _fails(run))
        expect("ntfy down: the request made", requested()[-1:] == [f"preview.apply.plan --sha {sha}"])
        Ntfy.status = 200
        before = len(notices())
        expect("ntfy back exits 0", run() == 0)
        expect("ntfy back: one notice", len(notices()) == before + 1 and notices()[-1]["title"].endswith("to apply"))
        expect("ntfy back: no second request", len(requested()) == 4, requested())

        # 9. main rewritten: an alert, no request; once.
        posts_before, requests_before = len(notices()), len(requested())
        upstream.rewrite()
        expect("rewrite exits 0", run() == 0)
        posts = notices()
        expect("rewrite: one alert", len(posts) == posts_before + 1 and posts[-1]["title"] == "preview-host: main was rewritten", posts[-1:])
        expect("rewrite: high priority", posts[-1]["priority"] == "high")
        expect("rewrite: no request", len(requested()) == requests_before)
        expect("rewrite: once", run() == 0 and len(notices()) == posts_before + 1)

        # 10. Without a request command: the notice only.
        config["plan_request"] = []
        sha = upstream.commit("runner", {"roles/github_runner/tasks/main.yml": "---\n"})
        count = len(requested())
        expect("no broker exits 0", run() == 0)
        expect("no broker: a notice without a request line", "Plan requested" not in notices()[-1]["body"]
               and "plan request" not in notices()[-1]["body"], notices()[-1]["body"])
        expect("no broker: no request", len(requested()) == count)

        expect("no hook ran, at the end either", not os.path.exists(marker))
        expect("still no checkout", sorted(os.listdir(state)) == ["repo.git", "state.json"])

    server.shutdown()
    if FAILED:
        print(f"\n{len(FAILED)} failed")
        return 1
    print("\nall passed")
    return 0


def _fails(run):
    try:
        run()
    except pn.Failure:
        return True
    return False


if __name__ == "__main__":
    sys.exit(main())
