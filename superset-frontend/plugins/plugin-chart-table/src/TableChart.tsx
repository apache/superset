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
  CSSProperties,
  useCallback,
  useLayoutEffect,
  useMemo,
  useState,
  MouseEvent,
  KeyboardEvent as ReactKeyboardEvent,
  useEffect,
  useRef,
} from 'react';

import {
  ColumnInstance,
  ColumnWithLooseAccessor,
  DefaultSortTypes,
  Row,
} from 'react-table';
import { extent as d3Extent, max as d3Max } from 'd3-array';
import cx from 'classnames';
import { colord, extend } from 'colord';
import namesPlugin from 'colord/plugins/names';
import {
  DataRecord,
  DataRecordValue,
  DTTM_ALIAS,
  ensureIsArray,
  getSelectedText,
  getTimeFormatterForGranularity,
  BinaryQueryObjectFilterClause,
  extractTextFromHTML,
  TimeGranularity,
  forceHexAlpha,
  DateWithFormatter,
} from '@superset-ui/core';
import {
  styled,
  css,
  useTheme,
  SupersetTheme,
} from '@apache-superset/core/theme';
import { t, tn } from '@apache-superset/core/translation';
import { GenericDataType } from '@apache-superset/core/common';
import {
  Input,
  Space,
  RawAntdSelect as Select,
  Dropdown,
  Tooltip,
} from '@superset-ui/core/components';
import {
  CaretUpOutlined,
  CaretDownOutlined,
  ColumnHeightOutlined,
  CheckOutlined,
  InfoCircleOutlined,
  DownOutlined,
  MinusCircleOutlined,
  PlusCircleOutlined,
  TableOutlined,
} from '@ant-design/icons';
import { isEmpty, debounce, isEqual } from 'lodash-es';
import {
  ColorFormatters,
  comparesNumerically,
  getTextColorForBackground,
  RenderFormattingIcon,
  ObjectFormattingEnum,
  ColorSchemeEnum,
  parseNumericValue,
} from '@superset-ui/chart-controls';
import {
  DataColumnMeta,
  SearchOption,
  SortByItem,
  TableChartTransformedProps,
} from './types';
import DataTable, {
  DataTableProps,
  SearchInputProps,
  SelectPageSizeRendererProps,
  SizeOption,
} from './DataTable';
import Styles from './Styles';
import { formatColumnValue } from './utils/formatValue';
import { PAGE_SIZE_OPTIONS, SERVER_PAGE_SIZE_OPTIONS } from './consts';
import { updateTableOwnState } from './DataTable/utils/externalAPIs';
import getScrollBarSize from './DataTable/utils/getScrollBarSize';
import {
  buildHeaderGroupRows,
  hasRenderableHeaderGroups,
  orderColumnsByHeaderGroups,
} from './utils/headerGroups';

type ValueRange = [number, number];

function getComparisonKeyPortion(key: string, label: string): string {
  return key.startsWith(label) ? key.substring(label.length) : key;
}

interface TableSize {
  width: number;
  height: number;
}

const getCrossFilterValue = (
  value: DataRecordValue,
  column: DataColumnMeta | undefined,
): DataRecordValue => {
  const input = value instanceof DateWithFormatter ? value.input : value;
  if (
    column?.dataType === GenericDataType.Temporal &&
    typeof input === 'string' &&
    input.trim() !== '' &&
    Number.isFinite(Number(input))
  ) {
    return Number(input);
  }
  if (value instanceof Date) {
    return value.getTime();
  }
  return value;
};

const ACTION_KEYS = {
  enter: 'Enter',
  spacebar: 'Spacebar',
  space: ' ',
};

/**
 * Return sortType based on data type
 */
function getSortTypeByDataType(dataType: GenericDataType): DefaultSortTypes {
  if (dataType === GenericDataType.Temporal) {
    return 'datetime';
  }
  if (dataType === GenericDataType.String) {
    return 'alphanumeric';
  }
  return 'basic';
}

/**
 * Cell background width calculation for horizontal bar chart
 */
function cellWidth({
  value,
  valueRange,
  alignPositiveNegative,
}: {
  value: number;
  valueRange: ValueRange;
  alignPositiveNegative: boolean;
}) {
  const [minValue, maxValue] = valueRange;
  if (alignPositiveNegative) {
    const perc = Math.abs(Math.round((value / maxValue) * 100));
    return perc;
  }
  const posExtent = Math.abs(Math.max(maxValue, 0));
  const negExtent = Math.abs(Math.min(minValue, 0));
  const tot = posExtent + negExtent;
  const perc2 = Math.round((Math.abs(value) / tot) * 100);
  return perc2;
}

/**
 * Sanitize a column identifier for use in HTML id attributes and CSS selectors.
 * Replaces characters that are invalid in CSS selectors with safe alternatives.
 *
 * Note: The returned value should be prefixed with a string (e.g., "header-")
 * to ensure it forms a valid HTML ID (IDs cannot start with a digit).
 *
 * Exported for testing.
 */
export function sanitizeHeaderId(columnId: string): string {
  return (
    columnId
      // Semantic replacements first: preserve meaning in IDs for readability
      // (e.g., '%pct_nice' → 'percentpct_nice' instead of '_pct_nice')
      .replace(/%/g, 'percent')
      .replace(/#/g, 'hash')
      .replace(/△/g, 'delta')
      // Generic sanitization for remaining special characters
      .replace(/\s+/g, '_')
      .replace(/[^\p{L}\p{M}\p{N}_-]/gu, '_')
      .replace(/_+/g, '_') // Collapse consecutive underscores
      .replace(/^_+|_+$/g, '') // Trim leading/trailing underscores
  );
}

/**
 * Cell left margin (offset) calculation for horizontal bar chart elements
 * when alignPositiveNegative is not set
 */
function cellOffset({
  value,
  valueRange,
  alignPositiveNegative,
}: {
  value: number;
  valueRange: ValueRange;
  alignPositiveNegative: boolean;
}) {
  if (alignPositiveNegative) {
    return 0;
  }
  const [minValue, maxValue] = valueRange;
  const posExtent = Math.abs(Math.max(maxValue, 0));
  const negExtent = Math.abs(Math.min(minValue, 0));
  const tot = posExtent + negExtent;
  return Math.round((Math.min(negExtent + value, negExtent) / tot) * 100);
}

// Theme tokens may be named CSS colors
extend([namesPlugin]);

// 0x50 / 0xff, the tint the `${color}50` hex suffix gave
const CELL_BAR_ALPHA = 0x50 / 0xff;

/**
 * Cell background color calculation for horizontal bar chart
 */
function cellBackground({
  value,
  colorPositiveNegative = false,
  theme,
}: {
  value: number;
  colorPositiveNegative: boolean;
  theme: SupersetTheme;
}) {
  if (!colorPositiveNegative) {
    return `${theme.colorFill}`;
  }

  // colord accepts any CSS color token, where a hex alpha suffix needs a
  // 6-digit hex.
  return colord(value < 0 ? theme.colorError : theme.colorSuccess)
    .alpha(CELL_BAR_ALPHA)
    .toRgbString();
}

function SortIcon<D extends object>({ column }: { column: ColumnInstance<D> }) {
  const { isSorted, isSortedDesc } = column;
  let sortIcon = <ColumnHeightOutlined />;
  if (isSorted) {
    sortIcon = isSortedDesc ? <CaretDownOutlined /> : <CaretUpOutlined />;
  }
  return sortIcon;
}

/**
 * Label that is visually hidden but accessible
 */
const FormattingIconWrapper = styled.span`
  display: inline-flex;
  vertical-align: middle;
  margin: 0 ${({ theme }) => theme.sizeUnit}px;
`;

const VisuallyHidden = styled.label`
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border: 0;
`;

/**
 * The bar a cell draws for a CELL_BAR rule, or for the global cell-bar toggle.
 *
 * Its geometry arrives as transient props rather than an inline `style` so
 * that the `cell-bar` classes stay meaningful: an inline style outranks every
 * stylesheet, which would make saved dashboard CSS such as
 * `.cell-bar.positive { background-color: red; }` stop working. Interpolating
 * the values into a rule keeps them overridable and still leaves a test able
 * to read the width back.
 */
const StyledCellBar = styled.div<{
  $width?: string;
  $left?: string;
  $backgroundColor?: string;
}>`
  position: absolute;
  height: 100%;
  display: block;
  top: 0;
  ${p => (p.$width === undefined ? '' : `width: ${p.$width};`)}
  ${p => (p.$left === undefined ? '' : `left: ${p.$left};`)}
  ${p =>
    p.$backgroundColor === undefined
      ? ''
      : `background-color: ${p.$backgroundColor};`}
`;

function SearchInput({
  count,
  value,
  onChange,
  onBlur,
  onCompositionStart,
  onCompositionEnd,
  inputRef,
}: SearchInputProps) {
  return (
    <Space direction="vertical" size={4} className="dt-global-filter">
      <span aria-hidden="true">{t('Search')}</span>
      <Input
        aria-label={tn('Search %s record', 'Search %s records', count, count)}
        placeholder={tn('%s record...', '%s records...', count, count)}
        value={value}
        size="small"
        onChange={onChange}
        onBlur={onBlur}
        onCompositionStart={onCompositionStart}
        onCompositionEnd={onCompositionEnd}
        ref={inputRef}
      />
    </Space>
  );
}

function SelectPageSize({
  options,
  current,
  onChange,
}: SelectPageSizeRendererProps) {
  const { Option } = Select;

  return (
    <Space direction="vertical" size={4} className="dt-select-page-size">
      <VisuallyHidden htmlFor="pageSizeSelect">
        {t('Select page size')}
      </VisuallyHidden>
      {t('Entries per page')}
      <Select<number>
        id="pageSizeSelect"
        value={current}
        onChange={value => onChange(value)}
        size="small"
        css={(theme: SupersetTheme) => css`
          width: ${theme.sizeUnit * 30}px;
        `}
        aria-label={t('Show entries per page')}
      >
        {options.map(option => {
          const [size, text] = Array.isArray(option)
            ? option
            : [option, option];
          return (
            <Option key={size} value={Number(size)}>
              {text}
            </Option>
          );
        })}
      </Select>
    </Space>
  );
}

const getNoResultsMessage = (filter: string) =>
  filter ? t('No matching records found') : t('No records found');

/**
 * Calculates the inclusive/exclusive temporal range for a bucket.
 * standard SQL range pattern: [start, end)
 */
function getTimeRangeFromGranularity(
  startTime: Date,
  granularity: TimeGranularity,
): [Date, Date] {
  const time = startTime.getTime();
  const date = startTime.getUTCDate();
  const month = startTime.getUTCMonth();
  const year = startTime.getUTCFullYear();

  // Constants
  const MS_IN_SECOND = 1000;
  const MS_IN_MINUTE = 60 * MS_IN_SECOND;
  const MS_IN_HOUR = 60 * MS_IN_MINUTE;

  switch (granularity) {
    case TimeGranularity.SECOND:
      return [startTime, new Date(time + MS_IN_SECOND)];
    case TimeGranularity.FIVE_SECONDS:
      return [startTime, new Date(time + MS_IN_SECOND * 5)];
    case TimeGranularity.THIRTY_SECONDS:
      return [startTime, new Date(time + MS_IN_SECOND * 30)];
    case TimeGranularity.MINUTE:
      return [startTime, new Date(time + MS_IN_MINUTE)];
    case TimeGranularity.FIVE_MINUTES:
      return [startTime, new Date(time + MS_IN_MINUTE * 5)];
    case TimeGranularity.TEN_MINUTES:
      return [startTime, new Date(time + MS_IN_MINUTE * 10)];
    case TimeGranularity.FIFTEEN_MINUTES:
      return [startTime, new Date(time + MS_IN_MINUTE * 15)];
    case TimeGranularity.HALF_HOUR:
    case TimeGranularity.THIRTY_MINUTES:
      return [startTime, new Date(time + MS_IN_MINUTE * 30)];
    case TimeGranularity.SIX_HOURS:
      return [startTime, new Date(time + MS_IN_HOUR * 6)];
    case TimeGranularity.HOUR:
      return [startTime, new Date(time + MS_IN_HOUR)];
    case TimeGranularity.DAY:
    case TimeGranularity.DATE:
      return [startTime, new Date(Date.UTC(year, month, date + 1))];
    case TimeGranularity.WEEK:
    case TimeGranularity.WEEK_STARTING_SUNDAY:
    case TimeGranularity.WEEK_STARTING_MONDAY:
      return [startTime, new Date(Date.UTC(year, month, date + 7))];
    case TimeGranularity.WEEK_ENDING_SATURDAY:
    case TimeGranularity.WEEK_ENDING_SUNDAY:
      // Week-ending buckets are labeled by the bucket's final day.
      return [
        new Date(Date.UTC(year, month, date - 6)),
        new Date(Date.UTC(year, month, date + 1)),
      ];
    case TimeGranularity.MONTH:
      return [startTime, new Date(Date.UTC(year, month + 1, 1))];
    case TimeGranularity.QUARTER_YEAR:
    case TimeGranularity.QUARTER:
      return [
        startTime,
        new Date(Date.UTC(year, Math.floor(month / 3) * 3 + 3, 1)),
      ];
    case TimeGranularity.YEAR:
      return [startTime, new Date(Date.UTC(year + 1, 0, 1))];
    default:
      return [startTime, new Date(Date.UTC(year, month, date + 1))];
  }
}

function SummaryValue({
  column,
  value,
  allowRenderHtml,
}: {
  column: DataColumnMeta;
  value: DataRecordValue;
  allowRenderHtml: boolean;
}) {
  const [isHtml, text] = formatColumnValue(column, value);
  if (isHtml && allowRenderHtml) {
    return (
      <strong
        // Safe: HTML is sanitized via formatColumnValue
        // eslint-disable-next-line react/no-danger
        dangerouslySetInnerHTML={{ __html: text }}
      />
    );
  }
  return <strong>{text}</strong>;
}

export default function TableChart<D extends DataRecord = DataRecord>(
  props: TableChartTransformedProps<D> & {
    sticky?: DataTableProps<D>['sticky'];
  },
) {
  const {
    timeGrain,
    timeGrainColumns = [],
    height,
    width,
    data,
    paginationQuery,
    totals,
    isRawRecords,
    rowCount = 0,
    columns: columnsMeta,
    alignPositiveNegative: defaultAlignPN = false,
    colorPositiveNegative: defaultColorPN = false,
    includeSearch = false,
    pageSize = 0,
    serverPagination = false,
    serverPaginationData,
    setDataMask,
    chartState,
    onChartStateChange,
    showCellBars = true,
    sortDesc = false,
    filters,
    sticky = true, // whether to use sticky header
    columnColorFormatters,
    columnIconFormatters,
    allowRearrangeColumns = false,
    allowRenderHtml = true,
    onContextMenu,
    emitCrossFilters,
    isUsingTimeComparison,
    headerGroups = [],
    basicColorFormatters,
    basicColorColumnFormatters,
    hasServerPageLengthChanged,
    serverPageLength,
    slice_id,
    columnLabelToNameMap = {},
  } = props;

  const timeGrainColumnSet = useMemo(
    () => new Set(timeGrainColumns),
    [timeGrainColumns],
  );
  const getAppliedTimeGrain = useCallback(
    (columnKey: string) => {
      const resolvedColumn = columnLabelToNameMap[columnKey] ?? columnKey;
      return !isRawRecords &&
        timeGrain &&
        (resolvedColumn === DTTM_ALIAS ||
          timeGrainColumnSet.has(resolvedColumn))
        ? timeGrain
        : undefined;
    },
    [columnLabelToNameMap, isRawRecords, timeGrain, timeGrainColumnSet],
  );

  const comparisonColumns = useMemo(
    () => [
      { key: 'all', label: t('Display all') },
      { key: '#', label: '#' },
      { key: '△', label: '△' },
      { key: '%', label: '%' },
    ],
    [],
  );

  const timestampFormatter = useCallback(
    (value: DataRecordValue) =>
      isRawRecords
        ? String(value ?? '')
        : getTimeFormatterForGranularity(timeGrain)(
            value as number | Date | null | undefined,
          ),
    [timeGrain, isRawRecords],
  );
  const [tableSize, setTableSize] = useState<TableSize>({
    width: 0,
    height: 0,
  });
  // keep track of whether column order changed, so that column widths can too
  const [columnOrderToggle, setColumnOrderToggle] = useState(false);
  const [showComparisonDropdown, setShowComparisonDropdown] = useState(false);
  const [selectedComparisonColumns, setSelectedComparisonColumns] = useState([
    comparisonColumns[0].key,
  ]);
  const [hideComparisonKeys, setHideComparisonKeys] = useState<string[]>([]);
  // recalculated totals to display when the search filter is applied (client-side pagination)
  const [displayedTotals, setDisplayedTotals] = useState<D | undefined>(totals);
  const theme = useTheme();

  useEffect(() => {
    setDisplayedTotals(totals);
  }, [totals]);

  // only take relevant page size options
  const pageSizeOptions = useMemo(() => {
    const getServerPagination = (n: number) => n <= rowCount;
    const baseOptions = (
      serverPagination ? SERVER_PAGE_SIZE_OPTIONS : PAGE_SIZE_OPTIONS
    ) as SizeOption[];
    const options = baseOptions.filter(([n]) =>
      serverPagination ? getServerPagination(n) : n <= 2 * data.length,
    );

    if (serverPagination && serverPageLength) {
      if (!options.some(([n]) => n === serverPageLength)) {
        const optionInBase = baseOptions.find(([n]) => n === serverPageLength);
        options.push(
          optionInBase || [serverPageLength, String(serverPageLength)],
        );
      }
    }

    // Remove duplicates and sort ascending
    const uniqueOptions = Array.from(
      new Map(options.map(opt => [opt[0], opt])).values(),
    );
    return uniqueOptions.sort((a, b) => a[0] - b[0]);
  }, [data.length, rowCount, serverPagination, serverPageLength]);

  const getValueRange = useCallback(
    function getValueRange(
      key: string,
      alignPositiveNegative: boolean,
      coerceNumeric = false,
    ) {
      const nums = data
        ?.map(row => row?.[key])
        .map(value => (coerceNumeric ? parseNumericValue(value) : value))
        .filter(value => typeof value === 'number') as number[];
      if (nums.length > 0) {
        return (
          alignPositiveNegative
            ? [0, d3Max(nums.map(Math.abs))]
            : d3Extent(nums)
        ) as ValueRange;
      }
      return null;
    },
    [data],
  );

  const isActiveFilterValue = useCallback(
    function isActiveFilterValue(key: string, val: DataRecordValue) {
      if (!filters || !filters[key]) return false;
      return filters[key].some(filterVal => {
        if (filterVal === val) return true;
        // DateWithFormatter extends Date — compare by time value
        // since memoization cache misses can create new instances
        if (filterVal instanceof Date && val instanceof Date) {
          return filterVal.getTime() === val.getTime();
        }
        return false;
      });
    },
    [filters],
  );

  const getCrossFilterDataMask = useCallback(
    (key: string, value: DataRecordValue) => {
      let updatedFilters = { ...filters };
      if (filters && isActiveFilterValue(key, value)) {
        updatedFilters = {};
      } else {
        updatedFilters = {
          [key]: [value],
        };
      }
      if (
        Array.isArray(updatedFilters[key]) &&
        updatedFilters[key].length === 0
      ) {
        delete updatedFilters[key];
      }

      const groupBy = Object.keys(updatedFilters);
      const groupByValues = Object.values(updatedFilters);
      const labelElements: string[] = [];
      groupBy.forEach(col => {
        const isTimestamp = col === DTTM_ALIAS;
        const filterValues = ensureIsArray(updatedFilters?.[col]);
        if (filterValues.length) {
          const valueLabels = filterValues.map(value =>
            isTimestamp ? timestampFormatter(value) : value,
          );
          labelElements.push(`${valueLabels.join(', ')}`);
        }
      });

      return {
        dataMask: {
          extraFormData: {
            filters:
              groupBy.length === 0
                ? []
                : groupBy.map(col => {
                    // Resolve adhoc column labels back to original column names
                    // so that cross-filters work on the receiving chart
                    const resolvedCol = columnLabelToNameMap[col] ?? col;
                    const val = ensureIsArray(updatedFilters?.[col]);
                    const column = columnsMeta.find(
                      columnMeta => columnMeta.key === col,
                    );
                    if (
                      !val.length ||
                      val[0] === null ||
                      (val[0] instanceof DateWithFormatter &&
                        val[0].input === null)
                    )
                      return {
                        col: resolvedCol,
                        op: 'IS NULL' as const,
                      };
                    const grain = getAppliedTimeGrain(resolvedCol);
                    return {
                      col: resolvedCol,
                      op: 'IN' as const,
                      val: val.map(el => getCrossFilterValue(el!, column)),
                      ...(grain ? { grain } : {}),
                    };
                  }),
          },
          filterState: {
            label: labelElements.join(', '),
            value: groupByValues.length ? groupByValues : null,
            filters:
              updatedFilters && Object.keys(updatedFilters).length
                ? updatedFilters
                : null,
          },
        },
        isCurrentValueSelected: isActiveFilterValue(key, value),
      };
    },
    [
      filters,
      isActiveFilterValue,
      timestampFormatter,
      timeGrain,
      columnLabelToNameMap,
      columnsMeta,
      getAppliedTimeGrain,
    ],
  );

  const toggleFilter = useCallback(
    function toggleFilter(key: string, val: DataRecordValue) {
      if (!emitCrossFilters) {
        return;
      }
      setDataMask(getCrossFilterDataMask(key, val).dataMask);
    },
    [emitCrossFilters, getCrossFilterDataMask, setDataMask],
  );

  const getSharedStyle = useCallback(
    (column: DataColumnMeta): CSSProperties => {
      const { isNumeric, config = {} } = column;
      const textAlign =
        config.horizontalAlign ||
        (isNumeric && !isUsingTimeComparison ? 'right' : 'left');
      return {
        textAlign,
      };
    },
    [isUsingTimeComparison],
  );

  const comparisonLabels = useMemo(() => [t('Main'), '#', '△', '%'], []);

  const filteredColumnsMeta = useMemo(() => {
    if (!isUsingTimeComparison) {
      return columnsMeta;
    }
    const allColumns = comparisonColumns[0].key;
    const [main] = comparisonLabels;
    const showAllColumns = selectedComparisonColumns.includes(allColumns);

    return columnsMeta.filter(({ label, key }) => {
      // Extract the key portion after the space, assuming the format is always "label key"
      const keyPortion = getComparisonKeyPortion(key, label);
      const isKeyHidded = hideComparisonKeys.includes(keyPortion);
      const isLableMain = label === main;

      return (
        isLableMain ||
        (!isKeyHidded &&
          (!comparisonLabels.includes(label) ||
            showAllColumns ||
            selectedComparisonColumns.includes(label)))
      );
    });
  }, [
    columnsMeta,
    comparisonColumns,
    comparisonLabels,
    isUsingTimeComparison,
    hideComparisonKeys,
    selectedComparisonColumns,
  ]);

  const handleContextMenu = useMemo(() => {
    if (onContextMenu && !isRawRecords) {
      return (
        value: D,
        cellPoint: {
          key: string;
          value: DataRecordValue;
          isMetric?: boolean;
        },
        clientX: number,
        clientY: number,
      ) => {
        const drillToDetailFilters: BinaryQueryObjectFilterClause[] = [];
        const grain = getAppliedTimeGrain(cellPoint.key);
        const isNullCellValue =
          cellPoint.value == null ||
          (cellPoint.value instanceof DateWithFormatter &&
            cellPoint.value.input == null);
        filteredColumnsMeta.forEach(col => {
          if (!col.isMetric) {
            const dataRecordValue = value[col.key];

            // FIX: Explicitly handle NULL values for temporal and non-temporal columns
            // DateWithFormatter objects wrap nulls, so we must check both
            if (
              dataRecordValue == null ||
              (dataRecordValue instanceof DateWithFormatter &&
                dataRecordValue.input == null)
            ) {
              drillToDetailFilters.push({
                col: col.key,
                op: 'IS NULL' as any,
                val: null,
              });
            } else if (col.dataType === GenericDataType.Temporal && timeGrain) {
              const startTime =
                dataRecordValue instanceof Date
                  ? dataRecordValue
                  : new Date(dataRecordValue as string | number);

              const [rangeStartTime, rangeEndTime] =
                getTimeRangeFromGranularity(startTime, timeGrain);
              const timeRangeValue = `${rangeStartTime.toISOString()} : ${rangeEndTime.toISOString()}`;

              drillToDetailFilters.push({
                col: col.key,
                op: 'TEMPORAL_RANGE',
                val: timeRangeValue,
                grain: timeGrain,
                formattedVal: formatColumnValue(col, dataRecordValue)[1],
              });
            } else {
              // Non-temporal columns use exact match
              const sanitizedValue = extractTextFromHTML(dataRecordValue);
              drillToDetailFilters.push({
                col: col.key,
                op: '==',
                val: sanitizedValue as string | number | boolean,
                formattedVal: formatColumnValue(col, sanitizedValue)[1],
              });
            }
          }
        });
        onContextMenu(clientX, clientY, {
          drillToDetail: drillToDetailFilters,
          crossFilter: cellPoint.isMetric
            ? undefined
            : getCrossFilterDataMask(cellPoint.key, cellPoint.value),
          drillBy: cellPoint.isMetric
            ? undefined
            : {
                filters: [
                  {
                    col: cellPoint.key,
                    op: (isNullCellValue ? 'IS NULL' : '==') as any,
                    val: extractTextFromHTML(cellPoint.value),
                    ...(grain && !isNullCellValue ? { grain } : {}),
                  },
                ],
                groupbyFieldName: 'groupby',
              },
        });
      };
    }
    return undefined;
  }, [
    onContextMenu,
    isRawRecords,
    filteredColumnsMeta,
    getCrossFilterDataMask,
    timeGrain,
    getAppliedTimeGrain,
  ]);

  const getHeaderColumns = useCallback(
    (columnsMeta: DataColumnMeta[], enableTimeComparison?: boolean) => {
      const resultMap: Record<string, number[]> = {};

      if (!enableTimeComparison) {
        return resultMap;
      }

      columnsMeta.forEach((element, index) => {
        // Check if element's label is one of the comparison labels
        if (comparisonLabels.includes(element.label)) {
          // Extract the key portion after the space, assuming the format is always "label key"
          const keyPortion = getComparisonKeyPortion(
            element.key,
            element.label,
          );

          // If the key portion is not in the map, initialize it with the current index
          if (!resultMap[keyPortion]) {
            resultMap[keyPortion] = [index];
          } else {
            // Add the index to the existing array
            resultMap[keyPortion].push(index);
          }
        }
      });

      return resultMap;
    },
    [comparisonLabels],
  );

  const renderTimeComparisonDropdown = (): JSX.Element => {
    const allKey = comparisonColumns[0].key;
    const handleOnClick = (data: any) => {
      const { key } = data;
      // Toggle 'All' key selection
      if (key === allKey) {
        setSelectedComparisonColumns([allKey]);
      } else if (selectedComparisonColumns.includes(allKey)) {
        setSelectedComparisonColumns([key]);
      } else {
        // Toggle selection for other keys
        setSelectedComparisonColumns(
          selectedComparisonColumns.includes(key)
            ? selectedComparisonColumns.filter(k => k !== key) // Deselect if already selected
            : [...selectedComparisonColumns, key],
        ); // Select if not already selected
      }
    };

    const handleOnBlur = () => {
      if (selectedComparisonColumns.length === 3) {
        setSelectedComparisonColumns([comparisonColumns[0].key]);
      }
    };

    return (
      <Dropdown
        placement="bottomRight"
        open={showComparisonDropdown}
        onOpenChange={(flag: boolean) => {
          setShowComparisonDropdown(flag);
        }}
        menu={{
          multiple: true,
          onClick: handleOnClick,
          onBlur: handleOnBlur,
          selectedKeys: selectedComparisonColumns,
          items: [
            {
              key: 'all',
              label: (
                <div
                  css={css`
                    max-width: 242px;
                    padding: 0 ${theme.sizeUnit * 2}px;
                    color: ${theme.colorText};
                    font-size: ${theme.fontSizeSM}px;
                  `}
                >
                  {t(
                    'Select columns that will be displayed in the table. You can multiselect columns.',
                  )}
                </div>
              ),
              type: 'group',
              children: comparisonColumns.map(
                (column: { key: string; label: string }) => ({
                  key: column.key,
                  label: (
                    <>
                      <span
                        css={css`
                          color: ${theme.colorText};
                        `}
                      >
                        {column.label}
                      </span>
                      <span
                        css={css`
                          float: right;
                          font-size: ${theme.fontSizeSM}px;
                        `}
                      >
                        {selectedComparisonColumns.includes(column.key) && (
                          <CheckOutlined />
                        )}
                      </span>
                    </>
                  ),
                }),
              ),
            },
          ],
        }}
        trigger={['click']}
      >
        <span>
          <TableOutlined /> <DownOutlined />
        </span>
      </Dropdown>
    );
  };

  // Compute visible columns before groupHeaderColumns to ensure index consistency.
  // This filters out columns with config.visible === false.
  const { visibleColumnsMeta, hasHeaderGroups } = useMemo(() => {
    const visible = filteredColumnsMeta.filter(
      col => col.config?.visible !== false,
    );
    const hasGroups = hasRenderableHeaderGroups(headerGroups, visible);
    return {
      visibleColumnsMeta: hasGroups
        ? orderColumnsByHeaderGroups(visible, headerGroups)
        : visible,
      hasHeaderGroups: hasGroups,
    };
  }, [filteredColumnsMeta, headerGroups]);

  // Generate unique header IDs while preserving existing IDs when possible.
  const headerIds = useMemo(() => {
    const sanitizedIds = visibleColumnsMeta.map(column =>
      sanitizeHeaderId(column.originalLabel ?? column.key),
    );

    const counts = new Map<string, number>();

    sanitizedIds.forEach(id => {
      counts.set(id, (counts.get(id) ?? 0) + 1);
    });

    // Reserve all original IDs to prevent generated IDs from colliding
    // with another column's sanitized ID.
    const reservedIds = new Set(sanitizedIds);
    const assignedIds = new Set<string>();

    return sanitizedIds.map((id, index) => {
      if (counts.get(id) === 1) {
        assignedIds.add(id);
        return id;
      }

      let uniqueId = `${id}-${index}`;
      let suffix = 1;

      while (reservedIds.has(uniqueId) || assignedIds.has(uniqueId)) {
        uniqueId = `${id}-${index}-${suffix}`;
        suffix += 1;
      }

      assignedIds.add(uniqueId);
      return uniqueId;
    });
  }, [visibleColumnsMeta]);

  // Use visibleColumnsMeta for groupHeaderColumns to ensure indices match the actual
  // table columns. This fixes header misalignment when columns are filtered.
  const groupHeaderColumns = useMemo(
    () => getHeaderColumns(visibleColumnsMeta, isUsingTimeComparison),
    [visibleColumnsMeta, getHeaderColumns, isUsingTimeComparison],
  );

  const groupingHeaderRowStyles = css`
    th {
      border-right: 1px solid ${theme.colorSplit};
      text-align: center;
    }
    th:first-of-type {
      border-left: none;
    }
    th:last-child {
      border-right: none;
    }
  `;

  const multiLevelHeaderRowStyles = css`
    th {
      border-right: 1px solid ${theme.colorSplit};
    }
    th:first-of-type {
      border-left: none;
    }
    th[data-dimension-separator='true'] {
      border-right: 2px solid ${theme.colorSplit};
    }
    th[data-last-column='true'] {
      border-right: none;
    }
  `;

  const getComparisonToggleKey = (
    spanColumns: DataColumnMeta[],
  ): string | undefined => {
    const comparisonCols = spanColumns.filter(col =>
      comparisonLabels.includes(col.label),
    );
    if (comparisonCols.length === 0) {
      return undefined;
    }
    const keyPortion = getComparisonKeyPortion(
      comparisonCols[0].key,
      comparisonCols[0].label,
    );
    return comparisonCols.every(
      col => getComparisonKeyPortion(col.key, col.label) === keyPortion,
    )
      ? keyPortion
      : undefined;
  };

  const renderComparisonToggle = (comparisonKey: string) => (
    <span
      css={css`
        float: right;
        & svg {
          color: ${theme.colorIcon} !important;
        }
      `}
    >
      {hideComparisonKeys.includes(comparisonKey) ? (
        <PlusCircleOutlined
          onClick={() =>
            setHideComparisonKeys(
              hideComparisonKeys.filter(k => k !== comparisonKey),
            )
          }
        />
      ) : (
        <MinusCircleOutlined
          onClick={() =>
            setHideComparisonKeys([...hideComparisonKeys, comparisonKey])
          }
        />
      )}
    </span>
  );

  const renderMultiLevelHeaders = (): JSX.Element => {
    const rows = buildHeaderGroupRows(
      headerGroups,
      visibleColumnsMeta.map(column => column.key),
    );
    return (
      <>
        {rows.map((row, rowIndex) => (
          <tr
            key={`multi-header-row-${rowIndex}`}
            css={multiLevelHeaderRowStyles}
          >
            {row.map(cell => {
              const lastColumn =
                visibleColumnsMeta[cell.columnIndex + cell.colSpan - 1];
              const hasDimensionSeparator = Boolean(
                lastColumn &&
                !lastColumn.isMetric &&
                !lastColumn.isPercentMetric,
              );
              const spanColumns = visibleColumnsMeta.slice(
                cell.columnIndex,
                cell.columnIndex + cell.colSpan,
              );
              const comparisonKey = cell.label
                ? getComparisonToggleKey(spanColumns)
                : undefined;
              return (
                <th
                  key={cell.key}
                  colSpan={cell.colSpan}
                  rowSpan={cell.rowSpan}
                  data-last-column={cell.isLastColumn || undefined}
                  data-dimension-separator={hasDimensionSeparator || undefined}
                  style={{
                    borderBottom: cell.label ? undefined : 0,
                    textAlign: cell.labelAlign ?? 'center',
                  }}
                >
                  {cell.label}
                  {comparisonKey ? renderComparisonToggle(comparisonKey) : null}
                </th>
              );
            })}
          </tr>
        ))}
      </>
    );
  };

  const renderGroupingHeaders = (): JSX.Element => {
    if (hasHeaderGroups) {
      return renderMultiLevelHeaders();
    }

    // TODO: Make use of ColumnGroup to render the aditional headers
    const headers: any = [];
    let currentColumnIndex = 0;

    // Sort entries by their first column index to ensure correct left-to-right order.
    // Object.entries() maintains insertion order, but when columns are filtered,
    // the first occurrence of each metric might not match the visual column order.
    const sortedEntries = Object.entries(groupHeaderColumns || {}).sort(
      (a, b) => a[1][0] - b[1][0],
    );

    sortedEntries.forEach(([key, value]) => {
      // Calculate the number of placeholder columns needed before the current header
      const [startPosition] = value;
      const colSpan = value.length;
      // Retrieve the originalLabel from the first column in this group.
      // Use visibleColumnsMeta to ensure consistent indexing with the actual table columns.
      const firstColumnInGroup = visibleColumnsMeta[startPosition];
      const originalLabel = firstColumnInGroup
        ? columnsMeta.find(col => col.key === firstColumnInGroup.key)
            ?.originalLabel || key
        : key;

      // Add placeholder <th> for columns before this header
      for (let i = currentColumnIndex; i < startPosition; i += 1) {
        headers.push(
          <th
            key={`placeholder-${i}`}
            style={{ borderBottom: 0 }}
            aria-label={`Header-${i}`}
          />,
        );
      }

      // Add the current header <th>
      headers.push(
        <th key={`header-${key}`} colSpan={colSpan} style={{ borderBottom: 0 }}>
          {originalLabel}
          {renderComparisonToggle(key)}
        </th>,
      );

      // Update the current column index
      currentColumnIndex = startPosition + colSpan;
    });

    return <tr css={groupingHeaderRowStyles}>{headers}</tr>;
  };

  const getColumnConfigs = useCallback(
    (
      column: DataColumnMeta,
      i: number,
    ): ColumnWithLooseAccessor<D> & {
      columnKey: string;
      columnLabel: string;
    } => {
      const {
        key,
        label: originalLabel,
        dataType,
        isMetric,
        isPercentMetric,
        config = {},
        description,
      } = column;
      const label = config.customColumnName || originalLabel;
      let displayLabel = label;

      const isComparisonColumn = ['#', '△', '%', t('Main')].includes(
        column.label,
      );

      // With server pagination the "#", "△" and "%" columns can't be sorted:
      // they are computed after the query runs, so the server can't order by
      // them. "Main" is the metric itself and sorts on the server as usual.
      // Only metric columns are comparison columns: a dimension can carry
      // one of these labels too, and it still sorts.
      const disableSortBy =
        serverPagination &&
        isUsingTimeComparison &&
        (isMetric || isPercentMetric) &&
        isComparisonColumn &&
        column.label !== t('Main');

      if (isComparisonColumn) {
        if (column.label === t('Main')) {
          displayLabel = config.customColumnName || column.originalLabel || '';
        } else if (config.customColumnName) {
          displayLabel =
            config.displayTypeIcon !== false
              ? `${column.label} ${config.customColumnName}`
              : config.customColumnName;
        } else if (config.displayTypeIcon === false) {
          displayLabel = '';
        }
      }

      const columnWidth = Number.isNaN(Number(config.columnWidth))
        ? config.columnWidth
        : Number(config.columnWidth);

      // inline style for both th and td cell
      const sharedStyle: CSSProperties = getSharedStyle(column);

      const alignPositiveNegative =
        config.alignPositiveNegative === undefined
          ? defaultAlignPN
          : config.alignPositiveNegative;
      const colorPositiveNegative =
        config.colorPositiveNegative === undefined
          ? defaultColorPN
          : config.colorPositiveNegative;

      const { truncateLongCells } = config;

      const hasColumnColorFormatters =
        Array.isArray(columnColorFormatters) &&
        columnColorFormatters.length > 0;

      const hasBasicColorFormatters =
        isUsingTimeComparison &&
        Array.isArray(basicColorFormatters) &&
        basicColorFormatters.length > 0;
      const generalShowCellBars =
        config.showCellBars === undefined ? showCellBars : config.showCellBars;
      // A Cell bar conditional-formatting rule must keep working even when the
      // generic "Show cell bars" toggle is off: the toggle controls the default
      // gradient, not whether an explicit formatter rule can draw its bar.
      const hasCellBarFormatter =
        hasColumnColorFormatters &&
        columnColorFormatters.some(
          formatter =>
            formatter.objectFormatting === ObjectFormattingEnum.CELL_BAR &&
            (formatter.columnFormatting
              ? formatter.columnFormatting === key
              : formatter.column === key),
        );
      // Render geometry parses numeric-looking strings, so the range has to be
      // built from the same values or a string cell gets a width measured
      // against a range that excluded it. Coercion is for columns the query
      // declares numeric, and for any column a cell-bar rule was pointed at:
      // a DECIMAL metric delivered as a string is a magnitude even where the
      // backend mis-reports its type, and it needs proportionally scaled bars
      // rather than a full-width band. A plain string column under the generic
      // toggle keeps its cells as they are — parsing "00123" gave an
      // identifier a bar, and with it the cross-filter click that the bar
      // overlay suppresses.
      const coerceNumericColumn =
        dataType === GenericDataType.Numeric || hasCellBarFormatter;
      // A time-comparison column paints its cells from the comparison colors, so
      // the generic bar must stay out of the way. An explicit CELL_BAR rule is
      // a separate instruction on the same cell, and it needs the same numbers
      // the renderer measures: with the range withheld it falls back to the
      // unscaled band, which draws every matching value as full width.
      const valueRange =
        (!hasBasicColorFormatters || hasCellBarFormatter) &&
        (generalShowCellBars || hasCellBarFormatter) &&
        (isMetric || isRawRecords || isPercentMetric || hasCellBarFormatter) &&
        getValueRange(key, alignPositiveNegative, coerceNumericColumn);

      let className = '';
      if (emitCrossFilters && !isMetric) {
        className += ' dt-is-filter';
      }

      if (!isMetric && !isPercentMetric) {
        className += ' right-border-only';
      } else if (comparisonLabels.includes(label)) {
        const groupinHeader = key.substring(label.length);
        const columnsUnderHeader = groupHeaderColumns[groupinHeader] || [];
        if (i === columnsUnderHeader[columnsUnderHeader.length - 1]) {
          className += ' right-border-only';
        }
      }

      // Use the precomputed unique header ID for this column.
      const headerId = headerIds[i];

      return {
        id: String(i), // to allow duplicate column keys
        // must use custom accessor to allow `.` in column names
        // typing is incorrect in current version of `@types/react-table`
        // so we ask TS not to check.
        columnKey: key,
        columnLabel: label,
        accessor: ((datum: D) => datum[key]) as never,
        Cell: ({ value, row }: { value: DataRecordValue; row: Row<D> }) => {
          const [isHtml, text] = formatColumnValue(column, value, row.original);
          const html = isHtml && allowRenderHtml ? { __html: text } : undefined;

          let backgroundColor;
          let color;
          let backgroundColorCellBar;
          let valueRangeFlag = true;
          let arrow = '';
          const originKey = column.key.substring(column.label.length).trim();
          // Cell bar geometry uses the numeric magnitude; string cells that
          // read as numbers ("1.00") still draw a bar, matching how the rule
          // engine treats them.
          const numericValue = parseNumericValue(value);
          if (!hasColumnColorFormatters && hasBasicColorFormatters) {
            backgroundColor =
              basicColorFormatters[row.index]?.[originKey]?.backgroundColor;
            arrow =
              column.label === comparisonLabels[0]
                ? basicColorFormatters[row.index]?.[originKey]?.mainArrow
                : '';
          }

          if (hasColumnColorFormatters) {
            const applyFormatter = (
              formatter: ColorFormatters[number],
              valueToFormat: any,
            ) => {
              const formatterResult = formatter.getColorFromRow
                ? formatter.getColorFromRow(row.original)
                : formatter.getColorFromValue(valueToFormat);
              if (!formatterResult) return;

              if (
                formatter.objectFormatting ===
                  ObjectFormattingEnum.TEXT_COLOR ||
                formatter.toTextColor
              ) {
                color = formatterResult;
              } else if (
                formatter.objectFormatting === ObjectFormattingEnum.CELL_BAR
              ) {
                backgroundColorCellBar = forceHexAlpha(formatterResult);
              } else {
                backgroundColor = formatterResult;
                valueRangeFlag = false;
              }
            };
            columnColorFormatters
              .filter(formatter => {
                if (formatter.columnFormatting) {
                  return formatter.columnFormatting === column.key;
                }
                return formatter.column === column.key;
              })
              .forEach(formatter => {
                let valueToFormat;
                if (formatter.columnFormatting) {
                  valueToFormat = row.original[formatter.column];
                } else {
                  valueToFormat = value;
                }
                // String cells that read as numbers ("1.00") must compare
                // numerically, or comparator rules like `= 1` never match. The
                // rule engine resolves its own bounds from the same decision,
                // so a text comparator — and any rule whose target the control
                // stored as text — keeps the string.
                if (
                  comparesNumerically(formatter) &&
                  valueToFormat !== null &&
                  valueToFormat !== undefined
                ) {
                  const coerced = parseNumericValue(valueToFormat);
                  if (coerced !== undefined) {
                    valueToFormat = coerced;
                  }
                }
                applyFormatter(formatter, valueToFormat);
              });

            columnColorFormatters
              .filter(
                formatter =>
                  formatter.columnFormatting ===
                  ObjectFormattingEnum.ENTIRE_ROW,
              )
              .forEach(formatter =>
                applyFormatter(formatter, row.original[formatter.column]),
              );
          }

          if (
            basicColorColumnFormatters &&
            basicColorColumnFormatters?.length > 0
          ) {
            backgroundColor =
              basicColorColumnFormatters[row.index]?.[column.key]
                ?.backgroundColor || backgroundColor;
            arrow =
              column.label === comparisonLabels[0]
                ? (basicColorColumnFormatters[row.index]?.[column.key]
                    ?.mainArrow ?? arrow)
                : '';
          }
          // Icon conditional formatting: icons for the rules that target this
          // column, placed before or after the value. Like the color path, an
          // entire-row rule shows its icon in every cell of the row.
          const renderIcons = (align: 'prefix' | 'suffix') =>
            (columnIconFormatters ?? [])
              .filter(formatter => {
                if (formatter.iconAlign !== align) return false;
                if (
                  formatter.columnFormatting === ObjectFormattingEnum.ENTIRE_ROW
                ) {
                  return true;
                }
                return (
                  (formatter.columnFormatting ?? formatter.column) ===
                  column.key
                );
              })
              .map((formatter, index) => {
                const icon = formatter.getIconFromRow
                  ? formatter.getIconFromRow(row.original)
                  : formatter.getIconFromValue(
                      (formatter.columnFormatting
                        ? row.original[formatter.column]
                        : value) as number | string | boolean | null,
                    );
                return icon ? (
                  <FormattingIconWrapper key={`${align}-${index}`}>
                    <RenderFormattingIcon icon={icon} />
                  </FormattingIconWrapper>
                ) : null;
              });
          const prefixIcons = renderIcons('prefix');
          const suffixIcons = renderIcons('suffix');
          const hasIcons = [...prefixIcons, ...suffixIcons].some(Boolean);
          const rowSurfaceColor =
            row.index % 2 === 0 ? theme.colorBgLayout : theme.colorBgBase;
          const resolvedTextColor = getTextColorForBackground(
            { backgroundColor, color },
            rowSurfaceColor,
          );
          const StyledCell = styled.td`
            text-align: ${sharedStyle.textAlign};
            white-space: ${value instanceof Date ? 'nowrap' : undefined};
            position: relative;
            font-weight: ${
              color ? `${theme.fontWeightBold}` : `${theme.fontWeightNormal}`
            };
            background: ${backgroundColor || undefined};
            padding-left: ${
              column.isChildColumn
                ? `${theme.sizeUnit * 5}px`
                : `${theme.sizeUnit}px`
            };
          `;

          // Whether this particular cell draws a bar. A CELL_BAR rule can match
          // some cells of a column and not others, so the bar — and with it the
          // click-to-filter suppression, which exists because the bar overlay
          // would swallow the click — has to be decided per cell rather than
          // from the column-wide valueRange. A rule that matches a cell with no
          // numeric reading (null, or text such as "N/A") has no magnitude to
          // draw, so it draws nothing rather than a full-width band.
          const cellBarRuleDraws =
            !!backgroundColorCellBar && numericValue !== undefined;
          const cellDrawsBar =
            (generalShowCellBars ? !!valueRange : false) || cellBarRuleDraws;

          // A styled component rather than the `css` prop or an inline
          // `style`: the `css` prop needs the emotion JSX pragma, which this
          // codebase's own Jest/Babel config does not wire up, and an inline
          // style would outrank every dashboard stylesheet. Both matter here —
          // the `cell-bar` classes exist precisely so saved custom CSS can
          // restyle the bar, and a `styled` div keeps that override working
          // while still emitting a real rule a test can read back.
          // A background rule paints the cell itself, so the bar the global
          // toggle would draw over that background is dropped. A CELL_BAR rule
          // matching the same cell is a separate instruction and keeps its own
          // geometry: clearing the flag for the background rule must not flatten
          // a cell bar into the full-width band, which would make every matching
          // value read as the same magnitude.
          const barHasGeometry =
            !!valueRange &&
            numericValue !== undefined &&
            (valueRangeFlag || !!backgroundColorCellBar);
          const barGeometry = barHasGeometry
            ? {
                width: `${cellWidth({
                  value: numericValue!,
                  valueRange: valueRange!,
                  alignPositiveNegative,
                })}%`,
                left: `${cellOffset({
                  value: numericValue!,
                  valueRange: valueRange!,
                  alignPositiveNegative,
                })}%`,
                backgroundColor:
                  backgroundColorCellBar ||
                  cellBackground({
                    value: numericValue!,
                    colorPositiveNegative,
                    theme,
                  }),
              }
            : cellBarRuleDraws
              ? {
                  width: '100%',
                  left: 0,
                  backgroundColor: backgroundColorCellBar,
                }
              : {};

          // Plain inline style (rather than the `css` prop) so the arrow's
          // color is guaranteed to apply regardless of whether the consuming
          // app's build wires up the emotion JSX pragma for the `css` prop --
          // notably, this codebase's own Jest/Babel config does not, which
          // silently no-ops any `css` prop on a plain DOM element.
          let arrowStyles: CSSProperties = {
            color:
              basicColorFormatters &&
              basicColorFormatters[row.index]?.[originKey]?.arrowColor ===
                ColorSchemeEnum.Green
                ? theme.colorSuccess
                : theme.colorError,
            marginRight: theme.sizeUnit,
          };

          if (
            basicColorColumnFormatters &&
            basicColorColumnFormatters?.length > 0
          ) {
            const columnArrowColor =
              basicColorColumnFormatters[row.index]?.[column.key]?.arrowColor;
            if (columnArrowColor) {
              arrowStyles = {
                color:
                  columnArrowColor === ColorSchemeEnum.Green
                    ? theme.colorSuccess
                    : theme.colorError,
                marginRight: theme.sizeUnit,
              };
            }
          }

          const cellProps = {
            'aria-labelledby': `header-${headerId}`,
            role: 'cell',
            // show raw number in title in case of numeric values
            title: typeof value === 'number' ? String(value) : undefined,
            onClick:
              emitCrossFilters && !cellDrawsBar && !isMetric
                ? () => {
                    const isFilterable = columnsMeta.find(
                      (cm: DataColumnMeta) => cm.key === key,
                    )?.isFilterable;
                    // allow selecting text in a cell
                    if (!getSelectedText() && isFilterable !== false) {
                      toggleFilter(key, value);
                    }
                  }
                : undefined,
            onContextMenu: (e: MouseEvent) => {
              if (handleContextMenu) {
                e.preventDefault();
                e.stopPropagation();
                handleContextMenu(
                  row.original,
                  { key, value, isMetric },
                  e.nativeEvent.clientX,
                  e.nativeEvent.clientY,
                );
              }
            },
            className: [
              className,
              value == null ||
              (value instanceof DateWithFormatter && value.input == null)
                ? 'dt-is-null'
                : '',
              isActiveFilterValue(key, value) ? ' dt-is-active-filter' : '',
            ].join(' '),
            style: resolvedTextColor
              ? ({ color: resolvedTextColor } as CSSProperties)
              : undefined,
            tabIndex: 0,
          };
          if (html) {
            if (truncateLongCells) {
              return (
                <StyledCell {...cellProps}>
                  {hasIcons ? (
                    <div
                      className="dt-truncate-cell"
                      style={columnWidth ? { width: columnWidth } : undefined}
                    >
                      {prefixIcons}
                      <span
                        // Safe: HTML is sanitized via formatColumnValue
                        // eslint-disable-next-line react/no-danger
                        dangerouslySetInnerHTML={html}
                      />
                      {suffixIcons}
                    </div>
                  ) : (
                    <div
                      className="dt-truncate-cell"
                      style={columnWidth ? { width: columnWidth } : undefined}
                      // Safe: HTML is sanitized via formatColumnValue
                      // eslint-disable-next-line react/no-danger
                      dangerouslySetInnerHTML={html}
                    />
                  )}
                </StyledCell>
              );
            }
            if (hasIcons) {
              return (
                <StyledCell {...cellProps}>
                  {prefixIcons}
                  <span
                    // Safe: HTML is sanitized via formatColumnValue
                    // eslint-disable-next-line react/no-danger
                    dangerouslySetInnerHTML={html}
                  />
                  {suffixIcons}
                </StyledCell>
              );
            }
            // Safe: HTML is sanitized via formatColumnValue
            // eslint-disable-next-line react/no-danger
            return <StyledCell {...cellProps} dangerouslySetInnerHTML={html} />;
          }
          // If cellProps renders textContent already, then we don't have to
          // render `Cell`. This saves some time for large tables.
          return (
            <StyledCell {...cellProps}>
              {cellDrawsBar ? (
                <StyledCellBar
                  /* The following classes are added to support custom CSS styling */
                  className={cx(
                    'cell-bar',
                    numericValue !== undefined && numericValue < 0
                      ? 'negative'
                      : 'positive',
                  )}
                  $width={barGeometry.width}
                  $left={
                    barGeometry.left === undefined
                      ? undefined
                      : String(barGeometry.left)
                  }
                  $backgroundColor={barGeometry.backgroundColor}
                  role="presentation"
                />
              ) : null}
              {truncateLongCells ? (
                <div
                  className="dt-truncate-cell"
                  style={columnWidth ? { width: columnWidth } : undefined}
                >
                  {arrow && <span style={arrowStyles}>{arrow}</span>}
                  {prefixIcons}
                  {text}
                  {suffixIcons}
                </div>
              ) : (
                <>
                  {arrow && <span style={arrowStyles}>{arrow}</span>}
                  {prefixIcons}
                  {text}
                  {suffixIcons}
                </>
              )}
            </StyledCell>
          );
        },
        Header: ({ column: col, onClick, style, onDragStart, onDrop }) => (
          <th
            id={`header-${headerId}`}
            title={
              description ||
              (col.canSort
                ? t('Shift + Click to sort by multiple columns')
                : undefined)
            }
            className={[className, col.isSorted ? 'is-sorted' : ''].join(' ')}
            style={{
              ...sharedStyle,
              ...style,
            }}
            onKeyDown={(e: ReactKeyboardEvent<HTMLElement>) => {
              // programatically sort column on keypress
              if (col.canSort && Object.values(ACTION_KEYS).includes(e.key)) {
                col.toggleSortBy();
              }
            }}
            onClick={onClick}
            data-column-name={col.id}
            {...(allowRearrangeColumns && {
              draggable: 'true',
              onDragStart,
              onDragOver: e => e.preventDefault(),
              onDragEnter: e => e.preventDefault(),
              onDrop,
            })}
            tabIndex={0}
          >
            {/* can't use `columnWidth &&` because it may also be zero */}
            {config.columnWidth ? (
              // column width hint
              <div
                style={{
                  width: columnWidth,
                  height: 0.01,
                }}
              />
            ) : null}
            <div
              data-column-name={col.id}
              css={{
                display: 'inline-flex',
                alignItems: 'flex-end',
              }}
            >
              <span data-column-name={col.id}>{displayLabel}</span>
              {col.canSort && <SortIcon column={col} />}
            </div>
          </th>
        ),

        Footer: displayedTotals ? (
          i === 0 ? (
            <th key={`footer-summary-${i}`}>
              <div
                css={css`
                  display: flex;
                  align-items: center;
                  & svg {
                    margin-left: ${theme.sizeUnit}px;
                    color: ${theme.colorBorder} !important;
                  }
                `}
              >
                {t('Summary')}
                <Tooltip
                  overlay={t(
                    'Show total aggregations of selected metrics. Note that row limit does not apply to the result.',
                  )}
                >
                  <InfoCircleOutlined />
                </Tooltip>
              </div>
            </th>
          ) : (
            <td key={`footer-total-${i}`} style={sharedStyle}>
              <SummaryValue
                column={column}
                value={displayedTotals[key]}
                allowRenderHtml={allowRenderHtml}
              />
            </td>
          )
        ) : undefined,
        sortDescFirst: sortDesc,
        disableSortBy,
        // Metrics and percent metrics always have numeric values; use numeric sort
        // even if the backend reports the column type as String.
        sortType:
          isMetric || isPercentMetric
            ? 'basic'
            : getSortTypeByDataType(dataType),
      };
    },
    [
      headerIds,
      getSharedStyle,
      defaultAlignPN,
      defaultColorPN,
      columnColorFormatters,
      columnIconFormatters,
      isUsingTimeComparison,
      basicColorFormatters,
      showCellBars,
      isRawRecords,
      getValueRange,
      emitCrossFilters,
      comparisonLabels,
      displayedTotals,
      theme,
      sortDesc,
      groupHeaderColumns,
      allowRenderHtml,
      basicColorColumnFormatters,
      isActiveFilterValue,
      toggleFilter,
      handleContextMenu,
      allowRearrangeColumns,
      serverPagination,
    ],
  );

  const columns = useMemo(
    () => visibleColumnsMeta.map(getColumnConfigs),
    [visibleColumnsMeta, getColumnConfigs],
  );

  const [searchOptions, setSearchOptions] = useState<SearchOption[]>([]);

  const handleFilteredDataChange = useCallback(
    (rows: Row<D>[], searchText?: string) => {
      if (!totals || serverPagination) {
        return;
      }

      if (!searchText?.trim()) {
        setDisplayedTotals(totals);
        return;
      }

      const updatedTotals: Record<string, DataRecordValue> = { ...totals };

      filteredColumnsMeta.forEach(column => {
        if (column.isMetric || column.isPercentMetric) {
          const aggregatedValue = rows.reduce<number>((acc, row) => {
            const rawValue = row.original?.[column.key];
            const numValue = Number(String(rawValue ?? '').replace(/,/g, ''));
            return Number.isFinite(numValue) ? acc + numValue : acc;
          }, 0);

          updatedTotals[column.key] = aggregatedValue;
        }
      });

      setDisplayedTotals(updatedTotals as D);
    },
    [filteredColumnsMeta, serverPagination, totals],
  );

  useEffect(() => {
    const options = (
      columns as unknown as ColumnWithLooseAccessor &
        {
          columnKey: string;
          columnLabel: string;
          sortType?: string;
        }[]
    )
      .filter(col => col?.sortType === 'alphanumeric')
      .map(column => ({
        value: column.columnKey,
        label: column.columnLabel,
      }));

    if (!isEqual(options, searchOptions)) {
      setSearchOptions(options || []);
    }
  }, [columns, searchOptions]);

  const handleServerPaginationChange = useCallback(
    (pageNumber: number, pageSize: number) => {
      const modifiedOwnState = {
        ...serverPaginationData,
        currentPage: pageNumber,
        pageSize,
      };
      updateTableOwnState(setDataMask, modifiedOwnState);
    },
    [serverPaginationData, setDataMask],
  );

  useEffect(() => {
    if (hasServerPageLengthChanged) {
      const modifiedOwnState = {
        ...serverPaginationData,
        currentPage: 0,
        pageSize: serverPageLength,
      };
      updateTableOwnState(setDataMask, modifiedOwnState);
    }
  }, [
    hasServerPageLengthChanged,
    serverPageLength,
    serverPaginationData,
    setDataMask,
  ]);

  const handleSizeChange = useCallback(
    ({ width, height }: { width: number; height: number }) => {
      setTableSize({ width, height });
    },
    [],
  );

  useLayoutEffect(() => {
    // After initial load the table should resize only when the new sizes
    // Are not only scrollbar updates, otherwise, the table would twitch
    const scrollBarSize = getScrollBarSize();
    const { width: tableWidth, height: tableHeight } = tableSize;
    // Table is increasing its original size
    if (
      width - tableWidth > scrollBarSize ||
      height - tableHeight > scrollBarSize
    ) {
      handleSizeChange({
        width: width - scrollBarSize,
        height: height - scrollBarSize,
      });
    } else if (
      tableWidth - width > scrollBarSize ||
      tableHeight - height > scrollBarSize
    ) {
      // Table is decreasing its original size
      handleSizeChange({
        width,
        height,
      });
    }
  }, [width, height, handleSizeChange, tableSize]);

  const { width: widthFromState, height: heightFromState } = tableSize;

  // react-table ids depend on the column position, so look them up by key
  const savedSortBy = useMemo<SortByItem[]>(() => {
    const sortBy = serverPagination
      ? serverPaginationData?.sortBy
      : chartState?.sortModel?.map(({ colId, sort }) => ({
          key: colId,
          desc: sort === 'desc',
        }));
    return (sortBy ?? []).flatMap(({ key, desc }) => {
      const id = columns.find(({ columnKey }) => columnKey === key)?.id;
      return id ? [{ id, key, desc }] : [];
    });
  }, [chartState, columns, serverPagination, serverPaginationData]);

  const handleSortByChange = useCallback(
    (sortBy: SortByItem[]) => {
      // has to run before setDataMask, which triggers the query
      onChartStateChange?.({
        columnState: [],
        filterModel: {},
        sortModel: sortBy.map(({ key, desc }) => ({
          colId: key,
          sort: desc ? 'desc' : 'asc',
        })),
        serverPagination,
      });
      if (!serverPagination) return;
      const modifiedOwnState = {
        ...serverPaginationData,
        sortBy,
        currentPage: 0,
      };
      updateTableOwnState(setDataMask, modifiedOwnState);
    },
    [onChartStateChange, serverPagination, serverPaginationData, setDataMask],
  );

  const handleSearch = (searchText: string) => {
    const modifiedOwnState = {
      ...serverPaginationData,
      searchColumn:
        serverPaginationData?.searchColumn || searchOptions[0]?.value,
      searchText,
      currentPage: 0, // Reset to first page when searching
    };
    updateTableOwnState(setDataMask, modifiedOwnState);
  };

  const debouncedSearch = debounce(handleSearch, 800);

  const handleChangeSearchCol = (searchCol: string) => {
    if (!isEqual(searchCol, serverPaginationData?.searchColumn)) {
      const modifiedOwnState = {
        ...serverPaginationData,
        searchColumn: searchCol,
        searchText: '',
        currentPage: 0,
      };
      updateTableOwnState(setDataMask, modifiedOwnState);
    }
  };

  // collect client-side filtered rows for export & push snapshot to ownState (guarded)
  const [clientViewRows, setClientViewRows] = useState<DataRecord[]>([]);

  const exportColumns = useMemo(
    () =>
      visibleColumnsMeta.map(col => ({
        key: col.key,
        label: col.config?.customColumnName || col.originalLabel || col.key,
      })),
    [visibleColumnsMeta],
  );

  // Use a ref to store previous clientViewRows and exportColumns for robust change detection
  const prevClientViewRef = useRef<{
    rows: DataRecord[];
    columns: typeof exportColumns;
  } | null>(null);
  useEffect(() => {
    if (serverPagination) return; // only for client-side mode
    const prev = prevClientViewRef.current;
    const rowsChanged = !prev || !isEqual(prev.rows, clientViewRows);
    const columnsChanged = !prev || !isEqual(prev.columns, exportColumns);
    if (rowsChanged || columnsChanged) {
      prevClientViewRef.current = {
        rows: clientViewRows,
        columns: exportColumns,
      };
      updateTableOwnState(setDataMask, {
        ...serverPaginationData,
        clientView: {
          rows: clientViewRows,
          columns: exportColumns,
          count: clientViewRows.length,
        },
      });
    }
  }, [
    clientViewRows,
    exportColumns,
    serverPagination,
    setDataMask,
    serverPaginationData,
  ]);

  return (
    <Styles>
      <DataTable<D>
        pageResetKey={paginationQuery}
        columns={columns}
        data={data}
        rowCount={rowCount}
        tableClassName="table table-striped table-condensed"
        pageSize={pageSize}
        serverPaginationData={serverPaginationData}
        pageSizeOptions={pageSizeOptions}
        width={Math.max(0, widthFromState - theme.sizeUnit * 10)}
        height={Math.max(0, heightFromState - theme.sizeUnit * 10)}
        serverPagination={serverPagination}
        onServerPaginationChange={handleServerPaginationChange}
        onColumnOrderChange={() => setColumnOrderToggle(!columnOrderToggle)}
        resetColumnOrder={hasHeaderGroups}
        initialSearchText={serverPaginationData?.searchText || ''}
        sortByFromParent={savedSortBy}
        searchInputId={`${slice_id}-search`}
        // 9 page items in > 340px works well even for 100+ pages
        maxPageItemCount={width > 340 ? 9 : 7}
        noResults={getNoResultsMessage}
        searchInput={includeSearch && SearchInput}
        selectPageSize={pageSize !== null && SelectPageSize}
        // not in use in Superset, but needed for unit tests
        sticky={sticky}
        renderGroupingHeaders={
          !isEmpty(groupHeaderColumns) || hasHeaderGroups
            ? renderGroupingHeaders
            : undefined
        }
        renderTimeComparisonDropdown={
          isUsingTimeComparison ? renderTimeComparisonDropdown : undefined
        }
        handleSortByChange={handleSortByChange}
        onSearchColChange={handleChangeSearchCol}
        manualSearch={serverPagination}
        onSearchChange={debouncedSearch}
        searchOptions={searchOptions}
        onFilteredDataChange={handleFilteredDataChange}
        onFilteredRowsChange={setClientViewRows}
      />
    </Styles>
  );
}
