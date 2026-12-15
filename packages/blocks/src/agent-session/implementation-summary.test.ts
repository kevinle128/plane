/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { describe, expect, it } from "vitest";
import type {
  TWorkItemMergeRequest,
  TWorkItemMergeRequestEvent,
  TWorkItemOcrRun,
  TWorkItemOcrStep,
  TWorkItemSession,
  TWorkItemTimeline,
} from "@plane/types";
import { implementationSessionsLabel, summarizeImplementation } from "./implementation-summary";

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
  validated: false,
});

const ocrStep = (round: number, step: TWorkItemOcrStep["step"]): TWorkItemOcrStep => ({
  round,
  step,
  harness: step === "review" ? "Codex" : "Claude Code",
  session_id: `ses_${round}_${step}`,
  session_ids: [`ses_${round}_${step}`],
  status: "done",
  started_at: "2026-12-14T10:04:00Z",
  finished_at: "2026-12-14T10:08:00Z",
  findings: 0,
  fixed: null,
  commit_sha: "",
  commit_url: "",
  report_only: false,
});

const ocrRun = (id: string, startedAt: string, steps: TWorkItemOcrStep[]): TWorkItemOcrRun => ({
  id,
  chain_id: id,
  merge_request_id: "a",
  provider: "gitlab",
  repo: "vtc/core/wallet",
  number: 1,
  url: "",
  rounds: 1,
  max_rounds: 3,
  result: "passed",
  reason: "",
  head_sha: "",
  validated: false,
  started_at: startedAt,
  finished_at: null,
  steps,
});

const KEVIN = { id: "u1", name: "Kevin" };
const MINH = { id: "u2", name: "Minh" };

describe("summarizeImplementation", () => {
  it("returns null when the work item has no merge request and no session", () => {
    expect(
      summarizeImplementation({
        sessions: [],
        merge_requests: [],
        ocr_runs: [],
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
      ocr_runs: [],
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
      ocr_runs: [],
      merge_requests: [],
    };

    expect(summarizeImplementation(timeline)?.peopleCount).toBe(2);
  });

  it("takes the last activity from merge request events and sessions, not from automatic state changes", () => {
    const timeline: TWorkItemTimeline = {
      sessions: [session("s1", "2026-12-14T09:12:00Z", KEVIN)],
      ocr_runs: [],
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
      ocr_runs: [],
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
      ocr_runs: [],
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
      ocr_runs: [],
      merge_requests: [mergeRequest("a", "open", [])],
    };

    expect(summarizeImplementation(timeline)?.lastActivity).toBeNull();
  });

  it("counts the OCR steps as OCR bot sessions next to the people's sessions", () => {
    const timeline: TWorkItemTimeline = {
      sessions: [session("s1", "2026-12-14T09:12:00Z", KEVIN), session("s2", "2026-12-14T10:45:00Z", MINH)],
      state_changes: [],
      merge_requests: [mergeRequest("a", "merged", []), mergeRequest("b", "merged", [])],
      ocr_runs: [
        ocrRun("r1", "2026-12-14T10:04:00Z", [ocrStep(1, "review"), ocrStep(1, "fix"), ocrStep(2, "review")]),
        ocrRun("r2", "2026-12-14T11:31:00Z", [ocrStep(1, "review")]),
      ],
    };

    const summary = summarizeImplementation(timeline);

    expect(summary?.sessionCount).toBe(6);
    expect(summary?.peopleCount).toBe(2);
    expect(summary?.ocrSessionCount).toBe(4);
  });

  it("keeps the sessions count unchanged and counts no OCR bot session without OCR runs", () => {
    const timeline: TWorkItemTimeline = {
      sessions: [session("s1", "2026-12-14T09:12:00Z", KEVIN), session("s2", "2026-12-14T10:45:00Z", KEVIN)],
      state_changes: [],
      merge_requests: [],
      ocr_runs: [],
    };

    const summary = summarizeImplementation(timeline);

    expect(summary?.sessionCount).toBe(2);
    expect(summary?.peopleCount).toBe(1);
    expect(summary?.ocrSessionCount).toBe(0);
  });

  it("gives a work item with only OCR runs the card", () => {
    const timeline: TWorkItemTimeline = {
      sessions: [],
      state_changes: [],
      merge_requests: [],
      ocr_runs: [ocrRun("r1", "2026-12-14T10:04:00Z", [ocrStep(1, "review")])],
    };

    expect(summarizeImplementation(timeline)).toEqual({
      mergeRequestCounts: { open: 0, merged: 0, closed: 0 },
      sessionCount: 1,
      peopleCount: 0,
      ocrSessionCount: 1,
      lastActivity: { at: "2026-12-14T10:04:00Z", kind: "ocr" },
    });
  });

  it("names an OCR block as the last activity when it started last", () => {
    const timeline: TWorkItemTimeline = {
      sessions: [session("s1", "2026-12-14T09:12:00Z", KEVIN)],
      state_changes: [],
      merge_requests: [mergeRequest("a", "open", [event("o", "opened", "2026-12-14T10:01:00Z")])],
      ocr_runs: [ocrRun("r1", "2026-12-14T10:04:00Z", [])],
    };

    expect(summarizeImplementation(timeline)?.lastActivity).toEqual({ at: "2026-12-14T10:04:00Z", kind: "ocr" });
  });

  it("accepts a timeline without the OCR run list", () => {
    const legacy = {
      sessions: [session("s1", "2026-12-14T09:12:00Z", KEVIN)],
      state_changes: [],
      merge_requests: [],
    } as unknown as TWorkItemTimeline;

    expect(summarizeImplementation(legacy)?.ocrSessionCount).toBe(0);
  });
});

describe("implementationSessionsLabel", () => {
  it("names the people and the OCR bot sessions when the work item has OCR sessions", () => {
    expect(implementationSessionsLabel({ peopleCount: 2, ocrSessionCount: 4 })).toEqual({
      key: "work_item_timeline.implementation.people_ocr",
      params: { people: 2, bots: 4 },
    });
    expect(implementationSessionsLabel({ peopleCount: 0, ocrSessionCount: 1 })).toEqual({
      key: "work_item_timeline.implementation.people_ocr",
      params: { people: 0, bots: 1 },
    });
  });

  it("keeps the people text without OCR sessions", () => {
    expect(implementationSessionsLabel({ peopleCount: 2, ocrSessionCount: 0 })).toEqual({
      key: "work_item_timeline.implementation.people",
      params: { count: 2 },
    });
  });

  it("has no label without people and without OCR sessions", () => {
    expect(implementationSessionsLabel({ peopleCount: 0, ocrSessionCount: 0 })).toBeNull();
  });
});
