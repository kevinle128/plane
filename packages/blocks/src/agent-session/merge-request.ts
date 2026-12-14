/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import type {
  TGitEventHubProvider,
  TWorkItemMergeRequest,
  TWorkItemMergeRequestEvent,
  TWorkItemMergeRequestState,
} from "@plane/types";
import { isShownMergeRequestEvent } from "./timeline-items";

const SHORT_SHA_LENGTH = 7;

/** The short form of a commit sha, or an empty string when there is none. */
export function shortSha(sha: string | null | undefined): string {
  return (sha ?? "").trim().slice(0, SHORT_SHA_LENGTH);
}

/** `!128` for a GitLab merge request, `#9` for a GitHub pull request, as each forge writes it. */
export function mergeRequestRef(provider: TGitEventHubProvider, number: number): string {
  return `${provider === "github" ? "#" : "!"}${number}`;
}

/** The last part of a repository path: `x10.fun.wallet-service` for `vtc/core/x10.fun.wallet-service`. */
export function repoName(repo: string): string {
  const parts = repo.split("/").filter(Boolean);
  return parts.at(-1) ?? repo;
}

export type TMergeRequestStateCounts = Record<TWorkItemMergeRequestState, number>;

export function countMergeRequestsByState(mergeRequests: TWorkItemMergeRequest[]): TMergeRequestStateCounts {
  const counts: TMergeRequestStateCounts = { open: 0, merged: 0, closed: 0 };
  for (const mergeRequest of mergeRequests) counts[mergeRequest.state] += 1;
  return counts;
}

/**
 * Short head sha of the commit that a pipeline row ran on, when it is certain. Pipeline events carry no sha,
 * so only the last shown run of the merge request, with no push after it, can use the current head sha.
 * Other rows get an empty string.
 */
export function pipelineHeadSha(mergeRequest: TWorkItemMergeRequest, event: TWorkItemMergeRequestEvent): string {
  const index = mergeRequest.events.indexOf(event);
  if (index < 0) return "";
  const later = mergeRequest.events.slice(index + 1);
  const replaced = later.some(
    (next) => next.kind === "pushed" || (next.kind === "ci.finished" && isShownMergeRequestEvent(next))
  );
  return replaced ? "" : shortSha(mergeRequest.head_sha);
}
