# Assurance case

This document argues that Steerhouse meets its [security requirements](security.md). It describes the
threat model, identifies the trust boundaries, shows how secure design principles were applied, and lists
how common implementation weaknesses are countered, with pointers to the code and tests that back each
claim. The component overview is in [architecture.md](architecture.md).

The top-level claim is:

> **Deployed as documented, Steerhouse lets each user do only what their role in each project allows; it
> never discloses stored secrets except to the run that needs them; and a run cannot affect Steerhouse,
> its keys or other runs beyond the limits stated in [security.md](security.md).**

It rests on four arguments: the threat model is understood (1), every trust boundary is mediated (2),
the design follows secure design principles (3), and the implementation counters common weaknesses and
is continuously verified (4).

## 1. Threat model

**Assets**, most valuable first: SSH private keys, vault passwords, environment-variable credentials and
the secret-store login; the deployment's own keys (`CREDENTIAL_ENCRYPTION_KEY`, `AUTH_SECRET_KEY`,
`WORKER_TOKEN`, `METRICS_TOKEN`); the ability to run playbooks on managed hosts; playbooks, inventories
and run output (which can contain sensitive data); user accounts and sessions; the audit log.

**Actors and what they may try:**

| Actor | Trusted with | Threats considered |
| --- | --- | --- |
| Unauthenticated network client | Nothing | Guess passwords or API keys, forge cookies, cross-site requests, reach internal ports, exploit parsers. |
| Viewer | Reading a project's content | Read other projects, read secrets, change anything, run anything, escalate role. |
| Operator | Running playbooks in a project | Use another project's credentials, run as root without `runs:become`, read secret values through the API, attack the worker or other runs from inside a playbook; use the SSH key preview's fetch to reach internal services (SSRF), read arbitrary pages or run code in the API through its templating. |
| Project admin | Managing one project (members, sources, secrets) | Reach other projects; use a git remote, webhook or inventory source to reach internal services (SSRF) or run code in the API. |
| Global admin | Everything | Out of scope as an attacker (break-glass account); defended against account takeover via SSO (`SSO_ALLOW_ADMIN`). |
| API key holder (CI, dashboards) | One project, a fixed preset | Exceed the preset, reach other projects, act as an admin; read more than counts with a dashboard's `stats` key. |
| Hostile content | Nothing | A malicious git repository, inventory source response (NetBox, cloud API), playbook output or Galaxy content trying to execute code in the API, template code into runs, escape directories or exhaust resources. |
| Compromised worker | One claimed job at a time | Claim other jobs' secrets, write to the database, persist into the next run. |
| Network attacker between components | Nothing | Intercept outgoing traffic (webhooks, git, secret store, SSO). |

**Out of scope** (see [security.md](security.md#what-steerhouse-does-not-protect-against)): a malicious
global admin; anyone with access to the host, the Docker daemon, the database or the deployment's keys;
a trusted operator using a playbook to do harm on the targets (that is the product's purpose);
vulnerabilities in Ansible, its plugins or the managed hosts; deployments exposed directly to the internet.

## 2. Trust boundaries

| # | Boundary | What crosses it | How it is mediated |
| --- | --- | --- | --- |
| B1 | Browser / CI → reverse proxy → frontend nginx → public API | HTTP and WebSocket requests | TLS at the proxy; session cookie or API key on every route (`app/dependencies.py`, `app/api_keys.py`); per-route permission guard (`app/permissions.py`) and per-project resolution (`app/scoping.py`); Origin check on state-changing requests and WebSocket handshakes (`app/hardening.py`); login throttles; Pydantic request schemas (`app/schemas/`); text the database can't store (NUL, lone surrogates) refused on every route before anything else (`app/request_text.py`). |
| B2 | Public API → Postgres | SQL | SQLAlchemy with bound parameters; the database is on its own Docker network (`db`) and published only on `127.0.0.1`; workers are not on that network. |
| B3 | Worker → internal API | Claims, job descriptions with secrets, events, output | Separate ASGI app on an unpublished port (`app/internal_api.py`); shared `WORKER_TOKEN` compared in constant time, plus a per-claim token; `410 Gone` once a claim ends; uploads size-limited and validated; NUL and lone surrogates in JSON reports replaced with `?` before they are checked or stored (`WorkerReport`); workers sit only on the `workers` network. |
| B4 | Worker process → slot (playbook) | The job directory, environment, the run's own secrets | Optionally a per-slot nftables allowlist limiting the run to its inventory's hosts (`app/worker/egress.py`, self-tested at startup, lifted only after the sweep); a separate Linux user per slot with no capabilities, `no_new_privs`, no supplementary groups (`app/run_isolation.py`); the worker and each run's own process (`app/run_worker.py`) are non-dumpable (`app/process_hardening.py`), so a run can't read their memory or the worker token, or reopen the run process's message pipe to forge its events or result; the worker reads that pipe in bounded lines, so a misbehaving run process can't exhaust its memory; allowlisted environment (`app/subprocess_env.py`); sweep after every run. The worker container itself drops all capabilities except `SETUID`, `SETGID`, `CHOWN`, `KILL` and `NET_ADMIN`, has `no-new-privileges`, a read-only root filesystem and a PID limit (`docker-compose.yml`); nftables rules for the slot users reject connections to the API and cloud metadata, checked before the first run (`app/worker/egress.py`). |
| B5 | API → git remotes, webhooks, e-mail, push services | Outgoing connections chosen by project admins | Destination resolved and refused unless public or allowlisted, then connected to exactly the checked address with no redirects or proxy (`app/netguard.py`, `app/notifications/safe_http.py`); TLS verified against the real host name; git run with no config, hooks, helpers or `ext::`, with fsck, timeouts and size limits (`app/git_sync.py`). |
| B9 | API → SSH key pages (the run form's **Show SSH keys**) | GET requests whose URL people who may start runs choose (through the playbook and extra vars) | `https` on port 443 only; every resolved address must be public, with no allowlist; connected to exactly the checked address, TLS verified against the host name, no proxy; at most 3 redirects, resolved against the host name, each destination checked again and fetched on a new connection; a wall-clock deadline of 10 s per URL and 20 s per preview covering DNS (a bounded wait on 4 lookup threads; a hung lookup keeps its thread until the system resolver gives up), connect, TLS, headers and body (every network operation gets only the time left), and reading and walking the playbook (merge keys copy at most 10,000 entries, and a mapping that merges itself is refused; one budget of 5,000 plays, tasks and blocks, at most 100 plays); 5 URLs per preview; uncompressed pages only, 64 KB and 100 lines read (`app/safe_fetch.py`); only parsed keys returned (comments up to 200 characters), other lines counted; coarse error reasons; people only, 10 a minute each (counted when one starts), 2 at once on the server and 1 per person, audited with the hosts contacted, without keys or extra vars (`app/routers/ssh_key_preview.py`); `key:` filled in by a narrowed Jinja sandbox, never Ansible's templating (`app/ssh_key_preview.py`). |
| B6 | Inventory source / git repository / playbook output → API | Untrusted data | Size, count and nesting limits (`app/json_limits.py`, `app/inventory_sources.py`); safe YAML loading with a limit of 100,000 entries that merge keys may copy per file and self-merging mappings refused, everywhere YAML is read (`app/yaml_limits.py`); secret collection for a run or check reads each playbook and vars file the ways Ansible may (as JSON, and as YAML with libyaml and Ansible's tags; a file that reads as JSON both ways, the values of both readings hidden; tests check it takes all it would from Ansible's own loader's reading), so a file counts as empty only when Ansible can't read it either, and refuses such a file rather than skipping it (a whole-file vault playbook is decrypted and read with the limit too), and vars files (symlinked ones too, resolved within the snapshot) too large to look through (over 256 KiB, or 4 MiB together) or a playbook or vars file nested too deeply to read or look through, or holding a value Ansible's YAML reader can't turn into a date or number (a bad date, a number over 4,300 digits), an integer of more than 2,419 base-60 parts, the most one in YAML's own form can have within 4,300 digits (refused before it is built: building one takes time growing with the square of its length) or a number too big to turn into text, are refused rather than skipped (merge chains are followed without Python's stack), so the run or check stops with a reason naming the file, before a worker or an SSH certificate is involved; at most 250,000 YAML values (each value, list, mapping and alias reference in the playbook, the vars files and, with a vault password, whole-file vaults' content) are read for one run or check, counted for it alone as they are read, so reading stops at the limit and the run or check stops the same way, naming the file being read (`app/scrub.py`); saving a playbook refuses one over 1 MiB before reading it, and reads the rest as a run does (libyaml and Ansible's tags), at most 250,000 YAML values counted for that save alone, with a reason for a value that can't be read rather than a server error (`app/routers/playbooks.py`, the count in `app/yaml_limits.py`); the slow vault password checks one run's secret collection makes are counted for that run alone, each one Ansible would make (never relying on its shared cache of keys), and limited (`VAULT_CHECK_LIMIT`, 300 by default), past which the run stops with one reason before a worker or an SSH certificate is involved, and the keys Ansible keeps from them are dropped afterwards (`app/vault.py`); YAML nested too deeply is refused as invalid YAML; host and group names checked with Ansible's own parser; a source's variables holding a NUL or a lone surrogate dropped with a warning; source strings rendered `!unsafe` (`app/inventory_render.py`); tar snapshots unpacked with Python's `data` filter by the slot user; run output scrubbed (`app/scrub.py`), with vaulted values decrypted and decoded for that as Ansible decrypts and decodes them, wherever it does, inside whole-file vaults too (`app/vault.py`), and bytes that aren't UTF-8 left in anything a worker sends shown as `?`, as Ansible prints them, so runs and checks always report (`app/worker/client.py`). |
| B7 | API → secret store | Project-scoped secret reads | Paths built from the credential's project, never from the request; token or AppRole secret read from a file; optional single-use child token limited to one project (`app/secret_store.py`); TLS verified (custom CA supported). |
| B8 | Prometheus / Grafana → API metrics and analytics views | Counts and curated fields | Separate port with bearer token, throttled and audited (`app/metrics_api.py`); a read-only database role limited to the `analytics` views (`app/analytics.py`). |

### Attack surface

What an attacker can reach, from where, and what protects it. Each entry is detailed in
[interfaces.md](interfaces.md).

| Entry point | Reachable by | Main protections | Critical code paths |
| --- | --- | --- | --- |
| Web UI and HTTP API (port 8080 → 8000) | anyone who can reach your proxy | authentication on every route, per-project authorization, Origin check, throttling, CSP, input schemas | `app/dependencies.py`, `app/permissions.py`, `app/scoping.py`, `app/routers/` |
| Run output WebSocket | signed-in users and API keys | the same authentication and read permission, Origin check | `app/routers/runs.py` |
| Run counts (`GET /api/stats`) | signed-in users and API keys, including dashboards' `stats` keys | the same authentication, the caller's projects only, counts only (no names, hosts or output); a `stats` key reaches no other route (`tests/test_stats.py`, `tests/test_api_keys.py`) | `app/routers/stats.py`, `app/permissions.py` |
| Worker API (port 8001) | workers (not their runs: the egress filter refuses them) | `WORKER_TOKEN` (constant-time), per-claim tokens, size limits, not published | `app/internal_api.py`, `app/worker/egress.py` |
| Metrics (port 8002) | Prometheus | bearer token, throttled and audited, counts only, not published | `app/metrics_api.py` |
| Git repositories | whoever can push to a synced repository | SSRF guard, hardened git, size limits, data-only tar unpacking by the run user | `app/git_sync.py`, `app/run_worker.py` |
| Inventory source responses | whoever controls NetBox, a cloud account, or the plugin's API | runs only in isolated workers, bounded parsing, name checks, `!unsafe` rendering | `app/inventory_sources.py`, `app/inventory_render.py` |
| Playbook checks (ansible-lint) | operators, and whoever can push to a synced repository | run only in isolated workers like playbooks (ansible-lint loads module, collection and a repository's own rule code), no secrets; its config is always passed explicitly (no search of parent directories), and a repository's config can't make it write files or load rules from outside the repository; findings private to the requester; size, time and concurrency limits | `app/run_worker.py`, `app/lint.py` |
| Playbooks, roles, collections | operators and Galaxy publishers | per-slot Linux users, sweep after each run, no keys or database on workers | `app/run_isolation.py`, `app/worker/` |
| Notification destinations | project admins (choosing URLs) | SSRF guard, no redirects, TLS verification | `app/netguard.py`, `app/notifications/` |
| SSH key preview (`POST /api/runs/ssh-keys`) | people who may start runs in a project, and whoever controls a public key page | public `https` on 443 only (no allowlist), redirects re-checked on new connections, wall-clock time limits, uncompressed pages, size and count limits, parsed keys only, coarse error reasons, throttled, 2 at once, audited; templating in a narrowed Jinja sandbox with size limits and a per-preview budget | `app/safe_fetch.py`, `app/ssh_key_preview.py`, `app/routers/ssh_key_preview.py` |
| Secret store | whoever controls the store or its network | per-project paths built server-side, TLS, short-lived child tokens | `app/secret_store.py` |
| The release pipeline | the maintainer, GitHub Actions | protected `main`, pinned actions, Trivy gate, keyless signing | `.github/workflows/docker-publish.yml` |

The threats, boundaries and countermeasures in this document are reviewed whenever a feature adds an
entry point or changes one of these paths (the pull request says so), and at each release.

## 3. Secure design principles

The principles below are Saltzer and Schroeder's, plus the additional ones the OpenSSF badge lists.

- **Economy of mechanism.** One authorization path: a coarse permission guard on every route plus
  `app/scoping.py` resolving every project-owned resource. One queue (Postgres rows, `app/queue.py`), one
  source of truth for run output (`app/run_log.py`). Dependencies are kept small and pinned.
- **Fail-safe defaults.** Access is denied unless a guard grants it, and a test fails if a route has no
  guard (`tests/test_rbac.py::test_every_route_carries_a_permission_guard_or_is_explicitly_public`).
  Production mode refuses default secrets; outgoing connections to private addresses are refused unless
  allowlisted; a worker that can't isolate runs refuses to start; failing inventory sources and an
  unreachable secret store fail the job rather than quietly continuing.
- **Complete mediation.** Every request is authenticated and authorized, including WebSocket streams
  (`tests/test_rbac.py::test_websocket_requires_auth_permission_and_valid_origin`) and every internal API
  call. Sessions are re-checked against the user's current `session_version` on each request.
- **Open design.** The code, this case and the threat model are public. Security relies on keys, not on
  the secrecy of the design.
- **Separation of privilege.** Running a playbook needs the operator role in that project and a credential
  from that project; running as root needs a separate `runs:become` permission (without it a run
  carries `ansible_become: false`, which outranks the playbook's and the inventory's own `become`; a task
  that calls `sudo` itself is bounded by the target's sudo rules); an SSH key that can run
  playbooks is a different credential kind from inventory-source variables.
- **Least privilege.** Per-project roles; API keys with one project and a fixed preset; workers without
  database access or keys; one unprivileged user per slot, refused by the API and cloud metadata;
  containers with dropped capabilities and read-only filesystems; a Grafana role that can read only curated views; secret-store policies limited to
  Steerhouse's prefix and, optionally, one project per child token.
- **Least common mechanism.** Each run has its own directory, home, SSH connection cache and slot user; each
  project its own secret-store subtree. What runs still share is listed in [security.md](security.md).
- **Psychological acceptability.** Secure options are the defaults; denials explain what is missing;
  two-factor sign-in is one page; the UI never asks users to copy secrets out of Steerhouse.
- **Limited attack surface.** Only the frontend's port needs to be published. The internal API and
  metrics ports are separate apps that are never proxied; there is no shell, no file browser and no
  "reveal secret" endpoint.
- **Input validation with allowlists.** Request schemas constrain types, lengths and ranges; names use
  allowlisted character sets; URLs are limited to allowlisted schemes; plugin configs to allowlisted
  plugin types (see section 4). Text the database can't store (a NUL character or a lone surrogate) is
  refused by one check that every public route runs first, before sign-in and before the database, in the
  path, the query string and a JSON body's values and keys at any depth, a body only on routes that
  take one (`app/request_text.py`; headers and cookies can't bring either character into storage); the
  worker API replaces it with `?` in every JSON request body through one base form (`WorkerReport` in
  `app/internal_api.py`, one walk per body, the forms nested in it included), and inventory sources drop
  variables holding it (`app/inventory_sources.py`). The walks take time and memory linear in the
  number of values whatever their nesting. Neither API's 422 carries the "input" or "ctx" fields
  (what was sent), and the text check's and the worker API's own messages are fixed; a field's own
  validation message can still quote part of what was sent (an invalid e-mail address's reason, say).
  A test fails if a public route lacks the check, a route's body as served differs from what the
  check reads, or a worker route's body isn't a WorkerReport (`tests/test_text_check_coverage.py`).

## 4. Countering common implementation weaknesses

Mapped to the [OWASP Top 10 (2021)](https://owasp.org/Top10/) and the
[CWE Top 25](https://cwe.mitre.org/top25/):

| Weakness | Countermeasures |
| --- | --- |
| **Broken access control** (A01; CWE-862, CWE-863, CWE-639 IDOR, CWE-352 CSRF) | Guards on every route and project scoping that answers 404 for resources in other projects (`app/scoping.py`); a full role × route permission matrix (`tests/test_rbac.py::test_permission_matrix`); an IDOR matrix that every project-scoped route with an id must be part of (`tests/test_projects.py::test_every_project_scoped_route_with_an_id_is_covered_by_the_idor_matrix`); Origin check plus `SameSite=Lax` cookies against CSRF; API keys can't be admins (`app/api_keys.py`). |
| **Cryptographic failures** (A02; CWE-327, CWE-916, CWE-798) | Argon2id for passwords (`app/crypto.py`); HMAC-SHA-256 signed cookies; Fernet for secrets at rest; SHA-256 for 256-bit API keys; no SHA-1, MD5 or DES in security functions; TLS certificate and host-name verification on all outgoing TLS; no hard-coded production secrets (production mode refuses the development defaults). |
| **Injection** (A03; CWE-89, CWE-78, CWE-79, CWE-94, CWE-1336) | SQL through SQLAlchemy with bound parameters (the few formatted statements use constants or quoted identifiers in the operator CLI); every subprocess gets an argument list, never a shell (no `shell=True` anywhere); React escapes output, run logs are converted by `ansi_up` with HTML escaping on, and the Content-Security-Policy blocks inline and third-party scripts if something slips through; Jinja injection from inventory data is prevented by `!unsafe` rendering; the SSH key preview fills in playbook text only in Jinja's sandbox with globals, calls, attribute access to anything but dict keys, `**`, `%` and template statements refused and a few text filters (`tests/test_ssh_key_preview.py`); YAML is loaded with a `SafeLoader` subclass that limits merge keys (`app/yaml_limits.py`). |
| **Insecure design** (A04) | The threat model and trust boundaries above; run isolation designed in (Phase 4C) rather than added afterwards; security-relevant decisions reviewed in each pull request. |
| **Security misconfiguration** (A05) | Production mode refuses insecure defaults (`app/config.py`); the frontend's nginx sends a strict Content-Security-Policy (scripts only from the app's own origin, no framing, no plugins), `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, COOP and a restrictive `Permissions-Policy` (`frontend/docker/nginx.conf`, checked by the runtime smoke test); compose publishes Postgres, OpenBao and metrics only on `127.0.0.1`; the API and frontend containers run as non-root users, and the worker starts as root only to run each slot as its own unprivileged user, with every other capability dropped; base images are pinned by digest. |
| **Vulnerable and outdated components** (A06; CWE-1104) | Locked dependencies (`uv.lock`, `package-lock.json`); `pip-audit` and `npm audit` in CI; Renovate for Python, npm, Docker and GitHub Actions; GitHub Actions pinned by commit hash. |
| **Identification and authentication failures** (A07; CWE-287, CWE-307, CWE-384) | Per-user and per-address throttles for passwords, TOTP, API keys and SSO (`app/hardening.py`), with lockouts audited and alerted; TOTP with replay protection, passkeys (WebAuthn: single-use challenges of five minutes, origin and relying-party checks, a signature counter that may not go back; `app/passkeys.py`, fuzzed by `fuzz/fuzz_properties.py`) and single-use recovery codes (`app/totp.py`); removing a second factor needs the password and a current one; `REQUIRE_ADMIN_2FA` makes admins use one; session versioning ends sessions on password and 2FA changes; SSO state and nonce checks and ID-token verification (`app/oidc.py`, `app/sso_common.py`); an optional GitHub org/team gate, checked at every sign-in and failing closed (`app/github_login.py`). |
| **Software and data integrity failures** (A08; CWE-502, CWE-345) | No pickle or unsafe deserialization; git commits pinned per run and snapshots checked by size and hash by the worker; tar snapshots unpacked with the `data` filter; JSON from plugins parsed with bounded nesting (`app/json_limits.py`). |
| **Logging and monitoring failures** (A09; CWE-778) | Audit log for sign-ins, denials, run activity and configuration and secret changes (`app/audit.py`); security alerts for login attacks and failing refreshes; Prometheus metrics and Grafana dashboards. Secrets are never logged: they are scrubbed from run output, and stored values are never returned. |
| **Server-side request forgery** (A10; CWE-918) | `app/netguard.py`: resolve, refuse non-public addresses unless allowlisted (IPv6 forms that carry an IPv4 address, such as NAT64's `64:ff9b::/96`, are judged by that address), connect to the checked address, no redirects or proxies; the same for git remotes. The SSH key preview, which people who may start runs can trigger, allows no private address at all, `https` on port 443 only, follows at most 3 redirects, checking each destination again and opening a new connection for it, and gives the same coarse reason for names that don't resolve, non-public addresses and unreachable servers (`app/safe_fetch.py`, `tests/test_safe_fetch.py`). Cloud metadata is disabled for inventory refreshes (`AWS_EC2_METADATA_DISABLED`), and runs and refreshes can't reach it or the API at all (`app/worker/egress.py`). |
| **Path traversal** (CWE-22) and **unrestricted upload** (CWE-434) | Storage paths are built from database ids, not request data (`app/storage.py`); symlinks escaping a repository are refused at sync, and again when a run's or check's secrets are collected (links inside it are followed there, within the snapshot only, never on disk); snapshots unpacked with the `data` filter; upload, repository and output sizes are limited. |
| **Resource exhaustion** (CWE-400, CWE-770) | Size limits on internal API uploads (4 MiB per request), playbooks, inventory-source output and git repositories, run timeouts (2 h default, 24 h maximum), git and refresh timeouts and size limits, playbook checks (1 MiB, 2 min, two at once, one queued per person), SSH key previews (10 a minute per person, 2 at once per server and 1 per person, 64 KiB of extra vars, merge keys and walking of the playbook bounded, 5 URLs, a wall-clock 10 s per URL and 20 s per preview, uncompressed pages of at most 64 KB and 100 lines, bounded templating with a per-preview budget on renders and values), PID limits on workers, bounded JSON nesting, YAML merge keys copying at most 100,000 entries per file wherever YAML is read (`app/yaml_limits.py`), at most 250,000 YAML values read when finding a run's or check's secrets or saving a playbook, counted for each run, check or save alone as they are read so reading stops at the limit (`app/yaml_limits.py`, `app/scrub.py`), playbooks over 1 MiB refused on saving before they are read, symlinks followed when collecting a repository's vars files (each link resolved once, each folder walked at most twice, each file named by its real path, a file holding a NUL byte (never a whole-file vault) skipped after reading at most 256 KiB and one byte of it, so the time and memory taken are in proportion to the stored copy's size whatever its shape: loops, long chains of links or linked folders, deep trees), throttled authentication, vault password checks before a run (`VAULT_CHECK_LIMIT`, 300 by default, counted per run; the keys Ansible keeps from them dropped after each run's secrets are found), a 30-second deadline on finding a run's or check's secrets, and a worker that waits 40 seconds for a job and then ends the run with a reason instead of asking again. |
| **Memory-safety weaknesses** (CWE-787, CWE-125, CWE-416) | Steerhouse is written in memory-safe languages (Python, TypeScript). |

## 5. Verification evidence

- **Automated tests** on every pull request and nightly on `main`: over 900 backend tests on Postgres with a CI-enforced
  branch-coverage floor of 80% (`backend/scripts/check_branch_coverage.py`), including authorization
  matrices, cross-project tests, real `ansible-playbook` and `ansible-inventory` runs, and isolation
  tests run as root in the worker image; and frontend tests (Vitest and Testing Library) that drive every
  page through the real routing and permission checks against a fake API, with a CI-enforced statement
  coverage floor of 80%.
- **Static analysis**: CodeQL (Python and TypeScript) on every pull request and weekly; ruff with security (bandit), correctness and style rules; TypeScript in strict mode with extra checks; oxlint with correctness, suspicious, React and accessibility rules; warnings fail CI, and the test suite treats Python warnings as errors.
- **Fuzzing**: Atheris drives the Hypothesis properties for secret scrubbing, vault encryption, inventory
  rendering and secret collection (which may raise only the YAML merge limit's refusal) on every pull request that touches the backend (`backend/fuzz/`).
- **Supply chain**: OpenSSF Scorecard weekly; dependency audits in CI; Renovate; digest-pinned images and
  hash-pinned actions; secret scanning with push protection on the repository. Releases are built by a
  workflow that refuses images with fixable HIGH or CRITICAL vulnerabilities (Trivy), attaches SBOM and SLSA
  provenance, and signs images and checksums keylessly with cosign ([verifying-releases.md](verifying-releases.md));
  the frontend build is reproducible.
- **End-to-end checks** in CI against the runtime images (`.github/workflows/docker-build.yml`): startup
  refusals, metrics, analytics roles, Grafana dashboards, secret-store outages and inventory refreshes.
- **Process**: protected `main` with required checks; security-sensitive changes called out in pull
  requests (see [CONTRIBUTING.md](../CONTRIBUTING.md)); vulnerability handling as in
  [SECURITY.md](../SECURITY.md).

This case is updated when the design changes; a claim here that no longer matches the code is a bug.
