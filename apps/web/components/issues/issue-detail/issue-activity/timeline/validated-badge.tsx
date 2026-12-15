/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { Badge } from "@makeplane/propel/components/badge";
import { ShieldOutline } from "@makeplane/propel/icons";
import { useTranslation } from "@plane/i18n";

/** The latest pipeline run and OCR both passed on the head commit of the merge request. */
export function ValidatedBadge() {
  const { t } = useTranslation();
  return <Badge size="sm" variant="success" startIcon={<ShieldOutline />} label={t("work_item_timeline.validated")} />;
}
