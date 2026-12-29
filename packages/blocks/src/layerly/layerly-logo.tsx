/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

/** The mark of Layerly. Its colors are those of the product, so they do not follow the theme. */
export function LayerlyLogo({ className = "size-[18px]" }: { className?: string }) {
  return (
    <svg viewBox="0 0 32 32" className={className} aria-hidden="true">
      <rect width="32" height="32" rx="8" fill="#0d6cc4" />
      <rect x="7" y="7" width="12" height="12" rx="3" fill="#fff" />
      <circle cx="20" cy="20" r="6" fill="#8cc4ff" />
    </svg>
  );
}
