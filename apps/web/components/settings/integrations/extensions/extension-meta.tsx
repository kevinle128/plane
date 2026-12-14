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

export const useWorkspaceExtensions = (workspaceSlug: string) =>
  useSWR<TExtensionList, TExtensionError>(extensionsKey(workspaceSlug), () => extensionService.list(workspaceSlug));

type TTranslate = (key: string, params?: Record<string, unknown>) => string;

/** Translated message for an extension API error body. Unknown codes fall back to a generic message. */
export function extensionErrorMessage(t: TTranslate, error: unknown): string {
  const code = (error as TExtensionError | undefined)?.error;
  if (code) {
    const key = `extensions.errors.${code}`;
    const message = t(key);
    if (message && message !== key) return message;
  }
  return t("extensions.errors.generic");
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
