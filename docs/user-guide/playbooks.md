# Playbooks and Galaxy

## Playbooks

**Playbooks** lists the project's playbooks. Operators and admins can:

- **New playbook**: give it a name (up to 255 characters) and type or paste the YAML, or **Upload YAML
  file** (the name defaults to the file's). It must be valid YAML: a playbook is checked when you save
  it. YAML whose merge keys (`<<: *base`) would copy more than 100,000 entries, or with a mapping that
  merges itself, is refused too ("Invalid YAML: too many merged YAML entries"); no ordinary playbook
  comes near that. So is YAML nested thousands of levels deep ("Invalid YAML: nested too deeply"), and a
  value that can't be read, such as a bad date (`2001-13-45`) or a number too big ("Invalid YAML: a value
  in it can't be read (a bad date or a number too big, say)"). Other broken YAML gets "Invalid YAML:"
  with the line and column of the problem. The playbook is read with the same YAML reader and limits as a
  run, so most playbooks that save also read in a run (a run also reads its vars files, and has other
  limits).
- A playbook can be at most 1 MiB ("The playbook is too large to save (over 1024 KiB)") and hold at most
  250,000 YAML values: each single value, key, list, mapping and `*alias` ("The playbook has too many YAML
  values (more than 250,000)"). Runs and checks have these limits too (there the values of the playbook and
  its vars files count together). Real playbooks are far smaller: the
  largest in Ansible's own collections is 35 KiB, about 1,500 values.
- Open a playbook to edit and **Save** it, or **Delete** it from the list (after a confirmation). Run
  history stays.
- **Run** opens a new run (see [Runs](runs.md)).

The editor highlights YAML and numbers its lines; undo and redo work as usual (Ctrl+Z / Ctrl+Shift+Z,
⌘ on a Mac). Tab moves on to the next control rather than indenting, so the keyboard never gets stuck in
it; indent with spaces. The same editor shows inventory source configs and the Galaxy requirements.

### Checking a playbook

**Check** (operators and admins) runs [ansible-lint](https://docs.ansible.com/projects/lint/) on the
playbook in a worker and lists what it found: errors and warnings, each with its line, the rule (linked
to its explanation) and details. Findings in the playbook are also marked in the editor's margin and
underlined in the text; **Go to line** jumps there.

- It checks the text **as it is in the editor**, saved or not, and even if it isn't valid YAML yet (that
  is reported as an error). Saving never waits for a check, and nothing stops you from saving a playbook
  with findings.
- After you change the text, the results say they are for an earlier version: check again.
- A playbook **synced from git** is checked inside its repository at the current commit, with the
  repository's roles and its own ansible-lint configuration (`.ansible-lint`, `.yamllint`,
  `.ansible-lint-ignore`) if it has one; other playbooks use ansible-lint's default rules. Findings in
  the repository's roles or task files are listed with their file.
- Checks run offline: only collections and roles installed on the [Galaxy](#galaxy) page are available, so
  a module from anything else is reported as unknown. A repository's `requirements.yml` isn't installed.
- Each person has one check waiting at a time (a new one replaces it), a few run at once across all
  workers, and a check is stopped after 2 minutes; playbooks over 1 MiB can't be checked. Results are
  visible only to you and are deleted after an hour.
- A playbook, or a synced repository's vars file, whose YAML merge keys (`<<: *base`) would copy more
  than 100,000 entries, or with a mapping that merges itself, isn't checked: the check ends with "not
  checked: ... can't be read: too many YAML merge keys", naming the file, because secrets in it couldn't
  be hidden from the findings (runs stop the same way, see [Runs](runs.md#following-a-run)); so does a
  repository whose vars files are too large to look through for secrets (one over 256 KiB, or more
  than 4 MiB together: "not checked: ... is too large to check for secrets ..."), and a playbook or
  vars file nested too deeply to look through ("not checked: ... can't be read: nested too deeply"),
  and one holding a value Ansible can't read, a bad date (`2001-13-45`) or a number over 4,300 digits
  ("not checked: ... can't be read: a value in it can't be read (a bad date or a number too big, say)"),
  and a playbook and vars files holding more than 250,000 YAML values together (each single value, key,
  list, mapping and `*alias`): "not checked: ... can't be read: too many YAML values (more than 250,000
  across the playbook and vars files)", naming the file being read when the count passed the limit.
  A check whose files take more than 30 seconds to look through ends with "not checked: the job took
  too long to prepare".
  These files are read the ways Ansible reads them, as JSON, whatever their name, and as YAML, and the
  values of both readings are hidden.
  Vars files reached through symlinks count too, through any number of links and named by their real
  path, and so does every file below a `vars/` or `defaults/` folder anywhere in the repository (a
  role's, wherever Ansible finds it, the folders `roles_path` names in `ansible.cfg` included); these
  limits apply to every file in those folders, including files Ansible never uses. Only a file holding a
  NUL byte (a picture, an archive) is skipped, never a whole-file vault; other files are read whatever
  their encoding, and one that also holds the characters U+10DC80 to U+10DCFF, which bytes that aren't
  UTF-8 are read as, isn't checked. A link pointing outside the repository stops the check ("not checked:
  symlink ... points outside the repository ..."). So does a repository's ansible-lint configuration like
  that ("the repository's .ansible-lint can't be read: too many YAML merge keys").

## Playbooks from git

A project admin can sync playbooks from a git repository instead, under **Git sources** on the Playbooks
page. Synced playbooks are read-only in Steerhouse (change them in the repository), and each run executes
inside the repository at the commit that was current when it started, so roles, `group_vars` and other
files next to the playbook are there too.

1. **Add git source**:
   - **Repository URL**: `https://…` or an SSH address (`git@host:org/repo.git` or `ssh://…`).
   - **Branch**, an optional **Subdirectory**, and the **Playbook files** to list (patterns such as
     `*.yml, playbooks/*.yml`; only files that are playbooks appear).
   - **Authentication**: none for a public repository, a user name and **token** over HTTPS, or an **SSH
     deploy key** (one of the project's SSH credentials; add its public half to the repository as a
     read-only deploy key). With a secret store, the token can stay there: choose **In OpenBao** (or the
     store's name) and give its path and key; Steerhouse reads it at each sync and test, so rotating it in the
     store takes effect at the next sync.
   - **Sync**: manually only, or every minute up to every hour. **Web URL** turns commits into links.
2. For SSH, **Test connection** shows the host keys the server presented: compare a fingerprint with the
   one your git host publishes and **Trust** it (or **Paste a known_hosts line instead**). Syncing waits
   until a host key is trusted.
3. **Sync now** (operators too) fetches the branch. The card shows the commit, how many playbooks it found,
   any that were removed upstream, warnings (for example a `requirements.yml` that isn't installed
   automatically, or "`playbooks/big.yml` is skipped: too many YAML merge keys" for a file whose merge keys
   would copy more than 100,000 entries; the sync still succeeds) and sync errors.

Playbooks removed upstream stay listed (and can be deleted) but can't run. **Edit** changes a source;
**Delete** removes it with its synced playbooks, after a confirmation (run history stays). Remotes on
private addresses need the server's `GIT_ALLOWED_PRIVATE_HOSTS`; see the README's
[Playbooks from git](../../README.md#playbooks-from-git-optional).

## Galaxy

Global admins install roles and collections on the **Galaxy** page, for every project's runs.

1. Edit **requirements.yml** (Galaxy names, `https://` URLs and `git+https://` sources only) and **Save**.
2. Tick **I understand this runs third-party code** (and **Upgrade / reinstall** if wanted), then
   **Install**. The output shows live; **Install history** keeps past installs.

Dependencies are not installed automatically: they could come from anywhere their metadata points, past
the source rules above. List every collection and role you need in **requirements.yml**. After an install,
the output ends with any dependency that installed content declares but that isn't installed (collections
that ship with Ansible count as installed).

While an install waits or runs, no new run starts, and an install waits for running runs to finish.
Installed content is code that runs with your playbooks, with access to the secrets they use: install only
what you trust. **Installed** lists the collections and roles present.
