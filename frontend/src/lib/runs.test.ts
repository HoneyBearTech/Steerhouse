import { describe, expect, it } from "vitest";

import { formatAge } from "./runs";

function date(iso: string, options: Intl.DateTimeFormatOptions) {
  return new Date(iso).toLocaleDateString(undefined, options);
}

describe("formatAge", () => {
  const now = new Date("2026-12-01T12:00:00Z").getTime();
  const ago = (ms: number) => new Date(now - ms).toISOString();

  it("says how long ago, in the largest whole unit", () => {
    expect(formatAge(ago(20_000), now)).toBe("just now");
    expect(formatAge(ago(5 * 60_000), now)).toBe("5 min ago");
    expect(formatAge(ago(3 * 3_600_000 + 59 * 60_000), now)).toBe("3 h ago");
    expect(formatAge(ago(26 * 3_600_000), now)).toBe("1 day ago");
    expect(formatAge(ago(6 * 86_400_000), now)).toBe("6 days ago");
  });

  it("gives the date from a week on, with the year only when it isn't this year", () => {
    expect(formatAge("2026-11-03T12:00:00Z", now)).toBe(date("2026-11-03T12:00:00Z", { month: "short", day: "numeric" }));
    expect(formatAge("2025-06-30T12:00:00Z", now)).toBe(
      date("2025-06-30T12:00:00Z", { month: "short", day: "numeric", year: "numeric" }),
    );
  });

  it("treats a time a little in the future (clock skew) as just now", () => {
    expect(formatAge(ago(-30_000), now)).toBe("just now");
  });
});
