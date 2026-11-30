import { describe, expect, it } from "vitest";

import {
  dayHeading,
  dayKey,
  formatClock,
  formatDuration,
  formatInZone,
  formatRelative,
  formatTime,
  zoneLabel
} from "./time";

const MELBOURNE = "Australia/Melbourne";

// 25 Nov 2026 15:00 UTC is 10:00 ET (EST, UTC-5).
const NOW = new Date("2026-11-25T15:00:00Z");

describe("formatTime", () => {
  it("shows today's times as ET clock time with a relative time", () => {
    expect(formatTime("2026-11-25T14:52:00Z", NOW)).toEqual({
      text: "09:52 ET",
      relative: "8m ago"
    });
    expect(formatTime("2026-11-25T15:03:00Z", NOW)).toEqual({
      text: "10:03 ET",
      relative: "in 3m"
    });
  });

  it("uses the ET date, not the UTC date, to decide what is today", () => {
    // 04:30 UTC on 25 Nov is 23:30 ET on 24 Nov.
    expect(formatTime("2026-11-25T04:30:00Z", NOW)).toEqual({
      text: "Nov 24 23:30 ET",
      relative: null
    });
  });

  it("shows earlier dates with month and day, and other years with the year", () => {
    expect(formatTime("2026-11-23T19:32:00Z", NOW).text).toBe("Nov 23 14:32 ET");
    expect(formatTime("2025-07-04T13:00:00Z", NOW).text).toBe("Jul 4, 2025 09:00 ET");
  });

  it("follows daylight saving time", () => {
    // 1 Jul is EDT, UTC-4.
    expect(formatTime("2026-07-01T22:30:00Z", NOW).text).toBe("Jul 1 18:30 ET");
  });
});

describe("other zones", () => {
  it("shows Melbourne time with AEDT in summer and AEST in winter", () => {
    // 21:05 UTC on 25 Nov is 08:05 AEDT (UTC+11) on 26 Nov.
    expect(formatTime("2026-11-25T21:05:00Z", new Date("2026-11-25T22:00:00Z"), MELBOURNE)).toEqual(
      {
        text: "08:05 AEDT",
        relative: "55m ago"
      }
    );
    expect(formatTime("2026-11-24T21:05:00Z", NOW, MELBOURNE).text).toBe("Nov 25 08:05 AEDT");
    expect(formatTime("2026-07-01T21:05:00Z", NOW, MELBOURNE).text).toBe("Jul 2 07:05 AEST");
  });

  it("switches label at the end of daylight saving (03:00 AEDT on 5 Apr 2026)", () => {
    expect(zoneLabel(new Date("2026-04-04T15:59:00Z"), MELBOURNE)).toBe("AEDT");
    expect(zoneLabel(new Date("2026-04-04T16:01:00Z"), MELBOURNE)).toBe("AEST");
    expect(zoneLabel(new Date("2026-04-04T16:01:00Z"), "America/New_York")).toBe("ET");
  });

  it("gives the full moment in another zone for hover text", () => {
    expect(formatInZone("2026-11-26T21:05:00Z", "America/New_York")).toBe("Nov 26 16:05 ET");
    expect(formatInZone("2026-11-26T21:05:00Z", MELBOURNE)).toBe("Nov 27 08:05 AEDT");
  });
});

describe("formatRelative", () => {
  it.each([
    [30, "<1m ago"],
    [8 * 60, "8m ago"],
    [3 * 3600 + 59, "3h ago"],
    [2 * 86400, "2d ago"],
    [-90, "in 1m"]
  ])("%i seconds ago reads %s", (secondsAgo, expected) => {
    expect(formatRelative(new Date(NOW.getTime() - secondsAgo * 1000), NOW)).toBe(expected);
  });
});

describe("formatDuration", () => {
  it.each([
    [0.4, "0.4s"],
    [3.44, "3.4s"],
    [125, "2m 5s"],
    [3780, "1h 3m"]
  ])("%f seconds reads %s", (seconds, expected) => {
    expect(formatDuration(seconds)).toBe(expected);
  });
});

describe("day headings", () => {
  it("names today and yesterday, then the weekday and date, with the year only when it differs", () => {
    expect(dayHeading("2026-11-25T14:52:00Z", NOW)).toBe("Today · Wed, Nov 25");
    expect(dayHeading("2026-11-24T21:10:00Z", NOW)).toBe("Yesterday · Tue, Nov 24");
    expect(dayHeading("2026-11-20T21:05:00Z", NOW)).toBe("Fri, Nov 20");
    expect(dayHeading("2025-12-04T15:00:00Z", NOW)).toBe("Thu, Dec 4, 2025");
  });

  it("groups by the calendar day in the zone shown", () => {
    // 04:30 UTC on 21 Nov is 23:30 ET on the 20th, but 15:30 AEDT on the 21st.
    expect(dayKey("2026-11-21T04:30:00Z")).toBe("2026-11-20");
    expect(dayKey("2026-11-21T04:30:00Z", MELBOURNE)).toBe("2026-11-21");
    expect(dayHeading("2026-11-21T04:30:00Z", NOW, MELBOURNE)).toBe("Sat, Nov 21");
  });

  it("finds yesterday across a daylight-saving change", () => {
    // US clocks went back on Sunday 1 Nov 2026; that day had 25 hours in ET.
    const monday = new Date("2026-11-02T15:00:00Z");
    expect(dayHeading("2026-11-01T04:30:00Z", monday)).toBe("Yesterday · Sun, Nov 1");
    expect(dayHeading("2026-11-01T03:30:00Z", monday)).toBe("Sat, Oct 31");
  });

  it("gives the clock time alone, with a relative time only for today", () => {
    expect(formatClock("2026-11-25T14:52:00Z", NOW)).toEqual({
      text: "09:52 ET",
      relative: "8m ago"
    });
    expect(formatClock("2026-11-20T21:05:00Z", NOW)).toEqual({ text: "16:05 ET", relative: null });
  });
});
