# Plan: json-vars-secrets

**What Sean asked for:** "continue the roadmap". That's the roadmap item: secret collection reads a JSON vars
file with YAML, so one Ansible loads that YAML refuses (indented with tabs, for example) counts as empty and its
secrets are not hidden.

## What we found

- Before a run or check of a playbook synced from git, Steerhouse reads the playbook and the repository's vars
  files to collect the values it must hide from the output: values under secret-looking keys and vaulted
  values (`backend/app/scrub.py`, `collect_secrets`). It reads every file with a YAML reader (`_load_yaml`),
  and a file that reader refuses counts as empty.
- Ansible reads the same files differently: ansible-core 2.21.5 (the version the worker uses) first tries
  every vars file and playbook as JSON, whatever its name, and only falls back to YAML when that fails
  (`ansible/parsing/utils/yaml.py`, `from_yaml`). JSON accepts things YAML refuses: tabs used for indenting
  are the common one.
- When the JSON try fails, Ansible reads the file with libyaml, a fast YAML reader written in C
  (`ansible/_internal/_yaml/_loader.py`). Steerhouse uses the YAML reader written in Python, and the two don't
  accept quite the same files: libyaml accepts tabs inside `{ ... }`, for example, and the Python one doesn't.
- So a JSON vars file indented with tabs loads in Ansible but counts as empty in Steerhouse. The last job
  proved it: `{ <tab>"api_token": "..." }` in a role's `defaults/main.json` prints the token in a real run,
  and `collect_secrets` finds nothing. A file that starts with an invisible byte-order mark isn't valid JSON,
  so Ansible reads it with libyaml, which still accepts the tabs; Steerhouse doesn't.
- A file both readers accept can also give different values: JSON reads the escaped form `"\ud83d\ude00"`
  as one emoji, the Python YAML reader as two broken characters, so a secret holding one would be hidden in
  the wrong form.
- Playbooks go through the same reader for their vaulted values. A tab-indented JSON playbook can't be
  saved or found by git sync today (both use the YAML reader), so this matters for playbooks mainly to keep
  the two readers the same and for a playbook check of text that wasn't saved.

## What we'll change

1. **Read files the way Ansible does** (`backend/app/scrub.py`, `_load_yaml`, used for the playbook, the
   repository's vars files and the content of whole-file vaults):
   - first as JSON, with the same reader settings Ansible's JSON reader has. That includes the two special
     JSON forms Ansible understands, `{"__ansible_vault": "..."}` (a locked value) and
     `{"__ansible_unsafe": "..."}` (a value Ansible won't expand), with the same checks Ansible makes: when
     Ansible's JSON reader gives up on a file for any reason, so does ours, and the file goes on to YAML;
   - then as YAML with libyaml, as Ansible does, keeping the existing YAML merge limit (JSON has no merges, so
     the limit only matters for YAML). The change is limited to secret collection; other places that read
     YAML keep their reader. We check that libyaml is present in the images the app and the worker run in.
   - A file nested too deeply to look through is still refused, whichever reader loaded it (the JSON reader
     can read very deep files without failing, so the depth is checked on what it returns).
   *Checked by:* unit tests that `collect_secrets` finds the token in a tab-indented JSON vars file, one with
   a byte-order mark, a whole-file vault whose unlocked content is tab-indented JSON, a value in Ansible's
   locked JSON form, `__ansible_unsafe` values, and an escaped emoji; that the JSON forms Ansible rejects
   (a locked value that isn't text, `__ansible_type`) fall back to YAML without an error; that `NaN` and
   `Infinity` read as Ansible reads them; that a deeply nested JSON file is refused as today; that YAML files
   and broken files behave as before, including the existing tests that collection never fails on any text.
   A comparison on many generated files that our reading gives the same values as Ansible's own loader.
2. **Prove it with real runs.** A real playbook run where a role's `defaults/main.json` is indented with tabs
   shows the secret as `[REDACTED]`, and a playbook check hides it from its findings. Each test is shown to
   fail on today's code.
3. **Measure the cost.** The JSON try is an extra pass over files that aren't JSON. Vars files are capped at
   256 KiB each and 4 MiB together, playbooks at 1 MiB; the time is measured on the largest of each.
4. **Docs.** Changelog (Unreleased, Security), `docs/security.md` (how vars files are read),
   `docs/assurance-case.md` where it describes it, and the user guides `docs/user-guide/runs.md` and
   `docs/user-guide/playbooks.md`.

## Who's on it

Engineer (the change and tests), QA, Security Officer, a second security review, an independent review, and
the CEO (plan, checks, notes).

## Risks

- A file that loads as JSON but that YAML read differently before will now give the JSON values. That is
  what Ansible uses, so it can only hide what Ansible really sees.
- Switching secret collection to libyaml could change how some odd YAML files read, or how a hostile file
  that is very deep or very large behaves. The existing limits and their tests stay, and the comparison with
  Ansible's own loader covers the difference.
- The extra JSON pass costs some time on files that aren't JSON (step 3 measures it).

## Out of scope

- The other open items found by the last job (a vault file whose first line has unusual extra fields; an
  inline vault value whose unlocked text isn't UTF-8; a run that hangs on output that isn't valid text). Each
  is its own change.
- Other places Steerhouse reads YAML for other purposes (saving playbooks, git sync, the SSH key preview):
  they don't decide what is hidden. Letting a tab-indented JSON playbook be saved or synced would be a
  feature of its own.

**Changed during review:** step 1 now reads a file that reads as JSON as YAML too and hides the secrets of both
readings, instead of reading YAML only when JSON fails: Ansible's JSON reader gives up on some files that this
one reads (a few hundred levels deep, or a lone surrogate escape), and then Ansible reads them as YAML. The JSON
depth limit is 400 levels. Ansible's YAML tags (`!unsafe`, `!vault-encrypted` and others) are read too.
