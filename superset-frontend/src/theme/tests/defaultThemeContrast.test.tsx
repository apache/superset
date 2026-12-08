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
import { readFileSync } from 'fs';
import { resolve } from 'path';
import tinycolor from 'tinycolor2';
import { render } from '@testing-library/react';
import { Theme } from '@apache-superset/core/theme';
import {
  getSecondaryButtonHoverStyles,
  getSecondaryButtonStyle,
} from '@apache-superset/core/components/Button';
import { Select } from '@superset-ui/core/components';

/**
 * Contrast guards for the built-in light theme (`THEME_DEFAULT` in
 * `superset/config.py`), measured on the tokens the frontend resolves from it:
 *  - WCAG 2.2 SC 1.4.3: normal text needs 4.5:1.
 *  - WCAG 2.2 SC 1.4.11 / 2.4.11: a focus indicator needs 3:1 against the
 *    colors it is drawn next to.
 */
const TEXT_CONTRAST = 4.5;
const FOCUS_INDICATOR_CONTRAST = 3;

const CONFIG_PATH = resolve(__dirname, '../../../../superset/config.py');

// The seed colors are read from the backend config, their only definition,
// so this test cannot drift from what the built-in theme actually ships.
const readDefaultThemeSeedTokens = (): Record<string, string> => {
  const source = readFileSync(CONFIG_PATH, 'utf8');
  const block = source.slice(
    source.indexOf('_THEME_DEFAULT_BASE: Theme = {'),
    source.indexOf('THEME_DEFAULT: Theme = _THEME_DEFAULT_BASE'),
  );
  return Object.fromEntries(
    [...block.matchAll(/^\s*"(color\w+)":\s*"(#[0-9a-fA-F]{6})"/gm)].map(
      ([, name, hex]) => [name, hex],
    ),
  );
};

const seedTokens = readDefaultThemeSeedTokens();
const defaultTheme = Theme.fromConfig({
  token: seedTokens,
  algorithm: 'default',
} as never);
const { theme: tokens } = defaultTheme;

const stripImportant = (value: string) =>
  value.replace('!important', '').trim();

// Contrast of `foreground` over `background`, flattening translucent colors
// onto the page background first.
const contrast = (foreground: string, background: string) => {
  const page = tinycolor(tokens.colorBgContainer).toRgb();
  const flatten = (color: string) => {
    const { r, g, b, a } = tinycolor(color).toRgb();
    return tinycolor({
      r: r * a + page.r * (1 - a),
      g: g * a + page.g * (1 - a),
      b: b * a + page.b * (1 - a),
    });
  };
  return tinycolor.readability(flatten(foreground), flatten(background));
};

test('reads the seed colors from the backend config', () => {
  expect(Object.keys(seedTokens)).toEqual(
    expect.arrayContaining(['colorPrimary', 'colorLink', 'colorError']),
  );
});

test('primary button label meets 4.5:1 against colorPrimary', () => {
  expect(
    contrast(tokens.colorTextLightSolid, tokens.colorPrimary),
  ).toBeGreaterThanOrEqual(TEXT_CONTRAST);
});

test('link text meets 4.5:1 against the page background', () => {
  expect(
    contrast(tokens.colorLink, tokens.colorBgContainer),
  ).toBeGreaterThanOrEqual(TEXT_CONTRAST);
});

test('error text meets 4.5:1 against the page background', () => {
  expect(
    contrast(tokens.colorError, tokens.colorBgContainer),
  ).toBeGreaterThanOrEqual(TEXT_CONTRAST);
});

test.each([
  ['rest', () => getSecondaryButtonStyle(tokens)],
  ['hover', () => getSecondaryButtonHoverStyles(tokens)['&:hover']],
  ['active', () => getSecondaryButtonHoverStyles(tokens)['&:active']],
])('secondary button label meets 4.5:1 in the %s state', (_state, styles) => {
  const { color, backgroundColor } = styles();
  expect(
    contrast(stripImportant(color), stripImportant(backgroundColor)),
  ).toBeGreaterThanOrEqual(TEXT_CONTRAST);
});

test('Select focus ring meets 3:1 against the page background', () => {
  const { container } = render(
    <defaultTheme.SupersetThemeProvider>
      <Select
        ariaLabel="Theme"
        options={[{ label: 'Light', value: 'light' }]}
        value="light"
      />
    </defaultTheme.SupersetThemeProvider>,
  );
  const select = container.querySelector('.ant-select') as HTMLElement;
  const ringColor = getComputedStyle(select).getPropertyValue(
    '--ant-select-active-outline-color',
  );
  expect(ringColor).not.toBe('');
  expect(contrast(ringColor, tokens.colorBgContainer)).toBeGreaterThanOrEqual(
    FOCUS_INDICATOR_CONTRAST,
  );
});
