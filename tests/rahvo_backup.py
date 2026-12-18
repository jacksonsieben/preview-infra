#!/usr/bin/env python3
"""rahvo-backup: its dumps, retention, restore test and ntfy warning.

    python3 tests/rahvo_backup.py

Loads roles/rahvo_backup/files/rahvo-backup as it is installed, checks its
retention rules, then runs it whole with stand-ins first on PATH: a `docker`
whose pg_dump writes a small custom-format dump and whose scratch Postgres
counts what pg_restore reads, an `age` that writes an age header and logs its
recipients file, a `journalctl`, and a local HTTP server as ntfy. Offline: no
Docker, no Postgres, no age.
"""
import datetime
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "roles/rahvo_backup/files/rahvo-backup")
UTC = datetime.timezone.utc

sys.dont_write_bytecode = True
loader = importlib.machinery.SourceFileLoader("rahvo_backup", SCRIPT)
spec = importlib.util.spec_from_loader("rahvo_backup", loader)
rb = importlib.util.module_from_spec(spec)
loader.exec_module(rb)

# Every call is logged as JSON. FAKE_* variables pick how it behaves.
FAKE_DOCKER = r"""#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps(["docker"] + args) + "\n")
mode = os.environ.get("FAKE_MODE", "")
if args[0] == "exec":
    rest = [a for a in args[1:] if a != "-i"]
    target, command = rest[0], rest[1:]
    script = command[-1] if command[:2] == ["sh", "-c"] else ""
    if target == "rahvo-db" and "pg_dump" in script:
        if mode == "dump-fails":
            sys.stderr.write("pg_dump: error: connection failed\n")
            sys.exit(1)
        if mode != "dump-empty":
            sys.stdout.buffer.write(b"PGDMP" + b"\x01" * 4096)
        sys.exit(0)
    if target == "rahvo-db" and "psql" in script:
        print(os.environ.get("FAKE_LIVE_TABLES", "12"))
        sys.exit(0)
    if target == "rahvo-restore-test":
        tool = command[0]
        if tool == "pg_isready":
            sys.exit(0)
        if tool == "pg_restore":
            data = sys.stdin.buffer.read()
            with open(os.environ["FAKE_LOG"], "a") as log:
                log.write(json.dumps(["restored", len(data), data[:5].decode()]) + "\n")
            sys.exit(1 if mode == "restore-fails" else 0)
        if tool == "psql":
            if "create database restore_test" in command:
                sys.exit(0)
            print(os.environ.get("FAKE_RESTORED_TABLES", "12"))
            sys.exit(0)
    sys.exit("unexpected exec: " + " ".join(args))
if args[0] == "inspect":
    print("postgres:16-alpine")
elif args[0] in ("run", "rm"):
    pass
else:
    sys.exit("unexpected: " + " ".join(args))
"""

FAKE_AGE = r"""#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
recipients = open(args[args.index("-R") + 1]).read()
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps(["age"] + args + [recipients]) + "\n")
data = sys.stdin.buffer.read()
sys.stdout.buffer.write(b"age-encryption.org/v1\n-> X25519 fake\n---\n" + data[::-1])
"""

FAKE_JOURNALCTL = r"""#!/bin/sh
echo "dump: pg_dump exited with 1"
"""

RECIPIENT = "age1" + "q" * 58


def check(name, got, expected):
    assert got == expected, f"{name}: got {got!r}, expected {expected!r}"
    print(f"ok  {name}")


def test_retention():
    now = datetime.datetime(2026, 12, 13, 5, 30, tzinfo=UTC)
    names = [f"rahvo-202612{d:02d}T053000Z.dump.age" for d in range(1, 14)]
    names += ["notes.txt", "rahvo-20261201T053000Z.dump.age.part", "other.dump.age"]
    check("nightly: older than 7 days go, the rest stay",
          rb.nightly_to_delete(names, now, 7),
          [f"rahvo-202612{d:02d}T053000Z.dump.age" for d in range(1, 6)])
    old = ["rahvo-20250101T053000Z.dump.age", "rahvo-20250102T053000Z.dump.age"]
    check("nightly: the newest stays, however old", rb.nightly_to_delete(old, now, 7), old[:1])
    check("nightly: nothing to delete", rb.nightly_to_delete([], now, 7), [])
    entries = [("pre-deploy-a.dump.age", 1), ("pre-deploy-c.dump.age", 3),
               ("pre-deploy-b.dump.age", 2), ("readme", 0), ("pre-deploy-d.dump.age", 4)]
    check("pre-deploy: beyond the newest 2, by time", rb.predeploy_to_delete(entries, 2),
          ["pre-deploy-b.dump.age", "pre-deploy-a.dump.age"])
    check("pre-deploy: keep 0 still keeps the newest", rb.predeploy_to_delete(entries, 0),
          ["pre-deploy-c.dump.age", "pre-deploy-b.dump.age", "pre-deploy-a.dump.age"])
    check("newest nightly", rb.newest_nightly(names), "rahvo-20261213T053000Z.dump.age")


class Env:
    """A temporary host: the backup folder, the stand-ins and their log."""

    def __init__(self, tmp):
        self.tmp = tmp
        self.bin = os.path.join(tmp, "bin")
        self.dir = os.path.join(tmp, "backups")
        self.log = os.path.join(tmp, "calls.log")
        os.makedirs(self.bin)
        os.makedirs(os.path.join(self.dir, "pre-deploy"))
        for name, body in (("docker", FAKE_DOCKER), ("age", FAKE_AGE), ("journalctl", FAKE_JOURNALCTL)):
            path = os.path.join(self.bin, name)
            with open(path, "w") as f:
                f.write(body)
            os.chmod(path, 0o755)
        self.recipients = os.path.join(tmp, "recipients.txt")
        with open(self.recipients, "w") as f:
            f.write(f"# comment\n{RECIPIENT}\n")
        self.offsite = os.path.join(tmp, "offsite.sh")

    def run(self, *args, **extra):
        open(self.log, "w").close()
        environment = {
            "PATH": self.bin + os.pathsep + os.environ["PATH"],
            "FAKE_LOG": self.log,
            "RAHVO_BACKUP_CONTAINER": "rahvo-db",
            "RAHVO_BACKUP_DIR": self.dir,
            "RAHVO_BACKUP_RECIPIENTS": self.recipients,
            "RAHVO_BACKUP_KEEP_DAYS": "7",
            "RAHVO_BACKUP_KEEP_PREDEPLOY": "2",
            "RAHVO_BACKUP_OFFSITE": self.offsite,
            "RAHVO_BACKUP_RESTORE_WAIT": "5",
            "RAHVO_BACKUP_LOCK": os.path.join(self.tmp, "lock"),
            "RAHVO_BACKUP_HOST": "web-1",
        }
        environment.update(extra)
        result = subprocess.run([sys.executable, SCRIPT, *args], env=environment,
                                capture_output=True, text=True, timeout=60)
        with open(self.log) as f:
            calls = [json.loads(line) for line in f]
        return result, calls

    def nightly(self):
        path = os.path.join(self.dir, "nightly")
        return sorted(os.listdir(path)) if os.path.isdir(path) else []


def test_dump(env):
    result, calls = env.run("dump")
    check("dump: exit 0", result.returncode, 0)
    files = env.nightly()
    check("dump: one file, named by UTC time", len(files) == 1 and rb.NAME.match(files[0]) is not None, True)
    path = os.path.join(env.dir, "nightly", files[0])
    with open(path, "rb") as f:
        data = f.read()
    check("dump: an age file on disk", data.startswith(rb.AGE_MAGIC), True)
    check("dump: never the plain dump on disk", b"PGDMP" in data, False)
    check("dump: only for root", oct(os.stat(path).st_mode & 0o777), "0o600")
    age = [c for c in calls if c[0] == "age"][0]
    check("dump: age reads the recipients file", age[1:4], ["--encrypt", "-R", env.recipients])
    check("dump: to the operator's public key", RECIPIENT in age[-1], True)
    dump_call = [c for c in calls if c[0] == "docker"][0]
    check("dump: pg_dump in the database's container, as its user",
          dump_call[1:3] + [("pg_dump" in dump_call[-1]) and ("$POSTGRES_USER" in dump_call[-1])],
          ["exec", "rahvo-db", True])
    check("dump: no off-site script, none run", "the dump stays on this host only" in result.stdout, True)


def test_dump_failures(env):
    before = env.nightly()
    for mode, message in (("dump-fails", "pg_dump exited with 1"),
                          ("dump-empty", "no custom-format dump")):
        result, _ = env.run("dump", FAKE_MODE=mode)
        check(f"{mode}: exit 1", result.returncode, 1)
        check(f"{mode}: says why", message in result.stderr, True)
        check(f"{mode}: no new file, no .part left", env.nightly(), before)


def test_retention_on_disk(env):
    nightly = os.path.join(env.dir, "nightly")
    old = "rahvo-20200101T053000Z.dump.age"
    for name in (old, "rahvo-20200102T053000Z.dump.age.part", "keep-me.txt"):
        with open(os.path.join(nightly, name), "wb") as f:
            f.write(rb.AGE_MAGIC)
    pre = os.path.join(env.dir, "pre-deploy")
    for i, name in enumerate(("pre-deploy-1.dump.age", "pre-deploy-2.dump.age", "pre-deploy-3.dump.age")):
        path = os.path.join(pre, name)
        with open(path, "wb") as f:
            f.write(rb.AGE_MAGIC)
        os.utime(path, (1_000_000 + i, 1_000_000 + i))
    result, _ = env.run("dump")
    check("retention: exit 0", result.returncode, 0)
    names = env.nightly()
    check("retention: the old nightly dump is gone", old in names, False)
    check("retention: a half-written dump is gone", any(n.endswith(".part") for n in names), False)
    check("retention: other files stay", "keep-me.txt" in names, True)
    check("retention: the newest 2 pre-deploy dumps stay", sorted(os.listdir(pre)),
          ["pre-deploy-2.dump.age", "pre-deploy-3.dump.age"])


def test_offsite(env):
    marker = os.path.join(env.tmp, "offsite.out")
    with open(env.offsite, "w") as f:
        f.write(f'set -eu\necho "$RAHVO_BACKUP_FILE $RAHVO_BACKUP_DIR" > {marker}\n')
    result, _ = env.run("dump")
    check("offsite: exit 0", result.returncode, 0)
    with open(marker) as f:
        file, folder = f.read().split()
    check("offsite: gets the new dump", os.path.basename(file), env.nightly()[-1])
    check("offsite: and the folder", folder, env.dir)
    with open(env.offsite, "w") as f:
        f.write("exit 3\n")
    count = len(env.nightly())
    time.sleep(1.1)  # dumps are named to the second
    result, _ = env.run("dump")
    check("offsite fails: exit 1", result.returncode, 1)
    check("offsite fails: says so", "offsite copy exited with 3" in result.stderr, True)
    check("offsite fails: the dump is kept here", len(env.nightly()), count + 1)
    os.unlink(env.offsite)


def test_restore(env):
    result, calls = env.run("restore-test")
    check("restore: exit 0", result.returncode, 0)
    check("restore: says ok", "restore test: ok" in result.stdout, True)
    run = [c for c in calls if c[:2] == ["docker", "run"]][0]
    check("restore: scratch Postgres of the live image", run[-1], "postgres:16-alpine")
    check("restore: without network", run[run.index("--network") + 1], "none")
    restored = [c for c in calls if c[0] == "restored"][0]
    check("restore: pg_restore gets the whole dump", restored[1:], [4101, "PGDMP"])
    removed = [c for c in calls if c[:2] == ["docker", "rm"]]
    check("restore: scratch removed before and after, with its volume", len(removed), 2)
    check("restore: --volumes", all("--volumes" in c for c in removed), True)

    result, calls = env.run("restore-test", FAKE_RESTORED_TABLES="11")
    check("fewer tables: exit 1", result.returncode, 1)
    check("fewer tables: says so", "restored 11 tables, the live database has 12" in result.stderr, True)
    check("fewer tables: scratch removed", calls[-1][:2], ["docker", "rm"])

    result, calls = env.run("restore-test", FAKE_MODE="restore-fails")
    check("pg_restore fails: exit 1", result.returncode, 1)
    check("pg_restore fails: scratch removed", calls[-1][:2], ["docker", "rm"])

    result, _ = env.run("restore-test", FAKE_LIVE_TABLES="0")
    check("empty live database: exit 1", result.returncode, 1)

    nightly = os.path.join(env.dir, "nightly")
    for name in env.nightly():
        os.rename(os.path.join(nightly, name), os.path.join(nightly, "moved-" + name))
    with open(os.path.join(nightly, "rahvo-20200101T053000Z.dump.age"), "wb") as f:
        f.write(rb.AGE_MAGIC)
    result, calls = env.run("restore-test")
    check("stale dump: exit 1", result.returncode, 1)
    check("stale dump: says how old", "is " in result.stderr and "h old" in result.stderr, True)
    check("stale dump: nothing started", [c for c in calls if c[:2] == ["docker", "run"]], [])

    stamp = datetime.datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    with open(os.path.join(nightly, f"rahvo-{stamp}.dump.age"), "wb") as f:
        f.write(b"PGDMP plain")
    result, _ = env.run("restore-test")
    check("plain dump on disk: exit 1", result.returncode, 1)
    check("plain dump on disk: not an age file", "is not an age file" in result.stderr, True)


class Ntfy(BaseHTTPRequestHandler):
    posts = []
    fail = 0  # how many of the next posts get a 503

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        Ntfy.posts.append((self.path, self.headers["Title"], body))
        if Ntfy.fail > 0:
            Ntfy.fail -= 1
            self.send_response(503)
            self.end_headers()
            return
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):
        pass


def test_alert(env):
    server = ThreadingHTTPServer(("127.0.0.1", 0), Ntfy)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/topic"
        result, _ = env.run("alert", "rahvo-backup.service", RAHVO_BACKUP_NTFY_URL=url)
        check("alert: exit 0", result.returncode, 0)
        check("alert: one post", len(Ntfy.posts), 1)
        path, title, body = Ntfy.posts[0]
        check("alert: to the topic", path, "/topic")
        check("alert: title names the host", title, "web-1: Rahvo backup failed")
        check("alert: names the unit and why",
              "rahvo-backup.service failed on web-1" in body and "pg_dump exited with 1" in body, True)
        result, _ = env.run("alert", "rahvo-backup.service", RAHVO_BACKUP_NTFY_URL="")
        check("alert without a topic: journal only", (result.returncode, len(Ntfy.posts)), (0, 1))

        Ntfy.posts.clear()
        Ntfy.fail = 2
        result, _ = env.run("alert", "rahvo-backup.service", RAHVO_BACKUP_NTFY_URL=url,
                            RAHVO_BACKUP_ALERT_WAIT="0.01")
        check("alert, ntfy down twice: exit 0", result.returncode, 0)
        check("alert, ntfy down twice: third try lands", len(Ntfy.posts), 3)
        check("alert, ntfy down twice: says so", "try 2/5 failed" in result.stderr, True)

        Ntfy.posts.clear()
        Ntfy.fail = 99
        result, _ = env.run("alert", "rahvo-backup.service", RAHVO_BACKUP_NTFY_URL=url,
                            RAHVO_BACKUP_ALERT_TRIES="3", RAHVO_BACKUP_ALERT_WAIT="0.01")
        Ntfy.fail = 0
        check("alert, ntfy down: exit 1", result.returncode, 1)
        check("alert, ntfy down: three tries", len(Ntfy.posts), 3)
        check("alert, ntfy down: gives up in the journal", "gave up after 3 tries" in result.stderr, True)
    finally:
        server.shutdown()


def test_usage(env):
    result, _ = env.run()
    check("no command: usage, exit 2", result.returncode, 2)
    result, _ = env.run("dump", RAHVO_BACKUP_CONTAINER="")
    check("no container: exit 1", result.returncode, 1)
    check("no container: says which setting", "RAHVO_BACKUP_CONTAINER is not set" in result.stderr, True)


def main():
    test_retention()
    with tempfile.TemporaryDirectory() as tmp:
        env = Env(tmp)
        test_dump(env)
        test_dump_failures(env)
        test_retention_on_disk(env)
        test_offsite(env)
        test_restore(env)
        test_alert(env)
        test_usage(env)
    print("all ok")


if __name__ == "__main__":
    main()
