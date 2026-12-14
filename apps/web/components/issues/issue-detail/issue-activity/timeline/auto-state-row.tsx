/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { Badge } from "@makeplane/propel/components/badge";
import { StateOutline } from "@makeplane/propel/icons";
import { ActivityTimelineItem, ActivityTimelineTimestamp } from "@plane/blocks/activity";
import { useTranslation } from "@plane/i18n";
import type { TWorkItemAutoStateChange } from "@plane/types";
import { calculateTimeAgo, renderFormattedDate, renderFormattedTime } from "@plane/utils";
import { getSessionCardId } from "./session-card";

type Props = {
  change: TWorkItemAutoStateChange;
  /** Draw the activity rail down to the next entry. */
  showConnector: boolean;
};

/**
 * A state change made by Plane: In Progress because an agent session started ("Paseo pane" scrolls to that
 * session card), or Done because every merge request of the work item is merged or closed.
 */
export function AutoStateRow({ change, showConnector }: Props) {
  const { t } = useTranslation();
  const isMergeRequestsDone = change.reason === "merge_requests_done";
  const sessionCardId = !isMergeRequestsDone && change.session_id ? getSessionCardId(change.session_id) : null;

  const scrollToSession = (event: React.MouseEvent<HTMLAnchorElement>) => {
    event.preventDefault();
    if (!sessionCardId) return;
    document.getElementById(sessionCardId)?.scrollIntoView({ behavior: "smooth", block: "center" });
  };

  return (
    <ActivityTimelineItem
      id={`work-item-auto-state-${change.id}`}
      icon={<StateOutline />}
      actor={t("work_item_timeline.auto_state.actor")}
      showConnector={showConnector}
      extra={
        <>
          <Badge size="sm" variant="neutral" label={t("work_item_timeline.auto_state.automatic")} />
          {sessionCardId && (
            <a
              href={`#${sessionCardId}`}
              onClick={scrollToSession}
              className="rounded-sm text-caption-sm-medium text-link-primary hover:underline focus-visible:ring-2 focus-visible:ring-accent-strong focus-visible:outline-none"
            >
              {t("work_item_timeline.auto_state.paseo_pane")}
            </a>
          )}
        </>
      }
      timestamp={
        <ActivityTimelineTimestamp
          tooltip={`${renderFormattedDate(change.created_at)} ${renderFormattedTime(change.created_at)}`}
        >
          {calculateTimeAgo(change.created_at)}
        </ActivityTimelineTimestamp>
      }
    >
      {t("work_item_timeline.auto_state.moved_before")}{" "}
      <span className="font-medium text-primary">{change.to_state_name}</span>
      {isMergeRequestsDone ? (
        t("work_item_timeline.auto_state.done_reason")
      ) : (
        <> {t("work_item_timeline.auto_state.moved_after")}</>
      )}
    </ActivityTimelineItem>
  );
}
