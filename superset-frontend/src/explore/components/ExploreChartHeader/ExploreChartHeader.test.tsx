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
  configure,
  createStore,
  render,
  screen,
  userEvent,
  waitFor,
  within,
} from 'spec/helpers/testing-library';
import fetchMock from 'fetch-mock';
import type { Store } from '@reduxjs/toolkit';
import reducerIndex from 'spec/helpers/reducerIndex';
import { ToastType, ToastMeta } from 'src/components/MessageToasts/types';
import * as chartAction from 'src/components/Chart/chartAction';
import * as saveModalActions from 'src/explore/actions/saveModalActions';
import * as downloadAsImage from 'src/utils/downloadAsImage';
import * as exploreUtils from 'src/explore/exploreUtils';
import {
  FeatureFlag,
  QueryFormData,
  VizType,
  getChartMetadataRegistry,
} from '@superset-ui/core';
import { toChartStateHistoryState } from 'src/explore/exploreUtils/exploreHistory';
import { useUnsavedChangesPrompt } from 'src/hooks/useUnsavedChangesPrompt';
import ExploreHeader, { ExploreChartHeaderProps } from '.';
import * as bootstrapData from 'src/utils/getBootstrapData';
import { UserRoles } from 'src/types/bootstrapTypes';
import fs from 'fs';
import path from 'path';

const chartEndpoint = 'glob:*api/v1/chart/*';

const EDIT_PROPERTIES_INITIAL_STATE = {
  explore: { can_overwrite: true, can_add: true },
};

// "View query" and "Run in SQL Lab" are offered only with this permission.
const VIEW_QUERY_USER = {
  userId: 1,
  username: 'viewer',
  permissions: {},
  roles: { Viewer: [['can_view_query', 'Dashboard']] },
};

fetchMock.get(chartEndpoint, { json: 'foo' });

// antd submenus mount their popups asynchronously (through rc-motion), so a
// nested menu item may not be queryable immediately after hovering its parent.
// Under parallel CI load that deferred mount can exceed the default 1s
// async query timeout, which made the export submenu tests flaky. Give async
// queries a wider budget so they keep polling until the popup renders.
configure({ asyncUtilTimeout: 5000 });

window.featureFlags = {
  [FeatureFlag.EmbeddableCharts]: true,
};

jest.mock('src/hooks/useUnsavedChangesPrompt', () => ({
  useUnsavedChangesPrompt: jest.fn(),
}));

const mockExportCurrentViewBehavior = () => {
  const registry = getChartMetadataRegistry();
  return jest.spyOn(registry, 'get').mockReturnValue({
    behaviors: ['EXPORT_CURRENT_VIEW'],
  } as any);
};

const createProps = (additionalProps = {}) =>
  ({
    chart: {
      id: 1,
      latestQueryFormData: {
        viz_type: VizType.Histogram,
        datasource: '49__table',
        slice_id: 318,
        url_params: {},
        granularity_sqla: 'time_start',
        time_range: 'No filter',
        all_columns_x: ['age'],
        adhoc_filters: [],
        row_limit: 10000,
        groupby: null,
        color_scheme: 'supersetColors',
        label_colors: {},
        link_length: '25',
        x_axis_label: 'age',
        y_axis_label: 'count',
        server_pagination: false,
      },
      chartStatus: 'rendered' as const,
      chartAlert: null,
      chartUpdateEndTime: null,
      chartUpdateStartTime: 0,
      lastRendered: 0,
      sliceFormData: null,
      queryController: null,
      queriesResponse: null,
      triggerQuery: false,
    },
    slice: {
      cache_timeout: null,
      changed_on: '2021-03-19T16:30:56.750230',
      changed_on_humanized: '7 days ago',
      datasource: 'FCC 2018 Survey',
      description: 'Simple description',
      description_markeddown: '',
      edit_url: '/chart/edit/318',
      form_data: {
        adhoc_filters: [],
        all_columns_x: ['age'],
        color_scheme: 'supersetColors',
        datasource: '49__table',
        granularity_sqla: 'time_start',
        groupby: null,
        label_colors: {},
        link_length: '25',
        queryFields: { groupby: 'groupby' },
        row_limit: 10000,
        slice_id: 318,
        time_range: 'No filter',
        url_params: {},
        viz_type: VizType.Histogram,
        x_axis_label: 'age',
        y_axis_label: 'count',
      },
      modified: '<span class="no-wrap">7 days ago</span>',
      slice_id: 318,
      slice_name: 'Age distribution of respondents',
      slice_url: '/explore/?form_data=%7B%22slice_id%22%3A%20318%7D',
    },
    sliceName: 'Age distribution of respondents',
    actions: {
      postChartFormData: jest.fn(),
      updateChartTitle: jest.fn(),
      fetchFaveStar: jest.fn(),
      saveFaveStar: jest.fn(),
      redirectSQLLab: jest.fn(),
    },
    user: {
      userId: 1,
    },
    metadata: {
      created_on_humanized: 'a week ago',
      changed_on_humanized: '2 days ago',
      editors: ['John Doe'],
      created_by: 'John Doe',
      changed_by: 'John Doe',
      dashboards: [{ id: 1, dashboard_title: 'Test' }],
    },
    canOverwrite: false,
    canDownload: false,
    isStarred: false,
    ...additionalProps,
  }) as unknown as ExploreChartHeaderProps;

fetchMock.post(
  'http://api/v1/chart/data?form_data=%7B%22slice_id%22%3A318%7D',
  { body: {} },
);
const PERMALINK_ENDPOINT = 'glob:*/api/v1/explore/permalink*';
const PERMALINK_URL = 'http://localhost/superset/explore/p/k1/';
const CHART_DATA_ENDPOINT = 'glob:*/api/v1/chart/data*';
const SHARE_ERROR_TEXT = 'Sorry, something went wrong. Try again later.';
const SEEDED_CHART_STATE = { sorting: [{ id: 'age', desc: true }] };
// The Share submenu is only offered to users holding can_share_chart.
const SHARE_USER = {
  userId: 1,
  username: 'sharer',
  permissions: {},
  roles: { Gamma: [['can_share_chart', 'Superset']] },
};
// Holds both permissions, for tests that need Share and "View query" offered.
const SHARE_AND_VIEW_QUERY_USER = {
  ...SHARE_USER,
  roles: {
    Gamma: [
      ['can_share_chart', 'Superset'],
      ['can_view_query', 'Dashboard'],
    ],
  },
};

// Redux store whose explore slice carries a persisted chart state for the
// chart the header renders, so the permalink payload has a chartState to send.
const createShareStore = () =>
  createStore(
    {
      user: SHARE_AND_VIEW_QUERY_USER,
      explore: {
        slice: { slice_id: 318 },
        chartStates: { 318: { state: SEEDED_CHART_STATE } },
      },
    },
    reducerIndex,
  );

const permalinkRequestBodies = () =>
  fetchMock.callHistory
    .calls(/api\/v1\/explore\/permalink/)
    .map(call => JSON.parse(String(call.options?.body)));

const toastsOfType = (store: Store, toastType: ToastType) =>
  (store.getState() as { messageToasts: ToastMeta[] }).messageToasts.filter(
    toast => toast.toastType === toastType,
  );

const stubClipboard = () => {
  const writeText = jest.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, 'clipboard', {
    value: { writeText },
    configurable: true,
    writable: true,
  });
  return writeText;
};

// The mailto flow assigns window.location.href; stub a writable location for
// the duration of `run` and always restore the real one, even on failure.
const stubMailtoLocation = async (
  run: (mockedLocation: { href: string }) => Promise<void>,
) => {
  const mockedLocation = {
    href: '',
    search: '',
    origin: 'http://localhost',
    pathname: '/explore/',
  };
  const locationSpy = jest
    .spyOn(window, 'location', 'get')
    .mockReturnValue(mockedLocation as unknown as Location);
  try {
    await run(mockedLocation);
  } finally {
    locationSpy.mockRestore();
  }
};

const openShareSubmenu = async () => {
  await userEvent.click(screen.getByLabelText('Menu actions trigger'));
  await userEvent.hover(await screen.findByText('Share'));
};

jest.setTimeout(15000); // ✅ Applies to all tests in this suite

function setupChartHeaderCase() {
  jest.clearAllMocks();

  (useUnsavedChangesPrompt as jest.Mock).mockReturnValue({
    showModal: false,
    setShowModal: jest.fn(),
    handleConfirmNavigation: jest.fn(),
    handleSaveAndCloseModal: jest.fn(),
    triggerManualSave: jest.fn(),
  });
}

test.each<{
  name: string;
  roles: UserRoles;
  editors: number[];
  extraEditors: number[];
  granted: boolean;
  canOverwrite?: boolean;
  managed?: boolean;
  preview?: boolean;
  newChart?: boolean;
  canWrite?: boolean;
}>([
  {
    name: 'admin',
    roles: { Admin: [] },
    editors: [],
    extraEditors: [],
    granted: true,
  },
  {
    name: 'extra editor',
    roles: { Gamma: [] },
    editors: [],
    extraEditors: [7],
    granted: true,
  },
  {
    name: 'read-only extra editor',
    roles: { Gamma: [] },
    editors: [],
    extraEditors: [7],
    canWrite: false,
    granted: false,
  },
  {
    name: 'unrecoverable malformed editor IDs',
    roles: { Gamma: [] },
    editors: JSON.parse('[null]'),
    extraEditors: [],
    granted: false,
  },
  {
    name: 'valid extra editor with malformed editors',
    roles: { Gamma: [] },
    editors: JSON.parse('[null, "invalid", {}]'),
    extraEditors: [7],
    granted: true,
  },
  {
    name: 'owner subject',
    roles: { Gamma: [] },
    editors: [8],
    extraEditors: [],
    granted: true,
  },
  {
    name: 'unrelated viewer',
    roles: { Gamma: [] },
    editors: [99],
    extraEditors: [98],
    granted: false,
  },
  {
    name: 'store grant',
    roles: { Gamma: [] },
    editors: [],
    extraEditors: [],
    canOverwrite: true,
    granted: true,
  },
  {
    name: 'managed admin',
    roles: { Admin: [] },
    editors: [],
    extraEditors: [],
    managed: true,
    canOverwrite: true,
    granted: false,
  },
  {
    name: 'admin preview',
    roles: { Admin: [] },
    editors: [],
    extraEditors: [],
    preview: true,
    granted: false,
  },
  {
    name: 'new chart',
    roles: { Gamma: [] },
    editors: [],
    extraEditors: [],
    newChart: true,
    canWrite: false,
    granted: true,
  },
])(
  'chart title editability for $name',
  async ({
    roles,
    editors,
    extraEditors,
    granted,
    canOverwrite = false,
    managed = false,
    preview = false,
    newChart = false,
    canWrite = true,
  }) => {
    setupChartHeaderCase();
    const bootstrap = bootstrapData.default();
    const bootstrapSpy = jest.spyOn(bootstrapData, 'default').mockReturnValue({
      ...bootstrap,
      common: { ...bootstrap.common, user_subjects: [7, 8] },
    });
    const props = createProps({
      canOverwrite,
      user: { userId: 1, username: 'viewer', permissions: {}, roles },
    });
    props.slice = newChart
      ? null
      : {
          ...props.slice!,
          editors,
          extra_editors: extraEditors,
          is_managed_externally: managed,
        };
    try {
      render(<ExploreHeader {...props} />, {
        useRedux: true,
        initialState: {
          explore: { can_add: canWrite },
          versionHistory: {
            entityType: 'chart',
            preview: preview ? { versionUuid: 'old-version' } : null,
          },
        },
      });
      const title = screen.getByRole('textbox', { name: 'Chart title' });
      if (granted) {
        expect(title).toBeEnabled();
        await userEvent.clear(title);
        await userEvent.type(title, 'Renamed chart');
        await userEvent.tab();
        expect(props.actions.updateChartTitle).toHaveBeenCalledWith(
          'Renamed chart',
        );
      } else {
        expect(title).toBeDisabled();
        expect(props.actions.updateChartTitle).not.toHaveBeenCalled();
      }
    } finally {
      bootstrapSpy.mockRestore();
    }
  },
);

test('Cancelling changes to the properties should reset previous properties', async () => {
  setupChartHeaderCase();
  const props = createProps();
  render(<ExploreHeader {...props} />, {
    useRedux: true,
    initialState: EDIT_PROPERTIES_INITIAL_STATE,
  });
  const newChartName = 'New chart name';
  const prevChartName = props.sliceName;

  // Wait for the component to render with the chart title
  expect(
    await screen.findByDisplayValue(prevChartName ?? ''),
  ).toBeInTheDocument();

  await userEvent.click(screen.getByLabelText('Menu actions trigger'));
  await userEvent.click(screen.getByText('Edit chart properties'));

  const nameInput = await screen.findByRole('textbox', { name: 'Name' });

  await userEvent.clear(nameInput);
  await userEvent.type(nameInput, newChartName);

  expect(screen.getByDisplayValue(newChartName)).toBeInTheDocument();

  await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));

  // Wait for the modal to close
  await waitFor(() => {
    expect(
      screen.queryByRole('textbox', { name: 'Name' }),
    ).not.toBeInTheDocument();
  });

  await userEvent.click(screen.getByLabelText('Menu actions trigger'));
  await userEvent.click(screen.getByText('Edit chart properties'));

  // Wait for the modal to reopen and verify the name was reset
  const reopenedNameInput = await screen.findByRole('textbox', {
    name: 'Name',
  });
  expect(reopenedNameInput).toHaveValue(prevChartName ?? '');
});

test('renders the metadata bar when saved', async () => {
  setupChartHeaderCase();
  const props = createProps({ showTitlePanelItems: true });
  render(<ExploreHeader {...props} />, { useRedux: true });
  expect(await screen.findByText('Added to 1 dashboard')).toBeInTheDocument();
  expect(await screen.findByText('Simple description')).toBeInTheDocument();
  expect(await screen.findByText('John Doe')).toBeInTheDocument();
  expect(await screen.findByText('2 days ago')).toBeInTheDocument();
});

test('renders the chart ID in the metadata bar', async () => {
  setupChartHeaderCase();
  const props = createProps({ showTitlePanelItems: true });
  render(<ExploreHeader {...props} />, { useRedux: true });
  expect(await screen.findByText('ID: 318')).toBeInTheDocument();
});

test('renders the chart name as a screen-reader page heading', async () => {
  setupChartHeaderCase();
  const props = createProps();
  render(<ExploreHeader {...props} />, { useRedux: true });
  expect(
    await screen.findByRole('heading', {
      level: 1,
      name: 'Age distribution of respondents',
    }),
  ).toBeInTheDocument();
});

test('Changes "Added to X dashboards" to plural when more than 1 dashboard', async () => {
  setupChartHeaderCase();
  const props = createProps({ showTitlePanelItems: true });
  render(
    <ExploreHeader
      {...props}
      metadata={{
        ...props.metadata!,
        dashboards: [
          { id: 1, dashboard_title: 'Test' },
          { id: 2, dashboard_title: 'Test2' },
        ],
      }}
    />,
    { useRedux: true },
  );
  expect(await screen.findByText('Added to 2 dashboards')).toBeInTheDocument();
});

test('does not render the metadata bar when not saved', async () => {
  setupChartHeaderCase();
  const props = createProps({ showTitlePanelItems: true, slice: null });
  render(<ExploreHeader {...props} />, { useRedux: true });
  await waitFor(() =>
    expect(screen.queryByText('Added to 1 dashboard')).not.toBeInTheDocument(),
  );
});

test('does not show unsaved changes for new charts on initial load', async () => {
  setupChartHeaderCase();
  const props = createProps({
    slice: null,
    sliceName: '',
    chart: {
      ...createProps().chart,
      sliceFormData: null,
    },
    formData: {
      viz_type: VizType.Histogram,
      datasource: '49__table',
    },
  });

  render(<ExploreHeader {...props} />, { useRedux: true });

  expect(
    await screen.findByText(/add the name of the chart/i),
  ).toBeInTheDocument();

  expect(useUnsavedChangesPrompt).toHaveBeenCalledWith(
    expect.objectContaining({
      hasUnsavedChanges: false,
    }),
  );
});

test('shows unsaved changes for new charts when user makes changes', async () => {
  setupChartHeaderCase();
  const initialFormData = {
    viz_type: VizType.Histogram,
    datasource: '49__table',
    metrics: ['count'],
  };

  const modifiedFormData = {
    ...initialFormData,
    metrics: ['count', 'sum'],
  };

  const props = createProps({
    slice: null,
    sliceName: '',
    chart: {
      ...createProps().chart,
      sliceFormData: null,
    },
    formData: initialFormData,
  });

  const { rerender } = render(<ExploreHeader {...props} />, {
    useRedux: true,
  });

  // Initial render should not have unsaved changes
  expect(useUnsavedChangesPrompt).toHaveBeenLastCalledWith(
    expect.objectContaining({
      hasUnsavedChanges: false,
    }),
  );

  // Simulate user making changes
  const modifiedProps = {
    ...props,
    formData: modifiedFormData,
  };

  rerender(<ExploreHeader {...modifiedProps} />);

  await waitFor(() => {
    expect(useUnsavedChangesPrompt).toHaveBeenLastCalledWith(
      expect.objectContaining({
        hasUnsavedChanges: true,
      }),
    );
  });
});
test('shows unsaved changes for existing charts when form data differs from saved', async () => {
  setupChartHeaderCase();
  const savedFormData = {
    viz_type: VizType.Histogram,
    datasource: '49__table',
    metrics: ['count'],
  };

  const currentFormData = {
    ...savedFormData,
    metrics: ['sum'],
  };

  const props = createProps({
    formData: currentFormData,
    chart: {
      ...createProps().chart,
      sliceFormData: savedFormData,
    },
  });

  render(<ExploreHeader {...props} />, { useRedux: true });

  expect(useUnsavedChangesPrompt).toHaveBeenCalledWith(
    expect.objectContaining({
      hasUnsavedChanges: true,
    }),
  );
});

test('does not show unsaved changes for existing charts when form data matches saved', async () => {
  setupChartHeaderCase();
  const baseFormData = {
    viz_type: VizType.Histogram,
    datasource: '49__table',
    slice_id: 318,
    url_params: {},
    granularity_sqla: 'time_start',
    time_range: 'No filter',
    all_columns_x: ['age'],
    adhoc_filters: [],
    row_limit: 10000,
    groupby: null,
    color_scheme: 'supersetColors',
    label_colors: {},
    link_length: '25',
    x_axis_label: 'age',
    y_axis_label: 'count',
  };

  const props = createProps({
    formData: baseFormData,
    sliceName: 'Age distribution of respondents',
    chart: {
      ...createProps().chart,
      sliceFormData: { ...baseFormData },
    },
  });

  render(<ExploreHeader {...props} />, { useRedux: true });

  expect(useUnsavedChangesPrompt).toHaveBeenCalledWith(
    expect.objectContaining({
      hasUnsavedChanges: false,
    }),
  );
});

test('treats chart states of the same chart as in place transitions', async () => {
  setupChartHeaderCase();
  const formData = {
    viz_type: VizType.Histogram,
    datasource: '49__table',
    slice_id: 318,
  } as QueryFormData;
  render(<ExploreHeader {...createProps({ formData })} />, {
    useRedux: true,
  });

  const [{ isInPlaceTransition }] = (useUnsavedChangesPrompt as jest.Mock).mock
    .lastCall;

  expect(
    isInPlaceTransition(
      toChartStateHistoryState({ ...formData, row_limit: 10 }),
    ),
  ).toBe(true);
  expect(
    isInPlaceTransition(
      toChartStateHistoryState({ ...formData, slice_id: 42 }),
    ),
  ).toBe(false);
  expect(isInPlaceTransition({ fromDashboard: true })).toBe(false);
  expect(isInPlaceTransition(undefined)).toBe(false);
});

test('Save chart', async () => {
  setupChartHeaderCase();
  const setSaveChartModalVisibilitySpy = jest.spyOn(
    saveModalActions,
    'setSaveChartModalVisibility',
  );

  const setSaveChartModalVisibilityMock =
    setSaveChartModalVisibilitySpy as jest.Mock;

  const triggerManualSave = jest.fn(() => {
    setSaveChartModalVisibilityMock(true);
  });

  (useUnsavedChangesPrompt as jest.Mock).mockReturnValue({
    showModal: false,
    setShowModal: jest.fn(),
    handleConfirmNavigation: jest.fn(),
    handleSaveAndCloseModal: jest.fn(),
    triggerManualSave,
  });

  const props = createProps();
  render(<ExploreHeader {...props} />, { useRedux: true });

  const saveButton: HTMLElement = await screen.findByRole('button', {
    name: /save/i,
  });

  await userEvent.click(saveButton);

  expect(triggerManualSave).toHaveBeenCalled();
  expect(setSaveChartModalVisibilityMock).toHaveBeenCalledWith(true);

  setSaveChartModalVisibilityMock.mockClear();
});

test('the Save button is named by its text alone', async () => {
  setupChartHeaderCase();
  render(<ExploreHeader {...createProps()} />, { useRedux: true });
  expect(
    await screen.findByRole('button', { name: 'Save' }),
  ).toBeInTheDocument();
});

test('Save disabled', async () => {
  setupChartHeaderCase();
  const triggerManualSave = jest.fn();

  (useUnsavedChangesPrompt as jest.Mock).mockReturnValue({
    showModal: false,
    setShowModal: jest.fn(),
    handleConfirmNavigation: jest.fn(),
    handleSaveAndCloseModal: jest.fn(),
    triggerManualSave,
  });

  const props = createProps();
  render(<ExploreHeader {...props} saveDisabled />, { useRedux: true });

  const saveButton: HTMLElement = await screen.findByRole('button', {
    name: /save/i,
  });

  expect(saveButton).toBeDisabled();

  await userEvent.click(saveButton);

  expect(triggerManualSave).not.toHaveBeenCalled();
});

test('should render UnsavedChangesModal when showModal is true', async () => {
  setupChartHeaderCase();
  const props = createProps();

  (useUnsavedChangesPrompt as jest.Mock).mockReturnValue({
    showModal: true,
    setShowModal: jest.fn(),
    handleConfirmNavigation: jest.fn(),
    handleSaveAndCloseModal: jest.fn(),
    triggerManualSave: jest.fn(),
  });

  render(<ExploreHeader {...props} />, { useRedux: true });

  expect(await screen.findByRole('dialog')).toBeInTheDocument();
  expect(
    await screen.findByText('Save changes to your chart?'),
  ).toBeInTheDocument();
  expect(
    await screen.findByText("If you don't save, changes will be lost."),
  ).toBeInTheDocument();
});

test('should call handleSaveAndCloseModal when clicking Save in UnsavedChangesModal', async () => {
  setupChartHeaderCase();
  const handleSaveAndCloseModal = jest.fn();

  (useUnsavedChangesPrompt as jest.Mock).mockReturnValue({
    showModal: true,
    setShowModal: jest.fn(),
    handleConfirmNavigation: jest.fn(),
    handleSaveAndCloseModal,
    triggerManualSave: jest.fn(),
  });

  const props = createProps();
  render(<ExploreHeader {...props} />, { useRedux: true });

  const modal: HTMLElement = await screen.findByRole('dialog');
  const saveButton: HTMLElement = within(modal).getByRole('button', {
    name: /save/i,
  });

  await userEvent.click(saveButton);

  expect(handleSaveAndCloseModal).toHaveBeenCalled();
});

test('should call handleConfirmNavigation when clicking Discard in UnsavedChangesModal', async () => {
  setupChartHeaderCase();
  const handleConfirmNavigation = jest.fn();

  (useUnsavedChangesPrompt as jest.Mock).mockReturnValue({
    showModal: true,
    setShowModal: jest.fn(),
    handleConfirmNavigation,
    handleSaveAndCloseModal: jest.fn(),
    triggerManualSave: jest.fn(),
  });

  const props = createProps();
  render(<ExploreHeader {...props} />, { useRedux: true });

  const modal: HTMLElement = await screen.findByRole('dialog');
  const discardButton: HTMLElement = within(modal).getByRole('button', {
    name: /discard/i,
  });

  await userEvent.click(discardButton);

  expect(handleConfirmNavigation).toHaveBeenCalled();
});

test('should call setShowModal(false) when clicking close button in UnsavedChangesModal', async () => {
  setupChartHeaderCase();
  const setShowModal = jest.fn();

  (useUnsavedChangesPrompt as jest.Mock).mockReturnValue({
    showModal: true,
    setShowModal,
    handleConfirmNavigation: jest.fn(),
    handleSaveAndCloseModal: jest.fn(),
    triggerManualSave: jest.fn(),
  });

  const props = createProps();
  render(<ExploreHeader {...props} />, { useRedux: true });

  const closeButton: HTMLElement = await screen.findByRole('button', {
    name: /close/i,
  });

  await userEvent.click(closeButton);

  expect(setShowModal).toHaveBeenCalledWith(false);
});

test('renders Matrixify tag when matrixify is enabled', async () => {
  setupChartHeaderCase();
  const props = createProps({
    formData: {
      ...createProps().chart.latestQueryFormData,
      matrixify_enable: true,
      matrixify_mode_rows: 'metrics',
      matrixify_rows: [{ label: 'COUNT(*)', expressionType: 'SIMPLE' }],
    },
  });
  render(<ExploreHeader {...props} />, { useRedux: true });

  const matrixifyTag = await screen.findByText('Matrixified');
  expect(matrixifyTag).toBeInTheDocument();
});

test('does not render Matrixify tag when matrixify is disabled', async () => {
  setupChartHeaderCase();
  const props = createProps({
    formData: {
      ...createProps().chart.latestQueryFormData,
    },
  });
  render(<ExploreHeader {...props} />, { useRedux: true });

  await waitFor(() => {
    expect(screen.queryByText('Matrixified')).not.toBeInTheDocument();
  });
});

jest.setTimeout(15000); // ✅ Applies to all tests in this suite

const originalClipboard = Object.getOwnPropertyDescriptor(
  navigator,
  'clipboard',
);
const originalFeatureFlags = window.featureFlags;

function setupAdditionalActions() {
  (useUnsavedChangesPrompt as jest.Mock).mockReturnValue({
    showModal: false,
    setShowModal: jest.fn(),
    handleConfirmNavigation: jest.fn(),
    handleSaveAndCloseModal: jest.fn(),
    triggerManualSave: jest.fn(),
  });
  return () => {
    if (originalClipboard) {
      Object.defineProperty(navigator, 'clipboard', originalClipboard);
    } else {
      Reflect.deleteProperty(navigator, 'clipboard');
    }
    window.featureFlags = originalFeatureFlags;
    fetchMock.removeRoutes({
      names: ['permalink-create', 'chart-data-query'],
    });
    fetchMock.clearHistory();
  };
}

test.each(
  ['semantic_view', 'table', 'query'].flatMap(type =>
    [true, false].map(saved => ({ type, saved })),
  ),
)(
  'Explore SQL Lab action respects datasource $type (saved=$saved)',
  async ({ type, saved }) => {
    const restoreAdditionalActions = setupAdditionalActions();
    try {
      const props = createProps(saved ? {} : { slice: null });
      props.chart.latestQueryFormData = {
        ...props.chart.latestQueryFormData,
        datasource: `49__${type}`,
        slice_id: saved ? 318 : undefined,
      };
      render(<ExploreHeader {...props} />, {
        useRedux: true,
        initialState: { user: VIEW_QUERY_USER },
      });
      await userEvent.click(
        await screen.findByLabelText('Menu actions trigger'),
      );
      expect(await screen.findByText('View query')).toBeInTheDocument();
      if (type === 'semantic_view') {
        expect(screen.queryByText('Run in SQL Lab')).not.toBeInTheDocument();
      } else {
        expect(screen.getByText('Run in SQL Lab')).toBeInTheDocument();
      }
    } finally {
      restoreAdditionalActions();
    }
  },
);

test('Should render a button', async () => {
  const restoreAdditionalActions = setupAdditionalActions();
  try {
    const props = createProps();
    render(<ExploreHeader {...props} />, { useRedux: true });
    expect(
      await screen.findByLabelText('Menu actions trigger'),
    ).toBeInTheDocument();
  } finally {
    restoreAdditionalActions();
  }
});

test('Should open a menu', async () => {
  const restoreAdditionalActions = setupAdditionalActions();
  try {
    const props = createProps();
    render(<ExploreHeader {...props} />, {
      useRedux: true,
      initialState: {
        ...EDIT_PROPERTIES_INITIAL_STATE,
        user: SHARE_AND_VIEW_QUERY_USER,
      },
    });

    await userEvent.click(screen.getByLabelText('Menu actions trigger'));

    expect(
      await screen.findByText('Edit chart properties'),
    ).toBeInTheDocument();
    expect(screen.getByText('Data Export Options')).toBeInTheDocument();
    expect(screen.getByText('Share')).toBeInTheDocument();
    expect(screen.getByText('View query')).toBeInTheDocument();
    expect(screen.getByText('Run in SQL Lab')).toBeInTheDocument();

    expect(
      screen.queryByText('Set up an email report'),
    ).not.toBeInTheDocument();
    expect(screen.queryByText('Manage email report')).not.toBeInTheDocument();
  } finally {
    restoreAdditionalActions();
  }
});

test('Should open all data download submenu', async () => {
  const restoreAdditionalActions = setupAdditionalActions();
  try {
    const props = createProps();
    render(<ExploreHeader {...props} />, {
      useRedux: true,
    });

    await userEvent.click(screen.getByLabelText('Menu actions trigger'));

    await userEvent.hover(await screen.findByText('Data Export Options'));
    await userEvent.hover(await screen.findByText('Export All Data'));

    expect(await screen.findByText('Export to .CSV')).toBeInTheDocument();
    expect(await screen.findByText('Export to .JSON')).toBeInTheDocument();
    expect(await screen.findByText('Export to Excel')).toBeInTheDocument();
    expect(
      await screen.findByText('Export screenshot (jpeg)'),
    ).toBeInTheDocument();
  } finally {
    restoreAdditionalActions();
  }
});

test('Should open current view data download submenu', async () => {
  const restoreAdditionalActions = setupAdditionalActions();
  try {
    const props = createProps();
    props.chart.latestQueryFormData.viz_type = VizType.Table;

    // Force-enable EXPORT_CURRENT_VIEW for this viz in this test
    const registry = getChartMetadataRegistry();
    const getSpy = jest.spyOn(registry, 'get').mockReturnValue({
      behaviors: ['EXPORT_CURRENT_VIEW'],
    } as any);

    render(<ExploreHeader {...props} />, { useRedux: true });

    await userEvent.click(screen.getByLabelText('Menu actions trigger'));
    await userEvent.hover(await screen.findByText('Data Export Options'));

    // Now the submenu should exist
    await userEvent.hover(await screen.findByText('Export Current View'));

    expect(await screen.findByText('Export to .CSV')).toBeInTheDocument();
    expect(await screen.findByText('Export to .JSON')).toBeInTheDocument();
    expect(
      await screen.findByText(/Export to (Excel|\.XLSX)/i),
    ).toBeInTheDocument();
    expect(
      await screen.findByText('Export screenshot (jpeg)'),
    ).toBeInTheDocument();

    getSpy.mockRestore();
  } finally {
    restoreAdditionalActions();
  }
});

test('Should open share submenu', async () => {
  const restoreAdditionalActions = setupAdditionalActions();
  try {
    const props = createProps();
    render(<ExploreHeader {...props} />, {
      useRedux: true,
      initialState: { user: SHARE_USER },
    });

    await userEvent.click(screen.getByLabelText('Menu actions trigger'));

    expect(
      screen.queryByText('Copy permalink to clipboard'),
    ).not.toBeInTheDocument();
    expect(screen.queryByText('Embed code')).not.toBeInTheDocument();
    expect(screen.queryByText('Share chart by email')).not.toBeInTheDocument();

    expect(screen.getByText('Share')).toBeInTheDocument();
    await userEvent.hover(screen.getByText('Share'));
    expect(
      await screen.findByText('Copy permalink to clipboard'),
    ).toBeInTheDocument();
    expect(await screen.findByText('Embed code')).toBeInTheDocument();
    expect(await screen.findByText('Share chart by email')).toBeInTheDocument();
  } finally {
    restoreAdditionalActions();
  }
});

test('Copy permalink requests a permalink with the chart state, copies it, and shows a success toast', async () => {
  const restoreAdditionalActions = setupAdditionalActions();
  try {
    fetchMock.post(
      PERMALINK_ENDPOINT,
      { key: 'k1', url: PERMALINK_URL },
      { name: 'permalink-create' },
    );
    const writeText = stubClipboard();
    const store = createShareStore();
    render(<ExploreHeader {...createProps()} />, { store });

    await openShareSubmenu();
    await userEvent.click(
      await screen.findByText('Copy permalink to clipboard'),
    );

    await waitFor(() => expect(writeText).toHaveBeenCalledWith(PERMALINK_URL));
    await waitFor(() =>
      expect(toastsOfType(store, ToastType.Success)).toEqual([
        expect.objectContaining({ text: 'Copied to clipboard!' }),
      ]),
    );
    const [body] = permalinkRequestBodies();
    expect(body.formData.datasource).toBe('49__table');
    expect(body.chartState).toEqual(SEEDED_CHART_STATE);
    expect(toastsOfType(store, ToastType.Danger)).toHaveLength(0);
  } finally {
    restoreAdditionalActions();
  }
});

test('Copy permalink shows a danger toast and copies nothing when the permalink request fails', async () => {
  const restoreAdditionalActions = setupAdditionalActions();
  try {
    fetchMock.post(PERMALINK_ENDPOINT, 500, { name: 'permalink-create' });
    const writeText = stubClipboard();
    const store = createShareStore();
    render(<ExploreHeader {...createProps()} />, { store });

    await openShareSubmenu();
    await userEvent.click(
      await screen.findByText('Copy permalink to clipboard'),
    );

    await waitFor(() =>
      expect(toastsOfType(store, ToastType.Danger)).toEqual([
        expect.objectContaining({ text: SHARE_ERROR_TEXT }),
      ]),
    );
    expect(writeText).not.toHaveBeenCalled();
    expect(toastsOfType(store, ToastType.Success)).toHaveLength(0);
  } finally {
    restoreAdditionalActions();
  }
});

test('Copy permalink shows a danger toast without calling the API when there is no datasource', async () => {
  const restoreAdditionalActions = setupAdditionalActions();
  try {
    fetchMock.post(
      PERMALINK_ENDPOINT,
      { key: 'k1', url: PERMALINK_URL },
      { name: 'permalink-create' },
    );
    const writeText = stubClipboard();
    const store = createShareStore();
    const props = createProps();
    props.chart.latestQueryFormData = {
      ...props.chart.latestQueryFormData,
      datasource: undefined,
    } as unknown as typeof props.chart.latestQueryFormData;
    render(<ExploreHeader {...props} />, { store });

    await openShareSubmenu();
    await userEvent.click(
      await screen.findByText('Copy permalink to clipboard'),
    );

    await waitFor(() =>
      expect(toastsOfType(store, ToastType.Danger)).toEqual([
        expect.objectContaining({ text: SHARE_ERROR_TEXT }),
      ]),
    );
    expect(permalinkRequestBodies()).toHaveLength(0);
    expect(writeText).not.toHaveBeenCalled();
  } finally {
    restoreAdditionalActions();
  }
});

test('Share chart by email opens a mailto link containing the permalink', async () => {
  const restoreAdditionalActions = setupAdditionalActions();
  try {
    fetchMock.post(
      PERMALINK_ENDPOINT,
      { key: 'k1', url: PERMALINK_URL },
      { name: 'permalink-create' },
    );
    await stubMailtoLocation(async mockedLocation => {
      render(<ExploreHeader {...createProps()} />, {
        store: createShareStore(),
      });

      await openShareSubmenu();
      await userEvent.click(await screen.findByText('Share chart by email'));

      await waitFor(() => expect(mockedLocation.href).not.toBe(''));
      expect(mockedLocation.href.startsWith('mailto:?Subject=')).toBe(true);
      expect(decodeURIComponent(mockedLocation.href)).toContain(
        `Check out this chart: ${PERMALINK_URL}`,
      );
    });
  } finally {
    restoreAdditionalActions();
  }
});

test('Share chart by email shows a danger toast and no mailto link when the permalink request fails', async () => {
  const restoreAdditionalActions = setupAdditionalActions();
  try {
    fetchMock.post(PERMALINK_ENDPOINT, 500, { name: 'permalink-create' });
    await stubMailtoLocation(async mockedLocation => {
      const store = createShareStore();
      render(<ExploreHeader {...createProps()} />, { store });

      await openShareSubmenu();
      await userEvent.click(await screen.findByText('Share chart by email'));

      await waitFor(() =>
        expect(toastsOfType(store, ToastType.Danger)).toEqual([
          expect.objectContaining({ text: SHARE_ERROR_TEXT }),
        ]),
      );
      expect(mockedLocation.href).toBe('');
    });
  } finally {
    restoreAdditionalActions();
  }
});

test('Embed code opens a modal whose textarea holds the chart iframe', async () => {
  const restoreAdditionalActions = setupAdditionalActions();
  try {
    fetchMock.post(
      PERMALINK_ENDPOINT,
      { key: 'k1', url: PERMALINK_URL },
      { name: 'permalink-create' },
    );
    render(<ExploreHeader {...createProps()} />, { store: createShareStore() });

    await openShareSubmenu();
    await userEvent.click(await screen.findByTestId('embed-code-button'));

    const textarea = await screen.findByTestId('embed-code-textarea');
    await waitFor(() =>
      expect((textarea as HTMLTextAreaElement).value).toContain('<iframe'),
    );
    expect((textarea as HTMLTextAreaElement).value).toContain(
      `src="${PERMALINK_URL}?standalone=1&height=400"`,
    );
  } finally {
    restoreAdditionalActions();
  }
});

test('Embed code is not offered when the EmbeddableCharts feature flag is off', async () => {
  const restoreAdditionalActions = setupAdditionalActions();
  try {
    window.featureFlags = { [FeatureFlag.EmbeddableCharts]: false };
    render(<ExploreHeader {...createProps()} />, { store: createShareStore() });

    await openShareSubmenu();

    expect(
      await screen.findByText('Copy permalink to clipboard'),
    ).toBeInTheDocument();
    expect(screen.queryByText('Embed code')).not.toBeInTheDocument();
  } finally {
    restoreAdditionalActions();
  }
});

test('View query renders the generated SQL and Close dismisses the modal', async () => {
  const restoreAdditionalActions = setupAdditionalActions();
  try {
    fetchMock.post(
      CHART_DATA_ENDPOINT,
      { result: [{ query: 'SELECT age FROM survey', language: 'sql' }] },
      { name: 'chart-data-query' },
    );
    // The rendered chart's query form data diverges from the saved slice, so
    // the request must carry the rendered values to match.
    const props = createProps();
    props.chart.latestQueryFormData = {
      ...props.chart.latestQueryFormData,
      time_range: 'Last week',
      row_limit: 123,
    };
    render(<ExploreHeader {...props} />, { store: createShareStore() });

    await userEvent.click(screen.getByLabelText('Menu actions trigger'));
    await userEvent.click(screen.getByText('View query'));

    const dialog = await screen.findByRole('dialog');
    await waitFor(() =>
      expect(dialog).toHaveTextContent('SELECT age FROM survey'),
    );

    const [chartDataCall] = fetchMock.callHistory.calls('chart-data-query');
    const requestBody = JSON.parse(String(chartDataCall.options?.body));
    const { latestQueryFormData } = props.chart;
    expect(props.slice?.form_data?.time_range).not.toBe('Last week');
    expect(requestBody).toMatchObject({
      result_type: 'query',
      datasource: { id: 49, type: 'table' },
      form_data: {
        viz_type: latestQueryFormData.viz_type,
        datasource: latestQueryFormData.datasource,
        slice_id: latestQueryFormData.slice_id,
        all_columns_x: latestQueryFormData.all_columns_x,
        time_range: 'Last week',
        row_limit: 123,
      },
    });

    await userEvent.click(
      within(dialog).getByRole('button', { name: /close/i }),
    );

    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument(),
    );
    expect(
      screen.queryByText(/SELECT age FROM survey/),
    ).not.toBeInTheDocument();
  } finally {
    restoreAdditionalActions();
  }
});

test('Should call onOpenPropertiesModal when click on "Edit chart properties"', async () => {
  const restoreAdditionalActions = setupAdditionalActions();
  try {
    const props = createProps();
    render(<ExploreHeader {...props} />, {
      useRedux: true,
      initialState: EDIT_PROPERTIES_INITIAL_STATE,
    });
    expect(props.actions.redirectSQLLab).toHaveBeenCalledTimes(0);
    await userEvent.click(screen.getByLabelText('Menu actions trigger'));
    await userEvent.click(
      screen.getByRole('menuitem', { name: 'Edit chart properties' }),
    );
    expect(
      await screen.findByText('Edit chart properties'),
    ).toBeInTheDocument();
  } finally {
    restoreAdditionalActions();
  }
});

test('Should call getChartDataRequest when click on "View query"', async () => {
  const restoreAdditionalActions = setupAdditionalActions();
  try {
    const props = createProps();
    const getChartDataRequest = jest.spyOn(chartAction, 'getChartDataRequest');
    render(<ExploreHeader {...props} />, {
      useRedux: true,
      initialState: { user: VIEW_QUERY_USER },
    });

    expect(getChartDataRequest).toHaveBeenCalledTimes(0);
    await userEvent.click(screen.getByLabelText('Menu actions trigger'));
    expect(getChartDataRequest).toHaveBeenCalledTimes(0);

    const menuItem = screen.getByText('View query').parentElement!;
    await userEvent.click(menuItem);

    await waitFor(() => expect(getChartDataRequest).toHaveBeenCalledTimes(1));
  } finally {
    restoreAdditionalActions();
  }
});

test('Should call onOpenInEditor when click on "Run in SQL Lab"', async () => {
  const restoreAdditionalActions = setupAdditionalActions();
  try {
    const props = createProps();
    render(<ExploreHeader {...props} />, {
      useRedux: true,
      initialState: { user: VIEW_QUERY_USER },
    });
    expect(await screen.findByText('Save')).toBeInTheDocument();

    expect(props.actions.redirectSQLLab).toHaveBeenCalledTimes(0);
    await userEvent.click(screen.getByLabelText('Menu actions trigger'));
    expect(props.actions.redirectSQLLab).toHaveBeenCalledTimes(0);

    await userEvent.click(
      screen.getByRole('menuitem', { name: 'Run in SQL Lab' }),
    );
    expect(props.actions.redirectSQLLab).toHaveBeenCalledTimes(1);
  } finally {
    restoreAdditionalActions();
  }
});

let spyDownloadAsImage: jest.SpyInstance;
let spyExportChart: jest.SpyInstance;

function setupExportSpies() {
  spyDownloadAsImage = jest.spyOn(downloadAsImage, 'default');
  spyExportChart = jest.spyOn(exploreUtils, 'exportChart');

  (useUnsavedChangesPrompt as jest.Mock).mockReturnValue({
    showModal: false,
    setShowModal: jest.fn(),
    handleConfirmNavigation: jest.fn(),
    handleSaveAndCloseModal: jest.fn(),
    triggerManualSave: jest.fn(),
  });
  return async () => {
    spyDownloadAsImage.mockRestore();
    spyExportChart.mockRestore();
    // Wait for any pending effects to complete
    await new Promise(resolve => setTimeout(resolve, 0));
  };
}

test('Should call downloadAsImage when click on "Export screenshot (jpeg)"', async () => {
  const restoreAdditionalActions = setupAdditionalActions();
  try {
    const restoreExportSpies = setupExportSpies();
    try {
      const props = createProps();
      render(<ExploreHeader {...props} />, {
        useRedux: true,
        initialState: { explore: { can_export_image: true } },
      });

      await userEvent.click(screen.getByLabelText('Menu actions trigger'));
      await userEvent.hover(await screen.findByText('Data Export Options'));
      await userEvent.hover(await screen.findByText('Export All Data'));

      const downloadAsImageElement = await screen.findByText(
        'Export screenshot (jpeg)',
      );
      await userEvent.click(downloadAsImageElement);

      await waitFor(() => {
        expect(spyDownloadAsImage.mock.calls.length).toBe(1);
      });
    } finally {
      await restoreExportSpies();
    }
  } finally {
    restoreAdditionalActions();
  }
});

test('Should not export to CSV if canDownload=false', async () => {
  const restoreAdditionalActions = setupAdditionalActions();
  try {
    const restoreExportSpies = setupExportSpies();
    try {
      const props = createProps();
      render(<ExploreHeader {...props} />, {
        useRedux: true,
      });
      await userEvent.click(screen.getByLabelText('Menu actions trigger'));
      await userEvent.hover(await screen.findByText('Data Export Options'));
      await userEvent.hover(await screen.findByText('Export All Data'));
      const exportCSVElement = await screen.findByText('Export to .CSV');
      await userEvent.click(exportCSVElement);
      expect(spyExportChart.mock.calls.length).toBe(0);
      spyExportChart.mockRestore();
    } finally {
      await restoreExportSpies();
    }
  } finally {
    restoreAdditionalActions();
  }
});

test('Should export to CSV if canDownload=true', async () => {
  const restoreAdditionalActions = setupAdditionalActions();
  try {
    const restoreExportSpies = setupExportSpies();
    try {
      const props = createProps();
      props.canDownload = true;
      render(<ExploreHeader {...props} />, {
        useRedux: true,
      });

      await userEvent.click(screen.getByLabelText('Menu actions trigger'));
      await userEvent.hover(await screen.findByText('Data Export Options'));
      await userEvent.hover(await screen.findByText('Export All Data'));
      const exportCSVElement = await screen.findByText('Export to .CSV');
      await userEvent.click(exportCSVElement);
      expect(spyExportChart.mock.calls.length).toBe(1);
      spyExportChart.mockRestore();
    } finally {
      await restoreExportSpies();
    }
  } finally {
    restoreAdditionalActions();
  }
});

test('Should not export to JSON if canDownload=false', async () => {
  const restoreAdditionalActions = setupAdditionalActions();
  try {
    const restoreExportSpies = setupExportSpies();
    try {
      const props = createProps();
      render(<ExploreHeader {...props} />, {
        useRedux: true,
      });
      await userEvent.click(screen.getByLabelText('Menu actions trigger'));
      await userEvent.hover(await screen.findByText('Data Export Options'));
      await userEvent.hover(await screen.findByText('Export All Data'));
      const exportJsonElement = await screen.findByText('Export to .JSON');
      await userEvent.click(exportJsonElement);
      expect(spyExportChart.mock.calls.length).toBe(0);
      spyExportChart.mockRestore();
    } finally {
      await restoreExportSpies();
    }
  } finally {
    restoreAdditionalActions();
  }
});

test('Should export to JSON if canDownload=true', async () => {
  const restoreAdditionalActions = setupAdditionalActions();
  try {
    const restoreExportSpies = setupExportSpies();
    try {
      const props = createProps();
      props.canDownload = true;
      render(<ExploreHeader {...props} />, {
        useRedux: true,
      });

      await userEvent.click(screen.getByLabelText('Menu actions trigger'));
      await userEvent.hover(await screen.findByText('Data Export Options'));
      await userEvent.hover(await screen.findByText('Export All Data'));
      const exportJsonElement = await screen.findByText('Export to .JSON');
      await userEvent.click(exportJsonElement);
      expect(spyExportChart.mock.calls.length).toBe(1);
    } finally {
      await restoreExportSpies();
    }
  } finally {
    restoreAdditionalActions();
  }
});

test('Should not export to pivoted CSV if canDownloadCSV=false and viz_type=pivot_table_v2', async () => {
  const restoreAdditionalActions = setupAdditionalActions();
  try {
    const restoreExportSpies = setupExportSpies();
    try {
      const props = createProps();
      props.chart.latestQueryFormData.viz_type = VizType.PivotTable;
      render(<ExploreHeader {...props} />, {
        useRedux: true,
      });

      await userEvent.click(screen.getByLabelText('Menu actions trigger'));
      await userEvent.hover(await screen.findByText('Data Export Options'));
      await userEvent.hover(await screen.findByText('Export All Data'));
      const exportCSVElement = await screen.findByText(
        'Export to pivoted .CSV',
      );
      await userEvent.click(exportCSVElement);
      expect(spyExportChart.mock.calls.length).toBe(0);
    } finally {
      await restoreExportSpies();
    }
  } finally {
    restoreAdditionalActions();
  }
});

test('Should export to pivoted CSV if canDownloadCSV=true and viz_type=pivot_table_v2', async () => {
  const restoreAdditionalActions = setupAdditionalActions();
  try {
    const restoreExportSpies = setupExportSpies();
    try {
      const props = createProps();
      props.canDownload = true;
      props.chart.latestQueryFormData.viz_type = VizType.PivotTable;
      render(<ExploreHeader {...props} />, {
        useRedux: true,
      });

      await userEvent.click(screen.getByLabelText('Menu actions trigger'));
      await userEvent.hover(await screen.findByText('Data Export Options'));
      await userEvent.hover(await screen.findByText('Export All Data'));
      const exportCSVElement = await screen.findByText(
        'Export to pivoted .CSV',
      );
      await userEvent.click(exportCSVElement);
      expect(spyExportChart.mock.calls.length).toBe(1);
    } finally {
      await restoreExportSpies();
    }
  } finally {
    restoreAdditionalActions();
  }
});

test('Should not export to Excel if canDownload=false', async () => {
  const restoreAdditionalActions = setupAdditionalActions();
  try {
    const restoreExportSpies = setupExportSpies();
    try {
      const props = createProps();
      render(<ExploreHeader {...props} />, {
        useRedux: true,
      });
      await userEvent.click(screen.getByLabelText('Menu actions trigger'));
      await userEvent.hover(await screen.findByText('Data Export Options'));
      await userEvent.hover(await screen.findByText('Export All Data'));
      const exportExcelElement = await screen.findByText('Export to Excel');
      await userEvent.click(exportExcelElement);
      expect(spyExportChart.mock.calls.length).toBe(0);
      spyExportChart.mockRestore();
    } finally {
      await restoreExportSpies();
    }
  } finally {
    restoreAdditionalActions();
  }
});

test('Should export to Excel if canDownload=true', async () => {
  const restoreAdditionalActions = setupAdditionalActions();
  try {
    const restoreExportSpies = setupExportSpies();
    try {
      const props = createProps();
      props.canDownload = true;
      render(<ExploreHeader {...props} />, {
        useRedux: true,
      });
      await userEvent.click(screen.getByLabelText('Menu actions trigger'));
      await userEvent.hover(await screen.findByText('Data Export Options'));
      await userEvent.hover(await screen.findByText('Export All Data'));
      const exportExcelElement = await screen.findByText('Export to Excel');
      await userEvent.click(exportExcelElement);
      expect(spyExportChart.mock.calls.length).toBe(1);
    } finally {
      await restoreExportSpies();
    }
  } finally {
    restoreAdditionalActions();
  }
});

// Stubs shared by every "Current View" test: installed by the first of
// those tests to run and restored once by the afterAll below. These tests
// are the last in the file, so the afterAll runs right after them.
let currentViewStubs: jest.SpyInstance[] | undefined;

const installCurrentViewStubsOnce = () => {
  if (currentViewStubs) {
    return;
  }
  // jsdom does not define URL.createObjectURL / URL.revokeObjectURL, so we
  // stub them before spying so that jest.spyOn finds a real property to wrap.
  if (!URL.createObjectURL) {
    URL.createObjectURL = () => '';
  }
  if (!URL.revokeObjectURL) {
    URL.revokeObjectURL = () => {};
  }
  // Spy on static URL methods rather than replacing the constructor so that
  // code paths calling `new URL(...)` (e.g. @braintree/sanitize-url) keep
  // working while tests can assert on blob URL creation/revocation.
  const createObjectURLSpy = jest
    .spyOn(URL, 'createObjectURL')
    .mockReturnValue('blob:mock-url');
  const revokeObjectURLSpy = jest
    .spyOn(URL, 'revokeObjectURL')
    .mockImplementation(() => {});

  // Avoid jsdom navigation side-effects on <a>.click()
  const anchorClickSpy = jest
    .spyOn(HTMLAnchorElement.prototype, 'click')
    .mockImplementation(() => {});
  currentViewStubs = [createObjectURLSpy, revokeObjectURLSpy, anchorClickSpy];
};

afterAll(() => {
  currentViewStubs?.forEach(spy => spy.mockRestore());
  currentViewStubs = undefined;
});

test('Current View Screenshot (Current View) calls downloadAsImage', async () => {
  installCurrentViewStubsOnce();
  const restoreAdditionalActions = setupAdditionalActions();
  const restoreExportSpies = setupExportSpies();
  try {
    const props = createProps();
    props.chart.latestQueryFormData.viz_type = VizType.Table;

    const getSpy = mockExportCurrentViewBehavior();

    render(<ExploreHeader {...props} />, {
      useRedux: true,
      initialState: { explore: { can_export_image: true } },
    });

    await userEvent.click(screen.getByLabelText('Menu actions trigger'));
    await userEvent.hover(await screen.findByText('Data Export Options'));
    await userEvent.hover(await screen.findByText('Export Current View'));

    // clear previous calls on the jest spy created by setupExportSpies
    spyDownloadAsImage.mockClear();

    const item = await screen.findByText('Export screenshot (jpeg)');
    await userEvent.click(item);

    await waitFor(() => {
      expect(spyDownloadAsImage).toHaveBeenCalled();
    });

    getSpy.mockRestore();
  } finally {
    try {
      restoreAdditionalActions();
    } finally {
      await restoreExportSpies();
    }
  }
});

test('Current View CSV (Current View) uses client-side export when pagination disabled & clientView present', async () => {
  installCurrentViewStubsOnce();
  const restoreAdditionalActions = setupAdditionalActions();
  const restoreExportSpies = setupExportSpies();
  try {
    const props = createProps({
      ownState: {
        clientView: {
          columns: [
            { key: 'a', label: 'A' },
            { key: 'b', label: 'B' },
          ],
          rows: [
            { a: 1, b: 'x' },
            { a: 2, b: 'y' },
          ],
        },
      },
    });
    props.canDownload = true;
    props.chart.latestQueryFormData.viz_type = VizType.Table;
    props.chart.latestQueryFormData.server_pagination = false;

    const getSpy = mockExportCurrentViewBehavior();

    render(<ExploreHeader {...props} />, { useRedux: true });

    await userEvent.click(screen.getByLabelText('Menu actions trigger'));
    await userEvent.hover(await screen.findByText('Data Export Options'));
    await userEvent.hover(await screen.findByText('Export Current View'));

    spyExportChart.mockClear();

    await userEvent.click(await screen.findByText('Export to .CSV'));

    expect(spyExportChart).not.toHaveBeenCalled();

    getSpy.mockRestore();
  } finally {
    try {
      restoreAdditionalActions();
    } finally {
      await restoreExportSpies();
    }
  }
});

test('Current View JSON (Current View) uses client-side export when pagination disabled & clientView present', async () => {
  installCurrentViewStubsOnce();
  const restoreAdditionalActions = setupAdditionalActions();
  const restoreExportSpies = setupExportSpies();
  try {
    const props = createProps({
      ownState: {
        clientView: {
          columns: [{ key: 'a', label: 'A' }],
          rows: [{ a: 123 }],
        },
      },
    });
    props.canDownload = true;
    props.chart.latestQueryFormData.viz_type = VizType.Table;
    props.chart.latestQueryFormData.server_pagination = false;

    const getSpy = mockExportCurrentViewBehavior();

    render(<ExploreHeader {...props} />, { useRedux: true });

    await userEvent.click(screen.getByLabelText('Menu actions trigger'));
    await userEvent.hover(await screen.findByText('Data Export Options'));
    await userEvent.hover(await screen.findByText('Export Current View'));

    spyExportChart.mockClear();
    await userEvent.click(await screen.findByText('Export to .JSON'));

    expect(spyExportChart).not.toHaveBeenCalled();

    getSpy.mockRestore();
  } finally {
    try {
      restoreAdditionalActions();
    } finally {
      await restoreExportSpies();
    }
  }
});

test('Current View CSV (Current View) falls back to server export when server_pagination is true', async () => {
  installCurrentViewStubsOnce();
  const restoreAdditionalActions = setupAdditionalActions();
  const restoreExportSpies = setupExportSpies();
  try {
    const props = createProps();
    props.canDownload = true;
    props.chart.latestQueryFormData.viz_type = VizType.Table;
    props.chart.latestQueryFormData.server_pagination = true;

    const getSpy = mockExportCurrentViewBehavior();

    render(<ExploreHeader {...props} />, { useRedux: true });

    await userEvent.click(screen.getByLabelText('Menu actions trigger'));
    await userEvent.hover(await screen.findByText('Data Export Options'));
    await userEvent.hover(await screen.findByText('Export Current View'));

    spyExportChart.mockClear();
    await userEvent.click(await screen.findByText('Export to .CSV'));

    expect(spyExportChart.mock.calls.length).toBe(1);
    const [[args]] = spyExportChart.mock.calls;
    expect(args.resultType).toBe('results');
    expect(args.resultFormat).toBe('csv');

    getSpy.mockRestore();
  } finally {
    try {
      restoreAdditionalActions();
    } finally {
      await restoreExportSpies();
    }
  }
});

test('Current View Excel (Current View) uses client-side export when pagination disabled & clientView present', async () => {
  installCurrentViewStubsOnce();
  const restoreAdditionalActions = setupAdditionalActions();
  const restoreExportSpies = setupExportSpies();
  try {
    const props = createProps({
      ownState: {
        clientView: {
          columns: [{ key: 'c', label: 'C' }],
          rows: [{ c: 'foo' }],
        },
      },
    });
    props.canDownload = true;
    props.chart.latestQueryFormData.viz_type = VizType.Table;
    props.chart.latestQueryFormData.server_pagination = false;

    const getSpy = mockExportCurrentViewBehavior();
    render(<ExploreHeader {...props} />, { useRedux: true });

    await userEvent.click(await screen.findByLabelText('Menu actions trigger'));
    await userEvent.hover(await screen.findByText('Data Export Options'));
    await userEvent.hover(await screen.findByText('Export Current View'));

    spyExportChart.mockClear();
    await userEvent.click(await screen.findByText(/Export to (Excel|\.XLSX)/i));

    expect(spyExportChart).not.toHaveBeenCalled();
    getSpy.mockRestore();
  } finally {
    try {
      restoreAdditionalActions();
    } finally {
      await restoreExportSpies();
    }
  }
});

test('Current View Excel (Current View) falls back to server export when server_pagination is true', async () => {
  installCurrentViewStubsOnce();
  const restoreAdditionalActions = setupAdditionalActions();
  const restoreExportSpies = setupExportSpies();
  try {
    const props = createProps();
    props.canDownload = true;
    props.chart.latestQueryFormData.viz_type = VizType.Table;
    props.chart.latestQueryFormData.server_pagination = true;

    const getSpy = mockExportCurrentViewBehavior();
    render(<ExploreHeader {...props} />, { useRedux: true });

    await userEvent.click(await screen.findByLabelText('Menu actions trigger'));
    await userEvent.hover(await screen.findByText('Data Export Options'));
    await userEvent.hover(await screen.findByText('Export Current View'));

    spyExportChart.mockClear();
    await userEvent.click(await screen.findByText(/Export to (Excel|\.XLSX)/i));

    expect(spyExportChart.mock.calls.length).toBe(1);
    const [[args]] = spyExportChart.mock.calls;
    expect(args.resultType).toBe('results');
    expect(args.resultFormat).toBe('xlsx');
    getSpy.mockRestore();

    // delete test excel files
    const cwd = process.cwd();
    for (const file of fs.readdirSync(cwd)) {
      if (file.endsWith('.xlsx')) {
        fs.unlinkSync(path.join(cwd, file));
      }
    }
  } finally {
    try {
      restoreAdditionalActions();
    } finally {
      await restoreExportSpies();
    }
  }
});

test('Current View JSON (Current View) falls back to server export when server_pagination is true', async () => {
  installCurrentViewStubsOnce();
  const restoreAdditionalActions = setupAdditionalActions();
  const restoreExportSpies = setupExportSpies();
  try {
    const props = createProps();
    props.canDownload = true;
    props.chart.latestQueryFormData.viz_type = VizType.Table;
    props.chart.latestQueryFormData.server_pagination = true;

    const getSpy = mockExportCurrentViewBehavior();

    render(<ExploreHeader {...props} />, { useRedux: true });

    await userEvent.click(screen.getByLabelText('Menu actions trigger'));
    await userEvent.hover(await screen.findByText('Data Export Options'));
    await userEvent.hover(await screen.findByText('Export Current View'));

    // server path expected - use the jest spy and inspect call args
    spyExportChart.mockClear();

    const jsonItem = await screen.findByText('Export to .JSON');
    await userEvent.click(jsonItem);

    await waitFor(() => {
      expect(spyExportChart.mock.calls.length).toBe(1);
    });

    const [[args]] = spyExportChart.mock.calls;
    expect(args.resultType).toBe('results');
    expect(args.resultFormat).toBe('json');

    getSpy.mockRestore();
  } finally {
    try {
      restoreAdditionalActions();
    } finally {
      await restoreExportSpies();
    }
  }
});

const mockUnsavedChangesPrompt = () =>
  (useUnsavedChangesPrompt as jest.Mock).mockReturnValue({
    showModal: false,
    setShowModal: jest.fn(),
    handleConfirmNavigation: jest.fn(),
    handleSaveAndCloseModal: jest.fn(),
    triggerManualSave: jest.fn(),
  });

test('a disabled Save points at the reason it is given', async () => {
  mockUnsavedChangesPrompt();
  render(
    <ExploreHeader
      {...createProps()}
      saveDisabled
      saveDescribedBy="explore-time-range-reason"
    />,
    { useRedux: true },
  );

  const saveButton = await screen.findByRole('button', { name: /save/i });
  expect(saveButton).toBeDisabled();
  expect(saveButton).toHaveAttribute(
    'aria-describedby',
    'explore-time-range-reason',
  );
});

test('without the prop Save keeps its markup', async () => {
  mockUnsavedChangesPrompt();
  render(<ExploreHeader {...createProps()} saveDisabled />, {
    useRedux: true,
  });

  expect(
    await screen.findByRole('button', { name: /save/i }),
  ).not.toHaveAttribute('aria-describedby');
});
