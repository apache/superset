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
// Imported first: loading this before 'spec/helpers/testing-library' or
// '@superset-ui/core' ensures mockAntdWithDesktopBreakpoint is defined
// before anything transitively requires (and thus mocks) 'antd'.
import {
  mockAntdWithDesktopBreakpoint,
  mockMobileMatchMedia,
} from 'spec/helpers/mobileTestUtils';
import * as reactRedux from 'react-redux';
import fetchMock from 'fetch-mock';
import {
  act,
  render,
  screen,
  userEvent,
  waitFor,
} from 'spec/helpers/testing-library';
import { isFeatureEnabled, FeatureFlag, CACHE_KEY } from '@superset-ui/core';
import { isEmbedded } from 'src/dashboard/util/isEmbedded';
import { views, ViewLocations } from 'src/core';
import * as getBootstrapData from 'src/utils/getBootstrapData';
import RightMenu from './RightMenu';
import { GlobalMenuDataOptions, RightMenuProps } from './types';

jest.mock('@superset-ui/core', () => ({
  ...jest.requireActual('@superset-ui/core'),
  isFeatureEnabled: jest.fn(),
}));

const mockIsFeatureEnabled = isFeatureEnabled as jest.MockedFunction<
  typeof isFeatureEnabled
>;

jest.mock('src/dashboard/util/isEmbedded', () => ({
  isEmbedded: jest.fn(() => false),
}));

const mockIsEmbedded = isEmbedded as jest.MockedFunction<typeof isEmbedded>;

jest.mock('react-redux', () => ({
  ...jest.requireActual('react-redux'),
  useSelector: jest.fn(),
}));

// Mock useBreakpoint to return desktop breakpoints (prevents mobile menu rendering)
jest.mock('antd', () => mockAntdWithDesktopBreakpoint());

jest.mock('src/features/databases/DatabaseModal', () => {
  const DatabaseModal = ({
    show,
    kind,
    canConnectDatabase,
    canConnectSemanticLayer,
    onSemanticLayerChange,
  }: {
    show: boolean;
    kind?: string;
    canConnectDatabase?: boolean;
    canConnectSemanticLayer?: boolean;
    onSemanticLayerChange?: () => void;
  }) =>
    show ? (
      <span
        data-test="database-modal"
        data-kind={kind}
        data-databases={String(canConnectDatabase)}
        data-semantic-layers={String(canConnectSemanticLayer)}
      >
        <button type="button" onClick={onSemanticLayerChange}>
          layer connected
        </button>
      </span>
    ) : null;
  DatabaseModal.displayName = 'DatabaseModal';
  return DatabaseModal;
});

const dropdownItems = [
  {
    label: 'Data',
    icon: 'fa-database',
    childs: [
      {
        label: 'Connect database',
        name: GlobalMenuDataOptions.DbConnection,
        perm: true,
      },
      {
        label: 'Create dataset',
        name: GlobalMenuDataOptions.DatasetCreation,
        perm: true,
      },
      {
        label: 'Connect Google Sheet',
        name: GlobalMenuDataOptions.GoogleSheets,
        perm: true,
      },
      {
        label: 'Upload CSV to database',
        name: 'Upload a CSV',
        url: '#',
        perm: true,
      },
      {
        label: 'Upload columnar file to database',
        name: 'Upload a Columnar file',
        url: '#',
        perm: true,
      },
    ],
  },
  {
    label: 'SQL query',
    url: '/sqllab?new=true',
    icon: 'fa-fw fa-search',
    perm: 'can_sqllab',
    view: 'Superset',
  },
  {
    label: 'Chart',
    url: '/chart/add',
    icon: 'fa-fw fa-bar-chart',
    perm: 'can_write',
    view: 'Chart',
  },
  {
    label: 'Dashboard',
    url: '/dashboard/new/',
    icon: 'fa-fw fa-dashboard',
    perm: 'can_write',
    view: 'Dashboard',
  },
];

const createProps = (): RightMenuProps => ({
  align: 'flex-end',
  navbarRight: {
    show_watermark: false,
    bug_report_url: undefined,
    documentation_url: undefined,
    languages: {
      en: {
        flag: 'us',
        name: 'English',
        url: '/lang/en',
      },
      it: {
        flag: 'it',
        name: 'Italian',
        url: '/lang/it',
      },
    },
    show_language_picker: false,
    user_is_anonymous: false,
    user_info_url: '/users/userinfo/',
    user_logout_url: '/logout/',
    user_login_url: '/login/',
    locale: 'en',
    version_string: '1.0.0',
    version_sha: 'randomSHA',
    build_number: 'randomBuildNumber',
  },
  settings: [],
  isFrontendRoute: () => true,
  environmentTag: {
    color: 'error.base',
    text: 'Development2',
  },
});

const mockNonExamplesDB = Array.from({ length: 2 })
  .fill(undefined)
  .map((_, i) => ({
    changed_by: {
      first_name: `user`,
      last_name: `${i}`,
    },
    database_name: `db ${i}`,
    backend: 'postgresql',
    allow_run_async: true,
    allow_dml: false,
    allow_file_upload: true,
    expose_in_sqllab: false,
    changed_on_delta_humanized: `${i} day(s) ago`,
    changed_on: new Date().toISOString,
    id: i,
    engine_information: {
      supports_file_upload: true,
    },
  }));

const useSelectorMock = jest.spyOn(reactRedux, 'useSelector');

const getDatabaseWithFileFiterMockUrl =
  'glob:*api/v1/database/?q=(filters:!((col:allow_file_upload,opr:upload_is_enabled,value:!t)))';
const getDatabaseWithNameFilterMockUrl =
  'glob:*api/v1/database/?q=(filters:!((col:database_name,opr:neq,value:examples)))';

beforeEach(async () => {
  mockIsFeatureEnabled.mockReturnValue(false);
  mockIsEmbedded.mockReturnValue(false);
  useSelectorMock.mockReset();
  fetchMock.get(
    getDatabaseWithFileFiterMockUrl,
    { result: [], count: 0 },
    { name: getDatabaseWithFileFiterMockUrl },
  );
  fetchMock.get(
    getDatabaseWithNameFilterMockUrl,
    { result: [], count: 0 },
    { name: getDatabaseWithNameFilterMockUrl },
  );
});

afterEach(() => fetchMock.clearHistory().removeRoutes());

// Backs useSelector with a stable implementation (rather than a queue of
// mockReturnValueOnce values) so it returns correct data no matter how many
// times RightMenu (re-)renders — e.g. from async DB-permission effects or
// the mobile drawer's click-triggered re-render — instead of relying on
// tests to predict and pre-queue an exact render count.
const resetUseSelectorMock = (
  extraPermissions: string[][] = [],
  canWriteDatabase = true,
) => {
  const mockState = {
    user: {
      createdOn: '2021-04-27T18:12:38.952304',
      email: 'admin',
      firstName: 'admin',
      isActive: true,
      lastName: 'admin',
      permissions: {},
      roles: {
        Admin: [
          ['can_upload', 'Database'], // So we can upload data (CSV, Excel, Columnar)
          ...(canWriteDatabase ? [['can_write', 'Database']] : []), // So we can write DBs
          ['can_write', 'Dataset'], // So we can write Datasets
          ['can_write', 'Chart'], // So we can write Datasets
          ...extraPermissions,
        ],
      },
      userId: 1,
      username: 'admin',
    },
    dashboardInfo: { id: '1' },
    // By default we get file extensions to be uploaded
    common: {
      conf: {
        CSV_EXTENSIONS: ['csv'],
        EXCEL_EXTENSIONS: ['xls', 'xlsx'],
        COLUMNAR_EXTENSIONS: ['parquet', 'zip'],
        ALLOWED_EXTENSIONS: ['parquet', 'zip', 'xls', 'xlsx', 'csv'],
      },
    },
  };
  useSelectorMock.mockImplementation(selector => selector(mockState));
};

test('renders', async () => {
  const mockedProps = createProps();
  // Initial Load
  resetUseSelectorMock();
  const { container } = render(<RightMenu {...mockedProps} />, {
    useRedux: true,
    useRouter: true,
    useQueryParams: true,
    useTheme: true,
  });
  // expect(await screen.findByText(/Settings/i)).toBeInTheDocument();
  await waitFor(() => expect(container).toBeInTheDocument());
});

test('If user has permission to upload files AND connect DBs we query existing DBs that has allow_file_upload as True and DBs that are not examples', async () => {
  const mockedProps = createProps();
  // Initial Load
  resetUseSelectorMock();
  const { container } = render(<RightMenu {...mockedProps} />, {
    useRedux: true,
    useRouter: true,
    useQueryParams: true,
    useTheme: true,
  });
  await waitFor(() => expect(container).toBeVisible());
  const callsD = fetchMock.callHistory.calls(/database\/\?q/);
  expect(callsD).toHaveLength(2);
  expect(callsD[0].url).toMatchInlineSnapshot(
    `"http://localhost/api/v1/database/?q=(filters:!((col:allow_file_upload,opr:upload_is_enabled,value:!t)))"`,
  );
  expect(callsD[1].url).toMatchInlineSnapshot(
    `"http://localhost/api/v1/database/?q=(filters:!((col:database_name,opr:neq,value:examples)))"`,
  );
});

test('If only examples DB exist we must show the Connect Database option', async () => {
  const mockedProps = createProps();
  fetchMock.modifyRoute(getDatabaseWithFileFiterMockUrl, {
    response: { result: [...mockNonExamplesDB], count: 2 },
  });
  fetchMock.modifyRoute(getDatabaseWithNameFilterMockUrl, {
    response: { result: [], count: 0 },
  });
  resetUseSelectorMock();
  render(<RightMenu {...mockedProps} />, {
    useRedux: true,
    useQueryParams: true,
    useRouter: true,
    useTheme: true,
  });
  const dropdown = screen.getByTestId('new-dropdown-icon');
  await userEvent.hover(dropdown);
  const dataMenu = await screen.findByText(dropdownItems[0].label);
  await userEvent.hover(dataMenu);
  expect(await screen.findByText('Connect database')).toBeInTheDocument();
  expect(screen.queryByText('Create dataset')).not.toBeInTheDocument();
});

test('If more than just examples DB exist we must show the Create dataset option', async () => {
  const mockedProps = createProps();
  fetchMock.modifyRoute(getDatabaseWithFileFiterMockUrl, {
    response: { result: [...mockNonExamplesDB], count: 2 },
  });
  fetchMock.modifyRoute(getDatabaseWithNameFilterMockUrl, {
    response: { result: [...mockNonExamplesDB], count: 2 },
  });
  resetUseSelectorMock();
  render(<RightMenu {...mockedProps} />, {
    useRedux: true,
    useQueryParams: true,
    useRouter: true,
    useTheme: true,
  });
  const dropdown = screen.getByTestId('new-dropdown-icon');
  await userEvent.hover(dropdown);
  const dataMenu = await screen.findByText(dropdownItems[0].label);
  await userEvent.hover(dataMenu);
  expect(await screen.findByText('Create dataset')).toBeInTheDocument();
  expect(screen.queryByText('Connect database')).not.toBeInTheDocument();
});

const openDataMenu = async () => {
  await userEvent.hover(screen.getByTestId('new-dropdown-icon'));
  await userEvent.hover(await screen.findByText(dropdownItems[0].label));
};

const renderMenu = () =>
  render(<RightMenu {...createProps()} />, {
    useRedux: true,
    useQueryParams: true,
    useRouter: true,
    useTheme: true,
  });

test('with semantic layers on, "+ > Data > Connect data" opens the shared picker', async () => {
  mockIsFeatureEnabled.mockImplementation(
    flag => flag === ('SEMANTIC_LAYERS' as FeatureFlag),
  );
  resetUseSelectorMock([
    ['can_read', 'Database'],
    ['can_read', 'SemanticLayer'],
    ['can_write', 'SemanticLayer'],
  ]);
  renderMenu();
  await openDataMenu();
  await userEvent.click(await screen.findByText('Connect data'));
  expect(screen.queryByText('Connect database')).not.toBeInTheDocument();
  const modal = await screen.findByTestId('database-modal');
  expect(modal).toHaveAttribute('data-kind', 'connection');
  expect(modal).toHaveAttribute('data-databases', 'true');
  expect(modal).toHaveAttribute('data-semantic-layers', 'true');
});

test('database write without database read offers only semantic layers, like the list page', async () => {
  mockIsFeatureEnabled.mockImplementation(
    flag => flag === ('SEMANTIC_LAYERS' as FeatureFlag),
  );
  resetUseSelectorMock([
    ['can_read', 'SemanticLayer'],
    ['can_write', 'SemanticLayer'],
  ]);
  renderMenu();
  await openDataMenu();
  await userEvent.click(await screen.findByText('Connect data'));
  const modal = await screen.findByTestId('database-modal');
  expect(modal).toHaveAttribute('data-databases', 'false');
  expect(modal).toHaveAttribute('data-semantic-layers', 'true');
});

test('a semantic-layer-only writer gets "Connect data" with only semantic layers', async () => {
  mockIsFeatureEnabled.mockImplementation(
    flag => flag === ('SEMANTIC_LAYERS' as FeatureFlag),
  );
  resetUseSelectorMock(
    [
      ['can_read', 'SemanticLayer'],
      ['can_write', 'SemanticLayer'],
    ],
    false,
  );
  renderMenu();
  await openDataMenu();
  await userEvent.click(await screen.findByText('Connect data'));
  const modal = await screen.findByTestId('database-modal');
  expect(modal).toHaveAttribute('data-databases', 'false');
  expect(modal).toHaveAttribute('data-semantic-layers', 'true');
});

test('a semantic layer connected from the navbar refreshes the Data connections list', async () => {
  mockIsFeatureEnabled.mockImplementation(
    flag => flag === ('SEMANTIC_LAYERS' as FeatureFlag),
  );
  resetUseSelectorMock([
    ['can_read', 'SemanticLayer'],
    ['can_write', 'SemanticLayer'],
  ]);
  renderMenu();
  await openDataMenu();
  await userEvent.click(await screen.findByText('Connect data'));
  await userEvent.click(await screen.findByText('layer connected'));
  await waitFor(() =>
    expect(window.location.search).toContain('databaseAdded=1'),
  );
});

test('"Connect data" stays available once databases exist, for semantic layers', async () => {
  mockIsFeatureEnabled.mockImplementation(
    flag => flag === ('SEMANTIC_LAYERS' as FeatureFlag),
  );
  fetchMock.modifyRoute(getDatabaseWithNameFilterMockUrl, {
    response: { result: [...mockNonExamplesDB], count: 2 },
  });
  resetUseSelectorMock([
    ['can_read', 'SemanticLayer'],
    ['can_write', 'SemanticLayer'],
  ]);
  renderMenu();
  await openDataMenu();
  expect(await screen.findByText('Create dataset')).toBeInTheDocument();
  expect(screen.getByText('Connect data')).toBeInTheDocument();
});

test('with semantic layers on but no semantic layer write access, the item still connects a database', async () => {
  mockIsFeatureEnabled.mockImplementation(
    flag => flag === ('SEMANTIC_LAYERS' as FeatureFlag),
  );
  resetUseSelectorMock([['can_read', 'Database']]);
  renderMenu();
  await openDataMenu();
  await userEvent.click(await screen.findByText('Connect database'));
  expect(screen.queryByText('Connect data')).not.toBeInTheDocument();
  expect(await screen.findByTestId('database-modal')).toHaveAttribute(
    'data-semantic-layers',
    'false',
  );
});

test('with semantic layers on, database write without database read gets no "Connect database"', async () => {
  mockIsFeatureEnabled.mockImplementation(
    flag => flag === ('SEMANTIC_LAYERS' as FeatureFlag),
  );
  resetUseSelectorMock();
  renderMenu();
  await openDataMenu();
  expect(await screen.findByText('Upload CSV to database')).toBeInTheDocument();
  expect(screen.queryByText('Connect database')).not.toBeInTheDocument();
  expect(screen.queryByText('Connect data')).not.toBeInTheDocument();
});

test('with semantic layers off, semantic layer writers see no "Connect data"', async () => {
  resetUseSelectorMock([
    ['can_read', 'SemanticLayer'],
    ['can_write', 'SemanticLayer'],
  ]);
  renderMenu();
  await openDataMenu();
  expect(await screen.findByText('Connect database')).toBeInTheDocument();
  expect(screen.queryByText('Connect data')).not.toBeInTheDocument();
});

test('If there is a DB with allow_file_upload set as True the option should be enabled', async () => {
  const mockedProps = createProps();
  fetchMock.get(
    'glob:*api/v1/database/?q=(filters:!((col:allow_file_upload,opr:upload_is_enabled,value:!t)))',
    { result: [...mockNonExamplesDB], count: 2 },
  );
  fetchMock.get(
    'glob:*api/v1/database/?q=(filters:!((col:database_name,opr:neq,value:examples)))',
    { result: [...mockNonExamplesDB], count: 2 },
  );
  resetUseSelectorMock();
  render(<RightMenu {...mockedProps} />, {
    useRedux: true,
    useQueryParams: true,
    useRouter: true,
    useTheme: true,
  });
  const dropdown = screen.getByTestId('new-dropdown-icon');
  await userEvent.hover(dropdown);
  const dataMenu = await screen.findByText(dropdownItems[0].label);
  await userEvent.hover(dataMenu);
  const csvMenu = await screen.findByText('Upload CSV to database');
  expect(csvMenu).toBeInTheDocument();
  expect(
    await screen.findByText('Upload Excel to database'),
  ).toBeInTheDocument();

  expect(csvMenu).not.toHaveAttribute('aria-disabled', 'true');
});

test('If there is NOT a DB with allow_file_upload set as True the option should be disabled', async () => {
  const mockedProps = createProps();
  fetchMock.get(
    'glob:*api/v1/database/?q=(filters:!((col:allow_file_upload,opr:upload_is_enabled,value:!t)))',
    { result: [], count: 0 },
  );
  fetchMock.get(
    'glob:*api/v1/database/?q=(filters:!((col:database_name,opr:neq,value:examples)))',
    { result: [...mockNonExamplesDB], count: 2 },
  );
  resetUseSelectorMock();
  render(<RightMenu {...mockedProps} />, {
    useRedux: true,
    useQueryParams: true,
    useRouter: true,
    useTheme: true,
  });
  const dropdown = screen.getByTestId('new-dropdown-icon');
  await userEvent.hover(dropdown);
  const dataMenu = await screen.findByText(dropdownItems[0].label);
  await userEvent.hover(dataMenu);
  const csvMenu = await screen.findByText('Upload CSV to database');
  expect(csvMenu).toBeInTheDocument();
  expect(csvMenu.closest('li[role="menuitem"]')).toHaveAttribute(
    'aria-disabled',
    'true',
  );
});

test('renders the down-chevron caret icon on the "+" and Settings dropdowns, not the caret glyph (regression #43531)', async () => {
  const mockedProps = createProps();
  resetUseSelectorMock();
  render(<RightMenu {...mockedProps} />, {
    useRedux: true,
    useQueryParams: true,
    useRouter: true,
    useTheme: true,
  });

  const newDropdownIcon = screen.getByTestId('new-dropdown-icon');
  const newCaret = newDropdownIcon
    .closest('li')
    ?.querySelector('.ant-menu-item-icon');
  expect(newCaret).toHaveClass('anticon-down');
  expect(newCaret?.querySelector('svg')).toHaveAttribute('data-icon', 'down');

  const settings = await screen.findByText(/Settings/i);
  const settingsCaret = settings
    .closest('li')
    ?.querySelector('.ant-menu-item-icon');
  expect(settingsCaret).toHaveClass('anticon-down');
  expect(settingsCaret?.querySelector('svg')).toHaveAttribute(
    'data-icon',
    'down',
  );
});

test('Logs out and clears local storage item redux', async () => {
  const mockedProps = createProps();
  resetUseSelectorMock();
  render(<RightMenu {...mockedProps} />, {
    useRedux: true,
    useQueryParams: true,
    useRouter: true,
    useTheme: true,
  });

  // Set items in local and session storage to test if they get cleared
  localStorage.setItem('redux', JSON.stringify({ test: 'test' }));
  localStorage.setItem('dashboard__native_filters__1__2', '{}');
  sessionStorage.setItem('login_attempted', 'true');
  expect(localStorage.getItem('redux')).not.toBeNull();
  expect(sessionStorage.getItem('login_attempted')).not.toBeNull();

  // Mock the Cache API so we can assert the namespaced store is purged.
  const cacheGlobal = global as unknown as { caches?: CacheStorage };
  const priorCaches = cacheGlobal.caches;
  const deleteMock = jest.fn().mockResolvedValue(true);
  cacheGlobal.caches = { delete: deleteMock } as unknown as CacheStorage;

  try {
    await userEvent.hover(await screen.findByText(/Settings/i));

    // Simulate user clicking the logout button
    const logoutButton = await screen.findByText('Logout');
    await userEvent.click(logoutButton);

    // Wait for local and session storage to be cleared
    await waitFor(() => {
      expect(localStorage.getItem('redux')).toBeNull();
      expect(sessionStorage.getItem('login_attempted')).toBeNull();
    });
    // Saved dashboard filter selections don't outlive the session.
    expect(localStorage.getItem('dashboard__native_filters__1__2')).toBeNull();
    // The namespaced Cache API store is purged on logout.
    expect(deleteMock).toHaveBeenCalledWith(CACHE_KEY);
  } finally {
    // Restore the global so an early assertion failure cannot leak the mock
    // into other tests.
    if (priorCaches === undefined) {
      delete cacheGlobal.caches;
    } else {
      cacheGlobal.caches = priorCaches;
    }
  }
});

test('shows logout button when not embedded', async () => {
  mockIsEmbedded.mockReturnValue(false);
  mockIsFeatureEnabled.mockReturnValue(false);
  resetUseSelectorMock();
  render(<RightMenu {...createProps()} />, {
    useRedux: true,
    useQueryParams: true,
    useRouter: true,
    useTheme: true,
  });

  await userEvent.hover(await screen.findByText(/Settings/i));
  expect(await screen.findByText('Logout')).toBeInTheDocument();
});

test('shows logout button when embedded but flag is disabled', async () => {
  mockIsEmbedded.mockReturnValue(true);
  mockIsFeatureEnabled.mockReturnValue(false);
  resetUseSelectorMock();
  render(<RightMenu {...createProps()} />, {
    useRedux: true,
    useQueryParams: true,
    useRouter: true,
    useTheme: true,
  });

  await userEvent.hover(await screen.findByText(/Settings/i));
  expect(await screen.findByText('Logout')).toBeInTheDocument();
});

test('shows logout button when not embedded even if flag is enabled', async () => {
  mockIsEmbedded.mockReturnValue(false);
  mockIsFeatureEnabled.mockImplementation(
    (flag: FeatureFlag) => flag === FeatureFlag.DisableEmbeddedSupersetLogout,
  );
  resetUseSelectorMock();
  render(<RightMenu {...createProps()} />, {
    useRedux: true,
    useQueryParams: true,
    useRouter: true,
    useTheme: true,
  });

  await userEvent.hover(await screen.findByText(/Settings/i));
  expect(await screen.findByText('Logout')).toBeInTheDocument();
});

test('hides logout button when embedded and flag is enabled', async () => {
  mockIsEmbedded.mockReturnValue(true);
  mockIsFeatureEnabled.mockImplementation(
    (flag: FeatureFlag) => flag === FeatureFlag.DisableEmbeddedSupersetLogout,
  );
  resetUseSelectorMock();
  render(<RightMenu {...createProps()} />, {
    useRedux: true,
    useQueryParams: true,
    useRouter: true,
    useTheme: true,
  });

  await userEvent.hover(await screen.findByText(/Settings/i));
  expect(screen.queryByText('Logout')).not.toBeInTheDocument();
});

test('Info link href is single-prefixed under subdirectory deployment', async () => {
  // Backend emits a bare leading-slash path (`/user_info/` or `/users/userinfo/`).
  // RightMenu wraps it with ensureAppRoot, which reads applicationRoot()
  // dynamically. Under SUPERSET_APP_ROOT=/superset the rendered href must
  // be exactly `/superset/users/userinfo/` — not `/users/userinfo/` (no
  // prefix → 404) or `/superset/superset/users/userinfo/` (double prefix).
  const applicationRootSpy = jest
    .spyOn(getBootstrapData, 'applicationRoot')
    .mockReturnValue('/superset');

  try {
    resetUseSelectorMock();
    render(<RightMenu {...createProps()} />, {
      useRedux: true,
      useQueryParams: true,
      useRouter: true,
      useTheme: true,
    });

    await userEvent.hover(await screen.findByText(/Settings/i));
    const infoLink = await screen.findByText('Info');
    expect(infoLink.closest('a')).toHaveAttribute(
      'href',
      '/superset/users/userinfo/',
    );
  } finally {
    applicationRootSpy.mockRestore();
  }
});

test('Logout link href is single-prefixed under subdirectory deployment', async () => {
  // The logout URL is built by Flask-AppBuilder's get_url_for_logout, which
  // is SCRIPT_NAME-aware and returns `/superset/logout/` under app_root.
  // The frontend then routes it through ensureAppRoot, whose idempotence
  // contract (see pathUtils.parity.test.ts) must prevent doubling.
  const applicationRootSpy = jest
    .spyOn(getBootstrapData, 'applicationRoot')
    .mockReturnValue('/superset');

  try {
    const props = createProps();
    // Mirror the SCRIPT_NAME-prefixed value the backend would emit under
    // APPLICATION_ROOT=/superset.
    props.navbarRight.user_logout_url = '/superset/logout/';
    resetUseSelectorMock();
    render(<RightMenu {...props} />, {
      useRedux: true,
      useQueryParams: true,
      useRouter: true,
      useTheme: true,
    });

    await userEvent.hover(await screen.findByText(/Settings/i));
    const logoutLink = await screen.findByText('Logout');
    expect(logoutLink.closest('a')).toHaveAttribute(
      'href',
      '/superset/logout/',
    );
  } finally {
    applicationRootSpy.mockRestore();
  }
});

function setupMobileConsumptionMode() {
  const restoreMatchMedia = mockMobileMatchMedia();
  mockIsFeatureEnabled.mockImplementation(
    (flag: FeatureFlag) => flag === FeatureFlag.MobileConsumptionMode,
  );
  return restoreMatchMedia;
}

test('renders a hamburger menu instead of the desktop nav, and opens a drawer on click', async () => {
  const restoreMatchMedia = setupMobileConsumptionMode();
  try {
    const mockedProps = createProps();
    resetUseSelectorMock();
    render(<RightMenu {...mockedProps} />, {
      useRedux: true,
      useRouter: true,
      useQueryParams: true,
      useTheme: true,
    });

    // The desktop horizontal menu never mounts on mobile.
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();

    const hamburger = await screen.findByRole('button', { name: 'Menu' });
    await userEvent.click(hamburger);

    expect(await screen.findByRole('dialog')).toBeInTheDocument();
  } finally {
    restoreMatchMedia();
  }
});

test.each([
  ['no Manage', [], true, 1],
  ['no admission', [], false, 0],
  ['missing bootstrap flag', [], undefined, 0],
  [
    'Manage without archive',
    [{ name: 'Manage', label: 'Manage', childs: [] }],
    true,
    1,
  ],
  [
    'existing translated archive',
    [
      {
        name: 'Manage',
        label: 'Gestion',
        childs: [
          {
            name: 'Recently Archived',
            label: 'Archives récentes',
            url: '/archived/',
          },
        ],
      },
    ],
    true,
    1,
  ],
])('archive fallback: %s', async (_name, settings, admitted, count) => {
  resetUseSelectorMock();
  const props = createProps();
  props.settings = settings;
  props.navbarRight = {
    ...props.navbarRight,
    can_access_recently_archived: admitted,
  };
  render(<RightMenu {...props} />, {
    useRedux: true,
    useQueryParams: true,
    useRouter: true,
    useTheme: true,
  });
  await userEvent.hover(await screen.findByText('Settings'));
  await screen.findByText('Info');
  const archiveLinks = screen
    .queryAllByRole('link')
    .filter(link => link.getAttribute('href') === '/archived/');
  expect(archiveLinks).toHaveLength(count);
});

test('archive fallback respects the application root', async () => {
  const rootSpy = jest
    .spyOn(getBootstrapData, 'applicationRoot')
    .mockReturnValue('/analytics');
  try {
    resetUseSelectorMock();
    const props = createProps();
    props.navbarRight = {
      ...props.navbarRight,
      can_access_recently_archived: true,
    };
    render(<RightMenu {...props} />, {
      useRedux: true,
      useQueryParams: true,
      useRouter: true,
      useTheme: true,
    });
    await userEvent.hover(await screen.findByText('Settings'));
    expect(
      await screen.findByRole('link', { name: 'Recently Archived' }),
    ).toHaveAttribute('href', '/analytics/archived/');
  } finally {
    rootSpy.mockRestore();
  }
});

test('a contributed Settings item that runs a command runs it when clicked', async () => {
  // A render-level test on purpose. The data transform in `Menu.tsx` sets
  // `onClick` on this child, and for a while this menu built only
  // `{key, label}` from it -- so the item rendered as `href=""`, which
  // reloads the page and never runs the command. A transform-level test
  // cannot see that, because the transform was right.
  const ran = jest.fn();
  const mockedProps = createProps();
  resetUseSelectorMock();

  render(
    <RightMenu
      {...mockedProps}
      settings={[
        {
          label: 'Manage',
          name: 'Manage',
          childs: [
            {
              label: 'Run the thing',
              name: 'extension:acme.tools.run',
              onClick: ran,
            },
          ],
        },
      ]}
    />,
    { useRedux: true, useRouter: true, useQueryParams: true, useTheme: true },
  );

  await userEvent.hover(await screen.findByText(/Settings/i));
  const item = await screen.findByText('Run the thing');
  // No address: an anchor here would be the bug this test exists for.
  expect(item.closest('a')).toBeNull();

  await userEvent.click(item);
  await waitFor(() => expect(ran).toHaveBeenCalledTimes(1));
});

test('a contributed Settings item that opens a page still renders as a link', async () => {
  // The other half: a page must keep a real `href` so middle-click and
  // open-in-new-tab work.
  const mockedProps = createProps();
  resetUseSelectorMock();

  render(
    <RightMenu
      {...mockedProps}
      settings={[
        {
          label: 'Manage',
          name: 'Manage',
          childs: [
            {
              label: 'Review queue',
              name: 'extension:acme.tools.queue',
              url: '/extensions/pages/acme.tools.queue',
            },
          ],
        },
      ]}
    />,
    { useRedux: true, useRouter: true, useQueryParams: true, useTheme: true },
  );

  await userEvent.hover(await screen.findByText(/Settings/i));
  const item = await screen.findByText('Review queue');
  expect(item.closest('a')).not.toBeNull();
});

test("a host Settings entry's Font Awesome class name never renders as text", async () => {
  // The same defect as the navbar's, one file over. Superset's own Settings
  // entries carry FA class names from FAB -- `fa-puzzle-piece`, `fa-css3`,
  // `fa-palette`, `fa-clock-o` in `initialization` -- and this dropdown is
  // built by `buildSettingsMenuItems` here, not by `Menu.tsx`'s
  // `buildMenuItem`. Guarding only one of the two is how it shipped twice.
  const mockedProps = createProps();
  resetUseSelectorMock();

  render(
    <RightMenu
      {...mockedProps}
      settings={[
        {
          label: 'Manage',
          name: 'Manage',
          childs: [
            {
              label: 'CSS Templates',
              name: 'CSS Templates',
              icon: 'fa-css3',
              url: '/csstemplatemodelview/list/',
            },
          ],
        },
      ]}
    />,
    { useRedux: true, useRouter: true, useQueryParams: true, useTheme: true },
  );

  await userEvent.hover(await screen.findByText(/Settings/i));
  const item = await screen.findByText('CSS Templates');
  const group = item.closest('.ant-menu-item-group') ?? item.parentElement;
  expect(group?.textContent ?? '').not.toMatch(/fa-/);
});

const disposables: Array<{ dispose: () => void }> = [];

afterEach(() => {
  disposables.forEach(d => d.dispose());
  disposables.length = 0;
});

const renderRightMenu = () => {
  resetUseSelectorMock();
  render(<RightMenu {...createProps()} />, {
    useRedux: true,
    useQueryParams: true,
    useRouter: true,
    useTheme: true,
  });
};

test('contributes nothing to the navigation bar by default', async () => {
  renderRightMenu();

  expect(await screen.findByText('Settings')).toBeInTheDocument();
  expect(screen.queryByText('Contributed control')).not.toBeInTheDocument();
});

test('renders a view registered at navbar.right', async () => {
  disposables.push(
    views.registerView(
      { id: 'acme.reviews.navbar', name: 'Reviews' },
      ViewLocations.navbar.right,
      () => <span>Contributed control</span>,
    ),
  );

  renderRightMenu();

  expect(await screen.findByText('Contributed control')).toBeInTheDocument();
});

test('a view registered after the first render still appears', async () => {
  renderRightMenu();
  expect(await screen.findByText('Settings')).toBeInTheDocument();
  expect(screen.queryByText('Contributed control')).not.toBeInTheDocument();

  act(() => {
    disposables.push(
      views.registerView(
        { id: 'acme.reviews.navbar', name: 'Reviews' },
        ViewLocations.navbar.right,
        () => <span>Contributed control</span>,
      ),
    );
  });

  expect(await screen.findByText('Contributed control')).toBeInTheDocument();
});

test('falls back to unknown values in the telemetry pixel when version details are blank', async () => {
  resetUseSelectorMock();
  const props = createProps();
  render(
    <RightMenu
      {...props}
      navbarRight={{
        ...props.navbarRight,
        user_is_anonymous: true,
        version_string: '',
        version_sha: '',
        build_number: undefined,
      }}
    />,
    { useRedux: true, useRouter: true, useQueryParams: true, useTheme: true },
  );
  await waitFor(() => {
    const src = document
      .querySelector('img[src^="https://static.scarf.sh/"]')
      ?.getAttribute('src');
    expect(src).toContain('version=unknownVersion');
    expect(src).toContain('sha=unknownSHA');
    expect(src).toContain('build=unknownBuild');
  });
});

const renderWithBlankVersion = (showWatermark: boolean) => {
  resetUseSelectorMock();
  const props = createProps();
  return render(
    <RightMenu
      {...props}
      navbarRight={{
        ...props.navbarRight,
        show_watermark: showWatermark,
        version_string: '',
        version_sha: '',
        build_number: undefined,
      }}
    />,
    { useRedux: true, useRouter: true, useQueryParams: true, useTheme: true },
  );
};

test('keeps the About group for the watermark line when version details are blank', async () => {
  renderWithBlankVersion(true);
  await userEvent.hover(await screen.findByText(/Settings/i));
  expect(await screen.findByText('About')).toBeInTheDocument();
  const watermark = await screen.findByText(/Powered by Apache Superset/);
  expect(watermark).toHaveTextContent(/^Powered by Apache Superset$/);
});

test('leaves the About group out when it would have no lines', async () => {
  renderWithBlankVersion(false);
  await userEvent.hover(await screen.findByText(/Settings/i));
  expect(await screen.findByText('Logout')).toBeInTheDocument();
  expect(screen.queryByText('About')).not.toBeInTheDocument();
  expect(
    screen.queryByText(/Powered by Apache Superset/),
  ).not.toBeInTheDocument();
});

test('lists the watermark line and the version details together in the About group', async () => {
  resetUseSelectorMock();
  const props = createProps();
  render(
    <RightMenu
      {...props}
      navbarRight={{ ...props.navbarRight, show_watermark: true }}
    />,
    { useRedux: true, useRouter: true, useQueryParams: true, useTheme: true },
  );
  await userEvent.hover(await screen.findByText(/Settings/i));
  const about = await screen.findByText(/Powered by Apache Superset/);
  expect(about).toHaveTextContent('Version: 1.0.0');
  expect(about).toHaveTextContent('SHA: randomSHA');
  expect(about).toHaveTextContent('Build: randomBuildNumber');
});
