/* eslint-disable camelcase */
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
  ColumnMeta,
  ColumnOption,
  ControlConfig,
  ControlPanelConfig,
  ControlPanelsContainerProps,
  ControlPanelState,
  ControlState,
  ControlStateMapping,
  D3_TIME_FORMAT_OPTIONS,
  Dataset,
  DEFAULT_MAX_ROW,
  DEFAULT_MAX_ROW_TABLE_SERVER,
  defineSavedMetrics,
  formatSelectOptions,
  getStandardizedControls,
  QueryModeLabel,
  sections,
  sharedControls,
  shouldSkipMetricColumn,
  isRegularMetric,
  isPercentMetric,
  isServerPaginationUnsupported,
  hasMatchingDatasourceMetadata,
  isTimeComparison,
  ConditionalFormattingConfig,
  ObjectFormattingEnum,
  ColorSchemeEnum,
  getHeaderGroupsControlProps,
  getTimeComparisonColumnKeys,
  getKnownColumnConfigKeys,
  semanticViewOrderByChoices,
} from '@superset-ui/chart-controls';
import { t } from '@apache-superset/core/translation';
import {
  ComparisonType,
  DatasourceType,
  ensureIsArray,
  isAdhocColumn,
  isPhysicalColumn,
  validateInteger,
  QueryFormColumn,
  QueryFormData,
  QueryMode,
  QueryObject,
  SMART_DATE_ID,
  validateMaxValue,
  validateServerPagination,
  VizType,
  withLabel,
  FeatureFlag,
  isFeatureEnabled,
} from '@superset-ui/core';
import { GenericDataType } from '@apache-superset/core/common';
import { isEmpty, last } from 'lodash-es';
import { PAGE_SIZE_OPTIONS, SERVER_PAGE_SIZE_OPTIONS } from './consts';
import { TREE_QUERY_MODE } from './queryMode';
import {
  treeLevelsSection,
  treeModeOnInit,
  treeServerPageLength,
} from './TreeTable/controlPanel';

/**
 * Generate comparison column names for a given column.
 */
const generateComparisonColumns = (colname: string) =>
  getTimeComparisonColumnKeys(colname);

/**
 * Generate column types for the comparison columns.
 */
const generateComparisonColumnTypes = (count: number) =>
  Array(count).fill(GenericDataType.Numeric);

function getQueryMode(
  controls: ControlStateMapping,
): QueryMode | typeof TREE_QUERY_MODE {
  const mode = controls?.query_mode?.value;
  if (mode === TREE_QUERY_MODE) return TREE_QUERY_MODE;
  if (mode === QueryMode.Aggregate || mode === QueryMode.Raw) {
    return mode as QueryMode;
  }
  const rawColumns = controls?.all_columns?.value as
    | QueryFormColumn[]
    | undefined;
  const hasRawColumns = rawColumns && rawColumns.length > 0;
  return hasRawColumns ? QueryMode.Raw : QueryMode.Aggregate;
}

const processComparisonColumns = (columns: any[], suffix: string) =>
  columns.flatMap(col => {
    if (!col.label.includes(suffix)) {
      return [
        {
          label: `${t('Main')} ${col.label}`,
          value: `${t('Main')} ${col.value}`,
        },
        {
          label: `# ${col.label}`,
          value: `# ${col.value}`,
        },
        {
          label: `△ ${col.label}`,
          value: `△ ${col.value}`,
        },
        {
          label: `% ${col.label}`,
          value: `% ${col.value}`,
        },
      ];
    }
    return [];
  });

/**
 * Visibility check
 */
function isQueryMode(mode: QueryMode | typeof TREE_QUERY_MODE) {
  return ({ controls }: Pick<ControlPanelsContainerProps, 'controls'>) =>
    getQueryMode(controls) === mode;
}

const isAggMode = isQueryMode(QueryMode.Aggregate);
const isRawMode = isQueryMode(QueryMode.Raw);
const isTreeMode = isQueryMode(TREE_QUERY_MODE);
const isNotTreeMode = (state: Pick<ControlPanelsContainerProps, 'controls'>) =>
  !isTreeMode(state);

const validateAggControlValues = (
  controls: ControlStateMapping,
  values: any[],
) => {
  const areControlsEmpty = values.every(val => ensureIsArray(val).length === 0);
  return areControlsEmpty && isAggMode({ controls })
    ? [t('Group By, Metrics or Percentage Metrics must have a value')]
    : [];
};

const queryMode: ControlConfig<'RadioButtonControl'> = {
  type: 'RadioButtonControl',
  label: t('Query mode'),
  default: null,
  options: [
    [QueryMode.Aggregate, QueryModeLabel[QueryMode.Aggregate]],
    [QueryMode.Raw, QueryModeLabel[QueryMode.Raw]],
  ],
  mapStateToProps: ({ controls }) => ({
    value: getQueryMode(controls),
    options: [
      [QueryMode.Aggregate, QueryModeLabel[QueryMode.Aggregate]],
      [QueryMode.Raw, QueryModeLabel[QueryMode.Raw]],
      ...(isFeatureEnabled(FeatureFlag.TableV2TreeModeEnabled) ||
      isTreeMode({ controls })
        ? [[TREE_QUERY_MODE, t('Tree')]]
        : []),
    ],
  }),
  rerender: [
    'all_columns',
    'groupby',
    'metrics',
    'percent_metrics',
    'levels',
    'tree_server_page_length',
    'row_limit',
  ],
};

const allColumnsControl: typeof sharedControls.groupby = {
  ...sharedControls.groupby,
  label: t('Columns'),
  description: t('Columns to display'),
  multi: true,
  freeForm: true,
  allowAll: true,
  commaChoosesOption: false,
  optionRenderer: c => <ColumnOption showType column={c as ColumnMeta} />,
  valueRenderer: c => <ColumnOption column={c as ColumnMeta} />,
  valueKey: 'column_name',
  mapStateToProps: ({ datasource, controls }, controlState) => ({
    options: datasource?.columns || [],
    queryMode: getQueryMode(controls),
    externalValidationErrors:
      isRawMode({ controls }) && ensureIsArray(controlState?.value).length === 0
        ? [t('must have a value')]
        : [],
  }),
  visibility: isRawMode,
  resetOnHide: false,
  rerender: ['order_by_cols'],
};

/**
 * "Row limit" percentages on a server-paginated chart are shares of every row
 * within the row limit. The backend refuses the combinations it can't compute;
 * Explore can only see time comparison, so the other cases (some data sources
 * and databases) get a general note.
 */
function getPercentMetricsWarning(
  controls: ControlStateMapping,
  formData: QueryFormData,
): string | undefined {
  if (
    !controls?.server_pagination?.value ||
    (controls.percent_metric_calculation?.value || 'row_limit') !==
      'row_limit' ||
    ensureIsArray(controls.percent_metrics?.value).length === 0
  ) {
    return undefined;
  }
  // As buildQuery decides: only regular metrics are compared, so without any
  // the request carries no time offsets and the backend does not refuse it.
  if (
    isTimeComparison(
      {
        // form_data only satisfies the type; the controls below decide.
        ...formData,
        comparison_type: controls.comparison_type?.value as
          | ComparisonType
          | undefined,
        time_compare: controls.time_compare?.value as
          | QueryFormData['time_compare']
          | undefined,
      },
      { metrics: ensureIsArray(controls.metrics?.value) } as QueryObject,
    )
  ) {
    return t(
      'With server pagination, "Row limit" percentages can\'t be combined with time comparison, so this chart will show an error. Turn off time comparison or server pagination, or calculate percentages over all records.',
    );
  }
  return t(
    "With server pagination, percentages are calculated over all rows within the row limit, not just the current page. Some data sources and databases can't compute this, and the chart will then show an error.",
  );
}

const percentMetricsControl: typeof sharedControls.metrics = {
  ...sharedControls.metrics,
  label: t('Percentage metrics'),
  description: t(
    'Select one or many metrics to display, that will be displayed in the percentages of total. ' +
      'Percentage metrics will be calculated only from data within the row limit. ' +
      'You can use an aggregation function on a column or write custom SQL to create a percentage metric.',
  ),
  visibility: isAggMode,
  resetOnHide: false,
  // The warning reads other controls, so recompute at render from the current
  // controls rather than track each one as a dependency.
  shouldMapStateToProps: () => true,
  mapStateToProps: ({ datasource, controls, form_data }, controlState) => ({
    columns: datasource?.columns || [],
    savedMetrics: defineSavedMetrics(datasource),
    datasource,
    datasourceType: datasource?.type,
    queryMode: getQueryMode(controls),
    externalValidationErrors: validateAggControlValues(controls, [
      controls.groupby?.value,
      controls.metrics?.value,
      controlState?.value,
    ]),
    warning: getPercentMetricsWarning(controls, form_data),
  }),
  rerender: ['groupby', 'metrics'],
  default: [],
  validators: [],
};

const percentMetricCalculationControl: ControlConfig<'SelectControl'> = {
  type: 'SelectControl',
  label: t('Percentage metric calculation'),
  description: t(
    'Row Limit: percentages are calculated based on the subset of data retrieved, respecting the row limit. ' +
      'All Records: Percentages are calculated based on the total dataset, ignoring the row limit.',
  ),
  default: 'row_limit',
  clearable: false,
  choices: [
    ['row_limit', t('Row limit')],
    ['all_records', t('All records')],
  ],
  visibility: isAggMode,
  renderTrigger: false,
};

/*
Options for row limit control
*/

export const ROW_LIMIT_OPTIONS_TABLE = [
  10, 50, 100, 250, 500, 1000, 5000, 10000, 50000, 100000, 150000, 200000,
  250000, 300000, 350000, 400000, 450000, 500000,
];

const config: ControlPanelConfig = {
  onInit: treeModeOnInit,
  controlPanelSections: [
    {
      label: t('Query'),
      expanded: true,
      controlSetRows: [
        [
          {
            name: 'query_mode',
            config: queryMode,
          },
        ],
        [
          {
            name: 'groupby',
            override: {
              visibility: isAggMode,
              resetOnHide: false,
              mapStateToProps: (
                state: ControlPanelState,
                controlState: ControlState,
              ) => {
                const { controls } = state;
                const originalMapStateToProps =
                  sharedControls?.groupby?.mapStateToProps;
                const newState =
                  originalMapStateToProps?.(state, controlState) ?? {};
                newState.externalValidationErrors = validateAggControlValues(
                  controls,
                  [
                    controls.metrics?.value,
                    controls.percent_metrics?.value,
                    controlState.value,
                  ],
                );

                return newState;
              },
              rerender: ['metrics', 'percent_metrics'],
            },
          },
        ],
        [
          {
            name: 'time_grain_sqla',
            config: {
              ...sharedControls.time_grain_sqla,
              visibility: ({ controls }) => {
                // Time grain only applies to the aggregate query, so the
                // control must follow the query mode like its siblings do.
                if (!isAggMode({ controls })) {
                  return false;
                }

                const dttmLookup = Object.fromEntries(
                  ensureIsArray(controls?.groupby?.options).map(option => [
                    (option.column_name || '').toLowerCase(),
                    option.is_dttm,
                  ]),
                );

                return ensureIsArray(controls?.groupby.value)
                  .map(selection => {
                    if (isAdhocColumn(selection)) {
                      return true;
                    }
                    if (isPhysicalColumn(selection)) {
                      return !!dttmLookup[(selection || '').toLowerCase()];
                    }
                    return false;
                  })
                  .some(Boolean);
              },
            },
          },
          {
            name: 'temporal_columns_lookup',
            config: {
              ...sharedControls.temporal_columns_lookup,
              // A missing entry is unknown, not evidence of a non-temporal
              // column when classifying a dormant semantic grain.
              initialValue: (
                control: ControlState,
                state: ControlPanelState | null,
              ) =>
                Object.fromEntries(
                  (state?.datasource?.columns ?? [])
                    .filter(column => typeof column.is_dttm === 'boolean')
                    .map(column => [
                      column.column_name ?? column.name,
                      column.is_dttm,
                    ]),
                ),
            },
          },
        ],
        [
          {
            name: 'metrics',
            override: {
              validators: [],
              visibility: isAggMode,
              resetOnHide: false,
              mapStateToProps: (
                { controls, datasource, form_data }: ControlPanelState,
                controlState: ControlState,
              ) => ({
                columns: datasource?.columns || [],
                savedMetrics: defineSavedMetrics(datasource),
                // current active adhoc metrics
                selectedMetrics:
                  form_data.metrics ||
                  (form_data.metric ? [form_data.metric] : []),
                datasource,
                externalValidationErrors: validateAggControlValues(controls, [
                  controls.groupby?.value,
                  controls.percent_metrics?.value,
                  controlState.value,
                ]),
              }),
              rerender: ['groupby', 'percent_metrics'],
            },
          },
          {
            name: 'all_columns',
            config: allColumnsControl,
          },
        ],
        [
          {
            name: 'percent_metrics',
            config: percentMetricsControl,
          },
        ],
        ['adhoc_filters'],
        [
          {
            name: 'timeseries_limit_metric',
            override: {
              visibility: isAggMode,
              resetOnHide: false,
            },
          },
          {
            name: 'order_by_cols',
            config: {
              type: 'SelectControl',
              label: t('Ordering'),
              description: t('Order results by selected columns'),
              multi: true,
              default: [],
              mapStateToProps: ({ datasource, controls }) => {
                if (datasource?.type === DatasourceType.SemanticView) {
                  // A viz switch first builds these controls against the
                  // previous chart's controls, whose Columns are missing or
                  // differ. Leave the choices unset there so the saved
                  // Ordering is checked only against this chart's Columns.
                  if (
                    !controls?.all_columns ||
                    (controls.viz_type &&
                      controls.viz_type.value !== VizType.TableAgGrid)
                  ) {
                    return {};
                  }
                  return {
                    choices: semanticViewOrderByChoices(
                      controls?.all_columns?.value,
                    ),
                  };
                }
                return {
                  choices: datasource?.hasOwnProperty('order_by_choices')
                    ? (datasource as Dataset)?.order_by_choices
                    : datasource?.columns || [],
                };
              },
              // Recompute the choices at render: restoring this chart from
              // browser history builds its controls in one pass, against the
              // previous chart's controls.
              shouldMapStateToProps: () => true,
              visibility: isRawMode,
              resetOnHide: false,
            },
          },
        ],
        [
          {
            name: 'order_desc',
            config: {
              type: 'CheckboxControl',
              label: t('Sort descending'),
              default: true,
              description: t(
                'If enabled, this control sorts the results/values descending, otherwise it sorts the results ascending.',
              ),
              visibility: ({ controls }: ControlPanelsContainerProps) => {
                const hasSortMetric = Boolean(
                  controls?.timeseries_limit_metric?.value,
                );
                return hasSortMetric && isAggMode({ controls });
              },
              resetOnHide: false,
            },
          },
        ],
        [
          {
            name: 'server_pagination',
            config: {
              type: 'CheckboxControl',
              label: t('Server pagination'),
              visibility: isNotTreeMode,
              resetOnHide: false,
              description: t(
                'Enable server side pagination of results (experimental feature)',
              ),
              default: false,
              shouldMapStateToProps: () => true,
              mapStateToProps: state => ({
                disabled: isServerPaginationUnsupported(state),
                disabledReason: hasMatchingDatasourceMetadata(state)
                  ? t('This semantic view does not support server pagination.')
                  : undefined,
                resetLabel: hasMatchingDatasourceMetadata(state)
                  ? t('Turn off server pagination')
                  : undefined,
              }),
            },
          },
        ],
        [
          {
            name: 'server_page_length',
            config: {
              type: 'SelectControl',
              freeForm: true,
              label: t('Server Page Length'),
              default: 10,
              choices: SERVER_PAGE_SIZE_OPTIONS,
              shouldMapStateToProps: () => true,
              mapStateToProps: state => ({
                disabled: isServerPaginationUnsupported(state),
                resetOnHide: !state.controls?.server_pagination?.value,
              }),
              description: t('Rows per page, 0 means no pagination'),
              visibility: ({ controls }: ControlPanelsContainerProps) =>
                isNotTreeMode({ controls }) &&
                Boolean(controls?.server_pagination?.value),
              validators: [withLabel(validateInteger, t('Server Page Length'))],
            },
          },
        ],
        [
          {
            name: 'tree_server_page_length',
            config: treeServerPageLength,
          },
        ],
        [
          {
            name: 'row_limit',
            config: {
              type: 'SelectControl',
              freeForm: true,
              label: t('Row limit'),
              clearable: false,
              shouldMapStateToProps: () => true,
              mapStateToProps: state => ({
                paginationUnsupported:
                  isTreeMode(state) || isServerPaginationUnsupported(state),
                choices: formatSelectOptions(
                  ROW_LIMIT_OPTIONS_TABLE.filter(
                    value =>
                      (!isTreeMode(state) &&
                        !isServerPaginationUnsupported(state)) ||
                      value <=
                        (state?.common?.conf?.SQL_MAX_ROW || DEFAULT_MAX_ROW),
                  ),
                ),
                maxValue: state?.common?.conf?.TABLE_VIZ_MAX_ROW_SERVER,
                server_pagination:
                  !isTreeMode(state) && state?.form_data?.server_pagination,
                maxValueWithoutServerPagination:
                  state?.common?.conf?.SQL_MAX_ROW,
              }),
              validators: [
                withLabel(validateInteger, t('Row limit')),
                (v, state) =>
                  validateMaxValue(
                    v,
                    state?.maxValue || DEFAULT_MAX_ROW_TABLE_SERVER,
                  ),
                (v, state) =>
                  state?.paginationUnsupported && !state?.server_pagination
                    ? validateMaxValue(
                        v,
                        state?.maxValueWithoutServerPagination ||
                          DEFAULT_MAX_ROW,
                      ) &&
                      t(
                        'Lower the row limit to SQL_MAX_ROW (%s) or less.',
                        state?.maxValueWithoutServerPagination ||
                          DEFAULT_MAX_ROW,
                      )
                    : validateServerPagination(
                        v,
                        state?.server_pagination,
                        state?.maxValueWithoutServerPagination ||
                          DEFAULT_MAX_ROW,
                        state?.maxValue || DEFAULT_MAX_ROW_TABLE_SERVER,
                      ),
              ],
              // Re run the validations when this control value
              validationDependencies: ['server_pagination'],
              default: 10000,
              choices: formatSelectOptions(ROW_LIMIT_OPTIONS_TABLE),
              description: t(
                'Limits the number of the rows that are computed in the query that is the source of the data used for this chart.',
              ),
            },
            override: {
              default: 1000,
            },
          },
        ],
        [
          {
            name: 'percent_metric_calculation',
            config: percentMetricCalculationControl,
          },
        ],
      ],
    },
    {
      ...treeLevelsSection,
      visibility: isTreeMode,
    },
    {
      label: t('Options'),
      visibility: isNotTreeMode,
      expanded: true,
      controlSetRows: [
        [
          {
            name: 'table_timestamp_format',
            config: {
              type: 'SelectControl',
              freeForm: true,
              label: t('Timestamp format'),
              default: SMART_DATE_ID,
              renderTrigger: true,
              clearable: false,
              choices: D3_TIME_FORMAT_OPTIONS,
              description: t('D3 time format for datetime columns'),
            },
          },
        ],
        [
          {
            name: 'page_length',
            config: {
              type: 'SelectControl',
              freeForm: true,
              renderTrigger: true,
              label: t('Page length'),
              default: null,
              choices: PAGE_SIZE_OPTIONS,
              description: t('Rows per page, 0 means no pagination'),
              visibility: ({ controls }: ControlPanelsContainerProps) =>
                !controls?.server_pagination?.value,
            },
          },
          null,
        ],
        [
          {
            name: 'include_search',
            config: {
              type: 'CheckboxControl',
              label: t('Search box'),
              renderTrigger: true,
              default: false,
              description: t('Whether to include a client-side search box'),
            },
          },
        ],
        [
          {
            name: 'allow_rearrange_columns',
            config: {
              type: 'CheckboxControl',
              label: t('Allow columns to be rearranged'),
              renderTrigger: true,
              default: false,
              description: t(
                "Allow end user to drag-and-drop column headers to rearrange them. Note their changes won't persist for the next time they open the chart.",
              ),
              visibility: ({ controls }: ControlPanelsContainerProps) =>
                isEmpty(controls?.time_compare?.value),
            },
          },
        ],
        [
          {
            name: 'allow_render_html',
            config: {
              type: 'CheckboxControl',
              label: t('Render columns in HTML format'),
              renderTrigger: true,
              default: true,
              description: t(
                'Renders table cells as HTML when applicable. For example, HTML <a> tags will be rendered as hyperlinks.',
              ),
            },
          },
        ],
        [
          {
            name: 'json_in_cell',
            config: {
              type: 'CheckboxControl',
              label: t('JSON in cell'),
              renderTrigger: true,
              default: false,
              description: t(
                'Add an arrow on the left of collapsed JSON. A click on the arrow expands the value in the row. The icon on the right opens it in a dialog.',
              ),
            },
          },
        ],
      ],
    },
    {
      label: t('Multi-level header'),
      visibility: isNotTreeMode,
      expanded: true,
      controlSetRows: [
        [
          {
            name: 'header_groups',
            config: {
              type: 'HeaderGroupsControl',
              label: t('Column groups'),
              default: [],
              renderTrigger: true,
              shouldMapStateToProps() {
                return true;
              },
              mapStateToProps(explore, _, chart) {
                return getHeaderGroupsControlProps(explore, chart);
              },
            },
          },
        ],
      ],
    },
    {
      label: t('Visual formatting'),
      visibility: isNotTreeMode,
      expanded: true,
      controlSetRows: [
        [
          {
            name: 'show_totals',
            config: {
              type: 'CheckboxControl',
              label: t('Show summary'),
              default: false,
              renderTrigger: true,
              description: t(
                'Show a summary row of total aggregations: the selected metrics in aggregate mode, or an aggregation of numeric columns in raw records mode. Note that row limit does not apply to the result.',
              ),
            },
          },
        ],
        [
          {
            name: 'totals_aggregate',
            config: {
              type: 'SelectControl',
              label: t('Summary aggregation'),
              renderTrigger: true,
              description: t(
                'Aggregation used for the summary row. By default each metric ' +
                  'keeps its own aggregation; Sum and Average override it for ' +
                  'the summary row only. The override applies to simple ' +
                  'metrics (a metric built from custom SQL always keeps its ' +
                  'own aggregation). Overriding a count or a distinct count ' +
                  'sums the counted column instead, which fails outright on a ' +
                  'non-numeric column.',
              ),
              default: 'ORIGINAL',
              clearable: false,
              choices: [
                ['ORIGINAL', t("Each metric's own")],
                ['SUM', t('Sum')],
                ['AVG', t('Average')],
              ],
              visibility: ({ controls }) =>
                Boolean(controls?.show_totals?.value),
              resetOnHide: false,
            },
          },
        ],
        [
          {
            name: 'show_numbered_column',
            config: {
              type: 'CheckboxControl',
              label: t('Add numbered column'),
              renderTrigger: true,
              default: false,
              description: t('Whether to display the numbered column'),
            },
          },
        ],
        [
          {
            name: 'zebra_striping',
            config: {
              type: 'CheckboxControl',
              label: t('Zebra striping'),
              renderTrigger: true,
              default: false,
              description: t(
                'Alternate the row background color to make rows easier to scan.',
              ),
            },
          },
        ],
        [
          {
            name: 'column_config',
            config: {
              type: 'ColumnConfigControl',
              // cell links are only rendered by the Table chart
              excludedConfigKeys: ['urlTemplate'],
              label: t('Customize columns'),
              description: t('Further customize how to display each column'),
              width: 400,
              height: 320,
              renderTrigger: true,
              shouldMapStateToProps() {
                return true;
              },
              mapStateToProps(explore, _, chart) {
                const timeComparisonValue =
                  explore?.controls?.time_compare?.value;
                const { colnames: _colnames, coltypes: _coltypes } =
                  chart?.queriesResponse?.[0] ?? {};
                let colnames: string[] = _colnames || [];
                let coltypes: GenericDataType[] = _coltypes || [];
                const childColumnMap: Record<string, boolean> = {};
                const timeComparisonColumnMap: Record<string, boolean> = {};

                if (!isEmpty(timeComparisonValue)) {
                  /**
                   * Replace numeric columns with sets of comparison columns.
                   */
                  const updatedColnames: string[] = [];
                  const updatedColtypes: GenericDataType[] = [];

                  colnames
                    .map(
                      (colname, index) => [colname, index] as [string, number],
                    )
                    .filter(
                      ([colname]) =>
                        last(colname.split('__')) !== timeComparisonValue,
                    )
                    .forEach(([colname, originalIndex]) => {
                      if (
                        shouldSkipMetricColumn({
                          colname,
                          colnames,
                          formData: explore.form_data,
                        })
                      ) {
                        return;
                      }

                      const isMetric = isRegularMetric(
                        colname,
                        explore.form_data,
                      );
                      const isPercentMetricValue = isPercentMetric(
                        colname,
                        explore.form_data,
                      );

                      if (isMetric || isPercentMetricValue) {
                        const comparisonColumns =
                          generateComparisonColumns(colname);
                        comparisonColumns.forEach((name, idx) => {
                          updatedColnames.push(name);
                          updatedColtypes.push(
                            ...generateComparisonColumnTypes(4),
                          );
                          timeComparisonColumnMap[name] = true;
                          if (idx === 0 && name.startsWith('Main ')) {
                            childColumnMap[name] = false;
                          } else {
                            childColumnMap[name] = true;
                          }
                        });
                      } else {
                        updatedColnames.push(colname);
                        // Look up by the column's original position in
                        // colnames/coltypes, not its position after the
                        // filter above — those diverge whenever any
                        // earlier column is a comparison-suffixed one that
                        // got filtered out.
                        updatedColtypes.push(coltypes[originalIndex]);
                        childColumnMap[colname] = false;
                        timeComparisonColumnMap[colname] = false;
                      }
                    });

                  colnames = updatedColnames;
                  coltypes = updatedColtypes;
                }
                return {
                  columnsPropsObject: {
                    colnames,
                    coltypes,
                    childColumnMap,
                    timeComparisonColumnMap,
                    knownKeys: getKnownColumnConfigKeys(
                      _colnames || [],
                      explore.datasource,
                    ),
                  },
                };
              },
            },
          },
        ],
        [
          {
            name: 'show_cell_bars',
            config: {
              type: 'CheckboxControl',
              label: t('Show cell bars for all columns'),
              renderTrigger: true,
              default: true,
              description: t(
                'Whether to display a bar chart background in table columns',
              ),
            },
          },
        ],
        [
          {
            name: 'align_pn',
            config: {
              type: 'CheckboxControl',
              label: t('Align +/- for all columns'),
              renderTrigger: true,
              default: false,
              description: t(
                'Whether to align background charts with both positive and negative values at 0',
              ),
            },
          },
        ],
        [
          {
            name: 'color_pn',
            config: {
              type: 'CheckboxControl',
              label: t('Add colors to cell bars for +/- for all columns'),
              renderTrigger: true,
              default: true,
              description: t(
                'Whether to colorize numeric values by whether they are positive or negative',
              ),
            },
          },
        ],
        [
          {
            name: 'comparison_color_enabled',
            config: {
              type: 'CheckboxControl',
              label: t('Basic conditional formatting'),
              renderTrigger: true,
              visibility: ({ controls }) =>
                !isEmpty(controls?.time_compare?.value),
              default: false,
              description: t(
                'This will be applied to the whole table. Arrows (↑ and ↓) will be added to ' +
                  'main columns for increase and decrease. Basic conditional formatting can be ' +
                  'overwritten by conditional formatting below.',
              ),
            },
          },
        ],
        [
          {
            name: 'comparison_color_scheme',
            config: {
              type: 'SelectControl',
              label: t('color type'),
              default: ColorSchemeEnum.Green,
              renderTrigger: true,
              choices: [
                [ColorSchemeEnum.Green, 'Green for increase, red for decrease'],
                [ColorSchemeEnum.Red, 'Red for increase, green for decrease'],
              ],
              visibility: ({ controls }) =>
                !isEmpty(controls?.time_compare?.value) &&
                Boolean(controls?.comparison_color_enabled?.value),
              description: t(
                'Adds color to the chart symbols based on the positive or ' +
                  'negative change from the comparison value.',
              ),
            },
          },
        ],
        [
          {
            name: 'conditional_formatting',
            config: {
              type: 'ConditionalFormattingControl',
              renderTrigger: true,
              label: t('Custom conditional formatting'),
              description: t('Apply conditional color formatting to columns'),
              shouldMapStateToProps() {
                return true;
              },
              mapStateToProps(explore, _, chart) {
                const verboseMap = explore?.datasource?.hasOwnProperty(
                  'verbose_map',
                )
                  ? (explore?.datasource as Dataset)?.verbose_map
                  : (explore?.datasource?.columns ?? {});
                const timeCompareValue = explore?.controls?.time_compare?.value;
                const hasTimeComparison = !isEmpty(timeCompareValue);

                const extraColorChoices = hasTimeComparison
                  ? [
                      {
                        label: t('Trend colors'),
                        colors: [ColorSchemeEnum.Green, ColorSchemeEnum.Red],
                      },
                    ]
                  : [];

                const chartStatus = chart?.chartStatus;
                // Normalize legacy `toAllRow`/`toTextColor` flags saved before
                // `columnFormatting`/`objectFormatting` existed, so "entire row"
                // formatters set under the old schema keep working.
                const value = _?.value ?? [];
                if (value && Array.isArray(value)) {
                  value.forEach(
                    (item: ConditionalFormattingConfig, index, array) => {
                      if (
                        item.colorScheme &&
                        (typeof item.colorScheme !== 'string' ||
                          !['Green', 'Red'].includes(item.colorScheme))
                      ) {
                        if (item.columnFormatting === undefined) {
                          // eslint-disable-next-line no-param-reassign
                          array[index] = {
                            ...item,
                            ...(item.toTextColor === true && {
                              objectFormatting: ObjectFormattingEnum.TEXT_COLOR,
                            }),
                            ...(item.toAllRow === true && {
                              columnFormatting: ObjectFormattingEnum.ENTIRE_ROW,
                            }),
                          };
                        }
                      }
                    },
                  );
                }
                const { colnames: queryColnames, coltypes: queryColtypes } =
                  chart?.queriesResponse?.[0] ?? {};
                const hasQueryColumns =
                  Array.isArray(queryColnames) &&
                  Array.isArray(queryColtypes) &&
                  queryColnames.length > 0;
                // Fall back to the dataset's columns when the query hasn't
                // returned any (not run yet, failed, or came back empty), so
                // the column picker isn't left blank.
                const datasourceColumns = ensureIsArray(
                  (explore?.datasource as Dataset)?.columns,
                );
                const colnames: string[] = hasQueryColumns
                  ? queryColnames
                  : datasourceColumns.map((col: ColumnMeta) => col.column_name);
                const coltypes: GenericDataType[] = hasQueryColumns
                  ? queryColtypes
                  : datasourceColumns.map(
                      (col: ColumnMeta) =>
                        col.type_generic ?? GenericDataType.String,
                    );
                const hasColumns = colnames.length > 0;
                const allColumns = hasColumns
                  ? [
                      {
                        value: ObjectFormattingEnum.ENTIRE_ROW,
                        label: t('entire row'),
                        dataType: GenericDataType.String,
                      },
                      ...colnames.map((colname: string, index: number) => ({
                        value: colname,
                        label: Array.isArray(verboseMap)
                          ? colname
                          : (verboseMap?.[colname] ?? colname),
                        dataType: coltypes[index],
                      })),
                    ]
                  : [];
                // Paired with its dataType by original index before
                // filtering, so a column's type stays correct even when
                // colnames has duplicates (filtering first and re-deriving
                // the type afterwards, by value or by post-filter index,
                // both break on a duplicate colname). String/Boolean columns
                // are excluded during time comparison: the synthetic
                // Main/#/△/% columns processComparisonColumns() generates
                // below don't carry a categorical dataType of their own.
                const eligibleColumns = hasColumns
                  ? colnames
                      .map((colname: string, index: number) => ({
                        value: colname,
                        label: Array.isArray(verboseMap)
                          ? colname
                          : (verboseMap?.[colname] ?? colname),
                        dataType: coltypes[index],
                      }))
                      .filter(
                        col =>
                          col.dataType === GenericDataType.Numeric ||
                          (!hasTimeComparison &&
                            (col.dataType === GenericDataType.String ||
                              col.dataType === GenericDataType.Boolean)),
                      )
                  : [];
                const columnOptions = hasTimeComparison
                  ? processComparisonColumns(
                      eligibleColumns || [],
                      ensureIsArray(timeCompareValue)[0]?.toString() || '',
                    )
                  : eligibleColumns;

                return {
                  removeIrrelevantConditions: chartStatus === 'success',
                  columnOptions,
                  verboseMap,
                  allColumns,
                  extraColorChoices,
                  serverPagination: Boolean(
                    explore?.controls?.server_pagination?.value,
                  ),
                  allowAdditionalCondition: true,
                };
              },
            },
          },
        ],
      ],
    },
    {
      ...sections.timeComparisonControls({
        multi: false,
        showCalculationType: false,
        showFullChoices: false,
      }),
      visibility: isAggMode,
    },
  ],
  formDataOverrides: formData => ({
    ...formData,
    metrics: getStandardizedControls().popAllMetrics(),
    groupby: getStandardizedControls().popAllColumns(),
  }),
};

export default config;
