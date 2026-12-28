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

import { getTimeFormatter } from '@superset-ui/core';

/** Format canonical UTC query values without changing their identity or order. */
export function formatTemporalLabel(value: unknown, format?: string): string {
  const original = String(value ?? '');
  if (!format || value === null || value === undefined) return original;
  let timestamp: string | number;
  if (typeof value === 'number') {
    timestamp = value;
  } else if (typeof value === 'string') {
    // Query normalization emits UTC strings without a timezone suffix. Never
    // hand those to the browser's local-time parser.
    const quarter = /^(\d{4}) Q([1-4])$/.exec(value);
    if (quarter) {
      timestamp = `${quarter[1]}-${String((Number(quarter[2]) - 1) * 3 + 1).padStart(2, '0')}-01T00:00:00Z`;
    } else if (/^\d{4}$/.test(value)) {
      timestamp = `${value}-01-01T00:00:00Z`;
    } else if (/^\d{4}-(0[1-9]|1[0-2])$/.test(value)) {
      timestamp = `${value}-01T00:00:00Z`;
    } else if (/^\d{4}-\d{2}-\d{2}$/.test(value)) {
      timestamp = `${value}T00:00:00Z`;
    } else if (
      /^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2}(\.\d+)?)?$/.test(value)
    ) {
      timestamp = `${value.replace(' ', 'T')}Z`;
    } else if (/^\d{4}-\d{2}-\d{2}T.*(Z|[+-]\d{2}:\d{2})$/.test(value)) {
      timestamp = value;
    } else {
      return original;
    }
  } else {
    return original;
  }
  const date = new Date(timestamp);
  if (!Number.isFinite(date.getTime())) return original;
  if (
    typeof timestamp === 'string' &&
    timestamp.endsWith('Z') &&
    timestamp.slice(0, 10) !== date.toISOString().slice(0, 10)
  )
    return original;
  return getTimeFormatter(format)(date);
}
