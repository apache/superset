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
  cloneElement,
  ReactElement,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { useSelector } from 'react-redux';
import { t } from '@apache-superset/core/translation';
import {
  BinaryQueryObjectFilterClause,
  DatasourceType,
  ensureIsArray,
  JsonObject,
  QueryFormData,
  SupersetClient,
} from '@superset-ui/core';
import { css, useTheme } from '@apache-superset/core/theme';
import { GenericDataType } from '@apache-superset/core/common';
import { useResizeDetector } from 'react-resize-detector';
import BooleanCell from '@superset-ui/core/components/Table/cell-renderers/BooleanCell';
import NullCell from '@superset-ui/core/components/Table/cell-renderers/NullCell';
import TimeCell from '@superset-ui/core/components/Table/cell-renderers/TimeCell';
import { EmptyState, Loading } from '@superset-ui/core/components';
import { Alert } from '@apache-superset/core/components';
import { getDatasourceSamples } from 'src/components/Chart/chartAction';
import { PreformattedErrorDescription } from 'src/components/ErrorMessage/PreformattedErrorDescription';
import {
  Table,
  ColumnsType,
  ETableAction,
  SorterResult,
  SortOrder,
  TableSize,
} from '@superset-ui/core/components/Table';
import { RootState } from 'src/dashboard/types';
import { usePermissions } from 'src/hooks/usePermissions';
import { useToasts } from 'src/components/MessageToasts/withToasts';
import { safeStringify } from 'src/utils/safeStringify';
import HeaderWithRadioGroup from '@superset-ui/core/components/Table/header-renderers/HeaderWithRadioGroup';
import { useDatasetMetadataBar } from 'src/features/datasets/metadataBar/useDatasetMetadataBar';
import { Dataset } from '../types';
import TableControls from './DrillDetailTableControls';
import { getDrillPayload } from './utils';
import { ResultsPage } from './types';
import { datasetLabelLower } from 'src/features/semanticLayers/label';

const DEFAULT_PAGE_SIZE = 50;

interface DataType {
  [key: string]: any;
}

// Must be outside of the main component due to problems in
// react-resize-detector with conditional rendering
// https://github.com/maslianok/react-resize-detector/issues/178
function Resizable({ children }: { children: ReactElement }) {
  const { ref, height } = useResizeDetector();
  return (
    <div ref={ref} css={{ flex: 1 }}>
      {cloneElement(children, { height })}
    </div>
  );
}

enum TimeFormatting {
  Original,
  Formatted,
}

export default function DrillDetailPane({
  formData,
  initialFilters,
  dataset,
}: {
  formData: QueryFormData;
  initialFilters: BinaryQueryObjectFilterClause[];
  dataset?: Dataset;
}) {
  const theme = useTheme();
  const [pageIndex, setPageIndex] = useState(0);
  const [pageSize, setPageSize] = useState(DEFAULT_PAGE_SIZE);
  const [sortColumn, setSortColumn] = useState<string | undefined>();
  const [sortOrder, setSortOrder] = useState<SortOrder>(null);
  const lastPageIndex = useRef(pageIndex);
  // Bumped whenever the sort changes, so a page fetch that was already in
  // flight under the previous ordering can be told apart from the current
  // one and its (now stale) result ignored instead of being written into
  // the freshly-cleared page cache.
  const sortGeneration = useRef(0);
  const [filters, setFilters] = useState(initialFilters);
  const [isLoading, setIsLoading] = useState(false);
  const [responseError, setResponseError] = useState('');
  const [resultsPages, setResultsPages] = useState<Map<number, ResultsPage>>(
    new Map(),
  );
  const [timeFormatting, setTimeFormatting] = useState<
    Record<string, TimeFormatting>
  >({});

  const dashboardId = useSelector<RootState, number>(
    ({ dashboardInfo }) => dashboardInfo.id,
  );

  const SAMPLES_ROW_LIMIT = useSelector(
    (state: { common: { conf: JsonObject } }) =>
      state.common.conf.SAMPLES_ROW_LIMIT,
  );

  const ROW_LIMIT = useSelector(
    (state: { common: { conf: JsonObject } }) => state.common.conf.ROW_LIMIT,
  );

  const { canDownload } = usePermissions();
  const { addDangerToast } = useToasts();

  // Extract datasource ID/type from string ID
  const [datasourceId, datasourceType] = useMemo(
    () => formData.datasource.split('__'),
    [formData.datasource],
  );

  const { metadataBar: metadataBarComponent } = useDatasetMetadataBar({
    dataset,
  });

  // Get page of results
  const resultsPage = useMemo(() => {
    const nextResultsPage = resultsPages.get(pageIndex);
    if (nextResultsPage) {
      lastPageIndex.current = pageIndex;
      return nextResultsPage;
    }

    return resultsPages.get(lastPageIndex.current);
  }, [pageIndex, resultsPages]);

  // A lower-bound total only covers the rows up to the current page, so count
  // one row past it to keep the next page reachable.
  const recordCount =
    resultsPage && resultsPage.totalIsLowerBound
      ? resultsPage.total + 1
      : resultsPage?.total;

  const mappedColumns: ColumnsType<DataType> = useMemo(
    () =>
      resultsPage?.colNames.map((column, index) => ({
        key: column,
        dataIndex: column,
        // Server-side sort: antd only renders the indicator and fires onChange;
        // the sorted page is fetched from the server (see `orderby`).
        sorter: true,
        sortOrder: sortColumn === column ? sortOrder : null,
        title:
          resultsPage?.colTypes[index] === GenericDataType.Temporal ? (
            <HeaderWithRadioGroup
              headerTitle={dataset?.verbose_map?.[column] || column}
              groupTitle={t('Formatting')}
              groupOptions={[
                { label: t('Original value'), value: TimeFormatting.Original },
                {
                  label: t('Formatted value'),
                  value: TimeFormatting.Formatted,
                },
              ]}
              value={
                timeFormatting[column] === TimeFormatting.Original
                  ? TimeFormatting.Original
                  : TimeFormatting.Formatted
              }
              onChange={value =>
                setTimeFormatting(state => ({
                  ...state,
                  [column]: parseInt(value, 10) as TimeFormatting,
                }))
              }
            />
          ) : (
            dataset?.verbose_map?.[column] || column
          ),
        render: value => {
          if (value === true || value === false) {
            return <BooleanCell value={value} />;
          }
          if (value === null) {
            return <NullCell />;
          }
          if (
            resultsPage?.colTypes[index] === GenericDataType.Temporal &&
            timeFormatting[column] !== TimeFormatting.Original &&
            (typeof value === 'number' || value instanceof Date)
          ) {
            return <TimeCell value={value} />;
          }
          return String(value);
        },
        width: 150,
      })) || [],
    [
      resultsPage?.colNames,
      resultsPage?.colTypes,
      timeFormatting,
      dataset?.verbose_map,
      sortColumn,
      sortOrder,
    ],
  );

  const data: DataType[] = useMemo(
    () =>
      resultsPage?.data.map((row, index) =>
        resultsPage?.colNames.reduce(
          (acc, curr) => ({ ...acc, [curr]: row[curr] }),
          {
            key: index,
          },
        ),
      ) || [],
    [resultsPage?.colNames, resultsPage?.data],
  );

  // Server-side sort clause. Drill detail is a raw, paginated query, so sorting
  // must happen on the server to order the full dataset across pages rather than
  // just the current page.
  const orderby = useMemo<[string, boolean][]>(
    () =>
      sortColumn && sortOrder ? [[sortColumn, sortOrder === 'ascend']] : [],
    [sortColumn, sortOrder],
  );

  // Clear cache on reload button click
  const handleReload = useCallback(() => {
    setResponseError('');
    setResultsPages(new Map());
    setPageIndex(0);
  }, []);

  const handleDownload = useCallback(
    (exportType: 'csv' | 'xlsx') => {
      const drillPayload = getDrillPayload(formData, filters);
      if (!drillPayload) {
        addDangerToast(t('Unable to generate download payload'));
        return;
      }
      const payload: JsonObject = {
        datasource: {
          id: parseInt(datasourceId, 10),
          type: datasourceType,
        },
        queries: [
          {
            ...drillPayload,
            columns: [],
            metrics: [],
            // The export follows the sort on screen, so with a row cap it
            // holds the same rows the table shows first.
            orderby,
            row_limit: ROW_LIMIT,
            row_offset: 0,
          },
        ],
        result_type: 'drill_detail',
        result_format: exportType,
        force: false,
        form_data: { viz_type: formData.viz_type },
      };
      if (dashboardId) {
        payload.form_data = { viz_type: formData.viz_type, dashboardId };
      }
      SupersetClient.postForm('/api/v1/chart/data', {
        form_data: safeStringify(payload),
      }).catch(error => {
        addDangerToast(
          t('Failed to generate download: %s', error.message || error),
        );
      });
    },
    [
      formData,
      filters,
      datasourceId,
      datasourceType,
      ROW_LIMIT,
      dashboardId,
      addDangerToast,
      orderby,
    ],
  );

  const handleDownloadCSV = useCallback(
    () => handleDownload('csv'),
    [handleDownload],
  );

  const handleDownloadXLSX = useCallback(
    () => handleDownload('xlsx'),
    [handleDownload],
  );

  // Clear cache and reset page index if filters change
  useEffect(() => {
    setResponseError('');
    setResultsPages(new Map());
    setPageIndex(0);
  }, [filters]);

  // Update cache order if page in cache
  useEffect(() => {
    if (
      resultsPages.has(pageIndex) &&
      [...resultsPages.keys()].at(-1) !== pageIndex
    ) {
      const nextResultsPages = new Map(resultsPages);
      nextResultsPages.delete(pageIndex);
      setResultsPages(
        nextResultsPages.set(
          pageIndex,
          resultsPages.get(pageIndex) as ResultsPage,
        ),
      );
    }
  }, [pageIndex, resultsPages]);

  // Download page of results & trim cache if page not in cache
  useEffect(() => {
    if (!responseError && !isLoading && !resultsPages.has(pageIndex)) {
      setIsLoading(true);
      // Snapshot which sort this request was made under, so a response that
      // arrives after the sort has since changed again can be told apart
      // from the current one and dropped instead of contaminating the page
      // cache with rows fetched under a now-superseded ordering.
      const requestGeneration = sortGeneration.current;
      const jsonPayload = {
        ...getDrillPayload(formData, filters),
        ...(orderby.length > 0 && { orderby }),
      };
      const cachePageLimit = Math.ceil(SAMPLES_ROW_LIMIT / pageSize);
      getDatasourceSamples(
        datasourceType as DatasourceType,
        Number(datasourceId),
        false,
        jsonPayload,
        pageSize,
        pageIndex + 1,
        dashboardId,
      )
        .then(response => {
          if (requestGeneration !== sortGeneration.current) return;
          setResultsPages(
            prevResultsPages =>
              new Map([
                ...[...prevResultsPages.entries()].slice(-cachePageLimit + 1),
                [
                  pageIndex,
                  {
                    total: response.total_count,
                    totalIsLowerBound: Boolean(
                      response.total_count_is_lower_bound,
                    ),
                    data: response.data,
                    colNames: ensureIsArray(response.colnames),
                    colTypes: ensureIsArray(response.coltypes),
                  },
                ],
              ]),
          );
          setResponseError('');
        })
        .catch(error => {
          if (requestGeneration !== sortGeneration.current) return;
          setResponseError(`${error.name}: ${error.message}`);
        })
        .finally(() => {
          setIsLoading(false);
        });
    }
  }, [
    SAMPLES_ROW_LIMIT,
    datasourceId,
    datasourceType,
    filters,
    formData,
    isLoading,
    orderby,
    pageIndex,
    pageSize,
    responseError,
    resultsPages,
  ]);

  const bootstrapping = !responseError && !resultsPages.size;

  const allowHTML = formData.allow_render_html ?? true;

  let tableContent = null;
  if (responseError) {
    // Render error if page download failed
    tableContent = (
      <div
        css={css`
          margin-top: ${theme.sizeUnit * 4}px;
        `}
      >
        <Alert
          type="error"
          showIcon
          message={t('Failed to load drill-to-detail rows')}
          description={
            <PreformattedErrorDescription>
              {responseError}
            </PreformattedErrorDescription>
          }
        />
      </div>
    );
  } else if (bootstrapping) {
    // Render loading if first page hasn't loaded
    tableContent = <Loading />;
  } else if (resultsPage?.total === 0) {
    // Render empty state if no results are returned for page
    const title = t('No rows were returned for this %s', datasetLabelLower());
    tableContent = <EmptyState image="document.svg" title={title} />;
  } else {
    // Render table if at least one page has successfully loaded
    tableContent = (
      <Resizable>
        <Table
          data={data}
          columns={mappedColumns}
          size={TableSize.Small}
          defaultPageSize={DEFAULT_PAGE_SIZE}
          recordCount={recordCount}
          usePagination
          loading={isLoading}
          onChange={(pagination, _filters, sorter, extra) => {
            if (extra?.action === ETableAction.Sort) {
              const nextSorter = (
                Array.isArray(sorter) ? sorter[0] : sorter
              ) as SorterResult<DataType>;
              const column = nextSorter?.columnKey as string | undefined;
              const order = nextSorter?.order ?? null;
              // antd cycles ascend -> descend -> unsorted; clear when unsorted.
              setSortColumn(order ? column : undefined);
              setSortOrder(order);
              // Cached pages reflect the previous sort, so drop them and restart
              // from the first page with the new ordering. Bump the sort
              // generation too, so any fetch already in flight under the old
              // ordering is recognized as stale and ignored on arrival.
              sortGeneration.current += 1;
              setResultsPages(new Map());
              setPageIndex(0);
              return;
            }
            const newPageSize = pagination.pageSize ?? pageSize;
            if (newPageSize !== pageSize) {
              setPageSize(newPageSize);
              setResultsPages(new Map());
              setPageIndex(0);
            } else {
              setPageIndex(pagination.current ? pagination.current - 1 : 0);
            }
          }}
          resizable
          virtualize
          allowHTML={allowHTML}
        />
      </Resizable>
    );
  }

  return (
    <>
      {!bootstrapping && metadataBarComponent}
      {!bootstrapping && (
        <TableControls
          filters={filters}
          setFilters={setFilters}
          totalCount={resultsPage?.total}
          totalCountIsLowerBound={resultsPage?.totalIsLowerBound}
          loading={isLoading}
          onReload={handleReload}
          canDownload={canDownload}
          onDownloadCSV={handleDownloadCSV}
          onDownloadXLSX={handleDownloadXLSX}
          data={data}
          columnNames={resultsPage?.colNames}
        />
      )}
      {tableContent}
    </>
  );
}
