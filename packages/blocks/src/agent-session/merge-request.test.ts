/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { describe, expect, it } from "vitest";
import type { TWorkItemMergeRequest, TWorkItemMergeRequestEvent } from "@plane/types";
import { countMergeRequestsByState, mergeRequestRef, pipelineHeadSha, repoName, shortSha } from "./merge-request";

const event = (
  id: string,
  kind: TWorkItemMergeRequestEvent["kind"],
  occurredAt: string,
  data: Record<string, unknown> = {}
): TWorkItemMergeRequestEvent => ({ id, kind, occurred_at: occurredAt, actor: "", data }) as TWorkItemMergeRequestEvent;

const run = (id: string, occurredAt: string, data: Record<string, unknown> = {}) =>
  event(id, "ci.finished", occurredAt, { scope: "pipeline", status: "passed", runId: id, ...data });

const mergeRequest = (
  events: TWorkItemMergeRequestEvent[],
  overrides: Partial<TWorkItemMergeRequest> = {}
): TWorkItemMergeRequest => ({
  id: "mr",
  provider: "gitlab",
  repo: "vtc/core/wallet",
  number: 1,
  url: "",
  title: "",
  branch: "",
  draft: false,
  state: "open",
  pipeline_status: "",
  pipeline_url: "",
  head_sha: "9be41d2c0ffee0000000000000000000000000000",
  opened_at: null,
  merged_at: null,
  closed_at: null,
  events,
  validated: false,
  ...overrides,
});

describe("shortSha", () => {
  it("keeps the first seven characters", () => {
    expect(shortSha("9be41d2c0ffee")).toBe("9be41d2");
  });

  it("returns an empty string for a missing sha", () => {
    expect(shortSha("")).toBe("");
    expect(shortSha(null)).toBe("");
    expect(shortSha(undefined)).toBe("");
  });
});

describe("mergeRequestRef", () => {
  it("uses ! for a GitLab merge request and # for a GitHub pull request", () => {
    expect(mergeRequestRef("gitlab", 128)).toBe("!128");
    expect(mergeRequestRef("github", 9)).toBe("#9");
  });
});

describe("repoName", () => {
  it("returns the last part of the repository path", () => {
    expect(repoName("vtc/core-services/x10.fun.wallet-service")).toBe("x10.fun.wallet-service");
    expect(repoName("plane")).toBe("plane");
  });

  it("ignores a trailing slash", () => {
    expect(repoName("vtc/nt/")).toBe("nt");
  });
});

describe("countMergeRequestsByState", () => {
  it("counts merge requests per state", () => {
    const counts = countMergeRequestsByState([
      mergeRequest([], { state: "merged" }),
      mergeRequest([], { state: "merged" }),
      mergeRequest([], { state: "open" }),
      mergeRequest([], { state: "closed" }),
    ]);

    expect(counts).toEqual({ open: 1, merged: 2, closed: 1 });
  });

  it("returns zero counts for no merge requests", () => {
    expect(countMergeRequestsByState([])).toEqual({ open: 0, merged: 0, closed: 0 });
  });
});

describe("pipelineHeadSha", () => {
  it("gives the head sha to the last run when nothing was pushed after it", () => {
    const last = run("8847", "2026-12-14T10:35:00Z");
    const mr = mergeRequest([event("p", "pushed", "2026-12-14T10:31:00Z"), last]);

    expect(pipelineHeadSha(mr, last)).toBe("9be41d2");
  });

  it("gives no sha to an older run, because the head moved since", () => {
    const older = run("8841", "2026-12-14T10:03:00Z", { status: "failed" });
    const mr = mergeRequest([older, event("p", "pushed", "2026-12-14T10:31:00Z"), run("8847", "2026-12-14T10:35:00Z")]);

    expect(pipelineHeadSha(mr, older)).toBe("");
  });

  it("gives no sha to the last run when a push came after it", () => {
    const last = run("8847", "2026-12-14T10:35:00Z");
    const mr = mergeRequest([last, event("p", "pushed", "2026-12-14T10:40:00Z")]);

    expect(pipelineHeadSha(mr, last)).toBe("");
  });

  it("ignores job results that come after the run", () => {
    const last = run("8847", "2026-12-14T10:35:00Z");
    const mr = mergeRequest([last, run("job", "2026-12-14T10:36:00Z", { scope: "job" })]);

    expect(pipelineHeadSha(mr, last)).toBe("9be41d2");
  });

  it("gives no sha when the merge request has no head sha", () => {
    const last = run("8847", "2026-12-14T10:35:00Z");

    expect(pipelineHeadSha(mergeRequest([last], { head_sha: "" }), last)).toBe("");
  });
});
