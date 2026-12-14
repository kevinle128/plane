/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import React, { useEffect, useState } from "react";
import { observer } from "mobx-react";
// plane imports
import { setToast } from "@plane/blocks/toast";
import { useTranslation } from "@plane/i18n";
import type { IWorkspaceDiscoverItem, IWorkspaceMemberInvitation } from "@plane/types";
import { ECreateOrJoinWorkspaceViews, EOnboardingSteps } from "@plane/types";
// components
import { WorkspaceJoinList } from "@/components/workspace/join/join-list";
// hooks
import { useWorkspace } from "@/hooks/store/use-workspace";
import { useUser, useUserProfile, useUserSettings } from "@/hooks/store/user";
import { useAppRouter } from "@/hooks/use-app-router";
// local components
import { WorkspaceCreateStep, WorkspaceJoinInvitesStep } from "./";

type Props = {
  invitations: IWorkspaceMemberInvitation[];
  handleStepChange: (step: EOnboardingSteps, skipInvites?: boolean) => void;
};

// a user with invitations sees them first; everyone else sees the workspaces they can ask to join
const getDefaultView = (invitations: IWorkspaceMemberInvitation[]) =>
  invitations.length > 0 ? ECreateOrJoinWorkspaceViews.WORKSPACE_JOIN : ECreateOrJoinWorkspaceViews.WORKSPACE_DISCOVER;

export const WorkspaceSetupStep = observer(function WorkspaceSetupStep({ invitations, handleStepChange }: Props) {
  // states
  const [currentView, setCurrentView] = useState<ECreateOrJoinWorkspaceViews>(getDefaultView(invitations));
  // router
  const router = useAppRouter();
  // plane hooks
  const { t } = useTranslation();
  // store hooks
  const { data: user } = useUser();
  const { fetchWorkspaces } = useWorkspace();
  const { finishUserOnboarding } = useUserProfile();
  const { fetchCurrentUserSettings } = useUserSettings();

  // Depends on the count, not the array: a failed invitations request yields a new empty array on every
  // render, which would reset the view and throw the user out of the create form.
  const invitationCount = invitations.length;
  useEffect(() => {
    setCurrentView(
      invitationCount > 0 ? ECreateOrJoinWorkspaceViews.WORKSPACE_JOIN : ECreateOrJoinWorkspaceViews.WORKSPACE_DISCOVER
    );
  }, [invitationCount]);

  // The user is already a member (a request was approved), so finish onboarding the way the invite flow does
  // and open that workspace.
  const handleOpenJoinedWorkspace = async (workspace: IWorkspaceDiscoverItem) => {
    try {
      await fetchWorkspaces();
      await fetchCurrentUserSettings();
      // finishing onboarding stores the opened workspace as the last one, so the auth wrapper and this
      // navigation agree on the destination
      await finishUserOnboarding(workspace.id);
      router.replace(`/${workspace.slug}`);
    } catch (error) {
      console.error(error);
      setToast({
        type: "error",
        title: t("error"),
        message: t("something_went_wrong_please_try_again"),
      });
    }
  };

  switch (currentView) {
    case ECreateOrJoinWorkspaceViews.WORKSPACE_JOIN:
      return (
        <WorkspaceJoinInvitesStep
          invitations={invitations}
          handleNextStep={async () => {
            handleStepChange(EOnboardingSteps.WORKSPACE_CREATE_OR_JOIN, true);
          }}
          handleCurrentViewChange={() => setCurrentView(ECreateOrJoinWorkspaceViews.WORKSPACE_CREATE)}
        />
      );
    case ECreateOrJoinWorkspaceViews.WORKSPACE_DISCOVER:
      return (
        // the list is wider than the other steps: rows carry a state label and an action next to the name
        <div className="sm:-mx-12">
          <WorkspaceJoinList
            onOpenWorkspace={handleOpenJoinedWorkspace}
            onCreateWorkspace={() => setCurrentView(ECreateOrJoinWorkspaceViews.WORKSPACE_CREATE)}
          />
        </div>
      );
    default:
      return (
        <WorkspaceCreateStep
          user={user}
          onComplete={(skipInvites) => handleStepChange(EOnboardingSteps.WORKSPACE_CREATE_OR_JOIN, skipInvites)}
          handleCurrentViewChange={() =>
            setCurrentView(
              invitations.length > 0
                ? ECreateOrJoinWorkspaceViews.WORKSPACE_JOIN
                : ECreateOrJoinWorkspaceViews.WORKSPACE_DISCOVER
            )
          }
          canJoinExisting
        />
      );
  }
});
