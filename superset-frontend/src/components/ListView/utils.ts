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
import { useEffect, useMemo, useRef, useState } from 'react';
import {
  Column,
  useFilters,
  usePagination,
  useRowSelect,
  useRowState,
  useSortBy,
  useTable,
} from 'react-table';
import type { ListViewColumn } from '@superset-ui/core/components/TableCollection';

import {
  NumberParam,
  StringParam,
  useQueryParams,
  QueryParamConfig,
} from 'use-query-params';

import rison from 'rison';
import { isEqual } from 'lodash-es';
import {
  ListViewFetchDataConfig as FetchDataConfig,
  ListViewFilter as Filter,
  ListViewFilterValue as FilterValue,
  InnerFilterValue,
  InternalFilter,
  SortColumn,
  ViewModeType,
} from './types';

type QueryFilterState = {
  [id: string]: FilterValue['value'];
};

// Define custom RisonParam for proper encoding/decoding; note that
// %, &, +, and # must be encoded to avoid breaking the url
const RisonParam: QueryParamConfig<
  QueryFilterState | undefined,
  QueryFilterState | undefined
> = {
  encode: data => {
    if (data === undefined || data === null) return undefined;

    const cleanData = JSON.parse(
      JSON.stringify(data, (key, value) =>
        value === undefined ? null : value,
      ),
    );

    return rison
      .encode(cleanData)
      .replace(/%/g, '%25')
      .replace(/&/g, '%26')
      .replace(/\+/g, '%2B')
      .replace(/#/g, '%23');
  },
  decode: (dataStr?: string | string[]) =>
    dataStr === undefined || Array.isArray(dataStr)
      ? undefined
      : (rison.decode(dataStr) as QueryFilterState),
};

export const SELECT_WIDTH = 176;
export const RANGE_WIDTH = 300;
export const WIDER_DROPDOWN_WIDTH = '300px';

export class ListViewError extends Error {
  name = 'ListViewError';
}

// apply update to elements of object list, returns new list
function updateInList<T>(list: T[], index: number, update: Partial<T>): T[] {
  const element = list.find((_, i) => index === i);

  return [
    ...list.slice(0, index),
    { ...element, ...update } as T,
    ...list.slice(index + 1),
  ];
}

function mergeCreateFilterValues(list: Filter[], updateObj: QueryFilterState) {
  return list.map(({ id, urlDisplay, operator }) => {
    const currentFilterId = urlDisplay || id;
    const update = updateObj[currentFilterId];

    return { id, urlDisplay, operator, value: update };
  });
}

// convert filters from UI objects to data objects
/** False for the open end of a range that has only a start or only an end. */
export const hasBound = (value: unknown): boolean =>
  value !== null && value !== undefined && value !== '';

export function convertFilters(fts: InternalFilter[]): FilterValue[] {
  return fts
    .filter(
      f =>
        !(
          typeof f.value === 'undefined' ||
          (Array.isArray(f.value) && !f.value.length)
        ),
    )
    .flatMap(({ value, operator, id }) => {
      // handle between filter using up to 2 api filters, omitting open bounds
      if (operator === 'between' && Array.isArray(value)) {
        const rangeFilters: FilterValue[] = [];
        if (hasBound(value[0])) {
          rangeFilters.push({
            value: value[0],
            operator: 'gt',
            id,
          });
        }
        if (hasBound(value[1])) {
          rangeFilters.push({
            value: value[1],
            operator: 'lt',
            id,
          });
        }
        return rangeFilters;
      }
      return {
        value,
        operator,
        id,
      };
    });
}

// convertFilters but to handle new decoded rison format
export function convertFiltersRison(
  filterObj: QueryFilterState,
  list: Filter[],
): FilterValue[] {
  const filters: FilterValue[] = [];
  const refs: Record<string, FilterValue> = {};

  Object.keys(filterObj).forEach(id => {
    const filter: FilterValue = {
      id,
      value: filterObj[id],
      // operator: filterObj[id][1], // TODO: can probably get rid of this
    };

    refs[id] = filter;
    filters.push(filter);
  });

  // Add operators from filter list
  list.forEach(value => {
    const currentFilterId = value.urlDisplay || value.id;
    const filter = refs[currentFilterId];

    if (filter) {
      filter.operator = value.operator;
      filter.id = value.id;
    }
  });

  return filters;
}

interface UseListViewConfig<D extends object = any> {
  fetchData: (conf: FetchDataConfig) => void;
  columns: ListViewColumn<D>[];
  data: D[];
  count: number;
  initialPageSize: number;
  initialSort?: SortColumn[];
  initialFilters?: Filter[];
  renderCard?: boolean;
  defaultViewMode?: ViewModeType;
  forceViewMode?: ViewModeType;
}

export function useListViewState<D extends object = any>({
  fetchData,
  columns,
  data,
  count,
  initialPageSize,
  initialFilters = [],
  initialSort = [],
  renderCard = false,
  defaultViewMode = 'card',
  forceViewMode,
}: UseListViewConfig<D>) {
  const [query, setQuery] = useQueryParams({
    filters: RisonParam,
    pageIndex: NumberParam,
    sortColumn: StringParam,
    sortOrder: StringParam,
    viewMode: StringParam,
  });

  const previousQuery = useRef(query);

  const initialSortBy = useMemo(
    () =>
      query.sortColumn && query.sortOrder
        ? [{ id: query.sortColumn, desc: query.sortOrder === 'desc' }]
        : initialSort,
    [initialSort, query.sortColumn, query.sortOrder],
  );

  const initialState = {
    filters: query.filters
      ? convertFiltersRison(query.filters, initialFilters)
      : [],
    pageIndex: query.pageIndex || 0,
    pageSize: initialPageSize,
    sortBy: initialSortBy,
  };

  const [viewMode, setViewMode] = useState<ViewModeType>(
    // forceViewMode overrides everything (used for mobile)
    forceViewMode ||
      (query.viewMode as ViewModeType) ||
      (renderCard ? defaultViewMode : 'table'),
  );

  // Update viewMode when forceViewMode changes (e.g., screen resize). When
  // forceViewMode is cleared (e.g., resizing from mobile back to desktop),
  // fall back to the persisted query param or the default view instead of
  // leaving the view stuck in the previously forced mode.
  useEffect(() => {
    if (forceViewMode) {
      setViewMode(forceViewMode);
    } else {
      setViewMode(
        (query.viewMode as ViewModeType) ||
          (renderCard ? defaultViewMode : 'table'),
      );
    }
    // Only react to forceViewMode transitions; query.viewMode, renderCard, and
    // defaultViewMode are read for their current values, not to retrigger
    // this effect on every change.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [forceViewMode]);

  const columnsWithFilter = useMemo(
    // add exact filter type so filters with falsy values are not filtered out
    () => columns.map(f => ({ ...f, filter: 'exact' })),
    [columns],
  );

  const {
    getTableProps,
    getTableBodyProps,
    headerGroups,
    rows,
    prepareRow,
    canPreviousPage,
    canNextPage,
    pageCount,
    gotoPage,
    setAllFilters,
    setSortBy,
    selectedFlatRows,
    toggleAllRowsSelected,
    state: { pageIndex, pageSize, sortBy, filters },
  } = useTable<D>(
    {
      // ListViewColumn is intentionally looser than react-table's own
      // Column<D> (see its definition for why); react-table only reads
      // these fields at runtime and doesn't care about the stricter typing.
      columns: columnsWithFilter as unknown as Column<D>[],
      data,
      disableFilters: true,
      disableSortRemove: true,
      initialState,
      manualFilters: true,
      manualPagination: true,
      manualSortBy: true,
      autoResetFilters: false,
      pageCount: Math.ceil(count / initialPageSize),
    },
    useFilters,
    useSortBy,
    usePagination,
    useRowState,
    useRowSelect,
  );

  const [internalFilters, setInternalFilters] = useState<InternalFilter[]>(
    query.filters && initialFilters.length
      ? mergeCreateFilterValues(initialFilters, query.filters)
      : [],
  );

  useEffect(() => {
    if (initialFilters.length) {
      setInternalFilters(
        mergeCreateFilterValues(
          initialFilters,
          query.filters ? query.filters : {},
        ),
      );
    }
  }, [initialFilters]);

  useEffect(() => {
    // Let URL navigation restore table state before writing or fetching it.
    if (!isEqual(previousQuery.current, query)) {
      return;
    }
    // From internalFilters, produce a simplified obj
    const filterObj: Record<string, InnerFilterValue> = {};

    internalFilters.forEach(filter => {
      if (
        filter.value !== undefined &&
        (typeof filter.value !== 'string' || filter.value.length > 0)
      ) {
        const currentFilterId = filter.urlDisplay || filter.id;
        filterObj[currentFilterId] = filter.value;
      }
    });

    const queryParams: {
      filters?: QueryFilterState;
      pageIndex: number;
      sortColumn?: string;
      sortOrder?: 'asc' | 'desc';
      viewMode?: ViewModeType;
    } = {
      filters: Object.keys(filterObj).length ? filterObj : undefined,
      pageIndex,
    };
    if (sortBy?.[0]?.id !== undefined && sortBy[0].id !== null) {
      queryParams.sortColumn = sortBy[0].id;
      queryParams.sortOrder = sortBy[0].desc ? 'desc' : 'asc';
    }

    if (renderCard) {
      queryParams.viewMode = viewMode;
    }

    const method =
      typeof query.pageIndex !== 'undefined' &&
      queryParams.pageIndex !== query.pageIndex
        ? 'pushIn'
        : 'replaceIn';

    setQuery(queryParams, method);

    fetchData({ pageIndex, pageSize, sortBy, filters });
  }, [fetchData, pageIndex, pageSize, sortBy, filters]);

  useEffect(() => {
    previousQuery.current = query;
    if (!isEqual(initialSortBy, sortBy)) {
      setSortBy(initialSortBy);
    }
    if (!isEqual(initialState.pageIndex, pageIndex)) {
      gotoPage(initialState.pageIndex);
    }
    const restoredInternalFilters = mergeCreateFilterValues(
      initialFilters,
      query.filters || {},
    );
    const restoredFilters = convertFilters(restoredInternalFilters);
    if (!isEqual(restoredFilters, filters)) {
      setAllFilters(restoredFilters);
    }
    if (!isEqual(restoredInternalFilters, internalFilters)) {
      setInternalFilters(restoredInternalFilters);
    }
  }, [query]);

  // Write a view-mode toggle to the URL right away (it otherwise waits for the
  // next fetch), so it is kept on refresh and when navigating back. A forced
  // view mode (mobile) is not the user's choice, so it is left out.
  const previousViewMode = useRef(viewMode);
  useEffect(() => {
    if (previousViewMode.current === viewMode) return;
    previousViewMode.current = viewMode;
    if (renderCard && !forceViewMode && query.viewMode !== viewMode) {
      setQuery({ viewMode }, 'replaceIn');
    }
    // Only react to view-mode changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [viewMode]);

  const applyFilterValue = (index: number, value: InnerFilterValue) => {
    setInternalFilters(currentInternalFilters => {
      // skip redundant updates
      if (currentInternalFilters[index].value === value) {
        return currentInternalFilters;
      }

      const update = { ...currentInternalFilters[index], value };
      const updatedFilters = updateInList(
        currentInternalFilters,
        index,
        update,
      );

      setAllFilters(convertFilters(updatedFilters));
      gotoPage(0); // clear pagination on filter
      return updatedFilters;
    });
  };

  return {
    canNextPage,
    canPreviousPage,
    getTableBodyProps,
    getTableProps,
    gotoPage,
    headerGroups,
    pageCount,
    prepareRow,
    rows,
    selectedFlatRows,
    setAllFilters,
    setSortBy,
    state: { pageIndex, pageSize, sortBy, filters, internalFilters, viewMode },
    toggleAllRowsSelected,
    applyFilterValue,
    setViewMode,
    query,
  };
}
