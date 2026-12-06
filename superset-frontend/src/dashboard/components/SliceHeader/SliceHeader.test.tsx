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
import { Router } from 'react-router-dom';
import { createMemoryHistory } from 'history';
import { getExtensionsRegistry, VizType } from '@superset-ui/core';
import {
  fireEvent,
  render,
  screen,
  userEvent,
} from 'spec/helpers/testing-library';
import {
  enableMobileConsumptionFlag,
  mockMobileMatchMedia,
} from 'spec/helpers/mobileTestUtils';
import { isEmbedded } from 'src/dashboard/util/isEmbedded';
import { useUiConfig } from 'src/components/UiConfigContext';
import SliceHeader from '.';

jest.mock('src/dashboard/components/SliceHeaderControls', () => ({
  __esModule: true,
  default: (props: any) => (
    <div
      data-test="SliceHeaderControls"
      data-slice={JSON.stringify(props.slice)}
      data-is-cached={props.isCached}
      data-is-expanded={props.isExpanded}
      data-cached-dttm={props.cachedDttm}
      data-updated-dttm={props.updatedDttm}
      data-superset-can-explore={props.supersetCanExplore}
      data-superset-can-download={props.supersetCanDownload}
      data-component-id={props.componentId}
      data-dashboard-id={props.dashboardId}
      data-is-full-size={props.isFullSize}
      data-chart-status={props.chartStatus}
    >
      <button
        type="button"
        data-test="toggleExpandSlice"
        onClick={props.toggleExpandSlice}
      >
        toggleExpandSlice
      </button>
      <button
        type="button"
        data-test="forceRefresh"
        onClick={props.forceRefresh}
      >
        forceRefresh
      </button>

      <button
        type="button"
        data-test="exploreChart"
        onClick={props.logExploreChart}
      >
        exploreChart
      </button>

      <button type="button" data-test="exportCSV" onClick={props.exportCSV}>
        exportCSV
      </button>

      <button
        type="button"
        data-test="handleToggleFullSize"
        onClick={props.handleToggleFullSize}
      >
        handleToggleFullSize
      </button>

      <button
        type="button"
        data-test="addSuccessToast"
        onClick={props.addSuccessToast}
      >
        addSuccessToast
      </button>

      <button
        type="button"
        data-test="addDangerToast"
        onClick={props.addDangerToast}
      >
        addDangerToast
      </button>
    </div>
  ),
}));

jest.mock('src/dashboard/components/FiltersBadge', () => ({
  __esModule: true,
  default: (props: any) => (
    <div data-test="FiltersBadge" data-chart-id={props.chartId} />
  ),
}));

jest.mock('./SliceInfo', () => ({
  __esModule: true,
  default: ({ slice }: { slice: { description: string } }) => (
    <div data-test="slice-info">{slice.description}</div>
  ),
}));

jest.mock('src/dashboard/util/isEmbedded', () => ({
  isEmbedded: jest.fn().mockReturnValue(false),
}));

jest.mock('src/components/UiConfigContext', () => ({
  useUiConfig: jest.fn().mockReturnValue({
    hideTitle: false,
    hideTab: false,
    hideNav: false,
    hideChartControls: false,
    emitDataMasks: false,
    showRowLimitWarning: false,
    emitLoadEvents: false,
  }),
}));

const MOCKED_CHART_ID = 312;

const initialState = {
  charts: {
    [MOCKED_CHART_ID]: {
      id: MOCKED_CHART_ID,
      chartStatus: 'rendered',
      queriesResponse: [{ sql_rowcount: 0 }],
    },
  },
  dashboardInfo: {
    crossFiltersEnabled: false,
  },
  dataMask: {},
};

const createProps = (overrides: any = {}) => ({
  filters: {}, // is in typing but not being used
  editMode: false,
  annotationQuery: { param01: 'annotationQuery' } as any,
  annotationError: { param01: 'annotationError' } as any,
  cachedDttm: [] as string[],
  updatedDttm: 1617207718004,
  isCached: [false],
  isExpanded: false,
  sliceName: 'Vaccine Candidates per Phase',
  supersetCanExplore: true,
  supersetCanDownload: true,
  slice: {
    slice_id: MOCKED_CHART_ID,
    slice_url: `/explore/?form_data=%7B%22slice_id%22%3A%20${MOCKED_CHART_ID}%7D`,
    slice_name: 'Vaccine Candidates per Phase',
    form_data: {
      adhoc_filters: [],
      bottom_margin: 'auto',
      color_scheme: 'SUPERSET_DEFAULT',
      columns: [],
      datasource: '58__table',
      groupby: ['clinical_stage'],
      label_colors: {},
      metrics: ['count'],
      row_limit: 10000,
      show_legend: false,
      time_range: 'No filter',
      viz_type: VizType.Bar,
      x_ticks_layout: 'auto',
      y_axis_format: 'SMART_NUMBER',
      slice_id: MOCKED_CHART_ID,
    },
    viz_type: VizType.Bar,
    datasource: '58__table',
    description: '',
    description_markeddown: '',
    modified: '<span class="no-wrap">20 hours ago</span>',
    changed_on: 1617143411366,
    editors: [],
    slice_description: '',
  },
  componentId: 'CHART-aGfmWtliqA',
  dashboardId: 26,
  isFullSize: false,
  chartStatus: 'rendered',
  addSuccessToast: jest.fn(),
  addDangerToast: jest.fn(),
  handleToggleFullSize: jest.fn(),
  updateSliceName: jest.fn(),
  toggleExpandSlice: jest.fn(),
  forceRefresh: jest.fn(),
  logExploreChart: jest.fn(),
  logEvent: jest.fn(),
  exportCSV: jest.fn(),
  formData: { slice_id: 1, datasource: '58__table' },
  width: 100,
  height: 100,
  ...overrides,
});

test('Should render', () => {
  const props = createProps();
  render(<SliceHeader {...props} />, {
    useRedux: true,
    useRouter: true,
    initialState,
  });
  expect(screen.getByTestId('slice-header')).toBeInTheDocument();
});

test('Should expose a class hook, not just data-test, for fullscreen styling', () => {
  const props = createProps();
  render(<SliceHeader {...props} />, {
    useRedux: true,
    useRouter: true,
    initialState,
  });
  // The production build strips data-test attributes, so CSS that targets the
  // header must hang off a class instead.
  expect(screen.getByTestId('slice-header')).toHaveClass('slice-header');
});

test('Should render - default props', () => {
  const props = createProps();

  delete props.forceRefresh;
  delete props.updateSliceName;
  delete props.toggleExpandSlice;
  delete props.logExploreChart;
  delete props.exportCSV;
  delete props.innerRef;
  delete props.editMode;
  delete props.annotationQuery;
  delete props.annotationError;
  delete props.cachedDttm;
  delete props.updatedDttm;
  delete props.isCached;
  delete props.isExpanded;
  delete props.sliceName;
  delete props.supersetCanExplore;
  delete props.supersetCanDownload;

  render(<SliceHeader {...props} />, {
    useRedux: true,
    useRouter: true,
    initialState,
  });
  expect(screen.getByTestId('slice-header')).toBeInTheDocument();
});

test('Should render default props and "call" actions', async () => {
  const props = createProps();

  delete props.forceRefresh;
  delete props.updateSliceName;
  delete props.toggleExpandSlice;
  delete props.logExploreChart;
  delete props.exportCSV;
  delete props.innerRef;
  delete props.editMode;
  delete props.annotationQuery;
  delete props.annotationError;
  delete props.cachedDttm;
  delete props.updatedDttm;
  delete props.isCached;
  delete props.isExpanded;
  delete props.sliceName;
  delete props.supersetCanExplore;
  delete props.supersetCanDownload;

  render(<SliceHeader {...props} />, {
    useRedux: true,
    useRouter: true,
    initialState,
  });
  await userEvent.click(screen.getByTestId('toggleExpandSlice'));
  await userEvent.click(screen.getByTestId('forceRefresh'));
  await userEvent.click(screen.getByTestId('exploreChart'));
  await userEvent.click(screen.getByTestId('exportCSV'));
  await userEvent.click(screen.getByTestId('addSuccessToast'));
  await userEvent.click(screen.getByTestId('addDangerToast'));
  await userEvent.click(screen.getByTestId('handleToggleFullSize'));
  expect(screen.getByTestId('slice-header')).toBeInTheDocument();
});

test('Should render title', () => {
  const props = createProps();
  render(<SliceHeader {...props} />, {
    useRedux: true,
    useRouter: true,
    initialState,
  });
  expect(screen.getByText('Vaccine Candidates per Phase')).toBeInTheDocument();
});

test('Should render click to edit prompt and run onExploreChart on click', async () => {
  const props = createProps();
  const history = createMemoryHistory({
    initialEntries: ['/superset/dashboard/1/'],
  });
  render(
    <Router history={history}>
      <SliceHeader {...props} />
    </Router>,
    { useRedux: true, initialState },
  );
  await userEvent.hover(screen.getByText('Vaccine Candidates per Phase'));
  expect(
    await screen.findByText('Click to edit Vaccine Candidates per Phase.'),
  ).toBeInTheDocument();
  expect(
    await screen.findByText('Use ctrl + click to open in a new tab.'),
  ).toBeInTheDocument();

  await userEvent.click(screen.getByText('Vaccine Candidates per Phase'));
  expect(history.location.pathname).toMatch('/explore');
});

test('Display cmd button in tooltip if running on MacOS', async () => {
  jest.spyOn(window.navigator, 'appVersion', 'get').mockReturnValue('Mac');
  const props = createProps();
  render(<SliceHeader {...props} />, {
    useRedux: true,
    useRouter: true,
    initialState,
  });
  await userEvent.hover(screen.getByText('Vaccine Candidates per Phase'));
  expect(
    await screen.findByText('Click to edit Vaccine Candidates per Phase.'),
  ).toBeInTheDocument();
  expect(
    await screen.findByText('Use ⌘ + click to open in a new tab.'),
  ).toBeInTheDocument();
});

test('Should not render click to edit prompt and run onExploreChart on click if supersetCanExplore=false', async () => {
  const props = createProps({ supersetCanExplore: false });
  const history = createMemoryHistory({
    initialEntries: ['/superset/dashboard/1/'],
  });
  render(
    <Router history={history}>
      <SliceHeader {...props} />
    </Router>,
    { useRedux: true, initialState },
  );
  await userEvent.hover(screen.getByText('Vaccine Candidates per Phase'));
  expect(
    screen.queryByText(
      'Click to edit Vaccine Candidates per Phase in a new tab',
    ),
  ).not.toBeInTheDocument();

  await userEvent.click(screen.getByText('Vaccine Candidates per Phase'));
  expect(history.location.pathname).toMatch('/superset/dashboard');
});

test('Should not render click to edit prompt and run onExploreChart on click if in edit mode', async () => {
  const props = createProps({ editMode: true });
  const history = createMemoryHistory({
    initialEntries: ['/superset/dashboard/1/'],
  });
  render(
    <Router history={history}>
      <SliceHeader {...props} />
    </Router>,
    { useRedux: true, initialState },
  );
  await userEvent.hover(screen.getByText('Vaccine Candidates per Phase'));
  expect(
    screen.queryByText(
      'Click to edit Vaccine Candidates per Phase in a new tab',
    ),
  ).not.toBeInTheDocument();

  await userEvent.click(screen.getByText('Vaccine Candidates per Phase'));
  expect(history.location.pathname).toMatch('/superset/dashboard');
});

// eslint-disable-next-line no-restricted-globals -- TODO: Migrate from describe blocks
describe('mobile consumption mode', () => {
  let restoreMatchMedia: () => void;
  let restoreFlag: () => void;

  beforeEach(() => {
    restoreMatchMedia = mockMobileMatchMedia();
    restoreFlag = enableMobileConsumptionFlag();
  });

  afterEach(() => {
    restoreMatchMedia();
    restoreFlag();
  });

  test('Should not render click to edit prompt or SliceHeaderControls on mobile', async () => {
    const props = createProps();
    const history = createMemoryHistory({
      initialEntries: ['/superset/dashboard/1/'],
    });
    render(
      <Router history={history}>
        <SliceHeader {...props} />
      </Router>,
      { useRedux: true, initialState },
    );
    await userEvent.hover(screen.getByText('Vaccine Candidates per Phase'));
    expect(
      screen.queryByText('Click to edit Vaccine Candidates per Phase.'),
    ).not.toBeInTheDocument();

    await userEvent.click(screen.getByText('Vaccine Candidates per Phase'));
    expect(history.location.pathname).toMatch('/superset/dashboard');

    expect(screen.queryByTestId('SliceHeaderControls')).not.toBeInTheDocument();
  });
});

test('Should render "annotationsLoading"', () => {
  const props = createProps();
  render(<SliceHeader {...props} />, {
    useRedux: true,
    useRouter: true,
    initialState,
  });
  expect(
    screen.getByRole('img', {
      name: 'Annotation layers are still loading.',
    }),
  ).toBeInTheDocument();
});

test('Should render "annotationsError"', () => {
  const props = createProps();
  render(<SliceHeader {...props} />, {
    useRedux: true,
    useRouter: true,
    initialState,
  });
  expect(
    screen.getByRole('img', {
      name: 'One or more annotation layers failed loading.',
    }),
  ).toBeInTheDocument();
});

test('Should not render "annotationsError" and "annotationsLoading"', () => {
  const props = createProps();
  props.annotationQuery = {};
  props.annotationError = {};
  render(<SliceHeader {...props} />, {
    useRedux: true,
    useRouter: true,
    initialState,
  });
  expect(
    screen.queryByRole('img', {
      name: 'One or more annotation layers failed loading.',
    }),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole('img', {
      name: 'Annotation layers are still loading.',
    }),
  ).not.toBeInTheDocument();
});

test('Correct props to "FiltersBadge"', () => {
  const props = createProps();
  render(<SliceHeader {...props} />, {
    useRedux: true,
    useRouter: true,
    initialState,
  });
  expect(screen.getByTestId('FiltersBadge')).toHaveAttribute(
    'data-chart-id',
    `${MOCKED_CHART_ID}`,
  );
});

test('Correct props to "SliceHeaderControls"', () => {
  const props = createProps();
  render(<SliceHeader {...props} />, {
    useRedux: true,
    useRouter: true,
    initialState,
  });
  expect(screen.getByTestId('SliceHeaderControls')).toHaveAttribute(
    'data-cached-dttm',
    '',
  );
  expect(screen.getByTestId('SliceHeaderControls')).toHaveAttribute(
    'data-chart-status',
    'rendered',
  );
  expect(screen.getByTestId('SliceHeaderControls')).toHaveAttribute(
    'data-component-id',
    'CHART-aGfmWtliqA',
  );
  expect(screen.getByTestId('SliceHeaderControls')).toHaveAttribute(
    'data-dashboard-id',
    '26',
  );
  expect(screen.getByTestId('SliceHeaderControls')).toHaveAttribute(
    'data-is-cached',
    'false',
  );
  expect(screen.getByTestId('SliceHeaderControls')).toHaveAttribute(
    'data-is-expanded',
    'false',
  );
  expect(screen.getByTestId('SliceHeaderControls')).toHaveAttribute(
    'data-is-full-size',
    'false',
  );
  expect(screen.getByTestId('SliceHeaderControls')).toHaveAttribute(
    'data-superset-can-download',
    'true',
  );
  expect(screen.getByTestId('SliceHeaderControls')).toHaveAttribute(
    'data-superset-can-explore',
    'true',
  );
  expect(screen.getByTestId('SliceHeaderControls')).toHaveAttribute(
    'data-test',
    'SliceHeaderControls',
  );
  expect(screen.getByTestId('SliceHeaderControls')).toHaveAttribute(
    'data-updated-dttm',
    '1617207718004',
  );
  expect(screen.getByTestId('SliceHeaderControls')).toHaveAttribute(
    'data-slice',
    JSON.stringify(props.slice),
  );
});

test('Correct actions to "SliceHeaderControls"', async () => {
  const props = createProps();
  render(<SliceHeader {...props} />, {
    useRedux: true,
    useRouter: true,
    initialState,
  });

  expect(props.toggleExpandSlice).toHaveBeenCalledTimes(0);
  await userEvent.click(screen.getByTestId('toggleExpandSlice'));
  expect(props.toggleExpandSlice).toHaveBeenCalledTimes(1);

  expect(props.forceRefresh).toHaveBeenCalledTimes(0);
  await userEvent.click(screen.getByTestId('forceRefresh'));
  expect(props.forceRefresh).toHaveBeenCalledTimes(1);

  expect(props.logExploreChart).toHaveBeenCalledTimes(0);
  await userEvent.click(screen.getByTestId('exploreChart'));
  expect(props.logExploreChart).toHaveBeenCalledTimes(1);

  expect(props.exportCSV).toHaveBeenCalledTimes(0);
  await userEvent.click(screen.getByTestId('exportCSV'));
  expect(props.exportCSV).toHaveBeenCalledTimes(1);

  expect(props.addSuccessToast).toHaveBeenCalledTimes(0);
  await userEvent.click(screen.getByTestId('addSuccessToast'));
  expect(props.addSuccessToast).toHaveBeenCalledTimes(1);

  expect(props.addDangerToast).toHaveBeenCalledTimes(0);
  await userEvent.click(screen.getByTestId('addDangerToast'));
  expect(props.addDangerToast).toHaveBeenCalledTimes(1);

  expect(props.handleToggleFullSize).toHaveBeenCalledTimes(0);
  await userEvent.click(screen.getByTestId('handleToggleFullSize'));
  expect(props.handleToggleFullSize).toHaveBeenCalledTimes(1);
});

test('Should show chart description info icon when description exists and is collapsed', () => {
  const props = createProps({
    slice: {
      ...createProps().slice,
      description: 'Test chart description',
    },
    isExpanded: false,
  });
  render(<SliceHeader {...props} />, {
    useRedux: true,
    useRouter: true,
    initialState,
  });
  expect(screen.getByTestId('chart-description-info-icon')).toBeInTheDocument();
});

test('Should hide chart description info icon when description is expanded', () => {
  const props = createProps({
    slice: {
      ...createProps().slice,
      description: 'Test chart description',
    },
    isExpanded: true,
  });
  render(<SliceHeader {...props} />, {
    useRedux: true,
    useRouter: true,
    initialState,
  });
  expect(
    screen.queryByTestId('chart-description-info-icon'),
  ).not.toBeInTheDocument();
});

test('Should hide chart description info icon when chart has no description', () => {
  const props = createProps({
    slice: {
      ...createProps().slice,
      description: '',
    },
    isExpanded: false,
  });
  render(<SliceHeader {...props} />, {
    useRedux: true,
    useRouter: true,
    initialState,
  });
  expect(
    screen.queryByTestId('chart-description-info-icon'),
  ).not.toBeInTheDocument();
});

test('Chart description icon is a keyboard-focusable button', () => {
  const props = createProps({
    slice: {
      ...createProps().slice,
      description: 'Test chart description',
    },
    isExpanded: false,
  });
  render(<SliceHeader {...props} />, {
    useRedux: true,
    useRouter: true,
    initialState,
  });
  const icon = screen.getByRole('button', { name: 'Chart description' });
  icon.focus();
  expect(icon).toHaveFocus();
});

test('Should show chart description in popover on hover', async () => {
  const props = createProps({
    slice: {
      ...createProps().slice,
      description: 'Test chart description',
    },
    isExpanded: false,
  });
  render(<SliceHeader {...props} />, {
    useRedux: true,
    useRouter: true,
    initialState,
  });

  expect(screen.queryByTestId('slice-info')).not.toBeInTheDocument();

  await userEvent.hover(screen.getByTestId('chart-description-info-icon'));

  expect(await screen.findByTestId('slice-info')).toHaveTextContent(
    'Test chart description',
  );
});

test('Should show chart description in popover on click', async () => {
  const props = createProps({
    slice: {
      ...createProps().slice,
      description: 'Test chart description',
    },
    isExpanded: false,
  });
  render(<SliceHeader {...props} />, {
    useRedux: true,
    useRouter: true,
    initialState,
  });

  expect(screen.queryByTestId('slice-info')).not.toBeInTheDocument();

  await userEvent.click(screen.getByTestId('chart-description-info-icon'));

  expect(await screen.findByTestId('slice-info')).toHaveTextContent(
    'Test chart description',
  );
});

test('Should open chart description popover with Enter', async () => {
  const props = createProps({
    slice: {
      ...createProps().slice,
      description: 'Test chart description',
    },
    isExpanded: false,
  });
  render(<SliceHeader {...props} />, {
    useRedux: true,
    useRouter: true,
    initialState,
  });

  const icon = screen.getByRole('button', { name: 'Chart description' });
  expect(screen.queryByTestId('slice-info')).not.toBeInTheDocument();

  // user-event v12 (pinned in this repo) doesn't expose .keyboard(); use
  // fireEvent to dispatch keydown directly to the focused icon.
  icon.focus();
  fireEvent.keyDown(icon, { key: 'Enter' });
  expect(await screen.findByTestId('slice-info')).toHaveTextContent(
    'Test chart description',
  );
});

test('Should open chart description popover with Space', async () => {
  const props = createProps({
    slice: {
      ...createProps().slice,
      description: 'Test chart description',
    },
    isExpanded: false,
  });
  render(<SliceHeader {...props} />, {
    useRedux: true,
    useRouter: true,
    initialState,
  });

  const icon = screen.getByRole('button', { name: 'Chart description' });
  expect(screen.queryByTestId('slice-info')).not.toBeInTheDocument();

  icon.focus();
  fireEvent.keyDown(icon, { key: ' ' });
  expect(await screen.findByTestId('slice-info')).toHaveTextContent(
    'Test chart description',
  );
});

test('Add extension to SliceHeader', () => {
  const extensionsRegistry = getExtensionsRegistry();
  extensionsRegistry.set('dashboard.slice.header', () => (
    <div>This is an extension</div>
  ));

  const props = createProps();
  render(<SliceHeader {...props} />, {
    useRedux: true,
    useRouter: true,
    initialState,
  });

  expect(screen.getByText('This is an extension')).toBeInTheDocument();
});

test('Should render RowCountLabel when row limit is hit, and hide it otherwise', () => {
  const props = createProps({
    formData: {
      ...createProps().formData,
      viz_type: VizType.Table,
      row_limit: 10,
    },
    slice: {
      ...createProps().slice,
      viz_type: VizType.Table,
      form_data: {
        ...createProps().slice.form_data,
        viz_type: VizType.Table,
        row_limit: 10,
      },
    },
  });
  const rowCountState = {
    ...initialState,
    charts: {
      [props.slice.slice_id]: {
        id: MOCKED_CHART_ID,
        chartStatus: 'rendered',
        queriesResponse: [
          {
            sql_rowcount: 10,
            data: Array(10).fill({}),
          },
        ],
      },
    },
  };

  const mockUseUiConfig = useUiConfig as jest.MockedFunction<
    typeof useUiConfig
  >;
  mockUseUiConfig.mockReturnValue({
    hideTitle: false,
    hideTab: false,
    hideNav: false,
    hideChartControls: false,
    emitDataMasks: false,
    showRowLimitWarning: true,
    emitLoadEvents: false,
  });

  const { rerender } = render(<SliceHeader {...props} />, {
    useRedux: true,
    useRouter: true,
    initialState: rowCountState,
  });

  expect(screen.getByTestId('warning')).toBeInTheDocument();

  rerender(
    <SliceHeader
      {...props}
      formData={{ ...props.formData, row_limit: 1000 }}
    />,
  );

  expect(screen.queryByTestId('warning')).not.toBeInTheDocument();

  mockUseUiConfig.mockRestore();
});

test('Should hide warning in embedded by default for non-table charts', () => {
  const mockIsEmbedded = isEmbedded as jest.MockedFunction<typeof isEmbedded>;
  const mockUseUiConfig = useUiConfig as jest.MockedFunction<
    typeof useUiConfig
  >;

  mockIsEmbedded.mockReturnValue(true);
  mockUseUiConfig.mockReturnValue({
    hideTitle: false,
    hideTab: false,
    hideNav: false,
    hideChartControls: false,
    emitDataMasks: false,
    showRowLimitWarning: false,
    emitLoadEvents: false,
  });

  const props = createProps({
    formData: {
      ...createProps().formData,
      row_limit: 10,
    },
  });
  const rowCountState = {
    ...initialState,
    charts: {
      [props.slice.slice_id]: {
        queriesResponse: [
          {
            sql_rowcount: 10,
          },
        ],
      },
    },
  };

  render(<SliceHeader {...props} />, {
    useRedux: true,
    useRouter: true,
    initialState: rowCountState,
  });

  expect(screen.queryByTestId('warning')).not.toBeInTheDocument();
  expect(screen.queryByTestId('row-count-label')).not.toBeInTheDocument();

  mockIsEmbedded.mockRestore();
  mockUseUiConfig.mockRestore();
});

test('Should show row count badge for table chart without server pagination', () => {
  const mockUseUiConfig = useUiConfig as jest.MockedFunction<
    typeof useUiConfig
  >;
  mockUseUiConfig.mockReturnValue({
    hideTitle: false,
    hideTab: false,
    hideNav: false,
    hideChartControls: false,
    emitDataMasks: false,
    showRowLimitWarning: true,
    emitLoadEvents: false,
  });

  const props = createProps({
    formData: {
      ...createProps().formData,
      viz_type: VizType.Table,
      row_limit: 10,
    },
    slice: {
      ...createProps().slice,
      form_data: {
        ...createProps().slice.form_data,
        viz_type: VizType.Table,
        row_limit: 10,
      },
      viz_type: VizType.Table,
    },
  });
  const tableState = {
    ...initialState,
    charts: {
      [props.slice.slice_id]: {
        id: MOCKED_CHART_ID,
        chartStatus: 'rendered',
        queriesResponse: [
          {
            sql_rowcount: 50,
            data: [],
          },
        ],
      },
    },
  };

  render(<SliceHeader {...props} />, {
    useRedux: true,
    useRouter: true,
    initialState: tableState,
  });

  expect(screen.getByTestId('warning')).toBeInTheDocument();

  mockUseUiConfig.mockRestore();
});

test('Should show row count warning for table chart with server pagination when limit is reached', () => {
  const props = createProps({
    formData: {
      ...createProps().formData,
      viz_type: VizType.Table,
      row_limit: 10,
      server_pagination: true,
    },
    slice: {
      ...createProps().slice,
      form_data: {
        ...createProps().slice.form_data,
        viz_type: VizType.Table,
        row_limit: 10,
        server_pagination: true,
      },
      viz_type: VizType.Table,
    },
  });
  const tableWithPaginationState = {
    ...initialState,
    charts: {
      [props.slice.slice_id]: {
        id: MOCKED_CHART_ID,
        chartStatus: 'rendered',
        queriesResponse: [
          {
            sql_rowcount: 10,
            data: Array(10).fill({}),
          },
          {
            data: [{ rowcount: 50 }],
          },
        ],
      },
    },
  };

  const mockUseUiConfig = useUiConfig as jest.MockedFunction<
    typeof useUiConfig
  >;
  mockUseUiConfig.mockReturnValue({
    hideTitle: false,
    hideTab: false,
    hideNav: false,
    hideChartControls: false,
    emitDataMasks: false,
    showRowLimitWarning: true,
    emitLoadEvents: false,
  });

  render(<SliceHeader {...props} />, {
    useRedux: true,
    useRouter: true,
    initialState: tableWithPaginationState,
  });

  expect(screen.getByTestId('warning')).toBeInTheDocument();

  mockUseUiConfig.mockRestore();
});

test('Should show row count warning for non-table chart when row limit is reached', () => {
  const props = createProps({
    formData: {
      ...createProps().formData,
      viz_type: VizType.Bar,
      row_limit: 10,
    },
    slice: {
      ...createProps().slice,
      form_data: {
        ...createProps().slice.form_data,
        viz_type: VizType.Bar,
        row_limit: 10,
      },
      viz_type: VizType.Bar,
    },
  });
  const barChartState = {
    ...initialState,
    charts: {
      [props.slice.slice_id]: {
        id: MOCKED_CHART_ID,
        chartStatus: 'rendered',
        queriesResponse: [
          {
            sql_rowcount: 10,
            data: Array(10).fill({}),
          },
        ],
      },
    },
  };

  const mockUseUiConfig = useUiConfig as jest.MockedFunction<
    typeof useUiConfig
  >;
  mockUseUiConfig.mockReturnValue({
    hideTitle: false,
    hideTab: false,
    hideNav: false,
    hideChartControls: false,
    emitDataMasks: false,
    showRowLimitWarning: true,
    emitLoadEvents: false,
  });

  render(<SliceHeader {...props} />, {
    useRedux: true,
    useRouter: true,
    initialState: barChartState,
  });

  expect(screen.getByTestId('warning')).toBeInTheDocument();

  mockUseUiConfig.mockRestore();
});

test.each([
  ['warns when the parent count reaches the limit', 1000, true],
  ['hides the warning when the parent count is below the limit', 120, false],
] as const)('Tree mode %s', (_label, total, warned) => {
  const treeTable = {
    ...createProps().formData,
    viz_type: VizType.TableAgGrid,
    query_mode: 'tree',
    row_limit: 1000,
  };
  const props = createProps({
    formData: treeTable,
    slice: {
      ...createProps().slice,
      form_data: { ...createProps().slice.form_data, ...treeTable },
      viz_type: VizType.TableAgGrid,
      query_mode: 'tree',
    },
  });
  const treeTableState = {
    ...initialState,
    charts: {
      [props.slice.slice_id]: {
        id: MOCKED_CHART_ID,
        chartStatus: 'rendered',
        queriesResponse: [
          { sql_rowcount: 50, data: Array(50).fill({}) },
          { data: [{ rowcount: total }] },
        ],
      },
    },
  };
  const mockUseUiConfig = useUiConfig as jest.MockedFunction<
    typeof useUiConfig
  >;
  mockUseUiConfig.mockReturnValue({
    hideTitle: false,
    hideTab: false,
    hideNav: false,
    hideChartControls: false,
    emitDataMasks: false,
    showRowLimitWarning: true,
    emitLoadEvents: false,
  });

  render(<SliceHeader {...props} />, {
    useRedux: true,
    useRouter: true,
    initialState: treeTableState,
  });

  expect(screen.queryByTestId('warning') !== null).toBe(warned);

  mockUseUiConfig.mockRestore();
});

test('Should show row count warning for ag-grid table chart with server pagination when limit is reached', () => {
  const props = createProps({
    formData: {
      ...createProps().formData,
      viz_type: VizType.TableAgGrid,
      row_limit: 10,
      server_pagination: true,
    },
    slice: {
      ...createProps().slice,
      form_data: {
        ...createProps().slice.form_data,
        viz_type: VizType.TableAgGrid,
        row_limit: 10,
        server_pagination: true,
      },
      viz_type: VizType.TableAgGrid,
    },
  });
  const agGridWithPaginationState = {
    ...initialState,
    charts: {
      [props.slice.slice_id]: {
        id: MOCKED_CHART_ID,
        chartStatus: 'rendered',
        queriesResponse: [
          {
            sql_rowcount: 10,
            data: Array(10).fill({}),
          },
          {
            data: [{ rowcount: 50 }],
          },
        ],
      },
    },
  };

  const mockUseUiConfig = useUiConfig as jest.MockedFunction<
    typeof useUiConfig
  >;
  mockUseUiConfig.mockReturnValue({
    hideTitle: false,
    hideTab: false,
    hideNav: false,
    hideChartControls: false,
    emitDataMasks: false,
    showRowLimitWarning: true,
    emitLoadEvents: false,
  });

  render(<SliceHeader {...props} />, {
    useRedux: true,
    useRouter: true,
    initialState: agGridWithPaginationState,
  });

  expect(screen.getByTestId('warning')).toBeInTheDocument();

  mockUseUiConfig.mockRestore();
});

test('Should NOT show row count warning for table chart with server pagination when limit is NOT reached', () => {
  const props = createProps({
    formData: {
      ...createProps().formData,
      viz_type: VizType.Table,
      row_limit: 100,
      server_pagination: true,
    },
    slice: {
      ...createProps().slice,
      form_data: {
        ...createProps().slice.form_data,
        viz_type: VizType.Table,
        row_limit: 100,
        server_pagination: true,
      },
      viz_type: VizType.Table,
    },
  });
  const tableWithPaginationState = {
    ...initialState,
    charts: {
      [props.slice.slice_id]: {
        id: MOCKED_CHART_ID,
        chartStatus: 'rendered',
        queriesResponse: [
          {
            sql_rowcount: 10,
            data: Array(10).fill({}),
          },
          {
            data: [{ rowcount: 30 }],
          },
        ],
      },
    },
  };

  const mockUseUiConfig = useUiConfig as jest.MockedFunction<
    typeof useUiConfig
  >;
  mockUseUiConfig.mockReturnValue({
    hideTitle: false,
    hideTab: false,
    hideNav: false,
    hideChartControls: false,
    emitDataMasks: false,
    showRowLimitWarning: true,
    emitLoadEvents: false,
  });

  render(<SliceHeader {...props} />, {
    useRedux: true,
    useRouter: true,
    initialState: tableWithPaginationState,
  });

  expect(screen.queryByTestId('warning')).not.toBeInTheDocument();

  mockUseUiConfig.mockRestore();
});

const mockDefaultUiConfig = () => {
  (useUiConfig as jest.Mock).mockReturnValue({
    hideTitle: false,
    hideTab: false,
    hideNav: false,
    hideChartControls: false,
    emitDataMasks: false,
    showRowLimitWarning: false,
  });
};

test('Should display the localized name when not in edit mode', () => {
  mockDefaultUiConfig();
  const props = createProps({
    editMode: false,
    sliceName: 'Sales',
    localizedName: 'Ventes',
  });
  render(<SliceHeader {...props} />, {
    useRedux: true,
    useRouter: true,
    initialState,
  });
  expect(screen.getByText('Ventes')).toBeInTheDocument();
  expect(screen.queryByText('Sales')).not.toBeInTheDocument();
});

test('Should display the canonical name in edit mode so edits target it', () => {
  mockDefaultUiConfig();
  const props = createProps({
    editMode: true,
    sliceName: 'Sales',
    localizedName: 'Ventes',
  });
  render(<SliceHeader {...props} />, {
    useRedux: true,
    useRouter: true,
    initialState,
  });
  // In edit mode the editable field must show the canonical name, otherwise a
  // save would round-trip the translation into slice_name. Asserted on the
  // field's value: EditableTitle renders an Input.TextArea when editing.
  expect(screen.getByDisplayValue('Sales')).toBeInTheDocument();
  expect(screen.queryByDisplayValue('Ventes')).not.toBeInTheDocument();
  expect(screen.queryByText('Ventes')).not.toBeInTheDocument();
});

test('Should fall back to the canonical name when no localized name is set', () => {
  mockDefaultUiConfig();
  const props = createProps({
    editMode: false,
    sliceName: 'Sales',
    localizedName: undefined,
  });
  render(<SliceHeader {...props} />, {
    useRedux: true,
    useRouter: true,
    initialState,
  });
  expect(screen.getByText('Sales')).toBeInTheDocument();
});

test('Should use the localized name in the click-to-edit tooltip', async () => {
  mockDefaultUiConfig();
  const props = createProps({
    editMode: false,
    sliceName: 'Sales',
    localizedName: 'Ventes',
  });
  const history = createMemoryHistory({
    initialEntries: ['/superset/dashboard/1/'],
  });
  render(
    <Router history={history}>
      <SliceHeader {...props} />
    </Router>,
    { useRedux: true, initialState },
  );

  // The tooltip describes what is on screen, so it names the localized title
  // rather than the canonical one behind it.
  await userEvent.hover(screen.getByText('Ventes'));
  expect(await screen.findByText('Click to edit Ventes.')).toBeInTheDocument();
});
