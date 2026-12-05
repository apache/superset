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
  evaluateFormula,
  FormulaSyntaxError,
  parseFormula,
} from '../../../src/MixedTimeseries/multiDataset/formula';

const evaluateText = (
  text: string,
  A: number | null,
  B: number | null,
): number | null => evaluateFormula(parseFormula(text), { A, B });

test('evaluates a ratio of A over B', () => {
  expect(evaluateText('A / B', 10, 4)).toBe(2.5);
});

test('respects operator precedence and parentheses', () => {
  expect(evaluateText('A + B * 2', 1, 3)).toBe(7);
  expect(evaluateText('(A + B) * 2', 1, 3)).toBe(8);
  expect(evaluateText('A - B - 1', 10, 3)).toBe(6);
  expect(evaluateText('A / B / 2', 12, 3)).toBe(2);
});

test('accepts unary minus, decimals and exponents', () => {
  expect(evaluateText('-A + 1.5', 2, 0)).toBe(-0.5);
  expect(evaluateText('A * .5', 4, 0)).toBe(2);
  expect(evaluateText('B * 1e3', 0, 2)).toBe(2000);
  expect(evaluateText('--A', 3, 0)).toBe(3);
});

test('treats whitespace as insignificant', () => {
  expect(evaluateText('  A/B  ', 9, 3)).toBe(3);
});

test('returns null for a bucket missing on either side', () => {
  expect(evaluateText('A / B', null, 4)).toBeNull();
  expect(evaluateText('A / B', 4, null)).toBeNull();
  expect(evaluateText('A + 1', null, null)).toBeNull();
});

test('returns null on division by zero instead of Infinity', () => {
  expect(evaluateText('A / B', 5, 0)).toBeNull();
  expect(evaluateText('A / (B - B)', 5, 2)).toBeNull();
});

test('returns null for a non-finite result', () => {
  // Overflows to Infinity; never reported as a value.
  expect(evaluateText('B * 1e308 * 10', 0, 1)).toBeNull();
});

test('a constant-only formula still needs both buckets to be present', () => {
  expect(evaluateText('2 * 3', 1, 1)).toBe(6);
  expect(evaluateText('2 * 3', null, 1)).toBe(6);
});

test('parses the same tree regardless of spacing', () => {
  expect(parseFormula('A/B')).toEqual(parseFormula(' A  /  B '));
});

test('rejects text outside the grammar with a position', () => {
  let error: unknown;
  try {
    parseFormula('A + C');
  } catch (caught) {
    error = caught;
  }
  expect(error).toBeInstanceOf(FormulaSyntaxError);
  expect((error as FormulaSyntaxError).position).toBe(4);
});

test.each([
  ['', 'end of formula'],
  ['A +', 'end of formula'],
  ['(A', 'end of formula'],
  ['A B', '"B"'],
  ['A)', '")"'],
  ['A ** B', '"*"'],
  ['SUM(A)', '"S"'],
  ['A.B', '"."'],
])('rejects %p', (text, fragment) => {
  expect(() => parseFormula(text)).toThrow(FormulaSyntaxError);
  expect(() => parseFormula(text)).toThrow(fragment);
});

test('never evaluates code: an injected expression is a syntax error', () => {
  expect(() => parseFormula('process.exit(1)')).toThrow(FormulaSyntaxError);
  expect(() => parseFormula('A; B')).toThrow(FormulaSyntaxError);
});
