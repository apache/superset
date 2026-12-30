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
import { waitFor, render, fireEvent } from 'spec/helpers/testing-library';
import createMockStore from 'redux-mock-store';
import fetchMock from 'fetch-mock';
import thunk from 'redux-thunk';
import mockDatasource from 'spec/fixtures/mockDatasource';
import ChangeDatasourceModal from '.';

const mockStore = createMockStore([thunk]);
const store = mockStore({});

const mockedProps = {
  addSuccessToast: jest.fn(),
  addDangerToast: () => {},
  onDatasourceSave: jest.fn(),
  onChange: () => {},
  onHide: () => {},
  show: true,
};

const datasource = mockDatasource['7__table'];
const datasourceData = {
  id: datasource.id,
  type: datasource.type,
  uid: datasource.id,
};

const DATASOURCES_ENDPOINT =
  'glob:*/api/v1/dataset/?q=(order_column:changed_on_delta_humanized,order_direction:desc,page:0,page_size:25)';
const DATASOURCE_ENDPOINT = `glob:*/api/v1/dataset/${datasourceData.id}`;
const DATASOURCE_PAYLOAD = {
  result: { id: datasourceData.id, capabilities: { operations: [] } },
};

const INFO_ENDPOINT = 'glob:*/api/v1/dataset/_info?*';

fetchMock.get(DATASOURCES_ENDPOINT, { result: [mockDatasource['7__table']] });
fetchMock.get(DATASOURCE_ENDPOINT, DATASOURCE_PAYLOAD);
fetchMock.get(INFO_ENDPOINT, {});

afterEach(() => {
  fetchMock.clearHistory();
});

const setup = (props = mockedProps) =>
  render(<ChangeDatasourceModal {...props} />, {
    useRedux: true,
    store,
  });

test('renders', () => {
  const { getByTestId } = setup();
  expect(getByTestId('Swap dataset-modal')).toBeInTheDocument();
});

test('fetches datasources', async () => {
  setup();
  await waitFor(() =>
    expect(fetchMock.callHistory.calls(INFO_ENDPOINT)).toHaveLength(1),
  );
});

test('renders confirmation message', async () => {
  const { findByTestId, getByRole } = setup();
  const confirmLink = await findByTestId('datasource-link');
  fireEvent.click(confirmLink);
  expect(getByRole('button', { name: 'Proceed' })).toBeInTheDocument();
});

test('changes the datasource', async () => {
  const { findByTestId, getByRole } = setup();
  const confirmLink = await findByTestId('datasource-link');
  fireEvent.click(confirmLink);
  const proceedButton = getByRole('button', { name: 'Proceed' });
  fireEvent.click(proceedButton);
  await waitFor(() =>
    expect(mockedProps.onDatasourceSave).toHaveBeenCalledWith({
      id: datasourceData.id,
      type: 'table',
      capabilities: { operations: [] },
    }),
  );
});

test('does not show success toast or close modal when datasource request fails', async () => {
  const props = {
    ...mockedProps,
    addDangerToast: jest.fn(),
    addSuccessToast: jest.fn(),
    onHide: jest.fn(),
  };
  (fetchMock.removeRoutes as any)(DATASOURCE_ENDPOINT);
  (fetchMock.removeRoutes as any)(DATASOURCES_ENDPOINT);
  (fetchMock.removeRoutes as any)(INFO_ENDPOINT);
  fetchMock.get(DATASOURCES_ENDPOINT, { result: [mockDatasource['7__table']] });
  fetchMock.get(INFO_ENDPOINT, {});
  fetchMock.get(DATASOURCE_ENDPOINT, 500);

  const { findByTestId, getByRole } = setup(props);
  const confirmLink = await findByTestId('datasource-link');
  fireEvent.click(confirmLink);
  fireEvent.click(getByRole('button', { name: 'Proceed' }));

  await waitFor(() => {
    expect(fetchMock.callHistory.calls(/api\/v1\/dataset\/7/)).toHaveLength(1);
  });
  expect(props.addSuccessToast).not.toHaveBeenCalled();
  expect(props.onHide).not.toHaveBeenCalled();

  (fetchMock.removeRoutes as any)(DATASOURCE_ENDPOINT);
  (fetchMock.removeRoutes as any)(DATASOURCES_ENDPOINT);
  (fetchMock.removeRoutes as any)(INFO_ENDPOINT);
  fetchMock.get(DATASOURCES_ENDPOINT, { result: [mockDatasource['7__table']] });
  fetchMock.get(INFO_ENDPOINT, {});
  fetchMock.get(DATASOURCE_ENDPOINT, DATASOURCE_PAYLOAD);
});
