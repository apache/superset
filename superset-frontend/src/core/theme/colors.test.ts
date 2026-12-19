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
  CategoricalScheme,
  ColorSchemeGroup as HostColorSchemeGroup,
  ColorSchemeRegistry,
  getCategoricalSchemeRegistry,
} from '@superset-ui/core';
import { ColorSchemeGroup } from '@apache-superset/core/theme';
import { theme } from './colors';

jest.mock('@superset-ui/core', () => ({
  ...jest.requireActual('@superset-ui/core'),
  getCategoricalSchemeRegistry: jest.fn(),
}));

const mockGetRegistry = getCategoricalSchemeRegistry as jest.Mock;

const supersetScheme = new CategoricalScheme({
  id: 'supersetColors',
  label: 'Superset Colors',
  colors: ['#111111', '#222222'],
  group: HostColorSchemeGroup.Featured,
});
const airbnbScheme = new CategoricalScheme({
  id: 'airbnb',
  colors: ['#333333', '#444444'],
});

/**
 * Mirrors how the host populates the registry: the singleton constructor
 * aliases a scheme as SUPERSET_DEFAULT, then setupColors registers every
 * scheme under its own id and picks the default key.
 */
const createRegistry = (defaultKey = 'supersetColors') => {
  const registry = new ColorSchemeRegistry<CategoricalScheme>();
  registry.registerValue('SUPERSET_DEFAULT', airbnbScheme);
  registry.registerValue(supersetScheme.id, supersetScheme);
  registry.registerValue(airbnbScheme.id, airbnbScheme);
  registry.setDefaultKey(defaultKey);
  return registry;
};

beforeEach(() => {
  mockGetRegistry.mockReturnValue(createRegistry());
});

test('getCategoricalSchemeNames returns registered names sorted alphabetically', () => {
  expect(theme.getCategoricalSchemeNames()).toEqual([
    'airbnb',
    'supersetColors',
  ]);
});

test('getCategoricalSchemeNames returns an empty array for an empty registry', () => {
  mockGetRegistry.mockReturnValue(new ColorSchemeRegistry());
  expect(theme.getCategoricalSchemeNames()).toEqual([]);
});

test('getSchemeColors returns the colors for a registered scheme', () => {
  expect(theme.getSchemeColors('airbnb')).toEqual(['#333333', '#444444']);
});

test('getSchemeColors returns null for an unknown scheme instead of the default', () => {
  expect(theme.getSchemeColors('unknown')).toBeNull();
});

test('getSchemeColors returns null for the SUPERSET_DEFAULT alias', () => {
  expect(theme.getSchemeColors('SUPERSET_DEFAULT')).toBeNull();
});

test('getSchemeColors returns a copy that does not mutate the registry', () => {
  const colors = theme.getSchemeColors('airbnb');
  colors?.push('#ffffff');
  expect(airbnbScheme.colors).toEqual(['#333333', '#444444']);
});

test('getCategoricalSchemes returns plain scheme objects sorted by id', () => {
  expect(theme.getCategoricalSchemes()).toEqual([
    {
      id: 'airbnb',
      label: 'airbnb',
      colors: ['#333333', '#444444'],
      description: '',
      isDefault: false,
      group: undefined,
    },
    {
      id: 'supersetColors',
      label: 'Superset Colors',
      colors: ['#111111', '#222222'],
      description: '',
      isDefault: true,
      group: ColorSchemeGroup.Featured,
    },
  ]);
});

test('getCategoricalSchemes flags the registry default scheme', () => {
  mockGetRegistry.mockReturnValue(createRegistry('airbnb'));
  const defaults = theme
    .getCategoricalSchemes()
    .filter(scheme => scheme.isDefault)
    .map(scheme => scheme.id);
  expect(defaults).toEqual(['airbnb']);
});

test('getCategoricalSchemes resolves a SUPERSET_DEFAULT default key to the aliased scheme', () => {
  mockGetRegistry.mockReturnValue(createRegistry('SUPERSET_DEFAULT'));
  const defaults = theme
    .getCategoricalSchemes()
    .filter(scheme => scheme.isDefault)
    .map(scheme => scheme.id);
  expect(defaults).toEqual(['airbnb']);
});

test('getCategoricalSchemes returns copies that do not mutate the registry', () => {
  const [airbnb] = theme.getCategoricalSchemes();
  airbnb.colors.push('#ffffff');
  airbnb.label = 'changed';
  expect(airbnbScheme.colors).toEqual(['#333333', '#444444']);
  expect(airbnbScheme.label).toBe('airbnb');
});

test('theme keeps the contract namespace exports alongside the color API', () => {
  expect(theme.ColorSchemeGroup).toBe(ColorSchemeGroup);
});
