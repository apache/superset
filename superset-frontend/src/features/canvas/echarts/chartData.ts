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

import { GenericDataType } from '@apache-superset/core/common';
import { SupersetClient } from '@superset-ui/core';
import { DRAFT_TOKEN_HEADER, VERSION_HEADER } from '../useCanvasDefinition';
import type { DataRow } from './resolveBindings';

/** Mirrors `ColumnOperator` in `superset/widgets/controls.py`. */
export type ColumnFilterOperator =
  | '='
  | '!='
  | '>'
  | '>='
  | '<'
  | '<='
  | 'LIKE'
  | 'NOT LIKE'
  | 'ILIKE'
  | 'NOT ILIKE'
  | 'IN'
  | 'NOT IN'
  | 'IS NULL'
  | 'IS NOT NULL'
  | 'IS TRUE'
  | 'IS FALSE'
  | 'TEMPORAL_RANGE';

type FilterScalar = string | number | boolean;

/** A fixed filter of a binding: on one column, or a free SQL predicate. */
export type BindingFilter =
  | {
      column: string;
      op: ColumnFilterOperator;
      value?: FilterScalar | FilterScalar[];
    }
  | { sql: string; clause?: 'WHERE' | 'HAVING' };

/**
 * What a binding or filter queries: a dataset, or a semantic view. Exactly
 * one of the two ids is set.
 */
export interface DataSource {
  datasetId?: number;
  semanticViewId?: number;
  /** For a semantic view: the version its members were selected under. */
  semanticSelectionVersion?: string;
}

const isId = (value: unknown): value is number =>
  typeof value === 'number' && Number.isInteger(value) && value > 0;

/**
 * The source as Superset names datasources, e.g. `13__table` or
 * `4__semantic_view`; undefined when none is set.
 */
export function datasourceOf(
  source: DataSource | undefined,
): string | undefined {
  const { datasetId, semanticViewId } = source ?? {};
  if (isId(datasetId)) return `${datasetId}__table`;
  if (isId(semanticViewId)) return `${semanticViewId}__semantic_view`;
  return undefined;
}

/** A widget's `dataBinding` prop: the query the server runs for it. */
export interface DataBinding extends DataSource {
  metrics: unknown[];
  dimensions?: string[];
  filters?: BindingFilter[];
  rowLimit?: number;
  orderBy?: { field: string; descending?: boolean }[];
}

/**
 * The value a `filter.select` widget publishes to the widgets in its scope,
 * on its dataset (`datasetId`) or semantic view (`semanticViewId`).
 */
export interface SelectFilterValue {
  datasetId?: number;
  semanticViewId?: number;
  column: string;
  values: string[];
}

/** The value a `filter.time_range` widget publishes to the widgets in its scope. */
export interface TimeRangeFilterValue {
  datasetId: number;
  column: string;
  /** A time range as Explore spells it, e.g. `Last month`. */
  timeRange: string;
}

/** A filter value sent with a widget's data request. */
export type RuntimeFilterValue = SelectFilterValue | TimeRangeFilterValue;

type FilterSource = { datasetId: number } | { semanticViewId: number };

// A filter needs exactly one source and a column: sent without them, the
// server refuses the whole request and every widget in its scope fails.
const columnFilterSource = (
  value: unknown,
): (FilterSource & { column: string }) | null => {
  if (typeof value !== 'object' || value === null) return null;
  const { datasetId, semanticViewId, column } = value as SelectFilterValue;
  if (typeof column !== 'string' || column === '') return null;
  if (isId(datasetId) === isId(semanticViewId)) return null;
  return isId(datasetId)
    ? { datasetId, column }
    : { semanticViewId: semanticViewId as number, column };
};

const toRuntimeFilter = (value: unknown): RuntimeFilterValue | null => {
  const source = columnFilterSource(value);
  if (!source) return null;
  const { values } = value as Partial<SelectFilterValue>;
  if (Array.isArray(values)) {
    return values.length ? { ...source, values } : null;
  }
  const { timeRange } = value as Partial<TimeRangeFilterValue>;
  // Time range filters are on datasets only.
  return 'datasetId' in source && typeof timeRange === 'string' && timeRange
    ? { ...source, timeRange }
    : null;
};

/**
 * The filter values reaching a widget, sent with its data request. The
 * server applies those on the binding's own source.
 */
export function runtimeFilters(
  filters: { value: unknown }[],
): RuntimeFilterValue[] {
  return filters
    .map(filter => toRuntimeFilter(filter.value))
    .filter((value): value is RuntimeFilterValue => value !== null);
}

export interface PlacementData {
  /** Temporal values arrive as epoch ms and are turned into date strings. */
  rows: DataRow[];
  /** Each column's type, by name. */
  coltypes?: Record<string, GenericDataType>;
  /** The query that ran; only for users who can view queries. */
  query?: string;
  language?: string;
}

/**
 * An epoch-ms timestamp as the UTC date it stands for: `2024-01-31`, with the
 * time only when it has one.
 */
export const formatTemporal = (value: unknown): unknown => {
  if (typeof value !== 'number' || !Number.isFinite(value)) return value;
  const iso = new Date(value).toISOString();
  return iso.endsWith('T00:00:00.000Z')
    ? iso.slice(0, 10)
    : iso.slice(0, 19).replace('T', ' ');
};

/** `rows` with every temporal column's values as dates rather than numbers. */
export function withTemporalValues(
  rows: DataRow[],
  coltypes: Record<string, GenericDataType> = {},
): DataRow[] {
  const temporal = Object.keys(coltypes).filter(
    name => coltypes[name] === GenericDataType.Temporal,
  );
  if (temporal.length === 0) return rows;
  return rows.map(row => {
    const next = { ...row };
    temporal.forEach(name => {
      if (name in next) next[name] = formatTemporal(next[name]);
    });
    return next;
  });
}

/**
 * A placement's data. The server builds the query from the placement's
 * stored binding, so the page, MCP tools and reports run the same query.
 */
export async function fetchPlacementData({
  canvasId,
  placementId,
  draftToken,
  versionUuid,
  filters,
}: {
  canvasId: number;
  placementId: string;
  draftToken?: string;
  /** Read the placement as this version saved it. */
  versionUuid?: string;
  filters: RuntimeFilterValue[];
}): Promise<PlacementData> {
  const headers = {
    ...(draftToken ? { [DRAFT_TOKEN_HEADER]: draftToken } : {}),
    ...(versionUuid ? { [VERSION_HEADER]: versionUuid } : {}),
  };
  const { json } = await SupersetClient.post({
    endpoint: `/api/v1/canvas/${canvasId}/placement/${encodeURIComponent(
      placementId,
    )}/data`,
    headers,
    jsonPayload: { runtime_filters: filters },
  });
  const dataset = json?.result?.datasets?.[0];
  const coltypes = dataset?.coltypes ?? {};
  return {
    rows: withTemporalValues(dataset?.inline_data ?? [], coltypes),
    coltypes,
    query: dataset?.query,
    language: dataset?.language,
  };
}
