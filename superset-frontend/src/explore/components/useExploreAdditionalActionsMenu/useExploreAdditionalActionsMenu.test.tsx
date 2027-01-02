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
import { ComponentType } from 'react';
import { FeatureFlag } from '@superset-ui/core';
import { TableColumnConfig } from '@superset-ui/chart-controls';
import { render, screen, waitFor } from 'spec/helpers/testing-library';
import userEvent from '@testing-library/user-event';
import downloadAsImage from 'src/utils/downloadAsImage';
import downloadAsPdf from 'src/utils/downloadAsPdf';
import exportPivotExcel from 'src/utils/downloadAsPivotExcel';
import {
  useExploreAdditionalActionsMenu,
  getExportScreenshotMenuItems,
  escapeCsvValue,
} from './index';
import * as exploreUtils from 'src/explore/exploreUtils';
import { Slice } from 'src/types/Chart';
import { chart } from 'src/components/Chart/chartReducer';

jest.mock('src/explore/exploreUtils', () => ({
  __esModule: true,
  ...jest.requireActual('src/explore/exploreUtils'),
  exportChart: jest.fn(),
  getChartKey: jest.fn(() => 'test_chart_key'),
}));

jest.mock('src/utils/downloadAsImage', () => ({
  __esModule: true,
  default: jest.fn(() => jest.fn()),
}));
jest.mock('src/utils/downloadAsPdf', () => ({
  __esModule: true,
  default: jest.fn(() => jest.fn()),
}));
jest.mock('src/utils/downloadAsPivotExcel', () => ({
  __esModule: true,
  default: jest.fn(),
}));

const mockXlsxWriteFile = jest.fn();
jest.mock('xlsx', () => {
  const actual = jest.requireActual('xlsx');
  return {
    __esModule: true,
    ...actual,
    default: { ...actual, writeFile: mockXlsxWriteFile },
  };
});

const mockDownloadAsImage = downloadAsImage as jest.MockedFunction<
  typeof downloadAsImage
>;
const mockDownloadAsPdf = downloadAsPdf as jest.MockedFunction<
  typeof downloadAsPdf
>;

const mockExportChart = exploreUtils.exportChart as jest.Mock;

const mockAddDangerToast = jest.fn();
const mockAddWarningToast = jest.fn();
jest.mock('src/components/MessageToasts/withToasts', () => ({
  __esModule: true,
  default: (component: ComponentType) => component,
  useToasts: () => ({
    addDangerToast: mockAddDangerToast,
    addSuccessToast: jest.fn(),
    addWarningToast: mockAddWarningToast,
  }),
}));

jest.mock('src/logger/actions', () => ({
  logEvent: jest.fn(() => ({ type: 'LOG_EVENT' })),
}));

jest.mock('@superset-ui/core', () => ({
  ...jest.requireActual('@superset-ui/core'),
  getChartMetadataRegistry: jest.fn(() => ({
    get: jest.fn(() => ({ behaviors: ['EXPORT_CURRENT_VIEW'] })),
  })),
}));

jest.mock('src/utils/getBootstrapData', () => ({
  __esModule: true,
  default: jest.fn(() => ({
    common: {
      user_subjects: [1],
    },
  })),
}));

const defaultProps = {
  latestQueryFormData: {
    datasource: '1__table',
    viz_type: 'pivot_table_v2',
  },
  canDownloadCSV: true,
  slice: { slice_id: 1, slice_name: 'Test Chart' } as unknown as Slice,
  ownState: {},
  dashboards: [],
  onOpenInEditor: jest.fn(),
  onOpenPropertiesModal: jest.fn(),
  showReportModal: jest.fn(),
  setCurrentReportDeleting: jest.fn(),
};

type TestComponentProps = Omit<typeof defaultProps, 'latestQueryFormData'> & {
  latestQueryFormData: typeof defaultProps.latestQueryFormData & {
    query_mode?: string;
    column_config?: Record<string, TableColumnConfig>;
  };
};
type HookParams = Parameters<typeof useExploreAdditionalActionsMenu>;

const TestComponent = (props: TestComponentProps) => {
  const [menu] = useExploreAdditionalActionsMenu(
    props.latestQueryFormData as HookParams[0],
    props.canDownloadCSV,
    props.slice as HookParams[2],
    props.onOpenInEditor,
    props.onOpenPropertiesModal,
    props.ownState as HookParams[5],
    props.dashboards as HookParams[6],
    props.showReportModal,
    props.setCurrentReportDeleting,
  );

  return <div>{menu}</div>;
};

test.each(['aggregate', 'raw', 'tree'])(
  'Table V2 %s Export Current View availability',
  async queryMode => {
    render(
      <TestComponent
        {...defaultProps}
        latestQueryFormData={{
          datasource: '1__table',
          viz_type: 'ag-grid-table',
          query_mode: queryMode,
        }}
      />,
      { useRedux: true },
    );
    expect(await screen.findByText('Data Export Options')).toBeInTheDocument();
    await userEvent.hover(screen.getByText('Data Export Options'));
    await screen.findByText('Export All Data');
    if (queryMode === 'tree')
      expect(screen.queryByText('Export Current View')).not.toBeInTheDocument();
    else
      expect(
        await screen.findByText('Export Current View'),
      ).toBeInTheDocument();
  },
);

const viewQueryUser = {
  userId: 1,
  username: 'viewer',
  permissions: {},
  roles: { Viewer: [['can_view_query', 'Dashboard']] },
};

test.each([
  { name: 'with', user: viewQueryUser, shown: true },
  {
    name: 'without',
    user: {
      ...viewQueryUser,
      roles: { Viewer: [['can_explore', 'Superset']] },
    },
    shown: false,
  },
])(
  'View query and Run in SQL Lab are offered $name can_view_query',
  async ({ user, shown }) => {
    render(<TestComponent {...defaultProps} />, {
      useRedux: true,
      initialState: { user, explore: {} },
    });
    // Anchor on an entry every user gets, so the absence checks below run
    // against a rendered menu.
    expect(await screen.findByText('Data Export Options')).toBeInTheDocument();
    if (shown) {
      expect(screen.getByText('View query')).toBeInTheDocument();
      expect(screen.getByText('Run in SQL Lab')).toBeInTheDocument();
    } else {
      expect(screen.queryByText('View query')).not.toBeInTheDocument();
      expect(screen.queryByText('Run in SQL Lab')).not.toBeInTheDocument();
    }
  },
);

test('View query uses the saved Explore chart when form data omits slice_id', async () => {
  const request = '-- SQL\nSELECT saved_explore_chart';
  render(
    <TestComponent
      {...defaultProps}
      latestQueryFormData={{
        datasource: '12__semantic_view',
        viz_type: 'table',
      }}
    />,
    {
      useRedux: true,
      initialState: {
        explore: {},
        user: viewQueryUser,
        charts: {
          0: {
            ...chart,
            queriesResponse: [{ query: '-- SQL\nSELECT unrelated' }],
          },
          1: { ...chart, id: 1, queriesResponse: [{ query: request }] },
        },
      },
    },
  );
  await userEvent.click(await screen.findByText('View query'));
  await waitFor(() =>
    expect(screen.getByRole('dialog').querySelector('pre')?.textContent).toBe(
      request,
    ),
  );
});

beforeEach(() => {
  jest.clearAllMocks();
  mockExportChart.mockResolvedValue(undefined);
});

test('hides Edit chart properties from a user who is not an owner/editor of the chart (regression #38884)', async () => {
  render(
    <TestComponent
      {...defaultProps}
      slice={
        {
          slice_id: 1,
          slice_name: 'Test Chart',
          editors: [2],
        } as unknown as Slice
      }
    />,
    { useRedux: true },
  );

  expect(await screen.findByText('Data Export Options')).toBeInTheDocument();
  expect(screen.queryByText('Edit chart properties')).not.toBeInTheDocument();
});

test('shows Edit chart properties for a chart editor with chart write permission', async () => {
  render(
    <TestComponent
      {...defaultProps}
      slice={
        {
          slice_id: 1,
          slice_name: 'Test Chart',
          editors: [1],
        } as unknown as Slice
      }
    />,
    { useRedux: true, initialState: { explore: { can_add: true } } },
  );

  expect(await screen.findByText('Data Export Options')).toBeInTheDocument();
  expect(screen.getByText('Edit chart properties')).toBeInTheDocument();
});

test('hides Edit chart properties from a chart editor lacking chart write permission', async () => {
  render(
    <TestComponent
      {...defaultProps}
      slice={
        {
          slice_id: 1,
          slice_name: 'Test Chart',
          editors: [1],
        } as unknown as Slice
      }
    />,
    { useRedux: true, initialState: { explore: { can_add: false } } },
  );

  expect(await screen.findByText('Data Export Options')).toBeInTheDocument();
  expect(screen.queryByText('Edit chart properties')).not.toBeInTheDocument();
});

test('escapeCsvValue neutralizes spreadsheet formula prefixes', () => {
  // Mirrors superset/utils/csv.py escape_value so the client-built
  // "Current View" CSV cannot ship live formulas (CSV injection).
  expect(escapeCsvValue('=HYPERLINK("https://attacker.example")')).toBe(
    `"'=HYPERLINK(""https://attacker.example"")"`,
  );
  expect(escapeCsvValue('@SUM(1+1)')).toBe(`'@SUM(1+1)`);
  expect(escapeCsvValue('+cmd')).toBe(`'+cmd`);
  expect(escapeCsvValue('%x')).toBe(`'%x`);
  expect(escapeCsvValue('\t=1+1')).toBe(`'\t=1+1`);
  expect(escapeCsvValue('  =1+1')).toBe(`'  =1+1`);
  expect(escapeCsvValue('=cmd|calc')).toBe(`'=cmd\\|calc`);
});

test('escapeCsvValue escapes pre-existing backslashes before escaping pipes', () => {
  // A literal backslash sitting next to a pipe must not be left as-is: if it
  // were, the escaped output (`\|`) would be indistinguishable from an
  // escaped pipe, so a downstream unescaper couldn't recover the original
  // value. Escaping backslashes first keeps the two cases unambiguous.
  expect(escapeCsvValue('=cmd\\|calc')).toBe(`'=cmd\\\\\\|calc`);
});

test('escapeCsvValue RFC-4180-quotes a value containing a bare carriage return', () => {
  // A raw \r inside a cell can be read as a record separator by some CSV
  // consumers, so it must trigger outer quoting the same way \n does, even
  // when it also triggered the formula-prefix guard above.
  expect(escapeCsvValue('\r=1+1')).toBe(`"'\r=1+1"`);
});

test('escapeCsvValue keeps ordinary values intact', () => {
  expect(escapeCsvValue('regular text')).toBe('regular text');
  expect(escapeCsvValue('-12.5')).toBe('-12.5');
  expect(escapeCsvValue(42)).toBe('42');
  expect(escapeCsvValue(null)).toBe('');
  expect(escapeCsvValue(undefined)).toBe('');
  expect(escapeCsvValue('a,b')).toBe(`"a,b"`);
  expect(escapeCsvValue('say "hi"')).toBe(`"say ""hi"""`);
});

test('shows 413 error toast when exportCSV fails with 413', async () => {
  mockExportChart.mockRejectedValue({ status: 413 });

  render(<TestComponent {...defaultProps} />, { useRedux: true });

  await userEvent.hover(await screen.findByText('Data Export Options'));
  await userEvent.hover(await screen.findByText('Export All Data'));
  await userEvent.click(await screen.findByText('Export to original .CSV'));

  await waitFor(() => {
    expect(mockAddDangerToast).toHaveBeenCalledWith(
      expect.stringMatching(/The chart data is too large to download/),
    );
  });
});

test('shows 413 error toast when exportCSVPivoted fails with 413', async () => {
  mockExportChart.mockRejectedValue({ status: 413 });

  render(<TestComponent {...defaultProps} />, { useRedux: true });

  await userEvent.hover(await screen.findByText('Data Export Options'));
  await userEvent.hover(await screen.findByText('Export All Data'));
  await userEvent.click(await screen.findByText('Export to pivoted .CSV'));

  await waitFor(() => {
    expect(mockAddDangerToast).toHaveBeenCalledWith(
      expect.stringMatching(/The chart data is too large to download/),
    );
  });
});

test('shows 413 error toast when Export Current View CSV server path fails with 413', async () => {
  mockExportChart.mockRejectedValue({ status: 413 });

  render(
    <TestComponent
      {...defaultProps}
      latestQueryFormData={{
        datasource: '1__table',
        viz_type: 'table',
      }}
      ownState={{}}
    />,
    { useRedux: true },
  );

  await userEvent.hover(await screen.findByText('Data Export Options'));
  await userEvent.hover(await screen.findByText('Export Current View'));
  await userEvent.click(await screen.findByText('Export to .CSV'));

  await waitFor(() => {
    expect(mockAddDangerToast).toHaveBeenCalledWith(
      expect.stringMatching(/The chart data is too large to download/),
    );
  });
});

test('Export Current View CSV takes the client path for a filter that matches zero rows, rather than falling back to an unfiltered backend export', async () => {
  global.URL.revokeObjectURL = jest.fn();

  render(
    <TestComponent
      {...defaultProps}
      latestQueryFormData={{
        datasource: '1__table',
        viz_type: 'table',
      }}
      ownState={{
        clientView: {
          rows: [],
          columns: [{ key: 'name', label: 'Name' }],
        },
      }}
    />,
    { useRedux: true },
  );

  await userEvent.hover(await screen.findByText('Data Export Options'));
  await userEvent.hover(await screen.findByText('Export Current View'));
  await userEvent.click(await screen.findByText('Export to .CSV'));

  // The client path builds and clicks a download link directly rather than
  // calling exportChart; asserting exportChart was never called is what
  // distinguishes it from the backend fallback path (which doesn't know
  // about the empty client-side filter and would export every row).
  await waitFor(() => {
    expect(mockExportChart).not.toHaveBeenCalled();
  });
});

const readBlob = (blob: Blob) =>
  new Promise<string>(resolve => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result as string);
    reader.readAsText(blob);
  });

test('Export Current View JSON keeps BigInt row values instead of throwing', async () => {
  const createObjectURL = jest.fn((_blob: Blob) => 'blob:current-view');
  global.URL.createObjectURL = createObjectURL;
  global.URL.revokeObjectURL = jest.fn();

  render(
    <TestComponent
      {...defaultProps}
      latestQueryFormData={{
        datasource: '1__table',
        viz_type: 'table',
      }}
      ownState={{
        clientView: {
          // json-bigint decodes integers above 2^53 as native BigInt values.
          rows: [{ id: 9007199254740993n }],
          columns: [{ key: 'id', label: 'ID' }],
        },
      }}
    />,
    { useRedux: true },
  );

  await userEvent.hover(await screen.findByText('Data Export Options'));
  await userEvent.hover(await screen.findByText('Export Current View'));
  await userEvent.click(await screen.findByText('Export to .JSON'));

  await waitFor(() => {
    expect(createObjectURL).toHaveBeenCalled();
  });
  const [[blob]] = createObjectURL.mock.calls;
  const text = await readBlob(blob);
  expect(JSON.parse(text).data).toEqual([{ id: '9007199254740993' }]);
  expect(mockExportChart).not.toHaveBeenCalled();
});

test('Export Current View Excel keeps two columns with the same header, in order', async () => {
  render(
    <TestComponent
      {...defaultProps}
      latestQueryFormData={{
        datasource: '1__table',
        viz_type: 'table',
      }}
      ownState={{
        clientView: {
          rows: [{ city: 'Oslo', 'Main total': 60, '# total': 78 }],
          columns: [
            { key: 'city', label: 'city' },
            { key: 'Main total', label: 'total' },
            { key: '# total', label: 'total' },
          ],
        },
      }}
    />,
    { useRedux: true },
  );

  await userEvent.hover(await screen.findByText('Data Export Options'));
  await userEvent.hover(await screen.findByText('Export Current View'));
  const items = await screen.findAllByText('Export to Excel');
  await userEvent.click(items[items.length - 1]);

  await waitFor(() => {
    expect(mockXlsxWriteFile).toHaveBeenCalled();
  });
  const { utils } = jest.requireActual('xlsx');
  const [[workbook]] = mockXlsxWriteFile.mock.calls;
  expect(
    utils.sheet_to_json(workbook.Sheets['Current View'], { header: 1 }),
  ).toEqual([
    ['city', 'total', 'total'],
    ['Oslo', 60, 78],
  ]);
  expect(mockExportChart).not.toHaveBeenCalled();
});

const exportCurrentView = async (
  item: string,
  columnConfig: Record<string, TableColumnConfig>,
) => {
  render(
    <TestComponent
      {...defaultProps}
      latestQueryFormData={{
        datasource: '1__table',
        viz_type: 'table',
        column_config: columnConfig,
      }}
      ownState={{
        clientView: {
          rows: [{ status: '<b>open</b>', sales: 10 }],
          columns: [
            { key: 'status', label: 'Status' },
            { key: 'sales', label: 'Sales' },
          ],
        },
      }}
    />,
    { useRedux: true },
  );
  await userEvent.hover(await screen.findByText('Data Export Options'));
  await userEvent.hover(await screen.findByText('Export Current View'));
  await userEvent.click(await screen.findByText(item));
};

test('Export Current View leaves columns that are not included in exports out of the CSV', async () => {
  const createObjectURL = jest.fn((_blob: Blob) => 'blob:current-view');
  global.URL.createObjectURL = createObjectURL;
  global.URL.revokeObjectURL = jest.fn();

  await exportCurrentView('Export to .CSV', {
    status: { includeInExport: false },
    sales: { visible: true },
  });

  await waitFor(() => expect(createObjectURL).toHaveBeenCalled());
  const [[blob]] = createObjectURL.mock.calls;
  expect(await readBlob(blob)).toBe('Sales\n10');
});

test('Export Current View leaves columns that are not included in exports out of the Excel file', async () => {
  await exportCurrentView('Export to Excel', {
    status: { includeInExport: false },
  });

  await waitFor(() => expect(mockXlsxWriteFile).toHaveBeenCalled());
  const { utils } = jest.requireActual('xlsx');
  const [[workbook]] = mockXlsxWriteFile.mock.calls;
  expect(
    utils.sheet_to_json(workbook.Sheets['Current View'], { header: 1 }),
  ).toEqual([['Sales'], [10]]);
});

test('Export Current View asks the server for the file when no displayed column is included in exports', async () => {
  await exportCurrentView('Export to .CSV', {
    status: { includeInExport: false },
    sales: { includeInExport: false },
  });

  await waitFor(() =>
    expect(mockExportChart).toHaveBeenCalledWith(
      expect.objectContaining({ resultType: 'results', resultFormat: 'csv' }),
    ),
  );
});

test('Export Current View keeps every column in the JSON', async () => {
  const createObjectURL = jest.fn((_blob: Blob) => 'blob:current-view');
  global.URL.createObjectURL = createObjectURL;
  global.URL.revokeObjectURL = jest.fn();

  await exportCurrentView('Export to .JSON', {
    status: { includeInExport: false },
  });

  await waitFor(() => expect(createObjectURL).toHaveBeenCalled());
  const [[blob]] = createObjectURL.mock.calls;
  expect(JSON.parse(await readBlob(blob)).data).toEqual([
    { status: '<b>open</b>', sales: 10 },
  ]);
});

const CHART_SELECTOR = '.panel-body .chart-container';
const SLICE_NAME = 'My chart';
const CHART_ID = 42;
const domEvent = {} as React.MouseEvent;

const buildScreenshotItems = () => {
  const setIsDropdownVisible = jest.fn();
  const dispatch = jest.fn();
  const addWarningToast = jest.fn();
  const items = getExportScreenshotMenuItems({
    chartSelector: CHART_SELECTOR,
    sliceName: SLICE_NAME,
    chartId: CHART_ID,
    theme: {} as any,
    setIsDropdownVisible,
    dispatch,
    submenuKey: 'export_png_submenu',
    transparentKey: 'export_png_transparent',
    solidKey: 'export_png_solid',
    pdfKey: 'export_pdf',
    addWarningToast,
  }) as any[];
  return { items, setIsDropdownVisible, dispatch, addWarningToast };
};

test('getExportScreenshotMenuItems builds the PNG submenu and PDF item with the provided keys', () => {
  const { items } = buildScreenshotItems();
  const [pngSubmenu, pdfItem] = items;

  expect(pngSubmenu.key).toBe('export_png_submenu');
  expect(pngSubmenu.children).toHaveLength(2);
  expect(pngSubmenu.children[0].key).toBe('export_png_transparent');
  expect(pngSubmenu.children[1].key).toBe('export_png_solid');
  expect(pdfItem.key).toBe('export_pdf');
});

test('getExportScreenshotMenuItems transparent option downloads a transparent PNG and dispatches a log event', () => {
  const { items, setIsDropdownVisible, dispatch, addWarningToast } =
    buildScreenshotItems();

  items[0].children[0].onClick({ domEvent });

  expect(mockDownloadAsImage).toHaveBeenCalledWith(
    CHART_SELECTOR,
    SLICE_NAME,
    true,
    expect.anything(),
    { format: 'png', backgroundType: 'transparent' },
    addWarningToast,
  );
  expect(setIsDropdownVisible).toHaveBeenCalledWith(false);
  expect(dispatch).toHaveBeenCalledTimes(1);
});

test('getExportScreenshotMenuItems solid option downloads a solid PNG and dispatches a log event', () => {
  const { items, setIsDropdownVisible, dispatch, addWarningToast } =
    buildScreenshotItems();

  items[0].children[1].onClick({ domEvent });

  expect(mockDownloadAsImage).toHaveBeenCalledWith(
    CHART_SELECTOR,
    SLICE_NAME,
    true,
    expect.anything(),
    { format: 'png', backgroundType: 'solid' },
    addWarningToast,
  );
  expect(setIsDropdownVisible).toHaveBeenCalledWith(false);
  expect(dispatch).toHaveBeenCalledTimes(1);
});

test('getExportScreenshotMenuItems PDF option calls downloadAsPdf and dispatches a log event', () => {
  const { items, setIsDropdownVisible, dispatch, addWarningToast } =
    buildScreenshotItems();

  items[1].onClick({ domEvent });

  expect(mockDownloadAsPdf).toHaveBeenCalledWith(
    CHART_SELECTOR,
    SLICE_NAME,
    true,
    addWarningToast,
  );
  expect(setIsDropdownVisible).toHaveBeenCalledWith(false);
  expect(dispatch).toHaveBeenCalledTimes(1);
});

/**
 * The version-history gate, exercised against the state shape hydrateExplore
 * actually produces rather than a mocked can_overwrite. Every seeded chart
 * ships with an empty editors list, so a membership-only gate hid the action
 * from everyone on a fresh install.
 */
const renderMenuFor = (
  slice: Record<string, unknown>,
  user: Record<string, unknown>,
) =>
  render(<TestComponent {...defaultProps} slice={slice as never} />, {
    useRedux: true,
    initialState: {
      user,
      explore: { can_overwrite: false, slice },
    },
  });

const adminUser = {
  userId: 1,
  username: 'admin',
  permissions: {},
  roles: { Admin: [['can_view_query', 'Dashboard']] },
};

const gammaUser = {
  userId: 2,
  username: 'gamma',
  permissions: {},
  roles: { Gamma: [['can_view_query', 'Dashboard']] },
};

test('an admin sees version history on a chart that has no editors', async () => {
  window.featureFlags = { [FeatureFlag.VersionHistory]: true };

  renderMenuFor(
    { slice_id: 1, slice_name: 'Test Chart', editors: [] },
    adminUser,
  );

  expect(await screen.findByText('View version history')).toBeInTheDocument();
});

test('a non-editor without the admin role does not', async () => {
  window.featureFlags = { [FeatureFlag.VersionHistory]: true };

  renderMenuFor(
    { slice_id: 1, slice_name: 'Test Chart', editors: [] },
    gammaUser,
  );

  await screen.findByText('View query');
  expect(screen.queryByText('View version history')).not.toBeInTheDocument();
});

test('the item stays hidden while the feature flag is off', async () => {
  window.featureFlags = { [FeatureFlag.VersionHistory]: false };

  renderMenuFor(
    { slice_id: 1, slice_name: 'Test Chart', editors: [] },
    adminUser,
  );

  await screen.findByText('View query');
  expect(screen.queryByText('View version history')).not.toBeInTheDocument();
});

test('shows the Share submenu to a user with can_share_chart', async () => {
  renderMenuFor(
    { slice_id: 1, slice_name: 'Test Chart', editors: [] },
    { ...gammaUser, roles: { Gamma: [['can_share_chart', 'Superset']] } },
  );

  expect(await screen.findByText('Share')).toBeInTheDocument();
});

test('hides the Share submenu from a user without can_share_chart', async () => {
  renderMenuFor(
    { slice_id: 1, slice_name: 'Test Chart', editors: [] },
    gammaUser,
  );

  await screen.findByText('View query');
  expect(screen.queryByText('Share')).not.toBeInTheDocument();
});

test('Export All Data JPEG screenshot passes addWarningToast to downloadAsImage', async () => {
  render(<TestComponent {...defaultProps} />, {
    useRedux: true,
    initialState: { explore: { can_export_image: true } },
  });

  await userEvent.hover(await screen.findByText('Data Export Options'));
  await userEvent.hover(await screen.findByText('Export All Data'));
  await userEvent.click(await screen.findByText('Export screenshot (jpeg)'));

  expect(mockDownloadAsImage).toHaveBeenCalledWith(
    expect.any(String),
    'Test Chart',
    true,
    expect.anything(),
    undefined,
    mockAddWarningToast,
  );
});

test('A Big Number chart keeps only the image exports in Data Export Options', async () => {
  render(
    <TestComponent
      {...defaultProps}
      latestQueryFormData={{
        datasource: '1__table',
        viz_type: 'big_number_total',
      }}
    />,
    {
      useRedux: true,
      initialState: { explore: { can_export_image: true } },
    },
  );

  await userEvent.hover(await screen.findByText('Data Export Options'));
  await userEvent.hover(await screen.findByText('Export All Data'));
  expect(
    await screen.findByText('Export screenshot (jpeg)'),
  ).toBeInTheDocument();
  expect(screen.getByText('Export screenshot (png)')).toBeInTheDocument();
  expect(screen.queryByText('Export to .CSV')).not.toBeInTheDocument();
  expect(screen.queryByText('Export to Excel')).not.toBeInTheDocument();
  expect(screen.queryByText('Export as PDF')).not.toBeInTheDocument();
  expect(screen.queryByText('Export to .JSON')).not.toBeInTheDocument();
});

test('A Big Number chart keeps only the image exports in Export Current View', async () => {
  render(
    <TestComponent
      {...defaultProps}
      latestQueryFormData={{
        datasource: '1__table',
        viz_type: 'big_number_total',
      }}
    />,
    {
      useRedux: true,
      initialState: { explore: { can_export_image: true } },
    },
  );

  await userEvent.hover(await screen.findByText('Data Export Options'));
  await userEvent.hover(await screen.findByText('Export Current View'));
  expect(
    await screen.findByText('Export screenshot (jpeg)'),
  ).toBeInTheDocument();
  expect(screen.getByText('Export screenshot (png)')).toBeInTheDocument();
  expect(screen.queryByText('Export to .CSV')).not.toBeInTheDocument();
  expect(screen.queryByText('Export to Excel')).not.toBeInTheDocument();
  expect(screen.queryByText('Export as PDF')).not.toBeInTheDocument();
  expect(screen.queryByText('Export to .JSON')).not.toBeInTheDocument();
});

test('A Big Number with Trendline chart keeps its data exports', async () => {
  render(
    <TestComponent
      {...defaultProps}
      latestQueryFormData={{
        datasource: '1__table',
        viz_type: 'big_number',
      }}
    />,
    {
      useRedux: true,
      initialState: { explore: { can_export_image: true } },
    },
  );

  await userEvent.hover(await screen.findByText('Data Export Options'));
  await userEvent.hover(await screen.findByText('Export All Data'));
  expect(await screen.findByText('Export to .CSV')).toBeInTheDocument();
});

test.each([
  ['a saved chart', { slice: { slice_id: 42 } }, 42],
  ['a chart known only by form data', { form_data: { slice_id: 42 } }, 42],
  ['an unsaved chart', {}, 0],
])(
  'Export to Pivoted Excel finds the pivot table of %s',
  async (_label, exploreState, expectedKey) => {
    const mockGetChartKey = exploreUtils.getChartKey as jest.Mock;
    const { getChartKey: actualGetChartKey } = jest.requireActual(
      'src/explore/exploreUtils',
    );
    mockGetChartKey.mockImplementation(actualGetChartKey);
    try {
      // No `slice` prop, so the selector can only come from Explore state.
      render(
        <TestComponent
          {...defaultProps}
          slice={undefined as unknown as Slice}
        />,
        {
          useRedux: true,
          initialState: {
            explore: {
              ...exploreState,
              form_data: {
                viz_type: 'pivot_table_v2',
                ...(exploreState as { form_data?: object }).form_data,
              },
            },
            charts: { [expectedKey]: { ...chart, id: expectedKey } },
          },
        },
      );

      await userEvent.hover(await screen.findByText('Data Export Options'));
      await userEvent.hover(await screen.findByText('Export All Data'));
      await userEvent.click(await screen.findByText('Export to Pivoted Excel'));

      expect(exportPivotExcel).toHaveBeenCalledWith(
        `#chart-id-${expectedKey} .pvtTable`,
        'pivoted_xlsx',
        mockAddWarningToast,
      );
    } finally {
      mockGetChartKey.mockImplementation(() => 'test_chart_key');
    }
  },
);
