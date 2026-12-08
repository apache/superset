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
import { DataRecord, DataRecordValue } from '@superset-ui/core';
import { SelectFilterOperatorType } from './types';

/**
 * Whether "Auto-select when only one value is available" is in effect for a
 * Value filter. The option has no effect alongside "Inverse selection" or
 * "Select first filter value by default", which already decide the
 * selection, or with a text-matching (ILIKE) operator, which has no option
 * list to narrow.
 */
export const isAutoSelectSingleValueEnabled = (
  filterType: string | undefined,
  controlValues: Record<string, unknown> | undefined,
): boolean =>
  filterType === 'filter_select' &&
  !!controlValues?.autoSelectSingleValue &&
  !controlValues.inverseSelection &&
  !controlValues.defaultToFirstItem &&
  (controlValues.operatorType ?? SelectFilterOperatorType.Exact) ===
    SelectFilterOperatorType.Exact;

const isEmptyOption = (value: DataRecordValue | undefined) =>
  value === null ||
  value === undefined ||
  (typeof value === 'string' && value.trim() === '');

/**
 * The value to pick automatically when the filter's options hold exactly one
 * distinct value, or null when there is nothing to pick: no options, several
 * options, or a single empty (NULL or blank) option.
 */
export const getSingleOptionValue = (
  data: DataRecord[],
  column: string,
): (string | number)[] | null => {
  const distinct = new Set(data.map(row => row[column]));
  if (distinct.size !== 1) {
    return null;
  }
  const [value] = distinct;
  if (isEmptyOption(value)) {
    return null;
  }
  return [value as string | number];
};
