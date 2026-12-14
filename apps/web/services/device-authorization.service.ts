/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { API_BASE_URL } from "@plane/constants";
import { APIService } from "@/services/api.service";

export type TDeviceAuthorizationStatus = "pending" | "approved" | "denied" | "consumed" | "expired";

export type TDeviceAuthorization = {
  user_code: string;
  client_name: string;
  status: TDeviceAuthorizationStatus;
};

export type TDeviceAuthorizationAction = "connect" | "cancel";

export class DeviceAuthorizationService extends APIService {
  constructor() {
    super(API_BASE_URL);
  }

  async getGrant(code: string): Promise<TDeviceAuthorization> {
    return this.get("/auth/device/", { params: { code } })
      .then((response) => response?.data)
      .catch((error) => {
        // A network failure has no response: keep the original error so the page can leave the loading state.
        throw error?.response ?? error;
      });
  }

  async confirm(code: string, action: TDeviceAuthorizationAction): Promise<{ status: "approved" | "denied" }> {
    return this.post("/auth/device/confirm/", { code, action })
      .then((response) => response?.data)
      .catch((error) => {
        throw error?.response;
      });
  }
}
