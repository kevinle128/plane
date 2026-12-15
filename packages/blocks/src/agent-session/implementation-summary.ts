/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import type { TWorkItemTimeline } from "@plane/types";
import { countMergeRequestsByState } from "./merge-request";
import type { TMergeRequestStateCounts } from "./merge-request";
import { buildTimelineItems } from "./timeline-items";
import type { TTimelineItem } from "./timeline-items";

export type TImplementationActivityKind = "session" | "opened" | "pushed" | "pipeline" | "merged" | "closed" | "ocr";

export type TImplementationSummary = {
  mergeRequestCounts: TMergeRequestStateCounts;
  /** The sessions of people and the OCR bot sessions together. */
  sessionCount: number;
  /** Different people who ran the sessions: Plane users by id, guests by name. */
  peopleCount: number;
  /** OCR bot sessions: each review or fix step of the OCR runs is one session. */
  ocrSessionCount: number;
  /** The newest session, merge request or OCR row of the Timeline. Automatic state changes do not count. */
  lastActivity: { at: string; kind: TImplementationActivityKind } | null;
};

function activityOf(item: TTimelineItem): { at: string; kind: TImplementationActivityKind } | null {
  if (item.kind === "session") {
    return item.session.started_at ? { at: item.session.started_at, kind: "session" } : null;
  }
  if (item.kind === "merge_request") {
    const kind = item.event.kind === "ci.finished" ? "pipeline" : item.event.kind;
    return item.event.occurred_at ? { at: item.event.occurred_at, kind } : null;
  }
  if (item.kind === "ocr_run") {
    return item.run.started_at ? { at: item.run.started_at, kind: "ocr" } : null;
  }
  return null;
}

/**
 * The Implementation card of a work item, built from the same Timeline data and rows as the Timeline tab so
 * the numbers match it. Null when the work item has no merge request, no session and no OCR run.
 */
export function summarizeImplementation(timeline: TWorkItemTimeline): TImplementationSummary | null {
  const mergeRequests = timeline.merge_requests ?? [];
  const ocrRuns = timeline.ocr_runs ?? [];
  if (mergeRequests.length === 0 && timeline.sessions.length === 0 && ocrRuns.length === 0) return null;

  const people = new Set(timeline.sessions.map((session) => session.user?.id ?? `name:${session.user_name}`));
  let lastActivity: TImplementationSummary["lastActivity"] = null;
  for (const item of buildTimelineItems(timeline, "desc")) {
    lastActivity = activityOf(item);
    if (lastActivity) break;
  }

  const ocrSessionCount = ocrRuns.reduce((total, run) => total + run.steps.length, 0);
  return {
    mergeRequestCounts: countMergeRequestsByState(mergeRequests),
    sessionCount: timeline.sessions.length + ocrSessionCount,
    peopleCount: people.size,
    ocrSessionCount,
    lastActivity,
  };
}

/**
 * Translation key and values of the people part of the Sessions row: "(P people, B OCR bot)" when the work item
 * has OCR bot sessions, "(P people)" when it has only sessions of people, and null when it has neither.
 */
export function implementationSessionsLabel(
  summary: Pick<TImplementationSummary, "peopleCount" | "ocrSessionCount">
): { key: string; params: Record<string, number> } | null {
  if (summary.ocrSessionCount > 0) {
    return {
      key: "work_item_timeline.implementation.people_ocr",
      params: { people: summary.peopleCount, bots: summary.ocrSessionCount },
    };
  }
  if (summary.peopleCount > 0) {
    return { key: "work_item_timeline.implementation.people", params: { count: summary.peopleCount } };
  }
  return null;
}
