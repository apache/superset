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
import { ElementType, Key, ReactElement } from 'react';
import tinycolor from 'tinycolor2';
import { render } from '@testing-library/react';
import { userEvent } from '@superset-ui/core/spec';
import { Theme } from '@apache-superset/core/theme';
import { Button } from '@apache-superset/core/components';
import {
  getSecondaryButtonHoverStyles,
  getSecondaryButtonStyle,
} from '@apache-superset/core/components/Button';
import {
  DatePicker,
  Input,
  InputNumber,
  Select,
  Switch,
  TimePicker,
} from '@superset-ui/core/components';

type CreateElement = (
  type: ElementType,
  props: Record<string, unknown>,
  key?: Key,
) => ReactElement;

// The app is compiled with `jsxImportSource: '@emotion/react'`, which the jest
// babel config does not apply, so a `css` prop would stay an inert DOM
// attribute. Routing elements that carry one through emotion's `jsx` makes the
// real component styles reach the stylesheet these tests read.
jest.mock('react/jsx-runtime', () => {
  const actual = jest.requireActual<{
    jsx: CreateElement;
    jsxs: CreateElement;
  }>('react/jsx-runtime');
  const { jsx: emotionJsx } =
    jest.requireActual<typeof import('@emotion/react')>('@emotion/react');
  const withCssProp =
    (create: CreateElement): CreateElement =>
    (type, props, key) =>
      props?.css
        ? emotionJsx(type, key === undefined ? props : { ...props, key })
        : create(type, props, key);
  return {
    ...actual,
    jsx: withCssProp(actual.jsx),
    jsxs: withCssProp(actual.jsxs),
  };
});

/**
 * Guards for the built-in themes (`THEME_DEFAULT` / `THEME_DARK` in
 * `superset/config.py`), measured on the tokens the frontend resolves from
 * them. Criteria:
 *  - WCAG 2.2 SC 1.4.3: normal text needs 4.5:1.
 *  - WCAG 2.2 SC 1.4.11: user interface components and the states that
 *    identify them need 3:1 against adjacent colors.
 * The focus-ring tests encode the requested design target, a clearly
 * contrasting outer ring (3:1 against the page). They are not a claim that the
 * current indicator fails SC 2.4.7 on its own: a focused Select also changes
 * its 1px border to the primary color (3.55:1 on white), which is a visible
 * state change. SC 2.4.13 (Focus Appearance, AAA) is out of scope.
 *
 * Primary and danger button hover fills are deliberately not asserted: the
 * antd aliases behind them (colorPrimaryHover, colorErrorHover) also color
 * outlined, text and ghost buttons and their borders, so overriding them would
 * lower those contrasts (see the hover non-regression tests at the end).
 * The same holds for colorPrimaryBorder, which antd draws the focus outline
 * with and also uses as the pressed fill of filled and text buttons: the
 * Button ring must be recolored on its focus-visible state alone, and the
 * pressed-state tests fail if the shared alias is overridden for Button.
 *
 * Most tests describe the desired state and fail on the current defaults.
 * The `keeps ...`, `does not regress` and `are not overridden` tests pass on the current defaults;
 * they pin behavior a fix must preserve (theme-configured values winning, the
 * border correction of NonTextContrastProvider, the dark theme, the pressed
 * state of filled and text buttons).
 *
 * The built-in light theme is only guarded on its own surface: the dark theme
 * is a separate THEME_DARK, so a light-theme control placed on a dark container
 * is not an asserted surface.
 *
 * What stays QA-evidence-only: jsdom does not evaluate `:focus-visible` or
 * paint, so the rendered outline offset, the keyboard-focus heuristics and the
 * on-screen ring are verified in a real browser, not here. The tests read the
 * CSS custom properties and stylesheet rules antd and emotion emit for the
 * focus styles and apply the cascade (specificity, importance, order) to them.
 */
const TEXT_CONTRAST = 4.5;
const FOCUS_INDICATOR_CONTRAST = 3;

// Contrast of the dark theme on `master` before the light-theme change, taken
// from the real Theme class. A change must not go below these.
const DARK_FLOOR = {
  link: 5.18,
  error: 4.47,
  secondaryRest: 3.41,
  secondaryHover: 2.6,
  secondaryActive: 3.41,
};

const CONFIG_PATH = resolve(__dirname, '../../../../superset/config.py');

// The seed colors are read from the backend config, their only definition,
// so this test cannot drift from what the built-in themes actually ship.
const readSeedTokens = (startMarker: string, endMarker: string) => {
  const source = readFileSync(CONFIG_PATH, 'utf8');
  const block = source.slice(
    source.indexOf(startMarker),
    source.indexOf(endMarker),
  );
  return Object.fromEntries(
    [...block.matchAll(/^\s*"(color\w+)":\s*"(#[0-9a-fA-F]{6})"/gm)].map(
      ([, name, hex]) => [name, hex],
    ),
  );
};

const lightSeeds = readSeedTokens(
  '_THEME_DEFAULT_BASE: Theme = {',
  'THEME_DEFAULT: Theme = _THEME_DEFAULT_BASE',
);
// The dark base spreads the default tokens, so only explicit pins appear in
// its own block.
const darkSeeds = {
  ...lightSeeds,
  ...readSeedTokens(
    '_THEME_DARK_BASE: Theme = {',
    'THEME_DARK: Optional[Theme]',
  ),
};

const buildTheme = (
  token: Record<string, unknown>,
  algorithm: 'default' | 'dark' = 'default',
  components?: Record<string, unknown>,
) => Theme.fromConfig({ token, components, algorithm } as never);

const defaultTheme = buildTheme(lightSeeds);
const darkTheme = buildTheme(darkSeeds, 'dark');
const { theme: tokens } = defaultTheme;

const stripImportant = (value: string) =>
  value.replace('!important', '').trim();

// Contrast of `foreground` over `background`, flattening translucent colors
// onto `page` first.
const contrast = (
  foreground: string,
  background: string,
  page = tokens.colorBgContainer,
) => {
  const base = tinycolor(page).toRgb();
  const flatten = (color: string) => {
    const { r, g, b, a } = tinycolor(color).toRgb();
    return tinycolor({
      r: r * a + base.r * (1 - a),
      g: g * a + base.g * (1 - a),
      b: b * a + base.b * (1 - a),
    });
  };
  return tinycolor.readability(flatten(foreground), flatten(background));
};

const secondaryContrasts = (theme: Theme['theme']) => {
  const rest = getSecondaryButtonStyle(theme);
  const { '&:hover': hover, '&:active': active } =
    getSecondaryButtonHoverStyles(theme);
  const page = theme.colorBgContainer;
  return [rest, hover, active].map(({ color, backgroundColor }) =>
    contrast(stripImportant(color), stripImportant(backgroundColor), page),
  );
};

// Renders `element` under `theme` and returns the first antd root.
const renderRoot = (theme: Theme, element: ReactElement) => {
  const { container } = render(
    <theme.SupersetThemeProvider>{element}</theme.SupersetThemeProvider>,
  );
  return container.querySelector('[class*="ant-"]') as HTMLElement;
};

const cssVar = (root: HTMLElement, name: string) =>
  getComputedStyle(root).getPropertyValue(name).trim();

// The color of an antd `0 0 0 <width> <color>` active-shadow value.
const shadowColor = (shadow: string) =>
  shadow.match(/(rgba?\([^)]*\)|#[0-9a-fA-F]{3,8})/)?.[1] ?? '';

// Every style rule of the document, in cascade order, including the ones
// nested in grouping rules such as @media.
const collectStyleRules = (rules: CSSRule[]): CSSStyleRule[] =>
  rules.flatMap(rule =>
    (rule as CSSStyleRule).selectorText === undefined
      ? collectStyleRules(Array.from((rule as CSSGroupingRule).cssRules ?? []))
      : [rule as CSSStyleRule],
  );
const styleRules = () =>
  collectStyleRules(
    Array.from(document.styleSheets).flatMap(sheet =>
      Array.from((sheet as CSSStyleSheet).cssRules),
    ),
  );

// The declaration `property` of the first stylesheet rule whose selector
// matches `selectorPattern`.
const ruleDeclaration = (selectorPattern: RegExp, property: string) =>
  styleRules()
    .filter(rule => selectorPattern.test(rule.selectorText ?? ''))
    .map(rule => rule.style.getPropertyValue(property))
    .find(Boolean) ?? '';

// A CSS variable's value on `root`, following var() references to a color.
const resolveCssVar = (root: HTMLElement, name: string, depth = 0): string => {
  const value = cssVar(root, name);
  const reference = value.match(/^var\((--[\w-]+)\)$/);
  return reference && depth < 10
    ? resolveCssVar(root, reference[1], depth + 1)
    : value;
};

const splitSelectors = (selectorText: string) =>
  selectorText.split(/,(?![^(]*\))/).map(selector => selector.trim());

// Specificity of one selector as a single comparable number: `:where()` adds
// nothing and `:not(x)` counts as `x`.
const selectorRank = (selector: string) => {
  const bare = selector.replace(/:where\([^)]*\)/g, '');
  const ids = bare.match(/#[\w-]+/g)?.length ?? 0;
  const classes =
    bare.match(/\.[\w-]+|\[[^\]]*\]|(?<!:):(?!not\b|where\b)[\w-]+/g)?.length ??
    0;
  const types = bare.match(/(?:^|[\s>+~])[a-z][\w-]*/gi)?.length ?? 0;
  return ids * 1e6 + classes * 1e3 + types;
};

const declaredOutlineColor = (style: CSSStyleDeclaration) =>
  style.getPropertyValue('outline-color') ||
  style
    .getPropertyValue('outline')
    .match(/(rgba?\([^)]*\)|#[0-9a-fA-F]{3,8}|var\(--[\w-]+\))\s*$/)?.[1] ||
  '';

// The color of the outline `root` paints while keyboard-focused: the outline
// declaration of the matching `:focus-visible` rule that wins the cascade
// (importance, then specificity, then order), with var() resolved on `root`.
// jsdom cannot evaluate `:focus-visible`, so the pseudo-class is dropped before
// matching the element.
const focusOutlineColor = (root: HTMLElement) => {
  const candidates = styleRules().flatMap((rule, order) => {
    const declared = declaredOutlineColor(rule.style);
    if (!declared) {
      return [];
    }
    const important =
      rule.style.getPropertyPriority('outline-color') === 'important' ||
      rule.style.getPropertyPriority('outline') === 'important';
    return splitSelectors(rule.selectorText ?? '')
      .filter(selector => selector.includes(':focus-visible'))
      .filter(selector => {
        const target = selector
          .replace(/:where\([^)]*\)/g, '')
          .replace(/:focus-visible/g, '')
          .trim();
        try {
          return root.matches(target || '*');
        } catch {
          return false;
        }
      })
      .map(selector => ({
        important,
        rank: selectorRank(selector),
        order,
        color: declared.startsWith('var(')
          ? resolveCssVar(root, declared.slice(4, -1))
          : declared,
      }));
  });
  candidates.sort(
    (a, b) =>
      Number(a.important) - Number(b.important) ||
      a.rank - b.rank ||
      a.order - b.order,
  );
  return candidates.pop()?.color ?? '';
};

// Selectors of the style rules that read the CSS variable `name`.
const variableReaders = (name: string) =>
  styleRules()
    .filter(rule => rule.cssText.includes(`var(${name})`))
    .flatMap(rule => splitSelectors(rule.selectorText ?? ''));

const ringElements: [string, ReactElement, string][] = [
  ['Input', <Input key="input" />, '--ant-input-active-shadow'],
  [
    'InputNumber',
    <InputNumber key="number" />,
    '--ant-input-number-active-shadow',
  ],
  ['DatePicker', <DatePicker key="date" />, '--ant-date-picker-active-shadow'],
  // TimePicker renders the DatePicker internals; antd has no TimePicker slot.
  ['TimePicker', <TimePicker key="time" />, '--ant-date-picker-active-shadow'],
];

test('reads the seed colors from the backend config', () => {
  expect(Object.keys(lightSeeds)).toEqual(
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
  ['rest', 0],
  ['hover', 1],
  ['active', 2],
])('secondary button label meets 4.5:1 in the %s state', (_state, index) => {
  expect(secondaryContrasts(tokens)[index]).toBeGreaterThanOrEqual(
    TEXT_CONTRAST,
  );
});

test('Select focus ring meets 3:1 against the page background', async () => {
  const root = renderRoot(
    defaultTheme,
    <Select
      ariaLabel="Theme"
      options={[{ label: 'Light', value: 'light' }]}
      value="light"
    />,
  );
  // Tabbing to the Select applies antd's focused styles.
  await userEvent.tab();
  expect(root).toHaveClass('ant-select-focused');
  const ringRule = ruleDeclaration(
    /ant-select-outlined:not\(\.ant-select-disabled\)\.ant-select-focused$/,
    'box-shadow',
  );
  expect(ringRule).toContain('var(--ant-select-active-outline-color)');
  expect(
    contrast(
      cssVar(root, '--ant-select-active-outline-color'),
      tokens.colorBgContainer,
    ),
  ).toBeGreaterThanOrEqual(FOCUS_INDICATOR_CONTRAST);
});

test('Select keeps the 3:1 border correction and gets the focus ring', () => {
  const root = renderRoot(
    defaultTheme,
    <Select
      ariaLabel="Theme"
      options={[{ label: 'Light', value: 'light' }]}
      value="light"
    />,
  );
  // A second NonTextContrastProvider target for Select must not replace the
  // border target (components are keyed by name).
  expect(cssVar(root, '--ant-color-border')).toBe(tokens.colorTextTertiary);
  expect(
    contrast(
      cssVar(root, '--ant-select-active-outline-color'),
      tokens.colorBgContainer,
    ),
  ).toBeGreaterThanOrEqual(FOCUS_INDICATOR_CONTRAST);
});

test.each(ringElements)(
  '%s focus ring meets 3:1 against the page background',
  (_name, element, shadowVar) => {
    const root = renderRoot(defaultTheme, element);
    expect(
      contrast(shadowColor(cssVar(root, shadowVar)), tokens.colorBgContainer),
    ).toBeGreaterThanOrEqual(FOCUS_INDICATOR_CONTRAST);
  },
);

// The outline the focused control actually paints, whichever rule or token
// supplies it.
const focusOutlineContrast = (element: ReactElement) =>
  contrast(
    focusOutlineColor(renderRoot(defaultTheme, element)),
    tokens.colorBgContainer,
  );

test.each([
  'primary',
  'secondary',
  'tertiary',
  'dashed',
  'danger',
  'link',
] as const)(
  '%s Button focus outline meets 3:1 against the page background',
  buttonStyle => {
    expect(
      focusOutlineContrast(<Button buttonStyle={buttonStyle} />),
    ).toBeGreaterThanOrEqual(FOCUS_INDICATOR_CONTRAST);
  },
);

test('Switch focus outline meets 3:1 against the page background', () => {
  expect(focusOutlineContrast(<Switch />)).toBeGreaterThanOrEqual(
    FOCUS_INDICATOR_CONTRAST,
  );
});

// colorPrimaryBorder is the antd alias behind the outline, and also the pressed
// fill of filled and text buttons. The outline must therefore be recolored on
// the focus-visible state, not by overriding the alias for Button: these floors
// are today's pressed-state contrast of the primary label on that fill.
test.each([
  ['light', 'filled', defaultTheme, 2.08],
  ['light', 'text', defaultTheme, 3.42],
  ['dark', 'filled', darkTheme, 2.67],
  ['dark', 'text', darkTheme, 1.89],
] as const)(
  'pressed %s primary %s button keeps its label contrast',
  (_mode, variant, theme, floor) => {
    const root = renderRoot(
      theme,
      <Button buttonStyle="primary" color="primary" variant={variant} />,
    );
    expect(
      contrast(
        resolveCssVar(root, '--ant-btn-text-color-active'),
        resolveCssVar(root, '--ant-btn-bg-color-active'),
        theme.theme.colorBgContainer,
      ),
    ).toBeGreaterThanOrEqual(floor);
  },
);

// A component-scoped override of a ring token is only safe while antd reads it
// in focused styles alone. These pass today and fail if antd starts reading
// the token for another state.
test.each([
  ['Switch', <Switch key="s" />, '--ant-color-primary-border', /ant-switch/],
  [
    'Select',
    <Select key="s" ariaLabel="a" options={[]} />,
    '--ant-select-active-outline-color',
    /ant-select/,
  ],
  ...ringElements
    .filter(([name]) => name !== 'TimePicker')
    .map(
      ([name, element, shadowVar]) =>
        [name, element, shadowVar, /ant-/] as [
          string,
          ReactElement,
          string,
          RegExp,
        ],
    ),
])(
  '%s ring token is read by focused styles only',
  (_name, element, name, scope) => {
    renderRoot(defaultTheme, element);
    const readers = variableReaders(name).filter(selector =>
      scope.test(selector),
    );
    expect(readers.length).toBeGreaterThan(0);
    readers.forEach(selector => expect(selector).toMatch(/:focus|-focused/));
  },
);

// A theme's own values must keep winning over any default adjustment. These
// pass on the current defaults and must keep passing after a fix.
const OWN_COLOR = '#ff00ff';
const OWN_COLOR_2 = '#00ff00';
const sameColor = (actual: string, expected: string) =>
  tinycolor(actual).toHexString() === tinycolor(expected).toHexString();

test('keeps a theme-configured controlOutline and outline width', () => {
  const theme = buildTheme({
    ...lightSeeds,
    controlOutline: OWN_COLOR,
    controlOutlineWidth: 4,
  });
  const select = renderRoot(theme, <Select ariaLabel="a" options={[]} />);
  expect(
    sameColor(cssVar(select, '--ant-select-active-outline-color'), OWN_COLOR),
  ).toBe(true);
  expect(cssVar(select, '--ant-control-outline-width')).toBe('4px');
  ringElements.forEach(([, element, shadowVar]) => {
    const root = renderRoot(theme, element);
    const shadow = cssVar(root, shadowVar);
    expect(sameColor(shadowColor(shadow), OWN_COLOR)).toBe(true);
    expect(shadow).toContain('4px');
  });
});

test('keeps a component-configured Select ring color', () => {
  const theme = buildTheme(lightSeeds, 'default', {
    Select: { activeOutlineColor: OWN_COLOR_2 },
  });
  const root = renderRoot(theme, <Select ariaLabel="a" options={[]} />);
  expect(
    sameColor(cssVar(root, '--ant-select-active-outline-color'), OWN_COLOR_2),
  ).toBe(true);
});

test.each([
  ['global', { token: { colorPrimaryBorder: OWN_COLOR }, components: {} }],
  [
    'component',
    {
      token: {},
      components: {
        Button: { colorPrimaryBorder: OWN_COLOR },
        Switch: { colorPrimaryBorder: OWN_COLOR },
      },
    },
  ],
])('keeps a %s-configured outline color on Button and Switch', (_kind, own) => {
  const theme = buildTheme(
    { ...lightSeeds, ...own.token },
    'default',
    own.components,
  );
  [<Button key="b" buttonStyle="primary" />, <Switch key="s" />].forEach(
    element => {
      const root = renderRoot(theme, element);
      expect(
        sameColor(cssVar(root, '--ant-color-primary-border'), OWN_COLOR),
      ).toBe(true);
      // And it is the ring the control paints, not one drawn over it.
      expect(sameColor(focusOutlineColor(root), OWN_COLOR)).toBe(true);
    },
  );
});

test('themes rendered side by side do not share focus-ring values', () => {
  const own = buildTheme({ ...lightSeeds, controlOutline: OWN_COLOR });
  const { container } = render(
    <>
      <defaultTheme.SupersetThemeProvider>
        <Select ariaLabel="a" options={[]} />
      </defaultTheme.SupersetThemeProvider>
      <own.SupersetThemeProvider>
        <Select ariaLabel="b" options={[]} />
      </own.SupersetThemeProvider>
    </>,
  );
  const [first, second] = Array.from(
    container.querySelectorAll<HTMLElement>('.ant-select'),
  );
  expect(
    sameColor(cssVar(second, '--ant-select-active-outline-color'), OWN_COLOR),
  ).toBe(true);
  expect(
    sameColor(cssVar(first, '--ant-select-active-outline-color'), OWN_COLOR),
  ).toBe(false);
});

test('dark theme link and error text do not regress', () => {
  const { theme } = darkTheme;
  expect(
    contrast(theme.colorLink, theme.colorBgContainer),
  ).toBeGreaterThanOrEqual(DARK_FLOOR.link);
  expect(
    contrast(theme.colorError, theme.colorBgContainer),
  ).toBeGreaterThanOrEqual(DARK_FLOOR.error);
});

test('dark theme secondary button label does not regress', () => {
  const [rest, hover, active] = secondaryContrasts(darkTheme.theme);
  expect(rest).toBeGreaterThanOrEqual(DARK_FLOOR.secondaryRest);
  expect(hover).toBeGreaterThanOrEqual(DARK_FLOOR.secondaryHover);
  expect(active).toBeGreaterThanOrEqual(DARK_FLOOR.secondaryActive);
});

test.each([
  ['width only', { controlOutlineWidth: 4 }, {}],
  ['controlOutline only', { controlOutline: OWN_COLOR }, {}],
])('keeps a theme-configured ring source (%s)', (_kind, token, components) => {
  const theme = buildTheme({ ...lightSeeds, ...token }, 'default', components);
  const select = renderRoot(theme, <Select ariaLabel="a" options={[]} />);
  if ('controlOutlineWidth' in token) {
    expect(cssVar(select, '--ant-control-outline-width')).toBe('4px');
    ringElements.forEach(([, element, shadowVar]) => {
      expect(cssVar(renderRoot(theme, element), shadowVar)).toContain('4px');
    });
  } else {
    expect(
      sameColor(cssVar(select, '--ant-select-active-outline-color'), OWN_COLOR),
    ).toBe(true);
  }
});

test.each([
  ['Input', 'Input', '--ant-input-active-shadow'],
  ['InputNumber', 'InputNumber', '--ant-input-number-active-shadow'],
  ['DatePicker', 'DatePicker', '--ant-date-picker-active-shadow'],
  ['TimePicker', 'DatePicker', '--ant-date-picker-active-shadow'],
])(
  'keeps a component-configured %s active shadow',
  (name, componentKey, shadowVar) => {
    const own = `0 0 0 3px ${OWN_COLOR_2}`;
    const theme = buildTheme(lightSeeds, 'default', {
      [componentKey]: { activeShadow: own },
    });
    const [, element] = ringElements.find(([n]) => n === name) ?? [];
    expect(cssVar(renderRoot(theme, element as ReactElement), shadowVar)).toBe(
      own,
    );
  },
);

test.each([
  ['#707070 backgrounds', '#707070', 4.95],
  ['#8c8c8c backgrounds', '#8c8c8c', 3.36],
])(
  "secondary button label keeps today's contrast on configured %s",
  (_name, background, floor) => {
    // A theme that sets the three secondary backgrounds but not the labels:
    // the default label must not lose contrast against them (white on #707070
    // is 4.952, white on #8c8c8c is 3.363).
    const { theme } = buildTheme({
      ...lightSeeds,
      colorPrimary: '#ffffff',
      buttonSecondaryBg: background,
      buttonSecondaryHoverBg: background,
      buttonSecondaryActiveBg: background,
    });
    secondaryContrasts(theme).forEach(ratio =>
      expect(ratio).toBeGreaterThanOrEqual(floor),
    );
  },
);

// colorPrimaryHover / colorErrorHover also color outlined, text and ghost
// buttons and their borders, so overriding them to fix a solid hover fill would
// lower those contrasts. These pass today and pin that the aliases stay antd's.
test.each([
  ['light', defaultTheme],
  ['dark', darkTheme],
])('%s Button hover aliases are not overridden', (_mode, theme) => {
  const root = renderRoot(theme, <Button buttonStyle="tertiary" />);
  expect(
    sameColor(
      cssVar(root, '--ant-color-primary-hover'),
      theme.theme.colorPrimaryHover,
    ),
  ).toBe(true);
  expect(
    sameColor(
      cssVar(root, '--ant-color-error-hover'),
      theme.theme.colorErrorHover,
    ),
  ).toBe(true);
});

test('dark theme hover foregrounds of outlined and ghost buttons keep their contrast', () => {
  const darkRoot = renderRoot(darkTheme, <Button buttonStyle="tertiary" />);
  const dark = darkTheme.theme;
  // The dark theme on its own background (outlined/tertiary and danger buttons).
  expect(
    contrast(
      cssVar(darkRoot, '--ant-color-primary-hover'),
      dark.colorBgContainer,
    ),
  ).toBeGreaterThanOrEqual(5.6);
  expect(
    contrast(
      cssVar(darkRoot, '--ant-color-error-hover'),
      dark.colorBgContainer,
    ),
  ).toBeGreaterThanOrEqual(5.2);
});
