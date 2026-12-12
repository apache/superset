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

/**
 * A client-side port of the pandas `DataFrame.resample(rule).<method>()`
 * call the legacy PartitionViz made (via NVD3TimeSeriesViz.process_data)
 * on every level of the "Advanced Analytics" hierarchy. Timestamps are
 * epoch milliseconds in UTC, as the chart-data API returns them.
 */

const MINUTE = 60 * 1000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

/** methods the legacy viz accepted (ALLOWED_RESAMPLE_METHODS) */
const AGGREGATIONS = [
  'count',
  'first',
  'last',
  'max',
  'mean',
  'median',
  'min',
  'std',
  'sum',
  'var',
] as const;
const FILLS = ['asfreq', 'bfill', 'ffill'] as const;

type Aggregation = (typeof AGGREGATIONS)[number];
type Fill = (typeof FILLS)[number];
export type ResampleMethod = Aggregation | Fill;

/**
 * Bins with a fixed width (pandas "Tick" offsets: seconds to days),
 * anchored at midnight of the first timestamp's day, closed and labelled
 * on the left.
 */
interface TickFrequency {
  kind: 'tick';
  step: number;
}

/**
 * Calendar bins (weeks, months, quarters, years). `begin` frequencies
 * (MS, QS, YS) are closed and labelled on the left; `end` frequencies (W,
 * ME, QE, YE) are closed and labelled on the right, with whole days
 * belonging to the period they end in.
 */
interface CalendarFrequency {
  kind: 'calendar';
  unit: 'week' | 'month';
  /** months per anchor (1, 3 or 12); unused for weeks */
  months: number;
  anchor: 'begin' | 'end';
  n: number;
}

type Frequency = TickFrequency | CalendarFrequency;

const TICK_UNITS: Record<string, number> = {
  s: 1000,
  S: 1000,
  min: MINUTE,
  T: MINUTE,
  h: HOUR,
  H: HOUR,
  D: DAY,
};

// legacy pandas aliases (T, H, M, A, AS, Q) are kept so saved charts and
// the control's own choices keep working
const CALENDAR_UNITS: Record<string, Omit<CalendarFrequency, 'kind' | 'n'>> = {
  W: { unit: 'week', months: 0, anchor: 'end' },
  M: { unit: 'month', months: 1, anchor: 'end' },
  ME: { unit: 'month', months: 1, anchor: 'end' },
  MS: { unit: 'month', months: 1, anchor: 'begin' },
  Q: { unit: 'month', months: 3, anchor: 'end' },
  QE: { unit: 'month', months: 3, anchor: 'end' },
  QS: { unit: 'month', months: 3, anchor: 'begin' },
  A: { unit: 'month', months: 12, anchor: 'end' },
  Y: { unit: 'month', months: 12, anchor: 'end' },
  YE: { unit: 'month', months: 12, anchor: 'end' },
  AS: { unit: 'month', months: 12, anchor: 'begin' },
  YS: { unit: 'month', months: 12, anchor: 'begin' },
};

export function parseResampleRule(rule: string): Frequency {
  const match = /^\s*(\d*)\s*([A-Za-z]+)\s*$/.exec(rule);
  const n = match && match[1] ? parseInt(match[1], 10) : 1;
  const unit = match?.[2];
  if (!unit || n < 1) {
    throw new Error(`Unsupported resample rule: ${rule}`);
  }
  if (unit in TICK_UNITS) {
    return { kind: 'tick', step: n * TICK_UNITS[unit] };
  }
  if (unit in CALENDAR_UNITS) {
    return { kind: 'calendar', n, ...CALENDAR_UNITS[unit] };
  }
  throw new Error(`Unsupported resample rule: ${rule}`);
}

export function isResampleMethod(method: string): method is ResampleMethod {
  return (
    (AGGREGATIONS as readonly string[]).includes(method) ||
    (FILLS as readonly string[]).includes(method)
  );
}

const startOfDay = (time: number) => Math.floor(time / DAY) * DAY;

/**
 * Mirrors the backend's `MAX_RESAMPLE_ROWS`
 * (superset/utils/pandas_postprocessing/resample.py): a rule that would
 * produce more bins than this is rejected instead of building them all.
 */
export const MAX_RESAMPLE_BINS = 1_000_000;

/** bin labels `0 .. count - 1`, after checking the count against the cap */
function buildLabels(
  count: number,
  label: (index: number) => number,
): number[] {
  if (count > MAX_RESAMPLE_BINS) {
    throw new Error(
      `Resample rule would project ${count} rows, exceeding the limit of ${MAX_RESAMPLE_BINS} rows`,
    );
  }
  return Array.from({ length: count }, (_, index) => label(index));
}

/**
 * Midnight UTC of a calendar date, with month/day overflow handled like
 * Date.UTC. Unlike Date.UTC, years 0-99 stay literal instead of mapping
 * to 1900-1999.
 */
function utcMidnight(year: number, month: number, day: number): number {
  const date = new Date(0);
  date.setUTCFullYear(year, month, day);
  return date.getTime();
}

/**
 * Calendar anchors are numbered: anchor `k` is the k-th week ending on a
 * Sunday, or the k-th month / quarter / year counted from year 0.
 */
function anchorTime(freq: CalendarFrequency, k: number): number {
  if (freq.unit === 'week') {
    // 1970-01-04 was a Sunday
    return (3 + 7 * k) * DAY;
  }
  const month = k * freq.months;
  const year = Math.floor(month / 12);
  const monthOfYear = month - year * 12;
  if (freq.anchor === 'begin') {
    return utcMidnight(year, monthOfYear, 1);
  }
  // last day of the period's final month
  return utcMidnight(year, monthOfYear + freq.months, 0);
}

/** index of the period (week / month / quarter / year) containing `time` */
function periodIndex(freq: CalendarFrequency, time: number): number {
  if (freq.unit === 'week') {
    // the week ending on Sunday anchor k covers days 3 + 7k - 6 .. 3 + 7k
    return Math.ceil((Math.floor(time / DAY) - 3) / 7);
  }
  const date = new Date(time);
  const month = date.getUTCFullYear() * 12 + date.getUTCMonth();
  return Math.floor(month / freq.months);
}

interface ResamplePlan {
  /** bin labels, ascending */
  labels: number[];
  /** bin index for a source timestamp */
  binOf: (time: number) => number;
}

/**
 * Bin labels and assignment the way pandas derives them: bins run from
 * the one holding the first timestamp to the one holding the last, and
 * empty bins in between are kept.
 */
function planBins(freq: Frequency, first: number, last: number): ResamplePlan {
  if (freq.kind === 'tick') {
    const origin = startOfDay(first);
    const start = origin + Math.floor((first - origin) / freq.step) * freq.step;
    const binOf = (time: number) => Math.floor((time - start) / freq.step);
    const labels = buildLabels(
      binOf(last) + 1,
      index => start + index * freq.step,
    );
    return { labels, binOf };
  }
  const { n } = freq;
  if (freq.anchor === 'begin') {
    const firstIndex = periodIndex(freq, first);
    const binOf = (time: number) =>
      Math.floor((periodIndex(freq, time) - firstIndex) / n);
    const labels = buildLabels(binOf(last) + 1, index =>
      anchorTime(freq, firstIndex + index * n),
    );
    return { labels, binOf };
  }
  // closed on the right: the first edge sits n anchors before the anchor
  // ending the first timestamp's period, and labels are right edges
  const firstEdge = periodIndex(freq, first) - n;
  const binOf = (time: number) =>
    Math.ceil((periodIndex(freq, time) - firstEdge) / n) - 1;
  const labels = buildLabels(binOf(last) + 1, index =>
    anchorTime(freq, firstEdge + (index + 1) * n),
  );
  return { labels, binOf };
}

function aggregateBin(values: number[], method: Aggregation): number | null {
  const count = values.length;
  if (method === 'count') return count;
  if (method === 'sum') return values.reduce((acc, v) => acc + v, 0);
  if (count === 0) return null;
  if (method === 'first') return values[0];
  if (method === 'last') return values[count - 1];
  if (method === 'min') return Math.min(...values);
  if (method === 'max') return Math.max(...values);
  const mean = values.reduce((acc, v) => acc + v, 0) / count;
  if (method === 'mean') return mean;
  if (method === 'median') {
    const sorted = [...values].sort((a, b) => a - b);
    const middle = Math.floor(count / 2);
    return count % 2
      ? sorted[middle]
      : (sorted[middle - 1] + sorted[middle]) / 2;
  }
  // std / var use the sample (ddof=1) estimator like pandas
  if (count < 2) return null;
  const variance =
    values.reduce((acc, v) => acc + (v - mean) ** 2, 0) / (count - 1);
  return method === 'var' ? variance : Math.sqrt(variance);
}

export interface Resampler {
  labels: number[];
  apply: (values: (number | null)[]) => (number | null)[];
}

/**
 * Builds a resampler for a shared, ascending time axis. Every series of a
 * level shares that axis, so the bins are computed once and applied to
 * each series' values.
 */
export function buildResampler(
  times: number[],
  rule: string,
  method: string,
): Resampler {
  if (!isResampleMethod(method)) {
    throw new Error(`Resample method '${method}' is not supported.`);
  }
  const freq = parseResampleRule(rule);
  if (times.length === 0) {
    return { labels: [], apply: () => [] };
  }
  const { labels, binOf } = planBins(freq, times[0], times[times.length - 1]);

  if (method === 'asfreq' || method === 'ffill' || method === 'bfill') {
    // pandas reindexes the source onto the bin labels: exact matches for
    // asfreq, the last value at or before the label for ffill, the first
    // value at or after it for bfill
    const apply = (values: (number | null)[]) => {
      let cursor = 0;
      return labels.map(label => {
        while (cursor < times.length && times[cursor] < label) cursor += 1;
        if (cursor < times.length && times[cursor] === label) {
          return values[cursor];
        }
        if (method === 'ffill') return cursor > 0 ? values[cursor - 1] : null;
        if (method === 'bfill')
          return cursor < times.length ? values[cursor] : null;
        return null;
      });
    };
    return { labels, apply };
  }

  const bins = times.map(binOf);
  const apply = (values: (number | null)[]) => {
    const grouped: number[][] = labels.map(() => []);
    values.forEach((value, index) => {
      if (value != null && !Number.isNaN(value)) {
        grouped[bins[index]].push(value);
      }
    });
    return grouped.map(group => aggregateBin(group, method));
  };
  return { labels, apply };
}
