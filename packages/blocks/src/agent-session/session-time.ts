/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

const pad = (value: number) => String(value).padStart(2, "0");

const isSameDay = (a: Date, b: Date) =>
  a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();

const clockTime = (date: Date) => `${pad(date.getHours())}:${pad(date.getMinutes())}`;

const shortDate = (date: Date, locale?: string) => date.toLocaleDateString(locale, { month: "short", day: "numeric" });

type TRangeOptions = {
  /** Text for an open end, for example "now". */
  nowLabel: string;
  /** BCP 47 locale of the short date shown when the two ends fall on different days. */
  locale?: string;
};

/**
 * Time range of a session in the viewer's time zone: `09:12 – 09:58`, or `14:02 – now` while it has no end.
 * When the two ends fall on different days, each end shows its short date before the time.
 */
export function formatSessionRange(
  startedAt: string | Date,
  endedAt: string | Date | null | undefined,
  now: Date,
  options: TRangeOptions
): string {
  const start = new Date(startedAt);
  const end = endedAt ? new Date(endedAt) : null;
  const last = end ?? now;
  const withDate = !isSameDay(start, last);
  const startText = withDate ? `${shortDate(start, options.locale)} ${clockTime(start)}` : clockTime(start);
  const endText = end
    ? withDate
      ? `${shortDate(end, options.locale)} ${clockTime(end)}`
      : clockTime(end)
    : options.nowLabel;
  return `${startText} – ${endText}`;
}

/** Duration of a session from start to end, or to `now` while it has no end: `46m`, `1h 5m`, `0m`. Never negative. */
export function formatSessionDuration(
  startedAt: string | Date,
  endedAt: string | Date | null | undefined,
  now: Date
): string {
  const start = new Date(startedAt).getTime();
  const end = (endedAt ? new Date(endedAt) : now).getTime();
  const totalMinutes =
    Number.isFinite(start) && Number.isFinite(end) ? Math.max(0, Math.floor((end - start) / 60000)) : 0;
  const hours = Math.floor(totalMinutes / 60);
  const minutes = totalMinutes % 60;
  return hours > 0 ? `${hours}h ${minutes}m` : `${minutes}m`;
}
