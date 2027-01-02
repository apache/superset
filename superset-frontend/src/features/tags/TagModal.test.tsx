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
  waitFor,
  within,
} from 'spec/helpers/testing-library';
import { addTranslation } from '@apache-superset/core/translation';
import TagModal from 'src/features/tags/TagModal';
import fetchMock from 'fetch-mock';
import rison from 'rison';
import { Tag } from 'src/views/CRUD/types';

const mockedProps = {
  onHide: () => {},
  refreshData: () => {},
  addSuccessToast: () => {},
  addDangerToast: () => {},
  show: true,
};

const fetchEditFetchObjects = `glob:*/api/v1/tag/get_objects/?tagIds=*`;

afterEach(() => {
  fetchMock.removeRoutes();
  fetchMock.clearHistory();
});

test('should render', () => {
  const { container } = render(<TagModal {...mockedProps} />);
  expect(container).toBeInTheDocument();
});

test('renders correctly in create mode', () => {
  const { getByPlaceholderText, getByText } = render(
    <TagModal {...mockedProps} />,
  );

  expect(getByPlaceholderText('Name of your tag')).toBeInTheDocument();
  expect(getByText('Create Tag')).toBeInTheDocument();
});

test('description input has an accessible name', async () => {
  render(<TagModal {...mockedProps} />);
  expect(await screen.findByLabelText('Tag description')).toBeInTheDocument();
});

test('shows a translated toast when the tagged objects fail to load', async () => {
  addTranslation('Error Fetching Tagged Objects', [
    'Erreur lors de la récupération des objets étiquetés',
  ]);
  fetchMock.get('glob:*/api/v1/tag/get_objects/?tagIds=1', 500);
  const addDangerToast = jest.fn();
  render(
    <TagModal
      {...mockedProps}
      addDangerToast={addDangerToast}
      editTag={{ id: 1, name: 'Sales' } as Tag}
    />,
  );

  await waitFor(() =>
    expect(addDangerToast).toHaveBeenCalledWith(
      'Erreur lors de la récupération des objets étiquetés',
    ),
  );
});

test('requires a non-blank name to create a tag', () => {
  render(<TagModal {...mockedProps} />);
  const name = screen.getByRole('textbox', { name: 'Tag name' });
  const save = screen.getByRole('button', { name: 'Save' });

  expect(save).toBeDisabled();
  fireEvent.change(name, { target: { value: '   ' } });
  expect(save).toBeDisabled();
  fireEvent.change(name, { target: { value: '\u00A0\uFEFF' } });
  expect(save).toBeDisabled();
  fireEvent.change(name, { target: { value: ' Sales ' } });
  expect(save).toBeEnabled();
});

test.each(['Cancel', 'Save', 'Close'])(
  'reopening the create form after %s clears the name and chart',
  async action => {
    fetchMock.get('glob:*/api/v1/chart/?q=*', {
      count: 1,
      result: [{ id: 1, slice_name: 'Sales chart' }],
    });
    if (action === 'Save') {
      fetchMock.post('glob:*/api/v1/tag/', { id: 1 });
    }
    const onHide = jest.fn();
    const { rerender } = render(
      <TagModal {...mockedProps} onHide={onHide} clearOnHide />,
    );

    await userEvent.type(screen.getByLabelText('Tag name'), 'Draft tag');
    await userEvent.click(
      screen.getByRole('combobox', { name: 'Select charts' }),
    );
    await userEvent.click(await screen.findByText('Sales chart'));
    expect(
      within(screen.getByRole('dialog')).getByText('Sales chart'),
    ).toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: action }));
    await waitFor(() => expect(onHide).toHaveBeenCalledTimes(1));
    rerender(
      <TagModal {...mockedProps} onHide={onHide} clearOnHide show={false} />,
    );
    rerender(<TagModal {...mockedProps} onHide={onHide} clearOnHide />);

    expect(screen.getByLabelText('Tag name')).toHaveValue('');
    expect(
      within(screen.getByRole('dialog')).queryByText('Sales chart'),
    ).not.toBeInTheDocument();
  },
);

test('loads all chart options across API pages when scrolling', async () => {
  const charts = Array.from({ length: 104 }, (_, index) => ({
    id: index + 1,
    slice_name: `Chart ${String(index + 1).padStart(3, '0')}`,
  }));
  const chartRoute = 'glob:*/api/v1/chart/?q=*';
  fetchMock.get(chartRoute, ({ queryParams }) => {
    const query = queryParams?.get('q');
    const { page, page_size: pageSize = 20 } = rison.decode(query ?? '()') as {
      page: number;
      page_size?: number;
    };
    const start = page * pageSize;
    return {
      count: charts.length,
      result: charts.slice(start, start + pageSize),
    };
  });

  render(<TagModal {...mockedProps} />);
  await userEvent.click(
    screen.getByRole('combobox', { name: 'Select charts' }),
  );
  expect(await screen.findByText('Chart 001')).toBeInTheDocument();

  // Trigger pagination by dispatching a scroll event on the virtual-list container
  const scrollContainer = document.querySelector(
    '.ant-select-dropdown-list-holder',
  );
  if (!scrollContainer)
    throw new Error('Chart dropdown scroll container missing');
  Object.defineProperties(scrollContainer, {
    scrollHeight: { value: 10000 },
    offsetHeight: { value: 256 },
    scrollTop: { get: () => 10000, set: () => {} },
  });
  fireEvent.scroll(scrollContainer);

  await waitFor(() =>
    expect(fetchMock.callHistory.calls(chartRoute)).toHaveLength(2),
  );
  await waitFor(() =>
    expect(document.querySelector('.ant-select-suffix .ant-spin')).toBeNull(),
  );
  // Scroll through the newly loaded options so the final chart is rendered.
  fireEvent.scroll(scrollContainer);

  expect(await screen.findByText('Chart 104')).toBeInTheDocument();
});

test('renders correctly in edit mode', () => {
  fetchMock.get(fetchEditFetchObjects, { result: [] });
  const editTag: Tag = {
    id: 1,
    name: 'Test Tag',
    description: 'A test tag',
    type: 'dashboard',
    changed_on_delta_humanized: '',
    created_on_delta_humanized: '',
    created_by: {
      id: 1,
      first_name: 'joe',
      last_name: 'smith',
    },
    changed_by: {
      id: 2,
      first_name: 'tom',
      last_name: 'brown',
    },
  };

  render(<TagModal {...mockedProps} editTag={editTag} />);
  expect(screen.getByPlaceholderText(/name of your tag/i)).toHaveValue(
    editTag.name,
  );
});

test('requires a non-blank name to edit a tag', async () => {
  fetchMock.get(fetchEditFetchObjects, { result: [] });
  const user = { id: 1, first_name: 'Joe', last_name: 'Smith' };
  const editTag: Tag = {
    id: 1,
    name: 'Test Tag',
    description: 'A test tag',
    type: 'dashboard',
    changed_on_delta_humanized: '',
    created_on_delta_humanized: '',
    created_by: user,
    changed_by: user,
  };

  render(<TagModal {...mockedProps} editTag={editTag} />);
  const name = screen.getByRole('textbox', { name: 'Tag name' });
  const save = screen.getByRole('button', { name: 'Save' });

  await waitFor(() => expect(save).toBeEnabled());
  fireEvent.change(name, { target: { value: '   ' } });
  expect(save).toBeDisabled();
});

const savedTag: Tag = {
  id: 1,
  name: 'Saved name',
  description: 'Saved description',
  type: 'dashboard',
  changed_on_delta_humanized: '',
  created_on_delta_humanized: '',
  created_by: { id: 1, first_name: 'Joe', last_name: 'Smith' },
  changed_by: { id: 1, first_name: 'Joe', last_name: 'Smith' },
};

const taggedChart = (name: string) => ({
  result: [{ id: 2, name, type: 'chart' }],
});

test('reopening the edit form discards cancelled changes', async () => {
  fetchMock.get('glob:*/api/v1/tag/get_objects/*', taggedChart('Saved chart'));
  const { rerender } = render(<TagModal {...mockedProps} editTag={savedTag} />);
  expect(await screen.findByText('Saved chart')).toBeInTheDocument();

  fireEvent.change(screen.getByLabelText('Tag name'), {
    target: { value: 'Draft name' },
  });
  fireEvent.change(screen.getByLabelText('Tag description'), {
    target: { value: 'Draft description' },
  });
  await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
  rerender(<TagModal {...mockedProps} editTag={savedTag} show={false} />);
  rerender(<TagModal {...mockedProps} editTag={savedTag} />);

  expect(screen.getByLabelText('Tag name')).toHaveValue(savedTag.name);
  expect(screen.getByLabelText('Tag description')).toHaveValue(
    savedTag.description,
  );
  expect(await screen.findByText('Saved chart')).toBeInTheDocument();
});

test('waits for the current tagged objects before allowing Save', async () => {
  const responses: ((body: object) => void)[] = [];
  fetchMock.get(
    'glob:*/api/v1/tag/get_objects/*',
    () => new Promise<object>(resolve => responses.push(resolve)),
  );
  const { rerender } = render(<TagModal {...mockedProps} editTag={savedTag} />);
  rerender(<TagModal {...mockedProps} editTag={savedTag} show={false} />);
  rerender(<TagModal {...mockedProps} editTag={savedTag} />);
  await waitFor(() => expect(responses).toHaveLength(2));
  const save = screen.getByRole('button', { name: 'Save' });

  // the response requested by the cancelled form arrives late
  await act(async () => responses[0](taggedChart('Stale chart')));
  expect(screen.queryByText('Stale chart')).not.toBeInTheDocument();
  expect(save).toBeDisabled();

  await act(async () => responses[1](taggedChart('Current chart')));
  expect(await screen.findByText('Current chart')).toBeInTheDocument();
  expect(save).toBeEnabled();
});

test('keeps special characters in the chart search', async () => {
  const chartRoute = 'glob:*/api/v1/chart/?q=*';
  // More charts than one page holds, so the search has to reach the API.
  fetchMock.get(chartRoute, {
    count: 200,
    result: [{ id: 1, slice_name: 'Sales chart' }],
  });

  render(<TagModal {...mockedProps} />);
  await userEvent.type(
    screen.getByRole('combobox', { name: 'Select charts' }),
    'R&D #1 C++',
  );

  await waitFor(() => {
    const searches = fetchMock.callHistory
      .calls(chartRoute)
      .map(({ url }) => rison.decode(new URL(url).searchParams.get('q')!));
    expect(searches).toContainEqual(
      expect.objectContaining({
        filters: [{ col: 'slice_name', opr: 'ct', value: 'R&D #1 C++' }],
      }),
    );
  });
});
