/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

// plane imports
import { useSearchParams } from "next/navigation";
import { API_BASE_URL } from "@plane/constants";
import type { TOAuthConfigs, TOAuthOption } from "@plane/types";
// assets
import vtcLogo from "@/app/assets/logos/vtc-logo.svg?url";
// hooks
import { useInstance } from "@/hooks/store/use-instance";

export const useExtendedOAuthConfig = (oauthActionText: string): TOAuthConfigs => {
  // query params
  const searchParams = useSearchParams();
  const next_path = searchParams.get("next_path");
  // store hooks
  const { config } = useInstance();
  // derived values
  const isOAuthEnabled = !!config?.is_vtc_enabled;
  const oAuthOptions: TOAuthOption[] = [
    {
      id: "vtc",
      text: `${oauthActionText} with VTC`,
      icon: <img src={vtcLogo} height={18} width={18} alt="VTC Logo" />,
      onClick: () => {
        window.location.assign(
          `${API_BASE_URL}/auth/vtc/${next_path ? `?${new URLSearchParams({ next_path }).toString()}` : ``}`
        );
      },
      enabled: isOAuthEnabled,
    },
  ];

  return {
    isOAuthEnabled,
    oAuthOptions,
  };
};
