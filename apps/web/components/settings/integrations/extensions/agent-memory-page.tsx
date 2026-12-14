/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useCallback, useEffect, useId, useRef, useState } from "react";
import { observer } from "mobx-react";
import Link from "next/link";
import useSWR, { mutate as mutateGlobal } from "swr";
import { Avatar } from "@makeplane/propel/components/avatar";
import { Button } from "@makeplane/propel/components/button";
import { InputField } from "@makeplane/propel/components/input-field";
import { Select, SelectContent, SelectItem, SelectList, SelectTrigger } from "@makeplane/propel/components/select";
import { ArrowNarrowLeftOutline, InfoOutline, LockOutline } from "@makeplane/propel/icons";
import { setToast } from "@plane/blocks/toast";
import { useTranslation } from "@plane/i18n";
import type { TAgentMemoryTeam, TWorkspaceExtension } from "@plane/types";
import { getFileURL, renderFormattedDate } from "@plane/utils";
import { SettingsHeading } from "@/components/settings/heading";
import { extensionService } from "@/services/extension.service";
import { agentMemoryKey, extensionErrorMessage, extensionsKey, ExtensionsLoadError } from "./extension-meta";

type Props = { workspaceSlug: string; canEdit: boolean };

function MetaItem({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <span className="tracking-wider text-11 font-semibold text-tertiary uppercase">{label}</span>
      <span className="flex min-w-0 items-center gap-2 text-body-sm-regular text-primary">{children}</span>
    </div>
  );
}

const MASKED_KEY = "••••••••••••••••";

/** Settings page of the Agent-Memory extension: connection form, Save and Disable. Members see it read-only. */
export const AgentMemoryPage = observer(function AgentMemoryPage({ workspaceSlug, canEdit }: Props) {
  const { t } = useTranslation();
  const {
    data: extension,
    error,
    isLoading,
    mutate,
  } = useSWR(agentMemoryKey(workspaceSlug), () => extensionService.getAgentMemory(workspaceSlug));
  const [baseUrl, setBaseUrl] = useState("");
  const [adminKey, setAdminKey] = useState("");
  const [teamId, setTeamId] = useState("");
  const [webhookUrl, setWebhookUrl] = useState("");
  const [teams, setTeams] = useState<TAgentMemoryTeam[]>([]);
  const [formError, setFormError] = useState<string | null>(null);
  const [isSaving, setIsSaving] = useState(false);
  const [isDisabling, setIsDisabling] = useState(false);
  const isInitialized = useRef(false);
  // Counts team lookups and input edits: a lookup that is not the latest one belongs to superseded input.
  const lookupSeq = useRef(0);
  const teamLabelId = useId();
  const teamHintId = useId();

  const isRegistered = extension?.status === "registered";
  // A blank key means "keep the stored key", which the API allows only while the URL is unchanged.
  const usesStoredKey = Boolean(extension?.has_admin_key) && baseUrl.trim() === extension?.base_url;
  const hasKey = adminKey.trim().length > 0 || usesStoredKey;
  const canSave = canEdit && baseUrl.trim().length > 0 && hasKey && teamId.length > 0 && !isSaving && !isDisabling;

  const loadTeams = useCallback(
    async (url: string, key: string) => {
      const trimmedUrl = url.trim();
      const keyAvailable =
        key.trim().length > 0 || (Boolean(extension?.has_admin_key) && trimmedUrl === extension?.base_url);
      if (!trimmedUrl || !keyAvailable) return;
      lookupSeq.current += 1;
      const seq = lookupSeq.current;
      try {
        const loaded = await extensionService.listAgentMemoryTeams(workspaceSlug, {
          base_url: trimmedUrl,
          ...(key.trim() ? { admin_key: key.trim() } : {}),
        });
        if (seq !== lookupSeq.current) return;
        setTeams(loaded);
        setFormError(null);
        // A team that the key cannot list any more must not stay selected.
        setTeamId((current) => (loaded.some((team) => team.team_id === current) ? current : ""));
      } catch (failure) {
        if (seq !== lookupSeq.current) return;
        setFormError(extensionErrorMessage(t, failure));
      }
    },
    [extension?.base_url, extension?.has_admin_key, t, workspaceSlug]
  );

  // Fill the form once from the saved extension and list the teams the stored key can see.
  useEffect(() => {
    if (extension === undefined || isInitialized.current) return;
    isInitialized.current = true;
    if (!extension) return;
    setBaseUrl(extension.base_url);
    setTeamId(extension.team_id);
    setWebhookUrl(extension.webhook_url);
    setTeams(extension.team_id ? [{ team_id: extension.team_id, name: extension.team_name }] : []);
    // Listing teams is an admin action, so a member sees only the saved team.
    if (canEdit && extension.has_admin_key) void loadTeams(extension.base_url, "");
  }, [canEdit, extension, loadTeams]);

  const refresh = async (next?: TWorkspaceExtension) => {
    await Promise.all([
      next ? mutate(next, { revalidate: false }) : mutate(),
      mutateGlobal(extensionsKey(workspaceSlug)),
    ]);
  };

  const handleSave = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!canSave) return;
    // A team lookup started by the blur of an input must not overwrite the result of this Save.
    lookupSeq.current += 1;
    setIsSaving(true);
    setFormError(null);
    try {
      const saved = await extensionService.saveAgentMemory(workspaceSlug, {
        base_url: baseUrl.trim(),
        team_id: teamId,
        webhook_url: webhookUrl.trim(),
        ...(adminKey.trim() ? { admin_key: adminKey.trim() } : {}),
      });
      setAdminKey("");
      // The server stores the canonical URL (for example without a trailing slash); the form must show it,
      // or a blank key would no longer match the stored one.
      setBaseUrl(saved.base_url);
      setWebhookUrl(saved.webhook_url);
      await refresh(saved);
      setToast({ type: "success", title: t("extensions.agent_memory.saved") });
    } catch (failure) {
      setFormError(extensionErrorMessage(t, failure));
      setToast({ type: "error", title: extensionErrorMessage(t, failure) });
    } finally {
      setIsSaving(false);
    }
  };

  const handleDisable = async () => {
    // A team lookup started by the blur of an input must not report an error after the key is removed.
    lookupSeq.current += 1;
    setFormError(null);
    setIsDisabling(true);
    try {
      const result = await extensionService.disableAgentMemory(workspaceSlug);
      setAdminKey("");
      await refresh(result.extension);
      if (result.remote_errors.length > 0) {
        setToast({ type: "error", title: t("extensions.agent_memory.disabled_remote_error") });
      } else {
        setToast({ type: "success", title: t("extensions.agent_memory.disabled") });
      }
    } catch (failure) {
      setToast({ type: "error", title: extensionErrorMessage(t, failure) });
    } finally {
      setIsDisabling(false);
    }
  };

  const teamItems = teams.map((team) => ({ value: team.team_id, label: team.name || team.team_id }));

  return (
    <div className="flex w-full flex-col gap-6">
      <Link
        href={`/${workspaceSlug}/settings/integrations`}
        className="flex w-fit items-center gap-1 text-caption-sm-regular text-tertiary hover:text-secondary"
      >
        <ArrowNarrowLeftOutline className="size-3.5" aria-hidden="true" />
        {t("agent_git.integrations.back")}
      </Link>
      <SettingsHeading
        title={t("extensions.agent_memory.name")}
        description={t("extensions.agent_memory.description")}
      />
      {!!error && !isLoading && <ExtensionsLoadError onRetry={() => void mutate()} />}
      {extension && isRegistered && (
        <>
          <div className="flex flex-wrap items-center gap-6 rounded-lg border border-subtle bg-surface-1 px-4 py-3">
            {extension.enabled_by && (
              <MetaItem label={t("extensions.agent_memory.meta.enabled_by")}>
                <Avatar
                  size="sm"
                  src={getFileURL(extension.enabled_by.avatar_url ?? "")}
                  alt={extension.enabled_by.display_name}
                />
                {extension.enabled_by.display_name}
                {extension.enabled_at && (
                  <span className="text-caption-sm-regular text-tertiary">
                    {renderFormattedDate(extension.enabled_at)}
                  </span>
                )}
              </MetaItem>
            )}
            <MetaItem label={t("extensions.agent_memory.meta.team")}>
              {extension.team_name || extension.team_id}
            </MetaItem>
            <MetaItem label={t("extensions.agent_memory.meta.webhook")}>
              <span className="flex items-center gap-1.5 text-caption-sm-medium text-success-primary">
                <span aria-hidden="true" className="size-1.5 rounded-full bg-success-primary" />
                {t("extensions.status.registered")}
              </span>
            </MetaItem>
            {canEdit && (
              <div className="ml-auto">
                <Button
                  variant="danger-outline"
                  size="md"
                  stretch="auto"
                  label={t("extensions.agent_memory.disable")}
                  loading={isDisabling}
                  disabled={isSaving || isDisabling}
                  onClick={() => void handleDisable()}
                />
              </div>
            )}
          </div>
          <p className="-mt-3 text-caption-sm-regular text-tertiary">{t("extensions.agent_memory.disable_hint")}</p>
        </>
      )}
      <section
        aria-labelledby="agent-memory-connection"
        className="flex flex-col gap-4 rounded-lg border border-subtle bg-surface-1 p-4"
      >
        <h4 id="agent-memory-connection" className="text-body-sm-semibold text-primary">
          {t("extensions.agent_memory.connection")}
        </h4>
        {!canEdit && <p className="text-caption-sm-regular text-tertiary">{t("agent_git.integrations.read_only")}</p>}
        <form onSubmit={(event) => void handleSave(event)} className="flex w-full max-w-xl flex-col gap-4">
          <InputField
            size="lg"
            orientation="vertical"
            type="url"
            name="agent-memory-url"
            label={t("extensions.agent_memory.url_label")}
            placeholder="https://memory.example.com"
            disabled={!canEdit}
            value={baseUrl}
            onChange={(event) => {
              lookupSeq.current += 1;
              setBaseUrl(event.target.value);
            }}
            onBlur={() => void loadTeams(baseUrl, adminKey)}
          />
          <InputField
            size="lg"
            orientation="vertical"
            type="password"
            name="agent-memory-key"
            autoComplete="off"
            label={t("extensions.agent_memory.key_label")}
            hint={t("extensions.agent_memory.key_hint")}
            placeholder={extension?.has_admin_key ? MASKED_KEY : undefined}
            disabled={!canEdit}
            endIcon={<LockOutline className="size-4 text-tertiary" aria-hidden="true" />}
            value={adminKey}
            onChange={(event) => {
              lookupSeq.current += 1;
              setAdminKey(event.target.value);
            }}
            onBlur={() => void loadTeams(baseUrl, adminKey)}
          />
          <div className="flex flex-col gap-1.5">
            <span id={teamLabelId} className="text-body-xs-medium text-primary">
              {t("extensions.agent_memory.team_label")}
            </span>
            <Select<string>
              items={teamItems}
              value={teamId || null}
              disabled={!canEdit || teamItems.length === 0}
              onValueChange={(next) => {
                if (next) setTeamId(next);
              }}
            >
              <SelectTrigger
                size="lg"
                width="auto"
                aria-labelledby={teamLabelId}
                aria-describedby={teamHintId}
                placeholder={t("extensions.agent_memory.team_placeholder")}
              />
              <SelectContent side="bottom" align="start">
                <SelectList>
                  {teamItems.map((team) => (
                    <SelectItem key={team.value} value={team.value} label={team.label} />
                  ))}
                </SelectList>
              </SelectContent>
            </Select>
            <span id={teamHintId} className="text-caption-sm-regular text-tertiary">
              {t("extensions.agent_memory.team_hint")}
            </span>
          </div>
          <InputField
            size="lg"
            orientation="vertical"
            type="url"
            name="agent-memory-webhook-url"
            label={t("extensions.agent_memory.webhook_url_label")}
            hint={t("extensions.agent_memory.webhook_url_hint")}
            disabled={!canEdit}
            value={webhookUrl}
            onChange={(event) => setWebhookUrl(event.target.value)}
          />
          {formError && (
            <p role="alert" className="text-caption-sm-regular text-danger-primary">
              {formError}
            </p>
          )}
          {canEdit && (
            <div>
              <Button
                type="submit"
                variant="primary"
                size="lg"
                stretch="auto"
                label={t("extensions.agent_memory.save")}
                loading={isSaving}
                disabled={!canSave}
              />
            </div>
          )}
        </form>
      </section>
      <div className="flex items-start gap-2 rounded-md border border-subtle bg-layer-1 px-3 py-2 text-caption-sm-regular text-secondary">
        <InfoOutline className="mt-0.5 size-3.5 shrink-0 text-tertiary" aria-hidden="true" />
        <span>
          <span className="font-medium text-primary">{t("extensions.automation.auto_state_label")}</span>{" "}
          {t("extensions.agent_memory.automation_note")}{" "}
          <Link
            href={`/${workspaceSlug}/settings/integrations`}
            className="font-medium text-link-primary hover:underline"
          >
            {t("extensions.agent_memory.open_integrations")}
          </Link>
        </span>
      </div>
    </div>
  );
});
