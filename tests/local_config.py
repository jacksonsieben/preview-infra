#!/usr/bin/env python3
"""The local configuration: its download, its checks, and how site.yml reads it.

    python3 tests/local_config.py

Runs roles/local_config/files/local-config against a stand-in for gh, then
the real local_config.yml with ansible-playbook, in a copy of the clone. There
the plays of site.yml keep their hosts and vars_files, and their roles are
replaced by a task that prints settings. Offline: no host is connected to, and
group_vars/all/local.yml of this clone is not read.
"""
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "roles/local_config/files/local-config")
REPO = "you/settings"
SHA = "0123456789abcdef0123456789abcdef01234567"
SECRET = "sentinel-plain-secret-9c2"

# Answers what local-config asks, from the files in FAKE_GH.
FAKE_GH = f"""#!/usr/bin/env python3
import os, sys
here = os.environ["FAKE_GH"]
mode = open(os.path.join(here, "mode")).read()
assert sys.argv[1] == "api", sys.argv
path = sys.argv[2]
if mode == "logged-out":
    sys.stderr.write("To get started with GitHub CLI, please run:  gh auth login\\n")
    sys.exit(4)
if mode == "not-found":
    sys.stderr.write("gh: Not Found (HTTP 404)\\n")
    sys.exit(1)
if mode == "offline":
    sys.stderr.write("error connecting to api.github.com\\n")
    sys.exit(1)
if path == "repos/{REPO}":
    print("false" if mode == "public" else "true")
elif path == "repos/{REPO}/commits/HEAD":
    print("{SHA}")
elif path == "repos/{REPO}/tarball/{SHA}":
    sys.stdout.buffer.write(open(os.path.join(here, "tarball"), "rb").read())
else:
    sys.exit("unexpected call: " + path)
"""

ALL = "local_schema: {schema}\ndomain: example.org\nci_host_address: \"{{{{ 'ci-1.' ~ domain }}}}\"\n"


def check(name, ok, detail=""):
    assert ok, f"{name}: {detail}"
    print(f"ok  {name}")


def load_yaml(path):
    with open(path) as f:
        return yaml.safe_load(f)


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


class Stand:
    """A copy of the clone, a stand-in for gh and a home of its own."""

    def __init__(self, tmp):
        self.tmp = tmp
        self.clone = os.path.join(tmp, "clone")
        self.local = os.path.join(self.clone, "group_vars/all/local.yml")
        self.cache = os.path.join(tmp, "cache/preview-infra/config")
        self.gh = os.path.join(tmp, "gh")
        os.makedirs(self.gh)
        os.makedirs(self.clone)
        for path in ("group_vars/all/defaults.yml", "roles/local_config", "inventory", "local_config.yml", "ansible.cfg"):
            source, target = os.path.join(ROOT, path), os.path.join(self.clone, path)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            (shutil.copytree if os.path.isdir(source) else shutil.copy)(source, target)
        with open(os.path.join(self.clone, "site.yml"), "w") as f:
            yaml.safe_dump(self.probe(), f, sort_keys=False)

        bin_dir = os.path.join(tmp, "bin")
        write(os.path.join(bin_dir, "gh"), FAKE_GH)
        os.chmod(os.path.join(bin_dir, "gh"), 0o755)
        self.env = dict(
            os.environ,
            PATH=bin_dir + os.pathsep + os.environ["PATH"],
            FAKE_GH=self.gh,
            XDG_CACHE_HOME=os.path.join(tmp, "cache"),
            ANSIBLE_LOCAL_TEMP=os.path.join(tmp, "ansible"),
            ANSIBLE_NOCOLOR="1",
        )
        self.env.pop("PREVIEW_INFRA_CONFIG_REPO", None)
        self.publish({})

    @staticmethod
    def probe():
        """site.yml, its plays with their settings but not their work."""
        plays = []
        for play in load_yaml(os.path.join(ROOT, "site.yml")):
            if "import_playbook" in play:
                plays.append(play)
                continue
            plays.append(
                {
                    "name": play["name"],
                    "hosts": play["hosts"],
                    "gather_facts": False,
                    "vars_files": list(play["vars_files"]),
                    # As site.yml gives a role its settings: these must win
                    # over the configuration's.
                    "tasks": [
                        {
                            "name": "Probe",
                            "ansible.builtin.debug": {
                                "msg": "PROBE {{ inventory_hostname }} {{ domain }} {{ ci_host_address }} "
                                "{{ web_host_address or '-' }} {{ github_runner_enabled }} {{ coolify_dashboard }} "
                                # This machine's Python must not stay on the host
                                # that ran the local configuration (#77).
                                "{{ discovered_interpreter_python | default('-') }}"
                            },
                            "vars": {"github_runner_enabled": "from-site"},
                        }
                    ],
                }
            )
        return plays

    def publish(self, files, mode="ok"):
        """What GitHub has."""
        write(os.path.join(self.gh, "mode"), mode)
        with tarfile.open(os.path.join(self.gh, "tarball"), "w:gz") as tar:
            for name, text in {"README.md": "# settings\n", ".github/x.yml": "a: 1\n", **files}.items():
                member = tarfile.TarInfo(f"you-settings-{SHA[:7]}/{name}")
                member.size = len(text.encode())
                tar.addfile(member, io.BytesIO(text.encode()))

    def script(self, *args, **env):
        done = subprocess.run(
            [sys.executable, SCRIPT, *args], capture_output=True, text=True, env={**self.env, **env}
        )
        return done.returncode, done.stdout + done.stderr

    def play(self, *args):
        done = subprocess.run(
            ["ansible-playbook", "site.yml", *args], cwd=self.clone, capture_output=True, text=True, env=self.env
        )
        out = " ".join((done.stdout + done.stderr).split())
        probes = [
            json.loads(line.split(":", 1)[1].strip().rstrip(","))[len("PROBE "):].split()
            for line in done.stdout.splitlines()
            if '"msg": "PROBE ' in line
        ]
        return done.returncode, out, probes


def test_wiring():
    groups = list(load_yaml(os.path.join(ROOT, "inventory/hosts.yml"))["all"]["children"])
    wanted = [f"{name}.yml" for name in ["all", *groups]]
    for playbook in ("site.yml", "apps_plan.yml"):
        plays = load_yaml(os.path.join(ROOT, playbook))
        check(f"{playbook} starts with the local configuration", plays[0].get("import_playbook") == "local_config.yml")
        for play in plays[1:]:
            files = [item[0].rsplit("/", 1)[1] for item in play.get("vars_files", [])]
            check(f"{playbook}, {play['name']}: reads a file per group", sorted(files) == sorted(wanted), files)
    required = load_yaml(os.path.join(ROOT, "group_vars/all/defaults.yml"))["local_schema_required"]
    example = load_yaml(os.path.join(ROOT, "local.example.yml"))["local_schema"]
    check("local.example.yml has the version this clone needs", example == required, (example, required))
    return required


def test_fetch(stand, required):
    good = {"all.yml": ALL.format(schema=required), "ci.yml": "ci_host_user: you\n", "web.yml": "web_host_user: you\n"}
    stand.publish(good)
    code, out = stand.script("fetch", REPO, stand.cache)
    check("fetch downloads the files at the top", code == 0 and out == f"{REPO} at {SHA[:7]}\n", out)
    check("and only those", sorted(os.listdir(stand.cache)) == sorted(good), os.listdir(stand.cache))
    modes = {oct(os.stat(p).st_mode & 0o777) for p in (stand.cache, os.path.join(stand.cache, "ci.yml"))}
    check("for this user only", modes == {"0o700", "0o600"}, modes)
    del good["web.yml"]
    stand.publish(good)
    stand.script("fetch", REPO, stand.cache)
    check("a file gone from the repository goes here too", sorted(os.listdir(stand.cache)) == sorted(good))

    for mode, expected in {
        "logged-out": "gh is not logged in",
        "not-found": f"{REPO} does not exist",
        "offline": "error connecting to api.github.com",
        "public": "is a public repository",
    }.items():
        stand.publish(good, mode)
        code, out = stand.script("fetch", REPO, stand.cache)
        check(f"fetch stops: {mode}", code == 1 and expected in out and "Traceback" not in out, out)
    code, out = stand.script("fetch", REPO, stand.cache, PATH="/nonexistent")
    check("fetch stops: no gh", code == 1 and "not installed" in out, out)
    code, out = stand.script("fetch", "settings", stand.cache)
    check("fetch stops: no owner", code == 1 and "<owner>/<repo>" in out, out)
    stand.publish({**good, "ci2.yml": "a: 1\n"})
    code, out = stand.script("fetch", REPO, stand.cache)
    check("fetch stops: no such group", code == 1 and "ci2.yml: no such group" in out, out)


def test_check(stand, required):
    folder = os.path.join(stand.tmp, "check")

    def result(files, *args):
        shutil.rmtree(folder, ignore_errors=True)
        for name, text in files.items():
            write(os.path.join(folder, name), text)
        return stand.script("check", *args, folder)

    def stops(name, files, expected, *args):
        code, out = result(files, *args)
        check(f"check stops: {name}", code == 1 and expected in out and "Traceback" not in out, out)
        check("  without printing a value", SECRET not in out, out)

    good = ALL.format(schema=required)
    code, out = result({"all.yml": good, "ci.yml": "---\n# nothing yet\n"}, "--secrets")
    check("check accepts the same version", code == 0, out)
    stops("older version", {"all.yml": f"local_schema: {required - 1}\n"}, "Merge the pull request")
    stops("newer version", {"all.yml": f"local_schema: {required + 1}\n"}, "Run `git pull`")
    stops("no version", {"all.yml": "domain: example.org\n"}, "local_schema is missing")
    stops("version as text", {"all.yml": f"local_schema: '{required}'\n"}, "not a number")
    stops("no all.yml", {"ci.yml": good}, "all.yml is missing")
    stops("a setting in two files", {"all.yml": good, "ci.yml": "domain: example.net\n"}, "domain is in both")
    stops("not YAML", {"all.yml": "a: [\n"}, "not valid YAML")

    for name, text in {
        "a token": f"github_runner_token: {SECRET}\n",
        "a topic": f"ci_host_ntfy_topic: {SECRET}\n",
        "in an app": f"coolify_apps:\n  - repo: you/site\n    preview_env: {{SITE_PREVIEW_CODE: {SECRET}}}\n",
        "in a comment": f"# github_runner_token: {SECRET}\n",
        "by its shape": f"anything: ghp_{'a' * 36}\n",
    }.items():
        stops(f"secret, {name}", {"all.yml": good + text}, "secret written out", "--secrets")
    code, out = result(
        {
            "all.yml": good
            + "github_runner_token_ref: op://Vault/Item/credential\n"
            + "ci_previews_dns_token_file: /etc/token\n"
            + "ci_host_ntfy_topic: \"{{ lookup('ansible.builtin.pipe', 'op read op://Vault/ntfy/topic') }}\"\n"
            + "ci_host_coolify_key: ssh-ed25519 AAAA\n"
            + 'coolify_registry_token: ""\n'
        },
        "--secrets",
    )
    check("references are not secrets", code == 0, out)
    code, out = result({"all.yml": good + f"github_runner_token: {SECRET}\n"})
    check("a file outside git may have them", code == 0, out)


def test_split(stand, required):
    source = os.path.join(stand.tmp, "old.yml")
    folder = os.path.join(stand.tmp, "split")
    write(
        source,
        "---\n# Mine.\n\n# the zone\ndomain: example.org\nlocal_config_repo: you/settings\n"
        "# the runner\ngithub_runners:\n- repo: you/app\n  # its name\n  name: x86\n"
        "ci_host_address: ci-1\nweb_host_address: web-1\nci_2_address: ci-2\nrahvo_backup_enabled: false\n",
    )
    code, out = stand.script("split", source, folder)
    check("split writes a file per group", code == 0, out)
    files = {name: load_yaml(os.path.join(folder, name)) for name in sorted(os.listdir(folder))}
    check(
        "with each setting in its group's",
        files
        == {
            "all.yml": {"local_schema": required, "domain": "example.org"},
            "ci.yml": {"ci_host_address": "ci-1"},
            "ci_2.yml": {"ci_2_address": "ci-2"},
            "preview.yml": {"github_runners": [{"repo": "you/app", "name": "x86"}]},
            "web.yml": {"web_host_address": "web-1", "rahvo_backup_enabled": False},
        },
        files,
    )
    with open(os.path.join(folder, "preview.yml")) as f:
        text = f.read()
    check("and its comments", "# the runner\n" in text and "  # its name\n" in text, text)
    code, out = stand.script("check", "--secrets", folder)
    check("which check accepts", code == 0, out)
    code, out = stand.script("split", source, folder)
    check("split never overwrites", code == 1 and "already has" in out, out)

    write(source, f"domain: example.org\ncloudflare_api_token: {SECRET}\n")
    code, out = stand.script("split", source, folder + "-2")
    check("split refuses secrets", code == 1 and "cloudflare_api_token" in out and SECRET not in out, out)
    check("and writes nothing", not os.path.exists(folder + "-2"))
    write(source, "domain: &d example.org\nci_host_address: *d\n")
    code, out = stand.script("split", source, folder + "-2")
    check("split refuses what it would change", code == 1 and "copy it to all.yml" in out, out)
    code, out = stand.script("split", os.path.join(ROOT, "local.example.yml"), folder + "-3")
    check("split takes local.example.yml", code == 0, out)


def test_playbook(stand, required):
    expected = {
        host: [host, "example.org", "ci-1.example.org", "web-1", "from-site", "public", "-"]
        for host in ("preview-host", "ci-1", "web-1", "ci-2")
    }
    good = {
        "all.yml": ALL.format(schema=required),
        "preview.yml": "coolify_dashboard: public\ngithub_runner_enabled: from-config\n",
        "web.yml": "web_host_address: web-1\n",
    }
    stand.publish(good)
    shutil.rmtree(stand.cache)

    def stops(name, expected_text, *args):
        code, out, probes = stand.play(*args)
        check(f"site.yml stops: {name}", code != 0 and expected_text in out and not probes, out)

    stops("no configuration", "No local configuration.")
    write(stand.local, f"local_config_repo: {REPO}\n")
    code, out, probes = stand.play()
    check("site.yml reads the repository", code == 0 and f"{REPO} at {SHA[:7]}" in out, out)
    check("every file for every host", {p[0]: p for p in probes} == expected, probes)
    code, out, probes = stand.play("--limit", "ci", "--check")
    check("also with --limit and --check", code == 0 and probes == [expected["ci-1"]], out)

    stand.publish({**good, "all.yml": ALL.format(schema=required + 1)})
    stops("another version", "Run `git pull`")
    stops("another version, with --limit and --check", "Run `git pull`", "--limit", "web", "--check")
    stand.publish(good, "logged-out")
    stops("gh logged out, with a download of an earlier run", "gh is not logged in")

    # A file, with gh still logged out.
    path = os.path.join(stand.tmp, "mine.yml")
    write(path, ALL.format(schema=required) + "coolify_dashboard: public\nweb_host_address: web-1\n")
    code, out, probes = stand.play("-e", f"local_config={path}")
    check("local_config is used without gh", code == 0 and {p[0]: p for p in probes} == expected, out)
    write(path, "domain: example.org\n")
    stops("a file without a version", "local_schema is missing", "-e", f"local_config={path}")

    write(stand.local, f"local_config_repo: {REPO}\nweb_host_user: you\n")
    stand.publish(good)
    stops("settings left in local.yml", "Ansible would mix them in: web_host_user")


def main():
    required = test_wiring()
    with tempfile.TemporaryDirectory() as tmp:
        stand = Stand(tmp)
        test_fetch(stand, required)
        test_check(stand, required)
        test_split(stand, required)
        test_playbook(stand, required)


if __name__ == "__main__":
    main()
