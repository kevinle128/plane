/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import useSWR from "swr";
import { LayerlyLinks } from "@plane/blocks/layerly";
import { extensionService } from "@/services/extension.service";

type Props = {
  workspaceSlug: string;
  projectId: string;
  issueId: string;
};

/** The Layerly section of a work item. It shows nothing while the links load and when the request fails. */
export function IssueLayerlyLinks({ workspaceSlug, projectId, issueId }: Props) {
  const { data, error } = useSWR(
    ["work-item-layerly-links", workspaceSlug, projectId, issueId],
    () => extensionService.getLayerlyLinks(workspaceSlug, projectId, issueId),
    { shouldRetryOnError: false }
  );

  // SWR keeps the last links after a failed reload.
  return <LayerlyLinks links={error ? [] : (data ?? [])} />;
}
