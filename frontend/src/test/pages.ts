// Every page with enough fake API data to render its full content: used by the axe test (a11y.test.tsx)
// and the browser layout check (e2e/layout.spec.ts), so it must not import Vitest.
import type { User } from "@/lib/api";

import { reply, type Routes } from "./api-routes";
import {
  adminUser,
  auditEvent,
  CATALOG,
  credential,
  egressSettings,
  graph,
  gitSource,
  hostKey,
  hostTask,
  hostKeys,
  inventory,
  mergedHost,
  passkey,
  playbook,
  previewKey,
  previewKeySource,
  run,
  runHosts,
  runTemplate,
  sshKeyPreview,
  targets,
  vaultPassword,
} from "./fixtures";

/** What the app asks for on every page: who is signed in, sign-in providers, health. */
export function baseRoutes(user: User | null = adminUser()): Routes {
  return {
    "GET /auth/me": user ? user : reply(401, { detail: "Not authenticated" }),
    "GET /auth/providers": {
      oidc: { enabled: false, label: "SSO" },
      github: { enabled: false, label: "GitHub" },
      passkeys: { enabled: false, origin: null },
    },
    "GET /auth/passkeys": [],
    "GET /health": { status: "ok", service: "steerhouse-backend" },
    "GET /secret-store/info": { enabled: false, label: "OpenBao", base_path: null, path_rules: "" },
  };
}

/** "Show SSH keys" on the run form with every kind of result open (the axe test and the layout check). */
export function sshKeysShown(long = "") {
  return sshKeyPreview({
    commit: "0123456789abcdef0123456789abcdef01234567",
    sources: [
      previewKeySource({
        task: `team keys${long}`,
        url: `https://keys.example.com/jdoe-example${long}.keys`,
        keys: [
          previewKey({ comment: `alice@${long}example.com` }),
          previewKey({
            type: "sk-ecdsa-sha2-nistp256@openssh.com",
            fingerprint: "SHA256:Ocb1bTJGLqjcBHzK3kwTB3PBDRoQ4Y8r8qWZcpTqtzE",
            comment: null,
          }),
          previewKey({ type: "ssh-dss", fingerprint: null, supported: false, note: "DSA keys aren't supported" }),
        ],
        other_lines: 2,
        truncated: true,
      }),
      previewKeySource({ task: "old keys", item: 2, removes: true, url: null, defaults: [`github_user${long.replaceAll("-", "_")}`] }),
      previewKeySource({ status: "depends", reason: `depends on github_user${long.replaceAll("-", "_")}`, url: null, keys: [] }),
      previewKeySource({ status: "hidden", reason: "admin_key is hidden: retype it to preview", url: null, keys: [] }),
      previewKeySource({
        origin: "extra_vars",
        play: null,
        task: null,
        variable: `keys_url${long.replaceAll("-", "_")}`,
        url: `https://git${long}.example.com/team.keys`,
        status: "refused",
        reason: "not a reachable public https address",
        keys: [],
      }),
    ],
    notes: ["Tasks in roles and included files aren't read."],
  });
}

// Enough data for every page to render its full content.
export const PAGE_ROUTES: Routes = {
  "GET /auth/passkeys": [
    passkey({ last_used_at: "2026-10-14T09:00:00Z" }),
    passkey({ id: 2, name: "A-very-long-passkey-name-without-any-spaces-for-wrapping-checks", synced: true }),
  ],
  "GET /playbooks": [playbook()],
  "GET /playbooks/:id": playbook(),
  "GET /inventories": [inventory()],
  "GET /inventories/:id": inventory(),
  "GET /inventories/:id/sources": [],
  "GET /inventories/:id/targets": targets(),
  "GET /inventories/:id/snapshot": null,
  // Long names and fingerprints must wrap, not scroll the page sideways.
  "GET /inventories/:id/egress": egressSettings({
    restricted: true,
    extras: [
      {
        target: "a-very-long-mirror-host-name-for-wrapping-checks.packages.example.com",
        ports: [[443, 443]],
        note: "mirror",
      },
    ],
  }),
  "GET /inventories/:id/host-keys": hostKeys({
    keys: [
      hostKey(),
      hostKey({
        id: 2,
        name: "[2001:db8:85a3:0:0:8a2e:370:7334]:2222",
        source: "paste",
        confirmed: true,
        created_by: "admin",
        hosts: ["a-rather-long-inventory-host-name.datacenter-one.example.com"],
      }),
    ],
  }),
  "GET /inventories/:id/graph": graph(),
  "GET /inventories/:id/hosts": { total: 1, hosts: [mergedHost()] },
  "GET /credentials": [credential()],
  "GET /vault-passwords": [vaultPassword()],
  "GET /runs": [run()],
  "GET /stats": { queued: 1, running: 0, succeeded_24h: 12, failed_24h: 1, workers_online: 2 },
  "GET /runs/:id": run({
    status: "failed",
    status_reason: "SSH host key changed for web1.example",
    host_keys_learned: 1,
    host_key_problems: [
      {
        host: "web1.example",
        problem: "changed",
        name: "[2001:db8:85a3:0:0:8a2e:370:7334]:2222",
        key_type: "ED25519",
        presented: "SHA256:lb3T+CbqsTi3pCqDEQBmfHd/c/jIK875yJAZ+F10Eyo",
      },
    ],
  }),
  "GET /runs/:id/hosts": runHosts({
    hosts: ["web1", "web2"],
    tasks: [
      hostTask({ name: "install", results: { web1: { status: "changed", changed: true, msg: null }, web2: { status: "ok", changed: false, msg: null } } }),
    ],
  }),
  "POST /runs/ssh-keys": sshKeysShown(),
  "GET /run-templates": [runTemplate(), runTemplate({ id: 4, name: "Broken", missing: ["credential"] })],
  "GET /projects": [{ id: 1, name: "Default", description: null, created_at: "2026-10-05T12:00:00Z", my_role: "admin" }],
  "GET /projects/:id/git-sources": [gitSource()],
  "GET /users": [],
  "GET /audit": {
    items: [
      auditEvent(),
      auditEvent({
        id: 2,
        action: "auth.login",
        actor_username: "a-very-long-username-for-layout",
        outcome: "failure",
        project_id: null,
        target_type: null,
        target_id: null,
        target_name: null,
        detail: null,
      }),
      auditEvent({
        id: 3,
        action: "inventory.egress.update",
        outcome: "denied",
        target_type: "inventory",
        target_id: 1,
        target_name: "a-very-long-inventory-name-for-wrapping-checks",
        ip: "2001:db8:85a3:0:0:8a2e:370:7334",
        detail: { url: "https://a-very-long-mirror-host-name-for-wrapping-checks.packages.example.com/simple/" },
      }),
    ],
    total: 3,
  },
  "GET /workers": [],
  "GET /secret-store/status": { enabled: false, label: "OpenBao", url: null, ok: null, reachable: null, sealed: null, version: null, token_ttl: null, error_kind: null, error: null, checked_at: null, last_ok_at: null },
  "GET /notifications/catalog": CATALOG,
  "GET /notifications/channels": [],
  "GET /projects/:id/notifications/channels": [],
  "GET /galaxy/requirements": { content: "" },
  "GET /galaxy/installed": { collections: [], roles: [] },
  "GET /galaxy/installs": [],
};

/** Each page and the name of its <h1>. */
export const PAGES: [string, string | RegExp][] = [
  ["/", "Dashboard"],
  ["/account", "Account"],
  ["/playbooks", "Playbooks"],
  ["/playbooks/1", "Edit playbook"],
  ["/inventories", "Inventories"],
  ["/inventories/1", "lab"],
  ["/inventories/1/graph", "Group graph"],
  ["/inventories/1/graph?view=diagram&group=web", "Group graph"],
  ["/credentials", "Credentials"],
  ["/vault", "Vault"],
  ["/galaxy", "Galaxy"],
  ["/runs", "Runs"],
  ["/runs/new", "New run"],
  ["/runs/7", /site\.yml →\s+lab/],
  ["/runs/7?view=hosts", /site\.yml →\s+lab/],
  ["/templates", "Templates"],
  ["/users", "Users"],
  ["/audit", "Audit log"],
  ["/workers", "Workers"],
  ["/notifications", "Notifications"],
  ["/projects", "Projects"],
];
