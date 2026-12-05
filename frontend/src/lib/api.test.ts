import { afterEach, describe, expect, it, vi } from "vitest";

import { api, ApiError, errorDetailText } from "./api";

describe("errorDetailText", () => {
  it("keeps plain text as it is", () => {
    expect(errorDetailText("Inventory name already exists", "Bad Request")).toBe("Inventory name already exists");
    expect(errorDetailText("", "Bad Request")).toBe("");
  });

  it("names the field of each form error", () => {
    const detail = [
      { type: "string_too_long", loc: ["body", "name"], msg: "String should have at most 255 characters" },
    ];
    expect(errorDetailText(detail, "Unprocessable Content")).toBe("name: String should have at most 255 characters");
  });

  it("joins nested paths with dots and several errors with semicolons", () => {
    const detail = [
      { type: "string_too_long", loc: ["body", "extras", 0, "target"], msg: "String should have at most 255 characters" },
      { type: "missing", loc: ["query", "project_id"], msg: "Field required" },
      { type: "int_parsing", loc: ["path", "run_id"], msg: "Input should be a valid integer" },
    ];
    expect(errorDetailText(detail, "Unprocessable Content")).toBe(
      "extras.0.target: String should have at most 255 characters; project_id: Field required; " +
        "run_id: Input should be a valid integer",
    );
  });

  it("shows only the message for an error about the whole form, without the Value error prefix", () => {
    const detail = [{ type: "value_error", loc: ["body"], msg: "Value error, give either password or store_path" }];
    expect(errorDetailText(detail, "Unprocessable Content")).toBe("give either password or store_path");
    expect(errorDetailText([{ msg: "Value error, no location" }], "x")).toBe("no location");
  });

  it("falls back to the status text for anything else", () => {
    const malformed = [
      [{ loc: ["body", {}, "name"], msg: "String should have at most 255 characters" }],
      [{ loc: "body.name", msg: "String should have at most 255 characters" }],
      [{ loc: ["body", null], msg: "Field required" }],
      [{ loc: null, msg: "Value error, an explicit null location" }],
      [{ loc: ["body", "name"], msg: "fine" }, { loc: { field: "name" }, msg: "not fine" }],
    ];
    for (const detail of [
      undefined,
      null,
      42,
      {},
      { msg: "an object" },
      [],
      [{ loc: ["body", "name"] }],
      ["text"],
      [null],
      ...malformed,
    ]) {
      expect(errorDetailText(detail, "Unprocessable Content")).toBe("Unprocessable Content");
    }
  });
});

/** Every request gets this answer (`body` undefined: one that isn't JSON). */
function answer(status: number, statusText: string, body: unknown) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(body === undefined ? "not json" : JSON.stringify(body), { status, statusText })),
  );
}

describe("request errors", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("turns a form error into readable text", async () => {
    answer(422, "Unprocessable Content", {
      detail: [{ type: "string_too_long", loc: ["body", "name"], msg: "String should have at most 255 characters" }],
    });
    const error = await api.health().catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(422);
    expect((error as ApiError).message).toBe("name: String should have at most 255 characters");
  });

  it("keeps a plain message, and uses the status text without a readable body", async () => {
    answer(409, "Conflict", { detail: "That passkey is already registered" });
    await expect(api.health()).rejects.toThrow("That passkey is already registered");
    answer(500, "Internal Server Error", undefined);
    await expect(api.health()).rejects.toThrow("Internal Server Error");
  });
});
