# Plan: limits on saving a playbook (playbook-save-limit)

## What Sean asked for

"continue roadmap" - the next open item in `docs/roadmap.md` (Security and operations): "A size limit on saving a
playbook: reading YAML still takes time in proportion to its size (about 5 seconds for a 1 MB file of aliases),
merges or not. Saving reads with the slower YAML reader written in Python (5 to 14 seconds per MiB); a limit on
the number of values, like the one before a run, would bound it."

## What we found

- Saving a playbook (create or update, `backend/app/routers/playbooks.py`) reads it as YAML to refuse broken
  files, with the YAML reader written in Python. Nothing limits its size: not the API, not the request schema.
  Measured on the test machine, a 1 MiB save takes 8 to 36 seconds end to end depending on its shape (a flow
  list of small numbers is the worst); the reader costs about 40 microseconds per value. Meanwhile it holds a
  server thread and a database connection, and slows other requests.
- A playbook over 1 MiB can be saved today but never used: runs (`routers/runs.py`), playbook checks
  (`lint.py`) and git sync (`git_sync.py`) all refuse playbooks over 1 MiB.
- The fast reader (libyaml, the one Ansible itself reads with) takes about a quarter of the time: 1 MiB of
  ordinary tasks in about 1.2 seconds instead of 4.4. Since #94, a run reads the playbook with that reader and
  refuses past 250,000 YAML values, which it does in about 2.3 seconds. Saving still uses the slower reader for
  no recorded reason; it refuses a few playbooks Ansible accepts (a tab inside `{ ... }`, the `!unsafe` tag).
- Real playbooks are tiny next to these limits: of 1,202 playbooks in Ansible's own collections the largest is
  35 KiB and holds about 1,500 values.
- Two smaller problems on the same path: a playbook with a value that can't be read (a bad date such as
  `2001-13-45`) makes saving fail with a server error (500) instead of a reason; and the bundled web server in
  front of the API accepts at most 1 MiB per request (its default), so a save or check near 1 MiB gets the web
  server's own "Request Entity Too Large" page instead of the API's message.

## What we'll change

1. **A size limit on saving.** Saving refuses a playbook over 1 MiB, the same limit as runs, checks and git
   sync, before reading it: "The playbook is too large to save (over 1024 KiB)" (HTTP 413, as a check says).
   The size check must not fail on text holding a lone surrogate (JSON allows `"\ud800"`; such text can't be
   turned into UTF-8): that is refused as broken YAML ("Invalid YAML: ...", HTTP 400), as today, never a server
   error. Where simple, the 1 MiB figure comes from one shared constant rather than a fourth copy. Checked by
   tests just under and just over the limit, on create and on update, and a lone surrogate.
2. **Saving reads a playbook as a run does.** Saving reads with the same reader a run uses for the playbook
   (libyaml with Ansible's tags), and counts its values the same way: past 250,000 the save is refused, quickly
   and without reading on: "The playbook has too many YAML values (more than 250,000)" (HTTP 400). So a playbook
   that saves is also one a run can read, and the slowest save of 1 MiB drops from up to 36 seconds to a few.
   The counting code from #94 moves to `backend/app/yaml_limits.py`, shared by secret collection and saving
   (and, later, by the other readers on the roadmap); secret collection behaves exactly as before: its tests
   keep their assertions, changing only where they put in a small limit (the limit's new home) and imports, and
   its reader still can't be built without a count. Saving's
   existing refusals keep their reasons ("Invalid YAML: too many merged YAML entries", "Invalid YAML: nested too
   deeply"); other YAML errors still start "Invalid YAML:" with the line and column, but in libyaml's wording
   (without the quoted line and caret). Git sync and the SSH key preview keep their readers (a later job).
   Checked by tests: just under and over the value limit (with a small limit put in for the test), aliases
   counting, a timed test that 1 MiB of the worst shape is refused or saved well within a few seconds, a tab
   inside `{ ... }` and `!unsafe` now saving, the existing save-error tests, and secret collection's tests
   unchanged.
3. **A clear reason for an unreadable value.** A playbook with a value that can't be read (a bad date, a number
   too big) is refused with a 400 and the reason a run gives: "Invalid YAML: a value in it can't be read (a bad
   date or a number too big, say)", not a server error. A lone surrogate, which the fast reader reports as a
   text error, is handled before that and stays "Invalid YAML: ...". Checked by tests.
4. **The bundled web server lets the API answer.** `frontend/docker/nginx.conf` accepts request bodies up to
   2 MiB for `/api/`, so a playbook near 1 MiB reaches the API and its own message shows in the editor; the
   example nginx setup in `docs/installing.md` says the same. Checked by reading the config (and building the
   image if practical).
5. **Docs.** `CHANGELOG.md` (Unreleased, with an Upgrading note: playbooks over 1 MiB or 250,000 values can no
   longer be saved; they could never run), `docs/security.md` (the save limits next to the run's; the
   sentences that say saving has no limit yet and uses the slower reader, and where `MAX_YAML_VALUES` now
   lives), `docs/user-guide/playbooks.md` (why
   a save is refused), `docs/assurance-case.md` if it lists YAML limits. The job notes (`docs/roadmap.md`,
   `docs/pass-map.md`, `docs/decisions-log.md`) are updated at the end.

## Who's on it

Engineer; QA; Security Officer; a second security review (the change moves code that secret collection uses);
an independent review; plan review before approval; a plain-English review of the final report.

## Risks

- A playbook already saved over 1 MiB or over 250,000 values stays as it is, but can't be saved again until it
  is made smaller. It could never run or be checked anyway.
- YAML error messages on save read differently (libyaml's wording, without the quoted line), and a few
  playbooks Ansible accepts but saving refused before now save. The other way round, a `!vault` tag on a value
  that isn't text (`!vault 12`), which saving accepted, is now refused, as Ansible and a run refuse it.
- Moving the counting code touches secret collection; its tests must pass unchanged.

## Out of scope

- Value limits for the other readers on the roadmap (git sync's playbook check, the worker's lint settings,
  installed Galaxy metadata, the SSH key preview): their own job, made easier by the shared code.
- A general limit on request sizes for the whole API. The web framework reads a request's whole body before
  any check of ours runs, so a client talking to the API directly (not through the bundled web server, which
  will stop at 2 MiB) can still send a very large body; that is true of every route, not only saving, and goes
  on the roadmap.
