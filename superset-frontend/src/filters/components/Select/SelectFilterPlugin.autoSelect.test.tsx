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
  AppSection,
  Behavior,
  ChartProps,
  DataRecord,
  type FilterState,
} from '@superset-ui/core';
import { supersetTheme } from '@apache-superset/core/theme';
import {
  act,
  render,
  screen,
  userEvent,
  waitFor,
} from 'spec/helpers/testing-library';
import { FilterBarOrientation } from 'src/dashboard/types';
import SelectFilterPlugin from './SelectFilterPlugin';
import transformProps from './transformProps';
import {
  PluginFilterSelectChartProps,
  PluginFilterSelectProps,
  PluginFilterSelectQueryFormData,
} from './types';

jest.useFakeTimers({ advanceTimers: true });

const AUTO_SELECTED_HINT = 'Selected automatically (only option)';
const AUTO_PICK_CLEARED_HINT =
  'Automatic selection cleared: more than one option is available';

const ONE_REP: DataRecord[] = [{ rep: 'Value A' }];
const TWO_REPS: DataRecord[] = [{ rep: 'Value A' }, { rep: 'Value B' }];

const baseFormData = {
  sortAscending: true,
  creatable: false,
  multiSelect: true,
  enableEmptyFilter: false,
  defaultToFirstItem: false,
  autoSelectSingleValue: true,
  inverseSelection: false,
  searchAllOptions: false,
  datasource: '3__table',
  groupby: ['rep'],
  adhocFilters: [],
  extraFilters: [],
  extraFormData: {},
  granularitySqla: 'ds',
  metrics: ['count'],
  rowLimit: 1000,
  showSearch: true,
  defaultValue: null,
  urlParams: {},
  vizType: 'filter_select',
  inputRef: { current: null },
  nativeFilterId: 'reps-filter',
};

type Overrides = {
  formData?: Partial<PluginFilterSelectQueryFormData>;
  filterState?: FilterState;
  data?: DataRecord[];
  setDataMask?: jest.Mock;
  appSection?: AppSection;
};

const buildProps = ({
  formData,
  filterState = {},
  data = ONE_REP,
  setDataMask = jest.fn(),
  appSection = AppSection.Dashboard,
}: Overrides = {}) => {
  const chartProps = new ChartProps({
    formData: { ...baseFormData, ...formData },
    height: 20,
    width: 220,
    hooks: {},
    ownState: {},
    filterState,
    queriesData: [
      {
        rowcount: data.length,
        colnames: ['rep'],
        coltypes: [1],
        data,
        applied_filters: [{ column: 'rep' }],
        rejected_filters: [],
      },
    ],
    behaviors: [Behavior.NativeFilter],
    theme: supersetTheme,
  }) as PluginFilterSelectChartProps;
  return {
    ...transformProps(chartProps),
    appSection,
    isRefreshing: false,
    setDataMask,
    showOverflow: false,
  } as PluginFilterSelectProps;
};

const renderPlugin = (props: PluginFilterSelectProps) =>
  render(<SelectFilterPlugin {...props} />, {
    useRedux: true,
    initialState: {
      nativeFilters: { filters: { 'reps-filter': { name: 'Reps' } } },
      dataMask: {},
    },
  });

const autoPick = (value: (string | number)[]) =>
  expect.objectContaining({
    extraFormData: { filters: [{ col: 'rep', op: 'IN', val: value }] },
    filterState: expect.objectContaining({ value, autoSelected: true }),
  });

const pickedValues = (setDataMask: jest.Mock) =>
  setDataMask.mock.calls.map(([mask]) => mask.filterState?.value);

beforeEach(() => {
  jest.clearAllMocks();
});

test('selects the only option on load when the filter has no value', async () => {
  const setDataMask = jest.fn();
  renderPlugin(buildProps({ setDataMask }));

  await waitFor(() => {
    expect(setDataMask).toHaveBeenLastCalledWith(autoPick(['Value A']));
  });
});

test('selects the only option left after the server narrowed the list by data access', async () => {
  // Row-level security and per-user warehouse access shape the option list
  // the server returns; the plugin only ever sees the narrowed list.
  const setDataMask = jest.fn();
  renderPlugin(
    buildProps({
      setDataMask,
      formData: { multiSelect: false, enableEmptyFilter: true },
    }),
  );

  await waitFor(() => {
    expect(setDataMask).toHaveBeenLastCalledWith(autoPick(['Value A']));
  });
});

test('selects nothing when several options are available', async () => {
  const setDataMask = jest.fn();
  renderPlugin(buildProps({ setDataMask, data: TWO_REPS }));
  await act(async () => {});

  expect(pickedValues(setDataMask)).not.toContainEqual(['Value A']);
  expect(pickedValues(setDataMask)).not.toContainEqual(['Value B']);
});

test.each([
  ['NULL', [{ rep: null }]],
  ['blank', [{ rep: '' }]],
  ['empty', []],
])(
  'selects nothing when the only option is %s',
  async (_label, data: DataRecord[]) => {
    const setDataMask = jest.fn();
    renderPlugin(buildProps({ setDataMask, data }));
    await act(async () => {});

    expect(
      setDataMask.mock.calls.some(([mask]) => mask.filterState?.autoSelected),
    ).toBe(false);
  },
);

test('does nothing when the setting is off', async () => {
  const setDataMask = jest.fn();
  renderPlugin(
    buildProps({ setDataMask, formData: { autoSelectSingleValue: false } }),
  );
  await act(async () => {});

  expect(pickedValues(setDataMask)).not.toContainEqual(['Value A']);
});

test('does nothing alongside inverse selection', async () => {
  const setDataMask = jest.fn();
  renderPlugin(
    buildProps({ setDataMask, formData: { inverseSelection: true } }),
  );
  await act(async () => {});

  expect(pickedValues(setDataMask)).not.toContainEqual(['Value A']);
});

test('does nothing in the filter editor default value preview', async () => {
  const setDataMask = jest.fn();
  renderPlugin(
    buildProps({ setDataMask, appSection: AppSection.FilterConfigModal }),
  );
  await act(async () => {});

  expect(pickedValues(setDataMask)).not.toContainEqual(['Value A']);
});

test.each([
  ['a saved, shared or URL value', { value: ['Value B'] }],
  ['a value the viewer cleared', { value: null }],
])('never replaces %s', async (_label, filterState: FilterState) => {
  const setDataMask = jest.fn();
  renderPlugin(buildProps({ setDataMask, filterState }));
  await act(async () => {});

  expect(pickedValues(setDataMask)).not.toContainEqual(['Value A']);
  expect(
    setDataMask.mock.calls.some(([mask]) => mask.filterState?.autoSelected),
  ).toBe(false);
});

test('never replaces the default value set in the filter editor', async () => {
  const setDataMask = jest.fn();
  renderPlugin(
    buildProps({ setDataMask, formData: { defaultValue: ['Value B'] } }),
  );

  await waitFor(() => {
    expect(setDataMask).toHaveBeenLastCalledWith(
      expect.objectContaining({
        filterState: expect.objectContaining({ value: ['Value B'] }),
      }),
    );
  });
  expect(pickedValues(setDataMask)).not.toContainEqual(['Value A']);
});

test('marks an automatic pick with a hint', () => {
  renderPlugin(
    buildProps({ filterState: { value: ['Value A'], autoSelected: true } }),
  );

  expect(screen.getByText(AUTO_SELECTED_HINT)).toBeInTheDocument();
});

test('shows no hint for a value picked by hand', () => {
  renderPlugin(buildProps({ filterState: { value: ['Value A'] } }));

  expect(screen.queryByText(AUTO_SELECTED_HINT)).not.toBeInTheDocument();
});

test('clearing an automatic pick with the clear icon keeps the filter empty', async () => {
  const setDataMask = jest.fn();
  const props = buildProps({
    setDataMask,
    filterState: { value: ['Value A'], autoSelected: true },
  });
  const { container, rerender } = renderPlugin(props);
  setDataMask.mockClear();

  const clearIcon = container.querySelector('.ant-select-clear');
  expect(clearIcon).not.toBeNull();
  await userEvent.click(clearIcon as Element);

  await waitFor(() => {
    expect(setDataMask).toHaveBeenLastCalledWith(
      expect.objectContaining({
        filterState: expect.objectContaining({ value: null }),
      }),
    );
  });
  expect(setDataMask.mock.lastCall[0].filterState.autoSelected).toBeUndefined();

  // The cleared value comes back from the filter bar and the options reload
  // with the same single value: the filter stays empty.
  setDataMask.mockClear();
  rerender(
    <SelectFilterPlugin
      {...props}
      filterState={{ value: null }}
      data={[{ rep: 'Value A' }]}
    />,
  );
  await act(async () => {});

  expect(pickedValues(setDataMask)).not.toContainEqual(['Value A']);
});

test('after a parent change, waits for the re-scoped options and switches to the new only value', async () => {
  const setDataMask = jest.fn();
  const props = buildProps({
    setDataMask,
    filterState: { value: ['Value A'], autoSelected: true },
  });
  const { rerender } = renderPlugin(props);
  setDataMask.mockClear();

  // The parent changed: the filter bar stages the child as pending and
  // signals the cascade. The options on hand still belong to the old parent
  // value and must not be picked again.
  const stagedState = {
    value: undefined,
    autoSelected: true,
    autoSelectPending: true,
  };
  rerender(
    <SelectFilterPlugin
      {...props}
      filterState={stagedState}
      cascadeReinitPending={1}
    />,
  );
  await act(async () => {});
  rerender(
    <SelectFilterPlugin
      {...props}
      filterState={stagedState}
      cascadeReinitPending={1}
    />,
  );
  await act(async () => {});
  rerender(
    <SelectFilterPlugin
      {...props}
      filterState={stagedState}
      cascadeReinitPending={1}
      isRefreshing
    />,
  );
  await act(async () => {});

  expect(pickedValues(setDataMask)).not.toContainEqual(['Value A']);
  expect(pickedValues(setDataMask)).not.toContainEqual(['Value B']);

  // The re-scoped options hold a single, different value.
  rerender(
    <SelectFilterPlugin
      {...props}
      filterState={stagedState}
      cascadeReinitTrigger={1}
      data={[{ rep: 'Value B' }]}
    />,
  );

  await waitFor(() => {
    expect(setDataMask).toHaveBeenLastCalledWith(autoPick(['Value B']));
  });
  expect(setDataMask.mock.lastCall[0].filterState.autoSelectPending).toBe(
    undefined,
  );
});

test('after a parent change leaves several options, clears the automatic pick and says why', async () => {
  const setDataMask = jest.fn();
  const props = buildProps({
    setDataMask,
    filterState: { value: ['Value A'], autoSelected: true },
  });
  const { rerender } = renderPlugin(props);
  setDataMask.mockClear();

  const stagedState = {
    value: undefined,
    autoSelected: true,
    autoSelectPending: true,
  };
  rerender(
    <SelectFilterPlugin
      {...props}
      filterState={stagedState}
      cascadeReinitPending={1}
    />,
  );
  await act(async () => {});
  rerender(
    <SelectFilterPlugin
      {...props}
      filterState={stagedState}
      cascadeReinitPending={1}
      isRefreshing
    />,
  );
  rerender(
    <SelectFilterPlugin
      {...props}
      filterState={stagedState}
      cascadeReinitTrigger={1}
      data={TWO_REPS}
    />,
  );

  await waitFor(() => {
    expect(setDataMask).toHaveBeenLastCalledWith(
      expect.objectContaining({
        filterState: expect.objectContaining({ value: null }),
      }),
    );
  });
  const lastState = setDataMask.mock.lastCall[0].filterState;
  expect(lastState.autoSelected).toBeUndefined();
  expect(lastState.autoSelectPending).toBeUndefined();

  rerender(
    <SelectFilterPlugin
      {...props}
      filterState={{ value: null }}
      data={TWO_REPS}
    />,
  );
  expect(screen.getByText(AUTO_PICK_CLEARED_HINT)).toBeInTheDocument();
});

test('after a parent change, a value picked by hand is replaced by the only option left', async () => {
  const setDataMask = jest.fn();
  const props = buildProps({
    setDataMask,
    data: TWO_REPS,
    filterState: { value: ['Value B'] },
  });
  const { rerender } = renderPlugin(props);
  setDataMask.mockClear();

  const stagedState = { value: undefined, autoSelectPending: true };
  rerender(
    <SelectFilterPlugin
      {...props}
      filterState={stagedState}
      cascadeReinitPending={1}
    />,
  );
  await act(async () => {});
  rerender(
    <SelectFilterPlugin
      {...props}
      filterState={stagedState}
      cascadeReinitPending={1}
      isRefreshing
    />,
  );
  rerender(
    <SelectFilterPlugin
      {...props}
      filterState={stagedState}
      cascadeReinitTrigger={1}
      data={ONE_REP}
    />,
  );

  await waitFor(() => {
    expect(setDataMask).toHaveBeenLastCalledWith(autoPick(['Value A']));
  });
});

test('a filter first shown after a parent change evaluates the options it loaded for the new value', async () => {
  // The filter was not mounted when the parent changed, so its first options
  // are already scoped to the parent's new value.
  const setDataMask = jest.fn();
  const props = buildProps({
    setDataMask,
    filterState: { value: undefined, autoSelectPending: true },
  });
  const { rerender } = renderPlugin({
    ...props,
    cascadeReinitPending: 1,
    cascadeReinitTrigger: 1,
    onCascadeReinitComplete: jest.fn(),
  });
  await act(async () => {});
  // The filter bar consumes the trigger.
  rerender(<SelectFilterPlugin {...props} />);

  await waitFor(() => {
    expect(setDataMask).toHaveBeenLastCalledWith(autoPick(['Value A']));
  });
});

test('a pending state restored from the URL settles on the loaded options', async () => {
  const setDataMask = jest.fn();
  renderPlugin(
    buildProps({
      setDataMask,
      data: TWO_REPS,
      filterState: { value: undefined, autoSelectPending: true },
    }),
  );

  await waitFor(() => {
    expect(setDataMask).toHaveBeenLastCalledWith(
      expect.objectContaining({
        filterState: expect.objectContaining({ value: null }),
      }),
    );
  });
  expect(
    setDataMask.mock.lastCall[0].filterState.autoSelectPending,
  ).toBeUndefined();
});

test.each([false, true])(
  'rapid parent changes wait for a fresh fetch after the latest cascade (first item: %s)',
  async defaultToFirstItem => {
    const setDataMask = jest.fn();
    const props = buildProps({
      setDataMask,
      filterState: { value: ['Value A'] },
      formData: { defaultToFirstItem },
    });
    const { rerender } = renderPlugin(props);
    const pending = {
      value: undefined,
      autoSelectPending: !defaultToFirstItem,
    };
    rerender(
      <SelectFilterPlugin
        {...props}
        filterState={pending}
        cascadeReinitPending={1}
      />,
    );
    rerender(
      <SelectFilterPlugin
        {...props}
        filterState={pending}
        cascadeReinitPending={1}
        isRefreshing
      />,
    );
    rerender(
      <SelectFilterPlugin
        {...props}
        filterState={pending}
        isRefreshing
        cascadeReinitPending={2}
      />,
    );
    rerender(
      <SelectFilterPlugin
        {...props}
        filterState={pending}
        cascadeReinitPending={2}
        isRefreshing
      />,
    );
    setDataMask.mockClear();
    const intermediate = [{ rep: 'Value Y' }];
    rerender(
      <SelectFilterPlugin
        {...props}
        filterState={pending}
        cascadeReinitPending={2}
        data={intermediate}
      />,
    );
    await act(async () => {});
    expect(pickedValues(setDataMask)).not.toContainEqual(['Value Y']);
    rerender(
      <SelectFilterPlugin
        {...props}
        filterState={pending}
        cascadeReinitPending={2}
        data={intermediate}
        isRefreshing
      />,
    );
    rerender(
      <SelectFilterPlugin
        {...props}
        filterState={pending}
        cascadeReinitTrigger={2}
        data={[{ rep: 'Value Z' }]}
      />,
    );
    await waitFor(() =>
      expect(pickedValues(setDataMask)).toContainEqual(['Value Z']),
    );
  },
);

test('blurring a server search never auto-selects the narrowed results', async () => {
  const setDataMask = jest.fn();
  const props = buildProps({
    setDataMask,
    data: TWO_REPS,
    formData: { searchAllOptions: true },
  });
  const { rerender } = renderPlugin(props);
  const input = screen.getByRole('combobox');
  await userEvent.click(input);
  await userEvent.type(input, 'Value A');
  act(() => jest.advanceTimersByTime(1000));
  rerender(<SelectFilterPlugin {...props} data={ONE_REP} />);
  await userEvent.tab();
  act(() => jest.advanceTimersByTime(1000));
  await act(async () => {});
  expect(
    setDataMask.mock.calls.some(([mask]) => mask.filterState?.autoSelected),
  ).toBe(false);
});

test.each([[ONE_REP], [TWO_REPS], [[]]])(
  'marks the initial option evaluation complete for %j',
  async data => {
    const setDataMask = jest.fn();
    const props = buildProps({ setDataMask, data });
    const { rerender } = renderPlugin({ ...props, isRefreshing: true });
    expect(
      setDataMask.mock.calls.some(
        ([mask]) => mask.filterState?.autoSelectEvaluated,
      ),
    ).toBe(false);
    rerender(<SelectFilterPlugin {...props} />);
    await waitFor(() =>
      expect(setDataMask).toHaveBeenLastCalledWith(
        expect.objectContaining({
          filterState: expect.objectContaining({ autoSelectEvaluated: true }),
        }),
      ),
    );
  },
);

test('a shared automatic selection does not claim to be the only option when several options load', () => {
  renderPlugin(
    buildProps({
      data: TWO_REPS,
      filterState: { value: ['Value A'], autoSelected: true },
    }),
  );
  expect(screen.queryByText(AUTO_SELECTED_HINT)).not.toBeInTheDocument();
  expect(screen.getByText('Value A')).toBeInTheDocument();
});

test.each([false, true])(
  'an MCP-enabled filter with an unset default auto-selects (required: %s)',
  async enableEmptyFilter => {
    const setDataMask = jest.fn();
    // manage_native_filters emits this unset filterState when auto-select is
    // enabled without a default, even if its previous default was null.
    renderPlugin(
      buildProps({
        filterState: {},
        formData: { defaultValue: null, enableEmptyFilter },
        setDataMask,
      }),
    );
    await waitFor(() =>
      expect(setDataMask).toHaveBeenLastCalledWith(autoPick(['Value A'])),
    );
  },
);

test('selects the only non-empty option alongside NULL', async () => {
  const setDataMask = jest.fn();
  renderPlugin(buildProps({ setDataMask, data: [{ rep: null }, ...ONE_REP] }));
  await waitFor(() =>
    expect(setDataMask).toHaveBeenLastCalledWith(autoPick(['Value A'])),
  );
});

test('the horizontal automatic-selection hint does not occupy form-item extra space', async () => {
  const props = buildProps({
    filterState: { value: ['Value A'], autoSelected: true },
  });
  const { container } = renderPlugin({
    ...props,
    filterBarOrientation: FilterBarOrientation.Horizontal,
  });
  expect(
    container.querySelector('.ant-form-item-extra'),
  ).not.toBeInTheDocument();
  expect(screen.queryByText(AUTO_SELECTED_HINT)).not.toBeInTheDocument();
  await userEvent.hover(
    screen.getByRole('combobox').closest('.ant-space') as HTMLElement,
  );
  expect(await screen.findByText(AUTO_SELECTED_HINT)).toBeInTheDocument();
});

test('a row-limit-sized result cannot prove a single option on load', async () => {
  const setDataMask = jest.fn();
  renderPlugin(
    buildProps({
      setDataMask,
      formData: { rowLimit: 1 },
      filterState: {},
    }),
  );
  await waitFor(() =>
    expect(setDataMask).toHaveBeenLastCalledWith(
      expect.objectContaining({
        filterState: expect.objectContaining({
          value: null,
          autoSelectEvaluated: true,
        }),
      }),
    ),
  );
  expect(pickedValues(setDataMask)).not.toContainEqual(['Value A']);
});

test('a row-limit-sized result cannot prove a single option after a cascade', async () => {
  const setDataMask = jest.fn();
  renderPlugin(
    buildProps({
      setDataMask,
      formData: { rowLimit: 1 },
      filterState: { autoSelectPending: true },
    }),
  );
  await waitFor(() =>
    expect(setDataMask).toHaveBeenLastCalledWith(
      expect.objectContaining({
        filterState: expect.objectContaining({
          value: null,
          autoSelectEvaluated: true,
        }),
      }),
    ),
  );
  expect(pickedValues(setDataMask)).not.toContainEqual(['Value A']);
});

test('a capped shared selection does not claim to be the only option', () => {
  renderPlugin(
    buildProps({
      formData: { rowLimit: 1 },
      filterState: { value: ['Value A'], autoSelected: true },
    }),
  );
  expect(screen.queryByText(AUTO_SELECTED_HINT)).not.toBeInTheDocument();
});

test('a null operator uses exact matching for automatic selection', async () => {
  const setDataMask = jest.fn();
  renderPlugin(buildProps({ setDataMask, formData: { operatorType: null } }));
  await waitFor(() =>
    expect(setDataMask).toHaveBeenLastCalledWith(autoPick(['Value A'])),
  );
  expect(screen.getByRole('combobox')).toBeInTheDocument();
});

test('an orientation-only remount keeps an automatic pick marked as automatic', () => {
  const setDataMask = jest.fn();
  const renderWithOrientation = (filterBarOrientation: FilterBarOrientation) =>
    renderPlugin({
      ...buildProps({
        setDataMask,
        formData: { nativeFilterId: 'reps-orientation' },
        filterState: { value: ['Value A'], autoSelected: true },
      }),
      filterBarOrientation,
    });

  renderWithOrientation(FilterBarOrientation.Vertical).unmount();
  setDataMask.mockClear();
  renderWithOrientation(FilterBarOrientation.Horizontal);

  expect(setDataMask).toHaveBeenLastCalledWith(autoPick(['Value A']));
});
