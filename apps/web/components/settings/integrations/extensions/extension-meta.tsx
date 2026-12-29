/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import useSWR from "swr";
import { Avatar } from "@makeplane/propel/components/avatar";
import { Button } from "@makeplane/propel/components/button";
import { useTranslation } from "@plane/i18n";
import type { TExtensionError, TExtensionList, TGitEventHubExtension, TOcrExtension } from "@plane/types";
import { calculateTimeAgo, getFileURL, renderFormattedDate } from "@plane/utils";
import { extensionService } from "@/services/extension.service";

/** SWR key of the extension list and the workspace switch. */
export const extensionsKey = (workspaceSlug: string) => `WORKSPACE_EXTENSIONS_${workspaceSlug}`;

/** SWR key of the Agent-Memory extension detail. */
export const agentMemoryKey = (workspaceSlug: string) => `WORKSPACE_EXTENSION_AGENT_MEMORY_${workspaceSlug}`;

/** SWR key of the Git Event Hub extension detail. */
export const gitEventHubKey = (workspaceSlug: string) => `WORKSPACE_EXTENSION_GIT_EVENT_HUB_${workspaceSlug}`;

/** SWR key of the Git Event Hub recent deliveries. */
export const gitEventHubDeliveriesKey = (workspaceSlug: string) =>
  `WORKSPACE_EXTENSION_GIT_EVENT_HUB_DELIVERIES_${workspaceSlug}`;

/** SWR key of the OCR extension detail. */
export const ocrKey = (workspaceSlug: string) => `WORKSPACE_EXTENSION_OCR_${workspaceSlug}`;

/** SWR key of the OCR recent deliveries. */
export const ocrDeliveriesKey = (workspaceSlug: string) => `WORKSPACE_EXTENSION_OCR_DELIVERIES_${workspaceSlug}`;

/** SWR key of the Layerly extension detail. It never holds the key itself. */
export const layerlyKey = (workspaceSlug: string) => `WORKSPACE_EXTENSION_LAYERLY_${workspaceSlug}`;

/** Toggle `value` in `selected`, keeping the order of `order`. */
export function toggled<T>(selected: T[], value: T, checked: boolean, order: readonly T[]): T[] {
  const next = new Set(selected);
  if (checked) next.add(value);
  else next.delete(value);
  return order.filter((item) => next.has(item));
}

export const useWorkspaceExtensions = (workspaceSlug: string) =>
  useSWR<TExtensionList, TExtensionError>(extensionsKey(workspaceSlug), () => extensionService.list(workspaceSlug));

type TTranslate = (key: string, params?: Record<string, unknown>) => string;

const translated = (t: TTranslate, key: string): string | null => {
  const message = t(key);
  return message && message !== key ? message : null;
};

/**
 * Translated message for an extension API error body. `scope` holds messages of one extension that replace
 * the shared ones for the same code. Unknown codes fall back to a generic message.
 */
export function extensionErrorMessage(t: TTranslate, error: unknown, scope?: string): string {
  const code = (error as TExtensionError | undefined)?.error;
  if (code) {
    const message = (scope && translated(t, `${scope}.${code}`)) || translated(t, `extensions.errors.${code}`);
    if (message) return message;
  }
  return t("extensions.errors.generic");
}

/** Placeholder of a stored admin key. The API never returns the key itself. */
export const MASKED_KEY = "••••••••••••••••";

/** One labelled value of the meta row on an extension settings page. */
export function MetaItem({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <span className="tracking-wider text-11 font-semibold text-tertiary uppercase">{label}</span>
      <span className="flex min-w-0 items-center gap-2 text-body-sm-regular text-primary">{children}</span>
    </div>
  );
}

type DeliveryMetaRowProps = {
  /** Translation prefix of the extension (`meta.*`, `never`, `disable`). */
  i18nPrefix: string;
  extension: Pick<TGitEventHubExtension | TOcrExtension, "enabled_by" | "enabled_at" | "last_delivery_at">;
  canEdit: boolean;
  isDisabling: boolean;
  disabled: boolean;
  onDisable: () => void;
};

/** Meta row of a registered extension that receives events: who enabled it, the webhook, the last delivery and Disable. */
export function DeliveryMetaRow(props: DeliveryMetaRowProps) {
  const { i18nPrefix, extension, canEdit, isDisabling, disabled, onDisable } = props;
  const { t } = useTranslation();
  return (
    <div className="flex flex-wrap items-center gap-6 rounded-lg border border-subtle bg-surface-1 px-4 py-3">
      {extension.enabled_by && (
        <MetaItem label={t(`${i18nPrefix}.meta.enabled_by`)}>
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
      <MetaItem label={t(`${i18nPrefix}.meta.webhook`)}>
        <span className="flex items-center gap-1.5 text-caption-sm-medium text-success-primary">
          <span aria-hidden="true" className="size-1.5 rounded-full bg-success-primary" />
          {t("extensions.status.registered")}
        </span>
      </MetaItem>
      <MetaItem label={t(`${i18nPrefix}.meta.last_delivery`)}>
        {extension.last_delivery_at ? calculateTimeAgo(extension.last_delivery_at) : t(`${i18nPrefix}.never`)}
      </MetaItem>
      {canEdit && (
        <div className="ml-auto">
          <Button
            variant="danger-outline"
            size="md"
            stretch="auto"
            label={t(`${i18nPrefix}.disable`)}
            loading={isDisabling}
            disabled={disabled}
            onClick={onDisable}
          />
        </div>
      )}
    </div>
  );
}

/** Shown when the extensions cannot load, so a failed request does not look like "disabled". */
export function ExtensionsLoadError({ onRetry }: { onRetry: () => void }) {
  const { t } = useTranslation();
  return (
    <div
      role="alert"
      className="flex flex-wrap items-center gap-2 rounded-md bg-danger-subtle px-3 py-2 text-body-sm-regular text-danger-primary"
    >
      <span className="flex-1">{t("extensions.load_error")}</span>
      <Button variant="secondary" size="sm" stretch="auto" label={t("common.retry")} onClick={onRetry} />
    </div>
  );
}
