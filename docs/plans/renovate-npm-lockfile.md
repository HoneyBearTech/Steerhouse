# Plan: let Renovate update the frontend lock file again

## What Sean asked for

"Team job": fix Steerhouse #107, Renovate's weekly frontend update, which fails because Renovate can't update `frontend/package-lock.json`.

## What we found

- **The cause is a bug in npm 12, not in this repository.** npm 12 refuses to download "remote" packages by default. When it only updates a lock file, it wrongly treats a normal npmjs.org download as remote if the package bundles its own dependencies. Tailwind's optional WebAssembly package (`@tailwindcss/oxide-wasm32-wasi`) does, so every Tailwind update hits it. npm's issue is npm/cli#9800; the fix is merged (npm/cli#9818, 2026-12-01), but no npm release has it yet (the newest is 12.2.3, from 2026-11-18).
- **Renovate uses npm 12 for this repository**, because nothing here names an npm version, so it picks the newest one that supports Node 26. CI and the Docker build use Node 26's own npm, 11.21.3, which doesn't have the bug.
- **Reproduced locally** with Renovate's exact steps for #107: npm 12.2.3 fails with the same error, byte for byte; npm 11.21.3 succeeds.
- **It blocks every frontend update**, because Renovate merges only when all required checks pass, and `npm ci` fails while `package.json` and the lock file disagree.

## What we'll change

1. **Tell Renovate to use npm 11** (`renovate.json`): add `"constraints": {"npm": "^11"}`, which means "any npm 11 release, never 12". npm 11 is what CI and the Docker build already use. It changes nothing for CI, the Docker build or anyone working on the code, and npm's safety setting stays as it is.
   *Checked by:* Renovate's official config checker in strict mode; a local Renovate dry run against the branch, with debug logging, showing that Renovate picks npm 11 and updates `frontend/package-lock.json` for this week's frontend updates without the error; and a local run of Renovate's npm steps for #107, which fails with npm 12 and passes with npm 11.
2. **Say why, and when to undo it** (`docs/dependencies.md`): a short note that Renovate is held on npm 11 because of npm/cli#9800, to be removed once an npm release has the fix.
   *Checked by:* reading the change against `renovate.json`, so the note and the setting say the same thing.
3. **Record the job** in the repo's notes: the roadmap (a new item: remove the npm 11 hold once npm has the fix), the pass map (what shipped) and the decisions log (why npm 11 and not loosening npm's safety setting).

Every commit is signed off, and all required checks must pass on the pull request.

**After the merge** (the team does this, as part of this job): tick the "rebase/retry" checkbox in #107's description. Renovate should then update the lock file. Once #107's checks pass, Renovate merges it itself, as it does all frontend updates. If it still fails, the team reports back instead of trying something else.

## Who's on it

Engineer, QA, Security Officer and Auditor. It changes how dependencies are updated, so a second security reviewer checks it too.

## Risks

- **Renovate stays on npm 11 until someone removes the line.** That's the version CI uses today, so lock files stay as they are. The roadmap item and the note in `docs/dependencies.md` are the reminder. If CI or the Docker build later moves to a Node release that comes with npm 12, the hold should go at the same time, so Renovate and CI keep using the same npm.
- **Renovate's hosted service might ignore the setting.** Renovate documents it and the local dry run will show it working, but the hosted service is only proven after the merge, on #107.
- **#107 merges itself once it passes**, like every frontend update. It holds 26 to 29 package updates, all minor or patch.

## Out of scope

- Turning off npm 12's "remote" protection (`allow-remote`), which would also fix it but loosens a safety setting.
- Changing CI or the workflow files, which only Sean changes.
- Steerhouse's other pull requests.
