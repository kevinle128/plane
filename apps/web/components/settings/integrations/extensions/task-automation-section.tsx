/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useId, useState } from "react";
import { observer } from "mobx-react";
import { Switch } from "@makeplane/propel/components/switch";
import { setToast } from "@plane/blocks/toast";
import { useTranslation } from "@plane/i18n";
import type { TExtensionList } from "@plane/types";
import { extensionService } from "@/services/extension.service";
import { extensionErrorMessage, useWorkspaceExtensions } from "./extension-meta";

type Props = { workspaceSlug: string; canEdit: boolean };

/** One workspace switch for the automatic task state rules. It rolls back when the request fails. */
export const TaskAutomationSection = observer(function TaskAutomationSection({ workspaceSlug, canEdit }: Props) {
  const { t } = useTranslation();
  const { data, mutate } = useWorkspaceExtensions(workspaceSlug);
  const [isSaving, setIsSaving] = useState(false);
  const titleId = useId();
  const labelId = useId();
  const hintId = useId();

  const toggle = async (checked: boolean) => {
    if (!data) return;
    setIsSaving(true);
    const next: TExtensionList = { ...data, auto_change_task_state: checked };
    try {
      await mutate(
        extensionService.updateSettings(workspaceSlug, checked).then(() => next),
        { optimisticData: next, rollbackOnError: true, populateCache: true, revalidate: false }
      );
    } catch (failure) {
      setToast({ type: "error", title: extensionErrorMessage(t, failure) });
    } finally {
      setIsSaving(false);
    }
  };

  return (
    <section aria-labelledby={titleId} className="flex flex-col gap-3">
      <div className="flex flex-col gap-1">
        <h4 id={titleId} className="text-body-sm-semibold text-primary">
          {t("extensions.automation.title")}
        </h4>
        <p className="text-caption-sm-regular text-tertiary">{t("extensions.automation.description")}</p>
      </div>
      <ul className="rounded-lg border border-subtle bg-surface-1">
        <li className="flex flex-wrap items-center gap-3 border-b border-subtle px-4 py-3 last:border-b-0">
          <span className="flex min-w-45 flex-1 flex-col">
            <span id={labelId} className="text-body-sm-medium text-primary">
              {t("extensions.automation.auto_state_label")}
            </span>
            <span id={hintId} className="text-caption-sm-regular text-tertiary">
              {t("extensions.automation.auto_state_hint")}
            </span>
          </span>
          <Switch
            size="sm"
            checked={data?.auto_change_task_state ?? false}
            disabled={!canEdit || data === undefined || isSaving}
            aria-labelledby={labelId}
            aria-describedby={hintId}
            onCheckedChange={(checked) => void toggle(checked)}
          />
        </li>
      </ul>
    </section>
  );
});
