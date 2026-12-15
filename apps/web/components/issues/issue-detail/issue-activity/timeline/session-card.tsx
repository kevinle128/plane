/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useEffect, useState } from "react";
import { observer } from "mobx-react";
import { Avatar } from "@makeplane/propel/components/avatar";
import { Badge } from "@makeplane/propel/components/badge";
import { AgentOutline, GitBranchOutline } from "@makeplane/propel/icons";
import { ActivityCommentCard, ActivityCommentHeader, ActivityTimelineTimestamp } from "@plane/blocks/activity";
import { SessionStatusLabel, formatSessionDuration, formatSessionRange } from "@plane/blocks/agent-session";
import { useTranslation } from "@plane/i18n";
import type { TWorkItemSession } from "@plane/types";
import { calculateTimeAgo, getFileURL, renderFormattedDate, renderFormattedTime } from "@plane/utils";
import { CopySessionId } from "./copy-session-id";

type Props = {
  session: TWorkItemSession;
  /** Draw the activity rail down to the next entry. */
  showConnector: boolean;
};

/** Re-render interval that keeps the duration of a running session or OCR step moving between refetches. */
const SESSION_TICK_MS = 30_000;

const SESSION_ACTION_KEYS: Record<TWorkItemSession["state"], string> = {
  active: "work_item_timeline.session.running",
  idle: "work_item_timeline.session.idle",
  completed: "work_item_timeline.session.ran",
};

export const getSessionCardId = (sessionId: string) => `work-item-session-${sessionId}`;

/** While `running` is true, re-render on an interval so the duration of a running item keeps moving between refetches. */
export function useRunningTick(running: boolean): void {
  const [, setTick] = useState(0);
  useEffect(() => {
    if (!running) return;
    const timer = setInterval(() => setTick((count) => count + 1), SESSION_TICK_MS);
    return () => clearInterval(timer);
  }, [running]);
}

/** One agent session of the work item: who ran it, where, its state and time, and the latest recap. */
export const SessionCard = observer(function SessionCard({ session, showConnector }: Props) {
  const { t, currentLocale } = useTranslation();
  const isCompleted = session.state === "completed";
  // A running session has no end time, so a timer re-renders the card to keep its duration moving.
  useRunningTick(!isCompleted);
  const now = new Date();
  const name = session.user?.display_name || session.user_name;
  const startedAt = session.started_at;
  const purposeKey = `work_item_timeline.purpose.${session.purpose}`;
  const purposeLabel = t(purposeKey) !== purposeKey ? t(purposeKey) : session.purpose;

  return (
    <ActivityCommentCard
      id={getSessionCardId(session.session_id)}
      showConnector={showConnector}
      icon={<AgentOutline />}
      avatar={
        <Avatar
          alt={name}
          fallback={name[0]?.toUpperCase()}
          size="2xs"
          src={getFileURL(session.user?.avatar_url ?? "")}
        />
      }
      header={
        <ActivityCommentHeader
          author={name}
          action={t(SESSION_ACTION_KEYS[session.state])}
          timestamp={
            startedAt ? (
              <ActivityTimelineTimestamp
                tooltip={`${renderFormattedDate(startedAt)} ${renderFormattedTime(startedAt)}`}
              >
                {calculateTimeAgo(startedAt)}
              </ActivityTimelineTimestamp>
            ) : undefined
          }
        />
      }
    >
      <div className="flex flex-col gap-2">
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
          {session.harness && <Badge size="sm" variant="indigo" label={session.harness} startIcon={<AgentOutline />} />}
          <Badge size="sm" variant="neutral" label={purposeLabel} />
          {session.repo && (
            <span className="inline-flex items-center gap-1 text-caption-md-regular text-secondary">
              <GitBranchOutline className="size-3.5 text-tertiary" aria-hidden="true" />
              <span className="font-code">{session.repo}</span>
            </span>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <SessionStatusLabel state={session.state} />
          {startedAt && (
            <>
              <span className="font-code text-caption-sm-regular text-tertiary">
                {formatSessionRange(startedAt, session.ended_at, now, {
                  nowLabel: t("work_item_timeline.now"),
                  locale: currentLocale,
                })}
              </span>
              <span className="font-code text-caption-sm-regular text-tertiary">
                {formatSessionDuration(startedAt, session.ended_at, now)}
              </span>
            </>
          )}
          {session.turns !== null && (
            <span className="text-caption-sm-regular text-tertiary">
              {t("work_item_timeline.session.turns", { count: session.turns })}
            </span>
          )}
          <span className="ms-auto" />
          <CopySessionId sessionId={session.session_id} />
        </div>
        {session.recap && (
          <div className="rounded-lg border border-subtle bg-layer-1 px-3 py-2">
            <div className="mb-1 flex items-center gap-2 text-caption-sm-medium text-tertiary">
              <span>{t("work_item_timeline.recap")}</span>
              {session.recap_at && (
                <span className="font-code">
                  {t("work_item_timeline.recap_updated", { time: renderFormattedTime(session.recap_at) })}
                </span>
              )}
            </div>
            <div className="text-caption-md-regular break-words whitespace-pre-wrap text-secondary">
              {session.recap}
            </div>
          </div>
        )}
      </div>
    </ActivityCommentCard>
  );
});
