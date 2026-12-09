#!/usr/bin/env python3
"""preview-bots: which previews it stops, against stand-ins for Coolify and GitHub.

    python3 tests/preview_bots.py

Loads roles/preview_cleanup/files/preview-bots as it is installed, checks its
decision, then runs it whole with a fake `docker` first on PATH (it answers
Coolify's tinker: the list of previews, and logs the stops) and an in-process
fake GitHub API. Offline. Coolify's own PHP is not run here.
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
SCRIPT = os.path.join(ROOT, "roles/preview_cleanup/files/preview-bots")
TOKEN = "sentinel-installation-token-4b1"

sys.dont_write_bytecode = True
loader = importlib.machinery.SourceFileLoader("preview_bots", SCRIPT)
spec = importlib.util.spec_from_loader("preview_bots", loader)
pb = importlib.util.module_from_spec(spec)
loader.exec_module(pb)

# Answers `docker exec coolify php ... tinker --execute <code>`: the list from
# FAKE_COOLIFY_LIST, or, for the stop, logs the [application, PR] pairs.
FAKE_DOCKER = """#!/usr/bin/env python3
import json, os, re, sys
args = sys.argv[1:]
assert args[:6] == ["exec", "coolify", "php", "/var/www/html/artisan", "tinker", "--execute"], args
code = args[6]
if "instant_remote_process" in code:
    pairs = json.loads(re.search(r"json_decode\\('(.*?)', true\\)", code).group(1))
    with open(os.environ["FAKE_DOCKER_LOG"], "a") as log:
        for app, pr in pairs:
            log.write(f"{app} {pr}\\n")
            print("preview-bots:" + json.dumps([app, pr, f"c{app}-pr-{pr}"]))
elif "generateGithubInstallationToken" in code:
    print("Psy Shell noise")
    print("preview-bots:" + open(os.environ["FAKE_COOLIFY_LIST"]).read())
else:
    sys.exit("unexpected tinker code")
"""


def check(name, got, expected):
    assert got == expected, f"{name}: got {got!r}, expected {expected!r}"
    print(f"ok  {name}")


def pr(login, labels=(), state="open"):
    return {"user": {"login": login}, "state": state, "labels": [{"name": n} for n in labels]}


def test_decision():
    bots = {"dependabot[bot]"}
    check("a bot's PR is stopped", pb.to_stop(pr("dependabot[bot]"), bots, "preview"), True)
    check("not with the label", pb.to_stop(pr("dependabot[bot]", ["dependencies", "preview"]), bots, "preview"), False)
    check("label case ignored", pb.to_stop(pr("dependabot[bot]", ["Preview"]), bots, "preview"), False)
    check("login case ignored", pb.to_stop(pr("Dependabot[bot]"), bots, "preview"), True)
    check("a person's PR is not", pb.to_stop(pr("someone"), bots, "preview"), False)
    check("a closed PR is Coolify's to remove", pb.to_stop(pr("dependabot[bot]", state="closed"), bots, "preview"), False)
    check("an odd answer is not", pb.to_stop({}, bots, "preview"), False)


class FakeGitHub(BaseHTTPRequestHandler):
    pulls = {}
    seen = []

    def do_GET(self):
        FakeGitHub.seen.append((self.path, self.headers.get("Authorization")))
        if self.headers.get("Authorization") != f"Bearer {TOKEN}":
            self.send_error(401)
            return
        body = FakeGitHub.pulls.get(self.path)
        if body is None:
            self.send_error(404)
            return
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def run(work, listing):
    with open(os.path.join(work, "list.json"), "w") as f:
        json.dump(listing, f)
    log = os.path.join(work, "stops.log")
    if os.path.exists(log):
        os.unlink(log)
    env = dict(os.environ, PATH=os.path.join(work, "bin") + os.pathsep + os.environ["PATH"],
               FAKE_DOCKER_LOG=log, FAKE_COOLIFY_LIST=os.path.join(work, "list.json"))
    result = subprocess.run([sys.executable, SCRIPT, "--label", "preview", "dependabot[bot]"],
                            env=env, capture_output=True, text=True)
    stops = open(log).read().split("\n")[:-1] if os.path.exists(log) else []
    assert TOKEN not in result.stdout + result.stderr, "the token was printed"
    return result, stops


def test_whole():
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeGitHub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    api = f"http://127.0.0.1:{server.server_port}"
    FakeGitHub.pulls = {
        "/repos/you/site/pulls/7": pr("dependabot[bot]", ["dependencies"]),
        "/repos/you/site/pulls/8": pr("dependabot[bot]", ["dependencies", "preview"]),
        "/repos/you/site/pulls/9": pr("someone"),
        "/repos/you/blog/pulls/7": pr("dependabot[bot]"),
    }

    def preview(app, name, repo, number):
        return {"application": app, "name": name, "repo": repo, "pr": number, "api": api, "source": "source-1"}

    with tempfile.TemporaryDirectory() as work:
        os.mkdir(os.path.join(work, "bin"))
        docker = os.path.join(work, "bin", "docker")
        with open(docker, "w") as f:
            f.write(FAKE_DOCKER)
        os.chmod(docker, 0o755)

        result, stops = run(work, {"previews": [
            preview(1, "site", "you/site", 7), preview(1, "site", "you/site", 8),
            preview(1, "site", "you/site", 9), preview(2, "blog", "you/blog", 7),
        ], "tokens": {"source-1": TOKEN}, "errors": []})
        check("run succeeds", (result.returncode, result.stderr), (0, ""))
        check("stops the bots' previews without the label, per application", stops, ["1 7", "2 7"])
        check("says what it stopped", result.stdout.count("stopping the preview of PR"), 2)
        check("asks GitHub with the App's token",
              {auth for _, auth in FakeGitHub.seen}, {f"Bearer {TOKEN}"})

        result, stops = run(work, {"previews": [preview(1, "site", "you/site", 9)],
                                   "tokens": {"source-1": TOKEN}, "errors": []})
        check("no bot, nothing stopped", (result.returncode, stops), (0, []))

        result, stops = run(work, {"previews": [], "tokens": [], "errors": []})
        check("no previews (PHP's empty array)", (result.returncode, stops, result.stdout), (0, [], ""))

        result, stops = run(work, {"previews": [preview(1, "site", "you/site", 404), preview(2, "blog", "you/blog", 7)],
                                   "tokens": {"source-1": TOKEN}, "errors": []})
        check("GitHub fails for one: the others still stopped, the run fails",
              (result.returncode, stops), (1, ["2 7"]))
        check("says which", "PR 404 of you/site" in result.stderr, True)

        result, stops = run(work, {"previews": [preview(2, "blog", "you/blog", 7)],
                                   "tokens": {"source-1": None}, "errors": ["GitHub App x: no key"]})
        check("no token: nothing stopped, the run fails", (result.returncode, stops), (1, []))
    server.shutdown()


def test_unit():
    with open(os.path.join(ROOT, "roles/preview_cleanup/templates/preview-bots.service.j2")) as f:
        unit = f.read()
    check("the unit quotes the logins", "{{ author | quote }}" in unit and "{{ preview_bots_label | quote }}" in unit, True)


test_decision()
test_whole()
test_unit()
print("all ok")
