/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useState } from "react";
import type { ReactNode, RefObject, SyntheticEvent } from "react";
import { Spinner } from "@plane/blocks/spinner";
import { ImageFullScreenModal } from "@plane/editor";
import type { TIssueAttachment } from "@plane/types";
import { cn, getFileURL } from "@plane/utils";
// hooks
import { usePlatformOS } from "@/hooks/use-platform-os";

// Plane makes no smaller copies of an image, so a thumbnail loads the whole file.
const MAX_THUMBNAIL_BYTES = 10 * 1024 * 1024;

const keepInViewer = (event: SyntheticEvent) => event.stopPropagation();

type TArgs = {
  attachment: TIssueAttachment | undefined;
  fileIcon: ReactNode;
  thumbnailClassName: string;
  openerRef?: RefObject<HTMLButtonElement | null>;
};

/**
 * Thumbnail and full screen viewer of an image attachment. The caller shows `icon` in
 * place of its file icon, calls `openImage` on a click, and renders `viewer` outside of
 * the element that takes the click.
 */
export const useAttachmentImagePreview = ({ attachment, fileIcon, thumbnailClassName, openerRef }: TArgs) => {
  // states
  const [isThumbnailBroken, setIsThumbnailBroken] = useState(false);
  const [isLoading, setIsLoading] = useState(false);
  const [size, setSize] = useState<{ width: number; height: number } | null>(null);
  // hooks
  const { isMobile } = usePlatformOS();
  // derived values
  const isImage = !!attachment?.attributes.type?.startsWith("image/");
  const fileURL = getFileURL(attachment?.asset_url ?? "") ?? "";
  const hasThumbnail = isImage && !isThumbnailBroken && (attachment?.attributes.size ?? 0) <= MAX_THUMBNAIL_BYTES;

  // A click on a link, unlike window.open after the image failed to load, is not blocked as a popup.
  const download = () => {
    const link = document.createElement("a");
    link.href = fileURL;
    link.download = "";
    link.click();
  };

  const openImage = () => {
    if (isLoading) return;
    setIsLoading(true);
    // The viewer needs the dimensions; a browser that cannot show the format gives none.
    const probe = new Image();
    probe.addEventListener("load", () => {
      setIsLoading(false);
      if (probe.naturalWidth && probe.naturalHeight) {
        setSize({ width: probe.naturalWidth, height: probe.naturalHeight });
      } else download();
    });
    probe.addEventListener("error", () => {
      setIsLoading(false);
      download();
    });
    probe.src = fileURL;
  };

  let icon = fileIcon;
  if (isLoading) icon = <Spinner height="18px" width="18px" />;
  else if (hasThumbnail)
    icon = (
      <img
        src={fileURL}
        alt=""
        loading="lazy"
        className={cn("rounded-sm object-cover", thumbnailClassName)}
        onError={() => setIsThumbnailBroken(true)}
      />
    );

  // React passes events of the portal to its React parents, such as the upload dropzone
  // of the list, which opens the file picker on a click.
  const viewer = size && (
    <div
      role="presentation"
      className="contents"
      onClick={keepInViewer}
      onMouseDown={keepInViewer}
      onKeyDown={keepInViewer}
      onKeyUp={keepInViewer}
      // A dragged preview would reach the dropzone as a new file.
      onDragStart={(event) => event.preventDefault()}
    >
      <ImageFullScreenModal
        openerRef={openerRef}
        aspectRatio={size.width / size.height}
        downloadSrc={fileURL}
        isFullScreenEnabled
        isTouchDevice={isMobile}
        src={fileURL}
        width={`${size.width}px`}
        toggleFullScreenMode={(isOpen) => {
          if (!isOpen) setSize(null);
        }}
      />
    </div>
  );

  return { isImage, icon, openImage, viewer };
};
