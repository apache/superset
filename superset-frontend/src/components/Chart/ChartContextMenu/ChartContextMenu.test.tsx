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
import { useRef, useState } from 'react';
import {
  Behavior,
  ChartMetadata,
  ContextMenuFilters,
  DataMask,
  FeatureFlag,
  getChartMetadataRegistry,
  VizType,
} from '@superset-ui/core';
import { render, screen, waitFor, within } from 'spec/helpers/testing-library';
import userEvent from '@testing-library/user-event';
import * as dataMaskActions from 'src/dataMask/actions';
import getFormDataWithExtraFilters from 'src/dashboard/util/charts/getFormDataWithExtraFilters';
import mockState from 'spec/fixtures/mockState';
import { sliceId } from 'spec/fixtures/mockChartQueries';
import { cachedSupersetGet } from 'src/utils/cachedSupersetGet';
import ChartContextMenu, {
  ChartContextMenuRef,
  ContextMenuItem,
} from './ChartContextMenu';

jest.mock('src/utils/cachedSupersetGet');

// The scope-selector behavior within the submenu (which filters get built
// for x-axis/series/both) is covered by DrillBySubmenu.test.tsx. Here we
// only need a stand-in that lets us trigger onDrillBy with a distinguishable
// config, so we can assert ChartContextMenu wires it into the modal.
jest.mock('../DrillBy/DrillBySubmenu', () => ({
  DrillBySubmenu: ({ onDrillBy, onCloseMenu, dataset }: any) => (
    <>
      <button
        type="button"
        data-test="fake-drill-by-submenu"
        onClick={() => {
          // Mirrors DrillBySubmenu's real handleSelection, which calls
          // onDrillBy and onCloseMenu together once a column is picked.
          onDrillBy(
            { column_name: 'city', groupby: true },
            { id: 1, columns: [], metrics: [] },
            {
              filters: [{ col: 'selected_scope' }],
              groupbyFieldName: 'groupby',
            },
          );
          onCloseMenu?.();
        }}
      >
        Fake Drill By
      </button>
      <div data-test="drillable-columns">
        {(dataset?.drillable_columns ?? [])
          .map((col: any) => col.column_name)
          .join(',')}
      </div>
    </>
  ),
}));

jest.mock('src/components/Chart/DrillBy/DrillByModal', () => ({
  __esModule: true,
  default: ({ drillByConfig }: any) => (
    <div data-test="drill-by-modal">{JSON.stringify(drillByConfig)}</div>
  ),
}));

const mockCachedSupersetGet = cachedSupersetGet as jest.MockedFunction<
  typeof cachedSupersetGet
>;

const defaultFormData = {
  datasource: '1__table',
  viz_type: VizType.Pie,
};

const TestWrapper = ({
  openFilters = {},
}: {
  openFilters?: ContextMenuFilters;
}) => {
  const contextMenuRef = useRef<ChartContextMenuRef>(null);
  const [isTooltipVisible, setIsTooltipVisible] = useState(true);

  const handleClose = () => {
    setIsTooltipVisible(true);
  };

  return (
    <>
      <button
        type="button"
        onClick={() => contextMenuRef.current?.open(100, 100, openFilters)}
        data-test="open-context-menu"
      >
        Open Context Menu
      </button>
      {isTooltipVisible && (
        <div data-test="tooltip-visible">Tooltip is visible</div>
      )}
      <ChartContextMenu
        ref={contextMenuRef}
        id={sliceId}
        formData={defaultFormData}
        onSelection={jest.fn()}
        onClose={handleClose}
        displayedItems={ContextMenuItem.All}
      />
    </>
  );
};

const setup = (
  openFilters?: ContextMenuFilters,
  dashboardInfo: Record<string, unknown> = {},
) =>
  render(<TestWrapper openFilters={openFilters} />, {
    useRedux: true,
    initialState: {
      ...mockState,
      dashboardInfo: { ...mockState.dashboardInfo, ...dashboardInfo },
      user: {
        ...mockState.user,
        roles: {
          Admin: [
            ['can_explore', 'Superset'],
            ['can_samples', 'Datasource'],
            ['can_write', 'ExploreFormDataRestApi'],
            ['can_get_drill_info', 'Dataset'],
          ],
        },
      },
    },
  });

beforeEach(() => {
  // @ts-ignore
  global.featureFlags = {
    [FeatureFlag.DrillToDetail]: true,
    [FeatureFlag.DrillBy]: true,
  };

  mockCachedSupersetGet.mockClear();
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
  // @ts-ignore
  delete global.featureFlags;
});

test('tooltip is restored when user clicks outside to close context menu', async () => {
  setup();

  const openButton = screen.getByTestId('open-context-menu');
  await userEvent.click(openButton);

  await waitFor(() => {
    expect(screen.getByTestId('chart-context-menu')).toBeInTheDocument();
  });

  expect(screen.getByTestId('tooltip-visible')).toBeInTheDocument();

  await userEvent.click(document.body);

  await waitFor(() => {
    expect(screen.getByTestId('tooltip-visible')).toBeInTheDocument();
  });
});

test('tooltip is restored when user selects a menu item', async () => {
  setup();

  const openButton = screen.getByTestId('open-context-menu');
  await userEvent.click(openButton);

  await waitFor(() => {
    expect(screen.getByTestId('chart-context-menu')).toBeInTheDocument();
  });

  const menuItem = screen.getByText('Drill to detail');
  await userEvent.click(menuItem);

  await waitFor(() => {
    expect(screen.getByTestId('tooltip-visible')).toBeInTheDocument();
  });
});

test('dropdown wrapper renders the menu and keeps the same DOM node across re-renders', async () => {
  const { rerender } = setup();

  await userEvent.click(screen.getByTestId('open-context-menu'));

  const wrapperBefore = await waitFor(() =>
    screen.getByTestId('chart-context-menu'),
  );
  expect(
    within(wrapperBefore as HTMLElement).getByText('Drill to detail'),
  ).toBeInTheDocument();

  rerender(<TestWrapper />);
  const wrapperAfter = screen.getByTestId('chart-context-menu');

  expect(wrapperAfter).toBe(wrapperBefore);
});

test('drill by modal uses the scope selected in the submenu over the raw context filters', async () => {
  setup({
    drillBy: {
      filters: [{ col: 'raw_scope', op: '==', val: 'raw' }],
      groupbyFieldName: 'groupby',
    },
  });

  await userEvent.click(screen.getByTestId('open-context-menu'));

  await waitFor(() => {
    expect(screen.getByTestId('chart-context-menu')).toBeInTheDocument();
  });

  const submenuButton = await screen.findByTestId('fake-drill-by-submenu');
  await userEvent.click(submenuButton);

  await waitFor(() => {
    expect(screen.getByTestId('drill-by-modal')).toBeInTheDocument();
  });

  const modalConfig = JSON.parse(
    screen.getByTestId('drill-by-modal').textContent || '{}',
  );
  expect(modalConfig.filters).toEqual([{ col: 'selected_scope' }]);
});

test('context menu can be reopened after Drill By closes it via onCloseMenu', async () => {
  // Ant Design's Dropdown keeps its overlay mounted and toggles an
  // `ant-dropdown-hidden` class rather than unmounting, so open/closed is
  // asserted on that class instead of the overlay's presence in the DOM.
  const isMenuOpen = () =>
    !screen
      .getByTestId('chart-context-menu')
      .closest('.ant-dropdown')
      ?.classList.contains('ant-dropdown-hidden');

  setup();

  const openButton = screen.getByTestId('open-context-menu');
  await userEvent.click(openButton);

  await waitFor(() => {
    expect(isMenuOpen()).toBe(true);
  });

  const submenuButton = await screen.findByTestId('fake-drill-by-submenu');
  await userEvent.click(submenuButton);

  await waitFor(() => {
    expect(isMenuOpen()).toBe(false);
  });

  await userEvent.click(openButton);

  await waitFor(() => {
    expect(isMenuOpen()).toBe(true);
  });
});

test('drill by only offers dimension columns', async () => {
  // drill_info returns every column so the results grid can label non-dimension
  // ones; narrowing to dimensions is this component's job, not the API's.
  mockCachedSupersetGet.mockResolvedValue({
    response: {} as Response,
    json: {
      result: {
        columns: [
          { column_name: 'city', verbose_name: 'City', groupby: true },
          { column_name: 'revenue', verbose_name: 'Revenue', groupby: false },
        ],
        metrics: [],
      },
    },
  } as any);
  setup({
    drillBy: {
      filters: [{ col: 'raw_scope', op: '==', val: 'raw' }],
      groupbyFieldName: 'groupby',
    },
  });

  await userEvent.click(screen.getByTestId('open-context-menu'));

  await waitFor(() => {
    expect(screen.getByTestId('drillable-columns')).toHaveTextContent('city');
  });
  expect(screen.getByTestId('drillable-columns')).not.toHaveTextContent(
    'revenue',
  );
});

/**
 * sc-111089 T014: a semantic-view datasource resolves its drill metadata
 * from the view's structure — never from the colliding regular dataset's
 * drill_info — and the menu renders cleanly against the narrowed
 * (dimension-derived) column shape. The mapped dimensions carry groupby:
 * true and pass the dimension-only drillable filter.
 */
test('semantic-view datasource resolves via the structure endpoint and renders the menu', async () => {
  mockCachedSupersetGet.mockResolvedValue({
    response: {} as Response,
    json: {
      result: {
        name: 'orders',
        dimensions: [{ name: 'Orders Status', type: 'VARCHAR' }],
        metrics: [],
      },
    },
  });

  const SemanticWrapper = () => {
    const contextMenuRef = useRef<ChartContextMenuRef>(null);
    return (
      <>
        <button
          type="button"
          onClick={() => contextMenuRef.current?.open(100, 100, {})}
          data-test="open-semantic-context-menu"
        >
          Open
        </button>
        <ChartContextMenu
          ref={contextMenuRef}
          id={sliceId}
          formData={{ datasource: '1__semantic_view', viz_type: VizType.Pie }}
          onSelection={jest.fn()}
          onClose={jest.fn()}
          displayedItems={ContextMenuItem.All}
        />
      </>
    );
  };

  render(<SemanticWrapper />, {
    useRedux: true,
    initialState: {
      ...mockState,
      user: {
        ...mockState.user,
        roles: {
          Admin: [
            ['can_explore', 'Superset'],
            ['can_samples', 'Datasource'],
            ['can_write', 'ExploreFormDataRestApi'],
            ['can_get_drill_info', 'Dataset'],
          ],
        },
      },
    },
  });

  await userEvent.click(screen.getByTestId('open-semantic-context-menu'));
  // The menu opens without crashing on the dimension-derived shape.
  expect(await screen.findByRole('menu')).toBeInTheDocument();

  await waitFor(() =>
    expect(mockCachedSupersetGet).toHaveBeenCalledWith({
      endpoint: '/api/v1/semantic_view/1/structure',
    }),
  );
  const drillInfoCalls = mockCachedSupersetGet.mock.calls.filter(call =>
    String(call[0]?.endpoint).includes('/drill_info/'),
  );
  expect(drillInfoCalls).toHaveLength(0);
  await waitFor(() => {
    expect(screen.getByTestId('drillable-columns')).toHaveTextContent(
      'Orders Status',
    );
  });
});

const crossFilterMenuFilters = (
  isCurrentValueSelected: boolean,
): ContextMenuFilters => ({
  crossFilter: {
    dataMask: {
      extraFormData: { filters: [{ col: 'gender', op: 'IN', val: ['boy'] }] },
      filterState: { value: ['boy'] },
    },
    isCurrentValueSelected,
  },
});

const crossFilterDashboardInfo = (chartsInScope: number[]) => ({
  crossFiltersEnabled: true,
  metadata: {
    ...mockState.dashboardInfo.metadata,
    chart_configuration: {
      [sliceId]: {
        id: sliceId,
        crossFilters: { scope: 'global', chartsInScope },
      },
    },
  },
});

const openCrossFilterMenuItem = async (label: string) => {
  await userEvent.click(screen.getByTestId('open-context-menu'));
  return (await screen.findByText(label)).closest('[role="menuitem"]');
};

const registerInteractivePie = () => {
  if (!getChartMetadataRegistry().has(VizType.Pie)) {
    getChartMetadataRegistry().registerValue(
      VizType.Pie,
      new ChartMetadata({
        name: 'Pie',
        thumbnail: '',
        behaviors: [Behavior.InteractiveChart],
      }),
    );
  }
};

test('Add cross-filter is enabled when the chart cross-filter scope has targets', async () => {
  registerInteractivePie();
  setup(crossFilterMenuFilters(false), crossFilterDashboardInfo([sliceId + 1]));

  const item = await openCrossFilterMenuItem('Add cross-filter');
  expect(item).not.toHaveAttribute('aria-disabled', 'true');
});

test('Add cross-filter is disabled when the chart cross-filter scope has no targets', async () => {
  registerInteractivePie();
  setup(crossFilterMenuFilters(false), crossFilterDashboardInfo([]));

  const item = await openCrossFilterMenuItem('Add cross-filter');
  expect(item).toHaveAttribute('aria-disabled', 'true');

  await userEvent.hover(
    within(item as HTMLElement).getByTestId('tooltip-trigger'),
  );
  expect(
    await screen.findByText(
      "This chart's cross-filtering scope doesn't include any other charts.",
    ),
  ).toBeInTheDocument();
  expect(
    screen.queryByText(
      'You can also just click on the chart to apply cross-filter.',
    ),
  ).not.toBeInTheDocument();
});

test('Remove cross-filter stays enabled when the chart cross-filter scope has no targets', async () => {
  registerInteractivePie();
  setup(crossFilterMenuFilters(true), crossFilterDashboardInfo([]));

  const item = await openCrossFilterMenuItem('Remove cross-filter');
  expect(item).not.toHaveAttribute('aria-disabled', 'true');
});

test('SQL context-menu cross-filter is excluded by semantic dashboard assembly', async () => {
  const registry = getChartMetadataRegistry();
  const previous = registry.get(VizType.Pie);
  registry.registerValue(
    VizType.Pie,
    new ChartMetadata({
      name: 'Pie',
      description: '',
      thumbnail: '',
      behaviors: [Behavior.InteractiveChart],
    }),
  );
  const update = jest.spyOn(dataMaskActions, 'updateDataMask');
  const mask: DataMask = {
    filterState: { value: ['US'] },
    extraFormData: { filters: [{ col: 'country', op: 'IN', val: ['US'] }] },
  };
  try {
    render(
      <TestWrapper
        openFilters={{
          crossFilter: { dataMask: mask, isCurrentValueSelected: false },
        }}
      />,
      {
        useRedux: true,
        initialState: {
          ...mockState,
          dashboardInfo: {
            ...mockState.dashboardInfo,
            crossFiltersEnabled: true,
          },
        },
      },
    );
    await userEvent.click(screen.getByTestId('open-context-menu'));
    await userEvent.click(await screen.findByText('Add cross-filter'));
    expect(update).toHaveBeenCalledWith(sliceId, mask);
    const result = getFormDataWithExtraFilters({
      chart: {
        id: 9003,
        form_data: {
          datasource: '3__semantic_view',
          viz_type: 'table',
          semantic_selection_version: 'cube-member-id-v1',
        },
      },
      chartConfiguration: {},
      filters: {},
      sliceId: 9003,
      nativeFilters: {},
      sourceDatasources: { [sliceId]: defaultFormData.datasource },
      dataMask: {
        [sliceId]: { id: String(sliceId), ...update.mock.calls[0][1] },
      },
      extraControls: {},
      allSliceIds: [9003],
    });
    expect(result.extra_form_data?.filters ?? []).toEqual([]);
    expect(result.semantic_selection_version).toBe('cube-member-id-v1');
  } finally {
    update.mockRestore();
    if (previous) registry.registerValue(VizType.Pie, previous);
    else registry.remove(VizType.Pie);
  }
});
