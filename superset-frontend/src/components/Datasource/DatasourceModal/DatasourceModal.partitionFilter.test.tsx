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
import { act } from 'react';
import {
  createStore,
  render,
  screen,
  selectOption,
  userEvent,
  waitFor,
  within,
} from 'spec/helpers/testing-library';
import reducerIndex from 'spec/helpers/reducerIndex';
import mockDatasource from 'spec/fixtures/mockDatasource';
import { FeatureFlag, isFeatureEnabled } from '@superset-ui/core';
import type { ToastMeta } from 'src/components/MessageToasts/types';
import DatasourceModal from '.';
import { setupDatasourceEditorMocks } from '../components/DatasourceEditor/tests/DatasourceEditor.test.utils';

jest.mock('@superset-ui/core', () => ({
  ...jest.requireActual('@superset-ui/core'),
  isFeatureEnabled: jest.fn(),
}));

const SAVE_ENDPOINT = 'glob:*/api/v1/dataset/7?override_columns=*';
const READ_ENDPOINT = 'glob:*/api/v1/dataset/7';
const PREVIEW_ENDPOINT = 'glob:*/api/v1/dataset/7/partition_mapping/preview/';

const EPOCH_DAY =
  'CAST(floor(unix_timestamp(CAST(:value AS TIMESTAMP)) / 86400) * 86400 AS BIGINT)';

type Column = {
  column_name: string;
  partition_value_transform?: string | null;
  partition_transform_is_monotonic?: boolean;
};

/**
 * `ds` is the default datetime column, `num` the partition column, and the
 * filter follows `ds` with "Epoch seconds · day"; `ingest_time` is a second
 * date column to move the default to.
 */
const partitionedDatasource = () => {
  const datasource = JSON.parse(JSON.stringify(mockDatasource['7__table']));
  datasource.supports_partition_filter_mapping = true;
  datasource.engine_name = 'Apache Hive';
  datasource.partition_value_transform_presets = [
    {
      key: 'epoch_seconds_day',
      label: 'Epoch seconds · day',
      expression: EPOCH_DAY,
      monotonic: true,
      temporal_only: true,
    },
    {
      key: 'same_value',
      label: 'Same value',
      expression: ':value',
      monotonic: true,
      temporal_only: false,
    },
  ];
  datasource.main_dttm_col = 'ds';
  datasource.partition_column = 'num';
  datasource.partition_mapped_column = null;
  datasource.columns.push({
    id: 99,
    column_name: 'ingest_time',
    type: 'DATETIME',
    is_dttm: true,
    filterable: true,
    groupby: true,
    is_active: true,
    expression: '',
  });
  datasource.columns.forEach((column: Column) => {
    if (column.column_name === 'ds') {
      Object.assign(column, {
        partition_value_transform: EPOCH_DAY,
        partition_transform_is_monotonic: true,
      });
    }
  });
  return datasource;
};

const renderModal = async () => {
  const store = createStore(
    { common: { currencies: ['USD', 'GBP', 'EUR'] } },
    reducerIndex,
  );
  render(
    <DatasourceModal
      datasource={partitionedDatasource()}
      etag='W/"1"'
      show
      onHide={jest.fn()}
      onDatasourceSave={jest.fn()}
    />,
    { store, useRouter: true },
  );
  await userEvent.click(await screen.findByTestId('collection-tab-Columns'));
  await screen.findByTestId('partition-filter');
  const toast = (text: string) =>
    (
      store.getState() as unknown as { messageToasts: ToastMeta[] }
    ).messageToasts.find(candidate => candidate.text === text);
  return { toast };
};

const save = async () => {
  await userEvent.click(screen.getByTestId('datasource-modal-save'));
  await userEvent.click(await screen.findByRole('button', { name: 'Confirm' }));
};

const putBody = () =>
  JSON.parse(
    fetchMock.callHistory.lastCall(SAVE_ENDPOINT)?.options.body as string,
  );

beforeEach(() => {
  setupDatasourceEditorMocks();
  fetchMock.get(READ_ENDPOINT, { result: partitionedDatasource() });
  fetchMock.post(PREVIEW_ENDPOINT, {
    result: { valid: true, sample_input: 'ds', emitted_predicate: 'num' },
  });
  jest
    .mocked(isFeatureEnabled)
    .mockImplementation(flag => flag === FeatureFlag.PartitionFilterMapping);
});

afterEach(() => {
  fetchMock.clearHistory().removeRoutes();
  jest.mocked(isFeatureEnabled).mockReset();
});

test('Remove, a new default datetime column, then Undo saves the conversion on the column now mapped', async () => {
  fetchMock.put(SAVE_ENDPOINT, {});
  const { toast } = await renderModal();

  await userEvent.click(screen.getByTestId('partition-filter-remove'));
  await selectOption('ingest_time', 'Default datetime column');
  const removed = toast('Partition filter removed.');
  act(() => removed!.action!.onClick());

  // The card shows what will be saved: following the new default.
  const card = await screen.findByTestId('partition-filter');
  await waitFor(() =>
    expect(within(card).getByText('Epoch seconds · day')).toBeInTheDocument(),
  );
  expect(within(card).getByText('ingest_time')).toBeInTheDocument();

  await save();

  await waitFor(() =>
    expect(fetchMock.callHistory.lastCall(SAVE_ENDPOINT)).toBeDefined(),
  );
  const body = putBody();
  expect(body).toMatchObject({
    main_dttm_col: 'ingest_time',
    partition_column: 'num',
    partition_mapped_column: null,
  });
  const held = body.columns
    .filter((column: Column) => column.partition_value_transform)
    .map((column: Column) => [
      column.column_name,
      column.partition_value_transform,
      column.partition_transform_is_monotonic,
    ]);
  expect(held).toEqual([['ingest_time', EPOCH_DAY, true]]);
});

test('a partition field the server refuses is shown at the field, not in a dialog', async () => {
  fetchMock.put(SAVE_ENDPOINT, {
    status: 422,
    body: {
      message: {
        partition_value_transform: ['The value transform calls NOW.'],
      },
    },
  });
  await renderModal();

  await save();

  const card = await screen.findByTestId('partition-filter');
  expect(
    await within(card).findByText('The value transform calls NOW.'),
  ).toBeInTheDocument();
  expect(screen.queryByText('Error saving dataset')).not.toBeInTheDocument();
  expect(
    screen.queryByRole('button', { name: 'Confirm' }),
  ).not.toBeInTheDocument();
});
