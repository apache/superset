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

/**
 * Form-data cases for the query-context parity harness.
 *
 * Each entry maps a viz type to the plugin's real `buildQuery` and a few
 * representative saved form-data payloads. `queryContextParity.test.ts` runs
 * every case through `buildQuery` and pins the resulting queries as golden
 * JSON in `goldens/`, which the backend
 * test `test_form_data_query_context_parity.py` replays through
 * `superset/common/form_data_query_context.py`.
 *
 * Only viz types the Python builder maps explicitly belong here. Adding a
 * viz type: add its cases, regenerate the goldens (see the test file), and
 * run the backend parity test.
 */
import { QueryContext, QueryFormData } from '@superset-ui/core';
import agGridTableBuildQuery from '../../plugins/plugin-chart-ag-grid-table/src/buildQueryByMode';
import countryMapBuildQuery from '../../plugins/plugin-chart-country-map/src/buildQuery';
import bigNumberTotalBuildQuery from '../../plugins/plugin-chart-echarts/src/BigNumber/BigNumberTotal/buildQuery';
import bigNumberBuildQuery from '../../plugins/plugin-chart-echarts/src/BigNumber/BigNumberWithTrendline/buildQuery';
import boxPlotBuildQuery from '../../plugins/plugin-chart-echarts/src/BoxPlot/buildQuery';
import bubbleBuildQuery from '../../plugins/plugin-chart-echarts/src/Bubble/buildQuery';
import ganttBuildQuery from '../../plugins/plugin-chart-echarts/src/Gantt/buildQuery';
import gaugeBuildQuery from '../../plugins/plugin-chart-echarts/src/Gauge/buildQuery';
import histogramBuildQuery from '../../plugins/plugin-chart-echarts/src/Histogram/buildQuery';
import mixedTimeseriesBuildQuery from '../../plugins/plugin-chart-echarts/src/MixedTimeseries/buildQuery';
import pieBuildQuery from '../../plugins/plugin-chart-echarts/src/Pie/buildQuery';
import sankeyBuildQuery from '../../plugins/plugin-chart-echarts/src/Sankey/buildQuery';
import sunburstBuildQuery from '../../plugins/plugin-chart-echarts/src/Sunburst/buildQuery';
import timeseriesBuildQuery from '../../plugins/plugin-chart-echarts/src/Timeseries/buildQuery';
import treemapBuildQuery from '../../plugins/plugin-chart-echarts/src/Treemap/buildQuery';
import waterfallBuildQuery from '../../plugins/plugin-chart-echarts/src/Waterfall/buildQuery';
import handlebarsBuildQuery from '../../plugins/plugin-chart-handlebars/src/plugin/buildQuery';
import pivotTableBuildQuery from '../../plugins/plugin-chart-pivot-table/src/plugin/buildQuery';
import tableBuildQuery from '../../plugins/plugin-chart-table/src/buildQuery';
import worldMapBuildQuery from '../../plugins/plugin-chart-world-map/src/buildQuery';

export type ParityCase = {
  name: string;
  formData: Omit<QueryFormData, 'viz_type' | 'datasource'> &
    Partial<Pick<QueryFormData, 'datasource'>>;
};

export type ParityVizEntry = {
  buildQuery: (formData: QueryFormData) => QueryContext;
  cases: ParityCase[];
};

const DATASOURCE = '7__table';

const COUNT = 'count';
const SUM_NUM = {
  expressionType: 'SIMPLE',
  column: { column_name: 'num' },
  aggregate: 'SUM',
  label: 'SUM(num)',
};
const AVG_PRICE_SQL = {
  expressionType: 'SQL',
  sqlExpression: 'AVG(price)',
  label: 'avg_price',
};

const WHERE_COUNTRY = {
  expressionType: 'SIMPLE',
  clause: 'WHERE',
  subject: 'country',
  operator: 'IN',
  comparator: ['US', 'CA'],
};
const TEMPORAL_RANGE_DS = {
  expressionType: 'SIMPLE',
  clause: 'WHERE',
  subject: 'ds',
  operator: 'TEMPORAL_RANGE',
  comparator: 'Last quarter',
};
const WHERE_SQL = {
  expressionType: 'SQL',
  clause: 'WHERE',
  sqlExpression: "region <> 'Antarctica'",
};
const HAVING_SQL = {
  expressionType: 'SQL',
  clause: 'HAVING',
  sqlExpression: 'SUM(num) > 10',
};

const TIMESERIES_BASE = {
  x_axis: 'ds',
  time_grain_sqla: 'P1D',
  metrics: [COUNT],
  groupby: [],
  adhoc_filters: [],
  row_limit: 10000,
  time_range: 'No filter',
};

const timeseriesCases = (extra: ParityCase[] = []): ParityCase[] => [
  { name: 'basic', formData: { ...TIMESERIES_BASE } },
  ...extra,
];

export const PARITY_CASES: Record<string, ParityVizEntry> = {
  table: {
    buildQuery: tableBuildQuery,
    cases: [
      {
        name: 'aggregate',
        formData: {
          query_mode: 'aggregate',
          groupby: ['country', 'region'],
          metrics: [COUNT, SUM_NUM],
          adhoc_filters: [WHERE_COUNTRY],
          row_limit: 1000,
          order_desc: true,
          time_range: 'Last week',
        },
      },
      {
        name: 'aggregate_with_timeseries_limit_metric',
        formData: {
          query_mode: 'aggregate',
          groupby: ['country'],
          metrics: [COUNT],
          timeseries_limit_metric: SUM_NUM,
          order_desc: false,
          adhoc_filters: [WHERE_SQL, HAVING_SQL],
          row_limit: 100,
          time_range: 'No filter',
        },
      },
      {
        name: 'raw',
        formData: {
          query_mode: 'raw',
          all_columns: ['name', 'country', 'num'],
          order_by_cols: ['["num", false]'],
          adhoc_filters: [WHERE_COUNTRY],
          row_limit: 500,
          time_range: 'No filter',
        },
      },
    ],
  },
  'ag-grid-table': {
    buildQuery: agGridTableBuildQuery,
    cases: [
      {
        name: 'aggregate',
        formData: {
          query_mode: 'aggregate',
          groupby: ['country'],
          metrics: [COUNT, AVG_PRICE_SQL],
          adhoc_filters: [WHERE_COUNTRY],
          row_limit: 1000,
          time_range: 'No filter',
        },
      },
      {
        name: 'raw',
        formData: {
          query_mode: 'raw',
          all_columns: ['name', 'num'],
          adhoc_filters: [],
          row_limit: 200,
          time_range: 'No filter',
        },
      },
    ],
  },
  pivot_table_v2: {
    buildQuery: pivotTableBuildQuery,
    cases: [
      {
        name: 'additive',
        formData: {
          groupbyRows: ['country'],
          groupbyColumns: ['gender'],
          metrics: [COUNT, SUM_NUM],
          adhoc_filters: [WHERE_COUNTRY],
          row_limit: 10000,
          order_desc: true,
          aggregateFunction: 'Sum',
          time_range: 'No filter',
        },
      },
      {
        name: 'non_additive_with_totals',
        formData: {
          groupbyRows: ['country'],
          groupbyColumns: ['gender'],
          metrics: [AVG_PRICE_SQL],
          adhoc_filters: [],
          row_limit: 10000,
          order_desc: true,
          rowTotals: true,
          colTotals: true,
          time_range: 'No filter',
        },
      },
    ],
  },
  echarts_timeseries: {
    buildQuery: timeseriesBuildQuery,
    cases: timeseriesCases(),
  },
  echarts_timeseries_line: {
    buildQuery: timeseriesBuildQuery,
    cases: timeseriesCases([
      {
        // The frontend sends no `time_range` here (the range lives in the
        // filter), but the server copies a `time_range` of `No filter` over a
        // TEMPORAL_RANGE filter, so the backend parity test must not treat
        // that as absent.
        name: 'temporal_range_filter',
        formData: {
          ...TIMESERIES_BASE,
          adhoc_filters: [TEMPORAL_RANGE_DS],
          time_range: undefined,
        },
      },
      {
        name: 'groupby_series_limit',
        formData: {
          ...TIMESERIES_BASE,
          metrics: [SUM_NUM],
          groupby: ['country'],
          adhoc_filters: [WHERE_COUNTRY],
          limit: 5,
          timeseries_limit_metric: SUM_NUM,
          order_desc: true,
          time_range: 'Last year',
        },
      },
      {
        name: 'rolling_and_time_compare',
        formData: {
          ...TIMESERIES_BASE,
          rolling_type: 'mean',
          rolling_periods: 7,
          min_periods: 1,
          time_compare: ['1 year ago'],
          comparison_type: 'values',
        },
      },
      {
        name: 'contribution',
        formData: {
          ...TIMESERIES_BASE,
          metrics: [COUNT, SUM_NUM],
          contributionMode: 'row',
        },
      },
      {
        name: 'legacy_granularity_without_x_axis',
        formData: {
          ...TIMESERIES_BASE,
          x_axis: undefined,
          granularity_sqla: 'ds',
          groupby: ['country'],
        },
      },
      {
        name: 'tooltip_metrics',
        formData: {
          ...TIMESERIES_BASE,
          tooltip_metrics: [AVG_PRICE_SQL],
        },
      },
    ]),
  },
  echarts_timeseries_bar: {
    buildQuery: timeseriesBuildQuery,
    cases: timeseriesCases([
      {
        name: 'categorical_x_axis',
        formData: {
          ...TIMESERIES_BASE,
          x_axis: 'country',
          time_grain_sqla: undefined,
          groupby: ['gender'],
          x_axis_sort: 'count',
          x_axis_sort_asc: false,
        },
      },
      {
        // Without groupby, so the `sort` post-processing actually runs.
        name: 'categorical_x_axis_sorted',
        formData: {
          ...TIMESERIES_BASE,
          x_axis: 'country',
          time_grain_sqla: undefined,
          groupby: [],
          x_axis_sort: 'count',
          x_axis_sort_asc: false,
        },
      },
    ]),
  },
  echarts_timeseries_scatter: {
    buildQuery: timeseriesBuildQuery,
    cases: timeseriesCases(),
  },
  echarts_timeseries_smooth: {
    buildQuery: timeseriesBuildQuery,
    cases: timeseriesCases(),
  },
  echarts_timeseries_step: {
    buildQuery: timeseriesBuildQuery,
    cases: timeseriesCases(),
  },
  echarts_area: {
    buildQuery: timeseriesBuildQuery,
    cases: timeseriesCases([
      {
        name: 'groupby',
        formData: { ...TIMESERIES_BASE, groupby: ['country'] },
      },
    ]),
  },
  mixed_timeseries: {
    buildQuery: mixedTimeseriesBuildQuery,
    cases: [
      {
        name: 'two_queries',
        formData: {
          x_axis: 'ds',
          time_grain_sqla: 'P1W',
          metrics: [COUNT],
          groupby: ['country'],
          adhoc_filters: [WHERE_COUNTRY],
          metrics_b: [SUM_NUM],
          groupby_b: [],
          adhoc_filters_b: [],
          row_limit: 10000,
          row_limit_b: 5000,
          time_range: 'No filter',
        },
      },
    ],
  },
  big_number: {
    buildQuery: bigNumberBuildQuery,
    cases: [
      {
        name: 'trendline',
        formData: {
          x_axis: 'ds',
          time_grain_sqla: 'P1D',
          metric: COUNT,
          adhoc_filters: [WHERE_COUNTRY],
          time_range: 'Last month',
        },
      },
      {
        name: 'rolling',
        formData: {
          x_axis: 'ds',
          time_grain_sqla: 'P1W',
          metric: SUM_NUM,
          rolling_type: 'sum',
          rolling_periods: 4,
          adhoc_filters: [],
          time_range: 'No filter',
        },
      },
    ],
  },
  big_number_total: {
    buildQuery: bigNumberTotalBuildQuery,
    cases: [
      {
        name: 'basic',
        formData: {
          metric: SUM_NUM,
          adhoc_filters: [WHERE_COUNTRY, WHERE_SQL],
          time_range: 'No filter',
        },
      },
    ],
  },
  pie: {
    buildQuery: pieBuildQuery,
    cases: [
      {
        name: 'sorted',
        formData: {
          groupby: ['country'],
          metric: COUNT,
          sort_by_metric: true,
          adhoc_filters: [WHERE_COUNTRY],
          row_limit: 100,
          time_range: 'No filter',
        },
      },
    ],
  },
  gauge_chart: {
    buildQuery: gaugeBuildQuery,
    cases: [
      {
        name: 'basic',
        formData: {
          groupby: [],
          metric: SUM_NUM,
          adhoc_filters: [],
          row_limit: 10,
          time_range: 'No filter',
        },
      },
      {
        name: 'min_max_metrics',
        formData: {
          groupby: ['country'],
          metric: SUM_NUM,
          min_metric: COUNT,
          max_metric: AVG_PRICE_SQL,
          sort_by_metric: true,
          adhoc_filters: [],
          row_limit: 10,
          time_range: 'No filter',
        },
      },
    ],
  },
  treemap_v2: {
    buildQuery: treemapBuildQuery,
    cases: [
      {
        name: 'sorted',
        formData: {
          groupby: ['country', 'region'],
          metric: COUNT,
          sort_by_metric: true,
          adhoc_filters: [WHERE_COUNTRY],
          row_limit: 1000,
          time_range: 'No filter',
        },
      },
    ],
  },
  sankey_v2: {
    buildQuery: sankeyBuildQuery,
    cases: [
      {
        name: 'sorted',
        formData: {
          source: 'country',
          target: 'region',
          metric: SUM_NUM,
          sort_by_metric: true,
          adhoc_filters: [WHERE_COUNTRY],
          row_limit: 1000,
          time_range: 'No filter',
        },
      },
      {
        name: 'unbounded',
        formData: {
          source: 'country',
          target: 'region',
          metric: COUNT,
          adhoc_filters: [],
          row_limit: 0,
          time_range: 'No filter',
        },
      },
    ],
  },
  sunburst_v2: {
    buildQuery: sunburstBuildQuery,
    cases: [
      {
        name: 'sorted',
        formData: {
          columns: ['country', 'region'],
          metric: SUM_NUM,
          sort_by_metric: true,
          adhoc_filters: [WHERE_COUNTRY],
          row_limit: 1000,
          time_range: 'No filter',
        },
      },
    ],
  },
  bubble_v2: {
    buildQuery: bubbleBuildQuery,
    cases: [
      {
        name: 'basic',
        formData: {
          entity: 'country',
          series: 'region',
          x: SUM_NUM,
          y: COUNT,
          size: AVG_PRICE_SQL,
          adhoc_filters: [],
          row_limit: 100,
          time_range: 'No filter',
        },
      },
      {
        name: 'ordered',
        formData: {
          entity: 'country',
          x: SUM_NUM,
          y: COUNT,
          size: COUNT,
          orderby: [SUM_NUM],
          order_desc: true,
          adhoc_filters: [],
          row_limit: 100,
          time_range: 'No filter',
        },
      },
    ],
  },
  box_plot: {
    buildQuery: boxPlotBuildQuery,
    cases: [
      {
        name: 'basic',
        formData: {
          columns: ['region'],
          groupby: ['country'],
          metrics: [SUM_NUM],
          whiskerOptions: 'Tukey',
          adhoc_filters: [],
          time_range: 'No filter',
        },
      },
      {
        // A semantic view marks the grained column as a dimension reference.
        name: 'semantic_view_time_grain',
        formData: {
          datasource: '7__semantic_view',
          columns: ['ds'],
          groupby: ['country'],
          metrics: [SUM_NUM],
          whiskerOptions: 'Tukey',
          time_grain_sqla: 'P1M',
          temporal_columns_lookup: { ds: true },
          adhoc_filters: [],
          time_range: 'No filter',
        },
      },
    ],
  },
  histogram_v2: {
    buildQuery: histogramBuildQuery,
    cases: [
      {
        name: 'basic',
        formData: {
          column: 'num',
          groupby: ['country'],
          bins: 10,
          normalize: false,
          cumulative: false,
          adhoc_filters: [WHERE_COUNTRY],
          row_limit: 10000,
          time_range: 'No filter',
        },
      },
    ],
  },
  waterfall: {
    buildQuery: waterfallBuildQuery,
    cases: [
      {
        name: 'basic',
        formData: {
          x_axis: 'ds',
          time_grain_sqla: 'P1M',
          groupby: [],
          metric: SUM_NUM,
          adhoc_filters: [],
          row_limit: 10000,
          time_range: 'No filter',
        },
      },
      {
        name: 'sorted_by_metric',
        formData: {
          x_axis: 'stage',
          groupby: ['country'],
          metric: SUM_NUM,
          x_axis_sort: 'SUM(num)',
          x_axis_sort_asc: false,
          adhoc_filters: [],
          row_limit: 10000,
          time_range: 'No filter',
        },
      },
    ],
  },
  gantt_chart: {
    buildQuery: ganttBuildQuery,
    cases: [
      {
        name: 'basic',
        formData: {
          start_time: 'start_ts',
          end_time: 'end_ts',
          y_axis: 'task',
          series: ['team'],
          tooltip_columns: ['owner'],
          tooltip_metrics: [COUNT],
          order_by_cols: ['["start_ts", true]'],
          adhoc_filters: [],
          row_limit: 10000,
          time_range: 'No filter',
        },
      },
    ],
  },
  handlebars: {
    buildQuery: handlebarsBuildQuery,
    cases: [
      {
        name: 'aggregate',
        formData: {
          query_mode: 'aggregate',
          groupby: ['country'],
          metrics: [COUNT],
          orderby: [['count', false]],
          adhoc_filters: [WHERE_COUNTRY],
          row_limit: 100,
          time_range: 'No filter',
        },
      },
    ],
  },
  world_map: {
    buildQuery: worldMapBuildQuery,
    cases: [
      {
        name: 'with_secondary_metric',
        formData: {
          entity: 'country_code',
          metric: SUM_NUM,
          secondary_metric: COUNT,
          sort_by_metric: true,
          adhoc_filters: [],
          row_limit: 10000,
          time_range: 'No filter',
        },
      },
    ],
  },
  country_map: {
    buildQuery: countryMapBuildQuery,
    cases: [
      {
        name: 'basic',
        formData: {
          entity: 'iso_code',
          metric: COUNT,
          adhoc_filters: [WHERE_COUNTRY],
          time_range: 'No filter',
        },
      },
    ],
  },
};

export const buildCaseFormData = (
  vizType: string,
  parityCase: ParityCase,
): QueryFormData =>
  ({
    datasource: DATASOURCE,
    viz_type: vizType,
    ...parityCase.formData,
  }) as QueryFormData;
