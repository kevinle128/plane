/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import type { TWorkItemAutoStateChange, TWorkItemSession, TWorkItemTimeline } from "@plane/types";

export type TTimelineItem =
  | { kind: "session"; key: string; at: number; session: TWorkItemSession }
  | { kind: "auto_state"; key: string; at: number; change: TWorkItemAutoStateChange };

export type TTimelineSortOrder = "asc" | "desc";

const toTime = (value: string | null | undefined): number => {
  const time = value ? new Date(value).getTime() : Number.NaN;
  return Number.isFinite(time) ? time : 0;
};

/**
 * Sessions (by start time) and automatic state changes (by creation time) as one list. Items with the same
 * time keep the order in which they happened: the state change comes before the session that caused it.
 * `desc` reverses the whole list.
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
  ];
  // Array.prototype.sort is stable, so equal times keep the order above.
  items.sort((a, b) => a.at - b.at);
  return sortOrder === "desc" ? items.toReversed() : items;
}
