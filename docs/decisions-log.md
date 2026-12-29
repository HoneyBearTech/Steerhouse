# Decisions log

Maintenance decisions, why they were made, and what was considered instead.

## 2026-11-20 - Renovate replaces Dependabot (renovate-migrate, #59)

**Decision.** Renovate (`renovate.json`) now proposes all dependency updates. `.github/dependabot.yml` is
removed in the same change, so the repository always has an update tool (the OpenSSF Scorecard
Dependency-Update-Tool check keeps passing). Dependabot security updates were turned off in the repository
settings; Dependabot alerts stay on, and Renovate reads them to open security-fix pull requests.

**Automatic merging.** Patch and minor updates of Python packages, npm packages and GitHub Actions merge by
themselves (GitHub auto-merge, squash). This mirrors what `dependabot-auto-merge.yml` did, with an added
3-day minimum release age. Container images (including digests), major versions and the uv group always wait
for the maintainer. Security fixes skip the age wait and the weekly schedule. The `main` ruleset requires
nine checks (backend, frontend, both CodeQL analyses, both image builds, DCO, dependency review, layout) with
no bypass actors, so an automatic merge can't land before they pass.

**Why.** The owner wanted one update tool. Renovate was already installed for the repository but switched
off, for lack of a config file. The earlier draft (#54) was reused as the starting point.

**Alternatives rejected.**
- A minimal config (recommended preset only): it would have dropped tracking of the images pinned in the
  workflows and the uv group.
- No automatic merging, as in the #54 draft: the owner asked for small safe updates to keep merging on their own.

**Left as is.** `.github/workflows/dependabot-auto-merge.yml` and two workflow comments that still name
Dependabot (`ci.yml` and `docker-build.yml`) are unchanged, because workflow files are outside this job. The
workflow only acts on Dependabot's pull requests, so it no longer runs. The owner can remove them later.

**Review findings rejected.**
- "The uv version in `ci.yml` and `fuzz.yml` isn't tracked": wrong. Renovate's GitHub Actions manager reads
  the `version` input of `astral-sh/setup-uv`. It was missed only because local dry runs had no GitHub access.
- "Exclude the actions used by the publish workflow from automatic merging": not done. Dependabot merged
  these with no wait at all, the 3-day age is already stricter, and the required checks still apply.
- "Hold back security fixes, or stop them merging on their own": not done. Security fixes are meant to land
  quickly, and the required checks still gate them.
- "Add lock file maintenance": out of scope. Dependabot didn't do it either, and the audits in CI catch known
  vulnerabilities in indirect dependencies.

**Findings fixed during review.** The uv group's two entries now become eligible at the same time, so the
image and the workflow version are always proposed together. Service images in `ci.yml` no longer join the
GitHub Actions group, where they would have blocked its automatic merge. Two sentences in the docs were
corrected.

## 2026-11-20 - Fix the three vulnerable backend dependencies (fix-audit-deps, #60)

**Decision.** dnspython (2.8.0 to 2.9.2), filelock (4.0.12 to 4.2.12) and pyasn1 (0.6.4 to 0.6.5) were
updated in `backend/uv.lock` only, to the first versions that fix the vulnerabilities the dependency audit
reported. No other package moved.

**Why.** The backend check failed on `main` and on #59 because the audit found known vulnerabilities in these
three indirect dependencies. Fixing them in their own small pull request kept the Renovate change separate
and let both pass their checks.

**Alternatives rejected.**
- Refreshing the whole lock file: it would have moved many unrelated packages at once.
- Waiting for Renovate's first run to propose the fixes: #59 couldn't pass its required checks until then.

**Note.** The lock file's format number went from 3 to 5; the uv versions used in CI and in the backend
image both read it. Review findings rejected: none.

## 2026-11-20: Renovate merges its own pull requests

Job `renovate-automerge` (#61).

**Decision.** Renovate merges its pull requests itself once every check passes,
majors included; new versions wait 3 days, security fixes and image rebuilds
don't, on the model homelab-atlas already uses. Kept manual: the uv group stays
manual. `platformAutomerge` is true; replaces the earlier minor/patch-only rule.

**Why.** The owner asked for every repo with Renovate to merge its updates
automatically (2026-11-20) and chose this model, majors included, over keeping
majors manual.

**Not done.** Repository settings and branch rules (owner only) and workflows
are unchanged. A group merges automatically only when every update in it may, so
each manual exception gets its own pull request.

**Review findings.** Fixed: stale docs that still promised a manual review or
named Dependabot, and (where it applied) exceptions that sat inside the update
group. None declined.

## 2026-11-27 - Status check of the open roadmap items (roadmap-open-items)

**Decision.** The roadmap's five open items stay as they are. A status report records what exists, what is
left and a suggested order: further inventory plugins and alert services first (when asked for), then denser
tables, editor completion, real-provider sign-in checks, and the firewall helper last.

**Why.** The firewall helper is the largest and riskiest change: it moves the boundary that keeps runs away
from the API, changes the compose files and the upgrade steps, and needs a CI workflow update that only the
owner makes. The other items are smaller and independent of it.

**Alternatives rejected.** Starting with the firewall helper for its security value: it would hold up
smaller work and needs an owner-made workflow change first.

**Review findings.** None declined.

## 2026-11-27 - The repo's guidelines file (guidelines-file)

**Decision.** Add the repo's guidelines file at the root, under the same file name the other HoneyBearTech
repositories use. It names the 9 required checks, the commands CI runs and the house rules, and links to
the editor instruction files under `.github/` for coding detail instead of copying them.

**Why.** The team reads a repository's merge rules and required checks from this file; Steerhouse had none.

**Merging.** The file records how merging works today: Renovate merges its own pull requests once every
required check passes, except the uv group; the owner merges everything else, including the team's pull
requests. It grants no new permission to merge.

**Alternatives rejected.** Copying the editor instruction files into it (two copies would drift apart).

**Review findings.** None declined; the security review and the audit found nothing to fix. Noticed and
left for later, outside this change: `CONTRIBUTING.md` still says Node.js 24 while CI and the frontend image
use Node 26; a comment in `ci.yml` still calls the layout check optional, though it is required (workflow
files are changed only by the owner).

## 2026-11-27 - Node.js 26 in the contributor guide (contributing-node-26)

**Decision.** Fix the first of the two follow-ups found in #69: `CONTRIBUTING.md` now names Node.js 26,
the version CI and the frontend image use. The second follow-up, the `ci.yml` comment that still calls the
layout check optional, is left to the owner, because workflow files are changed only by the owner.

**Alternatives rejected.** Fixing both in one pull request: the workflow comment is the owner's to change.

**Review findings.** None; the security review and the audit found nothing to fix.

## 2026-11-28 - Denser tables and wider list pages (denser-tables)

**Decision.** "Denser" means both: list pages use more of a wide screen, and a Comfortable / Compact
choice tightens spacing. Only the pages that show long lists widen (`/runs`, `/runs/:id`,
`/inventories/:id`, `/inventories/:id/graph`, `/audit`), from 1,536px up, to 90rem; the header always uses
that width at that size so it never moves between pages. The frame picks the width from the address, so
nothing jumps after a page loads. Compact is a data attribute on the page, set before it draws by the
existing theme script, and read by one CSS variant; Comfortable stays the default.

**Why.** Most long lists are rows and cards, not the shared table component, so a table-only setting
would have changed almost nothing. Forms and settings read badly when stretched, so they keep their width.

**Alternatives rejected.** Widening every page (stretches forms); widening only the run page's host tab
(the page would change width when switching tabs); a 96rem cap (no margin left at 1,536px); a header that
follows each page's width (the menu would jump); loading long lists in parts (needs a server change for
the runs list; its own job if lists get slow); a virtual-list library (a new dependency for no measured
problem).

**Review findings.** Plan review: which pages widen, the header jump, the inventory page's own Hosts card,
the run grid's status buttons under 24px, empty audit test data and the before-paint script's placement -
all folded into the plan. Audit: Compact was not checked for sideways scrolling on every page - fixed.
QA: unit tests missing for some Compact lists - added. Declined: a unit test for the theme script failing
to read storage (that script has no unit tests; the browser checks confirm it applies the choice).

## 2026-11-29 - Show the SSH keys a run will install (ssh-key-preview)

**Decision.** The run form gets a "Show SSH keys" button; nothing is fetched until it is pressed. The
server reads the chosen playbook as a run would, finds its `authorized_key` tasks, fills in `key:` from
the extra vars typed on the form and the playbook's own vars, and fetches the key pages itself, returning
only the keys it can parse. Only public `https` addresses on port 443 are fetched, with no allowlist for
private hosts. Templates are filled in with Jinja's sandbox narrowed further (no globals, calls,
statements or lookups, a few text filters, size and work budgets); anything that can't be filled in
safely, or that a run could set differently (facts, included files, inventory variables), is reported
instead of guessed. Values masked on the form come back as hidden.

**Why.** Anyone who may start runs can press the button, a wider group than the project admins who choose
webhook and git destinations, so the fetch is narrower than those: no private hosts, coarse error reasons,
a wall-clock limit from the name lookup on, uncompressed pages only, a fresh connection per redirect, and
caps on previews at once and per person. Reading only the playbook file keeps the preview exact where it
answers and honest where it can't.

**Alternatives rejected.** Guessing GitHub user names from any extra-var value (false matches, and it
misses URLs built in the playbook); fetching automatically as the form changes (constant outside requests
and throttling); fetching in a worker slot behind the egress filter (a new job type for an advisory
preview); checking keys at run start (a preview must never block or fail a run); reusing
`GIT_ALLOWED_PRIVATE_HOSTS` for self-hosted servers (it would let operators probe allowlisted private
networks; can come later with its own setting); Ansible's own templating (its lookups would run on the
API server).

**Review findings.** Plan review: read git-synced playbooks the way runs do, a shared fetch helper outside
notifications, the safe YAML reader, masked values, loops and task vars, quoted options in key lines,
clearing stale results, and the permission and throttle tests - all folded into the plan. Code reviews
(two security reviews, the independent review, QA, code scanning), fixed in two rounds: compressed pages
expanding past the size cap, time limits not covering name lookups and slow headers, no cap on previews at
once (then one person holding both places), tuple and bytes products, exponential alias and merge-key
expansion, repeated plays bypassing the work budget, connection reuse across redirect hosts, error reasons
that told unresolvable names from private ones, malformed URLs giving server errors, `default()` not
working on unknown names, lists and mappings filled into key URLs, audit hosts missing redirect hops, the
IPv6 Host header, a slow regular expression, and missing filter tests. Declined: fetching only URLs the
playbook uses (the plan checks `.keys` URLs written in the extra vars too; documented); recognising
upper-case `HTTPS://` in `key:` (Ansible's own check is lower-case). **Left open at final approval:** a
task's or block's own vars are still trusted when an included file earlier in the same play could change
them with `set_fact`, so the preview can show the wrong keys in that case. **Found, not caused by this
job:** other places that read playbook and vars YAML expand merge keys in full (roadmap item added).

## 2026-11-29 - Limit what YAML merge keys copy, and refuse instead of skip (yaml-merge-bound, #75)

**Decision.** Every place that reads YAML uses one loader that counts what `<<` merges would copy, before
copying, and refuses past 100,000 entries per document (the SSH key preview keeps 10,000). A mapping that
merges itself is refused the same way. Ordinary files load exactly as before, and bad merge values give the
YAML library's own errors. When preparing a run or check, a refused file - or a variable file too large to
scan for secrets - stops it with a fixed reason naming the file, never its contents, and before an SSH
certificate is issued.

**Why.** A small file of merges of merges can keep the API process busy for minutes. Skipping a file that
can't be read would leave its secrets unhidden in run output whenever Ansible can still read it, so the safe
choice is to stop. YAML that neither can read still counts as empty, as before, and git sync skips a refused
file with a warning so one bad file doesn't block the rest of a repository.

**Alternatives rejected.** A smaller limit (it could refuse real files where hundreds of hosts share the same
defaults); a time limit on parsing (needs threads or signals in the API process and is not
deterministic); a size limit alone (a 2 KB file is enough for the attack); collecting every value of a
decrypted whole-file vault playbook as a secret (it would have changed what run output hides, outside this
job).

**Review findings.** Plan review: the preview loader's crash on a self-merging file, the playbook only read
when a vault password is set, the certificate issued before secret collection, file names for the reasons,
the check message wording and the tests to update - all folded into the plan. Code reviews (two security
reviews, the independent review, QA), fixed in two rounds: whole-file vault playbooks not read with the
limit, variable files over the scan limits skipped silently, loader state kept across documents, different
errors for bad merge values, deeply nested files causing server errors in five readers, and docs promising
"milliseconds". The test that a run's temporary folder is removed failed once while another job's tests
shared the machine; it passes alone and in CI. **Third round, asked for by the owner at final approval:** a long merge chain
read from deep inside the server could exhaust the stack while being checked, so secret collection treated
the file as empty (today's code did the same). The merge walk no longer uses the stack, and a file still too
deeply nested to read or look through now stops the run or check instead of counting as empty. **Found, not caused by this job:**
symlinked variable files aren't checked for secrets; parse time still grows with file size.

## 2026-11-29 - Release 0.12.0 (release-0-12-0, #76)

**Decision.** The next release is 0.12.0, a minor version: it adds features (the SSH key preview, wider list
pages and a Compact density) and security fixes (the YAML merge limit, dependency updates). It is prepared
the same way as 0.11.0 (#23), in one pull request; the maintainer then pushes the signed tag, which starts
the release workflow.

**Why.** Three finished roadmap items and several security fixes had waited since 0.11.0 (October 2026).
The changelog gets an Upgrading note because runs and checks of some repositories can now stop where they
ran before, which people upgrading should know.

**Alternatives rejected.** A patch version (0.11.1): new features call for a minor version under Semantic
Versioning. Adding per-version notes to `docs/upgrading.md`: it has none for earlier versions and points to
the changelog.

**Review findings.** Two security reviews clear. The independent review found the changelog missed a merged
security update (wcmatch 11.2 with bracex 3.2.4, #66); added. No findings rejected.

## 2026-11-30 - Read vars files behind symlinks for secrets (symlink-vars-secrets, #77)

**Decision.** Secret collection follows symlinks inside the stored copy of a commit, on the tree as the
worker unpacks it: tarfile's `data` filter tidies link targets, so the model does the same. Every file under a
vars path that some chain of links leads to is read once, named by its real path in the stored copy (the
file to change), and counts toward the existing limits. Roles' `vars` and `defaults` are read in a `roles/`
folder anywhere, not only the top-level one. Links to nothing and true loops are skipped (there is nothing to read). A link out of the
repository, a hardlink, device or pipe, or an entry git archive never writes stops the run or check, with
the reason naming the path (escaped), before any SSH certificate.

**Why.** The worker unpacks the links and Ansible follows them, so skipping them left their secrets visible in
run output. Reading a file Ansible can't open only hides a few extra values; missing one it can open shows a
secret. So any doubt is resolved by reading more.

**Changed from the approved plan.** The plan skipped paths needing more than 40 links (Linux's limit). The
independent review showed Ansible opens a role's folder by its real path first, so it reads through a chain of
40 links that started inside a linked role; a real playbook printed the value. Chains of any length are now
followed.

**Alternatives rejected.** Refusing every vars symlink (simple, but it would stop ordinary repositories that
share vars through links); copying link targets into the stored copy at sync time (changes what runs get and
doesn't cover copies already stored); calling the `data` filter itself for the model (it resolves paths on disk
and took 9 s on a deep tree); refusing, at preparation, the loop shapes the worker refuses (no leak; such a run
already fails in the worker; on the roadmap).

**Review findings.** Plan review: refusals swallowed into "could not prepare the job", the wrong description
of the git inventory reader, the 40-link count and diamonds of links, the security doc paragraph, an Upgrading
note and more tests - all folded into the plan. Code reviews, fixed in two rounds: the unpacking rewrites link
targets (an empty target became the folder itself, and its files were missed); deep folder trees and long link
chains took 9-12 s; hardlinks, devices and pipes skipped instead of refused; control characters in shown paths;
the 40-link skip inside a linked role. **Kept as is:** preparation doesn't refuse a link into a loop of file
links, which the worker's unpacking refuses (documented). **Third round, at the owner's request** (after the review that followed the
two planned rounds): a repository of thousands of folders chained through links made collection build ever
longer path names (about 8 seconds for 8,000 folders, newly reachable once chains of any length were
followed). Files are now named by their real path, which the stored copy bounds (0.26 s), rather than capping
the names; folders only implied by deeper names no longer get a stored path, and a folder's entries are
walked in the stored order instead of being sorted, so the cost stays in proportion to the stored copy. Roles
in a `roles/` folder beside a playbook weren't read for secrets (so before this job too); a `roles/` folder
anywhere now counts. The vars-path pattern now matches names with line breaks, as the walk does. Its re-review
approved. **Still open:** roles in folders named by `roles_path` in `ansible.cfg` (on the roadmap). **Found,
not caused by this job:** git inventory sources don't follow links to their `group_vars` / `host_vars`.

## 2026-11-30 - Read every vars and defaults folder for secrets (roles-path-secrets, #80)

**Decision.** Secret collection reads every file below any folder named `group_vars`, `host_vars`, `vars` or
`defaults`, anywhere in the stored copy and through links, instead of only roles in a `roles/` folder. That
covers every place Ansible finds a role (a folder `roles_path` names, beside the playbook, by path, beside a
role that depends on it; roles in a collection kept in the repository sit in a `roles/` folder and were already
read) without reading `ansible.cfg`, and the code is simpler. Measured before the review rounds, the wider rule
stopped nothing on large real sets of roles (every installed Ansible collection, community.general, debops); the
largest came to about 3.6 MiB of vars files, under the 4 MiB limit. The folder walk is the rule; the old path pattern lives on only in the tests, as the check the walk
is compared with.

**Which files are skipped.** Only a file holding a NUL byte in the part read, unless it starts with
`$ANSIBLE_VAULT`: no YAML or JSON reader accepts a NUL, which real runs confirmed in 30 places in `.yml`,
`.json` and extensionless files, but Ansible ignores the end of a vault's first line, so a NUL there doesn't
stop it. Every other file is text whatever its encoding: Ansible reads a file that isn't UTF-8 too (a
duplicate JSON key can drop the bad bytes), so it is read, counted and refused over the limits like any other.
Each byte that isn't UTF-8 becomes its own private-use character (U+10DC80 to U+10DCFF), so keys that differ
for Ansible stay different; a file that also holds those characters is refused. A whole-file vault's decrypted
content is read the same way. Secrets are also hidden with each run of such bytes, or each byte, shown as `?`,
which is how Ansible prints them when its strict UTF-8 check is off.

**Changed from the approved plan.** The plan skipped every file that isn't UTF-8, as Ansible can't read it.
The independent review showed Ansible does: a large JSON defaults file with one bad byte in a dropped
duplicate key loaded, and a real run printed its token. Small files of that kind leaked before this job too.
The NUL rule replaced it.

**Alternatives rejected.** Parsing `ansible.cfg`'s `roles_path` (misses roles beside a playbook, by path or in
collections, and has to follow Ansible's config rules); detecting role-shaped folders (more code, same misses);
replacing bad bytes with U+FFFD (merged distinct keys: a real run with the strict UTF-8 check off printed a
token); escaping them as Ansible does (the YAML reader refuses lone surrogates, so the file would count as
empty).

**Review findings.** Plan review: two existing tests the rule changes, the README and roadmap lines, the
changelog's Unreleased entry to fold into, all four limits in the risks and the Upgrading note, a test of a
role beside the role that depends on it and of a check, stale docstrings - all folded into the plan. Code
reviews, fixed in two rounds: the non-UTF-8 skip leak above; run tests from #77 that printed the secret under
its own name, which the key-name rule hides anyway, so they couldn't fail (now a neutral message, each shown to
fail with collection switched off); the path rule kept in two places; a whole-file vault with a NUL in its
first line skipped; distinct bad bytes merged into one character; a whole-file vault whose content isn't UTF-8
not collected (also before this job). No findings rejected. **Still open, found and not caused by this job**
(on the roadmap): a JSON vars file YAML refuses, such as one indented with tabs; a whole-file vault whose first
line has unusual extra fields; an inline vault value whose content isn't UTF-8; a run that hangs when its
output isn't UTF-8 with the strict check off.

## 2026-12-01 - Read files for secrets as Ansible does, JSON and YAML (json-vars-secrets, #81)

**Decision.** Secret collection reads each playbook, vars file and whole-file vault's content both as JSON
(Ansible's own reader goes first with JSON, with its `__ansible_vault` and `__ansible_unsafe` forms) and as
YAML with libyaml's parser, which Ansible uses, keeping the 100,000-entry merge limit. When both readings
succeed, the secrets of both are hidden. A file counts as empty only when neither reading works, so it can't
count as empty when Ansible reads it. A refusal by either reading (merge limit, nesting) stops the run or check.
YAML files with Ansible's tags (`!vault`, `!vault-encrypted`, `!unsafe`, `!!python/dict`, `!!python/unicode`)
are read too; before, they counted as empty.

**Why both readings.** The approved plan read JSON first and fell back to YAML, as Ansible does. The independent
review showed Ansible doesn't always take the JSON reading: its JSON reader can give up a few hundred levels deep
(then a value such as `12345678901234567890e5` is read as text, not a number), and refuses a lone surrogate
escape (then, on a machine without libyaml, it reads the whole mapping as YAML while the JSON form kept one
value). A playbook can also read a file with `lookup('file') | from_json`, which keeps entries Ansible's vars
reading drops beside its forms. Taking both readings hides a few more values; that is safe.

**Depth.** JSON nested more than 400 levels (lists and mappings one inside another) stops the run, as YAML deeper
than about 490 levels already did. A JSON file between about 340 and 400 levels may be refused when the call
stack is already deep; that fails closed.

**Cost** (`collect_secrets`, median of 5, before and after): one 256 KiB YAML file 1.35 s to 0.32 s; 16 such
files (4 MiB) 22.5 s to 5.8 s; a 1 MiB playbook 4.3 s to 1.0 s; 16 × 256 KiB valid tab-indented JSON 0.04 s to
4.9 s (before, it counted as empty: the leak).

**Alternatives rejected.** JSON first with YAML only as a fallback (the review's two leaks above); copying
Ansible's strict UTF-8 check for JSON (a repository's `ansible.cfg` can turn it off, and both readings make it
unneeded); letting libyaml compose the nodes (no depth limit: a file 100,000 levels deep crashed the process).

**Review findings.** Plan review: read with libyaml, as Ansible does, not only JSON first; a byte-order mark;
escaped emoji; measure the cost - all folded into the plan. Code reviews, fixed in one round: the deep-JSON and
no-libyaml leaks above, and entries dropped beside Ansible's JSON forms; QA asked for exact depth wording and a
recorded measurement (above). Deferred: a bad date or a 4,300-digit number stops the run with a general error
instead of naming the file (fails closed; on the roadmap). Rejected: `.nan` mapping keys collapsing to one entry
(existing, and only someone who can already change the repository's playbooks could use it); a file merging
itself is refused although Ansible reads it (existing; it stops the run, never counts as empty).

## 2026-12-01 - Decrypt vaulted values for secrets as Ansible does (vault-secrets-like-ansible, #85)

**Decision.** Secret collection decrypts each vaulted value as Ansible receives it: first the exact text, as
Ansible reads it (ASCII only, lines split on line breaks of bytes only, header fields past the fourth ignored),
then, only when that fails and the tidied text the vault page uses is a different envelope, the tidied text.
Extra vars and host vars, which runs hand Ansible tidied, try both forms and keep every result. A file is a
whole-file vault only when it starts with `$ANSIBLE_VAULT` exactly (Ansible's own check). Decrypted content is
read like a file, each byte that isn't UTF-8 kept as a character of its own; content that also holds those
characters stops the run, naming where the value was found. Vaulted values inside a decrypted whole-file vault
(vars files and a vault playbook), used as mapping keys, in sets, or in ordered pairs, are decrypted too. Each
distinct vaulted value is decrypted once. Everything the worker sends to the API turns lone surrogates (how
Ansible keeps such bytes in a task's result) into `?`, as Ansible prints them, so the run is always reported.
A run whose artifact names aren't UTF-8 keeps no artifacts, as when over a limit.

**Why.** Decrypting less than Ansible shows a secret; decrypting more only hides a few extra values. Keeping the
tidied form as a second try keeps every value that was hidden before. A run that never finishes is a bug even
when nothing leaks.

**Cost.** One password check is about 17 ms. A 256 KiB vars file of about 600 vaulted values that don't decrypt
takes 10 to 11 seconds, as before; about 22 seconds when each value's first line is made so that both forms
reach a check. A limit on checks is on the roadmap.

**Alternatives rejected.** Decrypting only the exact text (values that were hidden before could show); renaming
artifact names that aren't UTF-8 in the listing (it would no longer match the archive); a check budget in this
job (a new refusal users would meet; it has its own roadmap item).

**Review findings.** Plan review: a file with a space before `$ANSIBLE_VAULT` was treated as a vault though
Ansible reads it as YAML; Ansible prints such bytes as `?`; the task's result keeps them as lone surrogates, so
the stuck run had to be fixed here; refusals name their source; measure the cost - all folded into the plan.
Code reviews, fixed in one round: vaulted values inside a whole-file vault weren't decrypted (found by two
reviews); vaulted keys, sets and pairs; both forms for extra vars and host vars; decrypting each value once;
the first measurement was a cached result (0.17 ms per check, really about 17 ms); every worker request, not
only run events, made sendable, including a run with an artifact name that isn't UTF-8. A wording fix: a
whole-file vault is decrypted once for each file. Deferred: a limit on password checks (roadmap). Not changed:
a vault-like file starting with a blank line, a byte-order mark or a tab, which Ansible reads the same way.

## 2026-12-02 - Keep PyYAML at 6.0.3 (hold-pyyaml-6-0-3)

**Decision.** PyYAML stays at 6.0.3: `backend/pyproject.toml` excludes 6.0.4 (`pyyaml>=6.0,!=6.0.4`) and a
Renovate rule never proposes it, so the weekly backend group (#79) goes ahead without it. A new test reads one
file with merge lists through the bounded loader, its libyaml form, plain PyYAML and Ansible's own reader, and
checks the YAML merge rule: in `<<: [*a, *b]` the earlier mapping wins, and the mapping's own keys win over
merged ones. Any later PyYAML has to pass it.

**Why.** PyYAML 6.0.4 stops merge keys from copying the same entries again and again (the slow files our merge
limit refuses). It does so by skipping a merged key whose string object it has already seen, and keeps later
ones that are equal but separate objects. Python shares one-character strings, so `a` still follows the rule,
but for keys like `name` or `become_user` the last mapping in the list now wins. Ansible reads playbooks and
vars with PyYAML, so a playbook with `<<: [*defaults, *overrides]` would run with other values, without any
warning. Our earlier merge test compared our loader with PyYAML at the same version and used a one-character
key, so it could not see the change. The 25 merge-limit tests that fail on 6.0.4 fail only because those files
no longer get slow; the limit itself is still needed with 6.0.3.

**Alternatives rejected.** Taking 6.0.4 and rewriting the merge-limit tests: the change in precedence reaches
real hosts. Holding the whole Renovate group: the other 16 updates are unaffected. Holding PyYAML below 6.0.4
for good: a later version that keeps the merge rule should come through, and the test decides that.
## 2026-12-02 - Limit vault password checks before a run, and name files Ansible can't read (vault-check-limit, #86)

**Decision.** Secret collection counts every slow vault password check it makes, before the check starts: each
locked value tried (each form of it, when its two forms differ), whatever its salt; nothing for a text Ansible
wouldn't derive a key for (not a vault, a cipher it doesn't know, a broken envelope, or a vault id it skips with
`ANSIBLE_VAULT_ID_MATCH` on). Past `VAULT_CHECK_LIMIT` (default 300, bounds 1 to 1,500) the run stops before it
starts, with one run-wide reason naming the setting, before any SSH certificate. The server stops preparing a
run's or check's job after 30 seconds (checked before each file, each look through a file, each check and once
more at the end); the worker waits 40 seconds for the job's answer (connecting keeps 15) and never asks again
once the request was sent; both end with "the job took too long to prepare". The run's and check's lease is
renewed when the job is handed out. Ansible's kept keys are dropped after each collection, whatever the
outcome. A file whose YAML holds a value Ansible's reader can't convert (a bad date, a decimal number over 4,300
digits) stops the run or check naming the file; so does a hex, octal or binary number too long to turn into
text where Steerhouse has to hide it (Ansible reads those).

**Why.** Before, a crafted repository (or a large real one) could make preparing a job take longer than the
worker waited; the job is handed out once, so the run ended later as "worker lost", hiding the reason, while the
run's row stayed locked. A run that stops with a reason is safe; one that ends with a misleading reason is a bug.

**Measured** (a 16-core 2013 server CPU): one uncached check 17.4 ms; 300 checks 5.45 s; 1,500 checks 26 s; the
largest repository of locked values refused at 300 in 5.9 s; 4 MiB of YAML lists of small numbers takes about 29 s
to read with no checks at all, which the 30-second stop now ends with a reason.

**Alternatives rejected.** Counting once per salt (the memory that makes a repeated salt free is Ansible's own,
shared by every request and cleared by each collection, so a crafted repository could get checks for free);
moving collection out of the locked job request (a bigger redesign, on the roadmap); making a huge hex number
refused the same way in plain vars files and whole-file vaults (either more plain files refused or less hidden in
vaults; documented instead).

**Review findings.** Plan review: count only checks really made, once per new salt and before the check; broken
envelopes free; one run-wide reason; the worker mustn't ask again for a spent job, and the lease must be renewed
on hand-out; drop the kept keys in a `finally`; catch the reader's other conversion errors and long non-decimal
numbers - all folded into the plan. Code reviews, round 1: counting per salt relied on shared memory (now per
value tried); no time bound on the server (the 30-second stop); vault ids Ansible skips were counted; a test
didn't prove the 40-second wait; connecting also waited 40 seconds; every error while looking through a file
became a refusal; docs said Ansible refuses long hex, octal and binary numbers too. Round 2: a collection whose
last step passed 30 seconds still succeeded (now checked once more at the end); docs said a whole-file vault is
decrypted once for each file (it is once per text) and gave `25:00:00` as a bad time (Ansible reads it as a
number). Not changed: a job finished just after the worker gave up still signs its certificate, but no playbook
starts and the key is never delivered, and the run ends failed; the 1,500 upper bound fits the worker's wait
only on a machine as fast as the one measured (documented). Two timing-sensitive worker tests fail on `main`
under load too (roadmap).

## 2026-12-02 - Depend on FastAPI without its `standard` extra (drop-fastapi-standard)

**Decision.** `backend/pyproject.toml` depends on `fastapi` itself plus the parts of `fastapi[standard]` the app
uses, each with a comment saying where: `fastapi-cli` (`fastapi run` and `fastapi dev` in the Dockerfile),
`uvicorn[standard]` (`app.main` embeds it; uvloop, httptools, websockets), `email-validator` (pydantic
`EmailStr`) and `jinja2` (`app.ssh_key_preview`). `httpx` and `pydantic-settings` were already direct
dependencies. Eight packages leave the lockfile and none change: `fastapi-cloud-cli` with `sentry-sdk`,
`rignore`, `fastar`, `agent-detector` and `detect-installer`, plus `python-multipart` and
`pydantic-extra-types`.

**Why.** FastAPI 0.165 (Renovate group #79) adds the OpenTelemetry SDK and OTLP exporter to `standard`, which
brings `protobuf`, whose licence (`BSD-3-Clause AND LicenseRef-scancode-protobuf`) fails Dependency review.
Its exporter only sends data when `FASTAPI_OTEL_AUTO_CONFIGURE=true` is set, but this app runs Ansible against
real hosts, so code it never uses, and a cloud deploy tool with an error reporter, is better left out of the
image. With these requirements FastAPI 0.165 adds only `opentelemetry-api` (Apache-2.0).

**Alternatives rejected.** Allowing `pkg:pypi/protobuf` in the Dependency review settings: a one-line change,
but it keeps about 16 unused packages, including the exporter, in the runtime image. `standard-no-fastapi-cloud-cli`:
it still brings the OpenTelemetry SDK, exporter and protobuf.

**Watch.** A new FastAPI feature the app starts to use may need one of the dropped packages: form or file
parameters need `python-multipart` (FastAPI says so when the app starts).

## 2026-12-02 - Heartbeats don't wait while a job is prepared (heartbeat-during-prepare, #89)

**Decision.** A worker's heartbeat no longer waits for a run, check, refresh or scan row that another request
holds locked. A worker that sends `busy_answers` gets "busy" for such a row (still its own, not renewed this
time), and only when the row is still running under its claim; otherwise "gone", as before. The rest of the
heartbeat is renewed at once. A worker that doesn't send the flag (an older one) gets today's behaviour: the
heartbeat waits for the lock. The worker counts only "ok" and "cancel" as a check-in; "busy" and any answer it
doesn't know count as none. Every job hand-out (run, check, refresh, scan) and a refresh's combine job renew the
lease and say so with an `X-Lease-Renewed` header, and the worker counts that answer as a check-in from when it
sent the request, so its 45 seconds always end before the API's 60. A heartbeat never moves a lease earlier.

**Why.** While a job was prepared (up to 30 seconds), the heartbeat for that run waited on its locked row, and
the check-in for every other task on that worker waited with it; near 45 seconds the worker would stop them all
on its own. The safety rule is that a worker must stop a task before the API can give its hosts to another
worker, so "busy" must never count as renewed, and nothing may count from a moment later than the API's lease
began.

**Alternatives rejected.** Moving job preparation out of the locked request, as the roadmap suggested (a bigger
change to the request that hands out secrets and SSH certificates, while skipping the locked row removes the
same harm); counting a job's arrival as a check-in (the API's lease started earlier, so a slow answer could let
the worker run past it, and an older API never renewed a refresh's or scan's lease); sending "busy" to every
worker (an older worker treats any answer but "gone" as renewed).

**Review findings.** Plan review: refresh and scan hand-outs didn't renew the lease; an older worker would take
"busy" as renewed, so it needs a flag; "busy" only for a row still under that claim; the internal API description
and `docs/security.md` needed updating - all folded into the plan. Code reviews, round 1: counting the job's
arrival let a slow answer eat the lease's margin, and trusted an older API (now counted from the request's send
time, only with the header); a heartbeat that began before a hand-out committed could move the lease earlier
(now `GREATEST`); a refresh's combine step held the row without renewing (now renews and says so); the
older-worker test depended on a timer (now waits for the lock it waits on). Left as they are, on the roadmap:
the worker counts a new claim from the answer's arrival (as on `main`; the claim is a long wait for work, so its
send time can't be used); a preparation near the 30-second stop leaves the worker about 5 seconds of spare time
(the safe direction: an early stop, never a late one); the Cancel button still waits while a run is prepared.
Noted, not changed: a heartbeat now makes up to two small queries per item instead of one, only for the
worker's own claims.

## 2026-12-03 - A new task's count starts no later than its lease (worker-fence-timing, #90)

**Decision.** The claim's answer says how long the API waited for work before it made the claim
(`waited_seconds`), measured on the API's own clock from receiving the request to just before the claim attempt
that set the lease. The worker counts a new task's 45 seconds from when it sent the claim request plus that wait.
The API received the request no earlier than it was sent, and the lease's start is fixed inside that attempt's
transaction, after the measurement, so the count never starts later than the lease, however slow the answer. A
missing value (an older API), or one that isn't a number, is negative, or is longer than the whole request took on
the worker's clock, leaves the count at the answer's arrival, as before. The worker also sends a heartbeat at once
when a job, or a refresh's combine job, arrives.

**Why.** The worker's own stop must always come before the API can give a task's hosts to another worker. Counting
from the answer's arrival broke that if the answer was delayed by more than about 15 seconds and heartbeats then
failed. After a preparation near its 30-second limit, the next heartbeat could come up to 5 seconds after the job
arrived, so one failed heartbeat could stop the task needlessly.

**Alternatives rejected.** Counting from when the claim was sent (the claim is a long wait for work, up to 25
seconds, which would use most of the 45); the API sending the time left on the lease or a clock time (compares two
machines' clocks, or needs the answer's delivery time anyway); a separate heartbeat from the slot thread after a
hand-out (two heartbeats could then run at once; only the heartbeat thread sends them, woken early).

**Review findings.** Plan review: where exactly the API stops measuring; how the worker spots a wrong value;
including the refresh's combine job - all folded into the plan. Code reviews, round 1 (each found by two or more
reviewers): a valid JSON number too large for a float made the worker's check raise and lose a claim slot (now
the range check comes first and nothing can raise); a stop that came between the heartbeat's stop check and its
wake reset could be delayed by up to 5 seconds (now the reset comes first); the test of a claim that waits for work
depended on scheduling (now it queues work only once the claim is waiting). Rejected: a doubt that the heartbeat's
pace test catches a wake that is never reset (the change's own check showed six tests, the pace test among them,
fail when it isn't). Noted, not changed: the timing-sensitive cancel test failed once in each full run, as on
earlier branches, and passed each time on its own (on the roadmap); the test that stops a worker process while it
runs a playbook failed once in one check's run alongside other test runs, and passed every time after, on its
own and with every processor busy (nothing the change adds can slow its run down: its count starts at most
moments earlier, and it gets one extra check-in).

## 2026-12-03 - A cancel is written down while a run's job is prepared (cancel-during-prepare, #91)

**Decision.** Cancelling waits at most 2 seconds for the run's row lock. If it doesn't get it, it writes the
cancel down in a small table beside the run (`run_cancel_requests`, one row per run, removed with the run) and
answers then; the run shows as being cancelled from that moment. The permission and API-key checks still come
first. Whoever locks the run next applies the request and removes it, in the same transaction: the job hand-out
(when it starts, after preparing the job, and when the secret store is down), the next cancel, or the reaper on
its next pass (every 5 seconds). A queued run is cancelled; a running one is marked for its worker to stop, with
the request's own time and name, so the 90-second grace counts from the click. The hand-out now locks the run
with a lock that still keeps every change off the run but lets the request be written. Something else holding the
run (a queue claim, a reaper pass, an inventory refresh, a project delete) is short: the cancel tries again for
about 10 seconds in all, then answers "busy, try again" (503) and writes nothing.

**Why.** Preparing a job takes up to 30 seconds and holds the run's row the whole time, so the Cancel button hung.
The request must still reach the run without any path handing out a cancelled run or putting it back in the queue.

**Alternatives rejected.** Not locking the run while preparing (every other change, such as a completion, must
still wait for it); cancelling through the run's own row with a shorter preparation (the 30-second limit exists
for slow secret stores); a frontend-only fix (the request itself would still wait).

**Review findings.** Plan review: the test's second connection must hold the row the way the hand-out does; apply
the request also when the hand-out starts and when the secret store is down; keep the first click's time and name
when a later click gets the lock; the cases where the run is missing, finished or already being cancelled; one
message for a run cancelled before it started; the run list and the metric; the reaper's order and wake-ups; a
migration test - all folded into the plan. Code reviews, round 1: writing the cancel down could still wait,
without a limit, behind another short lock on the run (now each try is limited and the whole cancel to about 10
seconds); the run page read the run and its written-down cancel in two steps, so a cancel applied between them
briefly vanished (now one read). Round 2: the test of a second try depended on scheduling (now it releases the
run only once the second try is seen). Both security reviews were clear. Noted, not changed: a second click that
lands just as the hand-out applies the first can write a second audit entry (the run is cancelled once; the
reaper drops the extra request); a cancel written down just after the hand-out's last check lets that job go out,
and the worker is told to stop at its next check-in, as for a cancel that comes just after the hand-out. Two of
one check's early test runs failed because another check's run used the same test database by mistake; later
runs, alone and on a busy machine, passed.

## 2026-12-04 - Tests that failed only on a busy machine (flaky-timing-tests, #92)

**Decision.** Fix the tests, not the app. The cancel test and the reaped-run test run a playbook that pauses for
60 seconds, wait for its first output before acting, and allow 20 seconds for the worker to stop it (a working
cancel takes about 2.5 seconds, up to about 5 on a busy machine). The worker-stop test waits for the run's first
output, sends the stop, waits until the worker says it is stopping, and only then lets the run finish; a new test
stops a worker in the test process and lets its run finish only once the worker is waiting for it, so the run can
only succeed by being drained. The test session builds every route group of both APIs once, on one thread,
before anything sends a request, and records what it found for a test to check, whatever ran before it.

**Why.** The 2.5-second limit was tighter than a working cancel on a quiet machine. The worker-stop test sent its
stop as soon as the run showed "running", which starts at the claim, before the worker takes the run on. The web
framework builds each route group on its first request and, while doing so, briefly changes Python's process-wide
warning settings, which two threads can't do safely at once; the test settings turn the warning it hides into an
error. On a real server the worst case is one harmless warning in the log.

**Alternatives rejected.** Raising only the time limits (the tests could still pass without the worker stopping
anything); ignoring that one warning in the test settings (it would hide the same warning everywhere); a single
warm-up request (it builds only the first route group it reaches: the public API has 26); warming up the real
server at start-up (its worst case is a warning).

**Review findings.** Plan review: the run's wait had a 15-second default below the planned limit; one request
prepares one route group, and the internal API refuses requests without the worker's token; the warm-up must run
before the test worker starts; keep the worker check in the worker-stop test - all folded into the plan. Code
review, round 1: the cancel and reaped-run tests could still pass before the playbook started, the route check
could pass with the warm-up removed if other tests ran first, and the worker-stop test's run could finish before
the stop arrived - all fixed and shown to fail with the behaviour broken. Round 2: the worker says it is
stopping just before it starts waiting, so the worker-stop test could still let the run finish too early (the new
in-process test covers the wait itself), and a failing worker-stop test left its run's processes behind (it now
releases the run and waits for them). Test re-runs passed; security review clear. Noted, not
changed: if stopping a run is broken, a failing test's clean-up waits for the rest of the 60-second pause; the
plan's guess that the old reaped-run test could pass without the worker stopping anything wasn't shown on this
machine (it was, once the worker's job fetch was slowed). Other tests with short limits (1-5 seconds on
computation, local sockets or polling, for example in `test_safe_fetch.py`, `test_runs.py`, `test_vars_links.py`
and `test_ssh_key_preview.py`) haven't failed so far and are left as they are.

## 2026-12-04 - Tests keep to their own run's folder (test-tmp-folders, #93)

**Decision.** Fix the tests, not the app. A test's playbook writes down the folder its run was given (every
playbook is told its artifacts folder, which sits inside the run's folder), and the tests use that exact folder:
the clean-up test checks it is gone, and the worker tests look for and stop only processes that name it. The
folder must sit directly in `/tmp` and have exactly the name the app makes for that run, or the test fails. Tests
that call the run preparation in the test process do it through one helper that gives the folder a name of its
own (with the test process's number) and afterwards puts back the whole environment and removes the folder. The
stopped-run test now gives its run 15 seconds instead of 1, so the run has time to write its folder down.

**Why.** Run numbers start at 1 in every test, so names built from the number alone also matched other test
sessions on the same machine: the clean-up test could fail on another session's folder, and the killed-worker
test could stop another session's processes. The run preparation points Ansible's settings into the run's folder;
in a test process those settings stayed after the folder was removed, and later Ansible commands in the session
created it again and left it behind.

**Alternatives rejected.** Putting back only a list of settings (a full snapshot also covers the job's own
variables and any setting added later); asking the worker to report the folder (it would change app code);
reading the folder from the worker's process list (the 3-second playbook could end first, and the command line
names paths inside the folder).

**Review findings.** Plan review: the host-key tests also left a setting behind and set an unset temporary-folder
setting to a placeholder; the stopped-run test and a worker-stop clean-up also matched by run number; the plan
didn't say how a test learns its folder; the leftover comes from later Ansible commands, not code in the test
process - all folded into the plan. Code review: a shortened folder name could be accepted (then the clean-up
check could pass and the clean-up could stop another session's run), the environment check could print secret
values if it failed, the killed-worker test could leave its run going if a check failed, and the environment test
failed if one test variable was already set; on re-check, the environment check still kept the values where a
failing test's printed details could show them (it now keeps only fingerprints of them) - all fixed and shown. Test runs passed; security review clear. Noted,
not changed: the run removes its own folder and the worker removes it too, so the clean-up test fails only when
both stop working; the stopped-run test takes about 14 seconds longer; if
the killed-worker test fails before it knows its folder, its run's 60-second pause can outlive it.

## 2026-12-04 - A limit on the YAML values read before a run (vars-read-limit, #94)

**Decision.** Secret collection counts every YAML value it reads for one run or check - each single value
(keys too), list, map and `*alias` reference, in the playbook, the vars files (JSON-looking ones too, as they
are read as YAML as well) and, with a vault password, whole-file vaults - and refuses the file being read once
the count passes 250,000. The count belongs to that one collection (like the count of vault password checks) and
is taken as the reader takes each value, so reading stops at once. The refusal is its own error type, handled
before the reader's other errors, and becomes the usual "can't be read" reason naming the file. It is a fixed
limit in the code, not a setting. Values read before the reader gives up on a broken or JSON-only file count
too, since that time was really spent.

**Why.** The byte limits on vars files (256 KiB each, 4 MiB in all) don't bound reading time: each value costs
about 11-14 microseconds whatever its size, so 4 MiB of short values took up to about 29 seconds, close to the
30-second stop on preparing a job. The reader already uses the fast C parser; the time goes into building
Python objects, so a faster reader can't close it. Real repositories hold a small fraction of the limit (all
vars files in Ansible's own collections together hold about 11,000 values); 4 MiB of ordinary content holds
about 170,000. Refusing 4 MiB of short values now takes about 2-4 seconds on the test machine.

**Alternatives rejected.** A faster reader (the parser is already C; the cost is elsewhere); pausing Python's
memory clean-up while reading (saves about a third, but affects the whole server); a limit of 500,000 (too close
to the 30-second stop on a slower machine, together with the most vault password checks the default allows);
counting in a wrapper around each value's reading (it would lower how deeply a file may nest before it is
refused); a setting instead of a fixed limit (like the merge-key limit, nothing real comes near it).

**Review findings.** Plan review: where to keep the count (per collection, never shared), the refusal could be
caught by the reader's handlers for "not YAML" or "unreadable value", more test cases (aliases, JSON-looking
files, whole-file vaults, stopping mid-file, no carry-over), two more docs, and 500,000 was too close to the
limit on slow machines - all folded into the plan. Code review: the test of a run exactly at the limit used vars
files Ansible would reject (lists instead of maps; now maps, and checked by hand that Ansible loads them and
runs the playbook); values read before the reader gives up on a broken or JSON-only file count, which the docs
denied (kept, documented and tested on both readers); the timed test's bound was raised from 10 to 15 seconds
for slower test machines; long passages in the security notes were shortened; on re-check, the run and check tests
accepted any file name in the reason (they now require the exact file), and the security notes overstated that
only the number of values matters and said the reason shows an earlier large file (it names only the file being
read when the count passed the limit) - all fixed. Test runs passed; both security
reviews clear. Noted, not changed: counting adds one call per value, so a file may nest one level less deeply
before it is refused when the reading starts from the same place (that limit already depends on where reading
starts); without the C parser (an unusual install) reading is 3-4 times slower and a worst-case repository could
still reach the 30-second stop.

## 2026-12-04 - Limits on saving a playbook (playbook-save-limit, #95)

**Decision.** Saving a playbook refuses one over 1 MiB before reading it, the limit runs, checks and git sync
already used (now one constant), counting its bytes so that text holding a lone surrogate can't fail the check.
It then reads the playbook with the reader a run uses (the fast reader, with Ansible's tags) and counts its
values on a count of its own, refusing past 250,000. The counting code from #94 moved to `app/yaml_limits.py`,
shared by saving and secret collection; secret collection counts and refuses exactly as before. Two refusals
were added to the reader that runs and saving share: a base-60 integer with more than 2,419 parts (fewer when
the interpreter's digit limit is lower, never more), and a `!!timestamp` mapping with YAML's `=` key, which
raised a type error; both now give the usual "a value in it can't be read" reason. The bundled web server accepts
request bodies up to 2 MiB on `/api/`.

**Why.** Saving read with the pure-Python reader and had no size limit: a 1 MiB save took 8 to 28 seconds,
holding a server thread and a database connection, and a playbook over 1 MiB could be saved but never run,
checked or synced. Reading as a run does is about four times faster, refuses early on too many values, and
makes saving refuse what a run can't read with the same reader (not everything a run refuses: a run also reads
the playbook as JSON, counts the vars files' values with it and has a 30-second limit). A single base-60 integer
is built one part at a time, in time growing with the square of its length, so the value count (one value) and
the byte limit didn't bound it: 1 MiB took about 47 seconds. Real playbooks are tiny next to these limits (the
largest of 1,202 in Ansible's own collections is 35 KiB with about 1,500 values).

**Alternatives rejected.** Keeping the pure-Python reader with a value limit (still four times slower, and it
refuses playbooks Ansible reads, such as `!unsafe` or a tab inside `{ ... }`); a limit on request body size for
the whole API in this job (the web framework reads the whole body before any check of ours, on every route; on
the roadmap); a base-60 limit that follows the interpreter's digit limit upward (an operator setting could let
the slow case back in); putting the base-60 limit in the shared base reader (git sync and the SSH key preview
keep their readers until their own job).

**Review findings.** Plan review: a lone surrogate would turn the size check into a server error; the
secret-collection tests patch the limit where it lived, so they must patch its new home; the unreadable-value
message needed spelling out; `docs/installing.md`'s nginx example needed the same 2 MiB - all folded in. Its
point that the request body is read before any check was set aside for the whole API (roadmap). Code review: a
huge base-60 integer still took up to a minute (both security reviews; fixed, then capped so a high interpreter
setting can't raise it, and described as a limit on parts, since an `!!int` number with negative parts can be
small); a `!!timestamp` mapping with a `=` key gave a server error on save and an unclear failure in a run
(fixed); the docs promised that every playbook that saves can run, said the value limit was already released,
and presented sampled timings as universal (reworded); the web server's 2 MiB covers ordinary playbooks, not
ones made mostly of line breaks or quotes (worded so); the timed tests can't tell the readers apart (a test now
checks which reader and count saving uses); two tests didn't catch a shared count or a reordered error clause
(strengthened). Two existing tests changed data or widened an assertion only for the new base-60 refusal.
Targeted tests passed; the full suite passed apart from one existing flaky test that also fails on `main`
(roadmap). Noted, not changed: a check of unsaved text with a lone surrogate, and a playbook name over 255
characters, still give server errors (both before this change; roadmap); 2 MiB on `/api/` also applies to
routes used before sign-in.

## 2026-12-05 - Update filelock to clear the dependency audit (filelock-4-3, #97)

**Decision.** filelock went from 4.2.12 to 4.3.3 in `backend/uv.lock` only, made with the uv version CI uses
and `--upgrade-package filelock`. No other package moved and `pyproject.toml` is unchanged.

**Why.** On 2026-12-05 the dependency audit started failing the backend check on `main` and on every pull
request: 30 vulnerabilities were published for filelock 4.2.12, an indirect dependency through ansible-lint,
all fixed in 4.3.0. Fixing it in its own small pull request, as #60 did, kept the change that was waiting
(#96) to one logical change. 4.3.3 is about a day old; `docs/dependencies.md` lets security fixes skip the
3-day wait, and it carries the 4.3.0 fixes plus three bug-fix releases. Its hashes, sizes and upload times
match PyPI, it is MIT licensed, has no dependencies of its own, and is not yanked. While this pull request
waited for approval, Renovate's own security update (#98) took `main` to 4.3.0; this change then moves it
from 4.3.0 to the reviewed 4.3.3. Updating the branch from `main` merged the two lock entries into one broken
entry, so the lock file was restored to the reviewed version on top of that merge.

**Alternatives rejected.**
- Taking 4.3.0 exactly: also fixes the audit, but would leave out later bug fixes for no gain.
- Adding a lower bound for filelock to `pyproject.toml`: it isn't a direct dependency, the lock file
  already pins it, and the audit would catch a step back.
- Refreshing the whole lock file: it would have moved many unrelated packages at once.

**Review findings.** None. The test that sometimes fails with "This claim is no longer valid" under coverage
on a busy machine failed once here too, and the same way on `main` with the old filelock; it is already on
the roadmap.

## 2026-12-05 - Names and other text too long to store (text-length-limits, #96)

**Decision.** Every request field stored in a column with a length limit is checked for length in its request
form before anything runs: playbook names (255), inventory names (255) and descriptions (500), credential and
vault password names (150) and descriptions (500), and a run's host limit (500, trimmed before the check, as a
run trims it), each refused with a 422 naming the field; an inventory source's plugin name over 200 characters
gets the config refusal (400); a passkey ID over 1,023 bytes (the WebAuthn maximum, which fits the 1,400-character
column) gets the existing "couldn't be checked" refusal. Names must have at least one character (a name of only
spaces is still accepted, as for projects). A playbook update now hands the name change to the database before
writing the file. A test walks every request body field of both APIs and every length-limited column, and fails
unless each has a limit no longer than its column, another named check, a fixed set of values that fit, or a
reason it isn't stored there. The web pages turn the API's list of field errors into text ("name: String should
have at most 255 characters"), and the name and description boxes stop at the limit.

**Why.** Wherever a request didn't check a length, too-long text reached the database and gave a server error;
on a playbook update the new content was already written, so a failed save changed the playbook. Creating an SSH
certificate credential has the secret store sign a test certificate before the save, so a too-long name left a
certificate issued for nothing. A check in the request form runs before any of this. Both sides count Unicode
characters the same way, so the check is exact. The web pages showed every field error as "[object Object]".

**Alternatives rejected.** A catch-all that turns any too-long database value into a 422 (it can't name the
field and hides a missed check; the walking test catches one instead); one shared type per size (changes the
style of about 40 existing fields); counting characters in the browser boxes the way the server does (browsers
count an emoji as two, so a box can stop early for names full of emoji; stricter than the server, never looser,
and noted in the changelog).

**Review findings.** Plan review: the walking test must allow limits lower than the column (user names are 64
of 150) and say how fields checked another way are covered; a passkey's ID was missing (the sign-in library
reads its length from the browser's data and doesn't bound it); the error formatting rule and the update's order
needed spelling out; the empty-name rule needed stating - all folded in. Security Officer and second security
review: clear (no refused value or secret is echoed; the passkey check runs before anything is stored). QA:
pass. Independent review, round 1: the run limit was checked before its spaces were trimmed, refusing what
`main` accepted (fixed); the walking test only looked at fields it was told about, and had two mis-mapped
columns (it now walks every request model, and found more worker-fed columns listed as server-only); a
malformed error location printed "[object Object]" (fixed); the changelog promised more than the code (narrowed:
a failure writing the file, or saving after the write, can still leave name and content out of step, as before);
an exact-limit update and the private-key echo check were untested or couldn't fail (fixed). Round 2: worker
status values and loose body parameters were not checked by the walk, one refresh error column was mis-listed,
an explicit null error location showed the message (all fixed). Not changed: the browser boxes count emoji
twice (above). Left for the roadmap: text with NUL or half a two-part character, a long worker id in the alert
key, a long sign-on subject, sizes of host vars, private keys and vault passwords, a run template's limit
checked before trimming (all before this change), and the frontend tests timing out on a busy machine.

## 2026-12-07 - Refuse text the database can't store (text-nul-surrogates, #103)

**Decision.** One check, a dependency every public API route runs first, refuses a NUL character or half of a
two-part character (a lone surrogate) anywhere in the path, the query string or a JSON body, keys included,
with a 422 naming the place; the workers' API instead replaces them with `?` in every JSON report, through one
base form for its request bodies, and the worker does the same before sending; a dynamic inventory variable
holding one is dropped with a warning.

**Why.** The database can't store either character in text columns (a server error), and its JSON columns
accept them and then fail to read back, so a single host variable could break an inventory's page, the run
list, the audit page and the analytics views for everyone. Field-by-field checks had already missed many
fields; one check on every route can't miss a new one, and a test keeps it on every route. Run output must
never be refused (the run's real result would be lost), so the worker side replaces, as it already did for
bytes that aren't UTF-8. Inventory variables drive real runs, so a changed value could misconfigure a host:
dropping it with a warning keeps the rest of the refresh and the runs waiting for it.

**Alternatives rejected.** A middleware reading every request body (it would read bodies the routes never read,
with no size limit of its own, and break the live output websocket); refusing in each form (dozens of fields,
easy to miss one); replacing with `?` on the public API too (silently changes what a user typed); failing the
whole inventory refresh on one bad variable (one odd tag from a cloud provider would block refreshes and the
runs waiting for them); a database-level catch-all turning the error into a 422 (can't name the field, and JSON
columns don't raise at all).

**Review findings.** Plan review: an app-wide check taking the request breaks websockets, the web pages send a
JSON content type on every request, and reading a body on routes without one adds an unbounded read (all
designed around); a pre-validation hook is the only clean way to replace text in worker forms; the two raw
upload routes must be exceptions; inventory output should drop, not fail; a NUL can arrive in a path; the
existing 400 and 413 tests for a lone surrogate needed updating - all folded in. Security Officer and second
security review (both, so confirmed): the first version's walk copied the whole location for every value, so a
small deeply nested body sent before sign-in could take seconds and gigabytes; numbering many colliding keys
took quadratic time (both fixed: linear walks, measured and tested). Independent review: the worker API's
address checks repeated the refused value (fixed with fixed messages); the coverage test could miss a body or
route added through a dependency or a second route group (tightened); the docs said "anywhere in a request"
and that no header is stored (narrowed: path, query and JSON body; a proxy's address header is stored only once
read as an address). Round 2: a zero limit returned a result, the full-size worker test wasn't a real wire
body, and the docs claimed no 422 repeats anything (an invalid e-mail address's reason can quote part of it,
as before) - all fixed. QA: pass. Left for the roadmap: repairing rows already stored with these characters,
the e-mail reason, and text reaching the database from other places than requests.

## 2026-12-07 - Bring the README up to date (readme-refresh, #104)

**Decision.** Keep the README's sections and order (Sean chose an update, not a rewrite) and fix every statement
that no longer matched the code, adding the limits and features a reader can meet, each in a sentence or two
with a link to the guide. Retake the dashboard and run screenshots from the real web pages fed made-up demo
data (the script stays out of the repo); the inventory screenshots stay, as that page hasn't changed. A note
says the README describes the latest code, linking the changelog's Unreleased section and the Releases page.

**Why.** The README was last changed on 2026-11-30; the dashboard had been redesigned since, and new limits and
behaviour had landed. Checking claims against the code found older statements that were wrong too, some of them
about security (what the analytics views and API keys expose), so those were fixed in the same pass.

**Alternatives rejected.** Shortening it into a front page with links (not what was asked); marking items "new
in" a version (goes stale at the next release); linking the changelog's "Upgrading" headings (their links change
at each release); leaving the screenshots and only fixing their descriptions (a description must match its
picture). No changelog entry: the approved plan named the files that change, and the changelog records the
product, which didn't change.

**Review findings.** Plan review (the first runner failed with no report; the fallback ran): four API key routes
missing from the CI section, an incomplete list of what production mode refuses, the same `.lan` example in
`.env.example`, more limits worth naming (merges, nesting, 30 seconds to prepare) and what the 250,000 count
covers, the screenshots needing their own demo data and the old sizes, and a fallback that keeps each
description true to its picture - all folded in. Security Officer: clear (no leaks in the text or inside the
images, which carry no metadata); it noted `docs/security.md` lists fewer production refusals (roadmap). QA:
pass, with small wording points (fixed). Independent review: the first screenshots showed a running run with its
final results, which can't happen (retaken with a run still going); and older statements wrong today: the
analytics views and credential names, what an upgrade does to queued and running runs, trigger keys and root,
what each key kind can read, preparing and cancelling, the SSH key preview, which credentials log in, the https
rules per sign-in method, the proxy size, skipped vars files, the worker's startup checks, the Grafana role,
`SSL_CERT_FILE`, provider logout, sign-in names - all checked against the code and fixed. Re-check: email's
trust settings, what the 250,000 count includes and the read-only key's worker count (fixed). Left for the
roadmap: the guides that repeat the old statements.

## 2026-12-21 - Hold Renovate on npm 11 (renovate-npm-lockfile, #108)

**Decision.** Renovate uses npm 11 for this repository (`"constraints": {"npm": "^11"}` in `renovate.json`), and a
package rule switches off Renovate's own update of that line (`tool-constraint` `npm`, `enabled: false`). Both are
removed together once an npm release includes the fix, or when CI and the Docker build move to a Node release that
comes with npm 12.

**Why.** Renovate's weekly frontend update (#107) changed `frontend/package.json` but couldn't update
`frontend/package-lock.json`, so `npm ci` failed in CI and the update could never merge. The cause is a bug in npm
12 (npm/cli#9800): when it only updates a lock file, it refuses a normal npmjs.org download of a package that bundles
its own dependencies, as Tailwind's optional WebAssembly package does. The fix (npm/cli#9818) is merged but in no
npm release yet. Renovate picked npm 12 because nothing in the repository names an npm version; CI and the Docker
build use Node 26's own npm 11, which doesn't have the bug. Holding Renovate on npm 11 makes it use the same npm as
CI.

**The second rule.** A local Renovate run showed that Renovate reads the new `constraints` line as something to
update and would open a major "npm 12" pull request for it. Renovate merges major updates on its own once checks pass,
so that pull request would have undone the hold within a week. The rule switches off that one update; the local run
confirmed nothing else is affected. It was added during the work, after the plan was approved.

**Alternatives rejected.** Allowing npm 12's "remote" downloads (`allow-remote=all`, in `.npmrc` or Renovate's
`npmrc` setting): it works, but turns off a safety setting rather than avoiding the bug. Naming npm 11 in
`frontend/package.json` (`engines` or `packageManager`): it would also change how developers and CI install. Waiting
for an npm release: no date, and every frontend update stays blocked until then. Updating #107's lock file by hand:
fixes one week only.

**How it was checked.** Renovate's strict config checker; a local Renovate run with the repository's settings (reads
the hold, plans the frontend update, no npm 12 pull request); Renovate's own lock file code with this week's frontend
updates, which used npm 12.2.3 and failed the same way as #107 without the hold, and used npm 11.21.3 and wrote the
lock file with it; `npm ci` and `npm audit` on Node 26. Whether the hosted Renovate service honours the hold shows on
#107 after the merge.

**Review findings.** Plan review: two checks named in the first draft didn't exist or didn't test Renovate itself
(replaced by the local Renovate run), and two risks were missing (#107 merges itself; the hold should go if CI moves
to npm 12) - all folded in. QA: pass; it noted the plan doesn't name the second rule (recorded here). Security scan
and second security review: clear; the rule matches only the one line. The scan's older findings in other files
(test fixtures, CI test values, and a value in `.env.example` worth confirming is a placeholder) are not from this
change. Independent review: approve, no findings.

## 2026-12-21 - Cover oxlint 1.98's new React checks (oxlint-effect-fixes, #109)

**Decision.** The three places oxlint 1.98 flags keep their code; their "switch this check off here" comments name the
new checks too. `code-editor.tsx` and `notifications-page.tsx` each already switched off the old dependency check with a
reason, and now also name `react/exhaustive-effect-dependencies`; the notifications dialog's reset of its form when it
opens gets a `react/set-state-in-effect` comment, in the style of the four that already exist (one of them,
in `git-sources-panel.tsx`, is the same reset of a dialog's form).

**Why.** Renovate's #107 moves oxlint from 1.89 to 1.98, which adds those checks alongside the old ones, so lint failed
and #107 couldn't merge. Each flagged place was already deliberate: the editor is created once and later changes go
through separate effects; the dialog's event list is rebuilt on every render, so depending on it would reset the form
on every keystroke; and resetting the form when the dialog opens is the intended behaviour.

**Alternatives rejected.** Rewriting the two effects so the checks pass without comments (changes how the editor and
dialog behave, for no gain); holding oxlint at 1.89 (keeps the rest of the frontend update blocked and needs undoing
later).

**How it was checked.** oxlint 1.89 and 1.98 both report no errors; `npm ci`, `npm audit`, typecheck, tests with the
coverage floor and the build pass; the diff is comment lines only. A small job: no separate research, QA or plan
review. Security Officer: clear (the dialog still clears its secret fields when it opens; the scan's findings are all
older and in other files). Independent review: approve, no findings.

## 2026-12-28 - Fix both dependency audits in one change (dependency-audits, #113)

**Decision.** Update `backend/uv.lock` (wcmatch 11.2 to 13.0) and `frontend/package-lock.json` (parse5 8.0.1 to
8.1.1, entities 8.1.0 to 9.0.0) in one pull request, and change nothing else.

**Why.** Since 2026-12-23 both audits fail on `main` itself, so every pull request fails one or the other: Renovate's
wcmatch fix (#110) can't pass while parse5 fails the frontend audit, and a parse5 fix can't pass while wcmatch fails
the backend one. They have to land together.

**How.** wcmatch was pinned with `uv lock --upgrade-package 'wcmatch==13.0'` (uv 0.12.24): the plain
`--upgrade-package wcmatch` the plan named now picks 13.0.2 (released 2026-12-19) and also moves bracex 3.2.4 to 3.4.
13.0 is the version #110 proposes and the advisory names; 13.0.2 is left to Renovate. The npm lock was updated with
npm 11 on Node 26, as CI and `renovate-npm-lockfile` require.

**Left as is.** #111 also changes workflow files and stays Renovate's; #112 merges by itself once `main` is green.
The repo's policy asks for a patched release within 30 days of a moderate finding when a release is affected
(wcmatch is in the backend image): that release is the maintainer's.

**How it was checked.** QA: the lock files reproduce byte for byte, only the three packages move, both audits pass
(and fail on `main`'s locks), ansible-lint's file matching gives the same results with wcmatch 11.2 and 13.0, the
lint-related backend tests, typecheck, the frontend tests with coverage and two identical builds pass. The full
backend suite passed here apart from one test that timed out under heavy load and passed alone; CI runs it again.
`npm run lint` can't run on this machine's CPU (oxlint needs AVX2), so CI's frontend check is its evidence. Both
security reviews clear (registry hashes and integrity values match; the security scan's findings are all older and
in other files). Independent review: approve, no findings. No review findings declined.
