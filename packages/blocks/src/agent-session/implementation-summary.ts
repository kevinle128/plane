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

export type TImplementationActivityKind = "session" | "opened" | "pushed" | "pipeline" | "merged" | "closed";

export type TImplementationSummary = {
  mergeRequestCounts: TMergeRequestStateCounts;
  sessionCount: number;
  /** Different people who ran the sessions: Plane users by id, guests by name. */
  peopleCount: number;
  /** The newest session or merge request row of the Timeline. Automatic state changes do not count. */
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
  return null;
}

/**
 * The Implementation card of a work item, built from the same Timeline data and rows as the Timeline tab so
 * the numbers match it. Null when the work item has no merge request and no session.
 */
export function summarizeImplementation(timeline: TWorkItemTimeline): TImplementationSummary | null {
  const mergeRequests = timeline.merge_requests ?? [];
  if (mergeRequests.length === 0 && timeline.sessions.length === 0) return null;

  const people = new Set(timeline.sessions.map((session) => session.user?.id ?? `name:${session.user_name}`));
  let lastActivity: TImplementationSummary["lastActivity"] = null;
  for (const item of buildTimelineItems(timeline, "desc")) {
    lastActivity = activityOf(item);
    if (lastActivity) break;
  }

  return {
    mergeRequestCounts: countMergeRequestsByState(mergeRequests),
    sessionCount: timeline.sessions.length,
    peopleCount: people.size,
    lastActivity,
  };
}
