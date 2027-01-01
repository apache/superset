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
import thunk from 'redux-thunk';
import createMockStore from 'redux-mock-store';
import fetchMock from 'fetch-mock';
import {
  render,
  screen,
  fireEvent,
  waitFor,
  within,
} from 'spec/helpers/testing-library';
import { MemoryRouter, Route } from 'react-router-dom';
import { QueryParamProvider } from 'use-query-params';
import { ReactRouter5Adapter } from 'use-query-params/adapters/react-router-5';

import React from 'react';
import AnnotationLayersListComponent from 'src/pages/AnnotationLayerList';
import { RoutePaths } from 'src/views/routePaths';

// Cast to accept partial mock props in tests
const AnnotationLayersList =
  AnnotationLayersListComponent as unknown as React.FC<Record<string, any>>;

const mockStore = createMockStore([thunk]);
const store = mockStore({});

const layersInfoEndpoint = 'glob:*/api/v1/annotation_layer/_info*';
const layersEndpoint = 'glob:*/api/v1/annotation_layer/?*';
const layerEndpoint = 'glob:*/api/v1/annotation_layer/*';
const layersRelatedEndpoint = 'glob:*/api/v1/annotation_layer/related/*';

const mocklayers = Array.from({ length: 3 }, (_, i) => ({
  changed_on_delta_humanized: `${i} day(s) ago`,
  created_by: {
    first_name: `user`,
    last_name: `${i}`,
  },
  created_on: new Date().toISOString,
  changed_on: new Date().toISOString,
  id: i,
  name: `layer ${i}`,
  desc: 'layer description',
}));

const mockUser = {
  userId: 1,
};

fetchMock.get(layersInfoEndpoint, {
  permissions: ['can_write'],
});
fetchMock.get(layersEndpoint, {
  result: mocklayers,
  layers_count: 3,
});

fetchMock.delete(layerEndpoint, {});
fetchMock.delete(layersEndpoint, {});

fetchMock.get(layersRelatedEndpoint, {
  created_by: {
    count: 0,
    result: [],
  },
});

const renderAnnotationLayersList = (props = {}) =>
  render(
    <MemoryRouter>
      <QueryParamProvider adapter={ReactRouter5Adapter}>
        <AnnotationLayersList user={mockUser} {...props} />
        <Route
          path={RoutePaths.ANNOTATION_LIST}
          render={({ location }) => <output>{location.pathname}</output>}
        />
      </QueryParamProvider>
    </MemoryRouter>,
    {
      useRedux: true,
      store,
    },
  );

beforeEach(() => {
  fetchMock.clearHistory();
});

test('renders', async () => {
  renderAnnotationLayersList();
  expect(await screen.findByText('Annotation layers')).toBeInTheDocument();
});

test('renders a SubMenu', async () => {
  renderAnnotationLayersList();
  expect(await screen.findByRole('navigation')).toBeInTheDocument();
});

test('renders a ListView', async () => {
  renderAnnotationLayersList();
  expect(
    await screen.findByTestId('annotation-layers-list-view'),
  ).toBeInTheDocument();
});

test('renders a modal', async () => {
  renderAnnotationLayersList();
  const addButton = await screen.findByRole('button', {
    name: /annotation layer$/i,
  });
  fireEvent.click(addButton);
  expect(await screen.findByRole('dialog')).toBeInTheDocument();
});

test('sends only editable fields when saving the same layer twice', async () => {
  const [, { id, name }] = mocklayers;
  const descr = 'Layer description';
  const endpoint = `/api/v1/annotation_layer/${id}`;
  let savedFields = { name, descr };
  const routeNames = ['saved-layer-get', 'saved-layer-put'];
  fetchMock.get(endpoint, () => ({ result: { id, ...savedFields } }), {
    name: routeNames[0],
  });
  fetchMock.put(
    endpoint,
    ({ options }) => {
      savedFields = JSON.parse(options.body as string) as typeof savedFields;
      return { id, result: { ...savedFields, layer: id } };
    },
    { name: routeNames[1] },
  );
  try {
    renderAnnotationLayersList();

    let currentName = name;
    for (const updatedName of ['First edit', 'Second edit']) {
      const row = await screen.findByRole('row', { name: /layer 1/ });
      fireEvent.click(within(row).getByTestId('edit-action'));
      const modal = within(await screen.findByRole('dialog'));
      const nameInput = await modal.findByDisplayValue(currentName);
      fireEvent.change(nameInput, { target: { value: updatedName } });
      fireEvent.click(modal.getByRole('button', { name: 'Save' }));
      await waitFor(() =>
        expect(screen.queryByRole('dialog')).not.toBeInTheDocument(),
      );
      currentName = updatedName;
    }

    const updates = fetchMock.callHistory.calls(endpoint, { method: 'PUT' });
    const bodies = updates.map(({ options }) =>
      JSON.parse(options.body as string),
    );
    expect(bodies).toEqual([
      { name: 'First edit', descr },
      { name: 'Second edit', descr },
    ]);
  } finally {
    fetchMock.removeRoutes({ names: routeNames });
  }
});

test.each(['Add', 'Save'])(
  'disables %s for a whitespace-only annotation layer name',
  async action => {
    const [, layer] = mocklayers;
    renderAnnotationLayersList();

    if (action === 'Save') {
      fetchMock.get(`/api/v1/annotation_layer/${layer.id}`, { result: layer });
      const row = await screen.findByRole('row', { name: /layer 1/ });
      fireEvent.click(within(row).getByTestId('edit-action'));
    } else {
      const addButton = await screen.findByRole('button', {
        name: /annotation layer$/i,
      });
      fireEvent.click(addButton);
    }

    const modal = within(await screen.findByRole('dialog'));
    const name =
      action === 'Save'
        ? await modal.findByDisplayValue(layer.name)
        : modal.getAllByRole('textbox')[0];
    const submit = modal.getByRole('button', { name: action });

    fireEvent.change(name, { target: { value: '  Layer name  ' } });
    expect(submit).toBeEnabled();
    fireEvent.change(name, { target: { value: '   ' } });
    expect(submit).toBeDisabled();
    fireEvent.change(name, { target: { value: '\u00A0\uFEFF' } });
    expect(submit).toBeDisabled();
  },
);

test('logs no hook order warning when a row is hovered', async () => {
  const consoleError = jest.spyOn(console, 'error').mockImplementation();
  try {
    renderAnnotationLayersList();
    const row = await screen.findByRole('row', { name: /layer 1/ });
    // Hovering re-renders the row's cells without calling the columns' Cell
    // again, which changes the order of hooks if a Cell uses one.
    fireEvent.mouseEnter(within(row).getAllByRole('cell')[0]);

    expect(within(row).getByRole('link', { name: 'layer 1' })).toHaveAttribute(
      'href',
      '/annotationlayer/1/annotation',
    );
    expect(
      consoleError.mock.calls.filter(([message]) =>
        String(message).includes('order of Hooks'),
      ),
    ).toEqual([]);
  } finally {
    consoleError.mockRestore();
  }
});

test('fetches layers', async () => {
  renderAnnotationLayersList();
  await waitFor(() => {
    const calls = fetchMock.callHistory.calls(/annotation_layer\/\?q/);
    expect(calls).toHaveLength(1);
    expect(calls[0].url).toContain(
      'order_column:name,order_direction:desc,page:0,page_size:25',
    );
  });
});

test('renders Filters', async () => {
  renderAnnotationLayersList();
  await screen.findByTestId('annotation-layers-list-view');
  expect(screen.getByPlaceholderText(/type a value/i)).toBeInTheDocument();
});

test('searches', async () => {
  renderAnnotationLayersList();

  // Wait for list to load
  await screen.findByTestId('annotation-layers-list-view');

  const searchInput = screen.getByPlaceholderText(/type a value/i);
  fireEvent.change(searchInput, { target: { value: 'foo' } });
  fireEvent.keyDown(searchInput, { key: 'Enter', keyCode: 13 });

  await waitFor(() => {
    const calls = fetchMock.callHistory.calls(/annotation_layer\/\?q/);
    const searchCall = calls.find(call =>
      call.url.includes('filters:!((col:name,opr:ct,value:foo))'),
    );
    expect(searchCall).toBeTruthy();
  });
});

test('deletes', async () => {
  renderAnnotationLayersList();

  // Wait for list to load
  await screen.findByTestId('annotation-layers-list-view');

  const deleteButtons = await screen.findAllByTestId('delete-action');
  fireEvent.click(deleteButtons[0]);

  const deleteModal = await screen.findByRole('dialog');
  expect(deleteModal).toHaveTextContent(/permanently delete the layer/i);

  // Type DELETE in confirmation input
  const deleteInput = await screen.findByTestId('delete-modal-input');
  fireEvent.change(deleteInput, { target: { value: 'DELETE' } });

  const confirmButton = await screen.findByTestId('modal-confirm-button');
  fireEvent.click(confirmButton);

  // Wait for delete request
  await waitFor(() => {
    expect(
      fetchMock.callHistory.calls(/annotation_layer\/0/, {
        method: 'DELETE',
      }),
    ).toHaveLength(1);
  });
});

test('shows bulk actions when bulk select is clicked', async () => {
  renderAnnotationLayersList();

  // Wait for list to load
  await screen.findByTestId('annotation-layers-list-view');

  // Click bulk select toggle
  const bulkSelectButton = screen.getByText(/bulk select/i);
  fireEvent.click(bulkSelectButton);

  // Wait for bulk select mode to be enabled
  expect(await screen.findByText('0 Selected')).toBeInTheDocument();
}, 30000);

test('submits one create request and navigates to the new annotation layer', async () => {
  let finishCreate!: () => void;
  const pendingCreate = new Promise<void>(resolve => {
    finishCreate = resolve;
  });
  fetchMock.post(
    'glob:*/api/v1/annotation_layer/',
    async () => {
      await pendingCreate;
      return {
        status: 201,
        body: { id: 42, result: { name: 'Release dates' } },
      };
    },
    { name: 'create-annotation-layer' },
  );
  renderAnnotationLayersList();

  fireEvent.click(
    await screen.findByRole('button', { name: /annotation layer$/i }),
  );
  const dialog = within(await screen.findByRole('dialog'));
  const [nameInput] = dialog.getAllByRole('textbox');
  fireEvent.change(nameInput, {
    target: { value: 'Release dates' },
  });
  const addButton = dialog.getByRole('button', { name: 'Add' });
  fireEvent.click(addButton);
  fireEvent.click(addButton);
  finishCreate();

  expect(
    await screen.findByText('/annotationlayer/42/annotation'),
  ).toBeInTheDocument();
  expect(fetchMock.callHistory.calls('create-annotation-layer')).toHaveLength(
    1,
  );
});
