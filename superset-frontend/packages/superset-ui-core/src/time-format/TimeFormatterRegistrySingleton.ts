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
import { makeSingleton } from '../utils';
import TimeFormatterRegistry from './TimeFormatterRegistry';
import TimeFormatter from './TimeFormatter';
import TimeFormatsForGranularity, {
  TimeRangeEndFormatsForGranularity,
} from './TimeFormatsForGranularity';
import TimeFormats, { LOCAL_PREFIX } from './TimeFormats';
import { TimeGranularity } from './types';
import createTimeRangeFromGranularity from './utils/createTimeRangeFromGranularity';
import TimeRangeFormatter from './TimeRangeFormatter';

const getInstance = makeSingleton(TimeFormatterRegistry);

export default getInstance;

/**
 * Format ranges, optionally shortening same-day ends in the start format's timezone.
 * A `local!` prefix on endFormatId is ignored: the end and the same-day check
 * follow formatId's timezone.
 */
export function getTimeRangeFormatter(formatId?: string, endFormatId?: string) {
  const useLocalTime = formatId?.startsWith(LOCAL_PREFIX);
  const prefix = useLocalTime ? LOCAL_PREFIX : '';
  return new TimeRangeFormatter({
    id: endFormatId
      ? [formatId || 'undefined', 'end', endFormatId].join('/')
      : formatId || 'undefined',
    formatFunc: (range: (Date | number | null | undefined)[]) => {
      const format = getInstance().get(formatId);
      const [start, end] = range.map(value => format(value));
      if (start === end) {
        return start;
      }
      const [startValue, endValue] = range;
      if (endFormatId && startValue != null && endValue != null) {
        const formatDate = getInstance().get(
          `${prefix}${TimeFormats.DATABASE_DATE}`,
        );
        if (formatDate(startValue) === formatDate(endValue)) {
          const formatEnd = getInstance().get(
            `${prefix}${endFormatId.replace(LOCAL_PREFIX, '')}`,
          );
          return [start, formatEnd(endValue)].join(' — ');
        }
      }
      return [start, end].join(' — ');
    },
    useLocalTime,
  });
}

export function formatTimeRange(
  formatId: string | undefined,
  range: (Date | null | undefined)[],
) {
  return getTimeRangeFormatter(formatId)(range);
}

export function getTimeFormatter(
  formatId?: string,
  granularity?: TimeGranularity,
) {
  if (granularity) {
    const formatString = formatId || TimeFormatsForGranularity[granularity];
    const endFormatString = !formatId
      ? TimeRangeEndFormatsForGranularity[granularity]
      : undefined;
    const timeRangeFormatter = getTimeRangeFormatter(
      formatString,
      endFormatString,
    );

    return new TimeFormatter({
      id: [
        formatString,
        granularity,
        ...(endFormatString ? [endFormatString] : []),
      ].join('/'),
      // Buckets are cut in UTC, so their ends are too. `local!` only changes the
      // time zone they are shown in.
      formatFunc: (value: Date) =>
        timeRangeFormatter.format(
          createTimeRangeFromGranularity(value, granularity),
        ),
      useLocalTime: timeRangeFormatter.useLocalTime,
    });
  }

  return getInstance().get(formatId);
}

/**
 * Syntactic sugar for backward compatibility
 * TODO: will be deprecated in a future version
 * @param granularity
 */
export function getTimeFormatterForGranularity(granularity?: TimeGranularity) {
  return getTimeFormatter(undefined, granularity);
}

export function formatTime(
  formatId: string | undefined,
  value: Date | number | null | undefined,
  granularity?: TimeGranularity,
) {
  return getTimeFormatter(formatId, granularity)(value);
}
