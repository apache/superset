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
  NO_TIME_RANGE,
  JsonObject,
  customTimeRangeDecode,
} from '@superset-ui/core';
import {
  Dataset,
  getDatasetDefaultTimeFilter,
} from '@superset-ui/chart-controls';
import { useSelector } from 'react-redux';
import { t } from '@apache-superset/core/translation';
import { extendedDayjs } from '@superset-ui/core/utils/dates';
import {
  COMMON_RANGE_VALUES_SET,
  CALENDAR_RANGE_VALUES_SET,
  CURRENT_RANGE_VALUES_SET,
} from '.';
import { FrameType } from '../types';

export const guessFrame = (
  timeRange: string,
  customPresets: string[] = [],
): FrameType => {
  if (
    COMMON_RANGE_VALUES_SET.has(timeRange) ||
    customPresets?.includes(timeRange)
  ) {
    return 'Common';
  }
  if (CALENDAR_RANGE_VALUES_SET.has(timeRange)) {
    return 'Calendar';
  }
  if (CURRENT_RANGE_VALUES_SET.has(timeRange)) {
    return 'Current';
  }
  if (timeRange === NO_TIME_RANGE) {
    return 'No filter';
  }
  if (customTimeRangeDecode(timeRange).matchedFlag) {
    return 'Custom';
  }
  return 'Advanced';
};

export function useDefaultTimeFilter(dataset?: Pick<Dataset, 'extra'>) {
  const instanceDefault = useSelector(
    (state: JsonObject) => state?.common?.conf?.DEFAULT_TIME_FILTER,
  );
  return (
    getDatasetDefaultTimeFilter(dataset) || instanceDefault || NO_TIME_RANGE
  );
}

const DATE = 'MMM D, YYYY';

const plainEndpoint = (endpoint: string, end = false): string | null => {
  if (endpoint === '-∞' || endpoint === '∞') return null;
  const parsed = extendedDayjs.utc(endpoint);
  if (!parsed.isValid()) return endpoint;
  if (parsed.hour() === 0 && parsed.minute() === 0 && parsed.second() === 0) {
    // A date-only end is exclusive, so the last day queried is the one before.
    return (end ? parsed.subtract(1, 'day') : parsed).format(DATE);
  }
  return parsed.format(
    parsed.second() === 0 ? `${DATE} HH:mm` : `${DATE} HH:mm:ss`,
  );
};

/**
 * An evaluated range (`2005-01-01 ≤ col < 2005-03-31`) in plain words:
 * `Jan 1, 2005 – Mar 30, 2005`, naming the last day queried, or `From …` /
 * `Before …` when one end is open. Anything else, such as a range formatted
 * with a display format, is returned unchanged.
 */
export const plainTimeRange = (range: string): string => {
  const parts = range.split(' ≤ col < ');
  if (parts.length !== 2) return range;
  const since = plainEndpoint(parts[0]);
  if (since && parts[1] !== '∞') {
    const until = plainEndpoint(parts[1], true);
    return until === since ? since : `${since} – ${until}`;
  }
  if (since) return t('From %s', since);
  const before = plainEndpoint(parts[1]);
  if (before) return t('Before %s', before);
  return t('No filter');
};
