/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { describe, expect, it } from "vitest";
import type { TWorkItemAutoStateChange, TWorkItemSession, TWorkItemTimeline } from "@plane/types";
import { buildTimelineItems } from "./timeline-items";

const session = (id: string, startedAt: string | null): TWorkItemSession => ({
  session_id: id,
  user: null,
  user_name: "Dev",
  user_email: null,
  harness: "Claude Code",
  repo: "plane",
  purpose: "implement",
  state: "active",
  started_at: startedAt,
  ended_at: null,
  turns: 1,
  recap: null,
  recap_at: null,
});

const change = (id: string, createdAt: string): TWorkItemAutoStateChange => ({
  id,
  reason: "session_started",
  to_state_name: "In Progress",
  session_id: null,
  created_at: createdAt,
});

const keys = (timeline: TWorkItemTimeline, order: "asc" | "desc") =>
  buildTimelineItems(timeline, order).map((item) => item.key);

describe("buildTimelineItems", () => {
  const timeline: TWorkItemTimeline = {
    sessions: [session("b", "2026-12-14T11:00:00Z"), session("a", "2026-12-14T09:00:00Z")],
    state_changes: [change("c1", "2026-12-14T10:00:00Z")],
  };

  it("merges sessions and automatic changes by time, oldest first", () => {
    expect(keys(timeline, "asc")).toEqual(["session-a", "auto-state-c1", "session-b"]);
  });

  it("reverses the list for the descending sort", () => {
    expect(keys(timeline, "desc")).toEqual(["session-b", "auto-state-c1", "session-a"]);
  });

  it("puts the state change before the session that caused it when the times are equal", () => {
    const same: TWorkItemTimeline = {
      sessions: [session("a", "2026-12-14T09:12:00Z")],
      state_changes: [change("c1", "2026-12-14T09:12:00Z")],
    };

    expect(keys(same, "asc")).toEqual(["auto-state-c1", "session-a"]);
  });

  it("returns an empty list for an empty timeline", () => {
    expect(buildTimelineItems({ sessions: [], state_changes: [] }, "asc")).toEqual([]);
  });

  it("keeps a session without a readable start time instead of dropping it", () => {
    const odd: TWorkItemTimeline = { sessions: [session("x", null)], state_changes: [] };

    expect(keys(odd, "asc")).toEqual(["session-x"]);
  });

  it("does not change the input", () => {
    const before = JSON.stringify(timeline);

    buildTimelineItems(timeline, "desc");

    expect(JSON.stringify(timeline)).toBe(before);
  });
});
