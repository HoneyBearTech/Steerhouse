# Plan: let this week's lint tool update pass (oxlint-effect-fixes)

## What Sean asked for

"Team job": fix the three new lint errors that stop #107, Renovate's weekly frontend update, from merging.

## What we found

- #107 moves oxlint, the tool that checks the frontend code, from 1.89 to 1.98. The newer version adds two React checks alongside the old ones: one for an effect's list of what it depends on (`react/exhaustive-effect-dependencies`), and one for an effect that sets state straight away (`react/set-state-in-effect`, which now also fires in one more place).
- All three places it flags are already deliberate and explained in the code. Two of them switch the old dependency check off with a reason (`src/components/code-editor.tsx`: the editor is created once; `src/pages/notifications-page.tsx`: the event list doesn't change while the dialog is open); the new check has a new name, so those comments don't cover it. The third, in the notifications dialog, resets the form when the dialog opens, the same pattern four other files already mark as intended ("opening the dialog resets the form").
- Tried locally: adding the new check's name to the two comments, and the same "resets the form" comment to the third place, makes both oxlint 1.89 (on `main` today) and 1.98 (in #107) pass with no errors. Nothing else changes.

## What we'll change

1. **`frontend/src/components/code-editor.tsx`**: the existing comment that switches off the dependency check for the editor's one-time setup also names the new check. Same reason, kept.
2. **`frontend/src/pages/notifications-page.tsx`**: the existing comment for the dialog's form reset also names the new check (and is written in the same style as the rest of the repo), and one new comment marks the form reset when the dialog opens as intended, worded like the four existing ones.

No code that runs changes: only comments the lint tool reads. *Checked by:* oxlint 1.89 and 1.98 both pass with `--deny-warnings`; the frontend checks in the repo's guidelines (`npm ci`, `npm audit`, lint, typecheck, tests with the coverage floor, build) pass; a diff that shows only comment lines changed.

**After the merge:** Renovate updates #107 onto the new `main` by itself (or the team ticks its retry box). Once its checks pass, #107 merges itself, as every frontend update does.

## Who's on it

Engineer, Security Officer and Auditor. This is a small comment-only change, so there's no separate researcher, QA or plan check: the Engineer runs the checks and the Auditor reviews the result.

## Risks

- Switching a check off hides what it would catch in those three places. All three were already switched off for the old version of the same check, or match a pattern the repo already marks as intended, and each comment keeps its reason.

## Out of scope

- Rewriting the two effects so the checks pass without comments: that would change how the editor and the dialog behave, for no gain.
- Holding oxlint at 1.89.
- The rest of #107's updates.
