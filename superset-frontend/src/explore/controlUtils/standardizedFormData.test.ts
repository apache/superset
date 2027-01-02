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
  AdhocColumn,
  AdhocMetricSimple,
  AdhocMetricSQL,
  getChartControlPanelRegistry,
  QueryFormData,
  TimeGranularity,
  VizType,
} from '@superset-ui/core';
// TODO: tests shouldn't depend on plugins
import { ControlPanelConfig, sections } from '@superset-ui/chart-controls';
import { getControlsState } from 'src/explore/store';
import { controlPanel as timeTableControlPanel } from 'src/visualizations/TimeTable/config/controlPanel';
import TableChartPlugin from '../../../plugins/plugin-chart-table/src';
import agGridTableControlPanel from '../../../plugins/plugin-chart-ag-grid-table/src/controlPanel';
import handlebarsControlPanel from '../../../plugins/plugin-chart-handlebars/src/plugin/controlPanel';
import { BigNumberTotalChartPlugin } from '../../../plugins/plugin-chart-echarts/src';
import {
  StandardizedFormData,
  sharedMetricsKey,
  sharedColumnsKey,
  publicControls,
} from './standardizedFormData';

const adhocColumn: AdhocColumn = {
  expressionType: 'SQL',
  label: 'country',
  optionName: 'country',
  sqlExpression: 'country',
};
const adhocMetricSQL: AdhocMetricSQL = {
  expressionType: 'SQL',
  label: 'count',
  optionName: 'count',
  sqlExpression: 'count(*)',
};
const adhocMetricSimple: AdhocMetricSimple = {
  expressionType: 'SIMPLE',
  column: {
    id: 1,
    column_name: 'sales',
    columnName: 'sales',
    verbose_name: 'sales',
  },
  aggregate: 'SUM',
  label: 'count',
  optionName: 'count',
};

const tableVizFormData = {
  datasource: '30__table',
  viz_type: VizType.Table,
  granularity_sqla: 'ds',
  time_grain_sqla: TimeGranularity.DAY,
  time_range: 'No filter',
  query_mode: 'aggregate',
  groupby: ['name', 'gender', adhocColumn],
  metrics: ['count', 'avg(sales)', adhocMetricSimple, adhocMetricSQL],
  all_columns: [],
  percent_metrics: [],
  adhoc_filters: [],
  order_by_cols: [],
  row_limit: 10000,
  server_page_length: 10,
  order_desc: true,
  table_timestamp_format: 'smart_date',
  show_cell_bars: true,
  color_pn: true,
  url_params: {
    form_data_key:
      'p3No_sqDW7k-kMTzlBPAPd9vwp1IXTf6stbyzjlrPPa0ninvdYUUiMC6F1iKit3Y',
    dataset_id: '30',
  },
};
const tableVizStore = {
  form_data: tableVizFormData,
  controls: {
    datasource: {
      value: '30__table',
    },
    viz_type: {
      value: 'table',
    },
    slice_id: {},
    cache_timeout: {},
    url_params: {
      value: {
        form_data_key:
          'p3No_sqDW7k-kMTzlBPAPd9vwp1IXTf6stbyzjlrPPa0ninvdYUUiMC6F1iKit3Y',
        dataset_id: '30',
      },
    },
    granularity_sqla: {
      value: 'ds',
    },
    time_grain_sqla: {
      value: 'P1D',
    },
    time_range: {
      value: 'No filter',
    },
    query_mode: {
      value: 'aggregate',
    },
    groupby: {
      value: ['name', 'gender', adhocColumn],
    },
    metrics: {
      value: ['count', 'avg(sales)', adhocMetricSimple, adhocMetricSQL],
    },
    all_columns: {
      value: [],
    },
    percent_metrics: {
      value: [],
    },
    adhoc_filters: {
      value: [],
    },
    timeseries_limit_metric: {},
    order_by_cols: {
      value: [],
    },
    server_pagination: {},
    row_limit: {
      value: 10000,
    },
    server_page_length: {
      value: 10,
    },
    include_time: {},
    order_desc: {
      value: true,
    },
    show_totals: {},
    table_timestamp_format: {
      value: 'smart_date',
    },
    page_length: {},
    include_search: {},
    show_cell_bars: {
      value: true,
    },
    align_pn: {},
    color_pn: {
      value: true,
    },
    column_config: {},
    conditional_formatting: {},
  },
  datasource: {
    type: 'table',
    columns: [],
  },
};

const sharedKey = [...sharedMetricsKey, ...sharedColumnsKey];
const sharedControlsFormData = {
  // metrics
  metric: 'm1',
  metrics: ['m2'],
  metric_2: 'm3',
  size: 'm4',
  x: 'm5',
  y: 'm6',
  secondary_metric: 'm7',
  open: 'm8',
  close: 'm9',
  high: 'm10',
  low: 'm11',
  // columns
  groupby: ['c1'],
  columns: ['c2'],
  groupbyColumns: ['c3'],
  groupbyRows: ['c4'],
  series: 'c5',
  entity: 'c6',
  series_columns: ['c7'],
};
const publicControlsFormData = {
  // time section
  granularity_sqla: 'time_column',
  time_grain_sqla: TimeGranularity.DAY,
  time_range: '2000 : today',
  // filters
  adhoc_filters: [],
  // subquery limit(series limit)
  limit: 5,
  // order by clause
  timeseries_limit_metric: 'orderby_metric',
  series_limit_metric: 'orderby_metric',
  // desc or asc in order by clause
  order_desc: true,
  // outer query limit
  row_limit: 100,
  // x asxs column
  x_axis: 'x_axis_column',
  // advanced analytics - rolling window
  rolling_type: 'sum',
  rolling_periods: 1,
  min_periods: 0,
  // advanced analytics - time comparison
  time_compare: '1 year ago',
  comparison_type: 'values',
  // advanced analytics - resample
  resample_rule: '1D',
  resample_method: 'zerofill',
  resample_fill_time_range: true,
  // advanced analytics - trend line
  show_linear_trend: true,
  // dashboard context
  dashboardId: 123,
};
const sourceMockFormData: QueryFormData = {
  ...sharedControlsFormData,
  ...publicControlsFormData,
  datasource: '100__table',
  viz_type: 'source_viz',
};

const sourceMockStore = {
  form_data: sourceMockFormData,
  controls: Object.fromEntries(
    Object.entries(sourceMockFormData).map(([key, value]) => [key, { value }]),
  ),
  datasource: {
    type: 'table',
    columns: [],
  },
};

function registerSourceAndTargetPanels() {
  // dashboardId is not a control, it's just context, so exclude it from control definitions
  const publicControlFields = publicControls.filter(c => c !== 'dashboardId');

  getChartControlPanelRegistry().registerValue('source_viz', {
    controlPanelSections: [
      sections.advancedAnalyticsControls,
      {
        label: 'transform controls',
        controlSetRows: publicControlFields.map(control => [control]),
      },
      {
        label: 'axis column',
        controlSetRows: [['x_axis']],
      },
    ],
  });
  getChartControlPanelRegistry().registerValue('target_viz', {
    controlPanelSections: [
      sections.advancedAnalyticsControls,
      {
        label: 'transform controls',
        controlSetRows: publicControlFields.map(control => [control]),
      },
      {
        label: 'axis column',
        controlSetRows: [['x_axis']],
      },
    ],
    formDataOverrides: (formData: QueryFormData) => ({
      ...formData,
      columns: formData.standardizedFormData.controls.columns,
      metrics: formData.standardizedFormData.controls.metrics,
    }),
  });
  // a target viz whose "Time shift" control offers inherit/custom choices
  getChartControlPanelRegistry().registerValue('target_viz_inherit', {
    controlPanelSections: [
      sections.timeComparisonControls({}),
      {
        label: 'transform controls',
        controlSetRows: publicControlFields
          .filter(c => c !== 'time_compare')
          .map(control => [control]),
      },
    ],
  });
}

test('should avoid to overlap', () => {
  const sharedControlsSet = new Set(Object.keys(sharedKey));
  const publicControlsSet = new Set(publicControls);
  expect(
    [...sharedControlsSet].filter((x: string) => publicControlsSet.has(x)),
  ).toEqual([]);
});

test('should collect all sharedControls', () => {
  expect(Object.entries(sharedControlsFormData).length).toBe(
    Object.entries(sharedKey).length,
  );
  const sfd = new StandardizedFormData(sourceMockFormData);
  expect(sfd.serialize().controls.metrics).toEqual([
    'm1',
    'm2',
    'm3',
    'm4',
    'm5',
    'm6',
    'm7',
    'm8',
    'm9',
    'm10',
    'm11',
  ]);
  expect(sfd.serialize().controls.columns).toEqual([
    'c1',
    'c2',
    'c3',
    'c4',
    'c5',
    'c6',
    'c7',
  ]);
});

test('should transform all publicControls and sharedControls', () => {
  expect(Object.entries(publicControlsFormData).length).toBe(
    publicControls.length,
  );

  const sfd = new StandardizedFormData(sourceMockFormData);
  const { formData } = sfd.transform('target_viz', sourceMockStore);
  Object.entries(publicControlsFormData).forEach(([key, value]) => {
    expect(formData).toHaveProperty(key);
    expect(value).toEqual(
      publicControlsFormData[key as keyof typeof publicControlsFormData],
    );
  });
  expect(formData.columns).toEqual(['c1', 'c2', 'c3', 'c4', 'c5', 'c6', 'c7']);
  expect(formData.metrics).toEqual([
    'm1',
    'm2',
    'm3',
    'm4',
    'm5',
    'm6',
    'm7',
    'm8',
    'm9',
    'm10',
    'm11',
  ]);
});

test('strips inherit/custom time shifts when target viz does not support them', () => {
  // Table/Big Number period-over-period offer "inherit" and "custom" time
  // shifts; the timeseries advanced-analytics target (target_viz) does not.
  // Carrying them over leaves un-removable tags on the new chart.
  const store = {
    ...sourceMockStore,
    form_data: {
      ...sourceMockFormData,
      time_compare: ['1 year ago', 'inherit', 'custom'],
    },
  };
  const sfd = new StandardizedFormData(store.form_data);
  const { formData } = sfd.transform('target_viz', store);
  // the free-form delta survives, the special markers are dropped
  expect(formData.time_compare).toEqual(['1 year ago']);
});

test('preserves inherit/custom time shifts when target viz supports them', () => {
  const store = {
    ...sourceMockStore,
    form_data: {
      ...sourceMockFormData,
      time_compare: ['1 year ago', 'inherit'],
    },
  };
  const sfd = new StandardizedFormData(store.form_data);
  const { formData } = sfd.transform('target_viz_inherit', store);
  expect(formData.time_compare).toEqual(['1 year ago', 'inherit']);
});

test('clears time_compare to null when every shift is unsupported', () => {
  // When only special markers carry over and none survive, the control value
  // must serialize to null (not an empty array) so the target chart shows an
  // empty "Time shift" rather than a stray tag.
  const store = {
    ...sourceMockStore,
    form_data: {
      ...sourceMockFormData,
      time_compare: ['inherit', 'custom'],
    },
  };
  const sfd = new StandardizedFormData(store.form_data);
  const { formData } = sfd.transform('target_viz', store);
  expect(formData.time_compare).toBeNull();
});

test('strips a scalar time shift after getControlsState coerces it to an array', () => {
  // Table/Big Number store `time_compare` as a scalar string; getControlsState
  // coerces it to an array before the strip runs, so a lone unsupported marker
  // must still serialize to null on the target viz.
  const store = {
    ...sourceMockStore,
    form_data: {
      ...sourceMockFormData,
      time_compare: 'inherit',
    },
  };
  const sfd = new StandardizedFormData(store.form_data);
  const { formData } = sfd.transform('target_viz', store);
  expect(formData.time_compare).toBeNull();
});

test('should inherit standardizedFormData and memorizedFormData is LIFO', () => {
  // from source_viz to target_viz
  const sfd = new StandardizedFormData(sourceMockFormData);
  const { formData, controlsState } = sfd.transform(
    'target_viz',
    sourceMockStore,
  );
  expect(
    formData.standardizedFormData.memorizedFormData.map(
      (fd: [string, QueryFormData]) => fd[0],
    ),
  ).toEqual(['source_viz']);

  // from target_viz to source_viz
  const sfd2 = new StandardizedFormData(formData);
  const { formData: fd2, controlsState: cs2 } = sfd2.transform('source_viz', {
    ...sourceMockStore,
    form_data: formData,
    controls: controlsState,
  });
  expect(
    fd2.standardizedFormData.memorizedFormData.map(
      (fd: [string, QueryFormData]) => fd[0],
    ),
  ).toEqual(['source_viz', 'target_viz']);

  // from source_viz to target_viz
  const sfd3 = new StandardizedFormData(fd2);
  const { formData: fd3 } = sfd3.transform('target_viz', {
    ...sourceMockStore,
    form_data: fd2,
    controls: cs2,
  });
  expect(
    fd3.standardizedFormData.memorizedFormData.map(
      (fd: [string, QueryFormData]) => fd[0],
    ),
  ).toEqual(['target_viz', 'source_viz']);
});

function registerBigNumberAndTablePanels() {
  getChartControlPanelRegistry().registerValue(
    VizType.BigNumberTotal,
    new BigNumberTotalChartPlugin().controlPanel,
  );
  getChartControlPanelRegistry().registerValue(
    'table',
    new TableChartPlugin().controlPanel,
  );
}

beforeAll(() => {
  registerSourceAndTargetPanels();
  registerBigNumberAndTablePanels();
});

test('get and has', () => {
  // table -> bigNumberTotal
  const sfd = new StandardizedFormData(tableVizFormData);
  const { formData: bntFormData } = sfd.transform(
    VizType.BigNumberTotal,
    tableVizStore,
  );

  // bigNumberTotal -> table
  const sfd2 = new StandardizedFormData(bntFormData);
  expect(sfd2.has(VizType.BigNumberTotal)).toBeTruthy();
  expect(sfd2.has('table')).toBeTruthy();
  expect(sfd2.get(VizType.BigNumberTotal).viz_type).toBe(
    VizType.BigNumberTotal,
  );
  expect(sfd2.get('table').viz_type).toBe(VizType.Table);
});

test('transform', () => {
  // table -> bigNumberTotal
  const sfd = new StandardizedFormData(tableVizFormData);
  const { formData: bntFormData, controlsState: bntControlsState } =
    sfd.transform(VizType.BigNumberTotal, tableVizStore);
  expect(Object.keys(bntFormData).sort()).toEqual(
    [...Object.keys(bntControlsState), 'standardizedFormData'].sort(),
  );
  expect(bntFormData.viz_type).toBe(VizType.BigNumberTotal);
  expect(bntFormData.metric).toBe('count');

  // change control values on bigNumber
  bntFormData.metric = 'sum(sales)';

  bntControlsState.metric.value = 'sum(sales)';

  // bigNumberTotal -> table
  const sfd2 = new StandardizedFormData(bntFormData);
  const { formData: tblFormData, controlsState: tblControlsState } =
    sfd2.transform('table', {
      ...tableVizStore,
      form_data: bntFormData,
      controls: bntControlsState,
    });
  expect(Object.keys(tblFormData).sort()).toEqual(
    [...Object.keys(tblControlsState), 'standardizedFormData'].sort(),
  );
  expect(tblFormData.viz_type).toBe(VizType.Table);
  expect(tblFormData.metrics).toEqual([
    'sum(sales)',
    'avg(sales)',
    adhocMetricSimple,
    adhocMetricSQL,
  ]);
  expect(tblFormData.groupby).toEqual(['name', 'gender', adhocColumn]);
});

test('preserves dashboardId when transforming between viz types', () => {
  // Create form data with dashboardId (simulating opening explore from a dashboard)
  const formDataWithDashboard = {
    ...tableVizFormData,
    dashboardId: 42,
  };
  const storeWithDashboard = {
    ...tableVizStore,
    form_data: formDataWithDashboard,
  };

  // Transform table -> bigNumberTotal
  const sfd = new StandardizedFormData(formDataWithDashboard);
  const { formData: bntFormData } = sfd.transform(
    VizType.BigNumberTotal,
    storeWithDashboard,
  );

  // Verify dashboardId is preserved after transformation
  expect(bntFormData.dashboardId).toBe(42);

  // Transform back bigNumberTotal -> table
  const sfd2 = new StandardizedFormData(bntFormData);
  const { formData: tblFormData } = sfd2.transform('table', {
    ...storeWithDashboard,
    form_data: bntFormData,
    controls: {
      ...tableVizStore.controls,
    },
  });

  // Verify dashboardId is still preserved after second transformation
  expect(tblFormData.dashboardId).toBe(42);
});

test('handles missing dashboardId gracefully', () => {
  // Test with no dashboardId (exploring a chart not from a dashboard)
  const formDataNoDashboard = {
    ...tableVizFormData,
    // dashboardId is undefined
  };
  const storeNoDashboard = {
    ...tableVizStore,
    form_data: formDataNoDashboard,
  };

  const sfd = new StandardizedFormData(formDataNoDashboard);
  const { formData: bntFormData } = sfd.transform(
    VizType.BigNumberTotal,
    storeNoDashboard,
  );

  // dashboardId should not be present when it was never set
  expect(bntFormData.dashboardId).toBeUndefined();
});

test('handles null dashboardId', () => {
  // Test with explicit null dashboardId
  const formDataNullDashboard = {
    ...tableVizFormData,
    dashboardId: null,
  };
  const storeNullDashboard = {
    ...tableVizStore,
    form_data: formDataNullDashboard,
  };

  const sfd = new StandardizedFormData(formDataNullDashboard);
  const { formData: bntFormData } = sfd.transform(
    VizType.BigNumberTotal,
    storeNullDashboard,
  );

  // null is falsy, so dashboardId should not be added
  expect(bntFormData.dashboardId).toBeUndefined();
});

test('initial SFD between different datasource', () => {
  const sfd = new StandardizedFormData(tableVizFormData);
  // table -> big number
  const { formData: bntFormData, controlsState: bntControlsState } =
    sfd.transform(VizType.BigNumberTotal, tableVizStore);
  const sfd2 = new StandardizedFormData(bntFormData);
  // big number -> table
  const { formData: tblFormData } = sfd2.transform('table', {
    ...tableVizStore,
    form_data: bntFormData,
    controls: bntControlsState,
  });

  expect(
    tblFormData.standardizedFormData.memorizedFormData.map(
      (mfd: [string, QueryFormData][]) => mfd[0],
    ),
  ).toEqual([VizType.Table, VizType.BigNumberTotal]);
  const newDatasourceFormData = { ...tblFormData, datasource: '20__table' };
  const newDatasourceSFD = new StandardizedFormData(newDatasourceFormData);
  expect(
    newDatasourceSFD.serialize().memorizedFormData.map(([vizType]) => vizType),
  ).toEqual([VizType.Table]);
  expect(newDatasourceSFD.get('table')).not.toHaveProperty(
    'standardizedFormData',
  );
});

test('collects candlestick OHLC metrics into standardized controls', () => {
  const controls = StandardizedFormData.getStandardizedControls({
    datasource: '1__table',
    viz_type: VizType.Table,
    open: 'open_col',
    close: 'close_col',
    high: 'high_col',
    low: 'low_col',
  } as QueryFormData);
  expect(controls.metrics).toEqual([
    'open_col',
    'close_col',
    'high_col',
    'low_col',
  ]);
});

test('switching a dataset Time-series Table to Table preserves its time filter', () => {
  getChartControlPanelRegistry().registerValue(
    VizType.TimeTable,
    timeTableControlPanel,
  );
  getChartControlPanelRegistry().registerValue(
    VizType.Table,
    new TableChartPlugin().controlPanel,
  );
  const formData: QueryFormData = {
    datasource: '30__table',
    viz_type: VizType.TimeTable,
    granularity_sqla: 'ds',
    time_range: 'Last week',
    metrics: ['count'],
    adhoc_filters: [],
  };
  const datasource = {
    type: 'table',
    main_dttm_col: 'default_date',
    columns: [
      { column_name: 'default_date', is_dttm: true },
      { column_name: 'ds', is_dttm: true },
    ],
    metrics: [{ metric_name: 'count', expression: 'count(*)' }],
  };
  const sourceState = { form_data: formData, datasource, controls: {} };
  const { controlsState } = new StandardizedFormData(formData).transform(
    VizType.Table,
    {
      ...sourceState,
      controls: getControlsState(sourceState, formData),
    },
  );

  expect(controlsState.adhoc_filters.value).toEqual([
    expect.objectContaining({
      clause: 'WHERE',
      subject: 'ds',
      operator: 'TEMPORAL_RANGE',
      comparator: 'Last week',
      expressionType: 'SIMPLE',
    }),
  ]);
});

test('a viz switch checks the carried-over Sort by against the new chart metrics', () => {
  // On a semantic view, Sort by may name only a metric the chart queries. The
  // controls are refreshed against the target chart's form data, not the
  // source chart's.
  getChartControlPanelRegistry().registerValue('sort_source', {
    controlPanelSections: [
      {
        label: 'query',
        controlSetRows: [
          ['metrics'],
          ['percent_metrics'],
          ['timeseries_limit_metric'],
        ],
      },
    ],
  });
  getChartControlPanelRegistry().registerValue('sort_target', {
    controlPanelSections: [
      {
        label: 'query',
        controlSetRows: [['metrics'], ['timeseries_limit_metric']],
      },
    ],
  });
  const formData = {
    datasource: '7__semantic_view',
    viz_type: 'sort_source',
    metrics: ['a'],
    percent_metrics: ['b'],
    timeseries_limit_metric: 'b',
  } as unknown as QueryFormData;
  const datasource = {
    id: 7,
    type: 'semantic_view',
    columns: [],
    metrics: [
      { metric_name: 'a', expression: 'a' },
      { metric_name: 'b', expression: 'b' },
    ],
  };

  const { formData: target, controlsState } = new StandardizedFormData(
    formData,
  ).transform('sort_target', { form_data: formData, controls: {}, datasource });

  expect(target.percent_metrics).toBeUndefined();
  expect(target.timeseries_limit_metric).toBe('b');
  expect(controlsState.timeseries_limit_metric.validationErrors).toHaveLength(
    1,
  );
  getChartControlPanelRegistry().remove('sort_source');
  getChartControlPanelRegistry().remove('sort_target');
});

test('a viz switch keeps the dashboard colour context for colour controls', () => {
  getChartControlPanelRegistry().registerValue('colour_source', {
    controlPanelSections: [
      { label: 'query', controlSetRows: [['metrics'], ['color_scheme']] },
    ],
  });
  getChartControlPanelRegistry().registerValue('colour_target', {
    controlPanelSections: [
      { label: 'query', controlSetRows: [['metrics'], ['color_scheme']] },
    ],
  });
  const formData = {
    datasource: '3__table',
    viz_type: 'colour_source',
    metrics: ['a'],
    dashboardId: 9,
    dashboard_color_scheme: 'supersetColors',
    label_colors: { a: '#fff' },
    shared_label_colors: ['a'],
    map_label_colors: { a: '#000' },
    color_namespace: 'ns',
  } as unknown as QueryFormData;

  const { controlsState } = new StandardizedFormData(formData).transform(
    'colour_target',
    {
      form_data: formData,
      controls: {},
      datasource: { id: 3, type: 'table', columns: [], metrics: [] },
    },
  );

  expect(controlsState.color_scheme.hasDashboardColorScheme).toBe(true);
  expect(controlsState.color_scheme.hasCustomLabelsColor).toBe(true);
  expect(controlsState.color_scheme.sharedLabelsColors).toEqual(['a']);
  expect(controlsState.color_scheme.mapLabelsColors).toEqual({ a: '#000' });
  expect(controlsState.color_scheme.colorNamespace).toBe('ns');
  getChartControlPanelRegistry().remove('colour_source');
  getChartControlPanelRegistry().remove('colour_target');
});

const switchRawTableAwayAndBack = (
  datasource: { type: string; [key: string]: unknown },
  ordering: string[],
  // Columns picked on the other chart, when that chart has its own Columns
  awayColumns?: string[],
  // The raw-mode chart switched away from and back to
  rawChart: { vizType: string; controlPanel: ControlPanelConfig } = {
    vizType: VizType.Table,
    controlPanel: new TableChartPlugin().controlPanel as ControlPanelConfig,
  },
) => {
  getChartControlPanelRegistry().registerValue(
    rawChart.vizType,
    rawChart.controlPanel,
  );
  const awayColumnsRow = {
    name: 'all_columns',
    config: { type: 'SelectControl', multi: true, default: [] },
  };
  getChartControlPanelRegistry().registerValue('ordering_away', {
    controlPanelSections: [
      {
        label: 'query',
        controlSetRows: [
          ['metrics'],
          ['adhoc_filters'],
          ...(awayColumns ? [[awayColumnsRow]] : []),
        ],
      },
    ],
  });
  const tableFormData = {
    datasource: `7__${datasource.type}`,
    viz_type: rawChart.vizType,
    query_mode: 'raw',
    all_columns: ['name', 'state'],
    order_by_cols: ordering,
    adhoc_filters: [],
  } as unknown as QueryFormData;
  const tableState = { form_data: tableFormData, datasource, controls: {} };
  const away = new StandardizedFormData(tableFormData).transform(
    'ordering_away',
    {
      ...tableState,
      controls: getControlsState(tableState, tableFormData),
    },
  );
  if (awayColumns) {
    away.formData.all_columns = awayColumns;
    away.controlsState.all_columns.value = awayColumns;
  }
  const back = new StandardizedFormData(away.formData).transform(
    rawChart.vizType,
    { form_data: away.formData, controls: away.controlsState, datasource },
  );
  getChartControlPanelRegistry().remove('ordering_away');
  return back;
};

test('switching back to a raw-mode Table on a semantic view keeps its Ordering', () => {
  const ordering = [JSON.stringify(['state', false])];
  const { formData, controlsState } = switchRawTableAwayAndBack(
    {
      id: 7,
      type: 'semantic_view',
      columns: [{ column_name: 'name' }, { column_name: 'state' }],
      metrics: [{ metric_name: 'count', expression: 'count' }],
    },
    ordering,
  );

  expect(formData.all_columns).toEqual(['name', 'state']);
  expect(formData.order_by_cols).toEqual(ordering);
  expect(controlsState.order_by_cols.value).toEqual(ordering);
  expect(
    controlsState.order_by_cols.choices.map(([value]: string[]) => value),
  ).toContain(ordering[0]);
});

test('switching back to a raw-mode Table on a semantic view still drops an Ordering on an unselected column', () => {
  const { controlsState } = switchRawTableAwayAndBack(
    {
      id: 7,
      type: 'semantic_view',
      columns: [{ column_name: 'name' }, { column_name: 'state' }],
      metrics: [{ metric_name: 'count', expression: 'count' }],
    },
    [JSON.stringify(['state', false]), JSON.stringify(['city', true])],
  );

  // Explore builds the query from the controls.
  expect(controlsState.order_by_cols.value).toEqual([
    JSON.stringify(['state', false]),
  ]);
});

test('switching back to a raw-mode Table on a semantic view keeps its Ordering when the other chart had other Columns', () => {
  const ordering = [JSON.stringify(['state', false])];
  const { formData, controlsState } = switchRawTableAwayAndBack(
    {
      id: 7,
      type: 'semantic_view',
      columns: [{ column_name: 'name' }, { column_name: 'state' }],
      metrics: [{ metric_name: 'count', expression: 'count' }],
    },
    ordering,
    ['name'],
  );

  expect(formData.all_columns).toEqual(['name', 'state']);
  expect(formData.order_by_cols).toEqual(ordering);
  expect(controlsState.order_by_cols.value).toEqual(ordering);
});

test('switching back to a raw-mode Table on a dataset keeps its Ordering', () => {
  const ordering = ['["state", false]'];
  const { formData, controlsState } = switchRawTableAwayAndBack(
    {
      id: 7,
      type: 'table',
      columns: [{ column_name: 'name' }, { column_name: 'state' }],
      metrics: [{ metric_name: 'count', expression: 'count(*)' }],
      order_by_choices: [
        ['["name", true]', 'name [asc]'],
        ['["name", false]', 'name [desc]'],
        ['["state", true]', 'state [asc]'],
        ['["state", false]', 'state [desc]'],
      ],
    },
    ordering,
  );

  expect(formData.order_by_cols).toEqual(ordering);
  expect(controlsState.order_by_cols.value).toEqual(ordering);
});

const semanticViewForOrdering = {
  id: 7,
  type: 'semantic_view',
  columns: [{ column_name: 'name' }, { column_name: 'state' }],
  metrics: [{ metric_name: 'count', expression: 'count' }],
};

const otherRawOrderingCharts = [
  {
    name: 'AG Grid Table',
    vizType: VizType.TableAgGrid,
    controlPanel: agGridTableControlPanel,
  },
  {
    name: 'Handlebars',
    vizType: VizType.Handlebars,
    controlPanel: handlebarsControlPanel,
  },
];

test.each(otherRawOrderingCharts)(
  'switching back to a raw-mode $name on a semantic view keeps its Ordering',
  rawChart => {
    const ordering = [JSON.stringify(['state', false])];
    const { formData, controlsState } = switchRawTableAwayAndBack(
      semanticViewForOrdering,
      ordering,
      undefined,
      rawChart,
    );

    expect(formData.all_columns).toEqual(['name', 'state']);
    expect(formData.order_by_cols).toEqual(ordering);
    expect(controlsState.order_by_cols.value).toEqual(ordering);
    expect(
      controlsState.order_by_cols.choices.map(([value]: string[]) => value),
    ).toContain(ordering[0]);
  },
);

test.each(otherRawOrderingCharts)(
  'switching back to a raw-mode $name on a semantic view keeps its Ordering when the other chart had other Columns',
  rawChart => {
    const ordering = [JSON.stringify(['state', false])];
    const { formData, controlsState } = switchRawTableAwayAndBack(
      semanticViewForOrdering,
      ordering,
      ['name'],
      rawChart,
    );

    expect(formData.all_columns).toEqual(['name', 'state']);
    expect(formData.order_by_cols).toEqual(ordering);
    expect(controlsState.order_by_cols.value).toEqual(ordering);
  },
);

test.each(otherRawOrderingCharts)(
  'switching back to a raw-mode $name on a semantic view still drops an Ordering on an unselected column',
  rawChart => {
    const { controlsState } = switchRawTableAwayAndBack(
      semanticViewForOrdering,
      [JSON.stringify(['state', false]), JSON.stringify(['city', true])],
      undefined,
      rawChart,
    );

    // Explore builds the query from the controls.
    expect(controlsState.order_by_cols.value).toEqual([
      JSON.stringify(['state', false]),
    ]);
  },
);

test('switching a chart with a secondary_metric to Big Number Total starts with one metric', () => {
  const sunburstFormData = {
    ...tableVizFormData,
    secondary_metric: 'sum(sales)',
  } as unknown as QueryFormData;
  const sfd = new StandardizedFormData(sunburstFormData);
  const { formData } = sfd.transform(VizType.BigNumberTotal, {
    ...tableVizStore,
    form_data: sunburstFormData,
  });

  expect(formData.secondary_metric).toBeFalsy();
});

const rawOrderingCharts = [
  {
    name: 'Table',
    vizType: VizType.Table,
    controlPanel: new TableChartPlugin().controlPanel as ControlPanelConfig,
  },
  ...otherRawOrderingCharts,
];

test.each(rawOrderingCharts)(
  'building a raw-mode $name on a semantic view from empty controls keeps its Ordering',
  ({ vizType, controlPanel }) => {
    getChartControlPanelRegistry().registerValue(vizType, controlPanel);
    const ordering = [JSON.stringify(['state', false])];
    const formData = {
      datasource: `7__${semanticViewForOrdering.type}`,
      viz_type: vizType,
      query_mode: 'raw',
      all_columns: ['name', 'state'],
      order_by_cols: ordering,
      adhoc_filters: [],
    } as unknown as QueryFormData;

    // Explore rebuilds the controls in one pass from an empty set, e.g. when
    // the semantic view's selection changes, so Columns isn't built yet.
    const state = {
      form_data: formData,
      datasource: semanticViewForOrdering,
      controls: {},
    };
    const controlsState = getControlsState(state, formData) as Record<
      string,
      { value?: unknown; choices?: unknown }
    >;

    expect(controlsState.order_by_cols.value).toEqual(ordering);
    expect(controlsState.order_by_cols.choices).toBeUndefined();
  },
);

test('transform derives datasource type from form_data when datasource is omitted', () => {
  const formData: QueryFormData = {
    datasource: '30__table',
    viz_type: 'source_viz',
    metrics: ['count'],
  };
  const { formData: transformed, controlsState } = new StandardizedFormData(
    formData,
  ).transform('target_viz', {
    form_data: formData,
    controls: {},
  });

  expect(transformed.viz_type).toBe('target_viz');
  expect(controlsState).toHaveProperty('granularity_sqla');
});

test('transform falls back to empty datasource type when both datasource fields are absent', () => {
  const formData = {
    viz_type: 'source_viz',
    metrics: ['count'],
  } as unknown as QueryFormData;
  const { formData: transformed } = new StandardizedFormData(
    formData,
  ).transform('target_viz', {
    form_data: formData,
    controls: {},
  });

  expect(transformed.viz_type).toBe('target_viz');
});
