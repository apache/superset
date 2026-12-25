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
import {
  createStore,
  render,
  screen,
  userEvent,
  waitFor,
} from 'spec/helpers/testing-library';
import reducerIndex from 'spec/helpers/reducerIndex';
import { addTranslation } from '@apache-superset/core/translation';
import { ToastMeta, ToastType } from 'src/components/MessageToasts/types';
import AllEntities from '.';

// The real modal only calls refreshData after a save; expose it as a button.
jest.mock('src/features/tags/TagModal', () => ({
  __esModule: true,
  default: ({ refreshData }: { refreshData: () => void }) => (
    <button type="button" onClick={refreshData}>
      refresh
    </button>
  ),
}));

const tagRoute = 'glob:*/api/v1/tag/1';
const objectsRoute = 'glob:*/api/v1/tag/get_objects/*';

const renderPage = () => {
  const store = createStore({}, reducerIndex);
  render(<AllEntities />, { store, useQueryParams: true, useRouter: true });
  return () =>
    (store.getState() as unknown as { messageToasts: ToastMeta[] })
      .messageToasts;
};

beforeEach(() => {
  window.history.pushState({}, '', '/superset/all_entities/?id=1');
});

afterEach(() => {
  fetchMock.clearHistory().removeRoutes();
  window.history.pushState({}, '', '/');
});

test('shows a translated toast when the tagged objects fail to load', async () => {
  addTranslation('Error Fetching Tagged Objects', [
    'Erreur lors de la récupération des objets étiquetés',
  ]);
  fetchMock.get(tagRoute, { result: { id: 1, name: 'Sales' } });
  fetchMock.get(objectsRoute, 500);
  const getToasts = renderPage();

  await waitFor(() =>
    expect(getToasts()).toEqual([
      expect.objectContaining({
        toastType: ToastType.Danger,
        text: 'Erreur lors de la récupération des objets étiquetés',
      }),
    ]),
  );
});

test('shows a translated toast when refreshing without a loaded tag', async () => {
  addTranslation('Error tag object is not referenced!', [
    'Étiquette non référencée',
  ]);
  fetchMock.get(tagRoute, 500);
  const getToasts = renderPage();

  await userEvent.click(await screen.findByRole('button', { name: 'refresh' }));

  await waitFor(() =>
    expect(getToasts().map(toast => toast.text)).toContain(
      'Étiquette non référencée',
    ),
  );
  expect(fetchMock.callHistory.calls(objectsRoute)).toHaveLength(0);
});
