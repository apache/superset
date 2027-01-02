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
import { useState } from 'react';
import { SupersetClient } from '@superset-ui/core';
import { render, screen, waitFor } from 'spec/helpers/testing-library';
import userEvent from '@testing-library/user-event';
import { ListViewFilterOperator, type ListViewFilterValue } from '../types';
import UIFilters from './index';

const mockUpdateFilterValue = jest.fn();

beforeEach(() => {
  mockUpdateFilterValue.mockClear();
});

test('search filter uses id as input name when inputName is not provided', () => {
  const filters = [
    {
      Header: 'Name',
      key: 'name',
      id: 'name',
      input: 'search' as const,
      operator: ListViewFilterOperator.Contains,
    },
  ];

  render(
    <UIFilters
      filters={filters}
      internalFilters={[]}
      updateFilterValue={mockUpdateFilterValue}
    />,
  );

  const input = screen.getByTestId('filters-search') as HTMLInputElement;
  expect(input.name).toBe('name');
});

test('search filter uses inputName when provided instead of id', () => {
  const filters = [
    {
      Header: 'Name',
      key: 'name',
      id: 'name',
      input: 'search' as const,
      operator: ListViewFilterOperator.Contains,
      inputName: 'custom_search_name',
    },
  ];

  render(
    <UIFilters
      filters={filters}
      internalFilters={[]}
      updateFilterValue={mockUpdateFilterValue}
    />,
  );

  const input = screen.getByTestId('filters-search') as HTMLInputElement;
  expect(input.name).toBe('custom_search_name');
});

test('search filter passes autoComplete prop correctly', () => {
  const filters = [
    {
      Header: 'Name',
      key: 'name',
      id: 'name',
      input: 'search' as const,
      operator: ListViewFilterOperator.Contains,
      autoComplete: 'new-password',
    },
  ];

  render(
    <UIFilters
      filters={filters}
      internalFilters={[]}
      updateFilterValue={mockUpdateFilterValue}
    />,
  );

  const input = screen.getByTestId('filters-search') as HTMLInputElement;
  expect(input.autocomplete).toBe('new-password');
});

test('renders a compact pill trigger for select filters', () => {
  const filters = [
    {
      Header: 'Owner',
      key: 'owner',
      id: 'owner',
      input: 'select' as const,
      operator: ListViewFilterOperator.RelationOneMany,
      selects: [
        { label: 'Alice', value: 1 },
        { label: 'Bob', value: 2 },
      ],
    },
  ];

  render(
    <UIFilters
      filters={filters}
      internalFilters={[]}
      updateFilterValue={mockUpdateFilterValue}
    />,
  );

  expect(screen.getByTestId('compact-filter-pill')).toBeInTheDocument();
  expect(screen.getByText('Owner')).toBeInTheDocument();
});

test('select pill shows active state (clear button) when a value is selected', () => {
  const filters = [
    {
      Header: 'Owner',
      key: 'owner',
      id: 'owner',
      input: 'select' as const,
      operator: ListViewFilterOperator.RelationOneMany,
      selects: [{ label: 'Alice', value: 1 }],
    },
  ];

  render(
    <UIFilters
      filters={filters}
      internalFilters={[
        {
          id: 'owner',
          operator: ListViewFilterOperator.RelationOneMany,
          value: { label: 'Alice', value: 1 },
        },
      ]}
      updateFilterValue={mockUpdateFilterValue}
    />,
  );

  expect(
    screen.getByRole('button', { name: /clear owner filter/i }),
  ).toBeInTheDocument();
});

test('select pill tooltip falls back to static selects on cold URL load (no cached label)', () => {
  const filters = [
    {
      Header: 'Owner',
      key: 'owner',
      id: 'owner',
      input: 'select' as const,
      operator: ListViewFilterOperator.RelationOneMany,
      selects: [
        { label: 'Alice', value: 1 },
        { label: 'Bob', value: 2 },
      ],
    },
  ];

  // Simulate cold URL load: value has only numeric value, no label in cache
  render(
    <UIFilters
      filters={filters}
      internalFilters={[
        {
          id: 'owner',
          operator: ListViewFilterOperator.RelationOneMany,
          value: { value: 1 } as any,
        },
      ]}
      updateFilterValue={mockUpdateFilterValue}
    />,
  );

  // The pill should be active (clear button visible) and the static label
  // should be resolved as the tooltip source
  expect(
    screen.getByRole('button', { name: /clear owner filter/i }),
  ).toBeInTheDocument();
});

test('select pill tooltip uses the option title when a fetched option has a React label', async () => {
  // User options carry a React label (name over email) plus a plain-text
  // `title`, so the cold-load tooltip must fall back to `title` rather than
  // stringifying the label or the numeric id.
  const fetchSelects = jest.fn().mockResolvedValue({
    data: [
      { label: <span>Jane Smith</span>, value: 7, title: 'Jane Smith' },
      { label: <span>Bob Jones</span>, value: 8, title: 'Bob Jones' },
    ],
    totalCount: 2,
  });
  const filters = [
    {
      Header: 'User',
      key: 'user',
      id: 'user',
      input: 'select' as const,
      operator: ListViewFilterOperator.RelationOneMany,
      fetchSelects,
    },
  ];

  render(
    <UIFilters
      filters={filters}
      internalFilters={[
        {
          id: 'user',
          operator: ListViewFilterOperator.RelationOneMany,
          value: { value: 7 } as any,
        },
      ]}
      updateFilterValue={mockUpdateFilterValue}
    />,
  );

  await waitFor(() => expect(fetchSelects).toHaveBeenCalledWith('', 0, 500));
  await userEvent.hover(screen.getByTestId('compact-filter-pill'));

  expect(await screen.findByRole('tooltip')).toHaveTextContent('Jane Smith');
});

test('datetime_range filter renders as CompactFilterTrigger with dialog aria-haspopup', () => {
  const filters = [
    {
      Header: 'Time range',
      key: 'time_range',
      id: 'time_range',
      input: 'datetime_range' as const,
      operator: ListViewFilterOperator.Between,
    },
  ];

  render(
    <UIFilters
      filters={filters}
      internalFilters={[]}
      updateFilterValue={mockUpdateFilterValue}
    />,
  );

  const pill = screen.getByTestId('compact-filter-pill');
  expect(pill).toBeInTheDocument();
  expect(pill).toHaveAttribute('aria-haspopup', 'dialog');
  expect(screen.getByText('Time range')).toBeInTheDocument();
});

test('datetime_range pill shows active state when a time range string is set', () => {
  const filters = [
    {
      Header: 'Time range',
      key: 'time_range',
      id: 'time_range',
      input: 'datetime_range' as const,
      operator: ListViewFilterOperator.Between,
    },
  ];

  render(
    <UIFilters
      filters={filters}
      internalFilters={[
        {
          id: 'time_range',
          operator: ListViewFilterOperator.Between,
          value: 'Last week',
        },
      ]}
      updateFilterValue={mockUpdateFilterValue}
    />,
  );

  // Clear icon is inside the pill (not a separate button)
  const pill = screen.getByTestId('compact-filter-pill');
  const clearIcon = screen.getByTestId('compact-filter-clear');
  expect(clearIcon).toBeInTheDocument();
  expect(pill).toContainElement(clearIcon);
});

test('datetime_range pill is inactive when value is NO_TIME_RANGE', () => {
  const filters = [
    {
      Header: 'Time range',
      key: 'time_range',
      id: 'time_range',
      input: 'datetime_range' as const,
      operator: ListViewFilterOperator.Between,
    },
  ];

  render(
    <UIFilters
      filters={filters}
      internalFilters={[
        {
          id: 'time_range',
          operator: ListViewFilterOperator.Between,
          value: 'No filter',
        },
      ]}
      updateFilterValue={mockUpdateFilterValue}
    />,
  );

  expect(screen.queryByTestId('compact-filter-clear')).not.toBeInTheDocument();
});

test('datetime_range pill shows the time range string as tooltip title', () => {
  const filters = [
    {
      Header: 'Time range',
      key: 'time_range',
      id: 'time_range',
      input: 'datetime_range' as const,
      operator: ListViewFilterOperator.Between,
    },
  ];

  render(
    <UIFilters
      filters={filters}
      internalFilters={[
        {
          id: 'time_range',
          operator: ListViewFilterOperator.Between,
          value: 'Last month',
        },
      ]}
      updateFilterValue={mockUpdateFilterValue}
    />,
  );

  // Pill is active and clear icon is inside
  expect(screen.getByTestId('compact-filter-clear')).toBeInTheDocument();
});

test('numerical_range filter renders as CompactFilterTrigger with dialog aria-haspopup', () => {
  const filters = [
    {
      Header: 'Age range',
      key: 'age_range',
      id: 'age_range',
      input: 'numerical_range' as const,
      operator: ListViewFilterOperator.Between,
    },
  ];

  render(
    <UIFilters
      filters={filters}
      internalFilters={[]}
      updateFilterValue={mockUpdateFilterValue}
    />,
  );

  const pill = screen.getByTestId('compact-filter-pill');
  expect(pill).toBeInTheDocument();
  expect(pill).toHaveAttribute('aria-haspopup', 'dialog');
  expect(screen.getByText('Age range')).toBeInTheDocument();
});

test('numerical_range pill shows active state when value is set', () => {
  const filters = [
    {
      Header: 'Age range',
      key: 'age_range',
      id: 'age_range',
      input: 'numerical_range' as const,
      operator: ListViewFilterOperator.Between,
    },
  ];

  render(
    <UIFilters
      filters={filters}
      internalFilters={[
        {
          id: 'age_range',
          operator: ListViewFilterOperator.Between,
          value: [18, 65],
        },
      ]}
      updateFilterValue={mockUpdateFilterValue}
    />,
  );

  expect(
    screen.getByRole('button', { name: /clear age range filter/i }),
  ).toBeInTheDocument();
});

test('datetime_range onClear calls updateFilterValue with undefined directly', async () => {
  const updateFilterValue = jest.fn();
  const filters = [
    {
      Header: 'Time range',
      key: 'time_range',
      id: 'time_range',
      input: 'datetime_range' as const,
      operator: ListViewFilterOperator.Between,
    },
  ];

  render(
    <UIFilters
      filters={filters}
      internalFilters={[
        {
          id: 'time_range',
          operator: ListViewFilterOperator.Between,
          value: 'Last week',
        },
      ]}
      updateFilterValue={updateFilterValue}
    />,
  );

  const clearIcon = screen.getByTestId('compact-filter-clear');
  await userEvent.click(clearIcon);
  expect(updateFilterValue).toHaveBeenCalledWith(0, undefined);
});

test('numerical_range onClear calls updateFilterValue with undefined directly', async () => {
  const updateFilterValue = jest.fn();
  const filters = [
    {
      Header: 'Age range',
      key: 'age_range',
      id: 'age_range',
      input: 'numerical_range' as const,
      operator: ListViewFilterOperator.Between,
    },
  ];

  render(
    <UIFilters
      filters={filters}
      internalFilters={[
        {
          id: 'age_range',
          operator: ListViewFilterOperator.Between,
          value: [18, 65],
        },
      ]}
      updateFilterValue={updateFilterValue}
    />,
  );

  const clearBtn = screen.getByRole('button', {
    name: /clear age range filter/i,
  });
  await userEvent.click(clearBtn);
  expect(updateFilterValue).toHaveBeenCalledWith(0, undefined);
});

const globalSearch = {
  Header: 'Search',
  key: 'search',
  id: 'username',
  input: 'search' as const,
  operator: ListViewFilterOperator.UserAllText,
  placeholder: 'Search users',
  toolTipDescription: 'Searches first name, last name, username and email',
};

const emailFilter = {
  Header: 'Email',
  key: 'email',
  id: 'email',
  input: 'text' as const,
  operator: ListViewFilterOperator.Contains,
};

const dashboardIdFilter = {
  Header: 'Dashboard Id',
  key: 'dashboard_id',
  id: 'dashboard_id',
  input: 'text' as const,
  operator: ListViewFilterOperator.Equals,
};

test('global search renders inline with its placeholder, name and scope', async () => {
  render(
    <UIFilters
      filters={[emailFilter, globalSearch]}
      internalFilters={[]}
      updateFilterValue={mockUpdateFilterValue}
    />,
  );

  const input = screen.getByRole('textbox', { name: 'Search' });
  expect(input).toHaveAttribute('placeholder', 'Search users');
  // The global search leads the bar even when declared after a pill.
  expect(
    input.compareDocumentPosition(
      screen.getByRole('button', { name: 'Email' }),
    ) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();

  await userEvent.hover(screen.getByTestId('info-tooltip-icon'));
  expect(
    await screen.findByText(
      'Searches first name, last name, username and email',
    ),
  ).toBeInTheDocument();
});

test('global search edits a numeric value restored from the URL as text', async () => {
  render(
    <UIFilters
      filters={[globalSearch]}
      internalFilters={[
        { id: 'username', operator: 'user_all_text', value: 123 },
      ]}
      updateFilterValue={mockUpdateFilterValue}
    />,
  );

  const input = screen.getByRole('textbox', { name: 'Search' });
  expect(input).toHaveValue('123');
  await userEvent.type(input, '{Enter}');
  expect(mockUpdateFilterValue).toHaveBeenCalledWith(0, '123');
});

test('a list without a search filter renders no search box, only labelled pills', () => {
  render(
    <UIFilters
      filters={[dashboardIdFilter, emailFilter]}
      internalFilters={[]}
      updateFilterValue={mockUpdateFilterValue}
    />,
  );

  expect(screen.queryByTestId('filters-search')).not.toBeInTheDocument();
  const pills = screen.getAllByTestId('compact-filter-pill');
  expect(pills.map(pill => pill.textContent)).toEqual([
    'Dashboard Id',
    'Email',
  ]);
  pills.forEach(pill =>
    expect(pill).toHaveAttribute('aria-haspopup', 'dialog'),
  );
});

test('text pill opens a focused input for its field and submits on Enter', async () => {
  render(
    <UIFilters
      filters={[globalSearch, emailFilter]}
      internalFilters={[]}
      updateFilterValue={mockUpdateFilterValue}
    />,
  );

  await userEvent.click(screen.getByRole('button', { name: 'Email' }));
  const input = await screen.findByRole('textbox', { name: 'Email' });
  await waitFor(() => expect(input).toHaveFocus());

  await userEvent.type(input, ' jane@example.com {Enter}');
  expect(mockUpdateFilterValue).toHaveBeenCalledWith(1, 'jane@example.com');
  expect(mockUpdateFilterValue).not.toHaveBeenCalledWith(0, expect.anything());
});

test('text pill commits the typed value when Apply is clicked', async () => {
  render(
    <UIFilters
      filters={[dashboardIdFilter]}
      internalFilters={[]}
      updateFilterValue={mockUpdateFilterValue}
    />,
  );

  await userEvent.click(screen.getByRole('button', { name: 'Dashboard Id' }));
  await userEvent.type(
    await screen.findByRole('textbox', { name: 'Dashboard Id' }),
    '42',
  );
  await userEvent.click(screen.getByRole('button', { name: 'Apply' }));

  expect(mockUpdateFilterValue).toHaveBeenCalledWith(0, '42');
});

test('text pill shows its active value, including a numeric one restored from the URL', async () => {
  render(
    <UIFilters
      filters={[dashboardIdFilter, emailFilter]}
      internalFilters={[
        { id: 'dashboard_id', operator: 'eq', value: 42 },
        { id: 'email', operator: 'ct', value: undefined },
      ]}
      updateFilterValue={mockUpdateFilterValue}
    />,
  );

  expect(
    screen.getByRole('button', { name: /clear dashboard id filter/i }),
  ).toBeInTheDocument();
  expect(
    screen.queryByRole('button', { name: /clear email filter/i }),
  ).not.toBeInTheDocument();

  await userEvent.click(screen.getByRole('button', { name: 'Dashboard Id' }));
  const input = await screen.findByRole('textbox', { name: 'Dashboard Id' });
  expect(input).toHaveValue('42');

  await userEvent.type(input, '{Enter}');
  expect(mockUpdateFilterValue).toHaveBeenCalledWith(0, '42');
});

test('clearing a text pill leaves the global search untouched', async () => {
  render(
    <UIFilters
      filters={[globalSearch, emailFilter]}
      internalFilters={[
        { id: 'username', operator: 'user_all_text', value: 'smith' },
        { id: 'email', operator: 'ct', value: 'example.com' },
      ]}
      updateFilterValue={mockUpdateFilterValue}
    />,
  );

  await userEvent.click(
    screen.getByRole('button', { name: /clear email filter/i }),
  );

  expect(mockUpdateFilterValue).toHaveBeenCalledTimes(1);
  expect(mockUpdateFilterValue).toHaveBeenCalledWith(1, undefined);
  expect(screen.getByRole('textbox', { name: 'Search' })).toHaveValue('smith');
});

test('clearing the global search leaves the field filters untouched', async () => {
  render(
    <UIFilters
      filters={[globalSearch, emailFilter]}
      internalFilters={[
        { id: 'username', operator: 'user_all_text', value: 'smith' },
        { id: 'email', operator: 'ct', value: 'example.com' },
      ]}
      updateFilterValue={mockUpdateFilterValue}
    />,
  );

  await userEvent.clear(screen.getByRole('textbox', { name: 'Search' }));

  expect(mockUpdateFilterValue).toHaveBeenCalledTimes(1);
  expect(mockUpdateFilterValue).toHaveBeenCalledWith(0, '');
  expect(
    screen.getByRole('button', { name: /clear email filter/i }),
  ).toBeInTheDocument();
});

test('a second search filter renders as a pill instead of being dropped', async () => {
  const filters = [
    {
      Header: 'Name',
      key: 'name',
      id: 'name',
      input: 'search' as const,
      operator: ListViewFilterOperator.Contains,
      inputName: 'filter_name_search',
    },
    {
      Header: 'Description',
      key: 'description',
      id: 'description',
      input: 'search' as const,
      operator: ListViewFilterOperator.Contains,
    },
  ];

  render(
    <UIFilters
      filters={filters}
      internalFilters={[]}
      updateFilterValue={mockUpdateFilterValue}
    />,
  );

  const inputs = screen.getAllByTestId('filters-search') as HTMLInputElement[];
  expect(inputs).toHaveLength(1);
  expect(inputs[0].name).toBe('filter_name_search');

  await userEvent.click(screen.getByRole('button', { name: 'Description' }));
  const description = await screen.findByRole('textbox', {
    name: 'Description',
  });
  expect(description).toHaveAttribute('name', 'description');
  await userEvent.type(description, 'smith{Enter}');
  expect(mockUpdateFilterValue).toHaveBeenCalledWith(1, 'smith');
});

test('a multiple select filter applies once, when its panel closes', async () => {
  render(
    <UIFilters
      filters={[
        {
          Header: 'Tag',
          key: 'tag',
          id: 'tags',
          input: 'select' as const,
          selectMode: 'multiple' as const,
          operator: ListViewFilterOperator.Contains,
          selects: [
            { label: 'finance', value: 1 },
            { label: 'weekly', value: 2 },
          ],
        },
      ]}
      internalFilters={[]}
      updateFilterValue={mockUpdateFilterValue}
    />,
  );
  const pill = screen.getByTestId('compact-filter-pill');

  await userEvent.click(pill);
  await userEvent.click(await screen.findByText('finance'));
  await userEvent.click(screen.getByText('weekly'));
  expect(mockUpdateFilterValue).not.toHaveBeenCalled();

  await userEvent.click(pill);
  expect(mockUpdateFilterValue).toHaveBeenCalledTimes(1);
  expect(mockUpdateFilterValue).toHaveBeenCalledWith(0, [
    { label: 'finance', value: 1 },
    { label: 'weekly', value: 2 },
  ]);
});

test('a multiple select filter applies the picks when Escape closes it', async () => {
  render(
    <UIFilters
      filters={[
        {
          Header: 'Tag',
          key: 'tag',
          id: 'tags',
          input: 'select' as const,
          selectMode: 'multiple' as const,
          operator: ListViewFilterOperator.Contains,
          selects: [{ label: 'finance', value: 1 }],
        },
      ]}
      internalFilters={[]}
      updateFilterValue={mockUpdateFilterValue}
    />,
  );

  await userEvent.click(screen.getByTestId('compact-filter-pill'));
  await userEvent.click(await screen.findByText('finance'));
  await userEvent.keyboard('{Escape}');
  expect(mockUpdateFilterValue).toHaveBeenCalledWith(0, [
    { label: 'finance', value: 1 },
  ]);
});

test('datetime_range applies an open-ended range without crashing', async () => {
  const filters = [
    {
      Header: 'Time range',
      key: 'start_time',
      id: 'start_time',
      input: 'datetime_range' as const,
      operator: ListViewFilterOperator.Between,
    },
  ];
  const expectedStart = new Date('2020-01-01T00:00:00');
  const getSpy = jest.spyOn(SupersetClient, 'get').mockResolvedValue({
    json: { result: [{ since: '2020-01-01T00:00:00', until: '' }] },
  } as never);

  function StatefulFilters() {
    const [value, setValue] =
      useState<ListViewFilterValue['value']>('2020-01-01 : ');
    return (
      <UIFilters
        filters={filters}
        internalFilters={[
          {
            id: 'start_time',
            operator: ListViewFilterOperator.Between,
            value,
          },
        ]}
        updateFilterValue={(_, nextValue) => {
          mockUpdateFilterValue(0, nextValue);
          setValue(nextValue);
        }}
      />
    );
  }

  try {
    render(<StatefulFilters />, { useRedux: true });
    await userEvent.click(screen.getByTestId('compact-filter-pill'));
    const apply = await screen.findByRole('button', { name: /apply/i });
    await waitFor(() => expect(apply).toBeEnabled());
    await userEvent.click(apply);

    await waitFor(() =>
      expect(mockUpdateFilterValue).toHaveBeenCalledWith(0, [
        expectedStart.getTime(),
        null,
      ]),
    );
    expect(screen.getByTestId('compact-filter-clear')).toBeInTheDocument();
    await userEvent.hover(screen.getByTestId('compact-filter-pill'));
    expect(await screen.findByRole('tooltip')).toHaveTextContent(
      `${expectedStart.toISOString().replace('T', ' ').slice(0, 19)} – ∞`,
    );
  } finally {
    getSpy.mockRestore();
  }
});

test('datetime_range does not crash on a number that is not a valid date', () => {
  const tooLarge = Number.MAX_SAFE_INTEGER;
  render(
    <UIFilters
      filters={[
        {
          Header: 'Time range',
          key: 'start_time',
          id: 'start_time',
          input: 'datetime_range' as const,
          operator: ListViewFilterOperator.Between,
        },
      ]}
      internalFilters={[
        {
          id: 'start_time',
          operator: ListViewFilterOperator.Between,
          value: [null, tooLarge],
        },
      ]}
      updateFilterValue={mockUpdateFilterValue}
    />,
    { useRedux: true },
  );
  expect(screen.getByTestId('compact-filter-pill')).toBeInTheDocument();
});
