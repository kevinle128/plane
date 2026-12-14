/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useState } from "react";
import { observer } from "mobx-react";
import useSWR from "swr";
// plane imports
import { Button } from "@makeplane/propel/components/button";
import { useTranslation } from "@plane/i18n";
import type { IWorkspaceDiscoverItem } from "@plane/types";
// hooks
import { useInstance } from "@/hooks/store/use-instance";
// services
import { WorkspaceService } from "@/services/workspace.service";
// local imports
import { WorkspaceCreationDisabledNotice } from "@/components/onboarding/steps/workspace/creation-disabled-notice";
import { WorkspaceJoinListRow } from "./join-list-row";
import { WorkspaceJoinRequestDialog } from "./join-request-dialog";

const DISCOVER_WORKSPACES_KEY = "WORKSPACE_DISCOVER";

const workspaceService = new WorkspaceService();

type Props = {
  // opens a workspace the user already belongs to
  onOpenWorkspace: (workspace: IWorkspaceDiscoverItem) => void | Promise<void>;
  onCreateWorkspace: () => void;
};

export const WorkspaceJoinList = observer(function WorkspaceJoinList(props: Props) {
  const { onOpenWorkspace, onCreateWorkspace } = props;
  // states
  const [requestTarget, setRequestTarget] = useState<IWorkspaceDiscoverItem | null>(null);
  // plane hooks
  const { t } = useTranslation();
  // store hooks
  const { config } = useInstance();
  // derived values
  const isWorkspaceCreationDisabled = config?.is_workspace_creation_disabled ?? false;
  // data
  const {
    data: workspaces,
    error,
    mutate,
  } = useSWR(DISCOVER_WORKSPACES_KEY, () => workspaceService.discoverWorkspaces());

  return (
    <div className="flex flex-col gap-8">
      <div className="flex flex-col gap-2 text-left">
        <h1 className="text-h4-semibold text-primary">{t("join_a_workspace")}</h1>
        <p className="text-body-md-regular text-tertiary">{t("workspace_join.description")}</p>
      </div>
      {error ? (
        <p role="alert" className="text-body-sm-regular text-danger-primary">
          {t("workspace_join.dialog.load_error")}
        </p>
      ) : workspaces && workspaces.length === 0 && isWorkspaceCreationDisabled ? (
        <WorkspaceCreationDisabledNotice />
      ) : (
        <ul className="flex flex-col gap-3">
          {(workspaces ?? []).map((workspace) => (
            <WorkspaceJoinListRow
              key={workspace.id}
              workspace={workspace}
              onOpen={(item) => void onOpenWorkspace(item)}
              onRequest={setRequestTarget}
            />
          ))}
        </ul>
      )}
      {!isWorkspaceCreationDisabled && (
        <Button
          variant="ghost"
          size="lg"
          stretch="full"
          label={t("workspace_join.create_new_workspace")}
          onClick={onCreateWorkspace}
        />
      )}
      <WorkspaceJoinRequestDialog
        workspace={requestTarget}
        onClose={() => setRequestTarget(null)}
        onSent={() => {
          setRequestTarget(null);
          void mutate();
        }}
      />
    </div>
  );
});
