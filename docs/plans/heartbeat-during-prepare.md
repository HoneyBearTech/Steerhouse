# Plan: check-ins that don't wait while a job is prepared (heartbeat-during-prepare)

## What Sean asked for

"continue the roadmap" - the next open item in `docs/roadmap.md` (Security and operations):

- While a job is prepared, the run's row stays locked and the worker's heartbeat waits for it, so its other
  runs could stop as "could not reach the API to renew its lease" if preparation came near 45 seconds (the
  30-second stop keeps it below that). Preparing the job outside the locked request would remove this.

## What we found

- **Every few seconds, each worker checks in** (a "heartbeat", `backend/app/worker/runner.py`, `beat`). One
  request covers all its runs, playbook checks, inventory refreshes and host key scans. For each one, the server
  renews its lease, the time it may keep running without a check-in (`backend/app/internal_api.py`,
  `heartbeat`). The worker waits 5 seconds for the answer. If a run hears nothing back for 45 seconds, the worker
  stops it on its own, so that a run the server may already have given up on can't keep changing hosts.
- **Handing out a run's job locks the run's database row** for as long as the job takes to prepare
  (`internal_api.py`, `job` with `_locked_run`; the same for checks in `lint_job`). That includes reading the
  repository's settings files and the slow vault password checks: up to 30 seconds since #86.
- **The heartbeat renews the run that is being prepared too, so it waits on that lock.** One request covers all
  of the worker's runs, so the other runs' check-ins wait as well. Each waiting heartbeat gives up after 5
  seconds on the worker's side, while it keeps waiting on the server's side, holding a database connection.
  The worker treats each one as a missed check-in for all its runs. Today the 30-second stop keeps this under
  45 seconds, but the margin is small, and a slow database could use it up.
- **Cancelling a run from the web page waits on the same lock** (`backend/app/routers/runs.py`, the cancel
  request), so the Cancel button can hang for up to 30 seconds while the run is being prepared.
- The server's clean-up of lost runs (`backend/app/reaper.py`) already skips rows another request has locked
  ("skip locked") instead of waiting.

## What we'll change

1. **The heartbeat skips a row that is locked instead of waiting for it.** For each run, check, refresh and
   scan in a heartbeat, the server renews the lease only if no other request holds the row. It answers at once
   either way. A row that's locked gets a new answer, "busy" (the server didn't renew it this time, nothing is
   wrong), but only when the row is still running under that worker's claim. A locked row that has finished, or
   belongs to another claim, still gets "gone", as today. So one run being prepared no longer holds up the
   check-in for the worker's other runs.
   - **Only workers that understand "busy" get it.** Workers already tell the server what they support in each
     heartbeat. A new worker says it understands "busy"; for a worker that doesn't say so (an older worker), the
     server keeps today's behaviour and waits for the lock. An older worker would otherwise take "busy" as
     renewed, which isn't safe.
   - Checked by tests that hold a row locked in a second database session, for each of a run, a check, a refresh
     and a scan. The heartbeat then answers in well under a second, renews the worker's other rows, answers
     "busy" for the locked one and leaves its lease alone. A locked row with the wrong claim, or one that has
     finished, gets "gone". An older worker's heartbeat still waits, as today. Once the lock is released, the next
     heartbeat renews the row as before.
2. **The worker treats "busy" as "still yours, not renewed".**
   - It neither stops the task nor counts "busy" as a check-in. From now on only "ok" and "cancel" count as a
     check-in; any other answer counts as none. (Today any answer other than "gone" counts.)
   - Instead, receiving the job counts as a check-in. When the server hands out a run's or a check's job, it
     already renews the lease from that moment (#86). It will now do the same for inventory refreshes and host
     key scans, which don't today. So the worker can count its 45 seconds from the hand-out and not from the
     claim, for all four kinds, and the server's 60-second lease always starts no earlier than that count.
   - Checked by tests:
     - "busy" or an unknown answer never stops a task and never counts as a check-in;
     - a received job resets the 45-second count, for each kind;
     - a refresh's and a scan's lease are renewed when their job is handed out;
     - a task whose heartbeats only ever say "busy", and whose job never comes, still stops after 45 seconds, as
       today.
3. **Docs.**
   - The changelog gets a line for the next release.
   - `docs/security.md` today says the heartbeats wait for a run being prepared. It is corrected, and now says
     all four kinds renew the lease on hand-out.
   - `docs/architecture.md` describes the heartbeat's answers.
   - The internal API's published description (`docs/api/internal-openapi.json`) is regenerated.
   - There is nothing to configure. An older worker keeps working with a newer server, as it does today, but
     doesn't get the benefit until it's upgraded.
4. **Job notes.** The roadmap item is marked done, and the slow Cancel button (below) is added as a new item.
   The pass map and decisions log are updated (by the CEO, as usual).

## Who's on it

Engineer (build), QA (tests and plan check), Security Officer and a second security review (the lease and
self-stop rules keep two workers from changing the same hosts at once, and the job hand-out carries secrets),
an independent Auditor, and a plain-English read of the final report. No Researcher: the code was mapped while
writing this plan.

## Risks

- **A lease that isn't renewed when it should be.** If "busy" were wrongly treated as renewed, a run the server
  has given up on could keep changing hosts while its hosts go to another run. Step 2 keeps "busy" from counting
  as renewed, step 1 sends it only to workers that understand it, and the tests check both.
- **Counting from the hand-out** is safe only if the server's lease also restarts then. Step 2 makes that true
  for all four kinds before the worker relies on it.
- **A run whose row stays locked for a long time** (not only during preparation) now hears "busy" until the
  45-second self-stop, where today its heartbeat would hang. The end result is the same, and the other runs on
  that worker are no longer affected.
- Postgres only: "skip locked" is a Postgres feature. Steerhouse already requires Postgres and uses it in the
  reaper.

## Out of scope

- **Moving job preparation out of the locked request** (the roadmap's own suggestion). It would change how the
  job and its secrets are handed out: the job would be prepared unlocked, then the run re-checked and the SSH
  certificate issued after. That is a bigger change to the most sensitive request, and steps 1 and 2 remove the
  harm it was meant to remove. It stays open as an idea in the decisions log.
- **The Cancel button waiting while a run is prepared.** Any change to the run's row has to wait for the same
  lock, so fixing it needs its own design (for example a separate place to record cancel requests). It goes on
  the roadmap as a new item.
- **Faster reading of large settings files** (the other item #86 left open): its own job.
- The two timing-sensitive tests on the roadmap.

## Changed during review

- Step 2 counts a job hand-out as a check-in from when the worker **asked** for the job, not from when it
  arrived, and only when the API says it renewed the lease (an `X-Lease-Renewed` answer header). The API's lease
  starts after the request reaches it, so the worker's count can never start later; an older API that doesn't
  say so renews nothing, and the count stays from the claim.
- A heartbeat never moves a lease earlier than it is (a hand-out that committed while the heartbeat was under
  way keeps its later lease).
- A refresh's combine step, which also holds the refresh's row while it builds the combine job, renews the lease
  and says so, the same way.
