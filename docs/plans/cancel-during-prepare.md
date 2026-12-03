# Plan: the Cancel button answers at once while a run is prepared (cancel-during-prepare)

## What Sean asked for

"continue roadmap" - the next open item in `docs/roadmap.md` (Security and operations):

- The Cancel button waits while a run's job is prepared (up to 30 seconds): cancelling changes the run's row,
  which the hand-out holds locked. Recording a cancel request somewhere the hand-out doesn't lock would let it
  answer at once.

## What we found

- **Cancelling waits for the run's lock.** `POST /api/runs/{id}/cancel` (`backend/app/routers/runs.py`,
  `cancel_run`) re-reads the run with `SELECT ... FOR UPDATE` before it marks it. While a worker's job is being
  prepared (`backend/app/internal_api.py`, `job`: `_locked_run`, then `build_job`, which may take up to 30
  seconds), that row is locked, so the button (and the API) hangs until preparation ends.
- **What a cancel does today.** A queued run is cancelled at once. A running one gets `cancel_requested_at` /
  `cancel_requested_by`: the screen shows "Cancelling...", the next heartbeat tells the worker to stop it, and
  the reaper ends it after 90 seconds if the worker never confirms. A hand-out that finds a cancel request ends
  the run as "cancelled before it started" and hands nothing out.
- **Everything reads the cancel from the run's row**: the screen (`cancel_requested_at`), the heartbeat, the
  hand-out, the reaper and the "cancelling runs" metric. The reaper runs every 5 seconds and locks rows with
  `SKIP LOCKED`, so it never waits either.
- Only one other table points at runs today (learned host keys); a new table that points at a run takes a
  light "key share" lock on the run's row when a row is added, which the hand-out's `FOR UPDATE` blocks.

## What we'll change

1. **A cancel that can't get the run's lock quickly is written down on the side.** A new table,
   `run_cancel_requests` (run, who, when; at most one per run, removed with its run), added by a database
   migration. The cancel request waits for the run's lock for at most about 2 seconds (`lock_timeout`), so the
   short locks of a heartbeat or a reaper pass don't send it down the side path:
   - **Got the lock:** today's behaviour, except that a request already written down for this run is applied
     first (keeping its original time and name, with no second audit entry), and a cancel that was already
     asked for changes nothing.
   - **Didn't get it in time** (in practice: the job is being prepared): it reads the run without a lock. A
     missing run gets "not found" (404), a finished one "already finished" (409), one already being cancelled
     changes nothing. Otherwise it writes the request down (a second click adds nothing, and only the click
     that wrote it gets the audit entry, the same entry as today), and answers at once, showing the run as
     "Cancelling..." with who asked and when.
   The permission checks (who may cancel, an API key only its own runs) stay exactly as they are, before any
   of this. The hand-out takes a slightly lighter lock on the run (`FOR NO KEY UPDATE` instead of `FOR UPDATE`):
   it still keeps every other change off the run's row, but lets a new row in another table point at the run,
   so writing the request down doesn't wait for it.
   Checked by tests: with the run's row held from a second database connection with the hand-out's lock, a
   cancel returns within a few seconds (a generous bound), writes the request down, shows "Cancelling...", and
   writes one audit entry; a second cancel adds nothing; a missing or finished run still gets 404 or 409; an
   API key still can't cancel another key's run; a lock held briefly (under 2 seconds) is waited for, as today;
   without a lock, today's behaviour is unchanged.
2. **The request reaches the run.** One shared step "apply a written-down cancel to a run we hold locked"
   (queued -> cancelled at once; running -> marked as being cancelled, with the original time and name;
   finished -> nothing; the written-down request is then removed), used by:
   - **the hand-out**, when it starts (before any preparation, so no certificate is made for nothing), again
     at the end of preparation before the job goes out, and when the secret store is down (so a cancelled run
     is never put back in the queue). A cancel found there ends the run "cancelled before it started", as
     today, and nothing is handed out; a certificate already made is still recorded, as for other failures
     after preparation.
   - **the reaper**, every 5 seconds, before its "worker did not confirm the cancel" step: each written-down
     request whose run it can lock without waiting is applied and removed (a request whose run has finished is
     just removed), and a queued run it cancels wakes the run's viewers and the queue, like a cancel does
     today. Several API processes running the reaper at once can't apply one twice. This covers a request
     written down just after the hand-out's last check. The 90-second "worker did not confirm" grace counts
     from the original request.
   - **the cancel request itself**, when it gets the lock (step 1).
   Until a request is applied, the run's page, the run list (read in one query, not one per run) and the API
   show a run that hasn't finished as being cancelled (who, when), so the button doesn't come back; a finished
   run never shows a left-over request. The "runs being cancelled" metric counts written-down requests too.
   Checked by tests: a request written down before or during preparation ends the run "cancelled before it
   started" and the worker gets nothing to run; one written down when the store is down cancels instead of
   requeueing; one written down after the hand-out's last check is applied by the reaper and the next
   heartbeat answers "cancel"; a queued run whose request was written down is cancelled by the reaper; two
   reapers at once apply it once; requests for finished runs disappear, and deleting a project with one
   succeeds; the 90-second grace counts from the original request; the migration upgrades and downgrades
   cleanly (as the other migration tests do).
3. **Docs.** The changelog, `docs/architecture.md` (how a cancel reaches a run) and `docs/security.md` if it
   describes cancelling; the API descriptions (`docs/api/`) are regenerated if a description changes.
4. **Job notes.** The roadmap item is marked done, with the pass map and decisions log updated (by the CEO, as
   usual).

## Who's on it

Engineer (build), QA (tests and plan check), Security Officer and a second security review (this touches the
request that hands out secrets and SSH certificates, and who may cancel a run), an independent Auditor, and a
plain-English read of the final report. No Researcher: the code was mapped while writing this plan.

## Risks

- **A cancel that lands during preparation is seen slightly later** in a rare race (written down just after the
  hand-out's last check): the reaper applies it within about 5 seconds, then the next heartbeat stops the run.
  Today the same cancel would simply have waited.
- **A cancel that waits up to 2 seconds.** A lock held longer than that by something other than preparation
  (a run's completion saving its files) also sends the cancel down the side path; it is applied within about 5
  seconds once the lock is free, or not at all if the run has finished meanwhile.
- **The lighter lock in the hand-out.** `FOR NO KEY UPDATE` still blocks every other change to the run's row
  (cancel, heartbeat, reaper, completion); it only lets other tables point at the run meanwhile. Checked by the
  existing hand-out, heartbeat and reaper tests.
- **Upgrade.** One new table, created by the migration; nothing to configure. Nothing changes for workers.

## Out of scope

- Cancelling playbook checks, refreshes or scans (they have no Cancel button).
- Moving job preparation out of the locked request.
- Faster reading of large settings files, and the timing-sensitive tests: their own jobs.

## Changed during review

- **"At once" was too strong.** While a job is being prepared (the case this fixes) a cancel answers within
  about 2 seconds. Writing it down still waits for a `FOR UPDATE` lock on the run (a queue claim, a reaper
  pass, a project delete), so that wait is now capped at about 2 seconds too, in a savepoint like the first
  one: the cancel tries the run's lock and the write in turn, for about 10 seconds in all, then answers 503
  with `Retry-After` ("Run #N is busy; try cancelling again in a few seconds"), writing and auditing nothing.
  The run page shows that message under the button, as it does other errors.
- **A cancel applied while a run is read.** The run's page and list read the run, then the written-down
  cancels; one applied in between showed no cancel at all. The cancel shown now comes from one statement that
  reads the run's own cancel and the written-down one together (still one query per list).
