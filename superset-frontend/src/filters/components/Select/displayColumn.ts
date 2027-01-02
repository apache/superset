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
  ensureIsArray,
  getColumnLabel,
  QueryFormColumn,
} from '@superset-ui/core';
import { SelectFilterOperatorType } from './types';

/**
 * The column whose values a Value filter shows in place of the values it
 * filters by (for example a name shown for an id), or undefined when the
 * filter shows its own values.
 *
 * A text match (ILIKE) has no option list to label, so the setting only
 * applies to an exact match. Naming the filter's own column changes nothing.
 */
export const getDisplayColumn = ({
  groupby,
  displayColumn,
  operatorType,
}: {
  groupby?: QueryFormColumn | QueryFormColumn[] | null;
  displayColumn?: unknown;
  operatorType?: unknown;
}): string | undefined => {
  if (!displayColumn || typeof displayColumn !== 'string') {
    return undefined;
  }
  if (
    (operatorType ?? SelectFilterOperatorType.Exact) !==
    SelectFilterOperatorType.Exact
  ) {
    return undefined;
  }
  const [column] = ensureIsArray(groupby).map(getColumnLabel);
  return column && column !== displayColumn ? displayColumn : undefined;
};
