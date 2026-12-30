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
import {
  COMMON_RANGE_VALUES_SET,
  CALENDAR_RANGE_VALUES_SET,
  CURRENT_RANGE_VALUES_SET,
  INCLUDE_TODAY_EXTENSION,
} from '.';
import { FrameType } from '../types';

export const guessFrame = (
  timeRange: string,
  customPresets: string[] = [],
): FrameType => {
  // A common range can carry the "(include today)" marker, e.g.
  // "Last week (include today)"; strip it before matching the base range.
  if (
    COMMON_RANGE_VALUES_SET.has(timeRange.replace(INCLUDE_TODAY_EXTENSION, '')) ||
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
