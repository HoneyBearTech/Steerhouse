# Dependencies and vulnerability management

This page says how Steerhouse chooses, obtains and tracks the software it depends on, and how findings from
dependency scanning (software composition analysis, SCA) and from static analysis of its own code (SAST)
are handled. Reporting a vulnerability in Steerhouse itself is covered by [SECURITY.md](../SECURITY.md).

## Choosing a dependency

A new dependency is added only when it clearly beats writing and maintaining the code ourselves. Before
adding one, the pull request says why, and the dependency must:

- be actively maintained (recent releases, responsive to security reports) and widely used, or small
  enough to review;
- have a license on the allowlist below;
- come from the ecosystem's standard registry (PyPI, npm, Docker Hub official or verified publishers,
  GitHub Actions from their authors);
- not duplicate something already in the tree.

## Obtaining dependencies

Every dependency is declared in a manifest and pinned in a lockfile, and installed with the ecosystem's
standard tool; nothing is copied into the repository ("vendored").

| What | Declared in | Pinned by | Installed with |
| --- | --- | --- | --- |
| Backend (Python) | `backend/pyproject.toml` | `backend/uv.lock` (versions and hashes) | `uv sync --frozen` |
| Frontend (JavaScript) | `frontend/package.json` | `frontend/package-lock.json` (versions and integrity hashes) | `npm ci` |
| Container base images | `backend/Dockerfile`, `frontend/Dockerfile`, `docker-compose.yml`, `deploy/compose.yaml` (including the monitoring profile's Prometheus and Grafana) | image digests (`@sha256:…`) | Docker |
| CI actions | `.github/workflows/*.yml` | full commit SHAs | GitHub Actions |

The runtime images also install OS packages from Debian and Alpine with `apt-get` and `apk`, and apply
their security updates at build time.

## Tracking dependencies

- **Renovate** ([`renovate.json`](../renovate.json)) proposes updates for every manifest above on Monday
  mornings (before 6am, `America/Chicago`), and security updates as soon as an advisory appears (from
  GitHub's alerts and [OSV](https://osv.dev/)). It also covers what the workflows pin outside `uses:`: the
  service images, the digest-pinned images in `docker run` commands, and the uv version. Renovate merges its
  pull requests itself (squash, through GitHub's auto-merge) once all required checks pass: patch, minor and
  major updates of Python packages, npm packages, GitHub Actions and container images alike. A new version
  waits until it is 3 days old; security fixes and image rebuilds (a new digest under the same tag) don't
  wait. The one exception is the `uv` group, which is never merged automatically: it waits for the
  maintainer. To keep the number of pull requests down, updates are grouped (major updates, and
  some image updates such as Grafana's, can also fall into Renovate's built-in groups of related packages):

  | Updates | Pull request |
  | --- | --- |
  | Backend Python packages, minor and patch | one, `Backend Python minor and patch updates` (the lockfile only; the ranges in `pyproject.toml` stay) |
  | Frontend npm packages, minor and patch | one, `Frontend npm minor and patch updates` |
  | `react` and `react-dom`, any version | one, `react`: they must have exactly the same version |
  | GitHub Actions, minor and patch | one, `GitHub Actions minor and patch updates` |
  | `github/codeql-action/*`, any version | one, `codeql-action`: `analyze` refuses a configuration written by a different `init` |
  | Container images, patch versions and digests | one, `Container image patch and digest updates`, for the Dockerfiles, the compose files and the workflows together, so an image stays on one version everywhere |
  | uv, any version | one, `uv`: the image in `backend/Dockerfile` and the version in `ci.yml` and `fuzz.yml` together |
  | Container images, minor versions | one per image: image tags don't follow strict semver (a "minor" Python or PostgreSQL bump can be a new language or database version) |
  | Major versions | one per dependency |

  The `honeybeartech/steerhouse-*` images in `deploy/compose.yaml` aren't updated by Renovate; their default
  tag moves with each release.
- **Renovate is held on npm 11** (`"constraints": {"npm": "^11"}` in `renovate.json`). With no npm version
  named anywhere, Renovate picks the newest npm that supports Node 26, which is npm 12, and npm 12 can't
  update `frontend/package-lock.json` when a package bundles its own dependencies, as Tailwind's WebAssembly
  package does ([npm/cli#9800](https://github.com/npm/cli/issues/9800)). CI and the Docker build already use
  npm 11 (the one that comes with Node 26), so the lock file stays the same for everyone. Remove the
  `constraints` line once an npm release has the fix ([npm/cli#9818](https://github.com/npm/cli/pull/9818)),
  and also when CI or the Docker build moves to a Node release that comes with npm 12, so Renovate and CI keep
  using the same npm. The `tool-constraint` rule in `renovate.json` goes with that line (it stops Renovate
  from proposing npm 12 as an update to the constraint itself), so remove both together.
- **Every pull request** is checked, and blocked on a finding, by required status checks:
  - `pip-audit` against [OSV](https://osv.dev/) (backend), which covers known vulnerabilities and packages
    reported as malicious (OpenSSF `MAL-` entries), and `npm audit` (frontend), which covers known
    vulnerabilities and npm malware advisories; both run inside the required CI jobs on the whole locked
    dependency tree;
  - **dependency review**, which fails when the change adds or updates a dependency with a known
    vulnerability of moderate or higher severity, or with a license outside the allowlist.
- **Every release** scans both images with Trivy and stops if any HIGH or CRITICAL vulnerability has a
  fix available.
- **GitHub's dependency graph** and Dependabot alerts (which stay on; Renovate reads them to open its
  security-fix pull requests) watch the default branch between changes.
- The images carry an SBOM (SPDX) listing every package, see
  [verifying-releases.md](verifying-releases.md).

## Policy for vulnerabilities in dependencies

Severities are the advisory's CVSS rating. "Fixed" means the vulnerable version is no longer used on
`main` and, if a release is affected, a patched release is published.

| Severity | Remediation threshold |
| --- | --- |
| Critical | within 7 days of the finding |
| High | within 14 days |
| Moderate | within 30 days, or with the next release if sooner |
| Low | with the next regular dependency update |

- A finding can be closed without an upgrade only if the vulnerable code can't be reached in Steerhouse.
  That decision is recorded in the [VEX document](#vex-vulnerabilities-that-dont-affect-steerhouse), with
  the reason, and the scanners that support it honour it.
- If no fixed version exists, the maintainer mitigates (configuration, removing the feature that uses it,
  or replacing the dependency) within the same threshold, or records why it isn't exploitable.
- **Malicious packages** are removed at once; a release that contained one is withdrawn and announced.

## Policy for licenses

Steerhouse's own code is MIT. Dependencies must use one of these licenses (SPDX identifiers):

- Permissive: `MIT`, `MIT-0`, `Apache-2.0`, `BSD-2-Clause`, `BSD-3-Clause`, `ISC`, `0BSD`, `Zlib`,
  `Unlicense`, `CC0-1.0`, `BlueOak-1.0.0`, `PSF-2.0`, `Python-2.0`;
- weak copyleft: `MPL-2.0`, `LGPL-2.1-only`, `LGPL-2.1-or-later`, `LGPL-3.0-only`, `LGPL-3.0-or-later`;
- fonts: `OFL-1.1`;
- `GPL-3.0-only` and `GPL-3.0-or-later`, **for Ansible, its collections, and the Ansible project's own
  tools Steerhouse runs (`ansible-lint` and its dependency `yamllint`) only**: Steerhouse exists to run
  Ansible, and the backend image ships them under their own licenses and runs the tools as separate
  processes.

The frontend's fonts are Geist Sans and Geist Mono (`@fontsource/geist-sans` and `@fontsource/geist-mono`,
`OFL-1.1`), bundled into the app and served by Steerhouse, so the UI loads nothing from other sites. The
frontend image carries their license in `/usr/share/licenses/steerhouse/third-party/`. The Steerhouse mark,
favicon, app icons and README banner are the project's own work under its MIT license; the banner's lettering
is Geist Sans drawn as outlines.

The frontend's inventory diagram uses `@xyflow/react` (React Flow, MIT; with `@xyflow/system`, `classcat`,
`zustand`, and the `d3-*` modules ISC or BSD-3-Clause) and `@dagrejs/dagre` (MIT, with `@dagrejs/graphlib`). They
were checked before they were added: every package in the added tree has an allowed license, none has an
install script, and the React Flow code makes no network calls (the built app's content security policy would
block them anyway). The "React Flow" attribution link in the diagram's corner is kept. `elkjs` (EPL-2.0) is
not allowed. Both are loaded in a separate chunk, only when the diagram is opened.

Any other license, a missing license, or a new GPL dependency other than those is a violation: the
dependency review check fails, and the dependency isn't added until the maintainer has decided, in the
pull request, to replace it or to extend this list (with the reason).

## Before a release

A release is only published when, at the time of the release:

- `main` has no open dependency finding past its remediation threshold;
- the required CI checks, including the dependency audits, passed on the release commit;
- the release workflow's Trivy scan of both images finds no fixable HIGH or CRITICAL vulnerability (it
  stops the release otherwise).

## Policy for findings from static analysis (SAST)

Steerhouse's own code is analysed on every pull request by CodeQL (Python and TypeScript, its security
queries) and by ruff's security rules (bandit) and oxlint, as part of the required checks.

| Finding | Threshold |
| --- | --- |
| CodeQL alert of high or critical severity | blocks the merge (code scanning protection) |
| Any other CodeQL alert on a pull request | fixed before merging, or dismissed with a written reason |
| ruff security rule or oxlint error | blocks the merge (CI fails) |

A finding is suppressed only when it's a false positive or can't be exploited, and only where it occurs:
a CodeQL dismissal with its reason, or a `# noqa: <rule> - <reason>` / `// oxlint-disable-next-line
<rule> -- <reason>` on that line. Alerts found on `main` by the weekly scan follow the dependency
thresholds above.

## VEX: vulnerabilities that don't affect Steerhouse

[`.vex/steerhouse.openvex.json`](../.vex/steerhouse.openvex.json) is an [OpenVEX](https://openvex.dev/) document
listing vulnerabilities in components that scanners report but that don't affect Steerhouse, each with its
status (for example `not_affected`) and justification. The release scan passes it to Trivy, so recorded
non-exploitable findings don't stop a release, and anyone scanning the images can use it too. It is empty
until such a finding exists.

## Published vulnerabilities

Vulnerabilities in Steerhouse itself are published as
[GitHub security advisories](https://github.com/HoneyBearTech/Steerhouse/security/advisories), with the
affected and fixed versions, how to tell whether you're affected, and how to fix or mitigate, as
described in [SECURITY.md](../SECURITY.md).
