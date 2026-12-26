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

import { t } from '@apache-superset/core/translation';
import {
  ChartDataResponseResult,
  ensureIsArray,
  getChartMetadataRegistry,
  getClientErrorObject,
  getColumnLabel,
  getMetricLabel,
  isAdhocColumn,
  QueryFormColumn,
  QueryFormData,
  QueryFormMetric,
  QueryFormOrderBy,
  QueryData,
} from '@superset-ui/core';
import { styled } from '@apache-superset/core/theme';
import { Alert } from '@apache-superset/core/components';
import { EmptyState, Loading } from '@superset-ui/core/components';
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

const NO_ORDERBY: [string, boolean][] = [];

// The grid identifies columns by result label, so turn a query `orderby` into
// `[[label, isAscending]]`.
const toLabelledOrderby = (
  orderby: QueryFormOrderBy[] | undefined,
): [string, boolean][] =>
  ensureIsArray(orderby)
    .filter(
      (item): item is [QueryFormColumn | QueryFormMetric, boolean] =>
        item.length === 2 && item[0] != null,
    )
    .map(([col, asc]) => [
      isAdhocColumn(col)
        ? getColumnLabel(col)
        : getMetricLabel(col as QueryFormMetric),
      Boolean(asc),
    ]);

// `queriesResponse` is the loose `QueryData`; only reuse it when every entry is
// a full v1 result (colnames/coltypes/data arrays), else fall back to the API.
const isV1QueryResult = (query: QueryData): query is ChartDataResponseResult =>
  Array.isArray((query as ChartDataResponseResult).colnames) &&
  Array.isArray((query as ChartDataResponseResult).coltypes) &&
  Array.isArray((query as ChartDataResponseResult).data);

export const useResultsPane = ({
  isRequest,
  queryFormData,
  queryForce,
  ownState,
  errorMessage,
  setForceQuery,
  isVisible,
  canDownload,
  columnDisplayNames,
  queriesResponse,
}: ResultsPaneProps): ReactElement[] => {
  const metadata = getChartMetadataRegistry().get(
    queryFormData?.viz_type || queryFormData?.vizType,
  );

  const chartRowLimit = Number(queryFormData?.row_limit) || 10000;
  const [rowLimit, setRowLimit] = useState(1000);
  // A server-side sort belongs to the query it was applied to: once the chart
  // query changes, its columns may no longer exist, so the sort is dropped
  // rather than carried into the new query.
  const [serverSort, setServerSort] = useState<{
    formData: ResultsPaneProps['queryFormData'];
    orderby: [string, boolean][];
  }>({ formData: queryFormData, orderby: NO_ORDERBY });
  // Bumped when a sort is dropped, to remount the grid: it otherwise keeps the
  // dropped sort's arrow (and sorts the new rows client-side under it) while
  // the server returns them in the default order.
  const [gridEpoch, setGridEpoch] = useState(0);
  if (serverSort.formData !== queryFormData && serverSort.orderby.length > 0) {
    setGridEpoch(epoch => epoch + 1);
    setServerSort({ formData: queryFormData, orderby: NO_ORDERBY });
  }
  const orderby =
    serverSort.formData === queryFormData ? serverSort.orderby : NO_ORDERBY;
  // Server-side sort is only valid when the displayed columns map directly to
  // the SQL result. When the query has post-processing (e.g. pivot/cum/rolling),
  // `orderby` + `row_limit` are applied to the raw SQL *before* post-processing,
  // which changes the rows that feed those operations and corrupts the result.
  // In that case we fall back to client-side sorting of what the chart produced.
  // Start disabled (true) rather than false: detection below runs
  // asynchronously, and defaulting to "no post-processing" would let a sort
  // click during that window send a server-side orderby for a post-processed
  // query before we actually know it's safe to do so.
  const [hasPostProcessing, setHasPostProcessing] = useState(true);
  // The order each query returns rows in when the pane sends no `orderby`.
  const [defaultSorts, setDefaultSorts] = useState<[string, boolean][][]>([]);
  const [resultResp, setResultResp] = useState<QueryResultInterface[]>([]);
  const [isLoading, setIsLoading] = useState<boolean>(true);
  const [responseError, setResponseError] = useState<string>('');
  const queryCount = metadata?.queryObjectCount ?? 1;
  const isQueryCountDynamic = metadata?.dynamicQueryObjectCount;
  // Guards against an older, slower request resolving after a newer one
  // (e.g. rapid header-click re-sorts) and clobbering the latest result.
  const latestRequestId = useRef(0);

  const noOpInputChange = useCallback(() => {}, []);

  // Never exceed the chart's own row_limit
  const effectiveRowLimit = Math.min(rowLimit, chartRowLimit);

  // When this pane's own row-limit selector is stricter than the chart's
  // row_limit, it - not the chart - is what caps the result, so
  // RowCountLabel's default "chart" wording would be misleading (the chart's
  // configured row_limit was never actually reached).
  const limitReachedMessage =
    rowLimit < chartRowLimit
      ? t(
          'The row limit selected for this pane was reached. There may be more matching rows.',
        )
      : undefined;

  const cappedFormData = useMemo(
    () => ({
      ...queryFormData,
      row_limit: effectiveRowLimit,
      // A new `orderby` produces a new object, missing the cache below and
      // triggering a server-side re-query in the sorted order.
      ...(orderby.length > 0 && { orderby }),
    }),
    [queryFormData, effectiveRowLimit, orderby],
  );

  const handleRowLimitChange = useCallback(
    (limit: number) => {
      setRowLimit(limit);
      cache.delete(cappedFormData);
    },
    [cappedFormData],
  );

  const handleServerSort = useCallback(
    (nextOrderby: [string, boolean][]) => {
      // An empty sort keeps the shared `NO_ORDERBY`, so `cappedFormData`
      // stays the same object and the cached result is reused.
      setServerSort({
        formData: queryFormData,
        orderby: nextOrderby.length === 0 ? NO_ORDERBY : nextOrderby,
      });
    },
    [queryFormData],
  );

  useEffect(() => {
    // it's an invalid formData when gets a errorMessage
    if (errorMessage) return;
    if (!isRequest) return;

    // Tag this run so a stale response (from a request superseded by a
    // newer sort/row-limit change) can be ignored when it resolves.
    latestRequestId.current += 1;
    const requestId = latestRequestId.current;

    // The chart query and the results query produce identical SQL, so reuse the
    // chart's data instead of a second request. The chart always ran with a
    // row_limit >= effectiveRowLimit, so its first `effectiveRowLimit` rows
    // match what a dedicated results query would return — slice locally to keep
    // the row-limit dropdown working without a duplicate query. A server-side
    // sort needs rows the chart never fetched in that order, so it skips reuse.
    if (
      orderby.length === 0 &&
      queriesResponse?.length &&
      queriesResponse.every(isV1QueryResult)
    ) {
      const mapped = queriesResponse.map(q => {
        const result = q as ChartDataResponseResult;
        const limitedData = ensureIsArray(result.data).slice(
          0,
          effectiveRowLimit,
        );
        return {
          colnames: result.colnames,
          collabels: result.collabels,
          coltypes: result.coltypes,
          data: limitedData,
          rowcount: limitedData.length,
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
    setIsLoading(true);
    getChartDataRequest({
      formData: cappedFormData,
      force: queryForce,
      resultFormat: 'json',
      resultType: 'results',
      ownState,
    })
      .then(({ json }) => {
        cache.set(cappedFormData, json.result);
        if (requestId !== latestRequestId.current) return;
        setResultResp(ensureIsArray(json.result) as QueryResultInterface[]);
        setResponseError('');
        if (queryForce) {
          setForceQuery?.(false);
        }
      })
      .catch(response => {
        getClientErrorObject(response).then(({ error, message }) => {
          if (requestId !== latestRequestId.current) return;
          setResponseError(error || message || t('Sorry, an error occurred'));
        });
      })
      .finally(() => {
        if (requestId !== latestRequestId.current) return;
        setIsLoading(false);
      });
  }, [cappedFormData, isRequest, queriesResponse, effectiveRowLimit, orderby]);

  useEffect(() => {
    if (errorMessage) {
      setIsLoading(false);
    }
  }, [errorMessage]);

  // Detect whether the chart's query uses post-processing so server-side sort
  // can be disabled for it. Building the payload is query construction only
  // (no network), and the result does not depend on `orderby`, so it is keyed
  // on the base form data rather than `cappedFormData`.
  useEffect(() => {
    let cancelled = false;
    buildV1ChartDataPayload({
      formData: queryFormData as QueryFormData,
      force: false,
      resultFormat: 'json',
      resultType: 'results',
      // The results request sends `ownState`, which can set the orderby
      // (e.g. a server-paginated table's own header sort).
      ownState,
    })
      .then(payload => {
        if (!cancelled) {
          const queries = ensureIsArray(payload?.queries);
          setHasPostProcessing(
            queries.some(query => (query?.post_processing?.length ?? 0) > 0),
          );
          setDefaultSorts(
            queries.map(query => toLabelledOrderby(query?.orderby)),
          );
        }
      })
      .catch(() => {
        // If the payload can't be built, fall back to disabling server sort to
        // avoid producing incorrect results.
        if (!cancelled) {
          setHasPostProcessing(true);
          setDefaultSorts([]);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [queryFormData, ownState]);

  // Only replace the whole pane with a loader on the initial fetch. On a
  // re-sort/refetch we keep the existing pane mounted (with stale rows) so the
  // grid does not remount and lose its sort state; the loading state is surfaced
  // in-place instead.
  if (isLoading && resultResp.length === 0) {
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
  const resultRespToDisplay = isQueryCountDynamic
    ? resultResp
    : resultResp.slice(0, queryCount);

  return resultRespToDisplay.map((result, idx) => (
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
        effectiveRowLimit={effectiveRowLimit}
        limitReachedMessage={limitReachedMessage}
        onRowLimitChange={handleRowLimitChange}
        isLoading={isLoading}
        gridResetKey={gridEpoch}
        // Post-processing reorders rows after the SQL `orderby`, so that order
        // isn't what the grid shows.
        defaultSort={hasPostProcessing ? undefined : defaultSorts[idx]}
        onServerSort={
          // Client-side sort is exact when the full result fits within the row
          // limit, so only re-query when the rows were truncated. Post-processed
          // queries are always sorted client-side, since server-side `orderby`
          // would change the rows feeding post-processing (see hasPostProcessing).
          !hasPostProcessing && result.rowcount >= effectiveRowLimit
            ? handleServerSort
            : undefined
        }
      />
    </StyledDiv>
  ));
};
