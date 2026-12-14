/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useEffect, useId, useMemo } from "react";
import uniq from "lodash-es/uniq";
import { observer } from "mobx-react";
// plane package imports
import type { TActivityFilters } from "@plane/constants";
import { E_SORT_ORDER, EActivityFilterType, defaultActivityFilters } from "@plane/constants";
import { isAgentRunActive } from "@plane/blocks/agent-run";
import { AGENT_RUN_POLL_MS } from "@plane/constants";
import { useLocalStorage } from "@plane/hooks";
// i18n
import { useTranslation } from "@plane/i18n";
//types
import type { TFileSignedURLResponse, TIssueComment } from "@plane/types";
// components
import { AgentRunPanelRoot } from "@/components/agent-run/panel-root";
import { CommentCreate } from "@/components/comments/comment-create";
// hooks
import { useAgentRun } from "@/hooks/store/use-agent-run";
import { useIssueDetail } from "@/hooks/store/use-issue-detail";
import { useProject } from "@/hooks/store/use-project";
// local imports
import { IssueActivityCommentRoot } from "./activity-comment-root";
import type { TActivityTab } from "./activity-tabs";
import { ActivityTabs, getActivityTabId, getActivityTabPanelId } from "./activity-tabs";
import { useWorkItemCommentOperations } from "./helper";
import { ActivitySortRoot } from "./sort-root";
import { WorkItemTimelineRoot } from "./timeline/root";
import { ActivityFilterRoot } from "./filter-root";

type TIssueActivity = {
  workspaceSlug: string;
  projectId: string;
  issueId: string;
  disabled?: boolean;
  isIntakeIssue?: boolean;
};

type TActivityTabKey = "all" | "activity" | "comment" | "timeline";

const DEFAULT_ACTIVITY_TAB: TActivityTabKey = "all";

/** Filters each activity tab covers; the filter menu refines within the active tab. */
const ACTIVITY_TAB_FILTERS: Record<TActivityTabKey, TActivityFilters[]> = {
  all: defaultActivityFilters,
  activity: [EActivityFilterType.ACTIVITY, EActivityFilterType.STATE, EActivityFilterType.ASSIGNEE],
  comment: [EActivityFilterType.COMMENT],
  // The Timeline tab has no filters; the menu is hidden for it and the sort button still orders the items.
  timeline: [],
};

const isActivityTabKey = (key: string | null | undefined): key is TActivityTabKey =>
  !!key && Object.prototype.hasOwnProperty.call(ACTIVITY_TAB_FILTERS, key);

export type TActivityOperations = {
  createComment: (data: Partial<TIssueComment>) => Promise<TIssueComment>;
  updateComment: (commentId: string, data: Partial<TIssueComment>) => Promise<void>;
  removeComment: (commentId: string) => Promise<void>;
  uploadCommentAsset: (blockId: string, file: File, commentId?: string) => Promise<TFileSignedURLResponse>;
};

export const IssueActivity = observer(function IssueActivity(props: TIssueActivity) {
  const { workspaceSlug, projectId, issueId, disabled = false, isIntakeIssue = false } = props;
  // i18n
  const { t } = useTranslation();
  // hooks
  const { setValue: setFilterValue, storedValue: selectedFilters } = useLocalStorage(
    "issue_activity_filters",
    defaultActivityFilters
  );
  const { setValue: setSortOrder, storedValue: sortOrder } = useLocalStorage("activity_sort_order", E_SORT_ORDER.ASC);

  const { getProjectById } = useProject();
  const { fetchRuns, getRunsByIssueId } = useAgentRun();
  const {
    fetchComments,
    comment: { getCommentById, getCommentsByIssueId },
  } = useIssueDetail();
  // A new comment can start Runs, so the Run list is fetched again whenever the comment count changes.
  const commentCount = getCommentsByIssueId(issueId)?.length ?? 0;

  const { setValue: setActiveTabKey, storedValue: storedActiveTabKey } = useLocalStorage<string>(
    "issue_activity_active_tab",
    DEFAULT_ACTIVITY_TAB
  );
  const tabIdPrefix = useId();

  const activityTabs: TActivityTab<TActivityTabKey>[] = [
    { key: "all", label: t("common.all") },
    { key: "activity", label: t("common.activity") },
    { key: "comment", label: t("common.comments") },
    { key: "timeline", label: t("work_item_timeline.tab") },
  ];
  const activeTabKey = isActivityTabKey(storedActiveTabKey) ? storedActiveTabKey : DEFAULT_ACTIVITY_TAB;
  const activeTabFilters = ACTIVITY_TAB_FILTERS[activeTabKey];
  // Filters chosen in the filter menu, narrowed to the active tab. Falls back to the whole tab when
  // none of the chosen filters belong to it, so a tab never renders empty because of another tab's choice.
  const chosenTabFilters = activeTabFilters.filter((filter) =>
    (selectedFilters ?? defaultActivityFilters).includes(filter)
  );
  const effectiveFilters = chosenTabFilters.length > 0 ? chosenTabFilters : activeTabFilters;

  // toggle filter within the active tab
  const toggleFilter = (filter: TActivityFilters) => {
    const nextTabFilters = effectiveFilters.includes(filter)
      ? effectiveFilters.filter((f) => f !== filter)
      : [...effectiveFilters, filter];
    if (nextTabFilters.length === 0) return; // Ensure at least one filter is applied
    const otherFilters = (selectedFilters ?? defaultActivityFilters).filter((f) => !activeTabFilters.includes(f));
    setFilterValue(uniq([...otherFilters, ...nextTabFilters]));
  };

  const toggleSortOrder = () => {
    setSortOrder(sortOrder === E_SORT_ORDER.ASC ? E_SORT_ORDER.DESC : E_SORT_ORDER.ASC);
  };

  // Runs of this work item: fetched on open and polled while one is active, so the cards follow the
  // status. A Run that ends adds its conclusion comment, which the incremental comment fetch picks up.
  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const poll = async () => {
      let active = false;
      try {
        const runs = await fetchRuns(workspaceSlug, projectId, issueId);
        if (cancelled) return;
        active = runs.some((run) => isAgentRunActive(run.status));
        if (runs.some((run) => run.conclusion_comment_id && !getCommentById(run.conclusion_comment_id)))
          await fetchComments(workspaceSlug, projectId, issueId, "mutate");
      } catch (error) {
        console.error("Failed to fetch the Runs of the work item:", error);
        if (cancelled) return;
        // A transient error must not stop the polling while a known Run is still active.
        active = (getRunsByIssueId(issueId) ?? []).some((run) => isAgentRunActive(run.status));
      }
      if (!cancelled && active) timer = setTimeout(poll, AGENT_RUN_POLL_MS);
    };
    void poll();
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [workspaceSlug, projectId, issueId, commentCount, fetchRuns, fetchComments, getCommentById, getRunsByIssueId]);

  // helper hooks
  const activityOperations = useWorkItemCommentOperations(workspaceSlug, projectId, issueId);

  const project = getProjectById(projectId);
  const renderCommentCreationBox = useMemo(
    () => (
      <CommentCreate
        workspaceSlug={workspaceSlug}
        entityId={issueId}
        activityOperations={activityOperations}
        projectId={projectId}
        enableAgentMentions
      />
    ),
    [workspaceSlug, issueId, activityOperations, projectId]
  );
  if (!project) return <></>;

  const tabPanelId = getActivityTabPanelId(tabIdPrefix);
  const showCommentBox = !disabled && activeTabKey !== "activity" && activeTabKey !== "timeline";

  return (
    <div className="py-8">
      <ActivityTabs
        tabs={activityTabs}
        activeTab={activeTabKey}
        onTabChange={(key) => setActiveTabKey(key)}
        idPrefix={tabIdPrefix}
        ariaLabel={t("common.activity")}
        actionsElement={
          <>
            {activeTabFilters.length > 1 && (
              <ActivityFilterRoot
                selectedFilters={effectiveFilters}
                toggleFilter={toggleFilter}
                isIntakeIssue={isIntakeIssue}
                projectId={projectId}
                filterKeys={activeTabFilters}
              />
            )}
            <ActivitySortRoot sortOrder={sortOrder || E_SORT_ORDER.ASC} toggleSort={toggleSortOrder} />
          </>
        }
      />

      {/* rendering activity */}
      <div
        id={tabPanelId}
        role="tabpanel"
        aria-labelledby={getActivityTabId(tabIdPrefix, activeTabKey)}
        className="flex flex-col gap-5 py-6"
      >
        <div className="min-h-[200px]">
          {activeTabKey === "timeline" ? (
            <WorkItemTimelineRoot
              workspaceSlug={workspaceSlug}
              projectId={projectId}
              issueId={issueId}
              sortOrder={sortOrder || E_SORT_ORDER.ASC}
            />
          ) : (
            <div className="space-y-3">
              {showCommentBox && sortOrder === E_SORT_ORDER.DESC && renderCommentCreationBox}
              <IssueActivityCommentRoot
                projectId={projectId}
                workspaceSlug={workspaceSlug}
                isIntakeIssue={isIntakeIssue}
                issueId={issueId}
                selectedFilters={effectiveFilters}
                activityOperations={activityOperations}
                showAccessSpecifier={!!project.anchor}
                disabled={disabled}
                sortOrder={sortOrder || E_SORT_ORDER.ASC}
              />
              {showCommentBox && sortOrder === E_SORT_ORDER.ASC && renderCommentCreationBox}
            </div>
          )}
        </div>
      </div>
      <AgentRunPanelRoot workspaceSlug={workspaceSlug} projectId={projectId} issueId={issueId} />
    </div>
  );
});
