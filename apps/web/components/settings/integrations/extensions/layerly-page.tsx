/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useState } from "react";
import { observer } from "mobx-react";
import Link from "next/link";
import useSWR, { mutate as mutateGlobal } from "swr";
import { Avatar } from "@makeplane/propel/components/avatar";
import { Button } from "@makeplane/propel/components/button";
import { ArrowNarrowLeftOutline } from "@makeplane/propel/icons";
import { setToast } from "@plane/blocks/toast";
import { useTranslation } from "@plane/i18n";
import type { TLayerlyExtension } from "@plane/types";
import { getFileURL, renderFormattedDate } from "@plane/utils";
import { SettingsHeading } from "@/components/settings/heading";
import { extensionService } from "@/services/extension.service";
import { extensionErrorMessage, extensionsKey, ExtensionsLoadError, layerlyKey, MetaItem } from "./extension-meta";
import { LayerlyKeyDialog, LayerlyReplaceKeyDialog, LayerlyTurnOffDialog } from "./layerly-dialogs";

type Props = { workspaceSlug: string; canEdit: boolean };

/** Settings page of the Layerly extension: create, replace and turn off the key. */
export const LayerlyPage = observer(function LayerlyPage({ workspaceSlug, canEdit }: Props) {
  const { t } = useTranslation();
  const {
    data: extension,
    error,
    isLoading,
    mutate,
  } = useSWR(layerlyKey(workspaceSlug), () => extensionService.getLayerly(workspaceSlug));
  const [question, setQuestion] = useState<"replace" | "turn_off" | null>(null);
  // Only here: not in SWR, the address or the browser store.
  const [newKey, setNewKey] = useState<string | null>(null);
  const [isBusy, setIsBusy] = useState(false);

  const isActive = extension?.status === "registered";

  const refresh = (next: TLayerlyExtension) =>
    Promise.all([mutate(next, { revalidate: false }), mutateGlobal(extensionsKey(workspaceSlug))]);

  const run = async (change: () => Promise<void>) => {
    setIsBusy(true);
    try {
      await change();
    } catch (failure) {
      setToast({ type: "error", title: extensionErrorMessage(t, failure) });
      // The answer can be lost after the server made the change, so ask what is true now.
      await Promise.all([mutate(), mutateGlobal(extensionsKey(workspaceSlug))]);
    } finally {
      setQuestion(null);
      setIsBusy(false);
    }
  };

  const createKey = () =>
    run(async () => {
      const result = await extensionService.createLayerlyKey(workspaceSlug);
      setNewKey(result.key);
      await refresh(result.extension);
    });

  const turnOff = () =>
    run(async () => {
      const result = await extensionService.turnOffLayerly(workspaceSlug);
      await refresh(result.extension);
      setToast({ type: "success", title: t("extensions.layerly.disabled") });
    });

  return (
    <div className="flex w-full flex-col gap-6">
      <Link
        href={`/${workspaceSlug}/settings/integrations`}
        className="flex w-fit items-center gap-1 text-caption-sm-regular text-tertiary hover:text-secondary"
      >
        <ArrowNarrowLeftOutline className="size-3.5" aria-hidden="true" />
        {t("agent_git.integrations.back")}
      </Link>
      <SettingsHeading title={t("extensions.layerly.name")} description={t("extensions.layerly.description")} />
      {!!error && !isLoading && <ExtensionsLoadError onRetry={() => void mutate()} />}
      {extension && isActive && (
        <>
          <div className="flex flex-wrap items-center gap-6 rounded-lg border border-subtle bg-surface-1 px-4 py-3">
            {extension.enabled_by && (
              <MetaItem label={t("extensions.layerly.meta.created_by")}>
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
            <MetaItem label={t("extensions.layerly.meta.status")}>
              <span className="flex items-center gap-1.5 text-caption-sm-medium text-success-primary">
                <span aria-hidden="true" className="size-1.5 rounded-full bg-success-primary" />
                {t("extensions.layerly.active")}
              </span>
            </MetaItem>
            {canEdit && (
              <div className="ml-auto">
                <Button
                  variant="danger-outline"
                  size="md"
                  stretch="auto"
                  label={t("extensions.layerly.turn_off.confirm")}
                  disabled={isBusy}
                  onClick={() => setQuestion("turn_off")}
                />
              </div>
            )}
          </div>
          <p className="-mt-3 text-caption-sm-regular text-tertiary">{t("extensions.layerly.turn_off.hint")}</p>
        </>
      )}
      {/* Not before the state is known: "There is no key" after a failed request would invite a replacement. */}
      {extension !== undefined && (
        <section
          aria-labelledby="layerly-key"
          className="flex flex-col gap-4 rounded-lg border border-subtle bg-surface-1 p-4"
        >
          <h4 id="layerly-key" className="text-body-sm-semibold text-primary">
            {t("extensions.layerly.api_key")}
          </h4>
          {!canEdit && <p className="text-caption-sm-regular text-tertiary">{t("extensions.layerly.read_only")}</p>}
          <p className="max-w-xl text-body-xs-regular text-secondary">
            {t(isActive ? "extensions.layerly.has_key" : "extensions.layerly.no_key")}
          </p>
          {canEdit && (
            <div>
              <Button
                variant={isActive ? "secondary" : "primary"}
                size="lg"
                stretch="auto"
                label={t(isActive ? "extensions.layerly.replace.confirm" : "extensions.layerly.create")}
                loading={isBusy && question === null}
                disabled={isBusy}
                onClick={() => (isActive ? setQuestion("replace") : void createKey())}
              />
            </div>
          )}
        </section>
      )}
      <LayerlyReplaceKeyDialog
        isOpen={question === "replace"}
        isSubmitting={isBusy}
        onClose={() => setQuestion(null)}
        onConfirm={() => void createKey()}
      />
      <LayerlyTurnOffDialog
        isOpen={question === "turn_off"}
        isSubmitting={isBusy}
        onClose={() => setQuestion(null)}
        onConfirm={() => void turnOff()}
      />
      <LayerlyKeyDialog newKey={newKey} onClose={() => setNewKey(null)} />
    </div>
  );
});
