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
  render,
  screen,
  within,
  waitFor,
  fireEvent,
} from 'spec/helpers/testing-library';
import userEvent from '@testing-library/user-event';
import { QueryParamProvider } from 'use-query-params';
import { ReactRouter5Adapter } from 'use-query-params/adapters/react-router-5';
import { MemoryRouter, useHistory } from 'react-router-dom';
import thunk from 'redux-thunk';
import createMockStore from 'redux-mock-store';
import { ReactNode, useState } from 'react';
import { ListView, type ListViewProps } from './ListView';
import { ListViewFilterOperator, type ListViewFetchDataConfig } from './types';

// Test-specific type that properly represents mocked props
type MockedListViewProps = Omit<
  ListViewProps,
  | 'fetchData'
  | 'refreshData'
  | 'addSuccessToast'
  | 'addDangerToast'
  | 'disableBulkSelect'
  | 'bulkActions'
> & {
  fetchData: jest.Mock<unknown[], [ListViewFetchDataConfig]>;
  refreshData: jest.Mock;
  addSuccessToast: jest.Mock;
  addDangerToast: jest.Mock;
  disableBulkSelect: jest.Mock;
  bulkActions: Array<{
    key: string;
    name: ReactNode;
    onSelect: jest.Mock;
    type?: 'primary' | 'secondary' | 'danger';
  }>;
};

const middlewares = [thunk];
const mockStore = createMockStore(middlewares);

const fetchSelectsMock = jest.fn(() =>
  Promise.resolve({ data: [], totalCount: 0 }),
);

// Create a properly typed mock with all required fields and Jest mock types
const mockedPropsComprehensive: MockedListViewProps = {
  columns: [
    {
      accessor: 'id',
      Header: 'ID',
      id: 'id',
    },
    {
      accessor: 'age',
      Header: 'Age',
      id: 'age',
    },
    {
      accessor: 'name',
      Header: 'Name',
      id: 'name',
    },
    {
      accessor: 'time',
      Header: 'Time',
      id: 'time',
    },
  ],
  filters: [
    {
      key: 'id',
      Header: 'ID',
      id: 'id',
      input: 'select',
      selects: [{ label: 'foo', value: 'bar' }],
      operator: ListViewFilterOperator.Equals,
    },
    {
      key: 'name',
      Header: 'Name',
      id: 'name',
      input: 'search',
      operator: ListViewFilterOperator.Contains,
    },
    {
      key: 'age',
      Header: 'Age',
      id: 'age',
      input: 'select',
      fetchSelects: fetchSelectsMock,
      paginate: true,
      operator: ListViewFilterOperator.Equals,
    },
    {
      key: 'time',
      Header: 'Time',
      id: 'time',
      input: 'datetime_range',
      operator: ListViewFilterOperator.Between,
    },
  ],
  data: [
    { id: 1, name: 'data 1', age: 10, time: '2020-11-18T07:53:45.354Z' },
    { id: 2, name: 'data 2', age: 1, time: '2020-11-18T07:53:45.354Z' },
  ],
  count: 2,
  pageSize: 1,
  fetchData: jest.fn<unknown[], [ListViewFetchDataConfig]>(() => []),
  loading: false,
  refreshData: jest.fn(),
  addSuccessToast: jest.fn(),
  addDangerToast: jest.fn(),
  bulkSelectEnabled: true,
  disableBulkSelect: jest.fn(),
  bulkActions: [
    {
      key: 'something',
      name: 'do something',
      type: 'danger',
      onSelect: jest.fn(),
    },
  ],
  cardSortSelectOptions: [
    {
      desc: false,
      id: 'something',
      label: 'Alphabetical',
      value: 'alphabetical',
    },
  ],
};

const mockedPropsSimple = {
  columns: [
    {
      accessor: 'id',
      Header: 'ID',
      id: 'id',
    },
    {
      accessor: 'age',
      Header: 'Age',
      id: 'age',
    },
    {
      accessor: 'name',
      Header: 'Name',
      id: 'name',
    },
    {
      accessor: 'time',
      Header: 'Time',
      id: 'time',
    },
  ],
  data: [
    { id: 1, name: 'data 1', age: 10, time: '2020-11-18T07:53:45.354Z' },
    { id: 2, name: 'data 2', age: 1, time: '2020-11-18T07:53:45.354Z' },
  ],
  count: 2,
  pageSize: 1,
  loading: false,
  refreshData: jest.fn(),
  addSuccessToast: jest.fn(),
  addDangerToast: jest.fn(),
};

test('redirects to first page when page index is invalid', async () => {
  const fetchData = jest.fn();
  window.history.pushState({}, '', '/?pageIndex=9');
  render(<ListView {...mockedPropsSimple} fetchData={fetchData} />, {
    useRouter: true,
    useQueryParams: true,
  });
  await waitFor(() => {
    expect(window.location.search).toEqual('?pageIndex=0');
    expect(fetchData).toHaveBeenCalledTimes(2);
    expect(fetchData).toHaveBeenCalledWith(
      expect.objectContaining({ pageIndex: 9 }),
    );
    expect(fetchData).toHaveBeenCalledWith(
      expect.objectContaining({ pageIndex: 0 }),
    );
  });
  fetchData.mockClear();
});

// Comprehensive test suite from original JSX file
const factory = (overrides?: Partial<ListViewProps>) => {
  const props = { ...mockedPropsComprehensive, ...overrides };
  return render(
    <MemoryRouter>
      <QueryParamProvider adapter={ReactRouter5Adapter}>
        <ListView {...props} />
      </QueryParamProvider>
    </MemoryRouter>,
    { store: mockStore() },
  );
};

// factory() renders a ListView. It used to run from a describe-scoped
// beforeEach, so only the tests that share that rendered list should call it.
const setupListView = () => {
  jest.clearAllMocks();
  factory();
};

const cleanupListView = () => {
  mockedPropsComprehensive.fetchData.mockClear();
  mockedPropsComprehensive.bulkActions.forEach(ba => {
    ba.onSelect.mockClear();
  });
};

test('calls fetchData on mount', () => {
  setupListView();
  try {
    expect(mockedPropsComprehensive.fetchData).toHaveBeenCalledWith({
      filters: [],
      pageIndex: 0,
      pageSize: 1,
      sortBy: [],
    });
  } finally {
    cleanupListView();
  }
});

test('calls fetchData on sort', async () => {
  setupListView();
  try {
    // sort-header[0] is the first data column ('id'); the select-all
    // column header carries `data-test="header-toggle-all"` instead
    // of `sort-header` (see TableCollection's `header.cell` slot).
    const [sortHeader] = screen.getAllByTestId('sort-header');
    await userEvent.click(sortHeader);

    expect(mockedPropsComprehensive.fetchData).toHaveBeenCalledWith({
      filters: [],
      pageIndex: 0,
      pageSize: 1,
      sortBy: [
        {
          desc: false,
          id: 'id',
        },
      ],
    });
  } finally {
    cleanupListView();
  }
});

test('renders pagination controls', () => {
  setupListView();
  try {
    const paginationList = screen.getByRole('list');
    expect(paginationList).toBeInTheDocument();

    const pageOneItem = screen.getByRole('button', { name: 'Page 1' });
    expect(pageOneItem).toBeInTheDocument();
  } finally {
    cleanupListView();
  }
});

test('calls fetchData on page change', async () => {
  setupListView();
  try {
    const pageTwoItem = screen.getByRole('button', { name: 'Page 2' });
    await userEvent.click(pageTwoItem);

    await waitFor(() => {
      const { calls } = mockedPropsComprehensive.fetchData.mock;
      const pageChangeCall = calls.find(
        (call: [ListViewFetchDataConfig]) =>
          call?.[0]?.pageIndex === 1 &&
          call?.[0]?.filters?.length === 0 &&
          call?.[0]?.pageSize === 1,
      );
      expect(pageChangeCall).toBeDefined();
    });
  } finally {
    cleanupListView();
  }
});

test('handles bulk actions on 1 row', async () => {
  setupListView();
  try {
    const checkboxes = screen.getAllByRole('checkbox');
    await userEvent.click(checkboxes[1]); // Index 1 is the first row checkbox

    const bulkActionButton = within(
      screen.getByTestId('bulk-select-controls'),
    ).getByTestId('bulk-select-action');
    await userEvent.click(bulkActionButton);

    expect(
      mockedPropsComprehensive.bulkActions[0].onSelect,
    ).toHaveBeenCalledWith([
      {
        age: 10,
        id: 1,
        name: 'data 1',
        time: '2020-11-18T07:53:45.354Z',
      },
    ]);
  } finally {
    cleanupListView();
  }
});

test('renders UI filters', () => {
  setupListView();
  try {
    // select and datetime_range filters render as compact pill buttons;
    // search filter renders as a text input
    const filterPills = screen.getAllByTestId('compact-filter-pill');
    expect(filterPills).toHaveLength(3); // ID, Age, Time
  } finally {
    cleanupListView();
  }
});

test('calls fetchData on filter', async () => {
  setupListView();
  try {
    // Click the ID compact pill to open its option panel
    const idPill = screen.getByRole('button', { name: 'ID' });
    await userEvent.click(idPill);

    // Wait for and click the 'foo' option in the dropdown panel
    const option = await screen.findByRole('option', { name: 'foo' });
    await userEvent.click(option);

    // Handle search filter
    const searchFilter = screen.getByPlaceholderText('Type a value');
    await userEvent.type(searchFilter, 'something');
    await userEvent.tab();

    expect(mockedPropsComprehensive.fetchData).toHaveBeenCalledWith(
      expect.objectContaining({
        filters: [
          {
            id: 'id',
            operator: 'eq',
            value: { label: 'foo', value: 'bar' },
          },
          {
            id: 'name',
            operator: 'ct',
            value: 'something',
          },
        ],
      }),
    );
  } finally {
    cleanupListView();
  }
});

test('calls fetchData on card view sort', async () => {
  setupListView();
  try {
    factory({
      renderCard: jest.fn(),
      initialSort: [{ id: 'something' }],
    });

    const sortSelectContainer = screen.getByTestId('card-sort-select');
    const sortSelect = sortSelectContainer.querySelector(
      '[data-test="compact-filter-pill"]',
    ) as HTMLElement;
    await userEvent.click(sortSelect);

    const sortOption = screen.getByText('Alphabetical');
    await userEvent.click(sortOption);

    expect(mockedPropsComprehensive.fetchData).toHaveBeenCalled();
  } finally {
    cleanupListView();
  }
});

test('names the view toggle buttons after the view they show', () => {
  setupListView();
  try {
    factory({
      renderCard: jest.fn(),
      data: [],
      count: 0,
      initialSort: [{ id: 'something' }],
    });
    expect(
      screen.getByRole('button', { name: 'Grid view' }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'List view' }),
    ).toBeInTheDocument();
  } finally {
    cleanupListView();
  }
});

test('switches view mode via click of the toggle buttons', async () => {
  setupListView();
  try {
    const { container } = factory({
      renderCard: jest.fn(),
      data: [],
      count: 0,
      initialSort: [{ id: 'something' }],
    });

    const [cardToggle, tableToggle] =
      container.querySelectorAll<HTMLElement>('.toggle-button');

    expect(screen.getByTestId('empty-state')).toHaveClass('card');

    await userEvent.click(tableToggle);
    expect(screen.getByTestId('empty-state')).toHaveClass('table');

    await userEvent.click(cardToggle);
    expect(screen.getByTestId('empty-state')).toHaveClass('card');
  } finally {
    cleanupListView();
  }
});

// Mobile support tests
test('respects forceViewMode prop and hides view toggle', () => {
  // Omit cardSortSelectOptions to avoid CardSortSelect needing initialSort
  const { cardSortSelectOptions: _cardSortSelectOptions, ...propsWithoutSort } =
    mockedPropsComprehensive;
  render(
    <MemoryRouter>
      <QueryParamProvider adapter={ReactRouter5Adapter}>
        <ListView
          {...propsWithoutSort}
          renderCard={() => <div>Card</div>}
          forceViewMode="card"
        />
      </QueryParamProvider>
    </MemoryRouter>,
    { store: mockStore() },
  );

  // View toggle should not be present when forceViewMode is set
  expect(screen.queryByLabelText('card-view')).not.toBeInTheDocument();
  expect(screen.queryByLabelText('list-view')).not.toBeInTheDocument();
});

test('shows card view when forceViewMode is card', () => {
  // Omit cardSortSelectOptions to avoid CardSortSelect needing initialSort
  const { cardSortSelectOptions: _cardSortSelectOptions, ...propsWithoutSort } =
    mockedPropsComprehensive;
  render(
    <MemoryRouter>
      <QueryParamProvider adapter={ReactRouter5Adapter}>
        <ListView
          {...propsWithoutSort}
          renderCard={() => <div data-test="test-card">Card Content</div>}
          forceViewMode="card"
        />
      </QueryParamProvider>
    </MemoryRouter>,
    { store: mockStore() },
  );

  // Should render cards, not table rows
  expect(screen.getAllByTestId('test-card')).toHaveLength(2);
});

test('renders mobile filter drawer when mobileFiltersOpen is true', () => {
  const setMobileFiltersOpen = jest.fn();
  // Omit cardSortSelectOptions to avoid CardSortSelect needing initialSort
  const { cardSortSelectOptions: _cardSortSelectOptions, ...propsWithoutSort } =
    mockedPropsComprehensive;
  render(
    <MemoryRouter>
      <QueryParamProvider adapter={ReactRouter5Adapter}>
        <ListView
          {...propsWithoutSort}
          mobileFiltersOpen
          setMobileFiltersOpen={setMobileFiltersOpen}
          mobileFiltersDrawerTitle="Search Dashboards"
        />
      </QueryParamProvider>
    </MemoryRouter>,
    { store: mockStore() },
  );

  // Drawer should be visible with custom title
  expect(screen.getByText('Search Dashboards')).toBeInTheDocument();
});

test('calls setMobileFiltersOpen(false) when drawer is closed', async () => {
  const setMobileFiltersOpen = jest.fn();
  // Omit cardSortSelectOptions to avoid CardSortSelect needing initialSort
  const { cardSortSelectOptions: _cardSortSelectOptions, ...propsWithoutSort } =
    mockedPropsComprehensive;
  render(
    <MemoryRouter>
      <QueryParamProvider adapter={ReactRouter5Adapter}>
        <ListView
          {...propsWithoutSort}
          mobileFiltersOpen
          setMobileFiltersOpen={setMobileFiltersOpen}
          mobileFiltersDrawerTitle="Search"
        />
      </QueryParamProvider>
    </MemoryRouter>,
    { store: mockStore() },
  );

  // Click the close button on the drawer
  const closeButton = within(screen.getByRole('dialog')).getByRole('button', {
    name: 'Close',
  });
  await userEvent.click(closeButton);

  expect(setMobileFiltersOpen).toHaveBeenCalledWith(false);
});

test('mobile drawer contains FilterControls', () => {
  const setMobileFiltersOpen = jest.fn();
  const { cardSortSelectOptions: _cardSortSelectOptions, ...propsWithoutSort } =
    mockedPropsComprehensive;
  render(
    <MemoryRouter>
      <QueryParamProvider adapter={ReactRouter5Adapter}>
        <ListView
          {...propsWithoutSort}
          mobileFiltersOpen
          setMobileFiltersOpen={setMobileFiltersOpen}
        />
      </QueryParamProvider>
    </MemoryRouter>,
    { store: mockStore() },
  );

  // The drawer should contain the filter controls; select filters render
  // as popover triggers (aria-haspopup="listbox") in the drawer
  const drawer = screen.getByRole('dialog');
  const filterTriggers = drawer.querySelectorAll('[aria-haspopup="listbox"]');
  expect(filterTriggers.length).toBeGreaterThan(0);
});

test('mobile drawer contains CardSortSelect when in card view with sort options', () => {
  const setMobileFiltersOpen = jest.fn();
  render(
    <MemoryRouter>
      <QueryParamProvider adapter={ReactRouter5Adapter}>
        <ListView
          {...mockedPropsComprehensive}
          renderCard={() => <div>Card</div>}
          forceViewMode="card"
          mobileFiltersOpen
          setMobileFiltersOpen={setMobileFiltersOpen}
          initialSort={[{ id: 'something' }]}
        />
      </QueryParamProvider>
    </MemoryRouter>,
    { store: mockStore() },
  );

  // Sort select should be present (may be multiple - one in drawer, one in header)
  const sortSelects = screen.getAllByTestId('card-sort-select');
  expect(sortSelects.length).toBeGreaterThan(0);
});

test('uses default drawer title when mobileFiltersDrawerTitle not provided', () => {
  const setMobileFiltersOpen = jest.fn();
  const { cardSortSelectOptions: _cardSortSelectOptions, ...propsWithoutSort } =
    mockedPropsComprehensive;
  render(
    <MemoryRouter>
      <QueryParamProvider adapter={ReactRouter5Adapter}>
        <ListView
          {...propsWithoutSort}
          mobileFiltersOpen
          setMobileFiltersOpen={setMobileFiltersOpen}
        />
      </QueryParamProvider>
    </MemoryRouter>,
    { store: mockStore() },
  );

  // Default title should be 'Search'
  expect(screen.getByText('Search')).toBeInTheDocument();
});

test('does not render drawer when mobileFiltersOpen is false', () => {
  const setMobileFiltersOpen = jest.fn();
  const { cardSortSelectOptions: _cardSortSelectOptions, ...propsWithoutSort } =
    mockedPropsComprehensive;
  render(
    <MemoryRouter>
      <QueryParamProvider adapter={ReactRouter5Adapter}>
        <ListView
          {...propsWithoutSort}
          mobileFiltersOpen={false}
          setMobileFiltersOpen={setMobileFiltersOpen}
          mobileFiltersDrawerTitle="Search"
        />
      </QueryParamProvider>
    </MemoryRouter>,
    { store: mockStore() },
  );

  // Drawer should not be visible (title not in visible content)
  // Note: Ant Design drawer might still be in DOM but hidden
  const drawer = document.querySelector('.ant-drawer-open');
  expect(drawer).toBeNull();
});

test('does not render mobile drawer without setMobileFiltersOpen prop', () => {
  const { cardSortSelectOptions: _cardSortSelectOptions, ...propsWithoutSort } =
    mockedPropsComprehensive;
  render(
    <MemoryRouter>
      <QueryParamProvider adapter={ReactRouter5Adapter}>
        <ListView {...propsWithoutSort} />
      </QueryParamProvider>
    </MemoryRouter>,
    { store: mockStore() },
  );

  // No drawer elements should exist
  const drawer = document.querySelector('.ant-drawer');
  expect(drawer).toBeNull();
});

test('forceViewMode table shows table view', () => {
  const { cardSortSelectOptions: _cardSortSelectOptions, ...propsWithoutSort } =
    mockedPropsComprehensive;
  render(
    <MemoryRouter>
      <QueryParamProvider adapter={ReactRouter5Adapter}>
        <ListView
          {...propsWithoutSort}
          renderCard={() => <div data-test="card">Card</div>}
          forceViewMode="table"
        />
      </QueryParamProvider>
    </MemoryRouter>,
    { store: mockStore() },
  );

  // Should show table, not cards
  expect(screen.queryByTestId('card')).not.toBeInTheDocument();
  // Table should be present
  expect(screen.getByRole('table')).toBeInTheDocument();
});

test.each([false, true])(
  'Back and Forward restore card sort selection (drawer=%s)',
  async drawer => {
    const fetchData = jest.fn();
    function SortHistoryList() {
      const history = useHistory();
      return (
        <>
          <button type="button" onClick={() => history.goBack()}>
            Back
          </button>
          <button type="button" onClick={() => history.goForward()}>
            Forward
          </button>
          <ListView
            {...mockedPropsSimple}
            fetchData={fetchData}
            filters={mockedPropsComprehensive.filters}
            forceViewMode="card"
            renderCard={() => <div>Card</div>}
            initialSort={[{ id: 'name', desc: false }]}
            mobileFiltersOpen={drawer}
            setMobileFiltersOpen={drawer ? jest.fn() : undefined}
            cardSortSelectOptions={[
              { id: 'name', desc: false, label: 'Alphabetical', value: 'name' },
              { id: 'age', desc: true, label: 'Oldest first', value: 'age' },
            ]}
          />
        </>
      );
    }
    render(
      <MemoryRouter
        initialEntries={[
          '/?sortColumn=name&sortOrder=asc',
          '/?sortColumn=age&sortOrder=desc',
        ]}
        initialIndex={1}
      >
        <QueryParamProvider adapter={ReactRouter5Adapter}>
          <SortHistoryList />
        </QueryParamProvider>
      </MemoryRouter>,
    );
    const openSort = async () =>
      userEvent.click(
        within(screen.getByTestId('card-sort-select')).getByRole('button'),
      );
    await openSort();
    expect(
      await screen.findByRole('option', { name: /Oldest first/ }),
    ).toHaveAttribute('aria-selected', 'true');
    await openSort();
    await waitFor(() =>
      expect(fetchData).toHaveBeenLastCalledWith(
        expect.objectContaining({ sortBy: [{ id: 'age', desc: true }] }),
      ),
    );
    // The drawer can cover the history controls; these buttons emulate browser navigation.
    fireEvent.click(screen.getByText('Back'));
    await waitFor(() =>
      expect(fetchData).toHaveBeenLastCalledWith(
        expect.objectContaining({ sortBy: [{ id: 'name', desc: false }] }),
      ),
    );
    await openSort();
    expect(
      await screen.findByRole('option', { name: /Alphabetical/ }),
    ).toHaveAttribute('aria-selected', 'true');
    await openSort();
    fireEvent.click(screen.getByText('Forward'));
    await waitFor(() =>
      expect(fetchData).toHaveBeenLastCalledWith(
        expect.objectContaining({ sortBy: [{ id: 'age', desc: true }] }),
      ),
    );
    await openSort();
    expect(
      await screen.findByRole('option', { name: /Oldest first/ }),
    ).toHaveAttribute('aria-selected', 'true');
  },
);

test('Back and Forward restore table sort headers with the fetched sort', async () => {
  const fetchData = jest.fn();
  function SortHistoryTable() {
    const history = useHistory();
    return (
      <>
        <button type="button" onClick={() => history.goBack()}>
          Back
        </button>
        <button type="button" onClick={() => history.goForward()}>
          Forward
        </button>
        <ListView
          {...mockedPropsSimple}
          fetchData={fetchData}
          forceViewMode="table"
          initialSort={[{ id: 'name', desc: false }]}
        />
      </>
    );
  }
  render(
    <MemoryRouter
      initialEntries={[
        '/?sortColumn=name&sortOrder=asc',
        '/?sortColumn=age&sortOrder=desc',
      ]}
      initialIndex={1}
    >
      <QueryParamProvider adapter={ReactRouter5Adapter}>
        <SortHistoryTable />
      </QueryParamProvider>
    </MemoryRouter>,
  );
  const ageHeader = screen.getByRole('columnheader', { name: /Age/ });
  const nameHeader = screen.getByRole('columnheader', { name: /Name/ });
  expect(ageHeader).toHaveAttribute('aria-sort', 'descending');
  await userEvent.click(screen.getByRole('button', { name: 'Back' }));
  await waitFor(() =>
    expect(fetchData).toHaveBeenLastCalledWith(
      expect.objectContaining({ sortBy: [{ id: 'name', desc: false }] }),
    ),
  );
  expect(nameHeader).toHaveAttribute('aria-sort', 'ascending');
  expect(ageHeader).not.toHaveAttribute('aria-sort');
  await userEvent.click(screen.getByRole('button', { name: 'Forward' }));
  await waitFor(() =>
    expect(fetchData).toHaveBeenLastCalledWith(
      expect.objectContaining({ sortBy: [{ id: 'age', desc: true }] }),
    ),
  );
  expect(ageHeader).toHaveAttribute('aria-sort', 'descending');
  expect(nameHeader).not.toHaveAttribute('aria-sort');
  await userEvent.click(ageHeader);
  await waitFor(() =>
    expect(fetchData).toHaveBeenLastCalledWith(
      expect.objectContaining({ sortBy: [{ id: 'age', desc: false }] }),
    ),
  );
  expect(ageHeader).toHaveAttribute('aria-sort', 'ascending');
});

test('Back restores the search input and page results without a stale blur submission', async () => {
  const fetchData = jest.fn<void, [ListViewFetchDataConfig]>();
  function SearchHistoryList() {
    const history = useHistory();
    const [rows, setRows] = useState(mockedPropsSimple.data);
    fetchData.mockImplementation(({ filters }) => {
      const filtered = filters.some(filter => filter.value === 'saved');
      setRows([
        {
          ...mockedPropsSimple.data[0],
          name: filtered ? 'saved result' : 'unfiltered result',
        },
      ]);
    });
    return (
      <>
        <button type="button" onClick={() => history.goBack()}>
          Back
        </button>
        <ListView
          {...mockedPropsSimple}
          data={rows}
          count={20}
          pageSize={10}
          filters={[
            {
              key: 'name',
              Header: 'Name',
              id: 'name',
              input: 'search',
              operator: ListViewFilterOperator.Contains,
            },
          ]}
          fetchData={fetchData}
        />
      </>
    );
  }
  render(
    <MemoryRouter initialEntries={['/?pageIndex=1']}>
      <QueryParamProvider adapter={ReactRouter5Adapter}>
        <SearchHistoryList />
      </QueryParamProvider>
    </MemoryRouter>,
  );
  const input = screen.getByTestId('filters-search');
  await screen.findByText('unfiltered result');
  await waitFor(() =>
    expect(fetchData).toHaveBeenLastCalledWith(
      expect.objectContaining({ pageIndex: 1, filters: [] }),
    ),
  );
  await userEvent.type(input, 'saved{enter}');
  await screen.findByText('saved result');
  await waitFor(() =>
    expect(fetchData).toHaveBeenLastCalledWith(
      expect.objectContaining({
        pageIndex: 0,
        filters: [expect.objectContaining({ value: 'saved' })],
      }),
    ),
  );
  await userEvent.click(screen.getByRole('button', { name: 'Back' }));
  await screen.findByText('unfiltered result');
  await waitFor(() => expect(input).toHaveValue(''));
  expect(fetchData).toHaveBeenLastCalledWith(
    expect.objectContaining({ pageIndex: 1, filters: [] }),
  );
  fetchData.mockClear();
  await userEvent.click(input);
  await userEvent.tab();
  expect(input).toHaveValue('');
  expect(screen.getByText('unfiltered result')).toBeInTheDocument();
  expect(fetchData).not.toHaveBeenCalled();
});
