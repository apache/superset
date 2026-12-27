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
import getRowBasicColorFormatter, {
  RowFormatters,
  setRowBasicColorFormatter,
} from '../../src/utils/getRowBasicColorFormatter';

const red: RowFormatters = {
  sales: { backgroundColor: 'red', mainArrow: '↓', arrowColor: 'red' },
};
const green: RowFormatters = {
  sales: { backgroundColor: 'green', mainArrow: '↑', arrowColor: 'green' },
};

// Positional array in the original (unsorted) query order: row 0 -> green, row 1 -> red.
const positional: RowFormatters[] = [green, red];

test('uses the formatter stored for the row, not the displayed rowIndex (#105973)', () => {
  // After sorting, the row whose original formatter is `red` is displayed first
  // (rowIndex 0). The positional lookup would wrongly return `green`.
  const node = { data: { sales: 5 } };
  setRowBasicColorFormatter(node.data, red);

  expect(getRowBasicColorFormatter(node, 0, positional)).toBe(red);
  expect(
    getRowBasicColorFormatter(node, 0, positional)?.sales.backgroundColor,
  ).toBe('red');
});

test('falls back to positional lookup when no formatter is stored', () => {
  const node = { data: { sales: 5 } };
  expect(getRowBasicColorFormatter(node, 1, positional)).toBe(red);
});

test('returns undefined when nothing matches', () => {
  expect(
    getRowBasicColorFormatter(undefined, null, positional),
  ).toBeUndefined();
  expect(
    getRowBasicColorFormatter({ data: {} }, null, positional),
  ).toBeUndefined();
});

test('leaves the row itself untouched', () => {
  // Nothing on the row can leak into exports or cross-filters, or collide with
  // a real column such as "__basicColorFormatters__" (#105973).
  const row = { sales: 5, __basicColorFormatters__: 'user data' };
  setRowBasicColorFormatter(row, green);

  expect(Reflect.ownKeys(row)).toEqual(['sales', '__basicColorFormatters__']);
  expect(row.__basicColorFormatters__).toBe('user data');
});

test('replaces the formatter of a frozen row', () => {
  const node = { data: Object.freeze({ sales: 5 }) };
  setRowBasicColorFormatter(node.data, red);
  setRowBasicColorFormatter(node.data, green);

  expect(getRowBasicColorFormatter(node, 1, positional)).toBe(green);
});
