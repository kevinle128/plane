/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { API_BASE_URL } from "@plane/constants";
import type {
  TAgentMemoryDisableResult,
  TAgentMemorySaveInput,
  TAgentMemoryTeam,
  TAgentMemoryTeamsInput,
  TExtensionError,
  TExtensionList,
  TLayerlyExtension,
  TGitEventHubDelivery,
  TGitEventHubDisableResult,
  TGitEventHubExtension,
  TGitEventHubSaveInput,
  TLayerlyLink,
  TOcrDelivery,
  TOcrDisableResult,
  TOcrExtension,
  TOcrSaveInput,
  TWorkItemTimeline,
  TWorkspaceExtension,
} from "@plane/types";
import { APIService } from "@/services/api.service";

/** API error body with the HTTP status. A body that is not JSON gives an empty code, so the caller shows the generic message. */
function toExtensionError(error: unknown): TExtensionError {
  const response = (error as { response?: { status?: number; data?: unknown } } | null)?.response;
  const data = response?.data;
  const body = data && typeof data === "object" ? (data as Partial<TExtensionError>) : {};
  return { error: typeof body.error === "string" ? body.error : "", status: response?.status };
}

/** Workspace extension endpoints (`api/workspaces/<slug>/extensions/`). Errors reject with the API error body and the HTTP status. */
export class ExtensionService extends APIService {
  constructor() {
    super(API_BASE_URL);
  }

  private base(workspaceSlug: string): string {
    return `/api/workspaces/${workspaceSlug}/extensions`;
  }

  async list(workspaceSlug: string): Promise<TExtensionList> {
    return this.get(`${this.base(workspaceSlug)}/`)
      .then((response) => response?.data)
      .catch((error) => {
        throw toExtensionError(error);
      });
  }

  async updateSettings(
    workspaceSlug: string,
    autoChangeTaskState: boolean
  ): Promise<{ auto_change_task_state: boolean }> {
    return this.patch(`${this.base(workspaceSlug)}/settings/`, { auto_change_task_state: autoChangeTaskState })
      .then((response) => response?.data)
      .catch((error) => {
        throw toExtensionError(error);
      });
  }

  /** The Agent-Memory extension, or `null` when it was never saved. */
  async getAgentMemory(workspaceSlug: string): Promise<TWorkspaceExtension | null> {
    return this.get(`${this.base(workspaceSlug)}/agent-memory/`)
      .then((response) => response?.data as TWorkspaceExtension)
      .catch((error) => {
        const failure = toExtensionError(error);
        if (failure.status === 404) return null;
        throw failure;
      });
  }

  async listAgentMemoryTeams(workspaceSlug: string, data: TAgentMemoryTeamsInput): Promise<TAgentMemoryTeam[]> {
    return this.post(`${this.base(workspaceSlug)}/agent-memory/teams/`, data)
      .then((response) => response?.data?.teams)
      .catch((error) => {
        throw toExtensionError(error);
      });
  }

  async saveAgentMemory(workspaceSlug: string, data: TAgentMemorySaveInput): Promise<TWorkspaceExtension> {
    return this.put(`${this.base(workspaceSlug)}/agent-memory/`, data)
      .then((response) => response?.data)
      .catch((error) => {
        throw toExtensionError(error);
      });
  }

  async disableAgentMemory(workspaceSlug: string): Promise<TAgentMemoryDisableResult> {
    return this.post(`${this.base(workspaceSlug)}/agent-memory/disable/`, {})
      .then((response) => response?.data)
      .catch((error) => {
        throw toExtensionError(error);
      });
  }

  /** The Git Event Hub extension, or `null` when it was never saved. */
  async getGitEventHub(workspaceSlug: string): Promise<TGitEventHubExtension | null> {
    return this.get(`${this.base(workspaceSlug)}/git-event-hub/`)
      .then((response) => response?.data as TGitEventHubExtension)
      .catch((error) => {
        const failure = toExtensionError(error);
        if (failure.status === 404) return null;
        throw failure;
      });
  }

  async saveGitEventHub(workspaceSlug: string, data: TGitEventHubSaveInput): Promise<TGitEventHubExtension> {
    return this.put(`${this.base(workspaceSlug)}/git-event-hub/`, data)
      .then((response) => response?.data)
      .catch((error) => {
        throw toExtensionError(error);
      });
  }

  async disableGitEventHub(workspaceSlug: string): Promise<TGitEventHubDisableResult> {
    return this.delete(`${this.base(workspaceSlug)}/git-event-hub/`)
      .then((response) => response?.data)
      .catch((error) => {
        throw toExtensionError(error);
      });
  }

  /** The last events Plane received from the hub, newest first. */
  async listGitEventHubDeliveries(workspaceSlug: string): Promise<TGitEventHubDelivery[]> {
    return this.get(`${this.base(workspaceSlug)}/git-event-hub/deliveries/`)
      .then((response) => response?.data?.deliveries ?? [])
      .catch((error) => {
        throw toExtensionError(error);
      });
  }

  /** The OCR extension, or `null` when it was never saved. */
  async getOcr(workspaceSlug: string): Promise<TOcrExtension | null> {
    return this.get(`${this.base(workspaceSlug)}/ocr/`)
      .then((response) => response?.data as TOcrExtension)
      .catch((error) => {
        const failure = toExtensionError(error);
        if (failure.status === 404) return null;
        throw failure;
      });
  }

  async saveOcr(workspaceSlug: string, data: TOcrSaveInput): Promise<TOcrExtension> {
    return this.put(`${this.base(workspaceSlug)}/ocr/`, data)
      .then((response) => response?.data)
      .catch((error) => {
        throw toExtensionError(error);
      });
  }

  async disableOcr(workspaceSlug: string): Promise<TOcrDisableResult> {
    return this.delete(`${this.base(workspaceSlug)}/ocr/`)
      .then((response) => response?.data)
      .catch((error) => {
        throw toExtensionError(error);
      });
  }

  /** The Layerly key state, or `null` when no key was ever made. */
  async getLayerly(workspaceSlug: string): Promise<TLayerlyExtension | null> {
    return this.get(`${this.base(workspaceSlug)}/layerly/`)
      .then((response) => response?.data as TLayerlyExtension)
      .catch((error) => {
        const failure = toExtensionError(error);
        if (failure.status === 404) return null;
        throw failure;
      });
  }

  /** Makes a new key and stops the old one. No other answer holds the key. */
  async createLayerlyKey(workspaceSlug: string): Promise<{ key: string; extension: TLayerlyExtension }> {
    return this.post(`${this.base(workspaceSlug)}/layerly/`)
      .then((response) => response?.data)
      .catch((error) => {
        throw toExtensionError(error);
      });
  }

  async turnOffLayerly(workspaceSlug: string): Promise<{ extension: TLayerlyExtension }> {
    return this.delete(`${this.base(workspaceSlug)}/layerly/`)
      .then((response) => response?.data)
      .catch((error) => {
        throw toExtensionError(error);
      });
  }

  /** The last events Plane received from OCR, newest first. */
  async listOcrDeliveries(workspaceSlug: string): Promise<TOcrDelivery[]> {
    return this.get(`${this.base(workspaceSlug)}/ocr/deliveries/`)
      .then((response) => response?.data?.deliveries ?? [])
      .catch((error) => {
        throw toExtensionError(error);
      });
  }

  async getLayerlyLinks(workspaceSlug: string, projectId: string, issueId: string): Promise<TLayerlyLink[]> {
    return this.get(`/api/workspaces/${workspaceSlug}/projects/${projectId}/issues/${issueId}/layerly-links/`)
      .then((response) => response?.data)
      .catch((error) => {
        throw toExtensionError(error);
      });
  }

  /** Agent sessions, merge requests, OCR runs and automatic state changes of one work item. */
  async getWorkItemTimeline(workspaceSlug: string, projectId: string, issueId: string): Promise<TWorkItemTimeline> {
    return this.get(`/api/workspaces/${workspaceSlug}/projects/${projectId}/issues/${issueId}/timeline/`)
      .then((response) => response?.data)
      .catch((error) => {
        throw toExtensionError(error);
      });
  }
}

export const extensionService = new ExtensionService();
