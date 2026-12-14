/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useMemo } from "react";
import useSWRInfinite from "swr/infinite";
import type { TAgentGitRepository, TAgentGitRepositoryPage } from "@plane/types";
import { projectRepositoryCandidatesKey } from "@/components/settings/integrations/git/provider-meta";
import useDebounce from "@/hooks/use-debounce";
import { AgentGitService } from "@/services/agent/git.service";

const agentGitService = new AgentGitService();

const SEARCH_DEBOUNCE_MS = 300;

type Options = {
  workspaceSlug: string;
  /** Project whose repositories are hidden; `null` while a project is being created. */
  projectId: string | null;
  /** The list is read only while this is true. */
  enabled: boolean;
  search: string;
};

const MIN_SEARCH_LENGTH = 3;

/**
 * Live repository search for the repository pickers. Each request reads one page (at most 20 rows) from the
 * Git provider with the debounced keyword; `loadMore` reads the next page with the cursor of the last one.
 */
export function useRepositorySearch(options: Options) {
  const { workspaceSlug, projectId, enabled, search } = options;
  const keyword = useDebounce(search.trim(), SEARCH_DEBOUNCE_MS);
  // GitLab returns nothing for a search term shorter than three characters, while GitHub still matches it.
  // Such a term is still sent; `tooShort` only lets the picker explain an empty result.
  const tooShort = keyword.length > 0 && keyword.length < MIN_SEARCH_LENGTH;

  const { data, error, isLoading, isValidating, setSize, mutate } = useSWRInfinite<TAgentGitRepositoryPage>(
    (_index, previous) => {
      if (!enabled || (previous && !previous.next_cursor)) return null;
      return [
        projectRepositoryCandidatesKey(workspaceSlug, projectId ?? "new"),
        keyword,
        previous?.next_cursor ?? "",
      ] as const;
    },
    ([, term, cursor]: readonly [string, string, string]) =>
      agentGitService.listRepositories(workspaceSlug, {
        ...(projectId ? { exclude_project: projectId } : {}),
        ...(term ? { search: term } : {}),
        ...(cursor ? { cursor } : {}),
      }),
    { revalidateOnFocus: false, revalidateFirstPage: false }
  );

  const rows = useMemo<TAgentGitRepository[]>(() => (data ?? []).flatMap((page) => page.results), [data]);
  return {
    tooShort,
    rows,
    error,
    isLoading,
    isValidating,
    isLoaded: data !== undefined,
    nextCursor: data?.[data.length - 1]?.next_cursor ?? null,
    excludedCount: data?.[0]?.excluded_count ?? 0,
    loadMore: () => setSize((size) => size + 1),
    mutate,
  };
}
