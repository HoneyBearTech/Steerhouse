# Plan: a limit on vault password checks before a run (vault-check-limit)

## What Sean asked for

"continue the roadmap" - the next open items in `docs/roadmap.md` (Security and operations):

- A limit on the password checks secret collection makes before a run.
- A vars file Ansible can't read because of a bad date (`2001-13-45`) or a number over 4,300 digits stops a run
  or check with a general error instead of saying which file can't be read.

Both are about the same step - getting a run ready - stopping with a clear reason instead of failing in a
confusing way, so they are one job.

## What we found

- Before a run, Steerhouse tries the project's vault password on every locked (vaulted) value it finds, so it
  can hide what they hold. Each try is deliberately slow: about 17 ms. Nothing limits how many tries one run
  causes. A 256 KiB settings file of locked values that don't unlock takes about 10 seconds, or about 22 when
  each value is crafted to need two tries; the repository may hold 4 MiB of such files.
- This happens while the server hands the job to the worker (`backend/app/internal_api.py`, the job request,
  with the run's row locked). The worker waits 15 seconds for that answer (`backend/app/worker/runner.py`,
  `_fetch_job`). The job can be handed out only once, so when the worker gives up and asks again, the job is
  gone: the run then shows "running" until the server marks it failed as "worker lost", which hides the real
  reason. A large real repository with many locked values could hit this too, not only a crafted one.
- Ansible keeps every key it works out from the password in memory for good (`functools.cache` on
  `VaultAES256._gen_key_initctr`), so values with fresh random parts grow the server's memory run after run.
- A vars file with a bad date or a number over 4,300 digits makes the YAML reader raise `ValueError`, which
  secret collection doesn't catch (`backend/app/scrub.py`, `_readings` catches only YAML errors), so the run
  or check stops with a general error. Ansible can't read the file either; nothing leaks.

## What we'll change

1. **A limit on password checks.** Secret collection counts each slow password check it really runs for this
   run: one per new random part ("salt") of a locked value, counted before the check starts. Texts that fail
   before the slow part (not a vault, a cipher Ansible doesn't know, a broken envelope) cost nothing; a value
   found again, or a whole-file vault repeated in two files, costs nothing; one locked value can cost two when
   it reads as two different envelopes, once as written and once tidied (extra vars and host vars, or a
   first line with stray characters). Past the limit, the run stops before it starts, with one run-wide reason
   ("more than N vault password checks would be needed to find this run's secrets; the limit is the
   `VAULT_CHECK_LIMIT` setting") - not blaming one file and not guessing a total - and no SSH certificate is
   issued. The limit is a new setting with a default picked from measurement (step 4): enough for a few
   hundred locked values, while the worst case stays well inside the worker's wait (step 2). Playbook checks
   never try the password, so they are unaffected. Checked by unit tests: just under and over the limit;
   whole-file vaults (playbook and vars files) and values inside them; a value costing two checks; duplicate
   values, duplicate whole-file vaults and duplicate salts counting once; broken or non-AES256 envelopes
   costing nothing; the setting's bounds; and the refusal happening before any certificate, for a real run.
2. **A slow job hand-out ends with a reason, not "worker lost".** The job is handed to the worker once, while
   the run's row is locked; today the worker waits 15 seconds, then asks again and gets nothing, and the run
   ends as "worker lost". Changes: the worker waits longer for the job (about 40 seconds, inside the 45 seconds
   after which it gives up on a run whose heartbeats fail); when that wait still runs out it doesn't ask again
   (the job is already spent) but ends the run with a clear reason ("the job took too long to prepare");
   and the server renews the run's lease when it hands the job out, so a preparation close to a minute isn't
   reaped as lost. Checked by tests: a slow job answer within the wait is received; a wait that runs out ends
   the run with that reason and no retry; the lease is renewed on hand-out.
3. **No memory growth from keys.** Ansible keeps every key it works out in memory for good. After secret
   collection - also when it stops a run - the keys kept for it are dropped (in a `finally` block). Counting
   (step 1) never relies on that shared memory, so another request clearing it at the same time only costs
   time, not correctness. Checked by tests that the memory is empty after collection and after a refusal, and
   that runs whose values unlock still get the same secrets.
4. **Measure and document.** Measure one password check and the time to reach the default limit on the test
   machine, and the whole job hand-out for the largest allowed repository at the limit; pick the default so
   that stays well under the worker's wait, and write the numbers, with a note on slower machines and on what
   raising the setting means, in `docs/security.md` and `.env.example`.
5. **Name the file Ansible can't read.** Confirmed with ansible-core: Ansible refuses a vars file with a bad
   date or a number over 4,300 digits ("YAML parsing failed"). When reading a file for secrets fails while
   turning a value into a date, number or other type (`ValueError`, `OverflowError`, `KeyError`, `IndexError`,
   `AttributeError` from the YAML reader - Ansible refuses all of these), or when a huge hex, octal or binary
   number can't be turned into text while looking through it, the run or check stops naming the file, like the
   other refusals ("can't be read: ..."), without quoting its contents. Checked by unit tests for each case in
   a playbook, a vars file (YAML and JSON-looking) and a whole-file vault's content, generated cases added to
   the comparison test against Ansible's own reader, and a real run and a real check that each stop naming
   the file.
6. **Docs.** `CHANGELOG.md` (Unreleased, with an Upgrading note: a repository with more locked values than the
   limit stops until the setting is raised), `.env.example`, `docs/security.md`, `docs/assurance-case.md`,
   `docs/user-guide/runs.md` and `docs/user-guide/playbooks.md` where they list why a run or check stops. The
   job notes (`docs/roadmap.md`, `docs/pass-map.md`, `docs/decisions-log.md`) are updated at the end.

## Who's on it

Engineer; QA; Security Officer; a second security review; an independent review; plan review before approval;
a plain-English review of the final report.

## Risks

- A repository with more locked values than the limit will stop running until the setting is raised. The
  reason will say so and name the setting; the default will be measured to fit real repositories.
- A longer wait in the worker means a stuck server is noticed later for that one job request (at most about
  40 seconds instead of 15, plus no retries for it).
- Dropping the kept keys makes repeated values in later runs cost a check again; within one run they are
  tried once.
- Raising the setting far past the default can bring back slow hand-outs; the docs will say how far is safe.

## Out of scope

- Moving secret collection out of the job request (a bigger redesign).
- The other open roadmap items.

## Changed during review

- A check is now counted for each locked value tried, not once per salt, because the memory that made a
  repeated salt free is shared and cleared by other requests.
- The server also stops preparing a job itself after 30 seconds (checked before each file, each look through a
  file, each password check and once more at the end), with the same reason as the worker, so a slow
  preparation never holds the run's row past the worker's wait. Reading files can take that long even without
  vaulted values.
- A locked value whose vault id Ansible wouldn't try (with `ANSIBLE_VAULT_ID_MATCH` on) costs no check.
- The worker waits 40 seconds only for the job's answer; connecting keeps the usual 15 seconds.
- Only a number too big to turn into text is refused while looking through a file, not any error.
