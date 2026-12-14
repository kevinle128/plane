/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import useSWR from "swr";
import { Button } from "@makeplane/propel/components/button";
import { useTranslation } from "@plane/i18n";
import type { TExtensionError, TExtensionList } from "@plane/types";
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
