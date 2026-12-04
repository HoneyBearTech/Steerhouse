# Plan: tests and other test runs' temporary folders (test-tmp-folders)

## What Sean asked for

"continue roadmap" - the two items the last job (#92) added to `docs/roadmap.md` (Security and operations):

- `test_run_cleans_up_private_data_dir` looks for `/tmp/steerhouse-run-<id>-*`, and run numbers restart at 1 in
  every test, so a second test session on the same machine (another checkout, another database) can make it fail.
  Matching on the run's own folder instead would remove that.
- A test session leaves an empty `/tmp/steerhouse-run-9-*` folder (holding `ansible/tmp`) behind, apparently
  from `test_prepare_forces_json_results` or its neighbours in `tests/test_isolation.py`.

## What we found

- **Each run gets a private folder in `/tmp` named after its run number** (`steerhouse-run-1-<random>`). In tests,
  run numbers restart at 1 for every test, so two test sessions on one machine create folders with the same
  start. `test_run_cleans_up_private_data_dir` checks that no folder starting `steerhouse-run-<id>-` is left
  once its run ends, so it fails whenever another session has a run with the same number going at that moment.
- **Other worker tests use the same pattern, one of them worse.** `test_a_killed_worker_process_is_reaped_as_lost`
  (`tests/test_worker.py`) cleans up after a worker it killed by stopping every process whose command line
  contains `/tmp/steerhouse-run-<id>-`, so it can stop another test session's run with the same number.
  `test_nothing_of_a_stopped_run_outlives_it` checks that no process with `steerhouse-run-<id>-` in its command
  line is left, and the worker-stop test's failure clean-up waits for the same, so another session's run can make
  them fail or wait.
- **The leftover folder comes from tests that don't put the environment back.** Preparing a run sets
  environment variables that point into its folder (`ANSIBLE_HOME`, the SSH socket folder, the artifacts folder,
  and some others depending on the run). `test_prepare_forces_json_results` (prefix `steerhouse-run-9-`) deletes
  its folder at the end but leaves those variables pointing at it, so later Ansible commands started by other
  tests in the same session (for example building a Galaxy collection) inherit them and create
  `<folder>/ansible/tmp` again. The other preparing tests in `tests/test_isolation.py` and the host-key tests put
  back only some of them (the artifacts folder is left set by all of them). The host-key tests already use a
  prefix unique to the test process.

## What we'll change

Test code only; nothing in the app changes.

1. **The clean-up test checks its own run's folder.** Its playbook writes down the folder it runs in (Steerhouse
   tells every playbook where its artifacts folder is, inside the run's folder), and the test checks that exact
   folder is gone, instead of looking for any folder with the run's number. It fails if nothing was written down,
   so it can't pass without checking. *Checked by (one-off checks during the review, not kept in the tests):* the
   test fails when the worker's clean-up of the folder is disabled for a moment, and passes while another folder
   named like its run's (`/tmp/steerhouse-run-1-<something>`) exists, where it fails today.
2. **The worker tests that look for a run's leftover processes look only for their own run's.** The
   killed-worker test, `test_nothing_of_a_stopped_run_outlives_it` and the worker-stop test's failure clean-up
   learn their run's exact folder the same way, and look for or stop only processes using that folder. The
   killed-worker test's run gets a longer pause, so it is still running when the folder is read and the worker is
   killed. *Checked by (one-off):* a stand-in process whose command line holds another
   `/tmp/steerhouse-run-<same number>-` folder survives these tests, where today the killed-worker test stops it.
3. **The run-preparation tests put the environment back and use their own prefix.** One shared test helper puts
   back every environment variable preparing a run can set (removing those that weren't set before), and the
   preparing tests in `tests/test_isolation.py` and the host-key tests use it, with a prefix unique to the test
   process. *Checked by:* a test that the environment is unchanged after preparing a run through the helper; and
   (one-off) a full test session on an otherwise quiet machine leaving no new `/tmp/steerhouse-run-*` folder
   behind (listed before and after).
4. **Notes:** the two roadmap items, the list of completed jobs and the decisions log. No changelog entry
   (nothing a user sees changes).

## Who's on it

Engineer, QA, Security Officer, independent code review, plan review and plain-English review. No separate
research step: the causes above were found while planning.

## Risks

- Finding the run's folder relies on Steerhouse telling the playbook where its artifacts folder is; if that
  changes, the tests fail and show it (they don't pass silently).

## Out of scope

- Changing how the app names run folders (for example adding something random before the run number): real
  servers have unique run numbers, so only tests share them.
- The 15 leftover folders already in this machine's `/tmp` from earlier test sessions (outside the repo).
