/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useEffect, useRef, useState } from "react";
import { observer } from "mobx-react";
import { useParams } from "next/navigation";
import useSWR from "swr";
// plane imports
import { ROLE } from "@plane/constants";
import { useTranslation } from "@plane/i18n";
import { Avatar } from "@makeplane/propel/components/avatar";
import { Button } from "@makeplane/propel/components/button";
import { Collapsible } from "@makeplane/propel/components/collapsible";
import { ChevronDownOutline } from "@makeplane/propel/icons";
import { Select, SelectDropdownPlacementContext } from "@plane/blocks/select";
import { setToast } from "@plane/blocks/toast";
import type { IWorkspaceJoinRequest } from "@plane/types";
import { getFileURL, renderFormattedDate, renderFormattedTime } from "@plane/utils";
// components
import { CountChip } from "@/components/common/count-chip";
// hooks
import { useWorkspaceNotifications } from "@/hooks/store/notifications";
import { useMember } from "@/hooks/store/use-member";
// services
import { WorkspaceService } from "@/services/workspace.service";

type TRoleOption = { key: number; label: string };

const PENDING_REQUESTS_ANCHOR = "pending-requests";
const DEFAULT_ROLE = 15;
// highest role first, as in the role list of the member table
const ROLE_OPTIONS: TRoleOption[] = [20, 15, 5].map((key) => ({ key, label: ROLE[key as keyof typeof ROLE] }));
// The role list opens flush with the trigger's right edge, as it does in the pending invites rows.
const ROLE_DROPDOWN_PLACEMENT = { side: "bottom", align: "end" } as const;

const workspaceService = new WorkspaceService();

type TRequestRowProps = {
  joinRequest: IWorkspaceJoinRequest;
  isBusy: boolean;
  onApprove: (joinRequest: IWorkspaceJoinRequest, role: number) => void;
  onReject: (joinRequest: IWorkspaceJoinRequest) => void;
};

function JoinRequestRow(props: TRequestRowProps) {
  const { joinRequest, isBusy, onApprove, onReject } = props;
  // states
  const [role, setRole] = useState<number>(DEFAULT_ROLE);
  // plane hooks
  const { t } = useTranslation();
  // derived values
  const { user } = joinRequest;
  const fullName = [user.first_name, user.last_name].filter(Boolean).join(" ") || user.display_name;
  const requestedAt = `${renderFormattedDate(joinRequest.created_at) ?? ""} · ${renderFormattedTime(joinRequest.created_at)}`;

  return (
    <div className="flex w-full flex-wrap items-center justify-between gap-3 rounded px-3 py-3 hover:bg-layer-transparent-hover">
      <div className="flex min-w-0 items-center gap-4">
        <Avatar
          size="lg"
          alt={fullName}
          fallback={(fullName || user.email)[0]?.toUpperCase()}
          src={getFileURL(user.avatar_url ?? "")}
        />
        <div className="flex min-w-0 flex-col">
          <span className="truncate text-body-xs-regular text-primary">
            {fullName} · {user.email}
          </span>
          <span className="text-caption-md-regular break-words whitespace-pre-wrap text-tertiary">
            {joinRequest.message ? `“${joinRequest.message}”` : t("workspace_join.requests.no_message")} · {requestedAt}
          </span>
        </div>
      </div>
      <div className="flex items-center gap-2">
        <SelectDropdownPlacementContext.Provider value={ROLE_DROPDOWN_PLACEMENT}>
          <Select<TRoleOption>
            value={ROLE_OPTIONS.find((option) => option.key === role) ?? null}
            onChange={(value) => setRole(Number(value))}
            getValues={() => ROLE_OPTIONS}
            getOptionValue={(option) => String(option.key)}
            getOptionLabel={(option) => option.label}
            disabled={isBusy}
            showSearch={false}
            pinSelected={false}
          >
            <Select.Trigger<TRoleOption> variant="pill-sm" appendIcon={<ChevronDownOutline />}>
              <span className="min-w-0 truncate">{ROLE[role as keyof typeof ROLE]}</span>
            </Select.Trigger>
          </Select>
        </SelectDropdownPlacementContext.Provider>
        <Button
          variant="primary"
          size="sm"
          stretch="auto"
          label={t("workspace_join.requests.approve")}
          disabled={isBusy}
          onClick={() => onApprove(joinRequest, role)}
        />
        <Button
          variant="secondary"
          size="sm"
          stretch="auto"
          label={t("workspace_join.requests.reject")}
          disabled={isBusy}
          onClick={() => onReject(joinRequest)}
        />
      </div>
    </div>
  );
}

// Pending requests to join the workspace; admins approve with a role or reject.
export const WorkspaceJoinRequestsList = observer(function WorkspaceJoinRequestsList() {
  // states
  const [isOpen, setIsOpen] = useState(true);
  const [busyRequestId, setBusyRequestId] = useState<string | null>(null);
  // refs
  const sectionRef = useRef<HTMLDivElement>(null);
  // router
  const { workspaceSlug } = useParams();
  // plane hooks
  const { t } = useTranslation();
  // store hooks
  const {
    workspace: { fetchWorkspaceMembers },
  } = useMember();
  const { getUnreadNotificationsCount } = useWorkspaceNotifications();
  // data
  const slug = workspaceSlug?.toString();
  const {
    data: joinRequests,
    error,
    mutate,
  } = useSWR(slug ? `WORKSPACE_JOIN_REQUESTS_${slug}` : null, () =>
    workspaceService.getWorkspaceJoinRequests(slug as string)
  );

  // The inbox card links here with a hash, so scroll the section into view once it exists.
  const hasRequests = !!joinRequests && joinRequests.length > 0;
  useEffect(() => {
    if (hasRequests && window.location.hash === `#${PENDING_REQUESTS_ANCHOR}`) {
      setIsOpen(true);
      sectionRef.current?.scrollIntoView({ block: "start" });
    }
  }, [hasRequests]);

  const handleError = (error: unknown) => {
    const apiError = error as { error?: string } | undefined;
    setToast({
      type: "error",
      title: t("error"),
      message: apiError?.error ?? t("something_went_wrong_please_try_again"),
    });
  };

  const handleDecision = async (joinRequest: IWorkspaceJoinRequest, decision: () => Promise<void>, doneKey: string) => {
    if (!slug || busyRequestId) return;
    setBusyRequestId(joinRequest.id);
    try {
      await decision();
      setToast({ type: "success", title: t("success"), message: t(doneKey) });
    } catch (error) {
      handleError(error);
    } finally {
      // refresh in every case: another admin may already have answered this request
      try {
        // deciding a request marks its inbox items as read, so the unread badge changes too
        await Promise.all([mutate(), fetchWorkspaceMembers(slug), getUnreadNotificationsCount(slug)]);
      } catch (error) {
        console.error(error);
      }
      setBusyRequestId(null);
    }
  };

  // A failed load must not look like an empty list (SWR keeps a cached empty list on error): the inbox card sends
  // admins here to answer requests.
  if (error && !hasRequests)
    return (
      <div id={PENDING_REQUESTS_ANCHOR} className="flex shrink-0 items-center justify-between gap-3 pt-4">
        <p role="alert" className="text-body-sm-regular text-danger-primary">
          {t("something_went_wrong_please_try_again")}
        </p>
        <Button variant="secondary" size="sm" stretch="auto" label={t("common.retry")} onClick={() => void mutate()} />
      </div>
    );

  if (!hasRequests) return null;

  return (
    <div id={PENDING_REQUESTS_ANCHOR} ref={sectionRef} className="shrink-0 scroll-mt-4 pt-4">
      <Collapsible
        open={isOpen}
        onOpenChange={setIsOpen}
        trigger={
          <span className="flex items-center gap-2">
            <span className="text-h5-medium">{t("workspace_join.requests.title")}</span>
            <CountChip count={joinRequests.length} />
          </span>
        }
      >
        <div className="flex flex-col items-center gap-1.5 rounded-md bg-surface-1 py-1.5">
          {joinRequests.map((joinRequest) => (
            <JoinRequestRow
              key={joinRequest.id}
              joinRequest={joinRequest}
              isBusy={busyRequestId !== null}
              onApprove={(item, role) =>
                void handleDecision(
                  item,
                  () => workspaceService.approveWorkspaceJoinRequest(slug as string, item.id, role),
                  "workspace_join.requests.approved"
                )
              }
              onReject={(item) =>
                void handleDecision(
                  item,
                  () => workspaceService.rejectWorkspaceJoinRequest(slug as string, item.id),
                  "workspace_join.requests.rejected"
                )
              }
            />
          ))}
        </div>
      </Collapsible>
    </div>
  );
});
