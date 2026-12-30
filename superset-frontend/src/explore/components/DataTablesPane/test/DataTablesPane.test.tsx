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
import fetchMock from 'fetch-mock';
import { FeatureFlag } from '@superset-ui/core';
import * as copyUtils from 'src/utils/copy';
import {
  render,
  screen,
  userEvent,
  waitFor,
  within,
} from 'spec/helpers/testing-library';
import { setupAGGridModules } from '@superset-ui/core/components/ThemedAgGridReact';
import { setItem, LocalStorageKeys } from 'src/utils/localStorageHelpers';
import { DataTablesPane } from '..';
import { createDataTablesPaneProps } from './fixture';

beforeAll(() => {
  setupAGGridModules();
});

// Collapsed/expanded state depends on local storage
// We need to clear it manually - otherwise initial state would depend on the order of tests
beforeEach(() => {
  localStorage.clear();
});

afterAll(() => {
  localStorage.clear();
});

test('Rendering DataTablesPane correctly', async () => {
  const props = createDataTablesPaneProps(0);
  render(<DataTablesPane {...props} />, { useRedux: true });
  expect(await screen.findByText('Results')).toBeVisible();
  expect(screen.getByText('Samples')).toBeVisible();
  expect(screen.getByLabelText('Expand data panel')).toBeVisible();
});

test('Collapse/Expand buttons', async () => {
  const props = createDataTablesPaneProps(0);
  render(<DataTablesPane {...props} />, {
    useRedux: true,
  });
  expect(
    screen.queryByLabelText('Collapse data panel'),
  ).not.toBeInTheDocument();
  await userEvent.click(screen.getByLabelText('Expand data panel'));
  expect(await screen.findByLabelText('Collapse data panel')).toBeVisible();
  expect(screen.queryByLabelText('Expand data panel')).not.toBeInTheDocument();
});

test('Should show tabs: View results', async () => {
  const props = createDataTablesPaneProps(0);
  render(<DataTablesPane {...props} />, {
    useRedux: true,
  });
  await userEvent.click(screen.getByText('Results'));
  expect(
    await screen.findByText('0 rows', undefined, { timeout: 5000 }),
  ).toBeVisible();
  expect(await screen.findByLabelText('Collapse data panel')).toBeVisible();
  localStorage.clear();
});

test('Should show tabs: View samples', async () => {
  const props = createDataTablesPaneProps(0);
  render(<DataTablesPane {...props} />, {
    useRedux: true,
  });
  await userEvent.click(screen.getByText('Samples'));
  expect(
    await screen.findByText('0 rows', undefined, { timeout: 5000 }),
  ).toBeVisible();
  expect(await screen.findByLabelText('Collapse data panel')).toBeVisible();
});

test('Hides Samples tab when datasource opts out via supports_samples=false', async () => {
  const props = createDataTablesPaneProps(0);
  const propsWithoutSamples = {
    ...props,
    datasource: { ...props.datasource, supports_samples: false },
  };
  render(<DataTablesPane {...propsWithoutSamples} />, { useRedux: true });
  expect(await screen.findByText('Results')).toBeVisible();
  expect(screen.queryByText('Samples')).not.toBeInTheDocument();
});

test.each([
  { operations: undefined, supports_drill_to_detail: false, visible: true },
  { operations: [], visible: false },
  {
    operations: ['ROW_SAMPLE', 'FILTERED_ROWS'],
    supports_drill_to_detail: false,
    visible: false,
  },
  {
    operations: ['ROW_SAMPLE', 'FILTERED_ROWS'],
    supports_samples: false,
    visible: false,
  },
  { operations: ['ROW_SAMPLE'], visible: false },
  { operations: ['FILTERED_ROWS'], visible: false },
  { operations: ['RAW_ROWS', 'FUTURE_OPERATION'], visible: false },
  {
    operations: ['ROW_SAMPLE', 'FUTURE_OPERATION', 'FILTERED_ROWS'],
    visible: true,
  },
])(
  'Samples tab with declared operations $operations',
  ({ operations, visible, ...flags }) => {
    const props = createDataTablesPaneProps(0);
    const datasource = {
      ...props.datasource,
      ...flags,
      capabilities: { operations },
    };
    render(<DataTablesPane {...props} datasource={datasource} />, {
      useRedux: true,
    });
    expect(screen.queryByText('Samples') !== null).toBe(visible);
  },
);

test('waits for the new dataset query before offering filtered samples after a switch', () => {
  const props = createDataTablesPaneProps(0);
  const datasource = {
    ...props.datasource,
    id: 91,
    capabilities: { operations: ['ROW_SAMPLE', 'FILTERED_ROWS'] },
  };
  const { rerender } = render(<DataTablesPane {...props} />, {
    useRedux: true,
  });
  expect(screen.getByText('Samples')).toBeVisible();
  rerender(<DataTablesPane {...props} datasource={datasource} />);
  expect(screen.queryByText('Samples')).not.toBeInTheDocument();
  rerender(
    <DataTablesPane
      {...props}
      datasource={datasource}
      queryFormData={{ ...props.queryFormData, datasource: '91__table' }}
    />,
  );
  expect(screen.getByText('Samples')).toBeVisible();
});

test('Falls back to Results when active Samples tab disappears mid-session', async () => {
  // Regression for codeant Major finding on PR #41509: a datasource swap
  // that hides the Samples tab while it was the active tab used to leave
  // ``activeTabKey === 'samples'`` orphaned, rendering a blank panel.
  const props = createDataTablesPaneProps(0);
  const { rerender } = render(<DataTablesPane {...props} />, {
    useRedux: true,
  });

  // Open the panel and pick the Samples tab.
  await userEvent.click(screen.getByLabelText('Expand data panel'));
  await userEvent.click(await screen.findByText('Samples'));
  expect(await screen.findByLabelText('Collapse data panel')).toBeVisible();

  // Swap to a datasource that doesn't support samples (e.g. a semantic
  // view). The Samples tab should disappear and the panel should land on
  // Results with content still rendered.
  const datasource = { ...props.datasource, capabilities: { operations: [] } };
  rerender(<DataTablesPane {...props} datasource={datasource} />);
  await waitFor(() => {
    expect(screen.queryByText('Samples')).not.toBeInTheDocument();
  });
  // The Results tab must be the ACTIVE pane, not merely present — the
  // original bug left the removed Samples key active, rendering a blank
  // panel while the Results tab label was still visible.
  expect(screen.getByRole('tab', { selected: true })).toHaveTextContent(
    'Results',
  );
  // Panel stays expanded and the active tabpanel renders actual Results
  // content — the row-count readout — rather than going blank (the
  // orphaned-key bug mounted no pane at all).
  expect(screen.getByLabelText('Collapse data panel')).toBeVisible();
  const activePanel = screen.getByRole('tabpanel');
  expect(
    await within(activePanel).findByText('0 rows', undefined, {
      timeout: 5000,
    }),
  ).toBeVisible();
});

test('Should copy data table content correctly', async () => {
  fetchMock.post(
    'glob:*/api/v1/chart/data?form_data=%7B%22slice_id%22%3A456%7D',
    {
      result: [
        {
          data: [{ __timestamp: 1230768000000, genre: 'Action' }],
          colnames: ['__timestamp', 'genre'],
          coltypes: [2, 1],
          rowcount: 1,
          sql_rowcount: 1,
        },
      ],
    },
  );
  // @ts-expect-error
  global.featureFlags = {
    [FeatureFlag.GranularExportControls]: true,
  };
  const copyToClipboardSpy = jest.spyOn(copyUtils, 'default');
  const props = createDataTablesPaneProps(456);
  render(<DataTablesPane {...props} />, {
    useRedux: true,
    initialState: {
      user: {
        roles: {
          gamma: [['can_copy_clipboard', 'Superset']],
        },
      },
    },
  });
  await userEvent.click(screen.getByText('Results'));
  expect(await screen.findByText('1 row')).toBeVisible();

  await userEvent.click(screen.getByLabelText('Copy'));
  expect(copyToClipboardSpy).toHaveBeenCalledTimes(1);
  const value = await copyToClipboardSpy.mock.calls[0][0]();
  expect(value).toBe('__timestamp\tgenre\n2009-01-01 00:00:00\tAction\n');
  copyToClipboardSpy.mockRestore();
  // @ts-expect-error
  global.featureFlags = {};
  fetchMock.clearHistory().removeRoutes();
});

test('Should not allow copy data table content without clipboard permission', async () => {
  fetchMock.post(
    'glob:*/api/v1/chart/data?form_data=%7B%22slice_id%22%3A456%7D',
    {
      result: [
        {
          data: [{ __timestamp: 1230768000000, genre: 'Action' }],
          colnames: ['__timestamp', 'genre'],
          coltypes: [2, 1],
          rowcount: 1,
          sql_rowcount: 1,
        },
      ],
    },
  );
  // @ts-expect-error
  global.featureFlags = {
    [FeatureFlag.GranularExportControls]: true,
  };
  const copyToClipboardSpy = jest.spyOn(copyUtils, 'default');
  const props = {
    ...createDataTablesPaneProps(456),
    canDownload: true,
  };
  render(<DataTablesPane {...props} />, {
    useRedux: true,
    initialState: {
      user: {
        roles: {
          gamma: [['can_export_data', 'Superset']],
        },
      },
    },
  });
  await userEvent.click(screen.getByText('Results'));
  expect(await screen.findByText('1 row')).toBeVisible();
  const copyButton = screen.getByLabelText('Copy');
  expect(copyButton).toHaveAttribute('aria-disabled', 'true');
  await userEvent.hover(copyButton);
  expect(
    await screen.findByText("You don't have permission to copy to clipboard"),
  ).toBeInTheDocument();
  await userEvent.click(copyButton);
  expect(copyToClipboardSpy).not.toHaveBeenCalled();
  copyToClipboardSpy.mockRestore();
  // @ts-expect-error
  global.featureFlags = {};
  fetchMock.clearHistory().removeRoutes();
});

test('Search table', async () => {
  fetchMock.post(
    'glob:*/api/v1/chart/data?form_data=%7B%22slice_id%22%3A789%7D',
    {
      result: [
        {
          data: [
            { __timestamp: 1230768000000, genre: 'Action' },
            { __timestamp: 1230768000010, genre: 'Horror' },
          ],
          colnames: ['__timestamp', 'genre'],
          coltypes: [2, 1],
          rowcount: 2,
          sql_rowcount: 2,
        },
      ],
    },
  );
  const props = createDataTablesPaneProps(789);
  render(<DataTablesPane {...props} />, {
    useRedux: true,
  });
  await userEvent.click(screen.getByText('Results'));
  expect(await screen.findByText('2 rows')).toBeVisible();

  expect(screen.getByText('Action')).toBeVisible();
  expect(screen.getByText('Horror')).toBeVisible();
  fetchMock.clearHistory().removeRoutes();
});

test('Displaying the data pane is under featureflag', () => {
  // @ts-expect-error
  global.featureFlags = {
    [FeatureFlag.DatapanelClosedByDefault]: true,
  };
  const props = createDataTablesPaneProps(0);
  setItem(LocalStorageKeys.IsDatapanelOpen, true);
  render(<DataTablesPane {...props} />, {
    useRedux: true,
  });
  expect(
    screen.queryByLabelText('Collapse data panel'),
  ).not.toBeInTheDocument();
});

test('Should handle column label rendering and clean up headers properly via hook', async () => {
  fetchMock.post(
    'glob:*/api/v1/chart/data?form_data=%7B%22slice_id%22%3A111%7D',
    {
      result: [
        {
          data: [
            {
              plain_column: 'val1',
              revenue__contribution: 'val2',
              '{"label": "Custom Metric"}': 'val3',
              '{"label": "Custom Metric"}__contribution': 'val4',
            },
          ],
          colnames: [
            'plain_column',
            'revenue__contribution',
            '{"label": "Custom Metric"}',
            '{"label": "Custom Metric"}__contribution',
          ],
          // The backend echoes names it has no verbose label for.
          collabels: [
            'plain_column',
            'revenue__contribution',
            '{"label": "Custom Metric"}',
            '{"label": "Custom Metric"}__contribution',
          ],
          coltypes: [1, 1, 1, 1],
          rowcount: 1,
          sql_rowcount: 1,
        },
      ],
    },
  );

  const props = createDataTablesPaneProps(111);
  render(<DataTablesPane {...props} />, { useRedux: true });
  await userEvent.click(screen.getByText('Results'));

  expect(await screen.findByText('plain_column')).toBeVisible();
  expect(screen.getByText('revenue (contribution)')).toBeVisible();
  expect(screen.getByText('Custom Metric')).toBeVisible();
  expect(screen.getByText('Custom Metric (contribution)')).toBeVisible();

  fetchMock.clearHistory().removeRoutes();
});

const verboseMapDatasource = {
  verbose_map: {
    state: 'State Name',
    sum__num: 'Total Births',
  },
};

test('Results pane shows dataset labels when reusing the chart response', async () => {
  const props = createDataTablesPaneProps(112);
  render(
    <DataTablesPane
      {...props}
      datasource={{ ...props.datasource, ...verboseMapDatasource }}
      queriesResponse={[
        {
          colnames: ['state', 'sum__num'],
          coltypes: [1, 0],
          data: [{ state: 'CA', sum__num: 100 }],
          rowcount: 1,
        },
      ]}
    />,
    { useRedux: true },
  );
  await userEvent.click(screen.getByText('Results'));

  expect(await screen.findByText('State Name')).toBeVisible();
  expect(screen.getByText('Total Births')).toBeVisible();
  expect(screen.queryByText('sum__num')).not.toBeInTheDocument();
});

test('Results pane keeps dataset labels on a cache hit', async () => {
  const endpoint =
    'glob:*/api/v1/chart/data?form_data=%7B%22slice_id%22%3A113%7D';
  fetchMock.post(endpoint, {
    result: [
      {
        colnames: ['state', 'sum__num'],
        coltypes: [1, 0],
        data: [{ state: 'CA', sum__num: 100 }],
        rowcount: 1,
        sql_rowcount: 1,
      },
    ],
  });

  const props = createDataTablesPaneProps(113);
  render(
    <DataTablesPane
      {...props}
      datasource={{ ...props.datasource, ...verboseMapDatasource }}
    />,
    { useRedux: true },
  );
  await userEvent.click(screen.getByText('Results'));
  expect(await screen.findByText('Total Births')).toBeVisible();

  // Collapsing and reopening the panel re-runs the results request, which is
  // served from the pane's cache rather than the API.
  await userEvent.click(screen.getByLabelText('Collapse data panel'));
  await userEvent.click(screen.getByLabelText('Expand data panel'));

  expect(await screen.findByText('Total Births')).toBeVisible();
  expect(screen.getByText('State Name')).toBeVisible();
  expect(fetchMock.callHistory.calls(endpoint)).toHaveLength(1);

  fetchMock.clearHistory().removeRoutes();
});

test('Results pane copies the dataset labels as headers', async () => {
  // @ts-expect-error
  global.featureFlags = { [FeatureFlag.GranularExportControls]: true };
  const copyToClipboardSpy = jest.spyOn(copyUtils, 'default');
  const props = createDataTablesPaneProps(114);
  render(
    <DataTablesPane
      {...props}
      datasource={{ ...props.datasource, ...verboseMapDatasource }}
      queriesResponse={[
        {
          colnames: ['state', 'sum__num', 'year'],
          coltypes: [1, 0, 0],
          data: [{ state: 'CA', sum__num: 100, year: 2020 }],
          rowcount: 1,
        },
      ]}
    />,
    {
      useRedux: true,
      initialState: {
        user: { roles: { gamma: [['can_copy_clipboard', 'Superset']] } },
      },
    },
  );
  await userEvent.click(screen.getByText('Results'));
  expect(await screen.findByText('Total Births')).toBeVisible();

  await userEvent.click(screen.getByLabelText('Copy'));
  expect(copyToClipboardSpy).toHaveBeenCalledTimes(1);
  const value = await copyToClipboardSpy.mock.calls[0][0]();
  // Columns without a label keep their raw name.
  expect(value).toBe('State Name\tTotal Births\tyear\nCA\t100\t2020\n');

  copyToClipboardSpy.mockRestore();
  // @ts-expect-error
  global.featureFlags = {};
});
