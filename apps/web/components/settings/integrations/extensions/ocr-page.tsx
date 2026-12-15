/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useEffect, useRef, useState } from "react";
import { observer } from "mobx-react";
import Link from "next/link";
import useSWR, { mutate as mutateGlobal } from "swr";
import { Badge } from "@makeplane/propel/components/badge";
import { Button } from "@makeplane/propel/components/button";
import { Checkbox } from "@makeplane/propel/components/checkbox";
import { InputField } from "@makeplane/propel/components/input-field";
import { ArrowNarrowLeftOutline, LockOutline } from "@makeplane/propel/icons";
import { ocrDeliveryParts } from "@plane/blocks/agent-session";
import { setToast } from "@plane/blocks/toast";
import { useTranslation } from "@plane/i18n";
import type { TOcrDelivery, TOcrExtension, TOcrKind } from "@plane/types";
import { renderFormattedDate, renderFormattedTime } from "@plane/utils";
import { SettingsHeading } from "@/components/settings/heading";
import { extensionService } from "@/services/extension.service";
import {
  DeliveryMetaRow,
  extensionErrorMessage,
  extensionsKey,
  ExtensionsLoadError,
  MASKED_KEY,
  ocrDeliveriesKey,
  ocrKey,
  toggled,
} from "./extension-meta";

type Props = { workspaceSlug: string; canEdit: boolean };

/** Event kinds of the OCR contract, in the order the form lists and sends them. */
const KINDS: TOcrKind[] = ["review.started", "review.finished", "fix.started", "fix.finished", "chain.finished"];

const ERROR_SCOPE = "extensions.ocr.errors";

function DeliveryRow({ delivery }: { delivery: TOcrDelivery }) {
  const { t } = useTranslation();
  const text = ocrDeliveryParts(delivery)
    .map((part) => ("text" in part ? part.text : t(`extensions.ocr.deliveries.${part.key}`, part.params)))
    .join(" · ");

  return (
    <li className="flex flex-wrap items-center gap-3 border-b border-subtle px-4 py-2.5 last:border-b-0">
      <span
        className="w-11 shrink-0 font-code text-caption-sm-regular text-tertiary"
        title={`${renderFormattedDate(new Date(delivery.occurred_at))} ${renderFormattedTime(delivery.occurred_at)}`}
      >
        {renderFormattedTime(delivery.occurred_at)}
      </span>
      <span className="w-32 shrink-0 font-code text-caption-md-regular text-primary">{delivery.kind}</span>
      <span className="flex min-w-0 flex-1 flex-col">
        <span className="truncate text-caption-md-regular text-primary">{text}</span>
        <span className="truncate font-code text-caption-sm-regular text-tertiary">{delivery.repo}</span>
      </span>
      {delivery.linked_key ? (
        <Badge
          size="sm"
          variant="success"
          label={t("extensions.ocr.deliveries.linked", { key: delivery.linked_key })}
        />
      ) : (
        <Badge size="sm" variant="neutral" label={t("extensions.ocr.deliveries.unlinked")} />
      )}
    </li>
  );
}

/** Settings page of the OCR extension: connection form, Save, Disable and recent deliveries. */
export const OcrPage = observer(function OcrPage({ workspaceSlug, canEdit }: Props) {
  const { t } = useTranslation();
  const {
    data: extension,
    error,
    isLoading,
    mutate,
  } = useSWR(ocrKey(workspaceSlug), () => extensionService.getOcr(workspaceSlug));
  const {
    data: deliveries,
    error: deliveriesError,
    isLoading: isLoadingDeliveries,
    mutate: mutateDeliveries,
  } = useSWR(ocrDeliveriesKey(workspaceSlug), () => extensionService.listOcrDeliveries(workspaceSlug));
  const [baseUrl, setBaseUrl] = useState("");
  const [adminKey, setAdminKey] = useState("");
  const [kinds, setKinds] = useState<TOcrKind[]>(KINDS);
  const [webhookUrl, setWebhookUrl] = useState("");
  const [formError, setFormError] = useState<string | null>(null);
  const [isSaving, setIsSaving] = useState(false);
  const [isDisabling, setIsDisabling] = useState(false);
  const isInitialized = useRef(false);

  const isRegistered = extension?.status === "registered";
  // A blank key means "keep the stored key", which the API allows only while the URL is unchanged.
  const usesStoredKey = Boolean(extension?.has_admin_key) && baseUrl.trim() === extension?.base_url;
  const hasKey = adminKey.trim().length > 0 || usesStoredKey;
  const canSave = canEdit && baseUrl.trim().length > 0 && hasKey && kinds.length > 0 && !isSaving && !isDisabling;

  // Fill the form once from the saved extension. A new connection starts with every kind checked.
  useEffect(() => {
    if (extension === undefined || isInitialized.current) return;
    isInitialized.current = true;
    if (!extension) return;
    setBaseUrl(extension.base_url);
    setWebhookUrl(extension.webhook_url);
    if (extension.kinds.length > 0) setKinds(KINDS.filter((kind) => extension.kinds.includes(kind)));
  }, [extension]);

  const refresh = async (next: TOcrExtension) => {
    await Promise.all([mutate(next, { revalidate: false }), mutateGlobal(extensionsKey(workspaceSlug))]);
  };

  const handleSave = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!canSave) return;
    setIsSaving(true);
    setFormError(null);
    try {
      const saved = await extensionService.saveOcr(workspaceSlug, {
        base_url: baseUrl.trim(),
        kinds,
        webhook_url: webhookUrl.trim(),
        ...(adminKey.trim() ? { admin_key: adminKey.trim() } : {}),
      });
      setAdminKey("");
      // The server stores the canonical URL; the form must show it, or a blank key would no longer match.
      setBaseUrl(saved.base_url);
      setWebhookUrl(saved.webhook_url);
      await refresh(saved);
      setToast({ type: "success", title: t("extensions.ocr.saved") });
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
      const result = await extensionService.disableOcr(workspaceSlug);
      setAdminKey("");
      await refresh(result.extension);
      if (result.remote_errors.length > 0) {
        setToast({ type: "error", title: t("extensions.ocr.disabled_remote_error") });
      } else {
        setToast({ type: "success", title: t("extensions.ocr.disabled") });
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
      <SettingsHeading title={t("extensions.ocr.name")} description={t("extensions.ocr.description")} />
      {!!error && !isLoading && <ExtensionsLoadError onRetry={() => void mutate()} />}
      {extension && isRegistered && (
        <>
          <DeliveryMetaRow
            i18nPrefix="extensions.ocr"
            extension={extension}
            canEdit={canEdit}
            isDisabling={isDisabling}
            disabled={isSaving || isDisabling}
            onDisable={() => void handleDisable()}
          />
          <p className="-mt-3 text-caption-sm-regular text-tertiary">{t("extensions.ocr.disable_hint")}</p>
        </>
      )}
      <section
        aria-labelledby="ocr-connection"
        className="flex flex-col gap-4 rounded-lg border border-subtle bg-surface-1 p-4"
      >
        <h4 id="ocr-connection" className="text-body-sm-semibold text-primary">
          {t("extensions.ocr.connection")}
        </h4>
        {!canEdit && <p className="text-caption-sm-regular text-tertiary">{t("agent_git.integrations.read_only")}</p>}
        <form onSubmit={(event) => void handleSave(event)} className="flex w-full max-w-xl flex-col gap-4">
          <InputField
            size="lg"
            orientation="vertical"
            type="url"
            name="ocr-url"
            label={t("extensions.ocr.url_label")}
            placeholder="https://ocr.example.com"
            disabled={!canEdit}
            value={baseUrl}
            onChange={(event) => setBaseUrl(event.target.value)}
          />
          <InputField
            size="lg"
            orientation="vertical"
            type="password"
            name="ocr-key"
            autoComplete="off"
            label={t("extensions.ocr.key_label")}
            hint={t("extensions.ocr.key_hint")}
            placeholder={extension?.has_admin_key ? MASKED_KEY : undefined}
            disabled={!canEdit}
            endIcon={<LockOutline className="size-4 text-tertiary" aria-hidden="true" />}
            value={adminKey}
            onChange={(event) => setAdminKey(event.target.value)}
          />
          <fieldset className="flex flex-col gap-1.5">
            <legend className="mb-1.5 text-body-xs-medium text-primary">{t("extensions.ocr.kinds_label")}</legend>
            <div className="grid grid-cols-2 gap-x-2 sm:grid-cols-3">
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
          <InputField
            size="lg"
            orientation="vertical"
            type="url"
            name="ocr-webhook-url"
            label={t("extensions.ocr.webhook_url_label")}
            hint={t("extensions.ocr.webhook_url_hint")}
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
                label={t("extensions.ocr.save")}
                loading={isSaving}
                disabled={!canSave}
              />
            </div>
          )}
        </form>
      </section>
      {!!deliveriesError && !isLoadingDeliveries && <ExtensionsLoadError onRetry={() => void mutateDeliveries()} />}
      {deliveries && deliveries.length > 0 && (
        <section aria-labelledby="ocr-deliveries" className="flex flex-col gap-3">
          <h4 id="ocr-deliveries" className="text-body-sm-semibold text-primary">
            {t("extensions.ocr.deliveries.title")}
          </h4>
          <ul className="rounded-lg border border-subtle bg-surface-1">
            {deliveries.map((delivery) => (
              <DeliveryRow key={delivery.id} delivery={delivery} />
            ))}
          </ul>
          <p className="text-caption-sm-regular text-tertiary">{t("extensions.ocr.deliveries.caption")}</p>
        </section>
      )}
    </div>
  );
});
