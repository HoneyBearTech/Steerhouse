# Plan: ssh-key-preview

## What Sean asked for

"start the team on the SSH keys item" - the roadmap item "The SSH keys a run will install, shown before it
starts".

## What we found

- The run form (`frontend/src/pages/run-trigger-page.tsx`) takes extra vars as JSON in a code editor;
  saved templates and "run again" fill the same box. Nothing on the form looks at what a playbook will
  install.
- `ansible.posix.authorized_key` takes `key:` as key lines or a URL; a value that starts with `http` is
  fetched by the target host when the run reaches that task (for example `https://github.com/<user>.keys`).
  Playbooks usually build that URL from a variable (`key: "https://github.com/{{ github_user }}.keys"`),
  so a mistyped user name is only noticed after the wrong keys (or none) are installed.
- The backend already has most of what this needs: an SSH key fingerprint helper
  (`backend/app/host_keys.py`); a guard for outbound requests (`backend/app/netguard.py`: resolve the name,
  refuse addresses that aren't public, connect to exactly the checked address), used by git sources and,
  through `backend/app/notifications/safe_http.py`, by webhooks; a safe reader for playbook YAML that
  copes with vault values, very deep nesting and repeated-reference tricks (`backend/app/scrub.py`); and a
  per-user throttle (`hardening.FailureThrottle`, used by "send a test notification").
- A run reads a pasted playbook from its file and a git-synced one from the repository copy at the
  source's current commit (`pin_snapshot` and `queue_run` in `backend/app/routers/runs.py`). Tasks inside
  roles or included files are not in that playbook file.
- Until now only project admins choose where the server connects (webhooks, git remotes). This preview
  lets anyone who may start runs make the server fetch a URL, so it is kept tighter than those.
- Saved templates and earlier runs show some extra vars masked: values under names containing words like
  `key` or `token` come back as `[REDACTED]`, and everything is `[HIDDEN]` to people without the right to
  read extra vars (`backend/app/scrub.py`, `schemas/runs.py`, `schemas/run_templates.py`).

## What we'll change

1. **Find the keys a run will install (backend, a new module).** Read the chosen playbook exactly as a
   run would (the git copy at the current commit for synced playbooks, refused if the file is gone from
   the repository; the same size limit), with the existing safe YAML reader. Find tasks using
   `authorized_key` under any of its names (`authorized_key`, `ansible.posix.authorized_key`,
   `ansible.builtin.authorized_key`, `ansible.legacy.authorized_key`) in plays, `pre_tasks`, `tasks`,
   `post_tasks`, `handlers` and inside `block`/`rescue`/`always`; empty lists are fine. For each, fill in
   `key:` from the extra vars typed on the form plus the play's own `vars:` (which may themselves use extra
   vars), using Jinja's sandbox (already installed with Ansible; no new library): no Ansible lookups, no
   extra functions, only a few plain text filters (such as `default`, `lower`, `trim`), size limits on what
   goes in and comes out, and every template error caught. A task with `loop:` / `with_items:` over a list
   given in the playbook or the extra vars is filled in once per item. A task with `state: absent` is
   listed as "removes these keys". Anything that can't be filled in safely (lookups, inventory variables,
   unknown filters, text still holding `{{`) comes back as "can't be shown before the run: depends on
   `<name>`". A value that is still masked (`[REDACTED]` / `[HIDDEN]`) comes back as "hidden: retype it to
   preview". Separately, any extra-var text (or list of texts) that is an `https://` URL ending in `.keys`
   and isn't already covered by a task is also checked, marked "named in the extra vars".
   *Checked by:* unit tests for each task location and module name, a URL built from a variable, play
   `vars:` built from extra vars, a loop, `state: absent`, literal key lines, a lookup refused, an unknown
   filter, an undefined variable, a masked value, an over-long template, a playbook with no tasks, broken
   YAML, vault values, and a git-synced playbook (current commit; gone from the repository).
2. **Fetch and read the keys safely (backend).** Literal key lines are read on the spot. URLs are fetched
   by a new small fetch helper in a shared module (not inside notifications), built on the same guard:
   public addresses only, `https` on the standard port only, the address checked after DNS and connected
   to directly with the certificate checked against the real host name, no proxy, at most 3 redirects with
   each new address checked again, a time limit of 10 seconds per URL and 20 seconds per preview, reading
   at most 64 KB and 100 lines, and at most 5 URLs per preview. **No private hosts in this first version,
   not even allowlisted ones**, so the preview can't be used to probe the home network; a key URL on a
   self-hosted git server shows "can't be shown: not a public address". Each line is read as an
   `authorized_keys` line (options with quoted spaces allowed, then type, key, comment) and shown as type,
   `SHA256:` fingerprint (the host-key helper) and comment. Blank and `#` lines are skipped; other lines
   that aren't keys are counted, never echoed back, so this can't be used to read arbitrary pages. DSA,
   certificate and `cert-authority` lines are shown as "not supported". If the page is longer than the
   limit, the keys read so far are shown with "list cut off".
   *Checked by:* tests with a stand-in network: GitHub-style output, 404, empty page, a private address
   refused (also via IPv6 forms), a non-standard port and plain `http` refused, a redirect kept on the
   right host name, a redirect to a private address refused, too many redirects, an oversized body, a slow
   server hitting the time limit, more than 5 URLs, options with quoted spaces, and unsupported lines.
3. **A preview endpoint.** `POST /api/runs/ssh-keys` (registered so it can't clash with the
   `/api/runs/{id}` routes) takes the playbook and the extra vars from the form (sent as typed, masked
   values included) and returns, per task or value: where it came from, the URL (if any), the keys found,
   or why none could be shown. People only (no API keys), with the same permissions as starting a run in
   that playbook's project; at most 10 previews a minute per person; a size limit on the request; extra
   vars must be a JSON object. The audit log records that a preview ran, with the playbook, the host names
   fetched and counts only - never keys or extra vars. It never starts, changes or blocks a run.
   *Checked by:* endpoint tests for success, each refusal, permission denied (an API key, a viewer, an
   operator in another project), the throttle (reset between tests in `backend/tests/conftest.py`), the
   audit entry's contents, and the permission table in `backend/tests/test_rbac.py`; the API description
   (`docs/api/openapi.json`) regenerated.
4. **A "Show SSH keys" button on the run form (frontend).** Under the extra vars box, enabled once a
   playbook is chosen and the extra vars are a JSON object. Nothing is fetched until it is pressed, also
   for saved templates and "run again". It shows the result in a labelled list with a short spoken
   summary ("2 keys from 1 task"), each key's type, fingerprint and comment, and plain-word reasons when
   keys can't be shown. The result is cleared as soon as the playbook or the extra vars change, so it can
   never show keys for an older user name. Long URLs and fingerprints wrap; it works on phone and desktop
   widths. Starting a run never depends on it.
   *Checked by:* component tests through the test API (keys, nothing found, errors, hidden values,
   throttled, result cleared on edit), the accessibility check with the result open, and the browser
   layout check on the run form with a long result open at every width.
5. **Docs.** `docs/user-guide/runs.md` (what the button shows and its limits: roles and included files
   aren't read, inventory variables aren't known, values under names with `key` in them come masked from
   saved templates and must be retyped, private servers aren't fetched, the target host fetches the keys
   again when the run gets there), `docs/security.md` and `docs/assurance-case.md` (a new outbound request
   that people who may start runs can trigger, with redirects followed only as above), `CHANGELOG.md`
   under Added, and the job notes in `docs/` (roadmap, pass map, decisions log) at the end.

## Who's on it

Researcher (done), Engineer, QA, Security Officer, a second security review, an independent code review,
and a plain-English check of the final report.

## Risks

- **A new way for people to make the server fetch a URL.** More people can start runs than can add
  webhooks or git sources. Kept small by public `https` addresses only, the throttle, the size and time
  limits, and returning parsed keys only. This job is treated as security-sensitive.
- **Filling in playbook text on the server.** Done only in Jinja's sandbox with no lookups, few filters
  and size limits, so a playbook or extra vars can't make the server run code or read files.
- **The preview can differ from the run.** The target host fetches the keys itself when the run reaches
  the task, so a key added or removed in between, a different network view, or variables from the
  inventory can change the result. The form says so.
- **Not every playbook can be previewed.** Tasks in roles or included files, keys built from inventory
  variables, and keys on private servers aren't shown; the form says which and why rather than guessing.

## Out of scope

- Reading roles, included task files or inventory variables.
- Key URLs on private or self-hosted servers (could come later with its own setting, if wanted).
- Blocking or warning at run start, or comparing with keys already on the hosts.
- Previews through the API for CI keys.
- Showing stored values a person isn't allowed to read.
