/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { observer } from "mobx-react";
import { Badge } from "@makeplane/propel/components/badge";
import { ClosedPrOutline, DraftPrOutline, GitMergeOutline, OpenPrOutline } from "@makeplane/propel/icons";
import {
  implementationSessionsLabel,
  mergeRequestRef,
  repoName,
  summarizeImplementation,
} from "@plane/blocks/agent-session";
import { useTranslation } from "@plane/i18n";
import type { TWorkItemMergeRequest, TWorkItemMergeRequestState } from "@plane/types";
import { renderFormattedDate, renderFormattedTime } from "@plane/utils";
import { useWorkItemTimeline } from "./issue-activity/timeline/root";
import { ValidatedBadge } from "./issue-activity/timeline/validated-badge";
import { IssueDetailSidebarGroup } from "./sidebar-group";

type Props = {
  workspaceSlug: string;
  projectId: string;
  issueId: string;
};

const STATE_BADGES: {
  state: TWorkItemMergeRequestState;
  variant: "neutral" | "purple" | "danger";
  icon: typeof GitMergeOutline;
}[] = [
  { state: "open", variant: "neutral", icon: OpenPrOutline },
  { state: "merged", variant: "purple", icon: GitMergeOutline },
  { state: "closed", variant: "danger", icon: ClosedPrOutline },
];

function MergeRequestIcon({ mergeRequest }: { mergeRequest: TWorkItemMergeRequest }) {
  if (mergeRequest.state === "merged") {
    return <GitMergeOutline className="size-3.5 shrink-0 text-label-purple-text" aria-hidden="true" />;
  }
  if (mergeRequest.state === "closed") {
    return <ClosedPrOutline className="size-3.5 shrink-0 text-danger-primary" aria-hidden="true" />;
  }
  const Icon = mergeRequest.draft ? DraftPrOutline : OpenPrOutline;
  return <Icon className="size-3.5 shrink-0 text-tertiary" aria-hidden="true" />;
}

/**
 * Time of the last activity: the time alone for today, the date and time for an older day. A `Date` is passed
 * on purpose: `renderFormattedDate` reads only the calendar date of a string.
 */
const formatActivityTime = (at: string): string => {
  const date = new Date(at);
  const isToday = date.toDateString() === new Date().toDateString();
  return isToday ? renderFormattedTime(date) : (renderFormattedDate(date, "MMM d, HH:mm") ?? "");
};

/**
 * Implementation card of the work item sidebar: merge requests by state, sessions and the last activity.
 * It reads the same Timeline data as the Timeline tab, so its counts match the tab. It shows only when the
 * work item has a merge request, a session or an OCR run.
 */
export const IssueImplementationSummary = observer(function IssueImplementationSummary(props: Props) {
  const { workspaceSlug, projectId, issueId } = props;
  const { t } = useTranslation();
  const { data } = useWorkItemTimeline(workspaceSlug, projectId, issueId);
  const summary = data ? summarizeImplementation(data) : null;
  if (!data || !summary) return null;

  const mergeRequests = data.merge_requests ?? [];
  const sessionsLabel = implementationSessionsLabel(summary);

  return (
    <>
      <div className="w-full border-t border-subtle" />
      <IssueDetailSidebarGroup label={t("work_item_timeline.implementation.title")}>
        <div className="flex flex-col gap-2 rounded-lg border border-subtle bg-layer-1 p-2.5">
          {mergeRequests.length > 0 && (
            <>
              <div className="flex items-center justify-between gap-2">
                <span className="text-caption-md-medium text-secondary">
                  {t("work_item_timeline.implementation.merge_requests")}
                </span>
                <span className="flex flex-wrap items-center justify-end gap-1">
                  {STATE_BADGES.filter(({ state }) => summary.mergeRequestCounts[state] > 0).map(
                    ({ state, variant, icon: Icon }) => (
                      <Badge
                        key={state}
                        size="sm"
                        variant={variant}
                        startIcon={<Icon />}
                        label={t(`work_item_timeline.implementation.state_count.${state}`, {
                          count: summary.mergeRequestCounts[state],
                        })}
                      />
                    )
                  )}
                </span>
              </div>
              {mergeRequests.map((mergeRequest) => (
                <div key={mergeRequest.id} className="flex items-center gap-1.5 text-caption-md-regular">
                  <MergeRequestIcon mergeRequest={mergeRequest} />
                  <span className="font-medium text-primary">
                    {mergeRequestRef(mergeRequest.provider, mergeRequest.number)}
                  </span>
                  <span
                    className="min-w-0 flex-1 truncate font-code text-caption-sm-regular text-tertiary"
                    title={mergeRequest.repo}
                  >
                    {repoName(mergeRequest.repo)}
                  </span>
                  {mergeRequest.validated && <ValidatedBadge />}
                </div>
              ))}
            </>
          )}
          <div
            className={`flex items-center justify-between gap-2 ${mergeRequests.length > 0 ? "border-t border-subtle pt-2" : ""}`}
          >
            <span className="text-caption-md-medium text-secondary">
              {t("work_item_timeline.implementation.sessions")}
            </span>
            <span className="text-caption-md-regular text-primary">
              {summary.sessionCount}
              {sessionsLabel && (
                <>
                  {" "}
                  <span className="text-tertiary">{t(sessionsLabel.key, sessionsLabel.params)}</span>
                </>
              )}
            </span>
          </div>
          {summary.lastActivity && (
            <div className="flex items-center justify-between gap-2">
              <span className="text-caption-md-medium text-secondary">
                {t("work_item_timeline.implementation.last_activity")}
              </span>
              <span className="text-caption-md-regular text-primary">
                {formatActivityTime(summary.lastActivity.at)}{" "}
                <span className="text-tertiary">
                  · {t(`work_item_timeline.implementation.activity.${summary.lastActivity.kind}`)}
                </span>
              </span>
            </div>
          )}
        </div>
      </IssueDetailSidebarGroup>
    </>
  );
});
