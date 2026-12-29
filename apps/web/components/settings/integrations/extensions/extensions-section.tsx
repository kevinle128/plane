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
import { AgentOutline, ServerOutline, WebhooksOutline } from "@makeplane/propel/icons";
import { LayerlyLogo } from "@plane/blocks/layerly";
import { setToast } from "@plane/blocks/toast";
import { useTranslation } from "@plane/i18n";
import type { TExtensionList, TWorkspaceExtensionKind } from "@plane/types";
import { cn } from "@plane/utils";
import { useAppRouter } from "@/hooks/use-app-router";
import { extensionService } from "@/services/extension.service";
import {
  agentMemoryKey,
  extensionErrorMessage,
  ExtensionsLoadError,
  gitEventHubKey,
  layerlyKey,
  ocrKey,
  useWorkspaceExtensions,
} from "./extension-meta";
import { LayerlyTurnOffDialog } from "./layerly-dialogs";

type Props = { workspaceSlug: string; canEdit: boolean };

type TExtensionRowConfig = {
  kind: TWorkspaceExtensionKind;
  /** Path segment of the settings page under `settings/integrations/`. */
  path: string;
  icon: typeof ServerOutline;
  /** Translation prefix of the extension (`name`, `blurb`, `disabled`, `disabled_remote_error`). */
  i18nPrefix: string;
  disable: (workspaceSlug: string) => Promise<{ remote_errors: string[] }>;
  detailKey: (workspaceSlug: string) => string;
  /** Translation key of the word for "on", when the extension has no webhook. */
  onStatusKey?: string;
  /** The question before the switch turns the extension off. */
  DisableDialog?: typeof LayerlyTurnOffDialog;
};

const EXTENSION_ROWS: TExtensionRowConfig[] = [
  {
    kind: "agent_memory",
    path: "agent-memory",
    icon: ServerOutline,
    i18nPrefix: "extensions.agent_memory",
    disable: (workspaceSlug) => extensionService.disableAgentMemory(workspaceSlug),
    detailKey: agentMemoryKey,
  },
  {
    kind: "git_event_hub",
    path: "git-event-hub",
    icon: WebhooksOutline,
    i18nPrefix: "extensions.git_event_hub",
    disable: (workspaceSlug) => extensionService.disableGitEventHub(workspaceSlug),
    detailKey: gitEventHubKey,
  },
  {
    kind: "ocr",
    path: "ocr",
    icon: AgentOutline,
    i18nPrefix: "extensions.ocr",
    disable: (workspaceSlug) => extensionService.disableOcr(workspaceSlug),
    detailKey: ocrKey,
  },
  {
    kind: "layerly",
    path: "layerly",
    icon: LayerlyLogo,
    i18nPrefix: "extensions.layerly",
    // Plane registers nothing in Layerly, so no remote step can fail.
    disable: (workspaceSlug) => extensionService.turnOffLayerly(workspaceSlug).then(() => ({ remote_errors: [] })),
    detailKey: layerlyKey,
    onStatusKey: "extensions.layerly.active",
    DisableDialog: LayerlyTurnOffDialog,
  },
];

type RowProps = {
  config: TExtensionRowConfig;
  workspaceSlug: string;
  canEdit: boolean;
  data: TExtensionList | undefined;
  onChanged: () => Promise<unknown>;
};

/**
 * One extension row. The switch shows on while the webhook is registered. Turning it off runs Disable;
 * turning it on opens the settings page, because the extension is enabled only by Save there.
 */
const ExtensionRow = observer(function ExtensionRow({ config, workspaceSlug, canEdit, data, onChanged }: RowProps) {
  const { t } = useTranslation();
  const router = useAppRouter();
  const [isDisabling, setIsDisabling] = useState(false);
  const [isAsking, setIsAsking] = useState(false);
  const nameId = useId();
  const extension = data?.extensions.find((item) => item.kind === config.kind);
  const isRegistered = extension?.status === "registered";
  const detailHref = `/${workspaceSlug}/settings/integrations/${config.path}`;
  const { icon: Icon, DisableDialog } = config;

  const disable = async () => {
    setIsDisabling(true);
    try {
      const result = await config.disable(workspaceSlug);
      await Promise.all([onChanged(), mutateGlobal(config.detailKey(workspaceSlug))]);
      if (result.remote_errors.length > 0) {
        setToast({ type: "error", title: t(`${config.i18nPrefix}.disabled_remote_error`) });
      } else {
        setToast({ type: "success", title: t(`${config.i18nPrefix}.disabled`) });
      }
    } catch (failure) {
      setToast({ type: "error", title: extensionErrorMessage(t, failure) });
    } finally {
      setIsAsking(false);
      setIsDisabling(false);
    }
  };

  const onToggle = (checked: boolean) => {
    if (checked) {
      router.push(detailHref);
      return;
    }
    if (DisableDialog) {
      setIsAsking(true);
      return;
    }
    void disable();
  };

  return (
    <li className="flex flex-wrap items-center gap-3 border-b border-subtle px-4 py-3 last:border-b-0">
      <span className="flex size-7 shrink-0 items-center justify-center rounded-md border border-subtle bg-layer-2">
        <Icon className="size-4" aria-hidden="true" />
      </span>
      <span className="flex min-w-45 flex-1 flex-col">
        <span id={nameId} className="flex items-center gap-2 text-body-sm-medium text-primary">
          {t(`${config.i18nPrefix}.name`)}
          {data !== undefined && (
            <span className={cn("text-caption-sm-medium", isRegistered ? "text-success-primary" : "text-tertiary")}>
              {isRegistered ? t(config.onStatusKey ?? "extensions.status.registered") : t("extensions.status.disabled")}
            </span>
          )}
        </span>
        <span className="text-caption-sm-regular text-tertiary">{t(`${config.i18nPrefix}.blurb`)}</span>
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
      {DisableDialog && (
        <DisableDialog
          isOpen={isAsking}
          isSubmitting={isDisabling}
          onClose={() => setIsAsking(false)}
          onConfirm={() => void disable()}
        />
      )}
    </li>
  );
});

/** Extensions list of the Integrations page: one row per extension. */
export const ExtensionsSection = observer(function ExtensionsSection({ workspaceSlug, canEdit }: Props) {
  const { t } = useTranslation();
  const { data, error, isLoading, mutate } = useWorkspaceExtensions(workspaceSlug);

  return (
    <section aria-labelledby="workspace-extensions" className="flex flex-col gap-3">
      <h4 id="workspace-extensions" className="tracking-wider text-11 font-semibold text-tertiary uppercase">
        {t("extensions.title")}
      </h4>
      {!!error && !isLoading && <ExtensionsLoadError onRetry={() => void mutate()} />}
      <ul className="rounded-lg border border-subtle bg-surface-1">
        {EXTENSION_ROWS.map((config) => (
          <ExtensionRow
            key={config.kind}
            config={config}
            workspaceSlug={workspaceSlug}
            canEdit={canEdit}
            data={data}
            onChanged={() => mutate()}
          />
        ))}
      </ul>
    </section>
  );
});
