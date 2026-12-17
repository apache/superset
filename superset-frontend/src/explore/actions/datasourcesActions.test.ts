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
import { DatasourceType, getClientErrorObject } from '@superset-ui/core';
import fetchMock from 'fetch-mock';
import {
  setDatasource,
  changeDatasource,
  saveDataset,
} from 'src/explore/actions/datasourcesActions';
import datasourcesReducer from '../reducers/datasourcesReducer';
import { updateFormDataByDatasource } from './exploreActions';

jest.mock('@superset-ui/core', () => ({
  ...jest.requireActual('@superset-ui/core'),
  getClientErrorObject: jest.fn(),
}));

const mockedGetClientErrorObject = getClientErrorObject as jest.Mock;

const CURRENT_DATASOURCE = {
  id: 1,
  uid: '1__table',
  type: DatasourceType.Table,
  columns: [],
  metrics: [],
  column_formats: {},
  verbose_map: {},
  main_dttm_col: '__timestamp',
  // eg. ['["ds", true]', 'ds [asc]']
  datasource_name: 'test datasource',
  description: null,
};

const NEW_DATASOURCE = {
  id: 2,
  type: DatasourceType.Table,
  columns: [],
  metrics: [],
  column_formats: {},
  verbose_map: {},
  main_dttm_col: '__timestamp',
  // eg. ['["ds", true]', 'ds [asc]']
  datasource_name: 'test datasource',
  description: null,
};

const SAVE_DATASET_POST_ARGS = {
  schema: 'foo',
  sql: 'select * from bar',
  database: { id: 1 },
  templateParams: undefined,
  datasourceName: 'new dataset',
  columns: [],
};

const defaultDatasourcesReducerState = {
  [CURRENT_DATASOURCE.uid]: CURRENT_DATASOURCE,
};

const saveDatasetEndpoint = `glob:*/api/v1/dataset/`;

test('sets new datasource', () => {
  const newState = datasourcesReducer(
    defaultDatasourcesReducerState,
    setDatasource(NEW_DATASOURCE),
  );
  expect(newState).toEqual({
    ...defaultDatasourcesReducerState,
    '2__table': NEW_DATASOURCE,
  });
});

test('change datasource action', () => {
  const dispatch = jest.fn();
  const getState = jest.fn(() => ({
    explore: {
      datasource: CURRENT_DATASOURCE,
    },
  }));
  // NEW_DATASOURCE has no metrics with currency, so currency_formats is {}
  const expectedDatasource = { ...NEW_DATASOURCE, currency_formats: {} };
  // ignore getState type check - we dont need explore.datasource field for this test
  // @ts-expect-error
  changeDatasource(NEW_DATASOURCE)(dispatch, getState);
  expect(dispatch).toHaveBeenCalledTimes(2);
  expect(dispatch).toHaveBeenNthCalledWith(
    1,
    setDatasource(expectedDatasource),
  );
  expect(dispatch).toHaveBeenNthCalledWith(
    2,
    updateFormDataByDatasource(CURRENT_DATASOURCE, expectedDatasource),
  );
});

test.each([
  ['keeps', 'the same source', { ...CURRENT_DATASOURCE }, { operations: [] }],
  ['drops', 'a different source', NEW_DATASOURCE, undefined],
])(
  'changeDatasource %s declared operations when reloading %s without them',
  (_verb, _label, reloaded, expected) => {
    const dispatch = jest.fn();
    const getState = jest.fn(() => ({
      explore: {
        datasource: { ...CURRENT_DATASOURCE, capabilities: { operations: [] } },
      },
    }));
    // @ts-expect-error
    changeDatasource(reloaded)(dispatch, getState);
    expect(dispatch.mock.calls[0][0].datasource.capabilities).toEqual(expected);
  },
);

test('changeDatasource prefers operations sent with the new payload', () => {
  const dispatch = jest.fn();
  const getState = jest.fn(() => ({
    explore: {
      datasource: { ...CURRENT_DATASOURCE, capabilities: { operations: [] } },
    },
  }));
  const reloaded = {
    ...CURRENT_DATASOURCE,
    capabilities: { operations: ['ADHOC_METRICS'] },
  };
  // @ts-expect-error
  changeDatasource(reloaded)(dispatch, getState);
  expect(dispatch.mock.calls[0][0].datasource.capabilities).toEqual({
    operations: ['ADHOC_METRICS'],
  });
});

test('changeDatasource computes currency_formats from metric currencies', () => {
  const dispatch = jest.fn();
  const getState = jest.fn(() => ({
    explore: { datasource: CURRENT_DATASOURCE },
  }));
  const datasourceWithCurrencyMetric = {
    ...NEW_DATASOURCE,
    metrics: [
      {
        uuid: 'uuid-revenue',
        metric_name: 'revenue',
        expression: 'SUM(revenue)',
        currency: { symbol: 'EUR', symbolPosition: 'prefix' },
      },
      {
        uuid: 'uuid-cost',
        metric_name: 'cost',
        expression: 'SUM(cost)',
        currency: null,
      },
    ],
  };
  const expectedDatasource = {
    ...datasourceWithCurrencyMetric,
    currency_formats: {
      revenue: { symbol: 'EUR', symbolPosition: 'prefix' },
    },
  };
  // @ts-expect-error
  changeDatasource(datasourceWithCurrencyMetric)(dispatch, getState);
  expect(dispatch).toHaveBeenNthCalledWith(
    1,
    setDatasource(expectedDatasource),
  );
  expect(dispatch).toHaveBeenNthCalledWith(
    2,
    updateFormDataByDatasource(CURRENT_DATASOURCE, expectedDatasource),
  );
});

test('saveDataset handles success', async () => {
  const datasource = { id: 1 };
  const saveDatasetResponse = {
    data: datasource,
  };
  fetchMock.clearHistory().removeRoutes();
  fetchMock.post(saveDatasetEndpoint, saveDatasetResponse);
  const dispatch = jest.fn();
  const getState = jest.fn(() => ({ explore: { datasource } }));
  const dataset = await saveDataset(SAVE_DATASET_POST_ARGS)(dispatch);

  expect(fetchMock.callHistory.calls(saveDatasetEndpoint)).toHaveLength(1);
  expect(dispatch.mock.calls.length).toBe(1);
  const [[thunk]] = dispatch.mock.calls;
  thunk(dispatch, getState);
  expect(dispatch.mock.calls[1][0].type).toEqual('SET_DATASOURCE');

  expect(dataset).toEqual(datasource);
});

test('updateSlice with add to existing dashboard handles failure', async () => {
  fetchMock.clearHistory().removeRoutes();
  const sampleError = new Error('sampleError');
  mockedGetClientErrorObject.mockImplementation(() =>
    Promise.resolve(sampleError),
  );
  fetchMock.post(saveDatasetEndpoint, { throws: sampleError });
  const dispatch = jest.fn();

  let caughtError;
  try {
    await saveDataset(SAVE_DATASET_POST_ARGS)(dispatch);
  } catch (error) {
    caughtError = error;
  }

  expect(caughtError).toEqual(sampleError);
  expect(fetchMock.callHistory.calls(saveDatasetEndpoint)).toHaveLength(4);
  expect(mockedGetClientErrorObject).toHaveBeenCalledWith(sampleError);
});
