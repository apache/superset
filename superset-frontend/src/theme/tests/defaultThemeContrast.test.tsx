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
  ContextType,
  ElementType,
  Key,
  memo,
  ReactElement,
  StrictMode,
  useContext,
} from 'react';
import { colord, extend, type RgbColor } from 'colord';
import namesPlugin from 'colord/plugins/names';
import { MemoryRouter } from 'react-router-dom';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { ConfigProvider } from 'antd';
import { userEvent } from '@superset-ui/core/spec';
import { Theme } from '@apache-superset/core/theme';
import { Button } from '@apache-superset/core/components';
import {
  getSecondaryButtonHoverStyles,
  getSecondaryButtonStyle,
} from '@apache-superset/core/components/Button';
import {
  DatePicker,
  InfoTooltip,
  Input,
  InputNumber,
  Popover,
  RawAntdTooltip,
  Select,
  Switch,
  TimePicker,
  Tooltip,
} from '@superset-ui/core/components';
import CrossLinksTooltip from 'src/components/ListView/CrossLinksTooltip';
import ToastPresenter from 'src/components/MessageToasts/ToastPresenter';
import { ToastType } from 'src/components/MessageToasts/types';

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
 * Each test states a requirement of the built-in themes. The `keeps ...`,
 * `does not regress` and `are not overridden` tests pin behavior that must be
 * preserved (theme-configured values winning, the border correction of
 * NonTextContrastProvider, the dark theme, the pressed state of filled and text
 * buttons).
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

// Contrast the built-in dark theme has with its pinned seeds, taken from the
// real Theme class. A change must not go below these.
const DARK_FLOOR = {
  link: 5.18,
  error: 4.47,
  secondaryRest: 3.41,
  secondaryHover: 2.6,
  secondaryActive: 3.41,
};

// The seed colors of the built-in themes, mirroring `_THEME_DEFAULT_BASE` and
// `_THEME_DARK_BASE` in `superset/config.py`, their only definition. They are
// written out here rather than read from that file because the frontend test
// image holds only the frontend tree; `test_theme_seed_colors_are_pinned` in
// `tests/unit_tests/config_test.py` pins the config to these same values, so a
// change on either side without the other turns that test red.
const lightSeeds = {
  colorPrimary: '#227e9a',
  colorLink: '#227e9a',
  colorError: '#d72338',
  colorWarning: '#fcc700',
  colorSuccess: '#5ac189',
  colorInfo: '#66bcfe',
  colorEditorSelection: '#fff5cf',
};
// The dark base spreads the default tokens and pins its own brand colors.
const darkSeeds = {
  ...lightSeeds,
  colorPrimary: '#2893B3',
  colorLink: '#2893B3',
  colorError: '#e04355',
  colorEditorSelection: '#5c4d1a',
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

// theme configs can use color names such as `white`
extend([namesPlugin]);

// `color` composited over the opaque color `base`, in the 8-bit channels a
// screen draws it in.
const flattenOver = (color: string, base: RgbColor): RgbColor => {
  const { r, g, b, a } = colord(color).toRgb();
  const channel = (value: number, under: number) =>
    Math.round(value * a + under * (1 - a));
  return {
    r: channel(r, base.r),
    g: channel(g, base.g),
    b: channel(b, base.b),
  };
};

// WCAG 2.2 relative luminance of an opaque color. Computed here rather than
// taken from colord, whose `contrast()` truncates the ratio to two decimals.
const relativeLuminance = ({ r, g, b }: RgbColor) => {
  const channel = (value: number) => {
    const part = value / 255;
    return part <= 0.03928 ? part / 12.92 : ((part + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b);
};

// Contrast of `foreground` over `background`: the background is composited over
// `page` when it is translucent, then the foreground over that background.
const contrast = (
  foreground: string,
  background: string,
  page = tokens.colorBgContainer,
) => {
  const surface = flattenOver(background, colord(page).toRgb());
  const [darker, lighter] = [
    relativeLuminance(flattenOver(foreground, surface)),
    relativeLuminance(surface),
  ].sort((first, second) => first - second);
  return (lighter + 0.05) / (darker + 0.05);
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

// A style rule together with the style queries it is nested in, which decide
// per element whether it applies.
type ConditionalRule = { rule: CSSStyleRule; queries: string[] };

// The `style(--custom-property: value)` query of a @container rule, if that is
// what it is; other grouping rules (@media, size queries) are flattened as they
// are, so they keep applying unconditionally.
const styleQueryOf = (rule: CSSRule) =>
  rule.cssText
    .slice(0, rule.cssText.indexOf('{'))
    .trim()
    .match(/^@container\s+(style\(.+\))$/)?.[1] ?? '';

// Every style rule of the document, in cascade order, including the ones
// nested in grouping rules such as @media.
const collectStyleRules = (
  rules: CSSRule[],
  queries: string[] = [],
): ConditionalRule[] =>
  rules.flatMap(rule => {
    if ((rule as CSSStyleRule).selectorText !== undefined) {
      return [{ rule: rule as CSSStyleRule, queries }];
    }
    const query = styleQueryOf(rule);
    return collectStyleRules(
      Array.from((rule as CSSGroupingRule).cssRules ?? []),
      query ? [...queries, query] : queries,
    );
  });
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
    .filter(({ rule }) => selectorPattern.test(rule.selectorText ?? ''))
    .map(({ rule }) => rule.style.getPropertyValue(property))
    .find(Boolean) ?? '';

// A CSS variable's value on `root` or the nearest ancestor that declares it.
const lookupCssVar = (root: HTMLElement, name: string) => {
  for (
    let element: HTMLElement | null = root;
    element;
    element = element.parentElement
  ) {
    const value = cssVar(element, name);
    if (value) {
      return value;
    }
  }
  return '';
};

// `value` with its var() references (and their fallbacks) resolved.
const resolveValue = (root: HTMLElement, value: string, depth = 0): string => {
  const reference = value
    .trim()
    .match(/^var\(\s*(--[\w-]+)\s*(?:,\s*(.+))?\)$/);
  return reference && depth < 10
    ? resolveValue(
        root,
        lookupCssVar(root, reference[1]) || reference[2] || '',
        depth + 1,
      )
    : value;
};

const resolveCssVar = (root: HTMLElement, name: string) =>
  resolveValue(root, `var(${name})`);

// Whether a `style(--custom-property: value)` query holds for an element. An
// unnamed style query asks the element's parent (every element is a style
// container), and a custom property is inherited, so this is the value of the
// nearest ancestor that declares it.
const styleQueryHolds = (element: HTMLElement, query: string) => {
  const asked = query.match(/^style\(\s*(--[\w-]+)\s*:\s*([^)]+?)\s*\)$/);
  const container = element.parentElement;
  return (
    !!asked && !!container && lookupCssVar(container, asked[1]) === asked[2]
  );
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

const COLOR_VALUE = /(rgba?\([^)]*\)|#[0-9a-fA-F]{3,8}|var\(--[\w-]+\))/;

type CascadeProperty = 'color' | 'background' | 'outline' | 'text-decoration';

// The value a style declaration gives `property`; for the color-bearing
// shorthands only the color part.
const declaredValue = (
  style: CSSStyleDeclaration,
  property: CascadeProperty,
) => {
  if (property === 'outline') {
    return (
      style.getPropertyValue('outline-color') ||
      style
        .getPropertyValue('outline')
        .match(new RegExp(`${COLOR_VALUE.source}\\s*$`))?.[1] ||
      ''
    );
  }
  if (property === 'background') {
    return (
      style.getPropertyValue('background-color') ||
      style.getPropertyValue('background').match(COLOR_VALUE)?.[1] ||
      ''
    );
  }
  if (property === 'text-decoration') {
    return (
      style.getPropertyValue('text-decoration') ||
      style.getPropertyValue('text-decoration-line')
    );
  }
  return style.getPropertyValue(property);
};

const STATE_PSEUDOS = [
  ':focus-visible',
  ':focus',
  ':hover',
  ':active',
  ':visited',
];
const statesOf = (selector: string) =>
  STATE_PSEUDOS.filter(state =>
    new RegExp(`${state}(?![\\w-])`).test(selector),
  );

// The value `root` ends up with for `property` while the pseudo-classes in
// `states` hold: the declaration of the matching rule that wins the cascade
// (importance, then specificity, then order), with var() resolved on the
// element and `inherit` / an unset color followed up the tree. jsdom cannot
// evaluate state pseudo-classes, so the ones in `states` are dropped before
// matching the element and rules naming any other state are ignored.
// `:where(x)` adds no specificity but still has to match, so it is matched as `x`.
const cascadedValue = (
  root: HTMLElement,
  property: CascadeProperty,
  states: string[] = [],
): string => {
  const candidates = styleRules().flatMap(({ rule, queries }, order) => {
    const declared = declaredValue(rule.style, property);
    if (!declared || !queries.every(query => styleQueryHolds(root, query))) {
      return [];
    }
    const important = ['', '-color', '-line'].some(
      suffix =>
        rule.style.getPropertyPriority(`${property}${suffix}`) === 'important',
    );
    return splitSelectors(rule.selectorText ?? '')
      .filter(selector => statesOf(selector).every(s => states.includes(s)))
      .filter(selector => {
        const target = statesOf(selector)
          .reduce(
            (text, state) =>
              text.replace(new RegExp(`${state}(?![\\w-])`, 'g'), ''),
            selector.replace(/:where\(([^)]*)\)/g, '$1'),
          )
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
        value: declared,
      }));
  });
  candidates.sort(
    (a, b) =>
      Number(a.important) - Number(b.important) ||
      a.rank - b.rank ||
      a.order - b.order,
  );
  const winner = candidates.pop()?.value ?? '';
  const inheritsColor =
    property === 'color' &&
    (!winner || /^(inherit|currentcolor)$/i.test(winner));
  if ((winner === 'inherit' || inheritsColor) && root.parentElement) {
    return cascadedValue(root.parentElement, property);
  }
  return resolveValue(root, winner);
};

// The color of the outline `root` paints while keyboard-focused.
const focusOutlineColor = (root: HTMLElement) =>
  cascadedValue(root, 'outline', [':focus-visible']);

// Selectors of the style rules that read the CSS variable `name`.
const variableReaders = (name: string) =>
  styleRules()
    .filter(({ rule }) => rule.cssText.includes(`var(${name})`))
    .flatMap(({ rule }) => splitSelectors(rule.selectorText ?? ''));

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

test('the built-in seed colors reach the resolved theme tokens', () => {
  expect(tokens.colorPrimary).toBe(lightSeeds.colorPrimary);
  expect(tokens.colorLink).toBe(lightSeeds.colorLink);
  expect(tokens.colorError).toBe(lightSeeds.colorError);
  expect(darkTheme.theme.colorPrimary).toBe(darkSeeds.colorPrimary);
  expect(darkTheme.theme.colorLink).toBe(darkSeeds.colorLink);
  expect(darkTheme.theme.colorError).toBe(darkSeeds.colorError);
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
// are the pressed-state contrast of the primary label on that fill with antd's
// own alias.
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
// in focused styles alone. These fail if antd starts reading the token for
// another state.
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

// A theme's own values must keep winning over any default adjustment.
const OWN_COLOR = '#ff00ff';
const OWN_COLOR_2 = '#00ff00';
// Compared without alpha: these cases assert which color a theme's own value
// wins with, and an 8-digit hex would make a translucent token differ from the
// same color drawn opaque.
const sameColor = (actual: string, expected: string) =>
  colord(actual).alpha(1).toHex() === colord(expected).alpha(1).toHex();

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

// antd also honours the ring aliases when they are configured for a single
// component, and TimePicker reads the DatePicker entry (it has no entry of its
// own). The correction must leave those rings, and the width they set, alone.
const RING_COMPONENTS: [string, string, string, Record<string, unknown>][] = [
  ['Input', 'Input', '--ant-input-active-shadow', { algorithm: true }],
  ['InputNumber', 'InputNumber', '--ant-input-number-active-shadow', {}],
  ['DatePicker', 'DatePicker', '--ant-date-picker-active-shadow', {}],
  ['TimePicker', 'DatePicker', '--ant-date-picker-active-shadow', {}],
];
const ringElement = (name: string) =>
  ringElements.find(([entryName]) => entryName === name)?.[1] as ReactElement;

test.each(RING_COMPONENTS)(
  'keeps a component-configured controlOutline and width on %s',
  (name, componentKey, shadowVar, extra) => {
    const theme = buildTheme(lightSeeds, 'default', {
      [componentKey]: {
        ...extra,
        controlOutline: OWN_COLOR,
        controlOutlineWidth: 5,
      },
    });
    const shadow = cssVar(renderRoot(theme, ringElement(name)), shadowVar);
    expect(sameColor(shadowColor(shadow), OWN_COLOR)).toBe(true);
    expect(shadow).toContain('5px');
  },
);

test.each(RING_COMPONENTS)(
  'honours a component-configured width on %s and still corrects the color',
  (name, componentKey, shadowVar) => {
    const theme = buildTheme(lightSeeds, 'default', {
      [componentKey]: { controlOutlineWidth: 5 },
    });
    const shadow = cssVar(renderRoot(theme, ringElement(name)), shadowVar);
    expect(shadow).toContain('5px');
    expect(
      contrast(shadowColor(shadow), tokens.colorBgContainer),
    ).toBeGreaterThanOrEqual(FOCUS_INDICATOR_CONTRAST);
  },
);

test('keeps a component-configured controlOutline and width on Select', () => {
  const theme = buildTheme(lightSeeds, 'default', {
    Select: { controlOutline: OWN_COLOR, controlOutlineWidth: 5 },
  });
  const select = renderRoot(theme, <Select ariaLabel="a" options={[]} />);
  expect(
    sameColor(cssVar(select, '--ant-select-active-outline-color'), OWN_COLOR),
  ).toBe(true);
  expect(cssVar(select, '--ant-control-outline-width')).toBe('5px');
});

test('honours a component-configured width on Select and still corrects the color', () => {
  const theme = buildTheme(lightSeeds, 'default', {
    Select: { controlOutlineWidth: 5 },
  });
  const select = renderRoot(theme, <Select ariaLabel="a" options={[]} />);
  expect(cssVar(select, '--ant-control-outline-width')).toBe('5px');
  expect(
    contrast(
      cssVar(select, '--ant-select-active-outline-color'),
      tokens.colorBgContainer,
    ),
  ).toBeGreaterThanOrEqual(FOCUS_INDICATOR_CONTRAST);
});

// antd ignores a TimePicker entry (its own TimePicker keeps antd's ring), so it
// is not honoured here either: the correction applies.
test('a TimePicker component entry is ignored, as antd ignores it', () => {
  const theme = buildTheme(lightSeeds, 'default', {
    TimePicker: { controlOutline: OWN_COLOR, controlOutlineWidth: 5 },
  });
  const shadow = cssVar(
    renderRoot(theme, ringElement('TimePicker')),
    '--ant-date-picker-active-shadow',
  );
  expect(sameColor(shadowColor(shadow), OWN_COLOR)).toBe(false);
  expect(shadow).toContain('2px');
  expect(
    contrast(shadowColor(shadow), tokens.colorBgContainer),
  ).toBeGreaterThanOrEqual(FOCUS_INDICATOR_CONTRAST);
});

test.each([
  ['#707070 backgrounds', '#707070', 4.95],
  ['#8c8c8c backgrounds', '#8c8c8c', 3.36],
])(
  'secondary button label does not lose contrast on configured %s',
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
// lower those contrasts. These pin that the aliases stay antd's.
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

// Links on the dark surfaces. antd's Tooltip and Superset's toasts draw
// colorBgSpotlight, a dark surface even in the light theme, and links there
// inherit the page's link color unless something says otherwise.
const LINK_TEXT = 'Read more';
const LINK_CONTRAST = 4.5;

type OpenLink = (theme: Theme) => Promise<HTMLElement>;

const withProvider = (theme: Theme, ui: ReactElement) =>
  render(<theme.SupersetThemeProvider>{ui}</theme.SupersetThemeProvider>);

const docsLink = <a href="#docs">{LINK_TEXT}</a>;

// Each entry renders a real path that puts an anchor on a spotlight surface.
// Markdown tooltips (WarningIconWithTooltip, ColumnOption, MetricOption) end up
// as the plain-anchor case: react-markdown cannot load under this jest setup
// (the tooltip keeps the raw source), so the anchor it renders is stood in for.
const spotlightLinks: [string, OpenLink][] = [
  [
    'Tooltip with a plain anchor',
    async theme => {
      withProvider(
        theme,
        <Tooltip open title={docsLink}>
          <span>trigger</span>
        </Tooltip>,
      );
      return screen.findByText(LINK_TEXT);
    },
  ],
  [
    'raw antd Tooltip',
    async theme => {
      withProvider(
        theme,
        <RawAntdTooltip open title={docsLink}>
          <span>trigger</span>
        </RawAntdTooltip>,
      );
      return screen.findByText(LINK_TEXT);
    },
  ],
  [
    'InfoTooltip',
    async theme => {
      withProvider(theme, <InfoTooltip tooltip={docsLink} />);
      await userEvent.hover(screen.getByRole('button'));
      return screen.findByText(LINK_TEXT);
    },
  ],
  [
    'CrossLinksTooltip',
    async theme => {
      withProvider(
        theme,
        <MemoryRouter>
          <CrossLinksTooltip
            show
            crossLinks={[{ to: '/dashboard/1', title: LINK_TEXT }]}
          >
            <span>trigger</span>
          </CrossLinksTooltip>
        </MemoryRouter>,
      );
      await userEvent.hover(screen.getByText('trigger'));
      return screen.findByText(LINK_TEXT);
    },
  ],
  [
    'HTML toast',
    async theme => {
      withProvider(
        theme,
        <ToastPresenter
          removeToast={() => undefined}
          toasts={[
            {
              id: 'archived',
              toastType: ToastType.Success,
              text: `Archived <a href="/archived/">${LINK_TEXT}</a>`,
              duration: 0,
              allowHtml: true,
            },
          ]}
        />,
      );
      return screen.findByText(LINK_TEXT);
    },
  ],
];

const SPOTLIGHT_SURFACE = '.ant-tooltip-container, .toast';
const surfaceOf = (link: HTMLElement) =>
  link.closest<HTMLElement>(SPOTLIGHT_SURFACE) as HTMLElement;

// Contrast of the link's color in `states` against the surface it sits on.
const linkOnSurface = (
  theme: Theme,
  link: HTMLElement,
  states: string[] = [],
) =>
  contrast(
    cascadedValue(link, 'color', states),
    cascadedValue(surfaceOf(link), 'background'),
    theme.theme.colorBgContainer,
  );

test.each(spotlightLinks)(
  '%s link meets 4.5:1 on the dark surface',
  async (_name, open) => {
    const link = await open(defaultTheme);
    expect(linkOnSurface(defaultTheme, link)).toBeGreaterThanOrEqual(
      LINK_CONTRAST,
    );
  },
);

test.each(spotlightLinks)(
  '%s link keeps 4.5:1 on the dark surface while hovered',
  async (_name, open) => {
    const link = await open(defaultTheme);
    expect(
      linkOnSurface(defaultTheme, link, [':hover']),
    ).toBeGreaterThanOrEqual(LINK_CONTRAST);
  },
);

// antd draws a focus ring for links inside its components, which includes
// tooltips; a toast is outside them and keeps the browser's default ring.
test.each(spotlightLinks.filter(([name]) => name !== 'HTML toast'))(
  '%s link keeps a 3:1 focus ring on the dark surface',
  async (_name, open) => {
    const link = await open(defaultTheme);
    expect(
      contrast(
        focusOutlineColor(link),
        cascadedValue(surfaceOf(link), 'background'),
        tokens.colorBgContainer,
      ),
    ).toBeGreaterThanOrEqual(FOCUS_INDICATOR_CONTRAST);
  },
);

// Without a link color that differs from the surrounding text, the link needs
// an underline to be told apart (WCAG 2.2 SC 1.4.1).
test.each(spotlightLinks)(
  '%s link stays distinguishable from the text around it',
  async (_name, open) => {
    const link = await open(defaultTheme);
    const surface = surfaceOf(link);
    const underlined = cascadedValue(link, 'text-decoration').includes(
      'underline',
    );
    const colorDifference = contrast(
      cascadedValue(link, 'color'),
      cascadedValue(surface, 'color'),
      tokens.colorBgContainer,
    );
    expect(underlined || colorDifference >= FOCUS_INDICATOR_CONTRAST).toBe(
      true,
    );
  },
);

const opener = (name: string): OpenLink => {
  const entry = spotlightLinks.find(([entryName]) => entryName === name);
  if (!entry) {
    throw new Error(`no spotlight link path named ${name}`);
  }
  return entry[1];
};

// A theme whose link color already reads on the dark surface keeps it there.
test('a link color that reads on the dark surface is kept', async () => {
  const readable = '#8fd0e8';
  const link = await opener('Tooltip with a plain anchor')(
    buildTheme({ ...lightSeeds, colorLink: readable }),
  );
  expect(sameColor(cascadedValue(link, 'color'), readable)).toBe(true);
});

// Translucent colors count over the surface they sit on. A hover color of 50%
// white scores 3.89:1 on the dark theme's tooltip surface, so it must not be
// kept just because opaque white would read; the surface's own light text does.
test('a translucent hover color that does not read on the dark surface is replaced', async () => {
  const theme = buildTheme(
    {
      ...darkSeeds,
      colorLink: '#ffffff',
      colorLinkHover: 'rgba(255, 255, 255, 0.5)',
    },
    'dark',
  );
  const link = await opener('CrossLinksTooltip')(theme);
  expect(linkOnSurface(theme, link, [':hover'])).toBeGreaterThanOrEqual(
    LINK_CONTRAST,
  );
});

// A theme with a light spotlight surface: replacing its link color with white
// would make it unreadable, so the theme's own color stays unless the surface's
// text color is strictly better.
test('a link on a light spotlight surface is never replaced by something worse', async () => {
  const surface = '#f5f5f5';
  const theme = buildTheme({ ...lightSeeds, colorBgSpotlight: surface });
  const link = await opener('Tooltip with a plain anchor')(theme);
  expect(linkOnSurface(theme, link)).toBeGreaterThanOrEqual(
    contrast(theme.theme.colorLink, surface, theme.theme.colorBgContainer),
  );
});

// A theme can give the Tooltip component its own palette (antd resolves
// components.Tooltip over the global tokens), which the global styles cannot
// see. Such a theme keeps its page link color on tooltips, as it had before
// the dark-surface rule: replacing it with a global color would score against
// the wrong surface.
const TOOLTIP_PALETTE = {
  light: { colorBgSpotlight: '#ffffff', colorTextLightSolid: '#111111' },
  dark: { colorBgSpotlight: '#001529', colorTextLightSolid: '#ffffff' },
};

const tooltipLinkContrasts = async (theme: Theme) => {
  const link = await opener('Tooltip with a plain anchor')(theme);
  return {
    actual: linkOnSurface(theme, link),
    own: contrast(
      theme.theme.colorLink,
      cascadedValue(surfaceOf(link), 'background'),
      theme.theme.colorBgContainer,
    ),
  };
};

test('a Tooltip configured with a light surface keeps a readable link', async () => {
  // A white link on the white surface would be 1.00:1; the page link color is
  // 4.65:1 on it.
  const { actual, own } = await tooltipLinkContrasts(
    buildTheme(lightSeeds, 'default', { Tooltip: TOOLTIP_PALETTE.light }),
  );
  expect(own).toBeGreaterThanOrEqual(LINK_CONTRAST);
  expect(actual).toBeGreaterThanOrEqual(own);
});

test('a Tooltip configured with a light surface keeps a readable link in the dark theme', async () => {
  // The dark theme's own tooltip surface is dark, so the page link color is
  // replaced there; on the configured white surface that would be 1.00:1,
  // while the page link color is 3.55:1.
  const { actual, own } = await tooltipLinkContrasts(
    buildTheme(darkSeeds, 'dark', { Tooltip: TOOLTIP_PALETTE.light }),
  );
  expect(actual).toBeGreaterThanOrEqual(own);
});

test('a Tooltip configured with a dark surface keeps a readable link in a light spotlight theme', async () => {
  const { actual, own } = await tooltipLinkContrasts(
    buildTheme({ ...lightSeeds, colorBgSpotlight: '#f5f5f5' }, 'default', {
      Tooltip: TOOLTIP_PALETTE.dark,
    }),
  );
  expect(actual).toBeGreaterThanOrEqual(own);
});

test.each([
  ['Tooltip colorBgSpotlight', { colorBgSpotlight: '#ffffff' }],
  ['Tooltip colorTextLightSolid', { colorTextLightSolid: '#111111' }],
])(
  'a configured %s alone keeps the page link color',
  async (_name, tokensSet) => {
    const theme = buildTheme(lightSeeds, 'default', { Tooltip: tokensSet });
    const link = await opener('Tooltip with a plain anchor')(theme);
    expect(sameColor(cascadedValue(link, 'color'), theme.theme.colorLink)).toBe(
      true,
    );
  },
);

// The rule is evaluated again when the theme is updated in place, even though
// the link color itself does not change.
test('the tooltip link rule follows an in-place theme update', async () => {
  const theme = buildTheme(lightSeeds);
  const link = await opener('Tooltip with a plain anchor')(theme);
  expect(sameColor(cascadedValue(link, 'color'), '#ffffff')).toBe(true);

  act(() => {
    theme.setConfig({
      token: lightSeeds,
      components: { Tooltip: TOOLTIP_PALETTE.light },
      algorithm: 'default',
    } as never);
  });

  expect(sameColor(cascadedValue(link, 'color'), theme.theme.colorLink)).toBe(
    true,
  );
});

// Themes nest (a dashboard theme under the app theme), and a tooltip belongs to
// the theme whose provider it is rendered under: its link must follow that
// theme's palette, not the other providers around it. antd's nested providers
// inherit their ancestors' component tokens, so a tooltip under a provider with
// a Tooltip palette is drawn on that palette whether or not its own theme sets
// one, and keeps the page link color.
const configuredLight = buildTheme(lightSeeds, 'default', {
  Tooltip: TOOLTIP_PALETTE.light,
});
type Nested = [name: string, levels: Theme[], corrected: boolean[]];
const NESTED: Nested[] = [
  [
    'default under default',
    [defaultTheme, buildTheme(lightSeeds)],
    [true, true],
  ],
  [
    'configured palette under default',
    [defaultTheme, configuredLight],
    [true, false],
  ],
  [
    'default under configured palette (inherits the palette)',
    [configuredLight, buildTheme(lightSeeds)],
    [false, false],
  ],
  ['dark under light', [defaultTheme, darkTheme], [true, true]],
  ['light under dark', [darkTheme, defaultTheme], [true, true]],
  [
    'light configured palette under dark',
    [darkTheme, configuredLight],
    [true, false],
  ],
  [
    'dark under light configured palette',
    [configuredLight, darkTheme],
    [false, false],
  ],
  [
    'default under configured under default',
    [defaultTheme, configuredLight, buildTheme(lightSeeds)],
    [true, false, false],
  ],
  [
    'configured under default under configured',
    [configuredLight, defaultTheme, configuredLight],
    [false, false, false],
  ],
];

// Renders one open Tooltip with a link, and a plain page link, per theme, each
// under its own provider and inside the previous one; `innerFirst` mounts the
// nested provider before the Tooltip of its parent. Returns the tooltip links
// and the page links, outermost first.
const renderNestedLinks = async (levels: Theme[], innerFirst: boolean) => {
  const level = (index: number): ReactElement => {
    const Provider = levels[index].SupersetThemeProvider;
    const tooltip = (
      <Tooltip
        key="tooltip"
        open
        title={<a href="#docs">{`${LINK_TEXT} ${index}`}</a>}
      >
        <span>{`trigger ${index}`}</span>
      </Tooltip>
    );
    const inner = index + 1 < levels.length ? level(index + 1) : null;
    return (
      <Provider key={index}>
        <a href="#page">{`page ${index}`}</a>
        {innerFirst ? [inner, tooltip] : [tooltip, inner]}
      </Provider>
    );
  };
  render(level(0));
  return {
    links: await Promise.all(
      levels.map((_, index) => screen.findByText(`${LINK_TEXT} ${index}`)),
    ),
    pageLinks: levels.map((_, index) => screen.getByText(`page ${index}`)),
  };
};

const NESTED_CASES = NESTED.flatMap(([name, levels, corrected]) => [
  [name, levels, corrected, false] as const,
  [`${name}, nested provider mounted first`, levels, corrected, true] as const,
]);

test.each(NESTED_CASES)(
  'tooltip links follow their own theme: %s',
  async (_name, levels, corrected, innerFirst) => {
    const { links, pageLinks } = await renderNestedLinks(
      [...levels],
      innerFirst,
    );
    links.forEach((link, index) => {
      const theme = levels[index];
      if (corrected[index]) {
        // The rule of the owning theme: readable at rest and hovered.
        expect(linkOnSurface(theme, link)).toBeGreaterThanOrEqual(
          LINK_CONTRAST,
        );
        expect(linkOnSurface(theme, link, [':hover'])).toBeGreaterThanOrEqual(
          LINK_CONTRAST,
        );
      } else {
        // A tooltip on a Tooltip palette keeps the page link color.
        expect(
          sameColor(
            cascadedValue(link, 'color'),
            cascadedValue(pageLinks[index], 'color'),
          ),
        ).toBe(true);
      }
    });
  },
);

test('toast links are unchanged by a nested Tooltip palette', async () => {
  const Inner = configuredLight.SupersetThemeProvider;
  withProvider(
    defaultTheme,
    <>
      <Inner>
        <Tooltip open title={docsLink}>
          <span>trigger</span>
        </Tooltip>
      </Inner>
      <ToastPresenter
        removeToast={() => undefined}
        toasts={[
          {
            id: 'archived',
            toastType: ToastType.Success,
            text: `Archived <a href="/archived/">${LINK_TEXT} toast</a>`,
            duration: 0,
            allowHtml: true,
          },
        ]}
      />
    </>,
  );
  const toastLink = await screen.findByText(`${LINK_TEXT} toast`);
  expect(sameColor(cascadedValue(toastLink, 'color'), '#ffffff')).toBe(true);
  expect(linkOnSurface(defaultTheme, toastLink)).toBeCloseTo(15.13, 1);
});

// A palette changed in place on the nested theme moves only its tooltips.
test('an in-place palette update on a nested theme leaves the outer tooltip alone', async () => {
  const outer = buildTheme(lightSeeds);
  const inner = buildTheme(lightSeeds);
  const {
    links: [outerLink, innerLink],
  } = await renderNestedLinks([outer, inner], false);
  expect(sameColor(cascadedValue(innerLink, 'color'), '#ffffff')).toBe(true);

  act(() => {
    inner.setConfig({
      token: lightSeeds,
      components: { Tooltip: TOOLTIP_PALETTE.light },
      algorithm: 'default',
    } as never);
  });

  expect(
    sameColor(cascadedValue(innerLink, 'color'), inner.theme.colorLink),
  ).toBe(true);
  expect(sameColor(cascadedValue(outerLink, 'color'), '#ffffff')).toBe(true);
});

// Toasts draw the global spotlight palette directly, so a Tooltip palette does
// not change their links.
test('a configured Tooltip palette does not change toast links', async () => {
  const link = await opener('HTML toast')(
    buildTheme(lightSeeds, 'default', { Tooltip: TOOLTIP_PALETTE.light }),
  );
  expect(sameColor(cascadedValue(link, 'color'), '#ffffff')).toBe(true);
});

// Without a Tooltip palette the rule is unchanged: white links on the dark
// surface, 15.13:1 in the light theme and 10.05:1 in the dark theme.
test.each([
  ['light', defaultTheme, 15.13],
  ['dark', darkTheme, 10.05],
])(
  'default %s theme tooltip links keep their contrast',
  async (_mode, theme, expected) => {
    const link = await opener('Tooltip with a plain anchor')(theme);
    expect(linkOnSurface(theme, link)).toBeCloseTo(expected, 1);
  },
);

// The dark theme's tooltip surface is a lighter grey than the light theme's;
// links there must not get less readable than the 2.83:1 the pinned dark seeds
// give on it.
test.each(spotlightLinks)(
  '%s link does not regress on the dark theme surface',
  async (_name, open) => {
    const link = await open(darkTheme);
    expect(linkOnSurface(darkTheme, link)).toBeGreaterThanOrEqual(2.83);
  },
);

// Links on light surfaces keep the theme's link colors: the page, a Popover,
// and a tooltip a caller restyles to a light surface of its own.
const lightSurfaceLinks: [string, OpenLink][] = [
  [
    'page',
    async theme => {
      withProvider(theme, docsLink);
      return screen.findByText(LINK_TEXT);
    },
  ],
  [
    'Popover',
    async theme => {
      withProvider(
        theme,
        <Popover open content={docsLink}>
          <span>trigger</span>
        </Popover>,
      );
      return screen.findByText(LINK_TEXT);
    },
  ],
  [
    'Tooltip restyled to a light surface',
    async theme => {
      withProvider(
        theme,
        <Tooltip
          open
          title={docsLink}
          styles={{
            container: {
              backgroundColor: theme.theme.colorBgContainer,
              color: theme.theme.colorText,
            },
          }}
        >
          <span>trigger</span>
        </Tooltip>,
      );
      return screen.findByText(LINK_TEXT);
    },
  ],
];

test.each(lightSurfaceLinks)(
  'link on a light surface (%s) keeps the theme link colors',
  async (_name, open) => {
    const link = await open(defaultTheme);
    expect(sameColor(cascadedValue(link, 'color'), tokens.colorLink)).toBe(
      true,
    );
    // Hover is the theme's hover color where antd styles the link, else unchanged.
    const hover = cascadedValue(link, 'color', [':hover']);
    expect(
      sameColor(hover, tokens.colorLinkHover) ||
        sameColor(hover, tokens.colorLink),
    ).toBe(true);
  },
);

// A Superset theme provider sits inside the host application's React tree (an
// embedding SDK's providers, a dashboard theme under the application theme),
// and antd replaces the whole `tooltip` configuration object of an ancestor
// ConfigProvider instead of merging its fields. Everything a caller configured
// there has to survive the theme provider; only the link-color class the
// provider owns is its to add, replace or remove.
const CALLER_TOOLTIP_CLASS = 'caller-tooltip';
const CALLER_CONTAINER_CLASS = 'caller-container';
const CALLER_SURFACE = '#fffbe6';

// The class the theme provider adds for the link colors. Namespaced so it can
// be told apart from the caller's classes and removed again; the emotion class
// that carries the colors shares the `superset-` cache prefix.
const SPOTLIGHT_LINK_CLASS = 'superset-spotlight-links';
// The class a theme puts on the tooltips it leaves with the page link color,
// which is what stops the correction of a theme around it.
const SPOTLIGHT_RESET_CLASS = 'superset-spotlight-reset';
const SPOTLIGHT_CLASS_PREFIX = 'superset-';

const callerTooltipConfig = {
  className: CALLER_TOOLTIP_CLASS,
  classNames: { container: CALLER_CONTAINER_CLASS },
  styles: { container: { backgroundColor: CALLER_SURFACE } },
  arrow: false,
  mouseEnterDelay: 0.3,
  mouseLeaveDelay: 0.4,
} as const;

// Both branches of the correction: a theme that gets the class, and one whose
// Tooltip palette opts out of it.
const TOOLTIP_BRANCHES: [string, Theme][] = [
  ['corrected', defaultTheme],
  ['Tooltip palette opted out', configuredLight],
];

const openTooltip = (
  <Tooltip open title={docsLink}>
    <span>trigger</span>
  </Tooltip>
);

const tooltipRootOf = (link: HTMLElement) =>
  link.closest<HTMLElement>('.ant-tooltip') as HTMLElement;

// The classes this provider owns, read from the class attribute so a class
// inherited twice is visible (a DOMTokenList collapses repeats).
const spotlightClassesOf = (root: HTMLElement) =>
  root.className
    .split(/\s+/)
    .filter(name => name.startsWith(SPOTLIGHT_CLASS_PREFIX));

const nestedProvider = (themes: Theme[], ui: ReactElement): ReactElement =>
  themes.reduceRight((inner, theme) => {
    const Provider = theme.SupersetThemeProvider;
    return <Provider>{inner}</Provider>;
  }, ui);

const withCallerTooltipConfig = (themes: Theme[], ui: ReactElement) =>
  render(
    <ConfigProvider tooltip={callerTooltipConfig}>
      {nestedProvider(themes, ui)}
    </ConfigProvider>,
  );

const expectCallerTooltipConfig = (link: HTMLElement) => {
  const root = tooltipRootOf(link);
  expect(root.classList.contains(CALLER_TOOLTIP_CLASS)).toBe(true);
  expect(root.querySelector('.ant-tooltip-arrow')).toBeNull();
  const container = link.closest<HTMLElement>(
    '.ant-tooltip-container',
  ) as HTMLElement;
  expect(container.classList.contains(CALLER_CONTAINER_CLASS)).toBe(true);
  expect(container.style.backgroundColor).toBe(
    colord(CALLER_SURFACE).toRgbString(),
  );
};

test.each(TOOLTIP_BRANCHES)(
  'an ancestor Tooltip configuration survives the theme provider (%s)',
  async (_name, theme) => {
    withCallerTooltipConfig([theme], openTooltip);
    expectCallerTooltipConfig(await screen.findByText(LINK_TEXT));
  },
);

test.each(TOOLTIP_BRANCHES)(
  'an ancestor Tooltip configuration survives three nested themes (%s)',
  async (_name, theme) => {
    withCallerTooltipConfig(
      [defaultTheme, configuredLight, theme],
      openTooltip,
    );
    expectCallerTooltipConfig(await screen.findByText(LINK_TEXT));
  },
);

// A behavioral option, not a class: with the configured trigger a bare click
// opens the tooltip, which antd's default hover trigger does not do.
test.each(TOOLTIP_BRANCHES)(
  "an ancestor's Tooltip trigger still opens the tooltip under the theme provider (%s)",
  async (_name, theme) => {
    render(
      <ConfigProvider tooltip={{ trigger: 'click' }}>
        {nestedProvider(
          [theme],
          <Tooltip title={docsLink}>
            <span>trigger</span>
          </Tooltip>,
        )}
      </ConfigProvider>,
    );
    fireEvent.click(screen.getByText('trigger'));
    expect(await screen.findByText(LINK_TEXT)).toBeInTheDocument();
  },
);

test('the link-color class is added next to the caller tooltip classes', async () => {
  withCallerTooltipConfig([defaultTheme], openTooltip);
  const root = tooltipRootOf(await screen.findByText(LINK_TEXT));
  expect(root.classList.contains(CALLER_TOOLTIP_CLASS)).toBe(true);
  expect(root.classList.contains(SPOTLIGHT_LINK_CLASS)).toBe(true);
});

test('a nested Tooltip palette removes the inherited link-color class and keeps the caller classes', async () => {
  withCallerTooltipConfig([defaultTheme, configuredLight], openTooltip);
  const root = tooltipRootOf(await screen.findByText(LINK_TEXT));
  expect(root.classList.contains(SPOTLIGHT_LINK_CLASS)).toBe(false);
  expect(root.classList.contains(SPOTLIGHT_RESET_CLASS)).toBe(true);
  // The boundary class and the emotion class that carries its value.
  expect(spotlightClassesOf(root)).toHaveLength(2);
  expect(root.classList.contains(CALLER_TOOLTIP_CLASS)).toBe(true);
});

// The nested theme's own colors take the place of the inherited class: the
// inherited one must not be kept beside them (their rules would compete by
// insertion order, not by owner).
test('a nested theme replaces the inherited link-color class instead of stacking it', async () => {
  const { links } = await renderNestedLinks([defaultTheme, darkTheme], false);
  links.forEach(link => {
    // The marker class and the emotion class that carries the colors.
    expect(spotlightClassesOf(tooltipRootOf(link))).toHaveLength(2);
  });
  const [outer, inner] = links.map(link => tooltipRootOf(link));
  expect(spotlightClassesOf(inner)).not.toEqual(spotlightClassesOf(outer));
});

// Everything else a caller configures on an ancestor ConfigProvider is read
// from React context by the components below it, so the theme provider must
// leave the whole configuration in place, not only the tooltip part of it.
test('the theme provider passes the other ConfigProvider settings through', () => {
  const getPopupContainer = () => document.body;
  const getTargetContainer = () => window;
  const callerSettings = {
    direction: 'rtl',
    componentSize: 'small',
    componentDisabled: true,
    virtual: false,
    popupMatchSelectWidth: false,
    variant: 'filled',
    csp: { nonce: 'caller-nonce' },
    getPopupContainer,
    getTargetContainer,
    form: { colon: false },
    input: { variant: 'borderless' },
    select: { className: 'caller-select' },
    button: { className: 'caller-button' },
    modal: { className: 'caller-modal' },
    popover: { className: 'caller-popover' },
    popconfirm: { className: 'caller-popconfirm' },
    alert: { className: 'caller-alert' },
    message: { className: 'caller-message' },
    notification: { className: 'caller-notification' },
    warning: { strict: false },
  } as const;

  let seen: ContextType<typeof ConfigProvider.ConfigContext> | undefined;
  let seenSize: string | undefined;
  let seenDisabled: boolean | undefined;
  function Probe() {
    seen = useContext(ConfigProvider.ConfigContext);
    const { componentSize, componentDisabled } = ConfigProvider.useConfig();
    seenSize = componentSize;
    seenDisabled = componentDisabled;
    return null;
  }

  render(
    <ConfigProvider {...callerSettings}>
      {nestedProvider([defaultTheme], <Probe />)}
    </ConfigProvider>,
  );

  expect(seenSize).toBe('small');
  expect(seenDisabled).toBe(true);
  const inherited = seen as unknown as Record<string, unknown>;
  (Object.keys(callerSettings) as (keyof typeof callerSettings)[]).forEach(
    key => {
      if (key === 'componentSize' || key === 'componentDisabled') {
        return;
      }
      expect(inherited[key]).toEqual(callerSettings[key]);
    },
  );
});

// A caller's locale reaches the components through the locale context, which
// this layer leaves alone; its copy in the antd configuration arrives intact
// too (antd marks a nested provider's locale as present with `exist`).
test('an ancestor locale survives the theme provider', () => {
  const locale = {
    locale: 'caller',
    Table: { filterTitle: 'Caller filter' },
    Empty: { description: 'Caller empty' },
  };
  let seen: ContextType<typeof ConfigProvider.ConfigContext> | undefined;
  function Probe() {
    seen = useContext(ConfigProvider.ConfigContext);
    return null;
  }
  render(
    <ConfigProvider locale={locale}>
      {nestedProvider([defaultTheme], <Probe />)}
    </ConfigProvider>,
  );
  expect(seen?.locale).toMatchObject(locale);
});

// A caller's text direction has to reach the tooltips too (antd marks the
// tooltip root with it).
test('an ancestor text direction still reaches the tooltip', async () => {
  render(
    <ConfigProvider direction="rtl">
      {nestedProvider([defaultTheme], openTooltip)}
    </ConfigProvider>,
  );
  const root = tooltipRootOf(await screen.findByText(LINK_TEXT));
  expect(root.classList.contains('ant-tooltip-rtl')).toBe(true);
});

// Strict mode mounts and renders twice; the class must not be duplicated.
test('the link-color class is applied once in strict mode', async () => {
  render(
    <StrictMode>{nestedProvider([defaultTheme], openTooltip)}</StrictMode>,
  );
  const link = await screen.findByText(LINK_TEXT);
  expect(spotlightClassesOf(tooltipRootOf(link))).toHaveLength(2);
  expect(linkOnSurface(defaultTheme, link)).toBeGreaterThanOrEqual(
    LINK_CONTRAST,
  );
});

// A caller can set antd's class prefix, which renames the tooltip classes the
// rule is written against.
test('a caller class prefix still gets the link colors', async () => {
  render(
    <ConfigProvider prefixCls="caller">
      {nestedProvider([defaultTheme], openTooltip)}
    </ConfigProvider>,
  );
  const link = await screen.findByText(LINK_TEXT);
  expect(
    contrast(
      cascadedValue(link, 'color'),
      cascadedValue(
        link.closest<HTMLElement>('.caller-tooltip-container') as HTMLElement,
        'background',
      ),
      tokens.colorBgContainer,
    ),
  ).toBeGreaterThanOrEqual(LINK_CONTRAST);
});

// antd's unique mode shares one popup between the tooltips of a provider; the
// theme provider establishes it again for its own subtree, and the tooltips it
// holds keep working and keep the caller's configuration.
test("an ancestor's unique tooltip mode keeps working under the theme provider", async () => {
  // Without a container background of the caller's, so that the correction
  // applies and a root the class failed to reach would show up.
  render(
    <ConfigProvider
      tooltip={{ className: CALLER_TOOLTIP_CLASS, arrow: false, unique: true }}
    >
      {nestedProvider([defaultTheme], openTooltip)}
    </ConfigProvider>,
  );
  const link = await screen.findByText(LINK_TEXT);
  expect(tooltipRootOf(link).classList.contains(CALLER_TOOLTIP_CLASS)).toBe(
    true,
  );
  expect(linkOnSurface(defaultTheme, link)).toBeGreaterThanOrEqual(
    LINK_CONTRAST,
  );
});

// antd keeps its tooltip configuration out of the components that render a
// Tooltip internally, so the link colors of a Popover (an elevated, light
// surface) are not touched by the class.
test('the link-color class does not reach a Popover', async () => {
  withProvider(
    defaultTheme,
    <Popover open content={docsLink}>
      <span>trigger</span>
    </Popover>,
  );
  const link = await screen.findByText(LINK_TEXT);
  const root = link.closest<HTMLElement>('.ant-popover') as HTMLElement;
  expect(root.classList.contains(SPOTLIGHT_LINK_CLASS)).toBe(false);
});

// The antd configuration is the context every component below the provider
// reads: a new object on each render would re-render all of them.
test('re-rendering the theme provider leaves the antd configuration untouched', () => {
  let renders = 0;
  const Probe = memo(() => {
    useContext(ConfigProvider.ConfigContext);
    renders += 1;
    return null;
  });
  const app = () => nestedProvider([defaultTheme], <Probe />);
  const { rerender } = render(app());
  expect(renders).toBe(1);
  rerender(app());
  rerender(app());
  expect(renders).toBe(1);
});

// A caller can portal popups next to their trigger instead of to the document
// body, which puts a tooltip rendered inside another tooltip's content inside
// the outer tooltip's own DOM. A tooltip's links belong to the theme that owns
// that tooltip, so the correction has to stop at the tooltip root nearest to
// the anchor however the roots nest in the DOM.
const localPopupContainer = (node: HTMLElement) =>
  node.parentElement as HTMLElement;

// What a level's link ends up with: the colors of the theme that owns its
// tooltip, or the page link color (a Tooltip palette, or a tooltip no Superset
// theme owns).
type LinkOwner = 'corrected' | 'page';

// One open Tooltip per theme, each rendered inside the previous tooltip's own
// content next to a link of its own, with the popups portalled locally.
const renderTooltipInTooltip = async (themes: Theme[]) => {
  const level = (index: number): ReactElement => {
    const Provider = themes[index].SupersetThemeProvider;
    const deeper = index + 1 < themes.length ? level(index + 1) : null;
    return (
      <Provider>
        <Tooltip
          open
          placement="right"
          title={
            <>
              <a href="#docs">{`${LINK_TEXT} ${index}`}</a>
              {deeper}
            </>
          }
        >
          <span>{`trigger ${index}`}</span>
        </Tooltip>
      </Provider>
    );
  };
  render(
    <ConfigProvider getPopupContainer={localPopupContainer}>
      {level(0)}
    </ConfigProvider>,
  );
  return Promise.all(
    themes.map((_, index) => screen.findByText(`${LINK_TEXT} ${index}`)),
  );
};

const expectLinkOwner = (theme: Theme, link: HTMLElement, owner: LinkOwner) => {
  if (owner === 'corrected') {
    expect(linkOnSurface(theme, link)).toBeGreaterThanOrEqual(LINK_CONTRAST);
    expect(linkOnSurface(theme, link, [':hover'])).toBeGreaterThanOrEqual(
      LINK_CONTRAST,
    );
  } else {
    expect(sameColor(cascadedValue(link, 'color'), theme.theme.colorLink)).toBe(
      true,
    );
    expect(linkOnSurface(theme, link)).toBeGreaterThanOrEqual(LINK_CONTRAST);
  }
};

// A theme nested under one with a Tooltip palette inherits that palette, so it
// keeps the page link color as well (the standalone nesting cases pin this).
const LOCAL_PORTAL: [string, Theme[], LinkOwner[]][] = [
  [
    'default inside default',
    [defaultTheme, buildTheme(lightSeeds)],
    ['corrected', 'corrected'],
  ],
  [
    'a Tooltip palette inside a default theme',
    [defaultTheme, configuredLight],
    ['corrected', 'page'],
  ],
  [
    'a dark theme inside a light one',
    [defaultTheme, darkTheme],
    ['corrected', 'corrected'],
  ],
  [
    'a default theme inside a Tooltip palette',
    [configuredLight, buildTheme(lightSeeds)],
    ['page', 'page'],
  ],
  [
    'a Tooltip palette between two default themes',
    [defaultTheme, configuredLight, buildTheme(lightSeeds)],
    ['corrected', 'page', 'page'],
  ],
];

test.each(LOCAL_PORTAL)(
  'tooltip links follow their own theme in a locally portalled popup: %s',
  async (_name, themes, owners) => {
    const links = await renderTooltipInTooltip([...themes]);
    links.forEach((link, index) =>
      expectLinkOwner(themes[index], link, owners[index]),
    );
  },
);

// A caller can give antd its own Tooltip configuration below the theme
// provider, which replaces the provider's: such tooltips are owned by no
// theme and keep the page link color, inside another tooltip as well.
test('a tooltip no theme owns keeps the page link color inside a corrected one', async () => {
  const Provider = defaultTheme.SupersetThemeProvider;
  render(
    <ConfigProvider getPopupContainer={localPopupContainer}>
      <Provider>
        <Tooltip
          open
          placement="right"
          title={
            <ConfigProvider tooltip={{ className: CALLER_TOOLTIP_CLASS }}>
              <Tooltip open placement="right" title={docsLink}>
                <span>inner trigger</span>
              </Tooltip>
            </ConfigProvider>
          }
        >
          <span>outer trigger</span>
        </Tooltip>
      </Provider>
    </ConfigProvider>,
  );
  const link = await screen.findByText(LINK_TEXT);
  expect(sameColor(cascadedValue(link, 'color'), tokens.colorLink)).toBe(true);
});

// Three roots deep, with the middle one owned by no theme: the innermost
// tooltip is the theme provider's again and keeps its correction.
test('a corrected tooltip inside a tooltip no theme owns keeps its correction', async () => {
  const Outer = defaultTheme.SupersetThemeProvider;
  const Inner = buildTheme(lightSeeds).SupersetThemeProvider;
  render(
    <ConfigProvider getPopupContainer={localPopupContainer}>
      <Outer>
        <Tooltip
          open
          placement="right"
          title={
            <ConfigProvider tooltip={{ className: CALLER_TOOLTIP_CLASS }}>
              <Tooltip
                open
                placement="right"
                title={
                  <Inner>
                    <Tooltip open placement="right" title={docsLink}>
                      <span>innermost trigger</span>
                    </Tooltip>
                  </Inner>
                }
              >
                <span>middle trigger</span>
              </Tooltip>
            </ConfigProvider>
          }
        >
          <span>outer trigger</span>
        </Tooltip>
      </Outer>
    </ConfigProvider>,
  );
  const link = await screen.findByText(LINK_TEXT);
  expect(linkOnSurface(defaultTheme, link)).toBeGreaterThanOrEqual(
    LINK_CONTRAST,
  );
});

// A palette given to a nested theme while it is mounted moves that tooltip's
// links to the page color and leaves the tooltip around it corrected.
test('an in-place palette update inside a locally portalled popup moves one level', async () => {
  const inner = buildTheme(lightSeeds);
  const [outerLink, innerLink] = await renderTooltipInTooltip([
    defaultTheme,
    inner,
  ]);
  expect(sameColor(cascadedValue(innerLink, 'color'), '#ffffff')).toBe(true);

  act(() => {
    inner.setConfig({
      token: lightSeeds,
      components: { Tooltip: TOOLTIP_PALETTE.light },
      algorithm: 'default',
    } as never);
  });

  expect(
    sameColor(cascadedValue(innerLink, 'color'), inner.theme.colorLink),
  ).toBe(true);
  expect(sameColor(cascadedValue(outerLink, 'color'), '#ffffff')).toBe(true);
});

// A tooltip a caller restyles with a background of its own sits on the
// caller's surface, inside another tooltip's popup as well.
test('a restyled tooltip inside a corrected one keeps the theme link colors', async () => {
  const Provider = defaultTheme.SupersetThemeProvider;
  render(
    <ConfigProvider getPopupContainer={localPopupContainer}>
      <Provider>
        <Tooltip
          open
          placement="right"
          title={
            <Tooltip
              open
              placement="right"
              title={docsLink}
              styles={{
                container: {
                  backgroundColor: tokens.colorBgContainer,
                  color: tokens.colorText,
                },
              }}
            >
              <span>inner trigger</span>
            </Tooltip>
          }
        >
          <span>outer trigger</span>
        </Tooltip>
      </Provider>
    </ConfigProvider>,
  );
  const link = await screen.findByText(LINK_TEXT);
  expect(sameColor(cascadedValue(link, 'color'), tokens.colorLink)).toBe(true);
});
