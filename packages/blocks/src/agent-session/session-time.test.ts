/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { describe, expect, it } from "vitest";
import { formatSessionDuration, formatSessionRange } from "./session-time";

// Local-time dates keep the expectations independent of the time zone of the machine.
const at = (day: number, hours: number, minutes: number) => new Date(2026, 11, day, hours, minutes);
const options = { nowLabel: "now", locale: "en-US" };

describe("formatSessionRange", () => {
  it("shows both ends of a finished session", () => {
    expect(formatSessionRange(at(14, 9, 12), at(14, 9, 58), at(14, 12, 0), options)).toBe("09:12 – 09:58");
  });

  it("shows the now label while the session has no end", () => {
    expect(formatSessionRange(at(14, 14, 2), null, at(14, 14, 8), options)).toBe("14:02 – now");
  });

  it("shows now again for a session that went from completed back to active", () => {
    expect(formatSessionRange(at(14, 9, 0), undefined, at(14, 9, 30), options)).toBe("09:00 – now");
  });

  it("puts a short date before each end when the ends fall on different days", () => {
    expect(formatSessionRange(at(14, 23, 30), at(15, 0, 20), at(15, 8, 0), options)).toBe(
      "Dec 14 23:30 – Dec 15 00:20"
    );
  });

  it("puts the short date before the start when an open session started on an earlier day", () => {
    expect(formatSessionRange(at(14, 23, 30), null, at(15, 8, 0), options)).toBe("Dec 14 23:30 – now");
  });
});

describe("formatSessionDuration", () => {
  it("shows minutes under an hour", () => {
    expect(formatSessionDuration(at(14, 9, 12), at(14, 9, 58), at(14, 12, 0))).toBe("46m");
  });

  it("shows hours and minutes", () => {
    expect(formatSessionDuration(at(14, 9, 0), at(14, 10, 5), at(14, 12, 0))).toBe("1h 5m");
  });

  it("runs to now while the session has no end", () => {
    expect(formatSessionDuration(at(14, 14, 2), null, at(14, 14, 8))).toBe("6m");
  });

  it("is never negative and shows 0m under a minute", () => {
    expect(formatSessionDuration(at(14, 10, 0), at(14, 9, 0), at(14, 12, 0))).toBe("0m");
    expect(formatSessionDuration(at(14, 10, 0), new Date(2026, 11, 14, 10, 0, 40), at(14, 12, 0))).toBe("0m");
  });

  it("shows 0m for an unreadable time", () => {
    expect(formatSessionDuration("not a date", null, at(14, 12, 0))).toBe("0m");
  });
});
