/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { Effect } from "effect";
import sharp from "sharp";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { PdfExportService } from "@/services/pdf-export/pdf-export.service";
import type { getPageService } from "@/services/page/handler";

// The real handler loads the server settings, which processImages does not need.
vi.mock("@/services/page/handler", () => ({ getPageService: vi.fn() }));

const LIMIT = 20 * 1024 * 1024;
const CHUNK = 1024 * 1024;

let png: Buffer;

beforeAll(async () => {
  png = await sharp({ create: { width: 4, height: 4, channels: 3, background: "#f00" } })
    .png()
    .toBuffer();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

/** A valid PNG followed by zeros, so that only its size can be a reason to leave it out. */
const pngOfSize = (size: number) => Buffer.concat([png, Buffer.alloc(size - png.length)]);

const serveImage = (bytes: Buffer, contentLength?: number) => {
  const onCancel = vi.fn();
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => {
      let offset = 0;
      const body = new ReadableStream<Uint8Array>(
        {
          pull(controller) {
            if (offset >= bytes.length) {
              controller.close();
              return;
            }
            controller.enqueue(new Uint8Array(bytes.subarray(offset, offset + CHUNK)));
            offset += CHUNK;
          },
          cancel: onCancel,
        },
        // Read on demand only, so that the stream is still open when the reader gives up.
        { highWaterMark: 0 }
      );
      const headers: Record<string, string> =
        contentLength === undefined ? {} : { "content-length": String(contentLength) };
      return new Response(body, { headers });
    })
  );
  return onCancel;
};

const exportedImages = () => {
  const pageService = {
    resolveImageAssetUrl: async () => "http://storage.test/asset",
  } as unknown as ReturnType<typeof getPageService>;

  return Effect.runPromise(
    Effect.gen(function* () {
      const service = yield* PdfExportService;
      return yield* service.processImages(pageService, "workspace", "project", ["asset"], "request");
    }).pipe(Effect.provide(PdfExportService.Default))
  );
};

describe("PDF export image size limit", () => {
  it("embeds a small image", async () => {
    serveImage(png, png.length);

    await expect(exportedImages()).resolves.toHaveProperty("asset");
  });

  it("embeds an image of exactly 20 MiB", async () => {
    serveImage(pngOfSize(LIMIT), LIMIT);

    await expect(exportedImages()).resolves.toHaveProperty("asset");
  });

  it.each([
    ["announces more than the limit", () => png, LIMIT + 1],
    ["has no Content-Length and is larger than the limit", () => pngOfSize(LIMIT + 1), undefined],
    ["announces a small size and is larger than the limit", () => pngOfSize(LIMIT + 1), 100],
  ])("leaves out an image that %s, and stops the download", async (_case, bytes, contentLength) => {
    const onCancel = serveImage(bytes(), contentLength);

    await expect(exportedImages()).resolves.toEqual({});
    expect(onCancel).toHaveBeenCalled();
  });
});
