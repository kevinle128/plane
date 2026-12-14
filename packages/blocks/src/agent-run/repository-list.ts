/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { AGENT_GIT_PROVIDER_LABELS } from "@plane/constants";
import type { TAgentGitProvider, TAgentGitRepository } from "@plane/types";

const PROVIDER_ORDER: TAgentGitProvider[] = ["github", "gitlab"];

export type TRepositoryAccountGroup = {
  accountId: string;
  login: string;
  type: string;
  rows: TAgentGitRepository[];
};

export type TRepositoryProviderGroup = {
  provider: TAgentGitProvider;
  accounts: TRepositoryAccountGroup[];
};

export type TRepositoryFilters = {
  search?: string;
  owner?: string | null;
};

export type TRepositoryRowState = {
  selectable: boolean;
  selected: boolean;
  availability: "available" | "unavailable";
  /** Names of the other projects that already use this repository. */
  alsoInProjectNames: string[];
};

const byText = (a: string, b: string) => a.localeCompare(b);

/** Keep the rows whose owner matches and whose `owner/name` contains the search text. */
export function filterRepositories(rows: TAgentGitRepository[], filters: TRepositoryFilters): TAgentGitRepository[] {
  const search = (filters.search ?? "").trim().toLowerCase();
  return rows.filter(
    (row) =>
      (!filters.owner || row.owner_login === filters.owner) && (!search || row.full_name.toLowerCase().includes(search))
  );
}

/** Group rows by provider (GitHub, then GitLab) and then by account, sorted by name. */
export function groupRepositories(rows: TAgentGitRepository[]): TRepositoryProviderGroup[] {
  return PROVIDER_ORDER.map((provider) => {
    const accounts = new Map<string, TRepositoryAccountGroup>();
    for (const row of rows) {
      if (row.provider !== provider) continue;
      const group = accounts.get(row.account_id) ?? {
        accountId: row.account_id,
        login: row.account_login,
        type: row.account_type,
        rows: [],
      };
      group.rows.push(row);
      accounts.set(row.account_id, group);
    }
    const sorted = [...accounts.values()].toSorted((a, b) => byText(a.login, b.login));
    for (const group of sorted) group.rows = group.rows.toSorted((a, b) => byText(a.full_name, b.full_name));
    return { provider, accounts: sorted };
  }).filter((group) => group.accounts.length > 0);
}

/** Unique owners for the owner filter, sorted. */
export function getRepositoryOwners(rows: TAgentGitRepository[]): string[] {
  return [...new Set(rows.map((row) => row.owner_login))].toSorted(byText);
}

/**
 * Selection and availability of one row. A repository may be in many projects, so other projects only
 * add a note. A row without a usable default branch stays selectable, because the create form lets the
 * user type a base branch; `availability` still reports it for callers that need a default branch.
 */
export function describeRepositoryRow(row: TAgentGitRepository, selectedId: string | null): TRepositoryRowState {
  return {
    selectable: true,
    selected: row.id === selectedId,
    availability: row.available ? "available" : "unavailable",
    alsoInProjectNames: row.bound_projects.map((project) => project.name),
  };
}

/** Group heading text such as "GitLab · platform/tools"; the provider icon next to it is decorative. */
export function getRepositoryGroupLabel(provider: TAgentGitProvider, account: TRepositoryAccountGroup): string {
  return `${AGENT_GIT_PROVIDER_LABELS[provider]} · ${account.login}`;
}
