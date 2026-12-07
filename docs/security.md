# Security requirements

This page says what you can and cannot expect from Steerhouse in terms of security. The reasoning behind it
(threat model, trust boundaries, design principles and how common weaknesses are countered) is in the
[assurance case](assurance-case.md). To report a vulnerability, see [SECURITY.md](../SECURITY.md).

## Intended deployment

Steerhouse is meant to run on a **trusted network**, behind a reverse proxy that terminates TLS, for a team
that already trusts each other with the infrastructure it manages. It is **not** designed or tested to be
exposed directly to the public internet. The rest of this page assumes that deployment, with
`ENVIRONMENT=production` set and the advice in the README's "Running it securely" section followed.

## What Steerhouse is designed to guarantee

**Authentication and sessions**

- Every API route, apart from health checks and the sign-in flow, requires a signed-in user or an API
  key (the workers' internal routes require the worker token). A test fails if a route is added without an
  access check.
- Passwords are stored as Argon2id hashes. Sign-in failures are throttled per user and per client address,
  and repeated failures are audited and can raise an alert. The address comes from proxy headers only when
  a trusted proxy sent them (`TRUSTED_PROXIES` on the frontend, `TRUSTED_PROXY_HOSTS` on the API).
- Optional two-factor sign-in for password logins: passkeys (WebAuthn, bound to `PUBLIC_URL`'s host, with
  the authenticator's signature counter checked so a cloned authenticator is refused) or TOTP authenticator
  codes, plus single-use recovery codes. Turning a second factor off takes the password and a current
  second factor. `REQUIRE_ADMIN_2FA=true` holds admins without one on a setup page (enforced by the API). Single sign-on (OpenID Connect, GitHub) relies on the provider's MFA, and never signs in a global
  admin unless `SSO_ALLOW_ADMIN=true`.
- Session cookies are signed (HMAC-SHA-256), `HttpOnly`, `SameSite=Lax` and `Secure` when
  `COOKIE_SECURE=true`. Changing your password or turning on two-factor sign-in ends your other sessions, an
  admin resetting your password, two-factor login or deactivating you ends all of them; signing out deletes the cookie in that browser. State-changing requests
  and WebSocket handshakes from another origin are refused.
- The web app is served with a strict Content-Security-Policy and other browser hardening headers
  (no framing, no MIME sniffing, no referrer). HSTS is up to your TLS-terminating proxy.
- API keys carry 256 bits of entropy, are stored only as hashes, belong to exactly one project with a fixed
  preset (trigger, read-only or stats), can expire, and are never global admins. A stats key reads only run
  and worker counts (`GET /api/stats`), so a dashboard that keeps it in plain text can't leak run output
  with it; the online worker count it sees is shared by all projects. A key can be limited to source
  addresses (checked on every request) and to the playbooks and inventories it may start runs of. A trigger key can run commands
  through its runs' extra vars (Ansible templates them), like an operator, though never with become. A key
  works only while its creator is active and may still manage that project's keys, and creating one needs
  the current password (or an SSO sign-in within 15 minutes).
- Production mode refuses to start with the default admin password, auth secret, database password or
  worker token.

**Authorization**

- Access is role-based and per project (admin, operator, viewer), plus a global admin. Every resource is
  resolved through the caller's project memberships, so content in a project you don't belong to can't be
  read, changed or run, even by id. Denials are audited.
- Secrets are write-only through the API: credential values, vault passwords, webhook URLs and push tokens
  are never returned once stored.

**Secrets**

- Stored secrets (SSH keys, environment-variable credentials, vault passwords, notification tokens, TOTP
  secrets) are encrypted at rest with Fernet (`CREDENTIAL_ENCRYPTION_KEY`), or live in OpenBao / HashiCorp
  Vault and are read only when a run starts.
- A run receives only its own secrets, delivered by the API to the worker that claimed it. Workers have no
  database access and no encryption key.
- Known secret values are removed from run output before it is stored or streamed (best effort; see below).

**Running playbooks**

- Playbooks run only in worker containers, each worker slot as its own unprivileged Linux user. A run cannot
  read the worker's token, memory or environment, or another slot's files, environment, memory or
  processes, and nothing it leaves behind survives into the slot's next run. A production worker refuses to
  start if it can't isolate runs this way.
- A run uses the playbook, inventory and git commit as they were when it was started.

**Untrusted input**

- Input from users, git repositories, dynamic inventory sources and other services is validated against
  allowlists and size limits, and strings from inventory sources are never templated by Ansible.
- Text the database can't store, a NUL character or half of a two-part character (a lone surrogate), is
  never stored: the API refuses it in the path, the query string and a JSON body (values and keys, at any
  depth) of every route, the workers' API replaces it with `?` in their JSON reports, and a dynamic
  inventory variable holding it is dropped. Headers and cookies aren't checked: they can't carry half a
  character, the web server refuses a NUL in them, and the only header kept, a trusted proxy's
  `X-Real-IP`, is stored (in the audit log) only after it is read as an IP address. A body sent to a route
  that takes none isn't read at all.
- Outgoing connections that a user can point somewhere (webhooks, git remotes) are refused for loopback,
  private and link-local addresses unless the deployment allowlists them, are checked after DNS resolution,
  and don't follow redirects. The one exception, the SSH key preview's key pages, is narrower still:
  public `https` addresses on port 443 only, with no allowlist, and at most 3 redirects, each checked
  again (see below). TLS certificates are verified on every outgoing TLS connection (webhooks,
  e-mail, git over https, OpenBao, SSO providers).

**Accountability**

- Sign-ins, permission denials, run activity, configuration and secret changes, and edits to playbooks and
  inventories are recorded in the audit log (kept for `AUDIT_RETENTION_DAYS`, 365 by default): playbook
  content only as a SHA-256, host variables only by name. Metrics and analytics views expose counts and
  curated fields, never secrets or run output.

## What Steerhouse does not protect against

- **Trusted operators.** Anyone who may run a playbook can run any command on its targets and inside the
  worker's slot, and can read every secret the run uses (for example by printing it in a task). Give the
  operator role only to people you would trust with the hosts themselves.
- **Project admins and source owners.** Project admins can change git sources and dynamic inventory
  sources, whose plugins and Jinja run in workers. Whoever can push to a synced git repository or write a
  project's subtree in the secret store controls what that project runs and with which keys.
- **Shared worker resources.** Runs on the same worker share its network, kernel, CPU and memory, and can
  see the list of processes and their command lines. They can't reach the API's container or cloud metadata
  services, but anything else the worker can reach, they can: other containers on the workers' network, the
  Docker host and the ports it publishes, a proxy set in `HTTP_PROXY`. On Docker Swarm or Kubernetes, where
  the API may answer on more addresses than its name resolves to, add those networks to
  `WORKER_BLOCKED_NETWORKS`.
- **Secret scrubbing is best effort.** Transformed or unknown secrets can appear in run output; `no_log:
  true` and Ansible Vault remain the primary controls.
- **Holders of the deployment's keys.** Anyone holding `CREDENTIAL_ENCRYPTION_KEY` can decrypt every stored
  secret (with the key wrapped by the secret store's Transit engine, `CREDENTIAL_ENCRYPTION_KEY_WRAPPED`, they
  need the store's approval too; the unwrapped key still sits in the API process's memory), and anyone holding `WORKER_TOKEN` can claim runs and receive their secrets. Anyone with access to
  the host, the Docker daemon or the database is outside Steerhouse's protection.
- **The network around it.** Steerhouse does not terminate TLS itself; the reverse proxy must. Exposing it to
  the internet, or skipping `COOKIE_SECURE=true` behind HTTPS, is unsupported.
- **The targets and Ansible itself.** Vulnerabilities in Ansible, its collections, inventory plugins or the
  managed hosts are outside Steerhouse; keep them up to date.

## Details by feature

- **Playbooks are code execution.** Anyone allowed to run a playbook can run arbitrary commands on the targets, and inside the worker container that runs it. Workers have no database access and no encryption key: the API hands each run only its own secrets. Each worker slot runs its playbooks as a Linux user of its own, with no capabilities. A run cannot read the worker's memory or environment (and with them its `WORKER_TOKEN`) or signal it, and it cannot read the files, environment or memory of runs on other slots. After every run, everything that user still runs is killed and its files, message queues, shared memory and semaphores are deleted, so nothing carries over to the slot's next run (which may belong to another project). Each run also has its own SSH connection cache. What runs still share: the worker's network (everything it can reach except the API and cloud metadata, see the next point), its kernel, CPU and memory, the list of running processes and their command lines, and the read-only application code. A production worker refuses to start if it cannot isolate runs this way. Only give the operator role and project access to people you would trust with the rest.
- **Runs can't reach the API or cloud metadata.** Only the worker itself talks to the API, so it installs nftables rules in its own network namespace that reject every connection from the slot users to the API's addresses (any port: the public API, the internal worker API, metrics), to cloud metadata services (`169.254.0.0/16`, `100.100.100.200`, their IPv6 and NAT64 forms) and to IPv6 link-local addresses. That covers playbook runs, inventory refreshes and playbook checks. The worker follows the API to a new address when its container is recreated, and before its first run checks that a slot user really is refused where the worker itself gets through. It needs the `NET_ADMIN` capability for this, which reaches only its own network namespace; runs never hold it and can't read or change the rules. A production worker that can't install them refuses to start. `WORKER_ALLOW_CLOUD_METADATA=true` lets runs use the host's cloud identity (an instance profile or managed identity); `WORKER_BLOCKED_NETWORKS` blocks more addresses; `WORKER_EGRESS_FILTER=false` turns the rules off, for workers whose network is restricted some other way. Workers report whether their filter is in place: one without it raises the "Worker egress not filtered" alert and shows "egress open" on the Workers page.
- **Runs can be limited to their inventory's hosts.** On an inventory set to **Only its hosts**, the
  worker gives the run's slot user an nftables table of its own before the run starts: its hosts' addresses
  (any port), the first jump host of each, the inventory's extra entries and DNS, nothing else (ICMP
  included), until the slot has been swept. The blocklist above still wins. A run whose hosts' addresses
  can't be known before it starts (templated, or a connection plugin Steerhouse can't read), or don't
  resolve, doesn't start. It doesn't stop: data sent over DNS through the allowed resolver; a managed host
  used as a stepping stone (the run controls it); two concurrent runs talking over abstract Unix sockets,
  which nftables can't see; a name whose addresses change mid-run. Connections made through a
  `ProxyCommand`, a repository's `ansible.cfg`, `group_vars` or `host_vars`, `delegate_to` or `add_host`
  to hosts outside the inventory are refused unless listed, so they fail closed.
- **Runs check SSH host keys.** Each inventory has a host key mode. `accept_new` (new inventories) trusts the keys the inventory holds and learns a host's key on first contact, so a run fails when a known host's key changes; `strict` trusts only keys a project admin pasted or confirmed; `off` (inventories created before host key checking existed, until an admin turns it on) doesn't check. A checking run gets its inventory's keys in a known_hosts file of its own, and its ssh options come first on ssh's command line as an extra var, which outranks every inventory, group, play and task variable: inventory vars such as `ansible_ssh_common_args: -o StrictHostKeyChecking=no` or `ansible_host_key_checking: false` can't turn the checks off. On isolated workers the same checks apply to jump hosts (ProxyJump). Only project admins change the mode or the keys. **Scan host keys** runs `ssh-keyscan` in a worker slot (as the slot's user, behind the worker's egress filter, so it can't probe the API or cloud metadata); what it returns is only shown, and an admin trusts a key from the stored scan, never from what the browser sends. What it doesn't cover: a playbook can still run its own ssh or rewrite its run's known_hosts (playbook authors are trusted, see above); connections other than ssh (network_cli, winrm, local) aren't checked; and a key learned on first contact is only as good as that first connection. Learned keys come from a file the playbook can write, so the API keeps only keys for addresses its own hosts connect to that had no key yet; an operator could still plant a key for such a host. `strict` mode closes that: it ignores keys nobody confirmed.
- **Global admins are local only.** Single sign-on will not sign in a global admin unless you explicitly set `SSO_ALLOW_ADMIN=true`, so password login stays your break-glass.
- **GitHub sign-in can be limited to your org or teams** (`GITHUB_ALLOWED_ORGS`, `GITHUB_ALLOWED_TEAMS`). Without them, anyone whose verified GitHub email matches a user you created can sign in as that user. Team-granted project memberships (`GITHUB_TEAM_ROLE_MAP`) follow GitHub at each sign-in; someone removed from a team keeps them until their session ends (at most 8 hours).
- **With several OpenID Connect providers, the weakest one sets the bar for first sign-in.** An account is
  linked by an email its provider says is verified, so a provider that lets people claim any address (open
  registration, a social login) can claim an account that no one has linked yet. An account links to one
  provider and no other can sign it in afterwards; `allowed_email_domains` narrows a provider to your domains.
  Each provider has its own callback URL, state cookie, signing salt and signed slug, so a cookie or ID token
  from one is refused at another.
- **OpenID Connect groups can grant project roles** (`OIDC_ROLE_MAP`, read from the ID token's `OIDC_GROUPS_CLAIM`). They follow the provider at each SSO sign-in; someone removed from a group keeps the role until their session ends (at most 8 hours). A groups claim that is malformed or replaced by a lookup pointer refuses the sign-in. The map never grants the global admin role.
- **Notifications send metadata, not output.** Messages to Discord, Slack, Teams, webhooks, email, Pushbullet, Pushover, ntfy and Gotify carry names, statuses, counts and failed task/host names, never secrets or task output. Webhook URLs and push tokens are stored encrypted and never returned by the API. Webhooks can't reach loopback, private or link-local addresses (checked after DNS resolution, connecting only to the checked address, no redirects) unless the deployment allowlists them in `NOTIFY_ALLOWED_PRIVATE_HOSTS`.
- **The SSH key preview fetches key pages for people who may start runs.** **Show SSH keys** on the run form
  (`POST /api/runs/ssh-keys`) reads the playbook's `authorized_key` tasks and, when `key:` is a URL, has the
  API container fetch it. More people can start runs than can choose webhooks or git remotes, so this
  request is kept tighter than those (`app/safe_fetch.py`): `https` on port 443 only, every address the
  name resolves to must be public (no allowlist at all, so it can't be used to probe the local network,
  IPv6 forms carrying an IPv4 address judged by that address), the connection goes to exactly the checked
  address with the certificate checked against the host name, no proxy, at most 3 redirects resolved
  against the host name and each new destination checked again on a connection of its own (a new TLS
  handshake and certificate check for every host name), at most 5 addresses per preview. Time is a
  wall-clock limit of 10 seconds per address and 20 per preview, from the name lookup through connecting,
  the TLS handshake, the headers and the body: lookups run on 4 lookup threads with a bounded wait (a
  lookup that hangs keeps its thread until the system resolver gives up, but the preview stops waiting
  for it at the deadline), and every network operation gets only the time that is left, so a server
  trickling bytes can't hold a request open. The same 20 seconds also cover reading and walking the
  playbook, which is bounded as well: YAML merge keys (`<<`) may copy at most 10,000 entries while it
  is read (a mapping that merges itself counts as too many), and one budget of 5,000 plays, tasks and
  blocks (at most 100 plays) covers every pass over it, so repeated aliases can't multiply the work;
  past that it says the playbook is too large to preview fully. An address written as the host gets
  brackets in `Host` when it is IPv6 and is never sent as an SNI name.
  Only uncompressed pages are accepted (`Accept-Encoding: identity`; any other `Content-Encoding` is
  refused), so the 64 KB and 100 line limits apply to the bytes received. Only parsed keys come back: type,
  fingerprint, and as the comment up to 200 characters of text from lines that parse as keys; other lines
  are counted, never returned, so it can't be used to read pages. The reasons given are coarse on purpose
  (an unresolvable name, a non-public address and an unreachable server get the same answer), so the
  answers can't be used to map names and addresses. People only (no API keys), with the permission to
  start runs in the playbook's project, at most 10 previews a minute each (counted when one starts),
  at most 2 running at once on the server and 1 per person (others are told to try again); audited with the playbook, the host names contacted
  (redirects included) and counts only. `key:` is filled in
  with Jinja's sandbox, not Ansible's templating: no lookups, globals, function or method calls or template
  statements, a few text filters, lists and mappings never written out as text (a key or URL built from
  one is refused, not fetched), `*` only for numbers and for text or lists within the size limit, size
  limits on templates and results, and one budget per preview on renders and on values visited (YAML
  aliases can't make it expand a value exponentially), so neither the playbook nor
  the extra vars can make the API run code or read files (`app/ssh_key_preview.py`). The preview starts,
  pins and blocks nothing.
- **Git sources are fetched in the API container, never run there.** Project admins choose the remote, so the API checks it like a webhook (non-public addresses only when allowlisted in `GIT_ALLOWED_PRIVATE_HOSTS`, connecting to the checked address, no redirects, no proxy) and runs git with no system or user config, no hooks, no credential helpers or prompts, https/ssh only (never `ext::` or local paths), fsck on every fetch, no submodules, a timeout and size limits. Tokens and deploy keys exist only in a private temporary directory for one command. A token can also be a reference into the secret store (read at each sync and test, never stored; only members who may list the project's secrets see where it lives); it is sent to the source's server, so whoever controls the source's URL receives it, and only project admins set either. SSH remotes need a host key an admin confirmed. Commits whose symlinks point outside the repository are refused; symlinks inside it are kept as they are, so Ansible follows them in the run (and so does collecting the secrets to hide, below). A run of a synced playbook gets its commit as a tar that the worker checks against the job's size and hash; the run's own process (the slot's user) unpacks it with Python's `data` tar filter, so nothing lands outside the run's directory (no `..`, absolute or escaping links, devices or setuid bits). Git still parses the untrusted repository inside the API container (as its unprivileged user); keep git up to date.
- **YAML is read with a limit on merge keys.** A merge key (`<<: *base`) copies the merged mapping's
  entries while a file is read, so a small file whose mappings merge mappings that merge each other could
  make the API copy millions of entries, holding up every request while it does. Everywhere Steerhouse
  reads YAML (saving a playbook, git sync, preparing a run or a playbook check, Galaxy requirements and
  installed roles' metadata, inventory source settings, a repository's ansible-lint settings and the SSH
  key preview), merge keys may copy at most 100,000 entries per file (per document of a multi-document
  file; the SSH key preview: 10,000),
  counted before anything is copied, and a mapping that merges itself, directly or through others, is
  refused too (`app/yaml_limits.py`). This bounds the copying that merges cause, not reading itself: the
  YAML library's parsing still takes longer the larger a file is (some seconds for a megabyte of YAML),
  merges or not, so the size limits on each input are what bound that (and, when collecting a run's or
  check's secrets and saving a playbook, the limit on YAML values below). Saving such a playbook, Galaxy
  requirements or an inventory source is refused as invalid YAML; git
  sync skips the file and says so in its warnings; installed roles'
  metadata is skipped. Collecting the secrets to hide from a run's or a check's output refuses such a
  file rather than skipping it: Ansible may still read it, and its secrets would then not be hidden. The
  run ("not run: ...") or check ("not checked: ...") stops before a worker gets it, with a fixed reason
  naming the file (its repository path, or "the playbook"), never the YAML library's message, which
  could quote the file (vault-encrypted files are decrypted before they are read); a run stopped this way
  gets no SSH certificate. The playbook is read for this even when the run has no vault password, and a
  playbook that is a whole-file vault is decrypted with the run's vault password and read with the limit
  too (only for the limit: what its output hides is unchanged). The vars files read are every file Ansible
  reaches anywhere below a folder named `group_vars`, `host_vars`, `vars` or `defaults`, wherever that
  folder is, in the unpacked commit. That takes in a role's `vars` and `defaults` wherever Ansible finds the
  role (a `roles/` folder, a folder an `ansible.cfg` names with `roles_path`, beside the playbook or the
  role that depends on it, by a path, or in a collection kept in the repository) without reading
  `ansible.cfg`, and the files a role loads by name from folders below them; a file in such a folder that
  Ansible never uses is read too, which only hides a few more values. Symlinks are included: links are
  resolved against the stored copy's own list of files, never on disk, as the worker unpacks it (its
  unpacking tidies `..` and `.` out of names and link targets, so `x/l/../q` becomes `x/q` and an empty
  target `.`) and the way Linux would then resolve them in the run's directory. Each file is read once and
  counts toward the limits. It is named by its real path in the stored copy (the file a link leads to, not
  the link), so the names add up to no more than the stored copy itself: the path Ansible sees can be far
  longer (in a chain of folders, each linking to the next, every file's path holds the whole chain). A file
  is read through any number of links: Linux opens a path through at most 40, but Ansible opens some folders
  by their real path first (a role's folder, say), so it can read a file further down than that, and reading
  one it can't open only hides a few more values. Only a link to nothing or a loop of links (a chain that
  never ends) is skipped, as there is nothing to read; each folder is walked at most twice, once reached
  from below one of those four folders and once from elsewhere, each link is resolved once, and only paths
  the stored copy holds are kept, so collecting takes time and memory in proportion to the stored copy's
  size, whatever its shape: folder loops, many links to the same folders, long chains of links or of linked
  folders, deep folders. A link that resolves outside the repository, or a stored copy that git would never
  write (a name leading outside, a hardlink, device or pipe, an entry stored inside a link or a file, a name
  stored twice as different things), stops the run or check the same way, naming the path, with newlines and
  other unprintable characters in it escaped. This doesn't catch every stored copy the worker refuses to
  unpack: some loops of links (a link into `a -> b -> a`, say) are skipped here, but make the worker's
  unpacking fail, and the run then fails in the worker, after its SSH certificate was issued but before
  anything runs or is shown. Vars files too large to look through stop the run or check the same way: one
  over 256 KiB, or more than 4 MiB of them together (and files holding too many values to read in time,
  below). So does a playbook or vars file nested too deeply to read or to look through for secrets
  (Python's recursion limit, which aliases can reach in a short file):
  "`<file>` can't be read: nested too deeply". A long chain of merges doesn't count as deep: merges are
  followed without using Python's stack. Each file (the playbook, a vars file, a whole-file vault's content)
  is read there the ways Ansible reads it (ansible-core's `from_yaml`): as JSON, whatever its name, with
  the rules of Ansible's JSON reader (its forms `{"__ansible_vault": "..."}`, a vaulted value, and
  `{"__ansible_unsafe": "..."}`, the text; a form it refuses, such as one whose value isn't text or any
  `__ansible_type`, makes the file not JSON, as for Ansible), and as YAML with libyaml, the YAML reader
  written in C that Ansible uses when PyYAML has it (it has in the image and in CI; without it, both use
  PyYAML's reader written in Python), with Ansible's own tags (`!vault`, `!vault-encrypted`, `!unsafe`).
  Ansible takes the JSON reading when there is one, and the YAML one otherwise. Here a file that reads as
  JSON is read as YAML too, and the values of both readings are hidden, because which one Ansible takes
  can't always be known: its JSON reader gives up on files this one reads (a lone surrogate, `"\ud800"`,
  while `module_strict_utf8_response` is on, the default; a file a few hundred levels deep, where depends
  on its stack) and then reads them as YAML, and a playbook can read a vars file other ways
  (`lookup('file') | from_json`) that show the entries beside a form, which Ansible's JSON reader drops.
  Reading more only hides more. A file either reading refuses (the merge limit, nested too deeply) is
  refused; a file only JSON reads is read that way alone. libyaml reads some files the YAML reader written
  in Python refuses (tabs inside `{ ... }`), and JSON some that YAML refuses (a file indented with tabs),
  so a file counts as empty only when Ansible can't read it either: a test checks on many generated files,
  with libyaml and without, that whatever would be taken from Ansible's own reading of a file is taken
  here too. Only secret collection reads this way. Saving a playbook reads it as YAML with the same reader
  (libyaml and Ansible's tags), not as JSON; git sync and the other readers keep the YAML reader written in
  Python. libyaml's nodes are still put together in Python, from its events, so Python's recursion limit
  stops a file nested too deeply before libyaml reads any deeper (about 490 levels of lists and mappings
  one inside another, fewer when the call stack is already deep): libyaml's own code recursed without
  limit and crashed the process on a file 100,000 levels deep. A file that reads as JSON is
  refused when its lists and mappings sit more than 400 levels one inside another (the outermost counts as
  one), checked before it is read as YAML, so that is the limit a JSON file meets.
  On one test machine, reading the largest set of vars files allowed (4 MiB together) takes about 6 seconds
  for ordinary content, read as YAML and as JSON, and a 1 MiB playbook about 1; the YAML reader written in
  Python took about 22 and 4. It is the number of values, more than the size, that makes reading slow: each
  short value costs about 11 to 14 microseconds, and a file can hold one every two bytes. So 4 MiB of short
  list entries took 12 to 26 seconds on that machine, and about 29 as flow lists of small numbers. That is
  why collecting a run's or check's secrets now reads at most 250,000 YAML values in all. Each single value
  counts (a key too), and so does each list, each key/value map and each repeated `*alias` reference. They
  are counted in the playbook, in each vars file (JSON-looking ones too, since they are read as YAML as
  well) and, when the run has a vault password, in each whole-file vault's content. The values the YAML
  reader reads before it gives up on a file count too, since that time was spent: a broken or JSON-only file
  that is long enough can reach the limit, and one the reader gives up on early counts next to nothing. The
  count belongs to that one run or check and is never shared between runs or requests. It is checked as each
  value is read, so reading stops as soon as the count passes the limit, without finishing the file. The run
  ("not run: ...") or check ("not checked: ...") then stops before a worker or an SSH certificate is
  involved. The reason names the file being read when the count passed the limit. The files read before it
  count toward the total too, which is why the reason says "across the playbook and vars files": "`<file>`
  can't be read: too many YAML values (more than 250,000 across the playbook and vars files)". Nothing from
  the file is quoted. On the same machine, reading up to the limit took about 2 to 4 seconds in each of the
  file shapes measured. The limit is fixed in the code (`MAX_YAML_VALUES` in `app/yaml_limits.py`); it is
  not a setting.
  Extra vars and host vars aren't counted, because they arrive already read. Nor is the content of an inline
  vaulted value, because its place in the file was already counted. Entries copied by merge keys are bounded
  by the merge limit instead. Secret collection counts, and so does saving a playbook (below); git sync
  and the other readers don't. Real repositories hold a small fraction of the limit: all the vars files in
  Ansible's own collections hold about 11,000 values together (the largest file 862), and 4 MiB of
  ordinary content about 170,000.
  Saving a playbook (creating one or changing its content) has the same limits as running it. A playbook
  over 1 MiB of UTF-8, the limit for runs, checks and git sync, is refused before it is read: "The
  playbook is too large to save (over 1024 KiB)". The rest is read as a run reads it, with libyaml and
  Ansible's tags, and its values are counted the same way, on a count that belongs to that one save: past
  250,000 reading stops and the save is refused with "The playbook has too many YAML values (more than
  250,000)". So saving reads a playbook with the same YAML reader, size limit and value limit as a run,
  and most playbooks that save also read in a run, but not every one: a run also reads the playbook as
  JSON (refused past 400 levels of nesting), counts its vars files' values with the playbook's, and has a
  30-second deadline. A value that can't be read (a bad date, a number too big, or a `!!timestamp` tag
  on a mapping holding YAML's special `=` value key, `!!timestamp {=: 2001-01-01}`) is refused with
  "Invalid YAML: a value in it can't be read (a bad date or a number too big, say)", and other broken YAML
  with "Invalid YAML: " and the reader's message, which gives the line and column. Through the API on the
  test machine, a 1 MiB flow list of small numbers, the slowest of the list shapes measured, took about 28
  seconds to save with the YAML reader written in Python; it is now refused in about 3.5.
  Separately, a single base-60 number of 1 MiB (below), one value, took about 47 seconds to read; it is
  now refused in well under a second.
  The bundled web server accepts request bodies of up to 2 MiB for the API, so a playbook near the limit
  usually gets the API's reason rather than the web server's own error page: written as JSON, a playbook
  grows, and one made mostly of line breaks or quotes can pass 2 MiB while still within the 1 MiB limit.
  The API itself has no general limit on a request's size: a client that talks to it directly can still
  send a much larger body, which is read in full before the size is checked.
  Ordinary broken YAML still counts as empty there, though the values read before the reader gave up count
  toward the limit. A file whose YAML holds a value that can't be turned into a date or a number (a bad
  date or time, `2001-13-45` or `2001-01-01 25:00:00`, or a decimal number over Python's 4,300-digit limit,
  in a YAML or a JSON-looking file), which Ansible's reader refuses too, stops the run or check naming it.
  So does an integer with more than 2,419 sexagesimal (base-60, `:`-separated) parts (`1:30:00` has
  three), in any file, a playbook too, refused as it is read, though Ansible reads it: the YAML library
  builds one in time growing with the square of its parts (a single such number of 1 MiB, one value, took
  about 47 seconds to read on the test machine), so it is refused before it is built; saving refuses it
  the same way. The limit is on the parts: 2,419 is the most an integer in YAML's own base-60 form can
  have without passing 4,300 decimal digits (fewer when Python's own digit limit is set lower, never more
  when it is set higher). An integer tagged `!!int` may have parts that form doesn't allow, so its value
  can be small (`!!int 1:-59:-59` is 1); with more than 2,419 parts it is refused all the same. No real
  file holds such a number.
  So does a hex, octal, binary or sexagesimal number too big to turn into text to hide (past 4,300 decimal
  digits), though Ansible reads it: in a plain vars file under a secret-looking name or as a key, and in a
  whole-file vault's content as any value, since every value there is hidden (but not as a key there, nor
  in a playbook, whose values are only looked through for vaulted ones). The reason is "`<file>` can't be
  read: a value in it can't be read (a bad date or a number too big, say)", never the reader's message, which
  could quote the file. A test compares this with Ansible's own reader on generated files: a file refused
  this way is one Ansible can't read, or one holding such a number. The size, nesting, merge and YAML value
  limits apply to every vars file read, including files Ansible never uses. Only a vars file holding a NUL
  byte is skipped, whatever its size, and doesn't count toward the 4 MiB: no YAML or JSON
  reader accepts one, Ansible's included, and pictures and archives nearly always hold one early. A
  whole-file vault (a file starting with `$ANSIBLE_VAULT`, nothing stripped, as Ansible checks it) is never
  skipped: Ansible ignores its header past the first fields, so it decrypts one with a NUL there. No more
  than 256 KiB and one byte of a file is read, and a file is refused as too large when that much of it is
  kept. Every other file is read whatever its encoding, as Ansible reads it: Ansible escapes each byte of a
  file that isn't UTF-8 (of the decrypted content of a whole-file vault too) and still tries it as JSON,
  where a duplicate key can drop the string that held them, and with `module_strict_utf8_response` off it
  keeps keys and values that hold them. Here each such byte is read as a character of its own, U+10DC80 to
  U+10DCFF (private-use characters of the last plane, which the YAML reader that looks for secrets accepts
  where it refuses Ansible's escaped form), a different one for each byte value, so keys that differ for
  Ansible stay apart. A file holding both such bytes and those characters as text couldn't be told apart, so
  keys could merge and leave a value out: it stops the run or check instead ("`<file>` can't be read: it
  holds bytes that aren't UTF-8 and the characters U+10DC80 to U+10DCFF they are read as"); no ordinary file
  holds them. When such bytes reach a value Ansible prints, ansible-core 2.21 shows each run of them as one
  `?`; that form, and one `?` for each byte, is hidden too. Elsewhere, YAML nested too deeply to read is
  refused like any invalid YAML. Ansible reading the same files inside a run is bounded by the run's time
  limit, not by this.
  Vaulted values (a whole-file vault, `!vault` and `!vault-encrypted` values, Ansible's JSON form, vaulted
  extra vars and host vars, a `!vault |` block pasted into them too) are decrypted with the run's vault
  password the way Ansible decrypts them. In a repository's files: first as Ansible gets them (ASCII only,
  lines split on line breaks of bytes alone, the first line's fields past the fourth ignored, so a field there
  holding `!vault` or a form feed doesn't stop it), then, only when that fails and comes to another envelope,
  tidied as the vault page reads a pasted value. Runs hand vaulted extra vars and host vars to Ansible tidied
  (as the vault page reads them), so there both forms are tried when their envelopes differ, and each content
  that decrypts counts. Vaulted values are looked for wherever Ansible decrypts them: in mapping values and
  lists, mapping keys, `!!set` members, `!!omap` and `!!pairs` entries, and inside a whole-file vault's
  decrypted content (a vars file's, or the playbook's, whose other values are read for the limit only). Each
  distinct vaulted value found in a file, the playbook, extra vars or host vars is decrypted once (a file read
  as JSON and as YAML gives the same ones twice), and one that is refused is named by where it was found
  first; a whole-file vault's text is decrypted once too, however many files (and the playbook) hold it.
  Each try is one deliberately slow password check, about 17 ms on one test machine (each value has a salt
  of its own, so no work is shared between values): a 256 KiB vars file full of small vaulted values that
  don't decrypt (about 600) takes about 10 to 11 seconds to look through, as before, and about 22 seconds when
  every value's first line is made so that both forms reach the check. The checks one run may make are
  limited by `VAULT_CHECK_LIMIT` (300 by default, 1 to 1,500), counted for each run on its own (never in anything
  shared between requests, nor from the keys Ansible keeps) before each check starts: only a text that
  parses as Ansible parses it, with the AES256 cipher, a salt and ciphertext it can read, and a vault id
  Ansible tries the password on (any, unless `ANSIBLE_VAULT_ID_MATCH` is on: then only `default`, the id of
  the one password a run has), reaches the slow part. Each text that does counts, even with a salt tried
  before: Ansible keeps the key for a salt in a cache every request shares, which another run's or check's
  collection may clear at any moment, so a repeated salt can't be counted on to be free (a test checks that
  the checks counted are the keys Ansible works out). Each vaulted value, and each whole-file vault's text,
  is decrypted once, so one found again (a whole-file vault in another file, or as the playbook) costs
  nothing; so do texts that fail before the slow part (not vault text, another cipher, a broken envelope, a
  vault id Ansible skips), and a value read as two envelopes costs two. Past the limit
  the run stops before a worker or an SSH certificate is involved, with one reason for the whole run, naming
  neither a file nor a total: "not run: more than 300 vault password checks would be needed to find this
  run's secrets; the limit is the VAULT_CHECK_LIMIT setting". Playbook checks never try a vault password.
  Measured on one test machine (a 2013 server CPU, Xeon E5-2670 v2): one check, with Ansible's kept keys
  cleared before each, about 17 ms (16 to 23); 300 checks about 5.4 seconds and 1,500 about 26; the whole job
  hand-out, over the internal API, for the largest repository allowed (16 vars files of 256 KiB, 4 MiB
  together, every vaulted value written so that it reads as two envelopes) about 5.9 seconds at the default
  limit and 26.7 at 1,500, where the run stops. A worker waits 40 seconds for a job's answer (inside the 45
  after which it stops a run whose heartbeats fail); on a machine 3 times slower the default comes to about
  18 seconds, well inside that wait. Raising the limit adds about 2 seconds for each 100 checks (6 on such a
  machine) to the start of a run that needs them; past 1,500 the checks alone would outlast the wait even on
  the machine measured. While a run's job is prepared, its row is locked; the worker's heartbeats don't wait
  for it (the API answers "busy" for that run, without renewing it, and renews the worker's others at once),
  so a slow hand-out no longer stops the worker's other runs as if it had lost the API. A worker from before
  this answer existed still waits, as it used to. Keep the limit well under what the wait allows. The limit
  bounds only the checks: reading the files themselves is bounded by the limit of 250,000 YAML values above
  (16 files each holding one flow list of 131,000 small numbers took about 29 seconds there, without any
  check, before that limit; now the run stops after about 2 to 4 seconds of reading, about 10 to 12 on a
  machine 3 times slower, which with the default's checks still fits in the wait). Where PyYAML has no
  libyaml (an unusual install; the image has it) reading is about 3 to 4 times slower, and such files could
  still use up the time. So the API also stops itself: finding a run's or check's secrets may take at most
  30 seconds from when the job's preparation began (the store's reads
  included), checked before each file is read or looked through and before each check; past that the run
  ("not run: the job took too long to prepare") or check ("not checked: ...") stops before a worker or an
  SSH certificate is involved, rather than holding the run's row while the worker has given up. When the
  worker's wait runs out all the same, it doesn't ask again (the job is handed out only once) and ends the
  run, refresh, check or scan with "the job took too long to prepare"; when the API hands out the job of a
  run, a check, an inventory refresh or a host key scan, it renews the lease from then and says so in its
  answer. The worker then counts the hand-out as a check-in from when it asked for the job, which is never
  later than the lease's start, so a long preparation isn't reaped as "worker lost" and the worker's 45
  seconds always end before the API's 60. A refresh's combine job does the same, since storing the sources'
  outputs and building it also holds the refresh's row. A worker that hears no such thing (from an older
  API) counts from the claim, as before. A new task's own count starts when the worker sent its claim plus
  the wait the API reports in the claim's answer (how long it waited for work, on its own clock, before
  making the claim), which is never later than the lease's start, however slowly the answer arrives; with no
  such value (from an older API), or one that isn't a number, is negative or is longer than the whole
  request took, it counts from the answer's arrival. Right after a hand-out the worker also sends a
  heartbeat at once, instead of up to 5 seconds later, so if that one fails, another still fits before the
  45 seconds are up. A heartbeat never moves a lease earlier: one a hand-out set after the heartbeat began
  is kept. Ansible keeps every key it works out from the password for good (a cache
  shared by the whole process, one key for each salt), so values with fresh salts used to grow the server's
  memory run after run; those keys are dropped once a run's or check's secrets are found, also when it
  stops, so a value repeated in the next run costs a check again. A file is a
  whole-file vault only when it is ASCII and starts with `$ANSIBLE_VAULT` exactly, as Ansible checks it; any
  other, one with a space, a blank line or a byte-order mark before it too, is read as YAML or JSON, as
  Ansible reads it. Decrypted content that isn't UTF-8 (an inline value's, or a whole-file vault playbook's)
  is read the same way as a file that isn't, each such byte as a character of its own; content that also holds
  those characters stops the run the same way (checks have no vault password), naming the file, "the
  playbook", "extra vars" or "host vars" ("extra vars can't be read: a vaulted value in it holds, once
  decrypted, bytes that aren't UTF-8 and the characters U+10DC80 to U+10DCFF they are read as"). In a task's
  result (`event_data`) Ansible keeps each such byte as a lone surrogate (`\udcff`); that form is hidden too.
  Everything the worker sends to the API (a run's events and its result, a check's findings and error, a
  refresh's result) has each run of lone surrogates left in it sent as `?`, as Ansible prints them, and each
  NUL character too: the worker sends JSON as UTF-8, which can't hold a lone surrogate, so such a run stayed
  running and such a check never completed, and the database can't store a NUL. The worker API does the same
  to every JSON report it receives, before checking or storing it, so a worker from before this is covered
  too; a worker request it refuses for another reason gets a 422 that doesn't repeat what was sent. A
  run's artifacts are listed by their names on disk, so when a name isn't UTF-8 none are kept ("a name in
  ARTIFACTS_DIR isn't UTF-8: none were kept"), as when over a limit.
- **A secret store keeps keys out of Steerhouse's database.** Credentials and vault passwords can be references into OpenBao or HashiCorp Vault (KV v2), read when a run starts and never stored. Each project reads only its own subtree (`<mount>/<prefix>/<project id>/`, built from the credential's project; paths are plain segments, requests go out exactly as built, redirects are never followed), and optionally through a single-use child token that holds only that project's store policy. Steerhouse's store login (a token or AppRole secret id) comes from a file, never reaches workers, logs or errors. Steerhouse's policy is read-only unless `SECRETS_STORE_ALLOW_MOVE` is on; then it gets `create` but never `update` or `delete`, so moving a secret into the store (`secrets:manage`, audited) can only add a new secret: Steerhouse also checks the path is empty, writes with check-and-set 0 and compares a read-back before dropping its encrypted copy, which database backups from before the move still hold. Pointing a reference elsewhere needs `secrets:manage` in its project, reads the new location once under the same rules, and is audited with both locations; runs record the KV version of each reference they read (their locations hidden from members without `secrets:list`). What remains: anyone who can run a playbook with a credential can read it through the playbook (as with stored ones), whoever can write a project's subtree in the store controls its keys, and a stolen `WORKER_TOKEN` still receives the secrets of claimed runs.
- **SSH certificates instead of long-lived keys.** An SSH certificate credential holds no secret. For each run the API makes an ed25519 key pair, has the store's SSH engine sign it, and sends both once in the job, like any other key; the key pair is stored nowhere (the run keeps the public certificate, and the audit log its serial). A certificate is valid for the run's timeout plus 5 minutes (less when the role's maximum is shorter: the run's page says so) and only for the credential's principals, and the API checks that what the store returned is a user certificate of that key for exactly those principals. A project signs only with roles named `<prefix>-<project id>-<role>`, built from the credential's project; with `SECRETS_STORE_PROJECT_POLICY`, through a single-use child token whose policy covers only that project's roles. Workers get no store access. What remains: a playbook can use its run's ssh-agent (and so the certificate) for as long as the certificate is valid, also after the run is cancelled; a stolen `WORKER_TOKEN` gets the certificates of the runs it claims; the store can't revoke user certificates (use short timeouts, a role's `source-address` critical option, and a key revocation list on targets with the serials and certificates Steerhouse records); and whoever can change the project's roles in the store decides which users its certificates log in as.
- **Dynamic inventory sources are code, run in workers only.** A source's config names an inventory plugin, and its options (`compose`, `keyed_groups`, lookups) are Jinja that runs when the inventory is refreshed, so only project admins can change sources. Refreshes run `ansible-inventory` in an isolated worker slot like a playbook, once per source: each call reads plugin configs only, gets only its own source's credential, its own home, `ANSIBLE_HOME` and an empty pinned `ansible.cfg`, and on isolated workers whatever an earlier call left running is killed first. The API combines the sources' outputs with the inventory's own hosts; `constructed` sources then run over YAML in which every string is `!unsafe`, so they never template what a source returned. An inventory script from a git source runs as the slot's user (behind the worker's egress filter) through the interpreter its `#!` line names (the slot's `/tmp` stays `noexec`), what it prints is converted to a YAML inventory read by the `yaml` plugin alone, with only its own source's credential and the files of its directory (sent by the API from the synced commit, never the rest of the repository or its `ansible.cfg`); whoever can commit to that repository gets code execution in a worker slot with that credential, as synced playbooks already give them with run credentials, and only project admins can add such a source. An inventory file from a git source is read by the API from the synced commit (only that file or directory and the `group_vars/`/`host_vars/` beside it, bounded) and parsed by the `yaml` and `ini` plugins only, so a repository can't make a refresh run a plugin, a script or its own `ansible.cfg`; its connection and become settings are filtered like any source's. A failing source keeps its last good output (rather than quietly giving fewer hosts) and fails the refresh, and never ask a cloud metadata service for the worker host's identity (`AWS_EC2_METADATA_DISABLED`; credentials can't set `AWS_CONTAINER_*`, credential file paths, CA bundles, proxies, or `GIT_*`/`KRB5*` variables). The API treats what a refresh returns as untrusted: size, host, group and nesting limits, names ansible would read differently are skipped, a variable whose name or value holds a NUL character or half of a two-part character is dropped with a warning naming the host or group (not the variable), and every string that came from a source is rendered `!unsafe` in runs, so data from NetBox or a cloud API is never templated. Source credentials are environment variables given only to the refreshes (and the runs) that use them, and their values are removed from the output exactly. Refreshes can't reach the metadata address either (see the worker's firewall rules above), unless `WORKER_ALLOW_CLOUD_METADATA=true`.
- **Metrics are counts, not content.** The optional Prometheus endpoint (only with `METRICS_TOKEN`, on its own port 8002 that must not be published) reports counts, durations and statuses labelled by project id, route template, worker id and audit action. It never reports user names, playbook names, inventory host names, run ids, raw request paths, secrets or run output. Wrong tokens are throttled per address and audited.
- **The optional monitoring profile keeps its parts apart.** `docker compose` with the `monitoring` profile (`deploy/compose.yaml`) adds Prometheus and Grafana. Prometheus is on an internal network and never published. Grafana listens on `127.0.0.1` by default (put your TLS proxy in front), takes its admin password from a secret file, allows no anonymous access or sign-up, and sends nothing to grafana.com. It logs in to the database only as `grafana_ro`, which `monitoring-setup` creates with a SCRAM verifier (the password is never in SQL or the server's statement log), `default_transaction_read_only` and the `analytics` views and nothing else, and checks with `analytics-check`. The metrics token reaches only Prometheus's volume, never Grafana's. The one cost to know: the backend's metrics port, which answers only with the token (throttled, audited), is on the `monitoring` network and also on the workers' network, so a worker container can reach it; run slots are blocked from it by the egress filter.
- **Grafana reads curated views only.** The optional `analytics` schema holds read-only views for a Grafana database role that the operator creates; `python -m app.cli analytics-grant` gives it `SELECT` on those views and nothing else, and `analytics-check` verifies that. The views leave out extra variables, host limits, playbook contents, credential names, hashes, encrypted values, run output, notification payloads and audit details beyond a few fixed fields, and show client addresses only as /24 (IPv4) or /48 (IPv6) networks. They do include user names and the names of projects, playbooks and inventories.
- **Run artifacts aren't scrubbed.** Files a playbook leaves in its artifacts directory are kept as they are, so only people who can start runs in the project (and trigger API keys) can download them; viewers see names and sizes. Only regular files are collected, never through a link, and ansible-runner's own working files (which hold unscrubbed output) are never among them. Downloads are audited.
- **Secrets are best-effort scrubbed** from run output. `no_log: true` and Ansible Vault remain the primary controls; the scrubber cannot catch transformed or unknown secrets.
- **Change the defaults.** Production mode (`ENVIRONMENT=production`) refuses to start with the default admin password or auth secret.
