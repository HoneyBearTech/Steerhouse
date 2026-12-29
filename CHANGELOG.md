# Changelog

All notable changes to Steerhouse are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/). Before 1.0.0, a minor version may include changes that need
steps when upgrading; those are listed under "Upgrading" and in [docs/upgrading.md](docs/upgrading.md).

## [Unreleased]

### Upgrading

- Runs and playbook checks of git playbooks now also stop, naming the file, on a vars file reached through a
  symlink, or any file in a `vars/` or `defaults/` folder anywhere in the repository (in folders below it
  too), that is over 256 KiB, takes the vars files past 4 MiB together, is nested too deeply to check for
  secrets, or whose YAML merge keys would copy more than 100,000 entries. All four limits apply to every
  file in those folders, including files Ansible never uses. Such files used to be left out when looking for
  secrets. Only a file holding a NUL byte (a picture, an archive) is skipped, whatever its size, since no
  YAML or JSON reader accepts one, and never a whole-file vault, which Ansible decrypts even with a NUL in
  its header. Every other file is read and counts toward the limits whatever its encoding, as Ansible reads
  a file that isn't UTF-8 too. A file that holds both bytes that aren't UTF-8 and the private-use characters
  U+10DC80 to U+10DCFF, which those bytes are read as, stops the run too; no ordinary file does. If you have
  files like these, make them smaller or simpler, or move files Ansible doesn't use out of `vars/` and
  `defaults/` folders. Values from these files are now masked in the output, where they used to show.
- A run whose secrets would take more than `VAULT_CHECK_LIMIT` (300 by default) vault password checks now
  fails before it starts: "not run: more than 300 vault password checks would be needed to find this run's
  secrets; the limit is the VAULT_CHECK_LIMIT setting". Each vaulted value or whole-file vault the run's
  vault password is tried on takes one check, even when it shares its random part with another, a value or
  whole-file vault found again none, and a value whose lines are written oddly can take two. If a repository holds more vaulted values than that, raise `VAULT_CHECK_LIMIT` (up to
  1,500; see [security](docs/security.md#details-by-feature) for what that costs) until it runs again.
- A run or playbook check whose playbook or vars file holds a value Ansible can't read, a bad date
  (`2001-13-45`) or a decimal number over 4,300 digits, now stops naming the file instead of failing with a
  general error. Ansible refuses such a file too, so a run of it never worked. A vars file with a hex,
  octal or binary number too long to turn into text (past 4,300 decimal digits) under a secret-looking name
  or as a key, or anywhere in a whole-file vault, also stops the run or check, because its value can't be
  hidden; Ansible reads such a number, so a run of it may have worked before. Shorten the number or store
  it as text (in quotes).
- A run or playbook check whose playbook and vars files hold more than 250,000 YAML values together (each
  single value, key, list, mapping and `*alias`; with a vault password, whole-file vaults' content too) now
  stops before it starts, naming the file being read when the count passed the limit: "not run:
  `group_vars/all/big.yml` can't be read: too many YAML values (more than 250,000 across the playbook and
  vars files)" (a check: "not checked: ..."). It counts every file in the vars folders, including files
  Ansible never uses, and the values the YAML reader reads in a broken or JSON-only file before it gives up
  on it. Real repositories hold a small fraction of that (4 MiB of ordinary vars files hold
  about 170,000); if yours stops, make the files smaller or move files Ansible doesn't use out of those
  folders. Such a run used to take most of the 30 seconds the server allows and could end with "the job
  took too long to prepare".
- A run whose secrets the server can't find within 30 seconds now fails before it starts with "not run: the
  job took too long to prepare" (a check: "not checked: ..."), instead of the server working on while the
  worker had given up.
- A playbook over 1 MiB, or holding more than 250,000 YAML values, can no longer be saved: "The playbook is
  too large to save (over 1024 KiB)" or "The playbook has too many YAML values (more than 250,000)". A
  playbook over 1 MiB could never be run or checked; one over 250,000 YAML values is now refused by runs and
  checks as well (the limit above). One already saved stays as it is, but must be made smaller before it can
  be saved again.

### Changed

- **Saving a playbook reads it as a run does.** Saving now reads the YAML with libyaml and Ansible's own
  tags, with the same size and YAML value limits as a run, so most playbooks that save also read in a run
  (not every one: a run also reads the playbook as JSON, with a limit on nesting, counts its vars files'
  values with the playbook's, and has a 30-second deadline). A few playbooks Ansible reads but
  saving refused now save (a tab inside `{ ... }`, the `!unsafe` tag), and a `!vault` tag on a value that
  isn't text (`!vault 12`), which saving accepted, is now refused, as Ansible and a run refuse it. Error
  messages still start "Invalid YAML:" and give the line and column, in libyaml's wording, without the
  quoted line; "too many merged YAML entries" and "nested too deeply" read as before.
- **The dashboard opens with what matters now.** The Playbooks, Inventories, Templates and Credentials
  tiles are replaced by one line of counts: runs running and queued, runs that succeeded and failed in the
  last 24 hours, and the workers online, refreshed every 5 seconds. It warns when runs are queued and no
  worker is online. The counts come from `GET /api/stats` instead of downloading four whole lists.
- **The dashboard's failures are the last 7 days'.** "Recent failures" is now **Failures in the last 7
  days**, so an old failure no longer looks current.
- **Runs are a table on wide screens.** From 1024 px wide, the Runs page and the dashboard list runs as a
  table (number, run, who started it, when, how long it took, hosts, status), and the whole row opens the
  run. Narrower screens keep the cards.
- **Run lists say how long ago a run started** ("5 min ago", "3 h ago", or the date once it's a week
  old) instead of the full date and time to the second; hover over it for the exact time.
- **Smaller layout fixes.** On screens 1536 px and wider, every page's left edge now lines up with the
  logo. The New run form is at most 672 px wide instead of stretching across the screen, and its
  **Start run** button (with Update template, Save as template, the reason it's disabled and any refusal)
  sits in a bar that stays at the bottom of the window while you scroll the form. A field reached with Tab
  is scrolled clear of the bar, so it never hides the field you're on. The phone menu's "Admin"
  heading is in the same sentence case as the rest of the menu, and the Runs page drops a subtitle that
  only repeated what the list shows.
- **Live output stays where you are reading.** Scrolling up in a running run's output stops it jumping to
  the newest line; **Jump to the latest output** goes back to following it. The output box also uses most of
  the window instead of stopping at 512 px.
- **The backend image leaves out FastAPI's optional extras that Steerhouse doesn't use.** It no longer
  ships FastAPI's cloud deploy tool (and Sentry's SDK with it) or form parsing, and later FastAPI versions
  won't add the OpenTelemetry SDK and exporter (with protobuf). The server, its command line and everything
  the app uses stay the same.
- **Name and description boxes stop at what can be stored.** The name and description boxes for playbooks,
  inventories, groups, hosts, projects, credentials and vault passwords, and a run's host limit, no longer
  take more characters than Steerhouse can store. Some characters, such as emoji, count twice in a box, so
  a box may stop before the stored limit.

### Fixed

- **Text the database can't store gets a clear refusal instead of a server error.** A NUL character
  (`\u0000` in JSON) or half of a two-part character (a lone surrogate such as `\ud800`, for example half
  of an emoji) in a request made saving fail with a server error in most text fields: names and
  descriptions, a run's host limit, a project member's user name, the login form, passwords and private
  keys, the vault tool, the audit log's filters and checking an unsaved playbook. A few fields refused it,
  each in its own way. Every request to the API is now checked the same way before anything else, in the
  path, the query string and a JSON body's values and keys at any depth (a body only on routes that take
  one; headers and cookies can't bring either character into storage), and refused with a message naming
  where ("extra_vars.<key>: Text can't contain a NUL character", or "... half of a two-part character"),
  and nothing is saved. A key that holds such a character is shown as `<key>`, never by its own name. This
  also fixes checking an unsaved playbook that holds half a character, which failed inside the check's
  queueing. Playbook content with half a character, refused until now as "Invalid YAML" (or, when also too
  large, for its size), gets this answer too. The vault tool no longer encrypts text holding a NUL. A
  request from someone not signed in that holds such a character gets this answer instead of "not signed
  in"; it tells nothing about the server.
- **A worker's report holding a NUL no longer loses the run's result.** A NUL in a worker's report of how
  a run ended, in an artifact error or in its own name made the API fail with a server error; the worker
  then gave up and the run's real result was lost until the run was ended as stuck. The worker API now
  turns each NUL and each run of half characters in a report into `?` before checking or storing it (the
  worker already did this for half characters; it now does it for NUL too, so a new worker works with an
  older API). A run's artifacts and a refresh's output, uploaded as files, are not changed. A worker request
  the API refuses for another reason no longer gets back what it sent in the answer.
- **One odd variable from a dynamic inventory source no longer breaks the inventory.** A variable whose
  name or value, at any depth, holds a NUL or half of a two-part character is dropped with a warning naming
  the host or group ("host web1: dropped a variable: its name or value holds a character that can't be
  stored (a NUL or half of a two-part character)"), and the rest of the refresh is stored. Host and group
  names holding one were already skipped.
- **Text too long to store gets a clear refusal instead of a server error.** A playbook name over 255
  characters, an inventory name over 255 or description over 500, a credential or vault password name over
  150 or description over 500, and a run's host limit over 500 made saving fail with a server error. They
  are now refused with a message naming the field ("name: String should have at most 255 characters"), and
  nothing is saved. An empty name is refused too; a name of only spaces is still accepted. An inventory
  source whose config names a plugin over 200 characters is refused with "Config: 'plugin' must be at most
  200 characters".
- **A refused playbook name no longer changes the playbook's content.** Updating a playbook wrote the new
  content before the new name was saved, so a name that couldn't be saved still changed the file. Now the
  name is checked first, by the form and by the database, and a refused name leaves both the name and the
  content as they were. (As before, if writing the file itself fails, or saving fails after the file was
  written, the name and the content can still end up out of step.)
- **Form errors read clearly on the web pages.** When the server refused a form, pages showed "[object
  Object]". They now show each problem as "field: message", or just the message when it is about the whole
  form, several in one line.
- **A passkey with an ID longer than the WebAuthn standard allows is refused.** Adding a passkey whose ID is
  over 1,023 bytes is refused with "The passkey couldn't be checked: try again" before anything is stored.
  Real passkeys' IDs are far shorter.
- **Saving a playbook with a value that can't be read says why.** A playbook holding a bad date
  (`2001-13-45`), a number too big, or a `!!timestamp` tag on a mapping holding YAML's special `=` value key
  (`!!timestamp {=: 2001-01-01}`) made saving fail with a server error; it is now refused with "Invalid
  YAML: a value in it can't be read (a bad date or a number too big, say)", the reason a run gives. A run or
  check of a playbook or vars file holding such a mapping now stops with that reason too, naming the file,
  instead of "could not prepare the job".
- **Cancel no longer waits while a run's job is being prepared.** Cancelling a run whose job the server was
  preparing (which can take up to 30 seconds) waited until the preparation was over. A cancel that can't
  reach the run within about 2 seconds is now written down beside it and answered then, and the run shows as
  being cancelled. The run then ends "cancelled before it started" with nothing handed out, or, when the
  cancel came just after the job went out, its worker is told to stop within about 5 seconds. A run kept busy
  by anything else is waited for up to about 10 seconds; after that the cancel answers "busy, try again in
  a few seconds" (503) and changes nothing. A database migration adds a table for these cancels; there is
  nothing to configure.
- **A job being prepared no longer holds up the worker's check-ins.** While the server prepared a run's or
  check's job, the worker's heartbeat waited for it, for all of the worker's runs, checks, inventory refreshes
  and host key scans, so a slow preparation could stop its other runs as if the API were unreachable. The
  server now answers at once: "busy" for the one being prepared, which isn't renewed then, and renewed for the
  others. The server now renews a refresh's and a host key scan's lease when it hands out their job, as it
  already did for runs and checks, and a refresh's lease again with its combine job, and says so in its
  answer; the worker then counts the hand-out as a check-in from when it asked for the job. A heartbeat no
  longer cuts back a lease a hand-out has just set. There is nothing to configure; an older worker keeps
  working with a newer server, waiting as before, until it is upgraded
  ([security](docs/security.md#details-by-feature)).
- **A worker's own lease count no longer starts late after a slow claim answer.** The worker stops a run,
  check, refresh or scan itself when it hasn't renewed its lease for 45 seconds, inside the server's 60. For
  a new task it counted from when the claim's answer arrived, while the server's lease started when it made
  the claim, so an answer delayed by more than about 15 seconds could let a task outlast its lease if its
  heartbeats then failed. The claim's answer now says how long the server waited for work before making the
  claim, and the worker counts from when it sent the claim plus that wait, never later than the lease's
  start. The worker also sends a heartbeat right after a job (or a refresh's combine job) arrives, instead
  of up to 5 seconds later, so a failed one still leaves time for another. There is nothing to configure;
  the server and workers can be upgraded in either order (a worker counts from the answer's arrival, as
  before, with an older server) ([security](docs/security.md#details-by-feature)).
- **A run page that can't load says why.** A run that doesn't exist (or that you can't see) showed
  "Loading…" forever; it now says so, with a link back to Runs. If the server stops answering while a run is
  live, the page warns that the status may be out of date and keeps trying, instead of silently showing
  "running" after the run ended. A run that can't be loaded for another reason names the run and says why.
- **Lists that fail to load say so instead of loading forever or looking empty:** the Runs page, each
  dashboard section and count, and the playbook, inventory, target, credential and vault password lists on
  the run form. On the run form, an empty list now says there is nothing in the project yet and links to the
  page where you add one. A failed environment credential list is shown under its own heading.
- **"The Steerhouse API couldn't be reached"** replaces "Something went wrong" everywhere a request gets no
  answer at all (the server or the network is down). The dashboard used to say this for any failed load; when
  the API answers with an error, it now shows that error instead.
- **Keyboard and screen reader fixes.** A **Skip to content** link is the first stop on every page. The
  Admin menu's pages and Account are real links, so they open in a new tab. Sign-in and run form errors are
  read out when they appear, and the run form's extra vars and timeout errors are shown under their fields.
  The secret store path and SSH role fields on the Credentials page show a focus ring.
- **Run cards on phones wrap cleanly.** When a card's details (who, when, how long, hosts, commit) run onto a
  second line, that line now starts with a value instead of a "·", and the commit no longer has a wider gap.
- **Runs and checks always report, whatever bytes their output holds.** A run whose output held bytes that
  aren't UTF-8 stayed "running", because its output couldn't be sent; so did a run that left a file whose name
  isn't UTF-8 in its artifacts directory, and a playbook check whose findings or error held such bytes never
  completed. Everything a worker sends now shows each run of such bytes as `?`, as Ansible prints them. A run
  whose artifacts directory holds a name that isn't UTF-8 keeps no artifacts and says why ("a name in
  ARTIFACTS_DIR isn't UTF-8: none were kept"), as when over a limit
  ([runs](docs/user-guide/runs.md#artifacts)).

### Security

- **Text that breaks reading is no longer stored.** Host and group variables, a run's or template's extra
  vars and other JSON values accepted a NUL character or half of a two-part character and stored it, after
  which reading failed: an inventory's page for good, the run list and the audit log for everyone, and the
  read-only analytics views behind the Grafana dashboards. The API now refuses such text in the path, query
  string and JSON body of every request, replaces it with `?` in workers' JSON reports, and drops a dynamic inventory variable that holds it (see
  Fixed). Values stored before this change are not repaired: an install that already has one can still
  have a page that doesn't load.
- **filelock updated to a fixed version.** filelock, which ansible-lint depends on, went from 4.2.12 to
  4.3.3 (the fixes landed in 4.3.0), which clears the known vulnerabilities the dependency audit reported in
  it. Only `backend/uv.lock` changed.
- **wcmatch updated to a fixed version.** wcmatch, which ansible-lint depends on, went from 11.2 to 13.0,
  which clears the known vulnerability the dependency audit reported in it (GHSA-5fhc-4v76-7q52 /
  CVE-2026-141598, a medium-severity regular expression denial of service). Only `backend/uv.lock` changed.
- **parse5 updated to a fixed version.** parse5, which the frontend tests use through jsdom, went from
  8.0.1 to 8.1.1 (and its dependency entities from 8.1.0 to 9.0.0), which clears the known high-severity
  vulnerability the dependency audit reported in it (GHSA-wp8c-jm64-5g84). It is used only by tests. Only
  `frontend/package-lock.json` changed.
- **Limits on saving a playbook.** Saving a playbook read it whatever its size, with the slower YAML reader
  written in Python: a 1 MiB list of small numbers, the slowest of the list shapes measured, took up to
  half a minute, holding up the server while it did. Saving now refuses a playbook over 1 MiB (the limit
  runs, checks and git sync already had) before reading it, and stops reading past 250,000 YAML values, as
  a run does; on the test machine those 1 MiB lists are now refused in about 3 to 4 seconds. The bundled
  web server now accepts requests of up to 2 MiB for the API, so a playbook near the limit usually gets
  the API's reason instead of the web server's own error page (an unusual one, made mostly of line breaks
  or quotes, can pass 2 MiB once written as JSON while still within the 1 MiB limit); if you run your own
  reverse proxy in front of Steerhouse, let it pass 2 MiB too (see [installing](docs/installing.md)).
- **A base-60 number can no longer hold up saving or a run.** YAML reads `1:30:00` as a base-60 number
  (5400), and the YAML library builds one in time growing with the square of its length: a single such
  number of 1 MiB, one value, so not stopped by the value limit, took about 47 seconds to read on the
  test machine, when saving and again before a run or check. Saving and getting a run or check ready now
  refuse a number with more than 2,419 base-60 parts before building it, with "a value in it can't be read
  (a bad date or a number too big, say)": 2,419 is the most a base-60 number in YAML's own form can have
  without passing 4,300 digits (Python's limit, past which decimal numbers were already refused). The limit
  is on the parts, so a number tagged `!!int` with more parts is refused even when its value is small
  (`!!int 1:-59:-59:...`, which Ansible reads as 1); no real playbook holds one. Ordinary base-60 numbers
  read as before.
- **A limit on how much YAML getting a run ready reads.** Before a run or a playbook check starts,
  Steerhouse reads the playbook and the repository's vars files to find the secrets it must hide. The
  files' sizes were limited (256 KiB each, 4 MiB together), but the time it takes depends on how many values
  they hold: 4 MiB of short list entries took 12 to 26 seconds on a test machine, most of the 30 seconds
  the server allows. Each run or check now reads at most 250,000 YAML values, counted for it alone as they
  are read, so reading stops at the limit (about 2 to 4 seconds there) and the run or check stops with a
  reason naming the file, before a worker or an SSH certificate is involved.
- **A limit on the vault password checks before a run.** Before a run starts, Steerhouse tries the project's
  vault password on every vaulted value it finds, to hide what they hold from the output, and each try is a
  deliberately slow check (about 17 ms). Nothing limited how many one run made, so a repository full of
  vaulted values that don't open could keep the server busy for minutes while the worker waited. Each run
  now makes at most `VAULT_CHECK_LIMIT` checks (300 by default, about 5 seconds), counted before each starts;
  each value tried counts, whatever its random part, and a value or a whole-file vault found again, or one
  that isn't valid vault text, costs none. Past the limit
  the run fails before it starts, gets no SSH certificate, and says so with one reason that names the
  setting. The keys Ansible keeps from these checks are dropped once a run's secrets are found, so they no
  longer add up in the server's memory run after run
  ([runs](docs/user-guide/runs.md#following-a-run), [security](docs/security.md#details-by-feature)).
- **A slow job hand-out ends the run with a reason, not "worker lost".** The worker now waits 40 seconds for
  a run's job instead of 15. When even that runs out it doesn't ask again, since the job can be handed out
  only once, and ends the run (or the refresh, check or host key scan) with "the job took too long to
  prepare". The server stops a run's or check's preparation itself when finding its secrets passes 30
  seconds, with the same reason, before any SSH certificate is issued. The run's lease is renewed when the
  job is handed out, and so is a playbook check's, so a slow preparation isn't mistaken for a lost worker.
- **A vars file Ansible can't read stops a run or check naming it.** A playbook, vars file or whole-file
  vault's content with a bad date or time (`2001-13-45`, `2001-01-01 25:00:00`) or a decimal number over
  4,300 digits (which Ansible refuses too) made secret collection fail with a general error, as did a long
  hex, octal or binary number under a secret-looking name, which Ansible reads but which can't be turned into
  text to hide. The run or check now stops with
  "`<file>` can't be read: a value in it can't be read (a bad date or a number too big, say)", never
  quoting the file ([runs](docs/user-guide/runs.md#following-a-run), [playbooks](docs/user-guide/playbooks.md#playbooks)).

- **Secrets in vars files behind symlinks, and in roles wherever Ansible finds them, are hidden too.** In a
  git repository, a `group_vars` or `host_vars` file or folder, a role, a `vars/` file or folder, or any
  folder above them can be a symlink to somewhere else in the repository, and Ansible follows it. Ansible
  also finds a role outside the top-level `roles/`: in a `roles/` folder beside the playbook, in a folder an
  `ansible.cfg` names with `roles_path`, beside the playbook itself, beside the role that depends on it, or
  by a path. Collecting the values to hide from a run's output or a check's findings read only regular
  files, and only the top-level `roles/`, so vaulted values and values under secret-looking keys there could
  show. Now every file anywhere below a folder named `group_vars`, `host_vars`, `vars` or `defaults` is
  read, wherever that folder is, through any number of links: linked files and folders, links in the middle
  of a path, chains. That takes in a role's `vars` and `defaults` wherever Ansible finds the role, with no
  need to read `ansible.cfg`, and the files a role loads by name from folders below them. A file in such a
  folder that Ansible never uses is read too, so values under secret-looking keys in it are hidden as well.
  A file that isn't UTF-8 is read too, and so is a whole-file vault whose content isn't UTF-8: Ansible reads
  them as well (it escapes the bytes that aren't UTF-8, and a JSON file can still load), so their secrets
  could show, before this release too. Each such byte is read as a character of its own, so keys that differ
  for Ansible stay apart. Only a file holding a NUL byte is skipped, since no YAML or JSON reader accepts
  one, and never a whole-file vault: Ansible decrypts one with a NUL in its header. A file is read once,
  named by its real path in the repository (for a `group_vars/all.yml` linking to `shared/all.yml`, that is
  `shared/all.yml`, the file to change), and counts toward the size, merge and nesting limits like any
  other. A file is read however many links it takes to reach, even past the 40 Linux follows on one path,
  because Ansible opens some folders (a role's, say) by their real path first and can get further. Only a
  link to nothing or a loop of links is skipped, as there is nothing to read. Collecting takes time and
  memory in proportion to the repository's size, whatever its shape (loops of folder links, long chains of
  links or of linked folders, deep folders). Links are resolved within the stored copy of the commit, never
  on disk. Sync refuses links that point outside the repository; if a stored copy holds one anyway, the run
  stops before it gets an SSH certificate ("not run: symlink `group_vars/all.yml` points outside the
  repository, so it can't be checked for secrets"), and a check stops the same way ("not checked: ...")
  ([runs](docs/user-guide/runs.md#following-a-run), [security](docs/security.md#details-by-feature)). Git
  inventory sources of the file kind still skip linked vars files, as before.
- **Secrets in JSON vars files indented with tabs are hidden too.** Ansible reads every vars file and
  playbook as JSON first, whatever its name, and only when that fails as YAML, with libyaml (a YAML reader
  written in C). Collecting the values to hide from a run's output or a check's findings read every file as
  YAML with the reader written in Python, and a file it couldn't read counted as empty. So a JSON vars file
  indented with tabs, which YAML refuses, loaded in Ansible and its secrets could show; so could those of a
  JSON file starting with a byte-order mark and holding tabs inside its braces, which only libyaml reads, and
  those of a vars file using Ansible's own `!unsafe` or `!vault-encrypted` tags. Now each file is read the
  ways Ansible reads it: as JSON, including Ansible's JSON forms of a vaulted value (`{"__ansible_vault":
  "..."}`) and of a value it won't template (`{"__ansible_unsafe": "..."}`), and as YAML with libyaml and
  Ansible's tags. A file that reads as JSON is read as YAML too, and the values of both readings are hidden:
  Ansible's JSON reader gives up on some files this one reads (a lone surrogate, deep nesting) and reads
  them as YAML instead, and a playbook can read a vars file other ways (`lookup('file') | from_json`) that
  show entries Ansible's JSON forms leave out. A secret holding an escaped emoji (`"\ud83d\ude00"`) is read
  as the one emoji Ansible shows, and hidden in that form. A file that reads as JSON and whose lists and
  mappings sit more than 400 levels one inside another stops the run or check like a YAML file nested too
  deeply ("`<file>` can't be read: nested too deeply")
  ([runs](docs/user-guide/runs.md#following-a-run), [security](docs/security.md#details-by-feature)).
- **Vaulted secrets are decrypted and read the way Ansible does.** Collecting the values to hide from a run's
  output tidied each vaulted value before decrypting it (it split lines on more kinds of line break, dropped a
  first line holding `!vault` and stripped each line). Ansible doesn't, so a whole-file vault whose first line
  had an extra field holding `!vault`, a form feed or a vertical tab opened in Ansible but not here, and its
  secrets could show. Each vaulted value in a repository's files is now tried as Ansible reads it first, and
  tidied as before only when that fails, so nothing that decrypted before stops decrypting. Vaulted extra vars
  and host vars, which runs hand to Ansible tidied, are tried both ways, and every content that decrypts is
  hidden. Vaulted values inside a whole-file vault (a vars file or the playbook) are decrypted too, as Ansible
  decrypts them, and so are vaulted values used as a mapping's key, in a `!!set`, or in `!!omap` and `!!pairs`
  entries: all of these could show. A file is a whole-file vault only when it starts with `$ANSIBLE_VAULT`
  exactly, as for Ansible: one with anything before that (a space, a blank line, a byte-order mark) was
  skipped, though Ansible reads it as YAML when it can, so its values could show. A vaulted value whose
  decrypted content isn't UTF-8 was left out, though Ansible decrypts it and prints each run of such bytes as
  `?`: it is now read the way a vars file that isn't UTF-8 is, and hidden in the forms Ansible shows it in. A
  value that also holds the characters U+10DC80 to U+10DCFF, which those bytes are read as, stops the run and
  names where it came from: the file, "the playbook", "extra vars" or "host vars". A `!vault |` block pasted
  into extra vars or a host's vars, which runs hand to Ansible as a vaulted value, is decrypted for hiding
  too. Each vaulted value, and each whole-file vault's text, is decrypted once, however often it appears;
  each try is a deliberately slow password check, so a large vars file full of vaulted values that don't
  decrypt takes some seconds to look through, as before
  ([runs](docs/user-guide/runs.md#following-a-run), [security](docs/security.md#details-by-feature)).

- **React Router 7.18.7**, which fixes two advisories in versions before 7.18.5
  ([GHSA-2rq8-3rm6-2w8f](https://github.com/advisories/GHSA-2rq8-3rm6-2w8f),
  [GHSA-qhgm-jj2j-75wj](https://github.com/advisories/GHSA-qhgm-jj2j-75wj)). Both are in server rendering
  and data loading, which Steerhouse's web UI doesn't use: it renders in the browser with plain routes.

## [0.12.0] - 2026-11-29

You can see which SSH keys a run will install before starting it, and wide screens get wider list pages and a
Compact density. Files that make YAML merge keys copy too much, or that are too big or too deeply nested to
check for secrets, are now refused instead of slowing the server or leaving secrets unhidden.

### Upgrading

- Runs and playbook checks now stop, naming the file, where they used to go ahead: on a repository vars file
  over 256 KiB or more than 4 MiB of vars files in total, on a playbook or vars file nested too deeply to
  check for secrets, and on a playbook or repository vars file whose YAML merge keys would copy more than
  100,000 entries or that has a mapping merging itself. Saving such a merge-key playbook is refused and git
  sync skips the file with a warning. If you have files like these, make them smaller or simpler.

### Added

- **The SSH keys a run will install, shown before it starts.** **Show SSH keys** under the extra vars on
  the run form lists the keys the playbook's `authorized_key` tasks would install or remove with the extra
  vars as typed: each key's type, `SHA256:` fingerprint and comment, read from key lines in the playbook or
  fetched from key URLs such as `https://github.com/<user>.keys` (public `https` addresses only), and in
  plain words why a key can't be shown (it depends on an inventory variable or a lookup, a value is masked,
  the server isn't public). A `default` standing in for an unknown variable is used and flagged, as the
  inventory may set it. Nothing is fetched until it is pressed, the result is cleared when the playbook
  or the extra vars change, and starting a run never depends on it. Fetching is bounded: uncompressed
  pages only, 20 seconds per preview from reading the playbook on and 10 per address, playbooks read up
  to a limit, and at most 2 previews at once on the server and 1 per person. Tasks in roles and included files aren't read ([user guide](docs/user-guide/runs.md#the-ssh-keys-a-run-will-install),
  [security](docs/security.md#details-by-feature)). New endpoint: `POST /api/runs/ssh-keys`.
- **Wider list pages on wide screens.** On screens 1536 px and wider, the runs list, a run's page, an
  inventory's page and group graph, and the audit log use up to 1440 px instead of about 1150 px, and the
  header always does. Forms and other pages keep their width.
- **A Compact density.** The account menu (or the menu button on a phone or tablet) has a **Density** choice:
  Comfortable, the default, or Compact, which tightens the spacing of the run's per-host grid and compare
  view, the host lists, the runs list and the audit log. It is remembered in this browser
  ([user guide](docs/user-guide/README.md#the-header)). The status buttons in the per-host grid are now at
  least 24 px tall.

### Changed

- **Dependency updates come from Renovate instead of Dependabot** ([`renovate.json`](renovate.json)): the
  same manifests are watched, minor and patch updates arrive grouped (one pull request each for the backend,
  the frontend and the GitHub Actions, and one for container image patch versions and digests). Patch and
  minor updates of packages and GitHub Actions merge by themselves once the required checks pass and the
  release is 3 days old (new: Dependabot had no such wait); container images, major versions and the uv
  group wait for the maintainer ([docs/dependencies.md](docs/dependencies.md#tracking-dependencies)).
- **Renovate now merges every update by itself**, container images and major versions included, once the
  required checks pass and the release is 3 days old; only the uv group still waits for the maintainer
  (replaces the limit on patch and minor updates above).

### Fixed

- **YAML nested thousands of levels deep is refused as invalid YAML.** Saving such a playbook, Galaxy
  requirements or an inventory source config gave a server error instead of "Invalid YAML: nested too
  deeply"; an installed role whose metadata is like that broke the Galaxy page's list of roles (it is now
  skipped), and a repository's `.ansible-lint` like that now says it "can't be read".

### Security

- **YAML merge keys are bounded everywhere YAML is read.** A small file whose merge keys (`<<: *base`)
  merge mappings that merge each other made the API copy millions of entries while reading it, holding up
  every request meanwhile. Saving a playbook, git sync, preparing a run or a playbook check, Galaxy
  requirements and installed roles' metadata, inventory source settings and a repository's ansible-lint
  settings now refuse a file whose merges would copy more than 100,000 entries, or with a mapping that
  merges itself, before copying them (the SSH key preview keeps its 10,000, and a mapping that merges
  itself no longer makes it fail). This bounds the copying merges cause, not reading itself: the YAML
  library still takes longer the larger a file is (some seconds for a megabyte), merges or not; a size
  limit on saving playbooks is a separate roadmap item. Saving such a playbook is refused as invalid YAML; git sync skips the file with
  a warning ("`<path>` is skipped: too many YAML merge keys") and still succeeds. A run or check whose
  playbook or repository vars file is refused **doesn't run**: its secrets couldn't be hidden from the
  output, so it ends with "not run: ..." or "not checked: ..." and the file's name (never its contents),
  and a run gets no SSH certificate; it used to treat such a file as empty, leaving its secrets unhidden
  ([security](docs/security.md#details-by-feature), [runs](docs/user-guide/runs.md#following-a-run)). A run's
  SSH certificate is now issued after its secrets are collected.
- **A playbook vault-encrypted as a whole is read with the merge limit too.** With the run's vault
  password it is decrypted and read with the limit like any playbook, so such a run whose decrypted
  playbook is refused doesn't run either. What its output hides is unchanged.
- **Vars files too large to look through for secrets stop the run or check.** A repository vars file over
  256 KiB, or more than 4 MiB of them together, used to be skipped, so Ansible read secrets Steerhouse
  never looked for. Such a run ends with "not run: `<path>` is too large to check for secrets (over 256
  KiB)" or "not run: the repository's variable files are too large to check for secrets (over 4 MiB)",
  a check with "not checked: ...".
- **A playbook or vars file nested too deeply to look through for secrets stops the run or check.** A
  file nested thousands of levels deep (which YAML aliases can build in a few KB) used to count as having
  no secrets, though Ansible may still read it; such a run now ends with "not run: `<file>` can't be read:
  nested too deeply", a check with "not checked: ...". A long chain of merge keys no longer counts as
  deep: the merge limit follows merges without using Python's stack, so such a file is read (or refused
  by the limit) however much of the stack is already in use.
- **Three backend dependencies updated to fixed versions.** dnspython 2.8.0 to 2.9.2, filelock 4.0.12 to
  4.2.12 and pyasn1 0.6.4 to 0.6.5 (the fixes landed in 2.9.2, 4.2.1 and 0.6.5), which clears the known
  vulnerabilities the dependency audit reported in them. Only `backend/uv.lock` changed.
- **wcmatch, which ansible-lint uses, updated to a fixed version.** wcmatch 11.0.1 to 11.2, which fixes a
  known vulnerability (CVE-2026-132276: matching a crafted file name could take very long), and with it
  bracex 3.0.1 to 3.2.4, which the new wcmatch needs. Only `backend/uv.lock` changed.

## [0.11.0] - 2026-10-23

Dashboards can show how many runs are running, queued and recently failed, with a key that can read nothing
else, and Heimdall gets a Steerhouse app. A sudo password kept vault-encrypted in a host's vars now works.

### Added

- **Run counts for dashboards**: `GET /api/stats` returns how many runs are queued and running, how many
  succeeded and failed in the last 24 hours, and how many workers are online, as numbers only. People see
  their projects' counts; an API key sees its own project's. A new **stats** API key preset can read these
  counts and nothing else, so a dashboard such as Heimdall, which keeps its key in plain text, can't read
  runs or their output with it ([user guide](docs/user-guide/projects-and-users.md#a-key-for-a-dashboard-heimdall)).
- **A Heimdall app**: `integrations/heimdall` holds an enhanced app for the Heimdall dashboard, whose
  Steerhouse tile shows running, queued and recently failed runs, ready to install by hand or to submit to
  linuxserver/Heimdall-Apps. CI checks it the way Heimdall-Apps checks a submission
  ([integrations/heimdall](integrations/heimdall/README.md)).

### Fixed

- **Vault-encrypted values in a host's vars or a run's extra vars are decrypted.** They reached Ansible as
  plain text, so an encrypted `ansible_become_password` gave the hosts the ciphertext as their sudo password,
  which they refused. They are now passed in forms Ansible decrypts with the run's vault password. A dynamic
  inventory source's values are still never decrypted. The Vault page's **Encrypt a value** now gives a JSON
  entry that pastes into a run's **Extra vars** or a host's **Vars** as is; the raw encrypted text it offered
  before wasn't valid inside JSON. The [user guide](docs/user-guide/credentials-and-secrets.md#vault-passwords)
  shows how to give hosts a sudo password this way.

### Changed

- Dependencies updated: oxlint 1.89.0, @codemirror/view 6.43.15 and the Radix slot primitive 1.5.0.

## [0.10.1] - 2026-10-22

The images are now published on Docker Hub, with GHCR as a mirror, and the README shows the project's build,
release and image badges. Steerhouse itself is unchanged.

### Upgrading

- `deploy/compose.yaml` now pulls the images from Docker Hub (`honeybeartech/steerhouse-backend` and
  `honeybeartech/steerhouse-frontend`). GHCR keeps getting the same signed images, so an installation that
  pulls from `ghcr.io/honeybeartech/…` can stay as it is; to switch, take the new compose file or change the
  `image:` lines. Docker Hub has the images from this release on.

### Added

- **Images on Docker Hub**: each release publishes both images to Docker Hub as well as GHCR: one build, the
  same digest in both, signed with cosign in each registry, with SBOM and provenance attestations, and listed
  in the release's `images.txt`. The Docker Hub pages are kept up to date from `docs/dockerhub.md`. The
  Docker Hub token the release workflow needs lives in a `dockerhub` environment that only version tags can
  use ([GOVERNANCE.md](GOVERNANCE.md#the-projects-own-secrets)).
- README badges for the Docker Build and fuzzing workflows, the latest release, the Docker Hub image (version,
  size, pulls), the GHCR mirror and the license.

## [0.10.0] - 2026-10-22

Steerhouse has a look of its own: a mark, a violet accent and the Geist fonts, and a light theme beside the dark
one. The contrast of every colour pair is now tested in both themes.

### Added

- **A light theme.** Steerhouse still opens in its dark theme; your user name in the header (or the menu
  button on a phone) now offers **Dark**, **Light** and **Same as device**, which follows the system's setting.
  The choice is remembered in this browser (`steerhouse-theme` in local storage) and applied before the page is
  drawn. Run output, the code editor and the group diagram follow it too: coloured Ansible output is drawn in
  the theme's own status colours, so it keeps its contrast on a light background.
- **The WCAG contrast of every colour pair is tested** in both themes on every pull request
  (`frontend/src/test/contrast.test.ts`): text and links on each surface, button text, each run status on the
  surfaces and on its own badge, input borders and the focus ring. The browser check measures every page and
  the sign-in screen in both themes. [Accessibility](docs/accessibility.md) lists the pairs.

### Changed

- **A new look.** Steerhouse has a mark, the wheelhouse seen from above (a bow-shaped outline around a compass
  needle), in the header, on the sign-in screen, as the browser tab's icon (which follows the browser's light
  or dark setting), as the icon when the app is added to a phone's home screen, and in the README. The accent
  is now violet (`#a99bff` dark, `#5a3fd6` light) instead of cyan, so links and the current page no longer
  look like Ansible's cyan "skipped". The fonts are Geist Sans and Geist Mono (SIL Open Font License 1.1),
  served by Steerhouse itself, instead of Inter and JetBrains Mono. Text boxes, selects and outline buttons
  have a border with 3:1 contrast. The README shows screenshots of the dashboard, run output and an inventory
  in both themes and on a phone.
- Dependencies updated: uv 0.13.5 and the latest `nginx-unprivileged` 1.31 image in the containers, joserfc
  1.7.7, black 26.10.1 (CVE-2026-114134; it comes with ansible-lint), CodeMirror (language 6.13.1, view 6.43.14),
  the Radix label and switch primitives, lucide-react 1.59.0 and hypothesis 6.170.2.

## [0.9.0] - 2026-10-21

Runs show what each host did in each task and can be compared side by side. An optional compose profile runs
Prometheus and Grafana already connected to Steerhouse, and Microsoft Entra sign-in works through a configurable
email-verified claim.

### Upgrading

- `deploy/compose.yaml` gained the `monitoring` profile and the backend a `monitoring` network and two optional
  settings (`METRICS_TOKEN`, `METRICS_HOST`): replace your compose file as for any release. Nothing else changes
  unless you turn the profile on.

### Added

- **Monitoring profile.** `deploy/compose.yaml` has an optional `monitoring` profile that runs Prometheus and
  Grafana already connected to Steerhouse: a one-shot `monitoring-setup` creates the read-only `grafana_ro`
  database role (`python -m app.cli monitoring-setup`; its password comes from `secrets/grafana_db_password`,
  stored as a SCRAM verifier) and writes Prometheus's scrape config and Grafana's data sources and the three
  dashboards (carried in the backend image). Grafana listens on `127.0.0.1:3000` (`GRAFANA_BIND`) with its admin
  password from `secrets/grafana_admin_password`; Prometheus is never published. Turn it on with `METRICS_TOKEN`,
  `METRICS_HOST=0.0.0.0` and `COMPOSE_PROFILES=monitoring` in `.env`; see
  [docs/installing.md](docs/installing.md#7-monitoring-with-prometheus-and-grafana-optional). Dependabot now also
  watches the images in `deploy/compose.yaml`.
- `OIDC_EMAIL_VERIFIED_CLAIM` (and `email_verified_claim` per provider in `OIDC_PROVIDERS`): the ID token claim
  that says the provider verified the email, `email_verified` by default. Microsoft Entra sends no
  `email_verified`, so its sign-ins were refused as `not_linked`; name `xms_edov` there (see the README). The
  claim must be the JSON value `true`, and the audit log names the claim when it isn't.
- **By host** tab on a run: what each host did in each task (ok, changed, failed, ignored, skipped,
  unreachable) with the module's short message, tasks where hosts differ highlighted, refreshing while the run
  goes (`GET /api/runs/{id}/hosts`, from the stored output; API keys may read it like the run's log).
  **Compare with…** puts two runs side by side, matching tasks by play, role, name and occurrence.
- `GET /api/runs` takes `playbook_id` and `inventory_id` to list only runs of one playbook or inventory.

### Changed

- Dependencies updated: Grafana 13.2.4 in the monitoring profile, uv 0.13.4 in the backend image, React and
  React DOM 19.3.1 (bumped together from now on), SQLAlchemy 2.1.5, pydantic-settings 2.16.0, ansible-lint 26.10.1
  and other patch updates. Dependabot also watches the images in `deploy/compose.yaml`, and a bump to them is
  never merged without a look.

## [0.8.0] - 2026-10-21

Single sign-on grows up: several OpenID Connect providers, project roles from OIDC groups, and logout at the
provider. The secret store can log in with a JWT or Kubernetes service account and keep the credential
encryption key wrapped by its Transit engine, and an inventory's groups can be drawn as a diagram.

### Upgrading

- There are no new database migrations (the latest is still 0036).
- Nothing changes unless you set the new variables: `OIDC_ROLE_MAP`, `OIDC_PROVIDER_LOGOUT`, `OIDC_PROVIDERS`,
  `SECRETS_STORE_AUTH=jwt|kubernetes`, `CREDENTIAL_ENCRYPTION_KEY_WRAPPED`.

### Added

- Project memberships from OpenID Connect groups: `OIDC_ROLE_MAP` maps groups in the ID token (the claim
  named by `OIDC_GROUPS_CLAIM`, default `groups`) to project roles by project name, like the GitHub team
  mapping. Each SSO sign-in adds, changes or removes the memberships it granted (marked **via SSO**,
  audited); memberships set by hand always win, and a password sign-in or **Unlink SSO** removes the granted
  ones. A groups claim that isn't a list of strings, or that the provider replaced with a pointer (Entra's
  overage), refuses the sign-in.
- `OIDC_PROVIDER_LOGOUT` (off by default): **Log out** on a session that came from OpenID Connect also ends
  the user's session at the provider (RP-initiated logout via its `end_session_endpoint`; register
  `<PUBLIC_URL>/login` as a post-logout redirect URI). `POST /api/auth/logout` now answers `{ok, redirect}`.
- Several OpenID Connect providers: `OIDC_PROVIDERS` (a JSON list, replacing the single-provider `OIDC_*`
  settings, which keep working for one provider) gives each provider a slug, its own button, callback URL
  (`/api/auth/oidc/<slug>/callback`), state cookie, role map, groups claim, provider logout and an optional
  `allowed_email_domains` that narrows `SSO_ALLOWED_EMAIL_DOMAINS`. An account still links to one provider.
  The provider with the slug `oidc` keeps the original URLs and cookie. `GET /api/auth/providers` also lists
  `oidc_providers`; the audit log names the provider (`detail.provider`).
- **Diagram** view of an inventory's groups (next to **Tree** on the group graph page): a pan-and-zoom
  node-link diagram laid out left to right, one box per group with a line from each parent, folding and
  unfolding of the groups below one, the line to the picked group highlighted, and up to 25 of a group's hosts
  on demand. It is loaded only when opened (React Flow and dagre, MIT) and the tree stays the accessible way
  in; `view=diagram` is in the page's address.
- Secret store login with a JWT: `SECRETS_STORE_AUTH=jwt` or `kubernetes` with `SECRETS_STORE_ROLE` and a
  JWT file (`SECRETS_STORE_JWT_FILE`, by default the pod's service account token for `kubernetes`;
  `SECRETS_STORE_JWT_MOUNT` for a non-default mount). The file is read at every login, and Steerhouse logs in
  again at two thirds of the token's life and once after a denial, like AppRole. The workers refuse to start
  with the new variables set, like the other store settings.
- The credential encryption key can be kept wrapped by the secret store's Transit engine:
  `CREDENTIAL_ENCRYPTION_KEY_WRAPPED` (a `vault:v1:...` ciphertext) instead of `CREDENTIAL_ENCRYPTION_KEY`,
  with `SECRETS_STORE_TRANSIT_MOUNT` / `SECRETS_STORE_TRANSIT_KEY`. Steerhouse unwraps it at start-up into memory
  only (its login needs just `decrypt` and `rewrap`); while the store is away it still starts, and what needs the
  key waits (API calls answer 503, runs wait like for any store outage). New commands `wrap-key` and
  `rewrap-key`, and `key_wrapped` / `key_locked` / `key_error` in `GET /api/secret-store/status`. The workers
  refuse to start with the new variable set.
- README: trusting a private CA for an OpenID Connect provider (`SSL_CERT_FILE`).

## [0.7.0] - 2026-10-20

The secret store reaches more of Steerhouse: git tokens can live in it, existing secrets can move into it, runs
record the secret versions they read and wait out a store outage. GitHub sign-in can be limited to
organisations and teams, and teams can grant project roles.

### Upgrading

- The API applies database migrations 0033, 0034, 0035 and 0036 when it starts.
- With `GITHUB_ALLOWED_ORGS`, `GITHUB_ALLOWED_TEAMS` or `GITHUB_TEAM_ROLE_MAP` set, GitHub asks people who
  already approved Steerhouse's OAuth app to approve the `read:org` scope at their next sign-in.

### Added

- A git source's HTTPS token can live in the secret store: pick **In OpenBao** (or your store's label) for
  the token and give its path and key; Steerhouse reads it at each sync and connection test and never stores it.
- **Edit reference** on a credential or vault password in the secret store points it at another path or key
  (`PATCH /api/credentials/{id}`, `PATCH /api/vault-passwords/{id}`): read once to check it, audited with the
  old and new locations, and used by queued runs when they start.
- **Move to OpenBao** (opt-in, `SECRETS_STORE_ALLOW_MOVE`): a key, vault password or set of environment
  variables stored in Steerhouse moves into the secret store as a new secret (check-and-set 0 after checking the
  path is empty, read back and compared, never over an existing secret), and Steerhouse keeps a reference
  (`POST /api/credentials/{id}/move-to-store`, `POST /api/vault-passwords/{id}/move-to-store`). Steerhouse's
  policy needs `create`, never `update` or `delete` (see the README).
- A run records the KV version of each secret-store reference its job read (`secret_reads`), shown on its
  page; the locations only to members who may list the project's secrets.
- GitHub sign-in limited to orgs and teams: `GITHUB_ALLOWED_ORGS` (active members) and `GITHUB_ALLOWED_TEAMS`
  (`org/team-slug`, direct members), checked at every sign-in and failing closed; an org that restricts OAuth
  apps is named in the audit log. Refused sign-ins show a new message on the login page.
- Project memberships from GitHub teams: `GITHUB_TEAM_ROLE_MAP` maps teams to project roles by project name.
  Each GitHub sign-in adds, changes or removes the memberships it granted (marked **via GitHub**, audited);
  memberships set by hand always win, editing a granted one (or **Make manual**) makes it manual, and a
  password sign-in or **Unlink SSO** removes the granted ones. The members API reports `granted_by`.

### Changed

- While the secret store is down (unreachable, sealed, or refusing Steerhouse's login), runs and inventory
  refreshes that need it wait in the queue instead of failing: up to `SECRETS_STORE_WAIT_MINUTES` (default 15)
  from when the outage began or they were queued, if later. Steerhouse tries again every 30 s, starts them once
  the store answers, and fails them with the reason after that (`0` keeps the old behaviour). The probe checks
  every 15 s while the store is down, and the Workers page shows since when.

## [0.6.0] - 2026-10-15

Runs check SSH host keys and can be limited to their inventory's hosts; workers keep runs away from the
API and cloud metadata. Passkeys and `REQUIRE_ADMIN_2FA`, short-lived SSH certificates from the secret
store, environment credentials and artifacts for runs, API key limits and rotation, ntfy and Gotify. Dynamic
inventory sources now run on their own (each with its own credential and schedule), can be inventory files
and scripts from a git source, and the AWS and Proxmox plugins work. Upgrading needs this release's
`compose.yaml` and workers of this release: see Upgrading.

### Upgrading

- The API applies database migrations 0017 to 0032 when it starts. Each inventory's first refresh after
  the upgrade runs all its sources.
- **Inventory refreshes need workers of this release** (they run each source on its own); older workers
  take no refreshes. A failed source no longer fails the whole snapshot: the other sources' hosts are
  updated and the failed one keeps what it found last (the refresh still counts as failed and alerts).
  `constructed` sources no longer template strings that came from other sources.
- Runs on inventories that restrict network egress (none until a project admin turns it on) wait for a
  worker of this release whose egress filter is on.
- **Passkeys need `PUBLIC_URL`** set to the address people open Steerhouse at (`https://`, or `http://localhost`
  to try it out). The production `compose.yaml` now passes `PUBLIC_URL` and `REQUIRE_ADMIN_2FA` on from
  `.env`: replace it with this release's.
- `POST /api/auth/totp/recovery-codes` is now `POST /api/auth/recovery-codes`, `DELETE
  /api/users/{id}/totp` is `DELETE /api/users/{id}/two-factor` (it removes passkeys too), and the server
  command `reset-totp` is `reset-2fa`. The old names still work and are deprecated.
- The sign-in response for an account with two-factor login lists the `methods` it can finish with.
  `POST /api/auth/totp/enable` returns `recovery_codes: null` when you already had codes (from a passkey).
- **Upgrade the workers with the API.** Runs on inventories that check SSH host keys (every new
  inventory) wait for a worker of this release ("Waiting for a worker that checks SSH host keys").
- **Inventories you already have keep running without host key checking**, as before. Turn it on per
  inventory (see Security below). New inventories check host keys from their first run.
- On an inventory that checks host keys, Steerhouse sets `ansible_ssh_args` and `ansible_ssh_executable`
  for its runs (as extra vars, so they win over everything else): inventory, play or extra vars setting
  either are ignored. Put your own ssh options in `ansible_ssh_common_args`, or in `ssh_args` in a git
  repository's `ansible.cfg` (kept, after Steerhouse's). Your own `-o UserKnownHostsFile=...` or
  `-o StrictHostKeyChecking=no` no longer apply there: give Steerhouse those keys instead.
- **Workers need the `NET_ADMIN` capability.** Replace `compose.yaml` with this release's (it adds
  `NET_ADMIN` to the worker and passes the new `WORKER_*` settings on); a production worker without it
  refuses to start. If the workers' network is restricted some other way, `WORKER_EGRESS_FILTER=false`
  keeps the old behaviour. Development setup: rebuild the images (`docker compose build`).
- **Runs can't reach cloud metadata any more.** Playbooks that used the host's cloud identity through the
  metadata service (an EC2 instance profile, an ECS task role, a managed identity) now fail to get
  credentials: give them a credential of their own, or set `WORKER_ALLOW_CLOUD_METADATA=true`.
- **Runs can't reach the API's container.** A playbook that called Steerhouse's API at `backend:8000` must
  use its public URL (through your reverse proxy) instead.

### Added

- Each dynamic inventory source runs on its own, with only its own credential, and shows what it found
  last or why it failed; the refresh history says what each source did.
- **Inventory scripts from a git source**: a script in a synced repository (with a `#!` line naming its
  interpreter) runs as a dynamic source in a worker slot, with the files of its directory and only its
  own source's credential; committers to that repository can run code there, as with synced playbooks.
- **Inventory files from a git source**: a dynamic source can be an INI or YAML inventory file (or a
  directory of them) in a synced git source, with the `group_vars/` and `host_vars/` beside it, read from its
  current commit and refreshed when a sync changes those files. A git source that inventory sources read from
  can't be deleted.
- **Per-source schedules**: a source can refresh on its own interval (or the inventory's, now the default
  for its sources), and a scheduled refresh calls only the sources that are due. Adding or editing a source
  runs just that source, edits of the inventory's own hosts only combine again, and each source has a
  **Refresh** button (`POST /api/inventories/{id}/sources/{source id}/refresh`).
- The AWS (`amazon.aws.aws_ec2`) and Proxmox (`community.proxmox.proxmox`) inventory plugins work: the image
  now ships boto3/botocore, requests and proxmoxer (also used by the AWS and Proxmox modules in playbooks).
  The source dialog has examples for both. The backend image is larger by about 30 MB.
- **Short-lived SSH certificates**: a credential of kind **SSH certificate** stores no key, only the secret
  store's SSH engine mount, a role and the users it may log in as. Each run gets a new key pair and a
  certificate the store signs for the run's timeout plus 5 minutes (or the role's maximum, with a warning),
  loaded into the run's ssh-agent; the run's page shows its serial, and the audit log records each one.
  Roles are per project (`<SECRETS_STORE_PATH_PREFIX>-<project id>-<role>`); turn it on with
  `SECRETS_STORE_SSH_MOUNTS`. Runs with such a credential wait for a worker of this release. The dev
  `openbao` profile's setup script now sets up an SSH CA and a role per project.
- **Runs limited to their inventory's hosts**: on an inventory set to **Only its hosts** (project admins,
  under **Network**; off by default), a run may reach only its hosts' addresses (any port), the first jump
  host of each, the inventory's extra entries (addresses, networks or names, with ports) and DNS; everything
  else is refused and listed on the run's page. The worker enforces it per slot with nftables; a run whose
  hosts' addresses can't be known before it starts doesn't start.
- **Passkeys** as a second factor beside authenticator apps: add up to ten under **Account** (password,
  then the browser's prompt), rename and remove them, and sign in with **Use a passkey**. Recovery codes
  now stand in for any second factor. Removing a second factor needs the password and a current one.
- **`REQUIRE_ADMIN_2FA`**: global and project admins without a second factor must set one up at their next
  password sign-in before they can do anything else (single sign-on and API keys are exempt).
- **Run artifacts**: files a playbook leaves in `$ARTIFACTS_DIR` (or `steerhouse_artifacts_dir`) are kept with
  the run, listed on its page and downloadable (one file or a `.tar.gz`) by people who can start runs and
  trigger API keys; they aren't scrubbed of secrets. Limits and retention: `RUN_ARTIFACT_MAX_MB` (100),
  `RUN_ARTIFACT_MAX_FILES` (1000), `RUN_ARTIFACT_RETENTION_DAYS` (30). Credentials may not set
  `ARTIFACTS_DIR`.
- **API key limits**: a key can be limited to source addresses (CIDRs) and to the playbooks and inventories
  it may start runs of; limits can be changed without a new token (audited) and survive rotation.
- **Environment credentials for runs**: a run (or template) can get up to five environment-variable
  credentials in the playbook's environment, for cloud modules (AWS keys, API tokens); their values are
  removed from the output. Credentials may no longer set `SSH_*` or `SUDO_*` variables.
- **Refresh the inventory before a run**: a run (or template, or API request with `"refresh_first": true`)
  can wait for a fresh refresh of its inventory's dynamic sources and run with what it finds; it fails if the
  refresh does. An inventory's **Refresh before every run** makes that the default.
- **ntfy** and **Gotify** notification channels: an ntfy topic (on ntfy.sh or your own server, with an
  optional access token) or a Gotify server and application token. Self-hosted servers on your network go in
  `NOTIFY_ALLOWED_PRIVATE_HOSTS`, as for webhooks.
- **Scan host keys**: a worker runs `ssh-keyscan` against an inventory's hosts (and jump hosts you name),
  from where runs connect, and a project admin picks which of the presented keys to trust, with keys that
  differ from the trusted ones marked. Workers must be upgraded to take scans.
- **SSH host keys** on an inventory's page: its mode, the hosts without a trusted key, and the keys (who
  pasted or which run learned them). Project admins switch the mode, paste known_hosts lines (with a preview
  of what changes), confirm learned keys and remove keys. A run's page names the hosts whose key ssh refused
  and the fingerprint they presented, and the Workers page marks workers too old to check host keys.
- A run's page shows which refresh of its inventory's sources it used: when it was taken and how many hosts
  the sources had then, kept with the run after the snapshot itself is pruned.
- **Rotate** for API keys: a new key with the same name, preset and lifetime replaces the old one, which
  stops working at once (it asks for the current password, like creating a key).
- API keys revoked or expired more than `API_KEY_RETENTION_DAYS` ago (90 by default, 0 keeps them) are
  deleted, and a revoked key's name can be used again.

### Security

- **Runs check SSH host keys.** Until now ansible-runner turned host key checking off, so a run would talk
  to whatever answered at a host's address. Each inventory now has a mode: `accept_new` (the default for
  new inventories) learns a host's key on its first run and fails runs where it changed; `strict` trusts
  only keys a project admin pasted or confirmed; `off` is the old behaviour (inventories from before this
  release). Keys are kept per inventory (`GET/PUT/POST /api/inventories/{id}/host-keys...`; project
  admins manage them), learned keys are kept only for addresses of the inventory's own hosts that had
  none, a refused key shows on the run and in the audit log, and a changed key raises the new
  "SSH host key changed" notification. Inventory vars can't turn the checks off; jump hosts are checked
  too on isolated workers.
- Runs, inventory refreshes and playbook checks can no longer reach the API's container (any port: the
  public API, the internal worker API, metrics) or cloud metadata services (`169.254.0.0/16`,
  `100.100.100.200`, their IPv6 and NAT64 forms). The worker installs nftables rules for its slot users,
  follows the API to a new address, and checks before its first run that a slot user is refused where it
  gets through itself. A production worker that can't install them refuses to start.
  `WORKER_BLOCKED_NETWORKS` blocks more addresses. A worker whose filter is off or couldn't be updated
  raises the new "Worker egress not filtered" alert, shows "egress open" on the Workers page, and reports
  `steerhouse_worker_egress_filtered` 0.
- In production the API gives no work to a worker that doesn't isolate runs (one started without
  `ENVIRONMENT=production`, or from before per-slot users); production workers already refused to start
  that way. Such a worker stays listed and raises the "Worker not isolated" alert.
- `CORS_ORIGINS` can't contain `*` any more: the API allows credentials, and a wildcard would let any site
  read it as the signed-in user. List the exact origins.
- The documentation now says what a trigger API key amounts to: its runs' extra vars are templated by
  Ansible, so whoever holds it can run commands in a worker slot and on the project's hosts, like an
  operator (never with become).

### Changed

- A worker logs that it is ready only after it has emptied every slot's user of leftovers from an earlier
  worker. Before, a slot could still be sweeping, and whatever ran as that user just then was killed.
- The web UI is built with Node.js 26 (the LTS line from 28 October 2026), up from 24. Only the build
  uses Node; the shipped frontend image is nginx.

### Fixed

- Stopping or restarting the API no longer waits up to 25 seconds for the workers' pending claim requests
  (longer than Docker's 10-second stop timeout, so the API could be killed before it finished). In
  development a hot reload left the API unreachable for that long; now it is back as soon as it has started.

## [0.5.0] - 2026-10-07

The rest of the security review's findings: API keys that outlived their creator, what playbooks can reach
of the process that runs them and what runs leave behind, Galaxy dependencies, unaudited changes and
probes, and a set of smaller hardening fixes. The two-factor setup's QR code works in production again, and
the run output viewer stays fast on long runs.

### Upgrading

- Follow [docs/upgrading.md](docs/upgrading.md) (back up, set `STEERHOUSE_VERSION=0.5.0`, pull, restart).
  The API applies database migration 0016 when it starts.
- **API keys follow their creator.** A key stops working while whoever created it is deactivated, no
  longer an admin of the key's project, or removed from it, and for good once they are deleted. Keys whose
  creator is already gone or deactivated stop working on upgrade: create new ones. Creating a key now asks
  for your current password (single sign-on users: a sign-in within the last 15 minutes).
- **Galaxy dependencies are no longer installed automatically.** List every collection and role you need
  in `requirements.yml`; an install's output names any declared dependency that is missing.
- **Environment-variable credentials:** a refresh that uses a credential holding a newly refused name
  (`AWS_CONTAINER_*`, AWS credential file paths or CA bundle, `GIT_*`, `KRB5*`, `OPENSSL_MODULES`,
  `SSH_AUTH_SOCK`, `HOSTALIASES`, `NETRC`) fails, naming it, until the variable is removed.
- **`ALLOWED_HOSTS`** (new): the host names the API answers to. Production answers to any host unless you
  set it (your reverse proxy decides). The development setup answers to localhost, 127.0.0.1 and the
  compose service only; add others to reach the backend's port under another name.
- API clients: `PUT /api/projects/{id}/members/{user_id}` no longer adds someone for a project admin (only
  global admins); add members with `POST /api/projects/{id}/members` by username. Validation errors (422)
  no longer include the submitted `input`.

### Security

- Inventory sources, environment-variable credentials and outgoing destinations are checked more tightly:
  refresh output whose host or group lists hold anything but names is refused (it caused an error and a
  refresh that hung until its lease ran out); the plugins that can't be sources are refused under their
  `ansible.legacy.` names too; IPv6 addresses that carry an IPv4 address (`::/96`, NAT64's
  `64:ff9b::/96`) are judged by that address, so they can't reach private or metadata addresses through a
  NAT64 gateway; and credentials can no longer set `AWS_CONTAINER_*` (a refresh would have used an ECS
  task's own role), AWS credential file paths or CA bundle, `GIT_*`, `KRB5*`, `OPENSSL_MODULES`,
  `SSH_AUTH_SOCK`, `HOSTALIASES` or `NETRC`; names are now checked for every refresh too, not only when a
  credential is saved.
- Galaxy installs no longer install dependencies: ansible-galaxy fetched a collection's or role's
  dependencies from wherever their metadata pointed (plain `http://`, local paths), past the rules for
  `requirements.yml`, into the content every run loads. List every collection and role you need in
  `requirements.yml`; an install's output now ends with any dependency that installed content declares but
  that isn't installed.
- System V shared memory, message queues and semaphores, and POSIX message queues, that a run created
  outlived it: the cleanup after each run only ended processes and deleted files. A run could leave data
  (readable by anyone, if it chose so) for the slot's later runs, including other projects'. The cleanup
  now removes them, and a slot is not used again while any are left. The worker also no longer collects
  the exit status of its own cleanup process by mistake (it collects orphaned processes as PID 1), which
  could make it miss that another slot had planted files in a run user's home.
- The two-factor setup's QR code shows again in production: the frontend's Content-Security-Policy blocked
  it (it is a `data:` image). After an upgrade, browsers no longer keep the previous release's page (app
  pages are now revalidated, while the hashed assets are cached for good), and a missing asset is a 404
  rather than a blank page. A refused request (422) no longer repeats what was sent, so a private key or
  vault password in it can't land in proxy or client logs. The API answers only to `ALLOWED_HOSTS`
  (by default localhost, 127.0.0.1 and the compose service name in development, any host in production
  behind your reverse proxy), so a DNS-rebinding page can't drive a development backend on localhost.
  The build pins uv by version and digest.
- A playbook could reach the process that runs it, which runs as the same user: reopen its message pipe
  through `/proc` to add forged output to the run's log or report a result of its choosing, and read the
  run's job (its SSH key and vault password) from that process's memory. The run process is now
  non-dumpable, like the API and the worker. The worker also stops a run process that sends a message
  line over 32 MiB instead of reading it whole: a task printing tens of megabytes at once could exhaust
  the worker's memory and end every run on it. Such an event is now kept without its output.
- A notification whose subject held a Unicode line break (one in an inventory name, say) was retried every
  minute for ever and never sent: email refuses such subjects, and the error left the delivery stuck. All
  line breaks are now turned into spaces in subjects, an unexpected error while sending fails the delivery
  instead of retrying it, and a delivery whose last attempt never finished is given up.
- Microsoft Teams cards no longer turn `[text](url)` in untrusted text (a host's error message, a playbook
  name) into a link: Teams renders Markdown in card text, unlike the other channels, which already escaped
  it.
- The run output viewer shows terminal hyperlinks (OSC 8) as plain text: output from a playbook, a
  repository or a managed host could make any text a clickable link to anywhere. Colours no longer carry
  from one line into the next, so a colour left switched on (black on black, say) can't hide later
  output, such as a failed task.
- Requests for something in a project you aren't a member of are now in the audit log
  (`permission.denied`, reason `not_member`), as the security documentation said; they are still answered
  like a missing id. A project admin can no longer add someone to their project by user id (which told
  them who exists and their username): they add people by username, and changing a member's role by id
  works for existing members only. Single sign-on no longer links an account through a look-alike address
  (one with a character such as the Kelvin sign, which lower-cases to a plain `k`).
- Edits to playbooks, inventories, groups and hosts, and requests to sync a git source, are now in the
  audit log (`playbook.*`, `inventory.*`, `git_source.sync_requested`), as the security documentation
  already said. Before, someone who can edit content could change a playbook or point a host somewhere
  else and change it back without a trace. Entries record a playbook's size and SHA-256 before and after,
  and the names, never the values, of host variables that changed.

- An API key now stops working while the person who created it is deactivated, no longer an admin of the
  key's project, or removed from it (it works again if that changes), and for good once they are deleted.
  Before, keys kept starting runs after their creator was offboarded. The key list shows such keys as
  suspended, with the reason, and refused requests are audited. Creating a key now needs your current
  password, or a single sign-on sign-in within the last 15 minutes, so a stolen session alone can't mint
  one.

### Fixed

- The run output viewer stays fast on long runs: every new line used to re-render the whole log, so the
  cost grew with the square of the output (150,000 lines took 16 s in Chrome, now 6 s).

## [0.4.0] - 2026-10-07

Security fixes from a full review: secrets in run output, become for operators, credentials in inventory
refreshes, insecure production settings, client addresses behind a proxy, and two ways to stall the API.
Also: changing the credential encryption key.

### Upgrading

- Follow [docs/upgrading.md](docs/upgrading.md) (back up, set `STEERHOUSE_VERSION=0.4.0`, pull, restart).
  The API applies database migration 0015 when it starts.
- **Operators' runs no longer get become from the playbook or inventory.** Runs started by someone
  without `runs:become` (operators, trigger API keys) execute with `ansible_become: false`, and their
  `ansible_become*` extra vars are refused. If such a run relies on the playbook's own `become: true`,
  have an admin run it or give the operator the admin role.
- **Production refuses insecure settings.** With `ENVIRONMENT=production` the API no longer starts on the
  `change-me...` placeholders from `.env.example`, an `AUTH_SECRET_KEY` under 32 characters or equal to
  `WORKER_TOKEN`, or the example `CREDENTIAL_ENCRYPTION_KEY`. Installations that followed
  [docs/installing.md](docs/installing.md) generated their own and are not affected. If yours uses the
  example key, the error explains how to move to a new one
  ([docs/upgrading.md](docs/upgrading.md#changing-the-encryption-key)).
- **Reverse proxies:** a proxy on the same host as the documented `deploy/compose.yaml` needs nothing.
  A proxy in another container or on another machine needs its address or network in `TRUSTED_PROXIES`
  (`.env`), or sign-ins are throttled and audited under the proxy's address. Pass the client in
  `X-Forwarded-For` (the nginx example in docs/installing.md now does).
- **Development setup:** `docker-compose.yml` publishes ports on 127.0.0.1 only; set
  `DEV_BIND_ADDRESS=0.0.0.0` to reach it from other machines.
- Templates in the inventory's own host vars are no longer evaluated by `constructed` sources during a
  refresh (runs still evaluate them).

### Added

- Changing `CREDENTIAL_ENCRYPTION_KEY`: it can list several keys (the first encrypts, all decrypt), and
  `python -m app.cli reencrypt-secrets` rewrites every stored secret under the first one. See
  [docs/upgrading.md](docs/upgrading.md#changing-the-encryption-key).

### Security

- A refresh's output can no longer freeze the API. The check that refuses deeply nested JSON before
  parsing it took quadratic time on a string that never closes (80 KB of escaped quotes: 10 s, with the
  whole API stalled), which a plugin in the refresh slot or a stolen worker token could send. It is
  linear now.
- A git source can no longer exhaust the API's memory with a "tree bomb": a few tree objects that each list
  the one below many times describe millions of files in a repository of a few kilobytes, and their file
  list was read whole before `GIT_MAX_FILES` was checked (a million files: 15 s and 650 MB). The listing
  is now read as it comes and git is stopped at the file limit, or once the list passes 4 KiB per allowed
  file. A connection test also stops reading a server's answer at its limit instead of after it.
- With `ENVIRONMENT=production`, the API refuses to start on the placeholders from `.env.example`
  (`change-me...` values for `AUTH_SECRET_KEY`, `ADMIN_PASSWORD`, the database password, `WORKER_TOKEN`,
  `METRICS_TOKEN`), on an `AUTH_SECRET_KEY` shorter than 32 characters or equal to `WORKER_TOKEN`, and
  on the example `CREDENTIAL_ENCRYPTION_KEY` as its current key. Settings errors no longer print the
  rejected value. The installation guide's generated secrets are not affected.
- The development `docker-compose.yml` publishes the backend and frontend on 127.0.0.1 only (it has a
  well-known admin password); set `DEV_BIND_ADDRESS=0.0.0.0` in `.env` to open them to your network.
- Sign-in throttling and the audit log see each client's own address. Behind the documented reverse
  proxy, every client looked like the Docker gateway, so anyone could lock everybody (the break-glass
  admin included) out of password sign-in for five minutes at a time. The frontend now takes the client
  from `X-Forwarded-For` when the request comes from a trusted proxy (`TRUSTED_PROXIES`, default
  `gateway`: a proxy on the same host). The API trusted `X-Real-IP` from any private address, so a
  playbook in a worker could name a new address per request and guess passwords without being
  throttled; it now trusts it only from the frontend container (`TRUSTED_PROXY_HOSTS`, default
  `frontend`). An API behind a proxy of your own (not the frontend container) needs
  `TRUSTED_PROXY_HOSTS`.
- An inventory refresh no longer evaluates templates in the inventory's own host vars. A `constructed`
  source that read such a var (in `compose`, `keyed_groups` or `groups`) ran `{{ ... }}` in it, lookups
  included, during the refresh, which holds the sources' environment-variable credentials: anyone who
  can edit hosts (operators) could copy a source's token into a stored host var or group name, or run
  commands there. Sources now see those vars as plain text. Runs still evaluate them as before.
- Run output scrubbing catches more forms of a known secret. Runs now always print task results as JSON,
  even when a repository's `ansible.cfg` asks for YAML, which could fold a long secret across lines past
  the scrubber. Secrets are also redacted as Ansible prints non-ASCII text in JSON and as YAML quotes
  them, and a secret that is a number is replaced in structured task results.
- Unknown secrets in `name=value` and `name: value` text are caught under prefixed and suffixed names too
  (`DB_PASSWORD=`, `PGPASSWORD=`, `mysql_root_password:`, `client_secret:`), but not names of where a
  secret lives (`vault_password_file=`). Variables named `pwd`, `apikey`, `authtoken`, `passcode`,
  `community` and similar one-word names now count as secret.
- `runs:become` now holds beyond the run's checkbox. Runs started by someone without it (operators,
  trigger API keys) get `ansible_become: false` when they execute, so `become: true` in a playbook, an
  inventory or a source no longer escalates them, and `ansible_become*` extra vars are refused, in runs
  and in saved templates. The run's extra vars stay as typed, and **Run again** follows the permissions
  of whoever runs it again.

## [0.3.0] - 2026-10-06

A security fix for dynamic inventory sources, host vars masked for viewers, a group graph for inventories,
and a layout that works on phones, checked in a real browser on every pull request.

### Upgrading

- Follow [docs/upgrading.md](docs/upgrading.md) (back up, set `STEERHOUSE_VERSION=0.3.0`, pull, restart).
  This release has no database migrations.
- **Dynamic inventory sources** may now only set `ansible_host`, `ansible_port`, `ansible_user`,
  `ansible_network_os` and a remote `ansible_connection`. Any other `ansible_*` variable a source returns
  is dropped, and the next refresh lists it in its warnings: set those on the inventory's own hosts or in
  the playbook instead.
- Viewers now see secret-looking host vars masked; operators and admins see them as stored.
- The full navigation bar shows from 1280 px wide; below that, use the menu button.

### Security

- Dynamic inventory sources can no longer set Ansible connection settings beyond where and as whom to
  connect (`ansible_host`, `ansible_port`, `ansible_user`, `ansible_network_os`, and `ansible_connection`
  limited to remote connection types). Other `ansible_*` variables from a source are dropped with a
  refresh warning, also in snapshots stored before upgrading. See the security advisory
  [published for this release](https://github.com/HoneyBearTech/Steerhouse/security/advisories).
- Viewers (anyone who can see an inventory but not edit it) no longer receive the inventory's host vars in
  full: secret-looking keys (passwords, tokens, keys) and vault-encrypted values are masked in
  `GET /api/inventories/{id}`. Operators and admins still get the real values, which the Edit host
  dialog needs.

### Added

- **Group graph** for inventories (`/inventories/{id}/graph`, linked from the inventory page): an
  accessible tree of how the groups nest, including groups from dynamic sources and groups with several
  parents, with each group's parents and children and the hosts in it and below it. API:
  `GET /api/inventories/{id}/graph` (names, edges and counts only, no vars) and a `group` filter on
  `GET /api/inventories/{id}/hosts`.
- The host list ("Hosts a run sees") pages through more than 100 hosts.
- A browser layout check on every pull request (`npm run test:layout`, Playwright in Google Chrome):
  every page at 375, 768, 1024 and 1280 px with long names must not scroll sideways, must pass axe's
  colour-contrast rule, and its "New/Add" dialogs must fit a phone. Not a required check yet.

### Changed

- The full navigation bar now shows from 1280 px wide (below that, the menu button), and pages use a
  slightly wider column. At 1024 px the header no longer overflows.
- On touch screens, small buttons, selects and the menu's links grow to about 40 px; checkboxes have a
  26 px hit area everywhere.
- The code editor wraps long lines instead of scrolling sideways.

### Fixed

- Long playbook, inventory, group, host and credential names no longer push run rows, the run page,
  the inventory page or the credentials list off a phone screen (the run page overflowed even at 1280 px).
- A long webhook URL pushed the notifications page off a phone screen, and the code editor's placeholder
  text was just under AA contrast (4.49:1); both found by the new layout check.
- Dialogs fit small screens: they keep a margin, scroll inside when taller than the screen, and their
  buttons wrap.
- [docs/verifying-releases.md](docs/verifying-releases.md) asked for cosign 2.0 or later, but the image
  signatures (since v0.1.0) are in Sigstore's bundle format, which needs cosign 3.0, or cosign 2.6 with
  `--new-bundle-format`.

## [0.2.0] - 2026-10-05

Run templates and re-runs, a code editor with ansible-lint checks, a reworked dashboard and a cleaner,
phone-friendly UI. Release files now carry SLSA build provenance.

### Added

- **A code editor** for playbooks, inventory source configs and Galaxy requirements: YAML highlighting,
  line numbers, undo, and markers for check findings. **Check** on a playbook runs ansible-lint on the
  editor's text (saved or not; a synced playbook in its repository) and lists the findings with links to
  each rule. The file upload controls now look like buttons.
- **Playbook checks** API (behind the Check button): `POST /api/playbooks/lint`
  checks text (unsaved, even invalid YAML) and `POST /api/playbooks/{id}/lint` a saved playbook; one
  synced from git is checked inside its repository at the current commit with the repository's own
  `.ansible-lint`. ansible-lint runs offline in an isolated worker; findings (rule, level, line, message,
  docs link) are polled from `GET /api/lint-jobs/{id}`, private to whoever asked, kept for an hour.
  Operators and admins can check; `LINT_TIMEOUT_SECONDS` and `LINT_MAX_RUNNING` set the limits.
- The backend image now includes `ansible-lint` and `yamllint` (Ansible-project tools, GPL-3.0, allowed
  by the dependency policy alongside Ansible), the groundwork for checking playbooks in the editor.
- **Run templates**: save a run's playbook, inventory and target, credential, vault password, options and
  extra vars under a name, and start it again in one step from the new Templates page, with the limit and
  check mode changeable per run. Operators and admins manage them (saving one that runs as root needs that
  permission); a template whose items were deleted says so and won't run until edited. `trigger` API keys
  can launch a project's templates (`POST /api/run-templates/{id}/launch`).
- **Run again** and **Edit and run** on a run's page: start the same run at once (after a confirmation), or
  open New Run with its settings filled in.
- **Download a run's output** as plain text or JSON lines, from the run's page or
  `GET /api/runs/{id}/log` (also with API keys).
- The run API now returns the ids of the playbook, inventory, credential and vault password a run used
  (null once deleted).
- Releases carry SLSA build provenance for their files: a signed attestation stored by GitHub
  (`gh attestation verify`) and attached as `steerhouse-<version>.intoto.jsonl`
  ([docs/verifying-releases.md](docs/verifying-releases.md#build-provenance-from-v020)).

### Changed

- **A cleaner, phone-friendly UI**: a compact header with an Admin menu and a user menu (Account, Log out),
  and a menu button on tablets and phones; every page has the same header, with back links on detail
  pages; nothing scrolls sideways on a phone any more.
- **The dashboard** shows what is running now, recent failures and the latest runs, with shortcuts to New
  run and Templates (it showed placeholder cards before).
- **Run output** is coloured like Ansible's command line, keeps the play recap's line breaks, and no longer
  starts with ansible-runner's internal "Identity added" line; the runs list shows each run's number,
  duration and host outcome. `GET /api/runs` takes `status` (repeatable) and `limit`.
- Consistent sentence-case labels ("New run", "Start run"), Delete and Revoke buttons in red, real
  checkboxes, disabled buttons that say what's missing, a single choice preselected, project names on
  rows in "All projects", the audit log's details as readable fields, and a code editor for extra vars.

### Upgrading

- Follow [docs/upgrading.md](docs/upgrading.md) (back up, set `STEERHOUSE_VERSION=0.2.0`, pull, restart).
  The API applies the new database migrations (0013 run templates, 0014 playbook checks) when it starts.
- Upgrade the workers together with the API (the compose files do): a worker from 0.1.x doesn't take
  playbook checks, and a check no worker takes fails after two minutes with the reason.
- Labels changed to sentence case (for example **New run**, and **Start run** instead of Trigger Run);
  the admin pages moved under the header's **Admin** menu, and Account and Log out under your user name.

## [0.1.0] - 2026-10-05

The first release. Container images are published to GitHub Container Registry, signed with cosign, and
come with SBOM and provenance attestations; see [docs/verifying-releases.md](docs/verifying-releases.md).

### Added

- **Running playbooks**: a Postgres-backed queue with any number of workers; each worker slot runs
  playbooks as a Linux user of its own, isolated from the worker and from other runs. Live output over
  WebSocket, run history, check and diff mode, host limits, extra variables, become (with a separate
  permission and an explicit confirmation), timeouts, cancel, and recovery from lost workers.
- **Content**: playbooks pasted, imported or synced read-only from git repositories (HTTPS tokens or SSH
  deploy keys with host-key trust, polling or "Sync now"), runs pinned to a commit; static inventories with
  groups and host vars; dynamic inventory sources (any allowed inventory plugin, e.g. NetBox or a cloud,
  plus `constructed`) refreshed in isolated workers and pinned per run.
- **Secrets**: SSH keys, environment-variable credentials and vault passwords encrypted at rest, or kept
  in OpenBao / HashiCorp Vault and read only when a run starts; Ansible Vault encrypt and decrypt tools;
  the API's own secrets can come from files (Docker secrets).
- **Galaxy**: install roles and collections from a requirements file, with runs held back meanwhile.
- **Access control**: projects with per-project admin, operator and viewer roles, global admins, API keys
  for CI with fixed presets, password sign-in with optional TOTP two-factor login, OpenID Connect and
  GitHub single sign-on, sign-in throttling and lockout alerts, and an audit log.
- **Notifications**: Discord, Slack, Microsoft Teams, webhooks (optionally signed), email, Pushbullet and
  Pushover, for run, operations and security events, with retries and delivery history.
- **Observability**: Prometheus metrics on their own port, read-only analytics views for Grafana, and
  provisioned dashboards.
- **Hardening**: production mode refuses insecure defaults, a strict Content-Security-Policy and other
  browser hardening headers, SSRF-guarded outgoing connections, and fail-closed handling of inventory
  sources and the secret store.
- **Documentation**: user guides, installation, upgrade and backup guides, security requirements, an
  assurance case, architecture, roadmap, accessibility notes, governance and a code of conduct.

### Upgrading

- New installation: nothing to do. Installations that ran Steerhouse from `main` before this release only
  need the usual pull-and-restart: database migrations run on start-up. An installation still on the
  old SQLite database must run the one-time import first (see [docs/upgrading.md](docs/upgrading.md)).

[Unreleased]: https://github.com/HoneyBearTech/Steerhouse/compare/v0.12.0...HEAD
[0.12.0]: https://github.com/HoneyBearTech/Steerhouse/compare/v0.11.0...v0.12.0
[0.11.0]: https://github.com/HoneyBearTech/Steerhouse/compare/v0.10.1...v0.11.0
[0.10.1]: https://github.com/HoneyBearTech/Steerhouse/compare/v0.10.0...v0.10.1
[0.10.0]: https://github.com/HoneyBearTech/Steerhouse/compare/v0.9.0...v0.10.0
[0.9.0]: https://github.com/HoneyBearTech/Steerhouse/compare/v0.8.0...v0.9.0
[0.8.0]: https://github.com/HoneyBearTech/Steerhouse/compare/v0.7.0...v0.8.0
[0.7.0]: https://github.com/HoneyBearTech/Steerhouse/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/HoneyBearTech/Steerhouse/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/HoneyBearTech/Steerhouse/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/HoneyBearTech/Steerhouse/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/HoneyBearTech/Steerhouse/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/HoneyBearTech/Steerhouse/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/HoneyBearTech/Steerhouse/releases/tag/v0.1.0
