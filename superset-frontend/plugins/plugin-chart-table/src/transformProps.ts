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
import memoizeOne from 'memoize-one';
import { t } from '@apache-superset/core/translation';
import {
  ComparisonType,
  buildQueryObject,
  CurrencyFormatter,
  Currency,
  DataRecord,
  ensureIsArray,
  extractTimegrain,
  getMetricLabel,
  getNumberFormatter,
  getTimeFormatter,
  getTimeFormatterForGranularity,
  isAdhocColumn,
  isPhysicalColumn,
  resolveDetectedCurrency,
  NumberFormats,
  QueryMode,
  SMART_DATE_ID,
  TimeFormats,
  TimeFormatter,
  DateWithFormatter,
} from '@superset-ui/core';
import { GenericDataType } from '@apache-superset/core/common';
import {
  ColorFormatters,
  ConditionalFormattingConfig,
  getColorFormatters,
  getIconFormatters,
  ColorSchemeEnum,
  normalizeColumnConfigKeys,
  getKnownColumnConfigKeys,
  resolveHeaderGroups,
} from '@superset-ui/chart-controls';

import { isEmpty, merge } from 'lodash-es';
import isEqualColumns from './utils/isEqualColumns';
import {
  BasicColorFormatterType,
  DataColumnMeta,
  TableChartProps,
  TableChartTransformedProps,
  TableColumnConfig,
} from './types';

const { PERCENT_3_POINT } = NumberFormats;
const { DATABASE_DATETIME } = TimeFormats;

function isNumeric(key: string, data: DataRecord[] = []) {
  return data.every(
    x => x[key] === null || x[key] === undefined || typeof x[key] === 'number',
  );
}

const processDataRecords = memoizeOne(function processDataRecords(
  data: DataRecord[] | undefined,
  columns: DataColumnMeta[],
) {
  if (!data?.[0]) {
    return data || [];
  }
  const timeColumns = columns.filter(
    column => column.dataType === GenericDataType.Temporal,
  );

  if (timeColumns.length > 0) {
    return data.map(x => {
      const datum = { ...x };
      timeColumns.forEach(({ key, formatter }) => {
        // Convert datetime with a custom date class so we can use `String(...)`
        // formatted value for global search, and `date.getTime()` for sorting.
        datum[key] = new DateWithFormatter(x[key], {
          formatter: formatter as TimeFormatter,
        });
      });
      return datum;
    });
  }
  return data;
});

// Create a map to store cached values per slice
const sliceCache = new Map<
  number,
  {
    cachedServerLength: number;
    passedColumns?: DataColumnMeta[];
  }
>();

const calculateDifferences = (
  originalValue: number,
  comparisonValue: number,
) => {
  const valueDifference = originalValue - comparisonValue;
  let percentDifferenceNum;
  if (!originalValue && !comparisonValue) {
    percentDifferenceNum = 0;
  } else if (!originalValue || !comparisonValue) {
    percentDifferenceNum = originalValue ? 1 : -1;
  } else {
    percentDifferenceNum =
      (originalValue - comparisonValue) / Math.abs(comparisonValue);
  }
  return { valueDifference, percentDifferenceNum };
};

const processComparisonTotals = (
  comparisonSuffix: string,
  totals?: DataRecord[],
): DataRecord | undefined => {
  if (!totals) {
    return totals;
  }
  const transformedTotals: DataRecord = {};
  totals.map((totalRecord: DataRecord) =>
    Object.keys(totalRecord).forEach(key => {
      if (totalRecord[key] !== undefined && !key.includes(comparisonSuffix)) {
        transformedTotals[`${t('Main')} ${key}`] =
          parseFloat(
            transformedTotals[`${t('Main')} ${key}`]?.toString() || '0',
          ) + parseFloat(totalRecord[key]?.toString() || '0');
        transformedTotals[`# ${key}`] =
          parseFloat(transformedTotals[`# ${key}`]?.toString() || '0') +
          parseFloat(
            totalRecord[`${key}__${comparisonSuffix}`]?.toString() || '0',
          );
        const { valueDifference, percentDifferenceNum } = calculateDifferences(
          transformedTotals[`${t('Main')} ${key}`] as number,
          transformedTotals[`# ${key}`] as number,
        );
        transformedTotals[`△ ${key}`] = valueDifference;
        transformedTotals[`% ${key}`] = percentDifferenceNum;
      }
    }),
  );

  return transformedTotals;
};

const processComparisonDataRecords = memoizeOne(
  function processComparisonDataRecords(
    originalData: DataRecord[] | undefined,
    originalColumns: DataColumnMeta[],
    comparisonSuffix: string,
  ) {
    // Transform data
    return originalData?.map(originalItem => {
      const transformedItem: DataRecord = {};
      originalColumns.forEach(origCol => {
        if (
          (origCol.isMetric || origCol.isPercentMetric) &&
          !origCol.key.includes(comparisonSuffix) &&
          origCol.isNumeric
        ) {
          const originalValue = originalItem[origCol.key] || 0;
          const comparisonValue = origCol.isMetric
            ? originalItem?.[`${origCol.key}__${comparisonSuffix}`] || 0
            : originalItem[`%${origCol.key.slice(1)}__${comparisonSuffix}`] ||
              0;
          const { valueDifference, percentDifferenceNum } =
            calculateDifferences(
              originalValue as number,
              comparisonValue as number,
            );

          transformedItem[`${t('Main')} ${origCol.key}`] = originalValue;
          transformedItem[`# ${origCol.key}`] = comparisonValue;
          transformedItem[`△ ${origCol.key}`] = valueDifference;
          transformedItem[`% ${origCol.key}`] = percentDifferenceNum;
        }
      });

      Object.keys(originalItem).forEach(key => {
        const isMetricOrPercentMetric = originalColumns.some(
          col => col.key === key && (col.isMetric || col.isPercentMetric),
        );
        if (!isMetricOrPercentMetric) {
          transformedItem[key] = originalItem[key];
        }
      });

      return transformedItem;
    });
  },
);

const processColumns = memoizeOne(function processColumns(
  props: TableChartProps,
) {
  const {
    datasource: {
      columnFormats,
      currencyFormats,
      verboseMap,
      currencyCodeColumn,
    },
    rawFormData: {
      table_timestamp_format: tableTimestampFormat,
      metrics: metrics_,
      percent_metrics: percentMetrics_,
      column_config: columnConfig = {},
      query_mode: queryMode,
    },
    rawDatasource,
    queriesData,
  } = props;
  const granularity = extractTimegrain(props.rawFormData);
  const {
    data: records,
    colnames,
    coltypes,
    detected_currency: detectedCurrency,
  } = queriesData[0] || {};
  // convert `metrics` and `percentMetrics` to the key names in `data.records`
  const metrics = (metrics_ ?? []).map(getMetricLabel);
  const rawPercentMetrics = (percentMetrics_ ?? []).map(getMetricLabel);
  // column names for percent metrics always starts with a '%' sign.
  const percentMetrics = rawPercentMetrics.map((x: string) => `%${x}`);
  const metricsSet = new Set(metrics);
  const percentMetricsSet = new Set(percentMetrics);
  const rawPercentMetricsSet = new Set(rawPercentMetrics);
  const columnsByName = new Map(
    (props.datasource.columns ?? []).map(col => [col.column_name, col]),
  );
  const normalizedColumnConfig = normalizeColumnConfigKeys(
    columnConfig,
    colnames || [],
    getKnownColumnConfigKeys(colnames || [], props.datasource),
  );

  const columns: DataColumnMeta[] = (colnames || [])
    .filter(
      key =>
        // if a metric was only added to percent_metrics, they should not show up in the table.
        !(rawPercentMetricsSet.has(key) && !metricsSet.has(key)),
    )
    .map((key: string, i) => {
      const dataType = coltypes[i];
      const config = normalizedColumnConfig[key] || {};
      // for the purpose of presentation, only numeric values are treated as metrics
      // because users can also add things like `MAX(str_col)` as a metric.
      const isFilterable = columnsByName.get(key)?.filterable;
      const isMetric = metricsSet.has(key) && isNumeric(key, records);
      const isPercentMetric = percentMetricsSet.has(key);
      const label =
        isPercentMetric && verboseMap?.hasOwnProperty(key.replace('%', ''))
          ? `%${verboseMap[key.replace('%', '')]}`
          : verboseMap?.[key] || key;
      const isTime = dataType === GenericDataType.Temporal;
      const isNumber = dataType === GenericDataType.Numeric;
      const savedFormat = columnFormats?.[key];
      const savedCurrency = currencyFormats?.[key];
      const numberFormat = config.d3NumberFormat || savedFormat;
      const currency = config.currencyFormat?.symbol
        ? config.currencyFormat
        : savedCurrency;

      const description =
        rawDatasource.columns?.find((item: any) => item.column_name === key)
          ?.description ??
        rawDatasource.metrics?.find((item: any) => item.metric_name === key)
          ?.description;

      let formatter;

      if (isTime || config.d3TimeFormat) {
        // string types may also apply d3-time format
        // pick adhoc format first, fallback to column level formats defined in
        // datasource
        const customFormat = config.d3TimeFormat || savedFormat;
        const timeFormat = customFormat || tableTimestampFormat;
        // When format is "Adaptive Formatting" (smart_date)
        if (timeFormat === SMART_DATE_ID) {
          if (granularity && queryMode !== QueryMode.Raw) {
            // time column use formats based on granularity
            formatter = getTimeFormatterForGranularity(granularity);
          } else if (customFormat) {
            // other columns respect the column-specific format
            formatter = getTimeFormatter(customFormat);
          } else if (isNumeric(key, records)) {
            // if column is numeric values, it is considered a timestamp64
            formatter = getTimeFormatter(DATABASE_DATETIME);
          } else {
            // if no column-specific format, print cell as is
            formatter = String;
          }
        } else if (timeFormat) {
          formatter = getTimeFormatter(timeFormat);
        }
      } else if (isPercentMetric) {
        // percent metrics have a default format
        formatter = getNumberFormatter(numberFormat || PERCENT_3_POINT);
      } else if (isMetric || (isNumber && (numberFormat || currency))) {
        const resolvedCurrency = resolveDetectedCurrency(
          currency,
          detectedCurrency,
          currencyCodeColumn,
          colnames,
        );
        formatter = resolvedCurrency?.symbol
          ? new CurrencyFormatter({
              d3Format: numberFormat,
              currency: resolvedCurrency,
            })
          : getNumberFormatter(numberFormat);
      }
      return {
        key,
        label,
        dataType,
        isNumeric: dataType === GenericDataType.Numeric,
        isMetric,
        isPercentMetric,
        formatter,
        config,
        isFilterable,
        description,
        currencyCodeColumn,
      };
    });
  return [metrics, percentMetrics, columns] as [
    typeof metrics,
    typeof percentMetrics,
    typeof columns,
  ];
}, isEqualColumns);

const getComparisonColConfig = (
  label: string,
  parentColKey: string,
  columnConfig: Record<string, TableColumnConfig>,
) => {
  const keys = [`${label} ${parentColKey}`];
  if (label === 'Main' || label === t('Main')) {
    keys.push(`Main ${parentColKey}`, `${t('Main')} ${parentColKey}`);
  }
  for (const key of keys) {
    if (columnConfig[key]) {
      return columnConfig[key];
    }
  }
  return {};
};

const getComparisonColFormatter = (
  label: string,
  parentCol: DataColumnMeta,
  columnConfig: Record<string, TableColumnConfig>,
  savedFormat: string | undefined,
  savedCurrency: Currency | undefined,
  resolveCurrency: (currency: Currency | undefined) => Currency | undefined,
) => {
  const currentColConfig = getComparisonColConfig(
    label,
    parentCol.key,
    columnConfig,
  );
  const hasCurrency = currentColConfig.currencyFormat?.symbol;
  const currentColNumberFormat =
    // fallback to parent's number format if not set
    currentColConfig.d3NumberFormat || parentCol.config?.d3NumberFormat;
  let { formatter } = parentCol;
  if (label === '%') {
    formatter = getNumberFormatter(currentColNumberFormat || PERCENT_3_POINT);
  } else if (currentColNumberFormat || hasCurrency) {
    const currency = resolveCurrency(
      currentColConfig.currencyFormat || savedCurrency,
    );
    const numberFormat = currentColNumberFormat || savedFormat;
    formatter = currency
      ? new CurrencyFormatter({
          d3Format: numberFormat,
          currency,
        })
      : getNumberFormatter(numberFormat);
  }
  return formatter;
};

const processComparisonColumns = (
  columns: DataColumnMeta[],
  props: TableChartProps,
  comparisonSuffix: string,
) =>
  columns.flatMap(col => {
    const {
      datasource: { columnFormats, currencyFormats, currencyCodeColumn },
      rawFormData: { column_config: columnConfig = {} },
      queriesData,
    } = props;
    const { detected_currency: detectedCurrency, colnames } =
      queriesData[0] || {};
    const resolveCurrency = (currency: Currency | undefined) =>
      resolveDetectedCurrency(
        currency,
        detectedCurrency,
        currencyCodeColumn,
        colnames,
      );
    const savedFormat = columnFormats?.[col.key];
    const savedCurrency = currencyFormats?.[col.key];
    const originalLabel = col.label;
    if (
      (col.isMetric || col.isPercentMetric) &&
      !col.key.includes(comparisonSuffix) &&
      col.isNumeric
    ) {
      return [
        {
          ...col,
          originalLabel,
          label: t('Main'),
          key: `${t('Main')} ${col.key}`,
          config: getComparisonColConfig(t('Main'), col.key, columnConfig),
          formatter: getComparisonColFormatter(
            t('Main'),
            col,
            columnConfig,
            savedFormat,
            savedCurrency,
            resolveCurrency,
          ),
        },
        {
          ...col,
          originalLabel,
          label: `#`,
          key: `# ${col.key}`,
          config: getComparisonColConfig(`#`, col.key, columnConfig),
          formatter: getComparisonColFormatter(
            `#`,
            col,
            columnConfig,
            savedFormat,
            savedCurrency,
            resolveCurrency,
          ),
        },
        {
          ...col,
          originalLabel,
          label: `△`,
          key: `△ ${col.key}`,
          config: getComparisonColConfig(`△`, col.key, columnConfig),
          formatter: getComparisonColFormatter(
            `△`,
            col,
            columnConfig,
            savedFormat,
            savedCurrency,
            resolveCurrency,
          ),
        },
        {
          ...col,
          originalLabel,
          label: `%`,
          key: `% ${col.key}`,
          config: getComparisonColConfig(`%`, col.key, columnConfig),
          formatter: getComparisonColFormatter(
            `%`,
            col,
            columnConfig,
            savedFormat,
            savedCurrency,
            resolveCurrency,
          ),
        },
      ];
    }
    if (
      !col.isMetric &&
      !col.isPercentMetric &&
      !col.key.includes(comparisonSuffix)
    ) {
      return [col];
    }
    return [];
  });

/**
 * Automatically set page size based on number of cells.
 */
const getPageSize = (
  pageSize: number | string | null | undefined,
  numRecords: number,
  numColumns: number,
) => {
  if (typeof pageSize === 'number') {
    // NaN is also has typeof === 'number'
    return pageSize || 0;
  }
  if (typeof pageSize === 'string') {
    return Number(pageSize) || 0;
  }
  // when pageSize not set, automatically add pagination if too many records
  return numRecords * numColumns > 5000 ? 200 : 0;
};

const defaultServerPaginationData = {};
const defaultColorFormatters = [] as ColorFormatters;
// Green/Red rules are time-comparison trend rules, handled separately. Memoized
// so that unchanged rules keep the same reference and the formatters built
// from them stay stable.
const getColumnConditionalFormatting = memoizeOne(
  (conditionalFormatting?: ConditionalFormattingConfig[]) =>
    (conditionalFormatting || []).filter(
      config =>
        config.colorScheme !== ColorSchemeEnum.Green &&
        config.colorScheme !== ColorSchemeEnum.Red,
    ),
);
const transformProps = (
  chartProps: TableChartProps,
): TableChartTransformedProps => {
  const {
    height,
    width,
    rawFormData: originalFormData,
    queriesData = [],
    filterState,
    ownState: serverPaginationData,
    hooks: {
      onAddFilter: onChangeFilter,
      setDataMask = () => {},
      onContextMenu,
    },
    emitCrossFilters,
    theme,
  } = chartProps;

  const formData = merge(
    {},
    originalFormData,
    originalFormData.extra_form_data,
  );

  const {
    align_pn: alignPositiveNegative = true,
    color_pn: colorPositiveNegative = true,
    show_cell_bars: showCellBars = true,
    include_search: includeSearch = false,
    page_length: pageLength,
    server_pagination: serverPagination = false,
    server_page_length: serverPageLength = 10,
    order_desc: sortDesc = false,
    query_mode: queryMode,
    show_totals: showTotals,
    conditional_formatting: conditionalFormatting,
    allow_rearrange_columns: allowRearrangeColumns,
    allow_render_html: allowRenderHtml,
    header_groups: headerGroups = [],
    time_compare,
    comparison_color_enabled: comparisonColorEnabled = false,
    comparison_color_scheme: comparisonColorScheme = ColorSchemeEnum.Green,
    comparison_type,
    slice_id,
  } = formData;
  // Build a mapping from column labels to original column names.
  // When a user creates an adhoc column with a custom label (e.g. sqlExpression: "state",
  // label: "State_Renamed"), the query result uses the label as the column name.
  // Cross-filtering needs the original column name to work on the receiving chart.
  const columnLabelToNameMap: Record<string, string> = {};
  const formColumns = ensureIsArray(
    queryMode === QueryMode.Raw ? formData.all_columns : formData.groupby,
  );
  formColumns.forEach(col => {
    if (isAdhocColumn(col) && col.label && col.label !== col.sqlExpression) {
      columnLabelToNameMap[col.label] = col.sqlExpression;
    }
  });

  const isUsingTimeComparison =
    !isEmpty(time_compare) &&
    queryMode === QueryMode.Aggregate &&
    comparison_type === ComparisonType.Values;

  const calculateBasicStyle = (
    percentDifferenceNum: number,
    colorOption: ColorSchemeEnum,
  ) => {
    if (percentDifferenceNum === 0) {
      return {
        arrow: '',
        arrowColor: '',
        // eslint-disable-next-line theme-colors/no-literal-colors
        backgroundColor: 'rgba(0,0,0,0.2)',
      };
    }
    const isPositive = percentDifferenceNum > 0;
    const arrow = isPositive ? '↑' : '↓';
    const arrowColor =
      colorOption === ColorSchemeEnum.Green
        ? isPositive
          ? ColorSchemeEnum.Green
          : ColorSchemeEnum.Red
        : isPositive
          ? ColorSchemeEnum.Red
          : ColorSchemeEnum.Green;
    const backgroundColor =
      colorOption === ColorSchemeEnum.Green
        ? `rgba(${isPositive ? '0,150,0' : '150,0,0'},0.2)`
        : `rgba(${isPositive ? '150,0,0' : '0,150,0'},0.2)`;

    return { arrow, arrowColor, backgroundColor };
  };

  const nonCustomNorInheritShifts = ensureIsArray(formData.time_compare).filter(
    (shift: string) => shift !== 'custom' && shift !== 'inherit',
  );
  const customOrInheritShifts = ensureIsArray(formData.time_compare).filter(
    (shift: string) => shift === 'custom' || shift === 'inherit',
  );

  let timeOffsets: string[] = [];

  if (isUsingTimeComparison && !isEmpty(nonCustomNorInheritShifts)) {
    timeOffsets = nonCustomNorInheritShifts;
  }

  // Shifts for custom or inherit time comparison
  if (isUsingTimeComparison && !isEmpty(customOrInheritShifts)) {
    if (customOrInheritShifts.includes('custom')) {
      timeOffsets = timeOffsets.concat([formData.start_date_offset]);
    }
    if (customOrInheritShifts.includes('inherit')) {
      timeOffsets = timeOffsets.concat(['inherit']);
    }
  }

  const getBasicColorFormatter = memoizeOne(function getBasicColorFormatter(
    originalData: DataRecord[] | undefined,
    originalColumns: DataColumnMeta[],
    selectedColumns?: ConditionalFormattingConfig[],
  ) {
    // Transform data
    const relevantColumns = selectedColumns
      ? originalColumns.filter(col =>
          selectedColumns.some(scol => scol?.column?.includes(col.key)),
        )
      : originalColumns;

    return originalData?.map(originalItem => {
      const item: { [key: string]: BasicColorFormatterType } = {};
      relevantColumns.forEach(origCol => {
        if (
          (origCol.isMetric || origCol.isPercentMetric) &&
          !origCol.key.includes(ensureIsArray(timeOffsets)[0]) &&
          origCol.isNumeric
        ) {
          const originalValue = originalItem[origCol.key] || 0;
          const comparisonValue = origCol.isMetric
            ? originalItem?.[
                `${origCol.key}__${ensureIsArray(timeOffsets)[0]}`
              ] || 0
            : originalItem[
                `%${origCol.key.slice(1)}__${ensureIsArray(timeOffsets)[0]}`
              ] || 0;
          const { percentDifferenceNum } = calculateDifferences(
            originalValue as number,
            comparisonValue as number,
          );

          if (selectedColumns) {
            selectedColumns.forEach(col => {
              if (col?.column?.includes(origCol.key)) {
                const { arrow, arrowColor, backgroundColor } =
                  calculateBasicStyle(
                    percentDifferenceNum,
                    col.colorScheme || comparisonColorScheme,
                  );
                item[col.column] = {
                  mainArrow: arrow,
                  arrowColor,
                  backgroundColor,
                };
              }
            });
          } else {
            const { arrow, arrowColor, backgroundColor } = calculateBasicStyle(
              percentDifferenceNum,
              comparisonColorScheme,
            );
            item[`${origCol.key}`] = {
              mainArrow: arrow,
              arrowColor,
              backgroundColor,
            };
          }
        }
      });
      return item;
    });
  });

  const getBasicColorFormatterForColumn = (
    originalData: DataRecord[] | undefined,
    originalColumns: DataColumnMeta[],
    conditionalFormatting?: ConditionalFormattingConfig[],
  ) => {
    const selectedColumns = conditionalFormatting?.filter(
      (config: ConditionalFormattingConfig) =>
        config.column &&
        (config.colorScheme === ColorSchemeEnum.Green ||
          config.colorScheme === ColorSchemeEnum.Red),
    );

    return selectedColumns?.length
      ? getBasicColorFormatter(originalData, originalColumns, selectedColumns)
      : undefined;
  };

  const timeGrain = extractTimegrain(formData);
  const timeGrainColumns =
    queryMode !== QueryMode.Raw &&
    !(queryMode == null && formData.all_columns?.length) &&
    timeGrain
      ? Object.entries(formData.temporal_columns_lookup ?? {})
          .filter(
            ([column, enabled]) =>
              enabled &&
              ensureIsArray(formData.groupby).some(
                groupByColumn =>
                  isPhysicalColumn(groupByColumn) && groupByColumn === column,
              ),
          )
          .map(([column]) => column)
      : [];

  const comparisonSuffix = isUsingTimeComparison
    ? ensureIsArray(timeOffsets)[0]
    : '';

  const [metrics, percentMetrics, columns] = processColumns(chartProps);
  const comparisonMetricKeys = columns
    .filter(col => (col.isMetric || col.isPercentMetric) && col.isNumeric)
    .map(col => col.key);
  const resolvedHeaderGroups = resolveHeaderGroups(headerGroups, {
    timeCompareEnabled: isUsingTimeComparison,
    metricKeys: comparisonMetricKeys,
    verboseMap: chartProps.datasource?.verboseMap,
  });
  let comparisonColumns: DataColumnMeta[] = [];
  if (isUsingTimeComparison) {
    comparisonColumns = processComparisonColumns(
      columns,
      chartProps,
      comparisonSuffix,
    );
  }

  let baseQuery;
  let countQuery;
  let totalQuery;
  let rowCount;
  if (serverPagination) {
    [baseQuery, countQuery] = queriesData;
    rowCount = (countQuery?.data?.[0]?.rowcount as number) ?? 0;
  } else {
    [baseQuery] = queriesData;
    rowCount = baseQuery?.rowcount ?? 0;
  }
  // `buildQuery` may prepend an extra query (used to compute percent metrics
  // against the entire result set when `percent_metric_calculation` is set to
  // `all_records`) before the totals query. Since the totals query, when
  // present, is always the last entry in `queriesData`, look it up positionally
  // from the end rather than assuming a fixed index. The minimum number of
  // queries expected without a totals query is 1 (base query), or 2 when
  // server pagination is enabled (base query + row count query).
  const minQueriesWithoutTotals = serverPagination ? 2 : 1;
  if (
    showTotals &&
    queryMode === QueryMode.Aggregate &&
    queriesData.length > minQueriesWithoutTotals
  ) {
    totalQuery = queriesData[queriesData.length - 1];
  }
  const data = processDataRecords(baseQuery?.data, columns);
  const comparisonData = processComparisonDataRecords(
    baseQuery?.data,
    columns,
    comparisonSuffix,
  );
  const totals =
    showTotals && queryMode === QueryMode.Aggregate
      ? isUsingTimeComparison
        ? processComparisonTotals(comparisonSuffix, totalQuery?.data)
        : totalQuery?.data[0]
      : undefined;

  const passedData = isUsingTimeComparison ? comparisonData || [] : data;
  const passedColumns = isUsingTimeComparison ? comparisonColumns : columns;

  const basicColorFormatters =
    comparisonColorEnabled && getBasicColorFormatter(baseQuery?.data, columns);
  const columnConditionalFormatting = getColumnConditionalFormatting(
    conditionalFormatting,
  );
  const columnColorFormatters =
    getColorFormatters(
      columnConditionalFormatting,
      passedData,
      theme,
      undefined,
      serverPagination,
    ) ?? defaultColorFormatters;
  const columnIconFormatters = getIconFormatters(
    columnConditionalFormatting,
    passedData,
  );

  const basicColorColumnFormatters = getBasicColorFormatterForColumn(
    baseQuery?.data,
    columns,
    conditionalFormatting,
  );

  // Get cached values for this slice
  const cachedValues = sliceCache.get(slice_id);
  let hasServerPageLengthChanged = false;

  if (
    cachedValues?.cachedServerLength !== undefined &&
    cachedValues.cachedServerLength !== serverPageLength
  ) {
    hasServerPageLengthChanged = true;
  }

  // Update cache with new values
  sliceCache.set(slice_id, {
    cachedServerLength: serverPageLength,
    passedColumns:
      Array.isArray(passedColumns) && passedColumns?.length > 0
        ? passedColumns
        : cachedValues?.passedColumns,
  });

  const startDateOffset = chartProps.rawFormData?.start_date_offset;
  return {
    height,
    width,
    isRawRecords: queryMode === QueryMode.Raw,
    data: passedData,
    totals,
    columns:
      Array.isArray(passedColumns) && passedColumns?.length > 0
        ? passedColumns
        : cachedValues?.passedColumns || [],
    serverPagination,
    metrics,
    percentMetrics,
    serverPaginationData: serverPagination
      ? serverPaginationData
      : defaultServerPaginationData,
    setDataMask,
    alignPositiveNegative,
    colorPositiveNegative,
    showCellBars,
    sortDesc,
    includeSearch,
    rowCount,
    pageSize: serverPagination
      ? serverPaginationData?.pageSize
        ? serverPaginationData?.pageSize
        : serverPageLength
      : getPageSize(pageLength, data.length, columns.length),
    filters: filterState.filters,
    // Use query criteria, not response rows or the emitter's selection state,
    // to distinguish a new question from an auto-refresh of the same one.
    paginationQuery: {
      datasource: originalFormData.datasource,
      query: buildQueryObject(originalFormData, { percent_metrics: 'metrics' }),
    },
    emitCrossFilters,
    onChangeFilter,
    columnColorFormatters,
    columnIconFormatters,
    timeGrain,
    timeGrainColumns,
    allowRearrangeColumns,
    allowRenderHtml,
    onContextMenu,
    isUsingTimeComparison,
    headerGroups: resolvedHeaderGroups,
    basicColorFormatters,
    startDateOffset,
    basicColorColumnFormatters,
    hasServerPageLengthChanged,
    serverPageLength,
    slice_id,
    columnLabelToNameMap,
  };
};

export default transformProps;
