/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useEffect, useRef, useState } from "react";
import { CopyOutline } from "@makeplane/propel/icons";
import { useTranslation } from "@plane/i18n";

const COPIED_MS = 2000;

/** Copy through a hidden textarea where the Clipboard API is missing (for example on a plain http origin). */
function copyWithTextarea(text: string): boolean {
  const textarea = document.createElement("textarea");
  textarea.value = text;
  textarea.setAttribute("readonly", "");
  textarea.style.position = "fixed";
  textarea.style.opacity = "0";
  document.body.appendChild(textarea);
  textarea.select();
  try {
    return document.execCommand("copy");
  } finally {
    document.body.removeChild(textarea);
  }
}

async function copyText(text: string): Promise<boolean> {
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // Permission or focus problem: try the textarea route.
    }
  }
  return copyWithTextarea(text);
}

type Props = {
  sessionId: string;
  /** Show no "Copy session ID" label until the click; then the label reads "Copied". */
  compact?: boolean;
};

/** The session ID in code font with a copy action. After a click the label reads "Copied". */
export function CopySessionId({ sessionId, compact = false }: Props) {
  const { t } = useTranslation();
  const [copied, setCopied] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);

  useEffect(() => () => clearTimeout(timer.current), []);

  const handleClick = async () => {
    if (!(await copyText(sessionId))) return;
    setCopied(true);
    clearTimeout(timer.current);
    timer.current = setTimeout(() => setCopied(false), COPIED_MS);
  };

  return (
    <button
      type="button"
      title={t("work_item_timeline.copy_session_id_title")}
      onClick={() => void handleClick()}
      className="inline-flex max-w-full items-center gap-1 rounded-sm text-caption-sm-regular text-tertiary hover:text-secondary focus-visible:ring-2 focus-visible:ring-accent-strong focus-visible:outline-none"
    >
      <CopyOutline className="size-3.5 shrink-0" aria-hidden="true" />
      <span className="truncate font-code">{sessionId}</span>
      {compact && <span className="sr-only">{t("work_item_timeline.copy_session_id")}</span>}
      <span className="font-medium" aria-live="polite">
        {copied && t("work_item_timeline.copied")}
        {!copied && !compact && t("work_item_timeline.copy_session_id")}
      </span>
    </button>
  );
}
