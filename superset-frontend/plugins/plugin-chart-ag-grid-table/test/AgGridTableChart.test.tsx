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
  render,
  screen,
  waitFor,
  fireEvent,
  within,
  userEvent,
} from '@superset-ui/core/spec';
import {
  QueryMode,
  TimeGranularity,
  SMART_DATE_ID,
  type JsonObject,
} from '@superset-ui/core';
import { GenericDataType } from '@apache-superset/core/common';
import {
  setupAGGridModules,
  type ColumnState,
} from '@superset-ui/core/components/ThemedAgGridReact';
import AgGridTableChart from '../src/AgGridTableChart';
import transformProps from '../src/transformProps';
import { ProviderWrapper } from '../../plugin-chart-table/test/testHelpers';
import testData from '../../plugin-chart-table/test/testData';

const mockSetDataMask = jest.fn();

beforeAll(() => {
  setupAGGridModules();
});

beforeEach(() => {
  jest.clearAllMocks();
});

test('transformProps parses pageLength to pageSize', () => {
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

test('transformProps does not apply time grain formatting in Raw Records mode', () => {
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
  expect(transformedProps.isRawRecords).toBe(true);
  expect(transformedProps.timeGrain).toBe(TimeGranularity.MONTH);
});

test('transformProps handles null/undefined timestamp values correctly', () => {
  const rawRecordsProps = {
    ...testData.basic,
    rawFormData: {
      ...testData.basic.rawFormData,
      query_mode: QueryMode.Raw,
    },
  };

  const transformedProps = transformProps(rawRecordsProps);
  expect(transformedProps.isRawRecords).toBe(true);
});

test('AgGridTableChart defaults header groups to an empty list', async () => {
  const props = { ...transformProps(testData.basic) };
  delete (props as { headerGroups?: unknown }).headerGroups;

  render(
    ProviderWrapper({
      children: (
        <AgGridTableChart
          {...props}
          setDataMask={mockSetDataMask}
          slice_id={1}
        />
      ),
    }),
  );

  await waitFor(() => {
    expect(document.querySelector('.ag-container')).toBeInTheDocument();
  });
  expect(
    document.querySelector('.ag-header-group-cell'),
  ).not.toBeInTheDocument();
});

test('AgGridTableChart nests columns in header groups', async () => {
  const props = {
    ...transformProps(testData.basic),
    headerGroups: [
      {
        id: 'metrics',
        label: 'Metrics',
        columns: ['sum__num'],
      },
    ],
  };

  render(
    ProviderWrapper({
      children: (
        <AgGridTableChart
          {...props}
          setDataMask={mockSetDataMask}
          slice_id={1}
        />
      ),
    }),
  );

  await waitFor(() => {
    expect(document.querySelector('.ag-container')).toBeInTheDocument();
  });

  const groupCell = Array.from(
    document.querySelectorAll('.ag-header-group-cell'),
  ).find(cell => cell.textContent?.includes('Metrics'));
  expect(groupCell).toBeDefined();

  const nestedColumnHeader = Array.from(
    groupCell?.querySelectorAll('.ag-header-cell-text') ?? [],
  ).find(cell => cell.textContent === 'sum__num');
  const leafCell = Array.from(
    document.querySelectorAll('.ag-header-cell'),
  ).find(
    cell =>
      cell.querySelector('.ag-header-cell-text')?.textContent === 'sum__num',
  );
  expect(leafCell).toBeDefined();

  if (nestedColumnHeader) {
    expect(groupCell?.contains(nestedColumnHeader)).toBe(true);
  } else {
    const groupColIndex = Number(groupCell?.getAttribute('aria-colindex'));
    const groupColSpan = Number(groupCell?.getAttribute('aria-colspan') ?? 1);
    const leafColIndex = Number(leafCell?.getAttribute('aria-colindex'));
    expect(leafColIndex).toBeGreaterThanOrEqual(groupColIndex);
    expect(leafColIndex).toBeLessThan(groupColIndex + groupColSpan);
  }
});

test('AgGridTableChart reorders header groups without a chart refresh', async () => {
  const base = transformProps(testData.basic);
  const namesGroup = { id: 'names', label: 'Names', columns: ['name'] };
  const metricsGroup = {
    id: 'metrics',
    label: 'Metrics',
    columns: ['sum__num'],
  };

  const renderChart = (headerGroups: (typeof namesGroup)[]) =>
    ProviderWrapper({
      children: (
        <AgGridTableChart
          {...base}
          headerGroups={headerGroups}
          setDataMask={mockSetDataMask}
          slice_id={1}
        />
      ),
    });

  // ag-grid 37 keeps header group elements in place and moves them with
  // `left`, so DOM order no longer reflects what the user sees. Read the
  // labels in column (aria-colindex) order instead.
  const groupLabels = (): string[] =>
    Array.from(document.querySelectorAll('.ag-header-group-cell'))
      .sort(
        (a, b) =>
          Number(a.getAttribute('aria-colindex')) -
          Number(b.getAttribute('aria-colindex')),
      )
      .map(cell => cell.textContent ?? '');

  const { rerender } = render(renderChart([namesGroup, metricsGroup]));

  await waitFor(() => {
    const labels = groupLabels();
    expect(labels.some(label => label.includes('Names'))).toBe(true);
    expect(labels.some(label => label.includes('Metrics'))).toBe(true);
  });

  const initialLabels = groupLabels();
  expect(
    initialLabels.findIndex(label => label.includes('Names')),
  ).toBeLessThan(initialLabels.findIndex(label => label.includes('Metrics')));

  rerender(renderChart([metricsGroup, namesGroup]));

  await waitFor(() => {
    const labels = groupLabels();
    expect(labels.findIndex(label => label.includes('Metrics'))).toBeLessThan(
      labels.findIndex(label => label.includes('Names')),
    );
  });
});

test('AgGridTableChart renders basic data', async () => {
  const props = transformProps(testData.basic);
  render(
    ProviderWrapper({
      children: (
        <AgGridTableChart
          {...props}
          setDataMask={mockSetDataMask}
          slice_id={1}
        />
      ),
    }),
  );

  await waitFor(() => {
    const grid = document.querySelector('.ag-container');
    expect(grid).toBeInTheDocument();
  });

  const headerCells = document.querySelectorAll('.ag-header-cell-text');
  const headerTexts = Array.from(headerCells).map(el => el.textContent);
  expect(headerTexts).toContain('name');
  expect(headerTexts).toContain('sum__num');

  const dataRows = document.querySelectorAll('.ag-row:not(.ag-row-pinned)');
  expect(dataRows.length).toBe(3);

  expect(screen.getByText('Michael')).toBeInTheDocument();
  expect(screen.getByText('Joe')).toBeInTheDocument();
  expect(screen.getByText('Maria')).toBeInTheDocument();
});

const renderWithHiddenColumns = async (
  hiddenColumns: string[],
  formData = {},
) => {
  const props = transformProps({
    ...testData.basic,
    rawFormData: {
      ...testData.basic.rawFormData,
      ...formData,
      column_config: Object.fromEntries(
        hiddenColumns.map(name => [name, { visible: false }]),
      ),
    },
  });
  render(
    ProviderWrapper({
      children: (
        <AgGridTableChart
          {...props}
          setDataMask={mockSetDataMask}
          slice_id={1}
        />
      ),
    }),
  );
  await waitFor(() => {
    expect(document.querySelector('.ag-container')).toBeInTheDocument();
  });
  return Array.from(
    document.querySelectorAll('.ag-header-cell-text'),
    header => header.textContent,
  );
};

test('AgGridTableChart leaves out the columns set not to display', async () => {
  const headers = await renderWithHiddenColumns(['name']);

  expect(headers).not.toContain('name');
  expect(headers).toContain('sum__num');
});

test('AgGridTableChart does not offer to search a column set not to display', async () => {
  await renderWithHiddenColumns(['name'], {
    server_pagination: true,
    include_search: true,
  });

  // the first of the searchable columns is selected
  expect(document.querySelector('.search-select')).toHaveTextContent('abc.com');
});

test('AgGridTableChart renders when no column is set to display', async () => {
  const headers = await renderWithHiddenColumns(
    transformProps(testData.basic).columns.map(({ key }) => key),
  );

  expect(headers).toEqual([]);
});

test('AgGridTableChart keeps a hidden column in the Export Current View snapshot', async () => {
  const setDataMask = jest.fn();
  const props = transformProps({
    ...testData.basic,
    rawFormData: {
      ...testData.basic.rawFormData,
      slice_id: 9203,
      column_config: { name: { visible: false } },
    },
  });
  render(
    ProviderWrapper({
      children: (
        <AgGridTableChart
          {...props}
          setDataMask={setDataMask}
          slice_id={9203}
        />
      ),
    }),
  );

  await waitFor(
    () =>
      expect(
        setDataMask.mock.lastCall?.[0].ownState?.clientView?.rows,
      ).toHaveLength(3),
    { timeout: 5000 },
  );
  const { columns, rows } = setDataMask.mock.lastCall![0].ownState.clientView;
  // All the columns of the query, in its order, and the rows have the values.
  expect(columns.map(({ key }: { key: string }) => key)).toEqual(
    props.columns.map(({ key }) => key),
  );
  expect(rows[0].name).toBe('Michael');
});

test('AgGridTableChart leaves a hidden time comparison column out of the Export Current View snapshot', async () => {
  const setDataMask = jest.fn();
  const props = transformProps({
    ...testData.comparison,
    rawFormData: {
      ...testData.comparison.rawFormData,
      slice_id: 9204,
      column_config: { '# metric_1': { visible: false } },
    },
  });
  render(
    ProviderWrapper({
      children: (
        <AgGridTableChart
          {...props}
          setDataMask={setDataMask}
          slice_id={9204}
        />
      ),
    }),
  );

  await waitFor(
    () =>
      expect(
        setDataMask.mock.lastCall?.[0].ownState?.clientView?.rows,
      ).toHaveLength(2),
    { timeout: 5000 },
  );
  const keys = setDataMask.mock.lastCall![0].ownState.clientView.columns.map(
    ({ key }: { key: string }) => key,
  );
  expect(keys).toContain('△ metric_1');
  expect(keys).not.toContain('# metric_1');
});

test('AgGridTableChart renders with server pagination', async () => {
  const props = transformProps({
    ...testData.basic,
    rawFormData: {
      ...testData.basic.rawFormData,
      server_pagination: true,
    },
  });
  props.serverPagination = true;
  props.rowCount = 100;
  props.serverPaginationData = {
    currentPage: 0,
    pageSize: 20,
  };

  render(
    ProviderWrapper({
      children: (
        <AgGridTableChart
          {...props}
          setDataMask={mockSetDataMask}
          slice_id={1}
        />
      ),
    }),
  );

  await waitFor(() => {
    const grid = document.querySelector('.ag-container');
    expect(grid).toBeInTheDocument();
  });

  expect(screen.getByText('Page Size:')).toBeInTheDocument();
  // ag-grid 37 renders "Page [input] of N" as one phrase, not a separate "Page" node.
  expect(
    document.querySelector('.ag-paging-description')?.textContent,
  ).toContain('Page');

  const paginationEl = screen.getByText('Page Size:').closest('div')!;
  const paginationText = paginationEl.textContent;
  expect(paginationText).toContain('1');
  expect(paginationText).toContain('20');
  expect(paginationText).toContain('100');
  expect(paginationText).toContain('5');
});

test('AgGridTableChart renders with search enabled', async () => {
  const props = transformProps({
    ...testData.basic,
    rawFormData: {
      ...testData.basic.rawFormData,
      include_search: true,
    },
  });
  props.includeSearch = true;

  render(
    ProviderWrapper({
      children: (
        <AgGridTableChart
          {...props}
          setDataMask={mockSetDataMask}
          slice_id={1}
        />
      ),
    }),
  );

  await waitFor(() => {
    const grid = document.querySelector('.ag-container');
    expect(grid).toBeInTheDocument();
  });

  const searchContainer = document.querySelector('.search-container');
  expect(searchContainer).toBeInTheDocument();

  const searchInput = screen.getByPlaceholderText('3 records...');
  expect(searchInput).toBeInTheDocument();
  expect(searchInput).toHaveAttribute('type', 'text');
  expect(searchInput).toHaveAttribute('id', 'filter-text-box');
  expect(searchInput).toHaveAccessibleName('Search 3 records');
});

test('AgGridTableChart search box uses the singular form for one record', async () => {
  const props = transformProps({
    ...testData.basic,
    rawFormData: { ...testData.basic.rawFormData, include_search: true },
    queriesData: [
      {
        ...testData.basic.queriesData[0],
        data: [testData.basic.queriesData[0].data[0]],
      },
    ],
  });
  props.includeSearch = true;

  render(
    ProviderWrapper({
      children: (
        <AgGridTableChart
          {...props}
          setDataMask={mockSetDataMask}
          slice_id={1}
        />
      ),
    }),
  );

  const searchInput = await screen.findByPlaceholderText('1 record...');
  expect(searchInput).toHaveAccessibleName('Search 1 record');
});

test('AgGridTableChart search box counts every record under server pagination', async () => {
  const props = transformProps({
    ...testData.basic,
    rawFormData: {
      ...testData.basic.rawFormData,
      include_search: true,
      server_pagination: true,
    },
  });
  props.includeSearch = true;

  render(
    ProviderWrapper({
      children: (
        <AgGridTableChart
          {...props}
          serverPagination
          rowCount={1234}
          setDataMask={mockSetDataMask}
          slice_id={1}
        />
      ),
    }),
  );

  const searchInput = await screen.findByPlaceholderText('1234 records...');
  expect(searchInput).toHaveAccessibleName('Search 1234 records');
});

test('AgGridTableChart hides Search by dropdown if includeSearch is false', async () => {
  const props = transformProps({
    ...testData.basic,
    rawFormData: {
      ...testData.basic.rawFormData,
      server_pagination: true,
      include_search: false,
    },
  });
  props.serverPagination = true;
  props.includeSearch = false;

  render(
    ProviderWrapper({
      children: (
        <AgGridTableChart
          {...props}
          setDataMask={mockSetDataMask}
          slice_id={1}
        />
      ),
    }),
  );

  await waitFor(() => {
    const grid = document.querySelector('.ag-container');
    expect(grid).toBeInTheDocument();
  });

  expect(screen.queryByText(/Search by/i)).not.toBeInTheDocument();
});

test('AgGridTableChart renders Search by dropdown if includeSearch is true and there are search options', async () => {
  const props = transformProps({
    ...testData.basic,
    rawFormData: {
      ...testData.basic.rawFormData,
      server_pagination: true,
      include_search: true,
    },
  });
  props.serverPagination = true;
  props.includeSearch = true;

  render(
    ProviderWrapper({
      children: (
        <AgGridTableChart
          {...props}
          setDataMask={mockSetDataMask}
          slice_id={1}
        />
      ),
    }),
  );

  await waitFor(() => {
    const grid = document.querySelector('.ag-container');
    expect(grid).toBeInTheDocument();
  });

  expect(screen.getByText(/Search by/i)).toBeInTheDocument();
});

test('AgGridTableChart resets currentPage when the search column changes', async () => {
  const props = transformProps({
    ...testData.basic,
    rawFormData: {
      ...testData.basic.rawFormData,
      server_pagination: true,
      include_search: true,
    },
  });
  props.serverPagination = true;
  props.includeSearch = true;
  props.rowCount = 50;
  props.serverPaginationData = {
    currentPage: 1,
    pageSize: 20,
  };

  render(
    ProviderWrapper({
      children: (
        <AgGridTableChart
          {...props}
          setDataMask={mockSetDataMask}
          slice_id={1}
        />
      ),
    }),
  );

  const searchByContainer = await waitFor(() => {
    const container = document.querySelector('.search-select');
    expect(container).toBeInTheDocument();
    return container as HTMLElement;
  });
  const searchByDropdown = within(searchByContainer).getByRole('combobox');
  await userEvent.click(searchByDropdown);
  const otherOption = await waitFor(() =>
    within(screen.getByRole('listbox')).getByText('abc.com'),
  );
  await userEvent.click(otherOption);

  await waitFor(() => {
    expect(mockSetDataMask).toHaveBeenCalledWith(
      expect.objectContaining({
        ownState: expect.objectContaining({
          searchColumn: 'abc.com',
          currentPage: 0,
        }),
      }),
    );
  });
});

test('AgGridTableChart does not render Search by dropdown if includeSearch is true but searchOptions is empty', async () => {
  const noStringColumnsData = {
    ...testData.basic,
    queriesData: [
      {
        ...testData.basic.queriesData[0],
        colnames: ['__timestamp', 'sum__num'],
        coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
        data: [
          {
            __timestamp: '2020-01-01T12:34:56',
            sum__num: 2467063,
          },
        ],
      },
    ],
  };

  const props = transformProps({
    ...noStringColumnsData,
    rawFormData: {
      ...noStringColumnsData.rawFormData,
      server_pagination: true,
      include_search: true,
    },
  });
  props.serverPagination = true;
  props.includeSearch = true;

  render(
    ProviderWrapper({
      children: (
        <AgGridTableChart
          {...props}
          setDataMask={mockSetDataMask}
          slice_id={1}
        />
      ),
    }),
  );

  await waitFor(() => {
    const grid = document.querySelector('.ag-container');
    expect(grid).toBeInTheDocument();
  });

  expect(screen.queryByText(/Search by/i)).not.toBeInTheDocument();
});

test('AgGridTableChart renders with totals', async () => {
  const props = transformProps({
    ...testData.basic,
    rawFormData: {
      ...testData.basic.rawFormData,
      show_totals: true,
    },
  });
  props.showTotals = true;
  props.totals = { sum__num: 1000 };

  render(
    ProviderWrapper({
      children: (
        <AgGridTableChart
          {...props}
          setDataMask={mockSetDataMask}
          slice_id={1}
        />
      ),
    }),
  );

  await waitFor(() => {
    const grid = document.querySelector('.ag-container');
    expect(grid).toBeInTheDocument();
  });

  const pinnedRows = document.querySelectorAll(
    '.ag-grid-pinned-bottom-rows .ag-row',
  );
  expect(pinnedRows.length).toBeGreaterThan(0);

  const dataRows = document.querySelectorAll(
    '.ag-grid-viewport .ag-row:not(.ag-row-pinned)',
  );
  expect(dataRows.length).toBe(3);
});

test('AgGridTableChart handles empty data', async () => {
  const props = transformProps(testData.empty);

  render(
    ProviderWrapper({
      children: (
        <AgGridTableChart
          {...props}
          setDataMask={mockSetDataMask}
          slice_id={1}
        />
      ),
    }),
  );

  await waitFor(() => {
    const grid = document.querySelector('.ag-container');
    expect(grid).toBeInTheDocument();
  });

  const dataRows = document.querySelectorAll('.ag-grid-viewport .ag-row');
  expect(dataRows.length).toBe(0);

  const headerCells = document.querySelectorAll('.ag-header-cell');
  expect(headerCells.length).toBeGreaterThan(0);
});

test('AgGridTableChart renders with time comparison', async () => {
  const props = transformProps(testData.comparison);
  props.isUsingTimeComparison = true;

  render(
    ProviderWrapper({
      children: (
        <AgGridTableChart
          {...props}
          setDataMask={mockSetDataMask}
          slice_id={1}
        />
      ),
    }),
  );

  await waitFor(() => {
    const grid = document.querySelector('.ag-container');
    expect(grid).toBeInTheDocument();
  });

  const comparisonDropdown = document.querySelector(
    '.time-comparison-dropdown',
  );
  expect(comparisonDropdown).toBeInTheDocument();

  const headerCells = document.querySelectorAll('.ag-header-cell-text');
  const headerTexts = Array.from(headerCells).map(el => el.textContent);
  expect(headerTexts).toContain('#');
  expect(headerTexts).toContain('△');
  expect(headerTexts).toContain('%');
});

test('AgGridTableChart keeps Main columns when a comparison type is selected', async () => {
  const props = transformProps(testData.comparison);
  props.isUsingTimeComparison = true;

  render(
    ProviderWrapper({
      children: (
        <AgGridTableChart
          {...props}
          setDataMask={mockSetDataMask}
          slice_id={1}
        />
      ),
    }),
  );

  await waitFor(() => {
    expect(document.querySelector('.ag-container')).toBeInTheDocument();
  });

  await userEvent.click(
    document.querySelector(
      '.time-comparison-dropdown .ant-dropdown-trigger',
    ) as HTMLElement,
  );
  const dropdownMenu = await waitFor(() => {
    const menu = document.querySelector(
      '.ant-dropdown:not(.ant-dropdown-hidden)',
    );
    if (!menu) {
      throw new Error('expected time comparison dropdown menu');
    }
    return menu;
  });
  await userEvent.click(within(dropdownMenu as HTMLElement).getByText('#'));

  await waitFor(() => {
    const headerTexts = Array.from(
      document.querySelectorAll('.ag-header-cell-text'),
    ).map(el => el.textContent);
    expect(headerTexts).toContain('#');
    expect(headerTexts).toContain('metric_1');
    expect(headerTexts).not.toContain('△');
    expect(headerTexts).not.toContain('%');
  });
});

test('AgGridTableChart shows comparison colors again after its rows were stored', async () => {
  // The grid publishes its row objects in ownState, and the app's store
  // freezes what it keeps. The next render then gets the frozen rows back,
  // because they are memoized per chart.
  const storedRows: object[] = [];
  const setDataMask = jest.fn(({ ownState }: JsonObject) =>
    ownState?.clientView?.rows.forEach((row: object) =>
      storedRows.push(Object.freeze(row)),
    ),
  );
  const renderedChart = (width: number) =>
    ProviderWrapper({
      children: (
        <AgGridTableChart
          {...transformProps({
            ...testData.comparison,
            rawFormData: { ...testData.comparison.rawFormData, slice_id: 9201 },
            width,
          })}
          setDataMask={setDataMask}
          slice_id={9201}
        />
      ),
    });

  const { rerender } = render(renderedChart(800));
  await waitFor(() => expect(storedRows).toHaveLength(2), { timeout: 5000 });

  rerender(renderedChart(600));

  expect(screen.getAllByText('↑').length).toBeGreaterThan(0);
});

test('AgGridTableChart removes comparison colors when they are switched off', async () => {
  const chartProps = (comparisonColorEnabled: boolean) =>
    transformProps({
      ...testData.comparison,
      rawFormData: {
        ...testData.comparison.rawFormData,
        slice_id: 9202,
        // With cell bars on, the bars would replace the arrows anyway.
        show_cell_bars: false,
        comparison_color_enabled: comparisonColorEnabled,
      },
    });
  const renderedChart = (props: ReturnType<typeof chartProps>) =>
    ProviderWrapper({
      children: (
        <AgGridTableChart
          {...props}
          setDataMask={mockSetDataMask}
          slice_id={9202}
        />
      ),
    });
  const coloredCells = () =>
    Array.from(document.querySelectorAll<HTMLElement>('.ag-cell')).filter(
      cell => cell.style.backgroundColor,
    );

  const withColors = chartProps(true);
  const { rerender } = render(renderedChart(withColors));
  await waitFor(() => {
    expect(screen.getAllByText('↑').length).toBeGreaterThan(0);
    expect(coloredCells().length).toBeGreaterThan(0);
  });

  // No new query runs, so these are the same row objects as before, and their
  // formatters are still stored.
  const withoutColors = chartProps(false);
  expect(withoutColors.data[0]).toBe(withColors.data[0]);
  rerender(renderedChart(withoutColors));

  await waitFor(() => {
    expect(screen.queryByText('↑')).not.toBeInTheDocument();
    expect(coloredCells()).toHaveLength(0);
  });
});

test('AgGridTableChart handles raw records mode', async () => {
  const rawRecordsProps = {
    ...testData.basic,
    rawFormData: {
      ...testData.basic.rawFormData,
      query_mode: QueryMode.Raw,
    },
  };
  const props = transformProps(rawRecordsProps);

  expect(props.isRawRecords).toBe(true);

  render(
    ProviderWrapper({
      children: (
        <AgGridTableChart
          {...props}
          setDataMask={mockSetDataMask}
          slice_id={1}
        />
      ),
    }),
  );

  await waitFor(() => {
    const grid = document.querySelector('.ag-container');
    expect(grid).toBeInTheDocument();
  });

  const dataRows = document.querySelectorAll('.ag-row:not(.ag-row-pinned)');
  expect(dataRows.length).toBe(3);

  const headerCells = document.querySelectorAll('.ag-header-cell');
  expect(headerCells.length).toBeGreaterThan(0);
});

const rawSummaryProps = {
  ...testData.basic,
  rawFormData: {
    ...testData.basic.rawFormData,
    query_mode: QueryMode.Raw,
    show_totals: true,
  },
  datasource: {
    ...testData.basic.datasource,
    columns: [{ column_name: 'name' }, { column_name: 'sum__num' }],
  },
  queriesData: [
    {
      ...testData.basic.queriesData[0],
      colnames: [...testData.basic.queriesData[0].colnames, 'num_free'],
      coltypes: [
        ...testData.basic.queriesData[0].coltypes,
        GenericDataType.Numeric,
      ],
      data: testData.basic.queriesData[0].data,
    },
    { ...testData.basic.queriesData[0], data: [{ sum__num: 12345 }] },
  ],
};

test('transformProps derives numeric dataset columns as rawSummaryColumns in raw mode', () => {
  const transformed = transformProps(rawSummaryProps);
  // 'sum__num' is the only numeric column of the selection that is both
  // numeric and backed by a dataset column: 'num_free' is Numeric but not
  // dataset-backed, and 'name' is dataset-backed but not numeric.
  expect(transformed.rawSummaryColumns).toEqual(['sum__num']);
});

test('transformProps surfaces raw records totals when the summary is on', () => {
  const transformed = transformProps(rawSummaryProps);
  expect(transformed.totals).toEqual({ sum__num: 12345 });
});

test('transformProps leaves totals undefined in raw mode when the summary is off', () => {
  const transformed = transformProps({
    ...rawSummaryProps,
    rawFormData: {
      ...rawSummaryProps.rawFormData,
      show_totals: false,
    },
  });
  expect(transformed.totals).toBeUndefined();
  expect(transformed.rawSummaryColumns).toEqual([]);
});

test('transformProps returns empty rawSummaryColumns in aggregate mode', () => {
  const transformed = transformProps(testData.basic);
  expect(transformed.rawSummaryColumns).toEqual([]);
});

test('AgGridTableChart corrects invalid page number when currentPage >= totalPages', async () => {
  const props = transformProps({
    ...testData.basic,
    rawFormData: {
      ...testData.basic.rawFormData,
      server_pagination: true,
    },
  });
  props.serverPagination = true;
  props.rowCount = 50;
  props.serverPaginationData = {
    currentPage: 5,
    pageSize: 20,
  };

  render(
    ProviderWrapper({
      children: (
        <AgGridTableChart
          {...props}
          setDataMask={mockSetDataMask}
          slice_id={1}
        />
      ),
    }),
  );

  await waitFor(() => {
    expect(mockSetDataMask).toHaveBeenCalled();
  });
});

test('AgGridTableChart primes raw summary columns into own state', async () => {
  const props = transformProps(rawSummaryProps);

  render(
    ProviderWrapper({
      children: (
        <AgGridTableChart
          {...props}
          setDataMask={mockSetDataMask}
          slice_id={1}
        />
      ),
    }),
  );

  await waitFor(() => {
    expect(mockSetDataMask).toHaveBeenCalledWith(
      expect.objectContaining({
        ownState: expect.objectContaining({
          rawSummaryColumns: ['sum__num'],
        }),
      }),
    );
  });
});

test('AgGridTableChart does not prime summary columns when the summary is off', async () => {
  const props = transformProps({
    ...rawSummaryProps,
    rawFormData: {
      ...rawSummaryProps.rawFormData,
      show_totals: false,
    },
  });

  render(
    ProviderWrapper({
      children: (
        <AgGridTableChart
          {...props}
          setDataMask={mockSetDataMask}
          slice_id={1}
        />
      ),
    }),
  );

  await waitFor(() => {
    expect(document.querySelector('.ag-container')).toBeInTheDocument();
  });
  const primedCalls = mockSetDataMask.mock.calls.filter(
    ([arg]) => arg?.ownState?.rawSummaryColumns,
  );
  expect(primedCalls).toHaveLength(0);
});

test('AgGridTableChart clears a stale summary prime when no numeric columns remain', async () => {
  const props = transformProps({
    ...rawSummaryProps,
    datasource: {
      ...testData.basic.datasource,
      columns: [{ column_name: 'name' }],
    },
  });
  props.serverPaginationData = { rawSummaryColumns: ['sum__num'] };

  render(
    ProviderWrapper({
      children: (
        <AgGridTableChart
          {...props}
          setDataMask={mockSetDataMask}
          slice_id={1}
        />
      ),
    }),
  );

  await waitFor(() => {
    expect(mockSetDataMask).toHaveBeenCalledWith(
      expect.objectContaining({
        ownState: expect.objectContaining({ rawSummaryColumns: [] }),
      }),
    );
  });
});

test('AgGridTableChart requests aggregate totals when the summary toggles on without data', async () => {
  const props = transformProps({
    ...testData.basic,
    rawFormData: {
      ...testData.basic.rawFormData,
      show_totals: true,
    },
  });

  render(
    ProviderWrapper({
      children: (
        <AgGridTableChart
          {...props}
          setDataMask={mockSetDataMask}
          slice_id={1}
        />
      ),
    }),
  );

  await waitFor(() => {
    expect(mockSetDataMask).toHaveBeenCalledWith(
      expect.objectContaining({
        ownState: expect.objectContaining({ totalsRequested: true }),
      }),
    );
  });
});

test('AgGridTableChart clears the aggregate totals request when the summary is off', async () => {
  const props = transformProps(testData.basic);
  props.serverPaginationData = { totalsRequested: true };

  render(
    ProviderWrapper({
      children: (
        <AgGridTableChart
          {...props}
          setDataMask={mockSetDataMask}
          slice_id={1}
        />
      ),
    }),
  );

  await waitFor(() => {
    expect(mockSetDataMask).toHaveBeenCalledWith(
      expect.objectContaining({
        ownState: expect.objectContaining({
          totalsRequested: false,
        }),
      }),
    );
  });
});

test.each([QueryMode.Aggregate, QueryMode.Raw])(
  'AgGridTableChart refreshes existing %s totals when summary aggregation changes',
  async queryMode => {
    const chartProps = {
      ...rawSummaryProps,
      rawFormData: {
        ...rawSummaryProps.rawFormData,
        query_mode: queryMode,
      },
    };
    const props = transformProps(chartProps);
    let ownState: JsonObject = {
      currentPage: 0,
      pageSize: 20,
      rawSummaryColumns: props.rawSummaryColumns,
      totalsRequested: true,
    };
    /** Render each selection against the existing query response. */
    const getChart = (aggregation?: string, showTotals = true) =>
      ProviderWrapper({
        children: (
          <AgGridTableChart
            {...transformProps({
              ...chartProps,
              rawFormData: {
                ...chartProps.rawFormData,
                totals_aggregate: aggregation,
                show_totals: showTotals,
              },
            })}
            setDataMask={mockSetDataMask}
            slice_id={1}
            serverPaginationData={ownState}
          />
        ),
      });
    const { rerender } = render(getChart());
    await waitFor(() => {
      expect(document.querySelector('.ag-container')).toBeInTheDocument();
    });
    mockSetDataMask.mockClear();

    // A legacy chart without a saved selection already means ORIGINAL.
    rerender(getChart('ORIGINAL'));
    expect(mockSetDataMask).not.toHaveBeenCalled();
    if (queryMode === QueryMode.Raw) {
      // Raw records use SUM for ORIGINAL as well.
      rerender(getChart('SUM'));
      expect(mockSetDataMask).not.toHaveBeenCalled();
    }

    for (const aggregation of ['AVG', 'ORIGINAL', 'AVG', 'SUM']) {
      const effectiveAggregation =
        queryMode === QueryMode.Raw && aggregation === 'ORIGINAL'
          ? 'SUM'
          : aggregation;
      rerender(getChart(aggregation));
      await waitFor(() => {
        expect(mockSetDataMask).toHaveBeenCalledWith({
          ownState: expect.objectContaining({
            ...ownState,
            totalsAggregate: effectiveAggregation,
          }),
        });
      });

      ownState = { ...ownState, totalsAggregate: effectiveAggregation };
      mockSetDataMask.mockClear();
      rerender(getChart(aggregation));
      expect(mockSetDataMask).not.toHaveBeenCalled();
    }

    rerender(getChart('SUM', false));
    ownState = { ...ownState, totalsRequested: false };
    mockSetDataMask.mockClear();
    rerender(getChart('AVG', false));
    expect(mockSetDataMask).not.toHaveBeenCalled();
    rerender(getChart('AVG'));
    await waitFor(() => {
      expect(mockSetDataMask).toHaveBeenCalledWith({
        ownState: expect.objectContaining({
          ...ownState,
          totalsAggregate: 'AVG',
        }),
      });
    });
  },
);

test('AgGridTableChart refreshes an aggregation changed during a query-driven remount', async () => {
  const props = transformProps({
    ...rawSummaryProps,
    rawFormData: {
      ...rawSummaryProps.rawFormData,
      query_mode: QueryMode.Aggregate,
      totals_aggregate: 'AVG',
    },
  });
  const ownState = {
    totalsRequested: true,
    totalsAggregate: 'ORIGINAL',
    currentPage: 1,
    pageSize: 20,
  };
  const { rerender } = render(
    ProviderWrapper({
      children: (
        <AgGridTableChart
          {...props}
          setDataMask={mockSetDataMask}
          slice_id={1}
          serverPaginationData={ownState}
        />
      ),
    }),
  );
  await waitFor(() => {
    expect(mockSetDataMask).toHaveBeenCalledWith({
      ownState: expect.objectContaining({
        ...ownState,
        totalsAggregate: 'AVG',
      }),
    });
  });

  mockSetDataMask.mockClear();
  rerender(
    ProviderWrapper({
      children: (
        <AgGridTableChart
          {...props}
          setDataMask={mockSetDataMask}
          slice_id={1}
          serverPaginationData={{ ...ownState, totalsAggregate: 'AVG' }}
        />
      ),
    }),
  );
  expect(mockSetDataMask).not.toHaveBeenCalled();
});

test('AgGridTableChart clamps the page to zero when the result set is empty', async () => {
  const props = transformProps({
    ...rawSummaryProps,
    queriesData: [rawSummaryProps.queriesData[0]],
  });
  props.serverPagination = true;
  props.rowCount = 0;
  props.serverPaginationData = { currentPage: 5, pageSize: 20 };

  render(
    ProviderWrapper({
      children: (
        <AgGridTableChart
          {...props}
          setDataMask={mockSetDataMask}
          slice_id={1}
        />
      ),
    }),
  );

  // Zero rows means zero pages; a stale page index must reset so row_offset
  // does not keep pointing past the (now empty) result set. Asserting the
  // totals keys alongside pins the write to the unified effect rather than
  // the pagination footer's own page reset.
  await waitFor(() => {
    expect(mockSetDataMask).toHaveBeenCalledWith(
      expect.objectContaining({
        ownState: expect.objectContaining({
          currentPage: 0,
          rawSummaryColumns: ['sum__num'],
          totalsRequested: true,
        }),
      }),
    );
  });
});

test('AgGridTableChart merges the page clamp and totals request into one own-state write', async () => {
  const props = transformProps({
    ...rawSummaryProps,
    rawFormData: {
      ...rawSummaryProps.rawFormData,
      totals_aggregate: 'AVG',
    },
    queriesData: [rawSummaryProps.queriesData[0]],
  });
  props.serverPagination = true;
  props.rowCount = 41;
  props.serverPaginationData = { currentPage: 5, pageSize: 20 };

  render(
    ProviderWrapper({
      children: (
        <AgGridTableChart
          {...props}
          setDataMask={mockSetDataMask}
          slice_id={1}
        />
      ),
    }),
  );

  // 41 rows at page size 20 leave 3 pages, so page 5 must clamp to 2 in the
  // same write that primes the summary columns and requests totals; separate
  // writes would overwrite each other's keys.
  await waitFor(() => {
    expect(mockSetDataMask).toHaveBeenCalledWith(
      expect.objectContaining({
        ownState: expect.objectContaining({
          currentPage: 2,
          rawSummaryColumns: ['sum__num'],
          totalsRequested: true,
          totalsAggregate: 'AVG',
        }),
      }),
    );
  });
});

test('AgGridTableChart re-requests raw totals when toggled back on with a matching prime', async () => {
  const props = transformProps({
    ...rawSummaryProps,
    queriesData: [rawSummaryProps.queriesData[0]],
  });

  render(
    ProviderWrapper({
      children: (
        <AgGridTableChart
          {...props}
          setDataMask={mockSetDataMask}
          slice_id={1}
          serverPaginationData={{ rawSummaryColumns: ['sum__num'] }}
        />
      ),
    }),
  );

  await waitFor(() => {
    expect(mockSetDataMask).toHaveBeenCalledWith(
      expect.objectContaining({
        ownState: expect.objectContaining({
          rawSummaryColumns: ['sum__num'],
          totalsRequested: true,
        }),
      }),
    );
  });
});

test('AgGridTableChart pins no summary row when totals come back empty', async () => {
  const props = transformProps({
    ...testData.basic,
    rawFormData: {
      ...testData.basic.rawFormData,
      show_totals: true,
    },
  });
  props.showTotals = true;
  // An empty totals object (e.g. a time-comparison totals result with no
  // rows) carries nothing to display and must not pin a blank row.
  props.totals = {};

  render(
    ProviderWrapper({
      children: (
        <AgGridTableChart
          {...props}
          setDataMask={mockSetDataMask}
          slice_id={1}
        />
      ),
    }),
  );

  await waitFor(() => {
    expect(document.querySelector('.ag-container')).toBeInTheDocument();
  });

  const pinnedRows = document.querySelectorAll(
    '.ag-grid-pinned-bottom-rows .ag-row',
  );
  expect(pinnedRows.length).toBe(0);
});

test('AgGridTableChart pins no summary row when totals are absent', async () => {
  const props = transformProps({
    ...rawSummaryProps,
    datasource: {
      ...testData.basic.datasource,
      columns: [{ column_name: 'name' }],
    },
    queriesData: [rawSummaryProps.queriesData[0]],
  });

  render(
    ProviderWrapper({
      children: (
        <AgGridTableChart
          {...props}
          setDataMask={mockSetDataMask}
          slice_id={1}
        />
      ),
    }),
  );

  await waitFor(() => {
    expect(document.querySelector('.ag-container')).toBeInTheDocument();
  });

  const pinnedRows = document.querySelectorAll(
    '.ag-grid-pinned-bottom-rows .ag-row',
  );
  expect(pinnedRows.length).toBe(0);
});

test('AgGridTableChart emits column state with aggFunc through the debounced save path', async () => {
  const props = transformProps(testData.basic);
  const onChartStateChange = jest.fn();

  render(
    ProviderWrapper({
      children: (
        <AgGridTableChart
          {...props}
          setDataMask={mockSetDataMask}
          slice_id={1}
          onChartStateChange={onChartStateChange}
          chartState={{
            columnState: [{ colId: 'sum__num', aggFunc: null }],
            sortModel: [],
            filterModel: {},
          }}
        />
      ),
    }),
  );

  await waitFor(() => {
    expect(document.querySelector('.ag-container')).toBeInTheDocument();
  });

  // The very first onStateUpdated after mount just reflects the chartState
  // the grid was initialized with, so it must not trigger a save on its own
  // (persisting it unconditionally caused a mount -> save -> remount ->
  // mount loop). Let that initial debounced capture settle before
  // simulating a real user action - clicking a sortable header - so it
  // isn't coalesced into the same debounce window and mistaken for the
  // initial, ignorable capture.
  await new Promise(resolve => setTimeout(resolve, 1500));

  const sortableHeaderLabel = document.querySelector(
    '.ag-header-cell-sortable .ag-header-cell-label',
  );
  expect(sortableHeaderLabel).toBeTruthy();
  fireEvent.click(sortableHeaderLabel!);

  // The save path is debounced (SLOW_DEBOUNCE = 500ms); wait for a capture.
  await waitFor(() => expect(onChartStateChange).toHaveBeenCalled(), {
    timeout: 5000,
  });

  const [savedState] =
    onChartStateChange.mock.calls[onChartStateChange.mock.calls.length - 1];
  const savedColumn = (savedState.columnState as ColumnState[]).find(
    col => col.colId === 'sum__num',
  );

  // Entries must carry an aggFunc key so "None" survives reload. The value
  // itself is not assertable here: aggregation state needs an enterprise
  // (SharedAggregation) module; the community modules always report null.
  expect(savedColumn).toMatchObject({ aggFunc: null });
});

test('AgGridTableChart renders a temporal column with a blank row without crashing', async () => {
  // Regression test: a raw-mode temporal column backed by numeric epoch
  // values, where one row's raw value is '' rather than null/undefined/a
  // number, used to flip isNumeric() false for the whole column (see
  // transformProps.ts), degrading its formatter to plain `String`. That made
  // DateWithFormatter.toString() return String('') for the blank row, which
  // is falsy - and valueFormatter's old `|| value` fallback then rendered the
  // raw Date object directly, crashing React with "Objects are not valid as
  // a React child (found: [object Date])".
  const props = transformProps({
    ...testData.basic,
    rawFormData: {
      ...testData.basic.rawFormData,
      query_mode: QueryMode.Raw,
      table_timestamp_format: SMART_DATE_ID,
      server_pagination: false,
    },
    queriesData: [
      {
        ...testData.basic.queriesData[0],
        colnames: ['__timestamp', 'name'],
        coltypes: [GenericDataType.Temporal, GenericDataType.String],
        data: [
          { __timestamp: 1069113600000, name: 'foo' },
          { __timestamp: 1057016400000, name: 'bar' },
          { __timestamp: '', name: 'baz' },
        ],
      },
    ],
  });

  const errorSpy = jest.spyOn(console, 'error').mockImplementation(() => {});

  render(
    ProviderWrapper({
      children: (
        <AgGridTableChart
          {...props}
          setDataMask={mockSetDataMask}
          slice_id={1}
        />
      ),
    }),
  );

  await waitFor(() => {
    expect(document.querySelector('.ag-container')).toBeInTheDocument();
  });

  const reactChildError = errorSpy.mock.calls
    .map(call => call.join(' '))
    .find(message =>
      message.includes('Objects are not valid as a React child'),
    );
  errorSpy.mockRestore();
  expect(reactChildError).toBeUndefined();

  const cells = document.querySelectorAll('[col-id="__timestamp"]');
  const cellText = Array.from(cells).map(cell => cell.textContent);
  expect(cellText).toContain('N/A');
  expect(cellText).not.toContain('');
});
