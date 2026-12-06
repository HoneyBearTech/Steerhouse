# Runs

> [!WARNING]
> A run executes the playbook on real hosts. What it changes stays changed, even if you cancel it. Use
> **check mode** and a narrow **limit** first.

## Starting a run

**Runs → New run** (operators and admins). Pick:

- **Playbook**: synced playbooks show their git source; playbooks removed upstream aren't offered.
- **Inventory**, and a **Target**: all hosts, or one group (groups from dynamic sources are marked).
  For an inventory with dynamic sources, the form says how fresh its snapshot is, or that it needs a first
  refresh. **Refresh the dynamic sources first** makes the run wait for a refresh started with it and run
  with what that refresh finds; the run fails (without running) if the refresh fails, or if its target
  group isn't in what the refresh found. It is ticked when the inventory says **Refresh before every run**.
- **Credential**: the SSH key to connect with, or an SSH certificate credential (marked "certificate"):
  the run then gets a new key and a certificate valid for its timeout plus 5 minutes.
- **Vault password** (optional): needed if the playbook or extra vars contain vault-encrypted values.
- **Environment credentials** (optional, up to 5): environment-variable credentials whose variables the
  playbook gets in its environment, for cloud modules (AWS keys, API tokens). Two of them may not set the
  same variable. Their values are removed from the output.

Only the playbook's project's inventories, credentials and vault passwords are offered: a run lives in one
project. Optionally:

- **Limit**: an Ansible host pattern that narrows the run further (`web1`, `webservers[0]`, `!db*`), up to
  500 characters.
- **Timeout** (minutes): the run is stopped as "timed out" after running this long (2 hours by default, at
  most 24; time spent queued doesn't count).
- **Check mode**: a dry run that reports changes without making them. **Diff mode**: show what changes in
  files and templates.
- **Extra vars (JSON)**: variables for this run, such as `{"release": "1.2"}`. Values whose names look
  secret (`password`, `token`, `key`, …) are masked on the run page and in the output.
- **Run as admin (become root)** (admins only): escalates privileges on the hosts, after you tick the
  confirmation. Runs started by someone without this permission (operators, API keys) never become
  another user: `become: true` in the playbook or the inventory has no effect, and `ansible_become` extra
  vars are refused. A task that runs `sudo` itself is limited only by what the SSH user may do on the
  host, so don't give the keys operators use more sudo rights than they need.

**Start run** queues it and opens its page. **Save as template** (for people who may edit content)
saves the form as a [run template](#run-templates) instead. Both stay at the bottom of the window while you
scroll the form, with why a run was refused above them and why Start run is disabled below.

### The SSH keys a run will install

Under the extra vars, **Show SSH keys** lists the keys the playbook's `authorized_key` tasks
(`ansible.posix.authorized_key` and its other names) would install or remove, with the extra vars as they
are on the form, before you start the run. It is enabled once a playbook is picked and the extra vars are a
JSON object, and nothing is fetched until you press it, also when the form was filled in from a template or
an earlier run. For each task (each item of a loop) it shows where it is, the key URL if `key:` is one, and
each key's type, `SHA256:` fingerprint and comment, as `ssh-keygen -l` shows them (the comment is up to
200 characters of whatever follows the key on its line); a task with `state: absent` is marked **removes
these keys**. An `https://` URL ending in `.keys` written directly as a value in the extra vars (on its own
or in a list) is fetched and checked too, **even if the playbook doesn't use it** ("named in the extra
vars"). The result
is cleared as soon as you change the playbook or the extra vars, and starting the run never depends on it.

What it reads, and its limits:

- The playbook is read as a run would read it: a synced playbook at its source's current commit. Only the
  plays' own tasks (`pre_tasks`, `tasks`, `post_tasks`, `handlers` and the blocks in them) are read:
  **tasks in roles and included or imported files aren't**, and the result says so.
- `key:` is filled in from the extra vars and the playbook's own `vars:` (and the task's and its blocks'),
  with a few plain filters (`default`, `lower`, `upper`, `trim`, `replace`, `join`, `string`) and nothing
  else: no lookups, no other filters, no facts and **no inventory variables**. When a key depends on one of
  those, the result says "can't be shown before the run: depends on …" instead of guessing. A variable a
  play may change before the task (`set_fact`, `register`, `include_vars`, `vars_files`, roles, included
  tasks, also in an earlier play) is treated the same way unless the extra vars set it. When an unknown variable has a fallback (`{{ who |
  default('alice') }}`, `is defined`), the fallback is used and the result says "uses the default for
  who": if the inventory sets that variable, the run uses its value instead. A key or key URL that would
  be filled in with a whole list or mapping (where Ansible writes out Python text such as `['a', 'b']`)
  isn't fetched: the result says "its key isn't plain text"; use an item (`{{ users[0] }}`) or `join`.
- **Values masked on the form** (`[REDACTED]`, `[HIDDEN]`): saved templates and earlier runs show values
  under names with `key`, `token` and the like masked, and all values masked to people who may not read
  extra vars. They come back as "hidden: retype it to preview"; type the value to see its keys. Values
  encrypted with Ansible Vault aren't decrypted.
- Key URLs are fetched by Steerhouse from **public `https://` addresses on port 443 only**, following at
  most 3 redirects, at most 5 addresses per preview, and reading at most 64 KB and 100 lines of each page.
  Each address gets 10 seconds and the whole preview 20, counted from the name lookup to the last byte.
  Compressed pages are refused ("the server sent a compressed page"). **Key URLs on private or
  self-hosted servers aren't fetched.** Lines of a page that aren't keys are counted, never shown; DSA
  keys, certificates and `cert-authority` lines are listed as not supported.
- The reasons a page can't be shown are kept coarse on purpose, so the preview can't be used to map
  names and addresses: "not a reachable public https address" covers a name that doesn't resolve, an
  address that isn't public, a server that can't be reached or fails its certificate check, and an
  address that isn't a valid URL; otherwise "not found (the server answered 404)", "the server refused (it
  answered 4xx or 5xx)", "took too long", "more than 3 redirects" or "the server sent a compressed page".
- Very large playbooks, or ones that repeat plays and tasks through YAML aliases or merge keys (`<<`)
  many times, are read only up to a limit: the result then says "The playbook is too large to preview
  fully." The whole preview, reading the playbook included, takes at most 20 seconds.
- **The target host fetches the keys again** when the run reaches the task: a key added or removed in
  between, a different network view, or variables from the inventory can make the run install something
  else than shown here.

People who may start runs in the playbook's project can use it (not API keys), at most 10 times a minute
each, and at most 2 previews run at once on the server and 1 per person: when 2 are already running, or
your own is still running, it says so and you can press it again a moment later (that doesn't count
towards the 10). The audit log records each preview with the playbook, the host names
contacted (redirects included) and counts only, never the keys or the extra vars.

## Following a run

The run's page shows the playbook, inventory and target, who started it and with which credential and
options, the git commit for synced playbooks, which refresh of the inventory's sources it used (when, and
how many hosts they had), and the output **live** as Ansible works, coloured as on the
command line (ok green, changed yellow, failed red, skipped blue; the recap per host by its outcome). While
you're at the end of the output it follows the newest line; scroll up to read and it stays put, with **Jump
to the latest output** to follow again. If the
connection drops, it reconnects and continues where it left off. If the server stops answering, the page says
the status may be out of date and keeps trying until it's back. When the run ends: its status, how many hosts were
ok, changed, failed or unreachable, how long it waited and ran, and Ansible's exit code.

Statuses: **queued**, **running**, **success**, **failed**, **cancelled** and **timed out**. A note under
the title says why when it isn't Ansible's own result (a lost worker, a timeout, a cancel).

**Download** saves the output as a file: **text** (what the page shows, without colours) or **JSON lines**
(Ansible's events, one JSON object per line, for scripts). For a run that is still going, the file holds
what it has produced so far. Secret values known to Steerhouse are removed from the output before it's stored,
so they aren't in the download either. Viewers can download too.

To know which values to remove, Steerhouse reads the playbook and, for a playbook synced from git, the
repository's vars files when a worker picks up the run: every file anywhere below a folder named
`group_vars`, `host_vars`, `vars` or `defaults`, wherever that folder is. That covers a role's `vars` and
`defaults` wherever Ansible finds the role (a `roles/` folder, a folder `roles_path` names in
`ansible.cfg`, beside the playbook, beside the role that depends on it, by a path, or in a collection kept
in the repository). A file in such a folder that Ansible doesn't use is read too, so values under
secret-looking keys in it are hidden as well. Symlinks inside the repository are followed, as Ansible
follows them: a linked file or folder, a linked role, links in the middle of a path or links to links. Each
file is read once, named by its real path in the repository (for a `group_vars/all.yml` linking to
`shared/all.yml`, that is `shared/all.yml`), and counts toward the limits below. A file reached through any
number of links is read, even more than the 40 Linux follows on one path: Ansible opens a role's folder by
its real path first, so it can read further. Only a link to nothing or a loop of links is skipped, as there
is nothing to read. Some loops of links make the worker refuse to unpack the repository, and the run then
fails there, before anything runs. Each file is read the ways Ansible reads it, as JSON, whatever its name,
and as YAML, and the values of both readings are removed: a JSON file indented with tabs, or one using
Ansible's `{"__ansible_vault": "..."}` form, is read too. Git sync refuses links that point outside the
repository; if the stored copy of the commit holds one anyway, the run fails without running and gets no
SSH certificate ("not run: symlink `group_vars/all.yml` points outside the repository, so it can't be
checked for secrets"). A file whose YAML merge keys (`<<: *base`) would copy more than 100,000 entries, or
with a mapping that merges itself, can't be read safely, so its secrets couldn't be removed: the run fails
without running and gets no SSH certificate, with a reason naming the file ("not run: the playbook can't be
read: too many YAML merge keys", or the file's path in the repository). No ordinary file comes near that;
split up the file or merge fewer times. A playbook that is vault-encrypted as a whole is decrypted with the
run's vault password and read the same way. A vars file over 256 KiB, or more than 4 MiB of vars files
together, is too large to look through, so the run fails the same way ("not run: `group_vars/all/big.yml`
is too large to check for secrets (over 256 KiB)", or "not run: the repository's variable files are too
large to check for secrets (over 4 MiB)"). So does a playbook or vars file nested too deeply to read or to
look through (hundreds of levels, which YAML aliases can build in a short file; in a file that reads as
JSON, lists and mappings more than 400 levels one inside another): "not run: `group_vars/all.yml` can't be
read: nested too deeply". The playbook and vars files of one run may hold at most 250,000 YAML values
together (each single value, key, list, mapping and `*alias`, counted in the playbook, every vars file and,
with a vault password, every whole-file vault): past that the run fails the same way, naming the file being
read when the count passed the limit ("not run: `group_vars/all/big.yml` can't be read: too many YAML values
(more than 250,000 across the playbook and vars files)"). No ordinary repository comes near that: 4 MiB of
ordinary vars files hold about 170,000. Make the files smaller, or move files Ansible doesn't use out of
those folders. A file that is simply broken, neither JSON nor YAML Ansible can read, doesn't stop the
run here: Ansible reports it. The values read from a broken or JSON-only file before the YAML reader
gives up on it still count toward the 250,000, so a very long one can still reach that limit. All five
limits (the size of a file, the 4 MiB together, nesting, merge keys and the number of YAML values) apply
to every file in those folders, including files Ansible never uses. Only a file holding a NUL byte (a
picture or an archive kept in a `defaults/` folder, say) is skipped, whatever its size, and doesn't
count toward the 4 MiB: no YAML or JSON reader accepts one, Ansible's included. A whole-file vault is
never skipped, as Ansible decrypts one even with a NUL in its header. Every other file is read whatever
its encoding, as Ansible reads a file that isn't UTF-8 too, each byte that isn't UTF-8 as a character of
its own. A file that also holds those characters themselves (U+10DC80 to U+10DCFF, private-use characters
no ordinary file holds) stops the run: "not run: `<file>` can't be read: it holds bytes that aren't UTF-8
and the characters U+10DC80 to U+10DCFF they are read as".
Vaulted values are decrypted with the run's vault password the way Ansible decrypts them, so a whole-file
vault whose first line has extra fields (`$ANSIBLE_VAULT;1.1;AES256;!vault`) is read too, and so are vaulted
values inside a whole-file vault, and vaulted values used as keys or in `!!set`, `!!omap` and `!!pairs`. A
file that doesn't start with `$ANSIBLE_VAULT` exactly (a space, a blank line or a byte-order mark before it,
say) is read as YAML, as Ansible reads it. A vaulted value whose content isn't UTF-8 is removed in the forms
Ansible shows it in: Ansible prints each run of such bytes as `?`, and the output shows any that are left
the same way. A vaulted value that also holds the characters U+10DC80 to U+10DCFF stops the run, naming
where it is from ("not run: extra vars can't be read: a vaulted value in it holds, once decrypted, bytes
that aren't UTF-8 and the characters U+10DC80 to U+10DCFF they are read as"; or the file, or the playbook,
or host vars). Each vaulted value takes a deliberately slow password check (some milliseconds), so a large
vars file full of vaulted values the run's vault password doesn't open takes some seconds to look through.
A run may make at most 300 of these checks (the server's `VAULT_CHECK_LIMIT` setting; each vaulted value
tried takes one, a value found again none, and one whose lines are written oddly can take two). A run that would need more fails without
running and gets no SSH certificate: "not run: more than 300 vault password checks would be needed to find
this run's secrets; the limit is the VAULT_CHECK_LIMIT setting". Ask your administrator to raise the
setting. A playbook or vars file holding a value Ansible can't read, a bad date (`2001-13-45`) or a decimal
number over 4,300 digits, stops the run too, naming the file: "not run: `group_vars/all.yml` can't be read:
a value in it can't be read (a bad date or a number too big, say)". Ansible can't run such a file either.
So does a very long hex, octal or binary number (past 4,300 decimal digits) under a secret-looking name or
as a key in a vars file, or anywhere in a whole-file vault: Ansible reads it, but it can't be turned into
text to hide; write it as text (in quotes) or shorten it.

## By host, and comparing runs

The **By host** tab of a run's page shows what each host did in each task: one column per host, one row per
task (grouped by play), and in each cell **ok**, **changed**, **failed**, **failed (ignored)** (the task
said `ignore_errors`), **skipped** or **unreachable**. A loop is one result: it fails if any item failed.
Tasks where the hosts did different things are highlighted, and **Only tasks where hosts differ** hides
the rest. Click a cell to read the module's short message (for example why it failed). The tab works while
the run is going and refreshes every few seconds until it ends. Results come from the stored output, so
an event that was too large to keep leaves a gap, which the tab says.

**Compare with…** puts two runs side by side: pick another run (the playbook's earlier runs come first,
the one before this run is preselected; tick **Show every run in this project** for others). Tasks are
matched by play, role, name and how many times the name has come up, so renaming a task makes it show as
only in one run. Each cell shows what the host did in this run, then in the other where they differ, a host
without a result in one run counts as different, and **Only tasks that differ between the runs** is on by
default. The page's address keeps the tab and the other run (`?view=hosts&compare=12`), so you can share it.
Anyone who can see the runs can use it; it shows no more than the output does.

## When ssh refuses a host key

On an inventory that checks host keys (see [Inventories](inventories.md#ssh-host-keys)), a host whose key
changed, or that has no trusted key in strict mode, is unreachable, and the run's page says which host and
what it presented. A changed key means the host was reinstalled or replaced, or that something else
answered at its address. Compare the presented fingerprint with the host's own (on its console:
`ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`). If they match, a project admin trusts the new key
under the inventory's **SSH host keys** (**Paste known_hosts**, or **Remove** the old key and let the next
run learn it). If nothing changed on the host, don't. Admins can be notified (**SSH host key changed**).

The run's page also says how it checked host keys and how many new keys it learned.

## When the network refuses a connection

On an inventory whose runs may reach **only its hosts** (see [Inventories](inventories.md#network)), the
run's page says so, with how many addresses it could reach (**show** lists them), and lists the connections
Steerhouse refused: an address, a protocol and a port, such as `203.0.113.5 tcp/443`. A playbook that needs one
of them needs an extra entry on the inventory. A run that doesn't start with "not run: its inventory restricts
network egress, and ..." names the hosts whose address isn't known before the run, or the names that don't
resolve on the worker.

## SSH certificates

A run with an SSH certificate credential shows the certificate it got: its serial (the number targets' sshd
logs show, as `Accepted publickey ... (serial N)`), the users it may log in as, when it expires and the CA's
fingerprint; **download** saves the certificate itself (for `ssh-keygen -L`, or to revoke it on targets). If
the store's role allows shorter certificates than the run's timeout, the page warns that connections the run
opens after that time fail. A run that couldn't get a certificate fails without running, with the store's
reason ("not run: could not get an SSH certificate for credential 'web' from OpenBao: ...").

## Secrets read from the store

A run whose credential, vault password or environment credentials are references into the secret store
lists, under "Read from the secret store when it started", the KV version of each one its job read. Members
who may see the project's secrets also see where each lives. A run that couldn't read one fails without
running and records none.

## Artifacts

Files a run produces (reports, backups, collected configs) can be kept with it: put them in the run's
artifacts directory, which is `$ARTIFACTS_DIR` on the worker (`{{ lookup('env', 'ARTIFACTS_DIR') }}`) or the
variable `steerhouse_artifacts_dir`. From the managed hosts, `fetch` them there:

```yaml
- ansible.builtin.fetch:
    src: /var/log/app/report.txt
    dest: "{{ steerhouse_artifacts_dir }}/{{ inventory_hostname }}/"
    flat: true
```

When the run ends, everything in that directory is kept (regular files only; links aren't followed), up to
`RUN_ARTIFACT_MAX_MB` (100) and `RUN_ARTIFACT_MAX_FILES` (1000). Over either limit, or when a file or folder
name in it isn't UTF-8 (it couldn't be listed as it is stored), nothing is kept and the run's page says why;
the run's own result doesn't change. The **Artifacts** card on the run's page lists
the files to everyone who can see the run. **Artifacts aren't scrubbed of secrets** like the output is, so
only people who can start runs (operators, admins, and trigger API keys at
`GET /api/runs/{id}/artifacts/download`) can download them, one file or all of them as a `.tar.gz`. Each
download is in the audit log. Artifacts are deleted `RUN_ARTIFACT_RETENTION_DAYS` (30) after the run ends;
the list stays.

## The queue

Runs wait in a queue until a worker slot is free. A queued run's page says what it waits for: a free
worker, the run ahead of it on the same inventory, a Galaxy install, no worker being online at all, or a
worker new enough to check SSH host keys (the Workers page marks older ones "no host key checks"), one
that can limit a run's network (for inventories whose runs may reach only their hosts), or one that loads SSH
certificates (for runs with an SSH certificate credential; the Workers page marks older ones "no SSH
certificates"). A run that needs the secret store while it is down waits for it ("Waiting for OpenBao: ...",
with how long it has been down and when the run gives up), and fails with the store's reason if it is still
down then.

- Runs against the same inventory go one at a time, in the order they were started.
- While a Galaxy install waits or runs, no new run starts.
- If a worker disappears mid-run, the run is marked failed ("worker lost") about a minute later.
- A worker waits 40 seconds for the server to prepare a run's job (finding its secrets is most of that).
  The server stops preparing it after 30 seconds, and a worker that waits in vain stops too: either way the
  run fails with "the job took too long to prepare" ("not run: ..." when the server stopped it).

## Cancelling

**Cancel run** (anyone who may start runs in the project) asks first. A queued run never starts; a running
one is stopped within seconds, and tasks it already completed on the hosts are not undone.

## Running it again

Two buttons on a run's page, for anyone who may start runs in its project:

- **Run again** starts the same run at once, after a confirmation that says what it runs (and whether as
  root): the same playbook, inventory and target, credential, vault password, options and extra vars. The
  playbook and inventory are used as they are **now** (a synced playbook at its source's current commit),
  not as they were. Running as root still needs the permission to.
- **Edit and run** opens **New run** with the run's settings filled in, to change something first.
  Extra vars whose names look secret show `[REDACTED]` there: type their values again before triggering
  (**Run again** keeps them without showing them).

If something the run used has since been deleted, **Run again** is disabled and says what; **Edit and run**
lets you pick a replacement.

## Run templates

A template is a saved run: playbook, inventory and target, credential, vault password, options and extra
vars, under a name. **Templates** lists the project's templates; everyone in the project can see them.

- **Save one** from **New run** with **Save as template** (operators and admins). Only people who may run
  as root can save a template that does.
- **Run** starts it, after showing what it runs. The **limit** and **check mode** can be changed for that
  run only, for example to try it on one host first. Running a template that runs as root needs the
  permission to.
- **Edit** opens it in the **New run** form: change what you need, then **Update template** (or trigger a
  run from the changed form). Extra vars that show `[REDACTED]` keep their stored value if you leave them as
  they are.
- **Delete** (after a confirmation) removes the template; runs started from it are kept.

If a playbook, inventory, credential or vault password a template uses is deleted, the template says so and
can't run until it's edited. A CI/CD key can run a project's templates too; see the README's
[Triggering runs from CI](../../README.md#triggering-runs-from-ci).

## History

**Runs** lists the project's runs, newest first, with their number, target, who started them and when,
how long they took, how many hosts they reached (and how many failed), the commit, the options used and
the status. On a screen at least 1024 px wide the list is a table with one row per run; on narrower
screens each run is a card. Either way, the whole row or card opens the run. When a run started is shown
as how long ago it was ("3 h ago", or the date once it's a week old); hover over it for the exact time. Runs keep the names of the playbook, inventory and credential they used, so
the history stays readable after those are deleted.
