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
import { getNumberFormatterRegistry } from '@superset-ui/core';
import Handlebars from 'handlebars';

// Importing the viewer registers the `formatNumber` helper.
import '../../src/components/Handlebars/HandlebarsViewer';

const renderTemplate = (template: string, context: Record<string, unknown>) =>
  Handlebars.compile(template)(context);

// The registry keeps each formatter it has built, so the default one has to be
// dropped for a new `D3_FORMAT` to apply. The app sets it once, at startup.
const setD3Format = (d3Format: { decimal?: string; thousands?: string }) =>
  getNumberFormatterRegistry().setD3Format(d3Format).remove(',.3~f');

afterEach(() => {
  setD3Format({});
});

test('formats in US style when no locale is passed and D3_FORMAT is unset', () => {
  expect(renderTemplate('{{formatNumber value}}', { value: 1234567.891 })).toBe(
    '1,234,567.891',
  );
  expect(renderTemplate('{{formatNumber value}}', { value: -1234.5 })).toBe(
    '-1,234.5',
  );
});

test('follows D3_FORMAT when the template passes no locale', () => {
  setD3Format({ decimal: ',', thousands: '.' });

  expect(renderTemplate('{{formatNumber value}}', { value: 1234567.891 })).toBe(
    '1.234.567,891',
  );
});

// 1.2345 is stored as slightly less than that. D3 rounds the stored value, so it
// goes down, while `toLocaleString` rounds the digits as written, so it goes up.
test('rounds like D3 without a locale and like toLocaleString with one', () => {
  expect(renderTemplate('{{formatNumber value}}', { value: 1.2345 })).toBe(
    '1.234',
  );
  expect(
    renderTemplate("{{formatNumber value 'en-US'}}", { value: 1.2345 }),
  ).toBe('1.235');
});

test('prefers the locale the template passes over D3_FORMAT', () => {
  setD3Format({ decimal: ',', thousands: '.' });

  expect(
    renderTemplate("{{formatNumber value 'en-US'}}", { value: 1234567.891 }),
  ).toBe('1,234,567.891');
});

test('uses the default format when the locale resolves to null', () => {
  expect(
    renderTemplate('{{formatNumber value locale}}', {
      value: 1234.5,
      locale: null,
    }),
  ).toBe('1,234.5');
});

test('uses the default format when the locale resolves to an empty string', () => {
  expect(
    renderTemplate('{{formatNumber value locale}}', {
      value: 1234.5,
      locale: '',
    }),
  ).toBe('1,234.5');
});

test('accepts a locale written with an underscore', () => {
  expect(
    renderTemplate("{{formatNumber value 'de_DE'}}", { value: 1234567.891 }),
  ).toBe('1.234.567,891');
});

test('formats with the locale the template passes', () => {
  expect(
    renderTemplate("{{formatNumber value 'de-DE'}}", { value: 1234567.891 }),
  ).toBe('1.234.567,891');
});

test('returns a value that is not a number unchanged', () => {
  expect(renderTemplate('{{formatNumber value}}', { value: 'n/a' })).toBe(
    'n/a',
  );
});
