/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useState } from "react";
import { observer } from "mobx-react";
import useSWR, { mutate } from "swr";
import { Button } from "@makeplane/propel/components/button";
import { Icon } from "@makeplane/propel/components/icon";
import { AddOutline, GitBranchOutline } from "@makeplane/propel/icons";
import { ConfirmDialog } from "@plane/blocks/dialog";
import { setToast } from "@plane/blocks/toast";
import { useTranslation } from "@plane/i18n";
import type { TProjectRepository } from "@plane/types";
import {
  AgentGitProviderIcon,
  agentGitErrorMessage,
  agentGitRepositoriesKey,
  projectRepositoriesKey,
  projectRepositoryCandidatesKey,
} from "@/components/settings/integrations/git/provider-meta";
import { AgentGitService } from "@/services/agent/git.service";
import { AddRepositoryDialog } from "./add-repository-dialog";

const agentGitService = new AgentGitService();

type Props = {
  workspaceSlug: string;
  projectId: string;
  projectName: string;
  /** Project Admin: may add and remove repositories. */
  canManage: boolean;
};

function RepositoryRow(props: {
  row: TProjectRepository;
  canManage: boolean;
  onRemove: (row: TProjectRepository) => void;
}) {
  const { row, canManage, onRemove } = props;
  const { t } = useTranslation();

  return (
    <li className="flex flex-wrap items-center gap-3 border-b border-subtle px-4 py-3 last:border-b-0">
      <span className="flex size-8 shrink-0 items-center justify-center rounded-md bg-layer-1 text-secondary">
        <AgentGitProviderIcon provider={row.provider} className="size-4" />
      </span>
      <span className="flex min-w-0 flex-1 flex-col">
        <span className="truncate font-code text-body-sm-medium text-primary">{row.full_name}</span>
        <span className="flex flex-wrap items-center gap-2 text-caption-sm-regular text-tertiary">
          <span className="inline-flex items-center gap-1">
            <GitBranchOutline className="size-3" aria-hidden="true" />
            <span className="font-code">{row.base_ref}</span>
          </span>
          {row.is_private && <span>· {t("agent_git.repository.private")}</span>}
          {row.also_in.length > 0 && (
            <span>
              ·{" "}
              <span className="text-secondary">
                {t("agent_git.repository.also_in", { projects: row.also_in.map((project) => project.name).join(", ") })}
              </span>
            </span>
          )}
        </span>
        {!row.availability.available && (
          // New agent runs fail on an unusable repository, so say why instead of listing it as healthy.
          <span role="status" className="text-caption-sm-medium text-danger-primary">
            {agentGitErrorMessage(t, { error: row.availability.reason })}
          </span>
        )}
      </span>
      {canManage && (
        <Button
          variant="ghost"
          size="sm"
          stretch="auto"
          label={t("agent_git.project_repositories.remove")}
          aria-label={`${t("agent_git.project_repositories.remove")} ${row.full_name}`}
          onClick={() => onRemove(row)}
        />
      )}
    </li>
  );
}

/** Repositories of one project: the list, "Add repository" and "Remove". */
export const ProjectRepositories = observer(function ProjectRepositories(props: Props) {
  const { workspaceSlug, projectId, projectName, canManage } = props;
  const { t } = useTranslation();
  const [isAddOpen, setIsAddOpen] = useState(false);
  const [removing, setRemoving] = useState<TProjectRepository | null>(null);
  const [isRemoving, setIsRemoving] = useState(false);

  const listKey = projectRepositoriesKey(workspaceSlug, projectId);
  const {
    data: rows,
    error,
    isLoading,
  } = useSWR(listKey, () => agentGitService.listProjectRepositories(workspaceSlug, projectId));

  // The project list and every catalog view that marks repositories as used must read fresh data.
  const refreshAfterChange = () =>
    Promise.all([
      mutate(listKey),
      mutate(projectRepositoryCandidatesKey(workspaceSlug, projectId)),
      mutate(agentGitRepositoriesKey(workspaceSlug)),
    ]);

  const handleRemove = async () => {
    if (!removing) return;
    setIsRemoving(true);
    try {
      await agentGitService.removeProjectRepository(workspaceSlug, projectId, removing.id);
      await refreshAfterChange();
      setRemoving(null);
    } catch (removeError) {
      setToast({ type: "error", title: agentGitErrorMessage(t, removeError) });
    } finally {
      setIsRemoving(false);
    }
  };

  return (
    <section className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2">
        <h4 className="flex-1 text-body-sm-semibold text-primary">
          {t("agent_git.project_repositories.list_title")}{" "}
          <span className="font-regular text-tertiary">· {rows?.length ?? 0}</span>
        </h4>
        {canManage && (
          <Button
            variant="primary"
            size="sm"
            stretch="auto"
            icon={<Icon icon={AddOutline} />}
            label={t("agent_git.project_repositories.add")}
            onClick={() => setIsAddOpen(true)}
          />
        )}
      </div>
      {error && (
        <p role="alert" className="text-caption-sm-regular text-danger-primary">
          {t("agent_git.project_repositories.load_error")}
        </p>
      )}
      {!error && !isLoading && rows?.length === 0 && (
        <p className="text-caption-sm-regular text-tertiary">{t("agent_git.project_repositories.empty")}</p>
      )}
      {rows && rows.length > 0 && (
        <ul className="rounded-lg border border-subtle bg-surface-1">
          {rows.map((row) => (
            <RepositoryRow key={row.id} row={row} canManage={canManage} onRemove={setRemoving} />
          ))}
        </ul>
      )}
      {canManage && (
        <AddRepositoryDialog
          isOpen={isAddOpen}
          onClose={() => setIsAddOpen(false)}
          workspaceSlug={workspaceSlug}
          projectId={projectId}
          projectName={projectName}
          onChanged={refreshAfterChange}
        />
      )}
      <ConfirmDialog
        isOpen={removing !== null}
        handleClose={() => setRemoving(null)}
        handleSubmit={handleRemove}
        isSubmitting={isRemoving}
        title={t("agent_git.project_repositories.remove_title")}
        content={t("agent_git.project_repositories.remove_content", {
          project: projectName,
          repository: removing?.full_name ?? "",
        })}
        primaryButtonText={{
          loading: t("agent_git.project_repositories.removing"),
          default: t("agent_git.project_repositories.remove"),
        }}
      />
    </section>
  );
});
