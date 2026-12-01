# Plan: vault-secrets-like-ansible

**What Sean asked for:** "continue the roadmap". That's the next roadmap items that can show a secret, all
about vaulted (password-locked) values and text that isn't UTF-8: a whole-file vault whose first line has
unusual extra fields isn't decrypted for secrets; an inline `!vault` value whose decrypted content isn't UTF-8
isn't collected; and a run whose output holds such text can't be delivered and stays "running". They meet in
one place - reading vaulted values and the output they end up in the way Ansible does - so they are one change.

## What we found

- Before a run, Steerhouse decrypts vaulted values with the project's vault password and hides what they hold
  (`backend/app/scrub.py`, `collect_secrets`): whole-file vault vars files, `!vault` values in the playbook and
  vars files, and vaulted extra vars and host vars. Text it can't decrypt is skipped quietly. (Playbook checks
  have no vault password, so they decrypt nothing.)
- Before decrypting, Steerhouse tidies the vault text (`backend/app/vault.py`, `_envelope_text`): it splits it
  into lines with Python's text rules, drops a first line containing `!vault`, and strips each line. That suits
  values pasted into the app, but Ansible doesn't tidy: it splits the bytes on ordinary line breaks only and
  splits the first line on `;`, ignoring fields past the fourth (`ansible/parsing/vault/__init__.py`,
  `_parse_vaulttext_envelope`). Checked with ansible-core 2.21.5: a vault whose first line has an extra field
  holding `!vault` (`$ANSIBLE_VAULT;1.1;AES256;!vault`), or a field holding a control character such as a form
  feed or a vertical tab, opens in Ansible but not in Steerhouse, so its secrets show.
- Steerhouse treats a vars file as a whole-file vault when it starts with `$ANSIBLE_VAULT` after any spaces or
  blank lines. Ansible only does when it starts with it exactly; otherwise it reads the file as YAML. Checked:
  a vars file starting with a space, ` $ANSIBLE_VAULT;1.1;AES256: 1`, followed by ` api_token: ...`, loads
  `api_token` in Ansible, while Steerhouse skips the file, with or without a vault password, so the token shows.
- An inline vaulted value is decoded strictly as UTF-8 (`decrypt_vault_text`) and dropped when that fails.
  Ansible keeps each bad byte as an escape (`EncryptedString._decrypt`, `to_text`) and prints the value, with
  each run of bad bytes as `?` (checked: `debug` printed `shown tok-?-canary-77`, with or without Ansible's
  strict UTF-8 check). The whole-file vault playbook is also decoded strictly, so it skips its limits.
- In the structured part of the output Ansible keeps those bad bytes as escapes (lone surrogates), which the
  hiding doesn't look for and the worker can't send (it sends strict UTF-8), so such a run stays "running".

## What we'll change

1. **Decrypt like Ansible.** For secret collection only, try each vaulted text exactly as Ansible receives it
   (its bytes, parsed by Ansible's own vault code) first, and the tidied form as today only when that fails and
   the tidied form is different, so no text that decrypts today stops decrypting and no text is tried twice the
   same way. This covers whole-file vault vars files, inline `!vault` values (YAML and JSON forms, in the
   playbook, vars files, extra vars and host vars) and the whole-file vault playbook (which is decrypted only to
   check it isn't too large or nested too deeply). The vault page and the re-encoding of vaulted values for runs
   keep the tidying. Checked by unit tests: each header oddity above decrypts and its secret is collected,
   through `collect_secrets`; a header Ansible refuses (a line break of another kind, such as U+2028) still
   isn't decrypted; texts that decrypt today still do, including block values ending in one or more line
   breaks, named vault ids, and a file with several vaulted values where one fails; the new decrypt helper
   raises nothing but a vault error on any input (property test).
2. **Find whole-file vaults like Ansible.** A vars file or playbook is a whole-file vault only when it starts
   with `$ANSIBLE_VAULT` exactly; anything else is read as YAML or JSON. Checked by a unit test with the file
   above.
3. **Decode like Ansible.** Decrypted content that isn't UTF-8 - inline values and the whole-file vault playbook
   - is decoded the way whole-file vault vars files have been since #80: each bad byte becomes a private
   character of its own, so it can be hidden. If the content also holds those private characters already, the
   run stops and says where the value came from (the file, or "extra vars" / "host vars"), as a whole-file vault
   does today. Checked by unit tests for each source.
4. **Hide and deliver output that isn't UTF-8.** The hiding also looks for the escaped form Ansible keeps in the
   structured output. After hiding, any such escape left in the output is turned into `?` (what Ansible prints)
   before the worker sends it, so the run finishes instead of staying "running". Checked by unit tests on the
   output shapes a real run produces, and by step 5.
5. **Real runs.** End-to-end tests with a real `ansible-playbook` run, as the earlier jobs' tests do: (a) a
   role's `defaults/main.yml` as a whole-file vault with an odd first line (`;!vault`, and a form feed field);
   (b) a vars file starting with a space before `$ANSIBLE_VAULT` (no vault involved); (c) an inline `!vault`
   value whose content has a byte that isn't UTF-8, with default settings and with Ansible's strict UTF-8 check
   turned off in the repository's `ansible.cfg`. Each task prints the value with a neutral message
   (`shown {{ ... }}`); each test checks the value was really loaded, the run finished, the output and the stored
   event log show `[REDACTED]` and never the value (in any form). Each fails on today's code.
6. **Docs.** CHANGELOG (Unreleased, Security), `docs/security.md` and `docs/assurance-case.md` where they
   describe vault decryption and hiding for secrets, and `docs/user-guide/runs.md` where it mentions vaulted
   values, in the surrounding style. The job notes (`docs/roadmap.md`, `docs/pass-map.md`,
   `docs/decisions-log.md`) are updated at the end.

**Changed during review:** vaulted values inside a decrypted whole-file vault (vars files and a vault
playbook), used as mapping keys, in sets or in ordered pairs are decrypted too; extra vars and host vars try both
the exact and the tidied text and keep both results, since runs hand them to Ansible tidied; each distinct
vaulted value is decrypted once; every request the worker sends, not only run events, turns lone surrogates into
`?`, and a run whose artifact names aren't UTF-8 keeps no artifacts.

## Who's on it

Engineer; QA; Security Officer; a second security review; an independent review; plan review before approval;
a plain-English review of the final report.

## Risks

- Ansible's vault code is used on text from the repository. It is already used today (after tidying), and only
  the vault password the project already has is tried.
- Decrypting is slow on purpose (each try is one slow password check). Trying a second form only when it
  differs keeps that to what's needed; we'll measure a 256 KiB file full of small vault values that don't
  decrypt and say what it costs.
- Turning escapes into `?` changes how such text looks in the log (it now matches what Ansible prints); text
  that is UTF-8 is untouched.

## Out of scope

- The vault page and the re-encoding of vaulted extra vars and host vars for runs (they keep the tidying).
- A vars file Ansible can't read because of a bad date or a huge number (stops with a general error; nothing
  leaks).
- The other open roadmap items.
