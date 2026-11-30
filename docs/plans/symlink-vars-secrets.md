# Plan: symlink-vars-secrets

**What Sean asked for:** "start the team on that". That's the roadmap item: secret collection should
look through symlinked `group_vars` or `host_vars` files and folders, which Ansible follows.

## What we found

- Before a run or check of a playbook synced from git, Steerhouse reads the repository's vars files
  (`group_vars`, `host_vars`, `vars`, and roles' `vars` and `defaults`). It collects their vaulted values
  and the values under secret-looking keys, so it can remove them from the output. The reading is done by
  `vars_texts` in `backend/app/git_sync.py`. It takes the files from the stored copy of the commit (a tar
  made by `git archive`), and it keeps only regular files.
- In that stored copy, a symlink is kept as a symlink and its target isn't copied. The worker unpacks the
  stored copy as it is, with the links still in place, and Ansible follows them. So when a vars file or
  folder is a link, its contents are never collected, but Ansible still uses them. Three examples:
  - `group_vars/all.yml -> ../shared/all.yml`: the target's own path isn't a vars path.
  - `host_vars/web -> ../common`.
  - `roles/web -> ../shared/role`: this one hides the role's `vars/` and `defaults/`.
  Any secret in those files can show up in the run's output.
- Sync already refuses links that point outside the repository. It allows links to missing files and links
  that loop (`a -> b -> a`, or `loop -> .`), so the reading has to cope with both.
- Git inventory sources of the "file" kind (`backend/app/inventory_files.py`) send the inventory file and
  the `group_vars` / `host_vars` beside it to the worker as text, and they skip links the same way. That's a
  missing feature, not a leak: Ansible there only gets what is sent, so a linked vars file is ignored in
  both places. It's left for later.

## What we'll change

1. **Follow links when collecting vars files** (`backend/app/git_sync.py`, `vars_texts`; `backend/app/jobs.py`
   and `backend/app/lint.py`, which turn its refusals into a stopped run or check). Before, only
   regular files were read. Now every file Ansible would reach under a vars path, through any number of
   links, is read too:
   - a linked file (`group_vars/all.yml -> ../shared/all.yml`);
   - a linked folder (`host_vars/web -> ../common` gives `host_vars/web/*.yml`);
   - a linked role or parent folder (`roles/web -> ../shared/role` gives its `vars/` and `defaults/`);
   - a linked `vars/` file or folder, and links in `group_vars` / `host_vars` deeper in the repository
     (`inventory/host_vars/...`);
   - chains of links, and links in the middle of a path.

   Links are resolved within the stored copy only, never on disk. A file reached from several paths is read
   once. Behaviour in the edge cases:
   - **Limits:** a file reached through a link counts toward the existing limits like any other file:
     256 KiB for one file, and 4 MiB for all of them together. It's also read with the YAML merge and
     nesting limits. Past a limit, the run or check stops with the same reasons as today. The reason
     names the path Ansible sees, i.e. the link's path (`group_vars/all.yml`), not the target's.
   - **A link to a missing file:** skipped. Ansible has nothing to read there either.
   - **A path that needs more than 40 links to reach** (folder and file links counted together, as Linux
     counts them), **or a chain of links that loops back on itself:** skipped. Linux refuses to open such a
     path, so Ansible can't read it either.
   - **Folder links that loop** (`loop -> .`), **or many links to the same folders:** the walk remembers
     each folder it has already walked and what kind of place it reached it from. For example, it records
     whether it was inside `group_vars` / `host_vars`, directly in a `vars/` folder, or in a role's `vars`
     / `defaults`. So it never walks the same folder twice for the same reason. It always ends, quickly,
     without a limit having to stop the run, and each file is read once.
   - **A link whose target resolves outside the repository:** sync already refuses these. If one ever
     appears anyway, the run or check stops ("not run: ..." / "not checked: ...") with a reason naming the
     link, before any SSH certificate is issued, because the file can't be checked.

   *Checked by* new unit tests that build stored copies with each kind of link and check which files and
   texts come back. The tests cover:
   - linked file, linked folder, linked role, chain, link in the middle of a path;
   - missing target, file-link loop, folder loop, two paths to one file;
   - many links to the same folders (it must finish quickly);
   - 40 and 41 links on one path;
   - a link reaching a file over 256 KiB, and links pushing the total past 4 MiB;
   - a link pointing outside the repository (in a hand-made stored copy);
   - a git source set to a subfolder, which Steerhouse treats as the repository's root.
2. **Prove it end to end** (backend tests). A git playbook whose vaulted value and secret-looking value
   sit only behind a linked `group_vars` file and a linked `host_vars` folder:
   - the values are collected for a run and a check;
   - a worker run's output and a check's findings don't show them;
   - the same repository with too large a linked file stops a run ("not run: `group_vars/all.yml` is too
     large to check for secrets ...") and a check ("not checked: ...");
   - a stored copy with a link pointing outside the repository stops a run, with no SSH certificate, and a
     check.

   *Checked by* those tests failing on `main` and passing with step 1.
3. **Docs.**
   - Changelog: an Unreleased **Security** entry, and an **Upgrading** note. A linked vars file that's too
     large, merges too much or is nested too deeply now stops runs and checks that used to go ahead.
   - `docs/user-guide/runs.md` and `docs/user-guide/playbooks.md`: linked vars files and folders are read,
     and the edge cases above.
   - `docs/security.md`: the "YAML is read with a limit on merge keys" paragraph, where the vars files
     read for secrets are described, and the git sources paragraph's wording on symlinks.
   - `docs/assurance-case.md`: the rows about symlinks and resource limits, if their wording no longer
     matches.

   *Checked by* reading them against the code.
4. **Notes.** `docs/roadmap.md` (mark the item done, add the git inventory source follow-up), `docs/pass-map.md`
   and `docs/decisions-log.md`.

## Who's on it

Researcher (done), plan review, Engineer, QA, Security Officer, second security review, independent
review, plain-English review.

## Risks

- **More is hidden than before.** Values from linked files are now removed from output. That's the
  point, but a run whose output showed a value from a linked file will now show it masked.
- **Some runs that went ahead will now stop.** The limits now apply to linked vars files too: over
  256 KiB or 4 MiB, too many merges, nested too deeply. That's rare, but it's in the Upgrading note.
- **Path handling is subtle** (links in the middle of a path, `..` in targets, subfolder sources). The unit
  tests cover each form. Anything that can't be resolved inside the repository fails closed, by stopping
  the run, instead of being skipped.
- **Loops and many links:** the walk must always end and stay fast. It keeps one record of the folders it
  has walked for the whole walk, so a loop or many links to the same folder can't make it repeat work.

## Out of scope

- Git inventory sources (`backend/app/inventory_files.py`) following links to `group_vars` / `host_vars`.
  It goes on the roadmap.
- Changing what sync accepts (links to missing files and loops stay allowed, as now).
- The other open roadmap items from the YAML merge limit job (a size limit on saving a playbook, the fuzz
  target).
