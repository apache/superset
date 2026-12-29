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
  QueryData,
} from '@superset-ui/core';
import { styled } from '@apache-superset/core/theme';
import { Alert } from '@apache-superset/core/components';
import { EmptyState, Loading } from '@superset-ui/core/components';
import { getChartDataRequest } from 'src/components/Chart/chartAction';
import { PreformattedErrorDescription } from 'src/components/ErrorMessage/PreformattedErrorDescription';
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

// The row limits whose rows were requested again after a refresh, by the data
// the chart got from it: the server caches the rows of each limit separately.
// Kept outside of the pane, because a dashboard mounts a new one every time
// "View as table" is opened.
const renewedLimits = new WeakMap<QueryData[], Set<number>>();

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
  const [resultResp, setResultResp] = useState<QueryResultInterface[]>([]);
  const [isLoading, setIsLoading] = useState<boolean>(true);
  const [responseError, setResponseError] = useState<string>('');
  const queryCount = metadata?.queryObjectCount ?? 1;
  const isQueryCountDynamic = metadata?.dynamicQueryObjectCount;
  const latestLoadId = useRef(0);
  const isRefreshPending = useRef(false);
  const limitsSinceRefresh = useRef<Set<number>>();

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
    () => ({ ...queryFormData, row_limit: effectiveRowLimit }),
    [queryFormData, effectiveRowLimit],
  );

  const handleRowLimitChange = useCallback(
    (limit: number) => {
      setRowLimit(limit);
      cache.delete(cappedFormData);
    },
    [cappedFormData],
  );

  // `queryForce` alone doesn't tell whether the rows are outdated. Explore clears
  // it after one request, which can be for another row limit or for the samples.
  useEffect(() => {
    if (queryForce) isRefreshPending.current = true;
  }, [queryForce]);

  // The rows are outdated once the chart has its new data. If the refresh is
  // stopped, they still match the chart.
  useEffect(() => {
    if (!isRefreshPending.current) return;
    isRefreshPending.current = false;
    const limits =
      (queriesResponse && renewedLimits.get(queriesResponse)) ||
      new Set<number>();
    if (queriesResponse) renewedLimits.set(queriesResponse, limits);
    limitsSinceRefresh.current = limits;
  }, [queriesResponse]);

  useEffect(() => {
    // it's an invalid formData when gets a errorMessage
    if (errorMessage) return;
    if (!isRequest) return;

    // Only the latest load may update the pane: a request can finish after the
    // chart's data or a newer request replaced it. This is not an effect cleanup
    // because `isRequest` also turns off when the user leaves the Results tab,
    // and the running request is still wanted then.
    latestLoadId.current += 1;
    const loadId = latestLoadId.current;
    const isSuperseded = () => loadId !== latestLoadId.current;

    // The chart query and the results query produce identical SQL, so reuse the
    // chart's data instead of a second request. The chart always ran with a
    // row_limit >= effectiveRowLimit, so its first `effectiveRowLimit` rows
    // match what a dedicated results query would return — slice locally to keep
    // the row-limit dropdown working without a duplicate query. With server
    // pagination the chart holds a single page, so request the rows instead.
    if (
      !queryFormData?.server_pagination &&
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
      // Rows requested earlier are older than the chart's data.
      cache.delete(cappedFormData);
      if (queryForce) {
        setForceQuery?.(false);
      }
      setIsLoading(false);
      return;
    }

    const limits = limitsSinceRefresh.current;
    const force = !!limits && !limits.has(effectiveRowLimit);
    if (force) cache.delete(cappedFormData);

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
      force,
      resultFormat: 'json',
      resultType: 'results',
      ownState,
    })
      .then(({ json }) => {
        if (isSuperseded()) return;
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
        if (isSuperseded()) return;
        setIsLoading(false);
      });
  }, [cappedFormData, isRequest, queriesResponse, effectiveRowLimit]);

  useEffect(() => {
    if (errorMessage) {
      setIsLoading(false);
    }
  }, [errorMessage]);

  if (isLoading) {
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
      />
    </StyledDiv>
  ));
};
