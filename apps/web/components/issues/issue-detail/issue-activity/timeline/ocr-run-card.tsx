/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import type { ReactNode } from "react";
import { observer } from "mobx-react";
import { Badge } from "@makeplane/propel/components/badge";
import { AgentOutline, GitBranchOutline, ShieldOutline } from "@makeplane/propel/icons";
import { ActivityCommentCard, ActivityCommentHeader, ActivityTimelineTimestamp } from "@plane/blocks/activity";
import {
  SessionStatusLabel,
  formatSessionDuration,
  formatSessionRange,
  getOcrRunState,
  groupOcrRounds,
  mergeRequestRef,
  ocrRunSummary,
  ocrStepResult,
  ocrStepStatus,
} from "@plane/blocks/agent-session";
import type { TOcrRunState, TOcrRunSummary } from "@plane/blocks/agent-session";
import { useTranslation } from "@plane/i18n";
import type { TWorkItemOcrRun, TWorkItemOcrStep } from "@plane/types";
import { calculateTimeAgo, renderFormattedDate, renderFormattedTime } from "@plane/utils";
import { CopySessionId } from "./copy-session-id";
import { useRunningTick } from "./session-card";
import { ValidatedBadge } from "./validated-badge";

type Props = {
  run: TWorkItemOcrRun;
  /** The run passed on the head commit of its merge request, so its result badge gets Validated. */
  validated: boolean;
  /** Draw the activity rail down to the next entry. */
  showConnector: boolean;
};

type TTranslate = (key: string, params?: Record<string, unknown>) => string;

const RESULT_BADGES: Record<TOcrRunState, { variant: "indigo" | "success" | "warning" | "danger"; icon?: ReactNode }> =
  {
    reviewing: { variant: "indigo" },
    passed: { variant: "success", icon: <ShieldOutline /> },
    needs_person: { variant: "warning" },
    failed: { variant: "danger" },
  };

const SEPARATOR = " · ";

function summaryText(summary: TOcrRunSummary, t: TTranslate, now: Date, locale: string): string {
  const rounds = (count: number) => t("work_item_timeline.ocr.summary.rounds", { count });
  switch (summary.state) {
    case "reviewing":
      return [
        t("work_item_timeline.ocr.summary.round_of_max", { round: summary.round, max: summary.maxRounds }),
        t("work_item_timeline.ocr.summary.running"),
      ].join(SEPARATOR);
    case "passed":
      return [
        rounds(summary.rounds),
        summary.startedAt
          ? formatSessionRange(summary.startedAt, summary.finishedAt, now, {
              nowLabel: t("work_item_timeline.now"),
              locale,
            })
          : null,
        t("work_item_timeline.ocr.summary.max_rounds", { count: summary.maxRounds }),
      ]
        .filter(Boolean)
        .join(SEPARATOR);
    case "needs_person":
      return [
        rounds(summary.rounds),
        summary.maxReached ? t("work_item_timeline.ocr.summary.max_reached") : null,
        summary.issuesLeft === null
          ? null
          : t("work_item_timeline.ocr.summary.issues_left", { count: summary.issuesLeft }),
      ]
        .filter(Boolean)
        .join(SEPARATOR);
    default:
      return [rounds(summary.rounds), t("work_item_timeline.ocr.summary.stopped")].join(SEPARATOR);
  }
}

function StepResult({ step }: { step: TWorkItemOcrStep }) {
  const { t } = useTranslation();
  const result = ocrStepResult(step);
  let content: ReactNode = null;
  switch (result.kind) {
    case "review": {
      let findings: string | null = null;
      if (result.findings !== null) {
        findings =
          result.findings > 0
            ? t("work_item_timeline.ocr.found_issues", { count: result.findings })
            : t("work_item_timeline.ocr.no_issues");
      }
      content = [findings, result.reportOnly ? t("work_item_timeline.ocr.report_only") : null]
        .filter(Boolean)
        .join(SEPARATOR);
      break;
    }
    case "commit":
      content = (
        <>
          {t("work_item_timeline.ocr.pushed_commit")} <span className="font-code text-tertiary">{result.sha}</span>
        </>
      );
      break;
    case "no_commit":
      content = t("work_item_timeline.ocr.no_commit");
      break;
    case "timed_out":
      content = t("work_item_timeline.ocr.timed_out");
      break;
    default:
      return null;
  }
  return <span className="text-caption-sm-regular text-secondary">{content}</span>;
}

function StepRow({ step, now }: { step: TWorkItemOcrStep; now: Date }) {
  const { t, currentLocale } = useTranslation();
  return (
    <div className="flex flex-wrap items-center gap-x-2 gap-y-1 py-1">
      {step.harness && (
        <Badge
          size="sm"
          variant={step.harness === "Claude Code" ? "indigo" : "neutral"}
          label={step.harness}
          startIcon={<AgentOutline />}
        />
      )}
      <span className="text-body-xs-medium text-primary">{t(`work_item_timeline.ocr.step.${step.step}`)}</span>
      <SessionStatusLabel state={ocrStepStatus(step)} />
      {step.started_at && (
        <>
          <span className="font-code text-caption-sm-regular text-tertiary">
            {formatSessionRange(step.started_at, step.finished_at, now, {
              nowLabel: t("work_item_timeline.now"),
              locale: currentLocale,
            })}
          </span>
          <span className="font-code text-caption-sm-regular text-tertiary">
            {formatSessionDuration(step.started_at, step.finished_at, now)}
          </span>
        </>
      )}
      <StepResult step={step} />
      <span className="ms-auto" />
      {step.session_id && <CopySessionId sessionId={step.session_id} compact />}
    </div>
  );
}

/**
 * One OCR review and fix chain on a merge request: the result badge, a summary line, and per round its review
 * step and fix step with their agent, state, times, result and session ID.
 */
export const OcrRunCard = observer(function OcrRunCard({ run, validated, showConnector }: Props) {
  const { t, currentLocale } = useTranslation();
  const isRunning = run.finished_at === null || run.steps.some((step) => step.status === "running");
  useRunningTick(isRunning);
  const now = new Date();
  const state = getOcrRunState(run);
  const badge = RESULT_BADGES[state];
  const rounds = groupOcrRounds(run);
  const startedAt = run.started_at;

  return (
    <ActivityCommentCard
      id={`work-item-ocr-run-${run.id}`}
      showConnector={showConnector}
      icon={<AgentOutline />}
      avatar={
        <span className="grid size-4 place-items-center rounded-full bg-label-purple-bg-strong text-on-color">
          <AgentOutline className="size-2.5" aria-hidden="true" />
        </span>
      }
      header={
        <ActivityCommentHeader
          author={t("work_item_timeline.ocr.author")}
          action={
            <>
              {t("work_item_timeline.ocr.action")}{" "}
              <span className="font-medium text-primary">
                {t("work_item_timeline.merge_request.ref", { ref: mergeRequestRef(run.provider, run.number) })}
              </span>
            </>
          }
          timestamp={
            startedAt ? (
              <ActivityTimelineTimestamp
                tooltip={`${renderFormattedDate(new Date(startedAt))} ${renderFormattedTime(startedAt)}`}
              >
                {calculateTimeAgo(startedAt)}
              </ActivityTimelineTimestamp>
            ) : undefined
          }
          actions={
            <>
              <Badge
                size="sm"
                variant={badge.variant}
                startIcon={badge.icon}
                label={t(`work_item_timeline.ocr.result.${state}`)}
              />
              {validated && <ValidatedBadge />}
            </>
          }
        />
      }
    >
      <div className="flex flex-col gap-2">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-caption-sm-regular text-tertiary">
          {run.repo && (
            <span className="inline-flex items-center gap-1 text-caption-md-regular text-secondary">
              <GitBranchOutline className="size-3.5 text-tertiary" aria-hidden="true" />
              <span className="font-code">{run.repo}</span>
            </span>
          )}
          <span>{summaryText(ocrRunSummary(run), t, now, currentLocale)}</span>
        </div>
        {rounds.length > 0 && (
          <div className="rounded-lg border border-subtle bg-layer-1 px-3 py-2">
            {rounds.map(({ round, steps }) => (
              <div key={round} className="flex gap-3 border-t border-subtle pt-2 first:border-t-0 first:pt-0">
                <div className="w-16 shrink-0 pt-1.5 text-caption-sm-medium text-tertiary">
                  {t("work_item_timeline.ocr.round", { round })}
                </div>
                <div className="min-w-0 flex-1">
                  {steps.map((step) => (
                    <StepRow key={`${step.round}-${step.step}`} step={step} now={now} />
                  ))}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </ActivityCommentCard>
  );
});
