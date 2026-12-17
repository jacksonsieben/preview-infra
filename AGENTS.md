# preview-infra: rules for agents

- **This repository is public.** No real IP address, hostname, tailnet,
  internal domain, user or e-mail in code, commits, issues or pull requests.
  Use the placeholders the README uses. The name of the operator's
  configuration repository is one of those values: write `<config-repo>`.
- **Never run `site.yml` for real.** It changes sshd, the firewall, DNS and the
  tunnel. Check with `ansible-playbook site.yml --syntax-check` and the tests
  in `tests/` (`.github/workflows/checks.yml` lists them).
- **Deliver the configuration ready.** When a pull request needs a setting in
  the operator's local configuration, never ask them to write it. Follow
  README, "A pull request that needs a setting": raise
  `local_schema_required`, and open a second pull request in the private
  configuration repository, with the setting in place and a link to the one
  here. If you don't know that repository's name or can't open a pull request
  there, say so in your final reply, not in the public pull request.
- No secret in either repository: an `op://` reference, a 1Password lookup or
  an environment variable.
