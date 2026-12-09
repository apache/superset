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
import { fireEvent, render, screen } from 'spec/helpers/testing-library';
import * as hooks from 'src/views/CRUD/hooks';
import SemanticLayerPicker, {
  FEATURED_TILE_LIMIT,
} from './SemanticLayerPicker';
import { FALLBACK_LOGO_PATH, type SemanticLayerType } from './providerDisplay';

const type = (overrides: Partial<SemanticLayerType>): SemanticLayerType => ({
  id: 'extensions.example.acme.acme',
  name: 'Acme semantic layer',
  ...overrides,
});

const renderPicker = (types: SemanticLayerType[], onSelect = jest.fn()) =>
  render(
    <SemanticLayerPicker
      types={types}
      status="success"
      onSelect={onSelect}
      onRetry={jest.fn()}
    />,
  );

const logoOf = (name: string) =>
  screen.getByRole('button', { name }).querySelector('img');

afterEach(() => jest.restoreAllMocks());

test('a tile shows the short name and logo the provider declares', () => {
  const onSelect = jest.fn();
  renderPicker(
    [type({ short_name: 'Acme', logo_url: '/api/v1/extensions/x/acme.svg' })],
    onSelect,
  );
  expect(logoOf('Acme')).toHaveAttribute(
    'src',
    '/api/v1/extensions/x/acme.svg',
  );
  expect(logoOf('Acme')).toHaveAttribute('alt', 'Acme semantic layer');
  fireEvent.click(screen.getByRole('button', { name: 'Acme' }));
  expect(onSelect).toHaveBeenCalledWith('extensions.example.acme.acme');
});

test('a provider without a short name or logo gets its name and a neutral icon', () => {
  renderPicker([type({ short_name: null, logo_url: null })]);
  expect(logoOf('Acme semantic layer')?.getAttribute('src')).toMatch(
    new RegExp(`${FALLBACK_LOGO_PATH}$`),
  );
});

test.each([
  'https://cdn.example.org/acme.svg',
  '//cdn.example.org/acme.svg',
  '/\\cdn.example.org/acme.svg',
  // URL parsers drop tabs and newlines, turning these into `//host/...`.
  '/\t/cdn.example.org/acme.svg',
  '/\n/cdn.example.org/acme.svg',
  'acme.svg',
])('a logo that is not a path on this server is ignored: %j', logo_url => {
  renderPicker([type({ short_name: 'Acme', logo_url })]);
  expect(logoOf('Acme')?.getAttribute('src')).toMatch(
    new RegExp(`${FALLBACK_LOGO_PATH}$`),
  );
});

test('an extension logo URL with a version parameter is used', () => {
  const logo_url =
    '/api/v1/extensions/example/acme/images/logo.svg?v=1.0.0%2Bb1';
  renderPicker([type({ short_name: 'Acme', logo_url })]);
  expect(logoOf('Acme')).toHaveAttribute('src', logo_url);
});

test("an operator's DB_IMAGES entry for the provider id wins", () => {
  jest
    .spyOn(hooks, 'getDatabaseImages')
    .mockReturnValue({ acme: '/static/custom/acme.png' });
  renderPicker([
    type({ short_name: 'Acme', logo_url: '/api/v1/extensions/x/acme.svg' }),
  ]);
  expect(logoOf('Acme')).toHaveAttribute('src', '/static/custom/acme.png');
});

test('a DB_IMAGES entry for the full provider id wins over its last segment', () => {
  jest.spyOn(hooks, 'getDatabaseImages').mockReturnValue({
    acme: '/static/custom/engine.png',
    'extensions.example.acme.acme': '/static/custom/provider.png',
  });
  renderPicker([type({ short_name: 'Acme' })]);
  expect(logoOf('Acme')).toHaveAttribute('src', '/static/custom/provider.png');
});

test('providers past the tiles are listed in a searchable select', () => {
  const types = Array.from({ length: FEATURED_TILE_LIMIT + 1 }, (_, index) =>
    type({ id: `provider-${index}`, name: `Provider ${index}` }),
  );
  renderPicker(types);
  expect(
    screen.queryByRole('button', { name: `Provider ${FEATURED_TILE_LIMIT}` }),
  ).not.toBeInTheDocument();
  expect(
    screen.getByRole('combobox', { name: 'Semantic layer type' }),
  ).toBeInTheDocument();
});

test('no select is shown while every provider fits in a tile', () => {
  renderPicker([type({})]);
  expect(screen.queryByRole('combobox')).not.toBeInTheDocument();
});
