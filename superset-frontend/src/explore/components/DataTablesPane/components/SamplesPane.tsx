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
import { useState, useEffect, useMemo, useCallback, useRef } from 'react';
import { t } from '@apache-superset/core/translation';
import { ensureIsArray } from '@superset-ui/core';
import { datasetLabelLower } from 'src/features/semanticLayers/label';
import { styled } from '@apache-superset/core/theme';
import { Alert } from '@apache-superset/core/components';
import { EmptyState, Loading } from '@superset-ui/core/components';
import { GenericDataType } from '@apache-superset/core/common';
import { PreformattedErrorDescription } from 'src/components/ErrorMessage/PreformattedErrorDescription';
import { GridTable } from 'src/components/GridTable';
import { GridSize } from 'src/components/GridTable/constants';
import { getDatasourceSamples } from 'src/components/Chart/chartAction';
import { getDrillPayload } from 'src/components/Chart/DrillDetail/utils';
import {
  useGridColumns,
  useKeywordFilter,
  useGridHeight,
} from './useGridResultTable';
import { TableControls, ROW_LIMIT_OPTIONS } from './DataTableControls';
import { SamplesPaneProps } from '../types';

const ErrorAlertWrapper = styled.div`
  margin-top: ${({ theme }) => `${theme.sizeUnit * 4}px`};
`;

const GridContainer = styled.div`
  flex: 1;
  min-height: 0;
  position: relative;
`;

const GridSizer = styled.div`
  position: absolute;
  inset: 0;
`;

const DEFAULT_ROW_LIMIT = 100;

export const SamplesPane = ({
  isRequest,
  datasource,
  queryFormData,
  queryForce,
  setForceQuery,
  canDownload,
  dashboardId,
}: SamplesPaneProps) => {
  const [filterText, setFilterText] = useState('');
  const [rowLimit, setRowLimit] = useState(DEFAULT_ROW_LIMIT);
  const [data, setData] = useState<Record<string, any>[][]>([]);
  const [colnames, setColnames] = useState<string[]>([]);
  const [collabels, setCollabels] = useState<string[]>([]);
  const [coltypes, setColtypes] = useState<GenericDataType[]>([]);
  const [isLoading, setIsLoading] = useState<boolean>(false);
  const [rowcount, setRowCount] = useState<number>(0);
  const [rowcountIsLowerBound, setRowcountIsLowerBound] =
    useState<boolean>(false);
  const [responseError, setResponseError] = useState<string>('');
  const { gridHeight, measuredRef } = useGridHeight();
  const datasourceId = useMemo(
    () => `${datasource.id}__${datasource.type}`,
    [datasource],
  );

  // The marker must have the same lifetime as the rows. Removing the Samples
  // tab discards the pane even if the chart query stays the same.
  const request = useMemo(
    () => ({ datasourceId, queryFormData, rowLimit, dashboardId }),
    [datasourceId, queryFormData, rowLimit, dashboardId],
  );
  const loaded = useRef<typeof request | null>(null);
  const pending = useRef<{ request: typeof request; force: boolean } | null>(
    null,
  );

  useEffect(
    () => () => {
      pending.current = null;
    },
    [request],
  );

  useEffect(() => {
    if (isRequest && (queryForce || loaded.current !== request)) {
      // Results can clear the shared force flag while Samples is still loading.
      // Only a forced refresh may supersede a matching, unforced request.
      if (
        pending.current?.request === request &&
        (pending.current.force || !queryForce)
      ) {
        return;
      }
      const flight = { request, force: queryForce };
      pending.current = flight;
      loaded.current = null;
      setIsLoading(true);
      const payload =
        getDrillPayload(
          queryFormData as Parameters<typeof getDrillPayload>[0],
        ) ?? {};
      getDatasourceSamples(
        datasource.type,
        datasource.id,
        queryForce,
        payload,
        rowLimit,
        1,
        dashboardId,
      )
        .then(response => {
          if (pending.current !== flight) return;
          pending.current = null;
          // A 200 that carries no `result` payload resolves to undefined here.
          // Read through it so the pane falls back to its empty state instead
          // of throwing a TypeError that surfaces as an internal error message.
          const rows = ensureIsArray(response?.data);
          setData(rows);
          setColnames(ensureIsArray(response?.colnames));
          setColtypes(ensureIsArray(response?.coltypes));
          setCollabels(ensureIsArray(response?.collabels));
          // Fall back to the rows actually returned rather than to zero: the
          // controls only render when there are rows, and a hardcoded 0 would
          // label a populated table as "0 rows".
          setRowCount(response?.rowcount ?? rows.length);
          // Partitioned datasets skip the exact COUNT(*), which would scan the
          // whole table; the backend flags instead that rows exist past this
          // page. `total_count` itself is not needed here.
          setRowcountIsLowerBound(
            Boolean(response?.total_count_is_lower_bound),
          );
          setResponseError('');
          loaded.current = request;
          setIsLoading(false);
          if (queryForce) {
            setForceQuery?.(false);
          }
        })
        .catch(error => {
          if (pending.current !== flight) return;
          pending.current = null;
          setData([]);
          setColnames([]);
          setCollabels([]);
          setColtypes([]);
          setRowcountIsLowerBound(false);
          setResponseError(`${error.name}: ${error.message}`);
          setIsLoading(false);
        });
    }
  }, [
    datasource.id,
    datasource.type,
    request,
    queryFormData,
    isRequest,
    queryForce,
    rowLimit,
    dashboardId,
    setForceQuery,
  ]);

  const columns = useGridColumns(colnames, coltypes, collabels, data);
  const keywordFilter = useKeywordFilter(filterText, colnames, coltypes);
  // Samples aren't capped by a chart's row_limit, just this pane's own
  // page-size selector, so RowCountLabel's default "chart" wording is wrong here.
  const limitReachedMessage = t(
    'The sample row limit was reached. This %s may contain more rows.',
    datasetLabelLower(),
  );

  const handleInputChange = useCallback(
    (input: string) => setFilterText(input),
    [],
  );

  if (isLoading) {
    return <Loading />;
  }

  if (responseError) {
    return (
      <>
        <TableControls
          data={data}
          columnNames={colnames}
          columnTypes={coltypes}
          rowcount={rowcount}
          rowcountIsLowerBound={rowcountIsLowerBound}
          datasourceId={datasourceId}
          onInputChange={handleInputChange}
          filterText={filterText}
          isLoading={isLoading}
          canDownload={canDownload}
          rowLimit={rowLimit}
          rowLimitOptions={ROW_LIMIT_OPTIONS}
          limitReachedMessage={limitReachedMessage}
          onRowLimitChange={setRowLimit}
        />
        <ErrorAlertWrapper>
          <Alert
            type="error"
            showIcon
            message={t('Failed to load samples')}
            description={
              <PreformattedErrorDescription>
                {responseError}
              </PreformattedErrorDescription>
            }
          />
        </ErrorAlertWrapper>
      </>
    );
  }

  if (data.length === 0) {
    const title = t(
      'No samples were returned for this %s',
      datasetLabelLower(),
    );
    return <EmptyState image="document.svg" title={title} />;
  }

  return (
    <>
      <TableControls
        data={data}
        columnNames={colnames}
        columnTypes={coltypes}
        rowcount={rowcount}
        rowcountIsLowerBound={rowcountIsLowerBound}
        datasourceId={datasourceId}
        onInputChange={handleInputChange}
        filterText={filterText}
        isLoading={isLoading}
        canDownload={canDownload}
        rowLimit={rowLimit}
        rowLimitOptions={ROW_LIMIT_OPTIONS}
        limitReachedMessage={limitReachedMessage}
        onRowLimitChange={setRowLimit}
      />
      <GridContainer>
        <GridSizer ref={measuredRef}>
          <GridTable
            data={data}
            columns={columns}
            height={gridHeight}
            size={GridSize.Small}
            externalFilter={keywordFilter}
            showRowNumber
          />
        </GridSizer>
      </GridContainer>
    </>
  );
};
