/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useState } from "react";
import type { ReactNode } from "react";
import { observer } from "mobx-react";
import { useSearchParams } from "next/navigation";
import useSWR from "swr";
// plane imports
import { Avatar } from "@makeplane/propel/components/avatar";
import { Button } from "@makeplane/propel/components/button";
import { AlertCircleOutline, TickCircleOutline } from "@makeplane/propel/icons";
import { useTranslation } from "@plane/i18n";
import { getFileURL } from "@plane/utils";
// components
import { AuthHeaderBase } from "@/components/auth-screens/header";
import { LogoSpinner } from "@/components/common/logo-spinner";
// hooks
import { useUser } from "@/hooks/store/user";
// wrappers
import { AuthenticationWrapper } from "@/lib/wrappers/authentication-wrapper";
// services
import type { TDeviceAuthorizationAction } from "@/services/device-authorization.service";
import { DeviceAuthorizationService } from "@/services/device-authorization.service";

const deviceAuthorizationService = new DeviceAuthorizationService();

type TOutcome = "connected" | "failed";

function DeviceFrame({ children }: { children: ReactNode }) {
  const { t } = useTranslation();
  return (
    <div className="relative z-10 flex h-screen w-screen flex-col items-center overflow-hidden overflow-y-auto px-8 pt-6 pb-10">
      <AuthHeaderBase pageTitle={t("auth.device.page_title")} />
      <div className="flex w-full flex-grow items-center justify-center py-8">
        <div className="flex w-full max-w-[22.5rem] flex-col gap-6">{children}</div>
      </div>
    </div>
  );
}

function DeviceStatus({ icon, title, description }: { icon: ReactNode; title: string; description: string }) {
  return (
    <div className="flex flex-col items-start gap-4">
      {icon}
      <div className="flex flex-col gap-2">
        <h1 className="text-h4-semibold text-primary">{title}</h1>
        <p className="text-body-md-regular text-tertiary">{description}</p>
      </div>
    </div>
  );
}

// Rendered inside AuthenticationWrapper, so the grant is requested only with a signed-in session.
// A request that is sent before sign-in would get a 401, and the API service would then replace the
// location with a path that has lost the code.
const DeviceConfirm = observer(function DeviceConfirm() {
  // state
  const [outcome, setOutcome] = useState<TOutcome | null>(null);
  const [submitting, setSubmitting] = useState<TDeviceAuthorizationAction | null>(null);
  // router
  const searchParams = useSearchParams();
  const code = searchParams.get("code");
  // hooks
  const { t } = useTranslation();
  const { data: currentUser } = useUser();

  const { data: grant, isLoading } = useSWR(
    code ? `DEVICE_AUTHORIZATION_${code}` : null,
    code ? () => deviceAuthorizationService.getGrant(code) : null,
    { revalidateOnFocus: false, revalidateOnReconnect: false, shouldRetryOnError: false }
  );

  const handleAction = (action: TDeviceAuthorizationAction) => {
    if (!grant || submitting) return;
    setSubmitting(action);
    deviceAuthorizationService
      .confirm(grant.user_code, action)
      .then(() => setOutcome(action === "connect" ? "connected" : "failed"))
      .catch(() => setOutcome("failed"))
      .finally(() => setSubmitting(null));
  };

  const renderContent = () => {
    if (outcome === "connected")
      return (
        <DeviceStatus
          icon={<TickCircleOutline className="size-8 text-success-primary" />}
          title={t("auth.device.connected_title")}
          description={t("auth.device.connected_description")}
        />
      );

    if (isLoading)
      return (
        <div className="flex w-full items-center justify-center">
          <LogoSpinner />
        </div>
      );

    if (outcome === "failed" || !grant || grant.status !== "pending")
      return (
        <DeviceStatus
          icon={<AlertCircleOutline className="size-8 text-danger-primary" />}
          title={t("auth.device.failed_title")}
          description={t("auth.device.failed_description")}
        />
      );

    return (
      <>
        <div className="flex flex-col gap-2">
          <h1 className="text-h4-semibold text-primary">{t("auth.device.title")}</h1>
          <p className="text-body-md-regular text-tertiary">{t("auth.device.description")}</p>
        </div>
        <div className="flex flex-col gap-2 rounded-lg border border-subtle bg-layer-1 px-4 py-3">
          <span className="tracking-wider text-11 font-semibold text-tertiary uppercase">
            {t("auth.device.code_label")}
          </span>
          <span className="font-code text-h3-semibold text-primary" style={{ letterSpacing: "0.12em" }}>
            {grant.user_code}
          </span>
          <span className="text-caption-md-regular text-tertiary">{t("auth.device.code_hint")}</span>
        </div>
        <div className="flex items-center gap-3 rounded-lg border border-subtle bg-layer-2 px-3 py-2.5">
          <Avatar
            src={getFileURL(currentUser?.avatar_url ?? "")}
            alt={currentUser?.display_name ?? ""}
            fallback={currentUser?.display_name?.[0]?.toUpperCase()}
            size="md"
          />
          <span className="flex min-w-0 flex-col">
            <span className="truncate text-body-sm-medium text-primary">{currentUser?.display_name}</span>
            <span className="truncate text-body-xs-regular text-tertiary">{currentUser?.email}</span>
          </span>
        </div>
        <div className="flex flex-col gap-3">
          <Button
            variant="primary"
            size="lg"
            stretch="full"
            label={t("auth.device.connect")}
            loading={submitting === "connect"}
            disabled={submitting !== null}
            onClick={() => handleAction("connect")}
          />
          <Button
            variant="secondary"
            size="lg"
            stretch="full"
            label={t("auth.device.cancel")}
            loading={submitting === "cancel"}
            disabled={submitting !== null}
            onClick={() => handleAction("cancel")}
          />
        </div>
      </>
    );
  };

  return <DeviceFrame>{renderContent()}</DeviceFrame>;
});

function DevicePage() {
  return (
    <AuthenticationWrapper>
      <DeviceConfirm />
    </AuthenticationWrapper>
  );
}

export default DevicePage;
