# Plan: update filelock to 4.3.0 (filelock-4-3)

## What Sean asked for

"go": fix the library that makes the backend dependency audit fail, as its own small job, before #96 is merged.

## What we found

- Since 2026-12-05 the "Backend lint + test" check fails at its dependency audit, on `main` and on every pull
  request (#96 passed all 2,729 tests and failed only here). The audit reports 30 known vulnerabilities in one
  package: filelock 4.2.12, fixed in 4.3.0.
- filelock isn't listed in `backend/pyproject.toml`: ansible-lint pulls it in, and it is pinned only in
  `backend/uv.lock`. The last update of it (#60) was the same kind of change.

## What we'll change

1. **Update filelock in `backend/uv.lock`** to 4.3.0 or later, and change nothing else in the lock file, using
   the uv version CI uses.
   *Checked by:* the lock file diff shows only filelock changing; `uv lock --check` passes; the same dependency
   audit CI runs (`pip-audit` 2.10.1 against OSV) finds nothing.
2. **Run the backend checks** to make sure nothing that uses filelock broke.
   *Checked by:* lint, format check and the backend tests pass locally, then all required checks pass on the
   pull request.
3. **Add a `CHANGELOG.md` entry** under Unreleased naming the update. The job notes (`docs/roadmap.md`,
   `docs/pass-map.md`, `docs/decisions-log.md`) are updated at the end.

## Who's on it

Engineer, Security Officer, a second security review (a dependency update), an independent review, and a
plain-English review of the final report. This is a small job, so there's no research, QA or plan review.

## Risks

- filelock 4.2 → 4.3 is a minor release and could change behaviour the tests don't cover; only ansible-lint (the
  playbook checks) uses it. Low risk.

## Out of scope

- Any other dependency update (Renovate proposes those).
- Workflow files and repository settings.
