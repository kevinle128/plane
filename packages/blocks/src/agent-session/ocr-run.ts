/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import type { TOcrDelivery, TWorkItemOcrRun, TWorkItemOcrStep } from "@plane/types";
import { mergeRequestRef, shortSha } from "./merge-request";
import type { TSessionStatus } from "./status-meta";

/** State of the result badge of an OCR block. */
export type TOcrRunState = "reviewing" | "passed" | "needs_person" | "failed";

/** Facts of the summary line of an OCR block. The caller turns them into translated text. */
export type TOcrRunSummary =
  | { state: "reviewing"; round: number; maxRounds: number }
  | { state: "passed"; rounds: number; maxRounds: number; startedAt: string | null; finishedAt: string | null }
  | { state: "needs_person"; rounds: number; issuesLeft: number | null }
  | { state: "failed"; rounds: number };

/** Facts of the result text of one OCR step. The caller turns them into translated text. */
export type TOcrStepResult =
  | { kind: "none" }
  | { kind: "timed_out" }
  | { kind: "review"; findings: number | null; reportOnly: boolean }
  | { kind: "commit"; sha: string }
  | { kind: "no_commit" };

/** One part of a delivery text: plain text, or a translation key under the OCR delivery keys with its values. */
export type TOcrTextPart = { text: string } | { key: string; params?: Record<string, number> };

export type TOcrRound = { round: number; steps: TWorkItemOcrStep[] };

const STEP_ORDER: Record<TWorkItemOcrStep["step"], number> = { review: 0, fix: 1 };

export function getOcrRunState(run: TWorkItemOcrRun): TOcrRunState {
  return run.result === "" ? "reviewing" : run.result;
}

/** The steps of a run by round, oldest round first, the review before the fix in each round. */
export function groupOcrRounds(run: TWorkItemOcrRun): TOcrRound[] {
  const steps = run.steps.toSorted((a, b) => a.round - b.round || STEP_ORDER[a.step] - STEP_ORDER[b.step]);
  const rounds: TOcrRound[] = [];
  for (const step of steps) {
    const last = rounds.at(-1);
    if (last && last.round === step.round) last.steps.push(step);
    else rounds.push({ round: step.round, steps: [step] });
  }
  return rounds;
}

/** Issues that the last review with a known count found, or null when no review sent a count. */
function lastFindings(run: TWorkItemOcrRun): number | null {
  const reviews = groupOcrRounds(run)
    .flatMap((round) => round.steps)
    .filter((step) => step.step === "review" && step.findings !== null);
  return reviews.at(-1)?.findings ?? null;
}

export function ocrRunSummary(run: TWorkItemOcrRun): TOcrRunSummary {
  const state = getOcrRunState(run);
  switch (state) {
    case "reviewing": {
      // `rounds` is the highest round seen so far; the steps give it when the API has not set it yet.
      const round = run.rounds || Math.max(0, ...run.steps.map((step) => step.round));
      return { state, round, maxRounds: run.max_rounds };
    }
    case "passed":
      return {
        state,
        rounds: run.rounds,
        maxRounds: run.max_rounds,
        startedAt: run.started_at,
        finishedAt: run.finished_at,
      };
    case "needs_person":
      return { state, rounds: run.rounds, issuesLeft: lastFindings(run) };
    default:
      return { state: "failed", rounds: run.rounds };
  }
}

/** Status label of a step: a failed or timed out step shows Failed. */
export function ocrStepStatus(step: TWorkItemOcrStep): TSessionStatus {
  if (step.status === "running") return "active";
  if (step.status === "done") return "completed";
  return "failed";
}

export function ocrStepResult(step: TWorkItemOcrStep): TOcrStepResult {
  if (step.status === "timed_out") return { kind: "timed_out" };
  if (step.status !== "done") return { kind: "none" };
  if (step.step === "fix") {
    const sha = shortSha(step.commit_sha);
    return sha ? { kind: "commit", sha } : { kind: "no_commit" };
  }
  if (step.findings === null && !step.report_only) return { kind: "none" };
  return { kind: "review", findings: step.findings, reportOnly: step.report_only };
}

/**
 * Text of one Recent deliveries row, as parts joined by " · ": the merge request, then the round and agent of
 * a review or fix event with the issues of a finished review or the commit of a finished fix, or the result
 * and rounds of a finished chain. Parts that the event does not carry are left out.
 */
export function ocrDeliveryParts(delivery: TOcrDelivery): TOcrTextPart[] {
  const parts: TOcrTextPart[] = [{ text: mergeRequestRef(delivery.provider, delivery.number) }];
  if (delivery.kind === "chain.finished") {
    if (delivery.result) parts.push({ key: `result.${delivery.result}` });
    if (delivery.rounds !== null) parts.push({ key: "rounds", params: { count: delivery.rounds } });
    return parts;
  }
  if (delivery.round !== null) parts.push({ key: "round", params: { round: delivery.round } });
  if (delivery.harness) parts.push({ text: delivery.harness });
  if (delivery.kind === "review.finished" && delivery.findings !== null) {
    parts.push(delivery.findings > 0 ? { key: "issues", params: { count: delivery.findings } } : { key: "no_issues" });
  }
  if (delivery.kind === "fix.finished") {
    const sha = shortSha(delivery.commit_sha);
    if (sha) parts.push({ text: sha });
  }
  return parts;
}
