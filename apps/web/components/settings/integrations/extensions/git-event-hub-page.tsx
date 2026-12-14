/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useEffect, useRef, useState } from "react";
import { observer } from "mobx-react";
import Link from "next/link";
import useSWR, { mutate as mutateGlobal } from "swr";
import { Avatar } from "@makeplane/propel/components/avatar";
import { Badge } from "@makeplane/propel/components/badge";
import { Button } from "@makeplane/propel/components/button";
import { Checkbox } from "@makeplane/propel/components/checkbox";
import { InputField } from "@makeplane/propel/components/input-field";
import {
  ArrowNarrowLeftOutline,
  Github,
  Gitlab,
  LinkOutline,
  LockOutline,
  UnlinkOutline,
} from "@makeplane/propel/icons";
import { mergeRequestRef } from "@plane/blocks/agent-session";
import { setToast } from "@plane/blocks/toast";
import { useTranslation } from "@plane/i18n";
import type { TGitEventHubDelivery, TGitEventHubExtension, TGitEventHubKind, TGitEventHubProvider } from "@plane/types";
import { calculateTimeAgo, getFileURL, renderFormattedDate, renderFormattedTime } from "@plane/utils";
import { SettingsHeading } from "@/components/settings/heading";
import { extensionService } from "@/services/extension.service";
import {
  extensionErrorMessage,
  extensionsKey,
  ExtensionsLoadError,
  gitEventHubDeliveriesKey,
  gitEventHubKey,
  MASKED_KEY,
  MetaItem,
} from "./extension-meta";

type Props = { workspaceSlug: string; canEdit: boolean };

/** Event kinds of the hub contract, in the order the form lists and sends them. */
const KINDS: TGitEventHubKind[] = [
  "opened",
  "pushed",
  "ci.finished",
  "review.finished",
  "merged",
  "closed",
  "conflict",
  "comment",
];

const PROVIDERS: { value: TGitEventHubProvider; icon: typeof Gitlab }[] = [
  { value: "gitlab", icon: Gitlab },
  { value: "github", icon: Github },
];

const ERROR_SCOPE = "extensions.git_event_hub.errors";

/** Toggle `value` in `selected`, keeping the order of `order`. */
function toggled<T>(selected: T[], value: T, checked: boolean, order: readonly T[]): T[] {
  const next = new Set(selected);
  if (checked) next.add(value);
  else next.delete(value);
  return order.filter((item) => next.has(item));
}

function DeliveryRow({ delivery }: { delivery: TGitEventHubDelivery }) {
  const { t } = useTranslation();
  const ProviderIcon = delivery.provider === "github" ? Github : Gitlab;
  // A push names its branch; the other events, and a push without a branch, name their merge request.
  const target =
    delivery.kind === "pushed" && delivery.branch
      ? delivery.branch
      : mergeRequestRef(delivery.provider, delivery.number);

  return (
    <li className="flex flex-wrap items-center gap-3 border-b border-subtle px-4 py-2.5 last:border-b-0">
      <span
        className="w-11 shrink-0 font-code text-caption-sm-regular text-tertiary"
        title={`${renderFormattedDate(new Date(delivery.occurred_at))} ${renderFormattedTime(delivery.occurred_at)}`}
      >
        {renderFormattedTime(delivery.occurred_at)}
      </span>
      <span className="flex size-5 shrink-0 items-center justify-center text-secondary">
        <ProviderIcon className="size-4" aria-label={t(`extensions.git_event_hub.providers.${delivery.provider}`)} />
      </span>
      <span className="w-32 shrink-0 font-code text-caption-md-regular text-primary">{delivery.kind}</span>
      <span className="flex min-w-0 flex-1 flex-col">
        <span className="truncate font-code text-caption-md-regular text-primary">{delivery.repo}</span>
        <span className="truncate font-code text-caption-sm-regular text-tertiary">{target}</span>
      </span>
      {delivery.linked_key ? (
        <Badge
          size="sm"
          variant="success"
          startIcon={<LinkOutline />}
          label={t("extensions.git_event_hub.deliveries.linked", { key: delivery.linked_key })}
        />
      ) : (
        <Badge
          size="sm"
          variant="neutral"
          startIcon={<UnlinkOutline />}
          label={t("extensions.git_event_hub.deliveries.unlinked")}
        />
      )}
    </li>
  );
}

/** Settings page of the Git Event Hub extension: connection form, Save, Disable and recent deliveries. */
export const GitEventHubPage = observer(function GitEventHubPage({ workspaceSlug, canEdit }: Props) {
  const { t } = useTranslation();
  const {
    data: extension,
    error,
    isLoading,
    mutate,
  } = useSWR(gitEventHubKey(workspaceSlug), () => extensionService.getGitEventHub(workspaceSlug));
  const {
    data: deliveries,
    error: deliveriesError,
    isLoading: isLoadingDeliveries,
    mutate: mutateDeliveries,
  } = useSWR(gitEventHubDeliveriesKey(workspaceSlug), () => extensionService.listGitEventHubDeliveries(workspaceSlug));
  const [baseUrl, setBaseUrl] = useState("");
  const [adminKey, setAdminKey] = useState("");
  const [kinds, setKinds] = useState<TGitEventHubKind[]>(KINDS);
  const [providers, setProviders] = useState<TGitEventHubProvider[]>(PROVIDERS.map((item) => item.value));
  const [formError, setFormError] = useState<string | null>(null);
  const [isSaving, setIsSaving] = useState(false);
  const [isDisabling, setIsDisabling] = useState(false);
  const isInitialized = useRef(false);

  const isRegistered = extension?.status === "registered";
  // A blank key means "keep the stored key", which the API allows only while the URL is unchanged.
  const usesStoredKey = Boolean(extension?.has_admin_key) && baseUrl.trim() === extension?.base_url;
  const hasKey = adminKey.trim().length > 0 || usesStoredKey;
  const canSave =
    canEdit &&
    baseUrl.trim().length > 0 &&
    hasKey &&
    kinds.length > 0 &&
    providers.length > 0 &&
    !isSaving &&
    !isDisabling;

  // Fill the form once from the saved extension. A new connection starts with every kind and provider checked.
  useEffect(() => {
    if (extension === undefined || isInitialized.current) return;
    isInitialized.current = true;
    if (!extension) return;
    setBaseUrl(extension.base_url);
    if (extension.kinds.length > 0) setKinds(KINDS.filter((kind) => extension.kinds.includes(kind)));
    if (extension.providers.length > 0) {
      setProviders(PROVIDERS.map((item) => item.value).filter((value) => extension.providers.includes(value)));
    }
  }, [extension]);

  const refresh = async (next: TGitEventHubExtension) => {
    await Promise.all([mutate(next, { revalidate: false }), mutateGlobal(extensionsKey(workspaceSlug))]);
  };

  const handleSave = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!canSave) return;
    setIsSaving(true);
    setFormError(null);
    try {
      const saved = await extensionService.saveGitEventHub(workspaceSlug, {
        base_url: baseUrl.trim(),
        kinds,
        providers,
        ...(adminKey.trim() ? { admin_key: adminKey.trim() } : {}),
      });
      setAdminKey("");
      // The server stores the canonical URL; the form must show it, or a blank key would no longer match.
      setBaseUrl(saved.base_url);
      await refresh(saved);
      setToast({ type: "success", title: t("extensions.git_event_hub.saved") });
    } catch (failure) {
      const message = extensionErrorMessage(t, failure, ERROR_SCOPE);
      setFormError(message);
      setToast({ type: "error", title: message });
    } finally {
      setIsSaving(false);
    }
  };

  const handleDisable = async () => {
    setFormError(null);
    setIsDisabling(true);
    try {
      const result = await extensionService.disableGitEventHub(workspaceSlug);
      setAdminKey("");
      await refresh(result.extension);
      if (result.remote_errors.length > 0) {
        setToast({ type: "error", title: t("extensions.git_event_hub.disabled_remote_error") });
      } else {
        setToast({ type: "success", title: t("extensions.git_event_hub.disabled") });
      }
    } catch (failure) {
      setToast({ type: "error", title: extensionErrorMessage(t, failure, ERROR_SCOPE) });
    } finally {
      setIsDisabling(false);
    }
  };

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
        title={t("extensions.git_event_hub.name")}
        description={t("extensions.git_event_hub.description")}
      />
      {!!error && !isLoading && <ExtensionsLoadError onRetry={() => void mutate()} />}
      {extension && isRegistered && (
        <div className="flex flex-wrap items-center gap-6 rounded-lg border border-subtle bg-surface-1 px-4 py-3">
          {extension.enabled_by && (
            <MetaItem label={t("extensions.git_event_hub.meta.enabled_by")}>
              <Avatar
                size="sm"
                src={getFileURL(extension.enabled_by.avatar_url ?? "")}
                alt={extension.enabled_by.display_name}
              />
              {extension.enabled_by.display_name}
              {extension.enabled_at && (
                <span className="text-caption-sm-regular text-tertiary">
                  {/* A Date, so the day is the local day: a string gives its UTC calendar date. */}
                  {renderFormattedDate(new Date(extension.enabled_at))}
                </span>
              )}
            </MetaItem>
          )}
          <MetaItem label={t("extensions.git_event_hub.meta.webhook")}>
            <span className="flex items-center gap-1.5 text-caption-sm-medium text-success-primary">
              <span aria-hidden="true" className="size-1.5 rounded-full bg-success-primary" />
              {t("extensions.status.registered")}
            </span>
          </MetaItem>
          <MetaItem label={t("extensions.git_event_hub.meta.last_delivery")}>
            {extension.last_delivery_at
              ? calculateTimeAgo(extension.last_delivery_at)
              : t("extensions.git_event_hub.never")}
          </MetaItem>
          {canEdit && (
            <div className="ml-auto">
              <Button
                variant="danger-outline"
                size="md"
                stretch="auto"
                label={t("extensions.git_event_hub.disable")}
                loading={isDisabling}
                disabled={isSaving || isDisabling}
                onClick={() => void handleDisable()}
              />
            </div>
          )}
        </div>
      )}
      <section
        aria-labelledby="git-event-hub-connection"
        className="flex flex-col gap-4 rounded-lg border border-subtle bg-surface-1 p-4"
      >
        <h4 id="git-event-hub-connection" className="text-body-sm-semibold text-primary">
          {t("extensions.git_event_hub.connection")}
        </h4>
        {!canEdit && <p className="text-caption-sm-regular text-tertiary">{t("agent_git.integrations.read_only")}</p>}
        <form onSubmit={(event) => void handleSave(event)} className="flex w-full max-w-xl flex-col gap-4">
          <InputField
            size="lg"
            orientation="vertical"
            type="url"
            name="git-event-hub-url"
            label={t("extensions.git_event_hub.url_label")}
            placeholder="https://hub.example.com"
            disabled={!canEdit}
            value={baseUrl}
            onChange={(event) => setBaseUrl(event.target.value)}
          />
          <InputField
            size="lg"
            orientation="vertical"
            type="password"
            name="git-event-hub-key"
            autoComplete="off"
            label={t("extensions.git_event_hub.key_label")}
            hint={t("extensions.git_event_hub.key_hint")}
            placeholder={extension?.has_admin_key ? MASKED_KEY : undefined}
            disabled={!canEdit}
            endIcon={<LockOutline className="size-4 text-tertiary" aria-hidden="true" />}
            value={adminKey}
            onChange={(event) => setAdminKey(event.target.value)}
          />
          <fieldset className="flex flex-col gap-1.5">
            <legend className="mb-1.5 text-body-xs-medium text-primary">
              {t("extensions.git_event_hub.kinds_label")}
            </legend>
            <div className="grid grid-cols-2 gap-x-2 sm:grid-cols-4">
              {KINDS.map((kind) => (
                <Checkbox
                  key={kind}
                  label={kind}
                  checked={kinds.includes(kind)}
                  disabled={!canEdit}
                  onCheckedChange={(checked) => setKinds((current) => toggled(current, kind, checked, KINDS))}
                />
              ))}
            </div>
          </fieldset>
          <fieldset className="flex flex-col gap-1.5">
            <legend className="mb-1.5 text-body-xs-medium text-primary">
              {t("extensions.git_event_hub.providers_label")}
            </legend>
            <div className="flex flex-wrap gap-x-2">
              {PROVIDERS.map(({ value, icon: ProviderIcon }) => (
                <Checkbox
                  key={value}
                  label={t(`extensions.git_event_hub.providers.${value}`)}
                  icon={<ProviderIcon className="size-4" aria-hidden="true" />}
                  checked={providers.includes(value)}
                  disabled={!canEdit}
                  onCheckedChange={(checked) =>
                    setProviders((current) =>
                      toggled(
                        current,
                        value,
                        checked,
                        PROVIDERS.map((item) => item.value)
                      )
                    )
                  }
                />
              ))}
            </div>
          </fieldset>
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
                label={t("extensions.git_event_hub.save")}
                loading={isSaving}
                disabled={!canSave}
              />
            </div>
          )}
        </form>
      </section>
      {!!deliveriesError && !isLoadingDeliveries && <ExtensionsLoadError onRetry={() => void mutateDeliveries()} />}
      {deliveries && deliveries.length > 0 && (
        <section aria-labelledby="git-event-hub-deliveries" className="flex flex-col gap-3">
          <h4 id="git-event-hub-deliveries" className="text-body-sm-semibold text-primary">
            {t("extensions.git_event_hub.deliveries.title")}
          </h4>
          <ul className="rounded-lg border border-subtle bg-surface-1">
            {deliveries.map((delivery) => (
              <DeliveryRow key={delivery.id} delivery={delivery} />
            ))}
          </ul>
          <p className="text-caption-sm-regular text-tertiary">{t("extensions.git_event_hub.deliveries.caption")}</p>
        </section>
      )}
    </div>
  );
});
