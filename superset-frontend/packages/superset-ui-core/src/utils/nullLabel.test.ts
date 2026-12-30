/*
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
import { formatNullableLabel, NULL_LABEL } from './nullLabel';

test('formats SQL NULL as the NULL label', () => {
  expect(formatNullableLabel(null)).toBe(NULL_LABEL);
  expect(formatNullableLabel(undefined)).toBe(NULL_LABEL);
});

test('keeps ordinary values as their string form', () => {
  expect(formatNullableLabel('North')).toBe('North');
  expect(formatNullableLabel(0)).toBe('0');
  expect(formatNullableLabel(false)).toBe('false');
  expect(formatNullableLabel('"North')).toBe('"North');
});

test('quotes literal spellings of the NULL label', () => {
  const quotedNull = '"<NULL>"';
  const nestedQuotedNull = JSON.stringify(quotedNull);
  expect(formatNullableLabel('<NULL>')).toBe(quotedNull);
  expect(formatNullableLabel(' <NULL> ')).toBe('" <NULL> "');
  expect(formatNullableLabel(quotedNull)).toBe(nestedQuotedNull);
  expect(formatNullableLabel(nestedQuotedNull)).toBe(
    JSON.stringify(nestedQuotedNull),
  );
});
