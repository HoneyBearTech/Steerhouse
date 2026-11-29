# Plan: yaml-merge-bound

## What Sean asked for

"start the team on the YAML fix" - the roadmap item "Bounded reading of YAML merge keys (`<<`) everywhere
playbook and vars files are read".

## What we found

- YAML lets a mapping copy the entries of another with a merge key (`<<: *base`). The YAML library
  Steerhouse uses copies those entries in full while reading, so a small file that merges the same
  mapping many times makes the server copy millions of entries: about 15 seconds for an 87 KB file, and
  far longer for some 2 KB files on the library version we use. Reading YAML holds up the whole API
  process while it runs, not only that request. A newer library version helps with some of these files
  but not all, so upgrading alone doesn't fix it.
- Seven places read YAML in Steerhouse's own code (all with the same library), with these inputs:
  - saving a playbook (`backend/app/routers/playbooks.py`; the web page's upload uses the same save):
    anyone who may edit content in a project; no size limit;
  - git sync deciding which files are playbooks (`backend/app/git_sync.py`): anyone who can push to a
    synced repository; 1 MiB per file, up to 500 files;
  - collecting secrets to hide from run and check output (`backend/app/scrub.py`, used when a worker picks
    up a run or a playbook check): the repository's vars files always, and the playbook only when the run
    has a vault password;
  - Galaxy requirements and installed roles' metadata (`backend/app/galaxy.py`);
  - the repository's ansible-lint settings for a playbook check (`backend/app/run_worker.py`, in the
    check's own process);
  - inventory source settings (`backend/app/inventory_sources.py`);
  - the SSH key preview (`backend/app/ssh_key_preview.py`), which already counts merged entries and stops
    at 10,000 - but a mapping that merges itself (`a: &a {<<: *a}`) makes its counter loop until Python
    gives up, instead of being refused.
- **Secret hiding fails open today.** When the secret collector can't read a file, it treats it as empty
  (`scrub._load_yaml` returns nothing). A file that Steerhouse refuses but Ansible still reads would then
  run with its secrets not hidden from the output. So a refusal there must stop the run instead.
- When a run is prepared, its short-lived SSH certificate is issued before the secrets are collected
  (`backend/app/jobs.py` ~:210-223), so stopping at secret collection would leave a certificate issued
  for a run that never starts.
- Aliases on their own (`*base` without `<<`) are already cheap; only merges copy entries. The repository
  has no test file that merges more than a few entries.

## What we'll change

1. **One limited YAML reader (new small module `backend/app/yaml_limits.py`).** A reader built on the safe
   one already used, which counts the entries each merge would copy before copying them and refuses the
   file past a limit, with a fixed message ("too many merged YAML entries"). It also refuses a mapping
   that merges itself, directly or through others, with the same kind of refusal (never Python's
   "too deep" error). The refusal is a kind of YAML error, so places that already turn YAML errors into a
   clear message keep working. The limit is 100,000 merged entries per file (about a tenth of a second of
   work at most; a 200-key defaults mapping merged by 500 hosts still fits). The SSH key preview keeps its
   own lower limit of 10,000. The module uses only the standard library and the YAML library, so the
   check's own process can use it.
   *Checked by:* unit tests: the known slow files (many copies of one big mapping; mappings that merge
   mappings that merge each other) and self-merging mappings are refused in milliseconds; ordinary merges
   load exactly as before; the limit applies per file; each place keeps handling Ansible Vault values
   (`!vault`) the same way as today.
2. **Use it everywhere YAML is read**, keeping what each place does today with ordinary bad YAML:
   - saving a playbook (creating or updating, which the web page's upload also uses): refused with the
     same "Invalid YAML" message, now saying why; the duplicate reader in `routers/playbooks.py` goes;
   - git sync: the file is skipped as before, but the sync now warns "`<path>` is skipped: too many YAML
     merge keys" instead of silently treating it as not a playbook; the sync still succeeds;
   - runs and playbook checks: when a run or check is prepared, its playbook (always, not only with a
     vault password) and the repository's vars files are read with the limit. A refused file **stops the
     run** ("not run: ...") or **the check** ("not checked: ...") with a fixed reason naming the file
     (the repository path, or "the playbook") - never the YAML library's own message, which could quote
     file contents, including decrypted vault files. Ordinary broken YAML keeps today's behaviour
     (Ansible can't read it either, and checks are meant to report it). The SSH certificate is issued
     only after this, so a refused run never gets one;
   - Galaxy requirements and inventory source settings: refused with their existing "Invalid YAML"
     messages; installed roles' metadata: skipped as it is for any unreadable file;
   - the ansible-lint settings for a check: the check stops with "the repository's .ansible-lint can't be
     read: too many YAML merge keys" (ordinary errors keep today's message);
   - the SSH key preview: uses the shared reader with its 10,000 limit; its "too large to preview fully"
     note stays, and a self-merging mapping now gets that note too.
   *Checked by:* a test per place with a slow file: creating and updating a playbook are refused; a git
   sync skips the file with the warning and still succeeds; a run and a playbook check whose playbook
   (with and without a vault password) or repository vars file is refused end with the reason and never
   reach a worker, with no certificate issued and no file contents in the reason (also for a whole-file
   vault that is refused after decrypting); Galaxy requirements and an inventory source config are
   refused; role metadata is skipped; the lint settings stop the check; the SSH key preview tests still
   pass and a self-merge gets the note. The existing "secret collection never fails on any text" property
   test (also a fuzz target) is changed to allow only this refusal, and a new property test checks that
   generated merge-heavy files are refused quickly instead of hanging. The worker's import test allows the
   new module.
3. **Docs.** `docs/security.md` and `docs/assurance-case.md` (YAML is read with a merge limit everywhere;
   secret collection refuses rather than skips such files), `docs/user-guide/runs.md` and
   `docs/user-guide/playbooks.md` (runs and checks stop on such files; git sync's warning), `CHANGELOG.md`
   under Security, and the job notes in `docs/` (roadmap, pass map, decisions log) at the end.

## Who's on it

Researcher (done), Engineer, QA, Security Officer, a second security review, an independent code review,
and a plain-English check of the final report.

## Risks

- **Runs that used to start may now stop.** Only runs whose playbook or repository vars file merges over
  100,000 entries, which no ordinary file does; the reason names the file.
- **Every run and check reads its playbook once more when it is prepared.** With the limit, that costs at
  most about a tenth of a second.
- **A file Steerhouse refuses at sync is still in the repository.** It isn't offered as a playbook, as
  today with unreadable files, and the sync says why.
- **The check's own process may only import a few things.** The new module stays within that rule; its
  note at the top of `run_worker.py` is updated.

## Out of scope

- Ansible reading the same files inside a run (bounded by the run's time limit, not Steerhouse's code).
- Upgrading the YAML library (a separate dependency update; it doesn't fix every slow file).
- A size limit on saving a playbook, very deeply nested YAML giving a server error when a playbook is
  saved, and secret collection treating unreadable (broken) YAML as empty: each noted for the roadmap.
- The SSH key preview's open case (included files changing a step's own vars).
