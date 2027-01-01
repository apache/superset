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
import { render } from '@testing-library/react';
import {
  AnnotationStyle,
  AnnotationType,
  ChartDataResponseResult,
  DTTM_ALIAS,
  DataRecord,
  FilterState,
  VizType,
  TimeGranularity,
} from '@superset-ui/core';
import { GenericDataType } from '@apache-superset/core/common';
import transformProps from '../../src/MixedTimeseries/transformProps';
import EchartsMixedTimeseries from '../../src/MixedTimeseries/EchartsMixedTimeseries';
import {
  DEFAULT_FORM_DATA,
  EchartsMixedTimeseriesFormData,
  EchartsMixedTimeseriesProps,
} from '../../src/MixedTimeseries/types';
import { EchartsProps } from '../../src/types';
import { createEchartsTimeseriesTestChartProps } from '../helpers';

const mockedEchart = jest.fn<void, [EchartsProps]>();
const mockMixedChart = { convertFromPixel: jest.fn(), getModel: jest.fn() };
jest.mock('../../src/components/Echart', () => {
  const { forwardRef, useImperativeHandle } =
    jest.requireActual<typeof import('react')>('react');
  return {
    __esModule: true,
    default: forwardRef((props: EchartsProps, ref) => {
      mockedEchart(props);
      useImperativeHandle(ref, () => ({
        getEchartInstance: () => mockMixedChart,
      }));
      return null;
    }),
  };
});

const ts1 = 1704067200000;
const ts2 = 1704153600000;

/**
 * Backend-shaped fixture: flattened column names keep the metric label, so
 * label_map values lead with the metric label ahead of the dimension value.
 */
function createQueryData(): ChartDataResponseResult {
  const rows = [
    { ds: ts1, 'sum__num, boy': 1, 'sum__num, girl': 2 },
    { ds: ts2, 'sum__num, boy': 3, 'sum__num, girl': 4 },
  ];
  return {
    annotation_data: null,
    cache_key: null,
    cache_timeout: null,
    cached_dttm: null,
    queried_dttm: null,
    data: rows as DataRecord[],
    colnames: ['ds', 'sum__num, boy', 'sum__num, girl'],
    collabels: ['ds', 'sum__num, boy', 'sum__num, girl'],
    coltypes: [
      GenericDataType.Temporal,
      GenericDataType.Numeric,
      GenericDataType.Numeric,
    ],
    error: null,
    is_cached: false,
    query: '',
    rowcount: rows.length,
    sql_rowcount: rows.length,
    stacktrace: null,
    status: 'success',
    from_dttm: null,
    to_dttm: null,
    label_map: {
      ds: ['ds'],
      'sum__num, boy': ['sum__num', 'boy'],
      'sum__num, girl': ['sum__num', 'girl'],
    },
  } as ChartDataResponseResult;
}

function setup(
  formDataOverrides: Partial<EchartsMixedTimeseriesFormData> = {},
  queriesData = [createQueryData(), createQueryData()],
  verboseMap: Record<string, string> = {},
  filterState: FilterState = {},
) {
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    defaultFormData: DEFAULT_FORM_DATA as EchartsMixedTimeseriesFormData,
    defaultVizType: 'mixed_timeseries',
    defaultQueriesData: queriesData,
    formData: {
      colorScheme: 'bnbColors',
      metrics: ['sum__num'],
      metricsB: ['sum__num'],
      groupby: ['gender'],
      groupbyB: ['gender'],
      x_axis: 'ds',
      viz_type: VizType.MixedTimeseries,
      ...formDataOverrides,
    },
    queriesData,
    datasource: { verboseMap },
  });
  const transformed = transformProps({ ...chartProps, filterState });
  const setDataMask = jest.fn();
  const onContextMenu = jest.fn();
  const onFocusedSeries = jest.fn();
  render(
    <EchartsMixedTimeseries
      {...transformed}
      setDataMask={setDataMask}
      onContextMenu={onContextMenu}
      onFocusedSeries={onFocusedSeries}
      emitCrossFilters
    />,
  );
  const lastCall = mockedEchart.mock.calls[mockedEchart.mock.calls.length - 1];
  const [{ eventHandlers = {} }] = lastCall;
  return { eventHandlers, setDataMask, onContextMenu, onFocusedSeries };
}

beforeEach(() => {
  mockedEchart.mockClear();
  mockMixedChart.getModel.mockReturnValue({
    getComponent: jest
      .fn()
      .mockReturnValue({ getCategories: () => [ts1, ts2] }),
  });
});

test('EchartsMixedTimeseries click emits cross-filter with tail-anchored dimension values', () => {
  const { eventHandlers, setDataMask } = setup();

  eventHandlers.click({ seriesName: 'sum__num, boy', seriesIndex: 0 });

  expect(setDataMask).toHaveBeenCalledTimes(1);
  const [[dataMask]] = setDataMask.mock.calls;
  // label_map values are ['sum__num', 'boy'] — the metric label must be
  // skipped and the dimension value emitted.
  expect(dataMask.extraFormData.filters).toEqual([
    { col: 'gender', op: 'IN', val: ['boy'] },
  ]);
  expect(dataMask.filterState.selectedValues).toEqual(['sum__num, boy']);
});

test('EchartsMixedTimeseries click clears filters when the series misses the label map', () => {
  const { eventHandlers, setDataMask } = setup();

  eventHandlers.click({ seriesName: 'not a series', seriesIndex: 0 });

  expect(setDataMask).toHaveBeenCalledTimes(1);
  const [[dataMask]] = setDataMask.mock.calls;
  // An unresolvable series must not emit bogus IS NULL filters (#41622).
  expect(dataMask.extraFormData.filters).toEqual([]);
  expect(dataMask.filterState.value).toBeNull();
});

test('EchartsMixedTimeseries context menu drills with tail-anchored dimension values', async () => {
  const { eventHandlers, onContextMenu } = setup();

  await eventHandlers.contextmenu({
    data: [ts1, 1],
    seriesName: 'sum__num, boy',
    seriesIndex: 0,
    name: '',
    event: { stop: jest.fn(), event: { clientX: 11, clientY: 22 } },
  });

  expect(onContextMenu).toHaveBeenCalledTimes(1);
  const [[x, y, payload]] = onContextMenu.mock.calls;
  expect(x).toBe(11);
  expect(y).toBe(22);
  expect(payload.drillToDetail).toEqual([
    expect.objectContaining({ col: 'ds', op: '==', val: ts1 }),
    expect.objectContaining({
      col: 'gender',
      op: '==',
      val: 'boy',
      formattedVal: 'boy',
    }),
  ]);
  expect(payload.drillBy.filters).toEqual([
    expect.objectContaining({ col: 'gender', op: '==', val: 'boy' }),
  ]);
  expect(payload.drillBy.groupbyFieldName).toBe('groupby');
  expect(payload.crossFilter.dataMask.extraFormData.filters).toEqual([
    { col: 'gender', op: 'IN', val: ['boy'] },
  ]);
});

test('EchartsMixedTimeseries context menu emits the category x-axis filter', async () => {
  const { eventHandlers, onContextMenu } = setup({
    xAxisForceCategorical: true,
  });

  await eventHandlers.contextmenu({
    data: ['boy-cat', 1],
    seriesName: 'sum__num, girl',
    seriesIndex: 1,
    name: 'boy-cat',
    event: { stop: jest.fn(), event: { clientX: 0, clientY: 0 } },
  });

  const [[, , payload]] = onContextMenu.mock.calls;
  expect(payload.drillToDetail).toEqual([
    expect.objectContaining({
      col: 'ds',
      op: '==',
      val: 'boy-cat',
      formattedVal: 'boy-cat',
    }),
    expect.objectContaining({ col: 'gender', op: '==', val: 'girl' }),
  ]);
});

test('EchartsMixedTimeseries hover focuses and unfocuses the series', () => {
  const { eventHandlers, onFocusedSeries } = setup();

  eventHandlers.mouseover({ seriesName: 'sum__num, boy' });
  expect(onFocusedSeries).toHaveBeenLastCalledWith('sum__num, boy');

  eventHandlers.mouseout({});
  expect(onFocusedSeries).toHaveBeenLastCalledWith(null);
});

test.each(
  ['7__table', '7__semantic_view'].flatMap(datasource =>
    [0, 1].flatMap(seriesIndex =>
      [false, true].map(grouped => ({ datasource, seriesIndex, grouped })),
    ),
  ),
)(
  'category Drill by scopes $datasource query $seriesIndex grouped=$grouped',
  async ({ datasource, seriesIndex, grouped }) => {
    const seriesName = grouped ? 'sum__num, boy' : 'sum__num';
    const queryData: ChartDataResponseResult & {
      label_map: Record<string, string[]>;
    } = {
      ...createQueryData(),
      data: [
        { ds: 'CORP', [seriesName]: 42 },
        { ds: 'RETAIL', [seriesName]: 7 },
      ],
      colnames: ['ds', seriesName],
      coltypes: [GenericDataType.String, GenericDataType.Numeric],
      label_map: {
        ds: ['ds'],
        [seriesName]: grouped ? ['sum__num', 'boy'] : ['sum__num'],
      },
    };
    const { eventHandlers, onContextMenu } = setup(
      {
        datasource,
        groupby: grouped ? ['gender'] : [],
        groupbyB: grouped ? ['gender'] : [],
      },
      [queryData, queryData],
      { ds: 'Segment' },
    );
    await eventHandlers.contextmenu({
      data: ['CORP', 42],
      componentType: 'series',
      seriesName,
      seriesIndex,
      name: 'CORP',
      event: { stop: jest.fn(), event: { clientX: 0, clientY: 0 } },
    });
    const [, , payload] = onContextMenu.mock.lastCall;
    expect(payload.drillBy.xAxisFilters).toEqual([
      { col: 'ds', op: '==', val: 'CORP', formattedVal: 'CORP' },
    ]);
    expect(payload.drillBy.filters).toEqual(
      grouped
        ? [expect.objectContaining({ col: 'gender', op: '==', val: 'boy' })]
        : [],
    );
    expect(payload.drillBy.groupbyFieldName).toBe(
      seriesIndex === 0 ? 'groupby' : 'groupby_b',
    );
    expect(payload.drillBy.adhocFilterFieldName).toBe(
      seriesIndex === 0 ? 'adhoc_filters' : 'adhoc_filters_b',
    );
    expect(payload.crossFilter.dataMask.extraFormData.filters).toEqual([
      grouped
        ? { col: 'gender', op: 'IN', val: ['boy'] }
        : { col: 'ds', op: 'IN', val: ['CORP'] },
    ]);
  },
);

test.each(
  [false, true].flatMap(value =>
    [false, true].map(markerless => ({ value, markerless })),
  ),
)(
  'Boolean category Drill by preserves $value on markerless=$markerless clicks',
  async ({ value, markerless }) => {
    const query: ChartDataResponseResult = {
      ...createQueryData(),
      coltypes: [
        GenericDataType.Boolean,
        GenericDataType.Numeric,
        GenericDataType.Numeric,
      ],
      data: [false, true].map(ds => ({
        ds,
        'sum__num, boy': 1,
        'sum__num, girl': 2,
      })),
    };
    const { eventHandlers, onContextMenu } = setup({}, [query, query]);
    mockMixedChart.getModel.mockReturnValue({
      getComponent: () => ({ getCategories: () => [false, true] }),
    });
    mockMixedChart.convertFromPixel.mockReturnValue([Number(value), 1]);
    await eventHandlers.contextmenu({
      ...(markerless ? {} : { data: [value, 1], name: String(value) }),
      seriesName: 'sum__num, boy',
      seriesIndex: 0,
      event: {
        stop: jest.fn(),
        offsetX: 20,
        offsetY: 30,
        event: { clientX: 11, clientY: 22 },
      },
    });
    expect(onContextMenu.mock.lastCall[2].drillBy.xAxisFilters).toEqual([
      { col: 'ds', op: '==', val: value, formattedVal: String(value) },
    ]);
  },
);

test.each(['', 0, null])(
  'category Drill by preserves the typed value %s',
  async value => {
    const queryData: ChartDataResponseResult = {
      ...createQueryData(),
      coltypes: [
        GenericDataType.String,
        GenericDataType.Numeric,
        GenericDataType.Numeric,
      ],
    };
    const { eventHandlers, onContextMenu } = setup(
      { xAxisForceCategorical: true },
      [queryData, queryData],
    );
    await eventHandlers.contextmenu({
      data: [value, 1],
      seriesName: 'sum__num, boy',
      seriesIndex: 0,
      name: 'display label',
      event: { stop: jest.fn(), event: { clientX: 0, clientY: 0 } },
    });
    expect(onContextMenu.mock.lastCall[2].drillBy.xAxisFilters).toEqual([
      expect.objectContaining({ col: 'ds', op: '==', val: value }),
    ]);
  },
);

test.each([0, 2])(
  'Mixed Timeseries Drill by carries the bucket for query series %s',
  async seriesIndex => {
    const { eventHandlers, onContextMenu } = setup({
      timeGrainSqla: TimeGranularity.MONTH,
    });
    await eventHandlers.contextmenu({
      data: [ts1, 1],
      seriesName: 'sum__num, boy',
      seriesIndex,
      name: '',
      event: { stop: jest.fn(), event: { clientX: 11, clientY: 22 } },
    });
    expect(onContextMenu.mock.lastCall[2].drillBy.xAxisFilters).toEqual([
      expect.objectContaining({
        col: 'ds',
        op: '==',
        val: Date.UTC(2024, 0, 1),
        grain: TimeGranularity.MONTH,
      }),
    ]);
    expect(onContextMenu.mock.lastCall[2].drillBy.adhocFilterFieldName).toBe(
      seriesIndex === 0 ? 'adhoc_filters' : 'adhoc_filters_b',
    );
  },
);

test.each([0, 2])(
  'Mixed Timeseries markerless Drill by snaps query series %s to its bucket',
  async seriesIndex => {
    const { eventHandlers, onContextMenu } = setup({
      timeGrainSqla: TimeGranularity.MONTH,
    });
    mockMixedChart.convertFromPixel.mockReturnValue([ts1 + 1000, 1]);
    await eventHandlers.contextmenu({
      seriesName: 'sum__num, boy',
      seriesIndex,
      event: {
        stop: jest.fn(),
        offsetX: 20,
        offsetY: 30,
        event: { clientX: 11, clientY: 22 },
      },
    });
    expect(onContextMenu.mock.lastCall[2].drillBy.xAxisFilters).toEqual([
      expect.objectContaining({
        col: 'ds',
        op: '==',
        val: Date.UTC(2024, 0, 1),
        grain: TimeGranularity.MONTH,
      }),
    ]);
  },
);

test.each(['ds', 'Order date'])(
  'Mixed Timeseries forced categorical temporal Drill by keeps a readable bucket with axis label %s',
  async label => {
    const { eventHandlers, onContextMenu } = setup(
      {
        timeGrainSqla: TimeGranularity.MONTH,
        xAxisForceCategorical: true,
      },
      undefined,
      { ds: label },
    );
    mockMixedChart.convertFromPixel.mockReturnValue([0, 1]);
    await eventHandlers.contextmenu({
      seriesName: 'sum__num, boy',
      seriesIndex: 0,
      event: {
        stop: jest.fn(),
        offsetX: 20,
        offsetY: 30,
        event: { clientX: 11, clientY: 22 },
      },
    });
    expect(onContextMenu.mock.lastCall[2].drillBy.xAxisFilters).toEqual([
      {
        col: 'ds',
        op: '==',
        val: Date.UTC(2024, 0, 1),
        grain: TimeGranularity.MONTH,
        formattedVal: 'Jan 2024',
      },
    ]);
  },
);

test('ungrained Mixed Timeseries Drill by keeps its series-only scope', async () => {
  const { eventHandlers, onContextMenu } = setup({ timeGrainSqla: undefined });
  await eventHandlers.contextmenu({
    data: [ts1, 1],
    seriesName: 'sum__num, boy',
    seriesIndex: 0,
    event: { stop: jest.fn(), event: { clientX: 11, clientY: 22 } },
  });
  expect(onContextMenu.mock.lastCall[2].drillBy.xAxisFilters).toBeUndefined();
  expect(onContextMenu.mock.lastCall[2].drillBy.filters).toEqual([
    expect.objectContaining({ col: 'gender', op: '==', val: 'boy' }),
  ]);
});

test.each([undefined, 'ship_date'])(
  'legacy Mixed Drill by emits a resolvable bucket column for Edit chart with Time Column %s',
  async timeColumn => {
    const query = createQueryData();
    const legacyQuery = {
      ...query,
      data: query.data.map(({ ds, ...row }) => ({ ...row, [DTTM_ALIAS]: ds })),
      colnames: [DTTM_ALIAS, ...query.colnames.slice(1)],
    };
    const { eventHandlers, onContextMenu } = setup(
      {
        x_axis: undefined,
        granularity_sqla: 'order_date',
        granularitySqla: 'order_date',
        timeGrainSqla: TimeGranularity.MONTH,
        extraFormData: timeColumn ? { granularity_sqla: timeColumn } : {},
      },
      [legacyQuery, legacyQuery],
    );
    await eventHandlers.contextmenu({
      data: [ts1, 1],
      seriesName: 'sum__num, boy',
      seriesIndex: 2,
      event: { stop: jest.fn(), event: { clientX: 11, clientY: 22 } },
    });
    expect(onContextMenu.mock.lastCall[2].drillBy.xAxisFilters).toEqual([
      {
        col: timeColumn ?? 'order_date',
        op: '==',
        val: ts1,
        grain: TimeGranularity.MONTH,
        formattedVal: 'Jan 2024',
      },
    ]);
  },
);

test('Mixed categorical markerless Drill by uses shared axis categories for a sparse query B', async () => {
  for (const categoryIndex of [1, 2, 0]) {
    const timestamps = [0, 1, 2].map(month => Date.UTC(2024, month, 1));
    const query = createQueryData();
    const queryA = {
      ...query,
      data: timestamps.map(ds => ({
        ds,
        'sum__num, boy': 1,
        'sum__num, girl': 2,
      })),
    };
    const queryB = { ...queryA, data: queryA.data.slice(1) };
    const { eventHandlers, onContextMenu } = setup(
      { timeGrainSqla: TimeGranularity.MONTH, xAxisForceCategorical: true },
      [queryA, queryB],
    );
    mockMixedChart.getModel.mockReturnValue({
      getComponent: jest
        .fn()
        .mockReturnValue({ getCategories: () => timestamps }),
    });
    mockMixedChart.convertFromPixel.mockReturnValue([categoryIndex, 1]);
    await eventHandlers.contextmenu({
      seriesName: 'sum__num, boy',
      seriesIndex: 2,
      event: {
        stop: jest.fn(),
        offsetX: 20,
        offsetY: 30,
        event: { clientX: 11, clientY: 22 },
      },
    });
    const filters = onContextMenu.mock.lastCall[2].drillBy.xAxisFilters;
    if (categoryIndex === 0) {
      expect(filters).toBeUndefined();
    } else {
      expect(filters).toEqual([
        {
          col: 'ds',
          op: '==',
          val: timestamps[categoryIndex],
          grain: TimeGranularity.MONTH,
          formattedVal: categoryIndex === 1 ? 'Feb 2024' : 'Mar 2024',
        },
      ]);
    }
  }
});

test.each([0, 1, 2])(
  'Mixed text-axis markerless Drill by resolves shared category %s for sparse query B',
  async categoryIndex => {
    const query = {
      ...createQueryData(),
      coltypes: [
        GenericDataType.String,
        GenericDataType.Numeric,
        GenericDataType.Numeric,
      ],
      data: ['ABSENT', 'CORP', 'RETAIL'].map(ds => ({
        ds,
        'sum__num, boy': 1,
        'sum__num, girl': 2,
      })),
    };
    const { eventHandlers, onContextMenu } = setup({}, [
      query,
      { ...query, data: query.data.slice(1) },
    ]);
    mockMixedChart.getModel.mockReturnValue({
      getComponent: () => ({
        getCategories: () => ['ABSENT', 'CORP', 'RETAIL'],
      }),
    });
    mockMixedChart.convertFromPixel.mockReturnValue([categoryIndex, 1]);
    await eventHandlers.contextmenu({
      seriesName: 'sum__num, boy',
      seriesIndex: 2,
      event: {
        stop: jest.fn(),
        offsetX: 20,
        offsetY: 30,
        event: { clientX: 11, clientY: 22 },
      },
    });
    expect(onContextMenu.mock.lastCall[2].drillBy.xAxisFilters).toEqual(
      categoryIndex === 0
        ? undefined
        : [
            {
              col: 'ds',
              op: '==',
              val: categoryIndex === 1 ? 'CORP' : 'RETAIL',
              formattedVal: categoryIndex === 1 ? 'CORP' : 'RETAIL',
            },
          ],
    );
  },
);

const seriesClick = {
  componentType: 'series',
  seriesName: 'sum__num',
  seriesIndex: 0,
};

function createCategoryQueryData(): ChartDataResponseResult {
  return {
    ...createQueryData(),
    data: [
      { ds: 'CORP', sum__num: 42 },
      { ds: 'RETAIL', sum__num: 7 },
    ],
    colnames: ['ds', 'sum__num'],
    coltypes: [GenericDataType.String, GenericDataType.Numeric],
    label_map: { ds: ['ds'], sum__num: ['sum__num'] },
  } as ChartDataResponseResult;
}

test.each([0, 1])(
  'click cross-filters by the category x-axis when query %s has no dimensions',
  seriesIndex => {
    const { eventHandlers, setDataMask } = setup(
      { groupby: [], groupbyB: [] },
      [createCategoryQueryData(), createCategoryQueryData()],
      // The filter must use the column, not its display name.
      { ds: 'Segment' },
    );

    eventHandlers.click({
      ...seriesClick,
      seriesIndex,
      data: ['CORP', 42],
      name: 'CORP',
    });

    expect(setDataMask).toHaveBeenCalledTimes(1);
    const [[dataMask]] = setDataMask.mock.calls;
    expect(dataMask.extraFormData.filters).toEqual([
      { col: 'ds', op: 'IN', val: ['CORP'] },
    ]);
    expect(dataMask.filterState).toEqual({
      label: ['CORP'],
      value: ['CORP'],
      selectedValues: ['CORP'],
      crossFilterSource: 'xAxis',
    });
  },
);

test('clicking the selected category again clears the cross-filter', () => {
  const { eventHandlers, setDataMask } = setup(
    { groupby: [], groupbyB: [] },
    [createCategoryQueryData(), createCategoryQueryData()],
    {},
    { selectedValues: ['CORP'] },
  );

  eventHandlers.click({ ...seriesClick, data: ['CORP', 42], name: 'CORP' });

  const [[dataMask]] = setDataMask.mock.calls;
  expect(dataMask.extraFormData.filters).toEqual([]);
  expect(dataMask.filterState.value).toBeNull();
});

test.each([false, true])(
  'click cross-filters by the time bucket (xAxisForceCategorical=%s)',
  xAxisForceCategorical => {
    const { eventHandlers, setDataMask } = setup({
      groupby: [],
      groupbyB: [],
      timeGrainSqla: TimeGranularity.MONTH,
      xAxisForceCategorical,
    });

    eventHandlers.click({ ...seriesClick, data: [ts1, 1], name: '' });

    const timeRange = '2024-01-01T00:00:00 : 2024-02-01T00:00:00';
    expect(setDataMask).toHaveBeenCalledTimes(1);
    const [[dataMask]] = setDataMask.mock.calls;
    expect(dataMask.extraFormData).toEqual({
      filters: [{ col: 'ds', op: 'TEMPORAL_RANGE', val: timeRange }],
      time_range: timeRange,
    });
    expect(dataMask.filterState.selectedValues).toEqual([timeRange]);
  },
);

test('each query filters by its dimensions, or by the x-axis when it has none', () => {
  const { eventHandlers, setDataMask } = setup({
    groupbyB: [],
    timeGrainSqla: TimeGranularity.DAY,
  });

  eventHandlers.click({
    ...seriesClick,
    seriesName: 'sum__num, boy',
    data: [ts1, 1],
  });
  eventHandlers.click({ ...seriesClick, seriesIndex: 2, data: [ts1, 1] });

  const [[byDimension], [byXAxis]] = setDataMask.mock.calls;
  expect(byDimension.extraFormData.filters).toEqual([
    { col: 'gender', op: 'IN', val: ['boy'] },
  ]);
  expect(byXAxis.extraFormData.filters).toEqual([
    {
      col: 'ds',
      op: 'TEMPORAL_RANGE',
      val: '2024-01-01T00:00:00 : 2024-01-02T00:00:00',
    },
  ]);
});

test('a click on query A picks its dimensions when annotations are shown', () => {
  const { eventHandlers, setDataMask } = setup({
    groupbyB: [],
    timeGrainSqla: TimeGranularity.DAY,
    annotationLayers: [
      {
        name: 'My Formula',
        annotationType: AnnotationType.Formula,
        value: 'x*2',
        style: AnnotationStyle.Solid,
        show: true,
        showLabel: false,
      },
    ],
  });

  // The annotation comes first, so query A's "girl" series is at index 2.
  eventHandlers.click({
    ...seriesClick,
    seriesName: 'sum__num, girl',
    seriesIndex: 2,
    data: [ts1, 2],
  });

  const [[dataMask]] = setDataMask.mock.calls;
  expect(dataMask.extraFormData.filters).toEqual([
    { col: 'gender', op: 'IN', val: ['girl'] },
  ]);
});

test('click does not cross-filter a time axis without a grain', () => {
  const { eventHandlers, setDataMask } = setup({
    groupby: [],
    groupbyB: [],
    timeGrainSqla: undefined,
  });

  eventHandlers.click({ ...seriesClick, data: [ts1, 1] });

  expect(setDataMask).not.toHaveBeenCalled();
});

test.each([
  ['the x-axis value is null', { data: [null, 1], name: 'null' }],
  ['the event has no point and no position', { name: '' }],
  ['the click is on an annotation', { componentType: 'markLine', name: 'x' }],
])('click does not cross-filter a category axis when %s', (_, event) => {
  const { eventHandlers, setDataMask } = setup({ groupby: [], groupbyB: [] }, [
    createCategoryQueryData(),
    createCategoryQueryData(),
  ]);

  eventHandlers.click({ ...seriesClick, ...event });

  expect(setDataMask).not.toHaveBeenCalled();
});

test('a selection does not highlight the first data point', () => {
  setup(
    { groupby: [], groupbyB: [] },
    [createCategoryQueryData(), createCategoryQueryData()],
    {},
    { selectedValues: ['RETAIL'], crossFilterSource: 'xAxis' },
  );

  // Echart highlights the data points at the keys of this prop.
  const [{ selectedValues }] = mockedEchart.mock.lastCall!;
  expect(Object.keys(selectedValues ?? {})).toEqual([]);
});

test.each([
  ['a time axis', undefined, undefined, ts2 - 1000, 'TEMPORAL_RANGE'],
  ['a category axis', 'RETAIL', ['CORP', 'RETAIL'], 1.2, 'IN'],
])(
  'click on the line itself uses the nearest point of %s',
  (_, category, categories, coordinate, op) => {
    const queryData = categories
      ? createCategoryQueryData()
      : createQueryData();
    const { eventHandlers, setDataMask } = setup(
      { groupby: [], groupbyB: [], timeGrainSqla: TimeGranularity.DAY },
      [queryData, queryData],
    );
    if (categories) {
      mockMixedChart.getModel.mockReturnValue({
        getComponent: () => ({ getCategories: () => categories }),
      });
    }
    mockMixedChart.convertFromPixel.mockReturnValue([coordinate, 1]);

    // ECharts only names the series when the line, not a marker, is clicked.
    eventHandlers.click({
      ...seriesClick,
      event: { offsetX: 100, offsetY: 50 },
    });

    expect(setDataMask).toHaveBeenCalledTimes(1);
    const [[dataMask]] = setDataMask.mock.calls;
    expect(dataMask.extraFormData.filters).toEqual([
      {
        col: 'ds',
        op,
        val: categories
          ? [category]
          : '2024-01-02T00:00:00 : 2024-01-03T00:00:00',
      },
    ]);
  },
);

test.each([undefined, 'ship_date'])(
  'legacy time axis cross-filters by the Time Column in effect (%s)',
  timeColumn => {
    const query = createQueryData();
    const legacyQuery = {
      ...query,
      data: query.data.map(({ ds, ...row }) => ({ ...row, [DTTM_ALIAS]: ds })),
      colnames: [DTTM_ALIAS, ...query.colnames.slice(1)],
    };
    const { eventHandlers, setDataMask } = setup(
      {
        x_axis: undefined,
        granularity_sqla: 'order_date',
        granularitySqla: 'order_date',
        groupby: [],
        groupbyB: [],
        timeGrainSqla: TimeGranularity.MONTH,
        extraFormData: timeColumn ? { granularity_sqla: timeColumn } : {},
      },
      [legacyQuery, legacyQuery],
    );

    eventHandlers.click({ ...seriesClick, data: [ts1, 1] });

    const [[dataMask]] = setDataMask.mock.calls;
    expect(dataMask.extraFormData.filters).toEqual([
      expect.objectContaining({
        col: timeColumn ?? 'order_date',
        op: 'TEMPORAL_RANGE',
      }),
    ]);
  },
);
