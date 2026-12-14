/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useCallback } from "react";
import { GitBranchOutline } from "@makeplane/propel/icons";
import useSWR from "swr";
import { Select } from "@plane/blocks/select";
import { useTranslation } from "@plane/i18n";
import type { TProjectRepository } from "@plane/types";
import { AgentGitProviderIcon, projectRepositoriesKey } from "@/components/settings/integrations/git/provider-meta";
import { AgentGitService } from "@/services/agent/git.service";

const agentGitService = new AgentGitService();
const NO_REPOSITORY = "none";

export function useProjectRepositories(workspaceSlug: string, projectId: string | null) {
  const { data } = useSWR(projectId && workspaceSlug ? projectRepositoriesKey(workspaceSlug, projectId) : null, () =>
    projectId ? agentGitService.listProjectRepositories(workspaceSlug, projectId) : undefined
  );
  return data;
}

type RepositoryOption = Pick<TProjectRepository, "id" | "full_name"> & Partial<Pick<TProjectRepository, "provider">>;

type Props = {
  repositories: TProjectRepository[];
  value: string | null | undefined;
  onChange: (id: string | null) => void;
  variant: "pill-md" | "select-ghost-md";
  disabled?: boolean;
  tabIndex?: number;
};

export function RepositorySelect({ repositories, value, onChange, variant, disabled, tabIndex }: Props) {
  const { t } = useTranslation();
  const getValues = useCallback(() => repositories, [repositories]);
  const none = { id: NO_REPOSITORY, full_name: t("common.no_repository") };

  return (
    <Select<RepositoryOption>
      getValues={getValues}
      value={repositories.find((repository) => repository.id === value) ?? null}
      placeholder={t("common.repository")}
      onChange={(id) => {
        const next = id && id !== NO_REPOSITORY ? id : null;
        if ((value ?? null) !== next) onChange(next);
      }}
      disabled={disabled}
      headerItems={[none]}
      getOptionValue={(repository) => repository.id}
      getOptionLabel={(repository) => repository.full_name}
      getOptionIcon={(repository) =>
        repository.provider && <AgentGitProviderIcon provider={repository.provider} className="size-4" />
      }
    >
      <Select.Trigger<RepositoryOption>
        variant={variant}
        disabled={disabled}
        tabIndex={tabIndex}
        prependIcon={<GitBranchOutline />}
        label={(selected) => selected[0]?.full_name ?? t("common.repository")}
      >
        {(selected) => (
          <span className="min-w-0 grow truncate text-left">
            {selected[0]?.full_name ?? (variant === "pill-md" ? t("common.repository") : none.full_name)}
          </span>
        )}
      </Select.Trigger>
    </Select>
  );
}
