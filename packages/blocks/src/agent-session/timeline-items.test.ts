/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { describe, expect, it } from "vitest";
import type {
  TWorkItemAutoStateChange,
  TWorkItemMergeRequest,
  TWorkItemMergeRequestEvent,
  TWorkItemOcrRun,
  TWorkItemSession,
  TWorkItemTimeline,
} from "@plane/types";
import { buildTimelineItems, isShownMergeRequestEvent, showsValidatedBadge } from "./timeline-items";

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

const change = (
  id: string,
  createdAt: string,
  reason: TWorkItemAutoStateChange["reason"] = "session_started"
): TWorkItemAutoStateChange => ({
  id,
  reason,
  to_state_name: reason === "session_started" ? "In Progress" : "Done",
  session_id: null,
  created_at: createdAt,
});

const event = (
  id: string,
  kind: TWorkItemMergeRequestEvent["kind"],
  occurredAt: string,
  data: Record<string, unknown> = {}
): TWorkItemMergeRequestEvent =>
  ({ id, kind, occurred_at: occurredAt, actor: "kevin", data }) as TWorkItemMergeRequestEvent;

const pipeline = (id: string, occurredAt: string, data: Record<string, unknown> = {}) =>
  event(id, "ci.finished", occurredAt, { scope: "pipeline", status: "passed", runId: "8847", ...data });

const mergeRequest = (id: string, events: TWorkItemMergeRequestEvent[]): TWorkItemMergeRequest => ({
  id,
  provider: "gitlab",
  repo: "vtc/core/wallet",
  number: 128,
  url: "https://gitlab.example.test/vtc/core/wallet/-/merge_requests/128",
  title: "Fix rounding",
  branch: "fix/NT-42-rounding",
  draft: false,
  state: "open",
  pipeline_status: "",
  pipeline_url: "",
  head_sha: "",
  opened_at: null,
  merged_at: null,
  closed_at: null,
  events,
  validated: false,
});

const ocrRun = (id: string, startedAt: string | null, overrides: Partial<TWorkItemOcrRun> = {}): TWorkItemOcrRun => ({
  id,
  chain_id: `chain-${id}`,
  merge_request_id: "mr1",
  provider: "gitlab",
  repo: "vtc/core/wallet",
  number: 128,
  url: "",
  rounds: 1,
  max_rounds: 3,
  result: "passed",
  reason: "",
  head_sha: "9be41d2",
  validated: false,
  started_at: startedAt,
  finished_at: null,
  steps: [],
  ...overrides,
});

const empty: TWorkItemTimeline = { sessions: [], state_changes: [], merge_requests: [], ocr_runs: [] };

const keys = (timeline: TWorkItemTimeline, order: "asc" | "desc") =>
  buildTimelineItems(timeline, order).map((item) => item.key);

describe("buildTimelineItems", () => {
  const timeline: TWorkItemTimeline = {
    ...empty,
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
      ...empty,
      sessions: [session("a", "2026-12-14T09:12:00Z")],
      state_changes: [change("c1", "2026-12-14T09:12:00Z")],
    };

    expect(keys(same, "asc")).toEqual(["auto-state-c1", "session-a"]);
  });

  it("returns an empty list for an empty timeline", () => {
    expect(buildTimelineItems(empty, "asc")).toEqual([]);
  });

  it("keeps a session without a readable start time instead of dropping it", () => {
    const odd: TWorkItemTimeline = { ...empty, sessions: [session("x", null)] };

    expect(keys(odd, "asc")).toEqual(["session-x"]);
  });

  it("does not change the input", () => {
    const before = JSON.stringify(timeline);

    buildTimelineItems(timeline, "desc");

    expect(JSON.stringify(timeline)).toBe(before);
  });
});

describe("buildTimelineItems with merge requests", () => {
  it("orders merge request events with sessions and state changes by time", () => {
    const timeline: TWorkItemTimeline = {
      ...empty,
      sessions: [session("s1", "2026-12-14T09:12:00Z")],
      state_changes: [change("c1", "2026-12-14T09:12:00Z")],
      merge_requests: [
        mergeRequest("mr1", [
          event("e1", "pushed", "2026-12-14T09:58:00Z", { after: "a3f9c21" }),
          event("e2", "opened", "2026-12-14T10:01:00Z"),
          pipeline("e3", "2026-12-14T10:03:00Z"),
        ]),
      ],
    };

    expect(keys(timeline, "asc")).toEqual([
      "auto-state-c1",
      "session-s1",
      "merge-request-mr1-e1",
      "merge-request-mr1-e2",
      "merge-request-mr1-e3",
    ]);
  });

  it("interleaves the events of two merge requests by time", () => {
    const timeline: TWorkItemTimeline = {
      ...empty,
      merge_requests: [
        mergeRequest("a", [
          event("a1", "opened", "2026-12-14T10:00:00Z"),
          event("a2", "merged", "2026-12-14T11:40:00Z"),
        ]),
        mergeRequest("b", [
          event("b1", "opened", "2026-12-14T11:22:00Z"),
          event("b2", "merged", "2026-12-14T11:52:00Z"),
        ]),
      ],
    };

    expect(keys(timeline, "asc")).toEqual([
      "merge-request-a-a1",
      "merge-request-b-b1",
      "merge-request-a-a2",
      "merge-request-b-b2",
    ]);
  });

  it("puts the automatic Done row after the merge that caused it when the times are equal", () => {
    const timeline: TWorkItemTimeline = {
      ...empty,
      // The Done row is listed first, so only the tie rule can move it after the merge.
      state_changes: [change("done", "2026-12-14T11:52:00Z", "merge_requests_done")],
      merge_requests: [mergeRequest("mr1", [event("m", "merged", "2026-12-14T11:52:00Z")])],
    };

    expect(keys(timeline, "asc")).toEqual(["merge-request-mr1-m", "auto-state-done"]);
    expect(keys(timeline, "desc")).toEqual(["auto-state-done", "merge-request-mr1-m"]);
  });

  it("puts the automatic Done row after a close at the same time", () => {
    const timeline: TWorkItemTimeline = {
      ...empty,
      state_changes: [change("done", "2026-12-14T12:05:00Z", "merge_requests_done")],
      merge_requests: [mergeRequest("mr1", [event("c", "closed", "2026-12-14T12:05:00Z")])],
    };

    expect(keys(timeline, "asc")).toEqual(["merge-request-mr1-c", "auto-state-done"]);
  });

  it("drops pipeline results that are not a whole run, or neither passed nor failed", () => {
    const timeline: TWorkItemTimeline = {
      ...empty,
      merge_requests: [
        mergeRequest("mr1", [
          pipeline("job", "2026-12-14T10:00:00Z", { scope: "job" }),
          pipeline("cancelled", "2026-12-14T10:01:00Z", { status: "cancelled" }),
          pipeline("skipped", "2026-12-14T10:02:00Z", { status: "skipped" }),
          pipeline("failed", "2026-12-14T10:03:00Z", { status: "failed" }),
          pipeline("workflow", "2026-12-14T10:04:00Z", { scope: "workflow" }),
        ]),
      ],
    };

    expect(keys(timeline, "asc")).toEqual(["merge-request-mr1-failed", "merge-request-mr1-workflow"]);
  });

  it("drops event kinds that the timeline does not show", () => {
    const comment = { id: "x", kind: "comment", occurred_at: "2026-12-14T10:00:00Z", actor: "", data: {} };
    const timeline: TWorkItemTimeline = {
      ...empty,
      merge_requests: [
        mergeRequest("mr1", [
          comment as unknown as TWorkItemMergeRequestEvent,
          event("o", "opened", "2026-12-14T10:01:00Z"),
        ]),
      ],
    };

    expect(keys(timeline, "asc")).toEqual(["merge-request-mr1-o"]);
  });

  it("accepts a timeline without the merge request list", () => {
    const legacy = {
      sessions: [session("a", "2026-12-14T09:00:00Z")],
      state_changes: [],
    } as unknown as TWorkItemTimeline;

    expect(keys(legacy, "asc")).toEqual(["session-a"]);
  });
});

describe("buildTimelineItems with OCR runs", () => {
  it("places one OCR block per run by its start time", () => {
    const timeline: TWorkItemTimeline = {
      ...empty,
      sessions: [session("s1", "2026-12-14T09:12:00Z")],
      merge_requests: [
        mergeRequest("mr1", [
          pipeline("e1", "2026-12-14T10:03:00Z", { status: "failed" }),
          pipeline("e2", "2026-12-14T10:35:00Z"),
        ]),
      ],
      ocr_runs: [ocrRun("late", "2026-12-14T11:31:00Z"), ocrRun("early", "2026-12-14T10:04:00Z")],
    };

    expect(keys(timeline, "asc")).toEqual([
      "session-s1",
      "merge-request-mr1-e1",
      "ocr-run-early",
      "merge-request-mr1-e2",
      "ocr-run-late",
    ]);
    expect(keys(timeline, "desc")).toEqual([
      "ocr-run-late",
      "merge-request-mr1-e2",
      "ocr-run-early",
      "merge-request-mr1-e1",
      "session-s1",
    ]);
  });

  it("gives the OCR block its run", () => {
    const run = ocrRun("r1", "2026-12-14T10:04:00Z");
    const [item] = buildTimelineItems({ ...empty, ocr_runs: [run] }, "asc");

    expect(item).toEqual({ kind: "ocr_run", key: "ocr-run-r1", at: Date.parse("2026-12-14T10:04:00Z"), run });
  });

  it("keeps a run without a readable start time", () => {
    expect(keys({ ...empty, ocr_runs: [ocrRun("x", null)] }, "asc")).toEqual(["ocr-run-x"]);
  });

  it("accepts a timeline without the OCR run list", () => {
    const legacy = { ...empty, ocr_runs: undefined } as unknown as TWorkItemTimeline;

    expect(buildTimelineItems(legacy, "asc")).toEqual([]);
  });
});

describe("showsValidatedBadge", () => {
  const itemOf = (timeline: TWorkItemTimeline) => buildTimelineItems(timeline, "asc")[0];

  it("shows the badge on a passed OCR run that the API marks validated", () => {
    expect(
      showsValidatedBadge(itemOf({ ...empty, ocr_runs: [ocrRun("r", "2026-12-14T10:04:00Z", { validated: true })] }))
    ).toBe(true);
  });

  it("does not show the badge on an older passed run, a run that did not pass, or a running run", () => {
    for (const run of [
      ocrRun("old", "2026-12-14T10:04:00Z", { validated: false }),
      ocrRun("np", "2026-12-14T10:04:00Z", { result: "needs_person", validated: true }),
      ocrRun("run", "2026-12-14T10:04:00Z", { result: "", validated: true }),
    ]) {
      expect(showsValidatedBadge(itemOf({ ...empty, ocr_runs: [run] }))).toBe(false);
    }
  });

  it("shows the badge on the merge row of a validated merge request", () => {
    const mr = { ...mergeRequest("mr1", [event("m", "merged", "2026-12-14T11:40:00Z")]), validated: true };

    expect(showsValidatedBadge(itemOf({ ...empty, merge_requests: [mr] }))).toBe(true);
  });

  it("never shows the badge on the pipeline row or the other merge request rows", () => {
    const mr = {
      ...mergeRequest("mr1", [
        event("o", "opened", "2026-12-14T10:01:00Z"),
        event("p", "pushed", "2026-12-14T10:31:00Z"),
        pipeline("c", "2026-12-14T10:35:00Z"),
      ]),
      validated: true,
    };

    for (const item of buildTimelineItems({ ...empty, merge_requests: [mr] }, "asc")) {
      expect(showsValidatedBadge(item)).toBe(false);
    }
  });

  it("does not show the badge on the merge row of a merge request that is not validated", () => {
    const mr = mergeRequest("mr1", [event("m", "merged", "2026-12-14T11:40:00Z")]);

    expect(showsValidatedBadge(itemOf({ ...empty, merge_requests: [mr] }))).toBe(false);
  });

  it("does not show the badge on sessions or automatic state changes", () => {
    expect(showsValidatedBadge(itemOf({ ...empty, sessions: [session("s", "2026-12-14T09:00:00Z")] }))).toBe(false);
    expect(showsValidatedBadge(itemOf({ ...empty, state_changes: [change("c", "2026-12-14T09:00:00Z")] }))).toBe(false);
  });
});

describe("isShownMergeRequestEvent", () => {
  it("shows opened, pushed, merged and closed events", () => {
    for (const kind of ["opened", "pushed", "merged", "closed"] as const) {
      expect(isShownMergeRequestEvent(event("e", kind, "2026-12-14T10:00:00Z"))).toBe(true);
    }
  });

  it("shows a pipeline or workflow run that passed or failed", () => {
    expect(isShownMergeRequestEvent(pipeline("e", "2026-12-14T10:00:00Z"))).toBe(true);
    expect(
      isShownMergeRequestEvent(pipeline("e", "2026-12-14T10:00:00Z", { status: "failed", scope: "workflow" }))
    ).toBe(true);
  });

  it("hides a single job or status check", () => {
    expect(isShownMergeRequestEvent(pipeline("e", "2026-12-14T10:00:00Z", { scope: "status" }))).toBe(false);
    expect(isShownMergeRequestEvent(pipeline("e", "2026-12-14T10:00:00Z", { scope: "suite" }))).toBe(false);
  });
});
