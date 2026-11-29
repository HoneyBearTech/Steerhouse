import { within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { setEditorText } from "@/test/editor";
import { reply } from "@/test/fake-api";
import {
  credential,
  inventory,
  playbook,
  previewKey,
  previewKeySource,
  run,
  runTemplate,
  sshKeyPreview,
  targets,
  vaultPassword,
} from "@/test/fixtures";
import { renderApp } from "@/test/render";

const FORM = {
  "GET /playbooks": [playbook(), playbook({ id: 2, name: "other.yml" })],
  "GET /inventories": [inventory()],
  "GET /credentials": [credential()],
  "GET /vault-passwords": [vaultPassword()],
  "GET /inventories/:id/targets": targets(),
};
const PREVIEW = "POST /runs/ssh-keys";

const TWO_KEYS = sshKeyPreview({
  sources: [
    previewKeySource({
      keys: [
        previewKey(),
        previewKey({ type: "ssh-rsa", fingerprint: "SHA256:Ocb1bTJGLqjcBHzK3kwTB3PBDRoQ4Y8r8qWZcpTqtzE", comment: "bob@example.org" }),
      ],
    }),
  ],
});

async function openForm(routes: Record<string, unknown> = {}, url = "/runs/new?playbook=1") {
  const app = renderApp(url, { routes: { ...FORM, ...routes } });
  await app.screen.findByRole("button", { name: "Show SSH keys" });
  // The panel starts afresh whenever the extra vars change: always look the button up again.
  const show = () => app.screen.getByRole("button", { name: "Show SSH keys" });
  return { ...app, show, editor: app.screen.getByRole("textbox", { name: "Extra vars (JSON)" }) };
}

describe("the SSH key preview on the run form", () => {
  it("shows the keys the playbook would install, with these extra vars", async () => {
    const { api, user, screen, show, editor } = await openForm({ [PREVIEW]: TWO_KEYS });
    setEditorText(editor, '{"github_user": "jdoe-example"}');
    await user.click(show());

    const section = await screen.findByRole("region", { name: "SSH keys" });
    expect(screen.getByText("2 keys from 1 task.")).toBeInTheDocument();
    expect(api.requests(PREVIEW)[0]?.body).toEqual({ playbook_id: 1, extra_vars: { github_user: "jdoe-example" } });
    const sources = within(section).getByRole("list", { name: "Where the keys come from" });
    expect(within(sources).getByText("Play 1 · team keys")).toBeInTheDocument();
    expect(within(sources).getByText("https://keys.example.com/jdoe-example.keys")).toBeInTheDocument();
    const keys = within(sources).getByRole("list", { name: "Keys installed" });
    expect(within(keys).getAllByRole("listitem")).toHaveLength(2);
    expect(within(keys).getByText("SHA256:Ocb1bTJGLqjcBHzK3kwTB3PBDRoQ4Y8r8qWZcpTqtzE")).toBeInTheDocument();
    expect(within(keys).getByText(/bob@example\.org/)).toBeInTheDocument();
    expect(within(section).getByText(/The target host reads the keys again/)).toBeInTheDocument();
  });

  it("fetches nothing until pressed, also for a template or a run filled in", async () => {
    for (const url of ["/runs/new?template=3", "/runs/new?from_run=7", "/runs/new?playbook=1"]) {
      const { api, show, unmount, screen } = await openForm(
        {
          "GET /run-templates/:id": runTemplate({ extra_vars: { github_user: "jdoe-example" } }),
          "GET /runs/:id": run({ extra_vars: { github_user: "jdoe-example" } }),
          [PREVIEW]: TWO_KEYS,
        },
        url,
      );
      if (url.includes("from_run")) await screen.findByText("Filled in from run #7.");
      if (url.includes("template")) await screen.findByText(/From the template/);
      expect(show()).toBeEnabled();
      expect(api.requests(PREVIEW)).toHaveLength(0);
      unmount();
    }
  });

  it("says when nothing was found, and why keys can't be shown", async () => {
    const { user, screen, show } = await openForm({
      [PREVIEW]: sshKeyPreview({
        sources: [
          previewKeySource({ status: "depends", reason: "depends on github_user", keys: [], url: null }),
          previewKeySource({
            task: "remove old",
            removes: true,
            item: 2,
            url: "https://git.example.com/old.keys",
            status: "refused",
            reason: "not a reachable public https address",
            keys: [],
          }),
          previewKeySource({ origin: "extra_vars", variable: "keys_url", play: null, task: null, keys: [], other_lines: 3, truncated: true }),
          previewKeySource({
            task: "legacy",
            keys: [previewKey({ type: "ssh-dss", fingerprint: null, supported: false, note: "DSA keys aren't supported" })],
          }),
        ],
        notes: ["Tasks in roles and included files aren't read."],
        commit: "0123456789abcdef",
      }),
    });
    await user.click(show());
    expect(await screen.findByText("1 key from 1 task; 2 can't be shown.")).toBeInTheDocument();
    expect(screen.getByText("Can't be shown before the run: depends on github_user.")).toBeInTheDocument();
    expect(screen.getByText("Play 1 · remove old (item 2)")).toBeInTheDocument();
    expect(screen.getByText(/removes these keys/)).toBeInTheDocument();
    expect(screen.getByText("Can't be shown: not a reachable public https address.")).toBeInTheDocument();
    expect(screen.getByText("Named in the extra vars: keys_url")).toBeInTheDocument();
    expect(screen.getByText("No keys found.")).toBeInTheDocument();
    expect(screen.getByText("3 lines that aren't keys were skipped.")).toBeInTheDocument();
    expect(screen.getByText("List cut off: only the start was read.")).toBeInTheDocument();
    expect(screen.getByText("Not supported: DSA keys aren't supported.")).toBeInTheDocument();
    expect(screen.getByText("Tasks in roles and included files aren't read.")).toBeInTheDocument();
    expect(screen.getByText(/Read at commit 01234567\./)).toBeInTheDocument();
  });

  it("says when the playbook has no authorized_key tasks", async () => {
    const { user, screen, show } = await openForm({ [PREVIEW]: sshKeyPreview({ sources: [] }) });
    await user.click(show());
    expect(await screen.findByText("No authorized_key tasks found in this playbook.")).toBeInTheDocument();
  });

  it("counts keys from extra vars and skipped lines in the singular", async () => {
    const { user, screen, show } = await openForm({
      [PREVIEW]: sshKeyPreview({
        sources: [
          previewKeySource(),
          previewKeySource({ origin: "extra_vars", variable: "team_keys", other_lines: 1 }),
          previewKeySource({ task: null, play: null, url: null, keys: [] }),
        ],
      }),
    });
    await user.click(show());
    expect(await screen.findByText("2 keys from 1 task and 1 extra var.")).toBeInTheDocument();
    expect(screen.getByText("1 line that isn't a key was skipped.")).toBeInTheDocument();
    expect(screen.getByText("Play · task")).toBeInTheDocument();
  });

  it("sends masked values as typed and shows them as hidden", async () => {
    const { api, user, screen, show } = await openForm(
      {
        "GET /runs/:id": run({ extra_vars: { admin_key: "[REDACTED]" } }),
        [PREVIEW]: sshKeyPreview({
          sources: [previewKeySource({ status: "hidden", reason: "admin_key is hidden: retype it to preview", keys: [], url: null })],
        }),
      },
      "/runs/new?from_run=7",
    );
    await screen.findByText(/Some extra vars show \[REDACTED\]/);
    await user.click(show());
    expect(await screen.findByText("Hidden: admin_key is hidden: retype it to preview.")).toBeInTheDocument();
    expect(api.requests(PREVIEW)[0]?.body).toEqual({ playbook_id: 1, extra_vars: { admin_key: "[REDACTED]" } });
    expect(screen.getByText("No keys found; 1 can't be shown.")).toBeInTheDocument();
  });

  it("says which unknown variables a default stood in for", async () => {
    const { user, screen, show } = await openForm({
      [PREVIEW]: sshKeyPreview({
        sources: [
          previewKeySource({ defaults: ["github_user"] }),
          previewKeySource({ task: "more", defaults: ["team", "site"] }),
        ],
      }),
    });
    await user.click(show());
    expect(
      await screen.findByText("Uses the default for github_user: if the inventory sets it, the run uses that instead."),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Uses the default for team, site: if the inventory sets them, the run uses that instead."),
    ).toBeInTheDocument();
  });

  it("says when the server is busy with other previews", async () => {
    const { user, screen, show } = await openForm({
      [PREVIEW]: reply(503, { detail: "Other SSH key previews are running; try again in a moment" }),
    });
    await user.click(show());
    expect(await screen.findByText("Other SSH key previews are running; try again in a moment")).toBeInTheDocument();
    expect(show()).toBeEnabled();
  });

  it("shows refusals, the throttle included", async () => {
    const { api, user, screen, show } = await openForm({
      [PREVIEW]: reply(429, { detail: "Too many previews; try again in a minute" }),
    });
    await user.click(show());
    expect(await screen.findByText("Too many previews; try again in a minute")).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "SSH keys" })).not.toBeInTheDocument();
    api.set({ [PREVIEW]: reply(404, { detail: "Playbook not found" }) });
    await user.click(show());
    expect(await screen.findByText("Playbook not found")).toBeInTheDocument();
    expect(screen.queryByText(/Too many previews/)).not.toBeInTheDocument();
  });

  it("clears the result as soon as the extra vars or the playbook change", async () => {
    const { user, screen, show, editor } = await openForm({ [PREVIEW]: TWO_KEYS });
    await user.click(show());
    await screen.findByRole("region", { name: "SSH keys" });
    setEditorText(editor, '{"github_user": "someone-else"}');
    expect(screen.queryByRole("region", { name: "SSH keys" })).not.toBeInTheDocument();
    expect(screen.queryByText("2 keys from 1 task.")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Show SSH keys" }));
    await screen.findByRole("region", { name: "SSH keys" });
    await user.click(screen.getByLabelText("Playbook"));
    await user.click(await screen.findByRole("option", { name: "other.yml" }));
    expect(screen.queryByRole("region", { name: "SSH keys" })).not.toBeInTheDocument();
  });

  it("drops an answer that arrives after the extra vars changed", async () => {
    let answer: ((value: unknown) => void) | undefined;
    const { user, screen, show, editor } = await openForm({
      [PREVIEW]: () => new Promise((resolve) => (answer = resolve)),
    });
    await user.click(show());
    expect(await screen.findByText("Looking up the SSH keys…")).toBeInTheDocument();
    expect(show()).toBeDisabled();
    setEditorText(editor, '{"github_user": "changed"}');
    answer?.(TWO_KEYS);
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(screen.queryByRole("region", { name: "SSH keys" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Show SSH keys" })).toBeEnabled();
  });

  it("needs a playbook and extra vars that are a JSON object", async () => {
    const { screen, show, editor } = await openForm();
    expect(show()).toBeEnabled();
    for (const text of ["[1, 2]", "not json", "null", '"text"']) {
      setEditorText(editor, text);
      expect(screen.getByRole("button", { name: "Show SSH keys" })).toBeDisabled();
      expect(screen.getByText("The extra vars must be a JSON object to look up SSH keys.")).toBeInTheDocument();
    }
  });

  it("asks for a playbook first when none is picked", async () => {
    const { screen } = renderApp("/runs/new", { routes: { ...FORM } });
    expect(await screen.findByRole("button", { name: "Show SSH keys" })).toBeDisabled();
    expect(screen.getByText("Pick a playbook to see the SSH keys it would install.")).toBeInTheDocument();
  });

  it("starting a run never waits for it", async () => {
    const { api, user, screen } = await openForm({ "POST /runs": run({ id: 9 }), "GET /runs/:id": run({ id: 9 }) });
    await user.click(screen.getByRole("button", { name: "Start run" }));
    await screen.findByText(/^(Live )?[Oo]utput$/);
    expect(api.requests("POST /runs")).toHaveLength(1);
    expect(api.requests(PREVIEW)).toHaveLength(0);
  });
});
