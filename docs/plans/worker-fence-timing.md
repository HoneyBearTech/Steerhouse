# Plan: the worker's 45-second count starts no later than the server's deadline (worker-fence-timing)

## What Sean asked for

"continue the roadmap" - the next open items in `docs/roadmap.md` (Security and operations), both left by #89:

- The worker counts a new claim's 45 seconds from when the claim's answer arrives, while the server's lease
  started when it made the claim. A claim answer delayed by more than about 15 seconds could let a task outlast
  its lease if heartbeats also fail. The server could say how much of the lease is left instead.
- A job whose preparation takes close to the 30-second stop leaves the worker about 5 seconds of spare time
  before it stops the task on its own, if the next heartbeat after the hand-out fails. A heartbeat sent right
  after the hand-out would widen that.

Both are about the same thing - when the worker's own 45-second count for a task starts and is renewed - so
they are one job.

## What we found

- **The safety rule.** The server gives each task a lease: 60 seconds in which it may run without a check-in.
  Once a lease runs out, the server may end the task and give its hosts to another worker. So the worker stops
  a task itself when it hasn't heard a renewal for 45 seconds (`backend/app/worker/runner.py`, `fence_seconds`).
  That is safe only if the worker's count never starts later than the server's lease.
- **A new task's count starts when the claim's answer arrives** (`RunTask.renewed` is set when the task is
  created, `runner.py` ~212). The server's lease starts earlier, when it makes the claim
  (`backend/app/queue.py`, `claim_next`). The claim is a "long wait": the worker asks, and the server answers
  when there is work, up to 25 seconds later (`backend/app/internal_api.py`, `claim`). So the worker can't count
  from when it asked either: that would use up to 25 of its 45 seconds before the task even started.
  Normally the answer arrives within milliseconds. Only a very slow network or an overloaded server could delay
  it by 15 seconds or more, but then nothing stops the task from outlasting its lease.
- **Since #89, a job hand-out counts from when the worker asked for the job.** A preparation near the 30-second
  stop therefore leaves about 15 seconds of the worker's count when the job arrives. The next heartbeat comes
  up to 5 seconds later, and if it fails (5-second timeout), the one after that may already be too late. The
  task then stops early, "could not reach the API to renew its lease", which is safe but needless.

## What we'll change

1. **The server says how long it waited before claiming.** The claim's answer gets one new field: the seconds
   between the server receiving the claim request and starting the claim that made the lease (measured on the
   server's own clock), for all four kinds of task. The server stops measuring just before it starts the claim
   attempt that succeeds (`internal_api.py`, `claim`, before calling `_claim_once`). The lease's start is fixed
   by the database when that attempt's transaction begins (`now()` in `queue.py`), which is after that point.
   The worker sets the new task's count to "when I sent the request" plus that wait. The server received the
   request no earlier than it was sent, so this point is never later than the moment the lease began, however
   slow the answer is to arrive. An older server doesn't send the field; the worker then counts from the
   answer's arrival, as today. A value that isn't a number, is negative, or is longer than the whole request
   took on the worker's own clock is ignored the same way, so a wrong value can never push the count later
   than the answer's arrival.
   Checked by tests:
   - the server reports a wait close to the real one, for an immediate claim and for one made after waiting
     for work;
   - with a fake server whose answer arrives long after the claim, the worker's count starts at the send time
     plus the reported wait, never at the arrival;
   - without the field, or with a value that isn't a number, is negative or is longer than the request took,
     the count starts at arrival, as today;
   - a task whose claim answer was delayed, and whose heartbeats then fail, stops before the server's lease
     ends.
2. **A heartbeat right after a hand-out.** When a job arrives (and when a refresh's follow-up "combine" job
   arrives, which renews the lease the same way), the worker wakes its heartbeat thread so the next heartbeat goes
   out at once instead of up to 5 seconds later. A failed heartbeat then still leaves room for another one
   before the 45 seconds are up. Only the heartbeat thread sends heartbeats, as today, so two never run at once;
   a wake that comes while a heartbeat is already under way isn't lost (another goes out right after it), and
   stopping the worker still ends the heartbeat thread at once. This changes only when the heartbeat is sent,
   not what it says or how its answer is counted. Checked by tests: a job's arrival, and a combine job's, makes
   the next heartbeat go out at once; a wake during a heartbeat is kept; heartbeats then carry on at their usual
   pace; the worker still stops promptly.
3. **Docs.** The changelog gets a line for the next release. `docs/security.md` and `docs/architecture.md`
   (where #89 described when the worker counts a check-in) say when a new task's count starts. The internal
   API description (`docs/api/internal-openapi.json`) is regenerated for the new claim field. There is nothing
   to configure, and the server and workers can be upgraded in either order.
4. **Job notes.** Both roadmap items are marked done, with the pass map and decisions log updated (by the CEO,
   as usual).

## Who's on it

Engineer (build), QA (tests and plan check), Security Officer and a second security review (these rules keep
two workers from changing the same hosts at once), an independent Auditor, and a plain-English read of the
final report. No Researcher: the code was mapped while writing this plan.

## Risks

- **Clocks.** The server's wait is measured on the server, and the send time on the worker. Neither compares
  one machine's clock with the other's: each side only measures a length of time on its own clock. A server
  that reported a wait longer than the real one would make the count start too late, so the server stops
  measuring before the database fixes the lease's start, never after.
- **A wrong field from a bad server.** A value that isn't a number, is negative, or is longer than the whole
  request took is ignored (treated as missing), so the count falls back to today's rule.
- **Extra heartbeats.** One more heartbeat per job hand-out: small, and only when a job starts.

## Out of scope

- **The Cancel button waiting while a run is prepared**: its own job.
- **Faster reading of large settings files**, and the timing-sensitive tests: their own jobs.
- Changing the 45- and 60-second times themselves.

## Changed during review

- A value too large for a decimal number (a valid JSON integer of hundreds of digits) is ignored like any other
  wrong value, instead of stopping the worker's claim loop.
- Stopping the worker can no longer be held up by up to 5 seconds when a stop comes just as the heartbeat
  thread wakes.
- The test of a claim that waits for work queues the work only once the claim is waiting, so a slow test
  machine can't make it fail.
