/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { observer } from "mobx-react";
import { EUserPermissions, EUserPermissionsLevel } from "@plane/constants";
import { useTranslation } from "@plane/i18n";
import { PageHead } from "@/components/core/page-title";
import { SettingsContentWrapper } from "@/components/settings/content-wrapper";
import { AgentMemoryPage } from "@/components/settings/integrations/extensions/agent-memory-page";
import { useWorkspace } from "@/hooks/store/use-workspace";
import { useUserPermissions } from "@/hooks/store/user";
import type { Route } from "./+types/page";
import { IntegrationsWorkspaceSettingsHeader } from "../header";

function AgentMemoryIntegrationPage({ params }: Route.ComponentProps) {
  const { workspaceSlug } = params;
  const { t } = useTranslation();
  const { currentWorkspace } = useWorkspace();
  const { allowPermissions } = useUserPermissions();
  const canEdit = allowPermissions([EUserPermissions.ADMIN], EUserPermissionsLevel.WORKSPACE);
  const label = t("extensions.agent_memory.name");
  const pageTitle = currentWorkspace?.name ? `${currentWorkspace.name} - ${label}` : undefined;

  return (
    <SettingsContentWrapper
      header={<IntegrationsWorkspaceSettingsHeader workspaceSlug={workspaceSlug} title={label} />}
    >
      <PageHead title={pageTitle} />
      {/* Keyed by workspace so the form state of one workspace never carries over to another. */}
      <AgentMemoryPage key={workspaceSlug} workspaceSlug={workspaceSlug} canEdit={canEdit} />
    </SettingsContentWrapper>
  );
}

export default observer(AgentMemoryIntegrationPage);
