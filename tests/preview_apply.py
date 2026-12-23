#!/usr/bin/env python3
"""preview-apply: no way to apply a commit without a plan and a run of it.

    python3 tests/preview_apply.py            every group, four at a time
    python3 tests/preview_apply.py <group>    one of them: settings, plan, run, failure...

Runs preview-apply/preview-apply as a command, as the operator and the broker
do, with its folders moved to a temporary one, a local git repository for
GitHub (the file protocol replaces HTTPS here, and only here), a local server
for ntfy, and stand-ins for systemd-run and ansible-playbook. The last test
reads the output of the real Ansible, on a small playbook that changes nothing
outside the temporary folder: needed in CI, skipped where Ansible can't start.
Offline.
"""
import importlib.machinery
import importlib.util
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "preview-apply/preview-apply")
TOKEN = "ops_stand-in-token"
SECRET = "s3cret-in-the-diff"

sys.dont_write_bytecode = True


def load():
    loader = importlib.machinery.SourceFileLoader("preview_apply", SCRIPT)
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("preview_apply", loader))
    loader.exec_module(module)
    return module


# This file is also the command under test: the real one, with its constants replaced.
if sys.argv[1:2] == ["--cli"]:
    pa = load()
    for key, value in json.load(open(sys.argv[2])).items():
        setattr(pa, key, value)
    pa.SELF = [sys.executable, os.path.abspath(__file__), "--cli", sys.argv[2], "preview-apply"]
    sys.exit(pa.main(sys.argv[3:]))

FAILED = []


def expect(what, condition, detail=""):
    print(("ok   " if condition else "FAIL ") + what + (f": {detail}" if not condition and detail != "" else ""))
    if not condition:
        FAILED.append(what)


class Ntfy(BaseHTTPRequestHandler):
    posts = []
    status = 200

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        Ntfy.posts.append(f"{self.headers['Title']}\n{body}")
        self.send_response(Ntfy.status)
        self.end_headers()

    def log_message(self, *args):
        pass


GIT_ENV = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}

# Drops systemd-run's options and runs the rest, with this unit's credentials.
SYSTEMD_RUN = """#!/bin/sh
echo "$*" >> "{tmp}/units"
[ -e "{tmp}/unit-exists" ] && {{ echo 'Unit preview-apply.service was already loaded' >&2; exit 1; }}
while [ "$1" != -- ]; do shift; done
shift
CREDENTIALS_DIRECTORY="{tmp}/credentials" exec "$@"
"""

# Records how it was called, then plays the scenario in ansible.json.
ANSIBLE = """#!{python}
import json, os, subprocess, sys, time
tmp = {tmp!r}
link = "group_vars/all/local.yml"
with open(tmp + "/calls", "a") as handle:
    handle.write(json.dumps({{"argv": sys.argv[1:], "env": dict(os.environ), "pid": os.getpid(),
        "head": subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip(),
        "link": os.readlink(link) if os.path.islink(link) else None,
        "halted": os.path.exists(tmp + "/state/HALTED")}}) + "\\n")
scenario = json.load(open(tmp + "/ansible.json"))
print(scenario["output"], flush=True)
while os.path.exists(tmp + "/hold"):
    time.sleep(0.05)
sys.exit(scenario["code"])
"""


def output(*tasks, recap=True):
    """What ansible-playbook prints for (name, result lines) tasks."""
    text = "\nPLAY [Preview host] ****\n"
    for name, *lines in tasks:
        text += f"\nTASK [{name}] ****\n" + "\n".join(lines) + "\n"
    return text + ("\nPLAY RECAP ****\npreview-host : ok=1\n" if recap else "")


CHANGED = output(
    ("coolify : Write the compose file", "--- before: /srv/compose.yml", "+++ after: /srv/compose.yml",
     "@@ -1 +1 @@", "-a: 1", f"+password: {SECRET}", "", "changed: [preview-host]"),
    ("coolify : Read it", "ok: [preview-host]"),
    ("coolify_apps : Configure", "skipping: [preview-host]"))
BROKEN = output(
    ("coolify : Optional", 'fatal: [preview-host]: FAILED! => {"msg": "x"}', "...ignoring"),
    ("coolify : Restart Coolify", f'fatal: [preview-host]: FAILED! => {{"msg": "{SECRET}"}}'))


def sh(*args, cwd=None):
    return subprocess.run(args, cwd=cwd, env=GIT_ENV, check=True, capture_output=True, text=True).stdout.strip()


class Host:
    """A preview host in a folder, and the GitHub repository it follows."""

    def __init__(self, tmp, ntfy):
        self.tmp = tmp
        self.upstream = self.path("upstream")
        os.makedirs(self.path("credentials"))
        os.makedirs(self.path("etc"))
        self.put("credentials/agent-broker.op-token", TOKEN + "\n")
        self.put("systemd-run", SYSTEMD_RUN.format(tmp=tmp), 0o755)
        self.put("ansible-playbook", ANSIBLE.format(tmp=tmp, python=sys.executable), 0o755)
        self.put("etc/apply.json", json.dumps({"repo_url": "file://" + self.upstream, "ntfy_url": ntfy}))
        self.put("etc/local.yml", "---\nlocal_schema: 1  # README\ndomain: example.org\n")
        self.settings = {
            "OWNER": os.getuid(), "CONFIG": self.path("etc/apply.json"), "LOCAL": self.path("etc/local.yml"),
            "NOTICE_CONFIG": self.path("etc/none.json"), "APPLIED": self.path("var/applied"),
            "STATE": self.path("state"), "SYSTEMD_RUN": self.path("systemd-run"),
            "ANSIBLE": self.path("ansible-playbook"), "PROTOCOL": "file",
        }
        self.plays(CHANGED)
        sh("git", "init", "--quiet", "-b", "main", self.upstream)
        self.first = self.commit({"README.md": "x\n", "site.yml": "---\n",
                                  "group_vars/all/defaults.yml": "local_schema_required: 1  # x\n",
                                  "roles/coolify/tasks/main.yml": "---\n- name: a\n"})
        os.makedirs(self.path("var"))
        self.applied(self.first)

    def path(self, *parts):
        return os.path.join(self.tmp, *parts)

    def put(self, name, text, mode=0o600):
        with open(self.path(name), "w") as handle:
            handle.write(text)
        os.chmod(self.path(name), mode)

    def read(self, name):
        try:
            with open(self.path(name)) as handle:
                return handle.read()
        except FileNotFoundError:
            return None

    def applied(self, sha=None):
        if sha:
            self.put("var/applied", sha + "\n", 0o644)
        return (self.read("var/applied") or "").strip()

    def plays(self, text, code=0):
        self.put("ansible.json", json.dumps({"output": text, "code": code}))

    def calls(self):
        return [json.loads(line) for line in (self.read("calls") or "").splitlines()]

    def commit(self, files, mode="w"):
        for name, text in files.items():
            full = os.path.join(self.upstream, name)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, mode) as handle:
                handle.write(text)
        sh("git", "add", "-A", cwd=self.upstream)
        sh("git", "commit", "--quiet", "--allow-empty", "-m", "x", cwd=self.upstream)
        return sh("git", "rev-parse", "HEAD", cwd=self.upstream)

    def command(self, *args, name="preview-apply", **settings):
        path = self.path(f"settings-{len(os.listdir(self.tmp))}.json")
        with open(path, "w") as handle:
            json.dump({**self.settings, **settings}, handle)
        return [sys.executable, os.path.abspath(__file__), "--cli", path, name, *args]

    def cli(self, *args, stdin="", **settings):
        return subprocess.run(self.command(*args, **settings), input=stdin, capture_output=True, text=True, timeout=120)

    def ask(self, action, params, **settings):
        """As the broker: the request on stdin, JSON back."""
        done = self.cli(name=action, stdin=json.dumps({"action": action, "params": params, "id": "ap_1"}), **settings)
        try:
            return json.loads(done.stdout)
        except ValueError:
            return {"ok": None, "error": done.stdout + done.stderr}

    def plan(self, sha, **settings):
        return self.ask("preview.apply.plan", {"sha": sha}, **settings)

    def run(self, sha, plan, **settings):
        return self.ask("preview.apply.run", {"sha": sha, "plan": plan}, **settings)

    def halted(self):
        return self.read("state/HALTED")


def wait_for(condition):
    for _ in range(400):
        if condition():
            return True
        time.sleep(0.05)
    return False


def test_plan(host):
    sha = host.commit({"roles/coolify/tasks/main.yml": "---\n- name: b\n"})
    answer = host.plan(sha)
    expect("plan: answers with a hash", answer["ok"] and re.fullmatch("[0-9a-f]{64}", answer.get("plan", "")), answer)
    expect("plan: no flags, one task", answer.get("flags") == [] and answer.get("count") == 1
           and answer.get("changed") == ["coolify : Write the compose file"], answer)
    expect("plan: says what the check does not see", "Cloudflare" in str(answer.get("unseen"))
           and "Coolify" in str(answer.get("unseen")) and answer.get("skipped") == 1, answer)
    call = host.calls()[-1]
    expect("plan: a check of the preview host alone", {"--check", "--diff"} <= set(call["argv"])
           and call["argv"][call["argv"].index("--limit") + 1] == "preview", call["argv"])
    expect("plan: from a clone of that commit", call["head"] == sha, call["head"])
    expect("plan: local.yml linked in the clone, and given", call["link"] == host.path("etc/local.yml")
           and json.loads(call["argv"][call["argv"].index("-e") + 1]) == {"local_config": host.path("etc/local.yml")}, call)
    expect("plan: Ansible gets the token", call["env"].get("OP_SERVICE_ACCOUNT_TOKEN") == TOKEN)
    expect("plan: the unit gets no value of it", TOKEN not in host.read("units")
           and "ImportCredential=agent-broker.op-token" in host.read("units"), host.read("units"))
    post = Ntfy.posts[-1]
    expect("plan: ntfy has the task's name and the count", "coolify : Write the compose file" in post
           and "1 task would change" in post and "does not see" in post, post)
    expect("plan: the diff stays in root's log", SECRET not in post + json.dumps(answer)
           and SECRET in open(json.loads(host.read("state/plan.json"))["log"]).read())
    logs = [os.path.join(host.path("state/logs"), n) for n in os.listdir(host.path("state/logs"))]
    expect("plan: the logs and folders are root's alone", all(os.stat(p).st_mode & 0o077 == 0 for p in
           [*logs, host.path("state"), host.path("state/logs"), host.path("state/plan.json")]))
    expect("plan: applies nothing", host.applied() == host.first and host.halted() is None)
    hooks = host.path("state/clone/.git/hooks")
    expect("plan: no hook in the clone", not os.path.isdir(hooks) or os.listdir(hooks) == [])

    # By hand: the same, and the command to go on.
    done = host.cli("plan", sha)
    expect("plan by hand: prints the run command", done.returncode == 0
           and re.search(rf"sudo preview-apply run {sha} [0-9a-f]{{64}}", done.stdout), done.stdout + done.stderr)


def test_plan_refusals(host):
    sha = host.commit({"roles/coolify/tasks/main.yml": "---\n- name: c\n"})
    before = len(host.calls())

    def refused(what, answer, text):
        expect(f"{what}: refused", answer["ok"] is False and text in answer["error"], answer)
        expect(f"{what}: Ansible never started", len(host.calls()) == before)

    sh("git", "checkout", "--quiet", "-b", "other", cwd=host.upstream)
    other = host.commit({"site.yml": "--- # other\n"})
    sh("git", "checkout", "--quiet", "main", cwd=host.upstream)
    refused("a commit of another branch", host.plan(other), "is not on main")
    refused("an unknown commit", host.plan("a" * 40), "is not on main")
    sh("git", "checkout", "--quiet", "-b", "merged", cwd=host.upstream)
    inside = host.commit({"roles/coolify/tasks/main.yml": "---\n- name: halfway\n"})
    host.commit({"roles/coolify/tasks/main.yml": "---\n- name: c\n", "roles/coolify/files/x": "x\n"})
    sh("git", "checkout", "--quiet", "main", cwd=host.upstream)
    sh("git", "merge", "--quiet", "--no-ff", "-m", "merge", "merged", cwd=host.upstream)
    refused("a commit from inside a merged branch", host.plan(inside), "is not on main")
    for bad in (sha[:12], sha.upper(), "main", "--help", sha + "\n", f"{sha};id"):
        refused(f"{bad!r} as the commit", host.plan(bad), "full SHA")

    host.applied(sha)
    refused("a commit behind the applied one", host.plan(host.first), "not a fast-forward")
    host.applied(other)
    refused("an applied commit that is not on main", host.plan(sha), "not a fast-forward")
    os.unlink(host.path("var/applied"))
    refused("no applied commit", host.plan(sha), "no applied commit")
    host.applied(host.first)

    good = host.read("etc/local.yml")
    for what, text, error in (("older settings", "local_schema: 0\n", "local_schema is 0"),
                              ("newer settings", "local_schema: 2\n", "this commit needs 1"),
                              ("settings with no version", "domain: a\n", "one local_schema line"),
                              ("settings with two versions", "local_schema: 1\nlocal_schema: 2\n", "one local_schema line")):
        host.put("etc/local.yml", text)
        refused(what, host.plan(sha), error)
    host.put("etc/local.yml", good, 0o644)
    refused("local.yml that others can read", host.plan(sha), "mode 0600")
    os.rename(host.path("etc/local.yml"), host.path("etc/real.yml"))
    refused("no local.yml", host.plan(sha), "is missing")
    os.symlink(host.path("etc/real.yml"), host.path("etc/local.yml"))
    refused("a link as local.yml", host.plan(sha), "can't read")
    os.unlink(host.path("etc/local.yml"))
    host.put("etc/local.yml", good)

    refused("a repository that is not https", host.plan(sha, PROTOCOL="https"), "must be a https:// URL")
    done = host.cli("plan", sha, OWNER=os.getuid() + 1)
    expect("not root: refused", done.returncode == 1 and "sudo" in done.stderr, done.stderr)

    # A check that fails: no plan, and nothing to clear.
    host.plays(BROKEN, 2)
    answer = host.plan(sha)
    expect("a failed check: no plan, not halted", not answer["ok"] and "coolify : Restart Coolify" in answer["error"]
           and host.read("state/plan.json") is None and host.halted() is None, answer)
    host.plays(output(recap=False))
    answer = host.plan(sha)
    expect("a check that stopped halfway: no plan", not answer["ok"] and host.read("state/plan.json") is None, answer)
    host.plays(CHANGED)


def test_run_refusals(host):
    middle = host.commit({"roles/coolify/tasks/main.yml": "---\n- name: b\n"})
    sha = host.commit({"roles/coolify/tasks/main.yml": "---\n- name: c\n"})

    def refused(what, answer, text):
        expect(f"{what}: refused", answer["ok"] is False and text in answer["error"], answer)
        expect(f"{what}: nothing applied", not [c for c in host.calls()[before:] if "--check" not in c["argv"]]
               and host.applied() == host.first and host.halted() is None)

    before = len(host.calls())
    refused("a run with no plan", host.run(sha, "0" * 64), "no plan")

    plan = host.plan(sha)["plan"]
    refused("another hash", host.run(sha, "0" * 64), "hash is not the approved one")
    refused("not a hash", host.run(sha, "yes"), "64 lowercase")
    refused("another commit with this plan", host.run(host.first, plan), "of another commit")
    refused("an old plan", host.run(sha, plan, PLAN_MAX_AGE=-1), "2 hours old")
    old = json.loads(host.read("state/plan.json"))
    host.put("state/plan.json", json.dumps({**old, "created": old["created"] - 3 * 3600}))
    refused("an old plan, with its own hash", host.run(sha, load().sha256(load().canonical(
        json.loads(host.read("state/plan.json"))))), "2 hours old")
    host.put("state/plan.json", json.dumps({**old, "flags": [], "base": sha}))
    refused("an edited plan", host.run(sha, plan), "hash is not the approved one")
    host.put("state/plan.json", json.dumps(old))
    with open(old["log"], "a") as handle:
        handle.write("x")
    refused("an edited log", host.run(sha, plan), "log changed")

    plan = host.plan(sha)["plan"]
    good = host.read("etc/local.yml")
    host.put("etc/local.yml", good + "coolify_hostname: x\n")
    refused("a changed local.yml", host.run(sha, plan), "changed since the plan")
    host.put("etc/local.yml", good)

    os.rename(host.upstream, host.upstream + ".gone")
    refused("no network", host.run(sha, plan), "git fetch failed")
    os.rename(host.upstream + ".gone", host.upstream)

    host.applied(middle)
    answer = host.run(sha, plan)
    expect("another commit applied since the plan: refused",
           not answer["ok"] and "another commit was applied" in answer["error"], answer)
    host.applied(host.first)

    # main rewritten after the plan: the commit is no longer there.
    sh("git", "reset", "--quiet", "--hard", host.first, cwd=host.upstream)
    refused("main rewritten since the plan", host.run(sha, plan), "is not on main")
    sh("git", "reset", "--quiet", "--hard", sha, cwd=host.upstream)

    host.put("unit-exists", "")
    refused("the unit already running", host.run(sha, plan), "in progress")
    os.unlink(host.path("unit-exists"))

    for params in ({"sha": sha}, {"sha": sha, "plan": plan, "x": "y"}, {"sha": sha, "plan": 1}, [sha, plan], None):
        refused(f"a request with {str(params)[:20]}...", host.ask("preview.apply.run", params), "not a request")
    done = host.cli(name="preview.apply.run", stdin=json.dumps({"action": "preview.apply.plan",
                                                                "params": {"sha": sha, "plan": plan}}))
    refused("a request for another action", json.loads(done.stdout), "not a request")
    for args in ((), ("run", sha), ("apply", sha), ("plan",), ("plan", sha, "--force"), ("_job", "a", "run", sha)):
        done = host.cli(*args)
        expect(f"arguments {args and args[0]} x{len(args)}: usage", done.returncode == 2, done.stdout + done.stderr)


def test_run(host):
    sha = host.commit({"roles/coolify/tasks/main.yml": "---\n- name: b\n"})
    plan = host.plan(sha)["plan"]
    before = len(host.calls())
    Ntfy.status = 500                       # a notice that fails is not a run that fails
    answer = host.run(sha, plan)
    Ntfy.status = 200
    expect("run: applied", answer["ok"] and answer["count"] == 1, answer)
    calls = host.calls()[before:]
    expect("run: Ansible once, for real, on the preview host alone", len(calls) == 1 and "--check" not in calls[0]["argv"]
           and calls[0]["argv"][calls[0]["argv"].index("--limit") + 1] == "preview" and calls[0]["head"] == sha, calls)
    expect("run: halted while it runs, and not after", calls[0]["halted"] and host.halted() is None)
    expect("run: records the applied commit, for all to read", host.applied() == sha
           and os.stat(host.path("var/applied")).st_mode & 0o777 == 0o644)
    answer = host.run(sha, plan)
    expect("run: a plan works once", not answer["ok"] and "no plan" in answer["error"]
           and len(host.calls()) == before + 1, answer)

    good = host.read("etc/local.yml")
    host.put("etc/local.yml", good + "coolify_hostname: x\n")
    answer = host.plan(sha)
    expect("the same commit again, with new settings: a plan that says so",
           answer["ok"] and "local.yml changed" in str(answer["notes"]), answer)
    host.put("etc/local.yml", good)


def test_failure(host):
    sha = host.commit({"roles/coolify/tasks/main.yml": "---\n- name: d\n"})
    applied = host.applied()

    def fails(what, error, **settings):
        plan = host.plan(sha)["plan"]
        host.plays(BROKEN, 2)
        answer = host.run(sha, plan, **settings)
        host.plays(CHANGED)
        expect(f"{what}: says where", not answer["ok"] and error in answer["error"], answer)
        expect(f"{what}: halted, nothing recorded as applied", host.halted() and host.applied() == applied)
        return plan, answer

    plan, answer = fails("a failed run", "coolify : Restart Coolify")
    post = Ntfy.posts[-1]
    expect("a failed run: ntfy names the task and the handlers", "FAILED" in post and "coolify : Restart Coolify" in post
           and "Handlers already notified did not run" in post and "clear" in post, post)
    expect("a failed run: no output of Ansible leaves", SECRET not in post + json.dumps(answer) + host.halted())
    before = len(host.calls())
    for what, again in (("run", host.run(sha, plan)), ("plan", host.plan(sha))):
        expect(f"halted: no {what}", not again["ok"] and "halted" in again["error"], again)
    expect("halted: Ansible never started", len(host.calls()) == before)
    done = host.cli("clear")
    expect("clear: shows what failed", done.returncode == 0 and "Restart Coolify" in done.stdout and not host.halted(), done)
    answer = host.run(sha, plan)
    expect("cleared: still needs a new plan", not answer["ok"] and "no plan" in answer["error"], answer)
    expect("clear again: nothing to do", "nothing to clear" in host.cli("clear").stdout)

    # Killed in the middle, as by a reboot: no code of ours runs after it.
    plan = host.plan(sha)["plan"]
    host.put("hold", "")
    before = len(host.calls())
    waiting = subprocess.Popen(host.command("run", sha, plan), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    expect("two at once: the first one starts", wait_for(lambda: len(host.calls()) > before))
    for what, again in (("run", host.run(sha, plan)), ("plan", host.plan(sha))):
        expect(f"two at once: no second {what}", not again["ok"] and "in progress" in again["error"], again)
    done = host.cli("clear")
    expect("two at once: no clear", done.returncode == 1 and "in progress" in done.stderr and host.halted(), done)
    expect("two at once: one Ansible", len(host.calls()) == before + 1)
    ansible = host.calls()[-1]["pid"]
    with open(f"/proc/{ansible}/stat") as handle:
        job = int(handle.read().rsplit(")", 1)[1].split()[1])
    os.kill(job, signal.SIGKILL)
    os.kill(ansible, signal.SIGKILL)
    os.unlink(host.path("hold"))
    _, error = waiting.communicate(timeout=60)
    expect("killed: the caller hears it", waiting.returncode == 1 and "no answer" in error, error)
    expect("killed: halted", "interrupted" in (host.halted() or "") and host.applied() == applied, host.halted())
    expect("killed: no plan after it", "halted" in host.plan(sha).get("error", ""))
    host.cli("clear")

    plan = host.plan(sha)["plan"]
    host.put("hold", "")
    answer = host.run(sha, plan, TIMEOUT={"plan": 60, "run": 1})
    os.unlink(host.path("hold"))
    expect("a run that hangs: stopped, halted", not answer["ok"] and "timed out" in answer["error"] and host.halted(), answer)


def test_flags(host):
    start = host.applied()

    def flags(files, mode="w"):
        sh("git", "reset", "--quiet", "--hard", start, cwd=host.upstream)
        sha = host.commit(files, mode)
        return sha, host.plan(sha)

    task = "roles/coolify/tasks/main.yml"
    for what, files, wanted in (
            ("a task file of sshd", {"roles/ci_host/tasks/sshd.yml": "- x\n"}, ["toca-sshd"]),
            ("Coolify's SSH exception", {"roles/coolify/tasks/host_access.yml": "- x\n"}, ["toca-sshd"]),
            ("sshd_config in any role", {task: "- lineinfile: {path: /etc/ssh/sshd_config, line: x}\n"}, ["toca-sshd"]),
            ("authorized_keys", {task: "- copy: {dest: /root/.ssh/authorized_keys}\n"}, ["toca-sshd"]),
            ("ufw in any role", {task: "- community.general.ufw: {rule: deny}\n"}, ["toca-rede"]),
            ("nftables", {"roles/ci_host/templates/a.nft.j2": "table x {}\n"}, ["toca-rede"]),
            ("the tunnel's role", {"roles/cloudflare_tunnel/defaults/main.yml": "a: 1\n"}, ["toca-rede"]),
            ("Tailscale", {"roles/tailscale_dashboard/tasks/main.yml": "- x\n"}, ["toca-rede"]),
            ("both", {task: "- command: systemctl restart sshd\n- command: ufw enable\n"}, ["toca-rede", "toca-sshd"])):
        sha, answer = flags(files)
        expect(f"{what}: {', '.join(wanted)}", answer["ok"] and answer["flags"] == wanted
               and not answer["runnable"], answer)
        before = len(host.calls())
        answer = host.run(sha, answer["plan"])
        expect(f"{what}: run refuses it", not answer["ok"] and wanted[0] in answer["error"] and "by hand" in answer["error"]
               and len(host.calls()) == before and host.halted() is None and host.applied() == start, answer)

    # The word is not on the changed line, but in the task around it.
    sh("git", "reset", "--quiet", "--hard", start, cwd=host.upstream)
    base = host.commit({task: "- name: x\n  community.general.ufw:\n    rule: allow\n    port: 1\n"})
    host.applied(base)
    answer = host.plan(host.commit({task: "- name: x\n  community.general.ufw:\n    rule: allow\n    port: 2\n"}))
    expect("a changed argument of a ufw task: toca-rede", answer.get("flags") == ["toca-rede"], answer)
    # A line taken out counts too, and so does a file.
    answer = host.plan(host.commit({task: "- name: y\n"}))
    expect("a ufw task removed: toca-rede", answer.get("flags") == ["toca-rede"], answer)
    host.applied(start)

    for what, files in (("a comment about sshd", {task: "---\n# sshd, ufw and the tunnel stay as they are\n- name: d\n"}),
                        ("the README and the tests", {"README.md": "sshd ufw tunnel\n", "tests/a.yml": "ufw: 1\n",
                                                      "preview-apply/README": "sshd\n"}),
                        ("access_emails", {task: "- debug: {var: web_host_access_emails}\n"})):
        _, answer = flags(files)
        expect(f"{what}: no flag", answer.get("flags") == [], answer)

    # The commit says nothing, but the check does.
    host.plays(output(("base : Harden", "--- before: /etc/ssh/sshd_config", "+++ after: /etc/ssh/sshd_config",
                       "@@ -1 +1 @@", "-a", "+b", "changed: [preview-host]"),
                      ("base : Allow through ufw", "ok: [preview-host]")))
    sha, answer = flags({task: "- name: e\n"})
    expect("sshd_config in the check's diff: toca-sshd", answer.get("flags") == ["toca-sshd"], answer)
    host.plays(CHANGED)

    host.put("etc/local.yml", "local_schema: 2\n")
    sha, answer = flags({"group_vars/all/defaults.yml": "local_schema_required: 2\n", "requirements.yml": "---\n",
                         "preview-apply/preview-apply": "#!/bin/sh\n"})
    expect("a new local_schema: migracao, and it can run", answer.get("flags") == ["migracao"] and answer["runnable"], answer)
    expect("notes: preview-apply and the collections are installed by hand",
           "preview-apply" in str(answer.get("notes")) and "requirements.yml" in str(answer.get("notes")), answer)


def test_settings():
    pa = load()
    expect("as installed: root's, https only", pa.OWNER == 0 and pa.PROTOCOL == "https"
           and pa.LOCAL == "/etc/preview-infra/local.yml" and pa.PLAN_MAX_AGE == 7200)
    expect("as installed: isolated Python", open(SCRIPT).readline() == "#!/usr/bin/python3 -I\n" and os.access(SCRIPT, os.X_OK))
    found = []
    for folder in ("roles", "site.yml", "group_vars", "local_config.yml"):
        for base, _, files in os.walk(os.path.join(ROOT, folder)) if os.path.isdir(os.path.join(ROOT, folder)) \
                else [(ROOT, [], [folder])]:
            for name in files:
                with open(os.path.join(base, name), encoding="utf-8", errors="replace") as handle:
                    if "sbin/preview-apply" in handle.read() or name == "preview-apply":
                        found.append(name)
    expect("the playbook never installs it", found == [], found)


REAL = """
- name: Sample
  hosts: localhost
  gather_facts: false
  handlers:
    - name: Reload it
      ansible.builtin.debug: {msg: x}
      changed_when: true
  tasks:
    - name: Write [a] file
      ansible.builtin.copy: {content: "TASK [fake] ****\\nx\\n", dest: "{{ folder }}/f", mode: "0600"}
      notify: Reload it
    - name: Skipped
      ansible.builtin.command: /bin/true
    - name: Loop
      ansible.builtin.debug: {msg: "{{ item }}"}
      changed_when: item == 1
      loop: [1, 2]
    - name: Ignored
      ansible.builtin.fail: {msg: x}
      ignore_errors: true
    - name: Flush
      ansible.builtin.meta: flush_handlers
    - name: Boom
      ansible.builtin.fail: {msg: x}
      when: boom
"""


def test_real_ansible(tmp):
    """read_output() against what this version of Ansible prints, with the settings preview-apply gives it."""
    os.makedirs(os.path.join(tmp, "clone"))
    os.makedirs(os.path.join(tmp, "logs"))
    with open(os.path.join(tmp, "clone/site.yml"), "w") as handle:
        handle.write(REAL)
    with open(os.path.join(tmp, "clone/ansible.cfg"), "w") as handle:
        handle.write("[defaults]\n[callback_default]\ndisplay_failed_stderr = yes\n")
    with open(os.path.join(tmp, "ansible-playbook"), "w") as handle:
        # preview-apply says USER=root, and Ansible would put its files in root's home: this test is not root.
        handle.write(f'#!/bin/sh\nANSIBLE_REMOTE_TMP="{tmp}/remote" exec ansible-playbook -i localhost, -c local "$@"'
                     f' -e folder="{tmp}" -e "{{\\"boom\\": $(cat {tmp}/boom)}}" --limit localhost\n')
    os.chmod(os.path.join(tmp, "ansible-playbook"), 0o755)
    pa = load()
    pa.STATE, pa.ANSIBLE, pa.HOME, pa.PATH = tmp, os.path.join(tmp, "ansible-playbook"), tmp, os.environ["PATH"]
    for boom in ("false", "true"):
        with open(os.path.join(tmp, "boom"), "w") as handle:
            handle.write(boom)
        code, result, log = pa.ansible("plan", "a" * 40)
        text = open(log).read()
        if not os.environ.get("CI") and ("RPC server did not start" in text or code == 127):
            print("skip the real Ansible: it can't start here")
            return
        expect(f"real Ansible, boom {boom}: its tasks", result["changed"] == ["Write [a] file", "Loop", "Reload it"]
               and result["skipped"] == (1 if boom == "true" else 2) and result["complete"], (result, text))
        expect(f"real Ansible, boom {boom}: its end", (code, result["failed"]) == ((2, "Boom") if boom == "true" else (0, None)),
               (code, result))


GROUPS = {"plan": test_plan, "plan-refusals": test_plan_refusals, "run-refusals": test_run_refusals, "run": test_run,
          "failure": test_failure, "flags": test_flags}


def group(name):
    """One group, on a host of its own."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), Ntfy)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with tempfile.TemporaryDirectory() as tmp:
        if name == "settings":
            test_settings()
            test_real_ansible(tmp)
        else:
            GROUPS[name](Host(tmp, f"http://127.0.0.1:{server.server_port}/topic"))
    server.shutdown()
    return 1 if FAILED else 0


def main(chosen):
    if len(chosen) == 1:
        return group(chosen[0])
    chosen = chosen or ["settings", *GROUPS]
    with ThreadPoolExecutor(4) as pool:
        done = list(pool.map(lambda name: subprocess.run([sys.executable, os.path.abspath(__file__), name],
                                                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True), chosen))
    for name, result in zip(chosen, done):
        print(f"--- {name}\n{result.stdout}", end="")
    failed = [name for name, result in zip(chosen, done) if result.returncode]
    print(f"\nfailed: {', '.join(failed)}" if failed else "\nall passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
