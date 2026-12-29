/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

export type TWorkspaceExtensionKind = "agent_memory" | "git_event_hub" | "ocr" | "layerly";
export type TWorkspaceExtensionStatus = "registered" | "disabled";

type TExtensionUser = { id: string; display_name: string; avatar_url: string | null };

/** The Agent-Memory extension of a workspace. The API never returns the key or the webhook secret. */
export type TWorkspaceExtension = {
  kind: "agent_memory";
  status: TWorkspaceExtensionStatus;
  base_url: string;
  team_id: string;
  team_name: string;
  has_admin_key: boolean;
  enabled_by: TExtensionUser | null;
  enabled_at: string | null;
  last_error: string;
  /** The address Agent-Memory posts to: the one saved for the workspace, or the default. */
  webhook_url: string;
};

/** Event kinds of the Git Event Hub `pr-event v1` contract. */
export type TGitEventHubKind =
  | "opened"
  | "pushed"
  | "ci.finished"
  | "review.finished"
  | "merged"
  | "closed"
  | "conflict"
  | "comment";

export type TGitEventHubProvider = "gitlab" | "github";

/** The Git Event Hub extension of a workspace. The API never returns the key. */
export type TGitEventHubExtension = {
  kind: "git_event_hub";
  status: TWorkspaceExtensionStatus;
  base_url: string;
  has_admin_key: boolean;
  enabled_by: TExtensionUser | null;
  enabled_at: string | null;
  last_error: string;
  /** The address the remote system posts to: the one saved for the workspace, or the default. */
  webhook_url: string;
  kinds: TGitEventHubKind[];
  providers: TGitEventHubProvider[];
  /** Time Plane stored the last event of the hub, or null when none arrived. */
  last_delivery_at: string | null;
};

/** Event kinds of the OCR `ocr-event v1` contract. */
export type TOcrKind = "review.started" | "review.finished" | "fix.started" | "fix.finished" | "chain.finished";

/** The OCR extension of a workspace. The API never returns the key. */
export type TOcrExtension = {
  kind: "ocr";
  status: TWorkspaceExtensionStatus;
  base_url: string;
  has_admin_key: boolean;
  enabled_by: TExtensionUser | null;
  enabled_at: string | null;
  last_error: string;
  /** The address the remote system posts to: the one saved for the workspace, or the default. */
  webhook_url: string;
  kinds: TOcrKind[];
  /** Time Plane stored the last event of OCR, or null when none arrived. */
  last_delivery_at: string | null;
};

/** The Layerly key of a workspace: only its state. The API gives the key once, when it makes it. */
export type TLayerlyExtension = {
  kind: "layerly";
  status: TWorkspaceExtensionStatus;
  enabled_by: TExtensionUser | null;
  enabled_at: string | null;
};

/** One item of the extension list. `kind` tells which shape it has. */
export type TWorkspaceExtensionItem = TWorkspaceExtension | TGitEventHubExtension | TOcrExtension | TLayerlyExtension;

export type TExtensionList = {
  extensions: TWorkspaceExtensionItem[];
  auto_change_task_state: boolean;
};

/** `admin_key` is optional: a blank key keeps the stored one when the URL is unchanged. */
export type TGitEventHubSaveInput = {
  base_url: string;
  admin_key?: string;
  kinds: TGitEventHubKind[];
  providers: TGitEventHubProvider[];
  /** Empty or missing: the default address. */
  webhook_url?: string;
};

export type TGitEventHubDisableResult = {
  extension: TGitEventHubExtension;
  remote_errors: string[];
};

/** One event that Plane received from the hub. `linked_key` is the task key (`NT-42`), or null when unlinked. */
export type TGitEventHubDelivery = {
  id: string;
  occurred_at: string;
  received_at: string;
  provider: TGitEventHubProvider;
  kind: TGitEventHubKind;
  repo: string;
  number: number;
  branch: string;
  linked_key: string | null;
};

/** `admin_key` is optional: a blank key keeps the stored one when the URL is unchanged. */
export type TOcrSaveInput = {
  base_url: string;
  admin_key?: string;
  kinds: TOcrKind[];
  /** Empty or missing: the default address. */
  webhook_url?: string;
};

export type TOcrDisableResult = {
  extension: TOcrExtension;
  remote_errors: string[];
};

/** One event that Plane received from OCR. `linked_key` is the task key (`NT-42`), or null when unlinked. */
export type TOcrDelivery = {
  id: string;
  occurred_at: string;
  received_at: string;
  provider: TGitEventHubProvider;
  kind: TOcrKind;
  repo: string;
  number: number;
  branch: string;
  linked_key: string | null;
  /** Round of a review or fix event; null for `chain.finished`. */
  round: number | null;
  /** Agent of a review or fix event; empty for `chain.finished`. */
  harness: string;
  /** Status of a finished review or fix (`done`, `failed`, `timed_out`); empty for the other kinds. */
  status: string;
  /** Issues that `review.finished` found; null when not known. */
  findings: number | null;
  /** Result of `chain.finished`; empty for the other kinds. */
  result: TWorkItemOcrResult;
  /** Rounds of `chain.finished`; null for the other kinds. */
  rounds: number | null;
  /** Commit that `fix.finished` pushed; empty when none. */
  commit_sha: string;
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

/**
 * A state change made by automation, shown as its own Timeline row. `session_started`: a session linked the
 * work item. `merge_requests_done`: every linked merge request is merged or closed.
 */
export type TWorkItemAutoStateChange = {
  id: string;
  reason: "session_started" | "merge_requests_done";
  to_state_name: string;
  session_id: string | null;
  created_at: string;
};

export type TWorkItemMergeRequestState = "open" | "merged" | "closed";

type TMergeRequestEventBase<K extends string, D> = {
  id: string;
  kind: K;
  occurred_at: string;
  /** User name on the forge; empty when the hub did not send one. */
  actor: string;
  data: D;
};

/** The merge request events that the Timeline API returns, each with only the fields its row needs. */
export type TWorkItemMergeRequestEvent =
  | TMergeRequestEventBase<"opened", { title?: string; url?: string; draft?: boolean; reopened?: boolean }>
  | TMergeRequestEventBase<"pushed", { after?: string; url?: string }>
  | TMergeRequestEventBase<
      "ci.finished",
      {
        name?: string;
        scope?: "workflow" | "suite" | "job" | "status" | "pipeline";
        status?: "passed" | "failed" | "cancelled" | "skipped";
        url?: string;
        runId?: string;
      }
    >
  | TMergeRequestEventBase<"merged", { url?: string }>
  | TMergeRequestEventBase<"closed", { url?: string }>;

/** A merge request (GitLab) or pull request (GitHub) linked to the work item by the task key in its branch. */
export type TWorkItemMergeRequest = {
  id: string;
  provider: TGitEventHubProvider;
  repo: string;
  number: number;
  url: string;
  title: string;
  branch: string;
  draft: boolean;
  state: TWorkItemMergeRequestState;
  pipeline_status: string;
  pipeline_url: string;
  head_sha: string;
  opened_at: string | null;
  merged_at: string | null;
  closed_at: string | null;
  /** Oldest first. */
  events: TWorkItemMergeRequestEvent[];
  /** The latest pipeline run and OCR both passed on the current head commit. The API computes it. */
  validated: boolean;
};

export type TWorkItemOcrStepStatus = "running" | "done" | "failed" | "timed_out";

/** One review or fix session of an OCR round. */
export type TWorkItemOcrStep = {
  round: number;
  step: "review" | "fix";
  /** Agent that ran the step, for example "Codex". */
  harness: string;
  /** The first session id of the step; empty until OCR sends it. */
  session_id: string;
  session_ids: string[];
  status: TWorkItemOcrStepStatus;
  started_at: string | null;
  /** Null while the step runs. */
  finished_at: string | null;
  /** Issues that a review found. Null when not known. */
  findings: number | null;
  /** Issues that a fix fixed. Null when not known. */
  fixed: number | null;
  commit_sha: string;
  /** Empty when the step pushed no commit. */
  commit_url: string;
  /** The review only reported its issues, because no fix round was left. */
  report_only: boolean;
};

/** Empty while the chain runs. */
export type TWorkItemOcrResult = "" | "passed" | "needs_person" | "failed";

/** One OCR review and fix chain on a merge request: one block of the Timeline. */
export type TWorkItemOcrRun = {
  id: string;
  chain_id: string;
  merge_request_id: string;
  provider: TGitEventHubProvider;
  repo: string;
  number: number;
  /** Address of the merge request. */
  url: string;
  rounds: number;
  max_rounds: number;
  result: TWorkItemOcrResult;
  reason: string;
  head_sha: string;
  /** The run passed on the current head commit and the latest pipeline run passed there too. The API computes it. */
  validated: boolean;
  started_at: string | null;
  /** Null while the chain runs. */
  finished_at: string | null;
  /** By round, and the review before the fix in each round. */
  steps: TWorkItemOcrStep[];
};

export type TWorkItemTimeline = {
  sessions: TWorkItemSession[];
  state_changes: TWorkItemAutoStateChange[];
  merge_requests: TWorkItemMergeRequest[];
  /** OCR sessions show only as steps of these runs, never in `sessions`. */
  ocr_runs: TWorkItemOcrRun[];
};

/** A scene or PSD file that Layerly linked to a work item. */
export type TLayerlyLink = {
  id: string;
  url: string;
  name: string;
  kind: "scene" | "psd";
};
