/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { observer } from "mobx-react";
import Link from "next/link";
// plane imports
import { PlaneLogo } from "@plane/blocks/icons";
import { setToast } from "@plane/blocks/toast";
import { useTranslation } from "@plane/i18n";
import type { IWorkspaceDiscoverItem } from "@plane/types";
// components
import { WorkspaceJoinList } from "@/components/workspace/join/join-list";
// hooks
import { useWorkspace } from "@/hooks/store/use-workspace";
import { useUser, useUserProfile } from "@/hooks/store/user";
import { useAppRouter } from "@/hooks/use-app-router";
// wrappers
import { AuthenticationWrapper } from "@/lib/wrappers/authentication-wrapper";

const JoinWorkspacePage = observer(function JoinWorkspacePage() {
  // router
  const router = useAppRouter();
  // plane hooks
  const { t } = useTranslation();
  // store hooks
  const { data: currentUser } = useUser();
  const { updateUserProfile } = useUserProfile();
  const { fetchWorkspaces } = useWorkspace();

  // A request may have been approved since the workspaces were last loaded, so refresh them first.
  const handleOpenWorkspace = async (workspace: IWorkspaceDiscoverItem) => {
    try {
      await fetchWorkspaces();
      await updateUserProfile({ last_workspace_id: workspace.id });
      router.push(`/${workspace.slug}`);
    } catch {
      setToast({
        type: "error",
        title: t("error"),
        message: t("something_went_wrong_please_try_again"),
      });
    }
  };

  return (
    <AuthenticationWrapper>
      <div className="flex h-full flex-col gap-y-2 overflow-hidden bg-surface-1 sm:flex-row sm:gap-y-0">
        <div className="relative h-1/6 flex-shrink-0 sm:w-2/12 md:w-3/12 lg:w-1/5">
          <div className="absolute top-1/2 left-0 h-[0.5px] w-full -translate-y-1/2 border-b-[0.5px] border-subtle sm:top-0 sm:left-1/2 sm:h-screen sm:w-[0.5px] sm:-translate-x-1/2 sm:translate-y-0 sm:border-r-[0.5px] md:left-1/3" />
          <Link
            className="absolute top-1/2 left-5 grid -translate-y-1/2 place-items-center px-3 sm:top-12 sm:left-1/2 sm:-translate-x-[15px] sm:translate-y-0 sm:px-0 sm:py-5 md:left-1/3"
            href="/"
          >
            <PlaneLogo className="h-9 w-auto text-primary" />
          </Link>
          <div className="absolute top-1/4 right-4 -translate-y-1/2 text-body-xs-regular text-primary sm:fixed sm:top-12 sm:right-16 sm:translate-y-0 sm:py-5">
            {currentUser?.email}
          </div>
        </div>
        <div className="relative flex h-full justify-center overflow-y-auto px-8 py-8 sm:w-10/12 sm:items-center sm:justify-start sm:p-0 sm:pr-[8.33%] md:w-9/12 lg:w-4/5">
          <div className="w-full max-w-[30rem]">
            <WorkspaceJoinList
              onOpenWorkspace={handleOpenWorkspace}
              onCreateWorkspace={() => router.push("/create-workspace")}
            />
          </div>
        </div>
      </div>
    </AuthenticationWrapper>
  );
});

export default JoinWorkspacePage;
