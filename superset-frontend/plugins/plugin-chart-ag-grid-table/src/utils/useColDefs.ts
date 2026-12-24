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
import { t } from '@apache-superset/core/translation';
import {
  ColDef,
  ValueFormatterParams,
  ValueGetterParams,
  CellClassParams,
} from '@superset-ui/core/components/ThemedAgGridReact';
import { useCallback, useMemo } from 'react';
import {
  DataRecordValue,
  DateWithFormatter,
  isEmptyDateInput,
  isPercentD3Format,
  JsonObject,
  NumberFormatter,
} from '@superset-ui/core';
import { GenericDataType } from '@apache-superset/core/common';
import { useTheme } from '@apache-superset/core/theme';
import {
  ColorFormatters,
  hasRenderableHeaderGroups,
  nestColDefsInHeaderGroups,
  type HeaderGroupConfig,
  ConditionalFormattingConfig,
  ObjectFormattingEnum,
  parseNumericValue,
} from '@superset-ui/chart-controls';
import { extent as d3Extent, max as d3Max } from 'd3-array';
import {
  isMainComparisonKey,
  stripMainComparisonPrefix,
} from './mainComparison';
import {
  BasicColorFormatterType,
  CellRendererProps,
  InputColumn,
  ValueRange,
} from '../types';
import getCellClass from './getCellClass';
import filterValueGetter from './filterValueGetter';
import htmlTextFilterValueGetter, {
  htmlTextComparator,
} from './htmlTextFilterValueGetter';
import dateFilterComparator from './dateFilterComparator';
import { getAggFunc } from './getAggFunc';
import { TextCellRenderer } from '../renderers/TextCellRenderer';
import { NumericCellRenderer } from '../renderers/NumericCellRenderer';
import CustomHeader from '../AgGridTable/components/CustomHeader';
import { NOOP_FILTER_COMPARATOR, ROW_NUMBER_COL_ID } from '../consts';
import { valueFormatter, valueGetter } from './formatValue';
import getCellStyle from './getCellStyle';

interface InputData {
  [key: string]: DataRecordValue;
}

type UseColDefsProps = {
  columns: InputColumn[];
  data: InputData[];
  serverPagination: boolean;
  serverPaginationData: JsonObject;
  serverPageLength: number;
  showNumberedColumn: boolean;
  isRawRecords: boolean;
  defaultAlignPN: boolean;
  showCellBars: boolean;
  colorPositiveNegative: boolean;
  columnColorFormatters: ColorFormatters;
  allowRearrangeColumns?: boolean;
  allowRenderHtml?: boolean;
  jsonInCell?: boolean;
  basicColorFormatters?: { [Key: string]: BasicColorFormatterType }[];
  isUsingTimeComparison?: boolean;
  emitCrossFilters?: boolean;
  alignPositiveNegative: boolean;
  slice_id: number;
  headerGroups?: HeaderGroupConfig[];
  conditionalFormatting?: ConditionalFormattingConfig[];
  comparisonColorEnabled?: boolean;
  comparisonColorScheme?: string;
  zebraStriping?: boolean;
};

function getValueRange(
  key: string,
  alignPositiveNegative: boolean,
  data: InputData[],
  coerceNumeric = false,
) {
  const nums = data
    .map(row => {
      const raw = row[key];
      if (coerceNumeric) return parseNumericValue(raw);
      return raw instanceof Number ? raw.valueOf() : raw;
    })
    .filter(
      (value): value is number =>
        typeof value === 'number' && Number.isFinite(value),
    ) as number[];
  if (nums.length > 0) {
    const maxAbs = d3Max(nums.map(Math.abs));
    if (alignPositiveNegative) {
      return [0, maxAbs ?? 0] as ValueRange;
    }
    const extent = d3Extent(nums) as ValueRange | undefined;
    return extent ?? [0, 0];
  }
  return null;
}

const getCellDataType = (col: InputColumn) => {
  switch (col.dataType) {
    case GenericDataType.Numeric:
      return 'number';
    case GenericDataType.Temporal:
      return 'date';
    case GenericDataType.Boolean:
      return 'boolean';
    default:
      return 'text';
  }
};

const getFilterType = (col: InputColumn) => {
  switch (col.dataType) {
    case GenericDataType.Numeric:
      return 'agNumberColumnFilter';
    case GenericDataType.String:
      return 'agTextColumnFilter';
    case GenericDataType.Temporal:
      return 'agDateColumnFilter';
    default:
      return true;
  }
};

/**
 * Filter value getter for temporal columns.
 * Returns null for DateWithFormatter objects with null/empty input,
 * enabling AG Grid's blank filter to correctly identify null dates.
 */
const dateFilterValueGetter = (params: {
  data: Record<string, unknown>;
  colDef: { field?: string };
}) => {
  const value = params.data?.[params.colDef.field as string];
  // Return null for DateWithFormatter with null/empty input so AG Grid blank filter works
  if (value instanceof DateWithFormatter && isEmptyDateInput(value.input)) {
    return null;
  }
  return value;
};

/**
 * Custom date filter options for server-side pagination.
 * Each option has a predicate that always returns true, allowing all rows to pass
 * client-side filtering since the actual filtering is handled by the server.
 */
const SERVER_SIDE_DATE_FILTER_OPTIONS = [
  {
    displayKey: 'serverEquals',
    displayName: 'Equals',
    predicate: () => true,
    numberOfInputs: 1,
  },
  {
    displayKey: 'serverNotEqual',
    displayName: 'Not Equal',
    predicate: () => true,
    numberOfInputs: 1,
  },
  {
    displayKey: 'serverBefore',
    displayName: 'Before',
    predicate: () => true,
    numberOfInputs: 1,
  },
  {
    displayKey: 'serverAfter',
    displayName: 'After',
    predicate: () => true,
    numberOfInputs: 1,
  },
  {
    displayKey: 'serverInRange',
    displayName: 'In Range',
    predicate: () => true,
    numberOfInputs: 2,
  },
  {
    displayKey: 'serverBlank',
    displayName: 'Blank',
    predicate: () => true,
    numberOfInputs: 0,
  },
  {
    displayKey: 'serverNotBlank',
    displayName: 'Not blank',
    predicate: () => true,
    numberOfInputs: 0,
  },
];

function getHeaderLabel(col: InputColumn) {
  let headerLabel: string | undefined;

  const hasOriginalLabel = !!col?.originalLabel;
  const isMain = isMainComparisonKey(col?.key);
  const hasDisplayTypeIcon = col?.config?.displayTypeIcon !== false;
  const hasCustomColumnName = !!col?.config?.customColumnName;

  if (hasOriginalLabel && hasCustomColumnName) {
    if ('displayTypeIcon' in col.config) {
      headerLabel =
        hasDisplayTypeIcon && !isMain
          ? `${col.label} ${col.config.customColumnName}`
          : col.config.customColumnName;
    } else {
      headerLabel = col.config.customColumnName;
    }
  } else if (hasOriginalLabel && isMain) {
    headerLabel = col.originalLabel;
  } else if (hasOriginalLabel && !hasDisplayTypeIcon) {
    headerLabel = '';
  } else {
    headerLabel = col?.label;
  }
  return headerLabel || '';
}

export const useColDefs = ({
  columns,
  data,
  serverPagination,
  serverPaginationData,
  serverPageLength,
  showNumberedColumn,
  isRawRecords,
  defaultAlignPN,
  showCellBars,
  colorPositiveNegative,
  columnColorFormatters,
  allowRearrangeColumns,
  allowRenderHtml,
  jsonInCell = false,
  basicColorFormatters,
  isUsingTimeComparison,
  emitCrossFilters,
  alignPositiveNegative,
  slice_id,
  headerGroups = [],
  conditionalFormatting,
  comparisonColorEnabled,
  comparisonColorScheme,
  zebraStriping,
}: UseColDefsProps) => {
  const theme = useTheme();
  // transformProps.ts computes these fresh on every call (no memoization),
  // so a reference-based dependency here would recreate getCommonColProps -
  // and therefore colDefs - on every render regardless of whether the
  // formatting actually changed. Compare by content instead.
  //
  // columnColorFormatters/basicColorFormatters can't be stringified directly:
  // each entry's getColorFromValue closes over the rule's operator/
  // thresholds/gradient/color, none of which are mirrored as serializable
  // fields on the entry itself, so JSON.stringify drops them and two
  // differently-configured rules for the same column serialize identically.
  // Depend on the raw, fully-serializable formData that produced those
  // formatters instead.
  const stringifiedColumnColorFormatters = JSON.stringify(
    conditionalFormatting,
  );
  const stringifiedBasicColorFormatters = JSON.stringify([
    conditionalFormatting,
    comparisonColorEnabled,
    comparisonColorScheme,
  ]);
  const getCommonColProps = useCallback(
    (
      col: InputColumn,
    ): ColDef & {
      isMain: boolean;
    } => {
      const {
        config,
        isMetric,
        isPercentMetric,
        isNumeric,
        key: originalKey,
        dataType,
        originalLabel,
      } = col;

      const alignPN =
        config.alignPositiveNegative === undefined
          ? defaultAlignPN
          : config.alignPositiveNegative;

      const hasColumnColorFormatters =
        isNumeric &&
        Array.isArray(columnColorFormatters) &&
        columnColorFormatters.length > 0;

      const hasBasicColorFormatters =
        isUsingTimeComparison &&
        Array.isArray(basicColorFormatters) &&
        basicColorFormatters.length > 0;

      const isMain = isMainComparisonKey(originalKey);
      const colId = isMain
        ? stripMainComparisonPrefix(originalKey)
        : originalKey;
      const isTextColumn =
        dataType === GenericDataType.String ||
        dataType === GenericDataType.Temporal;
      const isBooleanColumn = dataType === GenericDataType.Boolean;

      // "Cell bars" rules draw over the general bars cell by cell, so only
      // the other kinds of rule turn the general bars off.
      const hasNonCellBarFormatters =
        hasColumnColorFormatters &&
        columnColorFormatters.some(
          formatter =>
            formatter.objectFormatting !== ObjectFormattingEnum.CELL_BAR,
        );

      const valueRange =
        !hasBasicColorFormatters &&
        !hasNonCellBarFormatters &&
        showCellBars &&
        (config.showCellBars ?? true) &&
        (isMetric || isRawRecords || isPercentMetric) &&
        getValueRange(originalKey, alignPN || alignPositiveNegative, data);

      // A "Cell bars" conditional-formatting rule draws its own bar on the
      // cells it matches, whether or not the general "Show cell bars" toggle
      // is on. Its range parses numeric strings ("1.00") the same way the
      // renderer does, so the bar is measured against the values it draws.
      const cellBarFormatters = Array.isArray(columnColorFormatters)
        ? columnColorFormatters.filter(formatter => {
            if (formatter.objectFormatting !== ObjectFormattingEnum.CELL_BAR) {
              return false;
            }
            const target = formatter.columnFormatting || formatter.column;
            if (target === ObjectFormattingEnum.ENTIRE_ROW) return false;
            return stripMainComparisonPrefix(target) === colId;
          })
        : [];
      const cellBarValueRange =
        cellBarFormatters.length > 0
          ? getValueRange(
              originalKey,
              alignPN || alignPositiveNegative,
              data,
              true,
            )
          : null;

      const filter = getFilterType(col);

      return {
        field: colId,
        headerName: getHeaderLabel(col),
        headerTooltip: col.description,
        valueFormatter: (p: ValueFormatterParams) => valueFormatter(p, col),
        valueGetter: (p: ValueGetterParams) => valueGetter(p, col),
        cellStyle: (p: CellClassParams) => {
          // Mirrors the oddRowBackgroundColor override AgGridTable passes to
          // ThemedAgGridReact for this same zebraStriping flag, so the color
          // used for text-contrast here always matches the row's actual
          // rendered background.
          const cellSurfaceColor =
            p.node?.rowPinned != null || !zebraStriping
              ? theme.colorBgBase
              : p.rowIndex % 2 === 0
                ? theme.colorBgBase
                : theme.colorFillQuaternary;
          const hoverCellSurfaceColor =
            p.node?.rowPinned != null
              ? cellSurfaceColor
              : theme.colorFillSecondary;
          const cellStyleParams = {
            ...p,
            hasColumnColorFormatters,
            columnColorFormatters,
            hasBasicColorFormatters,
            basicColorFormatters,
            col,
            cellSurfaceColor,
            hoverCellSurfaceColor,
          } as Parameters<typeof getCellStyle>[0];

          return getCellStyle(cellStyleParams);
        },
        cellClass: (p: CellClassParams) =>
          getCellClass({
            ...p,
            col,
            emitCrossFilters,
          }),
        minWidth: config?.columnWidth ?? 100,
        filter,
        ...(isPercentMetric && {
          filterValueGetter: (p: ValueGetterParams) =>
            filterValueGetter(
              p,
              col.formatter instanceof NumberFormatter &&
                isPercentD3Format(col.formatter.id),
            ),
        }),
        ...(dataType === GenericDataType.String &&
          !serverPagination && {
            // HTML cells (e.g. anchor markup) are rendered by TextCellRenderer
            // via dangerouslySetInnerHTML; without these the filter and sort
            // operate on raw HTML so the URL inside the markup dictates order
            // and the "Contains" filter matches against the raw HTML string.
            //
            // Gated on !serverPagination: in server-pagination mode sort and
            // filter are both delegated to the backend (which sees raw HTML
            // in the database), so applying the visible-text getter only on
            // the client would create a mismatch where the typed filter
            // value is stripped client-side but the server query still
            // operates on the raw HTML. Server-paginated tables with HTML
            // columns are out of scope for this fix and would require
            // server-side handling.
            filterValueGetter: htmlTextFilterValueGetter,
            comparator: htmlTextComparator,
          }),
        ...(dataType === GenericDataType.Temporal && {
          // Use dateFilterValueGetter so AG Grid correctly identifies null dates for blank filter
          filterValueGetter: dateFilterValueGetter,
          filterParams: serverPagination
            ? {
                filterOptions: SERVER_SIDE_DATE_FILTER_OPTIONS,
                comparator: NOOP_FILTER_COMPARATOR,
              }
            : {
                comparator: dateFilterComparator,
              },
        }),
        cellDataType: getCellDataType(col),
        defaultAggFunc: getAggFunc(col),
        initialAggFunc: getAggFunc(col),
        ...(!(isMetric || isPercentMetric) && {
          allowedAggFuncs: [
            'sum',
            'min',
            'max',
            'count',
            'avg',
            'first',
            'last',
          ],
        }),
        ...(isBooleanColumn
          ? {
              cellRenderer: 'agCheckboxCellRenderer',
              cellRendererParams: { disabled: true },
            }
          : {
              cellRenderer: (p: CellRendererProps) =>
                isTextColumn ? TextCellRenderer(p) : NumericCellRenderer(p),
              cellRendererParams: {
                allowRenderHtml,
                jsonInCell,
                columns,
                hasBasicColorFormatters,
                col,
                basicColorFormatters,
                valueRange,
                cellBarFormatters,
                cellBarValueRange,
                alignPositiveNegative: alignPN || alignPositiveNegative,
                colorPositiveNegative,
              },
            }),
        context: {
          isMetric,
          isPercentMetric,
          isNumeric,
          // colId (`field` above) has "Main " stripped for comparison
          // columns, but row data is still keyed by the unstripped
          // originalKey -- consumers reading row values by column (e.g. the
          // "Export Current View" snapshot) need this to look values up
          // correctly.
          dataKey: originalKey,
        },
        lockPinned: !allowRearrangeColumns,
        sortable: !serverPagination || !isPercentMetric,
        ...(serverPagination && {
          headerComponent: CustomHeader,
          comparator: () => 0,
          headerComponentParams: {
            slice_id,
          },
        }),
        isMain,
        ...(!isMain &&
          originalLabel && {
            columnGroupShow: 'open',
          }),
        ...(originalLabel && {
          timeComparisonKey: originalLabel,
        }),
        wrapText: !config?.truncateLongCells,
        autoHeight: !config?.truncateLongCells,
      };
    },
    [
      columns,
      data,
      defaultAlignPN,
      stringifiedColumnColorFormatters,
      stringifiedBasicColorFormatters,
      showCellBars,
      colorPositiveNegative,
      isUsingTimeComparison,
      isRawRecords,
      emitCrossFilters,
      allowRearrangeColumns,
      allowRenderHtml,
      jsonInCell,
      serverPagination,
      alignPositiveNegative,
      zebraStriping,
      theme.colorBgBase,
      theme.colorFillSecondary,
      theme.colorFillQuaternary,
    ],
  );

  const stringifiedCols = JSON.stringify(columns);

  const colDefs = useMemo(() => {
    if (hasRenderableHeaderGroups(headerGroups, columns)) {
      return nestColDefsInHeaderGroups(columns, headerGroups, col =>
        getCommonColProps(col),
      ) as ColDef[];
    }

    const groupIndexMap = new Map<string, number>();

    return columns.reduce<ColDef[]>((acc, col) => {
      const colDef = getCommonColProps(col);

      if (col?.originalLabel) {
        if (groupIndexMap.has(col.originalLabel)) {
          const groupIdx = groupIndexMap.get(col.originalLabel)!;
          (acc[groupIdx] as { children: ColDef[] }).children.push(colDef);
        } else {
          const group = {
            headerName: col.originalLabel,
            marryChildren: true,
            openByDefault: true,
            children: [colDef],
          };
          groupIndexMap.set(col.originalLabel, acc.length);
          acc.push(group);
        }
      } else {
        acc.push(colDef);
      }

      return acc;
    }, []);
  }, [stringifiedCols, getCommonColProps, headerGroups]);

  const rawPageSize = serverPaginationData?.pageSize ?? serverPageLength;
  const pageSize = rawPageSize && rawPageSize > 0 ? rawPageSize : data.length;
  const currentPage = serverPaginationData?.currentPage ?? 0;
  const maxVisibleRowNumber = serverPagination
    ? currentPage * pageSize + data.length
    : data.length;
  const rowIndexLength = `${Math.max(maxVisibleRowNumber, 1)}`.length;
  const rowNumberCol = useMemo<ColDef>(
    () => ({
      headerName: t('№'),
      headerClass: 'ag-header-center',
      field: ROW_NUMBER_COL_ID,
      valueGetter: (params: ValueGetterParams) => {
        if (params.node?.rowPinned != null) return '';
        if (serverPagination && serverPaginationData) {
          return currentPage * pageSize + (params.node?.rowIndex ?? 0) + 1;
        }
        return (params.node?.rowIndex ?? 0) + 1;
      },
      headerStyle: {
        backgroundColor: theme.colorFillTertiary,
        fontSize: '1em',
        color: theme.colorTextTertiary,
      },
      width: 30 + rowIndexLength * 6,
      minWidth: 30 + rowIndexLength * 6,
      sortable: false,
      filter: false,
      pinned: 'left' as const,
      lockPosition: true,
      suppressNavigable: true,
      resizable: false,
      suppressMovable: true,
      suppressSizeToFit: true,
      cellStyle: {
        backgroundColor: theme.colorFillTertiary,
        padding: '0',
        textAlign: 'center',
        fontSize: '0.9em',
        color: theme.colorTextTertiary,
      },
    }),
    [
      currentPage,
      pageSize,
      rowIndexLength,
      serverPagination,
      serverPaginationData,
      theme.colorFillTertiary,
      theme.colorTextTertiary,
    ],
  );

  return useMemo(
    () => (showNumberedColumn ? [rowNumberCol, ...colDefs] : colDefs),
    [showNumberedColumn, rowNumberCol, colDefs],
  );
};
