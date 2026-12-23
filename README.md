# preview-infra

Vercel-style preview deployments on a machine you own. Every pull request on
a connected repository is built from its `Dockerfile`, served at its own URL
(`https://pr-36-preview.example.com`), and linked in a PR comment. The
preview is removed when the PR closes.

- **[Coolify](https://coolify.io)** builds and runs the previews and comments
  on the PR (through its GitHub App).
- **Cloudflare Tunnel** publishes the machine without opening a router port or
  needing a fixed IP. Cloudflare terminates HTTPS.
- **Tailscale Serve** puts the Coolify dashboard on your tailnet only, at a
  name of your own (`https://coolify.example.dev`): it forwards port 443 of
  the host's tailnet address to Traefik, which has the certificate. The tunnel
  exposes just the webhook path GitHub needs.
- **This playbook** installs both and sets up the tunnel routes and DNS
  through the Cloudflare API, so you can rebuild the whole thing on another
  machine with one command.
- **More zones** (optional) get previews too, each behind **Cloudflare
  Access**: only the e-mails you list can open them. See
  [More zones and apps](#more-zones-and-apps). Or **on your tailnet only**,
  with no tunnel and no Access: see [Tailnet-only zones](#tailnet-only-zones).
- **A GitHub Actions runner** (optional) runs the Actions jobs of your private
  repositories here, one container per job, instead of on GitHub's minutes.
- **A remote host** (optional, `ci-1`) takes work off this one: Actions
  runners, and the PR previews themselves, which Coolify then builds and runs
  there so no PR code runs on this machine. See
  [Previews on ci-1](#previews-on-ci-1).

```
PR opened / pushed ─► GitHub App webhook ─► coolify.example.com/webhooks/ ─┐
                                                                            │ tunnel
https://pr-36-preview.example.com ─► Cloudflare ─► cloudflared ─► Traefik :80 ─► preview container

you, on the tailnet ─► https://coolify.example.dev ─► Tailscale Serve (TCP 443) ─► Traefik 127.0.0.1:443 ─► Coolify dashboard
```

What Ansible does **not** do: the Coolify UI steps in
[Step 4](#step-4--connect-github-and-a-project) (GitHub App, projects). Those
are one-off clicks per project and are documented below.

---

## Step 1 — Pick the host

Coolify takes over ports 80, 443, 8000, 6001 and 6002 and installs Docker. It
supports Ubuntu, Debian, Arch and others. A spare machine or VM is better than
your daily desktop. The preview links work only while the host is on.

Edit `inventory/hosts.yml`: `ansible_connection: local` to run on the machine
you are sitting at, or `ansible_host`/`ansible_user` for a machine over SSH.
The `ci` group is a separate remote host, reached only through the tailnet
([Remote host (ci-1)](#remote-host-ci-1)); it is skipped until you give it an
address.

## Step 2 — Your settings and secrets

Everything specific to you lives in a private GitHub repository of yours, the
[local configuration](#local-configuration). The playbook downloads it at the
start of every run. [Create it](#create-the-repository) once, set `domain` in
it to a zone on your Cloudflare account, and fill in the secrets below. Every
other setting, with its default, is in `group_vars/all/defaults.yml`; copy the
ones you want to change into your configuration.

**Cloudflare API token.** Cloudflare dashboard → My Profile → API Tokens →
Create Token → Custom token:

| Permission | Access |
|---|---|
| Account → Cloudflare One Connector: cloudflared | Write/Edit |
| Zone → DNS | Edit |
| Zone → Zone | Read |

The tunnel permission has had several names. Any one of these is enough:
*Cloudflare One Connector: cloudflared*, *Cloudflare One Connectors*, or the
older *Cloudflare Tunnel* (shown as *Argo Tunnel (legacy)* in some views).
*Network Services → Connectivity Services* is a different product and does not
cover tunnels.

The account permission applies to the whole account. Limit the zone
permissions to `example.com`.

With [more zones](#more-zones-and-apps), add every one of them to the zone
permissions, and one more account permission:

| Permission | Access |
|---|---|
| Account → Access: Apps and Policies | Edit |
| Account → Access: Organizations, Identity Providers, and Groups | Read |

The second one reads the team domain, whose keys sign the Access tokens that
Traefik checks on this host (see [Security](#security)).

**Coolify admin account.** The playbook creates it when it installs Coolify,
so nobody else can claim the registration page. The password needs upper and
lower case letters, a digit, and only `-` `_` `.` as symbols (Coolify's
installer writes it into a `.env` with `sed`).

Give the playbook both secrets in one of two ways:

| | Environment variables | 1Password (`op` CLI), set in your configuration |
|---|---|---|
| Cloudflare token | `CLOUDFLARE_API_TOKEN` | `cloudflare_api_token_ref: op://<vault>/<item>/credential` |
| Coolify account | `COOLIFY_ROOT_USERNAME`, `COOLIFY_ROOT_EMAIL`, `COOLIFY_ROOT_PASSWORD` | `coolify_root_ref: op://<vault>/<item>`, a Login item with `username` = email, `password`, and a `Name` field with the username |

The environment wins when both are set. References can use item names or
their IDs (`op item list` shows them); IDs survive renaming the item. The
Coolify account is only read on the first run, when Coolify gets installed.

**Tailscale** (with `coolify_dashboard: tailscale`, the default). The host must
be logged in to your tailnet (`tailscale up`), and the dashboard needs a name
on a [tailnet-only zone](#tailnet-only-zones), in your configuration:

```yaml
coolify_dashboard_hostname: coolify.example.dev
preview_zones:
  - zone: example.dev
    tailnet: true
```

Its DNS record points at the host's tailnet address, and Tailscale Serve
forwards port 443 there, as TCP, to Traefik on 127.0.0.1:443, which serves
the dashboard with a Let's Encrypt certificate it gets through Cloudflare
DNS-01. That needs a Cloudflare token in a file on the host (see
[Tailnet-only zones](#tailnet-only-zones) for the token and the file). The
host's `.ts.net` name no longer opens the dashboard: Traefik answers only for
the names it serves. Set `coolify_dashboard: public` to skip Tailscale and
serve the dashboard at `coolify.<domain>` instead.

**Redirects, set by hand in the Cloudflare dashboard.** Coolify serves plain HTTP
behind the tunnel (see [Why `http://`](#why-http-in-coolify)), so turn on
*SSL/TLS → Edge Certificates → Always Use HTTPS*. For www → apex, add a
*Rules → Redirect Rules* rule: hostname equals `www.<domain>`, dynamic target
`concat("https://<domain>", http.request.uri.path)`, 301, preserve query string.

## Step 3 — Run the playbook

```bash
ansible-galaxy collection install -r requirements.yml   # once
ansible-playbook site.yml -K          # -K asks for the sudo password
```

It first downloads your [local configuration](#local-configuration), and stops
there if it can't or if this clone needs another version of it.

It is idempotent; rerun it any time. To preview a run first, without changing
anything, add `--check --diff`:

```bash
ansible-playbook site.yml -K --check --diff               # the preview host
ansible-playbook site.yml -K --check --diff --limit ci    # ci-1 only
```

It reads the hosts, Cloudflare, Tailscale and GitHub as a real run does, and
shows each file, DNS record, route or setting the run would change (*changed*,
or *skipped* for an API call or a command that only a real run makes). Left
out: Coolify's applications and their environment variables (reading them
takes an API token that only a real run creates), and a host without Coolify
yet, where the check stops early. A check that depends on what the run would
create first (a new tunnel, Access application or DNS record, a systemd unit,
or Docker on a new `ci-1`) is reported as *ignored* instead of failing, so the
check of a new `ci-1` runs to the end. Traefik's DNS-01 settings are worked
out from the proxy's compose file, read directly (Coolify's own read may
write it), and reported; a proxy without one yet is reported too.

Afterwards:

- `https://<coolify_dashboard_hostname>` (from any device on your tailnet)
  and `http://127.0.0.1:8000` (on the host) open the Coolify dashboard. Log
  in with the Coolify account. `https://coolify.example.com` answers 404
  except under `/webhooks/`. `tailscale serve status` shows port 443 as a
  TCP forward to `127.0.0.1:443`, and no HTTPS routes.
- Cloudflare → Zero Trust → Networks → Tunnels shows `preview-host` as
  *Healthy*.
- DNS has proxied CNAMEs `coolify`, `*` and each of `production_hostnames`
  pointing at the tunnel.
- With a tailnet-only zone: the dashboard's name and that zone's
  `production_hostnames` have grey (DNS only) `A` records with the host's
  tailnet address, and no tunnel route.
- With more zones: each has a proxied `*` CNAME too, and Zero Trust → Access →
  Applications lists `preview-infra: <zone> previews`. The last task of the
  role opened `https://preview-infra-check.<zone>` and got the Access login,
  and the preview_access role got 403 for the same name straight from Traefik
  on 127.0.0.1 (no token). `docker ps` lists `preview-access`.

## Step 4 — Connect GitHub and a project

**The GitHub App, once per Coolify install.** GitHub only creates apps from a
browser, so this is the one step the playbook can't do:

1. **Sources → New Source → GitHub App**, a name (e.g. `coolify-<machine>`),
   *Pull request previews* on → **Register With GitHub**. Keep the webhook
   endpoint on the instance (tailnet) address: the browser comes back to it
   after GitHub, and you're logged in only there.
2. GitHub opens with the app filled in: **Create GitHub App**. Back in Coolify,
   **Install Repositories** → *Only select repositories* → the ones that should
   deploy here. Add more later in the app's *Configure* page on GitHub.
3. GitHub can't reach the tailnet address the app was registered with. On
   GitHub → Settings → Developer settings → GitHub Apps → your app → *Webhook
   URL*, change the host to the public one:
   `https://coolify.example.com/webhooks/source/github/events`. Keep the path
   and the secret. *Advanced → Recent Deliveries → Redeliver* on the first ping
   should then show a green check.

Put the app's name in your configuration as `coolify_github_app`.

**The projects, in your configuration.** Each entry of `coolify_apps` becomes a
Coolify application, created or corrected on every run:

```yaml
coolify_github_app: coolify-preview-host
coolify_apps:
  - repo: you/site
    project: Site
    domains: ["site.{{ domain }}"]   # http:// in Coolify, see below
    port: 8080                        # the container's port
```

From there the playbook sets the Dockerfile build pack, auto deploy on push,
and preview deployments at `pr-<n>-preview.<domain>` for PRs from repository
members only. An application it creates is deployed right away. Every option
and its default is in `group_vars/all/defaults.yml` and
`roles/coolify_apps/defaults/main.yml`. Coolify's API is enabled only for the
run, with a token deleted at the end.

- **Production on the apex.** Add the domain to `production_hostnames` (Step
  2), and `"{{ domain }}"` (plus `www.{{ domain }}`) to the app's `domains`.
- **More projects.** PR numbers repeat across repositories, so give each other
  project its own `preview_name` (`blog-preview` → `pr-36-blog-preview.…`).
  Keep it to one level (`pr-36-preview.…`, not `36.preview.…`): the free
  certificate doesn't cover deeper subdomains. The tunnel and DNS don't change.
- **Environment variables:** `preview_env` and `production_env`, see
  [Environment variables](#environment-variables). Anything else stays in
  Coolify (*Environment Variables*; preview deployments have their own list).

Open a PR. Coolify builds it and comments with the link. Pushing to the PR
redeploys it, and closing the PR removes it.

## Local configuration

Your settings live in a **private GitHub repository** of yours, called
`<owner>/<config-repo>` here: this repository is public, so its real name goes
nowhere in it. Every run of the playbook starts by downloading it with `gh`, as
the account `gh` is logged in with on the machine that runs the playbook, to
`~/.cache/preview-infra/config` (outside the clone). If that fails, or the
configuration is not the [version](#versions) this clone needs, the run stops
before it changes anything, also with `--check` and `--limit`.

One file per group of `inventory/hosts.yml`, at the top of the repository:

| File | Settings |
|---|---|
| `all.yml` (required) | `local_schema`, `domain`, the preview zones, anything shared |
| `preview.yml` | the preview host: `coolify_*`, `github_runner*`, `preview_notice_*` |
| `ci.yml` | ci-1: `ci_host_*`, `ci_previews_*` |
| `web.yml` | web-1: `web_host_*`, `rahvo_backup_*` |
| `ci_2.yml` | ci-2: `ci_2_*` |

The files only keep the settings tidy: every file is read for every host, so a
setting is in one file only (the run stops if it is in two). They win over
`group_vars/all/defaults.yml`, and `-e` wins over them.

**Who can push to that repository can run commands on this machine**, as with
this one: Ansible evaluates the templates in it. Keep it yours alone.

### Create the repository

Once, from the clone, with `gh auth login` done:

1. **Move the old file out of the clone**, if you have one (a new setup starts
   from `local.example.yml` instead):

   ```bash
   mv group_vars/all/local.yml ~/local.yml.old
   ```

2. **Write the first files from it.** This splits it by group, keeps your
   comments and adds `local_schema`. It stops, naming the setting, if a secret
   is written out: move that one to 1Password
   ([below](#secrets-in-the-configuration)) and run it again.

   ```bash
   python3 roles/local_config/files/local-config split ~/local.yml.old ~/preview-config
   ```

3. **Read the files**, then push them to a new private repository:

   ```bash
   git -C ~/preview-config init -b main
   git -C ~/preview-config add .
   git -C ~/preview-config commit -m "First configuration"
   gh repo create <owner>/<config-repo> --private --source ~/preview-config --push
   ```

4. **Tell the clone its name.** This is the only thing left in `local.yml`,
   which git ignores (or set `PREVIEW_INFRA_CONFIG_REPO` in the environment):

   ```bash
   echo 'local_config_repo: <owner>/<config-repo>' > group_vars/all/local.yml
   ```

5. **Check it**, with no host involved:

   ```bash
   ansible-playbook local_config.yml
   ```

   It ends with `<owner>/<config-repo> at <commit> (all.yml, ...; local_schema 1)`.
   Once `ansible-playbook site.yml -K --check --diff` shows no change you
   didn't expect, delete `~/local.yml.old` and any copy of it in 1Password.

### Secrets in the configuration

None, not even in a private repository: only where to find them. Either the
environment (the variables in [Step 2](#step-2--your-settings-and-secrets)) or
1Password, with a reference or a lookup:

```yaml
cloudflare_api_token_ref: op://<vault>/<item>/credential
ci_host_ntfy_topic: "{{ lookup('community.general.onepassword', '<item>', field='credential', vault='<vault>') }}"
```

The run stops if a setting named like a secret (`*_token`, `*_password`,
`*_secret`, an ntfy topic...) has its value written out, or if a value looks
like a known token or private key. That catches slips, not everything.

### A pull request that needs a setting

A pull request here never ends with "put this in your configuration". When it
needs a setting to do its work, its author opens **two pull requests**:

1. **Here:** the change, with `local_schema_required` in
   `group_vars/all/defaults.yml` one higher than on `main`, the same number in
   `local.example.yml`, and a row in [Versions](#versions). It shows the
   setting with example values only.
2. **In the configuration repository:** the setting, ready, in its group's
   file, and `local_schema` with the same number. Its description links the
   pull request here. This one only says that there is a configuration pull
   request: the repository's name and your values stay out of it.

You merge both, in any order, `git pull` and run the playbook. With only one of
them merged, the run stops and says which one is missing. If two such pull
requests are open, the second to merge has to raise the number again, on both
sides.

To try a configuration before merging it, clone its branch and run with
`-e local_config=<folder> --check --diff`. A setting with a default that
already works needs none of this.

### Versions

| `local_schema` | What the configuration needs |
|---|---|
| 1 | The first version: the settings of the old `local.yml`, as they were. |
| 2 | `rahvo.app` in `preview_zones`, tailnet-only: Rahvo's previews at `pr-<n>.rahvo.app` and its main at `main.rahvo.app` ([Tailnet-only zones](#tailnet-only-zones)). |

### Without GitHub

`-e local_config=<path>` uses a file, or a folder with the files above, and
downloads nothing: for a test, or with no network. The last download works too:

```bash
ansible-playbook site.yml -K -e local_config=~/.cache/preview-infra/config
```

It needs the same `local_schema`. Secrets written out are accepted there: the
file is yours and not in git.

## More zones and apps

Previews can live in other zones too, for example one domain per project.
Each extra zone gets the same tunnel route and wildcard DNS as `domain`, plus
a **Cloudflare Access** application on its whole wildcard: every hostname
there asks for a login first, and only the e-mails listed get in. That is
not optional. An app with a first-run screen (whoever opens it first becomes
its owner) must never be open to the internet, not even for a minute.

The zone's previews are one level deep, `pr-12.example.dev`: the free
certificate covers `*.example.dev` but not `*.preview.example.dev` (that
needs Cloudflare's paid Advanced Certificate Manager). The apex
`example.dev` is not matched by the wildcard and stays free for a project
site. A `www` or other public name later needs its own DNS record and its
own Access application with a *Bypass* policy, which wins over the wildcard
because it is more specific.

**Once per Cloudflare account**, before the first extra zone:

1. Cloudflare dashboard → Zero Trust. If it asks, create the organization
   (any team name) on the Free plan.
2. Zero Trust → Settings → Authentication → Login methods: *One-time PIN*
   must be listed (it is by default). Access mails a code to the address
   that tries to log in, and only the listed addresses get one that works.
3. Give the API token the extra permissions from
   [Step 2](#step-2--your-settings-and-secrets).

**Per zone:** add the domain to Cloudflare (same account as `domain`), turn on
SSL/TLS → Edge Certificates → *Always Use HTTPS*, and list it in your
configuration:

```yaml
preview_access_emails: [you@example.com]
preview_zones:
  - zone: example.dev
```

`access_emails` on a zone overrides `preview_access_emails` for it. A name
there outside the wildcard's previews, served by an app here (`main.example.dev`
once the previews move to [ci-1](#previews-on-ci-1)), can go in
`production_hostnames`: it gets its own route and record in that zone, behind
the same Access login. Rerun
the playbook. It creates the Access application before the DNS record, and
fails at the end if `https://preview-infra-check.example.dev` does not answer
with the Access login. Traefik on this host then checks the Access token
too, so a local process can't skip the login either (see
[Security](#security)); the run fails if
`curl -H 'Host: preview-infra-check.example.dev' http://127.0.0.1/` is not
refused with 403.

**Per app:** an entry of `coolify_apps`, as in
[Step 4](#step-4--connect-github-and-a-project), with the zone it lives on.
The playbook creates the application, or corrects the one already in
Coolify, like any other. Every domain of an entry must be routed here (the
wildcard of `domain` or of a zone, or `production_hostnames`), or the run
stops before it changes anything. The values come from the app's
`Dockerfile`:

```yaml
coolify_apps:
  - repo: you/myapp
    name: myapp                       # optional: picks one of several apps of the repo
    project: MyApp
    zone: example.dev                 # `domain` (the default) or one of preview_zones
    preview_name: ""                  # previews at pr-<n>.example.dev
    port: 8740                        # the port the image listens on (EXPOSE)
    healthcheck_path: /health         # optional: GET, 200 when ready
    data_path: /data                  # optional: where the image keeps its data
```

- **Domains.** Left out, production is at `main-<preview_name>.<zone>`:
  `main.example.dev` here, behind Access too. Previews are at
  `pr-<n>-<preview_name>.<zone>`, or `pr-<n>.<zone>` with `preview_name: ""`.
  With several apps on one zone, give each its own `preview_name`.
- **Health check** (with `healthcheck_path`): on, with that path and `port`.
  Coolify runs it inside the container with `curl` or `wget`; an image
  without either needs its own `HEALTHCHECK` instead, and no
  `healthcheck_path`.
- **Persistent storage** (with `data_path`): a volume mounted there. Coolify
  gives each preview its own `<volume>-pr-<n>`, empty at the start, and
  deletes it with the preview. An image that declares `VOLUME` needs this
  mount: without it, every deploy leaves an anonymous volume behind that
  nothing removes. A volume is only ever added: one at a path no longer
  listed keeps its data until you delete it in Coolify.
- **On GitHub** → Settings → Applications → your Coolify GitHub App →
  *Configure*, add the repository to *Repository access*.
- **Environment variables:** add nothing that grants access elsewhere (a
  GitHub token, a runner address), in either list. Previews start empty.
  What the app needs goes in `preview_env` / `production_env`
  ([Environment variables](#environment-variables)).

Open a PR: the GitHub App comments on it with the preview link, and updates
the comment on every push.

### Plan the applications

Before the first run over applications already in Coolify (moving from the
old `preview_apps` list, or apps made by hand), see what a run would change:

```bash
ansible-playbook apps_plan.yml
```

It runs the same checks as `site.yml`, then reads each application through
Coolify's API and prints one line for it, sending nothing:

```text
you/site: no change
myapp: a run sends PATCH {"preview_url_template": "pr-{{pr_id}}.example.dev"}; now {"preview_url_template": "pr-{{pr_id}}-preview.example.dev"}
you/myapp: a run adds a volume at /data
you/new: not in Coolify; a run creates it in project New (production) with {...}, its environment variables, then deploys it
```

plus the names of the environment variables a run would create, update or
delete (never their values). A PATCH that changes the domains, the port, the
build or the image's tag redeploys the app (`"instant_deploy": true`); the
others take effect on its next deployment. When every line is what you want,
run the playbook. `preview_apps` in your configuration stops both: each of its
entries becomes one of `coolify_apps` (`repository` is `repo`, and it needs
the `project` its application is in).

### Tailnet-only zones

A zone of `preview_zones` with `tailnet: true` is served on your tailnet only.
Its names get grey (DNS only) `A` records with a tailnet address (`100.x`),
so anyone can look them up but only devices on your tailnet reach them, and
nothing on it goes through a Cloudflare tunnel or Access:

```yaml
preview_zones:
  - zone: example.dev
    tailnet: true
```

| On the zone | Record | Served by |
|---|---|---|
| `coolify_dashboard_hostname`, `production_hostnames` there | `A` → preview host's tailnet address | the preview host's Traefik |
| `*.<zone>` (PR previews), on the preview host | `A` → preview host's tailnet address | the preview host's Traefik |
| `*.<zone>` (PR previews), with the zone in `ci_previews_zones` | `A` → `ci-1`'s tailnet address | `ci-1`'s Traefik |

On each host, Tailscale Serve forwards TCP 443 of the tailnet address to
Traefik on 127.0.0.1:443, and Traefik gets its Let's Encrypt certificates
through Cloudflare DNS-01, since Let's Encrypt can't reach it for the HTTP
challenge. On `ci-1`, one wildcard certificate per zone (`<zone>` and
`*.<zone>`) covers every PR preview. In Coolify, the apps there use
`https://` domains (the run prints them). `preview-access` lets these hosts
through with no Access token, and refuses (403) a request for one of them
that came through Cloudflare, which carries `Cf-Connecting-Ip`: these names
are served from the tailnet only.

**Tunnel and Access, or tailnet only?** Per zone, not per name:

- **Tailnet only** when every person who opens the previews is on your
  tailnet: your own projects, a team that shares the tailnet. Nothing is on
  the internet and there is no login to get past. Who reaches what is up to
  the [Tailscale ACL](#tailscale-acl).
- **Tunnel and Access** (no `tailnet`) when someone outside the tailnet must
  open a preview: a client, a reviewer with only a browser. Access asks for
  their e-mail first.
- `domain` itself always keeps the tunnel: GitHub's webhooks reach Coolify
  through it.

**The Cloudflare tokens for DNS-01.** One per host, in a file you put there
yourself; the playbook checks the file exists and is not empty, stops with
a message if not, and never reads it (Traefik gets it mounted read-only).
Create each one in Cloudflare → My Profile → API Tokens → Custom token, with
*Zone → DNS → Edit* and *Zone → Zone → Read*, limited to the tailnet-only
zones that host serves. Then, on the host:

```bash
sudo install -d -m 0700 /etc/preview-infra
sudo sh -c 'umask 077; cat > /etc/preview-infra/cloudflare-dns-token'   # paste the token, Enter, Ctrl-D
```

| Host | Setting | Default path | Needed with |
|---|---|---|---|
| preview host | `coolify_dns_token_file` | `/etc/preview-infra/cloudflare-dns-token` | `coolify_dashboard: tailscale` |
| `ci-1` | `ci_previews_dns_token_file` | `/etc/preview-infra/cloudflare-dns-token` | a tailnet-only zone in `ci_previews_zones` |

Traefik reads the token through `CF_DNS_API_TOKEN_FILE`; a
`CF_DNS_API_TOKEN` written into Coolify's proxy configuration by hand is
removed. The HTTP challenge is removed too, `httpchallenge.entrypoint`
included (in Traefik 3, that line alone turns it back on).

**Several tailnet-only zones** on one host share its token file: Traefik
has one DNS-01 token. Give that token every zone, in Cloudflare → My Profile →
API Tokens → the token → *Edit* → *Zone Resources* (its value does not
change, so the file stays as it is). Each zone gets its own certificate: a
zone the token can't edit gets none, and the others keep theirs. The
playbook's own token (Step 2) needs the zone too, to write its `*` record.

**A zone shared with web-1.** A tailnet-only zone can also be
`web_host_zone`: Rahvo's PR previews at `pr-<n>.rahvo.app` and its main at
`main.rahvo.app`, on the tailnet, while `https://rahvo.app` stays on
[web-1](#web-host-web-1), on the internet behind Access:

```yaml
preview_zones:
  - zone: rahvo.app
    tailnet: true
```

| Name | Record | Written by | Served by |
|---|---|---|---|
| `rahvo.app`, and any other of `web_host_hostnames` | proxied `CNAME` → web-1's tunnel | web-1's play | web-1, behind Access |
| `*.rahvo.app` (`pr-<n>.rahvo.app`, `main.rahvo.app`) | grey `A` → the preview host's tailnet address | the preview host's play | the preview host's Traefik |

DNS answers a name's own record before the wildcard, so the wildcard never
touches production, and the playbook writes only `*.rahvo.app` there (and
the DNS-01 challenge's `_acme-challenge` TXT, which Traefik removes). The
previews stay one level deep, `pr-<n>.rahvo.app`, not under a sub-level
like `*.preview.rahvo.app`: every tailnet-only zone works that way, one
wildcard and one certificate per Cloudflare zone, and a sub-level would only
make the names longer. The run stops if one of `web_host_hostnames` is a PR
preview's name or the dashboard's, or if an app other than web-1's has one
of them as its domain (`main.rahvo.app` there, for one). In Coolify, the app
that builds Rahvo's branches gets *Preview URL Template*
`pr-{{pr_id}}.rahvo.app` and the domain `https://main.rahvo.app`
(with a `coolify_apps` entry, `zone: rahvo.app` and `preview_name: ""` set
both).

**From a zone behind Access to tailnet only:** add `tailnet: true` and rerun.
The zone's records become grey `A` records; its Access application stays in
Zero Trust until you delete it there (Access → Applications →
`preview-infra: <zone> previews`). Its apps' domains in Coolify change to
`https://` (printed at the end of the run).

## Environment variables

Any entry of `coolify_apps` can set environment variables, which the
playbook writes through Coolify's API on every run:

```yaml
coolify_apps:
  - repo: you/myapp
    # ...
    preview_env:                      # only in PR deployments (is_preview: true)
      MYAPP_PREVIEW: "1"
      MYAPP_PREVIEW_CODE: "{{ lookup('community.general.onepassword', 'MyApp preview code', field='credential', vault='Ansible') }}"
    production_env: {}                # only in production (is_preview: false)
```

- **Secrets from 1Password.** Create a
  [service account](https://developer.1password.com/docs/service-accounts/)
  with read access to the vault, and export its token before the run:
  `export OP_SERVICE_ACCOUNT_TOKEN=ops_...`. The lookup uses the `op` CLI, and
  with a service account it needs `vault`. Values live only in 1Password and
  Coolify: never in the repo, and no task prints them, not even with `--diff`
  or `-v`.
- **Previews and production stay apart.** Coolify keeps one list for each, and
  a deployment reads only its own. A `production_env` variable is not copied
  to previews.
- **Only the playbook's own.** Each variable it creates has the comment
  *Managed by preview-infra …* (`coolify_env_comment`). Taken out of the list,
  it is deleted on the next run. A variable made by hand in Coolify is never
  changed or deleted; a listed key that one already uses stops the run, so
  delete it in Coolify or pick another name.
- **As written, at runtime.** Values are literal (no `$VAR` expansion) and
  are not build arguments, which could end up in the image. Coolify applies a
  change on the app's next deployment: push to the PR, or redeploy `main`.

To compare the values, the run mints a second short-lived token that can read
Coolify's secrets, only when some app sets variables. Only the tasks that set
them use it, all hidden from the output, and it is deleted with the other one.

## Deploy on release

An app can run the image its release workflow publishes instead of building
`main` on this host: nothing is built here, production changes only on a
release, and a rollback is a version change. Its PR previews keep building
the branch, from a second entry.

In your [local configuration](#local-configuration):

```yaml
coolify_apps:
  # The PR previews, built from the branch as before. Never deployed itself.
  # First, so it gives up its domains before the image app takes them.
  - repo: you/app
    name: app-previews
    project: App
    domains: []
    auto_deploy: false
    previews: true
    preview_name: app
    port: 8080
  # Production: the published image, deployed only when asked.
  - repo: you/app
    name: app
    project: App
    image: ghcr.io/you/app
    image_tag: latest        # or a version, to pin it
    domains: ["app.{{ domain }}"]
    port: 8080

# A private image: a GitHub token with only read:packages. Root on this host
# logs in with it (the token on stdin, never on a command line or in the
# output), and Coolify pulls with that login.
coolify_registry_username: you
coolify_registry_token: "{{ lookup('community.general.onepassword', 'GHCR read', field='credential', vault='Ansible') }}"
```

An entry with `image` needs a `name` (the app is found by it), an image
without a tag, and neither `auto_deploy` nor `previews`. The first run creates
the app and deploys it once; later runs redeploy it only when `image` or
`image_tag` changes. The run prints the app's `DEPLOY_WEBHOOK_URL`.

**The release workflow's deploy call.** With an image app, the tunnel also
serves `https://coolify.<domain>/api/v1/deploy`, that path alone, and
Coolify's API stays on (the run turns it off again once no app runs an
image). Every call needs a Coolify API token, so make one for the release:

1. In Coolify, *Keys & Tokens* → *API tokens*, create a token with only the
   `deploy` permission. Not named `preview-infra`: the playbook deletes that
   one at the end of every run.
2. In the app's repository, *Settings* → *Secrets and variables* →
   *Actions*, add `DEPLOY_WEBHOOK_URL` (the URL the run printed,
   `https://coolify.<domain>/api/v1/deploy?uuid=<uuid>&force=false`) and
   `DEPLOY_WEBHOOK_TOKEN` (the token).
3. After pushing the image, the workflow calls
   `curl -fsS -H "Authorization: Bearer $DEPLOY_WEBHOOK_TOKEN" "$DEPLOY_WEBHOOK_URL"`.

Neither value goes in this repository. To revoke the token, delete it in
Coolify and the secret in the repository.

**Moving from an app that builds the branch.** The image app is a new
Coolify application (one that builds can't be turned into one), so:

1. Give the old app the name and settings of the previews entry above
   (rename it in Coolify, or use its current name as that entry's `name`),
   and the image entry a name no other app has. A name already used by an
   app that builds stops the run.
2. If the app keeps data (a volume, such as one at `/data`), stop the old
   app first, then, in the new app's *Persistent Storage*, add a volume with
   the old one's name and mount path, so it finds the same data.
3. Run the playbook. The domains move from the old app to the new one.

**Rollback.** Set `image_tag` to the version to go back to (`0.1.1`, say) and
run the playbook: it redeploys that version. A release then redeploys the
pinned tag too, so set `image_tag: latest` again once the fix is out.

**Back to building the branch.** Remove `image` and `image_tag` from the
entry, give the domains back to the entry that builds (with
`auto_deploy: true`), run the playbook, and delete the image app in Coolify.
Without an image app the tunnel drops the deploy path and the run turns
the API off again if it was off; delete the deploy token and the
repository's secrets too.

## Pull requests

Every PR fills in `.github/pull_request_template.md`. Its *How to test* section
must give the preview link (or the command to run locally, when there is no
preview), numbered steps with the exact URL or command and the expected result,
and the regressions to check. Any change to sshd, ufw, DNS or the Cloudflare
tunnel is ticked in the risk checklist and explained. Infra PRs are never run
for real: the checks are `ansible-playbook site.yml --syntax-check` and
`ansible-playbook tests/tunnel_routes.yml`, which renders the tunnel routes and
DNS names offline and fails if production's would change, and
`python3 tests/coolify_env.py`, which runs the `coolify_apps` role against a
fake Coolify API and checks the environment variables, the apps that run an
image and the registry login.
`python3 tests/check_mode.py` checks that every `uri` task that only reads
(no `method`, or `GET`) also runs in check mode (`check_mode: false`), so
`--check --diff` works, and that a `command`/`shell` task runs there only with
a `# read-only: <why>` comment right above it: `changed_when: false` says how
a task is reported, not that it changes nothing.
`ansible-playbook tests/coolify_build_limit.yml` checks the build limit task
against a stand-in for `docker`.
`ansible-playbook tests/github_runner_settings.yml` checks the runner instance
names, labels, slices, images and defaults, with and without `github_runners`, and `python3 tests/github_runner_job.py` runs
`github-runner-job` against a fake GitHub API.
`ansible-playbook tests/ci_host_settings.yml` checks the remote hosts' files,
`ci-2`'s Alpine branch included, and `python3 tests/battery_guard.py` when
the battery guard stops the runners and warns.
`ansible-playbook tests/ci_previews_settings.yml` checks the routes, hosts and
Traefik file of the previews on `ci-1`, `ansible-playbook
tests/ci_previews_coolify.yml` that their Coolify settings go to `ci-1`'s
server, and `python3 tests/preview_limit.py` which previews `preview-limit`
stops. `python3 tests/preview_bots.py` checks which previews `preview-bots`
stops, against stand-ins for Coolify and GitHub. `python3
tests/preview_apply.py` checks that `preview-apply` applies nothing without a
plan and a run of the same commit. `ansible-playbook tests/proxy_dns01.yml` checks Traefik's DNS-01
settings against a stand-in for `docker`, and `ansible-playbook
tests/proxy_dns01_check.yml --check` that check mode reads the compose file
and calls nothing. The *Checks* workflow
(`.github/workflows/checks.yml`) runs them all on every pull request, on
GitHub's runners.

## Build load

Builds are the heaviest thing on the host: one can take every CPU. Two settings
keep them in check.

**One build at a time.** `coolify_concurrent_builds` (default `1`) is the
number of builds Coolify runs at once on this host, previews and production
together. The others wait in its queue. It is Coolify's *Servers → your server
→ Advanced → Concurrent Builds*, and each run of the playbook sets it back to
this value, so change it in your configuration, not in the dashboard.
Deployments wait longer when several are queued, and past *Deployment Queue
Limit* (25 by default) Coolify refuses new ones.

**Previews on demand.** With `previews: false` on an entry of `coolify_apps`,
pushes and new PRs no longer build a preview. Production keeps following
`auto_deploy`.

```yaml
coolify_apps:
  - repo: you/myapp
    previews: false
    # ...
```

The same switch in the dashboard, for an app you don't list or to try it first:
the application → *Advanced* → turn off *Preview Deployments*. If your
configuration sets `previews`, the next run puts that value back.

To get a preview of a PR:

1. Open the application → *Preview Deployments*.
2. *Load Pull Requests* (needs a GitHub App source), then *Configure* on the PR.
3. *Deploy*. The address follows the *Preview URL Template*, as before.

After that:

- A new push does not update the preview: press *Redeploy* on it.
- Closing or merging the PR still removes the preview.
- The preview's address is listed on that page.

### Bot pull requests

Dependabot's PRs get no preview of their own: nobody opens them in a browser.
Coolify can't tell them apart (its webhook deploys every PR of the
repository, whoever opened it, and ignores labels and comments), so the
`preview_cleanup` role installs `preview-bots` on the preview host. Every
minute it asks Coolify for the previews that run, here and on `ci-1`, asks
GitHub (with Coolify's GitHub App, no other token) who opened each PR, and
stops the previews of PRs opened by `dependabot[bot]` that don't have the
`preview` label. Coolify still builds them; they run for a minute at most.

**To get the preview of one of those PRs:**

1. On GitHub, add the label `preview` to the PR (create it the first time:
   *Labels → New label*, `preview`).
2. In Coolify: the application → *Preview Deployments* → *Redeploy* on that PR
   (or wait for the next push to it).
3. The preview starts and stays up: `preview-bots` leaves a PR with the label
   alone. Removing the label stops it again within a minute.

```yaml
preview_bots_authors: ["dependabot[bot]", "renovate[bot]"]  # [] : every PR keeps its preview
preview_bots_label: preview
```

`journalctl -u preview-bots` lists what it stopped, and a run that couldn't ask
GitHub or Coolify fails (`systemctl status preview-bots`) without stopping the
previews it couldn't check. A stopped preview stays listed in Coolify until
the PR closes, as before.

## Security

- **Pull requests from forks run code on your machine.** On a public
  repository, anyone can open a PR. Make sure Coolify does not deploy PRs from
  forks automatically (check the preview settings for your Coolify version), or
  keep previews limited to repositories where only you open PRs.
- **The dashboard is not on the internet.** Coolify runs as root on the host,
  and its login page has had serious vulnerabilities. With
  `coolify_dashboard: tailscale` only your tailnet reaches it; the tunnel
  serves `coolify.<domain>/webhooks/` alone, and GitHub signs every webhook.
  With `public`, consider Cloudflare Access in front of it, leaving
  `/webhooks/*` outside the policy. An app that runs an image adds
  `/api/v1/deploy` to the tunnel ([Deploy on release](#deploy-on-release)),
  which needs a Coolify token with the `deploy` permission.
- **PR code can run elsewhere.** With [Previews on ci-1](#previews-on-ci-1),
  Coolify builds and runs the PR previews of those apps on `ci-1`, each app
  on a network that reaches only the internet; this host keeps the webhooks
  and production. What stays open there is listed in that section.
- **Previews on more zones are behind Cloudflare Access, or on the tailnet
  only.** The playbook will not route a zone in `preview_zones` without an
  e-mail to allow, and checks after every run that the zone asks for the
  login. A [tailnet-only zone](#tailnet-only-zones) has no route: only your
  tailnet reaches it, as the [Tailscale ACL](#tailscale-acl) allows, and
  Traefik refuses its names on a request that came through Cloudflare.
  Previews on `domain` stay public, as before.
- **Traefik checks the Access token too, not only Cloudflare.** Traefik
  listens on 127.0.0.1:80 and routes by `Host` header, so without a check of
  its own any process on the preview host, agent workers included, would skip
  the login with `curl -H 'Host: main.example.dev' http://127.0.0.1/`, and
  could do an app's first run (and become its owner) before you do. The
  preview_access role puts a forward-auth service, `preview-access`, in front
  of every route of Coolify's Traefik: a request to a host on one of
  `preview_zones` passes only with the `Cf-Access-Jwt-Assertion` header that
  Cloudflare adds after the login, signed by your team's Access keys, for that
  zone's Access application, and not expired. Anything else gets 403. Hosts on
  `domain` pass untouched. The middleware goes on Traefik's entrypoints, in
  Coolify's proxy configuration (Coolify rewrites the labels of its routers on
  every deploy), so it covers every preview Coolify creates. Two things follow:
  - while `preview-access` is down, Traefik answers 500 to **every** request,
    `domain` and production included. It restarts with Docker; check it with
    `docker ps --filter name=preview-access` and
    `docker logs preview-access` (it logs each refused request).
  - if you reset the proxy configuration in Coolify, the check is gone until
    the next run of the playbook, which puts it back and fails if
    `curl -H 'Host: preview-infra-check.<zone>' http://127.0.0.1/` is not
    refused.
- **Coolify's ports are bound to 127.0.0.1.** Docker's published ports bypass
  ufw, so by default the dashboard (8000, 6001, 6002) and Traefik (80, 443)
  answer to the whole LAN, Traefik even for the dashboard's hostname. The
  playbook rebinds them to loopback with `docker-compose.custom.yml`, which
  Coolify's upgrades keep, and through Coolify's proxy configuration.
- **Coolify is root on the host.** It manages the machine over SSH as root
  from its Docker network (`coolify`). On hosts that refuse root logins or
  firewall port 22 (Omarchy), the playbook adds one exception: a
  `Match Address <coolify subnet>` block at the end of `/etc/ssh/sshd_config`
  with `PermitRootLogin prohibit-password`, and a ufw rule for port 22 from
  that subnet only. Every other source keeps the host's own SSH rules.

## Tailscale ACL

The hosts are tagged, and the tailnet policy decides what reaches what. The
playbook doesn't change the policy; set it by hand in the admin console →
[Access controls](https://login.tailscale.com/admin/acls).

| Tag | Host |
|---|---|
| `tag:coolify` | the preview host (Coolify, the playbook runs here) |
| `tag:web` | the web host |
| `tag:ci` | `ci-1` |

What the setup uses on the tailnet:

| From | To | For |
|---|---|---|
| your own devices | preview host :443 | the dashboard, previews of tailnet-only zones kept there |
| your own devices | `ci-1` :443 | PR previews of tailnet-only zones on `ci-1` |
| your own devices | any host :22 | SSH |
| `tag:coolify` | `tag:ci` :22 | Coolify manages `ci-1` over SSH; the playbook reaches `ci-1` the same way |
| `tag:coolify` | `tag:web` :22 | Coolify manages the web host (`web-1`) over SSH; the playbook reaches it the same way |

Nothing else: no host reaches your devices or another host, and nothing
here needs it. Let's Encrypt, Cloudflare's API and the tunnels go over the
internet, not the tailnet. The policy:

```json
{
  "tagOwners": {
    "tag:coolify": ["autogroup:admin"],
    "tag:web":     ["autogroup:admin"],
    "tag:ci":      ["autogroup:admin"]
  },
  "acls": [
    {"action": "accept", "src": ["autogroup:member"], "dst": ["*:*"]},
    {"action": "accept", "src": ["tag:coolify"], "dst": ["tag:web:22", "tag:ci:22"]}
  ]
}
```

Tag each host once, from the host: `sudo tailscale up --advertise-tags=tag:ci`
(`tag:coolify`, `tag:web` on the others), or in the admin console →
Machines → *Edit ACL tags*. A tagged host loses its owner's access rights:
only the rules above apply to it.

**Coolify Sentinel on another server** (its metrics in the dashboard) sends
them from that server to Coolify at `https://<coolify_dashboard_hostname>`,
on the preview host's tailnet address. That is traffic from a server to
another, which the policy above refuses: Sentinel's reports fail there, and
nothing else does. To have them, add the rule for that server's tag:

```json
{"action": "accept", "src": ["tag:ci"], "dst": ["tag:coolify:443"]}
```

## Cleanup

Every preview build leaves an image of about the size of the app image (560 MB
for this site). Coolify removes the preview container when the PR closes, but
not its image. The `preview_cleanup` role installs `coolify-prune-images`, run
daily by a systemd timer (`systemctl list-timers coolify-prune-images.timer`):

- removes every preview image (`<app uuid>:pr-*`) that no container uses;
- keeps the newest `preview_cleanup_images_to_keep` images of each application
  for rollback, plus the one running, and removes older ones;
- trims the BuildKit cache down to `preview_cleanup_build_cache_max` (10 GB),
  least recently used first;
- never touches images that do not belong to a Coolify application.

Coolify has its own daily cleanup, and it is broader: it removes **every**
unused image on the host that is not Coolify's, and the whole build cache. On a
machine that also does other work, that wipes your own images every night. So
with `preview_host_dedicated: false` (the default) the playbook turns Coolify's
forced run off and raises its disk threshold to 95%: Coolify then cleans only
when the disk is nearly full. On a dedicated host, set
`preview_host_dedicated: true` and Coolify's defaults stay.

Run it now with `sudo systemctl start coolify-prune-images` and check what it
removed with `journalctl -u coolify-prune-images`.

The script works per Coolify application, not per domain, so previews on
every zone are covered. With [Previews on ci-1](#previews-on-ci-1) it runs on
`ci-1` too, where those previews are built. A preview's volume (`<volume>-pr-<n>`) is deleted by
Coolify itself when the PR closes; `docker volume ls --filter name=-pr-`
lists those still there.

## Pending changes notice

A merge here changes nothing on the preview host until the playbook runs
there. The `preview_notice` role tells you when that is due: every
`preview_notice_interval` (10 min), `preview-notice.timer` fetches `main` and,
once per commit of `main` with something to apply, posts to ntfy
(`preview_notice_ntfy_topic`, by default `ci_host_ntfy_topic`):

- how many commits of `main` this host has not applied, and the SHA;
- the areas they touch (a role's name, `site.yml`, `group_vars`...), and a
  link to the comparison on GitHub;
- whether `local_schema_required` changed (a migration, high priority): the
  [configuration pull request](#a-pull-request-that-needs-a-setting) must be
  merged before the playbook runs.

It stays silent when the new commits only touch `README.md`, `LICENSE`,
`AGENTS.md`, `local.example.yml`, `tests/` or `.github/`, and alerts once,
with no request, when `main`'s history was rewritten (a force-push). The
pending changes start at the commit the last run of the playbook came from,
which the run writes to `/var/lib/preview-infra/applied` at its end; until
then, at the first commit the notice saw.

**Nothing from the repository runs.** The timer's service runs as its own
system user, `preview-notice`, with no shell, no sudo and no capability. It
fetches `main` over HTTPS with no credential (`preview_notice_repo_url`, by
default this clone's `origin`) into a bare repository in
`/var/lib/preview-notice`: no checkout, no hook, no protocol but HTTPS. It only
reads the history: the files changed, the commit count and the
`local_schema_required` line, as text.

**With the broker** (agent-runner's passkey approvals): set
`preview_notice_plan_request` to the command that asks it for
`preview.apply.plan`, with `{sha}` where the commit goes, and
`preview_notice_groups` to the group of its socket, if it needs one. The
notice then makes that request once per commit, before it posts, and says
whether it worked; a failed request is retried on the next run, without a
second notice. The broker's policy knows this user as `preview-notice`.

```yaml
preview_notice_plan_request: [<request command>, preview.apply.plan, --sha, "{sha}"]
preview_notice_groups: [<broker socket group>]
```

Check it with `systemctl list-timers preview-notice.timer` and
`journalctl -u preview-notice`; run it now with
`sudo systemctl start preview-notice`. `preview_notice_enabled: false` takes
it down.

## Apply from your phone

`preview-apply/preview-apply` applies a commit of `main` to the preview host in
two steps you approve one by one, with no SSH: the approvals broker
(agent-runner) runs it as root after your passkey. By hand it works the same:

```bash
sudo preview-apply plan <sha>          # --check --diff; prints the plan's hash
sudo preview-apply run <sha> <plan>    # applies that plan
sudo preview-apply clear               # after a failed run
```

**`plan`** clones `main` again over HTTPS into a folder of root's and checks the
commit out. It refuses, before Ansible starts, a commit that is not on `main`,
one that is not ahead of the last applied (`/var/lib/preview-infra/applied`),
and one that needs another `local_schema`. Then it runs
`ansible-playbook site.yml --check --diff --limit preview` and answers with the
plan's hash and flags. **The check already runs code of the repository as
root** (reads with `check_mode: false`, lookups), which is why it has an
approval of its own.

**`run`** takes only the last plan, once: the same commit, hash and
`local.yml`, less than 2 hours old, with nothing else applied since. A commit
is recorded as applied only when the playbook ends well.

| Flag | Meaning |
|---|---|
| `toca-sshd` | sshd, its files or root's keys: **`run` refuses it** |
| `toca-rede` | ufw, nftables, cloudflared, the tunnel or Tailscale: **`run` refuses it** |
| `migracao` | `local_schema_required` changed |

The first two could cut your own access: apply those by hand
([Step 3](#step-3--run-the-playbook)), near the machine. They come from the
commit (the files it changes, and changed lines with the 3 around them, comments
left out) and from what the check would change. A commit for `ci-1`'s sshd gets
the flag too, although this only applies the preview host: `ci-1` needs a run by
hand anyway.

**`changed=0` does not mean safe.** The check does not see Coolify's
applications and their variables, writes to the Cloudflare API, or commands
only a real run makes. Every plan says so.

**A failure stops everything.** `/var/lib/preview-apply/HALTED` is written before
the playbook starts and removed only after it succeeds, so a failed task, a kill
or a reboot halfway all leave it there: no plan and no run until `clear`, and no
retry. Handlers already notified did not run by then (Ansible's default), so a
service may still have its old settings; the notice says so and names the task.
A failed *check* applied nothing, so it halts nothing: there is just no plan.

**To go back**, merge a revert and approve it the same way. There is no
automatic rollback: applying the previous version doesn't remove what it doesn't
know about (new files, DNS records, routes, Access applications).

**What leaves the machine** (ntfy, the broker's answer, which agents can read)
is task names, counts, flags and the reason of a refusal. The diff may hold
secrets: it stays in `/var/lib/preview-apply/logs`, root only.

### Set it up

Once, on the preview host, from an up-to-date clone. The playbook never installs
or updates `preview-apply`: what decides whether a commit may be applied must
not come from that commit. A plan tells you when its commit has another version;
repeat step 1 then.

1. **The script:**

   ```bash
   sudo install -m 0755 preview-apply/preview-apply /usr/local/sbin/preview-apply
   ```

2. **The repository it trusts**, over HTTPS with no credential. ntfy uses the
   topic of the [notice](#pending-changes-notice), or `ntfy_url` here:

   ```bash
   echo '{"repo_url": "https://github.com/<owner>/preview-infra.git"}' |
     sudo install -D -m 0644 /dev/stdin /etc/preview-infra/apply.json
   ```

3. **Your settings**, in one file of root's: root has no `gh` login to download
   the [configuration repository](#local-configuration). This joins the copy
   the last run by hand downloaded. Repeat it when the configuration changes (a
   plan stops if `local_schema` is behind), and keep a copy in 1Password:

   ```bash
   grep -hvx -- '---' ~/.cache/preview-infra/config/*.yml |
     sudo install -m 0600 /dev/stdin /etc/preview-infra/local.yml
   ```

4. **The 1Password token**, encrypted for this machine: `sudo agent-broker
   op-token set`. systemd hands it to `preview-apply.service`, which gives it to
   the `ansible-playbook` process alone, while it runs.

5. **The collections, for root:**

   ```bash
   sudo ansible-galaxy collection install -r requirements.yml
   ```

6. **The broker's actions**, as links to the script, and their policy
   (`sudoedit /etc/agent-broker/policy.yml`):

   ```bash
   sudo ln -s /usr/local/sbin/preview-apply /usr/local/libexec/agent-broker/actions/preview.apply.plan
   sudo ln -s /usr/local/sbin/preview-apply /usr/local/libexec/agent-broker/actions/preview.apply.run
   ```

   ```yaml
   preview.apply.plan:
     who: [chief, preview-notice]
     approval: passkey+codigo
     params: {sha: texto}
     target: preview-infra
     summary: Conferir um commit do preview-infra (--check como root)
     timeout: 45m
   preview.apply.run:
     who: [chief]
     approval: passkey+codigo
     params: {sha: texto, plan: texto}
     target: preview-infra
     summary: Aplicar um plano do preview-infra
     timeout: 2h
   ```

The first time, compare the plan's log with a `--check --diff` of your own
before you approve the run. Each plan and run is a systemd service, so a lost
connection doesn't stop it: `journalctl -u preview-apply`.

## GitHub Actions runner (optional)

Private repositories can run their GitHub Actions jobs on this host instead of
using GitHub's minutes. The `github_runner` role is off by default
(`github_runner_enabled: false`). It runs GitHub's own runner image
(`ghcr.io/actions/actions-runner`), **one job per container**:

- `github-runner@<owner>-<repo>-<n>.service`, `github_runner_instances` of
  them per repository. Each runner takes one job at a time. To give a
  repository several runners with labels of their own (a heavy one and a
  light one), see [Several runners per repository](#several-runners-per-repository).
- For every job, `github-runner-job` checks that the repository is private,
  registers a just-in-time runner on GitHub that is valid for that single job,
  and starts it with `docker compose`, next to its own Docker daemon. When the
  job ends it removes both containers, their volumes, the work directory and the
  registration, and systemd starts a fresh runner for the next job.
- Only the tool cache carries over between jobs: `/opt/hostedtoolcache`, where
  `actions/setup-node`, `setup-python` and similar keep downloaded versions.
  It lives in `/var/lib/github-runner/<instance>/tool-cache`, and is emptied
  before a job when it is larger than `github_runner_tool_cache_max_gb`: 5 GB
  with `repo`, and 0 (emptied for every job) with `org`; see
  [Runner security](#runner-security).
- npm, cargo and Playwright caches are dropped with the container. Restore them
  with `actions/cache` or the `cache:` option of the `setup-*` actions, as on
  GitHub's runners.
- The image is a plain Ubuntu with the runner, the Docker CLI and `sudo`. It
  does not have the toolchains that come preinstalled on `ubuntu-latest`: set
  them up with the `setup-*` actions (`actions/setup-node`,
  `dtolnay/rust-toolchain`, ...), and install browsers with
  `npx playwright install --with-deps`. A runner can also use an image with
  toolchains, built on the host:
  [An x86 runner with toolchains](#an-x86-runner-with-toolchains).
- A daily timer (`github-runner-update.timer`) pulls the runner image again,
  so new jobs get GitHub's current runner. GitHub stops sending jobs to
  runners that fall too far behind. The timer also removes the image versions
  it replaced.

### Turn it on

1. **Token.** The runner needs a token to register itself for every job.
   GitHub → Settings → Developer settings → Personal access tokens →
   *Fine-grained tokens* → *Generate new token*:

   | | Scope `repo` (personal account) | Scope `org` |
   |---|---|---|
   | Resource owner | your account | the organization |
   | Repository access | *Only select repositories*: the private ones | none needed |
   | Permission | Repository → **Administration: Read and write** | Organization → **Self-hosted runners: Read and write** |

   GitHub has no narrower permission for repository runners, and
   *Administration* also allows changing the repository's settings. The token
   is kept on the host in `/etc/github-runner/token`, readable by root only.
   Give the playbook the token as `GITHUB_RUNNER_TOKEN`, or keep it in
   1Password and set `github_runner_token_ref: op://<vault>/<item>/credential`.
   Fine-grained tokens expire: when it does, the runners stop with
   `Refused: ... HTTP 401` in the journal; create a new one and rerun.
2. **Settings** in your [local configuration](#local-configuration):

   ```yaml
   github_runner_enabled: true
   github_runner_scope: repo          # or org, with github_runner_org: <org>
   github_runner_repos:
     - your-user/private-repo
   github_runner_instances: 1         # runners per repository
   ```

   Repositories under a personal account can only have repository runners
   (`repo`). With `org`, the runners join the organization's default runner
   group (`github_runner_group_id: 1`), which must not allow public
   repositories.
3. **Run the playbook** (Step 3). It stops if a repository is public, or the
   token cannot read it.
4. **Check.** The repository's Settings → Actions → Runners lists
   `preview-host-<owner>-<repo>-1-<time>` as *Idle*. On the host:
   `systemctl status 'github-runner@*'` and
   `journalctl -u 'github-runner@*' -f`.
5. **Use it** in a workflow of that repository:

   ```yaml
   runs-on: [self-hosted, preview-host]
   ```

   The labels are `github_runner_labels` (`self-hosted`, `linux`, `x64`,
   `preview-host`).

### Turn it off, back to GitHub's runners

1. Change `runs-on` back to `ubuntu-latest` in the workflows. Jobs that ask for
   `self-hosted` wait in the queue while no runner is online.
2. Set `github_runner_enabled: false` (or take a repository out of
   `github_runner_repos`) and rerun the playbook. It stops those runners and
   removes their registrations; a job they are running is cancelled. With
   `github_runner_enabled: false` it also deletes `/etc/github-runner/token`.
3. Revoke the token on GitHub. The other files stay on the host; to remove
   them too:
   `sudo rm -r /etc/github-runner /var/lib/github-runner /usr/local/bin/github-runner-* /etc/systemd/system/github-runner* /etc/systemd/system/github_runner*.slice && sudo systemctl daemon-reload`.

### Limits

Every runner, its Docker daemon and the containers its jobs start run in one
systemd slice, `github_runner.slice`, with limits for all of them together.
That way the jobs cannot take the CPU or memory the previews need:

| Setting | Default | |
|---|---|---|
| `github_runner_cpu_quota` | `200%` | two cores, for all runners together |
| `github_runner_memory_max` | `4G` | past it, the kernel kills processes of a job, not of the previews; no swap |
| `github_runner_tasks_max` | `4096` | processes and threads |
| `github_runner_min_free_disk_gb` | `20` | a runner waits for this much free disk before it takes a job |

Under contention, the runners also get half the CPU and disk weight of
everything else. With `github_runners`, each entry also gets a slice of its own
inside it, with its own limits
([Several runners per repository](#several-runners-per-repository)). Check the
usage with `systemd-cgtop github_runner.slice`. The
limits need Docker's systemd cgroup driver, the default with cgroup v2; the
playbook stops if Docker uses another one.

A single job's disk use has no hard limit. Its files are in
`/var/lib/github-runner/<instance>/work` and in Docker volumes, and are removed
when the job ends.

### An x86 runner with toolchains

For a repository whose CI runs elsewhere (`ci-1`, GitHub's runners) except for
the few jobs that need x86: desktop builds (Tauri, for Linux and Windows) and
Android ones. The laptop gets one runner for that repository, which takes
only the jobs that ask for `ci-x86`, one at a time. In
your [local configuration](#local-configuration):

```yaml
github_runner_enabled: true
github_runner_repos: []              # replaced by the list below
github_runner_cpu_quota: 400%        # shared by all runners: at least the entry's
github_runner_memory_max: 8G
github_runners:
  - repo: your-user/private-repo
    name: x86
    labels: [self-hosted, X64, ci-x86]
    shared_labels: false             # these labels only, no preview-host
    image: ci-x86
    cpu_quota: 400%                  # four threads
    memory_max: 8G
```

Run the playbook with `--limit preview`, then use it in the workflow:

```yaml
runs-on: [self-hosted, X64, ci-x86]
```

- **One runner, its own labels.** Without `shared_labels: false` the runner
  also carries `github_runner_labels`, and a job that still asks for
  `preview-host` would land on it. Repositories that stay on
  `github_runner_repos` have to move to the list too: it replaces that setting
  ([Several runners per repository](#several-runners-per-repository)).
- **The image** is `roles/github_runner/files/images/ci-x86/Dockerfile`, on
  top of GitHub's runner image: Rust stable (with the
  `x86_64-pc-windows-msvc` and `aarch64-linux-android` targets), Node 24,
  Tauri's Linux packages (webkit2gtk and the rest), NSIS, LLVM and cargo-xwin
  for the Windows installer, JDK 21, the Android SDK and NDK, and `gh`.
  Nothing is installed on the host. **Building it accepts the
  [Android SDK licenses](https://developer.android.com/studio/terms)**, so
  read them before you set `image: ci-x86`.
- **Builds of the image.** The first run of the playbook builds it, which
  downloads several GB. The daily `github-runner-update.timer` builds it again
  when GitHub's runner image has changed, and the playbook when the Dockerfile
  has. The image is built by the host's Docker, outside the runners' limits.
  After taking the runner out, remove it with
  `docker image rm localhost/preview-infra/runner-ci-x86:latest`.
- **Limits.** The job runs in a systemd slice with the entry's `cpu_quota` and
  `memory_max`, so a build cannot freeze the laptop. The shared limits still
  apply, and their defaults (`200%`, `4G`) are lower than the values above:
  raise both. The container sees the CPU quota too, so cargo starts four
  compilers, not one per thread of the laptop. If a build is killed for
  memory, lower `cpu_quota` (fewer compilers at once) or raise both memory
  limits.
- **The laptop is not always on.** With it off, asleep or offline, the jobs
  wait in GitHub's queue and start when it is back: the runner is a systemd
  unit and registers again by itself. GitHub cancels a job that has waited
  24 hours; run it again with *Re-run jobs*. Turning the laptop off in the
  middle of a job loses that job, so run it again too. Don't make a `ci-x86`
  job a required check if a PR cannot wait for the laptop.
- **Caches.** Every job starts from the image. Keep cargo's, Gradle's and
  cargo-xwin's downloads with `actions/cache`.

### Runner security

- **Private repositories only.** A pull request from a fork of a public
  repository would run anyone's code on this host. The playbook refuses a
  public repository, and so does `github-runner-job` before every registration.
  A registered runner can wait days for its job, so while it waits or runs,
  `github-runner-job` checks again every
  `github_runner_visibility_check_seconds` (5 minutes). When a repository is
  made public, its runners are stopped within those minutes and removed from
  GitHub, and the units stay stopped (exit code 78) with
  `Refused: ... is not private` in the journal. With `org`, the runner group
  must have *Allow public repositories* turned off, and the same checks apply
  to that setting. **This repository is public and must never use the
  runner.**
- **The tool cache is shared between jobs.** It is the one thing a job leaves
  for the next: a job could replace a `node` or `python` there, and a later
  job of the same runner, one from `main` with secrets for one, would run it.
  With `repo`, only the repository's collaborators run jobs, and they can
  change its workflows anyway, so the cache stays (5 GB) to keep jobs fast.
  With `org`, one runner serves every repository of the organization, and the
  cache would let one repository's jobs reach another's. There the default is
  `github_runner_tool_cache_max_gb: 0`, the strict mode: the cache is emptied
  before every job, and the `setup-*` actions download their tools each time.
  Set 0 with `repo` too to get the strict mode, or a size with `org` if you
  accept the risk.
- On the private repositories, keep *Run workflows from fork pull requests*
  turned off (Settings → Actions → General), as it is by default.
- **Jobs never get the host's Docker socket**, which would give them Coolify,
  the previews and the tunnel token. With `github_runner_docker: true` (the
  default) every job gets its own Docker daemon (Docker in Docker), removed with
  the job. That daemon has to run privileged, so a job that tries can still
  become root on the host. That is the same trust as the code you deploy as
  previews, and the reason this runner serves your private repositories only.
  Set `github_runner_docker: false` if the jobs do not build or run
  containers; the runner container is then unprivileged.
- Jobs reach the network like any machine on the LAN. Coolify's ports are on
  127.0.0.1 and not reachable from the jobs.

## Remote host (ci-1)

`ci-1` is an Oracle Cloud Always Free machine (ARM, 2 OCPU, 12 GB, 200 GB
disk, Ubuntu 24.04, user `ubuntu`) that takes work off the laptop. The
playbook sets up its base, the `ci_host` role: reachable only through the
tailnet, security updates, swap, never idle in Oracle's eyes, and Docker. On
top of it, GitHub Actions runners for private repositories
([Runner on ci-1](#runner-on-ci-1)), and the PR previews the preview host's
Coolify runs there ([Previews on ci-1](#previews-on-ci-1)).

### What is open

**Nothing on the internet.** Three locks, each enough on its own for SSH:

- **Oracle's security list** has no TCP port open, ICMP only (set by hand in
  the Oracle console, not by the playbook).
- **ufw on the host** denies every incoming connection and accepts everything
  that arrives on `tailscale0`. Outgoing is free. ufw's own defaults also let
  in replies to the host's connections, DHCP and ping.
- **sshd** takes keys only, never root, and only from tailnet addresses
  (`AllowUsers *@100.64.0.0/10 *@fd7a:115c:a1e0::/48`, in
  `/etc/ssh/sshd_config.d/00-preview-infra.conf`). It still listens on every
  address: bound to the Tailscale one, it would fail when it starts before
  `tailscaled` at boot, and lock the host.

Whoever is on your tailnet reaches every port of `ci-1` that the
[Tailscale ACL](#tailscale-acl) lets through. With a
[tailnet-only zone](#tailnet-only-zones) on `ci-1`, Tailscale Serve answers
on port 443 of its tailnet address and forwards it to Traefik on 127.0.0.1.

**Docker ignores ufw.** A container published with `-p 8080:80` answers on the
public address whatever ufw says, because Docker's rules come first. The
playbook adds two rules to `DOCKER-USER`, the chain Docker leaves to us (in
`/etc/ufw/after.rules`, so ufw restores them): new connections that arrive on
the public interface (`ens3`) toward a container are dropped. Through the
tailnet and on 127.0.0.1, published ports keep working. Still, publish on
`127.0.0.1:` or the tailnet address, never on all addresses.

**Oracle's own iptables rules** (port 22 from anywhere, the rest rejected,
restored at boot by `iptables-persistent`) are replaced by ufw. Their
`InstanceServices` chain, which lets only root reach the instance's storage
endpoints, is kept in `/etc/ufw/after.rules`. The original file stays at
`/etc/iptables/rules.v4.before-ufw`.

### Set it up

1. `ci-1` is on the tailnet (`sudo tailscale up`) and `ssh ubuntu@ci-1` works
   from your machine through it.
2. **Give `ubuntu` a password for the console** before anything else:
   `sudo passwd ubuntu`, and keep it in 1Password. SSH never accepts it; it
   is what lets you in through Oracle's console when the tailnet is down
   ([below](#when-the-tailnet-is-down)).
3. In your [local configuration](#local-configuration):

   ```yaml
   ci_host_address: ci-1            # its MagicDNS name or Tailscale address
   ci_host_ntfy_topic: "{{ lookup('community.general.onepassword', 'ntfy topic', field='credential', vault='Ansible') }}"
   ```

   The topic is a long random name, kept in 1Password: whoever knows it can
   read and post to it. Subscribe to the same topic in the ntfy app.
4. Run the play alone (no `-K`: `ubuntu` has passwordless sudo on Oracle's
   images):

   ```bash
   ansible-playbook site.yml --limit ci
   ```

   Its first tasks check that the playbook reached `ci-1` through the
   tailnet; over any other path it stops before changing anything. While
   `ci_host_address` is empty, the play skips `ci-1`.

Afterwards, on `ci-1`:

| Check | Expected |
|---|---|
| `sudo ufw status verbose` | `Default: deny (incoming), allow (outgoing), deny (routed)` and `Anywhere on tailscale0  ALLOW IN  Anywhere` |
| `sudo sshd -T \| grep -E '^(passwordauth\|permitroot\|allowusers)'` | `passwordauthentication no`, `permitrootlogin no`, `allowusers *@100.64.0.0/10` ... |
| `swapon --show` | `/swapfile file 4G` |
| `journalctl -u memory-floor` | `holding <n> MiB`; `free -h` shows about 30% used |
| `cat /etc/apt/apt.conf.d/52preview-infra-upgrades` | `Automatic-Reboot-Time "07:30"` |
| `docker info --format '{{ .CgroupDriver }}'` | `systemd` |

From outside the tailnet, `nc -vz -w 5 <public IP> 22` times out.

### Updates and reboots

`unattended-upgrades` installs Ubuntu's security updates every day, when
`apt-daily-upgrade.timer` fires (06:00-07:00 by default,
`systemctl list-timers apt-daily-upgrade.timer`). An update that needs a
reboot (a kernel, libc) never reboots the host right away: it reboots at
`ci_host_reboot_time`, 07:30 of the host's clock. That is UTC on Oracle's
images, 04:30 in Brasília. `/var/run/reboot-required` exists while one is
pending; `journalctl -u unattended-upgrades` and
`/var/log/unattended-upgrades/` show what was installed.

### Swap

A 4 GB `/swapfile` (`ci_host_swap_mb`), so a build that outgrows the memory
slows down instead of being killed.

### Never idle

Oracle reclaims an Always Free instance when, over 7 days, the 95th percentile
of its CPU, its network **and** its memory use are all below 20%. Keeping one
of the three above is enough, and memory costs nothing to keep: the
`memory-floor` service holds memory until the host's use (`MemTotal -
MemAvailable`) reaches `ci_host_memory_floor_percent`, 30% (about 3.6 GB of
12). When the real load uses that much itself, it gives its memory back, in
chunks of 64 MB, checked every 10 seconds; otherwise it sleeps. Its memory is
locked so it is never swapped out (swapped, it would not count), and it is the
first process the kernel kills if the memory runs out.

If the use stays below 20% for an hour anyway (`ci_host_memory_alert_percent`,
`ci_host_memory_alert_after`), it posts once to the ntfy topic, and logs it
in `journalctl -u memory-floor`. Look at `systemctl status memory-floor`
then.

Oracle measures the memory through the Oracle Cloud Agent: in the Oracle
console, the instance's *Oracle Cloud Agent* tab should show *Compute Instance
Monitoring* enabled, and *Metrics* should show memory around 30%.

### Runner on ci-1

`ci-1` runs the same `github_runner` role as the preview host
([GitHub Actions runner](#github-actions-runner-optional)): one job per
container, private repositories only, each job with its own Docker daemon.
Its settings are `ci_host_runner_*` instead of `github_runner_*`, so the two
hosts' runners are turned on and off separately; the token, the images, Docker
in Docker and the tool cache are shared settings. Docker comes from Ubuntu's
packages (`docker.io`, `docker-compose-v2`), so the daily security updates
cover it.

1. **Token.** The same `GITHUB_RUNNER_TOKEN` or `github_runner_token_ref` as
   the preview host. The repository must be among the token's *selected
   repositories*.
2. **Settings** in your [local configuration](#local-configuration):

   ```yaml
   ci_host_runner_enabled: true
   ci_host_runner_repos:
     - your-user/private-repo
   ci_host_runner_instances: 1
   ```

3. **Run** `ansible-playbook site.yml --limit ci`. It stops if a repository is
   public or the token cannot read it.
4. **Check.** The repository's Settings → Actions → Runners lists
   `ci-1-<owner>-<repo>-1-<time>` as *Idle*, with the label `ARM64`. On
   `ci-1`: `systemctl status 'github-runner@*'`.
5. **Use it** in the workflow:

   ```yaml
   runs-on: [self-hosted, ARM64, ci-1]
   ```

   A job that asks for `preview-host` still goes to the laptop, so the same
   repository can move one job at a time. Once all of them are on `ci-1`,
   retire the laptop's runners of that repository
   ([Retiring a runner](#retiring-a-runner)). What only x86 can build may stay
   there, on a runner that takes nothing else
   ([An x86 runner with toolchains](#an-x86-runner-with-toolchains)).

| Setting | Default | |
|---|---|---|
| `ci_host_runner_labels` | `[self-hosted, linux, ARM64, ci-1]` | |
| `ci_host_runner_cpu_quota` | `200%` | both cores |
| `ci_host_runner_memory_max` | `8G` | leaves 4 GB to the system and Docker |
| `ci_host_runner_min_free_disk_gb` | `20` | |
| `ci_host_runners` | `[]` | several runners per repository, below |

### Several runners per repository

With one runner per repository, a 30-second lint waits behind a 15-minute
E2E. `ci_host_runners` (`github_runners` on the preview host) gives a
repository several runners, each with labels of its own, its own
`github-runner@` unit, compose project, work directory, tool cache and
limits. Nothing about the layout is in the code; for `ci-1` (2 cores, 12 GB):

```yaml
ci_host_runner_enabled: true
ci_host_runner_repos: []             # replaced by the list below
ci_host_runners:
  - repo: your-user/private-repo
    name: heavy                      # Rust builds, browser E2E
    labels: [ci-heavy]
  - repo: your-user/private-repo
    name: light                      # change detection, lint, audit, migrations, docs
    labels: [ci-light]
    cpu_quota: 50%                   # half a core
    memory_max: 2G
```

- **Each entry** has `repo` and `name` (lowercase letters, digits, `_`), and
  may have `labels`, `instances` (default 1), `cpu_quota`, `memory_max`, and
  `image` and `shared_labels`
  ([An x86 runner with toolchains](#an-x86-runner-with-toolchains)).
  The list replaces `ci_host_runner_repos` and `ci_host_runner_instances`:
  the playbook stops if both are set. Repository runners only (scope `repo`).
- **Units.** `github-runner@<owner>-<repo>-<name>-<n>.service`, with its work
  directory and tool cache in `/var/lib/github-runner/<owner>-<repo>-<name>-<n>/`.
  On GitHub: `ci-1-<owner>-<repo>-<name>-<n>-<time>`.
- **Limits.** Each entry's jobs run in a slice of their own,
  `github_runner-<owner>_<repo>_<name>.slice`, inside `github_runner.slice`,
  whose limits (`ci_host_runner_cpu_quota`, `ci_host_runner_memory_max`)
  still cap all of them together. The light runner above never takes more
  than half a core and 2 GB, so the heavy one keeps at least 1.5 cores and
  6 GB. An entry without limits gets only the shared ones; its instances
  share its slice. `systemd-cgtop github_runner.slice` shows each one.
- **Labels describe capability, not the machine:** `ci-heavy`, `ci-light`
  and the arch (`ARM64`). A later CI router chooses by label, and other CI
  machines can join with the same labels. Each runner registers with
  `ci_host_runner_labels` plus its own, so the one above carries
  `[self-hosted, linux, ARM64, ci-1, ci-heavy]` or `[..., ci-1, ci-light]`.
  Workflows pick one with `runs-on: [self-hosted, ARM64, ci-light]`.
- **Keep `ci-1` on both runners for now.** Jobs already in the queue, and
  workflows not yet moved, ask for `[self-hosted, ARM64, ci-1]`: with `ci-1`
  on both runners either one takes them, and nothing is stranded. Move every
  workflow of the listed repositories to `ci-heavy` or `ci-light` first. Drop
  `ci-1` (`ci_host_runner_labels: [self-hosted, linux, ARM64]`) only once no
  workflow on any branch still says `ci-1` and no job waits for it
  (`gh run list --status queued`); a job that still asks for it then waits in
  the queue until it is cancelled.
- **Switching** from `ci_host_runner_repos` stops the old
  `github-runner@<owner>-<repo>-<n>` and cancels a job it is running: switch
  while it is idle. Taking an entry out stops its runners and removes its
  slice.

**ARM.** Jobs run on `linux/arm64`:

- The runner, `docker:dind`, `actions/setup-node`, `setup-python`,
  `dtolnay/rust-toolchain` and Playwright's Chromium all have arm64 builds.
  An action or tool that ships only an x64 binary fails with `exec format
  error`; pin an arm64 build or keep that job on `ubuntu-latest`.
- **Images built here are arm64.** The preview host is x64 and cannot run
  them. To publish one image for both, build with
  `docker buildx build --platform linux/amd64,linux/arm64` after
  `docker/setup-qemu-action`, which emulates x64 and is several times
  slower.

**Memory.** `memory-floor` holds memory only while the jobs use less than 30%
of the host, and gives it back, 64 MB every 10 seconds, as they grow. A job
that grows faster than that can push the host into swap for a few seconds;
`memory-floor` is the first process the kernel kills if memory runs out. Jobs
themselves never swap (`MemorySwapMax=0`): past 8 GB, the kernel kills a
process of the job.

To turn the runners off, set `ci_host_runner_enabled: false` and rerun
`--limit ci`; [Turn it off](#turn-it-off-back-to-githubs-runners) has the
rest. Docker stays installed.

### When the tailnet is down

Oracle's console reaches the host's serial console without the network:

1. Oracle console → Compute → Instances → `ci-1` → *Console connection* →
   *Launch Cloud Shell connection*. Press Enter and log in as `ubuntu` with
   the console password (Set it up, step 2).
2. Bring Tailscale back: `sudo tailscale status`, then
   `sudo systemctl restart tailscaled`, or `sudo tailscale up`, which prints a
   login URL to open on another device when the host was logged out.
3. Only if you need SSH without the tailnet: open port 22 in the security
   list to your own IP alone, then on the console
   `sudo ufw allow from <your IP> to any port 22 proto tcp` and
   `sudo rm /etc/ssh/sshd_config.d/00-preview-infra.conf && sudo systemctl reload ssh`.
   Once the tailnet is back, close the port in the security list again and
   rerun the playbook, which restores both. Remove the ufw rule by hand:
   `sudo ufw delete allow from <your IP> to any port 22 proto tcp`.

Without a console password, Oracle's *Run command* (Oracle Cloud Agent) or a
reboot into single-user mode from the serial console are the ways in; both
are in Oracle's documentation on console connections.

## Previews on ci-1

The PR previews of some apps can run on `ci-1` instead of the preview host,
so no pull request code runs on the preview host, not even its build. The
preview host's Coolify still receives GitHub's webhooks, and manages `ci-1`
as a second server over SSH through the tailnet. It builds each preview there
(natively, `linux/arm64`) and runs it on a Docker network of the app's own.
`ci-1` publishes the previews through a Cloudflare tunnel of its own, or,
on a [tailnet-only zone](#tailnet-only-zones), on its tailnet address only,
and still has no port open to the internet. Production stays where it is.

```
PR opened ─► GitHub App webhook ─► coolify.example.com/webhooks/ ─► Coolify on the preview host
                                                                        │ SSH as root, through the tailnet:
                                                                        │ builds and runs the preview on ci-1
                                                                        ▼
https://pr-12.example.dev ─────────┬─► Cloudflare ─► ci-1's tunnel ─► Traefik ─► preview-access ─► preview
https://pr-36-preview.example.com ─┘   (Access on      (cloudflared)   127.0.0.1   PR hosts only,     network
                                        example.dev)                               token, noindex     previews-<app>

https://main.example.dev ─► Cloudflare (Access) ─► preview host's tunnel ─► Traefik ─► production (unchanged)
```

**What moves.** Each zone of `ci_previews_zones` gets its wildcard DNS
record pointed at `ci-1`'s tunnel (`ci_previews_tunnel_name`), and loses its
wildcard route on the preview host's. Cloudflare can't route `pr-*` alone
(DNS and tunnel wildcards are `*.<zone>` only), so the names the preview host
keeps on those zones each get a record and a route of their own: list them
in `production_hostnames` (`main.example.dev`, for one). Coolify's webhook
host stays as it is. On `ci-1`, Traefik answers only for
`pr-<n>.<zone>` and `pr-<n>-<name>.<zone>` (`ci_previews_host_pattern`):
any other name there gets 403 from `preview-access`, with *this host
serves pull request previews only*. The zones of `preview_zones` stay behind
their Access application, which the preview host's play keeps, and
`preview-access` on `ci-1` checks the same token as on the preview host. The
others stay public, as before. Every answer from `ci-1` carries
`X-Robots-Tag: noindex, nofollow`, on top of the apps' own.

**Tailnet-only zones on `ci-1`.** A zone in both `ci_previews_zones` and
[tailnet-only](#tailnet-only-zones) gets no route on `ci-1`'s tunnel: its
wildcard is a grey `A` record with `ci-1`'s tailnet address, Tailscale Serve
there forwards TCP 443 to Traefik, and Traefik holds one wildcard
certificate for the zone, through DNS-01 with `ci-1`'s own token
(`ci_previews_dns_token_file`). No Access application is needed for it. With
every zone of `ci_previews_zones` tailnet-only, `ci-1` runs no cloudflared at
all, and the playbook takes it down.

**Two apps per repository.** Coolify deploys a PR preview on the server of
the application it belongs to. An app whose production stays on the preview
host gets a second Coolify application from the same repository, on `ci-1`,
with *Preview Deployments* on, and the first one gets them off. The one on
`ci-1` is never deployed itself: the playbook keeps its *Auto Deploy* off
(pushes to `main` skip it), and its domain (`previews.<zone>` with
`preview_name: ""`, set by the playbook) is refused there anyway. It is made by
hand once (below); the playbook finds it by `repo` and `name`, corrects it,
and never creates it. Its `coolify_apps` entry has `server` and `network`:

```yaml
coolify_apps:
  - repo: you/myapp                # production, on the preview host
    name: myapp
    project: MyApp
    zone: example.dev
    preview_name: ""
    port: 8740
    healthcheck_path: /health
    data_path: /data
    previews: false
    production_env: {}
  - repo: you/myapp                # its PR previews, on ci-1
    name: myapp-previews
    project: MyApp
    zone: example.dev
    preview_name: ""
    port: 8740
    healthcheck_path: /health
    data_path: /data
    server: ci-1                   # ci_previews_coolify_server
    network: myapp                 # one of ci_previews_networks
    memory: 768m                   # optional: ci_previews_memory otherwise
    preview_env: {}
```

An app with nothing on the preview host (production elsewhere) needs only
the second entry. Its old application on the preview host, if any: delete
it, or at least turn its *Preview Deployments* off, or its PRs get a preview
there too.

### What a preview reaches

| From a preview container on `ci-1` | |
|---|---|
| its own network (`previews-<app>`), Traefik included | yes |
| the internet | yes |
| the tailnet (the preview host, your devices) | no |
| `ci-1` itself (sshd, Docker, anything on its addresses) | no: ufw denies every interface but `tailscale0` |
| the runners' job networks, `coolify`, another app's previews | no |
| Oracle's network (`10.0.0.0/8`) and its metadata (`169.254.0.0/16`) | no, except DNS (port 53) to Oracle's resolver, `169.254.169.254` |

The `ci_host` role loads `/etc/preview-infra/preview-isolation.nft`, a table
of its own hooked before iptables' FORWARD chain: Tailscale's `ts-forward`
accepts everything that leaves on `tailscale0`, and can come before Docker's
`DOCKER-USER` there, so the rules can't live in `DOCKER-USER`. A drop in this
table is final whatever the others accept. Check it with
`sudo nft list table inet preview_isolation`.

Coolify logs in to `ci-1` as root, with the key in `ci_previews_coolify_key`,
from `ci_previews_coolify_address` only: a `Match User root Address` block at
the end of `/etc/ssh/sshd_config` and a `from=` on the key in
`/root/.ssh/authorized_keys`. Every other login keeps `ci_host`'s rules.

What is still open, and why:

- **Builds use the host's network.** Coolify runs `docker build --network
  host`, so a `RUN` step of a PR's Dockerfile can reach what `ci-1` reaches,
  the tailnet included. That is the same trust as the Actions jobs on
  `ci-1`, which are privileged: only repository members get previews (PRs
  from forks never do), and only private repositories get the runner.
  Narrow it in Tailscale's access controls: let nothing on `ci-1` open a
  connection to your other devices (Coolify's SSH goes the other way).
- **The tunnel token is on `ci-1`** (`/opt/cloudflared/.env`, root only). A
  job that becomes root could serve other names of `ci_previews_zones` with
  it. The Cloudflare API token never goes there: the play calls the API
  from the machine you run it on.
- **A PR closed while the preview host is off** loses its webhook, and its
  preview stays (stopped by `preview-limit` once newer ones need the room).
  Delete it in Coolify: the application → *Preview Deployments* → *Delete*.

### Limits

- **Each preview:** `ci_previews_cpus` (1) and `ci_previews_memory` (1g),
  without swap, or `cpus` and `memory` on its `coolify_apps` entry. The
  playbook sets them in Coolify (*Resource Limits*), which applies them to
  every preview of the app.
- **At once:** `ci_previews_max` previews (3), all apps together.
  `preview-limit.timer` checks every minute and stops those deployed
  longest ago; a push to their PR, or *Redeploy* in Coolify, starts them
  again (`journalctl -u preview-limit` lists what it stopped).
- **Bots:** Dependabot's previews here are stopped too, by `preview-bots` on
  the preview host ([Bot pull requests](#bot-pull-requests)).
- **Builds:** one at a time on `ci-1` (`ci_previews_concurrent_builds`),
  queued in Coolify. A build has no memory limit of its own.
- **Cleanup:** when a PR closes, Coolify removes its preview and its volume.
  `coolify-prune-images` runs daily on `ci-1` too (see [Cleanup](#cleanup)),
  and Coolify's own forced cleanup stays off there: it would remove the
  runners' images.

**Memory budget** (`ci-1`: 12 GB, 4 GB of swap, 2 cores):

| | Memory | |
|---|---|---|
| system, Docker, Tailscale, cloudflared, Traefik, preview-access | ~0.6 GB | no limit |
| Actions runners and their jobs (`github_runner.slice`) | up to 8 GB | `ci_host_runner_memory_max`, no swap; a light runner of `ci_host_runners` its own `memory_max` within it |
| previews | up to 3 GB | `ci_previews_max` × `ci_previews_memory`, no swap |
| one preview build | ~2-3 GB | no limit; it may swap |
| `memory-floor` | 0 to 3.6 GB | holds memory only while the rest uses less than 30% |

`memory-floor` never competes: it holds memory only while the host uses
less than 30% (3.6 GB), and gives it back 64 MB every 10 seconds as the rest
grows. Three idle previews and an idle runner already use a good part of
that. The limits together pass 12 GB only when the CI is at its 8 GB cap,
three previews run at their limit and a build runs, all at once. Then the
build and the system go into swap and slow down; the jobs and previews
cannot swap and are killed at their own limit, never each other's. If
`free -h` shows swap in use often, lower `ci_host_runner_memory_max` (6G) or
`ci_previews_max` (2). `systemd-cgtop` and `docker stats` show who uses what.

CPU: the runners get both cores at most (`ci_host_runner_cpu_quota`) and
half the weight of everything else, so under contention builds and previews
get two thirds. Each preview has its own `ci_previews_cpus`.

### Turn it on

In Coolify, in Cloudflare and in your configuration, in this order. The API token
needs nothing new: it already edits DNS on both zones and the tunnels of the
account. Each run is the whole playbook, `ansible-playbook site.yml -K`
(the preview host's play first, then `ci-1`'s); `--limit ci` alone refuses
to move a wildcard before the preview host has the records of its own names.

1. **A key for `ci-1` in Coolify:** *Keys & Tokens → Private Keys → + Add →
   Generate new ED25519 SSH Key*, name `ci-1`, *Continue*. Copy its public
   key.
2. **Settings** in your [local configuration](#local-configuration):

   ```yaml
   ci_previews_enabled: true
   ci_previews_zones: ["{{ domain }}", example.dev]
   production_hostnames: [main.example.dev]   # what the preview host keeps there
   ci_previews_coolify_address: 100.x.y.z     # `tailscale ip -4` on the preview host
   ci_previews_coolify_key: ssh-ed25519 AAAA...
   ci_previews_networks: [myapp, site]        # one per app
   ```

   A [tailnet-only zone](#tailnet-only-zones) among `ci_previews_zones` needs
   `ci-1`'s own Cloudflare token in `ci_previews_dns_token_file` on `ci-1`
   first; the run stops without it.
3. **Run the playbook.** The preview host gets the records and routes of
   `production_hostnames` and drops the wildcards; `ci-1` gets Coolify's
   login, the networks `previews-myapp` and `previews-site`, its tunnel (Zero
   Trust → Networks → Tunnels shows `ci-1-previews` *Healthy*) and the
   wildcards. Old previews on the preview host stop answering then.
   `Coolify has no server named 'ci-1' yet` is expected.
4. **`ci-1` in Coolify:** *Servers → + Add*: name `ci-1`
   (`ci_previews_coolify_server`), IP address: `ci-1`'s **Tailscale IP**
   (`tailscale ip -4` there; Coolify resolves names inside its container,
   without MagicDNS), port 22, user `root`, key `ci-1`. *Continue*, then
   *Validate Server*: Docker is already there. Leave *Sentinel* (metrics)
   off: it would have `ci-1` call the preview host.
5. **A destination per network:** *Servers → ci-1 → Destinations → + Add*,
   name and network `previews-myapp`; the same for each of
   `ci_previews_networks`. Coolify keeps the networks the playbook made.
6. **Run the playbook again.** It sets `ci-1`'s proxy (127.0.0.1 only,
   `preview-access`, noindex) and starts it, and checks that
   `https://preview-infra-check.<domain>/` answers 403 from `ci-1`.
7. **The applications on `ci-1`:** for each app, *Projects → the project →
   + Add → Resource → Private Repository (with GitHub App)*, server `ci-1`, destination
   `previews-<network>`, the repository and `main`. Name it as its
   `coolify_apps` entry (`myapp-previews`); the playbook sets the rest. Don't
   press *Deploy*.
8. **`coolify_apps`** in your configuration as [above](#previews-on-ci-1):
   `previews: false` on the app that stays, the entry with `server` for the
   one on `ci-1`, and its `preview_env` moved there. Check it with
   `ansible-playbook apps_plan.yml` ([Plan the
   applications](#plan-the-applications)), then **run the playbook a third
   time:** it sets the domains, preview template, health check, limits and
   *Auto Deploy* off on `ci-1`'s apps, previews off on the others, and the
   variables.
9. **Open a test PR** (below).

### Check

| Where | Command or URL | Expected |
|---|---|---|
| the PR | the GitHub App's comment | a link `http://pr-<n>.example.dev` (or `pr-<n>-preview.<domain>`) |
| Coolify | the app on `ci-1` → *Preview Deployments* | the PR, *Running*, deployed on `ci-1` |
| browser | `https://pr-<n>.example.dev` | the Access login, then the app |
| browser | `https://pr-<n>-preview.example.com` | the site, no login |
| anywhere | `curl -sI https://pr-<n>-preview.example.com \| grep -i x-robots-tag` | `x-robots-tag: noindex, nofollow` |
| `ci-1` | `docker ps --filter label=coolify.pullRequestId=<n>` | the preview's container |
| `ci-1` | `docker inspect -f '{{json .NetworkSettings.Networks}}' <container>` | `previews-<app>` only |
| `ci-1` | `curl -s -o /dev/null -w '%{http_code}\n' -H 'Host: main.example.dev' http://127.0.0.1/` | `403` |
| `ci-1` | `docker run --rm --network previews-<app> busybox wget -T 5 -qO /dev/null http://example.com && echo out` | `out`: the internet |
| `ci-1` | `docker run --rm --network previews-<app> busybox nslookup example.com` | an address: DNS works |
| `ci-1` | `docker run --rm --network previews-<app> busybox wget -T 5 -qO- http://100.100.100.100/` | `download timed out`: no tailnet |
| `ci-1` | `docker run --rm --network previews-<app> busybox wget -T 5 -qO- http://169.254.169.254/opc/v2/instance/` | `download timed out`: no instance metadata |
| `ci-1` | `systemctl list-timers preview-limit.timer coolify-prune-images.timer` | both scheduled |
| preview host | `docker ps --filter label=coolify.pullRequestId=<n>` | nothing |
| browser | `https://main.example.dev` | production, unchanged |

Close the PR: within a minute the preview's container and volume are gone
from `ci-1` (`docker ps -a --filter label=coolify.pullRequestId=<n>` and
`docker volume ls --filter name=-pr-<n>` list nothing).

### Rollback

1. Set `ci_previews_enabled: false` in your configuration (keep the rest), turn
   *Preview Deployments* back on for the apps on the preview host (or
   `previews: true` on their entries), and run the playbook. The preview
   host takes the wildcards back (route and DNS), and `ci-1` stops its
   cloudflared, `preview-access`, `preview-limit` and Coolify's root login.
2. In Coolify, delete the applications on `ci-1` (their previews go with
   them), stop its proxy (*Servers → ci-1 → Proxy → Stop*), then delete the
   server `ci-1`.
3. What stays, to remove by hand when you are done: the tunnel
   `ci-1-previews` (Zero Trust → Networks → Tunnels → Delete), the
   `previews-*` networks on `ci-1` (`docker network rm`), and the key `ci-1`
   in Coolify.

## Web host (web-1)

`web-1` runs production images for the preview host's Coolify: a small
machine (an E2.1.Micro, 1 GB, on a Pay As You Go account) that Coolify
manages as a remote server over SSH through the tailnet, as it manages
`ci-1`. Nothing is built there: Coolify takes only **image** apps on it,
pulling what a release workflow published. Its own cloudflared brings
`web_host_hostnames` (`rahvo.app`) to Coolify's Traefik there, which listens
on `127.0.0.1` only, behind a Cloudflare Access application. No port is
open to the internet, and GitHub's webhooks and the deploy call still reach
the preview host, never `web-1`.

```
release workflow ─► https://coolify.<domain>/api/v1/deploy ─► Coolify on the preview host
                                                                 │ SSH as root, through the tailnet:
                                                                 │ pulls the image and runs it on web-1
                                                                 ▼
https://rahvo.app ─► Cloudflare ─► web-1's tunnel ─► Traefik ─► rahvo ─► rahvo-db
                     (Access)      (cloudflared)    127.0.0.1    (image)   (Postgres)
```

The preview host only has to be on for a deploy: with it off, `web-1` keeps
serving. The play `Web host` (`--limit web`) gives `web-1`:

- the base of `ci-1` ([Remote host (ci-1)](#remote-host-ci-1)): the
  tailnet only (ufw), sshd with keys and no root, security updates with
  reboots at `ci_host_reboot_time`, 2 GB of swap (`web_host_swap_mb`), and
  Docker. No `memory-floor`: Oracle's idle reclaim doesn't count memory on an
  E2 shape, and the Pay As You Go account pays for idle time;
- Coolify's root login, with its key, from the preview host's tailnet
  address only (`roles/coolify_server`, as on `ci-1`);
- its tunnel (`web_host_tunnel_name`), one route per host to
  `http://127.0.0.1:80`, the Access application `preview-infra: web-1
  (<zone>)` letting only `web_host_access_emails` in, and a proxied CNAME
  per host. Access is saved before the DNS records point at the tunnel, and
  the run ends by checking that each host asks for the login.

The preview host's play sets, in Coolify, `web-1`'s proxy on `127.0.0.1`,
one build at a time, *Sentinel* off (it would have `web-1` call the preview
host, which the [Tailscale ACL](#tailscale-acl) refuses), and stops if any
application on `web-1` builds. In `coolify_apps`, an entry with
`server: web-1` must have an `image`, a `name`, and `domains` from
`web_host_hostnames`; Coolify's limits and networks of `ci-1` don't apply
to it. TLS ends at Cloudflare, so its domain in Coolify is `http://rahvo.app`
([Why `http://` in Coolify](#why-http-in-coolify)). Its Postgres backups are
not part of this play. Its zone may also hold the app's previews, on the
tailnet only, around its hosts: see
[A zone shared with web-1](#tailnet-only-zones).

### Set it up

In the tailnet, in Coolify and in your configuration, in this order. The API
token needs `rahvo.app`'s zone among the zones it edits (DNS), plus the tunnels and
Access of the account, as for the preview host. Each run is the whole
playbook, `ansible-playbook site.yml -K`: the preview host's play sets
`web-1` in Coolify, and `web-1`'s play sets the host.

1. **The host:** Ubuntu, on the tailnet with `tag:web`
   (`sudo tailscale up --advertise-tags=tag:web`), and your key for
   `web_host_user`.
2. **A key for `web-1` in Coolify:** *Keys & Tokens → Private Keys → + Add →
   Generate new ED25519 SSH Key*, name `web-1`, *Continue*. Copy its public
   key. Not `ci-1`'s: each server has its own.
3. **Settings** in your [local configuration](#local-configuration):

   ```yaml
   web_host_address: <host>                  # web-1's Tailscale address or MagicDNS name
   web_host_coolify_key: ssh-ed25519 AAAA... # web-1's key in Coolify, public half
   web_host_zone: rahvo.app
   web_host_access_emails: [<you>]           # preview_access_emails by default
   ```

   `web_host_coolify_address` is `ci_previews_coolify_address` (the preview
   host's `tailscale ip -4`) unless you set it.
4. **Run the playbook.** `web-1` gets its base, Coolify's login, its tunnel
   (Zero Trust → Networks → Tunnels shows `web-1` *Healthy*), Access and the
   DNS records; `https://rahvo.app` asks for the Access login.
   `Coolify has no server named 'web-1' yet` is expected.
5. **`web-1` in Coolify:** *Servers → + Add*: name `web-1`
   (`web_host_coolify_server`), IP address: `web-1`'s **Tailscale IP**
   (`tailscale ip -4` there), port 22, user `root`, key `web-1`.
   *Continue*, then *Validate Server*: Docker is already there. Leave
   *Sentinel* off.
6. **The destination `rahvo`:** *Servers → web-1 → Destinations → + Add*,
   name and network `rahvo`.
7. **Run the playbook again.** It sets `web-1`'s proxy (127.0.0.1 only),
   its build limit and *Sentinel* off, and starts the proxy.
8. **The Database `rahvo-db`:** *Projects → Rahvo → + Add → Resource →
   PostgreSQL*, server `web-1`, destination `rahvo`, name `rahvo-db`. Leave
   *Make it publicly available* off: the app reaches it on the network
   `rahvo`. Copy its internal URL for the app's `DATABASE_URL`
   (`production_env`, [Environment variables](#environment-variables)).
9. **The image app `rahvo`:** *Projects → Rahvo → + Add → Resource → Docker
   Image*, `ghcr.io/<owner>/rahvo` (public: no registry login), server
   `web-1`, destination `rahvo`, name `rahvo`. Don't press *Deploy*.
10. **`coolify_apps`** in your configuration:

    ```yaml
    - repo: <owner>/rahvo
      name: rahvo
      project: Rahvo
      image: ghcr.io/<owner>/rahvo
      image_tag: latest
      port: 8080
      healthcheck_path: /health
      server: web-1
      domains: [rahvo.app]
      production_env:
        DATABASE_URL: "{{ lookup('community.general.onepassword', 'rahvo-db', field='url', vault='Ansible') }}"
    ```

    Check it with `ansible-playbook apps_plan.yml`, then **run the playbook
    a third time:** it sets the domain (`http://rahvo.app`), port, health
    check, *Auto Deploy* off and the variables, deploys it once, and prints
    its `DEPLOY_WEBHOOK_URL`.
11. **A token for deploys only:** as in [Deploy on release](#deploy-on-release),
    an API token with only the `deploy` permission, and
    `DEPLOY_WEBHOOK_URL` and `DEPLOY_WEBHOOK_TOKEN` in the repository's
    Actions secrets. The release workflow calls it after pushing the image.
12. **The previews, on `ci-1`:** the app `rahvo-previews`, made by hand as
    in [Previews on ci-1](#turn-it-on) step 7 (server `ci-1`, destination
    `previews-rahvo`, Dockerfile), with *Docker Build Stage Target*
    `preview` in its *Build* settings, which the playbook leaves alone. Its
    entry in `coolify_apps` has `server: ci-1`, `network: rahvo` and a zone
    of `ci_previews_zones` (a [tailnet-only](#tailnet-only-zones) one keeps
    them off the internet), with `previews: true`.

### Check

| Where | Command or URL | Expected |
|---|---|---|
| browser | `https://rahvo.app` | the Access login, then the app |
| anywhere | `curl -sI https://rahvo.app \| grep -i '^location'` | a `location` on `/cdn-cgi/access/` |
| Coolify | *Servers → web-1* | *Reachable*, *Sentinel* off, proxy running |
| Coolify | the app `rahvo` | *Running*, on `web-1` |
| `web-1` | `sudo ss -tlnp \| grep -E ':(80\|443) '` | `127.0.0.1:80` and `127.0.0.1:443` only |
| `web-1` | `sudo ufw status` | `Anywhere on tailscale0` only |
| `web-1` | `docker ps --format '{{.Names}}'` | `coolify-proxy`, `cloudflared`, the app and `rahvo-db`; no `coolify-sentinel` |
| `web-1` | `swapon --show` | `/swapfile`, 2G |

### Rollback

1. In Coolify, delete the app `rahvo` and the Database `rahvo-db` (after a
   last dump), stop `web-1`'s proxy, then delete the server `web-1`.
2. Remove the entry with `server: web-1` from `coolify_apps`, and set
   `web_host_address: ""`: the preview host's play stops looking for
   `web-1`, and `web-1`'s play skips it.
3. What stays, to remove by hand: the tunnel `web-1` (Zero Trust →
   Networks → Tunnels → Delete), the Access application and policy
   `preview-infra: web-1 (rahvo.app)`, the DNS records of
   `web_host_hostnames`, the key `web-1` in Coolify, and, on `web-1`,
   Coolify's line in `/root/.ssh/authorized_keys` and its `Match` block at
   the end of `/etc/ssh/sshd_config`.

## Second CI host (ci-2)

`ci-2` is a second, smaller CI machine: ARM64, an Alpine-based distribution
(musl, `apk`, systemd, nftables), with Docker and Tailscale already installed
by hand. It runs **one** `ci-light` runner for private repositories, and
nothing else: no previews and no Coolify. Its own play in `site.yml`
(*Second CI host*, inventory group `ci_2`) applies the `ci_host` role's
Alpine branch and the `github_runner` role. `ci-1`'s play is unchanged.

The playbook **installs and upgrades nothing** there: no `apk upgrade`, no
automatic updates, no Docker install. It never touches the kernel, `/boot`,
`/etc/os-release` or `/etc/docker/daemon.json`; it only checks that Docker,
`docker compose`, `bash` and nftables are there, and that Tailscale is logged
in (never `tailscale up`, login, logout or a restart of `tailscaled`). Swap
and memory-floor, made for a cloud VM, stay off (`ci_2_swap`,
`ci_2_memory_floor`).

The `ci_host` role tells the Alpine branch apart from the facts
(`os_family: Alpine` or `pkg_mgr: apk`), or from `ID`/`ID_LIKE=alpine` in
`/etc/os-release` for a distribution based on it.

### What ci-2 lets in

The firewall is a file of its own, `/etc/nftables.d/50-preview-infra.nft`,
with a table of its own, `inet preview_infra`. Never ufw, never `flush
ruleset` and never `systemctl reload` or `restart nftables`, so Docker's and
`tailscaled`'s tables stay as they are. The file declares, deletes and
defines its table again in one transaction; the playbook checks it with
`nft -c -f` and loads it with `nft -f`. It works the same alone and at boot,
when the nftables service loads the distribution's `/etc/nftables.nft`
(`flush ruleset`, then `include "/etc/nftables.d/*.nft"`); the playbook
checks that include and stops without it.

| From | Port 22 (sshd) | A container's published port |
| --- | --- | --- |
| The tailnet (`tailscale0`) | open | open |
| USB networking (`ci_2_usb_interface`, from `ci_2_usb_cidr`) | open | open |
| The LAN (`ci_2_lan_cidr`, IPv4) | open | open, except from the Wi-Fi |
| The Wi-Fi (`ci_2_wifi_interface`) outside the LAN | dropped | dropped (new connections) |
| Anywhere else | dropped | Docker's own rules |

sshd takes **keys only** (`PasswordAuthentication no`,
`KbdInteractiveAuthentication no` in
`/etc/ssh/sshd_config.d/00-preview-infra.conf`). The playbook checks the file
with `sshd -t` (the binary may be `sshd.pam`), and the result with `sshd -T`,
and reloads sshd, never restarts it.

### What a job reaches

A job's network is a bridge named `br-ghr-<8 hex digits>` (one per job,
`github_runner_bridge_prefix`), so the same table holds rules for it. The
name stays under `br-` because postmarketOS ships its own `inet filter` table
whose forward chain drops everything but `docker*`, `br-*`, `wlan*`, `usb*`
and replies; that table is the distribution's and stays as shipped, and an
accept in ours can't undo its drop. `ghr` holds letters no Docker network id
has, so the rules below never touch Docker's own `br-<hex>` bridges, and the
name is 15 characters, the kernel's limit:

| A job's container to | |
| --- | --- |
| The internet (IPv4) | reached |
| The LAN, its gateway and resolver | dropped |
| The tailnet (`tailscale0`, 100.64.0.0/10) and Tailscale's resolver | dropped |
| The host itself (any of its addresses) | dropped, replies to the job's own connections aside |
| Another Docker network (10/8, 172.16/12, 192.168/16) | dropped |
| The metadata address (169.254.169.254) and other link-local ones | dropped |
| Anything over IPv6 | dropped |

Since the LAN's resolver is out of reach, jobs resolve names through
`ci_2_runner_dns` (public resolvers). After loading the rules, the playbook
proves them: a `busybox` container on a `br-ghr-probe` network must fetch
`http://example.com/` and must time out on the gateway, the host's LAN and
tailnet addresses, Tailscale's resolver and the metadata address. The run
fails otherwise. `ci-1`'s preview isolation is unchanged.

### Set it up

1. `ci-2` is on the tailnet and `ssh <user>@<ci-2>` works through it, with
   your key. Docker runs, `docker compose version` and `bash --version` work.
2. Find the battery's name: `ls /sys/class/power_supply` (`battery`, `BAT0`,
   …). None: set `ci_2_battery: ""`.
3. In your [local configuration](#local-configuration):

   ```yaml
   ci_2_address: <MagicDNS name or Tailscale address>
   ci_2_user: <user>
   ci_2_lan_cidr: <LAN, e.g. 192.168.1.0/24>
   ci_2_battery: <name from step 2>
   ci_2_runner_enabled: true
   ci_2_runner_repos:
     - <owner>/<private repo>
   ```

   The runner uses the same `github_runner_token` as the other hosts; give
   it access to these repositories. ntfy warnings go to `ci_host_ntfy_topic`.
4. Preview, then apply: `ansible-playbook site.yml --limit ci_2 --check --diff`,
   then `ansible-playbook site.yml --limit ci_2`. While `ci_2_address` is
   empty, the play skips `ci-2`.
5. In the workflows: `runs-on: [self-hosted, ARM64, ci-light]`. ARM64 only:
   no x86 job runs there.

### The runner on ci-2

One runner container on the host's Docker, one job at a time, label
`ci-light`, within 4 GB of memory (`ci_2_runner_memory_max`). Like every
runner here it gets no `docker.sock` of the host and serves private
repositories only: the visibility check
(`github_runner_visibility_check_seconds`) takes it down when a repository
turns public ([Runner security](#runner-security)).

### Docker in jobs on ci-2

Off (`ci_2_runner_docker: false`). On `ci-1`, a job's Docker is a
**privileged** Docker in Docker; a privileged container can change the host's
firewall, which would undo the isolation above. Jobs that need a Docker
daemon are those that:

- build an image (`docker build`, `docker/setup-buildx-action`,
  `docker/build-push-action`), save or load one (`docker save`/`load`);
- run an image for a smoke test or an end-to-end test (`docker run`,
  `docker compose up`);
- declare `services:` or `container:` in the workflow.

To list them in a repository:
`grep -nE 'docker|buildx|services:|container:' .github/workflows/*.yml`.
Lint, type checks, unit tests and builds without images need none.

The options, none of them chosen here:

| Option | Unprivileged? | On ci-2 |
| --- | --- | --- |
| Keep Docker jobs on `ci-1`'s labels, Docker-free ones on `ci-light` | yes | works today, nothing to change |
| Rootless Docker in Docker (`docker:dind-rootless`) | no: the image still needs `--privileged` (or seccomp and AppArmor off) for its user namespaces | no gain over today's dind |
| Sysbox (`runtime: sysbox-runc`) | yes | no package for Alpine, and it is registered in `/etc/docker/daemon.json`, which the playbook leaves alone |
| Buildah or Podman in the job, unprivileged (`--isolation chroot`, vfs storage) | partly: builds work; running containers needs seccomp relaxed and `/dev/fuse` | the `docker/*` actions and `services:` do not work with it |
| `ci_2_runner_docker: true` | no | works, but a job can then reach past the isolation above |

The first one keeps the isolation and needs no change; turning on another is
the operator's decision.

### Battery guard

`runner-battery-guard.timer` reads `capacity` and `temp` in
`/sys/class/power_supply/<ci_2_battery>/` every minute, read-only (the
service sees `/sys` read-only, and never touches an existing battery or
charging service). Above `ci_2_battery_max_temp` (42 °C), below
`ci_2_battery_min_capacity` (25%), or when it cannot read the battery, it
stops the runners (`systemctl stop github-runner@*.service`) and posts once
to ntfy. They stay stopped until you start them again
(`sudo systemctl start github-runner@<instance>`) or rerun the playbook.
`journalctl -u runner-battery-guard` shows each reading that stopped them.

A charge manager the host already has is kept. On `ci-2`, `battery-guard`
(script, `.service`) is the host's own limiter: a `Restart=always` service that
caps the charge by cutting USB, for a device that is always plugged in. The
playbook never writes, stops nor disables a `battery-guard` that is not its
own (one without the `Managed by Ansible (preview-infra)` header); when it
finds the guard it installed itself under that old name, it removes it in
favour of `runner-battery-guard`.

### Kernel pin

The running kernel's package is pinned in `/etc/apk/world` (`<name>=<version>`,
from `apk info --who-owns /lib/modules/$(uname -r)`), so no `apk upgrade`
replaces it, and the playbook checks the pin. When that cannot tell the
package, set `ci_2_kernel_package`. To upgrade the kernel on purpose, edit
the line by hand, upgrade, reboot, and rerun the playbook to pin the new one.

### When the tailnet is down on ci-2

SSH still works from the LAN and over USB networking (`ci_2_lan_cidr`,
`ci_2_usb_cidr`). Bring Tailscale back by hand from there.

## Rahvo backup on web-1

Rahvo's Postgres is the Coolify *Database* `rahvo-db` on `web-1` (the `web`
group, [Web host (web-1)](#web-host-web-1)). The `rahvo_backup` role backs
it up from `web-1` itself, with systemd: Coolify's own scheduled backups run
from the preview host, and a backup must not depend on that host being on.

- **Every night** (`rahvo_backup_schedule`, 05:30 UTC): `rahvo-backup.timer`
  runs `pg_dump --format=custom` inside the `rahvo-db` container, as the
  database's own user over its local socket (no password on the host). The
  dump is encrypted with [age](https://age-encryption.org) to your public
  key(s) as it streams, so no plain dump ever touches the disk, and lands in
  `/var/backups/rahvo/nightly/rahvo-<UTC time>.dump.age` (root only).
- **Before each deploy**: Coolify's *Pre-deployment command* dumps from the
  running `rahvo` container into its `/backups` volume, which is
  `/var/backups/rahvo/pre-deploy` on `web-1` (below, by hand in Coolify).
- **Local retention**: nightly dumps for `rahvo_backup_keep_days` (7), and
  the newest `rahvo_backup_keep_predeploy` (5) pre-deploy dumps. The newest
  of each is never deleted, however old.
- **Every week** (`rahvo_backup_restore_schedule`, Sunday 06:15 UTC):
  `rahvo-backup-restore-test.timer` checks that the newest nightly dump is
  less than `rahvo_backup_max_age_hours` (30) old and is an age file, then
  restores a fresh dump into a throwaway Postgres of the same image (no
  network, 256 MB, removed with its volume afterwards). It must restore as
  many tables as the live database has, and more than none.
- **Alerts**: when the dump, the off-site copy or the restore test fails
  (including a timeout or a kill), systemd starts `rahvo-backup-alert@`,
  which posts the unit and its last log lines to ntfy
  (`rahvo_backup_ntfy_topic`, by default `ci_host_ntfy_topic`). If ntfy
  can't be reached, it tries again up to 5 times in all, waiting 30 s, then
  60, 120 and 240 s; if every try fails, `rahvo-backup-alert@` itself fails
  and the warning stays in its journal.

The private key is never on `web-1`: the host can't read its own backups. So
the weekly test restores a fresh dump rather than the encrypted file. Restore
from an encrypted file yourself every now and then
([Restore](#restore-from-a-dump)).

### Set it up

1. On your own machine: `age-keygen -o rahvo-backup.key`. It prints the
   public key (`age1…`). Keep the file in your password manager, never in
   git and never on `web-1`. Optionally make a second key and keep it
   offline (paper, another safe): losing every private key loses every
   backup.
2. In Coolify, open the Database `rahvo-db`: its UUID is in the URL and in
   `docker ps` on `web-1` (the container's name).
3. In your [local configuration](#local-configuration):

   ```yaml
   rahvo_backup_enabled: true
   rahvo_backup_container: <rahvo-db UUID>
   rahvo_backup_age_recipients:
     - age1...    # step 1
   ```

4. Preview, then apply: `ansible-playbook site.yml --limit web --check --diff`,
   then `ansible-playbook site.yml --limit web`. While `rahvo_backup_enabled`
   is false or `web_host_address` is empty, the play ends before it connects
   to `web-1`.
5. On `web-1`, a first dump and a first test:

   ```sh
   sudo systemctl start rahvo-backup && sudo ls -l /var/backups/rahvo/nightly
   sudo systemctl start rahvo-backup-restore-test
   journalctl -u rahvo-backup -u rahvo-backup-restore-test -n 20 --no-pager
   systemctl list-timers 'rahvo-backup*'
   ```

   Expected: one `rahvo-<UTC time>.dump.age`, `restore test: ok, … N tables,
   as live`, and both timers scheduled.

To turn it off later: `sudo systemctl disable --now rahvo-backup.timer
rahvo-backup-restore-test.timer` on `web-1`. The dumps already there stay.

### Before each deploy, in Coolify

Done by hand, once, on the application `rahvo`:

1. *Persistent Storage* → *+ Add* → *Directory Mount*: source
   `/var/backups/rahvo/pre-deploy`, destination `/backups`. The role makes
   that folder writable by any user of the container (mode `1733`) but
   readable only by root on the host.
2. *Environment Variables*: `BACKUP_AGE_RECIPIENT` = your `age1…` public key
   (not a secret).
3. *General* → *Pre-deployment command*: a command of the Rahvo image that
   dumps `$DATABASE_URL` with `pg_dump --format=custom`, pipes it through
   `age -r "$BACKUP_AGE_RECIPIENT"` to
   `/backups/pre-deploy-<UTC time>.dump.age`, writes no plain dump, and exits
   non-zero when any step fails. So the image needs `pg_dump` (the same major
   version as `rahvo-db`, or newer) and `age`, which is a task in the Rahvo
   repository. In POSIX `sh` without `pipefail`, a failing `pg_dump` would go
   unnoticed: use `bash` or BusyBox `ash` with `set -euo pipefail`.

Coolify runs that command in the running container, before it starts the new
one; when it fails, the deploy stops and the old version stays. The very first
deploy has no running container, so it has no pre-deploy dump. The nightly
run deletes the pre-deploy dumps beyond the newest five.

### Restore from a dump

On your own machine, with the private key (step 1). The plain dump stays on
your machine:

```sh
ssh <user>@<web-1> 'sudo cat /var/backups/rahvo/nightly/rahvo-<time>.dump.age' > rahvo-<time>.dump.age
age -d -i rahvo-backup.key rahvo-<time>.dump.age > rahvo.dump
pg_restore --list rahvo.dump | head    # it opens: the table of contents
```

To put it back into `rahvo-db` (stop the app `rahvo` in Coolify first;
`--clean` drops what is there):

```sh
age -d -i rahvo-backup.key rahvo-<time>.dump.age \
  | ssh <user>@<web-1> 'sudo docker exec -i <rahvo-db UUID> sh -c "pg_restore -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" --clean --if-exists --no-owner"'
```

### Off-site copy

**Pending: the destination, and how much data loss is acceptable, are still
your decision.** Until then every dump stays on `web-1` only, besides Oracle's
own backup of its boot volume. A dump every night means up to a day of data
lost if the volume is lost; the pre-deploy dumps cover deploys only.

The destination is pluggable: `rahvo_backup_offsite` is a shell command the
nightly dump runs after each dump, with `RAHVO_BACKUP_FILE` (the new file) and
`RAHVO_BACKUP_DIR` (`/var/backups/rahvo`) set. A non-zero exit warns on ntfy,
and the dump stays on `web-1`. Its tool goes in `rahvo_backup_extra_packages`.
Its credentials go in a file you put on `web-1` yourself (root, mode 0600); the
playbook never reads them. With [rclone](https://rclone.org), for example:

```yaml
rahvo_backup_extra_packages: [rclone]
rahvo_backup_offsite: >-
  rclone --config /etc/rahvo-backup/rclone.conf
  copy "$RAHVO_BACKUP_DIR" offsite:<bucket>/rahvo --include '*.dump.age'
```

All three options below speak S3, so the command stays the same and only
`rclone.conf` changes. The files are already encrypted, so the provider sees
only ciphertext. Prices are as of December 2026; check before you choose.

| | Cloudflare R2 | Backblaze B2 | Oracle Object Storage |
|---|---|---|---|
| Free | 10 GB-month of Standard storage, 1M writes and 10M reads a month | the first 10 GB | Always Free tier (check its storage quota on Oracle's Free Tier page) |
| Download (restore) | free | free up to 3× the stored data a month | the first 10 TB a month free |
| Immutability | bucket locks | Object Lock, at no extra cost | retention rules |
| Account | the Cloudflare account the zone is on already | a new account | the Oracle account `web-1` is on |
| Endpoint | `https://<account id>.r2.cloudflarestorage.com` | `https://s3.<region>.backblazeb2.com` | `https://<namespace>.compat.objectstorage.<region>.oraclecloud.com` |
| Key | an R2 API token scoped to the bucket | an application key scoped to the bucket | a Customer Secret Key of a user limited to the bucket |

What to weigh: a copy in the same Oracle account as `web-1` is lost with that
account. A key that can only write (no delete), or a bucket with object lock,
keeps the copies safe even if `web-1` is broken into. And a retention rule in
the bucket does the deletes, which keeps `web-1`'s key write-only.

## Retiring a runner

A runner whose repository no longer sends it jobs still waits for one, with
its own registration on GitHub. A repository whose CI left the laptop can keep
one runner there for its x86 builds: in step 2, replace its entry with the one
in [An x86 runner with toolchains](#an-x86-runner-with-toolchains), and keep
the repository in the token. To retire a runner:

1. Check that no workflow asks for it: the repository's `.github/workflows/`
   has no `runs-on` with its labels (`preview-host` for the preview host).
2. Take the repository out of `github_runner_repos` (or `ci_host_runner_repos`),
   or its entry out of `github_runners` (`ci_host_runners`), in your
   configuration, and run the playbook. It stops `github-runner@<owner>-<repo>-<n>`,
   and the runner deletes its registration on GitHub as it stops.
3. Check on GitHub: the repository's *Settings → Actions → Runners* lists no
   `preview-host-<owner>-<repo>-…`. From a shell:
   `gh api repos/<owner>/<repo>/actions/runners --jq '.runners[] | [.id, .name, .status] | @tsv'`.
   A leftover one (the host was off when it stopped) goes with *Remove
   runner* there, or `gh api -X DELETE repos/<owner>/<repo>/actions/runners/<id>`.
4. If no host serves the repository anymore, take it out of the token's
   *Repository access* (GitHub → Settings → Developer settings → Fine-grained
   tokens → the runner token). The token is shared by both hosts.

## Moving to another machine

1. On the old host: `docker compose -f /opt/cloudflared/compose.yml down`. Two
   hosts running the same tunnel token would split traffic between them.
2. Point `inventory/hosts.yml` at the new host and run Step 3. The tunnel and
   DNS are reused, not recreated.
3. Reconnect Step 4, or move Coolify's state: copy `/data/coolify` from the
   old host (including `source/.env`, which holds `APP_KEY`) before running the
   playbook on the new host. The installer is skipped when that file exists.

## Troubleshooting

- **Proxy exits right after Start Proxy.** Coolify's default Traefik compose
  publishes its dashboard on host port 8080, which collides with anything
  else there (a local `bootRun`, for one). The playbook removes that port; if
  you reset the proxy configuration in Coolify, rerun the playbook.
- **Dashboard says realtime is not connected.** Open it at
  `https://<coolify_dashboard_hostname>`, the instance domain the playbook
  sets, not at another name. Check `tailscale serve status`: port 443 should
  be a TCP forward to `127.0.0.1:443`, with no HTTPS routes.
- **The dashboard or a tailnet-only preview has a certificate error.** Traefik
  had no certificate yet. `docker logs coolify-proxy 2>&1 | grep -i acme`
  shows why; usually the token (wrong zone, missing permission). Fix the
  file and restart the proxy (`docker restart coolify-proxy`).
- **"Permission denied (publickey)" on the first deploy.** The application was
  created as *Private Repository (with Deploy Key)* and picked the GitHub App's
  key, which GitHub does not accept for SSH. Create it as *Private Repository
  (with GitHub App)* instead; that is also what makes PR previews and comments
  work.
- **Changed a domain and Traefik still routes the old one.** Coolify stores the
  container labels with the application. After changing a domain, use
  *Container labels → Reset To Defaults* (or save from the General page) and
  redeploy.
- **Deploy fails in `git clone` with `curl 92 HTTP/2 stream ... CANCEL`**
  (then `early EOF`, `invalid index-pack output`). The host's link to GitHub
  is failing, not the build: Coolify clones before building and does not
  retry. If the self-hosted runner's checkouts fail with the same error at the
  same time, it is the network. Check it from the host with
  `time git ls-remote https://github.com/<owner>/<repo>.git`, then redeploy
  once that answers in a second or two. A repository whose tip carries large
  binaries (screenshots, for one) needs a faster link: even a
  `--depth=1` clone downloads all of them.

## Why `http://` in Coolify

Cloudflare already serves HTTPS and the tunnel delivers plain HTTP to Traefik
on port 80. With `https://` domains, Traefik would redirect that HTTP request
to HTTPS. The redirect comes back through the tunnel as HTTP again, so the
browser loops. Using `http://` domains plus *Always Use HTTPS* at Cloudflare
avoids the loop. The link in the PR comment shows `http://`, and Cloudflare
redirects it to HTTPS.

## Layout

```
site.yml                         playbook: coolify, tailscale_dashboard, cloudflare_tunnel, preview_access, preview_cleanup, coolify_apps,
                                 github_runner, ci_previews (coolify.yml); then ci_host, github_runner and ci_previews on the
                                 remote host; then ci_host, coolify_server and web_host on the web host (web); then ci_host and
                                 github_runner on the second CI host (ci_2); then rahvo_backup on web-1 (web), only while
                                 rahvo_backup_enabled is true; preview_notice last on the preview host
inventory/hosts.yml              which machine is the preview host, the remote host (ci), the web host (web) and the
                                 second CI host (ci_2)
group_vars/all/defaults.yml      every setting and its default
group_vars/all/local.yml         one line, local_config_repo: your private configuration repository (not in git)
local_config.yml                 first play of site.yml and apps_plan.yml: downloads and checks the local configuration
local.example.yml                template of the local configuration
roles/local_config/              what that play does, with gh (files/local-config: fetch, check, split)
roles/coolify/                   runs Coolify's installer once, binds its ports to loopback, limits concurrent builds,
                                 Traefik's certificates through DNS-01 (tasks/proxy_dns01.yml)
roles/tailscale_dashboard/       dashboard on the tailnet: Tailscale Serve forwards TCP 443 to Traefik
roles/cloudflare_tunnel/         tunnel + routes + DNS via API, cloudflared in Docker,
                                 Cloudflare Access for the other zones (tasks/access.yml)
roles/preview_access/            Traefik checks the Access token of the other zones itself (preview-access,
                                 a forward-auth service on Coolify's network)
roles/preview_cleanup/           daily removal of unused Coolify images, Coolify cleanup mode,
                                 preview-bots (Dependabot's previews stopped unless labelled)
roles/coolify_apps/              the applications in coolify_apps, through Coolify's API,
                                 and the environment variables of every app (tasks/env.yml)
roles/github_runner/             optional GitHub Actions runners for private repositories, one container per job;
                                 files/images/ci-x86 is the image with toolchains for x86 desktop and Android builds
roles/ci_host/                   remote host base: ufw (tailnet only, DOCKER-USER), sshd, security updates, swap,
                                 memory-floor (never idle for Oracle), the previews' network isolation (nftables), Docker;
                                 on Alpine (ci-2): its own nftables table, the job isolation and its probe, kernel pin,
                                 Docker check, battery guard
roles/ci_previews/               PR previews on the remote host: networks, its own tunnel, preview-access, preview-limit;
                                 and the remote server's proxy and cleanup in the preview host's Coolify (coolify.yml)
roles/coolify_server/            a remote server of Coolify: its root login from the preview host (ci-1, web-1); and, from the
                                 preview host (coolify.yml), its build limit, proxy on loopback, Sentinel off, image apps only
roles/web_host/                  the web host's own tunnel, Cloudflare Access and DNS for web_host_hostnames, cloudflared
roles/preview_notice/            the notice of commits of main not applied yet: a timer as its own user, git fetch over
                                 HTTPS, ntfy, the broker's plan request (files/preview-notice)
preview-apply/preview-apply      plan, run and clear: applies a commit of main in two approved steps, by hand or through the
                                 broker; installed by hand, never by the playbook
roles/rahvo_backup/              Rahvo's Postgres on web-1: nightly dump encrypted with age, local retention, pluggable
                                 off-site copy, weekly restore test, ntfy on failure (files/rahvo-backup)
tests/local_config.py            the local configuration's download (a stand-in for gh), checks and split, and how site.yml reads it
tests/tunnel_routes.yml          offline check of the tunnel routes and DNS names
tests/coolify_env.py             the coolify_apps role against a fake Coolify API
tests/coolify_build_limit.yml    offline check of the build limit task
tests/github_runner_settings.yml offline check of the runner instance names and defaults, of ci-1's and ci-2's
                                 runner settings in site.yml, and of the job network in compose.yml
tests/github_runner_job.py       github-runner-job against a fake GitHub API
tests/ci_host_settings.yml       offline check of the remote host's sshd, ufw, memory-floor and update files, and of
                                 ci-2's Alpine branch: sshd, nftables rules, job probe, kernel pin, battery guard
tests/memory_floor.py            how much memory memory-floor holds, and its ntfy warning, on a fake host
tests/battery_guard.py           when runner-battery-guard stops the runners and warns, on a fake battery
tests/preview_access.py          which requests preview-access lets through, with tokens signed by openssl
tests/ci_previews_settings.yml   offline check of the remote host's preview routes, hosts, kept names and Traefik file
tests/ci_previews_coolify.yml    the remote server's Coolify settings against a stand-in for docker
tests/coolify_server.yml         Coolify's key line, and web-1's Coolify settings, against a stand-in for docker
tests/web_host_settings.yml      offline check of the web host's tunnel routes, Access application and settings checks
tests/preview_limit.py           which previews preview-limit stops, against a stand-in for docker
tests/preview_bots.py            which bot previews preview-bots stops, against stand-ins for Coolify and GitHub
tests/proxy_dns01.yml            Traefik's certificates through DNS-01 in Coolify's proxy configuration, against a stand-in for docker
tests/rahvo_backup.py            rahvo-backup's dumps, retention, off-site hook, restore test and ntfy warning, against stand-ins
                                 for docker and age
tests/rahvo_backup_settings.yml  offline check of rahvo_backup's settings checks, files and units, and of its play in site.yml
tests/preview_notice.py          preview-notice's notices, silences, rewrite alert, retries and plan requests, against a local
                                 git repository, a stand-in for ntfy and one for the broker; no checkout, no hook
tests/preview_apply.py           preview-apply's refusals, flags, failures and lock, against a local git repository and stand-ins
                                 for ansible-playbook, systemd-run and ntfy; and its reading of the real Ansible's output
tests/preview_notice_settings.yml offline check of preview_notice's settings checks, settings file, unit, timer and place in site.yml
.github/workflows/checks.yml     the syntax check and the tests above, on every pull request
```
