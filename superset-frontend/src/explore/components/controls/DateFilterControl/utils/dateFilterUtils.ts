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
import { t } from '@apache-superset/core/translation';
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
import {
  COMMON_RANGE_VALUES_SET,
  CALENDAR_RANGE_VALUES_SET,
  CURRENT_RANGE_VALUES_SET,
  INCLUDE_TODAY_EXTENSION,
} from '.';
import { FrameType } from '../types';

/**
 * Splits a trailing "(include today)" marker off a common range, e.g.
 * "Last week (include today)" -> { range: 'Last week', includeToday: true }.
 * Anything else, including a marker after a non-common range, is returned
 * unchanged so it is not mistaken for a common range.
 */
export const splitIncludeToday = (
  timeRange: string,
): { range: string; includeToday: boolean } => {
  if (timeRange.endsWith(INCLUDE_TODAY_EXTENSION)) {
    const range = timeRange.slice(0, -INCLUDE_TODAY_EXTENSION.length);
    if (COMMON_RANGE_VALUES_SET.has(range)) {
      return { range, includeToday: true };
    }
  }
  return { range: timeRange, includeToday: false };
};

/**
 * Translates a time range label. The composed value "Last week (include
 * today)" has no catalog entry, so the base range is translated separately and
 * wrapped in an extractable template.
 */
export const translateTimeRangeLabel = (label: string): string => {
  const { range, includeToday } = splitIncludeToday(label);
  if (!includeToday) {
    return t(label);
  }
  const translatedRange = t(range);
  return t('%(range)s (include today)', { range: translatedRange });
};

export const guessFrame = (
  timeRange: string,
  customPresets: string[] = [],
): FrameType => {
  if (
    COMMON_RANGE_VALUES_SET.has(splitIncludeToday(timeRange).range) ||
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
