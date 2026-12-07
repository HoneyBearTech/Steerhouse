# Plan: invisible characters the database can't store (text-nul-surrogates)

## What Sean asked for

"continue roadmap" - the next open item in `docs/roadmap.md` (Security and operations): "Text holding a NUL
character (`"\u0000"`) or half of a two-part Unicode character (`"\ud800"`) still gives a server error in many
text fields, because the database can't store either; a check shared by every request text field would refuse it
with a reason." It also covers the item "Checking an unsaved playbook whose text holds a lone surrogate ... still
fails with a server error inside the check's queueing, instead of a reason."

## What we found

- **A NUL character** (an invisible "zero" character that JSON can carry as `\u0000`) gives a server error (500)
  in every text field stored in an ordinary text column: project, playbook, inventory, credential, template,
  source and channel names and descriptions, a run's host limit, a project member's user name, the login form's
  user name, the audit log's filters, and checking an unsaved playbook. A few fields already refuse it with a
  reason (playbook content, Galaxy requirements, a source's config, known-hosts text, environment credential
  values).
- **Half of a two-part character** (a "lone surrogate", for example half of an emoji, which JSON allows as
  `\ud800`) is already refused with a 422 in fields that have a length or pattern check (most names, since #96),
  but gives a 500 in fields without one: login user name and password, current-password confirmations, a
  credential's private key, a vault password, Galaxy requirements, the vault tool's variable name, and checking an
  unsaved playbook.
- **Worse, in JSON values both are accepted and stored, and then break reading.** Host and group variables and a
  run's or template's extra vars are stored as JSON, which accepts both characters. A host variable with half a
  two-part character makes that inventory's page fail to load for good; in a run's extra vars it makes the run
  list fail for everyone; a host variable *name* with one is written into the audit log, after which the audit
  page fails for everyone and the read-only analytics views behind the Grafana dashboards fail too. A NUL inside
  stored JSON breaks the analytics views the same way.
- **The worker side.** The genuine worker already turns half characters in its reports into `?` (#85) but leaves
  NUL alone, and Ansible output can contain NUL. A NUL in a worker's report of a run's end, an artifact error or
  its own id gives a 500, after which the worker gives up and the run's real result is lost until the reaper ends
  it. A dynamic inventory script's output can put either character into stored variables. The worker API also
  echoes what was sent in its own 422 answers, which fails outright for half a character.
- Query strings and paths can't carry half a character (they decode it to the replacement character), but they
  can carry a NUL (`%00`); only the audit log's filters store a query value today, and the only text path value
  (a sign-in provider's short name) is never stored. There are no file uploads in the API.

## What we'll change

1. **One shared check on every request to the API.** A check that runs on every route of the API (not the
   worker's API) looks through the JSON body (every text value, every key, at any depth), the query string and
   the path, and refuses a NUL or half a two-part character with a 422 in the usual shape, naming where it is
   (for example "extra_vars.<key>: Text can't contain a NUL character"). A key that holds the bad character is
   shown as the literal text `<key>` instead of its own name, so the bad character is never sent back. The web
   pages already show this readably (#96). Nothing in a refused request is stored, written or sent anywhere. The
   check is built so that it never breaks a request it has nothing to say about: it skips the live run output
   connection (a websocket), looks at a body only when one was sent as JSON (the web pages send a JSON content
   type even on requests with no body), and reads it no more than the route itself does - only routes that take
   a JSON body have it read, so the check adds no new way to make the server read a large body. This refuses
   the same thing in every field with no exceptions, including the vault tool's text to encrypt; it covers the
   unsaved playbook check, so that item is fixed too. Checked by tests for each kind of place: a limited text
   field, an unlimited one (a password, a private key), a JSON value, a JSON key, a nested list, the audit
   filter, the unsaved playbook check, a query value and a path - each refused with 422, nothing stored; and
   requests with no body, an empty body or a websocket connection work as before.
2. **The worker's API never refuses run output: it replaces.** On every JSON report a worker sends, each NUL
   and each run of half characters in a text value or key is replaced with `?` before the report is checked or
   stored, as #85 does for bytes that aren't UTF-8 (two keys that then have the same name get `#2`, `#3` and so on
   at the end, so neither overwrites the other, as the worker does today). This is done in one shared base for the
   worker API's request forms, so nothing is read twice. Raw file uploads (a run's artifacts, a refresh's output)
   are not JSON and are left alone. The worker
   itself also replaces NUL before sending, so a new worker with an old server works too. The worker API gets the
   same 422 handling as the main API, which doesn't echo what was sent. Checked by tests: a run end, an artifact
   error, a lint finding and run events holding NUL and half characters are stored with `?` and the run ends
   with its real result; an older worker's report (without its own replacement) is handled the same way; and a
   worker request refused for another reason gets a 422 that doesn't echo what was sent, even when a key in it
   holds half a character.
3. **Dynamic inventory output.** When the output of a dynamic inventory source (a plugin, a git file or script,
   or the combined inventory, including the "all" group) has either character in a variable's name or value at
   any depth, that variable is dropped with a warning naming the host or group, the way variables a source isn't
   allowed to set are dropped today; the rest of the refresh goes ahead, so one odd tag from a cloud provider
   doesn't stop refreshes or the runs waiting for them. The warning never repeats the bad name itself. Checked by
   tests for a value, a name and a nested value.
4. **A test that keeps every route covered.** A test lists every route of the main API and checks the shared
   check runs on it, and every JSON request form of the worker API and checks it uses the replacing base, so a
   new route or form can't miss it. The worker API's raw upload routes and the websocket are listed by name as
   the only exceptions.
5. **Docs.** `CHANGELOG.md` (Unreleased); `docs/security.md` and `docs/assurance-case.md` on input
   validation, and `docs/security.md`'s description of what the worker replaces in its reports (now NUL too, and
   on the server for older workers); the API descriptions `docs/api/openapi.json` and
   `docs/api/internal-openapi.json`, regenerated if anything in them changes. The job notes (`docs/roadmap.md`,
   `docs/pass-map.md`, `docs/decisions-log.md`) are updated at the end.

## Who's on it

Engineer; QA; Security Officer; a second security review (the change touches how every request is checked,
including sign-in, credentials and the worker's API); an independent review; plan review before approval; a
plain-English review of the final report.

## Risks

- A request with either character now gets a 422 instead of a 500 or, for JSON values, instead of being stored.
  Nothing that worked before breaks, except that the vault tool's "encrypt" no longer accepts text with a NUL
  (very unlikely in a real secret; refused with a clear reason).
- The check runs before sign-in is checked, so a request from someone not signed in that holds such a character
  gets a 422 instead of a 401. It tells them nothing about the system.
- Playbook content with half a character was refused with a 400 "Invalid YAML" (#95), and an oversized one with
  a 413; both are now a 422 from the shared check, which runs first. The tests that pin the old answers are
  updated.
- The check walks every text value of a JSON body the route has already read; measured at about the cost of
  reading the JSON itself, and bodies are already limited to 2 MiB by the bundled web server.
- A dynamic inventory variable holding either character is dropped (with a warning) instead of stored; a
  playbook that relied on it sees it missing.

## Out of scope

- Repairing rows already stored with these characters. An install that already has one can have a broken
  inventory page, run list or audit page, and refreshes or runs that read those variables can fail. This goes
  on the roadmap.
- NUL characters inside a run's log file, which are stored escaped and read back fine.
- Size limits on host variables, private keys and vault passwords, and the other items #96 left on the roadmap.
