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

// Cal-Heatmap provides local timestamps (UTC shifted by the browser's timezone
// offset). We subtract that offset so the formatter displays the correct UTC
// date regardless of the browser's timezone.
export const getFormattedUTCTime = (
  ts: number | string,
  timeFormat?: string,
) => {
  const date = new Date(ts);
  const offset = date.getTimezoneOffset() * 60 * 1000;
  return getTimeFormatter(timeFormat)(date.getTime() - offset);
};

// The vendor library interprets timestamps as local time but the backend sends
// UTC timestamps, so build the local instant whose wall-clock fields equal the
// UTC fields of the timestamp.
//
// Adding the browser's UTC offset instead is wrong on daylight-saving
// transition days: the offset at the UTC instant and at the shifted instant
// can differ, which lands the anchor off local midnight, in a neighbouring
// period. The Date constructor resolves the local wall clock directly. It
// resolves a non-existent wall clock (a spring-forward gap) forward, which
// keeps a skipped local midnight within the same day, and an ambiguous
// (fall-back) wall clock to the earlier instant, the one the vendor library
// keeps for its own domains.
export const convertUTCTimestampToLocal = (utcTimestamp: number): number => {
  const date = new Date(utcTimestamp);
  return new Date(
    date.getUTCFullYear(),
    date.getUTCMonth(),
    date.getUTCDate(),
    date.getUTCHours(),
    date.getUTCMinutes(),
    date.getUTCSeconds(),
    date.getUTCMilliseconds(),
  ).getTime();
};

// Escapes HTML special characters before formatter output reaches an
// innerHTML sink. Mirrors plugin-chart-country-map's escapeHtml.
export const escapeHtml = (text: unknown): string => {
  const div = document.createElement('div');
  div.textContent = String(text);
  return div.innerHTML;
};
