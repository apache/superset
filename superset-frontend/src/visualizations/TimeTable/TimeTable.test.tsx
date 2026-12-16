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
  act,
  fireEvent,
  render,
  screen,
  userEvent,
  within,
} from '@superset-ui/core/spec';
import { Constants } from '@superset-ui/core/components';
import TimeTable from './TimeTable';

const mockData = {
  '2003-01-01 00:00:00': {
    'SUM(sales)': 3516979.54,
  },
  '2004-01-01 00:00:00': {
    'SUM(sales)': 4724162.6,
  },
  '2005-01-01 00:00:00': {
    'SUM(sales)': 1791486.71,
  },
};

const mockRows = [
  {
    aggregate: 'SUM',
    column: {
      column_name: 'sales',
      id: 745,
      type: 'DOUBLE PRECISION',
    },
    label: 'SUM(sales)',
    optionName: 'metric_test',
  },
];

const mockColumnConfigs = [
  {
    bounds: [null, null],
    colType: 'spark',
    comparisonType: '',
    d3format: '',
    dateFormat: '',
    height: '',
    key: 'test-sparkline-key',
    label: 'Time series columns',
    showYAxis: false,
    timeLag: 0,
    timeRatio: '',
    tooltip: '',
    width: '',
    yAxisBounds: [null, null],
  },
];

const defaultProps = {
  className: '',
  height: 400,
  data: mockData,
  columnConfigs: mockColumnConfigs,
  rows: mockRows,
  rowType: 'metric' as const,
  url: '',
};

test('should render TimeTable component', () => {
  const { container } = render(<TimeTable {...defaultProps} />);
  expect(container).toBeInTheDocument();
});

test('should render table headers', () => {
  render(<TimeTable {...defaultProps} />);

  const table = screen.getByRole('table');

  const metricHeader = within(table).getByTitle('Metric');
  expect(metricHeader).toBeInTheDocument();

  const allTimeSeriesHeaders = within(table).getAllByText(
    'Time series columns',
  );

  const visibleTimeSeriesHeaders = allTimeSeriesHeaders.filter(
    el => !el.closest('.ant-table-measure-row'),
  );

  expect(visibleTimeSeriesHeaders.length).toBe(1);
  visibleTimeSeriesHeaders.forEach(header => {
    expect(header).toBeInTheDocument();
  });
});

test('column header keeps the same DOM node across re-renders', () => {
  const { rerender } = render(<TimeTable {...defaultProps} />);

  const getVisibleHeader = () =>
    within(screen.getByRole('table'))
      .getAllByText('Time series columns')
      .find(el => !el.closest('.ant-table-measure-row'));

  const headerBefore = getVisibleHeader();
  rerender(<TimeTable {...defaultProps} />);
  const headerAfter = getVisibleHeader();

  expect(headerAfter).toBe(headerBefore);
});
test('should render table with data rows', () => {
  render(<TimeTable {...defaultProps} />);

  const tableRows = screen.getAllByTestId('table-row');

  expect(screen.getByRole('table')).toBeInTheDocument();
  expect(screen.getAllByRole('columnheader')).toHaveLength(2);
  expect(tableRows.length).toBeGreaterThan(0);
});

test('should render sparkline data in table cells', () => {
  render(<TimeTable {...defaultProps} />);

  const tableCells = screen.getAllByTestId('table-row-cell');

  expect(tableCells.length).toBeGreaterThan(0);
});

test('should handle columns with proper id and accessor properties', () => {
  render(<TimeTable {...defaultProps} />);

  const table = screen.getByRole('table');

  expect(table).toBeInTheDocument();
  expect(screen.getAllByTestId('table-row')).toHaveLength(1);
  expect(screen.getAllByTestId('table-row-cell')).toHaveLength(2);
});

test('should render with empty data gracefully', () => {
  const emptyProps = {
    ...defaultProps,
    data: {},
    rows: [],
  };

  const { container } = render(<TimeTable {...emptyProps} />);

  expect(container).toBeInTheDocument();
  expect(screen.getByRole('table')).toBeInTheDocument();
});

test('should render with multiple metrics', () => {
  const multipleMetricsProps = {
    ...defaultProps,
    rows: [
      ...mockRows,
      {
        aggregate: 'AVG',
        column: {
          column_name: 'price',
          id: 746,
          type: 'DOUBLE PRECISION',
        },
        label: 'AVG(price)',
        optionName: 'metric_test_2',
      },
    ],
  };

  render(<TimeTable {...multipleMetricsProps} />);

  expect(screen.getAllByTestId('table-row')).toHaveLength(2);
});

test('should handle column type sparkline correctly', () => {
  render(<TimeTable {...defaultProps} />);

  const table = screen.getByRole('table');
  expect(table).toBeInTheDocument();

  const columnHeaders = screen.getAllByRole('columnheader');
  expect(columnHeaders).toHaveLength(2);

  const allTimeSeriesElements = within(table).getAllByText(
    'Time series columns',
  );
  const visibleTimeSeriesColumns = allTimeSeriesElements.filter(
    el => !el.closest('.ant-table-measure-row'),
  );

  expect(visibleTimeSeriesColumns.length).toBeGreaterThan(0);
  visibleTimeSeriesColumns.forEach(el => {
    expect(el).toBeInTheDocument();
  });
});

test('should hide the table while the window is resizing and reveal it again after the debounce delay', () => {
  jest.useFakeTimers();

  const { container } = render(<TimeTable {...defaultProps} />);
  const timeTable = container.querySelector('[data-test="time-table"]');

  expect(timeTable).not.toHaveStyle('display: none');

  act(() => {
    fireEvent(window, new Event('resize'));
  });
  expect(timeTable).toHaveStyle('display: none');

  act(() => {
    jest.advanceTimersByTime(499);
  });
  expect(timeTable).toHaveStyle('display: none');

  act(() => {
    jest.advanceTimersByTime(1);
  });
  expect(timeTable).not.toHaveStyle('display: none');

  jest.clearAllTimers();
  jest.useRealTimers();
});

test('should clear the resize listener and pending timer on unmount', () => {
  jest.useFakeTimers();
  const removeEventListenerSpy = jest.spyOn(window, 'removeEventListener');

  const { unmount } = render(<TimeTable {...defaultProps} />);

  act(() => {
    fireEvent(window, new Event('resize'));
  });

  unmount();

  expect(removeEventListenerSpy).toHaveBeenCalledWith(
    'resize',
    expect.any(Function),
  );

  removeEventListenerSpy.mockRestore();
  jest.clearAllTimers();
  jest.useRealTimers();
});

test('should not render empty table due to missing column id property', () => {
  render(<TimeTable {...defaultProps} />);

  const table = screen.getByRole('table');
  const dataRows = screen.getAllByTestId('table-row');
  const dataCells = screen.getAllByTestId('table-row-cell');

  expect(table).toBeInTheDocument();
  expect(screen.getAllByRole('columnheader')).toHaveLength(2);
  expect(dataRows).toHaveLength(1);
  expect(dataCells).toHaveLength(2);
});

const sortData = {
  '2003-01-01 00:00:00': { alpha: 1, beta: 2, gamma: 3 },
  '2004-01-01 00:00:00': { alpha: 5, beta: 30, gamma: -2 },
};

const sortRows = ['alpha', 'beta', 'gamma'].map(name => ({
  label: name,
  metric_name: name,
}));

const sortColumnConfigs = [
  {
    colType: 'time',
    comparisonType: '',
    d3format: '',
    key: 'latest-key',
    label: 'Latest',
    timeLag: 0,
  },
  {
    colType: 'spark',
    key: 'spark-key',
    label: 'Trend',
    width: '',
    height: '',
  },
];

const getRowLabels = () =>
  screen
    .getAllByTestId('table-row')
    .map(row => within(row).getAllByTestId('table-row-cell')[0].textContent);

const clickHeader = async (label: string) => {
  const header = screen
    .getAllByTestId('sort-header')
    .find(el => el.textContent?.includes(label));
  await userEvent.click(header!);
};

test('sorts rows by the clicked time and sparkline column values', async () => {
  render(
    <TimeTable
      {...defaultProps}
      data={sortData}
      rows={sortRows}
      columnConfigs={sortColumnConfigs}
    />,
  );

  expect(getRowLabels()).toEqual(['alpha', 'beta', 'gamma']);

  await clickHeader('Latest');
  expect(getRowLabels()).toEqual(['gamma', 'alpha', 'beta']);

  await clickHeader('Latest');
  expect(getRowLabels()).toEqual(['beta', 'alpha', 'gamma']);

  await clickHeader('Trend');
  expect(getRowLabels()).toEqual(['gamma', 'alpha', 'beta']);

  await clickHeader('Trend');
  expect(getRowLabels()).toEqual(['beta', 'alpha', 'gamma']);
});

test('shows null values as N/A instead of 0', () => {
  render(
    <TimeTable
      {...defaultProps}
      data={{
        '2003-01-01 00:00:00': { alpha: 4, beta: 7 },
        '2004-01-01 00:00:00': { alpha: null, beta: 0 },
      }}
      rows={[
        { label: 'alpha', metric_name: 'alpha' },
        { label: 'beta', metric_name: 'beta' },
      ]}
      columnConfigs={[
        {
          colType: 'time',
          comparisonType: '',
          d3format: '',
          key: 'latest-key',
          label: 'Latest',
          timeLag: 0,
        },
        {
          colType: 'time',
          comparisonType: '',
          d3format: '.2f',
          key: 'latest-formatted-key',
          label: 'Latest (formatted)',
          timeLag: 0,
        },
      ]}
    />,
  );

  const [alphaRow, betaRow] = screen.getAllByTestId('table-row');
  const alphaCells = within(alphaRow).getAllByTestId('table-row-cell');
  const betaCells = within(betaRow).getAllByTestId('table-row-cell');

  expect(alphaCells[1]).toHaveTextContent(Constants.NULL_DISPLAY);
  expect(alphaCells[2]).toHaveTextContent(Constants.NULL_DISPLAY);
  // A real zero still renders as zero.
  expect(betaCells[1]).toHaveTextContent(/^0$/);
  expect(betaCells[2]).toHaveTextContent(/^0\.00$/);
});

const groupedProps = {
  ...defaultProps,
  rowType: 'column' as const,
  rows: [{ label: 'low' }, { label: 'high' }],
  columnConfigs: [
    {
      key: 'latest',
      label: 'Latest',
      colType: 'time',
      comparisonType: 'value',
      timeLag: 0,
      d3format: '',
      bounds: [null, null],
    },
  ],
  data: {
    '2004-01-01 00:00:00': { low: 1, high: 20 },
    '2005-01-01 00:00:00': { low: 2, high: 30 },
  },
};

const firstRowLabel = () =>
  within(screen.getAllByRole('row')[1]).getByText(/low|high/).textContent;

test('should sort grouped rows descending by default', () => {
  render(<TimeTable {...groupedProps} />);
  expect(firstRowLabel()).toBe('high');
});

test('should sort grouped rows ascending when orderDesc is false', () => {
  render(<TimeTable {...groupedProps} orderDesc={false} />);
  expect(firstRowLabel()).toBe('low');
});

test('should re-sort grouped rows when orderDesc changes without a remount', () => {
  const { rerender } = render(<TimeTable {...groupedProps} />);
  expect(firstRowLabel()).toBe('high');

  rerender(<TimeTable {...groupedProps} orderDesc={false} />);
  expect(firstRowLabel()).toBe('low');
});
