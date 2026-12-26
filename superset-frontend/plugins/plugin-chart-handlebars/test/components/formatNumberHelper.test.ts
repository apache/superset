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
import Handlebars from 'handlebars';

// Importing the viewer registers the `formatNumber` helper.
import '../../src/components/Handlebars/HandlebarsViewer';

const renderTemplate = (template: string, context: Record<string, unknown>) =>
  Handlebars.compile(template)(context);

afterEach(() => {
  jest.restoreAllMocks();
});

test('formats with en-US when the template passes no locale', () => {
  // The runtime's own locale is often en-US, where the output alone cannot tell
  // the documented default apart from falling back to the runtime's locale.
  const toLocaleString = jest.spyOn(Number.prototype, 'toLocaleString');

  expect(renderTemplate('{{formatNumber value}}', { value: 1234567.891 })).toBe(
    '1,234,567.891',
  );
  expect(toLocaleString).toHaveBeenCalledWith('en-US');
});

test('formats with en-US when the locale resolves to null', () => {
  expect(
    renderTemplate('{{formatNumber value locale}}', {
      value: 1234.5,
      locale: null,
    }),
  ).toBe('1,234.5');
});

test('formats with en-US when the locale resolves to an empty string', () => {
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
