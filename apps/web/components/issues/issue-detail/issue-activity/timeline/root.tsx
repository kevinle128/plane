/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { observer } from "mobx-react";
import useSWR from "swr";
import type { SWRConfiguration } from "swr";
import { buildTimelineItems, showsValidatedBadge } from "@plane/blocks/agent-session";
import { E_SORT_ORDER } from "@plane/constants";
import type { TExtensionError, TWorkItemTimeline } from "@plane/types";
import { extensionService } from "@/services/extension.service";
import { AutoStateRow } from "./auto-state-row";
import { MergeRequestEventRow } from "./merge-request-row";
import { OcrRunCard } from "./ocr-run-card";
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
 * The Timeline data of one work item. Every reader uses the same SWR key, so the Timeline tab and the
 * Implementation card show the same data and share one request.
 */
export const useWorkItemTimeline = (
  workspaceSlug: string,
  projectId: string,
  issueId: string,
  config?: SWRConfiguration<TWorkItemTimeline, TExtensionError>
) =>
  useSWR<TWorkItemTimeline, TExtensionError>(
    workItemTimelineKey(workspaceSlug, projectId, issueId),
    () => extensionService.getWorkItemTimeline(workspaceSlug, projectId, issueId),
    config
  );

/**
 * Read-only Timeline of a work item: agent session cards, merge request events, OCR runs and automatic state
 * changes, ordered by time. It mounts only while the Timeline tab is active, so the polling stops when the tab closes.
 * A request that fails keeps the items already shown; the next interval tries again.
 */
export const WorkItemTimelineRoot = observer(function WorkItemTimelineRoot(props: Props) {
  const { workspaceSlug, projectId, issueId, sortOrder } = props;
  const { data } = useWorkItemTimeline(workspaceSlug, projectId, issueId, {
    refreshInterval: WORK_ITEM_TIMELINE_POLL_MS,
    revalidateOnFocus: true,
  });

  if (!data) return null;
  const items = buildTimelineItems(data, sortOrder === E_SORT_ORDER.DESC ? "desc" : "asc");

  return (
    <div>
      {items.map((item, index) => {
        const showConnector = index < items.length - 1;
        switch (item.kind) {
          case "session":
            return <SessionCard key={item.key} session={item.session} showConnector={showConnector} />;
          case "merge_request":
            return (
              <MergeRequestEventRow
                key={item.key}
                mergeRequest={item.mergeRequest}
                event={item.event}
                validated={showsValidatedBadge(item)}
                showConnector={showConnector}
              />
            );
          case "ocr_run":
            return (
              <OcrRunCard
                key={item.key}
                run={item.run}
                validated={showsValidatedBadge(item)}
                showConnector={showConnector}
              />
            );
          default:
            return <AutoStateRow key={item.key} change={item.change} showConnector={showConnector} />;
        }
      })}
    </div>
  );
});
