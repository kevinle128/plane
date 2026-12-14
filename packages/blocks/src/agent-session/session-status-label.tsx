/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { Icon } from "@makeplane/propel/components/icon";
import { useTranslation } from "@plane/i18n";
import type { TWorkItemSessionState } from "@plane/types";
import { cn } from "@plane/utils";
import { getSessionStatusMeta } from "./status-meta";

type Props = {
  state: TWorkItemSessionState;
  className?: string;
};

/** Session state as an icon and a label in the state color. The icon turns only while the session is active. */
export function SessionStatusLabel({ state, className }: Props) {
  const { t } = useTranslation();
  const meta = getSessionStatusMeta(state);
  return (
    <span className={cn("inline-flex items-center gap-1 text-caption-sm-medium", meta.textClass, className)}>
      <span className={cn("inline-flex", meta.spin && "animate-spin motion-reduce:animate-none")}>
        <Icon icon={meta.icon} />
      </span>
      <span>{t(meta.labelKey)}</span>
    </span>
  );
}
