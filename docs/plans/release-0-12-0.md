# Plan: release-0-12-0

**What Sean asked for:** "publish a release"

## What we found

- The last release is v0.11.0 (2026-10-23). Since then `main` has 17 commits, with three finished roadmap
  items waiting for a release: the SSH key preview (#74), wider list pages and a Compact density (#73), and
  the YAML merge limit (#75), plus the move to Renovate and three backend dependency fixes.
- New features under 0.x mean a minor version: **v0.12.0**.
- A release here is one pull request, done the way "Release 0.11.0" (#23) was: the version number in the
  backend and frontend packages, the lock files, the OpenAPI document, the deployment files and the install
  and verification guides; the changelog's Unreleased section becomes the 0.12.0 section with a short summary;
  the roadmap's "Where it stands" gains v0.12.0 and its "done, for the next release" notes say v0.12.0.
- Publishing itself is not part of this pull request. After it is merged, the maintainer pushes a signed
  `v0.12.0` tag, and the release workflow builds, scans, signs and publishes the images and the GitHub
  Release.

## What we'll change

1. **Version number 0.11.0 → 0.12.0** in `backend/pyproject.toml`, `backend/uv.lock` (the project's own
   entry only), `frontend/package.json`, `frontend/package-lock.json`, `docs/api/openapi.json` (regenerated
   with the export script), `deploy/.env.example`, `deploy/compose.yaml`, `docs/installing.md` and
   `docs/verifying-releases.md`.
   Checked by: no `0.11.0` left outside the changelog and the job notes; `uv lock --check`,
   `npm ci` and the OpenAPI docs test pass; no dependency version changes in the lock files.
2. **Changelog:** a `## [0.12.0] - <release date>` heading under Unreleased, with a two-sentence summary in
   plain words, the existing entries moved under it unchanged, and the comparison links at the bottom
   updated. If anything in it needs a step when upgrading, it gets an "Upgrading" note. One candidate: runs
   and checks of git playbooks now stop on a vars file over 256 KiB, or over 4 MiB of vars files in all.
   Checked by: the review reading the changelog against the merged pull requests.
3. **Roadmap:** add v0.12.0 to "Where it stands", and change "done, for the next release" to "done in
   v0.12.0" for the three items.
   Checked by: review.
4. **Job notes:** `docs/pass-map.md` and `docs/decisions-log.md`.

## Who's on it

Engineer, Security Officer, Second Security Reviewer, Auditor, Plain-English Reader. No Researcher: the
previous release shows the exact steps.

## Risks

- A version string missed somewhere would leave the install guide or images pointing at the old release.
  The checks in step 1 search for it.
- The changelog date is the day this is written. If the merge happens on a later day, the date is updated
  before the tag is pushed.

## Out of scope

- Pushing the tag and publishing: the maintainer's step, with his own signing key.
- Any code change, and any change to workflows or repository settings.
