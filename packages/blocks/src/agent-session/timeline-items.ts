/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import type {
  TWorkItemAutoStateChange,
  TWorkItemMergeRequest,
  TWorkItemMergeRequestEvent,
  TWorkItemSession,
  TWorkItemTimeline,
} from "@plane/types";

export type TTimelineItem =
  | { kind: "session"; key: string; at: number; session: TWorkItemSession }
  | { kind: "auto_state"; key: string; at: number; change: TWorkItemAutoStateChange }
  | {
      kind: "merge_request";
      key: string;
      at: number;
      mergeRequest: TWorkItemMergeRequest;
      event: TWorkItemMergeRequestEvent;
    };

export type TTimelineSortOrder = "asc" | "desc";

const toTime = (value: string | null | undefined): number => {
  const time = value ? new Date(value).getTime() : Number.NaN;
  return Number.isFinite(time) ? time : 0;
};

const SHOWN_KINDS: ReadonlySet<string> = new Set(["opened", "pushed", "ci.finished", "merged", "closed"]);
// One run of a pipeline or workflow decides the result of a merge request; a single job or check does not.
const RUN_SCOPES: ReadonlySet<string> = new Set(["pipeline", "workflow"]);
const RUN_RESULTS: ReadonlySet<string> = new Set(["passed", "failed"]);

/** True for the merge request events that have a Timeline row. */
export function isShownMergeRequestEvent(event: TWorkItemMergeRequestEvent): boolean {
  if (!SHOWN_KINDS.has(event.kind)) return false;
  if (event.kind !== "ci.finished") return true;
  return RUN_SCOPES.has(event.data.scope ?? "") && RUN_RESULTS.has(event.data.status ?? "");
}

/**
 * Order of items with the same time, in the order the events happen: a session start moves the state before
 * the session card, and the last merge or close moves the state to Done after its own row.
 */
const tieRank = (item: TTimelineItem): number => {
  if (item.kind === "auto_state") return item.change.reason === "merge_requests_done" ? 2 : 0;
  return 1;
};

/**
 * Sessions (by start time), merge request events (by event time) and automatic state changes (by creation
 * time) as one list. Items with the same time keep the order in which they happened. `desc` reverses the
 * whole list.
 */
export function buildTimelineItems(timeline: TWorkItemTimeline, sortOrder: TTimelineSortOrder): TTimelineItem[] {
  const items: TTimelineItem[] = [
    ...timeline.state_changes.map(
      (change): TTimelineItem => ({
        kind: "auto_state",
        key: `auto-state-${change.id}`,
        at: toTime(change.created_at),
        change,
      })
    ),
    ...timeline.sessions.map(
      (session): TTimelineItem => ({
        kind: "session",
        key: `session-${session.session_id}`,
        at: toTime(session.started_at),
        session,
      })
    ),
    ...(timeline.merge_requests ?? []).flatMap((mergeRequest) =>
      mergeRequest.events.filter(isShownMergeRequestEvent).map(
        (event): TTimelineItem => ({
          kind: "merge_request",
          key: `merge-request-${mergeRequest.id}-${event.id}`,
          at: toTime(event.occurred_at),
          mergeRequest,
          event,
        })
      )
    ),
  ];
  // Array.prototype.sort is stable, so items with the same time and rank keep the order above.
  items.sort((a, b) => a.at - b.at || tieRank(a) - tieRank(b));
  return sortOrder === "desc" ? items.toReversed() : items;
}
