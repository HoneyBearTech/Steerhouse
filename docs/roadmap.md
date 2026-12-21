# Roadmap

This is where Steerhouse intends to go over roughly the next year (from October 2026), and what it
deliberately won't do. It is a statement of intent, not a promise: plans change as the project learns, and
this page is updated when they do. Decisions about scope are made as described in
[GOVERNANCE.md](../GOVERNANCE.md); ideas and requests are welcome in
[GitHub Issues](https://github.com/HoneyBearTech/Steerhouse/issues).

## Where it stands

The core is complete: projects with per-project roles, encrypted credentials or an external secret store
(OpenBao / HashiCorp Vault), static and dynamic inventories, playbooks pasted or synced from git, a
Postgres-backed queue with isolated workers, live output, cancel and timeouts, Ansible Vault and Galaxy
tools, notifications, an audit log, two-factor and single sign-on, API keys for CI, and Prometheus metrics
with Grafana dashboards.

**v0.1.0** (October 2026) was the first release: signed container images and release checksums, user
guides for every feature, upgrade and backup/restore guides, and a changelog, together with frontend tests
behind a coverage floor, stricter compiler and lint settings, and an accessibility pass on every page.
**v0.2.0** (October 2026) added saved run templates (also for CI keys), running a run again, downloading
run output, a code editor with ansible-lint checks, a reworked dashboard and a phone-friendly layout, and
SLSA build provenance on release files. **v0.3.0** (October 2026) added a group graph for inventories, a
phone-friendly layout checked in a real browser on every pull request, and security fixes. **v0.4.0**
(October 2026) fixed the findings of a full security review and added changing the credential encryption
key. **v0.5.0** (October 2026) fixed the rest of that review's findings and made the run output viewer fast
on long runs. **v0.6.0** (October 2026) added SSH host key checking, runs limited to their inventory's
hosts, passkeys, short-lived SSH certificates, run artifacts and environment credentials, and dynamic
inventory sources with their own schedules, from git files and scripts. **v0.7.0** (October 2026) added
reading more secrets from the secret store (git tokens, moving existing secrets in, queueing runs while it
is down) and limiting GitHub sign-in to organisations and teams, with teams mapped to project roles. **v0.8.0** (October 2026) added several OpenID Connect providers with
project roles from their groups and logout at the provider, secret store login with a JWT or Kubernetes
service account, a Transit-wrapped encryption key, and a diagram of an inventory's groups. **v0.9.0**
(October 2026) added a by-host view of each run's tasks with run-to-run comparison, an optional Prometheus and
Grafana set-up in the production compose file, and sign-in with Microsoft Entra. **v0.10.0** (October 2026)
gave the web UI its own look, with a new mark, a violet accent and Geist fonts, and added a light theme.
**v0.10.1** (October 2026) published the images on Docker Hub, with GHCR as a mirror. **v0.11.0** (October
2026) added run counts for dashboards and a Heimdall app, and fixed vault-encrypted values in hosts' vars and
extra vars. **v0.12.0** (November 2026) added a preview of the SSH keys a run will install, wider list
pages with a Compact density, and limits on YAML merge keys. The most recent release is the supported
version.

## Over the following year

A status check of each item below, with what is left and a suggested order, is in
[reports/2026-11-27-roadmap-open-items.md](reports/2026-11-27-roadmap-open-items.md) (November 2026).

**Authoring**
- More from the editor: completion of module names and options, and ansible-lint's fixes offered as edits.

**Layout and visualisation**
- Denser tables for large lists on wide screens: done in v0.12.0. List pages use more of a wide
  screen (1,536px and up), and a Compact density choice fits more rows on screen. (The inventory group graph
  shipped in v0.3.0.)

**Security and operations**
- Running the worker's firewall updates in a small helper of their own, so the worker can drop `NET_ADMIN`.
- Single sign-on checked against more real providers.
- The SSH keys a run will install, shown before it starts: when a run's or a saved template's extra vars name
  a GitHub user or a `.keys` URL (as `ansible.posix.authorized_key` takes), the run form lists each key's
  type, `SHA256:` fingerprint and comment, so a mistyped user name is caught before the wrong keys land in
  `authorized_keys`. Public keys aren't secrets, so this doesn't change the rule below on stored secrets.
  Done in v0.12.0: a "Show SSH keys" button on the run form (public `https` addresses only).
  Left open: a task's or block's own vars are still trusted when an included file earlier in the same play
  could change them with `set_fact`, so the preview can show the wrong keys for that layout.
- Bounded reading of YAML merge keys (`<<`) everywhere playbook and vars files are read (saving a playbook,
  git sync, vault-secret collection for runs and checks, Galaxy metadata): a small file that merges the same
  mapping over and over can take seconds of server time today. The SSH key preview already refuses it.
  Done in v0.12.0: one shared reader refuses a file whose merges would copy more than 100,000
  entries or that merges itself; a run or check whose files it refuses stops and names the file, as does one
  whose variable files are too large to check for secrets; deeply nested files get a clear error instead of a
  server error, and a run or check stops on a file nested too deeply to check for secrets.
- Secret collection should look through symlinked `group_vars` or `host_vars` files and folders, which Ansible
  follows but the check doesn't look at. Done, for the next release: vars files reached through any number of
  links (files, folders, roles) are read for secrets, modelled on the tree as the worker unpacks it, and so
  are the `vars` and `defaults` of roles in a `roles/` folder anywhere in the repository.
- Git inventory sources of the "file" kind should follow links to the `group_vars` and `host_vars` beside an
  inventory file; today they are skipped there (nothing leaks: Ansible only gets what is sent).
- Preparing a run could refuse a stored copy that the worker's unpacking will refuse (a link into a loop of
  links), so such a run fails before its SSH certificate is issued rather than in the worker.
- Secret collection doesn't read the `vars` and `defaults` of roles in a folder named by `roles_path` in
  `ansible.cfg` (roles in any `roles/` folder are read). Done, for the next release: every file below any
  folder named `group_vars`, `host_vars`, `vars` or `defaults` is read, wherever Ansible finds the role; only
  a file holding a NUL byte is skipped (never a whole-file vault), and the rest are read whatever their
  encoding.
- Secret collection reads a JSON vars file with YAML, so one Ansible loads that YAML refuses (indented with
  tabs, for example) counts as empty and its secrets are not hidden. Read such files the way Ansible does,
  JSON first. Done, for the next release: a file that reads as JSON is read as YAML too, with the same YAML
  reader as Ansible (libyaml), and the secrets of both readings are hidden; so are values under Ansible's
  `!unsafe` and `!vault-encrypted` tags and its JSON vault and unsafe forms.
- A vars file Ansible can't read because of a bad date (`2001-13-45`) or a number over 4,300 digits stops a
  run or check with a general error instead of saying which file can't be read (nothing leaks). Done, for the
  next release: the run or check stops naming the file; so does one with a hex, octal or binary number too
  long to turn into text where Steerhouse has to hide it.
- Secret collection doesn't decrypt a whole-file vault whose first line has unusual extra fields Ansible
  ignores (`!vault`, or a control character such as a form feed); Ansible still opens it. Parse the vault
  header the way Ansible does. Done, for the next release: vaulted values are decrypted as Ansible decrypts
  them, and a file is a whole-file vault only when it starts with `$ANSIBLE_VAULT` exactly, as for Ansible.
- An inline `!vault` value whose decrypted content isn't UTF-8 isn't collected (whole-file vaults are). It
  doesn't show whole, but a template that prints part of it could. Done, for the next release, together
  with vaulted values inside a whole-file vault and vaulted values used as keys or in sets.
- With `module_strict_utf8_response` turned off in a repository's `ansible.cfg`, output holding bytes that
  aren't UTF-8 can't be delivered and the run stays "running" (nothing leaks). Such a run should fail with a
  reason. Done, for the next release: everything the worker sends shows such bytes as `?`, as Ansible prints
  them, so runs and checks always finish; a run whose artifact names aren't UTF-8 keeps no artifacts.
- A limit on the password checks secret collection makes before a run: each vaulted value that doesn't
  decrypt costs one deliberately slow check (about 17 ms), two when its first line is made so that both
  forms reach the check, and nothing limits how many. A 256 KiB vars file of such values takes about 22
  seconds, longer than the worker waits for a job (15 seconds), while the run's row stays locked. Refuse a
  run past a set number of checks, with a reason. Done, for the next release: at most `VAULT_CHECK_LIMIT`
  checks (300 by default); the server stops preparing a job after 30 seconds and the worker waits 40, both
  with the reason "the job took too long to prepare"; Ansible's kept keys are dropped after each run.
- Reading vars files can take long even without vaulted values: 4 MiB of YAML lists of small numbers takes
  about 29 seconds. Such a run now stops with "the job took too long to prepare" instead of ending as "worker
  lost"; reading faster, or a limit on the number of values, would let it run. Done, for the next release:
  a run or check reads at most 250,000 YAML values while its secrets are collected, counted as each is read;
  past that it stops with a reason naming the file, in about 2 to 4 seconds instead of up to 29.
- While a job is prepared, the run's row stays locked and the worker's heartbeat waits for it, so its other
  runs could stop as "could not reach the API to renew its lease" if preparation came near 45 seconds (the
  30-second stop keeps it below that). Preparing the job outside the locked request would remove this.
  Done, for the next release: a heartbeat no longer waits for a row another request holds; it answers
  "busy" for it (not renewed, nothing wrong), so the worker's other runs are renewed at once. Each job
  hand-out renews the lease and says so, and the worker counts it from when it asked; an older worker still
  waits as before.
- The Cancel button waits while a run's job is prepared (up to 30 seconds): cancelling changes the run's row,
  which the hand-out holds locked. Recording a cancel request somewhere the hand-out doesn't lock would let it
  answer at once. Done, for the next release: a cancel that can't lock the run within 2 seconds is written down
  beside it (`run_cancel_requests`) and answered then; the hand-out (at its start, after preparing, and if the
  secret store is down), the next cancel, or the reaper within 5 seconds applies it with its original time and
  name. A run held busy by anything else for about 10 seconds answers "busy, try again" (503).
- The worker counts a new claim's 45 seconds from when the claim's answer arrives, while the server's lease
  started when it made the claim. A claim answer delayed by more than about 15 seconds (it is a long wait for
  work, so the request's own start can't be used) could let a task outlast its lease if heartbeats also fail.
  The server could say how much of the lease is left instead. Done, for the next release: the claim's answer
  says how long the server waited for work before claiming (`waited_seconds`), and the worker counts from when
  it asked plus that wait, never later than the lease began; without a usable value, from the answer's arrival.
- A job whose preparation takes close to the 30-second stop leaves the worker about 5 seconds of spare time
  before it stops the task on its own, if the next heartbeat after the hand-out fails. A heartbeat sent right
  after the hand-out would widen that. Done, for the next release: the worker sends a heartbeat at once when a
  job (or a refresh's combine job) arrives.
- Two worker tests are timing-sensitive on a busy machine: `test_a_running_run_is_cancelled` (a 2.5-second
  limit) and the first request of a test session, which can fail while the API's data models are built in
  two threads at once. The first failed in both full test runs of #90 (2.75 and 2.95 seconds under load) and
  passed each time on its own. Done: the cancel test and the reaped-run test run a 60-second playbook, act only
  once it is running and allow 20 seconds; the worker-stop test can finish its run only while the worker
  drains; the test session builds every route group of both APIs once before any test, and a test checks it.
- `test_run_cleans_up_private_data_dir` looks for `/tmp/steerhouse-run-<id>-*`, and run numbers restart at 1 in
  every test, so a second test session on the same machine (another checkout, another database) can make it fail.
  Matching on the run's own folder instead would remove that. Done: the test's playbook writes down its run's
  folder, and the test checks that exact folder is gone; the worker tests look for, and stop, only their own run's
  processes the same way.
- A test session leaves an empty `/tmp/steerhouse-run-9-*` folder (holding `ansible/tmp`) behind, apparently
  from `test_prepare_forces_json_results` or its neighbours in `tests/test_isolation.py`. Done: tests that
  prepare a run in the test process now put the whole environment back afterwards and use a folder name of their
  own; the leftover came from later Ansible commands in the session that inherited the run's settings.
- A size limit on saving a playbook: reading YAML still takes time in proportion to its size (about 5 seconds
  for a 1 MB file of aliases), merges or not. Saving reads with the slower YAML reader written in Python (5 to
  14 seconds per MiB); a limit on the number of values, like the one before a run, would bound it. Done: saving
  refuses a playbook over 1 MiB and reads it as a run does (the fast reader, at most 250,000 values); the worst
  1 MiB shapes measured now take about 3-4 seconds instead of up to 28. The same reader now also refuses a
  base-60 integer with too many parts (one such 1 MiB number took about 47 seconds) and turns a value that can't
  be read into a reason instead of a server error.
- Other places that read YAML from a repository have byte and merge limits but no limit on the number of
  values: the repository sync's check of which files are playbooks, the worker's lint settings, installed
  Galaxy metadata, and possibly the SSH key preview. A value limit like secret collection's would bound their
  time too. The counting code is now shared in `app/yaml_limits.py`, ready for them; the base-60 part limit is
  only in the reader runs and saving use.
- A general limit on request body size for the API: the web framework reads a request's whole body before any
  check of ours runs, so a client talking to the API directly (not through the bundled web server, which stops
  at 2 MiB) can still send a very large body, on any route.
- Checking an unsaved playbook whose text holds a lone surrogate (JSON allows `"\ud800"`) still fails with a
  server error inside the check's queueing, instead of a reason. Done (text-nul-surrogates, #103): refused with
  a reason by the shared text check below.
- A playbook name over 255 characters makes saving fail with a server error; on update the new content is
  written before the rename fails, so a failed save can still change the file. Checking the name before
  writing would fix both. Done (text-length-limits, #96): every request field stored in a column with a length
  limit is checked first (playbook, inventory, credential and vault password names and descriptions, a run's
  host limit, an inventory source's plugin name, a passkey's ID), refused with a reason and nothing stored; a
  refused playbook name leaves its content as it was; a test keeps request limits and columns in step; the web
  pages show field errors as text.
- Text holding a NUL character (`"\u0000"`) or half of a two-part Unicode character (`"\ud800"`) still gives a
  server error in many text fields, because the database can't store either; a check shared by every request
  text field would refuse it with a reason. Done (text-nul-surrogates, #103): one check on every API route
  refuses either character in the path, the query string and a JSON body (values and keys, at any depth) with a
  reason, before sign-in and before anything is stored; the workers' API replaces them with `?` in their
  reports, and a dynamic inventory variable holding one is dropped with a warning.
- Rows stored before text-nul-surrogates can still hold a NUL or half a two-part character in JSON (host and
  group vars, a run's or template's extra vars, audit details), which breaks the inventory page, the run list,
  the audit page or the analytics views for that install. A one-off repair that finds and cleans such rows (or
  a migration) would fix it.
- An invalid e-mail address's reason in a 422 can quote part of the address that was sent (the e-mail
  validator's own wording); a fixed message would match the rest of the API.
- Text from other places than requests still reaches the database unchecked for NUL and half characters: a
  sign-in provider's profile, git-synced file names and contents, Galaxy output, and the server's own SSH key
  scans. None was seen to break, but the shared replacement could be applied there too.
- A worker id of about 180 characters or more makes the worker's alert key longer than its 200-character column
  (a server error in the reaper or heartbeat). Real ids are short and only a registered worker can send one.
- A single sign-on subject over 255 characters gives a server error at sign-in (the OpenID standard caps it at
  255).
- Host vars, a credential's private key and a vault password have no size limit of their own beyond the bundled
  web server's 2 MiB.
- A saved run template's host limit is checked for length before its spaces are trimmed, so 500 characters with
  a space around them, or 501 spaces (no limit), are refused; a run started directly trims first.
- The frontend tests time out (5-second limit) when the machine is busy: on a loaded machine 33-101 tests failed
  in a plain run, all passing one file at a time or with a longer limit.
- `test_a_git_run_with_as_many_values_as_the_limit_runs` sometimes fails with "This claim is no longer valid"
  (also on `main`): the job hand-out's 8-second secret-store deadline starts before all 250,000 values are read,
  and under coverage signing the SSH certificate started with only 65-145 ms left, against a 50 ms floor.
- The new `merge_heavy_yaml` fuzz target runs only once the fuzz workflow lists it (a workflow change for the
  maintainer).
- Some guides still say what the README said before readme-refresh (#104) corrected it: `docs/security.md`
  (the analytics views leave out credential names; production mode refuses only the default admin password and
  auth secret), `docs/upgrading.md` (queued or running runs are marked failed on every upgrade) and
  `docs/user-guide/projects-and-users.md` (a `trigger` key "can never run as root"; what `read-only` and
  `stats` keys can read). The comment at the top of `backend/app/analytics.py` also says Steerhouse never creates
  database roles, which the monitoring profile does. Bringing them in line with the README would finish it.
- Renovate is held on npm 11 (`constraints` in `renovate.json`, plus the rule that stops it proposing npm 12)
  because npm 12 can't update a lock file that includes Tailwind's WebAssembly package (npm/cli#9800). Once an
  npm release includes the fix (npm/cli#9818), or CI and the Docker build move to a Node release that comes with
  npm 12, remove both; see `docs/dependencies.md`.

**Integrations**
- More dynamic-inventory plugins out of the box, and more notification services where people ask for them (Already shipping: AWS and
  Proxmox inventories; email, Pushbullet, Pushover, ntfy, Gotify, Discord, Slack, Teams and webhook alerts.)

## What Steerhouse will not do

- **Be exposed directly to the internet.** Steerhouse is built for a trusted network behind your own
  TLS-terminating reverse proxy. It will not grow its own TLS termination or public-facing hardening
  such as bot protection.
- **Be a hosted, multi-tenant service.** Projects separate content and access for one team or
  organisation; they are not a boundary between mutually hostile customers.
- **Sandbox hostile playbooks.** Running a playbook is code execution on the targets. Isolation protects
  runs from each other and protects the worker; it doesn't make it safe to let untrusted people run
  playbooks.
- **Show stored secrets.** Credentials, vault passwords and tokens stay write-only; there will be no
  "reveal" button.
- **Replace Ansible or its ecosystem.** Steerhouse runs `ansible-playbook` and `ansible-inventory` as they
  are. It won't fork Ansible, add a playbook language of its own, or install agents on managed hosts.
- **Become a general CI/CD system.** Pipelines, builds and approval workflows belong in your CI; Steerhouse
  gives CI an API to start and watch runs.
