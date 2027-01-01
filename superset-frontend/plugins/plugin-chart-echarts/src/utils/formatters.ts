/**
 * Licensed to the Apache Software Foundation (ASF) under one
 * or more contributor license agreements.  See the NOTICE file
 * distributed with this work for additional information
 * regarding copyright ownership.  The ASF licenses this file
 * to you under the Apache License, Version 2.0 (the
 * "License"); you may not use this file except in compliance
 * with the License.  You may obtain a copy of the License at
 *
 *   http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing,
 * software distributed under the License is distributed on an
 * "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
 * KIND, either express or implied.  See the License for the
 * specific language governing permissions and limitations
 * under the License.
 */

import {
  CurrencyFormatter,
  ensureIsArray,
  getNumberFormatter,
  getTimeFormatter,
  getTimeFormatterForGranularity,
  isSavedMetric,
  NumberFormats,
  NumberFormatter,
  QueryFormMetric,
  SMART_DATE_DETAILED_ID,
  SMART_DATE_ID,
  SMART_DATE_VERBOSE_ID,
  TimeFormatter,
  TimeGranularity,
  ValueFormatter,
} from '@superset-ui/core';
import { DEFAULT_TITLE_FORM_DATA, TIMESERIES_CONSTANTS } from '../constants';
import { convertInteger } from './convertInteger';

export const getSmartDateDetailedFormatter = () =>
  getTimeFormatter(SMART_DATE_DETAILED_ID);

export const getSmartDateFormatter = (timeGrain?: string) => {
  const baseFormatter = getTimeFormatter(SMART_DATE_ID);

  // If no time grain provided, use the standard smart date formatter
  if (!timeGrain) {
    return baseFormatter;
  }

  // SMART_DATE has no quarter concept, so reuse the core grain formatter
  // (`TimeFormatsForGranularity[QUARTER]` = `%Y Q%q`) instead of collapsing
  // to a month or year.
  if (
    timeGrain === TimeGranularity.QUARTER ||
    timeGrain === TimeGranularity.QUARTER_YEAR
  ) {
    return getTimeFormatterForGranularity(TimeGranularity.QUARTER);
  }

  // Create a wrapper that normalizes dates based on time grain
  return new TimeFormatter({
    id: SMART_DATE_ID,
    label: baseFormatter.label,
    formatFunc: (date: Date) => {
      // Create a normalized date based on time grain to ensure consistent smart formatting
      const normalizedDate = new Date(date);

      // Always remove milliseconds to prevent .XXXms format
      normalizedDate.setMilliseconds(0);

      // For all time grains, normalize using UTC methods to avoid timezone issues
      if (timeGrain === TimeGranularity.YEAR) {
        // Set to January 1st at midnight UTC - smart formatter will show year
        const year = normalizedDate.getUTCFullYear();
        const cleanDate = new Date(Date.UTC(year, 0, 1, 0, 0, 0, 0));
        return baseFormatter(cleanDate);
      } else if (timeGrain === TimeGranularity.MONTH) {
        // Set to first of month at midnight UTC - smart formatter will show month name or year
        const year = normalizedDate.getUTCFullYear();
        const month = normalizedDate.getUTCMonth();
        const cleanDate = new Date(Date.UTC(year, month, 1, 0, 0, 0, 0));
        return baseFormatter(cleanDate);
      } else if (
        timeGrain === TimeGranularity.WEEK ||
        timeGrain === TimeGranularity.WEEK_STARTING_SUNDAY ||
        timeGrain === TimeGranularity.WEEK_STARTING_MONDAY ||
        timeGrain === TimeGranularity.WEEK_ENDING_SATURDAY ||
        timeGrain === TimeGranularity.WEEK_ENDING_SUNDAY
      ) {
        // Set to midnight UTC, keep the day
        const year = normalizedDate.getUTCFullYear();
        const month = normalizedDate.getUTCMonth();
        const day = normalizedDate.getUTCDate();
        const cleanDate = new Date(Date.UTC(year, month, day, 0, 0, 0, 0));
        return baseFormatter(cleanDate);
      } else if (
        timeGrain === TimeGranularity.DAY ||
        timeGrain === TimeGranularity.DATE
      ) {
        // Set to midnight UTC
        const year = normalizedDate.getUTCFullYear();
        const month = normalizedDate.getUTCMonth();
        const day = normalizedDate.getUTCDate();
        const cleanDate = new Date(Date.UTC(year, month, day, 0, 0, 0, 0));
        return baseFormatter(cleanDate);
      } else if (timeGrain === TimeGranularity.HOUR) {
        // Set to top of hour UTC - smart formatter will show hour
        const year = normalizedDate.getUTCFullYear();
        const month = normalizedDate.getUTCMonth();
        const day = normalizedDate.getUTCDate();
        const hour = normalizedDate.getUTCHours();
        const cleanDate = new Date(Date.UTC(year, month, day, hour, 0, 0, 0));
        return baseFormatter(cleanDate);
      } else if (
        timeGrain === TimeGranularity.THIRTY_MINUTES ||
        timeGrain === TimeGranularity.FIFTEEN_MINUTES ||
        timeGrain === TimeGranularity.TEN_MINUTES ||
        timeGrain === TimeGranularity.FIVE_MINUTES ||
        timeGrain === TimeGranularity.MINUTE
      ) {
        // Preserve hour and minute for sub-hour grains
        const year = normalizedDate.getUTCFullYear();
        const month = normalizedDate.getUTCMonth();
        const day = normalizedDate.getUTCDate();
        const hour = normalizedDate.getUTCHours();
        const minute = normalizedDate.getUTCMinutes();
        const cleanDate = new Date(
          Date.UTC(year, month, day, hour, minute, 0, 0),
        );
        return baseFormatter(cleanDate);
      } else if (timeGrain === TimeGranularity.SECOND) {
        // Preserve hour, minute, and second for second-level grain
        const year = normalizedDate.getUTCFullYear();
        const month = normalizedDate.getUTCMonth();
        const day = normalizedDate.getUTCDate();
        const hour = normalizedDate.getUTCHours();
        const minute = normalizedDate.getUTCMinutes();
        const second = normalizedDate.getUTCSeconds();
        const cleanDate = new Date(
          Date.UTC(year, month, day, hour, minute, second, 0),
        );
        return baseFormatter(cleanDate);
      }

      // Use the base formatter on the normalized date
      return baseFormatter(normalizedDate);
    },
  });
};

export const getSmartDateVerboseFormatter = () =>
  getTimeFormatter(SMART_DATE_VERBOSE_ID);

export const getPercentFormatter = (format?: string) =>
  getNumberFormatter(
    !format || format === NumberFormats.SMART_NUMBER
      ? NumberFormats.PERCENT
      : format,
  );

export const getYAxisFormatter = (
  metrics: QueryFormMetric[],
  forcePercentFormatter: boolean,
  customFormatters: Record<string, ValueFormatter>,
  defaultFormatter: ValueFormatter,
  format?: string,
) => {
  if (forcePercentFormatter) {
    return getPercentFormatter(format);
  }
  const metricsArray = ensureIsArray(metrics);
  if (
    metricsArray.every(isSavedMetric) &&
    metricsArray
      .map(metric => customFormatters[metric])
      .every(
        (formatter, _, formatters) =>
          formatter instanceof CurrencyFormatter &&
          (formatter as CurrencyFormatter)?.currency?.symbol ===
            (formatters[0] as CurrencyFormatter)?.currency?.symbol,
      )
  ) {
    return customFormatters[metricsArray[0]];
  }
  return defaultFormatter ?? getNumberFormatter();
};

export function getTooltipTimeFormatter(
  format?: string,
  timeGrain?: TimeGranularity,
): TimeFormatter | StringConstructor {
  // When a time grain is active and the user hasn't pinned an explicit format,
  // honor the grain so tooltips read "Jan 2021", "2021 Q1", "2021", weekly
  // ranges, etc. instead of a fixed timestamp. An explicit custom format is
  // always respected verbatim.
  if (!format || format === SMART_DATE_ID) {
    if (timeGrain) {
      return getTimeFormatter(undefined, timeGrain);
    }
    if (format === SMART_DATE_ID) {
      return getSmartDateVerboseFormatter();
    }
    return String;
  }
  return getTimeFormatter(format);
}

/** Formats a forced boundary with standalone context, preserving explicit formats. */
export function getBoundaryTimeFormatter(
  format?: string,
  timeGrain?: TimeGranularity,
): TimeFormatter | StringConstructor {
  if (!format || format === SMART_DATE_ID) {
    if (
      [
        TimeGranularity.DAY,
        TimeGranularity.DATE,
        TimeGranularity.WEEK,
        TimeGranularity.WEEK_STARTING_SUNDAY,
        TimeGranularity.WEEK_STARTING_MONDAY,
        TimeGranularity.WEEK_ENDING_SATURDAY,
        TimeGranularity.WEEK_ENDING_SUNDAY,
      ].some(grain => grain === timeGrain)
    ) {
      return getTimeFormatter('%a %-d %b %Y');
    }
    if (timeGrain === TimeGranularity.HOUR) {
      return getTimeFormatter('%Y-%m-%d %H:%M');
    }
  }
  return getTooltipTimeFormatter(format, timeGrain);
}

/** Keeps slider handle dates inside the canvas, hiding details only when they cannot fit. */
export function getZoomLabelOptions(
  width: number,
  domain: [number | undefined, number | undefined],
  formatter: TimeFormatter | StringConstructor,
) {
  const labelFormatter = (value: number) => formatter(value);
  const gutter =
    Math.max(
      ...domain.map(value =>
        value === undefined ? 0 : labelFormatter(value).length,
      ),
    ) *
      TIMESERIES_CONSTANTS.xAxisLabelCharWidthPx +
    16;
  const showDetail = width >= gutter * 2 + 80;
  return {
    labelFormatter,
    showDetail,
    ...(showDetail ? { left: gutter, right: gutter } : {}),
  };
}

/** `text` followed by the time zone that its time is in, if there is one. */
export const withTimezone = (text: string, timezone?: string): string =>
  timezone ? `${text} (${timezone})` : text;

/** The title of a time axis, which names the time zone also without a title. */
export function getTimeAxisTitle(
  title: string,
  margin: number,
  timezone?: string,
) {
  if (!timezone) return { title, margin };
  return title
    ? { title: withTimezone(title, timezone), margin }
    : {
        title: timezone,
        margin:
          convertInteger(margin) || DEFAULT_TITLE_FORM_DATA.xAxisTitleMargin,
      };
}

export function getXAxisFormatter(
  format?: string,
  timeGrain?: string,
): TimeFormatter | StringConstructor | undefined {
  if (format === SMART_DATE_ID || !format) {
    return getSmartDateFormatter(timeGrain);
  }
  if (format) {
    return getTimeFormatter(format);
  }
  return String;
}

type XAxisFormatterFn =
  | TimeFormatter
  | NumberFormatter
  | StringConstructor
  | ((value: number | string) => string);

/**
 * Preserve the formatter ID that ECharts uses to cache rendered labels.
 */
function copyFormatterId(
  wrapper: (value: number | string) => string,
  formatter: XAxisFormatterFn | undefined,
): void {
  if (typeof formatter === 'function' && 'id' in formatter) {
    (wrapper as { id?: unknown }).id = (formatter as { id?: unknown }).id;
  }
}

/**
 * Wraps an x-axis time formatter so that consecutive ticks that format to
 * identical text are blanked (e.g. the boundary label forced by
 * showMaxLabel duplicating the last real tick).
 *
 * Use this instead of createSpacedXAxisFormatter when the axis geometry
 * doesn't match the spacing model's horizontal-plot assumptions, e.g. a
 * horizontal orientation chart, where the time axis runs vertically along
 * the side of the chart rather than along the bottom.
 */
export function createDedupXAxisFormatter(
  xAxisFormatter: XAxisFormatterFn | undefined,
): (value: number | string) => string {
  let lastLabel: string | undefined;
  let lastValue: number | undefined;
  const wrapper = (value: number | string) => {
    // ECharts formats the labels in repeated ascending passes. Reset the
    // dedup state when the sequence restarts so a forced boundary label
    // (e.g. the min date) isn't blanked by the previous pass's last label
    // when both format identically (e.g. a May-to-May range).
    if (
      typeof value === 'number' &&
      lastValue !== undefined &&
      value <= lastValue
    ) {
      lastLabel = undefined;
    }
    if (typeof value === 'number') {
      lastValue = value;
    }
    const label =
      typeof xAxisFormatter === 'function'
        ? (xAxisFormatter as Function)(value)
        : String(value);
    if (label === lastLabel) {
      return '';
    }
    lastLabel = label;
    return label;
  };
  copyFormatterId(wrapper, xAxisFormatter);
  return wrapper;
}

export type SpacedXAxisFormatter = ((value: number | string) => string) & {
  getAxisLayout?: () =>
    | {
        domainMin: number;
        domainMax: number;
        plotWidthPx: number;
        minLabelValue?: number;
        maxLabelValue?: number;
      }
    | undefined;
};

/**
 * Wraps an x-axis time formatter so that:
 * - consecutive ticks that format to identical text are blanked (e.g. the
 *   boundary label forced by showMaxLabel duplicating the last real tick).
 * - ticks that would render close enough to visually collide with the
 *   previously shown label are blanked, since disabling ECharts'
 *   `hideOverlap` (required to keep the forced boundary label visible, see
 *   #39899) also disables its native overlap suppression for every other
 *   label on the axis.
 *
 * The visible axis boundary labels are never blanked by the spacing check.
 * Reserve space for their left/right-aligned text before accepting a centered
 * regular tick, using the renderer's live extent when available.
 *
 * `showAllLabels` (the "All" X Axis Label Interval option) skips the spacing
 * check so every tick renders, even ones that would visually collide. The
 * identical-text dedup still applies, since that's not density thinning, it
 * just avoids literally printing the same label twice in a row.
 */
export function createSpacedXAxisFormatter(
  xAxisFormatter: XAxisFormatterFn | undefined,
  domainMin: number | undefined,
  domainMax: number | undefined,
  plotWidthPx: number,
  showAllLabels: boolean = false,
  boundaryFormatter: XAxisFormatterFn | undefined = xAxisFormatter,
): SpacedXAxisFormatter {
  const formatLabel = (value: number | string, isBoundary: boolean) => {
    const formatter = isBoundary ? boundaryFormatter : xAxisFormatter;
    return typeof formatter === 'function'
      ? (formatter as (value: number | string) => string)(value)
      : String(value);
  };
  const { xAxisLabelCharWidthPx, xAxisLabelMinGapPx } = TIMESERIES_CONSTANTS;
  let lastLabel: string | undefined;
  let lastValue: number | undefined;
  let lastShownValue: number | undefined;
  let lastVisibleMin: number | undefined;
  let lastVisibleMax: number | undefined;
  let lastPlotWidth: number | undefined;
  const wrapper: SpacedXAxisFormatter = (value: number | string) => {
    const layout = wrapper.getAxisLayout?.();
    const visibleMin = layout?.domainMin ?? domainMin;
    const visibleMax = layout?.domainMax ?? domainMax;
    const visibleWidth = layout?.plotWidthPx ?? plotWidthPx;
    const minLabelValue = layout?.minLabelValue ?? visibleMin;
    const maxLabelValue = layout?.maxLabelValue ?? visibleMax;
    const minLabelWidth =
      minLabelValue === undefined
        ? 0
        : formatLabel(minLabelValue, true).length * xAxisLabelCharWidthPx;
    const maxLabelWidth =
      maxLabelValue === undefined
        ? 0
        : formatLabel(maxLabelValue, true).length * xAxisLabelCharWidthPx;
    const pixelsPerMs =
      visibleMin !== undefined &&
      visibleMax !== undefined &&
      visibleMax > visibleMin
        ? visibleWidth / (visibleMax - visibleMin)
        : undefined;
    // ECharts formats the labels in repeated ascending passes. Reset the
    // dedup/spacing state when the sequence restarts so a forced boundary
    // label (e.g. the min date) isn't blanked by the previous pass's state
    // when both format identically (e.g. a May-to-May range).
    if (
      visibleMin !== lastVisibleMin ||
      visibleMax !== lastVisibleMax ||
      visibleWidth !== lastPlotWidth ||
      (typeof value === 'number' &&
        lastValue !== undefined &&
        value <= lastValue)
    ) {
      lastLabel = undefined;
      lastShownValue = undefined;
    }
    lastVisibleMin = visibleMin;
    lastVisibleMax = visibleMax;
    lastPlotWidth = visibleWidth;
    if (typeof value === 'number') {
      lastValue = value;
    }
    const isBoundary =
      typeof value === 'number' &&
      (value === minLabelValue || value === maxLabelValue);
    let label = formatLabel(value, isBoundary);
    // Put the last boundary on a second row when both full dates cannot fit.
    if (
      !showAllLabels &&
      isBoundary &&
      value === maxLabelValue &&
      minLabelValue !== maxLabelValue &&
      minLabelValue !== undefined &&
      formatLabel(minLabelValue, true) !== label &&
      visibleWidth > 0 &&
      minLabelWidth + maxLabelWidth + xAxisLabelMinGapPx > visibleWidth
    ) {
      label = `\n${label}`;
    }
    if (label === lastLabel) {
      return '';
    }
    if (
      !showAllLabels &&
      !isBoundary &&
      typeof value === 'number' &&
      pixelsPerMs !== undefined &&
      ((minLabelValue !== undefined &&
        maxLabelValue !== undefined &&
        value >= minLabelValue &&
        value <= maxLabelValue &&
        ((value - minLabelValue) * pixelsPerMs <
          minLabelWidth +
            (label.length * xAxisLabelCharWidthPx) / 2 +
            xAxisLabelMinGapPx ||
          (maxLabelValue - value) * pixelsPerMs <
            maxLabelWidth +
              (label.length * xAxisLabelCharWidthPx) / 2 +
              xAxisLabelMinGapPx)) ||
        (lastShownValue !== undefined &&
          (value - lastShownValue) * pixelsPerMs <
            label.length * xAxisLabelCharWidthPx + xAxisLabelMinGapPx))
    ) {
      return '';
    }
    lastLabel = label;
    if (typeof value === 'number') {
      lastShownValue = value;
    }
    return label;
  };
  // The renderer supplies live axis geometry so zoom and pan share the same spacing.
  wrapper.getAxisLayout = undefined;
  copyFormatterId(wrapper, xAxisFormatter);
  return wrapper;
}

// `new Date('2024-04-06')` parses as UTC, but ECharts' own date parser treats
// zone-less strings as local time — mismatch would offset the pinned tick.
const DATE_ONLY_RE = /^(\d{4})(?:-(\d{1,2})(?:-(\d{1,2}))?)?$/;

function parseTemporalString(value: string): number {
  const dateOnly = DATE_ONLY_RE.exec(value);
  if (dateOnly) {
    const [, year, month, day] = dateOnly;
    return new Date(
      Number(year),
      Number(month || 1) - 1,
      Number(day || 1),
    ).getTime();
  }
  return new Date(value).getTime();
}

/**
 * Coerces a data record's raw x-axis value to epoch milliseconds. A temporal
 * column can carry any of the shapes the query/data pipeline produces for it
 * (a raw epoch number, a `Date` from client-side parsing, or an ISO string
 * straight off the wire) — every caller comparing or bucketing temporal
 * values needs to recognize all three the same way, so this is the single
 * place that does it. Returns `NaN` for a value that isn't temporal at all
 * (nullish, an unparseable string, ...); callers filter with
 * `Number.isFinite`.
 */
export function coerceTemporalMs(value: unknown): number {
  // eslint-disable-next-line no-nested-ternary
  return value instanceof Date
    ? value.getTime()
    : typeof value === 'string'
      ? parseTemporalString(value)
      : Number(value ?? NaN);
}

/**
 * Computes the [min, max] of a temporal x-axis column across one or more
 * data record arrays, for use with createSpacedXAxisFormatter.
 */
export function getXAxisDomain(
  dataRecordArrays: Record<string, unknown>[][],
  xAxisCol: string,
): [number | undefined, number | undefined] {
  let domainMin: number | undefined;
  let domainMax: number | undefined;
  dataRecordArrays.forEach(records => {
    records.forEach(record => {
      const value = coerceTemporalMs(record[xAxisCol]);
      if (Number.isFinite(value)) {
        if (domainMin === undefined || value < domainMin) domainMin = value;
        if (domainMax === undefined || value > domainMax) domainMax = value;
      }
    });
  });
  return [domainMin, domainMax];
}

/** Wraps a time formatter to floor only ticks outside the data extent. */
export function createPaddedExtentFloorFormatter(
  formatter: XAxisFormatterFn | undefined,
  domainMin: number | undefined,
  domainMax: number | undefined,
): (value: number | string) => string {
  const wrapper = (value: number | string) => {
    if (
      typeof value === 'number' &&
      formatter &&
      (value < (domainMin ?? -Infinity) || value > (domainMax ?? Infinity))
    ) {
      return formatter(Math.floor(value / 1000) * 1000);
    }
    return typeof formatter === 'function'
      ? (formatter as Function)(value)
      : String(value);
  };
  copyFormatterId(wrapper, formatter);
  return wrapper;
}
