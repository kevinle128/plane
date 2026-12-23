/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { describe, expect, it, vi } from "vitest";
import { ACCEPTED_IMAGE_MIME_TYPES } from "@/constants/config";
import { isFileValid } from "@/helpers/file";

const isAccepted = (type: string) =>
  isFileValid({
    acceptedMimeTypes: ACCEPTED_IMAGE_MIME_TYPES,
    file: new File(["image"], "photo", { type }),
    maxFileSize: 1024,
    onError: vi.fn(),
  });

describe("images accepted by the editor", () => {
  it("accepts AVIF", () => {
    expect(isAccepted("image/avif")).toBe(true);
  });

  it("refuses HEIC, which most browsers cannot show", () => {
    expect(isAccepted("image/heic")).toBe(false);
  });
});
