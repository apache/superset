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
import { stringifyWithBigInt } from '@superset-ui/core';

test.each([0n, 9007199254740993n, -9007199254740993n])(
  'stringifyWithBigInt writes BigInt %s as a full-precision string',
  value => {
    expect(stringifyWithBigInt({ val: [value, 1] })).toBe(
      `{"val":["${value.toString()}",1]}`,
    );
  },
);

test('stringifyWithBigInt matches JSON.stringify without BigInt values', () => {
  const value = { a: 1, b: ['x', null], c: { d: true }, e: undefined };

  expect(stringifyWithBigInt(value)).toBe(JSON.stringify(value));
  expect(stringifyWithBigInt(null)).toBe('null');
});

test('stringifyWithBigInt passes the indent through to JSON.stringify', () => {
  expect(stringifyWithBigInt({ id: 9007199254740993n }, 2)).toBe(
    '{\n  "id": "9007199254740993"\n}',
  );
});
