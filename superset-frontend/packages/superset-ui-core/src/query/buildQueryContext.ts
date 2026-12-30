/*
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

import buildQueryObject from './buildQueryObject';
import DatasourceKey from './DatasourceKey';
import { DatasourceType } from './types/Datasource';
import { QueryFieldAliases, QueryFormData } from './types/QueryFormData';
import { QueryContext, QueryObject } from './types/Query';
import { SetDataMaskHook } from '../chart';
import { JsonObject } from '../connection';
import { TimeGranularity } from '../time-format/types';
import { normalizeTimeColumn } from './normalizeTimeColumn';
import { isXAxisSet } from './getXAxis';

const WRAP_IN_ARRAY = (baseQueryObject: QueryObject) => [baseQueryObject];

// Operator-configured durations (for example P2W) can extend the built-ins.
function isDuration(value: unknown): value is TimeGranularity {
  return (
    typeof value === 'string' &&
    /^P(?=\d|T\d)(?:\d+(?:[.,]\d+)?Y)?(?:\d+(?:[.,]\d+)?M)?(?:\d+(?:[.,]\d+)?W)?(?:\d+(?:[.,]\d+)?D)?(?:T(?=\d)(?:\d+(?:[.,]\d+)?H)?(?:\d+(?:[.,]\d+)?M)?(?:\d+(?:[.,]\d+)?S)?)?$/.test(
      value,
    )
  );
}

// Box Plot and explicitly grained x-axes retain the saved grain even when
// dashboard extras specify a different default. Align only generated pairs.
function keepSavedAxisGrain(form: QueryFormData, query: QueryObject) {
  const grain = query.extras?.time_grain_sqla;
  const axis = form.x_axis;
  if (!isDuration(grain)) return query;
  for (const column of query.columns ?? []) {
    if (
      typeof column !== 'string' &&
      column.columnType === 'BASE_AXIS' &&
      column.isColumnReference &&
      (!query.granularity || query.granularity === column.sqlExpression) &&
      (form.viz_type === 'box_plot' ||
        (axis?.timeGrain === column.timeGrain &&
          axis?.sqlExpression === column.sqlExpression))
    ) {
      const saved = column.timeGrain;
      if (isDuration(saved) && saved !== grain) {
        return {
          ...query,
          extras: { ...query.extras, time_grain_sqla: saved },
        };
      }
    }
  }
  return query;
}

/** Leave stale keys on the main request for the server to reject. */
export function projectDimensionGrains(queries: QueryObject[], mixed = false) {
  const grains = queries[0]?.extras?.dimension_grains;
  if (!grains || queries.length < 2) return queries;
  const fields = queries.map(
    query =>
      new Set(
        (query.columns ?? []).map(column =>
          typeof column === 'string' ? column : column.sqlExpression,
        ),
      ),
  );
  const primary = mixed ? fields : fields.slice(0, 1);
  if (Object.keys(grains).some(key => !primary.some(names => names.has(key)))) {
    return queries;
  }
  return queries.map((query, index) => {
    const extras = { ...query.extras };
    const entries = Object.entries(grains).filter(([name]) =>
      fields[index].has(name),
    );
    if (entries.length) extras.dimension_grains = Object.fromEntries(entries);
    else delete extras.dimension_grains;
    return { ...query, extras };
  });
}

export type BuildFinalQueryObjects = (
  baseQueryObject: QueryObject,
) => QueryObject[];

export default function buildQueryContext(
  formData: QueryFormData,
  options?:
    | {
        buildQuery?: BuildFinalQueryObjects;
        queryFields?: QueryFieldAliases;
        ownState?: JsonObject;
        hooks?: { setDataMask: SetDataMaskHook };
      }
    | BuildFinalQueryObjects,
): QueryContext {
  const { queryFields, buildQuery = WRAP_IN_ARRAY } =
    typeof options === 'function'
      ? { buildQuery: options, queryFields: {} }
      : options || {};
  let queries = buildQuery(buildQueryObject(formData, queryFields));
  // --- query mutator begin ---
  // todo(Yongjie): move the query mutator into buildQueryObject instead of buildQueryContext
  queries.forEach(query => {
    if (Array.isArray(query.post_processing)) {
      // eslint-disable-next-line no-param-reassign
      query.post_processing = query.post_processing.filter(Boolean);
    }
  });
  if (isXAxisSet(formData)) {
    queries = queries.map(query => normalizeTimeColumn(formData, query));
  }
  const datasource = new DatasourceKey(formData.datasource).toObject();
  if (datasource.type === DatasourceType.SemanticView) {
    queries = projectDimensionGrains(queries);
    queries = queries.map(original => {
      const query = keepSavedAxisGrain(formData, original);
      const hasInferredSeriesColumns =
        query.is_timeseries && query.metrics?.length && query.columns?.length;
      return (query.series_limit ?? 0) > 0 &&
        !query.series_columns?.length &&
        !hasInferredSeriesColumns
        ? { ...query, series_limit: 0 }
        : query;
    });
  }
  // --- query mutator end ---
  return {
    datasource,
    force: formData.force || false,
    // Idempotency token for a forced refresh; only present when the caller sets
    // it (see requestChartDataResolved). Omitted otherwise so the payload is
    // unchanged for non-forced requests.
    ...(formData.force_nonce ? { force_nonce: formData.force_nonce } : {}),
    queries,
    form_data: formData,
    result_format: formData.result_format || 'json',
    result_type: formData.result_type || 'full',
  };
}
