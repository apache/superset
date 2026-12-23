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
import {
  BoundUnit,
  Comparator,
  getTextColorForBackground,
  ObjectFormattingEnum,
  ColorSchemeEnum,
  getBasicColorStyle,
} from '@superset-ui/chart-controls';
import { supersetTheme } from '@apache-superset/core/theme';
import {
  act,
  render,
  screen,
  fireEvent,
  waitFor,
  within,
} from '@superset-ui/core/spec';
import { cloneDeep } from 'lodash-es';
import {
  type DataMask,
  type DataRecordValue,
  DatasourceType,
  QueryMode,
  TimeGranularity,
  SMART_DATE_ID,
  getTimeFormatterForGranularity,
  DateWithFormatter,
} from '@superset-ui/core';
import { CellProps, Column, HeaderProps } from 'react-table';
import DataTable from '../src/DataTable/DataTable';
import TableChart, { sanitizeHeaderId } from '../src/TableChart';
import { GenericDataType } from '@apache-superset/core/common';
import transformProps from '../src/transformProps';
import testData from './testData';
import { ProviderWrapper } from './testHelpers';
import { TableChartFormData, TableChartProps } from '../src/types';

// The bar's width is written into the rule its styled component emits, so
// reading that rule back is what tells a scaled bar apart from the full-width
// fallback band. Reading `style` instead would not work: the width is
// deliberately kept out of an inline style so dashboard CSS can still
// override the bar.
const barWidth = (bar: Element): number => {
  const rules = Array.from(document.styleSheets)
    .flatMap(sheet => {
      try {
        return Array.from(sheet.cssRules);
      } catch {
        return [];
      }
    })
    .filter(
      rule =>
        rule instanceof CSSStyleRule &&
        Array.from((bar as HTMLElement).classList).some(cls =>
          rule.selectorText.split(/[\s,>]+/).includes(`.${cls}`),
        ),
    );
  const width = rules
    .map(rule => (rule as CSSStyleRule).style.width)
    .find(value => value && value.endsWith('%'));
  // The rule under test only ever emits percentages, so a missing one means
  // the width declaration never reached the element.
  expect(width).toMatch(/%$/);
  return parseFloat(width!);
};

// Shared scaffolding for the cell-bar cases below: they all render one column
// of values and read back the bar each row drew, so a markup or config-shape
// change should not have to be chased through five copies of the same glue.
// `rule` takes an array for the cases that need a second rule alongside the
// cell bar — a background rule over the same column, most of the time.
const cellBarProps = ({
  values,
  showCellBars,
  rule,
  base = testData.raw,
}: {
  values: DataRecordValue[];
  showCellBars: boolean;
  rule: Record<string, unknown> | Record<string, unknown>[];
  base?: typeof testData.raw;
}) =>
  transformProps({
    ...base,
    queriesData: [
      {
        ...base.queriesData[0],
        colnames: ['num'],
        coltypes: [GenericDataType.Numeric],
        data: values.map(num => ({ num })),
      },
    ],
    rawFormData: {
      ...base.rawFormData,
      show_cell_bars: showCellBars,
      conditional_formatting: Array.isArray(rule) ? rule : [rule],
    },
  });

const cellBarRule = (over: Record<string, unknown> = {}) => ({
  colorScheme: '#ACE1C4',
  column: 'num',
  objectFormatting: ObjectFormattingEnum.CELL_BAR,
  ...over,
});

const renderCellBars = (props: ReturnType<typeof cellBarProps>) => {
  const { container } = render(
    ProviderWrapper({
      children: <TableChart {...props} sticky={false} />,
    }),
  );
  const rows = Array.from(container.querySelectorAll('tbody tr'));
  return {
    rows,
    bars: rows.map(row => row.querySelector('td div.cell-bar')),
  };
};

const expectValidAriaLabels = (container: HTMLElement) => {
  const allCells = container.querySelectorAll('tbody td');
  const cellsWithLabels = container.querySelectorAll(
    'tbody td[aria-labelledby]',
  );

  // Table must render data cells (catch empty table regression)
  expect(allCells.length).toBeGreaterThan(0);

  // ALL data cells must have aria-labelledby (no unlabeled cells)
  expect(cellsWithLabels.length).toBe(allCells.length);

  // ALL aria-labelledby values should be valid
  cellsWithLabels.forEach(cell => {
    const labelledBy = cell.getAttribute('aria-labelledby');
    expect(labelledBy).not.toBeNull();
    expect(labelledBy).toEqual(expect.stringMatching(/\S/));
    const labelledByValue = labelledBy as string;
    expect(labelledByValue).not.toMatch(/\s/);
    expect(labelledByValue).not.toMatch(/[%#△]/);
    const referencedHeader = container.querySelector(
      `#${CSS.escape(labelledByValue)}`,
    );
    expect(referencedHeader).toBeTruthy();
  });
};

test.each(
  [DatasourceType.Table, DatasourceType.SemanticView].flatMap(datasourceType =>
    (['sort', 'search', 'filters'] as const).flatMap(change =>
      [2, 3].map(page => [datasourceType, change, page] as const),
    ),
  ),
)(
  '%s Table resets paging after a %s change from page %s',
  async (datasourceType, change, startingPage) => {
    const records = Array.from({ length: 30 }, (_, index) => ({
      name: `User ${String(index + 1).padStart(2, '0')}`,
      sum__num: index + 1,
    }));
    const setDataMask = jest.fn();
    const renderChart = (
      rows = records,
      formData: Partial<TableChartFormData> = {},
    ) => (
      <ProviderWrapper>
        <TableChart
          {...transformProps({
            ...testData.basic,
            datasource: { ...testData.basic.datasource, type: datasourceType },
            rawFormData: {
              ...testData.basic.rawFormData,
              datasource: `1__${datasourceType}`,
              page_length: 10,
              include_search: true,
              metrics: ['sum__num'],
              groupby: ['name'],
              ...formData,
            },
            queriesData: [
              {
                ...testData.basic.queriesData[0],
                colnames: ['name', 'sum__num'],
                coltypes: [GenericDataType.String, GenericDataType.Numeric],
                data: rows,
              },
            ],
            hooks: { setDataMask },
          })}
          sticky={false}
        />
      </ProviderWrapper>
    );
    const { container, rerender } = render(renderChart());
    const goToLaterPage = () => {
      // jsdom does not measure the pagination bar's sticky height.
      fireEvent.click(
        container.querySelector(`button[aria-label="${startingPage}"]`)!,
      );
      expect(container.querySelector('li.active button')).toHaveTextContent(
        String(startingPage),
      );
    };
    const expectFirstPage = async () => {
      await waitFor(() =>
        expect(container.querySelector('li.active button')).toHaveTextContent(
          '1',
        ),
      );
    };

    goToLaterPage();
    rerender(renderChart(records.map(row => ({ ...row }))));
    expect(container.querySelector('li.active button')).toHaveTextContent(
      String(startingPage),
    );
    expect(
      screen.getByText(`User ${startingPage === 2 ? '11' : '21'}`),
    ).toBeInTheDocument();

    if (change === 'sort') {
      fireEvent.click(
        within(container.querySelector('thead')!).getByText('name'),
      );
    } else if (change === 'search') {
      fireEvent.change(screen.getByRole('textbox'), { target: { value: '1' } });
    } else {
      rerender(
        renderChart(records.slice(0, 20), {
          extra_form_data: {
            filters: [
              {
                col: 'name',
                op: 'IN',
                val: records.slice(0, 20).map(row => row.name),
              },
            ],
          },
        }),
      );
    }
    await expectFirstPage();
    const firstRow = { sort: 'User 30', search: 'User 10', filters: 'User 01' }[
      change
    ];
    expect(screen.getByText(firstRow)).toBeInTheDocument();
  },
);

test.each([
  [DatasourceType.Table, 'refresh'],
  [DatasourceType.SemanticView, 'refresh'],
  [DatasourceType.Table, 'filters'],
  [DatasourceType.SemanticView, 'filters'],
] as const)(
  '%s Table distinguishes same-question refresh from changed filters (%s)',
  async (datasourceType, change) => {
    const records = Array.from({ length: 30 }, (_, index) => ({
      name: `User ${index + 1}`,
      sum__num: index,
    }));
    const setDataMask = jest.fn();
    const renderChart = (
      rows = records,
      extra: Partial<TableChartFormData> = {},
    ) => (
      <ProviderWrapper>
        <TableChart
          {...transformProps({
            ...testData.basic,
            datasource: { ...testData.basic.datasource, type: datasourceType },
            rawFormData: {
              ...testData.basic.rawFormData,
              datasource: `1__${datasourceType}`,
              page_length: 10,
              metrics: ['sum__num'],
              groupby: ['name'],
              ...extra,
            },
            queriesData: [
              {
                ...testData.basic.queriesData[0],
                colnames: ['name', 'sum__num'],
                coltypes: [GenericDataType.String, GenericDataType.Numeric],
                data: rows,
              },
            ],
            hooks: { setDataMask },
          })}
          sticky={false}
        />
      </ProviderWrapper>
    );
    const { container, rerender } = render(renderChart());
    fireEvent.click(container.querySelector('button[aria-label="2"]')!);
    expect(screen.getByText('User 11')).toBeInTheDocument();
    const refreshed = records.map(row => ({
      ...row,
      sum__num: row.sum__num + 100,
    }));
    if (change === 'refresh') {
      rerender(renderChart(refreshed));
      expect(container.querySelector('li.active button')).toHaveTextContent(
        '2',
      );
      expect(screen.getByText('User 11')).toBeInTheDocument();
    } else {
      rerender(
        renderChart(records, {
          extra_form_data: { filters: [{ col: 'name', op: 'IS NOT NULL' }] },
        }),
      );
      await waitFor(() =>
        expect(container.querySelector('li.active button')).toHaveTextContent(
          '1',
        ),
      );
      expect(screen.getByText('User 1')).toBeInTheDocument();
    }
  },
);

test.each([DatasourceType.Table, DatasourceType.SemanticView])(
  '%s Table resets server pagination when sorting',
  datasourceType => {
    const setDataMask = jest.fn();
    const props = transformProps({
      ...testData.basic,
      datasource: { ...testData.basic.datasource, type: datasourceType },
      rawFormData: {
        ...testData.basic.rawFormData,
        datasource: `1__${datasourceType}`,
        server_pagination: true,
        server_page_length: 10,
      },
      ownState: { currentPage: 2, pageSize: 10 },
      hooks: { setDataMask },
    });
    const { container } = render(
      <ProviderWrapper>
        <TableChart {...props} sticky={false} />
      </ProviderWrapper>,
    );
    fireEvent.click(
      within(container.querySelector('thead')!).getByText('name'),
    );
    expect(setDataMask).toHaveBeenLastCalledWith(
      expect.objectContaining({
        ownState: expect.objectContaining({
          currentPage: 0,
          pageSize: 10,
          sortBy: expect.any(Array),
        }),
      }),
    );
  },
);

test.each([DatasourceType.Table, DatasourceType.SemanticView])(
  '%s Table resets the server page when changing the search column',
  async datasourceType => {
    const setDataMask = jest.fn();
    const props = transformProps({
      ...testData.basic,
      datasource: { ...testData.basic.datasource, type: datasourceType },
      rawFormData: {
        ...testData.basic.rawFormData,
        datasource: `1__${datasourceType}`,
        server_pagination: true,
        include_search: true,
        server_page_length: 10,
      },
      queriesData: [
        {
          ...testData.basic.queriesData[0],
          colnames: ['name', 'city'],
          coltypes: [GenericDataType.String, GenericDataType.String],
          data: [{ name: 'Michael', city: 'Paris' }],
        },
      ],
      ownState: {
        currentPage: 2,
        pageSize: 10,
        searchColumn: 'name',
        searchText: 'Mich',
      },
      hooks: { setDataMask },
    });
    render(
      <ProviderWrapper>
        <TableChart {...props} sticky={false} />
      </ProviderWrapper>,
    );
    fireEvent.mouseDown(screen.getByRole('combobox'));
    fireEvent.click(
      await screen.findByText('city', {
        selector: '.ant-select-item-option-content',
      }),
    );
    expect(setDataMask).toHaveBeenLastCalledWith(
      expect.objectContaining({
        ownState: expect.objectContaining({
          currentPage: 0,
          pageSize: 10,
          searchColumn: 'city',
          searchText: '',
        }),
      }),
    );
  },
);

test.each([
  [
    'the limited download when there are more records than the row limit',
    { show_total_records: true },
    { rowcount: 100000, total_rowcount: 312400 },
    'Total rows: 312,400 · Columns: N (row limit: 100,000)',
  ],
  [
    'only the total when every record fits the row limit',
    { show_total_records: true },
    { rowcount: 2591, total_rowcount: 2591 },
    'Total rows: 2,591 · Columns: N',
  ],
  [
    'the limited count when the source returns no total',
    { show_total_records: true },
    { rowcount: 2591 },
    null,
  ],
  [
    'nothing without server pagination',
    { show_total_records: true, server_pagination: false },
    { rowcount: 2591, total_rowcount: 2591 },
    null,
  ],
  [
    'nothing when the setting is off',
    {},
    { rowcount: 2591, total_rowcount: 2591 },
    null,
  ],
])('total rows and columns shows %s', (_, formData, count, expected) => {
  const props = transformProps({
    ...testData.basic,
    rawFormData: {
      ...testData.basic.rawFormData,
      server_pagination: true,
      server_page_length: 10,
      ...formData,
    },
    queriesData: [
      testData.basic.queriesData[0],
      { ...testData.basic.queriesData[0], data: [count] },
    ],
  });
  const { container } = render(
    <ProviderWrapper>
      <TableChart {...props} sticky={false} />
    </ProviderWrapper>,
  );
  const columnCount = container.querySelectorAll('thead th').length;
  expect(columnCount).toBeGreaterThan(1);
  expect(
    container.querySelector('.dt-total-records')?.textContent ?? null,
  ).toBe(expected?.replace('N', String(columnCount)) ?? null);
});

test('sanitizeHeaderId should sanitize percent sign', () => {
  expect(sanitizeHeaderId('%pct_nice')).toBe('percentpct_nice');
});

test('sanitizeHeaderId should sanitize hash/pound sign', () => {
  expect(sanitizeHeaderId('# metric_1')).toBe('hash_metric_1');
});

test('sanitizeHeaderId should sanitize delta symbol', () => {
  expect(sanitizeHeaderId('△ delta')).toBe('delta_delta');
});

test('sanitizeHeaderId should replace spaces with underscores', () => {
  expect(sanitizeHeaderId('Main metric_1')).toBe('Main_metric_1');
  expect(sanitizeHeaderId('multiple  spaces')).toBe('multiple_spaces');
});

test('sanitizeHeaderId should handle multiple special characters', () => {
  expect(sanitizeHeaderId('% #△ test')).toBe('percent_hashdelta_test');
  expect(sanitizeHeaderId('% # △ test')).toBe('percent_hash_delta_test');
});

test('sanitizeHeaderId should preserve alphanumeric, underscore, and hyphen', () => {
  expect(sanitizeHeaderId('valid-name_123')).toBe('valid-name_123');
});

test('sanitizeHeaderId should replace other special characters with underscore', () => {
  expect(sanitizeHeaderId('col@name!test')).toBe('col_name_test');
  expect(sanitizeHeaderId('test.column')).toBe('test_column');
});

test('sanitizeHeaderId should handle edge cases', () => {
  expect(sanitizeHeaderId('')).toBe('');
  expect(sanitizeHeaderId('simple')).toBe('simple');
});

test('sanitizeHeaderId should collapse consecutive underscores', () => {
  expect(sanitizeHeaderId('test @@ space')).toBe('test_space');
  expect(sanitizeHeaderId('col___name')).toBe('col_name');
  expect(sanitizeHeaderId('a  b  c')).toBe('a_b_c');
  expect(sanitizeHeaderId('test@@name')).toBe('test_name');
});

test('sanitizeHeaderId should remove leading underscores', () => {
  expect(sanitizeHeaderId('@col')).toBe('col');
  expect(sanitizeHeaderId('!revenue')).toBe('revenue');
  expect(sanitizeHeaderId('@@test')).toBe('test');
  expect(sanitizeHeaderId('   leading_spaces')).toBe('leading_spaces');
});

test('sanitizeHeaderId should remove trailing underscores', () => {
  expect(sanitizeHeaderId('col@')).toBe('col');
  expect(sanitizeHeaderId('revenue!')).toBe('revenue');
  expect(sanitizeHeaderId('test@@')).toBe('test');
  expect(sanitizeHeaderId('trailing_spaces   ')).toBe('trailing_spaces');
});

test('sanitizeHeaderId should remove leading and trailing underscores', () => {
  expect(sanitizeHeaderId('@col@')).toBe('col');
  expect(sanitizeHeaderId('!test!')).toBe('test');
  expect(sanitizeHeaderId('  spaced  ')).toBe('spaced');
  expect(sanitizeHeaderId('@@multiple@@')).toBe('multiple');
});

test('sanitizeHeaderId should handle inputs with only special characters', () => {
  expect(sanitizeHeaderId('@')).toBe('');
  expect(sanitizeHeaderId('@@')).toBe('');
  expect(sanitizeHeaderId('   ')).toBe('');
  expect(sanitizeHeaderId('!@$')).toBe('');
  expect(sanitizeHeaderId('!@#$')).toBe('hash'); // # is replaced with 'hash' (semantic replacement)
  // Semantic replacements produce readable output even when alone
  expect(sanitizeHeaderId('%')).toBe('percent');
  expect(sanitizeHeaderId('#')).toBe('hash');
  expect(sanitizeHeaderId('△')).toBe('delta');
  expect(sanitizeHeaderId('% # △')).toBe('percent_hash_delta');
});

test('transformProps retains percentage rules with automatic bounds under server pagination', () => {
  const transformedProps = transformProps({
    ...testData.basic,
    rawFormData: {
      ...testData.basic.rawFormData,
      server_pagination: true,
      conditional_formatting: [
        {
          column: 'sum__num',
          operator: Comparator.None,
          colorScheme: '#FF0000',
          useGradient: true,
          boundUnit: BoundUnit.Percent,
          minBound: 0,
          maxBound: 200,
        },
      ],
    },
  });

  expect(transformedProps.columnColorFormatters).toHaveLength(1);
  const formatter = transformedProps.columnColorFormatters?.[0];
  expect(formatter?.column).toBe('sum__num');
  expect(formatter?.getColorFromValue(2467)).toBe('#FF000000');
  expect(formatter?.getColorFromValue(2467063)).toBe('#FF0000FF');
});

test('defaults header groups to an empty list', () => {
  const props = { ...transformProps(testData.basic) };
  delete (props as { headerGroups?: unknown }).headerGroups;

  const { container } = render(<TableChart {...props} sticky={false} />);
  expect(container.querySelector('table')).toBeInTheDocument();
  expect(
    Array.from(container.querySelectorAll('thead th')).some(
      th => th.textContent === 'Metrics',
    ),
  ).toBe(false);
});

test('renders time comparison grouping headers without configured header groups', () => {
  const props = {
    ...transformProps(testData.comparison),
    headerGroups: [],
  };

  const { container } = render(<TableChart {...props} sticky={false} />);
  const groupRow = container.querySelector('thead tr');
  expect(groupRow).toBeInTheDocument();
  expect(groupRow?.textContent).toMatch(/metric_1|Metric/);
  expect(container.querySelector('.anticon-minus-circle')).toBeInTheDocument();
});

test('does not show a comparison hide toggle when a group spans mixed comparison keys', () => {
  const base = transformProps(testData.comparison);
  const mainColumn = base.columns.find(column => column.label === 'Main');
  const hashColumns = base.columns.filter(column => column.label === '#');
  if (!mainColumn || hashColumns.length < 2) {
    throw new Error('expected Main and hash columns for two metrics');
  }

  const props = {
    ...base,
    headerGroups: [
      {
        id: 'mixed',
        label: 'Mixed',
        columns: [mainColumn.key, hashColumns[1].key],
      },
    ],
  };

  const { container } = render(<TableChart {...props} sticky={false} />);
  const mixedHeader = Array.from(container.querySelectorAll('thead th')).find(
    header => header.textContent === 'Mixed',
  );

  expect(mixedHeader).toBeDefined();
  expect(mixedHeader?.querySelector('.anticon-minus-circle')).toBeNull();
});

test('does not hide a dimension whose name starts with a comparison prefix', () => {
  const base = transformProps(testData.comparison);
  const hashColumn = base.columns.find(column => column.label === '#');
  if (!hashColumn) {
    throw new Error('expected a comparison hash column');
  }

  const props = {
    ...base,
    headerGroups: [],
    columns: [
      {
        ...hashColumn,
        key: 'Main Street',
        label: 'Main Street',
        isMetric: false,
        isPercentMetric: false,
        isNumeric: false,
      },
      { ...hashColumn, key: '# Street', label: '#', originalLabel: 'Street' },
      { ...hashColumn, key: '△ Street', label: '△', originalLabel: 'Street' },
    ],
  };

  const { container } = render(<TableChart {...props} sticky={false} />);
  const hideToggle = container.querySelector('.anticon-minus-circle');
  expect(hideToggle).toBeInTheDocument();

  fireEvent.click(hideToggle as Element);

  expect(
    Array.from(container.querySelectorAll('thead th')).some(
      header => header.textContent === 'Main Street',
    ),
  ).toBe(true);
});

test('keeps comparison column hide toggles when time comparison header groups are present', () => {
  const props = transformProps(testData.comparison);

  const { container } = render(<TableChart {...props} sticky={false} />);
  const hideToggle = container.querySelector('.anticon-minus-circle');
  expect(hideToggle).toBeInTheDocument();

  fireEvent.click(hideToggle as Element);
  const showToggle = container.querySelector('.anticon-plus-circle');
  expect(showToggle).toBeInTheDocument();

  fireEvent.click(showToggle as Element);
  expect(container.querySelector('.anticon-minus-circle')).toBeInTheDocument();
});

test('marks dimension header groups and applies label alignment', () => {
  const props = {
    ...transformProps(testData.basic),
    headerGroups: [
      {
        id: 'dims',
        label: 'Dims',
        columns: ['name'],
        labelAlign: 'left' as const,
      },
    ],
  };

  const { container } = render(<TableChart {...props} sticky={false} />);
  const dimHeader = Array.from(container.querySelectorAll('thead th')).find(
    th => th.textContent === 'Dims',
  );

  expect(dimHeader).toBeDefined();
  expect(dimHeader?.getAttribute('data-dimension-separator')).toBe('true');
  expect(dimHeader?.getAttribute('style')).toContain('left');
});

test('renders multi-level header groups above column names', () => {
  const props = {
    ...transformProps(testData.basic),
    headerGroups: [
      {
        id: 'metrics',
        label: 'Metrics',
        columns: [],
        children: [
          {
            id: 'totals',
            label: 'Totals',
            columns: ['sum__num'],
          },
        ],
      },
    ],
  };

  const { container } = render(<TableChart {...props} sticky={false} />);
  const headerRows = container.querySelectorAll('thead tr');

  expect(headerRows.length).toBeGreaterThanOrEqual(3);
  expect(headerRows[0].textContent).toContain('Metrics');
  expect(headerRows[1].textContent).toContain('Totals');
  expect(
    Array.from(headerRows[0].querySelectorAll('th')).some(
      th => th.textContent === 'Metrics',
    ),
  ).toBe(true);

  const extraHeaderCells = headerRows[0].querySelectorAll('th');
  extraHeaderCells.forEach(th => {
    if (th.textContent !== 'Metrics') {
      expect(th.getAttribute('data-dimension-separator')).toBe('true');
      expect(Number(th.getAttribute('rowspan') ?? '1')).toBe(1);
    }
  });
});

describe('plugin-chart-table', () => {
  describe('transformProps', () => {
    test('should parse pageLength to pageSize', () => {
      expect(transformProps(testData.basic).pageSize).toBe(20);
      expect(
        transformProps({
          ...testData.basic,
          rawFormData: { ...testData.basic.rawFormData, page_length: '20' },
        }).pageSize,
      ).toBe(20);
      expect(
        transformProps({
          ...testData.basic,
          rawFormData: { ...testData.basic.rawFormData, page_length: '' },
        }).pageSize,
      ).toBe(0);
    });

    test('should memoize data records', () => {
      expect(transformProps(testData.basic).data).toBe(
        transformProps(testData.basic).data,
      );
    });

    test('should memoize columns meta', () => {
      expect(transformProps(testData.basic).columns).toBe(
        transformProps({
          ...testData.basic,
          rawFormData: { ...testData.basic.rawFormData, pageLength: null },
        }).columns,
      );
    });

    test('should format timestamp', () => {
      // eslint-disable-next-line no-underscore-dangle
      const parsedDate = transformProps(testData.basic).data[0]
        .__timestamp as DateWithFormatter;
      expect(String(parsedDate)).toBe('2020-01-01 12:34:56');
      expect(parsedDate.getTime()).toBe(1577882096000);
    });

    test('does not remap a real Previous revenue column onto Main revenue', () => {
      const { columns } = transformProps({
        ...testData.basic,
        queriesData: [
          {
            ...testData.basic.queriesData[0],
            colnames: ['Main revenue', 'Previous revenue', '# revenue'],
            coltypes: [
              GenericDataType.Numeric,
              GenericDataType.Numeric,
              GenericDataType.Numeric,
            ],
            data: [
              {
                'Main revenue': 10,
                'Previous revenue': 8,
                '# revenue': 2,
              },
            ],
          },
        ],
        rawFormData: {
          ...testData.basic.rawFormData,
          column_config: {
            'Previous revenue': { customColumnName: 'Prior' },
          },
        },
      });

      expect(
        columns.find(col => col.key === 'Previous revenue')?.config,
      ).toEqual(expect.objectContaining({ customColumnName: 'Prior' }));
      expect(columns.find(col => col.key === 'Main revenue')?.config).toEqual(
        {},
      );
    });

    test('does not apply a dropped Previous revenue dataset column config to Main revenue', () => {
      const { columns } = transformProps({
        ...testData.basic,
        datasource: {
          ...testData.basic.datasource,
          columns: [{ column_name: 'Previous revenue' }],
        },
        queriesData: [
          {
            ...testData.basic.queriesData[0],
            colnames: ['Main revenue', '# revenue'],
            coltypes: [GenericDataType.Numeric, GenericDataType.Numeric],
            data: [{ 'Main revenue': 10, '# revenue': 2 }],
          },
        ],
        rawFormData: {
          ...testData.basic.rawFormData,
          column_config: {
            'Previous revenue': { visible: false },
          },
        },
      });

      expect(columns.find(col => col.key === 'Main revenue')?.config).toEqual(
        {},
      );
    });

    test('applies legacy Time column_config to the __timestamp column', () => {
      const { columns } = transformProps({
        ...testData.basic,
        rawFormData: {
          ...testData.basic.rawFormData,
          column_config: {
            Time: { customColumnName: 'Date', d3TimeFormat: '%Y' },
          },
        },
      });
      const timestampColumn = columns.find(col => col.key === '__timestamp');

      expect(timestampColumn?.config).toEqual(
        expect.objectContaining({
          customColumnName: 'Date',
          d3TimeFormat: '%Y',
        }),
      );
    });

    test('does not apply a dropped Time dataset column config to __timestamp', () => {
      const { columns } = transformProps({
        ...testData.basic,
        datasource: {
          ...testData.basic.datasource,
          columns: [
            {
              column_name: 'Time',
              type: 'TIMESTAMP',
              type_generic: GenericDataType.Temporal,
            },
          ],
        },
        rawFormData: {
          ...testData.basic.rawFormData,
          column_config: {
            Time: { customColumnName: 'Date', d3TimeFormat: '%Y' },
          },
        },
      });

      expect(columns.find(col => col.key === '__timestamp')?.config).toEqual(
        {},
      );
    });

    test('should process comparison columns when time_compare and comparison_type are set', () => {
      const transformedProps = transformProps(testData.comparison);
      const comparisonColumns = transformedProps.columns.filter(
        col =>
          col.originalLabel === 'metric_1' ||
          col.originalLabel === 'metric_2' ||
          col.label === '#' ||
          col.label === '△' ||
          col.label === '%',
      );
      expect(comparisonColumns.length).toBeGreaterThan(0);
      expect(
        comparisonColumns.some(col => col.originalLabel === 'metric_1'),
      ).toBe(true);
      expect(
        comparisonColumns.some(col => col.originalLabel === 'metric_2'),
      ).toBe(true);
      expect(comparisonColumns.some(col => col.label === '#')).toBe(true);
      expect(comparisonColumns.some(col => col.label === '△')).toBe(true);
      expect(comparisonColumns.some(col => col.label === '%')).toBe(true);
    });

    test('should label percent-metric time comparison groups from verboseMap', () => {
      const transformedProps = transformProps({
        ...testData.comparison,
        datasource: {
          ...testData.comparison.datasource,
          verboseMap: {
            metric_1: 'Metric 1',
            percent_metric_1: 'Percent Metric 1',
          },
        },
        queriesData: [
          {
            ...testData.comparison.queriesData[0],
            data: [
              {
                metric_1: 100,
                metric_2: 200,
                '%percent_metric_1': 0.5,
                date: '2023-01-01',
              },
            ],
            colnames: ['metric_1', 'metric_2', '%percent_metric_1', 'date'],
            coltypes: [
              GenericDataType.Numeric,
              GenericDataType.Numeric,
              GenericDataType.Numeric,
              GenericDataType.Temporal,
            ],
          },
          testData.comparison.queriesData[1],
        ],
      });

      expect(
        transformedProps.headerGroups?.find(
          group => group.id === 'time-compare-metric_1',
        )?.label,
      ).toBe('Metric 1');
      expect(
        transformedProps.headerGroups?.find(
          group => group.id === 'time-compare-%percent_metric_1',
        )?.label,
      ).toBe('%Percent Metric 1');
    });

    test('should not create time comparison header groups for non-numeric metrics', () => {
      const transformedProps = transformProps({
        ...testData.comparison,
        rawFormData: {
          ...testData.comparison.rawFormData,
          metrics: ['metric_1', 'name_metric'],
          percent_metrics: [],
          header_groups: [
            {
              id: 'time-compare-name_metric',
              label: 'name_metric',
              columns: [
                'Main name_metric',
                '# name_metric',
                '△ name_metric',
                '% name_metric',
              ],
              source: 'time_compare',
            },
          ],
        },
        queriesData: [
          {
            ...testData.comparison.queriesData[0],
            data: [{ metric_1: 100, name_metric: 'alpha', date: '2023-01-01' }],
            colnames: ['metric_1', 'name_metric', 'date'],
            coltypes: [
              GenericDataType.Numeric,
              GenericDataType.String,
              GenericDataType.Temporal,
            ],
          },
          testData.comparison.queriesData[1],
        ],
      });

      expect(transformedProps.headerGroups?.map(group => group.id)).toEqual([
        'time-compare-metric_1',
      ]);
    });

    test('should derive header groups from time comparison when header_groups is empty', () => {
      const transformedProps = transformProps(testData.comparison);

      expect(transformedProps.headerGroups).toEqual(
        expect.arrayContaining([
          expect.objectContaining({
            id: 'time-compare-metric_1',
            source: 'time_compare',
          }),
          expect.objectContaining({
            id: 'time-compare-metric_2',
            source: 'time_compare',
          }),
        ]),
      );
    });

    test('should refresh time comparison header group labels from verboseMap', () => {
      const transformedProps = transformProps({
        ...testData.comparison,
        datasource: {
          ...testData.comparison.datasource,
          verboseMap: {
            metric_1: 'Metric 1',
          },
        },
        rawFormData: {
          ...testData.comparison.rawFormData,
          header_groups: [
            {
              id: 'time-compare-metric_1',
              label: 'Renamed metric',
              columns: [
                'Main metric_1',
                '# metric_1',
                '△ metric_1',
                '% metric_1',
              ],
              source: 'time_compare',
            },
          ],
        },
      });

      expect(
        transformedProps.headerGroups?.find(
          group => group.id === 'time-compare-metric_1',
        )?.label,
      ).toBe('Metric 1');
    });

    test('should drop time comparison header groups when time_compare is empty', () => {
      const transformedProps = transformProps({
        ...testData.comparison,
        rawFormData: {
          ...testData.comparison.rawFormData,
          time_compare: [],
          header_groups: [
            {
              id: 'time-compare-metric_1',
              label: 'Metric 1',
              columns: ['Main metric_1'],
              source: 'time_compare',
            },
          ],
        },
      });

      expect(transformedProps.headerGroups).toEqual([]);
    });

    test('should not process comparison columns when time_compare is empty', () => {
      const propsWithoutTimeCompare = {
        ...testData.comparison,
        rawFormData: {
          ...testData.comparison.rawFormData,
          time_compare: [],
        },
      };

      const transformedProps = transformProps(propsWithoutTimeCompare);

      // Check if comparison columns are not processed
      const comparisonColumns = transformedProps.columns.filter(
        col =>
          col.label === 'Main' ||
          col.label === '#' ||
          col.label === '△' ||
          col.label === '%',
      );

      expect(comparisonColumns.length).toBe(0);
    });

    test('should correctly apply column configuration for comparison columns', () => {
      const transformedProps = transformProps(testData.comparisonWithConfig);

      const comparisonColumns = transformedProps.columns.filter(
        col =>
          col.key.startsWith('Main') ||
          col.key.startsWith('#') ||
          col.key.startsWith('△') ||
          col.key.startsWith('%'),
      );

      expect(comparisonColumns).toHaveLength(4);

      const mainMetricConfig = comparisonColumns.find(
        col => col.key === 'Main metric_1',
      );
      expect(mainMetricConfig).toBeDefined();
      expect(mainMetricConfig?.config).toEqual({ d3NumberFormat: '.2f' });

      const hashMetricConfig = comparisonColumns.find(
        col => col.key === '# metric_1',
      );
      expect(hashMetricConfig).toBeDefined();
      expect(hashMetricConfig?.config).toEqual({ d3NumberFormat: '.1f' });

      const deltaMetricConfig = comparisonColumns.find(
        col => col.key === '△ metric_1',
      );
      expect(deltaMetricConfig).toBeDefined();
      expect(deltaMetricConfig?.config).toEqual({ d3NumberFormat: '.0f' });

      const percentMetricConfig = comparisonColumns.find(
        col => col.key === '% metric_1',
      );
      expect(percentMetricConfig).toBeDefined();
      expect(percentMetricConfig?.config).toEqual({ d3NumberFormat: '.3f' });
    });

    test('should correctly format comparison columns using getComparisonColFormatter', () => {
      const transformedProps = transformProps(testData.comparisonWithConfig);
      const comparisonColumns = transformedProps.columns.filter(
        col =>
          col.key.startsWith('Main') ||
          col.key.startsWith('#') ||
          col.key.startsWith('△') ||
          col.key.startsWith('%'),
      );

      const formattedMainMetric = comparisonColumns
        .find(col => col.key === 'Main metric_1')
        ?.formatter?.(12345.678);
      expect(formattedMainMetric).toBe('12345.68');

      const formattedHashMetric = comparisonColumns
        .find(col => col.key === '# metric_1')
        ?.formatter?.(12345.678);
      expect(formattedHashMetric).toBe('12345.7');

      const formattedDeltaMetric = comparisonColumns
        .find(col => col.key === '△ metric_1')
        ?.formatter?.(12345.678);
      expect(formattedDeltaMetric).toBe('12346');

      const formattedPercentMetric = comparisonColumns
        .find(col => col.key === '% metric_1')
        ?.formatter?.(0.123456);
      expect(formattedPercentMetric).toBe('0.123');
    });

    test('resolves AUTO currency on comparison columns from detected_currency', () => {
      const autoCurrency = { symbol: 'AUTO', symbolPosition: 'prefix' };
      const comparisonKeys = ['Main metric_1', '# metric_1', '△ metric_1'];
      const transformedProps = transformProps({
        ...testData.comparisonWithConfig,
        rawFormData: {
          ...testData.comparisonWithConfig.rawFormData,
          column_config: Object.fromEntries(
            comparisonKeys.map(key => [key, { currencyFormat: autoCurrency }]),
          ),
        },
        datasource: {
          ...testData.comparisonWithConfig.datasource,
          currencyCodeColumn: 'currency_code',
        },
        queriesData: [
          {
            ...testData.comparisonWithConfig.queriesData[0],
            detected_currency: 'GBP',
          },
          testData.comparisonWithConfig.queriesData[1],
        ],
      });

      comparisonKeys.forEach(key => {
        const formatted = transformedProps.columns
          .find(col => col.key === key)
          ?.formatter?.(100);
        expect(formatted).toContain('£');
      });
    });

    test('should set originalLabel for comparison columns when time_compare and comparison_type are set', () => {
      const transformedProps = transformProps(testData.comparison);

      // Check if comparison columns are processed
      // Now we're looking for columns with metric names as labels
      const comparisonColumns = transformedProps.columns.filter(
        col =>
          col.originalLabel === 'metric_1' ||
          col.originalLabel === 'metric_2' ||
          col.label === '#' ||
          col.label === '△' ||
          col.label === '%',
      );

      expect(comparisonColumns.length).toBeGreaterThan(0);
      expect(
        comparisonColumns.some(col => col.originalLabel === 'metric_1'),
      ).toBe(true);
      expect(
        comparisonColumns.some(col => col.originalLabel === 'metric_2'),
      ).toBe(true);
      expect(comparisonColumns.some(col => col.label === '#')).toBe(true);
      expect(comparisonColumns.some(col => col.label === '△')).toBe(true);
      expect(comparisonColumns.some(col => col.label === '%')).toBe(true);
      // Verify originalLabel for metric_1 comparison columns
      const metric1Column = transformedProps.columns.find(
        col =>
          col.originalLabel === 'metric_1' &&
          !col.key.startsWith('#') &&
          !col.key.startsWith('△') &&
          !col.key.startsWith('%'),
      );
      expect(metric1Column).toBeDefined();
      expect(metric1Column?.originalLabel).toBe('metric_1');
      expect(metric1Column?.label).toBe('Main');

      const hashMetric1 = transformedProps.columns.find(
        col => col.key === '# metric_1',
      );
      expect(hashMetric1).toBeDefined();
      expect(hashMetric1?.originalLabel).toBe('metric_1');

      const deltaMetric1 = transformedProps.columns.find(
        col => col.key === '△ metric_1',
      );
      expect(deltaMetric1).toBeDefined();
      expect(deltaMetric1?.originalLabel).toBe('metric_1');

      const percentMetric1 = transformedProps.columns.find(
        col => col.key === '% metric_1',
      );
      expect(percentMetric1).toBeDefined();
      expect(percentMetric1?.originalLabel).toBe('metric_1');

      // Verify originalLabel for metric_2 comparison columns
      const metric2Column = transformedProps.columns.find(
        col =>
          col.originalLabel === 'metric_2' &&
          !col.key.startsWith('#') &&
          !col.key.startsWith('△') &&
          !col.key.startsWith('%'),
      );
      expect(metric2Column).toBeDefined();
      expect(metric2Column?.originalLabel).toBe('metric_2');

      expect(metric2Column?.label).toBe('Main');

      const hashMetric2 = transformedProps.columns.find(
        col => col.key === '# metric_2',
      );
      expect(hashMetric2).toBeDefined();
      expect(hashMetric2?.originalLabel).toBe('metric_2');

      const deltaMetric2 = transformedProps.columns.find(
        col => col.key === '△ metric_2',
      );
      expect(deltaMetric2).toBeDefined();
      expect(deltaMetric2?.originalLabel).toBe('metric_2');

      const percentMetric2 = transformedProps.columns.find(
        col => col.key === '% metric_2',
      );
      expect(percentMetric2).toBeDefined();
      expect(percentMetric2?.originalLabel).toBe('metric_2');
    });

    test('should not apply time grain formatting in Raw Records mode', () => {
      const rawRecordsProps = {
        ...testData.basic,
        rawFormData: {
          ...testData.basic.rawFormData,
          query_mode: QueryMode.Raw,
          time_grain_sqla: TimeGranularity.MONTH,
          table_timestamp_format: SMART_DATE_ID,
        },
      };

      const transformedProps = transformProps(rawRecordsProps);
      const timestampColumn = transformedProps.columns.find(
        col => col.key === '__timestamp',
      );

      expect(timestampColumn).toBeDefined();
      const testValue = new Date('2023-01-15T10:30:45');
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      const formatted = (timestampColumn?.formatter as any)?.(testValue);
      const granularityFormatted = getTimeFormatterForGranularity(
        TimeGranularity.MONTH,
      )(testValue as number | Date | null);
      expect(formatted).not.toBe(granularityFormatted);
      expect(typeof formatted).toBe('string');
      expect(formatted).toContain('2023');
    });

    test('should handle null/undefined timestamp values correctly', () => {
      const rawRecordsProps = {
        ...testData.basic,
        rawFormData: {
          ...testData.basic.rawFormData,
          query_mode: QueryMode.Raw,
        },
      };

      const transformedProps = transformProps(rawRecordsProps);
      expect(transformedProps.isRawRecords).toBe(true);

      const timestampColumn = transformedProps.columns.find(
        col => col.key === '__timestamp',
      );
      expect(timestampColumn).toBeDefined();
    });

    describe('TableChart', () => {
      test('render basic data', () => {
        render(
          <TableChart {...transformProps(testData.basic)} sticky={false} />,
        );

        const [, firstDataRow] = screen.getAllByRole('rowgroup');
        const cells = firstDataRow.querySelectorAll('td');
        expect(cells).toHaveLength(12);
        // Date is rendered as ISO string format
        expect(cells[0]).toHaveTextContent('2020-01-01T12:34:56');
        expect(cells[1]).toHaveTextContent('Michael');
        // number is not in `metrics` list, so it should output raw value
        // (in real world Superset, this would mean the column is used in GROUP BY)
        expect(cells[2]).toHaveTextContent('2467063');
        // should not render column with `.` in name as `undefined`
        expect(cells[3]).toHaveTextContent('foo');
        expect(cells[6]).toHaveTextContent('2467');
        expect(cells[8]).toHaveTextContent('N/A');
      });

      test('render advanced data', () => {
        render(
          <TableChart {...transformProps(testData.advanced)} sticky={false} />,
        );
        const secondColumnHeader = screen.getByText('Sum of Num');
        expect(secondColumnHeader).toBeInTheDocument();
        expect(secondColumnHeader?.getAttribute('data-column-name')).toEqual(
          '1',
        );

        const [, firstDataRow] = screen.getAllByRole('rowgroup');
        const cells = firstDataRow.querySelectorAll('td');
        expect(cells[0]).toHaveTextContent('Michael');
        expect(cells[2]).toHaveTextContent('12.346%');
        expect(cells[4]).toHaveTextContent('2.47k');
      });

      test('render advanced data with currencies', () => {
        render(
          ProviderWrapper({
            children: (
              <TableChart
                {...transformProps(testData.advancedWithCurrency)}
                sticky={false}
              />
            ),
          }),
        );
        const cells = document.querySelectorAll('td');
        expect(document.querySelectorAll('th')[1]).toHaveTextContent(
          'Sum of Num',
        );
        expect(cells[0]).toHaveTextContent('Michael');
        expect(cells[2]).toHaveTextContent('12.346%');
        expect(cells[4]).toHaveTextContent('$ 2.47k');
      });

      test('render data with a bigint value in a raw record mode', () => {
        render(
          ProviderWrapper({
            children: (
              <TableChart
                {...transformProps(testData.bigint)}
                sticky={false}
                isRawRecords
              />
            ),
          }),
        );
        const cells = document.querySelectorAll('td');
        expect(document.querySelectorAll('th')[0]).toHaveTextContent('name');
        expect(document.querySelectorAll('th')[1]).toHaveTextContent('id');
        expect(cells[0]).toHaveTextContent('Michael');
        expect(cells[1]).toHaveTextContent('4312');
        expect(cells[2]).toHaveTextContent('John');
        expect(cells[3]).toHaveTextContent('1234567890123456789');
      });

      test('render raw data', () => {
        const props = transformProps({
          ...testData.raw,
          rawFormData: { ...testData.raw.rawFormData },
        });
        render(
          ProviderWrapper({
            children: <TableChart {...props} sticky={false} />,
          }),
        );
        const cells = document.querySelectorAll('td');
        expect(document.querySelectorAll('th')[0]).toHaveTextContent('num');
        expect(cells[0]).toHaveTextContent('1234');
        expect(cells[1]).toHaveTextContent('10000');
        expect(cells[1]).toHaveTextContent('0');
      });

      test('render raw data with currencies', () => {
        const props = transformProps({
          ...testData.raw,
          rawFormData: {
            ...testData.raw.rawFormData,
            column_config: {
              num: {
                currencyFormat: { symbol: 'USD', symbolPosition: 'prefix' },
              },
            },
          },
        });
        render(
          ProviderWrapper({
            children: <TableChart {...props} sticky={false} />,
          }),
        );
        const cells = document.querySelectorAll('td');

        expect(document.querySelectorAll('th')[0]).toHaveTextContent('num');
        expect(cells[0]).toHaveTextContent('$ 1.23k');
        expect(cells[1]).toHaveTextContent('$ 10k');
        expect(cells[2]).toHaveTextContent('$ 0');
      });

      test('render small formatted data with currencies', () => {
        const props = transformProps({
          ...testData.raw,
          rawFormData: {
            ...testData.raw.rawFormData,
            column_config: {
              num: {
                d3SmallNumberFormat: '.2r',
                currencyFormat: { symbol: 'USD', symbolPosition: 'prefix' },
              },
            },
          },
          queriesData: [
            {
              ...testData.raw.queriesData[0],
              data: [
                {
                  num: 1234,
                },
                {
                  num: 0.5,
                },
                {
                  num: 0.61234,
                },
              ],
            },
          ],
        });
        render(
          ProviderWrapper({
            children: <TableChart {...props} sticky={false} />,
          }),
        );
        const cells = document.querySelectorAll('td');

        expect(document.querySelectorAll('th')[0]).toHaveTextContent('num');
        expect(cells[0]).toHaveTextContent('$ 1.23k');
        expect(cells[1]).toHaveTextContent('$ 0.50');
        expect(cells[2]).toHaveTextContent('$ 0.61');
      });

      test('render empty data', () => {
        render(
          <TableChart {...transformProps(testData.empty)} sticky={false} />,
        );
        expect(screen.getByText('No records found')).toBeInTheDocument();
      });

      test('render color with column color formatter', () => {
        render(
          ProviderWrapper({
            children: (
              <TableChart
                {...transformProps({
                  ...testData.advanced,
                  rawFormData: {
                    ...testData.advanced.rawFormData,
                    conditional_formatting: [
                      {
                        colorScheme: '#ACE1C4',
                        column: 'sum__num',
                        operator: '>',
                        targetValue: 2467,
                      },
                    ],
                  },
                })}
              />
            ),
          }),
        );

        expect(getComputedStyle(screen.getByTitle('2467063')).background).toBe(
          'rgb(172, 225, 196)',
        );
        expect(getComputedStyle(screen.getByTitle('2467')).background).toBe(
          'rgba(0, 0, 0, 0)',
        );
      });

      test('render cell without color', () => {
        const dataWithEmptyCell = cloneDeep(testData.advanced.queriesData[0]);
        dataWithEmptyCell.data.push({
          __timestamp: null,
          name: 'Noah',
          sum__num: null,
          '%pct_nice': 0.643,
          'abc.com': 'bazzinga',
        });

        render(
          ProviderWrapper({
            children: (
              <TableChart
                {...transformProps({
                  ...testData.advanced,
                  queriesData: [dataWithEmptyCell],
                  rawFormData: {
                    ...testData.advanced.rawFormData,
                    conditional_formatting: [
                      {
                        colorScheme: '#ACE1C4',
                        column: 'sum__num',
                        operator: '<',
                        targetValue: 12342,
                      },
                    ],
                  },
                })}
              />
            ),
          }),
        );
        expect(getComputedStyle(screen.getByTitle('2467')).background).toBe(
          'rgba(172, 225, 196, 0.81)',
        );
        expect(getComputedStyle(screen.getByTitle('2467063')).background).toBe(
          'rgba(0, 0, 0, 0)',
        );
        expect(getComputedStyle(screen.getByText('N/A')).background).toBe(
          'rgba(0, 0, 0, 0)',
        );
      });

      test('preserves muted null styling when no formatter resolves text color', () => {
        const dataWithEmptyCell = cloneDeep(testData.advanced.queriesData[0]);
        dataWithEmptyCell.data.push({
          __timestamp: null,
          name: 'Noah',
          sum__num: null,
          '%pct_nice': 0.643,
          'abc.com': 'bazzinga',
        });

        render(
          ProviderWrapper({
            children: (
              <TableChart
                {...transformProps({
                  ...testData.advanced,
                  queriesData: [dataWithEmptyCell],
                  rawFormData: {
                    ...testData.advanced.rawFormData,
                    conditional_formatting: [
                      {
                        colorScheme: '#ACE1C4',
                        column: 'sum__num',
                        operator: '<',
                        targetValue: 12342,
                      },
                    ],
                  },
                })}
              />
            ),
          }),
        );

        const noahRow = screen.getByText('Noah').closest('tr');
        expect(noahRow).not.toBeNull();

        const nullCell = noahRow?.querySelector('td.dt-is-null');
        expect(nullCell).not.toBeNull();
        expect((nullCell as HTMLElement).style.color).toBe('');
        expect(getComputedStyle(nullCell as Element).color).toBe(
          'rgba(0, 0, 0, 0.45)',
        );
      });

      test('should display original label in grouped headers', () => {
        const props = transformProps(testData.comparison);

        render(<TableChart {...props} sticky={false} />);
        const groupHeaders = screen.getAllByRole('columnheader');
        expect(groupHeaders.length).toBeGreaterThan(0);
        const hasMetricHeaders = groupHeaders.some(
          header =>
            header.textContent &&
            (header.textContent.includes('metric') ||
              header.textContent.includes('Metric')),
        );
        expect(hasMetricHeaders).toBe(true);
      });

      test('should set meaningful header IDs for time-comparison columns', () => {
        // Test time-comparison columns have proper IDs
        // Uses originalLabel (e.g., "metric_1") which is sanitized for CSS safety
        const props = transformProps(testData.comparison);

        render(<TableChart {...props} sticky={false} />);

        const headers = screen.getAllByRole('columnheader');

        // All headers should have IDs
        const headersWithIds = headers.filter(header => header.id);
        expect(headersWithIds.length).toBeGreaterThan(0);

        // None should have "header-undefined"
        const undefinedHeaders = headersWithIds.filter(header =>
          header.id.includes('undefined'),
        );
        expect(undefinedHeaders).toHaveLength(0);

        // Should have IDs based on sanitized originalLabel (e.g., "metric_1")
        const hasMetricHeaders = headersWithIds.some(
          header =>
            header.id.includes('metric_1') || header.id.includes('metric_2'),
        );
        expect(hasMetricHeaders).toBe(true);

        // CRITICAL: Verify sanitization - no spaces or special chars in any header ID
        headersWithIds.forEach(header => {
          // IDs must not contain spaces (would break CSS selectors and ARIA)
          expect(header.id).not.toMatch(/\s/);
          // IDs must not contain special chars like %, #, △
          expect(header.id).not.toMatch(/[%#△]/);
          // IDs should only contain valid characters: alphanumeric, underscore, hyphen
          expect(header.id).toMatch(/^header-[a-zA-Z0-9_-]+$/);
        });
      });

      test('should validate ARIA references for time-comparison table cells', () => {
        // Test that ALL cells with aria-labelledby have valid references
        // This is critical for screen reader accessibility
        const props = transformProps(testData.comparison);

        const { container } = render(<TableChart {...props} sticky={false} />);

        expectValidAriaLabels(container);
      });

      test('should align group headers correctly when some comparison columns are hidden (#37074)', () => {
        // Test that group headers align correctly when columns have visible: false
        // This reproduces issue #37074 where headers became misaligned
        const props = transformProps(testData.comparisonWithHiddenColumns);

        const { container } = render(<TableChart {...props} sticky={false} />);

        // Get all header rows - first row contains group headers, second row contains column headers
        const headerRows = container.querySelectorAll('thead tr');
        expect(headerRows.length).toBe(2);

        // Get group headers from the first row (th elements with colSpan > 1 or group headers)
        const [groupHeaderRow] = headerRows;
        const groupHeaders = groupHeaderRow.querySelectorAll('th');

        // Extract group header text content (filter out empty placeholder headers)
        const groupHeaderTexts = Array.from(groupHeaders)
          .map(th => th.textContent?.trim())
          .filter(text => text && text.length > 0);

        // Verify metric_1 group header appears before metric_2
        // With hidden columns: metric_1 has 2 visible columns (△, %), metric_2 has 4 (Main, #, △, %)
        const metric1Index = groupHeaderTexts.findIndex(
          text => text?.includes('metric_1') || text?.includes('Metric 1'),
        );
        const metric2Index = groupHeaderTexts.findIndex(
          text => text?.includes('metric_2') || text?.includes('Metric 2'),
        );

        // Both headers should exist and metric_1 should come before metric_2
        expect(metric1Index).toBeGreaterThanOrEqual(0);
        expect(metric2Index).toBeGreaterThanOrEqual(0);
        expect(metric1Index).toBeLessThan(metric2Index);

        // Verify colSpan values match the number of visible columns
        const metric1Header = Array.from(groupHeaders).find(
          th =>
            th.textContent?.includes('metric_1') ||
            th.textContent?.includes('Metric 1'),
        );
        const metric2Header = Array.from(groupHeaders).find(
          th =>
            th.textContent?.includes('metric_2') ||
            th.textContent?.includes('Metric 2'),
        );

        // metric_1 should span 2 columns (△ and % are visible, Main and # are hidden)
        expect(metric1Header?.getAttribute('colspan')).toBe('2');
        // metric_2 should span 4 columns (all visible)
        expect(metric2Header?.getAttribute('colspan')).toBe('4');

        // Verify ARIA labels are still valid after filtering
        expectValidAriaLabels(container);
      });

      test('should set meaningful header IDs for regular table columns', () => {
        // Test regular (non-time-comparison) columns have proper IDs
        // Uses fallback to column.key since originalLabel is undefined
        const props = transformProps(testData.advanced);

        const { container } = render(
          ProviderWrapper({
            children: <TableChart {...props} sticky={false} />,
          }),
        );

        const headers = screen.getAllByRole('columnheader');

        // Test 1: "name" column (regular string column)
        const nameHeader = headers.find(header =>
          header.textContent?.includes('name'),
        );
        expect(nameHeader).toBeDefined();
        expect(nameHeader?.id).toBe('header-name'); // Falls back to column.key

        // Verify cells reference this header correctly
        const nameCells = container.querySelectorAll(
          'td[aria-labelledby="header-name"]',
        );
        expect(nameCells.length).toBeGreaterThan(0);

        // Test 2: "sum__num" column (metric with verbose map "Sum of Num")
        const sumHeader = headers.find(header =>
          header.textContent?.includes('Sum of Num'),
        );
        expect(sumHeader).toBeDefined();
        expect(sumHeader?.id).toBe('header-sum_num'); // Falls back to column.key, consecutive underscores collapsed

        // Verify cells reference this header correctly
        const sumCells = container.querySelectorAll(
          'td[aria-labelledby="header-sum_num"]',
        );
        expect(sumCells.length).toBeGreaterThan(0);

        // Test 3: Verify NO headers have "undefined" in their ID
        const undefinedHeaders = headers.filter(header =>
          header.id?.includes('undefined'),
        );
        expect(undefinedHeaders).toHaveLength(0);

        // Test 4: Verify ALL headers have proper IDs (no missing IDs)
        const headersWithIds = headers.filter(header => header.id);
        expect(headersWithIds.length).toBe(headers.length);

        // Test 5: Verify ALL header IDs are properly sanitized
        headersWithIds.forEach(header => {
          // IDs must not contain spaces
          expect(header.id).not.toMatch(/\s/);
          // IDs must not contain special chars like % (from %pct_nice column)
          expect(header.id).not.toMatch(/[%#△]/);
          // IDs should only contain valid CSS selector characters
          expect(header.id).toMatch(/^header-[a-zA-Z0-9_-]+$/);
        });
      });

      test('should validate ARIA references for regular table cells', () => {
        // Test that ALL cells with aria-labelledby have valid references
        // This is critical for screen reader accessibility
        const props = transformProps(testData.advanced);

        const { container } = render(
          ProviderWrapper({
            children: <TableChart {...props} sticky={false} />,
          }),
        );

        expectValidAriaLabels(container);
      });

      test('render cell bars properly, and only when it is toggled on in both regular and percent metrics', () => {
        const props = transformProps({
          ...testData.raw,
          rawFormData: { ...testData.raw.rawFormData },
        });

        props.columns[0].isMetric = true;

        render(
          ProviderWrapper({
            children: <TableChart {...props} sticky={false} />,
          }),
        );
        let cells = document.querySelectorAll('div.cell-bar');
        cells.forEach(cell => {
          expect(cell).toHaveClass('positive');
        });
        props.columns[0].isMetric = false;
        props.columns[0].isPercentMetric = true;

        render(
          ProviderWrapper({
            children: <TableChart {...props} sticky={false} />,
          }),
        );
        cells = document.querySelectorAll('div.cell-bar');
        cells.forEach(cell => {
          expect(cell).toHaveClass('positive');
        });

        props.showCellBars = false;

        render(
          ProviderWrapper({
            children: <TableChart {...props} sticky={false} />,
          }),
        );
        cells = document.querySelectorAll('td');

        props.columns[0].isPercentMetric = false;
        props.columns[0].isMetric = true;

        render(
          ProviderWrapper({
            children: <TableChart {...props} sticky={false} />,
          }),
        );
        cells = document.querySelectorAll('td');
      });

      test('renders a bar for a cell-bar conditional formatting rule regardless of the global toggle', () => {
        const props = (showCellBars: boolean) =>
          cellBarProps({
            values: [1234, 10000, 0],
            showCellBars,
            rule: cellBarRule({
              operator: Comparator.Equal,
              targetValue: 1234,
            }),
          });

        // The bar's color comes from a stylesheet rule, not an inline style.
        // jsdom leaves an 8-digit hex out of `style.backgroundColor`, so read
        // the declaration off the rule text.
        const barColor = (bar: Element | null) =>
          Array.from(document.styleSheets)
            .flatMap(sheet => Array.from(sheet.cssRules))
            .filter(
              rule =>
                rule instanceof CSSStyleRule &&
                Array.from(bar!.classList).some(cls =>
                  rule.selectorText.split(/[\s,>]+/).includes(`.${cls}`),
                ),
            )
            .map(rule => rule.cssText.match(/background-color:\s*([^;]+)/)?.[1])
            .find(Boolean);
        const ruleColor = expect.stringMatching(/^#ACE1C4/i);

        // Toggle ON: bars render everywhere, including the matched cell, and
        // only the matched cell takes the rule's color.
        const barsOn = renderCellBars(props(true)).bars;
        expect(barsOn[0]).toBeTruthy();
        expect(barsOn[1]).toBeTruthy();
        expect(barColor(barsOn[0])).toEqual(ruleColor);
        expect(barColor(barsOn[1])).not.toEqual(ruleColor);

        // Toggle OFF: only the cell matching the rule draws a bar, still in
        // the rule's color; non-matching cells stay bare.
        const barsOff = renderCellBars(props(false)).bars;
        expect(barsOff[0]).toBeTruthy();
        expect(barColor(barsOff[0])).toEqual(ruleColor);
        expect(barsOff[1]).toBeNull();
        expect(barsOff[2]).toBeNull();
      });

      test('cell-bar rule on string numeric cells matches the comparator numerically', () => {
        const { bars } = renderCellBars(
          cellBarProps({
            values: ['1234.00', '10000.00', '0.00'],
            showCellBars: false,
            rule: cellBarRule({
              operator: Comparator.Equal,
              targetValue: 1234,
            }),
          }),
        );
        expect(bars[0]).toBeTruthy();
        expect(bars[1]).toBeNull();
        // Presence alone would also pass for the full-width fallback, so pin
        // the geometry: 1234 against a [0, 10000] range is not the whole cell.
        expect(barWidth(bars[0]!)).toBeLessThan(100);
        expect(barWidth(bars[0]!)).toBeGreaterThan(0);
      });

      test('cell-bar rule with a string comparator still matches numeric-looking cells', () => {
        const { bars } = renderCellBars(
          cellBarProps({
            values: ['1234.00', '5678.00'],
            showCellBars: false,
            rule: cellBarRule({
              operator: Comparator.Containing,
              targetValue: '23',
            }),
          }),
        );
        // "1234.00" contains "23"; parsing it to 1234 first would hide the text
        // from the comparator and drop the bar entirely.
        expect(bars[0]).toBeTruthy();
        expect(bars[1]).toBeNull();
      });

      test('cell-bar rule with a string target value still matches the cell it was written for', () => {
        const { bars } = renderCellBars(
          cellBarProps({
            values: ['1234', '5678'],
            showCellBars: false,
            // A String column renders a text input, so the target the control
            // persists is a string, and Equal compares it strictly. Parsing the
            // cell first would leave the rule unable to match its own cell.
            rule: cellBarRule({
              operator: Comparator.Equal,
              targetValue: '1234',
            }),
          }),
        );
        expect(bars[0]).toBeTruthy();
        expect(bars[1]).toBeNull();
      });

      test('bar geometry stays inside the cell when a column mixes numbers and numeric strings', () => {
        const props = transformProps({
          ...testData.raw,
          queriesData: [
            {
              ...testData.raw.queriesData[0],
              colnames: ['num'],
              coltypes: [GenericDataType.Numeric],
              data: [{ num: 50 }, { num: '-50' }, { num: '100' }],
            },
          ],
          rawFormData: {
            ...testData.raw.rawFormData,
            show_cell_bars: true,
          },
        });
        const { container } = render(
          ProviderWrapper({
            children: <TableChart {...props} sticky={false} />,
          }),
        );
        const bars = container.querySelectorAll('div.cell-bar');
        expect(bars.length).toBe(3);
        bars.forEach(bar => {
          // The range is built from the same parsed values the renderer uses,
          // so no cell — string or native — can measure past the column max.
          const width = barWidth(bar);
          expect(width).toBeGreaterThanOrEqual(0);
          expect(width).toBeLessThanOrEqual(100);
        });
      });

      test('a cell-bar rule leaves click-to-filter on the cells it does not match', () => {
        const setDataMask = jest.fn();
        const props = transformProps({
          ...testData.raw,
          queriesData: [
            {
              ...testData.raw.queriesData[0],
              colnames: ['name', 'num'],
              coltypes: [GenericDataType.String, GenericDataType.Numeric],
              data: [
                { name: 'a', num: 1 },
                { name: 'b', num: 9000 },
              ],
            },
          ],
          rawFormData: {
            ...testData.raw.rawFormData,
            show_cell_bars: false,
            conditional_formatting: [
              {
                colorScheme: '#ACE1C4',
                column: 'num',
                operator: Comparator.GreaterThan,
                targetValue: 5000,
                objectFormatting: ObjectFormattingEnum.CELL_BAR,
              },
            ],
          },
          emitCrossFilters: true,
        });
        const { container } = render(
          <ProviderWrapper>
            <TableChart
              {...props}
              emitCrossFilters
              setDataMask={setDataMask}
              sticky={false}
            />
          </ProviderWrapper>,
        );
        const rows = container.querySelectorAll('tbody tr');
        // Only the second row matches the rule and therefore only it draws a bar.
        expect(rows[0].querySelector('div.cell-bar')).toBeNull();
        expect(rows[1].querySelector('div.cell-bar')).toBeTruthy();
        // The matched cell draws a bar overlay, which would swallow the click,
        // so it must not cross-filter.
        const [, barCell] = rows[1].querySelectorAll('td');
        expect(barCell.querySelector('div.cell-bar')).toBeTruthy();
        fireEvent.click(barCell);
        // setDataMask also reports the table's client view on mount, so look
        // for a cross-filter call specifically.
        expect(
          setDataMask.mock.calls.some(
            (call: any[]) => call[0]?.filterState?.filters,
          ),
        ).toBe(false);
        // Click the bar column itself: a column-wide gate would have made the
        // first row's cell unclickable even though it draws nothing.
        const [, bareCell] = rows[0].querySelectorAll('td');
        expect(bareCell.querySelector('div.cell-bar')).toBeNull();
        fireEvent.click(bareCell);
        const crossFilterCall = setDataMask.mock.calls.find(
          (call: any[]) => call[0]?.filterState?.filters,
        );
        expect(crossFilterCall).toBeDefined();
        expect(crossFilterCall![0].filterState.filters).toEqual({ num: [1] });
      });

      test('a cell-bar rule matching a cell with no numeric value draws no bar', () => {
        const setDataMask = jest.fn();
        const props = transformProps({
          ...testData.raw,
          queriesData: [
            {
              ...testData.raw.queriesData[0],
              colnames: ['status', 'amount'],
              coltypes: [GenericDataType.String, GenericDataType.Numeric],
              data: [
                { status: 'urgent', amount: null },
                { status: 'urgent', amount: 'N/A' },
                { status: 'urgent', amount: 20 },
                { status: 'normal', amount: 10 },
              ],
            },
          ],
          rawFormData: {
            ...testData.raw.rawFormData,
            show_cell_bars: false,
            conditional_formatting: [
              {
                colorScheme: '#ACE1C4',
                column: 'status',
                columnFormatting: 'amount',
                operator: Comparator.Equal,
                targetValue: 'urgent',
                objectFormatting: ObjectFormattingEnum.CELL_BAR,
              },
            ],
          },
          emitCrossFilters: true,
        });
        const { container } = render(
          <ProviderWrapper>
            <TableChart
              {...props}
              emitCrossFilters
              setDataMask={setDataMask}
              sticky={false}
            />
          </ProviderWrapper>,
        );
        const rows = container.querySelectorAll('tbody tr');
        const amountCell = (row: number) => rows[row].querySelectorAll('td')[1];
        // The rule matches every urgent row, but null and "N/A" have no
        // magnitude, so they get no full-width band.
        expect(amountCell(0).querySelector('div.cell-bar')).toBeNull();
        expect(amountCell(1).querySelector('div.cell-bar')).toBeNull();
        expect(amountCell(2).querySelector('div.cell-bar')).toBeTruthy();
        expect(amountCell(3).querySelector('div.cell-bar')).toBeNull();
        // With no bar overlay, the empty cell keeps its click-to-filter.
        fireEvent.click(amountCell(1));
        const crossFilterCall = setDataMask.mock.calls.find(
          (call: any[]) => call[0]?.filterState?.filters,
        );
        expect(crossFilterCall).toBeDefined();
        expect(crossFilterCall![0].filterState.filters).toEqual({
          amount: ['N/A'],
        });
      });

      test('a numeric-as-string metric column gets scaled bars, not a full-width band', () => {
        const props = transformProps({
          ...testData.basic,
          queriesData: [
            {
              ...testData.basic.queriesData[0],
              colnames: ['name', 'num'],
              // The backend mis-reports the DECIMAL metric as a string type, so
              // only the cell-bar rule itself can switch on numeric coercion.
              coltypes: [GenericDataType.String, GenericDataType.String],
              // A DECIMAL metric delivered as strings is listed in `metrics` but
              // fails the every-value-is-a-number check, so the column is not
              // flagged as a metric and the numeric-column gate stays shut.
              data: [
                { name: 'a', num: '1000' },
                { name: 'b', num: '4000' },
                { name: 'c', num: '6000' },
              ],
            },
          ],
          rawFormData: {
            ...testData.basic.rawFormData,
            metrics: ['num'],
            percent_metrics: null,
            query_mode: QueryMode.Aggregate,
            show_cell_bars: false,
            conditional_formatting: [
              {
                colorScheme: '#ACE1C4',
                column: 'num',
                operator: Comparator.GreaterThan,
                targetValue: 1500,
                objectFormatting: ObjectFormattingEnum.CELL_BAR,
              },
            ],
          },
        });
        const { container } = render(
          ProviderWrapper({
            children: <TableChart {...props} sticky={false} />,
          }),
        );
        const bars = container.querySelectorAll('div.cell-bar');
        expect(bars.length).toBe(2);
        // 4000 against a [1000, 6000] range. A full-width band, which is what
        // the unresolved-geometry fallback paints, would read as 100.
        expect(barWidth(bars[0])).toBe(67);
      });

      test('a matching background rule does not flatten a matching cell bar to full width', () => {
        // A column can carry a background rule and a cell-bar rule that both
        // match the same cell. The background rule is applied first, and it used
        // to clear the flag that gates bar geometry, so the cell bar fell back to
        // the full-width band and every matching value read as equal magnitude.
        const { bars } = renderCellBars(
          cellBarProps({
            values: [0, 4000, 10000],
            showCellBars: false,
            rule: [
              {
                colorScheme: '#D9D9D9',
                column: 'num',
                operator: Comparator.GreaterThan,
                targetValue: -1,
                objectFormatting: ObjectFormattingEnum.BACKGROUND_COLOR,
              },
              cellBarRule({ operator: Comparator.None }),
            ],
          }),
        );
        // Every cell matches both rules, so the flag is cleared on every cell.
        // The bar must still be scaled against the column range: 4000 of
        // [0, 10000] is 40%, not the 100% the fallback band paints.
        expect(bars.map(barWidth)).toEqual([0, 40, 100]);
      });

      test('a non-finite value is not treated as a magnitude', () => {
        const props = transformProps({
          ...testData.raw,
          queriesData: [
            {
              ...testData.raw.queriesData[0],
              colnames: ['num'],
              coltypes: [GenericDataType.Numeric],
              data: [
                { num: 10 },
                { num: 'Infinity' },
                { num: 20 },
                { num: Number.POSITIVE_INFINITY },
              ],
            },
          ],
          rawFormData: {
            ...testData.raw.rawFormData,
            show_cell_bars: true,
          },
        });
        const { container } = render(
          ProviderWrapper({
            children: <TableChart {...props} sticky={false} />,
          }),
        );
        const rows = container.querySelectorAll('tbody tr');
        // An infinite magnitude — as a string or as a native number — would
        // stretch the range to [10, Infinity] and collapse every finite cell's
        // bar to 0%. Excluding both leaves [10, 20].
        expect(barWidth(rows[0].querySelector('div.cell-bar')!)).toBe(50);
        expect(barWidth(rows[2].querySelector('div.cell-bar')!)).toBe(100);
      });

      test('the bar keeps its color and geometry in an overridable stylesheet', () => {
        const { bars } = renderCellBars(
          cellBarProps({
            values: [1234, 10000],
            showCellBars: true,
            rule: cellBarRule({
              operator: Comparator.Equal,
              targetValue: 1234,
            }),
          }),
        );
        // The `cell-bar` classes exist so saved dashboard CSS can restyle the
        // bar. An inline style outranks every stylesheet, which would make
        // rules like `.cell-bar.positive { background-color: red; }` dead
        // weight unless the user added `!important`, so the bar must carry no
        // inline style at all.
        bars.forEach(bar => {
          expect(bar).toBeTruthy();
          expect(bar!.getAttribute('style')).toBeNull();
        });
        // The geometry still has to reach the bar, and from a rule rather than
        // an attribute — otherwise the width assertions above would be
        // asserting on nothing.
        expect(barWidth(bars[1]!)).toBe(100);
      });

      test('render cell bars even when column contains NULL values', () => {
        const props = transformProps({
          ...testData.raw,
          queriesData: [
            {
              ...testData.raw.queriesData[0],
              colnames: ['category', 'value1', 'value2', 'value3', 'value4'],
              coltypes: [
                GenericDataType.String,
                GenericDataType.Numeric,
                GenericDataType.Numeric,
                GenericDataType.Numeric,
                GenericDataType.Numeric,
              ],
              data: [
                {
                  category: 'Category A',
                  value1: 10,
                  value2: 20,
                  value3: 30,
                  value4: null,
                },
                {
                  category: 'Category B',
                  value1: 15,
                  value2: 25,
                  value3: 35,
                  value4: 100,
                },
                {
                  category: 'Category C',
                  value1: 18,
                  value2: 28,
                  value3: 38,
                  value4: null,
                },
              ],
            },
          ],
          rawFormData: {
            ...testData.raw.rawFormData,
            show_cell_bars: true,
            metrics: ['value1', 'value2', 'value3', 'value4'],
          },
        });

        const { container } = render(
          ProviderWrapper({
            children: <TableChart {...props} sticky={false} />,
          }),
        );

        // Get all cell bars - should exist for both columns with and without NULL values
        const cellBars = container.querySelectorAll('div.cell-bar');

        // Should have cell bars in all numeric columns, even those with NULL values
        // value1, value2, value3 all have 3 values, value4 has 1 non-NULL value
        // Total: 3 + 3 + 3 + 1 = 10 cell bars
        expect(cellBars.length).toBeGreaterThan(0);

        // Specifically check that value4 column (which has NULLs) still renders bars for non-NULL cells
        const rows = container.querySelectorAll('tbody tr');
        expect(rows.length).toBe(3);

        // Row 2 should have a cell bar in value4 column (value: 100)
        const row2Cells = rows[1].querySelectorAll('td');
        const [, , , , value4Cell] = row2Cells; // 5th column (0-indexed)
        const value4Bar = value4Cell.querySelector('div.cell-bar');
        expect(value4Bar).toBeTruthy();
      });

      test('render color with string column color formatter(operator begins with)', () => {
        render(
          ProviderWrapper({
            children: (
              <TableChart
                {...transformProps({
                  ...testData.advanced,
                  rawFormData: {
                    ...testData.advanced.rawFormData,
                    conditional_formatting: [
                      {
                        colorScheme: '#ACE1C4',
                        column: 'name',
                        operator: 'begins with',
                        targetValue: 'J',
                      },
                    ],
                  },
                })}
              />
            ),
          }),
        );

        expect(getComputedStyle(screen.getByText('Joe')).background).toBe(
          'rgb(172, 225, 196)',
        );
        expect(getComputedStyle(screen.getByText('Michael')).background).toBe(
          'rgba(0, 0, 0, 0)',
        );
      });

      test('render color with two conditions joined by AND', () => {
        render(
          ProviderWrapper({
            children: (
              <TableChart
                {...transformProps({
                  ...testData.advanced,
                  rawFormData: {
                    ...testData.advanced.rawFormData,
                    conditional_formatting: [
                      {
                        colorScheme: '#ACE1C4',
                        column: 'name',
                        operator: 'begins with',
                        targetValue: 'M',
                        additionalCondition: {
                          column: 'sum__num',
                          operator: '>',
                          targetValue: 100000,
                        },
                      },
                    ],
                  },
                })}
              />
            ),
          }),
        );

        expect(getComputedStyle(screen.getByText('Michael')).background).toBe(
          'rgb(172, 225, 196)',
        );
        expect(getComputedStyle(screen.getByText('Maria')).background).toBe(
          'rgba(0, 0, 0, 0)',
        );
        expect(getComputedStyle(screen.getByText('Joe')).background).toBe(
          'rgba(0, 0, 0, 0)',
        );
      });

      test('render color with two conditions joined by OR', () => {
        render(
          ProviderWrapper({
            children: (
              <TableChart
                {...transformProps({
                  ...testData.advanced,
                  rawFormData: {
                    ...testData.advanced.rawFormData,
                    conditional_formatting: [
                      {
                        colorScheme: '#ACE1C4',
                        column: 'name',
                        operator: 'begins with',
                        targetValue: 'J',
                        conditionJoin: 'OR',
                        additionalCondition: {
                          column: 'sum__num',
                          operator: '<',
                          targetValue: 20000,
                        },
                      },
                    ],
                  },
                })}
              />
            ),
          }),
        );

        expect(getComputedStyle(screen.getByText('Joe')).background).toBe(
          'rgb(172, 225, 196)',
        );
        expect(getComputedStyle(screen.getByText('Maria')).background).toBe(
          'rgb(172, 225, 196)',
        );
        expect(getComputedStyle(screen.getByText('Michael')).background).toBe(
          'rgba(0, 0, 0, 0)',
        );
      });

      test('render color with string column color formatter (operator ends with)', () => {
        render(
          ProviderWrapper({
            children: (
              <TableChart
                {...transformProps({
                  ...testData.advanced,
                  rawFormData: {
                    ...testData.advanced.rawFormData,
                    conditional_formatting: [
                      {
                        colorScheme: '#ACE1C4',
                        column: 'name',
                        operator: 'ends with',
                        targetValue: 'ia',
                      },
                    ],
                  },
                })}
              />
            ),
          }),
        );
        expect(getComputedStyle(screen.getByText('Maria')).background).toBe(
          'rgb(172, 225, 196)',
        );
        expect(getComputedStyle(screen.getByText('Joe')).background).toBe(
          'rgba(0, 0, 0, 0)',
        );
      });

      test('render color with string column color formatter (operator containing)', () => {
        render(
          ProviderWrapper({
            children: (
              <TableChart
                {...transformProps({
                  ...testData.advanced,
                  rawFormData: {
                    ...testData.advanced.rawFormData,
                    conditional_formatting: [
                      {
                        colorScheme: '#ACE1C4',
                        column: 'name',
                        operator: 'containing',
                        targetValue: 'c',
                      },
                    ],
                  },
                })}
              />
            ),
          }),
        );
        expect(getComputedStyle(screen.getByText('Michael')).background).toBe(
          'rgb(172, 225, 196)',
        );
        expect(getComputedStyle(screen.getByText('Joe')).background).toBe(
          'rgba(0, 0, 0, 0)',
        );
      });

      test('render color with string column color formatter (operator not containing)', () => {
        render(
          ProviderWrapper({
            children: (
              <TableChart
                {...transformProps({
                  ...testData.advanced,
                  rawFormData: {
                    ...testData.advanced.rawFormData,
                    conditional_formatting: [
                      {
                        colorScheme: '#ACE1C4',
                        column: 'name',
                        operator: 'not containing',
                        targetValue: 'i',
                      },
                    ],
                  },
                })}
              />
            ),
          }),
        );
        expect(getComputedStyle(screen.getByText('Joe')).background).toBe(
          'rgb(172, 225, 196)',
        );
        expect(getComputedStyle(screen.getByText('Michael')).background).toBe(
          'rgba(0, 0, 0, 0)',
        );
      });

      test('render color with string column color formatter (operator =)', () => {
        render(
          ProviderWrapper({
            children: (
              <TableChart
                {...transformProps({
                  ...testData.advanced,
                  rawFormData: {
                    ...testData.advanced.rawFormData,
                    conditional_formatting: [
                      {
                        colorScheme: '#ACE1C4',
                        column: 'name',
                        operator: '=',
                        targetValue: 'Joe',
                      },
                    ],
                  },
                })}
              />
            ),
          }),
        );
        expect(getComputedStyle(screen.getByText('Joe')).background).toBe(
          'rgb(172, 225, 196)',
        );
        expect(getComputedStyle(screen.getByText('Michael')).background).toBe(
          'rgba(0, 0, 0, 0)',
        );
      });

      test('render color with string column color formatter (operator None)', () => {
        render(
          ProviderWrapper({
            children: (
              <TableChart
                {...transformProps({
                  ...testData.advanced,
                  rawFormData: {
                    ...testData.advanced.rawFormData,
                    conditional_formatting: [
                      {
                        colorScheme: '#ACE1C4',
                        column: 'name',
                        operator: 'None',
                      },
                    ],
                  },
                })}
              />
            ),
          }),
        );
        expect(getComputedStyle(screen.getByText('Joe')).background).toBe(
          'rgb(172, 225, 196)',
        );
        expect(getComputedStyle(screen.getByText('Michael')).background).toBe(
          'rgb(172, 225, 196)',
        );
        expect(getComputedStyle(screen.getByText('Maria')).background).toBe(
          'rgb(172, 225, 196)',
        );
      });

      test('render color with boolean column color formatter (operator is true)', () => {
        render(
          ProviderWrapper({
            children: (
              <TableChart
                {...transformProps({
                  ...testData.nameAndBoolean,
                  rawFormData: {
                    ...testData.nameAndBoolean.rawFormData,
                    conditional_formatting: [
                      {
                        colorScheme: '#ACE1C4',
                        column: 'is_adult',
                        operator: 'is true',
                        targetValue: '',
                      },
                    ],
                  },
                })}
              />
            ),
          }),
        );
        expect(getComputedStyle(screen.getByText('true')).background).toBe(
          'rgb(172, 225, 196)',
        );
        expect(getComputedStyle(screen.getByText('false')).background).toBe(
          'rgba(0, 0, 0, 0)',
        );
      });

      test('render color with boolean column color formatter (operator is false)', () => {
        render(
          ProviderWrapper({
            children: (
              <TableChart
                {...transformProps({
                  ...testData.nameAndBoolean,
                  rawFormData: {
                    ...testData.nameAndBoolean.rawFormData,
                    conditional_formatting: [
                      {
                        colorScheme: '#ACE1C4',
                        column: 'is_adult',
                        operator: 'is false',
                        targetValue: '',
                      },
                    ],
                  },
                })}
              />
            ),
          }),
        );
        expect(getComputedStyle(screen.getByText('false')).background).toBe(
          'rgb(172, 225, 196)',
        );
        expect(getComputedStyle(screen.getByText('true')).background).toBe(
          'rgba(0, 0, 0, 0)',
        );
      });

      test('render color with boolean column color formatter (operator is null)', () => {
        render(
          ProviderWrapper({
            children: (
              <TableChart
                {...transformProps({
                  ...testData.nameAndBoolean,
                  rawFormData: {
                    ...testData.nameAndBoolean.rawFormData,
                    conditional_formatting: [
                      {
                        colorScheme: '#ACE1C4',
                        column: 'is_adult',
                        operator: 'is null',
                        targetValue: '',
                      },
                    ],
                  },
                })}
              />
            ),
          }),
        );
        expect(getComputedStyle(screen.getByText('N/A')).background).toBe(
          'rgb(172, 225, 196)',
        );
        expect(getComputedStyle(screen.getByText('true')).background).toBe(
          'rgba(0, 0, 0, 0)',
        );
        expect(getComputedStyle(screen.getByText('false')).background).toBe(
          'rgba(0, 0, 0, 0)',
        );
      });

      test('render color with boolean column color formatter (operator is not null)', () => {
        render(
          ProviderWrapper({
            children: (
              <TableChart
                {...transformProps({
                  ...testData.nameAndBoolean,
                  rawFormData: {
                    ...testData.nameAndBoolean.rawFormData,
                    conditional_formatting: [
                      {
                        colorScheme: '#ACE1C4',
                        column: 'is_adult',
                        operator: 'is not null',
                        targetValue: '',
                      },
                    ],
                  },
                })}
              />
            ),
          }),
        );
        const trueElements = screen.getAllByText('true');
        const falseElements = screen.getAllByText('false');
        expect(getComputedStyle(trueElements[0]).background).toBe(
          'rgb(172, 225, 196)',
        );
        expect(getComputedStyle(falseElements[0]).background).toBe(
          'rgb(172, 225, 196)',
        );
        expect(getComputedStyle(screen.getByText('N/A')).background).toBe(
          'rgba(0, 0, 0, 0)',
        );
      });

      test('render color with column color formatter to entire row', () => {
        render(
          ProviderWrapper({
            children: (
              <TableChart
                {...transformProps({
                  ...testData.advanced,
                  rawFormData: {
                    ...testData.advanced.rawFormData,
                    conditional_formatting: [
                      {
                        colorScheme: '#ACE1C4',
                        column: 'sum__num',
                        operator: '>',
                        targetValue: 2467,
                        columnFormatting: ObjectFormattingEnum.ENTIRE_ROW,
                      },
                    ],
                  },
                })}
              />
            ),
          }),
        );

        expect(getComputedStyle(screen.getByText('Michael')).background).toBe(
          'rgb(172, 225, 196)',
        );
        expect(getComputedStyle(screen.getByTitle('2467063')).background).toBe(
          'rgb(172, 225, 196)',
        );
        expect(getComputedStyle(screen.getByTitle('0.123456')).background).toBe(
          'rgb(172, 225, 196)',
        );
      });

      test('display text color using column color formatter', () => {
        render(
          ProviderWrapper({
            children: (
              <TableChart
                {...transformProps({
                  ...testData.advanced,
                  rawFormData: {
                    ...testData.advanced.rawFormData,
                    conditional_formatting: [
                      {
                        colorScheme: '#ACE1C4',
                        column: 'sum__num',
                        operator: '>',
                        targetValue: 2467,
                        objectFormatting: ObjectFormattingEnum.TEXT_COLOR,
                      },
                    ],
                  },
                })}
              />
            ),
          }),
        );

        expect(getComputedStyle(screen.getByTitle('2467063')).color).toBe(
          'rgb(172, 225, 196)',
        );
        expect((screen.getByTitle('2467') as HTMLElement).style.color).toBe('');
      });

      test('display text color using column color formatter for entire row', () => {
        render(
          ProviderWrapper({
            children: (
              <TableChart
                {...transformProps({
                  ...testData.advanced,
                  rawFormData: {
                    ...testData.advanced.rawFormData,
                    conditional_formatting: [
                      {
                        colorScheme: '#ACE1C4',
                        column: 'sum__num',
                        operator: '>',
                        targetValue: 2467,
                        columnFormatting: ObjectFormattingEnum.ENTIRE_ROW,
                        objectFormatting: ObjectFormattingEnum.TEXT_COLOR,
                      },
                    ],
                  },
                })}
              />
            ),
          }),
        );

        expect(getComputedStyle(screen.getByText('Michael')).color).toBe(
          'rgb(172, 225, 196)',
        );
        expect(getComputedStyle(screen.getByTitle('2467063')).color).toBe(
          'rgb(172, 225, 196)',
        );
        expect(getComputedStyle(screen.getByTitle('0.123456')).color).toBe(
          'rgb(172, 225, 196)',
        );
      });

      test('derive readable text color from dark background formatting', () => {
        render(
          ProviderWrapper({
            children: (
              <TableChart
                {...transformProps({
                  ...testData.advanced,
                  rawFormData: {
                    ...testData.advanced.rawFormData,
                    conditional_formatting: [
                      {
                        colorScheme: '#111111',
                        column: 'sum__num',
                        operator: '>',
                        targetValue: 2467,
                        useGradient: false,
                      },
                    ],
                  },
                })}
              />
            ),
          }),
        );

        expect(getComputedStyle(screen.getByTitle('2467063')).background).toBe(
          'rgb(17, 17, 17)',
        );
        expect(getComputedStyle(screen.getByTitle('2467063')).color).toBe(
          'rgb(255, 255, 255)',
        );
      });

      test('keep explicit text color over adaptive contrast', () => {
        render(
          ProviderWrapper({
            children: (
              <TableChart
                {...transformProps({
                  ...testData.advanced,
                  rawFormData: {
                    ...testData.advanced.rawFormData,
                    conditional_formatting: [
                      {
                        colorScheme: '#111111',
                        column: 'sum__num',
                        operator: '>',
                        targetValue: 2467,
                        useGradient: false,
                      },
                      {
                        colorScheme: '#ACE1C4',
                        column: 'sum__num',
                        operator: '>',
                        targetValue: 2467,
                        objectFormatting: ObjectFormattingEnum.TEXT_COLOR,
                      },
                    ],
                  },
                })}
              />
            ),
          }),
        );

        expect(getComputedStyle(screen.getByTitle('2467063')).background).toBe(
          'rgb(17, 17, 17)',
        );
        expect(getComputedStyle(screen.getByTitle('2467063')).color).toBe(
          'rgb(172, 225, 196)',
        );
      });

      test('support legacy toTextColor formatters', () => {
        render(
          ProviderWrapper({
            children: (
              <TableChart
                {...transformProps({
                  ...testData.advanced,
                  rawFormData: {
                    ...testData.advanced.rawFormData,
                    conditional_formatting: [
                      {
                        colorScheme: '#111111',
                        column: 'sum__num',
                        operator: '>',
                        targetValue: 2467,
                        useGradient: false,
                      },
                      {
                        colorScheme: '#ACE1C4',
                        column: 'sum__num',
                        operator: '>',
                        targetValue: 2467,
                        toTextColor: true,
                      },
                    ],
                  },
                })}
              />
            ),
          }),
        );

        expect(getComputedStyle(screen.getByTitle('2467063')).background).toBe(
          'rgb(17, 17, 17)',
        );
        expect(getComputedStyle(screen.getByTitle('2467063')).color).toBe(
          'rgb(172, 225, 196)',
        );
      });

      test('use striped row surface when deriving adaptive text color', () => {
        const backgroundColor = Array.from(
          { length: 0xff },
          (_, index) => `#000000${(index + 1).toString(16).padStart(2, '0')}`,
        ).find(candidate => {
          const baseColor = getTextColorForBackground(
            { backgroundColor: candidate },
            supersetTheme.colorBgBase,
          );
          const layoutColor = getTextColorForBackground(
            { backgroundColor: candidate },
            supersetTheme.colorBgLayout,
          );
          return baseColor !== layoutColor;
        });

        expect(backgroundColor).toBeDefined();

        render(
          ProviderWrapper({
            children: (
              <TableChart
                {...transformProps({
                  ...testData.advanced,
                  rawFormData: {
                    ...testData.advanced.rawFormData,
                    conditional_formatting: [
                      {
                        colorScheme: backgroundColor,
                        column: 'sum__num',
                        operator: '>',
                        targetValue: 2000,
                        useGradient: false,
                      },
                    ],
                  },
                })}
              />
            ),
          }),
        );

        expect(getComputedStyle(screen.getByTitle('2467063')).color).toBe(
          getTextColorForBackground(
            { backgroundColor },
            supersetTheme.colorBgLayout,
          ),
        );
        expect(getComputedStyle(screen.getByTitle('2467')).color).toBe(
          getTextColorForBackground(
            { backgroundColor },
            supersetTheme.colorBgBase,
          ),
        );
      });

      test('render color with useGradient false returns solid color', () => {
        render(
          ProviderWrapper({
            children: (
              <TableChart
                {...transformProps({
                  ...testData.advanced,
                  rawFormData: {
                    ...testData.advanced.rawFormData,
                    conditional_formatting: [
                      {
                        colorScheme: '#ACE1C4',
                        column: 'sum__num',
                        operator: '>',
                        targetValue: 2467,
                        useGradient: false,
                      },
                    ],
                  },
                })}
              />
            ),
          }),
        );

        // When useGradient is false, should return solid color (no opacity variation)
        // The color should be the same for all matching values
        expect(getComputedStyle(screen.getByTitle('2467063')).background).toBe(
          'rgb(172, 225, 196)',
        );
        expect(getComputedStyle(screen.getByTitle('2467')).background).toBe(
          'rgba(0, 0, 0, 0)',
        );
      });

      test('render color with useGradient true returns gradient color', () => {
        render(
          ProviderWrapper({
            children: (
              <TableChart
                {...transformProps({
                  ...testData.advanced,
                  rawFormData: {
                    ...testData.advanced.rawFormData,
                    conditional_formatting: [
                      {
                        colorScheme: '#ACE1C4',
                        column: 'sum__num',
                        operator: '>',
                        targetValue: 2467,
                        useGradient: true,
                      },
                    ],
                  },
                })}
              />
            ),
          }),
        );

        // When useGradient is true, should return gradient color with opacity
        expect(getComputedStyle(screen.getByTitle('2467063')).background).toBe(
          'rgb(172, 225, 196)',
        );
        expect(getComputedStyle(screen.getByTitle('2467')).background).toBe(
          'rgba(0, 0, 0, 0)',
        );
      });

      test('render color with useGradient undefined defaults to gradient (backward compatibility)', () => {
        render(
          ProviderWrapper({
            children: (
              <TableChart
                {...transformProps({
                  ...testData.advanced,
                  rawFormData: {
                    ...testData.advanced.rawFormData,
                    conditional_formatting: [
                      {
                        colorScheme: '#ACE1C4',
                        column: 'sum__num',
                        operator: '>',
                        targetValue: 2467,
                      },
                    ],
                  },
                })}
              />
            ),
          }),
        );

        // When useGradient is undefined, should default to gradient for backward compatibility
        expect(getComputedStyle(screen.getByTitle('2467063')).background).toBe(
          'rgb(172, 225, 196)',
        );
        expect(getComputedStyle(screen.getByTitle('2467')).background).toBe(
          'rgba(0, 0, 0, 0)',
        );
      });

      test('render color with useGradient false and None operator returns solid color', () => {
        render(
          ProviderWrapper({
            children: (
              <TableChart
                {...transformProps({
                  ...testData.advanced,
                  rawFormData: {
                    ...testData.advanced.rawFormData,
                    conditional_formatting: [
                      {
                        colorScheme: '#ACE1C4',
                        column: 'sum__num',
                        operator: 'None',
                        useGradient: false,
                      },
                    ],
                  },
                })}
              />
            ),
          }),
        );

        // When useGradient is false with None operator, all values should have solid color
        expect(getComputedStyle(screen.getByTitle('2467063')).background).toBe(
          'rgb(172, 225, 196)',
        );
        expect(getComputedStyle(screen.getByTitle('2467')).background).toBe(
          'rgb(172, 225, 196)',
        );
      });

      test('clicking a cell emits cross-filter, clicking again clears it', () => {
        const setDataMask = jest.fn();
        const props = transformProps({
          ...testData.basic,
          hooks: { setDataMask },
          emitCrossFilters: true,
        });
        const { rerender } = render(
          <ProviderWrapper>
            <TableChart
              {...props}
              emitCrossFilters
              setDataMask={setDataMask}
              sticky={false}
            />
          </ProviderWrapper>,
        );

        // Click a string cell to apply cross-filter
        const nameCell = screen.getByText('Michael');
        fireEvent.click(nameCell);

        // Find the cross-filter call (not the ownState call)
        const crossFilterCall = setDataMask.mock.calls.find(
          (call: any[]) => call[0]?.filterState?.filters,
        );
        expect(crossFilterCall).toBeDefined();
        const [firstCallArg] = crossFilterCall!;
        // Should set the filter
        expect(firstCallArg.filterState.filters).toEqual({
          name: ['Michael'],
        });
        expect(firstCallArg.extraFormData.filters).toEqual(
          expect.arrayContaining([
            expect.objectContaining({
              col: 'name',
              op: 'IN',
              val: ['Michael'],
            }),
          ]),
        );

        // Now simulate Redux updating the filters prop (as would happen in dashboard)
        setDataMask.mockClear();
        rerender(
          <ProviderWrapper>
            <TableChart
              {...props}
              emitCrossFilters
              setDataMask={setDataMask}
              filters={{ name: ['Michael'] }}
              sticky={false}
            />
          </ProviderWrapper>,
        );

        // The cell should now have the active filter class
        const activeCells = document.querySelectorAll('.dt-is-active-filter');
        expect(activeCells.length).toBeGreaterThan(0);

        // Click same cell again to clear cross-filter
        setDataMask.mockClear();
        const sameCellAgain = screen.getByText('Michael');
        fireEvent.click(sameCellAgain);

        // Find the cross-filter clearing call
        const clearCall = setDataMask.mock.calls.find(
          (call: any[]) => call[0]?.filterState !== undefined,
        );
        expect(clearCall).toBeDefined();
        const [secondCallArg] = clearCall!;
        // Should clear the filter
        expect(secondCallArg.filterState.filters).toBeNull();
        expect(secondCallArg.extraFormData.filters).toEqual([]);
      });

      const clickTemporalNumericStringCell = (queryMode: QueryMode) => {
        const setDataMask = jest.fn<void, [DataMask]>();
        const timestamp = 1777248000000;
        const props = transformProps({
          ...testData.basic,
          rawFormData: {
            ...testData.basic.rawFormData,
            query_mode: queryMode,
            all_columns:
              queryMode === QueryMode.Raw ? ['install_date'] : undefined,
            groupby:
              queryMode === QueryMode.Aggregate ? ['install_date'] : undefined,
            time_grain_sqla: TimeGranularity.MONTH,
            temporal_columns_lookup: { install_date: true },
          },
          hooks: { setDataMask },
          emitCrossFilters: true,
        });

        render(
          <ProviderWrapper>
            <TableChart
              {...props}
              data={[{ install_date: String(timestamp) }]}
              columns={[
                {
                  key: 'install_date',
                  label: 'install_date',
                  dataType: GenericDataType.Temporal,
                  isNumeric: false,
                  isMetric: false,
                  isPercentMetric: false,
                  formatter: String,
                  config: {},
                },
              ]}
              emitCrossFilters
              setDataMask={setDataMask}
              sticky={false}
            />
          </ProviderWrapper>,
        );

        fireEvent.click(screen.getByText(String(timestamp)));

        const crossFilterCall = setDataMask.mock.calls.find(
          call => call[0].filterState?.filters,
        );
        expect(crossFilterCall).toBeDefined();
        return crossFilterCall?.[0].extraFormData?.filters;
      };

      test('includes grain for an aggregated physical temporal column', () => {
        expect(clickTemporalNumericStringCell(QueryMode.Aggregate)).toEqual([
          {
            col: 'install_date',
            op: 'IN',
            val: [1777248000000],
            grain: TimeGranularity.MONTH,
          },
        ]);
      });

      test('omits grain for a raw temporal column', () => {
        expect(clickTemporalNumericStringCell(QueryMode.Raw)).toEqual([
          {
            col: 'install_date',
            op: 'IN',
            val: [1777248000000],
          },
        ]);
      });

      test('cross-filter toggle works with DateWithFormatter values', () => {
        const setDataMask = jest.fn();
        const props = transformProps({
          ...testData.basic,
          hooks: { setDataMask },
          emitCrossFilters: true,
        });

        // The data has a __timestamp column with DateWithFormatter values
        // after processDataRecords. Let's verify this.
        const timestampVal = props.data[0].__timestamp;
        expect(timestampVal).toBeInstanceOf(DateWithFormatter);

        const { rerender } = render(
          <ProviderWrapper>
            <TableChart
              {...props}
              emitCrossFilters
              setDataMask={setDataMask}
              sticky={false}
            />
          </ProviderWrapper>,
        );

        // Click a timestamp cell - find it by text content
        const timestampCell = screen.getByText('2020-01-01 12:34:56');
        fireEvent.click(timestampCell);

        const crossFilterCall = setDataMask.mock.calls.find(
          (call: any[]) => call[0]?.filterState?.filters,
        );
        expect(crossFilterCall).toBeDefined();
        const [firstCallArg] = crossFilterCall!;

        // Now re-render with the filters from the first click
        // This simulates what happens via Redux in the real app
        setDataMask.mockClear();
        rerender(
          <ProviderWrapper>
            <TableChart
              {...props}
              emitCrossFilters
              setDataMask={setDataMask}
              filters={firstCallArg.filterState.filters}
              sticky={false}
            />
          </ProviderWrapper>,
        );

        // The timestamp cell should be active
        const activeCells = document.querySelectorAll('.dt-is-active-filter');
        expect(activeCells.length).toBeGreaterThan(0);

        // Click the same timestamp cell again to clear
        setDataMask.mockClear();
        const sameCell = screen.getByText('2020-01-01 12:34:56');
        fireEvent.click(sameCell);

        const clearCall = setDataMask.mock.calls.find(
          (call: any[]) => call[0]?.filterState !== undefined,
        );
        expect(clearCall).toBeDefined();
        // Should CLEAR the filter (not re-apply it)
        expect(clearCall![0].filterState.filters).toBeNull();
        expect(clearCall![0].extraFormData.filters).toEqual([]);
      });

      test('cross-filter toggle clears when DateWithFormatter references differ', () => {
        // Regression test: when memoizeOne cache misses between renders,
        // new DateWithFormatter instances are created with different references.
        // isActiveFilterValue must compare by time value, not reference.
        const setDataMask = jest.fn();
        const props = transformProps({
          ...testData.basic,
          hooks: { setDataMask },
          emitCrossFilters: true,
        });

        const timestampVal = props.data[0].__timestamp as DateWithFormatter;
        expect(timestampVal).toBeInstanceOf(DateWithFormatter);

        // Build filters with a DIFFERENT DateWithFormatter instance (same time value)
        const filterKey = '__timestamp';
        const differentRef = new DateWithFormatter(timestampVal.input, {
          formatter: timestampVal.formatter,
        });
        expect(differentRef).not.toBe(timestampVal); // different reference
        expect(differentRef.getTime()).toBe(timestampVal.getTime()); // same time

        const { container } = render(
          <ProviderWrapper>
            <TableChart
              {...props}
              emitCrossFilters
              setDataMask={setDataMask}
              filters={{ [filterKey]: [differentRef] }}
              sticky={false}
            />
          </ProviderWrapper>,
        );

        // The cell should show active filter despite different reference
        const activeCells = container.querySelectorAll('.dt-is-active-filter');
        expect(activeCells.length).toBeGreaterThan(0);

        // Clicking should CLEAR the filter, not re-apply it
        setDataMask.mockClear();
        const timestampCell = screen.getByText('2020-01-01 12:34:56');
        fireEvent.click(timestampCell);

        const clearCall = setDataMask.mock.calls.find(
          (call: any[]) => call[0]?.filterState !== undefined,
        );
        expect(clearCall).toBeDefined();
        expect(clearCall![0].filterState.filters).toBeNull();
        expect(clearCall![0].extraFormData.filters).toEqual([]);
      });

      test('page size selector arrow stays above resize handles (#39305)', () => {
        // .resize-handle elements in dashboard ResizableContainer sit at
        // z-index: 10 — the page size arrow must stack above them or it
        // gets covered on dashboard charts.
        const { container } = render(
          ProviderWrapper({
            children: (
              <TableChart {...transformProps(testData.basic)} sticky={false} />
            ),
          }),
        );

        const arrow = container.querySelector(
          '.dt-select-page-size .ant-select .ant-select-suffix',
        );
        expect(arrow).not.toBeNull();
        expect(getComputedStyle(arrow as HTMLElement).zIndex).toBe('11');
      });

      test('recalculates totals when user filters data', async () => {
        const formDataWithTotals = {
          ...testData.basic.formData,
          show_totals: true,
          include_search: true,
          server_pagination: false,
          metrics: ['sum__num'],
        };

        const [{ data }] = testData.basic.queriesData;
        const totalBeforeFilter = data.reduce(
          (sum, row) => sum + Number(row.sum__num || 0),
          0,
        );
        const totalAfterFilter =
          data.find(item => item.name === 'Michael')?.sum__num || 0;

        const props = transformProps({
          ...testData.basic,
          formData: formDataWithTotals,
        });
        props.totals = { sum__num: totalBeforeFilter };
        props.includeSearch = true;
        render(
          <ProviderWrapper>
            <TableChart {...props} sticky={false} />
          </ProviderWrapper>,
        );

        const table = screen.getByRole('table');
        const totalCellBefore = within(table).getByText(
          String(totalBeforeFilter),
        );
        expect(totalCellBefore).toBeInTheDocument();

        const searchInput = screen.getByRole('textbox');
        fireEvent.change(searchInput, { target: { value: 'Michael' } });

        await waitFor(() => {
          const totalCellAfter = within(table).getByText(
            String(totalAfterFilter),
          );
          expect(totalCellAfter).toBeInTheDocument();
        });
      });

      test('does not crash when a comparison-color-formatter array has no entry for a rendered row', () => {
        // Regression test: the per-cell comparison-color lookups in the Cell
        // renderer (`basicColorFormatters`/`basicColorColumnFormatters`,
        // indexed by `row.index`) must stay safe even if those arrays ever
        // end up with fewer entries than the number of rendered rows -- e.g.
        // when "Show summary" is combined with time comparison and a
        // comparison-based conditional color scheme ("Green for increase,
        // red for decrease") applied to a Time Comparison column. Without
        // the `?.` guard on the array-index lookup, this throws
        // `TypeError: Cannot read properties of undefined (reading 'Main
        // metric_1')`.
        const propsInput = {
          ...testData.comparison,
          rawFormData: {
            ...testData.comparison.rawFormData,
            conditional_formatting: [
              { column: 'Main metric_1', colorScheme: ColorSchemeEnum.Green },
            ],
          },
        };
        const transformedProps = transformProps(propsInput);
        expect(transformedProps.data).toHaveLength(2);
        expect(transformedProps.basicColorColumnFormatters).toHaveLength(2);

        // Simulate the row-count mismatch: the formatter array has an entry
        // for only the first row, matching the shape of the bug (an entry
        // missing for one of the rendered rows).
        const propsWithMissingFormatterEntry = {
          ...transformedProps,
          basicColorColumnFormatters:
            transformedProps.basicColorColumnFormatters!.slice(0, 1),
        };

        expect(() =>
          render(
            ProviderWrapper({
              children: (
                <TableChart
                  {...propsWithMissingFormatterEntry}
                  sticky={false}
                />
              ),
            }),
          ),
        ).not.toThrow();

        // the row that still has a formatter entry keeps its comparison
        // background color and arrow: the "Main metric_1" cell for the
        // first row (value 100) renders before the derived "△ metric_1"
        // cell that happens to share the same value and aria label.
        const [styledCell] = screen.getAllByTitle('100');
        expect(styledCell).toHaveTextContent('↑100');
        expect(getComputedStyle(styledCell).background).toContain(
          getBasicColorStyle(1, ColorSchemeEnum.Green, supersetTheme)
            .backgroundColor,
        );

        // the row missing a formatter entry falls back to the row-level
        // comparison arrow instead of losing it: before the fix, this row's
        // arrow was silently cleared (and its color, computed the same way,
        // would have flipped to the "decrease" color) whenever the
        // column-specific lookup for this row was undefined.
        const arrowCell = screen
          .getAllByTitle('110')
          .find(cell => cell.querySelector('span'));
        expect(arrowCell).toHaveTextContent('↑110');
        expect(getComputedStyle(arrowCell!).background).toContain(
          getBasicColorStyle(1, ColorSchemeEnum.Green, supersetTheme)
            .backgroundColor,
        );
        // the fallback arrow itself must also keep the "increase" color --
        // asserting only the cell background would still pass if the arrow's
        // own color had regressed to the "decrease" color.
        expect(arrowCell!.querySelector('span')).toHaveStyle({
          color: supersetTheme.colorSuccess,
        });
      });

      test('preserves client-side search text across temporal table rerenders', async () => {
        const formDataWithSearch = {
          ...testData.basic.formData,
          include_search: true,
          server_pagination: false,
        };

        const renderChart = () => {
          const props = transformProps({
            ...testData.basic,
            formData: formDataWithSearch,
          });
          props.includeSearch = true;

          return (
            <ProviderWrapper>
              <TableChart {...props} sticky={false} />
            </ProviderWrapper>
          );
        };

        const { rerender } = render(renderChart());

        const searchInput = screen.getByRole('textbox');
        fireEvent.change(searchInput, { target: { value: 'Michael' } });

        await waitFor(() => {
          expect(searchInput).toHaveValue('Michael');
          expect(screen.getByText('Michael')).toBeInTheDocument();
        });

        rerender(renderChart());

        await waitFor(() => {
          expect(screen.getByRole('textbox')).toHaveValue('Michael');
          expect(screen.getByText('Michael')).toBeInTheDocument();
        });
      });

      test('preserves client-side search text when rerendered with empty data', async () => {
        const formDataWithSearch = {
          ...testData.basic.formData,
          include_search: true,
          server_pagination: false,
        };

        const renderChart = (data = testData.basic.queriesData[0].data) => {
          const props = transformProps({
            ...testData.basic,
            formData: formDataWithSearch,
            queriesData: [
              {
                ...testData.basic.queriesData[0],
                data,
              },
            ],
          });
          props.includeSearch = true;

          return (
            <ProviderWrapper>
              <TableChart {...props} sticky={false} />
            </ProviderWrapper>
          );
        };

        const { rerender } = render(renderChart());

        const searchInput = screen.getByRole('textbox');
        fireEvent.change(searchInput, { target: { value: 'Michael' } });

        await waitFor(() => {
          expect(searchInput).toHaveValue('Michael');
          expect(screen.getByText('Michael')).toBeInTheDocument();
        });

        rerender(renderChart([]));

        await waitFor(() => {
          expect(screen.getByRole('textbox')).toHaveValue('Michael');
          expect(screen.getByLabelText('Search 0 records')).toHaveValue(
            'Michael',
          );
        });
      });

      test('preserves client-side search text for function accessor columns', async () => {
        type DataRow = {
          city: string;
          firstName: string;
        };

        const makeColumns = (): Column<DataRow>[] => [
          {
            Header: ({ column }: HeaderProps<DataRow>) => (
              <th data-column-name={column.id}>First name</th>
            ),
            Cell: ({ value }: CellProps<DataRow>) => <td>{value}</td>,
            id: 'firstName',
            accessor: ((row: DataRow) => row.firstName) as never,
          },
          {
            Header: ({ column }: HeaderProps<DataRow>) => (
              <th data-column-name={column.id}>City</th>
            ),
            Cell: ({ value }: CellProps<DataRow>) => <td>{value}</td>,
            id: 'city',
            accessor: ((row: DataRow) => row.city) as never,
          },
        ];

        const data: DataRow[] = [
          { firstName: 'Michael', city: 'Paris' },
          { firstName: 'Jordan', city: 'London' },
        ];

        const renderDataTable = () => (
          <ProviderWrapper>
            <DataTable<DataRow>
              columns={makeColumns()}
              data={data}
              rowCount={data.length}
              serverPagination={false}
              serverPaginationData={{}}
              onServerPaginationChange={jest.fn()}
              handleSortByChange={jest.fn()}
              sortByFromParent={[]}
              onSearchColChange={jest.fn()}
              searchOptions={[]}
              sticky={false}
            />
          </ProviderWrapper>
        );

        const { rerender } = render(renderDataTable());

        const searchInput = screen.getByRole('textbox');
        fireEvent.change(searchInput, { target: { value: 'Michael' } });

        await waitFor(() => {
          expect(searchInput).toHaveValue('Michael');
          expect(screen.getByText('Michael')).toBeInTheDocument();
        });

        rerender(renderDataTable());

        await waitFor(() => {
          expect(screen.getByRole('textbox')).toHaveValue('Michael');
          expect(screen.getByText('Michael')).toBeInTheDocument();
        });
      });

      test('preserves client-side search text for string accessor columns without ids', async () => {
        type DataRow = {
          city: string;
          firstName: string;
        };

        const makeColumns = (): Column<DataRow>[] => [
          {
            Header: ({ column }: HeaderProps<DataRow>) => (
              <th data-column-name={column.id}>First name</th>
            ),
            Cell: ({ value }: CellProps<DataRow>) => <td>{value}</td>,
            accessor: 'firstName',
          },
          {
            Header: ({ column }: HeaderProps<DataRow>) => (
              <th data-column-name={column.id}>City</th>
            ),
            Cell: ({ value }: CellProps<DataRow>) => <td>{value}</td>,
            accessor: 'city',
          },
        ];

        const data: DataRow[] = [
          { firstName: 'Michael', city: 'Paris' },
          { firstName: 'Jordan', city: 'London' },
        ];

        const renderDataTable = () => (
          <ProviderWrapper>
            <DataTable<DataRow>
              columns={makeColumns()}
              data={data}
              rowCount={data.length}
              serverPagination={false}
              serverPaginationData={{}}
              onServerPaginationChange={jest.fn()}
              handleSortByChange={jest.fn()}
              sortByFromParent={[]}
              onSearchColChange={jest.fn()}
              searchOptions={[]}
              sticky={false}
            />
          </ProviderWrapper>
        );

        const { rerender } = render(renderDataTable());

        const searchInput = screen.getByRole('textbox');
        fireEvent.change(searchInput, { target: { value: 'Michael' } });

        await waitFor(() => {
          expect(searchInput).toHaveValue('Michael');
          expect(screen.getByText('Michael')).toBeInTheDocument();
        });

        rerender(renderDataTable());

        await waitFor(() => {
          expect(screen.getByRole('textbox')).toHaveValue('Michael');
          expect(screen.getByText('Michael')).toBeInTheDocument();
        });
      });
    });

    test('should not reset pagination when a cell is clicked and data re-renders (#42010)', async () => {
      const setDataMask = jest.fn();
      const data30 = Array.from({ length: 30 }, (_, i) => ({
        name: `User ${i + 1}`,
        sum__num: (i + 1) * 100,
      }));
      const filteredData = data30.slice(0, 15);

      const props = transformProps({
        ...testData.basic,
        rawFormData: {
          ...testData.basic.rawFormData,
          page_length: 10,
          metrics: ['sum__num'],
          groupby: ['name'],
        },
        queriesData: [
          {
            ...testData.basic.queriesData[0],
            colnames: ['name', 'sum__num'],
            coltypes: [GenericDataType.String, GenericDataType.Numeric],
            data: data30,
          },
        ],
        hooks: { setDataMask },
        emitCrossFilters: true,
      });

      const { container, rerender } = render(
        <ProviderWrapper>
          <TableChart
            {...props}
            emitCrossFilters
            setDataMask={setDataMask}
            sticky={false}
          />
        </ProviderWrapper>,
      );

      expect(screen.getByText('User 1')).toBeInTheDocument();
      expect(screen.queryByText('User 11')).not.toBeInTheDocument();

      // The pagination bar is styled `visibility: hidden` until sticky
      // height is measured, which jsdom never reports. Accessible-name
      // computation treats CSS-hidden elements as nameless regardless of
      // the `hidden: true` query option, so query the button directly by
      // its `aria-label` instead of through the accessibility tree.
      const page2Link = container.querySelector('button[aria-label="2"]')!;
      expect(page2Link).toBeTruthy();
      fireEvent.click(page2Link);

      await waitFor(() => {
        expect(screen.getByText('User 11')).toBeInTheDocument();
      });

      fireEvent.click(screen.getByText('User 11'));
      expect(setDataMask).toHaveBeenCalled();

      const filteredProps = transformProps({
        ...testData.basic,
        rawFormData: {
          ...testData.basic.rawFormData,
          page_length: 10,
          metrics: ['sum__num'],
          groupby: ['name'],
        },
        queriesData: [
          {
            ...testData.basic.queriesData[0],
            colnames: ['name', 'sum__num'],
            coltypes: [GenericDataType.String, GenericDataType.Numeric],
            data: filteredData,
          },
        ],
        hooks: { setDataMask },
        emitCrossFilters: true,
      });

      rerender(
        <ProviderWrapper>
          <TableChart
            {...filteredProps}
            emitCrossFilters
            setDataMask={setDataMask}
            sticky={false}
          />
        </ProviderWrapper>,
      );

      await waitFor(() => {
        expect(screen.getByText('User 11')).toBeInTheDocument();
        expect(screen.queryByText('User 1')).not.toBeInTheDocument();
      });

      const activePage = container.querySelector('li.active button')!;
      expect(activePage).toHaveTextContent('2');
    });

    // The pagination footer height is measured via `clientHeight` and
    // subtracted from the scrollable body height, so the default `<ul>`
    // margins must be reset or the body shrinks and leaves empty space.
    test('resets the default list margins on the client-side pagination bar', () => {
      const data30 = Array.from({ length: 30 }, (_, i) => ({
        name: `User ${i + 1}`,
        sum__num: (i + 1) * 100,
      }));
      const props = transformProps({
        ...testData.basic,
        rawFormData: {
          ...testData.basic.rawFormData,
          page_length: 10,
          metrics: ['sum__num'],
          groupby: ['name'],
        },
        queriesData: [
          {
            ...testData.basic.queriesData[0],
            colnames: ['name', 'sum__num'],
            coltypes: [GenericDataType.String, GenericDataType.Numeric],
            data: data30,
          },
        ],
      });

      const { container } = render(
        <ProviderWrapper>
          <TableChart {...props} sticky={false} />
        </ProviderWrapper>,
      );

      const paginationList = container.querySelector(
        '.dt-pagination .pagination',
      );
      expect(paginationList).not.toBeNull();
      const style = getComputedStyle(paginationList as HTMLElement);
      expect(style.marginTop).toBe('0px');
      expect(style.marginBottom).toBe('0px');
    });

    test('resets the default list margins on the server-side pagination bar', () => {
      const props = transformProps({
        ...testData.basic,
        rawFormData: {
          ...testData.basic.rawFormData,
          server_pagination: true,
          server_page_length: 10,
        },
        queriesData: [
          testData.basic.queriesData[0],
          {
            ...testData.basic.queriesData[0],
            data: [{ rowcount: 100 }],
          },
        ],
      });

      const { container } = render(
        <ProviderWrapper>
          <TableChart {...props} sticky={false} />
        </ProviderWrapper>,
      );

      const paginationList = container.querySelector(
        '.dt-pagination .pagination',
      );
      expect(paginationList).not.toBeNull();
      const style = getComputedStyle(paginationList as HTMLElement);
      expect(style.marginTop).toBe('0px');
      expect(style.marginBottom).toBe('0px');
    });

    test('should build columnLabelToNameMap for adhoc columns with custom labels', () => {
      const result = transformProps({
        ...testData.basic,
        rawFormData: {
          ...testData.basic.rawFormData,
          query_mode: QueryMode.Aggregate,
          groupby: [
            {
              sqlExpression: 'name',
              label: 'Name_Renamed',
              expressionType: 'SQL',
            },
          ],
          metrics: ['sum__num'],
        },
        emitCrossFilters: true,
        queriesData: [
          {
            ...testData.basic.queriesData[0],
            colnames: ['Name_Renamed', 'sum__num'],
            coltypes: [GenericDataType.String, GenericDataType.Numeric],
            data: [{ Name_Renamed: 'Michael', sum__num: 2467063 }],
          },
        ],
      });
      expect(result.columnLabelToNameMap).toEqual({
        Name_Renamed: 'name',
      });
    });

    test('should not populate columnLabelToNameMap for physical columns', () => {
      const result = transformProps({
        ...testData.basic,
        rawFormData: {
          ...testData.basic.rawFormData,
          query_mode: QueryMode.Aggregate,
          groupby: ['name'],
          metrics: ['sum__num'],
        },
        emitCrossFilters: true,
        queriesData: [
          {
            ...testData.basic.queriesData[0],
            colnames: ['name', 'sum__num'],
            coltypes: [GenericDataType.String, GenericDataType.Numeric],
            data: [{ name: 'Michael', sum__num: 2467063 }],
          },
        ],
      });
      expect(result.columnLabelToNameMap).toEqual({});
    });

    test('should not populate columnLabelToNameMap when adhoc label matches sqlExpression', () => {
      const result = transformProps({
        ...testData.basic,
        rawFormData: {
          ...testData.basic.rawFormData,
          query_mode: QueryMode.Aggregate,
          groupby: [
            {
              sqlExpression: 'name',
              label: 'name',
              expressionType: 'SQL',
            },
          ],
          metrics: ['sum__num'],
        },
        emitCrossFilters: true,
        queriesData: [
          {
            ...testData.basic.queriesData[0],
            colnames: ['name', 'sum__num'],
            coltypes: [GenericDataType.String, GenericDataType.Numeric],
            data: [{ name: 'Michael', sum__num: 2467063 }],
          },
        ],
      });
      expect(result.columnLabelToNameMap).toEqual({});
    });

    test('cross-filter on adhoc column with custom label emits original column name', () => {
      const setDataMask = jest.fn();
      const baseProps = transformProps({
        ...testData.basic,
        rawFormData: {
          ...testData.basic.rawFormData,
          query_mode: QueryMode.Aggregate,
          groupby: [
            {
              sqlExpression: 'name',
              label: 'Name_Renamed',
              expressionType: 'SQL',
            },
          ],
          metrics: ['sum__num'],
        },
        filterState: { filters: {} },
        ownState: {},
        hooks: {
          onAddFilter: jest.fn(),
          setDataMask,
          onContextMenu: jest.fn(),
        },
        emitCrossFilters: true,
        queriesData: [
          {
            ...testData.basic.queriesData[0],
            colnames: ['Name_Renamed', 'sum__num'],
            coltypes: [GenericDataType.String, GenericDataType.Numeric],
            data: [
              { Name_Renamed: 'Michael', sum__num: 2467063 },
              { Name_Renamed: 'Joe', sum__num: 2467 },
            ],
          },
        ],
      });

      render(
        <ProviderWrapper>
          <TableChart {...baseProps} emitCrossFilters sticky={false} />
        </ProviderWrapper>,
      );

      // Verify the table rendered with data
      expect(screen.getByText('Michael')).toBeInTheDocument();

      // Find the td cell containing "Michael" and click it
      const cell = screen.getByText('Michael').closest('td')!;
      fireEvent.click(cell);

      expect(setDataMask).toHaveBeenCalled();
      const [lastCall] =
        setDataMask.mock.calls[setDataMask.mock.calls.length - 1];
      const { filters } = lastCall.extraFormData;
      expect(filters).toHaveLength(1);
      // Should emit the original column name, not the label
      expect(filters[0].col).toBe('name');
      expect(filters[0].val).toEqual(['Michael']);
    });
  });

  test('search box placeholder and label show the record count', () => {
    const props = transformProps({
      ...testData.basic,
      formData: {
        ...testData.basic.formData,
        include_search: true,
        server_pagination: false,
      },
    });
    props.includeSearch = true;

    render(
      <ProviderWrapper>
        <TableChart {...props} sticky={false} />
      </ProviderWrapper>,
    );

    const recordCount = testData.basic.queriesData[0].data.length;
    const searchInput = screen.getByRole('textbox');
    expect(searchInput).toHaveAttribute(
      'placeholder',
      `${recordCount} records...`,
    );
    expect(searchInput).toHaveAccessibleName(`Search ${recordCount} records`);
  });

  test('search box label uses the singular form for one record', () => {
    const props = transformProps({
      ...testData.basic,
      formData: {
        ...testData.basic.formData,
        include_search: true,
        server_pagination: false,
      },
      queriesData: [
        {
          ...testData.basic.queriesData[0],
          data: [testData.basic.queriesData[0].data[0]],
        },
      ],
    });
    props.includeSearch = true;

    render(
      <ProviderWrapper>
        <TableChart {...props} sticky={false} />
      </ProviderWrapper>,
    );

    const searchInput = screen.getByRole('textbox');
    expect(searchInput).toHaveAttribute('placeholder', '1 record...');
    expect(searchInput).toHaveAccessibleName('Search 1 record');
  });

  test('does not render "Search by" if there are no search options (server pagination enabled)', () => {
    const props = transformProps({
      ...testData.raw,
      rawFormData: {
        ...testData.raw.rawFormData,
        server_pagination: true,
        include_search: true,
      },
      queriesData: [
        {
          ...testData.raw.queriesData[0],
          colnames: ['num'],
          coltypes: [GenericDataType.Numeric],
          data: [{ num: 1 }, { num: 2 }],
        },
      ],
    });
    render(
      ProviderWrapper({
        children: <TableChart {...props} sticky={false} />,
      }),
    );
    expect(screen.queryByText('Search by')).not.toBeInTheDocument();
  });

  test('renders "Search by" if include_search is true and there are search options (server pagination enabled)', () => {
    const props = transformProps({
      ...testData.raw,
      rawFormData: {
        ...testData.raw.rawFormData,
        server_pagination: true,
        include_search: true,
      },
      queriesData: [
        {
          ...testData.raw.queriesData[0],
          colnames: ['name'],
          coltypes: [GenericDataType.String],
          data: [{ name: 'Michael' }, { name: 'John' }],
        },
      ],
    });
    render(
      ProviderWrapper({
        children: <TableChart {...props} sticky={false} />,
      }),
    );
    expect(screen.queryByText('Search by')).toBeInTheDocument();
  });

  test.each([
    {
      eventOrder: 'change before compositionend',
      commitComposition: (searchInput: HTMLElement) => {
        fireEvent.change(searchInput, { target: { value: '你好' } });
        fireEvent.compositionEnd(searchInput);
      },
    },
    {
      eventOrder: 'compositionend carrying the committed value',
      commitComposition: (searchInput: HTMLElement) => {
        fireEvent.compositionEnd(searchInput, {
          target: { value: '你好' },
        });
      },
    },
  ])(
    'defers server-side search until IME composition ends ($eventOrder)',
    async ({ commitComposition }) => {
      jest.useFakeTimers();
      try {
        const setDataMask = jest.fn();
        const props = transformProps({
          ...testData.raw,
          rawFormData: {
            ...testData.raw.rawFormData,
            server_pagination: true,
            include_search: true,
          },
          hooks: { setDataMask },
          queriesData: [
            {
              ...testData.raw.queriesData[0],
              colnames: ['name'],
              coltypes: [GenericDataType.String],
              data: [{ name: 'Michael' }, { name: 'John' }],
            },
          ],
        });
        render(
          ProviderWrapper({
            children: (
              <TableChart {...props} setDataMask={setDataMask} sticky={false} />
            ),
          }),
        );

        const searchInput = screen.getByRole('textbox');
        const searchCalls = () =>
          setDataMask.mock.calls.filter(([mask]) =>
            Object.prototype.hasOwnProperty.call(
              mask?.ownState ?? {},
              'searchText',
            ),
          );

        fireEvent.compositionStart(searchInput);
        fireEvent.change(searchInput, { target: { value: 'nihao' } });

        await act(async () => {
          jest.advanceTimersByTime(300);
        });
        await act(async () => {
          jest.advanceTimersByTime(900);
        });
        expect(searchInput).toHaveValue('nihao');
        expect(searchCalls()).toHaveLength(0);

        commitComposition(searchInput);

        await act(async () => {
          jest.advanceTimersByTime(300);
        });
        await act(async () => {
          jest.advanceTimersByTime(900);
        });

        const calls = searchCalls();
        expect(calls).toHaveLength(1);
        expect(calls[0][0].ownState.searchText).toBe('你好');
      } finally {
        jest.useRealTimers();
      }
    },
  );

  test('restores server-side search after composition is interrupted by blur', async () => {
    jest.useFakeTimers();
    try {
      const setDataMask = jest.fn();
      const props = transformProps({
        ...testData.raw,
        rawFormData: {
          ...testData.raw.rawFormData,
          server_pagination: true,
          include_search: true,
        },
        hooks: { setDataMask },
        queriesData: [
          {
            ...testData.raw.queriesData[0],
            colnames: ['name'],
            coltypes: [GenericDataType.String],
            data: [{ name: 'Michael' }, { name: 'John' }],
          },
        ],
      });
      render(
        ProviderWrapper({
          children: (
            <TableChart {...props} setDataMask={setDataMask} sticky={false} />
          ),
        }),
      );

      const searchInput = screen.getByRole('textbox');
      const searchCalls = () =>
        setDataMask.mock.calls.filter(([mask]) =>
          Object.prototype.hasOwnProperty.call(
            mask?.ownState ?? {},
            'searchText',
          ),
        );

      fireEvent.compositionStart(searchInput);
      fireEvent.change(searchInput, { target: { value: 'nihao' } });

      await act(async () => {
        jest.advanceTimersByTime(300);
      });
      await act(async () => {
        jest.advanceTimersByTime(900);
      });
      expect(searchInput).toHaveValue('nihao');
      expect(searchCalls()).toHaveLength(0);

      fireEvent.blur(searchInput);
      expect(searchCalls()).toHaveLength(0);

      fireEvent.change(searchInput, { target: { value: 'hello' } });

      await act(async () => {
        jest.advanceTimersByTime(300);
      });
      await act(async () => {
        jest.advanceTimersByTime(900);
      });

      const calls = searchCalls();
      expect(calls).toHaveLength(1);
      expect(calls[0][0].ownState.searchText).toBe('hello');
    } finally {
      jest.useRealTimers();
    }
  });

  test.each([
    {
      eventOrder: 'compositionend before blur',
      pauseBeforeLeaving: 50,
      leaveInput: (searchInput: HTMLElement) => {
        fireEvent.compositionEnd(searchInput, {
          target: { value: 'nihao' },
        });
        fireEvent.blur(searchInput);
      },
    },
    {
      eventOrder: 'blur without compositionend',
      pauseBeforeLeaving: 50,
      leaveInput: (searchInput: HTMLElement) => {
        fireEvent.blur(searchInput);
      },
    },
    {
      eventOrder: 'blur without compositionend after the debounce fired',
      pauseBeforeLeaving: 300,
      leaveInput: (searchInput: HTMLElement) => {
        fireEvent.blur(searchInput);
      },
    },
  ])(
    'searches the input value after blur mid-composition ($eventOrder)',
    async ({ pauseBeforeLeaving, leaveInput }) => {
      jest.useFakeTimers();
      try {
        const setDataMask = jest.fn();
        const props = transformProps({
          ...testData.raw,
          rawFormData: {
            ...testData.raw.rawFormData,
            server_pagination: true,
            include_search: true,
          },
          hooks: { setDataMask },
          queriesData: [
            {
              ...testData.raw.queriesData[0],
              colnames: ['name'],
              coltypes: [GenericDataType.String],
              data: [{ name: 'Michael' }, { name: 'John' }],
            },
          ],
        });
        render(
          ProviderWrapper({
            children: (
              <TableChart {...props} setDataMask={setDataMask} sticky={false} />
            ),
          }),
        );

        const searchInput = screen.getByRole('textbox');
        const searchCalls = () =>
          setDataMask.mock.calls.filter(([mask]) =>
            Object.prototype.hasOwnProperty.call(
              mask?.ownState ?? {},
              'searchText',
            ),
          );

        fireEvent.compositionStart(searchInput);
        fireEvent.change(searchInput, { target: { value: 'nihao' } });

        await act(async () => {
          jest.advanceTimersByTime(pauseBeforeLeaving);
        });
        leaveInput(searchInput);
        expect(searchCalls()).toHaveLength(0);

        await act(async () => {
          jest.advanceTimersByTime(300);
        });
        await act(async () => {
          jest.advanceTimersByTime(900);
        });

        expect(searchInput).toHaveValue('nihao');
        const calls = searchCalls();
        expect(calls).toHaveLength(1);
        expect(calls[0][0].ownState.searchText).toBe('nihao');
      } finally {
        jest.useRealTimers();
      }
    },
  );

  test(
    'should read the totals row from the correct query when percent metrics ' +
      'use the "all records" calculation mode',
    () => {
      // When `percent_metric_calculation` is `all_records`, buildQuery adds an
      // extra query (used to compute percentages against the entire result set)
      // *before* the totals query in `queriesData`. Verify totals are still
      // sourced from the actual totals query and not this preceding query.
      const props = {
        ...testData.basic,
        rawFormData: {
          ...testData.basic.rawFormData,
          query_mode: QueryMode.Aggregate,
          metrics: ['sum__num'],
          percent_metrics: ['count'],
          percent_metric_calculation: 'all_records',
          show_totals: true,
          column_config: {
            sum__num: { d3NumberFormat: '.0%' },
          },
        },
        queriesData: [
          {
            ...testData.basic.queriesData[0],
            colnames: ['name', 'sum__num', '%count'],
            coltypes: [
              GenericDataType.String,
              GenericDataType.Numeric,
              GenericDataType.Numeric,
            ],
            data: [{ name: 'Michael', sum__num: 0.1, '%count': 0.05 }],
          },
          // extra "all records" query used only to compute percent metrics
          {
            ...testData.basic.queriesData[0],
            colnames: ['count'],
            coltypes: [GenericDataType.Numeric],
            data: [{ count: 999 }],
          },
          // actual totals query
          {
            ...testData.basic.queriesData[0],
            colnames: ['sum__num'],
            coltypes: [GenericDataType.Numeric],
            data: [{ sum__num: 0.27 }],
          },
        ],
      };

      const transformedProps = transformProps(props);

      expect(transformedProps.totals).toEqual({ sum__num: 0.27 });
    },
  );

  test('dropdown preserves serverPageLength if larger than rowCount and avoids invalid 0 (#42243)', async () => {
    const props = transformProps({
      ...testData.basic,
      formData: {
        ...testData.basic.formData,
        server_pagination: true,
        server_page_length: 20,
      },
    });
    props.serverPagination = true;
    props.serverPageLength = 20;
    props.rowCount = 12;
    props.data = Array.from({ length: 12 }, (_, i) => ({
      name: `Row ${i}`,
    })) as any;

    const { container } = render(
      <ProviderWrapper>
        <TableChart {...props} sticky={false} />
      </ProviderWrapper>,
    );

    // Initial page size selector text
    const pageSizeSelector = container.querySelector('.dt-select-page-size');
    expect(pageSizeSelector).not.toBeNull();
    expect(pageSizeSelector).toHaveTextContent('20');

    // Page size combobox control exists and is accessible
    const selectTrigger = screen.getByRole('combobox', {
      name: 'Show entries per page',
    });
    expect(selectTrigger).toBeInTheDocument();
    fireEvent.mouseDown(selectTrigger);

    await waitFor(() => {
      const options = screen.getAllByRole('option');
      const optionTexts = options.map(opt => opt.textContent);
      expect(optionTexts).toContain('10');
      expect(optionTexts).toContain('20');
      expect(optionTexts).not.toContain('0');
      expect(optionTexts).not.toContain('All');
    });
  });
});

const SUMMARY_HTML = '<div style="background-color: #008000;">75%</div>';
const UNSAFE_SUMMARY_HTML =
  '<img src=x onerror="alert(1)"><script>alert(1)</script><span>safe</span>';

function summaryChartProps(allowRenderHtml: boolean, summaryHtml: string) {
  const props = transformProps({
    ...testData.basic,
    rawFormData: {
      ...testData.basic.rawFormData,
      allow_render_html: allowRenderHtml,
    },
    queriesData: [
      {
        ...testData.basic.queriesData[0],
        colnames: ['name', 'sum__num', 'html_bar'],
        coltypes: [
          GenericDataType.String,
          GenericDataType.Numeric,
          GenericDataType.String,
        ],
        data: [{ name: 'Michael', sum__num: 10, html_bar: 'bar' }],
      },
    ],
  });
  props.totals = { sum__num: 30, html_bar: summaryHtml };
  return props;
}

function summaryCells(container: HTMLElement) {
  const footer = container.querySelector('tfoot');
  expect(footer).not.toBeNull();
  return [...footer!.querySelectorAll('td')];
}

test('renders HTML in the summary row when HTML rendering is enabled', () => {
  const { container } = render(
    <ProviderWrapper>
      <TableChart {...summaryChartProps(true, SUMMARY_HTML)} sticky={false} />
    </ProviderWrapper>,
  );

  const cells = summaryCells(container);
  const htmlCell = cells.find(cell => cell.textContent?.includes('75%'));
  expect(htmlCell).toBeTruthy();
  const summaryBar = htmlCell!.querySelector('div');
  expect(summaryBar).not.toBeNull();
  expect(summaryBar!.getAttribute('style')).toContain('background-color');
  expect(cells.some(cell => cell.textContent?.includes('30'))).toBe(true);
});

test('strips active content from summary HTML when HTML rendering is enabled', () => {
  const { container } = render(
    <ProviderWrapper>
      <TableChart
        {...summaryChartProps(true, UNSAFE_SUMMARY_HTML)}
        sticky={false}
      />
    </ProviderWrapper>,
  );

  const cells = summaryCells(container);
  const htmlCell = cells.find(cell => cell.textContent?.includes('safe'));
  expect(htmlCell).toBeTruthy();
  expect(htmlCell!.querySelector('span')).toHaveTextContent('safe');
  expect(htmlCell!.querySelector('script')).toBeNull();
  expect(htmlCell!.innerHTML).not.toContain('onerror');
  expect(htmlCell!.innerHTML).not.toContain('<script');
});

test('keeps summary HTML as text and strips active content when HTML rendering is off', () => {
  const { container } = render(
    <ProviderWrapper>
      <TableChart
        {...summaryChartProps(false, UNSAFE_SUMMARY_HTML)}
        sticky={false}
      />
    </ProviderWrapper>,
  );

  const cells = summaryCells(container);
  const htmlCell = cells.find(cell => cell.textContent?.includes('safe'));
  expect(htmlCell).toBeTruthy();
  expect(htmlCell!.querySelector('span, img, script, div')).toBeNull();
  expect(htmlCell!.textContent).toContain('<span');
  expect(htmlCell!.innerHTML).not.toContain('onerror');
  expect(htmlCell!.innerHTML).not.toContain('<script');
});

/**
 * DRILL-TO-DETAIL FIX VERIFICATION (#23847)
 */
describe('Drill-to-Detail Temporal Range Logic', () => {
  const renderChartAndOpenContextMenu = (
    timeGrain?: TimeGranularity,
    timestampValue?: string | number | null,
  ) => {
    const onContextMenu = jest.fn();
    const data = cloneDeep(testData.basic);

    if (timestampValue !== undefined) {
      data.queriesData[0].data[0].__timestamp = timestampValue;
    }

    const props = transformProps({
      ...data,
      rawFormData: {
        ...data.rawFormData,
        ...(timeGrain ? { time_grain_sqla: timeGrain } : {}),
      },
      hooks: { onAddFilter: jest.fn(), onContextMenu, setDataMask: jest.fn() },
    });
    render(<TableChart {...props} sticky={false} />);

    const [, tbody] = screen.getAllByRole('rowgroup');
    fireEvent.contextMenu(tbody.querySelectorAll('td')[0]);

    const [[, , { drillToDetail, drillBy }]] = onContextMenu.mock.calls;
    return {
      drillToDetail: drillToDetail.find((f: any) => f.col === '__timestamp'),
      drillBy: drillBy.filters.find((f: any) => f.col === '__timestamp'),
    };
  };

  test.each([
    [
      TimeGranularity.FIVE_SECONDS,
      '2020-05-10T08:35:05.000Z',
      '2020-05-10T08:35:10.000Z',
    ],
    [
      TimeGranularity.THIRTY_SECONDS,
      '2020-05-10T08:35:30.000Z',
      '2020-05-10T08:36:00.000Z',
    ],
    [
      TimeGranularity.HALF_HOUR,
      '2020-05-10T08:30:00.000Z',
      '2020-05-10T09:00:00.000Z',
    ],
    [
      TimeGranularity.SIX_HOURS,
      '2020-05-10T06:00:00.000Z',
      '2020-05-10T12:00:00.000Z',
    ],
    [
      TimeGranularity.QUARTER_YEAR,
      '2020-10-01T00:00:00.000Z',
      '2021-01-01T00:00:00.000Z',
    ],
  ] as const)(
    'uses an exclusive TEMPORAL_RANGE for %s',
    (grain, start, end) => {
      const { drillToDetail } = renderChartAndOpenContextMenu(grain, start);
      expect(drillToDetail).toEqual(
        expect.objectContaining({
          op: 'TEMPORAL_RANGE',
          val: `${start} : ${end}`,
        }),
      );
    },
  );

  test('uses TEMPORAL_RANGE for monthly grain', () => {
    const { drillToDetail } = renderChartAndOpenContextMenu(
      TimeGranularity.MONTH,
    );

    expect(drillToDetail.op).toBe('TEMPORAL_RANGE');
    expect(drillToDetail.val).toContain(
      '2020-01-01T12:34:56.000Z : 2020-02-01T00:00:00.000Z',
    );
  });

  test('includes the selected grain in temporal drill-by filters', () => {
    const { drillBy } = renderChartAndOpenContextMenu(TimeGranularity.MONTH);

    expect(drillBy).toEqual(
      expect.objectContaining({
        col: '__timestamp',
        op: '==',
        grain: TimeGranularity.MONTH,
      }),
    );
  });

  test('uses the full bucket for week ending sunday grain', () => {
    const { drillToDetail } = renderChartAndOpenContextMenu(
      TimeGranularity.WEEK_ENDING_SUNDAY,
      '2020-01-05T00:00:00',
    );

    expect(drillToDetail.op).toBe('TEMPORAL_RANGE');
    expect(drillToDetail.val).toBe(
      '2019-12-30T00:00:00.000Z : 2020-01-06T00:00:00.000Z',
    );
  });

  test('uses the full bucket for week ending saturday grain', () => {
    const { drillToDetail } = renderChartAndOpenContextMenu(
      TimeGranularity.WEEK_ENDING_SATURDAY,
      '2020-01-04T00:00:00',
    );

    expect(drillToDetail.op).toBe('TEMPORAL_RANGE');
    expect(drillToDetail.val).toBe(
      '2019-12-29T00:00:00.000Z : 2020-01-05T00:00:00.000Z',
    );
  });

  test('correctly handles NULL values by emitting IS NULL instead of 1970 timestamp', () => {
    const { drillToDetail } = renderChartAndOpenContextMenu(
      TimeGranularity.MONTH,
      null,
    );

    expect(drillToDetail.op).toBe('IS NULL');
    expect(drillToDetail.val).toBeNull();
  });

  test('does not attach grain to null drill-by filters', () => {
    const { drillBy } = renderChartAndOpenContextMenu(
      TimeGranularity.MONTH,
      null,
    );

    expect(drillBy).toEqual(
      expect.objectContaining({ col: '__timestamp', op: 'IS NULL' }),
    );
    expect(drillBy).not.toHaveProperty('grain');
  });
});

// Numeric values with String dataType (e.g. backend mis-reports type for computed columns)
// get 'alphanumeric' sort, which treats raw numbers as non-strings and produces unstable order.
// They should sort numerically regardless of display format.
test('sorts numeric-backed percentage column numerically when dataType is String', async () => {
  const props = transformProps({
    ...testData.raw,
    rawFormData: {
      ...testData.raw.rawFormData,
      order_desc: false,
      metrics: ['pct'],
      column_config: {
        pct: { d3NumberFormat: '.1%' },
      },
    },
    queriesData: [
      {
        ...testData.raw.queriesData[0],
        colnames: ['pct'],
        coltypes: [GenericDataType.String],
        data: [
          { pct: 0.4 },
          { pct: 0.056 },
          { pct: 0.506 },
          { pct: 0.066 },
          { pct: 0.41 },
        ],
      },
    ],
  });

  render(
    ProviderWrapper({
      children: <TableChart {...props} sticky={false} />,
    }),
  );

  const header = screen.getByText('pct');
  fireEvent.click(header);

  const cells = document.querySelectorAll('tbody td');
  const values = Array.from(cells).map(td => td.textContent);
  expect(values).toEqual(['5.6%', '6.6%', '40.0%', '41.0%', '50.6%']);
});

test('sorts genuinely string columns alphanumerically', () => {
  const props = transformProps({
    ...testData.raw,
    rawFormData: {
      ...testData.raw.rawFormData,
      order_desc: false,
      metrics: [],
      columns: ['label'],
    },
    queriesData: [
      {
        ...testData.raw.queriesData[0],
        colnames: ['label'],
        coltypes: [GenericDataType.String],
        data: [{ label: 'banana' }, { label: 'apple' }, { label: 'cherry' }],
      },
    ],
  });

  render(
    ProviderWrapper({
      children: <TableChart {...props} sticky={false} />,
    }),
  );

  const header = screen.getByText('label');
  fireEvent.click(header);

  const cells = document.querySelectorAll('tbody td');
  const values = Array.from(cells).map(td => td.textContent);
  expect(values).toEqual(['apple', 'banana', 'cherry']);
});

test('TableChart should NOT emit cross-filter when clicking a cell in a not-filterable column', () => {
  const setDataMask = jest.fn();
  const props = transformProps({
    ...testData.basic,
    datasource: {
      ...testData.basic.datasource,
      columns: [{ column_name: 'name', filterable: false } as any],
    },
    hooks: { setDataMask },
    emitCrossFilters: true,
  });
  render(
    <ProviderWrapper>
      <TableChart
        {...props}
        emitCrossFilters
        setDataMask={setDataMask}
        sticky={false}
      />
    </ProviderWrapper>,
  );

  fireEvent.click(screen.getByText('Michael'));

  const crossFilterCall = setDataMask.mock.calls.find(
    (call: any[]) => call[0]?.filterState?.filters,
  );
  expect(crossFilterCall).toBeUndefined();
});

test('a string column of numeric-looking identifiers gets no bar and keeps its cross-filter', () => {
  const setDataMask = jest.fn();
  const props = transformProps({
    ...testData.raw,
    queriesData: [
      {
        ...testData.raw.queriesData[0],
        colnames: ['code'],
        coltypes: [GenericDataType.String],
        // Zero-padded identifiers read as numbers. The column is declared text,
        // so the generic toggle must leave it alone: a bar here would also
        // swallow the click that filters the table by the identifier.
        data: [{ code: '00123' }, { code: '00456' }, { code: '00789' }],
      },
    ],
    rawFormData: {
      ...testData.raw.rawFormData,
      show_cell_bars: true,
    },
  });
  const { container } = render(
    <ProviderWrapper>
      <TableChart
        {...props}
        emitCrossFilters
        setDataMask={setDataMask}
        sticky={false}
      />
    </ProviderWrapper>,
  );

  expect(container.querySelectorAll('div.cell-bar').length).toBe(0);
  const rows = container.querySelectorAll('tbody tr');
  fireEvent.click(rows[0].querySelectorAll('td')[0]);
  const crossFilterCall = setDataMask.mock.calls.find(
    (call: any[]) => call[0]?.filterState?.filters,
  );
  expect(crossFilterCall).toBeDefined();
  expect(crossFilterCall![0].filterState.filters).toEqual({ code: ['00123'] });
});

test('a cell-bar rule with percentage bounds scales numeric strings like numbers', () => {
  const percentRule = {
    operator: Comparator.None,
    colorScheme: '#FF0000',
    useGradient: true,
    boundUnit: BoundUnit.Percent,
    minBound: 0,
    maxBound: 200,
    objectFormatting: ObjectFormattingEnum.CELL_BAR,
  };
  const asNumbers = transformProps({
    ...testData.raw,
    queriesData: [
      {
        ...testData.raw.queriesData[0],
        colnames: ['num'],
        coltypes: [GenericDataType.Numeric],
        data: [{ num: 50 }, { num: 100 }],
      },
    ],
    rawFormData: {
      ...testData.raw.rawFormData,
      conditional_formatting: [{ ...percentRule, column: 'num' }],
    },
  });
  const asStrings = transformProps({
    ...testData.raw,
    queriesData: [
      {
        ...testData.raw.queriesData[0],
        colnames: ['num'],
        coltypes: [GenericDataType.Numeric],
        data: [{ num: '50.00' }, { num: '100.00' }],
      },
    ],
    rawFormData: {
      ...testData.raw.rawFormData,
      conditional_formatting: [{ ...percentRule, column: 'num' }],
    },
  });

  // The bounds are a share of the column, so both rules resolve against the
  // same [50, 100] magnitudes and must hand back the same two colors. Reading
  // the column as raw strings leaves the percentage bound with nothing to
  // measure, and the rule falls back to the automatic range.
  expect(asStrings.columnColorFormatters?.[0]?.getColorFromValue(50)).toBe(
    asNumbers.columnColorFormatters?.[0]?.getColorFromValue(50),
  );
  expect(asStrings.columnColorFormatters?.[0]?.getColorFromValue(100)).toBe(
    asNumbers.columnColorFormatters?.[0]?.getColorFromValue(100),
  );
});

test.each([
  { orderDesc: true, firstClickDesc: true },
  { orderDesc: false, firstClickDesc: false },
])(
  'pushes the clicked column sort to the server own state when server pagination is enabled (order_desc $orderDesc)',
  ({ orderDesc, firstClickDesc }) => {
    const setDataMask = jest.fn();
    const props = transformProps({
      ...testData.raw,
      rawFormData: {
        ...testData.raw.rawFormData,
        server_pagination: true,
        order_desc: orderDesc,
      },
      hooks: { setDataMask },
      queriesData: [
        {
          ...testData.raw.queriesData[0],
          colnames: ['name'],
          coltypes: [GenericDataType.String],
          data: [{ name: 'Michael' }, { name: 'John' }],
        },
      ],
    });
    render(
      ProviderWrapper({
        children: (
          <TableChart {...props} setDataMask={setDataMask} sticky={false} />
        ),
      }),
    );

    const lastPushedSortBy = () =>
      setDataMask.mock.calls
        .map(([mask]) => mask?.ownState?.sortBy)
        .filter(Array.isArray)
        .at(-1);

    expect(lastPushedSortBy()).toBeUndefined();

    // The first click sorts in the configured default direction and the
    // second click flips it; each change is pushed with the column key.
    fireEvent.click(screen.getByText('name'));
    expect(lastPushedSortBy()).toEqual([
      expect.objectContaining({ key: 'name', desc: firstClickDesc }),
    ]);

    fireEvent.click(screen.getByText('name'));
    expect(lastPushedSortBy()).toEqual([
      expect.objectContaining({ key: 'name', desc: !firstClickDesc }),
    ]);
  },
);

test('does not push a column sort to the server own state when server pagination is disabled', () => {
  const setDataMask = jest.fn();
  const props = transformProps({
    ...testData.raw,
    rawFormData: {
      ...testData.raw.rawFormData,
      server_pagination: false,
    },
    hooks: { setDataMask },
    queriesData: [
      {
        ...testData.raw.queriesData[0],
        colnames: ['name'],
        coltypes: [GenericDataType.String],
        data: [{ name: 'Michael' }, { name: 'John' }],
      },
    ],
  });
  render(
    ProviderWrapper({
      children: (
        <TableChart {...props} setDataMask={setDataMask} sticky={false} />
      ),
    }),
  );

  fireEvent.click(screen.getByText('name'));

  const pushedSort = setDataMask.mock.calls.some(([mask]) =>
    Object.prototype.hasOwnProperty.call(mask?.ownState ?? {}, 'sortBy'),
  );
  expect(pushedSort).toBe(false);
});

const sortableProps = (
  serverPagination: boolean,
  overrides: Partial<TableChartProps> = {},
) =>
  transformProps({
    ...testData.raw,
    rawFormData: {
      ...testData.raw.rawFormData,
      order_desc: false,
      server_pagination: serverPagination,
    },
    queriesData: [
      {
        ...testData.raw.queriesData[0],
        colnames: ['city', 'name'],
        coltypes: [GenericDataType.String, GenericDataType.String],
        data: [
          { city: 'Paris', name: 'John' },
          { city: 'Berlin', name: 'Michael' },
          { city: 'Berlin', name: 'Anna' },
        ],
      },
    ],
    ...overrides,
  });

test('saves every sorted column by key in the chart state', () => {
  const onChartStateChange = jest.fn();
  render(
    ProviderWrapper({
      children: (
        <TableChart
          {...sortableProps(false, { hooks: { onChartStateChange } })}
          sticky={false}
        />
      ),
    }),
  );
  expect(onChartStateChange).not.toHaveBeenCalled();

  fireEvent.click(screen.getByText('city'));
  fireEvent.click(screen.getByText('name'), { shiftKey: true });
  expect(onChartStateChange).toHaveBeenLastCalledWith(
    expect.objectContaining({
      serverPagination: false,
      sortModel: [
        { colId: 'city', sort: 'asc' },
        { colId: 'name', sort: 'asc' },
      ],
    }),
  );
});

test.each([false, true])(
  'restores a saved sort without saving it again (server pagination: %s)',
  serverPagination => {
    const setDataMask = jest.fn();
    const onChartStateChange = jest.fn();
    render(
      ProviderWrapper({
        children: (
          <TableChart
            {...sortableProps(serverPagination, {
              ownState: {
                chartState: { sortModel: [{ colId: 'name', sort: 'desc' }] },
                ...(serverPagination && {
                  sortBy: [{ id: 'name', key: 'name', desc: true }],
                }),
              },
              hooks: { setDataMask, onChartStateChange },
            })}
            sticky={false}
          />
        ),
      }),
    );

    expect(screen.getByText('name').closest('th')).toHaveClass('is-sorted');
    expect(screen.getByText('city').closest('th')).not.toHaveClass('is-sorted');
    expect(onChartStateChange).not.toHaveBeenCalled();
    expect(setDataMask).not.toHaveBeenCalledWith({
      ownState: expect.objectContaining({ sortBy: expect.anything() }),
    });
  },
);

test.each([false, true])(
  'keeps the sort on its column when the columns move (server pagination: %s)',
  serverPagination => {
    const savedSort = {
      ownState: {
        chartState: { sortModel: [{ colId: 'name', sort: 'desc' }] },
        sortBy: [{ id: 'name', key: 'name', desc: true }],
      },
    };
    const { data } = sortableProps(serverPagination);
    const renderTable = (colnames: string[]) =>
      ProviderWrapper({
        children: (
          <TableChart
            {...sortableProps(serverPagination, {
              ...savedSort,
              queriesData: [
                {
                  ...testData.raw.queriesData[0],
                  colnames,
                  coltypes: colnames.map(() => GenericDataType.String),
                  data,
                },
              ],
            })}
            sticky={false}
          />
        ),
      });
    const { rerender } = render(renderTable(['city', 'name']));
    rerender(renderTable(['name', 'city']));

    expect(screen.getByText('name').closest('th')).toHaveClass('is-sorted');
    expect(screen.getByText('city').closest('th')).not.toHaveClass('is-sorted');
  },
);

test('ignores a saved sort on a column the table no longer has', () => {
  const { container } = render(
    ProviderWrapper({
      children: (
        <TableChart
          {...sortableProps(false, {
            ownState: {
              chartState: { sortModel: [{ colId: 'country', sort: 'asc' }] },
            },
          })}
          sticky={false}
        />
      ),
    }),
  );

  expect(container.querySelector('.is-sorted')).not.toBeInTheDocument();
  expect(
    Array.from(
      container.querySelectorAll('tbody tr td:last-child'),
      cell => cell.textContent,
    ),
  ).toEqual(['John', 'Michael', 'Anna']);
});

test('an explicit cell-bar rule keeps its scale on a time-comparison column', () => {
  // Time comparison paints these cells from the comparison colors, which is
  // why the generic bar is held back here. An explicit CELL_BAR rule is a
  // separate instruction, and withholding the range sends it to the unscaled
  // band: every matching value then reads as the same full-width magnitude.
  const props = transformProps({
    ...testData.comparison,
    rawFormData: {
      ...testData.comparison.rawFormData,
      show_cell_bars: false,
      conditional_formatting: [
        {
          colorScheme: '#ACE1C4',
          column: 'Main metric_1',
          operator: Comparator.None,
          objectFormatting: ObjectFormattingEnum.CELL_BAR,
        },
      ],
    },
  });
  const { container } = render(
    ProviderWrapper({
      children: <TableChart {...props} sticky={false} />,
    }),
  );

  const bars = Array.from(container.querySelectorAll('div.cell-bar'));
  expect(bars.length).toBeGreaterThan(0);
  const widths = bars.map(barWidth);
  // The column holds 100 and 110, and `align_pn` measures each against the
  // column's positive extent: 100/110 = 91%, 110/110 = 100%. The unscaled
  // fallback draws both at 100%, so the smaller one is the whole difference.
  expect(widths).toEqual([91, 100]);
});

test('the generic bar stays out of a time-comparison column without an explicit rule', () => {
  const props = transformProps({
    ...testData.comparison,
    rawFormData: {
      ...testData.comparison.rawFormData,
      show_cell_bars: true,
      conditional_formatting: [],
    },
  });
  const { container } = render(
    ProviderWrapper({
      children: <TableChart {...props} sticky={false} />,
    }),
  );

  // The comparison colors own the cell background on this column, so the
  // global toggle alone must not paint a bar over it.
  expect(container.querySelectorAll('div.cell-bar').length).toBe(0);
});

test('positive/negative cell bars keep their tint for non-hex theme colors', () => {
  const theme = {
    ...supersetTheme,
    colorSuccess: '#0a0',
    colorError: 'rgb(200, 0, 0)',
  };
  const props = cellBarProps({
    values: [5, -5],
    showCellBars: true,
    rule: [],
    base: {
      ...testData.raw,
      rawFormData: { ...testData.raw.rawFormData, color_pn: true },
    },
  });
  const { container } = render(
    ProviderWrapper({
      children: <TableChart {...props} sticky={false} />,
      theme,
    }),
  );
  // The bar's color comes from its own emotion class rule (cache key
  // `test`), not an inline style; shared `.cell-bar` rules are skipped.
  const barColor = (bar: Element | null) => {
    const ownClasses = Array.from(bar!.classList)
      .filter(cls => cls.startsWith('test-'))
      .map(cls => `.${cls}`);
    return Array.from(document.styleSheets)
      .flatMap(sheet => Array.from(sheet.cssRules))
      .filter(
        rule =>
          rule instanceof CSSStyleRule &&
          rule.selectorText
            .split(/[\s,>]+/)
            .some(sel => ownClasses.includes(sel)),
      )
      .map(rule => rule.cssText.match(/background-color:\s*([^;]+)/)?.[1])
      .find(Boolean);
  };
  const [positive, negative] = Array.from(
    container.querySelectorAll('tbody tr'),
  ).map(row => row.querySelector('td div.cell-bar'));

  expect(barColor(positive)).toBe('rgba(0, 170, 0, 0.314)');
  expect(barColor(negative)).toBe('rgba(200, 0, 0, 0.314)');
});
