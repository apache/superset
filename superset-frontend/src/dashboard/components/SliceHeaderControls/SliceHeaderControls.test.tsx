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
  userEvent,
  waitFor,
} from 'spec/helpers/testing-library';
import { FeatureFlag, VizType, getExtensionsRegistry } from '@superset-ui/core';
import { setupAGGridModules } from '@superset-ui/core/components/ThemedAgGridReact';
import mockState from 'spec/fixtures/mockState';
import { cachedSupersetGet } from 'src/utils/cachedSupersetGet';
import { getChartDataRequest } from 'src/components/Chart/chartAction';
import downloadAsImage from 'src/utils/downloadAsImage';
import downloadAsPdf from 'src/utils/downloadAsPdf';
import { FilterMetadata } from 'src/utils/exportFilterMetadata';
import * as chartAction from 'src/components/Chart/chartAction';
import SliceHeaderControls, { SliceHeaderControlsProps } from '.';
import { chart } from 'src/components/Chart/chartReducer';

jest.mock('src/utils/cachedSupersetGet');
jest.mock('src/components/Chart/chartAction', () => ({
  ...jest.requireActual('src/components/Chart/chartAction'),
  getChartDataRequest: jest.fn(),
}));
jest.mock('src/utils/downloadAsImage', () =>
  jest.fn(() => jest.fn().mockResolvedValue(undefined)),
);
jest.mock('src/utils/downloadAsPdf', () =>
  jest.fn(() => jest.fn().mockResolvedValue(undefined)),
);

const mockCachedSupersetGet = cachedSupersetGet as jest.MockedFunction<
  typeof cachedSupersetGet
>;
const mockGetChartDataRequest = getChartDataRequest as jest.MockedFunction<
  typeof getChartDataRequest
>;
const SLICE_ID = 371;

beforeAll(() => {
  setupAGGridModules();
});

const createProps = (viz_type = VizType.Sunburst) =>
  ({
    addDangerToast: jest.fn(),
    addSuccessToast: jest.fn(),
    addWarningToast: jest.fn(),
    exploreChart: jest.fn(),
    exportCSV: jest.fn(),
    exportPivotCSV: jest.fn(),
    exportFullCSV: jest.fn(),
    exportXLSX: jest.fn(),
    exportFullXLSX: jest.fn(),
    exportPivotExcel: jest.fn(),
    forceRefresh: jest.fn(),
    handleToggleFullSize: jest.fn(),
    toggleExpandSlice: jest.fn(),
    logEvent: jest.fn(),
    slice: {
      slice_id: SLICE_ID,
      slice_url: '/explore/?form_data=%7B%22slice_id%22%3A%20371%7D',
      slice_name: 'Vaccine Candidates per Country & Stage',
      slice_description: 'Table of vaccine candidates for 100 countries',
      form_data: {
        adhoc_filters: [],
        color_scheme: 'supersetColors',
        datasource: '58__table',
        ...(viz_type === VizType.Sunburst
          ? { columns: ['product_category', 'clinical_stage'] }
          : { groupby: ['product_category', 'clinical_stage'] }),
        linear_color_scheme: 'schemeYlOrBr',
        metric: 'count',
        queryFields: {
          groupby: 'groupby',
          metric: 'metrics',
          secondary_metric: 'metrics',
        },
        row_limit: 10000,
        slice_id: SLICE_ID,
        time_range: 'No filter',
        url_params: {},
        viz_type,
      },
      viz_type,
      datasource: '58__table',
      description: 'test-description',
      description_markeddown: '',
      modified: '<span class="no-wrap">22 hours ago</span>',
      changed_on: 1617143411523,
      editors: [],
    },
    isCached: [false],
    isExpanded: false,
    cachedDttm: [''],
    updatedDttm: 1617213803803,
    supersetCanExplore: true,
    supersetCanDownload: true,
    componentId: 'CHART-fYo7IyvKZQ',
    dashboardId: 26,
    isFullSize: false,
    chartStatus: 'rendered',
    showControls: true,
    supersetCanShare: true,
    formData: {
      slice_id: 1,
      datasource: '58__table',
      viz_type: VizType.Sunburst,
    },
    exploreUrl: '/explore',
    defaultOpen: true,
  }) as SliceHeaderControlsProps;

const renderWrapper = (
  overrideProps?: SliceHeaderControlsProps,
  roles?: Record<string, string[][]>,
) => {
  const props = overrideProps || createProps();
  return render(<SliceHeaderControls {...props} />, {
    useRedux: true,
    useRouter: true,
    initialState: {
      ...mockState,
      user: {
        ...mockState.user,
        roles: roles ?? {
          Admin: [['can_samples', 'Datasource']],
        },
      },
    },
  });
};

const openMenu = async () => {
  await userEvent.click(screen.getByRole('button', { name: 'More Options' }));
};

test('Query inspector uses the dashboard slice when form data omits slice_id', async () => {
  const props = createProps();
  const request = '-- SQL\nSELECT saved_dashboard_chart';
  render(
    <SliceHeaderControls
      {...props}
      formData={{ datasource: '12__semantic_view', viz_type: 'table' }}
    />,
    {
      useRedux: true,
      useRouter: true,
      initialState: {
        ...mockState,
        user: {
          ...mockState.user,
          roles: { Admin: [['can_view_query', 'Dashboard']] },
        },
        charts: {
          0: {
            ...chart,
            queriesResponse: [{ query: '-- SQL\nSELECT unrelated' }],
          },
          [SLICE_ID]: {
            ...chart,
            id: SLICE_ID,
            queriesResponse: [{ query: request }],
          },
        },
      },
    },
  );
  await openMenu();
  await userEvent.click(await screen.findByText('Query inspector'));
  await waitFor(() =>
    expect(screen.getByRole('dialog').querySelector('pre')?.textContent).toBe(
      request,
    ),
  );
});

const mockDownloadAsImage = downloadAsImage as jest.MockedFunction<
  typeof downloadAsImage
>;
const mockDownloadAsPdf = downloadAsPdf as jest.MockedFunction<
  typeof downloadAsPdf
>;
const mockFullscreenElement = (getElement: () => Element | null) => {
  Object.defineProperty(document, 'fullscreenElement', {
    configurable: true,
    get: getElement,
  });
};

beforeEach(() => {
  mockCachedSupersetGet.mockClear();
  mockGetChartDataRequest.mockReset();
  mockGetChartDataRequest.mockResolvedValue({
    response: {} as Response,
    json: { result: [] },
  });
  mockDownloadAsImage.mockClear();
  mockDownloadAsPdf.mockClear();
  mockCachedSupersetGet.mockResolvedValue({
    response: {} as Response,
    json: {
      result: {
        columns: [],
        metrics: [],
      },
    },
  });
});

afterEach(() => {
  jest.restoreAllMocks();
  Reflect.deleteProperty(document, 'fullscreenElement');
  // TypedRegistry has no remove(); reset to a no-op so a registered slot does
  // not leak into other tests (the empty array is guarded, so nothing injects).
  getExtensionsRegistry().set('dashboard.slice.header.menu', () => []);
});

test('Should render', async () => {
  renderWrapper();
  await openMenu();
  expect(screen.getByTestId(`slice_${SLICE_ID}-menu`)).toBeInTheDocument();
});

test('Injects dashboard.slice.header.menu items at the top of the menu', async () => {
  getExtensionsRegistry().set('dashboard.slice.header.menu', () => [
    { key: 'custom-ext', label: 'Custom Menu Extension' },
  ]);
  renderWrapper();
  await openMenu();

  const injected = screen.getByText('Custom Menu Extension');
  expect(injected).toBeInTheDocument();
  // Sits above the built-in entries.
  const forceRefresh = screen.getByText('Force refresh');
  expect(
    injected.compareDocumentPosition(forceRefresh) &
      Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
});

test('Injects nothing when dashboard.slice.header.menu returns no items', async () => {
  getExtensionsRegistry().set('dashboard.slice.header.menu', () => []);
  renderWrapper();
  await openMenu();

  expect(screen.queryByText('Custom Menu Extension')).not.toBeInTheDocument();
  // The menu still renders its built-in entries unchanged (no dangling divider
  // is added since the empty array is guarded).
  expect(screen.getByText('Force refresh')).toBeInTheDocument();
});

test('Menu survives a dashboard.slice.header.menu extension that throws', async () => {
  getExtensionsRegistry().set('dashboard.slice.header.menu', () => {
    throw new Error('boom');
  });
  renderWrapper();
  await openMenu();

  // The throw is isolated: the built-in menu still renders.
  expect(screen.getByText('Force refresh')).toBeInTheDocument();
  expect(screen.getByText('Enter fullscreen')).toBeInTheDocument();
});

test('Injects nothing when the extension returns a non-array', async () => {
  getExtensionsRegistry().set(
    'dashboard.slice.header.menu',
    // JS registrations bypass the MenuItem[] type; a bad return must not crash.
    (() => undefined) as never,
  );
  renderWrapper();
  await openMenu();

  expect(screen.getByText('Force refresh')).toBeInTheDocument();
});

test('Should render default props', async () => {
  const props = createProps();

  // @ts-expect-error - testing with missing required props
  delete props.forceRefresh;
  delete props.toggleExpandSlice;
  delete props.logExploreChart;
  delete props.exportCSV;
  delete props.exportXLSX;
  // @ts-expect-error - testing with missing required props
  delete props.cachedDttm;
  // @ts-expect-error - testing with missing required props
  delete props.updatedDttm;
  // @ts-expect-error - testing with missing required props
  delete props.isCached;
  delete props.isExpanded;

  renderWrapper(props);
  await openMenu();
  expect(screen.getByText('Enter fullscreen')).toBeInTheDocument();
  expect(screen.getByText('Force refresh')).toBeInTheDocument();
  expect(screen.getByText('Show chart description')).toBeInTheDocument();
  expect(screen.getByText('Edit chart')).toBeInTheDocument();
  expect(screen.getByText('Download')).toBeInTheDocument();
  expect(screen.getByText('Share')).toBeInTheDocument();

  expect(
    screen.getByRole('button', { name: 'More Options' }),
  ).toBeInTheDocument();
  expect(screen.getByTestId(`slice_${SLICE_ID}-menu`)).toBeInTheDocument();
});

test('Should "export to CSV"', async () => {
  const props = createProps();
  renderWrapper(props);
  await openMenu();
  expect(props.exportCSV).toHaveBeenCalledTimes(0);
  await userEvent.hover(screen.getByText('Download'));
  await userEvent.hover(await screen.findByText('Export to .CSV'));
  await userEvent.click(await screen.findByText('Without filter metadata'));
  expect(props.exportCSV).toHaveBeenCalledTimes(1);
  expect(props.exportCSV).toHaveBeenCalledWith(371, FilterMetadata.None);
});

test('Should grey out the separate filters file for a CSV that will stream', async () => {
  const props = { ...createProps(), csvWillStream: true };
  renderWrapper(props);
  await openMenu();
  await userEvent.hover(screen.getByText('Download'));
  await userEvent.hover(await screen.findByText('Export to .CSV'));
  const separate = await screen.findByText(
    'Include filters as a separate file',
  );

  expect(separate.closest('li')).toHaveAttribute('aria-disabled', 'true');
  await userEvent.click(separate, { pointerEventsCheck: 0 });
  expect(props.exportCSV).not.toHaveBeenCalled();
});

test('Should keep the separate filters file for a pivoted CSV of any size', async () => {
  const props = {
    ...createProps(VizType.PivotTable),
    csvWillStream: true,
    fullCsvWillStream: true,
  };
  renderWrapper(props);
  await openMenu();
  await userEvent.hover(screen.getByText('Download'));
  await userEvent.hover(await screen.findByText('Export to Pivoted .CSV'));
  const items = await screen.findAllByText(
    'Include filters as a separate file',
  );

  expect(items[items.length - 1].closest('li')).not.toHaveAttribute(
    'aria-disabled',
    'true',
  );
});

test('Should trigger one CSV export for separate filter metadata', async () => {
  const props = createProps();
  renderWrapper(props);
  await openMenu();
  await userEvent.hover(screen.getByText('Download'));
  await userEvent.hover(await screen.findByText('Export to .CSV'));
  await userEvent.click(
    await screen.findByText('Include filters as a separate file'),
  );

  expect(props.exportCSV).toHaveBeenCalledTimes(1);
  expect(props.exportCSV).toHaveBeenCalledWith(371, FilterMetadata.Separate);
});

test('Should pass the custom filename with separate CSV filter metadata', async () => {
  const props = createProps();
  renderWrapper(props);
  await openMenu();
  await userEvent.hover(screen.getByText('Download'));
  await userEvent.type(
    await screen.findByTestId('download-filename-input'),
    'filtered report',
  );
  await userEvent.hover(await screen.findByText('Export to .CSV'));
  await userEvent.click(
    await screen.findByText('Include filters as a separate file'),
  );

  expect(props.exportCSV).toHaveBeenCalledWith(
    371,
    FilterMetadata.Separate,
    'filteredreport',
  );
});

test('Should export pivoted CSV with separate filter metadata', async () => {
  const props = createProps(VizType.PivotTable);
  renderWrapper(props);
  await openMenu();
  await userEvent.hover(screen.getByText('Download'));
  await userEvent.hover(await screen.findByText('Export to Pivoted .CSV'));
  await userEvent.click(
    await screen.findByText('Include filters as a separate file'),
  );

  expect(props.exportPivotCSV).toHaveBeenCalledTimes(1);
  expect(props.exportPivotCSV).toHaveBeenCalledWith(
    371,
    FilterMetadata.Separate,
  );
});

test('Should "export to Excel"', async () => {
  const props = createProps();
  renderWrapper(props);
  await openMenu();
  expect(props.exportXLSX).toHaveBeenCalledTimes(0);
  await userEvent.hover(screen.getByText('Download'));
  await userEvent.click(await screen.findByText('Export to Excel'));
  expect(props.exportXLSX).toHaveBeenCalledTimes(1);
  expect(props.exportXLSX).toHaveBeenCalledWith(371, undefined);
});

test('Should pass a custom download filename without spaces', async () => {
  const props = createProps();
  renderWrapper(props);
  await openMenu();
  await userEvent.hover(screen.getByText('Download'));
  const input = await screen.findByTestId('download-filename-input');
  await userEvent.type(input, 'my report 2026');
  expect(input).toHaveValue('myreport2026');
  await userEvent.click(await screen.findByText('Export to Excel'));
  expect(props.exportXLSX).toHaveBeenCalledWith(371, 'myreport2026');
});

test('Export full CSV is under featureflag', async () => {
  window.featureFlags = {
    [FeatureFlag.AllowFullCsvExport]: false,
  };
  const props = createProps(VizType.Table);
  renderWrapper(props);
  await openMenu();
  await userEvent.hover(screen.getByText('Download'));
  expect(await screen.findByText('Export to .CSV')).toBeInTheDocument();
  expect(screen.queryByText('Export to full .CSV')).not.toBeInTheDocument();
});

test('Should "export full CSV"', async () => {
  window.featureFlags = {
    [FeatureFlag.AllowFullCsvExport]: true,
  };
  const props = createProps(VizType.Table);
  renderWrapper(props);
  await openMenu();
  expect(props.exportFullCSV).toHaveBeenCalledTimes(0);
  await userEvent.hover(screen.getByText('Download'));
  await userEvent.hover(await screen.findByText('Export to full .CSV'));
  await userEvent.click(await screen.findByText('Without filter metadata'));
  expect(props.exportFullCSV).toHaveBeenCalledTimes(1);
  expect(props.exportFullCSV).toHaveBeenCalledWith(371, FilterMetadata.None);
});

test('Should export full CSV with filter metadata mode', async () => {
  (global as any).featureFlags = {
    [FeatureFlag.AllowFullCsvExport]: true,
  };
  const props = createProps(VizType.Table);
  renderWrapper(props);
  await openMenu();
  await userEvent.hover(screen.getByText('Download'));
  await userEvent.hover(await screen.findByText('Export to full .CSV'));
  await userEvent.click(
    await screen.findByText('Include filters as a separate file'),
  );

  expect(props.exportFullCSV).toHaveBeenCalledWith(
    371,
    FilterMetadata.Separate,
  );
});

test('Should "export full CSV" for ag-grid table', async () => {
  window.featureFlags = {
    [FeatureFlag.AllowFullCsvExport]: true,
  };
  const props = createProps(VizType.TableAgGrid);
  renderWrapper(props);
  await openMenu();
  expect(props.exportFullCSV).toHaveBeenCalledTimes(0);
  await userEvent.hover(screen.getByText('Download'));
  await userEvent.hover(await screen.findByText('Export to full .CSV'));
  await userEvent.click(await screen.findByText('Without filter metadata'));
  expect(props.exportFullCSV).toHaveBeenCalledTimes(1);
  expect(props.exportFullCSV).toHaveBeenCalledWith(371, FilterMetadata.None);
});

const renderTreeModeMenu = async () => {
  window.featureFlags = {
    ...window.featureFlags,
    [FeatureFlag.AllowFullCsvExport]: true,
  };
  const props = createProps(VizType.TableAgGrid);
  props.formData = {
    ...props.formData,
    viz_type: VizType.TableAgGrid,
    query_mode: 'tree',
  };
  renderWrapper(props);
  await openMenu();
  await userEvent.hover(screen.getByText('Download'));
  return props;
};

test('Tree mode offers Export to full .CSV with children', async () => {
  const props = await renderTreeModeMenu();
  await userEvent.hover(await screen.findByText('Export to full .CSV'));
  await userEvent.click(await screen.findByText('Without filter metadata'));
  expect(props.exportFullCSV).toHaveBeenCalledWith(371, FilterMetadata.None);
});

test('Tree mode offers Export to full Excel with children', async () => {
  const props = await renderTreeModeMenu();
  await userEvent.click(await screen.findByText('Export to full Excel'));
  expect(props.exportFullXLSX).toHaveBeenCalledWith(371, undefined);
});

test('Should not show export full CSV if report is not table', async () => {
  window.featureFlags = {
    [FeatureFlag.AllowFullCsvExport]: true,
  };
  renderWrapper();
  await openMenu();
  await userEvent.hover(screen.getByText('Download'));
  expect(await screen.findByText('Export to .CSV')).toBeInTheDocument();
  expect(screen.queryByText('Export to full .CSV')).not.toBeInTheDocument();
});

test('Export full Excel is under featureflag', async () => {
  window.featureFlags = {
    [FeatureFlag.AllowFullCsvExport]: false,
  };
  const props = createProps(VizType.Table);
  renderWrapper(props);
  await openMenu();
  await userEvent.hover(screen.getByText('Download'));
  expect(await screen.findByText('Export to Excel')).toBeInTheDocument();
  expect(screen.queryByText('Export to full Excel')).not.toBeInTheDocument();
});

test('Should "export full Excel"', async () => {
  window.featureFlags = {
    [FeatureFlag.AllowFullCsvExport]: true,
  };
  const props = createProps(VizType.Table);
  renderWrapper(props);
  await openMenu();
  expect(props.exportFullXLSX).toHaveBeenCalledTimes(0);
  await userEvent.hover(screen.getByText('Download'));
  await userEvent.click(await screen.findByText('Export to full Excel'));
  expect(props.exportFullXLSX).toHaveBeenCalledTimes(1);
  expect(props.exportFullXLSX).toHaveBeenCalledWith(371, undefined);
});

test('Should "export full Excel" for ag-grid table', async () => {
  window.featureFlags = {
    [FeatureFlag.AllowFullCsvExport]: true,
  };
  const props = createProps(VizType.TableAgGrid);
  renderWrapper(props);
  await openMenu();
  expect(props.exportFullXLSX).toHaveBeenCalledTimes(0);
  await userEvent.hover(screen.getByText('Download'));
  await userEvent.click(await screen.findByText('Export to full Excel'));
  expect(props.exportFullXLSX).toHaveBeenCalledTimes(1);
  expect(props.exportFullXLSX).toHaveBeenCalledWith(371, undefined);
});

test('Should not show export full Excel if report is not table', async () => {
  window.featureFlags = {
    [FeatureFlag.AllowFullCsvExport]: true,
  };
  renderWrapper();
  await openMenu();
  await userEvent.hover(screen.getByText('Download'));
  expect(await screen.findByText('Export to Excel')).toBeInTheDocument();
  expect(screen.queryByText('Export to full Excel')).not.toBeInTheDocument();
});

test('Should export to pivoted Excel if report is pivot table', async () => {
  const props = createProps(VizType.PivotTable);
  renderWrapper(props);
  await openMenu();
  expect(props.exportPivotExcel).toHaveBeenCalledTimes(0);
  await userEvent.hover(screen.getByText('Download'));
  await userEvent.click(await screen.findByText('Export to Pivoted Excel'));
  expect(props.exportPivotExcel).toHaveBeenCalledTimes(1);
  expect(props.exportPivotExcel).toHaveBeenCalledWith(
    '#chart-id-371 .pvtTable',
    props.slice.slice_name,
  );
});

test('Should pass the custom download filename to the pivoted CSV export', async () => {
  const props = createProps(VizType.PivotTable);
  renderWrapper(props);
  await openMenu();
  await userEvent.hover(screen.getByText('Download'));
  await userEvent.type(
    await screen.findByTestId('download-filename-input'),
    'pivot report',
  );
  await userEvent.hover(await screen.findByText('Export to Pivoted .CSV'));
  await userEvent.click(await screen.findByText('Without filter metadata'));
  expect(props.exportPivotCSV).toHaveBeenCalledWith(
    371,
    FilterMetadata.None,
    'pivotreport',
  );
});

test('Should "Show chart description"', async () => {
  const props = createProps();
  renderWrapper(props);
  await openMenu();
  expect(props.toggleExpandSlice).toHaveBeenCalledTimes(0);
  await userEvent.click(screen.getByText('Show chart description'));
  expect(props.toggleExpandSlice).toHaveBeenCalledTimes(1);
  expect(props.toggleExpandSlice).toHaveBeenCalledWith(371);
});

test('Should "Force refresh"', async () => {
  const props = createProps();
  renderWrapper(props);
  await openMenu();
  expect(props.forceRefresh).toHaveBeenCalledTimes(0);
  await userEvent.click(screen.getByText('Force refresh'));
  expect(props.forceRefresh).toHaveBeenCalledTimes(1);
  expect(props.forceRefresh).toHaveBeenCalledWith(371, 26);
  expect(props.addSuccessToast).toHaveBeenCalledTimes(1);
});

test('"Force refresh" is disabled while the chart is loading', async () => {
  const props = createProps();
  props.chartStatus = 'loading';
  renderWrapper(props);
  await openMenu();
  const refreshItem = screen
    .getByText('Force refresh')
    .closest('[role="menuitem"]');
  expect(refreshItem).toHaveAttribute('aria-disabled', 'true');
  await userEvent.click(screen.getByText('Force refresh'));
  expect(props.forceRefresh).not.toHaveBeenCalled();
});

test('"Force refresh" becomes enabled after the chart transitions from loading to done', async () => {
  const props = createProps();
  props.chartStatus = 'loading';
  const { rerender } = renderWrapper(props);
  await openMenu();
  expect(
    screen.getByText('Force refresh').closest('[role="menuitem"]'),
  ).toHaveAttribute('aria-disabled', 'true');

  rerender(<SliceHeaderControls {...props} chartStatus="success" />);

  const refreshItemAfterLoad = screen
    .getByText('Force refresh')
    .closest('[role="menuitem"]');
  expect(refreshItemAfterLoad).not.toHaveAttribute('aria-disabled', 'true');
  await userEvent.click(screen.getByText('Force refresh'));
  expect(props.forceRefresh).toHaveBeenCalledTimes(1);
});

test('"Force refresh" is enabled once the chart is done loading', async () => {
  const props = createProps();
  props.chartStatus = 'rendered';
  renderWrapper(props);
  await openMenu();
  const refreshItem = screen
    .getByText('Force refresh')
    .closest('[role="menuitem"]');
  expect(refreshItem).not.toHaveAttribute('aria-disabled', 'true');
});

test('Should sync local state after entering fullscreen', async () => {
  const mockDiv = document.createElement('div');
  let fullscreenElement: Element | null = null;
  mockFullscreenElement(() => fullscreenElement);
  mockDiv.requestFullscreen = jest.fn().mockImplementation(async () => {
    fullscreenElement = mockDiv;
  });
  const originalExitFullscreen = document.exitFullscreen;
  (document as any).exitFullscreen = jest.fn().mockResolvedValue(undefined);
  const props = {
    ...createProps(),
    chartHolderRef: { current: mockDiv },
  };
  renderWrapper(props);
  await openMenu();
  expect(props.handleToggleFullSize).toHaveBeenCalledTimes(0);
  const fullscreenItem = screen.getByRole('menuitem', {
    name: /enter fullscreen/i,
  });
  await userEvent.click(fullscreenItem);
  expect(props.handleToggleFullSize).toHaveBeenCalledTimes(0);
  expect(mockDiv.requestFullscreen).toHaveBeenCalled();
  document.dispatchEvent(new Event('fullscreenchange'));
  await waitFor(() => {
    expect(props.handleToggleFullSize).toHaveBeenCalledTimes(1);
  });
  (document as any).exitFullscreen = originalExitFullscreen;
});

test('Should sync local state after exiting fullscreen', async () => {
  const mockDiv = document.createElement('div');
  let fullscreenElement: Element | null = mockDiv;
  mockFullscreenElement(() => fullscreenElement);
  const originalExitFullscreen = document.exitFullscreen;
  (document as any).exitFullscreen = jest.fn().mockImplementation(async () => {
    fullscreenElement = null;
  });
  const props = {
    ...createProps(),
    isFullSize: true,
    chartHolderRef: { current: mockDiv },
  };
  renderWrapper(props);
  await openMenu();
  const fullscreenItem = screen.getByRole('menuitem', {
    name: /exit fullscreen/i,
  });
  await userEvent.click(fullscreenItem);
  expect(props.handleToggleFullSize).toHaveBeenCalledTimes(0);
  expect(document.exitFullscreen).toHaveBeenCalledTimes(1);
  document.dispatchEvent(new Event('fullscreenchange'));
  await waitFor(() => {
    expect(props.handleToggleFullSize).toHaveBeenCalledTimes(1);
  });
  (document as any).exitFullscreen = originalExitFullscreen;
});

test('Drill to detail modal is under featureflag', async () => {
  window.featureFlags = {
    [FeatureFlag.DrillToDetail]: false,
  };
  const props = createProps();
  renderWrapper(props);
  await openMenu();
  expect(screen.queryByText('Drill to detail')).not.toBeInTheDocument();
});

test('Should show "Drill to detail" with `can_explore`, `can_samples` & `can_get_drill_info` perms', async () => {
  window.featureFlags = {
    [FeatureFlag.DrillToDetail]: true,
  };
  const props = createProps();
  props.slice.slice_id = 18;
  renderWrapper(props, {
    Admin: [
      ['can_samples', 'Datasource'],
      ['can_explore', 'Superset'],
      ['can_get_drill_info', 'Dataset'],
    ],
  });
  await openMenu();
  expect(screen.getByText('Drill to detail')).toBeInTheDocument();
});

test('Should show "Drill to detail" with `can_drill` & `can_samples` & `can_get_drill_info` perms', async () => {
  window.featureFlags = {
    [FeatureFlag.DrillToDetail]: true,
  };
  const props = {
    ...createProps(),
    supersetCanExplore: false,
  };
  props.slice.slice_id = 18;
  renderWrapper(props, {
    Admin: [
      ['can_samples', 'Datasource'],
      ['can_drill', 'Dashboard'],
      ['can_get_drill_info', 'Dataset'],
    ],
  });
  await openMenu();
  expect(screen.getByText('Drill to detail')).toBeInTheDocument();
});

test('Should show "Drill to detail" with both `canexplore` + `can_drill` & `can_samples` & `can_get_drill_info` perms', async () => {
  window.featureFlags = {
    [FeatureFlag.DrillToDetail]: true,
  };
  const props = {
    ...createProps(),
    supersetCanExplore: true,
  };
  props.slice.slice_id = 18;
  renderWrapper(props, {
    Admin: [
      ['can_samples', 'Datasource'],
      ['can_explore', 'Superset'],
      ['can_drill', 'Dashboard'],
      ['can_get_drill_info', 'Dataset'],
    ],
  });
  await openMenu();
  expect(screen.getByText('Drill to detail')).toBeInTheDocument();
});

test('Should not show "Drill to detail" with neither of required perms', async () => {
  window.featureFlags = {
    [FeatureFlag.DrillToDetail]: true,
  };
  const props = {
    ...createProps(),
    supersetCanExplore: false,
  };
  props.slice.slice_id = 18;
  renderWrapper(props, {
    Admin: [['invalid_permission', 'Dashboard']],
  });
  await openMenu();
  expect(screen.queryByText('Drill to detail')).not.toBeInTheDocument();
});

test('Should not show "Drill to detail" only `can_drill` perm', async () => {
  window.featureFlags = {
    [FeatureFlag.DrillToDetail]: true,
  };
  const props = {
    ...createProps(),
    supersetCanExplore: false,
  };
  props.slice.slice_id = 18;
  renderWrapper(props, {
    Admin: [['can_drill', 'Dashboard']],
  });
  await openMenu();
  expect(screen.queryByText('Drill to detail')).not.toBeInTheDocument();
});

test('Should not show "Drill to detail" with only `can_drill` & `can_samples` perms', async () => {
  window.featureFlags = {
    [FeatureFlag.DrillToDetail]: true,
  };
  const props = {
    ...createProps(),
    supersetCanExplore: false,
  };
  props.slice.slice_id = 18;
  renderWrapper(props, {
    Admin: [
      ['can_drill', 'Dashboard'],
      ['can_samples', 'Datasource'],
    ],
  });
  await openMenu();
  expect(screen.queryByText('Drill to detail')).not.toBeInTheDocument();
});

test('Should not show "Drill to detail" with only `can_explore` & `can_samples` perms', async () => {
  window.featureFlags = {
    [FeatureFlag.DrillToDetail]: true,
  };
  const props = {
    ...createProps(),
    supersetCanExplore: false,
  };
  props.slice.slice_id = 18;
  renderWrapper(props, {
    Admin: [
      ['can_explore', 'Superset'],
      ['can_samples', 'Datasource'],
    ],
  });
  await openMenu();
  expect(screen.queryByText('Drill to detail')).not.toBeInTheDocument();
});

test('Should not show "Drill to detail" with only `can_explore`, `can_drill` & `can_samples` perms', async () => {
  window.featureFlags = {
    [FeatureFlag.DrillToDetail]: true,
  };
  const props = {
    ...createProps(),
    supersetCanExplore: false,
  };
  props.slice.slice_id = 18;
  renderWrapper(props, {
    Admin: [
      ['can_explore', 'Superset'],
      ['can_samples', 'Datasource'],
      ['can_drill', 'Dashboard'],
    ],
  });
  await openMenu();
  expect(screen.queryByText('Drill to detail')).not.toBeInTheDocument();
});

test('Should show "Query inspector"', async () => {
  const props = {
    ...createProps(),
    supersetCanExplore: false,
    queriesResponse: null,
  };
  props.slice.slice_id = 18;
  renderWrapper(props, {
    Admin: [['can_view_query', 'Dashboard']],
  });
  await openMenu();
  await userEvent.click(screen.getByText('Query inspector'));
  expect(screen.getByRole('tab', { name: 'Stats' })).toBeInTheDocument();
  expect(
    screen.queryByRole('tab', { name: 'Response' }),
  ).not.toBeInTheDocument();
});

test.each([
  ['success', '250 ms'],
  ['rendered', '250 ms'],
  ['stopped', 'Not available'],
])(
  'shows the appropriate chart load time for a %s chart',
  async (chartStatus, duration) => {
    const getChartDataRequestSpy = jest
      .spyOn(chartAction, 'getChartDataRequest')
      .mockResolvedValue({ response: new Response(), json: { result: [] } });
    const queriesResponse = [
      { data: [{ country: 'KR' }, { country: 'US' }], is_cached: true },
    ];
    const props = {
      ...createProps(),
      chartStatus,
      queriesResponse,
      chartUpdateStartTime: 1000,
      chartUpdateEndTime: 1250,
    };
    renderWrapper(props, {
      Admin: [['can_view_query', 'Dashboard']],
    });

    await openMenu();
    await userEvent.click(screen.getByText('Query inspector'));
    await userEvent.click(screen.getByRole('tab', { name: 'Stats' }));

    const stats = screen.getByTestId('query-inspector-stats');
    expect(stats).toHaveTextContent('Queries1Returned rows2Cache hits1');
    expect(stats).toHaveTextContent(
      `Response size${new Blob([
        JSON.stringify(queriesResponse),
      ]).size.toLocaleString()} bytes`,
    );
    expect(stats).toHaveTextContent(`Chart load time${duration}`);
    expect(getChartDataRequestSpy).toHaveBeenCalledTimes(1);
  },
);

test('Should not show "Query inspector"', async () => {
  const props = {
    ...createProps(),
    supersetCanExplore: false,
  };
  props.slice.slice_id = 18;
  renderWrapper(props, {
    Admin: [['invalid_permission', 'Dashboard']],
  });
  await openMenu();
  expect(screen.queryByText('Query inspector')).not.toBeInTheDocument();
});

test('Should not show "View query" to a user who can explore but lacks can_view_query', async () => {
  const props = {
    ...createProps(),
    supersetCanExplore: true,
  };
  renderWrapper(props, {
    Admin: [
      ['can_explore', 'Superset'],
      ['can_samples', 'Datasource'],
    ],
  });
  await openMenu();
  // "Edit chart" shows with can_explore, so the menu has rendered.
  expect(screen.getByText('Edit chart')).toBeInTheDocument();
  expect(screen.queryByText('View query')).not.toBeInTheDocument();
});

test('Should show "View as table"', async () => {
  const props = {
    ...createProps(),
    supersetCanExplore: false,
  };
  props.slice.slice_id = 18;
  renderWrapper(props, {
    Admin: [['can_view_chart_as_table', 'Dashboard']],
  });
  await openMenu();
  expect(screen.getByText('View as table')).toBeInTheDocument();
});

test('Should not show "View as table"', async () => {
  const props = {
    ...createProps(),
    supersetCanExplore: false,
  };
  props.slice.slice_id = 18;
  renderWrapper(props, {
    Admin: [['invalid_permission', 'Dashboard']],
  });
  await openMenu();
  expect(screen.queryByText('View as table')).not.toBeInTheDocument();
});

test('Should not show the "Edit chart" button', async () => {
  const props = {
    ...createProps(),
    supersetCanExplore: false,
  };
  props.slice.slice_id = 18;
  renderWrapper(props, {
    Admin: [
      ['can_samples', 'Datasource'],
      ['can_view_query', 'Dashboard'],
      ['can_view_chart_as_table', 'Dashboard'],
    ],
  });
  await openMenu();
  expect(screen.queryByText('Edit chart')).not.toBeInTheDocument();
});

test('Dataset drill info API call is made when user has drill permissions', async () => {
  window.featureFlags = {
    [FeatureFlag.DrillToDetail]: true,
  };
  renderWrapper(undefined, {
    Admin: [
      ['can_samples', 'Datasource'],
      ['can_explore', 'Superset'],
      ['can_get_drill_info', 'Dataset'],
    ],
  });

  await new Promise(resolve => setTimeout(resolve, 0));

  expect(mockCachedSupersetGet).toHaveBeenCalledWith({
    endpoint: expect.stringContaining(
      '/api/v1/dataset/58/drill_info/?q=(dashboard_id:26)',
    ),
  });
});

test('Dataset drill info API call is not made when user lacks drill permissions', async () => {
  window.featureFlags = {
    [FeatureFlag.DrillToDetail]: true,
  };
  renderWrapper(undefined, {
    Admin: [['invalid_permission', 'Dashboard']],
  });

  await new Promise(resolve => setTimeout(resolve, 0));

  expect(mockCachedSupersetGet).not.toHaveBeenCalled();
});

test('Dataset drill info API call is not made when user can only view chart as table', async () => {
  window.featureFlags = {
    [FeatureFlag.DrillToDetail]: false,
  };
  const props = {
    ...createProps(),
    supersetCanExplore: false,
  };
  // The results grid gets its labels from the chart data response's
  // `collabels`, so "View as table" alone doesn't need the drill_info fetch.
  renderWrapper(props, {
    Gamma: [
      ['can_view_chart_as_table', 'Dashboard'],
      ['can_get_drill_info', 'Dataset'],
    ],
  });

  await new Promise(resolve => setTimeout(resolve, 0));

  expect(mockCachedSupersetGet).not.toHaveBeenCalled();
});

test('Dataset drill info API call is not made for an explore-only user', async () => {
  window.featureFlags = {
    [FeatureFlag.DrillToDetail]: false,
  };
  // Without drill-to-detail, nothing on the dashboard reads the verbose map.
  renderWrapper(createProps(), {
    Gamma: [['can_get_drill_info', 'Dataset']],
  });

  await new Promise(resolve => setTimeout(resolve, 0));

  expect(mockCachedSupersetGet).not.toHaveBeenCalled();
});

test('Dataset drill info API call is not made without `can_get_drill_info`', async () => {
  window.featureFlags = {
    [FeatureFlag.DrillToDetail]: false,
  };
  const props = {
    ...createProps(),
    supersetCanExplore: false,
  };
  // The endpoint is guarded by `can_get_drill_info` on Dataset, so requesting
  // it without that permission would only ever produce a 403.
  renderWrapper(props, {
    Gamma: [['can_view_chart_as_table', 'Dashboard']],
  });

  await new Promise(resolve => setTimeout(resolve, 0));

  expect(mockCachedSupersetGet).not.toHaveBeenCalled();
});

test('Results grid receives verbose names for a view-as-table-only user', async () => {
  window.featureFlags = {
    [FeatureFlag.DrillToDetail]: false,
  };
  // Verbose labels come from the chart data response's `collabels`, resolved
  // on the backend, rather than the dataset's drill_info verbose map.
  mockGetChartDataRequest.mockResolvedValue({
    json: {
      result: [
        {
          colnames: ['region', 'sum__num'],
          collabels: ['Region', 'Yearly Total'],
          coltypes: [1, 0],
          data: [{ region: 'North', sum__num: 42 }],
          rowcount: 1,
          sql_rowcount: 1,
        },
      ],
    },
  } as any);
  const props = {
    ...createProps(),
    supersetCanExplore: false,
  };
  renderWrapper(props, {
    Gamma: [
      ['can_view_chart_as_table', 'Dashboard'],
      ['can_get_drill_info', 'Dataset'],
    ],
  });
  await openMenu();
  await userEvent.click(screen.getByTestId('view-query-menu-item'));

  expect(await screen.findByText('Region')).toBeInTheDocument();
  expect(screen.getByText('Yearly Total')).toBeInTheDocument();
  expect(screen.getByText('North')).toBeInTheDocument();
});

test('Should show "Embed code" in Share menu when feature flag is enabled and chart has data', async () => {
  window.featureFlags = {
    EMBEDDABLE_CHARTS: true,
  };
  const props = createProps();
  renderWrapper(props);
  await openMenu();
  await userEvent.hover(screen.getByText('Share'));
  expect(await screen.findByText('Embed code')).toBeInTheDocument();
});

test('Should NOT show "Embed code" in Share menu when feature flag is disabled', async () => {
  window.featureFlags = {
    EMBEDDABLE_CHARTS: false,
  };
  const props = createProps();
  renderWrapper(props);
  await openMenu();
  await userEvent.hover(screen.getByText('Share'));
  expect(
    await screen.findByText('Copy permalink to clipboard'),
  ).toBeInTheDocument();
  expect(screen.queryByText('Embed code')).not.toBeInTheDocument();
});

test('Should pass formData to Share menu for embed code feature', async () => {
  window.featureFlags = {
    EMBEDDABLE_CHARTS: true,
  };
  const props = createProps();
  const { container } = renderWrapper(props);

  expect(container).toBeInTheDocument();
  await openMenu();
  expect(screen.getByText('Share')).toBeInTheDocument();
});

test('Download submenu shows standardized export screenshot and PDF labels', async () => {
  const props = createProps();
  renderWrapper(props);
  await openMenu();
  await userEvent.hover(screen.getByText('Download'));
  expect(
    await screen.findByText('Export screenshot (jpeg)'),
  ).toBeInTheDocument();
  expect(screen.getByText('Export screenshot (png)')).toBeInTheDocument();
  expect(screen.getByText('Export as PDF')).toBeInTheDocument();
});

test('Clicking "Export screenshot (jpeg)" calls downloadAsImage and logEvent', async () => {
  const props = createProps();
  renderWrapper(props);
  await openMenu();
  await userEvent.hover(screen.getByText('Download'));
  await userEvent.click(await screen.findByText('Export screenshot (jpeg)'));
  expect(downloadAsImage).toHaveBeenCalledWith(
    `.dashboard-chart-id-${SLICE_ID}`,
    props.slice.slice_name,
    true,
    expect.anything(),
    { filename: undefined },
    props.addWarningToast,
  );
  expect(props.logEvent).toHaveBeenCalledWith(
    expect.anything(),
    expect.objectContaining({ chartId: SLICE_ID }),
  );
});

test('Export screenshot (png) submenu shows Transparent and Solid options', async () => {
  const props = createProps();
  renderWrapper(props);
  await openMenu();
  await userEvent.hover(screen.getByText('Download'));
  await userEvent.hover(await screen.findByText('Export screenshot (png)'));
  expect(await screen.findByText('Transparent background')).toBeInTheDocument();
  expect(screen.getByText('Solid background')).toBeInTheDocument();
});

test('Clicking "Transparent background" calls downloadAsImage with transparent option and logEvent', async () => {
  const props = createProps();
  renderWrapper(props);
  await openMenu();
  await userEvent.hover(screen.getByText('Download'));
  await userEvent.hover(await screen.findByText('Export screenshot (png)'));
  await userEvent.click(await screen.findByText('Transparent background'));
  expect(downloadAsImage).toHaveBeenCalledWith(
    `.dashboard-chart-id-${SLICE_ID}`,
    props.slice.slice_name,
    true,
    expect.anything(),
    {
      format: 'png',
      backgroundType: 'transparent',
      filename: undefined,
    },
    props.addWarningToast,
  );
  expect(props.logEvent).toHaveBeenCalledWith(
    expect.anything(),
    expect.objectContaining({
      chartId: SLICE_ID,
      backgroundType: 'transparent',
    }),
  );
});

test('Clicking "Solid background" calls downloadAsImage with solid option and logEvent', async () => {
  const props = createProps();
  renderWrapper(props);
  await openMenu();
  await userEvent.hover(screen.getByText('Download'));
  await userEvent.hover(await screen.findByText('Export screenshot (png)'));
  await userEvent.click(await screen.findByText('Solid background'));
  expect(downloadAsImage).toHaveBeenCalledWith(
    `.dashboard-chart-id-${SLICE_ID}`,
    props.slice.slice_name,
    true,
    expect.anything(),
    {
      format: 'png',
      backgroundType: 'solid',
      filename: undefined,
    },
    props.addWarningToast,
  );
  expect(props.logEvent).toHaveBeenCalledWith(
    expect.anything(),
    expect.objectContaining({
      chartId: SLICE_ID,
      backgroundType: 'solid',
    }),
  );
});

test('Clicking "Export as PDF" calls downloadAsPdf and logEvent', async () => {
  const props = createProps();
  renderWrapper(props);
  await openMenu();
  await userEvent.hover(screen.getByText('Download'));
  await userEvent.click(await screen.findByText('Export as PDF'));
  expect(downloadAsPdf).toHaveBeenCalledWith(
    `.dashboard-chart-id-${SLICE_ID}`,
    props.slice.slice_name,
    true,
    props.addWarningToast,
    undefined,
    undefined,
  );
  expect(props.logEvent).toHaveBeenCalledWith(
    expect.anything(),
    expect.objectContaining({ chartId: SLICE_ID }),
  );
});

const typeDownloadFilename = async (filename: string) => {
  await openMenu();
  await userEvent.hover(screen.getByText('Download'));
  await userEvent.type(
    await screen.findByTestId('download-filename-input'),
    filename,
  );
};

test('Custom download filename is passed to the PDF export', async () => {
  const props = createProps();
  renderWrapper(props);
  await typeDownloadFilename('My Chart');
  await userEvent.click(await screen.findByText('Export as PDF'));
  expect(downloadAsPdf).toHaveBeenCalledWith(
    `.dashboard-chart-id-${SLICE_ID}`,
    props.slice.slice_name,
    true,
    props.addWarningToast,
    undefined,
    'MyChart',
  );
});

test('Custom download filename is passed to the image export', async () => {
  const props = createProps();
  renderWrapper(props);
  await typeDownloadFilename('My Chart');
  await userEvent.click(await screen.findByText('Export screenshot (jpeg)'));
  expect(downloadAsImage).toHaveBeenCalledWith(
    `.dashboard-chart-id-${SLICE_ID}`,
    props.slice.slice_name,
    true,
    expect.anything(),
    { filename: 'MyChart' },
    props.addWarningToast,
  );
});

test('Should show single fetched query tooltip with timestamp', async () => {
  const updatedDttm = Date.parse('2024-01-28T10:00:00.000Z');
  const props = createProps();
  props.isCached = [false];
  props.cachedDttm = [''];
  props.updatedDttm = updatedDttm;

  renderWrapper(props);
  await openMenu();

  const refreshButton = screen.getByText('Force refresh');
  expect(refreshButton).toBeInTheDocument();

  await userEvent.hover(refreshButton);
  expect(await screen.findByText(/Fetched/)).toBeInTheDocument();
});

test('Should show single cached query tooltip with timestamp', async () => {
  const cachedDttm = '2024-01-28T10:00:00.000Z';
  const props = createProps();
  props.isCached = [true];
  props.cachedDttm = [cachedDttm];
  props.updatedDttm = null;

  renderWrapper(props);
  await openMenu();

  const refreshButton = screen.getByText('Force refresh');
  expect(refreshButton).toBeInTheDocument();

  await userEvent.hover(refreshButton);
  expect(await screen.findByText(/Cached/)).toBeInTheDocument();
});

test('Should show when a cached query expires', async () => {
  const props = createProps();
  props.isCached = [true];
  props.cachedDttm = [new Date(Date.now() - 5 * 60 * 1000).toISOString()];
  // 5 minutes already elapsed, so 2 hours remain.
  props.cacheTimeout = [2 * 3600 + 5 * 60];
  props.updatedDttm = null;

  renderWrapper(props);
  await openMenu();

  await userEvent.hover(screen.getByText('Force refresh'));
  expect(
    await screen.findByText('Cached 5 minutes ago, expires in 2 hours'),
  ).toBeInTheDocument();
});

test('Should say no expiry is set when the cache timeout is 0', async () => {
  const props = createProps();
  props.isCached = [true];
  props.cachedDttm = [new Date(Date.now() - 5 * 60 * 1000).toISOString()];
  props.cacheTimeout = [0];
  props.updatedDttm = null;

  renderWrapper(props);
  await openMenu();

  await userEvent.hover(screen.getByText('Force refresh'));
  expect(
    await screen.findByText('Cached 5 minutes ago, no expiry set'),
  ).toBeInTheDocument();
});

test('Should show the expiry per query when queries differ', async () => {
  const props = createProps(VizType.Table);
  props.isCached = [true, true];
  props.cachedDttm = [
    new Date(Date.now() - 5 * 60 * 1000).toISOString(),
    new Date(Date.now() - 5 * 60 * 1000).toISOString(),
  ];
  props.cacheTimeout = [2 * 3600 + 5 * 60, 0];
  props.updatedDttm = null;

  renderWrapper(props);
  await openMenu();

  await userEvent.hover(screen.getByText('Force refresh'));
  expect(
    await screen.findByText(
      'Query 1: Cached 5 minutes ago, expires in 2 hours',
    ),
  ).toBeInTheDocument();
  expect(
    screen.getByText('Query 2: Cached 5 minutes ago, no expiry set'),
  ).toBeInTheDocument();
});

test.each([
  ['unknown', [null]],
  ['not passed', undefined],
])(
  'Should not show an expiry when the cache timeout is %s',
  async (_case, cacheTimeout) => {
    const props = createProps();
    props.isCached = [true];
    props.cachedDttm = [new Date(Date.now() - 5 * 60 * 1000).toISOString()];
    props.cacheTimeout = cacheTimeout;
    props.updatedDttm = null;

    renderWrapper(props);
    await openMenu();

    await userEvent.hover(screen.getByText('Force refresh'));
    expect(await screen.findByText(/Cached/)).toBeInTheDocument();
    expect(screen.queryByText(/expires/)).not.toBeInTheDocument();
  },
);

test('Should not show an expiry once the cached result has already expired', async () => {
  const props = createProps();
  props.isCached = [true];
  props.cachedDttm = [new Date(Date.now() - 2 * 3600 * 1000).toISOString()];
  props.cacheTimeout = [3600];
  props.updatedDttm = null;

  renderWrapper(props);
  await openMenu();

  await userEvent.hover(screen.getByText('Force refresh'));
  expect(await screen.findByText(/Cached/)).toBeInTheDocument();
  expect(screen.queryByText(/expires/)).not.toBeInTheDocument();
});

test('Should show multiple per-query tooltips when all queries are fetched', async () => {
  const cachedDttm1 = '';
  const cachedDttm2 = '';
  const updatedDttm = Date.parse('2024-01-28T10:10:00.000Z');
  const props = createProps(VizType.Table);
  props.isCached = [false, false];
  props.cachedDttm = [cachedDttm1, cachedDttm2];
  props.updatedDttm = updatedDttm;

  renderWrapper(props);
  await openMenu();

  const refreshButton = screen.getByText('Force refresh');
  expect(refreshButton).toBeInTheDocument();

  await userEvent.hover(refreshButton);
  expect(await screen.findByText(/Fetched/)).toBeInTheDocument();
});

test('Should show multiple per-query tooltips when all queries are cached', async () => {
  const cachedDttm1 = '2025-01-28T10:00:00.000Z';
  const cachedDttm2 = '2024-01-28T10:05:00.000Z';
  const props = createProps(VizType.Table);
  props.isCached = [true, true];
  props.cachedDttm = [cachedDttm1, cachedDttm2];
  props.updatedDttm = null;

  renderWrapper(props);
  await openMenu();

  const refreshButton = screen.getByText('Force refresh');
  expect(refreshButton).toBeInTheDocument();

  await userEvent.hover(refreshButton);
  expect(await screen.findByText(/Query 1: Cached/)).toBeInTheDocument();
  expect(await screen.findByText(/Query 2: Cached/)).toBeInTheDocument();
});

test('Should deduplicate identical cache times in tooltip', async () => {
  const sameCachedDttm = '2024-01-28T10:00:00.000Z';
  const props = createProps(VizType.Table);
  props.isCached = [true, true];
  props.cachedDttm = [sameCachedDttm, sameCachedDttm];
  props.updatedDttm = null;

  renderWrapper(props);
  await openMenu();

  const refreshButton = screen.getByText('Force refresh');
  expect(refreshButton).toBeInTheDocument();

  await userEvent.hover(refreshButton);
  expect(await screen.findByText(/Cached/)).toBeInTheDocument();
});

test('Should handle three or more queries with different cache states', async () => {
  const cachedDttm1 = '2024-01-28T10:00:00.000Z';
  const cachedDttm2 = '2024-01-28T10:05:00.000Z';
  const cachedDttm3 = '';
  const updatedDttm = Date.parse('2024-01-28T10:15:00.000Z');
  const props = createProps(VizType.Table);
  props.isCached = [true, false, true];
  props.cachedDttm = [cachedDttm1, cachedDttm2, cachedDttm3];
  props.updatedDttm = updatedDttm;

  renderWrapper(props);
  await openMenu();

  const refreshButton = screen.getByText('Force refresh');
  expect(refreshButton).toBeInTheDocument();

  await userEvent.hover(refreshButton);

  expect(await screen.findByText(/Query 1:/)).toBeInTheDocument();
  expect(await screen.findByText(/Query 2:/)).toBeInTheDocument();
  expect(await screen.findByText(/Query 3:/)).toBeInTheDocument();
});

test('A Big Number chart offers image exports only, without CSV, Excel or PDF', async () => {
  const props = createProps(VizType.BigNumberTotal);
  renderWrapper(props);
  await openMenu();
  await userEvent.hover(screen.getByText('Download'));
  expect(
    await screen.findByText('Export screenshot (jpeg)'),
  ).toBeInTheDocument();
  expect(screen.getByText('Export screenshot (png)')).toBeInTheDocument();
  expect(screen.queryByText('Export to .CSV')).not.toBeInTheDocument();
  expect(screen.queryByText('Export to Excel')).not.toBeInTheDocument();
  expect(screen.queryByText('Export as PDF')).not.toBeInTheDocument();
});

test('Exit fullscreen is a named button that works from the keyboard', async () => {
  const props = { ...createProps(), isFullSize: true };
  renderWrapper(props);
  const exitButton = screen.getByRole('button', { name: 'Exit fullscreen' });
  exitButton.focus();
  expect(exitButton).toHaveFocus();
  await userEvent.keyboard('{Enter}');
  expect(props.handleToggleFullSize).toHaveBeenCalledTimes(1);
});

test('Download menu icons do not add to the menu item names', async () => {
  renderWrapper(createProps());
  await openMenu();
  await userEvent.hover(screen.getByText('Download'));
  // A plain item: a submenu title's name also carries its expand arrow.
  expect(
    await screen.findByRole('menuitem', { name: 'Export to Excel' }),
  ).toBeInTheDocument();
});

test('Exit fullscreen keeps the bare icon footprint and leaves More Options in place', () => {
  renderWrapper({ ...createProps(), isFullSize: true });
  const exitButton = screen.getByRole('button', { name: 'Exit fullscreen' });
  expect(exitButton).toHaveStyle({ padding: '0px', color: 'inherit' });
  // Superset's Button adds a left margin to a .superset-button that follows
  // another one, which would push the More Options trigger to the right.
  expect(exitButton).not.toHaveClass('superset-button');
});

test('menu strings the viewer reads use the displayed name', async () => {
  // The header can show a translation or a panel title override while
  // slice_name stays canonical for edits and download filenames, so these two
  // strings have to follow what is on screen rather than the stored name.
  const props = createProps();
  renderWrapper({
    ...props,
    slice: { ...props.slice, display_name: 'Ventes' },
  } as SliceHeaderControlsProps);
  await openMenu();

  await userEvent.hover(screen.getByText('Edit chart'));
  expect(await screen.findByText(/Click to edit Ventes/)).toBeInTheDocument();

  await userEvent.click(screen.getByText('View as table'));
  expect(await screen.findByText('Chart Data: Ventes')).toBeInTheDocument();
});

const EXPORT_DATA_PERM = ['can_export_data', 'Superset'];
const EXPORT_IMAGE_PERM = ['can_export_image', 'Superset'];
const IMAGE_PERMISSION_TOOLTIP = "You don't have permission to export images";
const IMAGE_EXPORT_LABELS = [
  'Export screenshot (jpeg)',
  'Export screenshot (png)',
  'Export as PDF',
];

const setGranularExportControls = (enabled: boolean) => {
  window.featureFlags = {
    [FeatureFlag.GranularExportControls]: enabled,
  };
};

// `supersetCanDownload` mirrors what the dashboard hands this component for
// the data export permission; the image permission is read from the roles.
const renderWithExportPermissions = (
  { data, image }: { data: boolean; image: boolean },
  viz_type = VizType.Sunburst,
) => {
  const props = { ...createProps(viz_type), supersetCanDownload: data };
  renderWrapper(props, {
    Gamma: [
      ...(data ? [EXPORT_DATA_PERM] : []),
      ...(image ? [EXPORT_IMAGE_PERM] : []),
    ],
  });
  return props;
};

const getMenuItem = (label: string) =>
  screen.getByText(label).closest('[role="menuitem"]');

const openDownloadMenu = async () => {
  await openMenu();
  await userEvent.hover(screen.getByText('Download'));
  await screen.findByText('Export screenshot (jpeg)');
};

test('Granular export controls: data and image permissions enable every export', async () => {
  setGranularExportControls(true);
  renderWithExportPermissions({ data: true, image: true });
  await openDownloadMenu();

  expect(screen.getByText('Export to .CSV')).toBeInTheDocument();
  expect(screen.getByText('Export to Excel')).toBeInTheDocument();
  IMAGE_EXPORT_LABELS.forEach(label =>
    expect(getMenuItem(label)).not.toHaveAttribute('aria-disabled', 'true'),
  );
  expect(screen.queryByTestId('tooltip-trigger')).not.toBeInTheDocument();
  expect(screen.getByTestId('download-filename-input')).toBeInTheDocument();
});

test('Granular export controls: without the image permission, screenshot and PDF items are disabled', async () => {
  setGranularExportControls(true);
  const props = renderWithExportPermissions({ data: true, image: false });
  await openDownloadMenu();

  IMAGE_EXPORT_LABELS.forEach(label =>
    expect(getMenuItem(label)).toHaveAttribute('aria-disabled', 'true'),
  );

  await userEvent.click(screen.getByText('Export screenshot (jpeg)'), {
    pointerEventsCheck: 0,
  });
  await userEvent.click(screen.getByText('Export as PDF'), {
    pointerEventsCheck: 0,
  });
  await userEvent.hover(screen.getByText('Export screenshot (png)'), {
    pointerEventsCheck: 0,
  });
  expect(downloadAsImage).not.toHaveBeenCalled();
  expect(downloadAsPdf).not.toHaveBeenCalled();
  expect(screen.queryByText('Transparent background')).not.toBeInTheDocument();

  // Data exports and the filename input keep working.
  expect(screen.getByTestId('download-filename-input')).toBeInTheDocument();
  await userEvent.hover(screen.getByText('Export to .CSV'));
  await userEvent.click(await screen.findByText('Without filter metadata'));
  expect(props.exportCSV).toHaveBeenCalledWith(SLICE_ID, FilterMetadata.None);
});

test.each(IMAGE_EXPORT_LABELS)(
  'Granular export controls: the disabled "%s" item explains the missing permission',
  async label => {
    setGranularExportControls(true);
    renderWithExportPermissions({ data: true, image: false });
    await openDownloadMenu();

    const trigger = getMenuItem(label)?.querySelector(
      '[data-test="tooltip-trigger"]',
    );
    expect(trigger).toBeInTheDocument();
    await userEvent.hover(trigger as Element, { pointerEventsCheck: 0 });
    expect(
      await screen.findByText(IMAGE_PERMISSION_TOOLTIP),
    ).toBeInTheDocument();
  },
);

test('Granular export controls: with only the image permission, the menu offers image exports and no data exports', async () => {
  setGranularExportControls(true);
  window.featureFlags = {
    ...window.featureFlags,
    [FeatureFlag.AllowFullCsvExport]: true,
  };
  const props = renderWithExportPermissions(
    { data: false, image: true },
    VizType.Table,
  );
  await openDownloadMenu();

  expect(screen.queryByText('Export to .CSV')).not.toBeInTheDocument();
  expect(screen.queryByText('Export to Excel')).not.toBeInTheDocument();
  expect(screen.queryByText('Export to full .CSV')).not.toBeInTheDocument();
  expect(screen.queryByText('Export to full Excel')).not.toBeInTheDocument();
  expect(screen.queryByTestId('tooltip-trigger')).not.toBeInTheDocument();

  await userEvent.type(
    screen.getByTestId('download-filename-input'),
    'my-chart',
  );
  await userEvent.click(screen.getByText('Export screenshot (jpeg)'));
  expect(downloadAsImage).toHaveBeenCalledWith(
    `.dashboard-chart-id-${SLICE_ID}`,
    props.slice.slice_name,
    true,
    expect.anything(),
    { filename: 'my-chart' },
    props.addWarningToast,
  );
});

test('Granular export controls: with only the image permission, a pivot table offers no pivoted exports', async () => {
  setGranularExportControls(true);
  renderWithExportPermissions({ data: false, image: true }, VizType.PivotTable);
  await openDownloadMenu();

  expect(screen.queryByText('Export to Pivoted .CSV')).not.toBeInTheDocument();
  expect(screen.queryByText('Export to Pivoted Excel')).not.toBeInTheDocument();
  expect(getMenuItem('Export as PDF')).not.toHaveAttribute(
    'aria-disabled',
    'true',
  );
});

test('Granular export controls: with neither permission, there is no Download menu', async () => {
  setGranularExportControls(true);
  renderWithExportPermissions({ data: false, image: false });
  await openMenu();

  expect(screen.getByText('Force refresh')).toBeInTheDocument();
  expect(screen.queryByText('Download')).not.toBeInTheDocument();
});

test('Granular export controls: an image-only chart without the image permission has no filename input', async () => {
  setGranularExportControls(true);
  renderWithExportPermissions(
    { data: true, image: false },
    VizType.BigNumberTotal,
  );
  await openDownloadMenu();

  expect(getMenuItem('Export screenshot (jpeg)')).toHaveAttribute(
    'aria-disabled',
    'true',
  );
  expect(getMenuItem('Export screenshot (png)')).toHaveAttribute(
    'aria-disabled',
    'true',
  );
  expect(screen.queryByText('Export to .CSV')).not.toBeInTheDocument();
  expect(
    screen.queryByTestId('download-filename-input'),
  ).not.toBeInTheDocument();
});

test('Granular export controls: an image-only chart with only the image permission keeps its image exports', async () => {
  setGranularExportControls(true);
  renderWithExportPermissions(
    { data: false, image: true },
    VizType.BigNumberTotal,
  );
  await openDownloadMenu();

  expect(getMenuItem('Export screenshot (jpeg)')).not.toHaveAttribute(
    'aria-disabled',
    'true',
  );
  expect(screen.getByTestId('download-filename-input')).toBeInTheDocument();
  expect(screen.queryByText('Export as PDF')).not.toBeInTheDocument();
});

test('Without granular export controls, image exports follow supersetCanDownload, not can_export_image', async () => {
  setGranularExportControls(false);
  const props = createProps();
  // The role holds neither `can_csv` nor `can_export_image`: with the flag
  // off, the prop alone decides.
  renderWrapper(props, { Gamma: [] });
  await openDownloadMenu();

  IMAGE_EXPORT_LABELS.forEach(label =>
    expect(getMenuItem(label)).not.toHaveAttribute('aria-disabled', 'true'),
  );
  expect(screen.queryByTestId('tooltip-trigger')).not.toBeInTheDocument();
  await userEvent.click(screen.getByText('Export as PDF'));
  expect(downloadAsPdf).toHaveBeenCalledTimes(1);
});

test('Without granular export controls, can_export_image does not add a Download menu', async () => {
  setGranularExportControls(false);
  renderWrapper(
    { ...createProps(), supersetCanDownload: false },
    { Gamma: [EXPORT_IMAGE_PERM, ['can_csv', 'Superset']] },
  );
  await openMenu();

  expect(screen.getByText('Force refresh')).toBeInTheDocument();
  expect(screen.queryByText('Download')).not.toBeInTheDocument();
});
