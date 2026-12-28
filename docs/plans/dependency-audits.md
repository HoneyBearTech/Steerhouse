# Plan: dependency-audits

## What Sean asked for

"Fix the PRs, stacking where possible" - here, Renovate's #110, #111 and #112,
which all fail their checks.

## What we found

- None of the three is broken by its own update. Since 2026-12-23 `main`
  itself fails its nightly checks, because the dependency audits now report
  two known problems in packages we already use:
  - **parse5** 8.0.1 (high), pulled in by a test-only frontend package; fixed in
    8.1.1. This fails the frontend check on all three PRs.
  - **wcmatch** 11.2 (medium, a slow-pattern denial of service), pulled in by
    ansible-lint; fixed in 13.0. This fails the backend check on #111 and #112.
- #110 is Renovate's wcmatch fix, but it can't pass alone (parse5 fails it),
  and a parse5 fix can't pass alone either (wcmatch fails it). They have to land
  together: that is the stacking this needs.
- #111 also changes workflow files, which only you change, and Renovate keeps
  each image on one version everywhere, so it stays Renovate's. #112 is routine
  and merges by itself once `main` is green.

## What we'll change

Only the two "lock files" change: the exact list of package versions the app is
built and tested with. Steerhouse's own lists of what it needs
(`backend/pyproject.toml`, `frontend/package.json`) stay the same.

1. `backend/uv.lock`: wcmatch 11.2 to 13.0 (the same change as #110), updating
   only wcmatch and anything it needs (`uv lock --upgrade-package wcmatch`,
   with the uv version CI uses, 0.12.24). Check: the lock file's diff shows only
   those packages; `uv lock --check` and `uv sync --locked --all-groups` pass;
   the dependency audit (`pip-audit`, exactly as CI runs it) finds nothing;
   ruff lint and format checks, the test suite and the 80% branch-coverage
   check pass.
2. `frontend/package-lock.json`: parse5 8.0.1 to 8.1.1 and its helper
   `entities` 8.1.0 to 9.0.0, both used only by tests. Updated with npm 11 on
   Node 26, as CI uses (npm 12 can't update this lock file, see
   `docs/dependencies.md`). Check: the diff shows only those two packages;
   `npm ci`, `npm audit --audit-level=moderate` (finds nothing), lint,
   typecheck, the coverage tests and the build pass, and building twice gives
   identical files, as CI checks. The browser layout test needs Google Chrome,
   which this machine lacks, so its required CI check is the evidence.
3. `CHANGELOG.md`, Unreleased / Security: one entry for each update, in the
   style of the earlier filelock entry, each saying which lock file changed.
4. Record the job in `docs/` (pass map, decisions log).

## What happens after you approve and merge

- `main`'s checks go green again. Renovate should then close #110 as already
  done, and refresh #111 and #112, which merge by themselves once green (about
  30 minutes of checks each). If Renovate is slow to refresh them, we tick
  their "rebase" box.
- Nothing is redeployed: Steerhouse's images are only built and published
  when you tag a release. But wcmatch is part of the backend image (the
  playbook checker uses it), so the next release ships the fix; parse5 is
  test-only and never in an image.
- The repo's policy (`docs/dependencies.md`) asks for a patched release within
  30 days of a moderate finding (about 2026-12-23) when a release is affected.
  Making that release is yours, and not part of this job.

## Who's on it

Engineer, QA, Security Officer, Auditor, second security review (dependency
updates).

## Risks

- wcmatch 13 is a major version. Steerhouse doesn't use it directly (only
  ansible-lint does), and the backend tests passed with it on #110.
- The backend check takes 20-29 minutes against a 30-minute limit; #111 came
  within a minute of it. A slow runner could cancel it and we'd re-run it. The
  limit is in a workflow file, so changing it is yours (not part of this job).
- entities 9.0.0 is also a new major version, but only tests use it; the
  coverage and layout tests cover it.
- Merging this changes the same frontend lock file #112 changes, so #112 needs
  Renovate's refresh before it can merge, and once the audit stops blocking it,
  its own updates could still show an unrelated test problem (as happened
  with #107). We'd handle that as a new job.
- A new advisory before #111 and #112 merge would block them again.

## Out of scope

- Folding #112's routine updates into this PR (they merge by themselves once
  `main` is green, and mixing them with security fixes breaks "one change per
  PR"). Say so on this PR if you'd rather have fewer PRs.
- #111's workflow changes and the 30-minute limit.
