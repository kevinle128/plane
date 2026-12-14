/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { observer } from "mobx-react";
import useSWR from "swr";
import { buildTimelineItems } from "@plane/blocks/agent-session";
import { E_SORT_ORDER } from "@plane/constants";
import { extensionService } from "@/services/extension.service";
import { AutoStateRow } from "./auto-state-row";
import { SessionCard } from "./session-card";

type Props = {
  workspaceSlug: string;
  projectId: string;
  issueId: string;
  sortOrder: E_SORT_ORDER;
};

/** The Timeline tab refetches this often while it is open, so a new session card appears within one interval. */
export const WORK_ITEM_TIMELINE_POLL_MS = 15_000;

export const workItemTimelineKey = (workspaceSlug: string, projectId: string, issueId: string) =>
  ["work-item-timeline", workspaceSlug, projectId, issueId] as const;

/**
 * Read-only Timeline of a work item: agent session cards and automatic state changes, ordered by time.
 * It mounts only while the Timeline tab is active, so the polling stops when the tab closes. A request
 * that fails keeps the items already shown; the next interval tries again.
 */
export const WorkItemTimelineRoot = observer(function WorkItemTimelineRoot(props: Props) {
  const { workspaceSlug, projectId, issueId, sortOrder } = props;
  const { data } = useSWR(
    workItemTimelineKey(workspaceSlug, projectId, issueId),
    () => extensionService.getWorkItemTimeline(workspaceSlug, projectId, issueId),
    { refreshInterval: WORK_ITEM_TIMELINE_POLL_MS, revalidateOnFocus: true }
  );

  if (!data) return null;
  const items = buildTimelineItems(data, sortOrder === E_SORT_ORDER.DESC ? "desc" : "asc");

  return (
    <div>
      {items.map((item, index) => {
        const showConnector = index < items.length - 1;
        return item.kind === "session" ? (
          <SessionCard key={item.key} session={item.session} showConnector={showConnector} />
        ) : (
          <AutoStateRow key={item.key} change={item.change} showConnector={showConnector} />
        );
      })}
    </div>
  );
});
