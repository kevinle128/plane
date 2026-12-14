/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { describe, expect, it } from "vitest";
import type {
  TWorkItemMergeRequest,
  TWorkItemMergeRequestEvent,
  TWorkItemSession,
  TWorkItemTimeline,
} from "@plane/types";
import { summarizeImplementation } from "./implementation-summary";

const session = (id: string, startedAt: string, user: { id: string; name: string } | null, userName = "Guest") =>
  ({
    session_id: id,
    user: user ? { id: user.id, display_name: user.name, avatar_url: null } : null,
    user_name: user?.name ?? userName,
    user_email: null,
    harness: "Claude Code",
    repo: "plane",
    purpose: "implement",
    state: "completed",
    started_at: startedAt,
    ended_at: null,
    turns: 1,
    recap: null,
    recap_at: null,
  }) satisfies TWorkItemSession;

const event = (
  id: string,
  kind: TWorkItemMergeRequestEvent["kind"],
  occurredAt: string,
  data: Record<string, unknown> = {}
): TWorkItemMergeRequestEvent => ({ id, kind, occurred_at: occurredAt, actor: "", data }) as TWorkItemMergeRequestEvent;

const mergeRequest = (
  id: string,
  state: TWorkItemMergeRequest["state"],
  events: TWorkItemMergeRequestEvent[]
): TWorkItemMergeRequest => ({
  id,
  provider: "gitlab",
  repo: "vtc/core/wallet",
  number: 1,
  url: "",
  title: "",
  branch: "",
  draft: false,
  state,
  pipeline_status: "",
  pipeline_url: "",
  head_sha: "",
  opened_at: null,
  merged_at: null,
  closed_at: null,
  events,
});

const KEVIN = { id: "u1", name: "Kevin" };
const MINH = { id: "u2", name: "Minh" };

describe("summarizeImplementation", () => {
  it("returns null when the work item has no merge request and no session", () => {
    expect(
      summarizeImplementation({
        sessions: [],
        merge_requests: [],
        state_changes: [
          {
            id: "c",
            reason: "session_started",
            to_state_name: "",
            session_id: null,
            created_at: "2026-12-14T09:00:00Z",
          },
        ],
      })
    ).toBeNull();
  });

  it("counts merge requests by state, sessions and the people who ran them", () => {
    const timeline: TWorkItemTimeline = {
      sessions: [
        session("s1", "2026-12-14T09:12:00Z", KEVIN),
        session("s2", "2026-12-14T10:45:00Z", MINH),
        session("s3", "2026-12-14T13:40:00Z", KEVIN),
      ],
      state_changes: [],
      merge_requests: [mergeRequest("a", "merged", []), mergeRequest("b", "open", [])],
    };

    const summary = summarizeImplementation(timeline);

    expect(summary?.mergeRequestCounts).toEqual({ open: 1, merged: 1, closed: 0 });
    expect(summary?.sessionCount).toBe(3);
    expect(summary?.peopleCount).toBe(2);
  });

  it("counts guests without a Plane user by their name", () => {
    const timeline: TWorkItemTimeline = {
      sessions: [
        session("s1", "2026-12-14T09:00:00Z", null, "guest-a"),
        session("s2", "2026-12-14T09:10:00Z", null, "guest-a"),
        session("s3", "2026-12-14T09:20:00Z", null, "guest-b"),
      ],
      state_changes: [],
      merge_requests: [],
    };

    expect(summarizeImplementation(timeline)?.peopleCount).toBe(2);
  });

  it("takes the last activity from merge request events and sessions, not from automatic state changes", () => {
    const timeline: TWorkItemTimeline = {
      sessions: [session("s1", "2026-12-14T09:12:00Z", KEVIN)],
      state_changes: [
        {
          id: "d",
          reason: "merge_requests_done",
          to_state_name: "Done",
          session_id: null,
          created_at: "2026-12-14T11:52:00Z",
        },
      ],
      merge_requests: [mergeRequest("a", "merged", [event("m", "merged", "2026-12-14T11:52:00Z")])],
    };

    expect(summarizeImplementation(timeline)?.lastActivity).toEqual({ at: "2026-12-14T11:52:00Z", kind: "merged" });
  });

  it("names a pipeline result and a session as the last activity", () => {
    const pipelineLast: TWorkItemTimeline = {
      sessions: [session("s1", "2026-12-14T09:12:00Z", KEVIN)],
      state_changes: [],
      merge_requests: [
        mergeRequest("a", "open", [
          event("r", "ci.finished", "2026-12-14T10:03:00Z", { scope: "pipeline", status: "failed" }),
        ]),
      ],
    };
    const sessionLast: TWorkItemTimeline = {
      ...pipelineLast,
      sessions: [session("s1", "2026-12-14T12:00:00Z", KEVIN)],
    };

    expect(summarizeImplementation(pipelineLast)?.lastActivity?.kind).toBe("pipeline");
    expect(summarizeImplementation(sessionLast)?.lastActivity).toEqual({ at: "2026-12-14T12:00:00Z", kind: "session" });
  });

  it("ignores events that the timeline does not show", () => {
    const timeline: TWorkItemTimeline = {
      sessions: [],
      state_changes: [],
      merge_requests: [
        mergeRequest("a", "open", [
          event("o", "opened", "2026-12-14T10:00:00Z"),
          event("j", "ci.finished", "2026-12-14T10:05:00Z", { scope: "job", status: "failed" }),
        ]),
      ],
    };

    expect(summarizeImplementation(timeline)?.lastActivity).toEqual({ at: "2026-12-14T10:00:00Z", kind: "opened" });
  });

  it("has no last activity when no row of the timeline has a time", () => {
    const timeline: TWorkItemTimeline = {
      sessions: [],
      state_changes: [],
      merge_requests: [mergeRequest("a", "open", [])],
    };

    expect(summarizeImplementation(timeline)?.lastActivity).toBeNull();
  });
});
