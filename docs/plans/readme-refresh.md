# Plan: bring the README up to date (readme-refresh)

## What Sean asked for

"I'd like you to update the README.md for this repo" - and, asked what kind of update, "Bring it up to date":
keep the README's shape and fix whatever is now wrong or missing since it was last changed (2026-11-30).

## What we found

- Most concrete claims still match the code: environment variables and defaults, commands, ports, limits,
  and every link (anchors included).
- Wrong or incomplete today:
  - the dashboard screenshot's description (its `alt` text) lists the old four count tiles, replaced by a line of
    live counts, and "Recent failures" is now the last 7 days;
  - the Grafana section lists nine read-only analytics views and misses `inventory_refreshes`;
  - "Triggering runs from CI" says an API key can use only some run routes, but it can also read a run's hosts
    and its artifacts (`/api/runs/{id}/hosts`, `/artifacts`, `/artifacts/download`, `/artifacts/file`);
  - "Running it securely" names only some of what `ENVIRONMENT=production` refuses (it also refuses, among
    others, the example encryption key, local git sources and plain `http` addresses);
  - one example address uses a `.lan` name (`openbao.lan`), in the README and in `.env.example`, where the other
    examples use `example.com`.
- The dashboard and run-output screenshots date from 2026-10-22 and show the old dashboard.
- Missing: the limits a reader may hit (a playbook over 1 MiB can't be saved; more than 250,000 YAML values -
  every item and key - in the playbook can't be saved, and in the playbook and its vars files together stop a run
  or check; vars files over 256 KiB, or 4 MiB together, or nested too deeply, or merging too much, stop a run; a
  run needing more than 300 vault password checks fails unless `VAULT_CHECK_LIMIT` is raised; a run whose job
  can't be prepared within 30 seconds fails with a reason); that a reverse proxy in front
  of Steerhouse must pass request bodies of at least 2 MiB; the new dashboard and wide-screen runs table; and two
  features from v0.12.0 (the run form's "Show SSH keys" and the Compact density option).
- The README describes the main branch (Getting started builds it), not the latest release, and never says so.

## What we'll change

All changes are in `README.md`, one example line in `.env.example`, and (step 3) the screenshots in
`docs/images/`. The README keeps its sections and order; each addition is a sentence or two with a link to the
docs page that has the detail (the user guide or the security page, not the changelog's "Upgrading" headings,
which move at each release).

1. **Fix what's wrong.** The analytics views list gets `inventory_refreshes` (ten views, from the database
   migration that creates it); the API key paragraph lists the hosts and artifacts routes too (artifact
   downloads need a `trigger` key, as the code says); the production paragraph names everything production
   mode refuses, taken from the settings code; `openbao.lan` becomes `openbao.example.com` in the README and in
   `.env.example`. The dashboard screenshot's description is fixed in step 3, together with its image. Checked
   against the code and by reading the diff.
2. **Add what's missing.** In "Running it securely" (reverse proxy): pass at least 2 MiB. In "Using
   Steerhouse": the dashboard's live counts and 7-day failures, the runs table on wide screens, "Show SSH keys"
   and Compact density, and that a cancel always answers (a run still being prepared ends "cancelled before it
   started"). The limits listed under "What we found", in plain words, in the section where a reader meets
   them: the playbook limits under "Using Steerhouse" step 3 (with what the 250,000 values count on a save and
   on a run), the vars file limits under "Playbooks from git", `VAULT_CHECK_LIMIT` under "Running it securely",
   and the 30-second preparation limit next to the queue and cancel paragraph - each linking to the user guide
   (`docs/user-guide/playbooks.md`, `docs/user-guide/runs.md`) or `docs/security.md`. Every number is checked
   against the code.
3. **Refresh the screenshots.** The dashboard and run-output screenshots (dark, light and phone) are taken again
   from the current web pages, with made-up demo data like the old ones (the same project, playbook, inventory
   and user names, nothing real: a running and a queued run, recent failures, and a run with coloured Ansible
   output), at the same sizes as now (1440 x 900, and 780 x 1688 for the phone). They are made with a short
   screenshot script that feeds the web pages that demo data, using the browser already on the build machine;
   the script is not committed. The inventory screenshots stay: that page hasn't changed. Each image's
   description (`alt` text) is rewritten to match its new image. If new screenshots can't be made, the old
   images and their descriptions stay as they are (so each description still matches its picture), a line under
   the pictures says they show an earlier version, and a roadmap item is added for new screenshots.
4. **Say what the README describes.** A short note under "Documentation": the README describes the latest code,
   which can be ahead of the latest release; what changed since that release is under "Unreleased" in the
   changelog (linked), and the README as it was for a release can be read by picking that release on the
   Releases page (linked) and opening its source. No "new in" or "next release" wording, which would go stale.
5. **Check.** Every relative link and anchor in the README resolves (a small script, not committed); no private
   hostnames, addresses or personal details in the README or the new images (each image is looked at before it
   is committed); the only files changed are `README.md`, `.env.example`, the six screenshots and the job notes. The job notes (`docs/roadmap.md`, `docs/pass-map.md`, `docs/decisions-log.md`) are updated at the end.

## Who's on it

Researcher (done); Engineer; QA; Security Officer; an independent review; plan review before approval; a
plain-English review of the final report. No second security review: this changes documentation and images
only.

## Risks

- A reader of v0.12.0 may read about limits and a dashboard their version doesn't have yet; step 4's sentence
  and the changelog links say where to look.
- New screenshots must hold only made-up names; they are checked by eye before they are committed.
- Screenshots go stale again as the pages change; that is expected for a README.

## Out of scope

- Shortening or reorganising the README (Sean chose an update, not a rewrite).
- Changes to the docs/ guides, which are already up to date, and to any code.
