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
  useState,
  useEffect,
  useMemo,
  useRef,
  ReactElement,
  useCallback,
} from 'react';
import { isEqual, omit, pick } from 'lodash-es';

import { t } from '@apache-superset/core/translation';
import {
  ChartDataResponseResult,
  ensureIsArray,
  getChartMetadataRegistry,
  getClientErrorObject,
  QueryFormData,
  QueryData,
} from '@superset-ui/core';
import { styled } from '@apache-superset/core/theme';
import { Alert } from '@apache-superset/core/components';
import { EmptyState, Loading } from '@superset-ui/core/components';
import { isTreeQueryMode } from '@superset-ui/plugin-chart-ag-grid-table';
import { getChartDataRequest } from 'src/components/Chart/chartAction';
import { PreformattedErrorDescription } from 'src/components/ErrorMessage/PreformattedErrorDescription';
import { buildV1ChartDataPayload } from 'src/explore/exploreUtils';
import { ResultsPaneProps, QueryResultInterface } from '../types';
import { SingleQueryResultPane } from './SingleQueryResultPane';
import { TableControls, ROW_LIMIT_OPTIONS } from './DataTableControls';

const ErrorAlertWrapper = styled.div`
  margin-top: ${({ theme }) => `${theme.sizeUnit * 4}px`};
`;

const StyledDiv = styled.div`
  ${() => `
    display: flex;
    height: 100%;
    flex-direction: column;
    `}
`;

const cache = new WeakMap();

// The row limits whose rows were already requested past the server's cache, by
// the chart data they belong to: the server caches the rows of each limit
// separately. Kept outside of the pane, because a dashboard mounts a new one
// every time "View as table" is opened.
const renewedLimits = new WeakMap<QueryData[], Set<number>>();

type ChartQuery = Pick<ResultsPaneProps, 'queryFormData' | 'ownState'>;

const PAGE_STATE = ['currentPage', 'pageSize'];
// State that doesn't change which rows the table has
const VIEW_STATE = [
  'clientView',
  'chartState',
  'columnOrder',
  'lastFilteredColumn',
  'lastFilteredInputPosition',
];

// What decides which rows the table has. Explore can write the same state in
// two ways: with another `id` for the sorted column, and `{}` for no filters.
const getRowsQuery = ({ queryFormData, ownState }: ChartQuery) => ({
  ...omit(ownState, [...PAGE_STATE, ...VIEW_STATE]),
  queryFormData,
  sortBy: ensureIsArray(ownState?.sortBy).map(({ key, desc }) => [key, desc]),
  agGridFilterModel: ownState?.agGridFilterModel ?? {},
});

const isPageTurn = (previous: ChartQuery, current: ChartQuery) =>
  !isEqual(
    pick(previous.ownState, PAGE_STATE),
    pick(current.ownState, PAGE_STATE),
  ) && isEqual(getRowsQuery(previous), getRowsQuery(current));

const getRowLimit = (limit: unknown) => Number(limit) || 10000;

type Orderby = [string, boolean][];
const NO_SORT: Orderby = [];
// A column no chart has, to check that a plugin puts the pane's sort first
const SORT_PROBE: Orderby = [['__results_pane_sort_probe__', false]];

// The pane's column sort replaces the chart's saved raw-mode sort
// (`order_by_cols`) and the sort of a server-paginated table (`sortBy` in the
// state) for this request, so the clicked column decides which rows come back.
export const withPaneSort = <T extends object>(
  formData: T,
  orderby: Orderby,
): T =>
  orderby.length > 0
    ? ({ ...omit(formData, 'order_by_cols'), orderby } as T)
    : formData;

export const getRequestOwnState = (
  ownState: ResultsPaneProps['ownState'],
  orderby: Orderby,
) =>
  // The grid's own copy of the header filters. The chart's query leaves it
  // out as well, because the same filters are also in the state as SQL.
  omit(ownState, [
    'agGridFilterModel',
    ...(orderby.length > 0 ? ['sortBy'] : []),
  ]);

// `queriesResponse` is the loose `QueryData`; only reuse it when every entry is
// a full v1 result (colnames/coltypes/data arrays), else fall back to the API.
const isV1QueryResult = (query: QueryData): query is ChartDataResponseResult =>
  Array.isArray((query as ChartDataResponseResult).colnames) &&
  Array.isArray((query as ChartDataResponseResult).coltypes) &&
  Array.isArray((query as ChartDataResponseResult).data);

export const useResultsPane = ({
  isRequest,
  queryFormData: latestFormData,
  queryForce,
  chartStatus,
  ownState: latestOwnState,
  errorMessage,
  setForceQuery,
  isVisible,
  canDownload,
  columnDisplayNames,
  queriesResponse,
}: ResultsPaneProps): ReactElement[] => {
  const lastChartData = useRef<
    (ChartQuery & Pick<ResultsPaneProps, 'queriesResponse'>) | null
  >(null);
  // While a query runs, and after it was stopped, the chart still shows the data
  // of the query before it. The rows have to match that data.
  const isDataOfLastQuery =
    chartStatus === 'loading' || chartStatus === 'stopped';
  const { queryFormData, ownState } =
    isDataOfLastQuery && lastChartData.current?.queriesResponse
      ? lastChartData.current
      : { queryFormData: latestFormData, ownState: latestOwnState };

  const metadata = getChartMetadataRegistry().get(
    queryFormData?.viz_type || queryFormData?.vizType,
  );

  const chartRowLimit = getRowLimit(queryFormData?.row_limit);
  const [rowLimit, setRowLimit] = useState(1000);
  // A sort belongs to the chart query it was clicked on. Another datasource,
  // chart type or any other change to the query drops it, so it never reaches
  // a request for a different query.
  const [sort, setSort] = useState<{
    formData: ResultsPaneProps['queryFormData'];
    orderby: Orderby;
  } | null>(null);
  const orderby = useMemo(
    () =>
      sort && isEqual(sort.formData, queryFormData) ? sort.orderby : NO_SORT,
    [sort, queryFormData],
  );
  // Server-side sort is only valid when the displayed columns map directly to
  // the SQL result and the plugin puts the requested order first. When the
  // query has post-processing (e.g. pivot/cum/rolling), `orderby` + `row_limit`
  // are applied to the raw SQL *before* post-processing, which changes the rows
  // that feed those operations and corrupts the result. In that case we fall
  // back to client-side sorting of what the chart produced. The check runs
  // asynchronously and belongs to the query it was made for, so until it has
  // answered for the current query, server-side sort stays off.
  const [sortSupport, setSortSupport] = useState<{
    formData: ResultsPaneProps['queryFormData'];
    isSupported: boolean;
  } | null>(null);
  const canSortOnServer =
    !!sortSupport?.isSupported && isEqual(sortSupport.formData, queryFormData);
  const [resultResp, setResultResp] = useState<QueryResultInterface[]>([]);
  const [isLoading, setIsLoading] = useState<boolean>(true);
  // Whether the running request only re-sorts the rows on screen. Those stay
  // mounted while it runs, so the grid keeps its sort state; any other request
  // replaces the pane with a loader.
  const [isResorting, setIsResorting] = useState(false);
  const isSortRequested = useRef(false);
  const [responseError, setResponseError] = useState<string>('');
  const queryCount = metadata?.queryObjectCount ?? 1;
  const isQueryCountDynamic = metadata?.dynamicQueryObjectCount;
  const latestLoadId = useRef(0);
  const isForcedQuery = useRef(queryForce);
  const limitsSinceFreshData = useRef<Set<number>>();
  // The request for the rows that has not answered yet
  const runningLoad = useRef<{
    id: number;
    formData: typeof queryFormData;
    rowsQuery: ReturnType<typeof getRowsQuery>;
    isForced: boolean;
  } | null>(null);

  const noOpInputChange = useCallback(() => {}, []);

  // Never exceed the chart's own row_limit
  const effectiveRowLimit = Math.min(rowLimit, chartRowLimit);

  // Explore can pass a new form data object with the same content, such as after
  // a control was changed and changed back. Keep the last one then, because the
  // rows are cached by it.
  const lastFormData = useRef<typeof queryFormData>();
  const cappedFormData = useMemo(() => {
    // A new `orderby` produces a new object, missing the cache below and
    // triggering a server-side re-query in the sorted order.
    const formData = {
      ...withPaneSort(queryFormData, orderby),
      row_limit: effectiveRowLimit,
    };
    if (!isEqual(lastFormData.current, formData)) {
      lastFormData.current = formData;
    }
    return lastFormData.current as typeof formData;
  }, [queryFormData, effectiveRowLimit, orderby]);

  // Whether the chart's current query is forced. This can't be told when its data
  // arrives, because Explore clears `queryForce` after the first request of this
  // pane or of the samples.
  useEffect(() => {
    if (chartStatus === 'loading') isForcedQuery.current = queryForce;
  }, [chartStatus]);

  // When the chart gets new data, the rows requested before are outdated, unless
  // it only shows another page of them.
  useEffect(() => {
    const previous = lastChartData.current;
    lastChartData.current = { queriesResponse, queryFormData, ownState };
    if (
      !isForcedQuery.current &&
      previous?.queriesResponse &&
      isPageTurn(previous, { queryFormData, ownState })
    ) {
      return;
    }

    cache.delete(cappedFormData);
    // Ignore a request for the outdated rows that is still running.
    latestLoadId.current += 1;

    // The server caches the rows apart from the chart's data, so fresh data
    // needs a fresh request.
    const isFresh =
      isForcedQuery.current ||
      (!!queriesResponse?.[0]?.data && !queriesResponse[0].is_cached);
    if (!isFresh) {
      limitsSinceFreshData.current = undefined;
      return;
    }
    const limits =
      (queriesResponse && renewedLimits.get(queriesResponse)) ||
      new Set<number>();
    if (queriesResponse) renewedLimits.set(queriesResponse, limits);
    limitsSinceFreshData.current = limits;
  }, [queriesResponse]);

  const handleServerSort = useCallback(
    (nextOrderby: Orderby) => {
      isSortRequested.current = true;
      setSort({ formData: queryFormData, orderby: nextOrderby });
    },
    [queryFormData],
  );

  useEffect(() => {
    // it's an invalid formData when gets a errorMessage
    if (errorMessage) return;
    if (!isRequest) return;

    // The rows are already on their way. The chart only turned a page, or the
    // user came back to this tab, so a second request would bring the same.
    if (
      runningLoad.current?.id === latestLoadId.current &&
      runningLoad.current.formData === cappedFormData
    ) {
      return;
    }

    // Only the latest load may update the pane: a request can finish after the
    // chart's data or a newer request replaced it. This is not an effect cleanup
    // because `isRequest` also turns off when the user leaves the Results tab,
    // and the running request is still wanted then.
    latestLoadId.current += 1;
    const loadId = latestLoadId.current;
    const isSuperseded = () => loadId !== latestLoadId.current;

    // The chart query and the results query produce identical SQL, so reuse the
    // chart's data instead of a second request, and slice it locally to keep the
    // row-limit dropdown working. The chart's own row_limit is already applied to
    // this data. Don't apply it again: the second query of a mixed chart has a
    // limit of its own, and resampling adds rows after the limit. With server
    // pagination the chart holds a single page, so request the rows instead.
    // Tree mode hides that setting, but a saved chart can still have it, and
    // its results query returns a single page too.
    // A server-side sort needs rows the chart never fetched in that order, so
    // it skips reuse.
    if (
      orderby.length === 0 &&
      (!queryFormData?.server_pagination || isTreeQueryMode(queryFormData)) &&
      queriesResponse?.length &&
      queriesResponse.every(isV1QueryResult)
    ) {
      const mapped = queriesResponse.map(q => {
        const result = q as ChartDataResponseResult;
        const limitedData = ensureIsArray(result.data).slice(0, rowLimit);
        return {
          colnames: result.colnames,
          collabels: result.collabels,
          coltypes: result.coltypes,
          data: limitedData,
          rowcount: limitedData.length,
          sql_rowcount: result.sql_rowcount,
        };
      }) as unknown as QueryResultInterface[];
      setResultResp(mapped);
      setResponseError('');
      if (queryForce) {
        setForceQuery?.(false);
      }
      setIsLoading(false);
      return;
    }

    // Fallback: use cached data
    if (cache.has(cappedFormData)) {
      setResultResp(
        ensureIsArray(cache.get(cappedFormData)) as QueryResultInterface[],
      );
      setResponseError('');
      if (queryForce) {
        setForceQuery?.(false);
      }
      setIsLoading(false);
      return;
    }

    // Fallback: fetch from API (legacy charts without queriesResponse)
    const limits = limitsSinceFreshData.current;
    const isForced = !!limits && !limits.has(effectiveRowLimit);
    const rowsQuery = getRowsQuery({ queryFormData: cappedFormData, ownState });
    runningLoad.current = {
      id: loadId,
      formData: cappedFormData,
      rowsQuery,
      isForced,
    };
    setIsResorting(isSortRequested.current);
    isSortRequested.current = false;
    setIsLoading(true);
    getChartDataRequest({
      formData: cappedFormData,
      force: isForced,
      resultFormat: 'json',
      resultType: 'results',
      ownState: getRequestOwnState(ownState, orderby),
    })
      .then(({ json }) => {
        if (isSuperseded()) {
          // Show these rows until a newer request for the same ones answers.
          // With an auto-refresh that is faster than the requests, there is
          // always a newer one, and the pane would never stop loading. But don't
          // show rows that can come from the cache if the newer request skips it.
          const running = runningLoad.current;
          if (
            running?.id === latestLoadId.current &&
            (isForced || !running.isForced) &&
            isEqual(running.rowsQuery, rowsQuery)
          ) {
            setResultResp(ensureIsArray(json.result) as QueryResultInterface[]);
            setResponseError('');
            setIsLoading(false);
          }
          return;
        }
        setResultResp(ensureIsArray(json.result) as QueryResultInterface[]);
        setResponseError('');
        cache.set(cappedFormData, json.result);
        limits?.add(effectiveRowLimit);
        if (queryForce) {
          setForceQuery?.(false);
        }
      })
      .catch(response => {
        getClientErrorObject(response).then(({ error, message }) => {
          if (isSuperseded()) return;
          setResponseError(error || message || t('Sorry, an error occurred'));
        });
      })
      .finally(() => {
        if (runningLoad.current?.id === loadId) runningLoad.current = null;
        if (isSuperseded()) return;
        setIsLoading(false);
      });
  }, [cappedFormData, isRequest, queriesResponse, rowLimit, orderby]);

  useEffect(() => {
    if (errorMessage) {
      setIsLoading(false);
    }
  }, [errorMessage]);

  // Check whether the chart's query can be sorted on the server: no
  // post-processing, and the plugin builds a query whose first sort key is the
  // one the pane asks for. Building the payload is query construction only (no
  // network), with a probe sort in place of a real one, so it is keyed on the
  // base form data rather than `cappedFormData`.
  useEffect(() => {
    let cancelled = false;
    const formData = queryFormData;
    buildV1ChartDataPayload({
      formData: withPaneSort(formData as QueryFormData, SORT_PROBE),
      force: false,
      resultFormat: 'json',
      resultType: 'results',
      ownState: getRequestOwnState(ownState, SORT_PROBE),
    })
      .then(payload => {
        if (cancelled) return;
        const queries = ensureIsArray(payload?.queries);
        setSortSupport({
          formData,
          isSupported:
            queries.length > 0 &&
            !queries.some(query => (query?.post_processing?.length ?? 0) > 0) &&
            isEqual(queries[0]?.orderby?.[0], SORT_PROBE[0]),
        });
      })
      .catch(() => {
        // If the payload can't be built, fall back to disabling server sort to
        // avoid producing incorrect results.
        if (!cancelled) setSortSupport({ formData, isSupported: false });
      });
    return () => {
      cancelled = true;
    };
  }, [queryFormData]);

  // A re-sort keeps the pane mounted (with the old rows) so the grid does not
  // remount and lose its sort state; the loading state is surfaced in place.
  if (isLoading && (resultResp.length === 0 || !isResorting)) {
    return Array(queryCount).fill(<Loading />);
  }

  if (errorMessage) {
    const title = t('Run a query to display results');
    return Array(queryCount).fill(
      <EmptyState image="document.svg" title={title} size="small" />,
    );
  }

  if (responseError) {
    const err = (
      <>
        <TableControls
          data={[]}
          columnNames={[]}
          columnTypes={[]}
          rowcount={0}
          datasourceId={queryFormData.datasource}
          onInputChange={noOpInputChange}
          isLoading={false}
          canDownload={canDownload}
        />
        <ErrorAlertWrapper>
          <Alert
            type="error"
            showIcon
            message={t('Failed to load results')}
            description={
              <PreformattedErrorDescription>
                {responseError}
              </PreformattedErrorDescription>
            }
          />
        </ErrorAlertWrapper>
      </>
    );
    return Array(queryCount).fill(err);
  }

  if (resultResp.length === 0) {
    const title = t('No results were returned for this query');
    return Array(queryCount).fill(
      <EmptyState image="document.svg" title={title} size="small" />,
    );
  }
  const isServerPaginated = !!queryFormData?.server_pagination;
  const resultRespToDisplay = isQueryCountDynamic
    ? resultResp
    : resultResp.slice(0, queryCount);

  return resultRespToDisplay.map((result, idx) => {
    // The second query of a mixed chart has a row limit of its own
    const queryRowLimit =
      idx === 1 && queryFormData.row_limit_b != null
        ? getRowLimit(queryFormData.row_limit_b)
        : chartRowLimit;
    // Whether the chart's limit is what caps the rows, and not the stricter one
    // of this pane. Resampling adds rows after the chart's limit, so compare it
    // with the rows before that.
    const isCappedByChart =
      queryRowLimit <= rowLimit &&
      (result.sql_rowcount ?? result.rowcount) >= queryRowLimit;
    return (
      <StyledDiv key={idx}>
        <SingleQueryResultPane
          data={result.data}
          colnames={result.colnames}
          collabels={result.collabels}
          coltypes={result.coltypes}
          rowcount={result.rowcount}
          datasourceId={queryFormData.datasource}
          isVisible={isVisible ?? true}
          canDownload={canDownload}
          columnDisplayNames={columnDisplayNames}
          rowLimit={rowLimit}
          rowLimitOptions={ROW_LIMIT_OPTIONS}
          effectiveRowLimit={isCappedByChart ? queryRowLimit : rowLimit}
          // RowCountLabel's default wording is about the chart's limit
          limitReachedMessage={
            isCappedByChart
              ? undefined
              : t(
                  'The row limit selected for this pane was reached. There may be more matching rows.',
                )
          }
          onRowLimitChange={setRowLimit}
          isLoading={isLoading}
          onServerSort={
            // Client-side sort is exact only when these rows are the full
            // result: not a single page of a server-paginated chart, and not
            // cut off by the row limit. Otherwise re-query, when the query can
            // be sorted on the server at all (see sortSupport).
            canSortOnServer &&
            (isServerPaginated ||
              (result.sql_rowcount ?? result.rowcount) >= effectiveRowLimit)
              ? handleServerSort
              : undefined
          }
        />
      </StyledDiv>
    );
  });
};
