import { within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { reply } from "@/test/fake-api";
import { adminUser, passkey, playbook, run, viewerUser } from "@/test/fixtures";
import { renderApp } from "@/test/render";
import { ASSERTED, CREATION_OPTIONS, fakeCredentials, REQUEST_OPTIONS } from "@/test/webauthn";

const DASHBOARD = {
  "GET /playbooks": [playbook()],
  "GET /inventories": [],
  "GET /credentials": [],
  "GET /runs": [run(), run({ id: 8 })],
  "GET /run-templates": [],
  "GET /stats": { queued: 0, running: 1, succeeded_24h: 5, failed_24h: 2, workers_online: 3 },
};

describe("sign-in", () => {
  it("sends a signed-out visitor to the login page and signs them in", async () => {
    const { api, user, screen } = renderApp("/runs", { user: null, routes: DASHBOARD });
    await screen.findByText("Sign in to run playbooks against your infrastructure.");
    api.set({ "POST /auth/login": adminUser(), "GET /auth/me": adminUser() });

    await user.type(screen.getByLabelText("Username"), "admin");
    await user.type(screen.getByLabelText("Password"), "s3cret");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    // Signing in lands on the dashboard.
    expect(await screen.findByRole("heading", { level: 1, name: "Dashboard" })).toBeInTheDocument();
    expect(api.requests("POST /auth/login")[0]?.body).toEqual({ username: "admin", password: "s3cret" });
  });

  it("says the API couldn't be reached when a request gets no answer", async () => {
    const { user, screen } = renderApp("/login", {
      user: null,
      routes: {
        "POST /auth/login": () => {
          throw new TypeError("Failed to fetch");
        },
      },
    });
    await user.type(await screen.findByLabelText("Username"), "admin");
    await user.type(screen.getByLabelText("Password"), "pw");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The Steerhouse API couldn't be reached. Check that the backend is running.",
    );
  });

  it("shows the server's reason when the password is wrong", async () => {
    const { user, screen } = renderApp("/login", {
      user: null,
      routes: { "POST /auth/login": reply(401, { detail: "Invalid username or password" }) },
    });
    await user.type(await screen.findByLabelText("Username"), "admin");
    await user.type(screen.getByLabelText("Password"), "nope");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByText("Invalid username or password")).toBeInTheDocument();
  });

  it("asks for a second factor, and accepts a recovery code instead", async () => {
    const { api, user, screen } = renderApp("/login", {
      user: null,
      routes: { "POST /auth/login": { mfa_required: true }, ...DASHBOARD },
    });
    await user.type(await screen.findByLabelText("Username"), "admin");
    await user.type(screen.getByLabelText("Password"), "s3cret");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    await screen.findByText("Two-factor login is on for this account.");
    await user.click(screen.getByRole("button", { name: /recovery code/i }));
    api.set({ "POST /auth/login/mfa": adminUser(), "GET /auth/me": adminUser() });
    await user.type(screen.getByLabelText("Recovery code"), "abcde-12345");
    await user.click(screen.getByRole("button", { name: /verify|sign in|continue/i }));

    await screen.findByRole("heading", { level: 1, name: "Dashboard" });
    expect(api.requests("POST /auth/login/mfa")[0]?.body).toEqual({ recovery_code: "abcde-12345" });
  });

  it("offers the configured single sign-on providers and explains SSO errors", async () => {
    const { screen } = renderApp("/login?sso_error=not_linked", {
      user: null,
      routes: {
        "GET /auth/providers": { oidc: { enabled: true, label: "Keycloak" }, github: { enabled: true, label: "GitHub" } },
      },
    });
    expect(await screen.findByRole("button", { name: "Sign in with Keycloak" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Sign in with GitHub" })).toBeInTheDocument();
    expect(screen.getByText(/No Steerhouse account is linked/)).toBeInTheDocument();
  });

  it("offers one button per OpenID Connect provider, each to its own login URL", async () => {
    const assign = vi.fn();
    vi.stubGlobal("location", { ...window.location, assign });
    try {
      const { user, screen } = renderApp("/login", {
        user: null,
        routes: {
          "GET /auth/providers": {
            oidc: { enabled: true, label: "Keycloak" },
            oidc_providers: [
              { slug: "keycloak", label: "Keycloak" },
              { slug: "google", label: "Google" },
            ],
            github: { enabled: false, label: "GitHub" },
          },
        },
      });
      await user.click(await screen.findByRole("button", { name: "Sign in with Google" }));
      expect(assign).toHaveBeenCalledWith(expect.stringMatching(/\/auth\/oidc\/google\/login$/));
      await user.click(screen.getByRole("button", { name: "Sign in with Keycloak" }));
      expect(assign).toHaveBeenLastCalledWith(expect.stringMatching(/\/auth\/oidc\/keycloak\/login$/));
      expect(screen.queryByRole("button", { name: "Sign in with GitHub" })).not.toBeInTheDocument();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("uses the provider called oidc for a server that only sends the single provider", async () => {
    const assign = vi.fn();
    vi.stubGlobal("location", { ...window.location, assign });
    try {
      const { user, screen } = renderApp("/login", {
        user: null,
        routes: { "GET /auth/providers": { oidc: { enabled: true, label: "SSO" }, github: { enabled: false } } },
      });
      await user.click(await screen.findByRole("button", { name: "Sign in with SSO" }));
      expect(assign).toHaveBeenCalledWith(expect.stringMatching(/\/auth\/oidc\/oidc\/login$/));
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("explains a GitHub sign-in refused by the org or team allow-list", async () => {
    const { screen } = renderApp("/login?sso_error=not_allowed", {
      user: null,
      routes: { "GET /auth/providers": { oidc: { enabled: false }, github: { enabled: true, label: "GitHub" } } },
    });
    expect(await screen.findByText(/isn't in an organization or team allowed here/)).toBeInTheDocument();
  });

  it("finishes with a passkey, offering only the account's other methods", async () => {
    const { get } = fakeCredentials();
    get.mockRejectedValueOnce(new DOMException("cancelled", "NotAllowedError"));
    const { api, user, screen } = renderApp("/login", {
      user: null,
      routes: {
        "POST /auth/login": { mfa_required: true, methods: ["passkey", "recovery_code"] },
        "POST /auth/login/mfa/passkey/options": { options: REQUEST_OPTIONS },
        ...DASHBOARD,
      },
    });
    await user.type(await screen.findByLabelText("Username"), "admin");
    await user.type(screen.getByLabelText("Password"), "s3cret");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    const usePasskey = await screen.findByRole("button", { name: "Use a passkey" });
    expect(screen.queryByRole("button", { name: "Use an authenticator code" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Use a recovery code instead" })).toBeInTheDocument();
    await user.click(usePasskey);
    expect(await screen.findByText(/prompt was closed or timed out/)).toBeInTheDocument();

    api.set({ "POST /auth/login/mfa/passkey": adminUser(), "GET /auth/me": adminUser() });
    await user.click(screen.getByRole("button", { name: "Use a passkey" }));
    await screen.findByRole("heading", { level: 1, name: "Dashboard" });
    expect(api.requests("POST /auth/login/mfa/passkey/options")).toHaveLength(2);
    expect(api.requests("POST /auth/login/mfa/passkey")[0]?.body).toEqual({ credential: ASSERTED });
  });

  it("falls back to codes where the browser has no passkeys", async () => {
    const { user, screen } = renderApp("/login", {
      user: null,
      routes: { "POST /auth/login": { mfa_required: true, methods: ["totp", "passkey", "recovery_code"] } },
    });
    await user.type(await screen.findByLabelText("Username"), "admin");
    await user.type(screen.getByLabelText("Password"), "s3cret");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByLabelText("Authentication code")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Use a passkey" })).not.toBeInTheDocument();
  });
});

describe("required two-factor setup", () => {
  it("holds an admin on the setup screen until a second factor is saved", async () => {
    fakeCredentials();
    const held = adminUser({ two_factor_setup_required: true });
    const { api, user, screen } = renderApp("/runs", {
      user: held,
      routes: {
        ...DASHBOARD,
        "GET /auth/providers": {
          oidc: { enabled: false, label: "SSO" },
          github: { enabled: false, label: "GitHub" },
          passkeys: { enabled: true, origin: window.location.origin },
        },
        "POST /auth/passkeys/registration/options": { options: CREATION_OPTIONS },
        "POST /auth/passkeys": { passkey: passkey(), recovery_codes: ["aaaaa-11111"] },
      },
    });
    expect(await screen.findByRole("heading", { level: 1, name: "Set up two-factor login" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { level: 1, name: "Runs" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Sign out" })).toBeInTheDocument();

    await user.click(await screen.findByRole("button", { name: "Add a passkey" }));
    await user.type(screen.getByLabelText("Current password", { selector: "#passkey-password" }), "pw");
    api.set({
      "GET /auth/passkeys": [passkey()],
      "GET /auth/me": adminUser({ passkey_count: 1, two_factor_enabled: true }),
    });
    await user.click(screen.getByRole("button", { name: "Add passkey" }));
    // The codes stay up until they're saved, then the page they asked for opens.
    expect(await screen.findByText("aaaaa-11111")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "I've saved them" }));
    expect(await screen.findByRole("heading", { level: 1, name: "Runs" })).toBeInTheDocument();
  });
});

describe("dashboard", () => {
  it("shows the counts, what's running, recent failures and the latest runs", async () => {
    const { api, screen } = renderApp("/", {
      routes: {
        ...DASHBOARD,
        "GET /runs": ({ query }: { query: URLSearchParams }) => {
          const status = query.getAll("status");
          if (status.includes("running")) return [run({ id: 10, status: "running", finished_at: null })];
          // One failure from today, one from long before the last 7 days.
          if (status.includes("failed")) {
            return [run({ id: 9, status: "failed", finished_at: new Date().toISOString() }), run({ id: 6, status: "failed" })];
          }
          return [run(), run({ id: 8 })];
        },
      },
    });
    const running = await screen.findByRole("region", { name: "Running now" });
    expect(await within(running).findByText("#10")).toBeInTheDocument();
    const failures = screen.getByRole("region", { name: "Failures in the last 7 days" });
    expect(await within(failures).findByText("#9")).toBeInTheDocument();
    expect(within(failures).queryByText("#6")).not.toBeInTheDocument();
    const latest = screen.getByRole("region", { name: "Latest runs" });
    expect(await within(latest).findByText("#8")).toBeInTheDocument();
    expect(within(latest).getByRole("link", { name: "All runs" })).toHaveAttribute("href", "/runs");
    const counts = await screen.findByText((_, el) => el?.tagName === "P" && el.textContent?.startsWith("1 running") === true);
    expect(counts).toHaveTextContent("1 running, 0 queued · last 24 hours: 5 succeeded, 2 failed · 3 workers online");
    expect(screen.getByText("2 failed")).toHaveClass("text-status-failed");
    // The counts come from one small request, not from downloading every list.
    expect(api.requests("GET /playbooks")).toHaveLength(0);
    expect(api.requests("GET /stats")[0]?.query.toString()).toBe("project_id=1");
    expect(screen.getByRole("link", { name: "New run" })).toHaveAttribute("href", "/runs/new");
    const requests = api.requests("GET /runs").map((r) => r.query.toString());
    expect(requests).toEqual(expect.arrayContaining(["project_id=1&status=failed&status=timed_out&limit=5", "project_id=1&limit=8", "project_id=1&status=queued&status=running&limit=20"]));
  });

  it("says when nothing is running or failed, and when the API is unreachable", async () => {
    const { screen } = renderApp("/", { user: viewerUser(), routes: { ...DASHBOARD, "GET /runs": [] } });
    expect(await screen.findByText("Nothing is running or waiting to run.")).toBeInTheDocument();
    expect(screen.getByText("No failed or timed-out runs in the last 7 days.")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "New run" })).not.toBeInTheDocument();
    expect(screen.queryByText("No worker is online, so queued runs won't start.")).not.toBeInTheDocument();
    const broken = renderApp("/", {
      routes: {
        ...DASHBOARD,
        "GET /runs": () => {
          throw new TypeError("Failed to fetch");
        },
      },
    });
    expect(await broken.screen.findByRole("alert")).toHaveTextContent(
      "The Steerhouse API couldn't be reached. Check that the backend is running, then reload the page.",
    );
  });

  it("warns when runs are queued and no worker is online", async () => {
    const { screen } = renderApp("/", {
      routes: { ...DASHBOARD, "GET /stats": { queued: 2, running: 0, succeeded_24h: 0, failed_24h: 0, workers_online: 0 } },
    });
    expect(await screen.findByText("No worker is online, so queued runs won't start.")).toBeInTheDocument();
    expect(screen.getByText((_, el) => el?.tagName === "P" && el.textContent?.endsWith("0 workers online") === true)).toBeInTheDocument();
    expect(screen.getByText("0 failed")).not.toHaveClass("text-status-failed");
  });

  it("says which runs and counts couldn't be loaded instead of loading forever", async () => {
    const { screen } = renderApp("/", {
      routes: { ...DASHBOARD, "GET /runs": reply(500, { detail: "boom" }), "GET /stats": reply(500, { detail: "boom" }) },
    });
    // The API answered, so it isn't "unreachable": say what it said.
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("The runs couldn't be loaded. boom.");
    expect(alert).not.toHaveTextContent("couldn't be reached");
    for (const name of ["Running now", "Failures in the last 7 days", "Latest runs"]) {
      const section = screen.getByRole("region", { name });
      expect(await within(section).findByText("These runs couldn't be loaded.")).toBeInTheDocument();
      expect(within(section).queryByText("Loading…")).not.toBeInTheDocument();
    }
    expect(await screen.findByText("The run counts couldn't be loaded.")).toBeInTheDocument();
    expect(screen.queryByText("Loading counts…")).not.toBeInTheDocument();
  });
});
