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
import { columnNumberFormatter } from './dataRenderers';

const rows = [
  { country: 'FR', revenue: 180124.9, orders: 12, share: 0.5 },
  { country: 'DE', revenue: 912294.11, orders: 1234, share: 1.25 },
];

test('a metric column reads in the default number format', () => {
  const format = columnNumberFormatter('revenue', rows, ['revenue']);

  expect(rows.map(row => format(row.revenue))).toEqual(['180k', '912k']);
});

test('a numeric column of integers is grouped without decimals', () => {
  const format = columnNumberFormatter('orders', rows, ['revenue']);

  expect(rows.map(row => format(row.orders))).toEqual(['12', '1,234']);
});

test('a numeric column with fractions shows two decimals throughout', () => {
  const format = columnNumberFormatter('share', rows, ['revenue']);

  expect(rows.map(row => format(row.share))).toEqual(['0.50', '1.25']);
});
