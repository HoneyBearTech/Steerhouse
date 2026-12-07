# Plan: names and other text too long to store (text-length-limits)

## What Sean asked for

"continue roadmap" - the next open item in `docs/roadmap.md` (Security and operations): "A playbook name over
255 characters makes saving fail with a server error; on update the new content is written before the rename
fails, so a failed save can still change the file. Checking the name before writing would fix both."

## What we found

- The same server error (500) happens wherever the API stores text in a database column with a length limit
  and the request doesn't check that length first. Most request forms already check (projects, users, API keys,
  git sources, run templates, notification channels, inventory sources, host keys). The ones that don't are:
  - playbook name (255 characters), on create and update;
  - inventory name (255) and description (500), on create and update;
  - credential name (150) and description (500), on create;
  - vault password name (150) and description (500), on create;
  - a run's host limit (500), when a run is started directly (saved templates already check it);
  - an inventory source's plugin name (200), read from its config;
  - a passkey's ID (1,400), which comes from the browser when a passkey is added: the sign-in library doesn't
    limit its length, so a made-up passkey inside the request's 64 KiB limit could be longer.
- Updating a playbook writes the new content to disk before the database saves the new name, so a too-long name
  gives a 500 and still changes the playbook. Creating a credential of the "SSH certificate" kind has the secret
  store sign a test certificate before the save, so a too-long name leaves a test certificate issued for nothing.
  Checking lengths in the request form, before any of this runs, fixes both.
- The web pages show a field error from the API badly: the API answers a form error with a list (field and
  message), and the pages print that list as "[object Object]". This already happens today, for example with a
  project name over 150 characters.
- Both sides count characters the same way (Python and the database count each Unicode character once), so a
  check of the length is exact.

## What we'll change

1. **Length checks in the request forms.** Each field listed above gets the same check the other forms use: at
   most its column's length (and, for names, at least one character), refused with a 422 naming the field
   before anything is written. The plugin name in an inventory source's config gets a 200-character bound and is
   refused with the existing "config" reason (400). A passkey whose ID is longer than the WebAuthn standard
   allows (1,023 bytes, which always fits the column) is refused with the existing "the passkey couldn't be
   checked" reason (400). Names keep accepting what they accept today apart from the empty name: a name of only
   spaces stays allowed, as for projects. Checked by tests for each field: the longest allowed value saves (also
   with characters outside the basic range, such as emoji), one more character is refused, and the stored row is
   unchanged.
2. **A playbook update changes nothing when it fails.** Besides the check in step 1, the update works in this
   order: check the new content (as today), note the old name for the audit log, hand the name change to the
   database (without committing), then write the file, then commit. So any database refusal of the name also
   leaves the file as it was. Checked by a test that a refused update leaves both the name and the content as
   they were.
3. **A test that keeps forms and columns in step.** One test lists every request field that is stored in a
   length-limited column and checks that its limit is no more than the column's (some are deliberately lower,
   such as user names: 64 of 150). Fields checked another way are listed with that check: group and host names
   (their own 255-character check), email addresses (the email checker's 254), the plugin name and the passkey
   ID (their checks in step 1), and fields that only take a fixed set of short values. Every length-limited
   column must be in the list or marked as set only by the server, never from a request. A new column or form
   field without a matching limit then fails the test.
4. **Readable field errors on the web pages.** The shared error handling in `frontend/src/lib/api.ts` turns the
   API's list of field errors into plain text, so every page that shows an error shows it readably: each error
   reads "field: message" (for example "name: String should have at most 255 characters"), or just the message
   when it is about the whole form, without the "Value error, " prefix; several errors are joined in one line;
   anything of an unexpected shape falls back to the general status text. Answers whose detail is plain text
   read as before. The name and description boxes for playbooks, inventories, groups, hosts, projects,
   credentials and vault passwords, and the run's host limit, stop accepting characters at the column's limit.
   (A playbook name taken from an uploaded file's name isn't typed, so it relies on the readable error.) Checked
   by frontend tests.
5. **Docs.** `CHANGELOG.md` (Unreleased), the API description in `docs/api/openapi.json` (regenerated), and a
   short line with the limits in the user-guide pages that describe these fields (`playbooks.md`,
   `inventories.md`, `credentials-and-secrets.md`, `runs.md`). The job notes (`docs/roadmap.md`,
   `docs/pass-map.md`, `docs/decisions-log.md`) are updated at the end.

## Who's on it

Engineer; QA; Security Officer; a second security review (the change touches the credential and vault password
forms and the passkey check); an independent review; plan review before approval; a plain-English review of the final report.

## Risks

- A request with a too-long value now gets a 422 instead of a 500. It could never succeed before, so no working
  script breaks. An empty name, which some of these forms accepted, is now refused (a name of only spaces is
  still accepted, as for projects).
- Changing the shared error handling touches every page's error messages; the change only affects answers whose
  detail is a list, and string messages read as before.

## Out of scope

- Text holding a NUL character or half of a two-part Unicode character (JSON allows `"\u0000"` and `"\ud800"`;
  neither is real text) still gives a server
  error in many fields, because the database can't store either. A length check doesn't help; it goes on the
  roadmap as its own job (with the existing item about checking an unsaved playbook).
- A worker id of about 180 characters or more makes the worker's alert key longer than its 200-character
  column. Real worker ids are short and only a registered worker can send one; roadmap.
- A single sign-on subject over 255 characters (the standard caps it at 255); roadmap.
- Size limits for host vars, private keys and vault passwords, which are not length-limited columns: roadmap if
  a later look finds them unbounded beyond the web server's 2 MiB.
- A catch-all that turns any too-long database value into a 422: it can't name the field, and the test in step
  3 catches a missed field instead.
