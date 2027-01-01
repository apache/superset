/**
 * Licensed to the Apache Software Foundation (ASF) under one
 * or more contributor license agreements. See the NOTICE file
 * distributed with this work for additional information. The ASF licenses this file
 * to you under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License. You may obtain
 * a copy of the License at
 *
 * http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software distributed
 * under the License is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS
 * OF ANY KIND, either express or implied. See the License for the specific language
 * governing permissions and limitations under the License.
 */

import {
  render,
  screen,
  fireEvent,
  userEvent,
  waitFor,
  within,
} from 'spec/helpers/testing-library';
import fetchMock from 'fetch-mock';
import BulkTagModal from './BulkTagModal';

const mockedProps = {
  onHide: jest.fn(),
  refreshData: jest.fn(),
  addSuccessToast: jest.fn(),
  addDangerToast: jest.fn(),
  show: true,
  selected: [
    { original: { id: 1, name: 'Dashboard 1' } },
    { original: { id: 2, name: 'Dashboard 2' } },
  ],
  resourceName: 'dashboard',
};

afterEach(() => {
  fetchMock.clearHistory().removeRoutes();
  jest.clearAllMocks();
});

test('should render', () => {
  const { container } = render(<BulkTagModal {...mockedProps} />);
  expect(container).toBeInTheDocument();
});

test('renders the correct title and message', () => {
  render(<BulkTagModal {...mockedProps} />);
  expect(
    screen.getByText(/you are adding tags to 2 dashboards/i),
  ).toBeInTheDocument();
  expect(screen.getByText('Bulk tag')).toBeInTheDocument();
});

test('renders tags input field', async () => {
  render(<BulkTagModal {...mockedProps} />);
  const tagsInput = await screen.findByRole('combobox', { name: /tags/i });
  expect(tagsInput).toBeInTheDocument();
});

test('calls onHide when the Cancel button is clicked', () => {
  render(<BulkTagModal {...mockedProps} />);
  const cancelButton = screen.getByText('Cancel');
  fireEvent.click(cancelButton);
  expect(mockedProps.onHide).toHaveBeenCalled();
});

test.each(['Cancel', 'Close'])(
  'reopening after %s clears the chosen tags',
  async action => {
    fetchMock.get('glob:*/api/v1/tag/?q=*', {
      count: 1,
      result: [{ id: 1, name: 'Finance' }],
    });
    const { rerender } = render(<BulkTagModal {...mockedProps} />);

    await userEvent.click(screen.getByRole('combobox', { name: /tags/i }));
    await userEvent.click(await screen.findByText('Finance'));
    expect(
      within(screen.getByRole('dialog')).getByText('Finance'),
    ).toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: action }));
    expect(mockedProps.onHide).toHaveBeenCalledTimes(1);
    rerender(<BulkTagModal {...mockedProps} show={false} />);
    rerender(<BulkTagModal {...mockedProps} />);

    expect(
      within(screen.getByRole('dialog')).queryByText('Finance'),
    ).not.toBeInTheDocument();
  },
);

test('submits the selected tags and shows success toast', async () => {
  fetchMock.post('glob:*/api/v1/tag/bulk_create', {
    result: {
      objects_tagged: [1, 2],
      objects_skipped: [],
    },
  });

  render(<BulkTagModal {...mockedProps} />);

  const tagsInput = await screen.findByRole('combobox', { name: /tags/i });
  fireEvent.change(tagsInput, { target: { value: 'Test Tag' } });
  fireEvent.keyDown(tagsInput, { key: 'Enter', code: 'Enter' });

  fireEvent.click(screen.getByText('Save'));

  await waitFor(() => {
    expect(mockedProps.addSuccessToast).toHaveBeenCalledWith(
      'Tagged 2 dashboards',
    );
  });

  expect(mockedProps.refreshData).toHaveBeenCalled();
  expect(mockedProps.onHide).toHaveBeenCalled();
  expect(screen.getByRole('button', { name: 'Cancel' })).toBeEnabled();
});

test.each([
  ['chart', 1, '1 chart'],
  ['chart', 2, '2 charts'],
  ['dashboard', 1, '1 dashboard'],
  ['query', 1, '1 saved query'],
  ['query', 2, '2 saved queries'],
  // any other type falls back to "items"
  ['dataset', 2, '2 items'],
])(
  'words the type %s with a count of %i',
  async (resourceName, count, label) => {
    const selected = mockedProps.selected.slice(0, count);
    fetchMock.post('glob:*/api/v1/tag/bulk_create', {
      result: {
        objects_tagged: selected.map(({ original }) => [
          resourceName,
          original.id,
        ]),
        objects_skipped: [],
      },
    });

    render(
      <BulkTagModal
        {...mockedProps}
        resourceName={resourceName}
        selected={selected}
      />,
    );
    expect(
      screen.getByText(`You are adding tags to ${label}`),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByText('Save'));

    await waitFor(() =>
      expect(mockedProps.addSuccessToast).toHaveBeenCalledWith(
        `Tagged ${label}`,
      ),
    );
    expect(mockedProps.addDangerToast).not.toHaveBeenCalled();
  },
);

test('shows skipped objects as an error next to the tagged ones', async () => {
  fetchMock.post('glob:*/api/v1/tag/bulk_create', {
    result: {
      objects_tagged: [['dashboard', 1]],
      objects_skipped: [['dashboard', 2]],
    },
  });

  render(<BulkTagModal {...mockedProps} />);
  fireEvent.click(screen.getByText('Save'));

  await waitFor(() =>
    expect(mockedProps.addSuccessToast).toHaveBeenCalledWith(
      'Tagged 1 dashboard',
    ),
  );
  expect(mockedProps.addDangerToast).toHaveBeenCalledWith(
    '1 dashboard could not be tagged because you don’t have edit permissions to all selected objects.',
  );
});

test('shows no success message when every object was skipped', async () => {
  fetchMock.post('glob:*/api/v1/tag/bulk_create', {
    result: {
      objects_tagged: [],
      objects_skipped: [
        ['dashboard', 1],
        ['dashboard', 2],
      ],
    },
  });

  render(<BulkTagModal {...mockedProps} />);
  fireEvent.click(screen.getByText('Save'));

  await waitFor(() =>
    expect(mockedProps.addDangerToast).toHaveBeenCalledWith(
      '2 dashboards could not be tagged because you don’t have edit permissions to all selected objects.',
    ),
  );
  expect(mockedProps.addSuccessToast).not.toHaveBeenCalled();
});

test.each([
  ['the request fails', 500],
  ['the response has no result', {}],
])(
  'keeps the modal open with the chosen tags when %s',
  async (_, failedResponse) => {
    fetchMock.get('glob:*/api/v1/tag/?q=*', {
      count: 1,
      result: [{ id: 1, name: 'Finance' }],
    });
    fetchMock.post('glob:*/api/v1/tag/bulk_create', failedResponse);

    render(<BulkTagModal {...mockedProps} />);

    await userEvent.click(screen.getByRole('combobox', { name: /tags/i }));
    await userEvent.click(await screen.findByText('Finance'));
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));

    await waitFor(() =>
      expect(mockedProps.addDangerToast).toHaveBeenCalledWith(
        'Failed to tag items',
      ),
    );
    expect(mockedProps.onHide).not.toHaveBeenCalled();
    // a refetch of the list would drop the selected rows needed for a retry
    expect(mockedProps.refreshData).not.toHaveBeenCalled();
    expect(
      within(screen.getByRole('dialog')).getByText('Finance'),
    ).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeEnabled();
  },
);

const saveAndFail = async () => {
  fetchMock.post('glob:*/api/v1/tag/bulk_create', 500);
  render(<BulkTagModal {...mockedProps} />);
  fireEvent.click(screen.getByText('Save'));
  await waitFor(() => expect(mockedProps.addDangerToast).toHaveBeenCalled());
};

test('refreshes the list once when closed after a failed save', async () => {
  await saveAndFail();

  fireEvent.click(screen.getByText('Cancel'));
  fireEvent.click(screen.getByText('Cancel'));

  expect(mockedProps.refreshData).toHaveBeenCalledTimes(1);
});

test('does not refresh the list when closed without a failed save', () => {
  render(<BulkTagModal {...mockedProps} />);
  fireEvent.click(screen.getByText('Cancel'));
  expect(mockedProps.refreshData).not.toHaveBeenCalled();
});

test('does not refresh again on close after a successful retry', async () => {
  await saveAndFail();
  fetchMock.removeRoutes();
  fetchMock.post('glob:*/api/v1/tag/bulk_create', {
    result: { objects_tagged: [], objects_skipped: [] },
  });

  fireEvent.click(screen.getByText('Save'));
  await waitFor(() => expect(mockedProps.onHide).toHaveBeenCalled());
  fireEvent.click(screen.getByText('Cancel'));

  expect(mockedProps.refreshData).toHaveBeenCalledTimes(1);
});

const holdSaveRequest = () => {
  let respond!: (status: number) => void;
  fetchMock.post(
    'glob:*/api/v1/tag/bulk_create',
    new Promise<number>(resolve => {
      respond = resolve;
    }),
  );
  return (status: number) => respond(status);
};

// an open tag dropdown would take this key before the modal does
const pressEscape = () =>
  fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' });

test('cannot be closed or saved again while a save is pending', async () => {
  const respond = holdSaveRequest();
  render(<BulkTagModal {...mockedProps} />);
  fireEvent.click(screen.getByText('Save'));

  fireEvent.click(screen.getByRole('button', { name: 'Close' }));
  pressEscape();
  fireEvent.click(screen.getByText('Save'));

  expect(screen.getByRole('button', { name: 'Cancel' })).toBeDisabled();
  expect(mockedProps.onHide).not.toHaveBeenCalled();

  respond(500);
  await waitFor(() => expect(mockedProps.addDangerToast).toHaveBeenCalled());
  expect(
    fetchMock.callHistory.calls('glob:*/api/v1/tag/bulk_create'),
  ).toHaveLength(1);
  pressEscape();
  expect(mockedProps.onHide).toHaveBeenCalledTimes(1);
});

test('keeps the tags and can be cancelled after a pending save fails', async () => {
  fetchMock.get('glob:*/api/v1/tag/?q=*', {
    count: 1,
    result: [{ id: 1, name: 'Finance' }],
  });
  const respond = holdSaveRequest();
  render(<BulkTagModal {...mockedProps} />);
  await userEvent.click(screen.getByRole('combobox', { name: /tags/i }));
  await userEvent.click(await screen.findByText('Finance'));
  await userEvent.click(screen.getByRole('button', { name: 'Save' }));
  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
  // a tag added now would not be sent, but a successful save would clear it
  expect(screen.getByRole('combobox', { name: /tags/i })).toBeDisabled();

  respond(500);
  await waitFor(() => expect(mockedProps.addDangerToast).toHaveBeenCalled());
  expect(
    within(screen.getByRole('dialog')).getByText('Finance'),
  ).toBeInTheDocument();
  expect(screen.getByRole('combobox', { name: /tags/i })).toBeEnabled();

  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
  expect(mockedProps.onHide).toHaveBeenCalledTimes(1);
  expect(mockedProps.refreshData).toHaveBeenCalledTimes(1);
});
