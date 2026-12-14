/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

// plane imports
import { Badge } from "@makeplane/propel/components/badge";
import { Button } from "@makeplane/propel/components/button";
import { Icon } from "@makeplane/propel/components/icon";
import {
  ChevronRightOutline,
  ClockOutline,
  CloseCircleOutline,
  MembersOutline,
  TickCircleOutline,
} from "@makeplane/propel/icons";
import { useTranslation } from "@plane/i18n";
import type { IWorkspaceDiscoverItem } from "@plane/types";
import { cn } from "@plane/utils";
// components
import { WorkspaceLogo } from "@/components/workspace/logo";

type Props = {
  workspace: IWorkspaceDiscoverItem;
  // `summary` is the plain workspace card shown inside the request dialog
  variant?: "list" | "summary";
  onOpen?: (workspace: IWorkspaceDiscoverItem) => void;
  onRequest?: (workspace: IWorkspaceDiscoverItem) => void;
};

const ROW_CLASSNAME = "flex w-full items-center gap-3 rounded-lg border border-subtle px-3 py-2.5 text-left";

export function WorkspaceJoinListRow(props: Props) {
  const { workspace, variant = "list", onOpen, onRequest } = props;
  // plane hooks
  const { t } = useTranslation();

  const details = (
    <>
      <WorkspaceLogo logo={workspace.logo_url} name={workspace.name} classNames="size-8 shrink-0 rounded-lg" />
      <span className="flex min-w-0 flex-1 flex-col">
        <span className="truncate text-body-sm-medium text-primary">{workspace.name}</span>
        <span className="flex items-center gap-1 text-body-xs-regular text-tertiary">
          <MembersOutline className="size-3.5" aria-hidden />
          {t("member", { count: workspace.total_members })}
        </span>
      </span>
    </>
  );

  if (variant === "summary") return <div className={cn(ROW_CLASSNAME, "bg-layer-1")}>{details}</div>;

  // a joined workspace opens on click, the whole row is the target
  if (workspace.state === "joined") {
    return (
      <li>
        <button
          type="button"
          className={cn(
            ROW_CLASSNAME,
            "cursor-pointer bg-layer-2 hover:bg-layer-transparent-hover focus-visible:ring-2 focus-visible:ring-accent-strong focus-visible:outline-none"
          )}
          onClick={() => onOpen?.(workspace)}
        >
          {details}
          <Badge
            variant="success"
            size="sm"
            label={t("workspace_join.state.joined")}
            startIcon={<Icon icon={TickCircleOutline} />}
          />
          <ChevronRightOutline className="size-4 shrink-0 text-tertiary" aria-hidden />
        </button>
      </li>
    );
  }

  return (
    <li className={cn(ROW_CLASSNAME, "bg-layer-2")}>
      {details}
      {workspace.state === "pending" && (
        <Badge variant="warning" size="sm" label={t("common.pending")} startIcon={<Icon icon={ClockOutline} />} />
      )}
      {workspace.state === "rejected" && (
        <Badge
          variant="danger"
          size="sm"
          label={t("workspace_join.state.rejected")}
          startIcon={<Icon icon={CloseCircleOutline} />}
        />
      )}
      {(workspace.state === "none" || workspace.state === "rejected") && (
        <Button
          variant="secondary"
          size="sm"
          stretch="auto"
          label={
            workspace.state === "rejected" ? t("workspace_join.request_again") : t("workspace_join.request_to_join")
          }
          onClick={() => onRequest?.(workspace)}
        />
      )}
    </li>
  );
}
