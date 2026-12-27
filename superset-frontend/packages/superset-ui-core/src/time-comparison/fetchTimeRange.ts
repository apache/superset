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
import rison from 'rison';
import { isEmpty } from 'lodash-es';
import {
  SupersetClient,
  getClientErrorObject,
  ensureIsArray,
  getTimeFormatter,
  type RequestConfig,
} from '@superset-ui/core';
import { extendedDayjs } from '@superset-ui/core/utils/dates';

export const SEPARATOR = ' : ';

export const buildTimeRangeString = (since: string, until: string): string =>
  `${since}${SEPARATOR}${until}`;

/**
 * The UTC offsets, such as `-05:00`, of bounds in the hour a clock repeats when
 * it goes back. The bounds are wall times, so without the offset the two passes
 * of that hour read the same.
 */
export type TimeRangeOffsets = {
  sinceOffset?: string;
  untilOffset?: string;
};

const formatDateEndpoint = (
  dttm: string,
  isStart?: boolean,
  dateFormat?: string,
  offset?: string,
): string => {
  if (!dttm) return isStart ? '-∞' : '∞';
  const suffix = offset ? ` (UTC${offset})` : '';
  if (dateFormat) {
    const parsedDttm = extendedDayjs.utc(dttm);
    if (parsedDttm.isValid()) {
      return `${getTimeFormatter(dateFormat)(parsedDttm.toDate())}${suffix}`;
    }
  }
  return `${dttm.replace('T00:00:00', '')}${suffix}`;
};

export const formatTimeRange = (
  timeRange: string,
  columnPlaceholder = 'col',
  dateFormat?: string,
  { sinceOffset, untilOffset }: TimeRangeOffsets = {},
) => {
  const splitDateRange = timeRange.split(SEPARATOR);
  if (splitDateRange.length === 1) return timeRange;
  return `${formatDateEndpoint(
    splitDateRange[0],
    true,
    dateFormat,
    sinceOffset,
  )} ≤ ${columnPlaceholder} < ${formatDateEndpoint(
    splitDateRange[1],
    false,
    dateFormat,
    untilOffset,
  )}`;
};

export const formatTimeRangeComparison = (
  initialTimeRange: string,
  shiftedTimeRange: string,
  columnPlaceholder = 'col',
  initialOffsets: TimeRangeOffsets = {},
  shiftedOffsets: TimeRangeOffsets = {},
) => {
  const splitInitialDateRange = initialTimeRange.split(SEPARATOR);
  const splitShiftedDateRange = shiftedTimeRange.split(SEPARATOR);
  return `${columnPlaceholder}: ${formatDateEndpoint(
    splitInitialDateRange[0],
    true,
    undefined,
    initialOffsets.sinceOffset,
  )} to ${formatDateEndpoint(
    splitInitialDateRange[1],
    false,
    undefined,
    initialOffsets.untilOffset,
  )} vs
  ${formatDateEndpoint(
    splitShiftedDateRange[0],
    true,
    undefined,
    shiftedOffsets.sinceOffset,
  )} to ${formatDateEndpoint(
    splitShiftedDateRange[1],
    false,
    undefined,
    shiftedOffsets.untilOffset,
  )}`;
};

/** One range as `/api/v1/time_range/` answers it. */
type EvaluatedTimeRange = {
  since?: string;
  until?: string;
  since_offset?: string;
  until_offset?: string;
};

const evaluatedOffsets = (range?: EvaluatedTimeRange): TimeRangeOffsets => ({
  sinceOffset: range?.since_offset,
  untilOffset: range?.until_offset,
});

export type TimeRangeDatasource = {
  id: number;
  type: string;
};

export const parseTimeRangeDatasource = (
  value: unknown,
): TimeRangeDatasource | undefined => {
  if (typeof value === 'string' && value.includes('__')) {
    const [rawId, type] = value.split('__');
    const id = Number(rawId);
    return Number.isFinite(id) && type ? { id, type } : undefined;
  }
  if (value && typeof value === 'object' && 'id' in value && 'type' in value) {
    const id = Number((value as { id: unknown }).id);
    const type = String((value as { type: unknown }).type);
    return Number.isFinite(id) && type ? { id, type } : undefined;
  }
  return undefined;
};

const timeRangeEndpoint = (
  query: string,
  datasource?: TimeRangeDatasource,
): string => {
  let endpoint = `/api/v1/time_range/?q=${query}`;
  if (datasource) {
    endpoint += `&datasource_id=${datasource.id}&datasource_type=${encodeURIComponent(
      datasource.type,
    )}`;
  }
  return endpoint;
};

export type ResolvedTimeRange = {
  since: string | null;
  until: string | null;
} & TimeRangeOffsets;

/**
 * True when a resolved start and end are the same instant, which matches no
 * rows. The API returns ISO strings, so comparing them directly keeps
 * sub-millisecond precision; an empty string means an open endpoint. The same
 * wall time on both passes of a repeated hour is an hour apart, not empty.
 */
export const isEmptyResolvedTimeRange = ({
  since,
  until,
  sinceOffset,
  untilOffset,
}: Partial<ResolvedTimeRange>): boolean =>
  Boolean(since && until) && since === until && sinceOffset === untilOffset;

const hasEmptyTimeRange = (ranges: EvaluatedTimeRange[]): boolean =>
  ranges.some(range =>
    isEmptyResolvedTimeRange({
      since: range.since,
      until: range.until,
      ...evaluatedOffsets(range),
    }),
  );

export const fetchTimeRange = async (
  timeRange: string,
  columnPlaceholder = 'col',
  shifts?: string[],
  dateFormat?: string,
  datasource?: TimeRangeDatasource,
) => {
  let query;
  let endpoint;
  if (!isEmpty(shifts)) {
    const timeRanges = ensureIsArray(shifts).map(shift => ({
      timeRange,
      shift,
    }));
    query = rison.encode_uri([{ timeRange }, ...timeRanges]);
    endpoint = timeRangeEndpoint(query, datasource);
  } else {
    query = rison.encode_uri(timeRange);
    endpoint = timeRangeEndpoint(query, datasource);
  }
  try {
    const response = await SupersetClient.get({ endpoint });
    const toRangeString = (range?: EvaluatedTimeRange) =>
      buildTimeRangeString(range?.since || '', range?.until || '');
    if (isEmpty(shifts)) {
      const range: EvaluatedTimeRange | undefined = response?.json?.result[0];
      return {
        value: formatTimeRange(
          toRangeString(range),
          columnPlaceholder,
          dateFormat,
          evaluatedOffsets(range),
        ),
        isEmpty: hasEmptyTimeRange(range ? [range] : []),
      };
    }
    const ranges = response?.json?.result;
    const [initialRange, ...shiftedRanges] = ranges;
    return {
      value: shiftedRanges.map((shiftedRange: EvaluatedTimeRange) =>
        formatTimeRangeComparison(
          toRangeString(initialRange),
          toRangeString(shiftedRange),
          columnPlaceholder,
          evaluatedOffsets(initialRange),
          evaluatedOffsets(shiftedRange),
        ),
      ),
      isEmpty: hasEmptyTimeRange(ranges),
    };
  } catch (caught) {
    // Forward-compat: TS 6.0 types caught values as `unknown`; cast to the
    // shape getClientErrorObject accepts and narrow for statusText access.
    const response = caught as Parameters<typeof getClientErrorObject>[0];
    const clientError = await getClientErrorObject(response);
    return {
      error:
        clientError.message ||
        clientError.error ||
        (response as { statusText?: string }).statusText,
    };
  }
};

export type TimeRangeRequestOptions = Pick<
  RequestConfig,
  'timeout' | 'fetchRetryOptions'
>;

export const formatResolvedTimeRange = (
  { since, until, sinceOffset, untilOffset }: ResolvedTimeRange,
  dateFormat?: string,
): string =>
  formatTimeRange(
    buildTimeRangeString(since ?? '', until ?? ''),
    'col',
    dateFormat,
    { sinceOffset, untilOffset },
  );
