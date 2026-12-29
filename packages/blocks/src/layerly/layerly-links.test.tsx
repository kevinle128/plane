/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { TLayerlyLink } from "@plane/types";
import { LayerlyLinks } from "./layerly-links";

// Translations load asynchronously in jsdom; echo the key so assertions do not race the load.
vi.mock("@plane/i18n", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

const scene: TLayerlyLink = {
  id: "1",
  url: "https://layerly.example.test/s/k7m2qx",
  name: "Shop screen",
  kind: "scene",
};
const psd: TLayerlyLink = { id: "2", url: "https://layerly.example.test/s/p4n8ra", name: "Shop art", kind: "psd" };

afterEach(() => vi.unstubAllGlobals());

describe("LayerlyLinks", () => {
  it("draws nothing for an empty list", () => {
    const { container } = render(<LayerlyLinks links={[]} />);

    expect(container.innerHTML).toBe("");
  });

  it("shows the number of links, and the name, kind and short address of each", () => {
    render(<LayerlyLinks links={[scene, psd]} />);

    expect(screen.getByText("2")).toBeTruthy();
    expect(screen.getByText("Shop screen")).toBeTruthy();
    expect(screen.getByText("Shop art")).toBeTruthy();
    expect(screen.getByText("layerly.kind_scene")).toBeTruthy();
    expect(screen.getByText("layerly.kind_psd")).toBeTruthy();
    expect(screen.getByText("/s/k7m2qx")).toBeTruthy();
    expect(screen.getByText("/s/p4n8ra")).toBeTruthy();
  });

  it("copies the full address", () => {
    const writeText = vi.fn(() => Promise.resolve());
    vi.stubGlobal("navigator", { clipboard: { writeText } });
    render(<LayerlyLinks links={[scene]} />);

    fireEvent.click(screen.getByRole("button", { name: "layerly.copy" }));

    expect(writeText).toHaveBeenCalledWith("https://layerly.example.test/s/k7m2qx");
  });

  it("opens the full address in a new tab that cannot reach this page", () => {
    render(<LayerlyLinks links={[scene]} />);

    const open = screen.getByRole("link", { name: "layerly.open" });

    expect(open.getAttribute("href")).toBe("https://layerly.example.test/s/k7m2qx");
    expect(open.getAttribute("target")).toBe("_blank");
    expect(open.getAttribute("rel")).toBe("noopener noreferrer");
  });

  it("cuts a long name on one line and keeps the buttons", () => {
    const name = "A very long name of a scene ".repeat(9);
    render(<LayerlyLinks links={[{ ...scene, name }]} />);

    expect(screen.getByTitle(name.trim(), { exact: false }).className).toContain("truncate");
    expect(screen.getByRole("button", { name: "layerly.copy" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "layerly.open" })).toBeTruthy();
  });
});
