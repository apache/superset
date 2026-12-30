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
import '@testing-library/jest-dom';
import type { ComponentType, ReactNode } from 'react';
import { render as rtlRender, screen } from '@testing-library/react';
import { render } from '@superset-ui/core/spec';
import {
  supersetTheme,
  Theme,
  ThemeAlgorithm,
  ThemeProvider,
} from '@apache-superset/core/theme';
import { colord } from 'colord';
import {
  ColorSchemeEnum,
  Comparator,
  getColorFormatters,
  ObjectFormattingEnum,
} from '@superset-ui/chart-controls';
import { NumericCellRenderer } from '../src/renderers/NumericCellRenderer';

const renderCell = (horizontalAlign?: string) => {
  const params = {
    value: 42,
    valueFormatted: '42',
    node: { rowPinned: undefined, rowIndex: 0 },
    hasBasicColorFormatters: false,
    basicColorFormatters: [],
    col: {
      isNumeric: true,
      config: horizontalAlign ? { horizontalAlign } : {},
    },
    valueRange: undefined,
    alignPositiveNegative: false,
    colorPositiveNegative: false,
  } as unknown as Parameters<typeof NumericCellRenderer>[0];
  return render(<NumericCellRenderer {...params} />);
};

const collectInjectedCss = () =>
  Array.from(document.querySelectorAll('style'))
    .map(style => style.textContent ?? '')
    .join('\n');

test('applies an allowed horizontalAlign value from column config', () => {
  const { container } = renderCell('center');
  expect(container.firstChild).toHaveStyle({ justifyContent: 'center' });
});

test('does not compile a malicious horizontalAlign into the stylesheet', () => {
  const payload =
    'right;} & { position:fixed; top:0; left:0; width:100vw; height:100vh; z-index:99999; background:#fff url(https://attacker.example/beacon) }';
  const { container } = renderCell(payload);
  const css = collectInjectedCss();
  expect(css).not.toContain('position:fixed');
  expect(css).not.toContain('attacker.example');
  expect(container.firstChild).toHaveStyle({ justifyContent: 'left' });
});

const darkThemeObject = Theme.fromConfig({ algorithm: ThemeAlgorithm.DARK });

// The bars' tint: a theme color at 0x50 / 0xff alpha
const barTint = (color: string) =>
  colord(color)
    .alpha(0x50 / 0xff)
    .toRgbString();

const renderComparisonCell = (
  arrowColor: string,
  wrapper?: ComponentType<{ children: ReactNode }>,
) => {
  const params = {
    value: 42,
    valueFormatted: '42',
    node: { rowPinned: undefined, rowIndex: 0 },
    hasBasicColorFormatters: true,
    basicColorFormatters: [
      {
        sales: { arrowColor, mainArrow: '↑', backgroundColor: '' },
      },
    ],
    col: { isNumeric: true, metricName: 'sales', config: {} },
    valueRange: undefined,
    alignPositiveNegative: false,
    colorPositiveNegative: false,
  } as unknown as Parameters<typeof NumericCellRenderer>[0];
  return wrapper
    ? rtlRender(<NumericCellRenderer {...params} />, { wrapper })
    : render(<NumericCellRenderer {...params} />);
};

const renderBarCell = (
  value: number,
  wrapper?: ComponentType<{ children: ReactNode }>,
  colorPositiveNegative = true,
) => {
  const params = {
    value,
    valueFormatted: String(value),
    node: { rowPinned: undefined, rowIndex: 0 },
    hasBasicColorFormatters: false,
    basicColorFormatters: [],
    col: { isNumeric: true, config: {} },
    valueRange: [-100, 100],
    alignPositiveNegative: false,
    colorPositiveNegative,
  } as unknown as Parameters<typeof NumericCellRenderer>[0];
  return wrapper
    ? rtlRender(<NumericCellRenderer {...params} />, { wrapper })
    : render(<NumericCellRenderer {...params} />);
};

test('time-comparison arrows use the theme success and error colors', () => {
  renderComparisonCell(ColorSchemeEnum.Green);
  expect(screen.getByText('↑')).toHaveStyle({
    color: supersetTheme.colorSuccess,
  });
  screen.getByText('↑').remove();
  renderComparisonCell(ColorSchemeEnum.Red);
  expect(screen.getByText('↑')).toHaveStyle({
    color: supersetTheme.colorError,
  });
});

test('time-comparison arrows follow the dark theme', () => {
  const darkTheme = darkThemeObject.theme;
  expect(darkTheme.colorSuccess).not.toEqual(supersetTheme.colorSuccess);
  renderComparisonCell(
    ColorSchemeEnum.Green,
    darkThemeObject.SupersetThemeProvider,
  );
  expect(screen.getByText('↑')).toHaveStyle({ color: darkTheme.colorSuccess });
});

test('positive/negative bars use theme colors, not hardcoded rgba', () => {
  const { container: positive } = renderBarCell(10);
  const { container: negative } = renderBarCell(-10);
  const { container: darkNegative } = renderBarCell(
    -10,
    darkThemeObject.SupersetThemeProvider,
  );
  expect(positive.firstElementChild?.firstElementChild).toHaveStyle({
    backgroundColor: barTint(supersetTheme.colorSuccess),
  });
  expect(negative.firstElementChild?.firstElementChild).toHaveStyle({
    backgroundColor: barTint(supersetTheme.colorError),
  });
  expect(darkNegative.firstElementChild?.firstElementChild).toHaveStyle({
    backgroundColor: barTint(darkThemeObject.theme.colorError),
  });
});

test.each([10, -10])(
  'the bar of %s is a neutral theme color with "Color +/-" off',
  value => {
    const { container: light } = renderBarCell(value, undefined, false);
    const { container: dark } = renderBarCell(
      value,
      darkThemeObject.SupersetThemeProvider,
      false,
    );

    expect(light.firstElementChild?.firstElementChild).toHaveStyle({
      backgroundColor: supersetTheme.colorFill,
    });
    expect(dark.firstElementChild?.firstElementChild).toHaveStyle({
      backgroundColor: darkThemeObject.theme.colorFill,
    });
  },
);

test('positive/negative bars keep their tint for non-hex theme colors', () => {
  const customTheme = {
    ...supersetTheme,
    colorSuccess: '#0a0',
    colorError: 'rgb(200, 0, 0)',
  };
  const CustomThemeProvider = ({ children }: { children: ReactNode }) => (
    <ThemeProvider theme={customTheme}>{children}</ThemeProvider>
  );
  const bar = (value: number) =>
    renderBarCell(value, CustomThemeProvider).container.firstElementChild
      ?.firstElementChild as HTMLElement;

  expect(bar(10)).toHaveStyle({ backgroundColor: 'rgba(0, 170, 0, 0.314)' });
  expect(bar(-10)).toHaveStyle({ backgroundColor: 'rgba(200, 0, 0, 0.314)' });
});

const renderCellBarRuleCell = (
  value: number | string,
  overrides: Record<string, unknown> = {},
) => {
  const params = {
    value,
    valueFormatted: String(value),
    node: { rowPinned: undefined, rowIndex: 0, data: { sales: value } },
    hasBasicColorFormatters: false,
    basicColorFormatters: [],
    col: { key: 'sales', isNumeric: true, config: {} },
    valueRange: null,
    alignPositiveNegative: false,
    colorPositiveNegative: false,
    cellBarFormatters: [
      {
        column: 'sales',
        objectFormatting: ObjectFormattingEnum.CELL_BAR,
        getColorFromValue: (v: number) => (v > 50 ? '#FF0000' : undefined),
      },
    ],
    cellBarValueRange: [0, 200],
    ...overrides,
  } as unknown as Parameters<typeof NumericCellRenderer>[0];
  return render(<NumericCellRenderer {...params} />);
};

test('a Cell bars rule draws a bar on the cells it matches', () => {
  const { container } = renderCellBarRuleCell(100);
  const bar = container.firstElementChild?.firstElementChild as HTMLElement;
  expect(bar).toHaveStyle({ width: '50%', left: '0%' });
  expect(bar).toHaveStyle({ backgroundColor: 'rgba(255, 0, 0, 0.6)' });
  expect(screen.getByText('100')).toBeInTheDocument();
});

test('a Cell bars rule draws nothing on the cells it does not match', () => {
  const { container } = renderCellBarRuleCell(10);
  expect(container.firstElementChild?.children).toHaveLength(1);
  expect(container.firstElementChild?.firstElementChild).toHaveTextContent(
    '10',
  );
});

test('a Cell bars rule reads a numeric string as a magnitude', () => {
  const { container } = renderCellBarRuleCell('150.00', {
    cellBarFormatters: [
      {
        column: 'sales',
        objectFormatting: ObjectFormattingEnum.CELL_BAR,
        operator: '>',
        targetValue: 50,
        getColorFromValue: (v: unknown) =>
          typeof v === 'number' && v > 50 ? '#FF0000' : undefined,
      },
    ],
  });
  const bar = container.firstElementChild?.firstElementChild as HTMLElement;
  expect(bar).toHaveStyle({ width: '75%' });
});

test('a Cell bars rule with a second condition is matched against the row', () => {
  const { container } = renderCellBarRuleCell(100, {
    node: {
      rowPinned: undefined,
      rowIndex: 0,
      data: { sales: 100, region: 'EU' },
    },
    cellBarFormatters: [
      {
        column: 'sales',
        objectFormatting: ObjectFormattingEnum.CELL_BAR,
        getColorFromValue: () => undefined,
        getColorFromRow: (row: Record<string, unknown>) =>
          row.region === 'EU' ? '#FF0000' : undefined,
      },
    ],
  });
  const bar = container.firstElementChild?.firstElementChild as HTMLElement;
  expect(bar).toHaveStyle({ width: '50%' });
});

// A bar has no text of its own, so a first child holding the cell's text means
// no bar was drawn.

test('a Cell bars rule on a Main comparison column reads the prefixed row key', () => {
  // Time-comparison rows are keyed "Main sales" while the column id is "sales"
  const data = [{ 'Main sales': 100 }, { 'Main sales': 200 }];
  const cellBarFormatters = getColorFormatters(
    [
      {
        column: 'Main sales',
        columnFormatting: 'sales',
        objectFormatting: ObjectFormattingEnum.CELL_BAR,
        operator: Comparator.GreaterThan,
        targetValue: 50,
        colorScheme: '#FF0000',
      },
    ],
    data,
  );
  const { container } = renderCellBarRuleCell(100, {
    node: { rowPinned: undefined, rowIndex: 0, data: data[0] },
    cellBarFormatters,
  });
  const bar = container.firstElementChild?.firstElementChild as HTMLElement;
  expect(bar).toHaveStyle({ width: '50%' });
});

test('a Cell bars rule targeting another column is matched on its source column', () => {
  const cellBarFormatters = [
    {
      column: 'profit',
      columnFormatting: 'sales',
      objectFormatting: ObjectFormattingEnum.CELL_BAR,
      getColorFromValue: (v: number) => (v > 50 ? '#FF0000' : undefined),
    },
  ];
  const { container: matching } = renderCellBarRuleCell(10, {
    node: { rowPinned: undefined, data: { sales: 10, profit: 100 } },
    cellBarFormatters,
  });
  // The bar's length is the target cell's own value
  expect(matching.firstElementChild?.firstElementChild).toHaveStyle({
    width: '5%',
  });

  const { container: notMatching } = renderCellBarRuleCell(100, {
    node: { rowPinned: undefined, data: { sales: 100, profit: 10 } },
    cellBarFormatters,
  });
  expect(notMatching.firstElementChild?.firstElementChild).toHaveTextContent(
    '100',
  );
});

test('a two-condition Cell bars rule from getColorFormatters checks both conditions', () => {
  const data = [
    { sales: 100, profit: 5 },
    { sales: 100, profit: 50 },
  ];
  const cellBarFormatters = getColorFormatters(
    [
      {
        column: 'sales',
        objectFormatting: ObjectFormattingEnum.CELL_BAR,
        operator: Comparator.GreaterThan,
        targetValue: 50,
        colorScheme: '#FF0000',
        additionalCondition: {
          column: 'profit',
          operator: Comparator.GreaterThan,
          targetValue: 10,
        },
      },
    ],
    data,
  );
  const { container: onlyFirst } = renderCellBarRuleCell(100, {
    node: { rowPinned: undefined, data: data[0] },
    cellBarFormatters,
  });
  expect(onlyFirst.firstElementChild?.firstElementChild).toHaveTextContent(
    '100',
  );

  const { container: both } = renderCellBarRuleCell(100, {
    node: { rowPinned: undefined, data: data[1] },
    cellBarFormatters,
  });
  expect(both.firstElementChild?.firstElementChild).toHaveStyle({
    width: '50%',
  });
});

test('the last matching Cell bars rule wins', () => {
  const rule = (color: string) => ({
    column: 'sales',
    objectFormatting: ObjectFormattingEnum.CELL_BAR,
    getColorFromValue: () => color,
  });
  const { container } = renderCellBarRuleCell(100, {
    cellBarFormatters: [rule('#FF0000'), rule('#0000FF')],
  });
  expect(container.firstElementChild?.firstElementChild).toHaveStyle({
    backgroundColor: 'rgba(0, 0, 255, 0.6)',
  });
});

test('a matching Cell bars cell with no numeric reading draws no bar', () => {
  const { container } = renderCellBarRuleCell('N/A', {
    cellBarFormatters: [
      {
        column: 'sales',
        objectFormatting: ObjectFormattingEnum.CELL_BAR,
        getColorFromValue: () => '#FF0000',
      },
    ],
  });
  expect(container.firstElementChild?.firstElementChild).toHaveTextContent(
    'N/A',
  );
});

test('a matching Cell bars cell keeps its time-comparison arrow', () => {
  const { container } = renderCellBarRuleCell(100, {
    hasBasicColorFormatters: true,
    col: {
      key: 'Main sales',
      metricName: 'sales',
      isNumeric: true,
      config: {},
    },
    basicColorFormatters: [
      { sales: { mainArrow: '↑', arrowColor: ColorSchemeEnum.Green } },
    ],
  });
  expect(screen.getByText('↑')).toHaveStyle({
    color: supersetTheme.colorSuccess,
  });
  expect(container.firstElementChild?.firstElementChild).toHaveStyle({
    width: '50%',
  });
});
