/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useMemo, useState } from "react";
import { Button } from "@makeplane/propel/components/button";
import {
  Dialog,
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
import { Input, InputGroup } from "@makeplane/propel/components/input";
import { CloseOutline, SearchOutline } from "@makeplane/propel/icons";
import { getAccountTypeLabelKey, getRepositoryGroupLabel, groupRepositories } from "@plane/blocks/agent-run";
import { setToast } from "@plane/blocks/toast";
import { useTranslation } from "@plane/i18n";
import type { TAgentGitRepository } from "@plane/types";
import { AgentGitProviderIcon, agentGitErrorMessage } from "@/components/settings/integrations/git/provider-meta";
import { AgentGitService } from "@/services/agent/git.service";
import { useRepositorySearch } from "./use-repository-search";

const agentGitService = new AgentGitService();

type Props = {
  isOpen: boolean;
  onClose: () => void;
  workspaceSlug: string;
  projectId: string;
  projectName: string;
  /** Called after a repository was added, so the project list refreshes. */
  onChanged: () => Promise<unknown>;
};

function CandidateRow(props: {
  row: TAgentGitRepository;
  isAdding: boolean;
  onAdd: (row: TAgentGitRepository) => void;
}) {
  const { row, isAdding, onAdd } = props;
  const { t } = useTranslation();

  return (
    <li className="flex items-center gap-3 border-b border-subtle px-3 py-2 last:border-b-0 hover:bg-layer-1-hover">
      <span className="min-w-0 flex-1 truncate font-code text-body-sm-regular text-primary">{row.full_name}</span>
      {row.private && (
        <span className="rounded-full bg-layer-1 px-2 py-0.5 text-caption-sm-regular text-secondary">
          {t("agent_git.repository.private")}
        </span>
      )}
      {row.bound_projects.length > 0 && (
        <span className="text-caption-sm-medium text-tertiary">
          {t("agent_git.repository.also_in", {
            projects: row.bound_projects.map((project) => project.name).join(", "),
          })}
        </span>
      )}
      {row.available && (
        <Button
          variant="secondary"
          size="sm"
          stretch="auto"
          label={t("agent_git.project_repositories.add_row")}
          aria-label={`${t("agent_git.project_repositories.add_row")} ${row.full_name}`}
          loading={isAdding}
          onClick={() => onAdd(row)}
        />
      )}
    </li>
  );
}

/** Search the Git provider live and add a repository to the project. Repositories the project has are hidden. */
export function AddRepositoryDialog(props: Props) {
  const { isOpen, onClose, workspaceSlug, projectId, projectName, onChanged } = props;
  const { t } = useTranslation();
  const [search, setSearch] = useState("");
  // Each pending add is tracked on its own, so one finishing does not re-enable another row.
  const [addingIds, setAddingIds] = useState<ReadonlySet<string>>(() => new Set());

  // Own project-scoped request: it hides the repositories this project already has.
  const { tooShort, rows, error, isLoading, isValidating, isLoaded, nextCursor, excludedCount, loadMore, mutate } =
    useRepositorySearch({ workspaceSlug, projectId, enabled: isOpen, search });

  const groups = useMemo(() => groupRepositories(rows), [rows]);

  const handleClose = () => {
    setSearch("");
    onClose();
  };

  const handleAdd = async (row: TAgentGitRepository) => {
    if (addingIds.has(row.id)) return;
    setAddingIds((current) => new Set(current).add(row.id));
    try {
      await agentGitService.addProjectRepository(workspaceSlug, projectId, row);
      // The row is hidden at once without asking the provider for every loaded page again.
      await mutate(
        (current) =>
          current?.map((page, index) => ({
            ...page,
            results: page.results.filter((candidate) => candidate.id !== row.id),
            ...(index === 0 ? { excluded_count: (page.excluded_count ?? 0) + 1 } : {}),
          })),
        { revalidate: false }
      );
      await onChanged();
    } catch (addError) {
      setToast({ type: "error", title: agentGitErrorMessage(t, addError) });
    } finally {
      setAddingIds((current) => {
        const next = new Set(current);
        next.delete(row.id);
        return next;
      });
    }
  };

  return (
    <Dialog
      open={isOpen}
      onOpenChange={(open) => {
        if (!open) handleClose();
      }}
    >
      <DialogContent size="md">
        <DialogCloseGroup>
          <IconButton
            variant="ghost"
            size="xs"
            aria-label={t("close")}
            icon={<Icon icon={CloseOutline} />}
            render={<DialogClose />}
          />
        </DialogCloseGroup>
        <DialogMain>
          <DialogHeader>
            <DialogHeading>
              <DialogTitle>{t("agent_git.project_repositories.dialog_title")}</DialogTitle>
            </DialogHeading>
          </DialogHeader>
          <DialogBody tabIndex={0}>
            <div className="flex flex-col gap-3">
              <InputGroup size="md">
                <Icon icon={SearchOutline} tint="tertiary" />
                <Input
                  size="md"
                  type="search"
                  value={search}
                  onChange={(event) => setSearch(event.target.value)}
                  placeholder={t("agent_git.repository.search_placeholder")}
                  aria-label={t("agent_git.repository.search_label")}
                />
              </InputGroup>
              <div className="max-h-80 overflow-y-auto rounded-lg border border-subtle bg-surface-1">
                {isLoading && (
                  <p role="status" className="px-3 py-2 text-caption-sm-regular text-tertiary">
                    {t("agent_git.repository.loading")}
                  </p>
                )}
                {error && (
                  <p role="alert" className="px-3 py-2 text-caption-sm-regular text-danger-primary">
                    {t("agent_git.repository.load_error")}
                  </p>
                )}
                {!isLoading && !error && !nextCursor && groups.length === 0 && (
                  <p className="px-3 py-2 text-caption-sm-regular text-tertiary">
                    {t(tooShort ? "agent_git.repository.search_min_length" : "agent_git.repository.empty")}
                  </p>
                )}
                {groups.map((group) =>
                  group.accounts.map((account) => (
                    <div
                      key={account.accountId}
                      role="group"
                      aria-label={getRepositoryGroupLabel(group.provider, account)}
                    >
                      <div className="tracking-wider flex items-center gap-1.5 px-3 pt-3 pb-1 text-11 font-semibold text-tertiary uppercase">
                        <AgentGitProviderIcon provider={group.provider} className="size-3" />
                        {t("agent_git.repository.account_group", {
                          login: getRepositoryGroupLabel(group.provider, account),
                          type: t(getAccountTypeLabelKey(account.type)),
                        })}
                      </div>
                      <ul>
                        {account.rows.map((row) => (
                          <CandidateRow key={row.id} row={row} isAdding={addingIds.has(row.id)} onAdd={handleAdd} />
                        ))}
                      </ul>
                    </div>
                  ))
                )}
                {nextCursor && (
                  <div className="flex justify-center p-2">
                    <Button
                      variant="secondary"
                      size="sm"
                      stretch="auto"
                      label={t("load_more")}
                      loading={isValidating}
                      onClick={() => void loadMore()}
                    />
                  </div>
                )}
              </div>
              {isLoaded && (
                <p className="text-caption-sm-regular text-tertiary">
                  {t("agent_git.project_repositories.hidden_note", {
                    project: projectName,
                    count: excludedCount,
                  })}
                </p>
              )}
            </div>
          </DialogBody>
        </DialogMain>
      </DialogContent>
    </Dialog>
  );
}
