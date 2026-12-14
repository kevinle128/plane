/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

export type TWorkspaceExtensionKind = "agent_memory";
export type TWorkspaceExtensionStatus = "registered" | "disabled";

/** An extension of a workspace. The API never returns the key or the webhook secret. */
export type TWorkspaceExtension = {
  kind: TWorkspaceExtensionKind;
  status: TWorkspaceExtensionStatus;
  base_url: string;
  team_id: string;
  team_name: string;
  has_admin_key: boolean;
  enabled_by: { id: string; display_name: string; avatar_url: string | null } | null;
  enabled_at: string | null;
  last_error: string;
  /** The address Agent-Memory posts to: the one saved for the workspace, or the default. */
  webhook_url: string;
};

export type TExtensionList = {
  extensions: TWorkspaceExtension[];
  auto_change_task_state: boolean;
};

export type TAgentMemoryTeam = { team_id: string; name: string };

/** `admin_key` is optional: a blank key keeps the stored one when the URL is unchanged. */
export type TAgentMemorySaveInput = {
  base_url: string;
  admin_key?: string;
  team_id: string;
  /** Empty or missing: the default address. */
  webhook_url?: string;
};

export type TAgentMemoryTeamsInput = Pick<TAgentMemorySaveInput, "base_url" | "admin_key">;

export type TAgentMemoryDisableResult = {
  extension: TWorkspaceExtension;
  remote_errors: string[];
};

/** API error body with the HTTP status. An empty code means the body was not an error object. */
export type TExtensionError = { error: string; status?: number };

export type TWorkItemSessionState = "active" | "idle" | "completed";

/** One agent session on a work item: a card of the Timeline tab. The Paseo agent id is the session id. */
export type TWorkItemSession = {
  session_id: string;
  user: { id: string; display_name: string; avatar_url: string | null } | null;
  user_name: string;
  /** Null for a guest. */
  user_email: string | null;
  harness: string;
  repo: string;
  purpose: string;
  state: TWorkItemSessionState;
  started_at: string | null;
  /** Null while the session is not completed. */
  ended_at: string | null;
  turns: number | null;
  recap: string | null;
  recap_at: string | null;
};

/** A state change made by automation, shown as its own Timeline row. */
export type TWorkItemAutoStateChange = {
  id: string;
  reason: "session_started";
  to_state_name: string;
  session_id: string | null;
  created_at: string;
};

export type TWorkItemTimeline = {
  sessions: TWorkItemSession[];
  state_changes: TWorkItemAutoStateChange[];
};
