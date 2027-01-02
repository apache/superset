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
/* eslint-disable import/no-extraneous-dependencies */
import {
  useCallback,
  useRef,
  ReactNode,
  HTMLProps,
  MutableRefObject,
  CSSProperties,
  DragEvent,
  useEffect,
  useMemo,
} from 'react';
import { stringifyWithBigInt, typedMemo, usePrevious } from '@superset-ui/core';
import { t } from '@apache-superset/core/translation';
import {
  useTable,
  usePagination,
  useSortBy,
  useGlobalFilter,
  useColumnOrder,
  PluginHook,
  TableOptions,
  FilterType,
  IdType,
  Row,
} from 'react-table';
import { matchSorter, rankings } from 'match-sorter';
import { isEqual } from 'lodash-es';
import { Flex, Space } from '@superset-ui/core/components';
import GlobalFilter, { GlobalFilterProps } from './components/GlobalFilter';
import SelectPageSize, {
  SelectPageSizeProps,
  SizeOption,
} from './components/SelectPageSize';
import SimplePagination from './components/Pagination';
import useSticky from './hooks/useSticky';
import { PAGE_SIZE_OPTIONS } from '../consts';
import { sortAlphanumericCaseInsensitive } from './utils/sortAlphanumericCaseInsensitive';
import { SearchOption, SortByItem } from '../types';
import SearchSelectDropdown from './components/SearchSelectDropdown';
import { SupersetTheme, css } from '@apache-superset/core/theme';

export interface DataTableProps<D extends object> extends TableOptions<D> {
  tableClassName?: string;
  searchInput?: boolean | GlobalFilterProps<D>['searchInput'];
  selectPageSize?: boolean | SelectPageSizeProps['selectRenderer'];
  pageSizeOptions?: SizeOption[]; // available page size options
  maxPageItemCount?: number;
  hooks?: PluginHook<D>[]; // any additional hooks
  width?: string | number;
  height?: string | number;
  serverPagination?: boolean;
  onServerPaginationChange: (pageNumber: number, pageSize: number) => void;
  serverPaginationData: {
    pageSize?: number;
    currentPage?: number;
    sortBy?: SortByItem[];
    searchColumn?: string;
  };
  pageSize?: number;
  noResults?: string | ((filterString: string) => ReactNode);
  sticky?: boolean;
  rowCount: number;
  /** Records matching the filters, before the row limit. Shown when set. */
  totalRecords?: number;
  wrapperRef?: MutableRefObject<HTMLDivElement>;
  onColumnOrderChange?: () => void;
  resetColumnOrder?: boolean;
  renderGroupingHeaders?: () => ReactNode;
  renderTimeComparisonDropdown?: () => JSX.Element;
  handleSortByChange: (sortBy: SortByItem[]) => void;
  sortByFromParent: SortByItem[];
  manualSearch?: boolean;
  onSearchChange?: (searchText: string) => void;
  initialSearchText?: string;
  searchInputId?: string;
  onSearchColChange: (searchCol: string) => void;
  searchOptions: SearchOption[];
  onFilteredDataChange?: (rows: Row<D>[], filterValue?: string) => void;
  onFilteredRowsChange?: (rows: D[]) => void;
  /** Query criteria whose changes invalidate the client page, excluding result rows. */
  pageResetKey?: unknown;
}

export interface RenderHTMLCellProps extends HTMLProps<HTMLTableCellElement> {
  cellContent: ReactNode;
}

const sortTypes = {
  alphanumeric: sortAlphanumericCaseInsensitive,
};

// Build a deterministic key from the row's visible values (keys sorted so the
// result does not depend on column order), prefixed with a stable identifier
// from the original row data when one exists.
function stableRowKey<D extends object>(r: Row<D>): string {
  const v = r.values as Record<string, unknown>;
  const keys = Object.keys(v).sort();
  const valuesKey = keys.map(k => String(v[k] ?? '')).join('|');

  // Prefix the identifier so a value change on a row with a stable id still
  // changes the key.
  const orig = r.original as Record<string, unknown> | undefined;
  const idLike = orig ? (orig.id ?? orig.ID ?? orig.key ?? orig.uuid) : null;
  return idLike != null ? `${String(idLike)}|${valuesKey}` : valuesKey;
}

// Very small, fast hash for strings (no crypto dependency).
function hashString(s: string): string {
  let h = 0;
  for (let i = 0; i < s.length; i += 1) {
    // oxlint-disable-next-line unicorn/prefer-math-trunc -- | 0 is intentional for 32-bit integer wrapping in hash
    h = (h * 31 + s.charCodeAt(i)) | 0;
  }
  return String(h);
}

function signatureOfRows<D extends object>(rs: Row<D>[]): string {
  const keys = rs.map(stableRowKey);
  const len = keys.length;
  const first = keys[0] ?? '';
  const last = keys[len - 1] ?? '';
  const digest = hashString(keys.join('\u0001')); // non-printable separator to avoid collisions
  return `${len}|${first}|${last}|${digest}`;
}

// Be sure to pass our updateMyData and the skipReset option
export default typedMemo(function DataTable<D extends object>({
  tableClassName,
  columns,
  data,
  serverPaginationData,
  width: initialWidth = '100%',
  height: initialHeight = 300,
  pageSize: initialPageSize = 0,
  initialState: initialState_ = {},
  pageSizeOptions = PAGE_SIZE_OPTIONS,
  maxPageItemCount = 9,
  sticky: doSticky,
  searchInput = true,
  onServerPaginationChange,
  rowCount,
  totalRecords,
  selectPageSize,
  noResults: noResultsText = t('No data found'),
  hooks,
  serverPagination,
  wrapperRef: userWrapperRef,
  onColumnOrderChange,
  resetColumnOrder = false,
  renderGroupingHeaders,
  renderTimeComparisonDropdown,
  handleSortByChange,
  sortByFromParent = [],
  manualSearch = false,
  onSearchChange,
  initialSearchText,
  searchInputId,
  onSearchColChange,
  searchOptions,
  onFilteredDataChange,
  onFilteredRowsChange,
  pageResetKey,
  ...moreUseTableOptions
}: DataTableProps<D>): JSX.Element {
  const tableHooks: PluginHook<D>[] = [
    useGlobalFilter,
    useSortBy,
    usePagination,
    useColumnOrder,
    doSticky ? useSticky : [],
    hooks || [],
  ].flat();

  const columnNames = columns.map((column, index) => {
    const normalizedColumn = column as typeof column & {
      accessor?: string | ((row: D) => unknown);
      columnKey?: string;
      id?: string;
    };

    const accessorName =
      typeof normalizedColumn.accessor === 'string'
        ? normalizedColumn.accessor
        : undefined;

    return (
      normalizedColumn.columnKey ??
      normalizedColumn.id ??
      accessorName ??
      String(index)
    );
  });
  const previousColumnNames = usePrevious(columnNames);
  const resultsSize = serverPagination ? rowCount : data.length;
  const pageSizeRef = useRef([initialPageSize, resultsSize]);
  const hasPagination = initialPageSize > 0 && resultsSize > 0; // pageSize == 0 means no pagination
  const hasGlobalControl =
    hasPagination ||
    !!searchInput ||
    renderTimeComparisonDropdown ||
    totalRecords !== undefined;
  const initialState = {
    ...initialState_,
    // zero length means all pages, the `usePagination` plugin does not
    // understand pageSize = 0
    sortBy: sortByFromParent,
    pageSize: initialPageSize > 0 ? initialPageSize : resultsSize || 10,
  };
  const defaultWrapperRef = useRef<HTMLDivElement>(null);
  const globalControlRef = useRef<HTMLDivElement>(null);
  const paginationRef = useRef<HTMLDivElement>(null);
  const wrapperRef = userWrapperRef || defaultWrapperRef;
  const paginationData = stringifyWithBigInt(serverPaginationData);

  const defaultGetTableSize = useCallback(() => {
    if (wrapperRef.current) {
      // `initialWidth` and `initialHeight` could be also parameters like `100%`
      // `Number` returns `NaN` on them, then we fallback to computed size
      const width = Number(initialWidth) || wrapperRef.current.clientWidth;
      const height =
        (Number(initialHeight) || wrapperRef.current.clientHeight) -
        (globalControlRef.current?.clientHeight || 0) -
        (paginationRef.current?.clientHeight || 0);
      return { width, height };
    }
    return undefined;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    initialHeight,
    initialWidth,
    wrapperRef,
    hasPagination,
    hasGlobalControl,
    paginationRef,
    resultsSize,
    paginationData,
    totalRecords,
  ]);

  const defaultGlobalFilter: FilterType<D> = useCallback(
    (rows: Row<D>[], columnIds: IdType<D>[], filterValue: string) => {
      // allow searching by "col1_value col2_value"
      const joinedString = (row: Row<D>) =>
        columnIds.map(x => row.values[x]).join(' ');
      return matchSorter(rows, filterValue, {
        keys: [...columnIds, joinedString],
        threshold: rankings.ACRONYM,
      }) as typeof rows;
    },
    [],
  );

  const {
    rows, // filtered/sorted rows before pagination
    getTableProps,
    getTableBodyProps,
    prepareRow,
    headerGroups,
    footerGroups,
    page,
    pageCount,
    gotoPage,
    preGlobalFilteredRows,
    setGlobalFilter,
    setPageSize: setPageSize_,
    wrapStickyTable,
    setColumnOrder,
    setSortBy,
    allColumns,
    state: {
      pageIndex,
      pageSize,
      globalFilter: filterValue,
      sticky = {},
      sortBy,
    },
  } = useTable<D>(
    {
      columns,
      data,
      initialState,
      getTableSize: defaultGetTableSize,
      globalFilter: defaultGlobalFilter,
      sortTypes,
      autoResetGlobalFilter: !isEqual(columnNames, previousColumnNames),
      autoResetSortBy: !isEqual(columnNames, previousColumnNames),
      autoResetPage: !isEqual(columnNames, previousColumnNames),
      manualSortBy: !!serverPagination,
      ...moreUseTableOptions,
    },
    ...tableHooks,
  );

  const previousPageInputs = useRef({ pageResetKey, sortBy, filterValue });
  useEffect(() => {
    const previous = previousPageInputs.current;
    previousPageInputs.current = { pageResetKey, sortBy, filterValue };
    // A new question starts at page one; refreshed values and selection
    // highlighting for the same question preserve the user's page.
    // Server pages are owned by the caller, not by this client-side state.
    if (
      !serverPagination &&
      (!isEqual(pageResetKey, previous.pageResetKey) ||
        !isEqual(sortBy, previous.sortBy) ||
        filterValue !== previous.filterValue)
    ) {
      gotoPage(0);
    }
  }, [pageResetKey, sortBy, filterValue, serverPagination, gotoPage]);

  // Clamp pageIndex when filtered data shrinks below current view (#31403).
  // pageCount is derived from the filtered rows, so zero rows always means
  // pageCount === 0 and is handled by the second branch.
  if (pageCount > 0 && pageIndex >= pageCount) {
    gotoPage(pageCount - 1);
  } else if (pageCount === 0 && pageIndex !== 0) {
    gotoPage(0);
  }

  const columnOrderKey = columnNames.join('\0');
  useEffect(() => {
    if (resetColumnOrder) {
      setColumnOrder(columnOrderKey ? columnOrderKey.split('\0') : []);
    }
  }, [columnOrderKey, resetColumnOrder, setColumnOrder]);

  // the sort ids depend on the column position
  useEffect(() => {
    if (!isEqual(sortBy, sortByFromParent)) {
      setSortBy(sortByFromParent);
    }
  }, [columnOrderKey]);

  const rowSignature = useMemo(
    // sort the rows by id to ensure the total is not recalculated when the rows are only reordered
    () =>
      rows
        .map((row, index) => row.id ?? index)
        .sort()
        .join('|'),
    [rows],
  );

  const rowsRef = useRef(rows);
  rowsRef.current = rows;

  useEffect(() => {
    if (!onFilteredDataChange) {
      return;
    }

    const searchText =
      typeof filterValue === 'string' ? filterValue : undefined;

    onFilteredDataChange(rowsRef.current, searchText);
  }, [filterValue, onFilteredDataChange, rowSignature]);

  // Emit filtered rows to parent in client-side mode (debounced via RAF)
  const isMountedRef = useRef(true);
  useEffect(() => {
    isMountedRef.current = true;
    return () => {
      isMountedRef.current = false;
    };
  }, []);

  const rafRef = useRef<number | null>(null);
  const lastSigRef = useRef<string>('');

  useEffect(() => {
    if (
      serverPagination ||
      typeof onFilteredRowsChange !== 'function' ||
      !columns ||
      columns.length === 0
    ) {
      return;
    }

    const sig = signatureOfRows(rows);

    if (sig !== lastSigRef.current) {
      if (rafRef.current != null) {
        cancelAnimationFrame(rafRef.current);
      }
      rafRef.current = requestAnimationFrame(() => {
        rafRef.current = null;
        if (isMountedRef.current) {
          lastSigRef.current = sig;
          // Only emit originals when the signature truly changed
          onFilteredRowsChange(rows.map(r => r.original as D));
        }
      });
    }

    return () => {
      if (rafRef.current != null) {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
    };
  }, [rows, serverPagination, onFilteredRowsChange, columns]);

  const handleSearchChange = useCallback(
    (query: string) => {
      if (manualSearch && onSearchChange) {
        onSearchChange(query);
      } else {
        setGlobalFilter(query);
      }
    },
    [manualSearch, onSearchChange, setGlobalFilter],
  );

  // updating the sort by to the own State of table viz
  useEffect(() => {
    if (isEqual(sortBy, sortByFromParent)) {
      return;
    }
    // the server only sorts by one column
    const changedSortBy = serverPagination ? sortBy.slice(0, 1) : sortBy;
    handleSortByChange(
      changedSortBy.flatMap(sortByItem => {
        const matchingColumn = columns.find(col => col?.id === sortByItem.id);
        return matchingColumn && 'columnKey' in matchingColumn
          ? [
              {
                ...sortByItem,
                key: (matchingColumn as { columnKey: string }).columnKey,
              },
            ]
          : [];
      }),
    );
  }, [sortBy]);

  // make setPageSize accept 0
  const setPageSize = (size: number) => {
    if (serverPagination) {
      onServerPaginationChange(0, size);
    }
    // keep the original size if data is empty
    if (size || resultsSize !== 0) {
      setPageSize_(size === 0 ? resultsSize : size);
    }
  };

  const noResults =
    typeof noResultsText === 'function'
      ? noResultsText(filterValue as string)
      : noResultsText;

  const getNoResults = () => <div className="dt-no-results">{noResults}</div>;

  if (!columns || columns.length === 0) {
    return (
      wrapStickyTable ? wrapStickyTable(getNoResults) : getNoResults()
    ) as JSX.Element;
  }

  const shouldRenderFooter = columns.some(x => !!x.Footer);

  let columnBeingDragged = -1;

  const onDragStart = (e: DragEvent) => {
    const el = e.target as HTMLTableCellElement;
    columnBeingDragged = allColumns.findIndex(
      col => col.id === el.dataset.columnName,
    );
    e.dataTransfer.setData('text/plain', `${columnBeingDragged}`);
  };

  const onDrop = (e: DragEvent) => {
    const el = e.target as HTMLTableCellElement;
    const newPosition = allColumns.findIndex(
      col => col.id === el.dataset.columnName,
    );

    if (newPosition !== -1) {
      const currentCols = allColumns.map(c => c.id);
      const colToBeMoved = currentCols.splice(columnBeingDragged, 1);
      currentCols.splice(newPosition, 0, colToBeMoved[0]);
      setColumnOrder(currentCols);
      onColumnOrderChange?.();
    }
    e.preventDefault();
  };

  const renderTable = () => (
    <table {...getTableProps({ className: tableClassName })}>
      <thead>
        {renderGroupingHeaders ? renderGroupingHeaders() : null}
        {headerGroups.map(headerGroup => {
          const { key: headerGroupKey, ...headerGroupProps } =
            headerGroup.getHeaderGroupProps();
          return (
            <tr key={headerGroupKey || headerGroup.id} {...headerGroupProps}>
              {headerGroup.headers.map(column =>
                column.render('Header', {
                  key: column.id,
                  ...column.getSortByToggleProps(),
                  onDragStart,
                  onDrop,
                }),
              )}
            </tr>
          );
        })}
      </thead>
      <tbody {...getTableBodyProps()}>
        {page && page.length > 0 ? (
          page.map(row => {
            prepareRow(row);
            const { key: rowKey, ...rowProps } = row.getRowProps();
            return (
              <tr key={rowKey || row.id} {...rowProps}>
                {row.cells.map(cell =>
                  cell.render('Cell', { key: cell.column.id }),
                )}
              </tr>
            );
          })
        ) : (
          <tr>
            <td className="dt-no-results" colSpan={columns.length}>
              {noResults}
            </td>
          </tr>
        )}
      </tbody>
      {shouldRenderFooter && (
        <tfoot>
          {footerGroups.map(footerGroup => {
            const { key: footerGroupKey, ...footerGroupProps } =
              footerGroup.getHeaderGroupProps();
            return (
              <tr key={footerGroupKey || footerGroup.id} {...footerGroupProps}>
                {footerGroup.headers.map(column =>
                  column.render('Footer', { key: column.id }),
                )}
              </tr>
            );
          })}
        </tfoot>
      )}
    </table>
  );

  // force update the pageSize when it's been update from the initial state
  if (
    pageSizeRef.current[0] !== initialPageSize ||
    // when initialPageSize stays as zero, but total number of records changed,
    // we'd also need to update page size
    (initialPageSize === 0 && pageSizeRef.current[1] !== resultsSize)
  ) {
    pageSizeRef.current = [initialPageSize, resultsSize];
    setPageSize(initialPageSize);
  }

  const paginationStyle: CSSProperties = sticky.height
    ? {}
    : { visibility: 'hidden' };

  let resultPageCount = pageCount;
  let resultCurrentPageSize = pageSize;
  let resultCurrentPage = pageIndex;
  let resultOnPageChange: (page: number) => void = gotoPage;
  if (serverPagination) {
    const serverPageSize = serverPaginationData?.pageSize ?? initialPageSize;
    resultCurrentPageSize = serverPageSize;
    const exactMatch = pageSizeOptions.some(
      ([option]) => option === resultCurrentPageSize,
    );
    if (!exactMatch) {
      const nearestOption = pageSizeOptions.find(
        ([option]) => option >= resultCurrentPageSize,
      );
      if (nearestOption) {
        [resultCurrentPageSize] = nearestOption;
      } else if (pageSizeOptions.length > 0) {
        [resultCurrentPageSize] = pageSizeOptions[pageSizeOptions.length - 1];
      } else {
        resultCurrentPageSize = 0;
      }
    }
    // Use the fallback-adjusted page size (not the raw, possibly invalid
    // serverPageSize) so the page count and the server callback stay in
    // sync with what the selector actually displays.
    resultPageCount = Math.ceil(rowCount / resultCurrentPageSize);
    if (!Number.isFinite(resultPageCount)) {
      resultPageCount = 0;
    }
    resultCurrentPage = serverPaginationData?.currentPage ?? 0;
    resultOnPageChange = (pageNumber: number) =>
      onServerPaginationChange(pageNumber, resultCurrentPageSize);
  }

  return (
    <div
      ref={wrapperRef}
      style={{ width: initialWidth, height: initialHeight }}
    >
      {hasGlobalControl ? (
        <div ref={globalControlRef} className="form-inline dt-controls">
          <Flex
            wrap
            className="row"
            align="center"
            justify="space-between"
            gap="middle"
            css={(theme: SupersetTheme) => css`
              font-size: ${theme.fontSizeSM}px;
            `}
          >
            {hasPagination ? (
              <SelectPageSize
                total={resultsSize}
                current={resultCurrentPageSize}
                options={pageSizeOptions}
                selectRenderer={
                  typeof selectPageSize === 'boolean'
                    ? undefined
                    : selectPageSize
                }
                onChange={setPageSize}
              />
            ) : null}
            <Flex wrap align="center" gap="middle">
              {searchInput && (
                <>
                  {serverPagination && searchOptions?.length > 0 && (
                    <Space direction="vertical" size={4}>
                      {t('Search by')}
                      <SearchSelectDropdown
                        searchOptions={searchOptions}
                        value={serverPaginationData?.searchColumn || ''}
                        onChange={onSearchColChange}
                      />
                    </Space>
                  )}
                  <GlobalFilter<D>
                    searchInput={
                      typeof searchInput === 'boolean' ? undefined : searchInput
                    }
                    preGlobalFilteredRows={preGlobalFilteredRows}
                    setGlobalFilter={
                      manualSearch ? handleSearchChange : setGlobalFilter
                    }
                    filterValue={manualSearch ? initialSearchText : filterValue}
                    id={searchInputId}
                    serverPagination={!!serverPagination}
                    rowCount={rowCount}
                  />
                </>
              )}
              {renderTimeComparisonDropdown
                ? renderTimeComparisonDropdown()
                : null}
            </Flex>
            {totalRecords !== undefined && (
              <span className="dt-total-records">
                {totalRecords > rowCount
                  ? t(
                      'Total rows: %s · Columns: %s (export limit: %s)',
                      totalRecords.toLocaleString(),
                      columns.length,
                      rowCount.toLocaleString(),
                    )
                  : t(
                      'Total rows: %s · Columns: %s',
                      totalRecords.toLocaleString(),
                      columns.length,
                    )}
              </span>
            )}
          </Flex>
        </div>
      ) : null}
      {wrapStickyTable ? wrapStickyTable(renderTable) : renderTable()}
      {hasPagination && resultPageCount > 1 ? (
        <SimplePagination
          ref={paginationRef}
          style={paginationStyle}
          maxPageItemCount={maxPageItemCount}
          pageCount={resultPageCount}
          currentPage={resultCurrentPage}
          onPageChange={resultOnPageChange}
        />
      ) : null}
    </div>
  );
});
