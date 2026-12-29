/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useState } from "react";
import { Icon } from "@makeplane/propel/components/icon";
import { IconButton } from "@makeplane/propel/components/icon-button";
import { Button, ButtonLabel } from "@makeplane/propel/elements/button";
import { CopyOutline } from "@makeplane/propel/icons";
import { useTranslation } from "@plane/i18n";
import type { TLayerlyLink } from "@plane/types";
import { cn, copyTextToClipboard } from "@plane/utils";
import { LayerlyLogo } from "./layerly-logo";

/** The path of an address, such as `/s/k7m2qx`. An address that the browser cannot read is shown whole. */
function shortForm(url: string) {
  try {
    return new URL(url).pathname;
  } catch {
    return url;
  }
}

function LayerlyLinkRow({ link }: { link: TLayerlyLink }) {
  const { t } = useTranslation();
  const [copied, setCopied] = useState(false);

  const copy = async () => {
    await copyTextToClipboard(link.url);
    setCopied(true);
    setTimeout(() => setCopied(false), 500);
  };

  return (
    <li className="flex h-11 items-center gap-2.5 rounded-lg border border-subtle bg-layer-1 pr-2 pl-3">
      <span className="min-w-0 flex-1 truncate text-body-xs-medium text-primary" title={link.name}>
        {link.name} <span className="text-caption-sm-regular text-tertiary">{t(`layerly.kind_${link.kind}`)}</span>
      </span>
      <span className="truncate font-code text-caption-sm-regular text-tertiary">{shortForm(link.url)}</span>
      <span className={cn("flex shrink-0", copied && "opacity-40")}>
        <IconButton
          variant="ghost"
          size="sm"
          aria-label={t("layerly.copy")}
          icon={<Icon icon={CopyOutline} />}
          onClick={copy}
        />
      </span>
      <Button
        variant="primary"
        size="sm"
        stretch="auto"
        render={
          // oxlint-disable-next-line jsx-a11y/anchor-has-content -- Button puts the label inside the anchor.
          <a href={link.url} target="_blank" rel="noopener noreferrer" />
        }
      >
        <ButtonLabel>{t("layerly.open")}</ButtonLabel>
      </Button>
    </li>
  );
}

/** The scenes and PSD files that Layerly linked to a work item. Draws nothing when there is none. */
export function LayerlyLinks({ links }: { links: TLayerlyLink[] }) {
  if (links.length === 0) return null;

  return (
    <section className="flex flex-col gap-3">
      <div className="flex items-center gap-2 text-body-sm-semibold text-primary">
        <LayerlyLogo />
        <span>Layerly</span>
        <span className="text-caption-sm-regular text-tertiary">{links.length}</span>
      </div>
      <ul className="flex flex-col gap-2">
        {links.map((link) => (
          <LayerlyLinkRow key={link.id} link={link} />
        ))}
      </ul>
    </section>
  );
}
