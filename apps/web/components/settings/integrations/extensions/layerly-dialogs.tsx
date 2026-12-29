/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { Button } from "@makeplane/propel/components/button";
import {
  Dialog,
  DialogActions,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogHeading,
  DialogInfo,
  DialogMain,
  DialogTitle,
} from "@makeplane/propel/components/dialog";
import { CopyOutline } from "@makeplane/propel/icons";
import { ConfirmDialog } from "@plane/blocks/dialog";
import { setToast } from "@plane/blocks/toast";
import { useTranslation } from "@plane/i18n";
import { copyTextToClipboard } from "@plane/utils";

type QuestionProps = { isOpen: boolean; isSubmitting: boolean; onClose: () => void; onConfirm: () => void };

function Question({ text, ...props }: QuestionProps & { text: "turn_off" | "replace" }) {
  const { t } = useTranslation();
  const confirm = t(`extensions.layerly.${text}.confirm`);
  return (
    <ConfirmDialog
      isOpen={props.isOpen}
      isSubmitting={props.isSubmitting}
      handleClose={props.onClose}
      handleSubmit={props.onConfirm}
      title={t(`extensions.layerly.${text}.title`)}
      content={t(`extensions.layerly.${text}.content`)}
      primaryButtonText={{ loading: confirm, default: confirm }}
    />
  );
}

export function LayerlyTurnOffDialog(props: QuestionProps) {
  return <Question text="turn_off" {...props} />;
}

export function LayerlyReplaceKeyDialog(props: QuestionProps) {
  return <Question text="replace" {...props} />;
}

/** The window that shows a new key. The key is gone for good when the window closes. */
export function LayerlyKeyDialog({ newKey, onClose }: { newKey: string | null; onClose: () => void }) {
  const { t } = useTranslation();

  const copy = async () => {
    await copyTextToClipboard(newKey ?? "");
    setToast({ type: "success", title: t("extensions.layerly.new_key.copied") });
  };

  return (
    // A click beside the window must not lose a key that nobody copied yet.
    <Dialog open={newKey !== null} disablePointerDismissal onOpenChange={(open) => !open && onClose()}>
      <DialogContent size="xs">
        <DialogMain>
          <DialogHeader>
            <DialogHeading>
              <DialogTitle>{t("extensions.layerly.new_key.title")}</DialogTitle>
              <DialogDescription>{t("extensions.layerly.new_key.description")}</DialogDescription>
            </DialogHeading>
          </DialogHeader>
          <DialogBody>
            <button
              type="button"
              onClick={() => void copy()}
              aria-label={t("extensions.layerly.new_key.copy")}
              className="flex w-full items-center justify-between truncate rounded-md border-[0.5px] border-subtle px-3 py-2 text-body-xs-medium outline-none"
            >
              <span className="truncate pr-2">{newKey}</span>
              <CopyOutline className="size-4 shrink-0 text-placeholder" aria-hidden="true" />
            </button>
          </DialogBody>
        </DialogMain>
        <DialogActions>
          <DialogInfo>{t("extensions.layerly.new_key.never_expires")}</DialogInfo>
          <Button variant="secondary" size="sm" stretch="auto" label={t("close")} onClick={onClose} />
        </DialogActions>
      </DialogContent>
    </Dialog>
  );
}
