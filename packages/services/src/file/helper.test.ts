/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { describe, expect, it } from "vitest";
import { getAssetIdFromUrl, getFileMetaDataForUpload } from "./helper";

describe("getAssetIdFromUrl", () => {
  it.each([
    ["https://cdn.plane.so/ws-id/abc-image.png", "abc-image.png"],
    ["https://cdn.plane.so/ws-id/image.png?id=5614&token=xyz", "image.png"],
    ["https://cdn.plane.so/ws-id/10315?size=medium", "10315"],
    ["https://cdn.plane.so/ws-id/thumb.png#frag", "thumb.png"],
    ["https://cdn.plane.so/ws-id/image.png/?id=5614", "image.png"],
    ["asset-uuid", "asset-uuid"],
  ])("extracts asset id from %j", (input, expected) => {
    expect(getAssetIdFromUrl(input)).toBe(expected);
  });
});

// An ISO media file starts with an "ftyp" box whose brand names the format.
const isoMediaFile = (name: string, brand: string) => {
  const box = `\0\0\0\x18ftyp${brand}\0\0\0\0mif1${brand}`;
  return new File([Uint8Array.from(box, (char) => char.charCodeAt(0))], name, { type: "" });
};

describe("getFileMetaDataForUpload", () => {
  it.each([
    ["photo.heic", "heic", "image/heic"],
    ["photo.avif", "avif", "image/avif"],
  ])("detects the type of %s from its content when the browser gives none", async (name, brand, type) => {
    await expect(getFileMetaDataForUpload(isoMediaFile(name, brand))).resolves.toMatchObject({ name, type });
  });
});
