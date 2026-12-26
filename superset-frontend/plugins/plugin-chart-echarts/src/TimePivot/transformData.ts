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
import { DTTM_ALIAS } from '@superset-ui/core';

const DAY_MS = 24 * 60 * 60 * 1000;
const WEEKDAYS = ['MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT', 'SUN'];
const FREQ_PATTERN = /^\d*(AS|YS|A|Y|QS|Q|MS|M|W(?:-([A-Z]{3}))?|D|H|T|MIN)$/i;
// calendar frequencies, and whether shifting them has to keep month ends on
// month ends. A and Y are anchored to Dec 31, but a shift by whole years only
// changes the length of February, so their anchor lines up without it.
const CALENDAR_UNITS: Record<string, { alignEnd: boolean }> = {
  AS: { alignEnd: false },
  YS: { alignEnd: false },
  QS: { alignEnd: false },
  MS: { alignEnd: false },
  A: { alignEnd: false },
  Y: { alignEnd: false },
  Q: { alignEnd: true },
  M: { alignEnd: true },
};

/**
 * Rolls a timestamp back to the start of its period the way pandas
 * offset.rollback(normalize=True) does for the offset aliases the
 * frequency control offers (AS/A, QS/Q, MS/M, W and W-XXX, D, H, T/MIN).
 * The multiplier prefix (e.g. 52W-MON) does not change the anchor.
 */
export const rollback = (timestamp: number, freq: string): number => {
  const match = FREQ_PATTERN.exec((freq || 'W-MON').trim());
  const date = new Date(timestamp);
  const midnight = Date.UTC(
    date.getUTCFullYear(),
    date.getUTCMonth(),
    date.getUTCDate(),
  );
  if (!match) {
    return midnight; // freeform rules fall back to day boundaries
  }
  const unit = match[1].toUpperCase();
  if (unit === 'AS' || unit === 'YS') {
    return Date.UTC(date.getUTCFullYear(), 0, 1);
  }
  if (unit === 'A' || unit === 'Y') {
    // most recent Dec 31 at or before the timestamp
    const yearEnd = Date.UTC(date.getUTCFullYear(), 11, 31);
    return midnight >= yearEnd
      ? yearEnd
      : Date.UTC(date.getUTCFullYear() - 1, 11, 31);
  }
  if (unit === 'QS') {
    return Date.UTC(
      date.getUTCFullYear(),
      Math.floor(date.getUTCMonth() / 3) * 3,
      1,
    );
  }
  if (unit === 'Q') {
    // most recent quarter end at or before the timestamp
    const quarterEndMonth = Math.floor(date.getUTCMonth() / 3) * 3 + 3;
    const quarterEnd = Date.UTC(date.getUTCFullYear(), quarterEndMonth, 0);
    return midnight >= quarterEnd
      ? quarterEnd
      : Date.UTC(date.getUTCFullYear(), quarterEndMonth - 3, 0);
  }
  if (unit === 'MS') {
    return Date.UTC(date.getUTCFullYear(), date.getUTCMonth(), 1);
  }
  if (unit === 'M') {
    // most recent month end at or before the timestamp
    const monthEnd = Date.UTC(date.getUTCFullYear(), date.getUTCMonth() + 1, 0);
    return midnight >= monthEnd
      ? monthEnd
      : Date.UTC(date.getUTCFullYear(), date.getUTCMonth(), 0);
  }
  if (unit.startsWith('W')) {
    const anchor = match[2] ? WEEKDAYS.indexOf(match[2].toUpperCase()) : 6; // W defaults to W-SUN
    // JS getUTCDay: 0=SUN..6=SAT; WEEKDAYS index: 0=MON..6=SUN
    const jsAnchor = anchor === 6 ? 0 : anchor + 1;
    const diff = (date.getUTCDay() - jsAnchor + 7) % 7;
    return midnight - diff * DAY_MS;
  }
  if (unit === 'D') {
    return midnight;
  }
  if (unit === 'H') {
    return timestamp - (timestamp % (60 * 60 * 1000));
  }
  return timestamp - (timestamp % (60 * 1000)); // T / MIN
};

const monthIndex = (timestamp: number): number => {
  const date = new Date(timestamp);
  return date.getUTCFullYear() * 12 + date.getUTCMonth();
};

/**
 * Moves a timestamp forward by whole calendar months, keeping its day of
 * the month and time of day, so March 3 lands on March 3 of a later year.
 * Days the target month lacks (Feb 29, the 31st) are squeezed into its
 * last day (or, with alignEnd, its second-to-last day so the source's last
 * day lands on the target's last day), so distinct inputs never collide.
 * The squeeze is scaled to a 31-day month whatever the source's length, so
 * the same day of a 30-day and a 31-day month lands on the same spot.
 * With alignEnd the end of a short month also stretches onto a longer one,
 * keeping month ends on month ends for the end-anchored Q and M frequencies.
 */
export const shiftByMonths = (
  timestamp: number,
  months: number,
  alignEnd = false,
): number => {
  const date = new Date(timestamp);
  const year = date.getUTCFullYear();
  const month = date.getUTCMonth();
  const sourceStart = Date.UTC(year, month, 1);
  const sourceDays = (Date.UTC(year, month + 1, 1) - sourceStart) / DAY_MS;
  const targetStart = Date.UTC(year, month + months, 1);
  const targetDays =
    (Date.UTC(year, month + months + 1, 1) - targetStart) / DAY_MS;
  const offset = timestamp - sourceStart;

  // [fixedEnd, sourceEnd) of the source maps linearly onto
  // [fixedEnd, targetEnd); everything before fixedEnd keeps its offset
  let fixedEnd: number;
  let sourceEnd: number;
  let targetEnd: number;
  if (alignEnd) {
    if (offset >= (sourceDays - 1) * DAY_MS) {
      // the last day maps onto the last day
      return targetStart + (targetDays - sourceDays) * DAY_MS + offset;
    }
    fixedEnd = (Math.min(sourceDays, targetDays) - 2) * DAY_MS;
    sourceEnd = (sourceDays > targetDays ? 30 : sourceDays - 1) * DAY_MS;
    targetEnd = (targetDays - 1) * DAY_MS;
  } else {
    fixedEnd = Math.min(sourceDays, targetDays - 1) * DAY_MS;
    sourceEnd = (sourceDays > targetDays ? 31 : sourceDays) * DAY_MS;
    targetEnd = targetDays * DAY_MS;
  }
  if (offset < fixedEnd) {
    return targetStart + offset;
  }
  const scale = (targetEnd - fixedEnd) / (sourceEnd - fixedEnd);
  // not rounded: neighboring milliseconds would land on the same x
  return targetStart + fixedEnd + (offset - fixedEnd) * scale;
};

/**
 * Returns the function that moves a timestamp from its period onto the
 * latest period's axis. Year, quarter and month frequencies shift by
 * calendar months, since their periods differ in length (leap years,
 * 28 to 31 day months); the rest shift by the periods' millisecond gap.
 */
const periodShifter = (freq: string, maxPeriod: number) => {
  const match = FREQ_PATTERN.exec((freq || 'W-MON').trim());
  const calendar = match ? CALENDAR_UNITS[match[1].toUpperCase()] : undefined;
  if (calendar) {
    const maxMonth = monthIndex(maxPeriod);
    return (timestamp: number, period: number) =>
      shiftByMonths(
        timestamp,
        maxMonth - monthIndex(period),
        calendar.alignEnd,
      );
  }
  return (timestamp: number, period: number) =>
    timestamp + (maxPeriod - period);
};

export interface TimePivotSeries {
  key: string;
  /** this period's own points, sorted by x; a null y is a gap in the data */
  values: { x: number; y: number | null }[];
  rank: number;
  perc: number;
}

/**
 * Ports the legacy NVD3TimePivotViz.get_data reshape: timestamps are
 * bucketed into periods by the freq offset, ranked most-recent-first
 * ("current", "-1", "-2", ...), shifted onto the latest period's time
 * axis, and pivoted into one series per period with rank/perc metadata.
 * Each series keeps only its own points: periods of different lengths
 * land on different x values, and padding every series out to the union
 * of x values with nulls would break the lines apart.
 */
export default function transformData(
  records: Record<string, unknown>[],
  metricLabel: string,
  freq: string,
  periodLimit?: number,
): TimePivotSeries[] {
  const rows = records
    .filter(record => record[DTTM_ALIAS] != null)
    .map(record => {
      const timestamp = record[DTTM_ALIAS] as number;
      return {
        timestamp,
        period: rollback(timestamp, freq),
        value: record[metricLabel] as number | null,
      };
    });
  if (rows.length === 0) {
    return [];
  }

  const periods = Array.from(new Set(rows.map(row => row.period)))
    .sort((a, b) => b - a)
    .slice(
      0,
      // clamp to [1, available periods]; undefined keeps them all
      periodLimit && periodLimit > 0 ? Math.floor(periodLimit) : undefined,
    );
  const [maxPeriod] = periods;
  const rankOf = new Map(periods.map((period, index) => [period, index]));
  const maxRank = periods.length - 1;
  const shift = periodShifter(freq, maxPeriod);

  const seriesOf = (rank: number) => (rank === 0 ? 'current' : `-${rank}`);

  // shift every point onto the latest period's time axis
  const values = new Map<string, Map<number, number | null>>();
  rows.forEach(({ timestamp, period, value }) => {
    if (!rankOf.has(period)) {
      return; // period dropped by the limit
    }
    const series = seriesOf(rankOf.get(period)!);
    if (!values.has(series)) {
      values.set(series, new Map());
    }
    const y = typeof value === 'number' && Number.isNaN(value) ? null : value;
    values.get(series)!.set(shift(timestamp, period), y ?? null);
  });

  // pandas pivot sorts the series labels lexicographically
  const seriesLabels = Array.from(values.keys()).sort();

  const chartData: TimePivotSeries[] = [];
  seriesLabels.forEach(series => {
    const points = Array.from(values.get(series)!, ([x, y]) => ({ x, y })).sort(
      (a, b) => a.x - b.x,
    );
    if (points.every(({ y }) => y == null)) {
      return;
    }
    const rank = series === 'current' ? 0 : Number(series.slice(1));
    chartData.push({
      key: series,
      values: points,
      rank,
      perc: 1 - rank / (maxRank + 1),
    });
  });
  return chartData;
}
