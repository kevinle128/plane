/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

export type TAgentGitProvider = "github" | "gitlab";

export type TAgentGitConnectionStatus = "connected" | "disconnected" | "reconnect_required";

export type TAgentGitUserLite = {
  id: string;
  display_name: string;
  first_name: string;
  last_name: string;
  avatar_url?: string | null;
};

/** A workspace Git provider connection. The API never returns tokens. */
export type TAgentGitConnection = {
  id: string;
  provider: TAgentGitProvider;
  base_url: string;
  host: string;
  status: TAgentGitConnectionStatus;
  last_error: string;
  warnings: string[];
  account_external_id: string;
  account_login: string;
  account_is_bot: boolean | null;
  token_name: string;
  token_scopes: string[];
  token_expires_at: string | null;
  server_version: string;
  connected_by: string | null;
  connected_by_detail: TAgentGitUserLite | null;
  connected_at: string | null;
  worker_last_error: string;
  worker_checked_at: string | null;
  has_ca_bundle: boolean;
  /** GitHub App installation URL; empty for GitLab or when the App slug is not configured. */
  install_url: string;
  updated_at: string;
};

/** Result of a disconnect. `revoke_in_provider` asks the admin to revoke the token at the provider. */
export type TAgentGitDisconnectResult = TAgentGitConnection & {
  revoke_in_provider: boolean;
  /** Provider page where the admin revokes the token; empty for GitHub. */
  revoke_url: string;
};

/** Result of a GitLab connect. */
export type TAgentGitlabConnectResult = TAgentGitConnection & {
  /** Paths of the groups that this connect removed because the new token cannot use them. */
  detached_groups: string[];
};

export type TAgentGitAccountState = "candidate" | "attached" | "detached";

/** A GitHub installation or a GitLab group. */
export type TAgentGitAccount = {
  id: string;
  provider: TAgentGitProvider;
  external_id: string;
  login: string;
  account_type: string;
  repository_selection: string;
  state: TAgentGitAccountState;
  attached_by: string | null;
  attached_at: string | null;
  removed_at: string | null;
};

/** Result of removing a GitHub installation or a GitLab group from Plane. */
export type TAgentGitAccountRemoval = TAgentGitAccount & {
  /** GitHub page where an admin can uninstall the App installation; empty for GitLab. */
  settings_url: string;
};

/** A repository found by a live search. Nothing is stored until it is added to a project. */
export type TAgentGitRepository = {
  /** Key of this list row (`<account_id>:<external_id>`), not a database ID. */
  id: string;
  provider: TAgentGitProvider;
  host: string;
  account_id: string;
  account_login: string;
  account_type: string;
  external_id: string;
  full_name: string;
  owner_login: string;
  private: boolean;
  default_branch: string;
  web_url: string;
  /** False when the repository has no usable default branch, so it cannot be added to a project. */
  available: boolean;
  /** Projects that already use this repository. Only projects the caller is a member of are listed. */
  bound_projects: TAgentGitProjectRef[];
};

export type TAgentGitProjectRef = { id: string; name: string; identifier: string };

/** A repository of one project: the binding row of `api/workspaces/<slug>/projects/<id>/repositories/`. */
export type TProjectRepository = {
  id: string;
  full_name: string;
  provider: TAgentGitProvider;
  host: string;
  web_url: string;
  default_branch: string;
  base_ref: string;
  availability: { available: boolean; reason: string };
  /** From the catalog row; `null` when the catalog no longer has it. */
  is_private: boolean | null;
  /** Other projects with this repository. Only projects the caller is a member of are listed. */
  also_in: TAgentGitProjectRef[];
};

/** Repository choice sent with project create. Only the account, the provider repository ID and an optional base ref are read. */
export type TAgentGitRepositorySelection = {
  account_id: string;
  external_id: string;
  base_ref?: string;
};

/** The repository binding returned by project create. */
export type TAgentGitRepositoryBinding = {
  id: string;
  provider: TAgentGitProvider;
  host: string;
  external_repository_id: string;
  full_name: string;
  web_url: string;
  default_branch: string;
  base_ref: string;
  available: boolean;
  reason: string;
};

export type TAgentGitRepositoryPage = {
  results: TAgentGitRepository[];
  next_cursor: string | null;
  /** Set with `exclude_project`: how many catalog repositories that project already has. */
  excluded_count?: number;
};

export type TAgentGitRepositoryQuery = {
  provider?: TAgentGitProvider;
  search?: string;
  cursor?: string;
  /** Hide the repositories this project already has. */
  exclude_project?: string;
};

export type TAgentGithubDeviceAuthorizationKind = "user" | "organization";

export type TAgentGithubDeviceAuthorizationStatus = "pending" | "completed" | "cancelled" | "expired" | "denied";

export type TAgentGithubDeviceAuthorization = {
  id: string;
  kind: TAgentGithubDeviceAuthorizationKind;
  status: TAgentGithubDeviceAuthorizationStatus;
  user_code: string;
  verification_uri: string;
  expires_at: string;
  /** Server time when the authorization started. With `expires_at` it gives the code lifetime. */
  created_at?: string;
  interval: number;
  last_error: string;
};

/** Error body of the agent Git endpoints. `error` is a stable reason code. */
export type TAgentGitError = {
  error: string;
  provider?: TAgentGitProvider | "";
  detail?: string;
  /** HTTP status of the failed response. Not set when no response arrived (network error). */
  status?: number;
};

/** Change-request policy of one provider in a workspace. */
export type TAgentGitPolicy = {
  provider: TAgentGitProvider;
  open_as_draft: boolean;
  mirror_conclusions: boolean;
  branch_format: "issue" | "project_issue";
};

/** Body of the GitLab connect request. The token is sent once and never returned. */
export type TAgentGitlabConnectInput = {
  base_url: string;
  group_path: string;
  token: string;
  ca_bundle?: string;
};
