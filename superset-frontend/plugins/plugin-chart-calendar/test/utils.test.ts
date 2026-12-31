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

import { escapeHtml, getFormattedUTCTime } from '../src/utils';

test('formats UTC timestamps without changing their hour at a local DST transition', () => {
  expect(getFormattedUTCTime(Date.UTC(2024, 2, 10, 2), '%Y-%m-%d %H:%M')).toBe(
    '2024-03-10 02:00',
  );
});

test('escapeHtml neutralizes markup smuggled through a time format string', () => {
  // Regression test: d3-time-format passes non-% characters through
  // verbatim, so escaping must happen before the innerHTML sink.
  const formatted = getFormattedUTCTime(
    1704067200000,
    '%Y <img src=x onerror=alert(1)>',
  );
  const escaped = escapeHtml(formatted);

  expect(formatted).toContain('<img');
  expect(escaped).not.toContain('<img');
  expect(escaped).toContain('&lt;img');
});

test('escapeHtml stringifies non-string formatter output safely', () => {
  expect(escapeHtml(1234)).toEqual('1234');
  expect(escapeHtml('a & b < c')).toEqual('a &amp; b &lt; c');
});
