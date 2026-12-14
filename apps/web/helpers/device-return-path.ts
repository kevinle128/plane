/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

export const DEVICE_PATH = "/device";

const DEVICE_CODE_PATTERN = /^[A-Za-z]{4}-?[A-Za-z]{4}$/;
const DEVICE_NEXT_PATH_PATTERN = /^\/device(?:\?code=([A-Za-z-]+))?$/;

/** Returns the code as ABCD-EFGH, or null when it is not shaped like a device code. */
export const normalizeDeviceCode = (code: string | null | undefined): string | null => {
  if (!code || !DEVICE_CODE_PATTERN.test(code)) return null;
  const letters = code.replace("-", "").toUpperCase();
  return `${letters.slice(0, 4)}-${letters.slice(4)}`;
};

/**
 * The path to come back to after sign-in for /device: the code is rebuilt from a
 * validated value, never copied from the raw query. Without a valid code it is /device.
 */
export const getDeviceReturnPath = (code: string | null | undefined): string => {
  const normalized = normalizeDeviceCode(code);
  return normalized ? `${DEVICE_PATH}?code=${normalized}` : DEVICE_PATH;
};

/**
 * Validates a next_path value that points at the device page. Returns the rebuilt
 * path, or null for any other value (including off-site targets).
 */
export const getSafeDeviceNextPath = (nextPath: string | null | undefined): string | null => {
  if (!nextPath) return null;
  const match = DEVICE_NEXT_PATH_PATTERN.exec(nextPath);
  if (!match) return null;
  return getDeviceReturnPath(match[1]);
};
