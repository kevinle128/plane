/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import type { IconGlyph } from "@makeplane/propel/components/icon";
import { AlertCircleOutline, CircleDashedOutline, PauseOutline, TickCircleOutline } from "@makeplane/propel/icons";
import type { TWorkItemSessionState } from "@plane/types";

/** A session state, or `failed` for an OCR step that failed or timed out. */
export type TSessionStatus = TWorkItemSessionState | "failed";

export type TSessionStatusMeta = {
  icon: IconGlyph;
  /** Translation key of the status label. The label is always shown, so color is never the only signal. */
  labelKey: string;
  /** Semantic text token class for the icon and label. */
  textClass: string;
  /** The icon turns while the agent works. */
  spin: boolean;
};

const STATUS_META: Record<TSessionStatus, TSessionStatusMeta> = {
  active: {
    icon: CircleDashedOutline,
    labelKey: "work_item_timeline.status.active",
    textClass: "text-accent-primary",
    spin: true,
  },
  idle: {
    icon: PauseOutline,
    labelKey: "work_item_timeline.status.idle",
    textClass: "text-warning-primary",
    spin: false,
  },
  completed: {
    icon: TickCircleOutline,
    labelKey: "work_item_timeline.status.completed",
    textClass: "text-success-primary",
    spin: false,
  },
  failed: {
    icon: AlertCircleOutline,
    labelKey: "work_item_timeline.status.failed",
    textClass: "text-danger-primary",
    spin: false,
  },
};

/** Icon, label key and semantic color of an agent session state. */
export function getSessionStatusMeta(state: TSessionStatus): TSessionStatusMeta {
  return STATUS_META[state];
}
