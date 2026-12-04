# Plan: a limit on how much YAML getting a run ready reads (vars-read-limit)

## What Sean asked for

"continue roadmap" - the next open item in `docs/roadmap.md` (Security and operations): "Reading vars files can
take long even without vaulted values: 4 MiB of YAML lists of small numbers takes about 29 seconds. Such a run
now stops with "the job took too long to prepare" instead of ending as "worker lost"; reading faster, or a limit
on the number of values, would let it run."

## What we found

- Before a run (and before a playbook check), Steerhouse reads the playbook, the repository's vars files and any
  whole-file vaults, to find the secrets it must hide (`backend/app/scrub.py`, secret collection). This happens
  while the server hands out the job, which it stops after 30 seconds.
- The repository's vars files are already limited to 256 KiB each and 4 MiB in all, but bytes don't bound the
  time: the cost is about 11-14 microseconds per value, and a file can hold a value every 2 bytes. Measured on
  the test machine: 4 MiB of short list entries (16 files of 256 KiB) takes 12-26 seconds to read, about twice
  that on a machine half as fast; a 1 MiB playbook adds about 6. Real files are far smaller: all vars files in
  Ansible's own collections together hold about 11,000 values, the largest file 862; 4 MiB of ordinary content
  is about 170,000.
- The reader already uses the fast C parser (libyaml); the time goes into building Python objects for each
  value, so a faster reader can't close this. Turning off Python's memory clean-up during the read saves about a
  third, but it affects the whole server process, so it is left out.
- A related roadmap item - saving a very large playbook is slow (5-14 seconds per MiB) - has a different cause
  (the save uses the slower pure-Python parser) and a different fix; it stays on the roadmap as its own job.

## What we'll change

1. **A limit on YAML values per run or check.** Secret collection counts every YAML value it reads for one run
   or check: each single value, list, key/value map and repeated `*alias` reference, in the playbook, in each
   vars file (JSON-looking files too, since they are read as YAML as well) and, when the run has a vault
   password, inside each whole-file vault. The count is kept for that one collection only (like the existing
   count of vault password checks), never shared between runs or requests, and it is checked while each file
   is read, so reading stops as soon as the count passes the limit instead of finishing the file. The limit is
   250,000 values in all: about one and a half times the most ordinary content the byte limits allow, and a
   worst case of about 3-4 seconds on the test machine. It is a fixed limit in the code (like the existing
   merge-key limit), not a setting. Only secret collection counts; saving playbooks, the repository sync and
   other readers are unchanged. Not counted, because they aren't read as YAML here: extra vars and host vars
   (they arrive already read), and unlocked inline vault values (their place in the file was already counted).
   Files that only read as JSON stay bounded by the byte limits (reading JSON is fast), and entries copied by
   merge keys stay bounded by the existing merge-key limit.
2. **A clear reason.** Past the limit a run stops before it starts ("not run: ...") and a check stops ("not
   checked: ..."), naming the file being read when the count passed the limit: "<file> can't be read: too many
   YAML values (more than 250,000 across the playbook and vars files)", so an earlier large file using most of
   the count is not hidden. Nothing from the file is quoted (the refusal is its own error type with fixed text,
   handled before the reader's other errors, which would otherwise treat it as an unreadable or empty file). No
   SSH certificate is issued.
3. **Tests.** Unit tests with a small limit put in for the test: just under and just over; the count running
   across files (two files each under the limit, together over); the playbook, a JSON-looking file and a
   whole-file vault (with a vault password; not read in a check, which has none) all counting; aliases
   counting; reading stopping at the limit (an unreadable value later in the same file is never reached); one
   collection's count not carrying into the next; the pure-Python reader (used where libyaml is missing)
   counting the same way. A measured test that 4 MiB of short values across 16 vars files of 256 KiB is refused
   in well under 30 seconds with the real limit. A real run (with SSH certificates on, proving none is issued)
   and a real check against a repository over the limit, and a run just under it that still runs.
4. **Docs.** `CHANGELOG.md` (Unreleased, with an Upgrading note: a repository whose playbook and vars files hold
   more than 250,000 values stops with that reason); `docs/security.md` (the new limit next to the existing
   preparation limits, and the paragraphs that describe 4 MiB of small numbers taking about 29 seconds updated);
   `docs/assurance-case.md` (the rows that list the secret-collection and YAML limits); `docs/user-guide/runs.md`
   and `docs/user-guide/playbooks.md` where they list why a run or check stops. The job notes (`docs/roadmap.md`,
   `docs/pass-map.md`, `docs/decisions-log.md`) are updated at the end.

## Who's on it

Engineer; QA; Security Officer; a second security review; an independent review; plan review before approval; a
plain-English review of the final report.

## Risks

- A repository with more than 250,000 values in its playbook and vars files stops running. Real repositories
  are measured at a small fraction of that, and the reason names the file.
- On a machine 3 times slower, the worst case is about 10-12 seconds. Together with the most vault password
  checks the default allows (about 5 seconds here, about 15 on such a machine), it still fits inside the
  30-second stop, with less room to spare. Without libyaml (an unusual install) reading is about 3-4 times
  slower and a worst-case repository could still reach the 30-second stop; it would then end with "the job took
  too long to prepare", as today.

## Out of scope

- Saving a large playbook quickly (the related roadmap item): its own job.
- Other readers that have no value limit (the repository sync's playbook check, the worker's lint settings,
  installed Galaxy metadata): left unchanged; added to the roadmap at the end of this job.
- Pausing Python's memory clean-up during the read; a faster reader of our own.
