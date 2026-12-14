/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useState } from "react";
import { observer } from "mobx-react";
// plane imports
import { Avatar } from "@makeplane/propel/components/avatar";
import { Row } from "@plane/blocks/layout";
import { useTranslation } from "@plane/i18n";
import { cn, calculateTimeAgo, getFileURL } from "@plane/utils";
// hooks
import { useNotification } from "@/hooks/store/notifications/use-notification";
import { useAppRouter } from "@/hooks/use-app-router";
import { useWorkspace } from "@/hooks/store/use-workspace";
// local imports
import { NotificationOption } from "./options";

type Props = {
  workspaceSlug: string;
  notificationId: string;
};

// Inbox card of a request to join the workspace. It follows the shape of the work item card, but has no
// work item: the second line shows the optional message of the requester.
export const NotificationJoinRequestItem = observer(function NotificationJoinRequestItem(props: Props) {
  const { workspaceSlug, notificationId } = props;
  // states
  const [isSnoozeStateModalOpen, setIsSnoozeStateModalOpen] = useState(false);
  const [customSnoozeModal, setCustomSnoozeModal] = useState(false);
  // router
  const router = useAppRouter();
  // plane hooks
  const { t } = useTranslation();
  // store hooks
  const { asJson: notification, markNotificationAsRead } = useNotification(notificationId);
  const { getWorkspaceBySlug } = useWorkspace();
  // derived values
  const workspace = getWorkspaceBySlug(workspaceSlug);
  const isUnread = notification.read_at === null;
  const triggeredBy = notification.triggered_by_details || undefined;
  const joinRequest = notification.data?.join_request;
  const emphasisClassName = isUnread ? "font-semibold" : "font-medium";

  const handleClick = async () => {
    if (isSnoozeStateModalOpen || customSnoozeModal) return;
    if (isUnread) {
      try {
        await markNotificationAsRead(workspaceSlug);
      } catch (error) {
        console.error(error);
      }
    }
    router.push(`/${workspaceSlug}/settings/members#pending-requests`);
  };

  if (!notification?.id || !workspace) return <></>;

  return (
    <Row
      className={cn("group relative flex cursor-pointer items-center gap-2 border-b border-subtle py-4 transition-all")}
      onClick={() => void handleClick()}
    >
      {isUnread && (
        <div className="absolute top-[50%] left-2 h-1.5 w-1.5 flex-shrink-0 rounded-full bg-accent-primary" />
      )}

      <div className="relative flex w-full gap-2">
        <div className="relative flex h-12 w-12 flex-shrink-0 items-center justify-center rounded-full bg-layer-1">
          {triggeredBy && (
            <Avatar
              alt={triggeredBy.display_name || triggeredBy.first_name}
              fallback={(triggeredBy.display_name || triggeredBy.first_name)?.[0]?.toUpperCase()}
              src={getFileURL(triggeredBy.avatar_url)}
              size="xl"
            />
          )}
        </div>

        <div className="w-full space-y-1">
          <div className="relative flex h-8 items-center gap-3">
            <div
              className={cn(
                "-mt-2 line-clamp-1 w-full truncate overflow-hidden break-all whitespace-normal",
                isUnread ? "text-body-xs-semibold text-primary" : "text-body-xs-regular text-secondary"
              )}
            >
              <span className={cn("text-primary", emphasisClassName)}>{triggeredBy?.display_name} </span>
              <span className="text-tertiary">{t("workspace_join.notification.requested_to_join")} </span>
              <span className={cn("text-primary", emphasisClassName)}>{workspace.name}</span>
            </div>
            <NotificationOption
              workspaceSlug={workspaceSlug}
              notificationId={notification.id}
              isSnoozeStateModalOpen={isSnoozeStateModalOpen}
              setIsSnoozeStateModalOpen={setIsSnoozeStateModalOpen}
              customSnoozeModal={customSnoozeModal}
              setCustomSnoozeModal={setCustomSnoozeModal}
            />
          </div>

          <div className="relative flex items-center gap-3 text-caption-sm-regular text-secondary">
            <div className="line-clamp-1 w-full truncate overflow-hidden break-words whitespace-normal">
              {joinRequest?.message
                ? `${t("workspace_join.notification.join_request")} · “${joinRequest.message}”`
                : t("workspace_join.notification.join_request")}
            </div>
            <p className="mt-auto flex-shrink-0 text-tertiary">
              {notification.created_at && calculateTimeAgo(notification.created_at)}
            </p>
          </div>
        </div>
      </div>
    </Row>
  );
});
