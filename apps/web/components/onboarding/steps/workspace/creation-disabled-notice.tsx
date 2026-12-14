/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

// Shown to a user who has no workspace to join while the instance admin has turned workspace creation off.
export function WorkspaceCreationDisabledNotice() {
  return (
    <span className="text-center text-body-sm-regular text-tertiary">
      You don&apos;t seem to have any invites to a workspace and your instance admin has restricted creation of new
      workspaces. Please ask a workspace owner or admin to invite you to a workspace first and come back to this screen
      to join.
    </span>
  );
}
