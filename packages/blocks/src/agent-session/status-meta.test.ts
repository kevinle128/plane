/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { describe, expect, it } from "vitest";
import type { TWorkItemSessionState } from "@plane/types";
import { getSessionStatusMeta } from "./status-meta";

const STATES: TWorkItemSessionState[] = ["active", "idle", "completed"];

describe("getSessionStatusMeta", () => {
  it("gives each state an icon, a label key and a semantic text token", () => {
    for (const state of STATES) {
      const meta = getSessionStatusMeta(state);
      expect(meta.icon).toBeTruthy();
      expect(meta.labelKey).toBe(`work_item_timeline.status.${state}`);
      expect(meta.textClass).toMatch(/^text-(accent-primary|warning-primary|success-primary)$/);
    }
  });

  it("never tells two states apart by color alone", () => {
    expect(new Set(STATES.map((state) => getSessionStatusMeta(state).icon)).size).toBe(STATES.length);
    expect(new Set(STATES.map((state) => getSessionStatusMeta(state).labelKey)).size).toBe(STATES.length);
  });

  it("uses the warning color and a pause icon for idle, and spins only while active", () => {
    expect(getSessionStatusMeta("idle")).toMatchObject({ textClass: "text-warning-primary", spin: false });
    expect(getSessionStatusMeta("active")).toMatchObject({ textClass: "text-accent-primary", spin: true });
    expect(getSessionStatusMeta("completed")).toMatchObject({ textClass: "text-success-primary", spin: false });
  });

  it("shows a failed OCR step in the danger color with its own icon and label", () => {
    const failed = getSessionStatusMeta("failed");

    expect(failed).toMatchObject({
      labelKey: "work_item_timeline.status.failed",
      textClass: "text-danger-primary",
      spin: false,
    });
    expect(STATES.map((state) => getSessionStatusMeta(state).icon)).not.toContain(failed.icon);
  });
});
