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
import { ComponentType } from 'react';
import '@testing-library/jest-dom';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Dataset } from '@superset-ui/chart-controls';
import {
  datasetMetadataCache,
  fetchDatasetMetadata,
} from '../../src/MixedTimeseries/multiDataset/datasetMetadata';

jest.mock('../../src/MixedTimeseries/multiDataset/datasetMetadata', () => {
  const actual = jest.requireActual(
    '../../src/MixedTimeseries/multiDataset/datasetMetadata',
  );
  return {
    ...actual,
    fetchDatasetMetadata: jest.fn(),
  };
});

jest.mock('@superset-ui/core/components', () => ({
  AsyncSelect: ({
    value,
    onChange,
    allowClear,
    placeholder,
    ariaLabel,
  }: {
    value?: { value: string; label?: unknown };
    onChange: (value: { value: string; label: string } | undefined) => void;
    allowClear?: boolean;
    placeholder?: string;
    ariaLabel?: string;
  }) => (
    <div>
      <button type="button" aria-label={ariaLabel || 'Dataset for Query B'}>
        {typeof value?.label === 'string'
          ? value.label
          : value?.value || placeholder || 'Select'}
      </button>
      {allowClear && value ? (
        <button
          type="button"
          aria-label="clear"
          onClick={() => onChange(undefined)}
        >
          clear
        </button>
      ) : null}
      <button
        type="button"
        aria-label="pick-dataset"
        onClick={() =>
          onChange({ value: '99__table', label: 'picked (public)' })
        }
      >
        pick
      </button>
    </div>
  ),
  Loading: () => <div role="status">loading</div>,
}));

// Import after mocks so controlPanel picks up the stubbed AsyncSelect/Loading.
const controlPanel =
  // eslint-disable-next-line @typescript-eslint/no-require-imports
  require('../../src/MixedTimeseries/controlPanel').default;

const getControl = (controlName: string) => {
  for (const section of controlPanel.controlPanelSections) {
    if (section && section.controlSetRows) {
      for (const row of section.controlSetRows) {
        for (const control of row) {
          if (
            typeof control === 'object' &&
            control !== null &&
            'name' in control &&
            control.name === controlName
          ) {
            return control;
          }
        }
      }
    }
  }
  return null;
};

const SecondaryDatasourceControl = (
  getControl('datasource_b') as unknown as {
    config: { type: ComponentType<Record<string, unknown>> };
  }
).config.type;

const SecondaryDatasetLoadingControl = (
  getControl('secondary_dataset_loading') as unknown as {
    config: { type: ComponentType };
  }
).config.type;

const mockedFetch = fetchDatasetMetadata as jest.MockedFunction<
  typeof fetchDatasetMetadata
>;

const datasetB = {
  type: 'table',
  table_name: 'orders',
  columns: [
    { column_name: 'order_date', is_dttm: true, type_generic: 2 },
    { column_name: 'region', is_dttm: false, type_generic: 1 },
  ],
} as unknown as Dataset;

const primaryDataset = {
  type: 'table',
  table_name: 'birth_names',
  columns: [{ column_name: 'ds', is_dttm: true, type_generic: 2 }],
} as unknown as Dataset;

beforeEach(() => {
  datasetMetadataCache.clear();
  mockedFetch.mockReset();
});

test('secondary dataset loading control renders a status indicator', () => {
  render(<SecondaryDatasetLoadingControl />);
  expect(screen.getByRole('status')).toHaveTextContent('loading');
});

test('SecondaryDatasourceControl loads Dataset B and keeps a valid x_axis_b', async () => {
  datasetMetadataCache.set('42__table', datasetB);
  mockedFetch.mockResolvedValue(datasetB);
  const setControlValue = jest.fn();

  render(
    <SecondaryDatasourceControl
      name="datasource_b"
      value="42__table"
      currentXAxisB="order_date"
      sharedXAxis="ds"
      primaryDataset={primaryDataset}
      onChange={jest.fn()}
      actions={{ setControlValue }}
    />,
  );

  await waitFor(() => {
    expect(mockedFetch).toHaveBeenCalledWith('42__table');
  });
  await waitFor(() => {
    expect(setControlValue).toHaveBeenCalledWith(
      'datasource_b',
      '42__table',
      undefined,
      { programmatic: true },
    );
  });
  expect(setControlValue).not.toHaveBeenCalledWith(
    'x_axis_b',
    expect.anything(),
    expect.anything(),
    expect.anything(),
  );
  expect(
    screen.getByRole('button', { name: 'Dataset for Query B' }),
  ).toHaveTextContent('orders');
});

test('SecondaryDatasourceControl suggests a compatible x_axis_b when the saved one is invalid', async () => {
  mockedFetch.mockResolvedValue(datasetB);
  const setControlValue = jest.fn();

  render(
    <SecondaryDatasourceControl
      name="datasource_b"
      value="42__table"
      currentXAxisB="missing_col"
      sharedXAxis="ds"
      primaryDataset={primaryDataset}
      onChange={jest.fn()}
      actions={{ setControlValue }}
    />,
  );

  await waitFor(() => {
    expect(setControlValue).toHaveBeenCalledWith(
      'x_axis_b',
      'order_date',
      undefined,
      { programmatic: true },
    );
  });
});

test('SecondaryDatasourceControl clears and picks a dataset', async () => {
  datasetMetadataCache.set('42__table', datasetB);
  mockedFetch.mockResolvedValue(datasetB);
  const onChange = jest.fn();
  const user = userEvent.setup();

  render(
    <SecondaryDatasourceControl
      name="datasource_b"
      value="42__table"
      onChange={onChange}
      actions={{}}
    />,
  );

  await user.click(screen.getByRole('button', { name: 'clear' }));
  expect(onChange).toHaveBeenCalledWith(null);

  await user.click(screen.getByRole('button', { name: 'pick-dataset' }));
  expect(onChange).toHaveBeenCalledWith('99__table');
});

test('SecondaryDatasourceControl ignores a stale fetch after unmount', async () => {
  let resolveFetch: (dataset: Dataset) => void = () => undefined;
  mockedFetch.mockReturnValue(
    new Promise(resolve => {
      resolveFetch = resolve;
    }),
  );
  const setControlValue = jest.fn();

  const { unmount } = render(
    <SecondaryDatasourceControl
      name="datasource_b"
      value="42__table"
      currentXAxisB="order_date"
      sharedXAxis="ds"
      primaryDataset={primaryDataset}
      onChange={jest.fn()}
      actions={{ setControlValue }}
    />,
  );

  unmount();
  resolveFetch(datasetB);
  await waitFor(() => {
    expect(mockedFetch).toHaveBeenCalled();
  });
  expect(setControlValue).not.toHaveBeenCalled();
});

test('SecondaryDatasourceControl clears the loaded uid when metadata fetch fails', async () => {
  mockedFetch.mockRejectedValue(new Error('boom'));

  render(
    <SecondaryDatasourceControl
      name="datasource_b"
      value="42__table"
      onChange={jest.fn()}
      actions={{ setControlValue: jest.fn() }}
    />,
  );

  await waitFor(() => {
    expect(mockedFetch).toHaveBeenCalledWith('42__table');
  });
  expect(
    screen.getByRole('button', { name: 'Dataset for Query B' }),
  ).toHaveTextContent('42__table');
});
