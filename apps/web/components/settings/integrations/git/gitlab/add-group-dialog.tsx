/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useState } from "react";
import { observer } from "mobx-react";
import { Button } from "@makeplane/propel/components/button";
import {
  Dialog,
  DialogActions,
  DialogBody,
  DialogContent,
  DialogHeader,
  DialogHeading,
  DialogMain,
  DialogTitle,
} from "@makeplane/propel/components/dialog";
import { InputField } from "@makeplane/propel/components/input-field";
import { isReconnectErrorCode } from "@plane/blocks/agent-run";
import { setToast } from "@plane/blocks/toast";
import { useTranslation } from "@plane/i18n";
import type { TAgentGitError } from "@plane/types";
import { useAgentGit } from "@/hooks/store/use-agent-git";
import { agentGitErrorMessage } from "../provider-meta";

type Props = {
  isOpen: boolean;
  onClose: () => void;
  workspaceSlug: string;
  /** For an error that means "connect again": the page then shows the reconnect state. */
  onReconnectError: (error: unknown) => void;
};

/** Add one more group to the GitLab connection. The stored token is used, so only the path is asked. */
export const AddGitlabGroupDialog = observer(function AddGitlabGroupDialog(props: Props) {
  const { isOpen, onClose, workspaceSlug, onReconnectError } = props;
  const { t } = useTranslation();
  const { addGitlabGroup } = useAgentGit();
  const [groupPath, setGroupPath] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const canSubmit = Boolean(groupPath.trim()) && !isSubmitting;

  const handleClose = () => {
    setGroupPath("");
    setError(null);
    onClose();
  };

  const handleSubmit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!canSubmit) return;
    setIsSubmitting(true);
    setError(null);
    try {
      const account = await addGitlabGroup(workspaceSlug, groupPath.trim());
      setToast({ type: "success", title: t("agent_git.accounts.group_added", { name: account.login }) });
      handleClose();
    } catch (addError) {
      if (isReconnectErrorCode((addError as TAgentGitError).error)) onReconnectError(addError);
      else setError(agentGitErrorMessage(t, addError));
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <Dialog
      open={isOpen}
      onOpenChange={(open) => {
        if (!open) handleClose();
      }}
    >
      <DialogContent size="sm">
        <form onSubmit={(event) => void handleSubmit(event)}>
          <DialogMain>
            <DialogHeader>
              <DialogHeading>
                <DialogTitle>{t("agent_git.accounts.add_group_title")}</DialogTitle>
              </DialogHeading>
            </DialogHeader>
            <DialogBody>
              <div className="flex flex-col gap-3">
                <InputField
                  size="lg"
                  orientation="vertical"
                  name="gitlab-add-group-path"
                  label={t("agent_git.gitlab.setup.group_label")}
                  hint={t("agent_git.accounts.add_group_hint")}
                  value={groupPath}
                  onChange={(event) => setGroupPath(event.target.value)}
                />
                {error && (
                  <p role="alert" className="text-caption-sm-regular text-danger-primary">
                    {error}
                  </p>
                )}
              </div>
            </DialogBody>
          </DialogMain>
          <DialogActions>
            <Button variant="secondary" size="md" stretch="auto" label={t("common.cancel")} onClick={handleClose} />
            <Button
              type="submit"
              variant="primary"
              size="md"
              stretch="auto"
              disabled={!canSubmit}
              loading={isSubmitting}
              label={isSubmitting ? t("common.adding") : t("common.add")}
            />
          </DialogActions>
        </form>
      </DialogContent>
    </Dialog>
  );
});
