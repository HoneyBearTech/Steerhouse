# Plan: tests that fail only on a busy machine (flaky-timing-tests)

## What Sean asked for

"continue roadmap" - the next open item in `docs/roadmap.md` (Security and operations):

- Two worker tests are timing-sensitive on a busy machine: `test_a_running_run_is_cancelled` (a 2.5-second
  limit) and the first request of a test session, which can fail while the API's data models are built in
  two threads at once. The first failed in both full test runs of #90 (2.75 and 2.95 seconds under load) and
  passed each time on its own.

A third test failed once the same way during #90: `test_a_worker_process_finishes_its_run_when_asked_to_stop`.

## What we found

- **The cancel test's limit is too tight even on a quiet machine.** The test runs a playbook that pauses for 3
  seconds, cancels it, and expects it to end within 2.5 seconds. A working cancel already takes about 2.2-2.5
  seconds with nothing else running: up to 0.5 seconds until the worker's next check-in hears "cancel", about
  1 second until Ansible's runner notices the stop, then the clean-up, the final report and the test's own
  0.2-second polling. On a busy machine it took up to about 5 seconds. Nothing is wrong with cancelling.
- **The first-request failure comes from the test settings, not from Steerhouse's code.** FastAPI prepares each
  API's routes on that API's first request, and while doing so it hides a harmless warning of its own by
  briefly changing Python's process-wide warning settings. That change isn't safe when two threads do it at
  once. In a test session the test's first sign-in (public API) and the test worker's first request for work
  (internal API) arrive together, so one thread can see the warning un-hidden, and the test settings turn every
  warning into an error. Reproduced: 26 of 50 fresh processes failed with both first requests at once; 0 of 50
  when each API got one request first, on one thread. On a real server warnings stay warnings, so the worst
  case there is one harmless warning in the log.
- **The worker-stop test stops the worker too early.** It sends the worker its stop signal as soon as the run
  shows "running", but a run shows "running" from the moment it is claimed, before the worker has taken it on.
  A worker stopped in that gap ends the run as "worker shut down" instead of letting it finish. Reproduced by
  slowing the worker down after the claim; waiting for the run's first output line, as the test next to it
  already does, fixes it.
- **One more worker test has the same shape as the cancel test**: the test that a run the server gave up on
  is stopped waits at most 3 seconds for the worker to stop it, while its playbook pauses for 3 seconds (so it
  can also pass without the worker stopping anything).

## What we'll change

Test code only; nothing in the app changes.

1. **The cancel test gets room** (`test_a_running_run_is_cancelled`). It runs its own playbook that pauses for
   60 seconds (a new one in the worker tests; the shared 3-second playbook other tests rely on stays as it is),
   waits up to 25 seconds for the run to end, and expects the cancel to have ended it within 20 seconds (about
   four times the slowest seen on a busy machine). A cancel that doesn't work fails the test after those 25
   seconds, because the run would still be going. A working test worker stops its runs when a test ends; if
   stopping is broken, the failing test's clean-up can also wait for the rest of the pause.
   *Checked by:* the test passing repeatedly alone and on a busy machine, and failing when the worker's cancel
   is disabled for a moment.
2. **The test where the server gives up on a run and checks that the worker stops it**
   (`test_a_reaped_run_is_stopped_and_not_overwritten`) gets the same treatment: its playbook pause goes from 3
   seconds to 60 and its wait for the worker from 3 seconds to 20. Today it can pass without the worker stopping
   anything, because the 3-second playbook ends by itself. *Checked by:* the same as step 1 (fails when the
   worker ignores "gone").
3. **The worker-stop test waits until the run has really started**
   (`test_a_worker_process_finishes_its_run_when_asked_to_stop`): it waits for the run's first output line
   before stopping the worker, and still checks that the run went to the separate worker process. *Checked by:*
   passing repeatedly, and passing with the worker slowed down after the claim, where it fails today.
4. **Both APIs get their routes prepared once, before any test runs.** FastAPI prepares routes one group at a
   time (the public API has 25 groups) on the first request that reaches each group, so a single request
   wouldn't do. The test setup that runs once at the start of a test session walks every route group of the
   public and internal APIs, on one thread, before any test, test worker or test server starts (the test helpers
   already have a function that walks them). *Checked by:* the reproduction script (both APIs' first requests at
   once, in 50 fresh processes, including requests to route groups other than sign-in) before and after; a test
   that every route group is prepared once the session has started; and the full suite.
5. **Notes:** the roadmap item, the list of completed jobs and the decisions log. No changelog entry (nothing a
   user sees changes).

## Who's on it

Researcher (done), Engineer, QA, Security Officer, independent code review, plan review and plain-English
review.

## Risks

- A 60-second playbook pause makes a broken cancel slower to report: such a test fails after its 25-second
  wait for the run to end instead of after about 3 seconds. Working cancels are not slowed down.
- The route preparation relies on how this FastAPI version works inside; a FastAPI upgrade could change it. The
  check in step 4 (every route group prepared) would then fail and show it.
- The warm-up hides the FastAPI race in tests; it doesn't remove it from FastAPI. On a real server it can only
  print a warning, so that is accepted.

## Out of scope

- Other tests with short time limits (several 1-5 second limits on pure computation or local sockets): none
  has failed so far. They are listed in the job notes in case one does.
- Warming up the real server at start-up, or changing FastAPI: the real server's worst case is a warning.
- A full suite run in CI with a different machine size.
