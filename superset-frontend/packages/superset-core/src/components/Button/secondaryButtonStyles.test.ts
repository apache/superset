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

/**
 * The secondary button's token fallbacks.
 *
 * These live beside the functions rather than in `superset-ui-core`, where
 * they were reaching them through two re-exports: the only reason the host
 * package saw them at all was a blanket `export *`, which also put them on
 * the `components` namespace extensions are handed. They are this package's
 * own styling detail, so they are tested as one.
 */

import {
  getSecondaryButtonStyle,
  getSecondaryButtonHoverStyles,
} from './index';
import type { SupersetTheme } from '../../theme';
import { getContrastRatio } from '../../theme/utils/contrast';

test('getSecondaryButtonStyle uses fallback tokens when custom tokens not set', () => {
  const mockTheme = {
    colorPrimary: '#2893B3',
    colorPrimaryBg: '#e6f4f7',
    colorPrimaryBgHover: '#cce9ef',
    colorPrimaryBorder: '#99d3df',
    colorTextBase: '#000000',
    colorBgContainer: '#ffffff',
  } as SupersetTheme;

  const styles = getSecondaryButtonStyle(mockTheme);

  // Default state uses inline styles (no !important needed). colorPrimary is
  // 3.0:1 on this background, so the label is colorPrimary mixed toward the
  // base text color.
  expect(styles.color).toBe('#165162');
  expect(styles.backgroundColor).toBe('#e6f4f7');
  expect(styles.borderColor).toBe('transparent');
});

test('getSecondaryButtonHoverStyles uses fallback tokens when custom tokens not set', () => {
  const mockTheme = {
    colorPrimary: '#2893B3',
    colorPrimaryBg: '#e6f4f7',
    colorPrimaryBgHover: '#cce9ef',
    colorPrimaryBorder: '#99d3df',
  } as SupersetTheme;

  const hoverStyles = getSecondaryButtonHoverStyles(mockTheme);

  // Hover/active states use CSS with !important for specificity
  expect(hoverStyles['&:hover'].backgroundColor).toBe('#cce9ef !important');
  expect(hoverStyles['&:active'].backgroundColor).toBe('#99d3df !important');
});

test('getSecondaryButtonStyle uses custom tokens when provided', () => {
  const mockTheme = {
    colorPrimary: '#2893B3',
    colorPrimaryBg: '#e6f4f7',
    colorPrimaryBgHover: '#cce9ef',
    colorPrimaryBorder: '#99d3df',
    // Custom secondary button tokens
    buttonSecondaryColor: '#custom-color',
    buttonSecondaryBg: '#custom-bg',
    buttonSecondaryBorderColor: '#custom-border',
  } as SupersetTheme;

  const styles = getSecondaryButtonStyle(mockTheme);

  // Default state uses inline styles (no !important needed)
  expect(styles.color).toBe('#custom-color');
  expect(styles.backgroundColor).toBe('#custom-bg');
  expect(styles.borderColor).toBe('#custom-border');
});

test('getSecondaryButtonHoverStyles uses custom tokens when provided', () => {
  const mockTheme = {
    colorPrimary: '#2893B3',
    colorPrimaryBg: '#e6f4f7',
    colorPrimaryBgHover: '#cce9ef',
    colorPrimaryBorder: '#99d3df',
    // Custom secondary button tokens
    buttonSecondaryHoverColor: '#custom-hover-color',
    buttonSecondaryHoverBg: '#custom-hover-bg',
    buttonSecondaryHoverBorderColor: '#custom-hover-border',
    buttonSecondaryActiveColor: '#custom-active-color',
    buttonSecondaryActiveBg: '#custom-active-bg',
    buttonSecondaryActiveBorderColor: '#custom-active-border',
  } as SupersetTheme;

  const hoverStyles = getSecondaryButtonHoverStyles(mockTheme);

  // Hover/active states use CSS with !important for specificity
  expect(hoverStyles['&:hover'].color).toBe('#custom-hover-color !important');
  expect(hoverStyles['&:hover'].backgroundColor).toBe(
    '#custom-hover-bg !important',
  );
  expect(hoverStyles['&:hover'].borderColor).toBe(
    '#custom-hover-border !important',
  );
  expect(hoverStyles['&:active'].color).toBe('#custom-active-color !important');
  expect(hoverStyles['&:active'].backgroundColor).toBe(
    '#custom-active-bg !important',
  );
  expect(hoverStyles['&:active'].borderColor).toBe(
    '#custom-active-border !important',
  );
});

test('getSecondaryButtonStyle supports partial token overrides', () => {
  const mockTheme = {
    colorPrimary: '#2893B3',
    colorPrimaryBg: '#e6f4f7',
    colorPrimaryBgHover: '#cce9ef',
    colorPrimaryBorder: '#99d3df',
    // Only override some tokens
    buttonSecondaryBg: '#custom-bg',
    buttonSecondaryBorderColor: '#custom-border',
  } as SupersetTheme;

  const styles = getSecondaryButtonStyle(mockTheme);

  // Should use custom values where provided (no !important for inline styles)
  expect(styles.backgroundColor).toBe('#custom-bg');
  expect(styles.borderColor).toBe('#custom-border');
  // Should fallback to Ant Design tokens where not provided
  expect(styles.color).toBe('#2893B3');
});

test('getSecondaryButtonHoverStyles supports partial token overrides', () => {
  const mockTheme = {
    colorPrimary: '#2893B3',
    colorPrimaryBg: '#e6f4f7',
    colorPrimaryBgHover: '#cce9ef',
    colorPrimaryBorder: '#99d3df',
    // Only override hover bg
    buttonSecondaryHoverBg: '#custom-hover-bg',
  } as SupersetTheme;

  const hoverStyles = getSecondaryButtonHoverStyles(mockTheme);

  // Should use custom value where provided
  expect(hoverStyles['&:hover'].backgroundColor).toBe(
    '#custom-hover-bg !important',
  );
  // Should fallback to Ant Design tokens where not provided
  expect(hoverStyles['&:hover'].color).toBe('#2893B3 !important');
  expect(hoverStyles['&:active'].backgroundColor).toBe('#99d3df !important');
});

test('getSecondaryButtonStyle falls back when tokens are empty strings', () => {
  const mockTheme = {
    colorPrimary: '#2893B3',
    colorPrimaryBg: '#e6f4f7',
    colorTextBase: '#000000',
    colorBgContainer: '#ffffff',
    buttonSecondaryColor: '',
    buttonSecondaryBg: '',
    buttonSecondaryBorderColor: '',
  } as SupersetTheme;

  const styles = getSecondaryButtonStyle(mockTheme);

  // Empty strings should trigger fallback to the derived label and primary tokens
  expect(styles.color).toBe('#165162');
  expect(styles.backgroundColor).toBe('#e6f4f7');
  expect(styles.borderColor).toBe('transparent');
});

// The label fallback is chosen per state against that state's own background.
const readableTheme = {
  colorPrimary: '#227e9a',
  colorPrimaryBg: '#ccd8d9',
  colorPrimaryBgHover: '#afc9cc',
  colorPrimaryBorder: '#86b8bf',
  colorTextBase: '#000000',
  colorBgContainer: '#ffffff',
} as SupersetTheme;

test('the secondary label mixes colorPrimary toward the text color until it reads in every state', () => {
  const { '&:hover': hover, '&:active': active } =
    getSecondaryButtonHoverStyles(readableTheme);

  expect(getSecondaryButtonStyle(readableTheme).color).toBe('#134555');
  expect(hover.color).toBe('#134555 !important');
  expect(active.color).toBe('#134555 !important');
});

test('the secondary label keeps colorPrimary when it already reads on the background', () => {
  const theme = {
    ...readableTheme,
    colorPrimary: '#ffffff',
    buttonSecondaryBg: '#707070',
    buttonSecondaryHoverBg: '#707070',
    buttonSecondaryActiveBg: '#707070',
  } as SupersetTheme;
  const { '&:hover': hover, '&:active': active } =
    getSecondaryButtonHoverStyles(theme);

  // White on #707070 is 4.95:1.
  expect(getSecondaryButtonStyle(theme).color).toBe('#ffffff');
  expect(hover.color).toBe('#ffffff !important');
  expect(active.color).toBe('#ffffff !important');
});

test('the secondary label uses the most contrasting candidate when none reaches 4.5:1', () => {
  const theme = {
    ...readableTheme,
    colorPrimary: '#ffffff',
    buttonSecondaryBg: '#8c8c8c',
  } as SupersetTheme;

  // White on #8c8c8c is 3.36:1 and its mix toward black is the background
  // itself; black is 6.24:1.
  expect(getSecondaryButtonStyle(theme).color).toBe('#000000');
});

test('the secondary label scores a translucent background over the page', () => {
  const theme = {
    ...readableTheme,
    colorPrimary: '#2893B3',
    colorBgContainer: '#141414',
    buttonSecondaryBg: 'transparent',
  } as SupersetTheme;

  // Over the dark page #2893B3 is 5.19:1; scored against white it would be 3.55.
  expect(getSecondaryButtonStyle(theme).color).toBe('#2893B3');
});

test('the secondary label is opaque when colorPrimary is translucent', () => {
  const theme = {
    ...readableTheme,
    colorPrimary: 'rgba(255, 255, 255, 0.1)',
    colorTextBase: '#000000',
    buttonSecondaryBg: '#000000',
    buttonSecondaryHoverBg: '#000000',
    buttonSecondaryActiveBg: '#000000',
  } as SupersetTheme;
  const { color } = getSecondaryButtonStyle(theme);
  const { '&:hover': hover, '&:active': active } =
    getSecondaryButtonHoverStyles(theme);

  // The mix of the two colors is #8c8c8c, 6.25:1 on the black background.
  // Drawing the label in the mixed alpha as well would leave 2.26:1.
  expect(color).toBe('#8c8c8c');
  expect(hover.color).toBe('#8c8c8c !important');
  expect(active.color).toBe('#8c8c8c !important');
  expect(getContrastRatio(String(color), '#000000', '#ffffff')).toBeCloseTo(
    6.245,
    2,
  );
});

test('explicit secondary label tokens win over the derived label', () => {
  const theme = {
    ...readableTheme,
    buttonSecondaryColor: '#111111',
    buttonSecondaryHoverColor: '#222222',
    buttonSecondaryActiveColor: '#333333',
  } as SupersetTheme;
  const { '&:hover': hover, '&:active': active } =
    getSecondaryButtonHoverStyles(theme);

  expect(getSecondaryButtonStyle(theme).color).toBe('#111111');
  expect(hover.color).toBe('#222222 !important');
  expect(active.color).toBe('#333333 !important');
});
