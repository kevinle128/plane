/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useState } from "react";
// plane imports
import { Button } from "@makeplane/propel/components/button";
import {
  Dialog,
  DialogActions,
  DialogBody,
  DialogClose,
  DialogCloseGroup,
  DialogContent,
  DialogHeader,
  DialogHeading,
  DialogMain,
  DialogTitle,
} from "@makeplane/propel/components/dialog";
import { Icon } from "@makeplane/propel/components/icon";
import { IconButton } from "@makeplane/propel/components/icon-button";
import { TextAreaField } from "@makeplane/propel/components/text-area-field";
import { CloseOutline } from "@makeplane/propel/icons";
import { setToast } from "@plane/blocks/toast";
import { useTranslation } from "@plane/i18n";
import type { IWorkspaceDiscoverItem } from "@plane/types";
// services
import { WorkspaceService } from "@/services/workspace.service";
// local imports
import { WorkspaceJoinListRow } from "./join-list-row";

// matches the limit the API enforces
const MAX_MESSAGE_LENGTH = 1000;

const workspaceService = new WorkspaceService();

type Props = {
  workspace: IWorkspaceDiscoverItem | null;
  onClose: () => void;
  onSent: () => void;
};

export function WorkspaceJoinRequestDialog(props: Props) {
  const { workspace, onClose, onSent } = props;
  // states
  const [message, setMessage] = useState("");
  const [isSending, setIsSending] = useState(false);
  // plane hooks
  const { t } = useTranslation();

  const handleClose = () => {
    if (isSending) return;
    setMessage("");
    onClose();
  };

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!workspace || isSending) return;
    setIsSending(true);
    try {
      await workspaceService.createWorkspaceJoinRequest(workspace.slug, message.trim());
      setToast({ type: "success", title: t("success"), message: t("workspace_join.dialog.sent") });
      setMessage("");
      onSent();
    } catch (error) {
      const apiError = error as { error?: string } | undefined;
      setToast({
        type: "error",
        title: t("error"),
        message: apiError?.error ?? t("something_went_wrong_please_try_again"),
      });
    } finally {
      setIsSending(false);
    }
  };

  return (
    <Dialog open={!!workspace} onOpenChange={(open) => !open && handleClose()}>
      <DialogContent size="xs">
        <DialogCloseGroup>
          <IconButton
            variant="ghost"
            size="xs"
            aria-label={t("close")}
            icon={<Icon icon={CloseOutline} />}
            disabled={isSending}
            render={<DialogClose />}
          />
        </DialogCloseGroup>
        <form onSubmit={(event) => void handleSubmit(event)} className="flex min-h-0 flex-1 flex-col">
          <DialogMain>
            <DialogHeader>
              <DialogHeading>
                <DialogTitle>{t("workspace_join.dialog.title")}</DialogTitle>
              </DialogHeading>
            </DialogHeader>
            <DialogBody>
              <div className="flex flex-col gap-4">
                {workspace && <WorkspaceJoinListRow workspace={workspace} variant="summary" />}
                <TextAreaField
                  size="lg"
                  name="message"
                  label={t("workspace_join.dialog.message_label")}
                  hint={t("workspace_join.dialog.message_hint")}
                  value={message}
                  maxLength={MAX_MESSAGE_LENGTH}
                  onChange={(event) => setMessage(event.target.value)}
                />
              </div>
            </DialogBody>
          </DialogMain>
          <DialogActions>
            <Button
              variant="secondary"
              size="md"
              stretch="auto"
              label={t("cancel")}
              onClick={handleClose}
              disabled={isSending}
            />
            <Button
              variant="primary"
              type="submit"
              size="md"
              stretch="auto"
              label={t("workspace_join.dialog.send")}
              loading={isSending}
            />
          </DialogActions>
        </form>
      </DialogContent>
    </Dialog>
  );
}
