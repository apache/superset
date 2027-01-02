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
  useCallback,
  useMemo,
  type MouseEvent as ReactMouseEvent,
} from 'react';
import { MinusSquareOutlined, PlusSquareOutlined } from '@ant-design/icons';
import { t } from '@apache-superset/core/translation';
import {
  AdhocMetric,
  BinaryQueryObjectFilterClause,
  Currency,
  CurrencyFormatter,
  DataRecord,
  DataRecordValue,
  FeatureFlag,
  getColumnLabel,
  getNumberFormatter,
  getSelectedText,
  hasMixedCurrencies,
  isAdhocColumn,
  isFeatureEnabled,
  isPhysicalColumn,
  normalizeCurrency,
  NumberFormatter,
} from '@superset-ui/core';
import { styled, useTheme } from '@apache-superset/core/theme';
import { PivotTable, sortAs } from './react-pivottable';
import {
  getDateTotalFormatter,
  getResultAggregation,
} from './plugin/resultAggregation';
import {
  DateFormatter,
  FilterType,
  MetricsLayoutEnum,
  PivotTableProps,
  PivotTableStylesProps,
  QueryData,
  SelectedFiltersType,
} from './types';

const Styles = styled.div<PivotTableStylesProps>`
  ${({ height, width, margin }) => `
      margin: ${margin}px;
      height: ${height - margin * 2}px;
      width: ${
        typeof width === 'string' ? parseInt(width, 10) : width - margin * 2
      }px;
 `}
`;

const PivotTableWrapper = styled.div`
  ${({ theme }) => `
    height: 100%;
    max-width: inherit;
    overflow: auto;

    /* Chrome/Safari/Edge webkit scrollbar styling */
    &::-webkit-scrollbar {
      width: 8px;
      height: 8px;
    }

    &::-webkit-scrollbar-track {
      background: ${theme.colorFillQuaternary};
    }

    &::-webkit-scrollbar-thumb {
      background: ${theme.colorFillSecondary};
      border-radius: ${theme.borderRadiusSM}px;

      &:hover {
        background: ${theme.colorFillTertiary};
      }
    }

    &::-webkit-scrollbar-corner {
      background: ${theme.colorFillQuaternary};
    }

    /* Firefox scrollbar styling */
    scrollbar-width: thin;
    scrollbar-color: ${theme.colorFillSecondary} ${theme.colorFillQuaternary};
  `}
`;

const METRIC_KEY = t('Metric');
const vals = ['value'];

const StyledPlusSquareOutlined = styled(PlusSquareOutlined)`
  stroke: ${({ theme }) => theme.colorBorderSecondary};
  stroke-width: 16px;
`;

const StyledMinusSquareOutlined = styled(MinusSquareOutlined)`
  stroke: ${({ theme }) => theme.colorBorderSecondary};
  stroke-width: 16px;
`;

/** Aggregator with currency tracking support */
interface CurrencyTrackingAggregator {
  getCurrencies?: () => string[];
}

type BaseFormatter = NumberFormatter | CurrencyFormatter;

/** Create formatter that handles AUTO mode with per-cell currency detection */
const createCurrencyAwareFormatter = (
  baseFormatter: BaseFormatter,
  currencyConfig: Currency | undefined,
  d3Format: string,
  fallbackCurrency?: string,
): ((value: number, aggregator?: CurrencyTrackingAggregator) => string) => {
  const isAutoMode = currencyConfig?.symbol === 'AUTO';

  return (value: number, aggregator?: CurrencyTrackingAggregator): string => {
    // If not AUTO mode, use base formatter directly
    if (!isAutoMode) {
      return baseFormatter(value);
    }

    // AUTO mode: check aggregator for currency tracking
    if (aggregator && typeof aggregator.getCurrencies === 'function') {
      const currencies = aggregator.getCurrencies();

      if (currencies && currencies.length > 0) {
        if (hasMixedCurrencies(currencies)) {
          return getNumberFormatter(d3Format)(value);
        }

        const detectedCurrency = normalizeCurrency(currencies[0]);
        if (detectedCurrency && currencyConfig) {
          const cellFormatter = new CurrencyFormatter({
            currency: {
              symbol: detectedCurrency,
              symbolPosition: currencyConfig.symbolPosition,
            },
            d3Format,
          });
          return cellFormatter(value);
        }
      }
    }

    // Fallback: use detected_currency from API response if available
    if (fallbackCurrency && currencyConfig) {
      const normalizedFallback = normalizeCurrency(fallbackCurrency);
      if (normalizedFallback) {
        const fallbackFormatter = new CurrencyFormatter({
          currency: {
            symbol: normalizedFallback,
            symbolPosition: currencyConfig.symbolPosition,
          },
          d3Format,
        });
        return fallbackFormatter(value);
      }
    }

    // Final fallback to neutral format
    return getNumberFormatter(d3Format)(value);
  };
};

const getDrillFilterValue = (
  value: string,
  formatter: DateFormatter | undefined,
): string | number => {
  if (formatter && value.trim() !== '' && Number.isFinite(Number(value))) {
    return Number(value);
  }
  return value;
};

const getCrossFilterValue = (
  value: DataRecordValue,
  formatter: DateFormatter | undefined,
): DataRecordValue => {
  if (
    formatter &&
    typeof value === 'string' &&
    value.trim() !== '' &&
    Number.isFinite(Number(value))
  ) {
    return Number(value);
  }
  return value;
};

const getDrillFilterFormattedValue = (
  value: string,
  formatter: DateFormatter | undefined,
): string => {
  const valueToFormat: DataRecordValue =
    value.trim() !== '' && Number.isFinite(Number(value))
      ? Number(value)
      : value;
  return (
    (formatter as ((value: DataRecordValue) => string) | undefined)?.(
      valueToFormat,
    ) || String(value)
  );
};

/* If you change this logic, please update the corresponding Python
 * function (https://github.com/apache/superset/blob/master/superset/charts/post_processing.py),
 * or reach out to @betodealmeida.
 */
export default function PivotTableChart(props: PivotTableProps) {
  const {
    data,
    height,
    width,
    groupbyRows: groupbyRowsRaw,
    groupbyColumns: groupbyColumnsRaw,
    metrics,
    colOrder,
    rowOrder,
    transposePivot,
    combineMetric,
    rowSubtotalPosition,
    colSubtotalPosition,
    colTotals,
    colSubTotals,
    rowTotals,
    rowSubTotals,
    collapseRows,
    valueFormat,
    currencyFormat,
    currencyCodeColumn,
    detectedCurrency,
    emitCrossFilters,
    setDataMask,
    selectedFilters,
    verboseMap,
    columnFormats,
    currencyFormats,
    metricsLayout,
    showValuesAs,
    hideEmptyColumns = true,
    aggregateFunction,
    metricColorFormatters,
    dateFormatters,
    onContextMenu,
    timeGrainSqla,
    allowRenderHtml,
    rowLabelMaxWidth,
    defaultRowExpansionDepth = 0,
    defaultColExpansionDepth = 0,
  } = props;

  const metricAxis =
    metricsLayout === MetricsLayoutEnum.ROWS
      ? MetricsLayoutEnum.ROWS
      : MetricsLayoutEnum.COLUMNS;
  const theme = useTheme();

  // Base formatter without currency-awareness (for non-AUTO mode or as fallback)
  const baseFormatter = useMemo(
    () =>
      currencyFormat?.symbol && currencyFormat.symbol !== 'AUTO'
        ? new CurrencyFormatter({
            currency: currencyFormat,
            d3Format: valueFormat,
          })
        : getNumberFormatter(valueFormat),
    [valueFormat, currencyFormat],
  );

  const metricNames = useMemo(
    () =>
      metrics.map((metric: string | AdhocMetric) =>
        typeof metric === 'string' ? metric : (metric.label as string),
      ),
    [metrics],
  );
  const resultAggregation = getResultAggregation(aggregateFunction);

  // Totals that collapse the metric axis use this formatter, whatever metric
  // they belong to. With a single metric that is a date, they are dates too.
  const loneDateFormatter =
    metricNames.length === 1 ? dateFormatters[metricNames[0]] : undefined;

  // Currency-aware formatter for AUTO mode support
  const defaultFormatter = useMemo(
    () =>
      (loneDateFormatter &&
        getDateTotalFormatter(resultAggregation, loneDateFormatter)) ||
      createCurrencyAwareFormatter(
        baseFormatter,
        currencyFormat,
        valueFormat,
        detectedCurrency ?? undefined,
      ),
    [
      baseFormatter,
      currencyFormat,
      valueFormat,
      detectedCurrency,
      loneDateFormatter,
      resultAggregation,
    ],
  );
  const customFormatsArray = useMemo(
    () =>
      Array.from(
        new Set([
          ...Object.keys(columnFormats || {}),
          ...Object.keys(currencyFormats || {}),
        ]),
      ).map(metricName => [
        metricName,
        columnFormats[metricName] || valueFormat,
        currencyFormats[metricName] || currencyFormat,
      ]),
    [columnFormats, currencyFormat, currencyFormats, valueFormat],
  );
  const dateMetricNames = useMemo(
    () => metricNames.filter(name => dateFormatters[name]),
    [metricNames, dateFormatters],
  );
  const hasCustomMetricFormatters =
    customFormatsArray.length > 0 || dateMetricNames.length > 0;
  const metricFormatters = useMemo(
    () =>
      hasCustomMetricFormatters
        ? {
            [METRIC_KEY]: Object.fromEntries([
              ...customFormatsArray.map(([metric, d3Format, currency]) => {
                // Create base formatter
                const metricBaseFormatter =
                  currency && (currency as Currency).symbol !== 'AUTO'
                    ? new CurrencyFormatter({
                        currency: currency as Currency,
                        d3Format: d3Format as string,
                      })
                    : getNumberFormatter(d3Format as string);

                // Wrap with currency-aware formatter for AUTO mode support
                return [
                  metric,
                  createCurrencyAwareFormatter(
                    metricBaseFormatter,
                    currency as Currency | undefined,
                    d3Format as string,
                    detectedCurrency ?? undefined,
                  ),
                ];
              }),
              // A date has no number format or currency
              ...dateMetricNames.map(name => [name, dateFormatters[name]]),
            ]),
          }
        : undefined,
    [
      customFormatsArray,
      hasCustomMetricFormatters,
      detectedCurrency,
      dateMetricNames,
      dateFormatters,
    ],
  );
  // A result aggregation can turn dates into something else, such as a count
  const metricTotalFormatters = useMemo(
    () =>
      resultAggregation && dateMetricNames.length > 0
        ? {
            [METRIC_KEY]: Object.fromEntries(
              dateMetricNames.map(name => [
                name,
                getDateTotalFormatter(
                  resultAggregation,
                  dateFormatters[name],
                ) ?? defaultFormatter,
              ]),
            ),
          }
        : undefined,
    [resultAggregation, dateMetricNames, dateFormatters, defaultFormatter],
  );

  const unpivotedData = useMemo(
    () =>
      // `data` is now one entry per rollup level. Tag every record with the
      // row/column dimension labels of the level that produced it (mirroring
      // the METRIC_KEY injection used for the full rows/cols below) so
      // PivotData can slot each pre-computed value without re-aggregating.
      // buildGroupbyCombinations already applied transposePivot, so the level's
      // groupby is display-oriented and is not transposed again here.
      data.flatMap((query: QueryData) => {
        let levelRows = query.groupby.rows.map(getColumnLabel);
        let levelCols = query.groupby.columns.map(getColumnLabel);
        if (metricAxis === MetricsLayoutEnum.ROWS) {
          levelRows = combineMetric
            ? [...levelRows, METRIC_KEY]
            : [METRIC_KEY, ...levelRows];
        } else {
          levelCols = combineMetric
            ? [...levelCols, METRIC_KEY]
            : [METRIC_KEY, ...levelCols];
        }
        // A DB-computed value can legitimately be null (e.g. AVG over an
        // empty group, or a 0/0 ratio); keep the record so its row/column key
        // still gets placed and renders as a blank cell (see `cellValue`'s
        // formatter in react-pivottable/utilities.ts), instead of dropping
        // the group from the pivot entirely.
        return query.data.flatMap((record: DataRecord) =>
          metricNames.map((name: string) => ({
            ...record,
            [METRIC_KEY]: name,
            value: record[name],
            // A list joins its values into one text, so it needs each date as
            // text. The value itself stays as it is, for sorting and colors.
            ...(resultAggregation === 'List Unique Values' &&
              dateFormatters[name] &&
              record[name] !== null && {
                __listItem: (
                  dateFormatters[name] as (value: DataRecordValue) => string
                )(record[name]),
              }),
            // Mark currency column for per-cell currency detection in aggregators
            __currencyColumn: currencyCodeColumn,
            // The level this record belongs to (used by PivotData placement).
            // Namespaced with a `__` prefix (like `__metricKey` below) so it
            // can't collide with a real dataset column named `rows`/`columns`.
            __rows: levelRows,
            __columns: levelCols,
            // Identify the metric pseudo-dimension so PivotData can feed the
            // metric-collapsed totals (the opposite "Total" axis + corner).
            __metricKey: METRIC_KEY,
          })),
        );
      }),
    [
      data,
      metricNames,
      currencyCodeColumn,
      metricAxis,
      combineMetric,
      resultAggregation,
      dateFormatters,
    ],
  );
  const groupbyRows = useMemo(
    () => groupbyRowsRaw.map(getColumnLabel),
    [groupbyRowsRaw],
  );
  const groupbyColumns = useMemo(
    () => groupbyColumnsRaw.map(getColumnLabel),
    [groupbyColumnsRaw],
  );

  const sorters = useMemo(
    () => ({
      [METRIC_KEY]: sortAs(metricNames),
    }),
    [metricNames],
  );

  const [rows, cols] = useMemo(() => {
    let [rows_, cols_] = transposePivot
      ? [groupbyColumns, groupbyRows]
      : [groupbyRows, groupbyColumns];

    if (metricAxis === MetricsLayoutEnum.ROWS) {
      rows_ = combineMetric ? [...rows_, METRIC_KEY] : [METRIC_KEY, ...rows_];
    } else {
      cols_ = combineMetric ? [...cols_, METRIC_KEY] : [METRIC_KEY, ...cols_];
    }
    return [rows_, cols_];
  }, [combineMetric, groupbyColumns, groupbyRows, metricAxis, transposePivot]);

  const handleChange = useCallback(
    (filters: SelectedFiltersType) => {
      const filterKeys = Object.keys(filters);
      const groupby = [...groupbyRowsRaw, ...groupbyColumnsRaw];
      setDataMask({
        extraFormData: {
          filters:
            filterKeys.length === 0
              ? undefined
              : filterKeys.map(key => {
                  const val = filters?.[key];
                  const col =
                    groupby.find(item => {
                      if (isPhysicalColumn(item)) {
                        return item === key;
                      }
                      if (isAdhocColumn(item)) {
                        return item.label === key;
                      }
                      return false;
                    }) ?? '';
                  if (val === null || val === undefined)
                    return {
                      col,
                      op: 'IS NULL',
                    };
                  // Resolve the formatter by the header key/label so adhoc
                  // temporal groupby columns (where `col` is an object, not a
                  // string) still get epoch coercion, matching physical columns.
                  const formatter = dateFormatters[key];
                  return {
                    col,
                    op: 'IN',
                    val: (val as DataRecordValue[]).map(value =>
                      getCrossFilterValue(value, formatter),
                    ) as (string | number | boolean)[],
                  };
                }),
        },
        filterState: {
          value:
            filters && Object.keys(filters).length
              ? Object.values(filters)
              : null,
          selectedFilters:
            filters && Object.keys(filters).length ? filters : null,
        },
      });
    },
    [dateFormatters, groupbyColumnsRaw, groupbyRowsRaw, setDataMask],
  );

  const isActiveFilterValue = useCallback(
    (key: string, val: DataRecordValue) => {
      if (!selectedFilters || !selectedFilters[key]) return false;
      return selectedFilters[key].some((filterVal: DataRecordValue) => {
        if (filterVal === val) return true;
        if (filterVal instanceof Date && val instanceof Date) {
          return filterVal.getTime() === val.getTime();
        }
        return false;
      });
    },
    [selectedFilters],
  );

  const getCrossFilterDataMask = useCallback(
    (value: { [key: string]: string }) => {
      if (!value) {
        return undefined;
      }

      const [[key, val]] = Object.entries(value);
      let values = { ...selectedFilters };
      if (isActiveFilterValue(key, val)) {
        values = {};
      } else {
        values = { [key]: [val] };
      }

      const filterKeys = Object.keys(values);
      const groupby = [...groupbyRowsRaw, ...groupbyColumnsRaw];
      return {
        dataMask: {
          extraFormData: {
            filters:
              filterKeys.length === 0
                ? undefined
                : filterKeys.map(key => {
                    const val = values?.[key];
                    const col =
                      groupby.find(item => {
                        if (isPhysicalColumn(item)) {
                          return item === key;
                        }
                        if (isAdhocColumn(item)) {
                          return item.label === key;
                        }
                        return false;
                      }) ?? '';
                    if (val === null || val === undefined)
                      return {
                        col,
                        op: 'IS NULL' as const,
                      };
                    // Resolve the formatter by the header key/label so adhoc
                    // temporal groupby columns (where `col` is an object, not a
                    // string) still get epoch coercion, matching physical
                    // columns.
                    const formatter = dateFormatters[key];
                    return {
                      col,
                      op: 'IN' as const,
                      val: (val as DataRecordValue[]).map(value =>
                        getCrossFilterValue(value, formatter),
                      ) as (string | number | boolean)[],
                    };
                  }),
          },
          filterState: {
            value:
              values && Object.keys(values).length
                ? Object.values(values)
                : null,
            selectedFilters:
              values && Object.keys(values).length ? values : null,
          },
        },
        isCurrentValueSelected: isActiveFilterValue(key, val),
      };
    },
    [
      dateFormatters,
      groupbyColumnsRaw,
      groupbyRowsRaw,
      isActiveFilterValue,
      selectedFilters,
    ],
  );

  const toggleFilter = useCallback(
    (
      e: ReactMouseEvent,
      value: string,
      filters: FilterType,
      pivotData: Record<string, any>,
      isSubtotal: boolean,
      isGrandTotal: boolean,
    ) => {
      if (isSubtotal || isGrandTotal || !emitCrossFilters) {
        return;
      }

      // allow selecting text in a cell
      if (getSelectedText()) {
        return;
      }

      const filtersCopy = { ...filters };
      delete filtersCopy[METRIC_KEY];

      const filtersEntries = Object.entries(filtersCopy) as [
        string,
        DataRecordValue,
      ][];
      if (filtersEntries.length === 0) {
        return;
      }

      const [key, val] = filtersEntries[filtersEntries.length - 1];
      const isMultiSelect = e.metaKey || e.ctrlKey;

      let updatedFilters = { ...selectedFilters };
      if (isMultiSelect) {
        if (isActiveFilterValue(key, val)) {
          updatedFilters[key] = (selectedFilters?.[key] || []).filter(
            (x: DataRecordValue) => {
              if (x === val) return false;
              if (x instanceof Date && val instanceof Date) {
                return x.getTime() !== val.getTime();
              }
              return true;
            },
          );
        } else {
          updatedFilters[key] = [...(selectedFilters?.[key] || []), val];
        }
      } else if (isActiveFilterValue(key, val)) {
        updatedFilters = {};
      } else {
        updatedFilters = {
          [key]: [val],
        };
      }
      if (
        Array.isArray(updatedFilters[key]) &&
        updatedFilters[key].length === 0
      ) {
        delete updatedFilters[key];
      }
      handleChange(updatedFilters);
    },
    [emitCrossFilters, isActiveFilterValue, selectedFilters, handleChange],
  );

  const tableOptions = useMemo(
    () => ({
      clickRowHeaderCallback: toggleFilter,
      clickColumnHeaderCallback: toggleFilter,
      colTotals,
      colSubTotals,
      rowTotals,
      rowSubTotals,
      collapseRows,
      highlightHeaderCellsOnHover:
        emitCrossFilters ||
        isFeatureEnabled(FeatureFlag.DrillBy) ||
        isFeatureEnabled(FeatureFlag.DrillToDetail),
      highlightedHeaderCells: selectedFilters,
      omittedHighlightHeaderGroups: [METRIC_KEY],
      cellColorFormatters: { [METRIC_KEY]: metricColorFormatters },
      dateFormatters,
      cellBackgroundColor: theme.colorBgBase,
      cellTextColor: theme.colorPrimaryText,
      activeHeaderBackgroundColor: theme.colorPrimaryBg,
    }),
    [
      colTotals,
      colSubTotals,
      dateFormatters,
      emitCrossFilters,
      metricColorFormatters,
      collapseRows,
      rowTotals,
      rowSubTotals,
      selectedFilters,
      theme.colorBgBase,
      theme.colorPrimaryBg,
      theme.colorPrimaryText,
      toggleFilter,
    ],
  );

  const subtotalOptions = useMemo(
    () => ({
      colSubtotalDisplay: { displayOnTop: colSubtotalPosition },
      rowSubtotalDisplay: { displayOnTop: rowSubtotalPosition },
      arrowCollapsed: <StyledPlusSquareOutlined />,
      arrowExpanded: <StyledMinusSquareOutlined />,
    }),
    [colSubtotalPosition, rowSubtotalPosition],
  );

  const handleContextMenu = useCallback(
    (
      e: ReactMouseEvent,
      colKey?: string[],
      rowKey?: string[],
      dataPoint?: { [key: string]: string },
    ) => {
      if (onContextMenu) {
        e.preventDefault();
        e.stopPropagation();
        const drillToDetailFilters: BinaryQueryObjectFilterClause[] = [];
        if (colKey && colKey.length > 1) {
          colKey.forEach((val, i) => {
            const col = cols[i];
            const formatter = dateFormatters[col];
            const formattedVal = getDrillFilterFormattedValue(val, formatter);
            if (i > 0) {
              drillToDetailFilters.push({
                col,
                op: '==',
                val: getDrillFilterValue(val, formatter),
                formattedVal,
                grain: formatter ? timeGrainSqla : undefined,
              });
            }
          });
        }
        if (rowKey) {
          rowKey.forEach((val, i) => {
            const col = rows[i];
            const formatter = dateFormatters[col];
            const formattedVal = getDrillFilterFormattedValue(val, formatter);
            drillToDetailFilters.push({
              col,
              op: '==',
              val: getDrillFilterValue(val, formatter),
              formattedVal,
              grain: formatter ? timeGrainSqla : undefined,
            });
          });
        }
        onContextMenu(e.clientX, e.clientY, {
          drillToDetail: drillToDetailFilters,
          crossFilter: dataPoint
            ? getCrossFilterDataMask(dataPoint)
            : undefined,
          drillBy: dataPoint && {
            filters: [
              {
                col: Object.keys(dataPoint)[0],
                op: '==',
                val: Object.values(dataPoint)[0],
              },
            ],
            groupbyFieldName: rowKey ? 'groupbyRows' : 'groupbyColumns',
          },
        });
      }
    },
    [
      cols,
      dateFormatters,
      getCrossFilterDataMask,
      onContextMenu,
      rows,
      timeGrainSqla,
    ],
  );

  return (
    <Styles height={height} width={width} margin={theme.sizeUnit * 4}>
      <PivotTableWrapper>
        <PivotTable
          data={unpivotedData}
          rows={rows}
          cols={cols}
          defaultFormatter={defaultFormatter}
          customFormatters={metricFormatters}
          customTotalFormatters={metricTotalFormatters}
          vals={vals}
          colOrder={colOrder}
          rowOrder={rowOrder}
          sorters={sorters}
          tableOptions={tableOptions}
          subtotalOptions={subtotalOptions}
          namesMapping={verboseMap}
          onContextMenu={handleContextMenu}
          allowRenderHtml={allowRenderHtml}
          rowLabelMaxWidth={rowLabelMaxWidth}
          defaultRowExpansionDepth={defaultRowExpansionDepth}
          defaultColExpansionDepth={defaultColExpansionDepth}
          leadingMetricAxis={combineMetric ? undefined : metricAxis}
          showValuesAs={showValuesAs}
          hideEmptyColumns={hideEmptyColumns}
          aggregateFunction={aggregateFunction}
        />
      </PivotTableWrapper>
    </Styles>
  );
}
