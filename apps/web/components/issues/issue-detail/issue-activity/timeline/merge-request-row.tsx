/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import type { ReactNode } from "react";
import { Badge } from "@makeplane/propel/components/badge";
import {
  AlertCircleOutline,
  ClosedPrOutline,
  DraftPrOutline,
  GitBranchOutline,
  GitCommitOutline,
  GitMergeOutline,
  NewTabOutline,
  OpenPrOutline,
  TickCircleOutline,
} from "@makeplane/propel/icons";
import { ActivityTimelineItem, ActivityTimelineTimestamp } from "@plane/blocks/activity";
import { mergeRequestRef, pipelineHeadSha, repoName, shortSha } from "@plane/blocks/agent-session";
import { useTranslation } from "@plane/i18n";
import type { TWorkItemMergeRequest, TWorkItemMergeRequestEvent } from "@plane/types";
import { calculateTimeAgo, renderFormattedDate, renderFormattedTime } from "@plane/utils";
import { ValidatedBadge } from "./validated-badge";

type Props = {
  mergeRequest: TWorkItemMergeRequest;
  event: TWorkItemMergeRequestEvent;
  /** Show the Validated badge on this row. */
  validated: boolean;
  /** Draw the activity rail down to the next entry. */
  showConnector: boolean;
};

function Code({ children }: { children: ReactNode }) {
  return <span className="font-code text-caption-md-regular text-primary">{children}</span>;
}

function ShortSha({ sha }: { sha: string }) {
  return <span className="font-code text-caption-md-regular text-tertiary">{sha}</span>;
}

function ExternalLink({ href, children }: { href: string; children: ReactNode }) {
  return (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      className="inline-flex items-center gap-1 rounded-sm text-caption-sm-medium text-link-primary hover:underline focus-visible:ring-2 focus-visible:ring-accent-strong focus-visible:outline-none"
    >
      {children}
      <NewTabOutline className="size-2.5 shrink-0" aria-hidden="true" />
    </a>
  );
}

function BranchChip({ branch }: { branch: string }) {
  return (
    <span className="inline-flex items-center gap-1 rounded-md border border-subtle bg-layer-1 px-1.5 py-0.5">
      <GitBranchOutline className="size-3 text-tertiary" aria-hidden="true" />
      <span className="font-code text-caption-sm-regular text-primary">{branch}</span>
    </span>
  );
}

/** Only http(s) links of the forge are shown, so a stored value can never become a script link. */
const safeUrl = (value: string | undefined): string | null => {
  if (!value) return null;
  try {
    const url = new URL(value);
    return url.protocol === "https:" || url.protocol === "http:" ? url.toString() : null;
  } catch {
    return null;
  }
};

/**
 * One merge request event on the Timeline: opened, pushed, a pipeline result, merged or closed. Each row shows
 * the actor on the forge, what happened, and the links of that event.
 */
export function MergeRequestEventRow({ mergeRequest, event, validated, showConnector }: Props) {
  const { t } = useTranslation();
  const ref = (
    <span className="font-medium text-primary">
      {t("work_item_timeline.merge_request.ref", { ref: mergeRequestRef(mergeRequest.provider, mergeRequest.number) })}
    </span>
  );
  const inRepo = (
    <>
      <span className="text-tertiary">{t("work_item_timeline.merge_request.in")}</span> <Code>{mergeRequest.repo}</Code>
    </>
  );
  const mergeRequestUrl = safeUrl(event.data.url || mergeRequest.url);
  const mergeRequestLink = mergeRequestUrl ? (
    <ExternalLink href={mergeRequestUrl}>
      {repoName(mergeRequest.repo)}
      {mergeRequestRef(mergeRequest.provider, mergeRequest.number)}
    </ExternalLink>
  ) : null;
  const branchChip = mergeRequest.branch ? <BranchChip branch={mergeRequest.branch} /> : null;

  let icon: ReactNode;
  let actor: string | undefined = event.actor || undefined;
  let body: ReactNode;
  let extra: ReactNode = null;

  switch (event.kind) {
    case "opened": {
      const isDraft = Boolean(event.data.draft);
      icon = isDraft ? <DraftPrOutline /> : <OpenPrOutline />;
      body = (
        <>
          {t("work_item_timeline.merge_request.opened")} {ref} {inRepo}
        </>
      );
      extra = (
        <>
          {branchChip}
          {isDraft && <Badge size="sm" variant="neutral" label={t("work_item_timeline.merge_request.draft")} />}
          {mergeRequestLink}
        </>
      );
      break;
    }
    case "pushed": {
      const sha = shortSha(event.data.after);
      icon = <GitCommitOutline />;
      body = (
        <>
          {t("work_item_timeline.merge_request.pushed_commit")} {sha && <ShortSha sha={sha} />} {inRepo}
        </>
      );
      extra = branchChip;
      break;
    }
    case "ci.finished": {
      const passed = event.data.status === "passed";
      const sha = pipelineHeadSha(mergeRequest, event);
      const pipelineUrl = safeUrl(event.data.url);
      icon = passed ? (
        <TickCircleOutline className="text-success-primary" />
      ) : (
        <AlertCircleOutline className="text-danger-primary" />
      );
      // A pipeline row has no actor: the forge runs it.
      actor = undefined;
      body = (
        <>
          {t("work_item_timeline.merge_request.pipeline")}
          {event.data.runId && <span className="font-medium text-primary"> #{event.data.runId}</span>}{" "}
          {t(
            passed
              ? "work_item_timeline.merge_request.pipeline_passed"
              : "work_item_timeline.merge_request.pipeline_failed"
          )}{" "}
          {ref}
        </>
      );
      extra =
        sha || pipelineUrl ? (
          <>
            {sha && <ShortSha sha={sha} />}
            {pipelineUrl && (
              <ExternalLink href={pipelineUrl}>{t("work_item_timeline.merge_request.open_pipeline")}</ExternalLink>
            )}
          </>
        ) : null;
      break;
    }
    case "merged": {
      icon = <GitMergeOutline className="text-label-purple-text" />;
      body = (
        <>
          {t("work_item_timeline.merge_request.merged")} {ref} {inRepo}
        </>
      );
      extra =
        validated || mergeRequestLink ? (
          <>
            {validated && <ValidatedBadge />}
            {mergeRequestLink}
          </>
        ) : null;
      break;
    }
    case "closed": {
      icon = <ClosedPrOutline className="text-danger-primary" />;
      body = (
        <>
          {t("work_item_timeline.merge_request.closed")} {ref} {t("work_item_timeline.merge_request.without_merging")}{" "}
          {inRepo}
        </>
      );
      extra = <Badge size="sm" variant="danger" label={t("work_item_timeline.merge_request.closed_badge")} />;
      break;
    }
    default:
      return null;
  }

  return (
    <ActivityTimelineItem
      id={`work-item-merge-request-event-${event.id}`}
      icon={icon}
      actor={actor}
      showConnector={showConnector}
      extra={extra}
      timestamp={
        <ActivityTimelineTimestamp
          tooltip={`${renderFormattedDate(new Date(event.occurred_at))} ${renderFormattedTime(event.occurred_at)}`}
        >
          {calculateTimeAgo(event.occurred_at)}
        </ActivityTimelineTimestamp>
      }
    >
      {body}
    </ActivityTimelineItem>
  );
}
