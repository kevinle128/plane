/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { describe, expect, it } from "vitest";
import type { TOcrDelivery, TWorkItemOcrRun, TWorkItemOcrStep } from "@plane/types";
import {
  getOcrRunState,
  groupOcrRounds,
  ocrDeliveryParts,
  ocrRunSummary,
  ocrStepResult,
  ocrStepStatus,
} from "./ocr-run";

const ocrStep = (overrides: Partial<TWorkItemOcrStep> = {}): TWorkItemOcrStep => ({
  round: 1,
  step: "review",
  harness: "Codex",
  session_id: "ses_1",
  session_ids: ["ses_1"],
  status: "done",
  started_at: "2026-12-14T10:04:00Z",
  finished_at: "2026-12-14T10:08:00Z",
  findings: 0,
  fixed: null,
  commit_sha: "",
  commit_url: "",
  report_only: false,
  ...overrides,
});

const ocrRun = (overrides: Partial<TWorkItemOcrRun> = {}): TWorkItemOcrRun => ({
  id: "run1",
  chain_id: "chain1",
  merge_request_id: "mr1",
  provider: "gitlab",
  repo: "vtc/core/wallet",
  number: 128,
  url: "https://gitlab.example.test/vtc/core/wallet/-/merge_requests/128",
  rounds: 1,
  max_rounds: 3,
  result: "passed",
  reason: "",
  head_sha: "9be41d2c0ffee",
  validated: false,
  started_at: "2026-12-14T10:04:00Z",
  finished_at: "2026-12-14T10:38:00Z",
  steps: [],
  ...overrides,
});

describe("getOcrRunState", () => {
  it("maps each result to its badge state", () => {
    expect(getOcrRunState(ocrRun({ result: "" }))).toBe("reviewing");
    expect(getOcrRunState(ocrRun({ result: "passed" }))).toBe("passed");
    expect(getOcrRunState(ocrRun({ result: "needs_person" }))).toBe("needs_person");
    expect(getOcrRunState(ocrRun({ result: "failed" }))).toBe("failed");
  });
});

describe("groupOcrRounds", () => {
  it("groups the steps by round and keeps the review before the fix", () => {
    const review1 = ocrStep({ round: 1, step: "review" });
    const fix1 = ocrStep({ round: 1, step: "fix" });
    const review2 = ocrStep({ round: 2, step: "review" });

    expect(groupOcrRounds(ocrRun({ steps: [fix1, review2, review1] }))).toEqual([
      { round: 1, steps: [review1, fix1] },
      { round: 2, steps: [review2] },
    ]);
  });

  it("returns no rounds for a chain without steps", () => {
    expect(groupOcrRounds(ocrRun({ steps: [] }))).toEqual([]);
  });
});

describe("ocrRunSummary", () => {
  it("gives a passed chain its rounds, times and maximum", () => {
    expect(ocrRunSummary(ocrRun({ rounds: 2, max_rounds: 3 }))).toEqual({
      state: "passed",
      rounds: 2,
      maxRounds: 3,
      startedAt: "2026-12-14T10:04:00Z",
      finishedAt: "2026-12-14T10:38:00Z",
    });
  });

  it("gives a running chain its current round and maximum", () => {
    expect(ocrRunSummary(ocrRun({ result: "", rounds: 2, max_rounds: 3, finished_at: null }))).toEqual({
      state: "reviewing",
      round: 2,
      maxRounds: 3,
    });
  });

  it("takes the current round from the steps while the API has not set the rounds", () => {
    const run = ocrRun({
      result: "",
      rounds: 0,
      finished_at: null,
      steps: [ocrStep({ round: 1 }), ocrStep({ round: 2, status: "running", finished_at: null })],
    });

    expect(ocrRunSummary(run)).toEqual({ state: "reviewing", round: 2, maxRounds: 3 });
    expect(ocrRunSummary(ocrRun({ result: "", rounds: 0, steps: [] }))).toEqual({
      state: "reviewing",
      round: 0,
      maxRounds: 3,
    });
  });

  it("gives a chain that needs a person the issues that the last review found", () => {
    const run = ocrRun({
      result: "needs_person",
      rounds: 3,
      steps: [
        ocrStep({ round: 1, findings: 3 }),
        ocrStep({ round: 1, step: "fix", findings: null }),
        ocrStep({ round: 3, findings: 2, report_only: true }),
      ],
    });

    expect(ocrRunSummary(run)).toEqual({ state: "needs_person", rounds: 3, maxReached: true, issuesLeft: 2 });
  });

  it("does not say the limit was reached when the chain stopped early", () => {
    const partial = ocrRun({ result: "needs_person", rounds: 1, max_rounds: 3, reason: "partial_review" });
    expect(ocrRunSummary(partial)).toMatchObject({ state: "needs_person", maxReached: false });
    const last = ocrRun({ result: "needs_person", rounds: 3, max_rounds: 3, reason: "partial_review" });
    expect(ocrRunSummary(last)).toMatchObject({ maxReached: false });
  });

  it("has no issue count when a partial review found no issues", () => {
    const run = ocrRun({
      result: "needs_person",
      rounds: 1,
      reason: "partial_review",
      steps: [ocrStep({ round: 1, findings: 0 })],
    });

    expect(ocrRunSummary(run)).toEqual({ state: "needs_person", rounds: 1, maxReached: false, issuesLeft: null });
  });

  it("does not count a failed or timed out review, or a review that a fix commit followed", () => {
    const timedOut = ocrRun({
      result: "needs_person",
      rounds: 2,
      steps: [ocrStep({ round: 1, findings: 3 }), ocrStep({ round: 2, status: "timed_out", findings: 0 })],
    });
    expect(ocrRunSummary(timedOut)).toMatchObject({ issuesLeft: null });

    const fixed = ocrRun({
      result: "needs_person",
      rounds: 1,
      steps: [ocrStep({ round: 1, findings: 3 }), ocrStep({ round: 1, step: "fix", commit_sha: "9be41d2c0ffee" })],
    });
    expect(ocrRunSummary(fixed)).toMatchObject({ issuesLeft: null });
  });

  it("has no issue count when no review sent one", () => {
    const run = ocrRun({ result: "needs_person", rounds: 1, steps: [ocrStep({ findings: null })] });

    expect(ocrRunSummary(run)).toEqual({ state: "needs_person", rounds: 1, maxReached: false, issuesLeft: null });
  });

  it("gives a failed chain its rounds only, also when it has no step", () => {
    expect(ocrRunSummary(ocrRun({ result: "failed", rounds: 1 }))).toEqual({ state: "failed", rounds: 1 });
    expect(ocrRunSummary(ocrRun({ result: "failed", rounds: 0, steps: [] }))).toEqual({ state: "failed", rounds: 0 });
  });
});

describe("ocrStepStatus", () => {
  it("shows a running step as active, a done step as completed and a failed or timed out step as failed", () => {
    expect(ocrStepStatus(ocrStep({ status: "running" }))).toBe("active");
    expect(ocrStepStatus(ocrStep({ status: "done" }))).toBe("completed");
    expect(ocrStepStatus(ocrStep({ status: "failed" }))).toBe("failed");
    expect(ocrStepStatus(ocrStep({ status: "timed_out" }))).toBe("failed");
  });
});

describe("ocrStepResult", () => {
  it("gives a review the issues it found, or none", () => {
    expect(ocrStepResult(ocrStep({ findings: 2 }))).toEqual({ kind: "review", findings: 2, reportOnly: false });
    expect(ocrStepResult(ocrStep({ findings: 0 }))).toEqual({ kind: "review", findings: 0, reportOnly: false });
  });

  it("marks a review that only reported its issues", () => {
    expect(ocrStepResult(ocrStep({ findings: 2, report_only: true }))).toEqual({
      kind: "review",
      findings: 2,
      reportOnly: true,
    });
  });

  it("gives a fix its short commit sha, or no commit", () => {
    expect(ocrStepResult(ocrStep({ step: "fix", commit_sha: "9be41d2c0ffee" }))).toEqual({
      kind: "commit",
      sha: "9be41d2",
    });
    expect(ocrStepResult(ocrStep({ step: "fix", commit_sha: "" }))).toEqual({ kind: "no_commit" });
  });

  it("gives no result while the step runs or after it failed, and says when it timed out", () => {
    expect(ocrStepResult(ocrStep({ status: "running", finished_at: null }))).toEqual({ kind: "none" });
    expect(ocrStepResult(ocrStep({ status: "failed" }))).toEqual({ kind: "none" });
    expect(ocrStepResult(ocrStep({ status: "timed_out" }))).toEqual({ kind: "timed_out" });
  });

  it("gives no result for a review without a known issue count", () => {
    expect(ocrStepResult(ocrStep({ findings: null }))).toEqual({ kind: "none" });
    expect(ocrStepResult(ocrStep({ findings: null, report_only: true }))).toEqual({
      kind: "review",
      findings: null,
      reportOnly: true,
    });
  });
});

const delivery = (overrides: Partial<TOcrDelivery>): TOcrDelivery => ({
  id: "d1",
  occurred_at: "2026-12-14T10:38:00Z",
  received_at: "2026-12-14T10:38:01Z",
  provider: "gitlab",
  kind: "review.started",
  repo: "vtc/core/wallet",
  number: 128,
  branch: "fix/NT-42-rounding",
  linked_key: "NT-42",
  round: 2,
  harness: "Codex",
  status: "",
  findings: null,
  result: "",
  rounds: null,
  commit_sha: "",
  ...overrides,
});

describe("ocrDeliveryParts", () => {
  it("names the merge request, round and agent of a started event", () => {
    expect(ocrDeliveryParts(delivery({ kind: "review.started" }))).toEqual([
      { text: "!128" },
      { key: "round", params: { round: 2 } },
      { text: "Codex" },
    ]);
    expect(ocrDeliveryParts(delivery({ kind: "fix.started", harness: "Claude Code", round: 1 }))).toEqual([
      { text: "!128" },
      { key: "round", params: { round: 1 } },
      { text: "Claude Code" },
    ]);
  });

  it("adds the issues to a finished review", () => {
    expect(ocrDeliveryParts(delivery({ kind: "review.finished", status: "done", findings: 0 })).at(-1)).toEqual({
      key: "no_issues",
    });
    expect(ocrDeliveryParts(delivery({ kind: "review.finished", findings: 2 })).at(-1)).toEqual({
      key: "issues",
      params: { count: 2 },
    });
  });

  it("shows a failed or timed out review as failed, not as no issues", () => {
    for (const status of ["failed", "timed_out"]) {
      expect(ocrDeliveryParts(delivery({ kind: "review.finished", status, findings: 0 })).at(-1)).toEqual({
        key: "result.failed",
      });
    }
  });

  it("adds the short commit sha to a finished fix", () => {
    expect(
      ocrDeliveryParts(delivery({ kind: "fix.finished", harness: "Claude Code", commit_sha: "9be41d2c0ffee" }))
    ).toEqual([{ text: "!128" }, { key: "round", params: { round: 2 } }, { text: "Claude Code" }, { text: "9be41d2" }]);
  });

  it("names the result and rounds of a finished chain", () => {
    expect(
      ocrDeliveryParts(delivery({ kind: "chain.finished", round: null, harness: "", result: "passed", rounds: 2 }))
    ).toEqual([{ text: "!128" }, { key: "result.passed" }, { key: "rounds", params: { count: 2 } }]);
  });

  it("leaves out the parts that the event does not carry", () => {
    expect(ocrDeliveryParts(delivery({ kind: "review.finished", round: null, harness: "", findings: null }))).toEqual([
      { text: "!128" },
    ]);
    expect(ocrDeliveryParts(delivery({ kind: "fix.finished", provider: "github", number: 9 }))).toEqual([
      { text: "#9" },
      { key: "round", params: { round: 2 } },
      { text: "Codex" },
    ]);
  });
});
