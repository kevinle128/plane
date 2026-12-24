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

  it.each([
    ["notes.txt", "Xin chào", "text/plain"],
    ["README.md", "# Title", ""],
    ["values.yaml", "a: 1", "application/x-yaml"],
    ["long.log", "a" + "ế".repeat(3000), ""],
  ])("names %s plain text when it has no signature", async (name, content, browserType) => {
    const file = new File([content], name, { type: browserType });
    await expect(getFileMetaDataForUpload(file)).resolves.toMatchObject({ name, type: "text/plain" });
  });

  it.each([
    ["binary data", [0x01, 0x00, 0x02, 0x03]],
    ["bytes that are not UTF-8", [0x61, 0xff, 0xfe, 0x62]],
    ["text that ends in a broken character", [0x61, 0x62, 0x63, 0xe2]],
    ["an empty file", []],
  ])("gives no type for %s", async (_case, bytes) => {
    const file = new File([Uint8Array.from(bytes)], "data.bin", { type: "" });
    await expect(getFileMetaDataForUpload(file)).resolves.toMatchObject({ type: "" });
  });

  it("accepts a .txt file in an older encoding", async () => {
    const file = new File([Uint8Array.from([0x43, 0xe0, 0xec, 0x20, 0xf0])], "ghi-chu.txt", { type: "text/plain" });
    await expect(getFileMetaDataForUpload(file)).resolves.toMatchObject({ type: "text/plain" });
  });
});
