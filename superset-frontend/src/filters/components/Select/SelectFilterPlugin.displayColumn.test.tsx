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
import { AppSection, Behavior } from '@superset-ui/core';
import {
  render,
  screen,
  userEvent,
  waitFor,
} from 'spec/helpers/testing-library';
import SelectFilterPlugin from './SelectFilterPlugin';
import transformProps from './transformProps';
import { SelectFilterOperatorType } from './types';

jest.useFakeTimers({ advanceTimers: true });

type Row = {
  channel_id?: number | string;
  team_id?: number;
  channel?: string | null;
};

const ROWS: Row[] = [
  { channel_id: 1, channel: 'sports' },
  { channel_id: 2, channel: 'cars' },
  { channel_id: 3, channel: 'entertainment' },
];

const getProps = ({
  formData = {},
  data = ROWS,
  value,
}: {
  formData?: Record<string, unknown>;
  data?: Row[];
  value?: (number | string)[];
} = {}) => ({
  formData: {
    sortAscending: true,
    creatable: true,
    multiSelect: true,
    enableEmptyFilter: false,
    defaultToFirstItem: false,
    inverseSelection: false,
    searchAllOptions: false,
    datasource: '3__table',
    groupby: ['channel_id'],
    displayColumn: 'channel',
    rowLimit: 1000,
    showSearch: true,
    vizType: 'filter_select',
    inputRef: { current: null },
    nativeFilterId: 'test-filter',
    ...formData,
  },
  height: 20,
  width: 220,
  hooks: {},
  ownState: {},
  filterState: { value },
  queriesData: [
    {
      rowcount: data.length,
      colnames: ['channel_id', 'channel'],
      coltypes: [0, 1],
      data,
    },
  ],
  behaviors: [Behavior.NativeFilter],
  isRefreshing: false,
  appSection: AppSection.Dashboard,
});

const setDataMask = jest.fn();

const renderFilter = (options: Parameters<typeof getProps>[0] = {}) => {
  const plugin = (props: ReturnType<typeof getProps>) => (
    // @ts-expect-error
    <SelectFilterPlugin
      // @ts-expect-error
      {...transformProps(props)}
      setDataMask={setDataMask}
      showOverflow={false}
    />
  );
  const view = render(plugin(getProps(options)), { useRedux: true });
  return {
    ...view,
    update: (next: Parameters<typeof getProps>[0]) =>
      view.rerender(plugin(getProps(next))),
  };
};

const lastDataMask = () => setDataMask.mock.calls.at(-1)?.[0];

const optionTexts = () =>
  screen.getAllByRole('option').map(option => option.textContent);

beforeEach(() => {
  jest.clearAllMocks();
});

test('lists the display column and filters by the filter column', async () => {
  renderFilter();
  await userEvent.click(screen.getByRole('combobox'));

  expect(await screen.findByTitle('sports')).toBeInTheDocument();
  expect(screen.queryByTitle('1')).not.toBeInTheDocument();

  await userEvent.click(screen.getByTitle('sports'));

  await waitFor(() =>
    expect(lastDataMask()).toEqual(
      expect.objectContaining({
        extraFormData: {
          filters: [{ col: 'channel_id', op: 'IN', val: [1] }],
        },
        filterState: expect.objectContaining({ value: [1], label: 'sports' }),
      }),
    ),
  );
});

test('names every selected value by its display text', async () => {
  renderFilter({ value: [3, 2] });

  await waitFor(() =>
    expect(lastDataMask()?.filterState).toEqual(
      expect.objectContaining({ value: [3, 2], label: 'entertainment, cars' }),
    ),
  );
  expect(lastDataMask()?.extraFormData).toEqual({
    filters: [{ col: 'channel_id', op: 'IN', val: [3, 2] }],
  });
  // The chosen values are drawn with the text, not with the ids.
  expect(screen.getByTitle('entertainment')).toBeInTheDocument();
  expect(screen.getByTitle('cars')).toBeInTheDocument();
});

test('sorts the options by the display text, not by the values', async () => {
  renderFilter();
  await userEvent.click(screen.getByRole('combobox'));
  await screen.findByTitle('sports');

  // By value the order would be sports (1), cars (2), entertainment (3).
  expect(optionTexts()).toEqual(['cars', 'entertainment', 'sports']);
});

test('finds an option by its display text or by its value', async () => {
  renderFilter();
  const select = screen.getByRole('combobox');

  await userEvent.type(select, 'enter');
  await waitFor(() => expect(optionTexts()).toEqual(['entertainment']));

  await userEvent.clear(select);
  await userEvent.type(select, '2');
  await waitFor(() => expect(optionTexts()).toEqual(['cars']));
});

test('does not offer typed text as a new value', async () => {
  // The same filter without a display column offers it (creatable is on).
  renderFilter({ formData: { rowLimit: 3 } });
  await userEvent.type(screen.getByRole('combobox'), 'trains');

  expect(screen.queryByTitle('trains')).not.toBeInTheDocument();
  expect(
    await screen.findByText(/Only the first 3 values are listed/),
  ).toBeInTheDocument();
  expect(
    screen.queryByText(/You can enter a value that is not listed/),
  ).not.toBeInTheDocument();
});

test('still offers typed text as a new value without a display column', async () => {
  renderFilter({ formData: { displayColumn: undefined } });
  await userEvent.type(screen.getByRole('combobox'), 'trains');

  expect(await screen.findByTitle('trains')).toBeInTheDocument();
});

test('shows the value itself where the display column is empty', async () => {
  renderFilter({
    data: [
      { channel_id: 1, channel: 'sports' },
      { channel_id: 2, channel: null },
      { channel_id: 3 },
    ],
  });
  await userEvent.click(screen.getByRole('combobox'));
  await screen.findByTitle('sports');

  expect(optionTexts()).toEqual(['2', '3', 'sports']);
});

test('lists a value once when it comes with several display texts', async () => {
  renderFilter({
    data: [
      { channel_id: 1, channel: 'sports' },
      { channel_id: 1, channel: 'sport (old name)' },
      { channel_id: 2, channel: 'cars' },
    ],
  });
  await userEvent.click(screen.getByRole('combobox'));
  await screen.findByTitle('sports');

  expect(optionTexts()).toEqual(['cars', 'sports']);
});

test('keeps the text of a selected value that leaves the options', async () => {
  const { update } = renderFilter({ value: [1] });
  await waitFor(() =>
    expect(lastDataMask()?.filterState?.label).toEqual('sports'),
  );

  // A search, or a parent filter, narrows the options to other values.
  update({ value: [1], data: [{ channel_id: 2, channel: 'cars' }] });

  await waitFor(() => expect(screen.getByTitle('sports')).toBeInTheDocument());
  expect(screen.queryByTitle('1')).not.toBeInTheDocument();
  expect(lastDataMask()?.filterState?.label).toEqual('sports');
});

test.each([
  [
    'dataset',
    { datasource: '4__table' },
    [{ channel_id: 2, channel: 'finance' }],
  ],
  [
    'filter column',
    { groupby: ['team_id'] },
    [{ team_id: 2, channel: 'finance' }],
  ],
])(
  'forgets the texts when the %s changes',
  async (_, formData: Record<string, unknown>, data: Row[]) => {
    const { update } = renderFilter({ value: [1] });
    expect(await screen.findByTitle('sports')).toBeInTheDocument();

    // The filter gets its new settings first and the matching rows later.
    update({ value: [1], formData });
    update({ value: [1], formData, data });

    expect(await screen.findByTitle('1')).toBeInTheDocument();
    expect(screen.queryByTitle('sports')).not.toBeInTheDocument();
    await waitFor(() =>
      expect(lastDataMask()?.filterState?.label).toEqual('1'),
    );
  },
);

test('shows a selected value nobody has a text for as the value', async () => {
  // For example an id that arrives in a link and is not among the options.
  renderFilter({ value: [42] });

  await waitFor(() =>
    expect(lastDataMask()?.filterState).toEqual(
      expect.objectContaining({ value: [42], label: '42' }),
    ),
  );
  expect(screen.getByTitle('42')).toBeInTheDocument();
});

test('ignores the display column for a text match', async () => {
  renderFilter({
    formData: {
      groupby: ['channel'],
      displayColumn: 'channel_id',
      operatorType: SelectFilterOperatorType.Contains,
    },
    value: ['spo'],
  });

  expect(await screen.findByDisplayValue('spo')).toBeInTheDocument();
  await waitFor(() =>
    expect(lastDataMask()?.filterState?.label).toEqual('spo'),
  );
});

test('selects every value at once', async () => {
  renderFilter();
  await userEvent.click(screen.getByRole('combobox'));
  await userEvent.click(await screen.findByText('Select all (3)'));

  await waitFor(() =>
    expect(
      [...(lastDataMask()?.extraFormData?.filters?.[0]?.val ?? [])].sort(),
    ).toEqual([1, 2, 3]),
  );
  expect(lastDataMask().extraFormData.filters[0].col).toBe('channel_id');
});
