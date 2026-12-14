/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useId, useState } from "react";
import { observer } from "mobx-react";
import Link from "next/link";
import { mutate as mutateGlobal } from "swr";
import { Switch } from "@makeplane/propel/components/switch";
import { ServerOutline } from "@makeplane/propel/icons";
import { setToast } from "@plane/blocks/toast";
import { useTranslation } from "@plane/i18n";
import { cn } from "@plane/utils";
import { useAppRouter } from "@/hooks/use-app-router";
import { extensionService } from "@/services/extension.service";
import { agentMemoryKey, extensionErrorMessage, ExtensionsLoadError, useWorkspaceExtensions } from "./extension-meta";

type Props = { workspaceSlug: string; canEdit: boolean };

/**
 * Extensions list of the Integrations page. The row switch shows on while the webhook is registered.
 * Turning it off runs Disable; turning it on opens the Agent-Memory page, because the extension is
 * enabled only by Save there.
 */
export const ExtensionsSection = observer(function ExtensionsSection({ workspaceSlug, canEdit }: Props) {
  const { t } = useTranslation();
  const router = useAppRouter();
  const { data, error, isLoading, mutate } = useWorkspaceExtensions(workspaceSlug);
  const [isDisabling, setIsDisabling] = useState(false);
  const nameId = useId();
  const agentMemory = data?.extensions.find((extension) => extension.kind === "agent_memory");
  const isRegistered = agentMemory?.status === "registered";
  const detailHref = `/${workspaceSlug}/settings/integrations/agent-memory`;

  const disable = async () => {
    setIsDisabling(true);
    try {
      const result = await extensionService.disableAgentMemory(workspaceSlug);
      await Promise.all([mutate(), mutateGlobal(agentMemoryKey(workspaceSlug))]);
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

  const onToggle = (checked: boolean) => {
    if (checked) {
      router.push(detailHref);
      return;
    }
    void disable();
  };

  return (
    <section aria-labelledby="workspace-extensions" className="flex flex-col gap-3">
      <h4 id="workspace-extensions" className="tracking-wider text-11 font-semibold text-tertiary uppercase">
        {t("extensions.title")}
      </h4>
      {!!error && !isLoading && <ExtensionsLoadError onRetry={() => void mutate()} />}
      <ul className="rounded-lg border border-subtle bg-surface-1">
        <li className="flex flex-wrap items-center gap-3 border-b border-subtle px-4 py-3 last:border-b-0">
          <span className="flex size-7 shrink-0 items-center justify-center rounded-md border border-subtle bg-layer-2">
            <ServerOutline className="size-4" aria-hidden="true" />
          </span>
          <span className="flex min-w-45 flex-1 flex-col">
            <span id={nameId} className="flex items-center gap-2 text-body-sm-medium text-primary">
              {t("extensions.agent_memory.name")}
              {data !== undefined && (
                <span className={cn("text-caption-sm-medium", isRegistered ? "text-success-primary" : "text-tertiary")}>
                  {isRegistered ? t("extensions.status.registered") : t("extensions.status.disabled")}
                </span>
              )}
            </span>
            <span className="text-caption-sm-regular text-tertiary">{t("extensions.agent_memory.blurb")}</span>
          </span>
          <Link href={detailHref} className="text-caption-sm-medium text-accent-primary hover:underline">
            {t("extensions.configure")}
          </Link>
          <span className="flex items-center gap-2 text-caption-sm-regular text-secondary">
            {t("extensions.enable")}
            <Switch
              size="sm"
              checked={isRegistered}
              disabled={!canEdit || data === undefined || isDisabling}
              aria-labelledby={nameId}
              onCheckedChange={onToggle}
            />
          </span>
        </li>
      </ul>
    </section>
  );
});
