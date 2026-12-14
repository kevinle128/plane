/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { SessionStatusLabel } from "./session-status-label";

// Translations load asynchronously in jsdom; echo the key so assertions do not race the load.
vi.mock("@plane/i18n", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

describe("SessionStatusLabel", () => {
  it("shows an accent label with a turning icon while active", () => {
    const { container } = render(<SessionStatusLabel state="active" />);

    expect(screen.getByText("work_item_timeline.status.active").closest(".text-accent-primary")).toBeTruthy();
    expect(container.querySelector(".animate-spin")).toBeTruthy();
    expect(container.querySelector("svg")).toBeTruthy();
  });

  it("shows the idle label in the warning color without spinning", () => {
    const { container } = render(<SessionStatusLabel state="idle" />);

    expect(screen.getByText("work_item_timeline.status.idle").closest(".text-warning-primary")).toBeTruthy();
    expect(container.querySelector(".animate-spin")).toBeNull();
  });

  it("shows the completed label in the success color", () => {
    render(<SessionStatusLabel state="completed" />);

    expect(screen.getByText("work_item_timeline.status.completed").closest(".text-success-primary")).toBeTruthy();
  });
});
