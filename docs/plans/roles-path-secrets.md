# Plan: roles-path-secrets

**What Sean asked for:** "next on the roadmap". That's the roadmap item: secret collection doesn't read the
`vars` and `defaults` of roles in a folder named by `roles_path` in `ansible.cfg`.

## What we found

- Before a run or check of a playbook synced from git, Steerhouse reads the repository's vars files and
  collects their vaulted values and the values under secret-looking keys, so it can hide them from the
  output. Since #77 it follows links and reads `group_vars` and `host_vars` anywhere, the files directly in
  any `vars/` folder, and the `vars` and `defaults` of roles in any `roles/` folder
  (`backend/app/git_sync.py`: `_VARS_FILE`, `_folder_state`, `_vars_members`).
- Ansible finds roles in more places than a `roles/` folder. ansible-core 2.21.5 (the version the worker
  uses) looks for a role named in a play, in this order (`ansible/playbook/role/definition.py`):
  1. `roles/` beside the playbook;
  2. every folder on the roles path. The worker builds that list itself (`backend/app/run_worker.py`,
     `_search_path`): the repository's `roles/`, then the `roles_path` folders the repository's
     `ansible.cfg` names inside the repository, then the Galaxy folder;
  3. beside the role that depends on it;
  4. the playbook's own folder (`playbooks/web/` for `roles: [web]`);
  5. the name as a path (`roles: [../lib/web]`).
  Roles inside a collection kept in the repository (`collections/ansible_collections/<ns>/<name>/roles/`)
  are already read, because they sit in a `roles/` folder.
- So a role found through 2 to 5 has its `vars` and `defaults` skipped today, and secrets in them can show in
  a run's output. The last review proved this with a real run: `roles_path = linked-roles` and a token in a
  role's defaults.
- A role doesn't need any particular folder besides the ones it uses: a role with only `defaults/main.yml`
  is valid. Ansible also reads a `main/` folder of files (`defaults/main/a.yml`), and a role can load other
  files from its `vars/` and `defaults/` by name (`include_role` with `vars_from` or `defaults_from`).

## What we'll change

1. **Read every `vars/` and `defaults/` folder in the repository, with everything below it**
   (`backend/app/git_sync.py`). Today the rule depends on where the folder sits. Afterwards, the rule is
   simply: a file anywhere below a folder named `group_vars`, `host_vars`, `vars` or `defaults` is read.
   That covers every place Ansible finds a role, wherever `ansible.cfg` points, without reading
   `ansible.cfg` at all. It also covers roles beside a playbook with no `roles/` folder, roles named by
   path, and roles beside the role that needs them. Files in folders below a `vars/` folder are read too
   (today only the files directly in it are), since a role can load them by name. Collecting still takes
   time and memory in proportion to the size of the stored copy, and it still follows links as #77 made
   it. The code gets simpler: the special handling of `roles/` folders goes away. The comments that list
   which folders are read (`git_sync.py`, `scrub.py`) are updated.
   - *Checked by:* tests for a role found each way:
     - through a `roles_path` folder, plain and linked;
     - beside a playbook with no `roles/`;
     - named by a path;
     - beside a role that lists it as a dependency;
     - a defaults-only role;
     - a `defaults/main/` folder of files, and a file in a folder below `vars/`;
     - a role in a collection kept in the repository.
     Two existing tests expect the old rule and change with it: one says files in a folder below `vars/`
     aren't read, and one says a `defaults/` folder outside a role isn't read. Also: the test checking that
     the folder walk matches the path rule; the comparison with the tree the worker really unpacks; and the
     timing tests for repositories built to be slow.
2. **A real run proves it.** End to end, like the #77 tests: a repository whose `ansible.cfg` sets
   `roles_path = linked-roles`, a role there whose defaults hold a token, and a real playbook run. The
   output shows `REDACTED`, and the token never appears. The test also checks that Ansible really loaded
   the value, so it can't pass by accident. The same for a role beside the playbook with no `roles/`
   folder. A playbook check (ansible-lint) of the `roles_path` repository hides the token in its findings
   too.
   - *Checked by:* the tests fail on the current code and pass after.
3. **Measure the effect on real repositories.** Reading more files means more values are hidden (only
   vaulted values and values under secret-looking keys). It also means a run or check stops when one of the
   extra files is over 256 KiB, the files add up to over 4 MiB, a file is nested too deeply, or its YAML
   merge keys would copy more than 100,000 entries. The Engineer measures this on large real collections of
   roles (the whole installed Ansible collection set, as in #77) and reports the numbers.
   To keep the extra stops rare, a file that isn't text (not UTF-8) is skipped whatever its size, as
   Ansible can't read it either. Today the size is checked first, so a large picture or archive kept in a
   `defaults/` folder would stop the run.
   - *Checked by:* the numbers are in the final report, and a test with a large non-text file in a
     `defaults/` folder.
4. **Docs:**
   - `CHANGELOG.md`: fold this into the existing Unreleased Security entry from #77 (taking out "roles in
     the folders `roles_path` names aren't read yet") and its Upgrading note, so the note names all four
     limits for files in any `vars/` or `defaults/` folder.
   - `docs/security.md`, `docs/assurance-case.md`, `README.md` and the user guides (`runs.md`,
     `playbooks.md`): say which folders are read, take out "not yet the folders `roles_path` names", and
     update the description of how each folder is walked.
   - `docs/roadmap.md`, `docs/pass-map.md` and `docs/decisions-log.md`: the job's notes, at the end.
   - *Checked by:* QA reads them against the code.

## Who's on it

Researcher (done), Engineer, QA, Security Officer, second security review, independent review. This is
security-sensitive (secrets in run output).

## Risks

- **More runs could stop.** A repository that keeps non-Ansible text files in a folder named `vars` or
  `defaults` (outside any role) would now have its runs and checks stop, naming the file, if one is over
  256 KiB, nested too deeply or merges too much, or if they push the total over 4 MiB. It stays stopped until
  the file is made smaller or moved. Step 3 measures how likely this is.
- **More values hidden.** Values under secret-looking keys in those extra files are hidden from output
  too, even if Ansible never uses them. That's safe: missing a file Ansible reads would show a secret.
- **The walk must stay fast and keep following links.** The #77 tests for repositories built to be slow
  stay, and new ones cover the wider rule.

## Out of scope

- Reading `ansible.cfg` itself. The new rule doesn't need it.
- Vars files a playbook loads by name from another folder (`vars_files:`, `include_vars`), and inventory
  files. They aren't changed by this job.
- The other roadmap items from #77 (inventory files from git skipping linked `group_vars`, refusing a
  link into a loop at preparation).

**Changed during review:** step 3's rule (skip a file that isn't UTF-8) was replaced: only a file holding a NUL
byte is skipped, never a whole-file vault, and every other file is read whatever its encoding. See
`docs/decisions-log.md` (2026-11-30, roles-path-secrets).
