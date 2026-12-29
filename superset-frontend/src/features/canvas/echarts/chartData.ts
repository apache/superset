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
import { SupersetClient, type Currency } from '@superset-ui/core';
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
 * The source a filter widget's props name, with only the id it queries and,
 * for a semantic view, the version its members were selected under.
 */
export function filterSourceOf(
  props: Record<string, unknown> | undefined,
): DataSource {
  const datasetId = Number(props?.datasetId);
  if (datasetId > 0) return { datasetId };
  const semanticViewId = Number(props?.semanticViewId);
  const version = props?.semanticSelectionVersion;
  return {
    semanticViewId,
    ...(typeof version === 'string'
      ? { semanticSelectionVersion: version }
      : {}),
  };
}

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

/** Mirrors `TimeGrainName` in `superset/widgets/controls.py`. */
export type TimeGrain = 'PT1H' | 'P1D' | 'P1W' | 'P1M' | 'P3M' | 'P1Y';

/** A widget's `dataBinding` prop: the query the server runs for it. */
export interface DataBinding extends DataSource {
  metrics: unknown[];
  dimensions?: string[];
  /** Groups the first dimension by this period; see `TimeGrain`. */
  timeGrain?: TimeGrain;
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
  /** For a semantic view: the version `column` was picked under. */
  semanticSelectionVersion?: string;
  column: string;
  /**
   * A temporal column's are epoch milliseconds, which the server reads as
   * instants on that column.
   */
  values: string[];
  /** Keep the rows whose value is not one of `values`. */
  exclude?: boolean;
}

/**
 * The value a `filter.time_range` widget publishes to the widgets in its
 * scope, on its dataset (`datasetId`) or semantic view (`semanticViewId`).
 * Without a source and column it is a global range: saved charts take it as
 * their `time_range`, on each chart's own time column, and widgets querying
 * a binding ignore it.
 */
export interface TimeRangeFilterValue {
  datasetId?: number;
  semanticViewId?: number;
  /** For a semantic view: the version `column` was picked under. */
  semanticSelectionVersion?: string;
  column?: string;
  /** A time range as Explore spells it, e.g. `Last month`. */
  timeRange: string;
}

/** The global time range reaching a widget, if any; the last one wins. */
export function globalTimeRange(
  filters: { value: unknown }[],
): string | undefined {
  let found: string | undefined;
  filters.forEach(({ value }) => {
    if (!value || typeof value !== 'object') return;
    const { column, timeRange } = value as Partial<TimeRangeFilterValue>;
    if (!column && typeof timeRange === 'string' && timeRange) {
      found = timeRange;
    }
  });
  return found;
}

/** A filter value sent with a widget's data request: always on a column. */
export type RuntimeFilterValue =
  | SelectFilterValue
  | (TimeRangeFilterValue & FilterSource & { column: string });

type FilterSource =
  | { datasetId: number }
  | { semanticViewId: number; semanticSelectionVersion?: string };

// A filter needs exactly one source and a column: sent without them, the
// server refuses the whole request and every widget in its scope fails.
const columnFilterSource = (
  value: unknown,
): (FilterSource & { column: string }) | null => {
  if (typeof value !== 'object' || value === null) return null;
  const { datasetId, semanticViewId, semanticSelectionVersion, column } =
    value as SelectFilterValue;
  if (typeof column !== 'string' || column === '') return null;
  if (isId(datasetId) === isId(semanticViewId)) return null;
  if (isId(datasetId)) return { datasetId, column };
  return {
    semanticViewId: semanticViewId as number,
    // The server holds a filter to its view's current version, so a column
    // picked under an older one can't name a different member.
    ...(typeof semanticSelectionVersion === 'string'
      ? { semanticSelectionVersion }
      : {}),
    column,
  };
};

const toRuntimeFilter = (value: unknown): RuntimeFilterValue | null => {
  const source = columnFilterSource(value);
  if (!source) return null;
  const { values, exclude } = value as Partial<SelectFilterValue>;
  if (Array.isArray(values)) {
    if (!values.length) return null;
    return exclude
      ? { ...source, values, exclude: true }
      : { ...source, values };
  }
  const { timeRange } = value as Partial<TimeRangeFilterValue>;
  return typeof timeRange === 'string' && timeRange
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

/** Saved display hints for a selected datasource field; never inferred from rows. */
export interface FieldMetadata {
  role: 'metric' | 'dimension';
  verbose_name?: string;
  d3format?: string;
  currency?: Omit<Currency, 'symbolPosition'> &
    Partial<Pick<Currency, 'symbolPosition'>>;
}

/** Client-side presentation hints, separate from canonical row values. */
export type MonthlyFormats = Record<string, '%b %Y'>;

export interface PlacementData {
  /** Temporal values arrive as epoch ms and are turned into date strings. */
  rows: DataRow[];
  /** Each column's type, by name. */
  coltypes?: Record<string, GenericDataType>;
  /** Optional for older servers; absence means no saved display hints. */
  fields?: Record<string, FieldMetadata>;
  /** Derived from the binding and result types, not inferred from date-like strings. */
  monthlyFormats?: MonthlyFormats;
  /** The query that ran; only for users who can view queries. */
  query?: string;
  language?: string;
}

/** How a period's first instant ends as an ISO string, by grain. */
const PERIOD_START: Record<TimeGrain, RegExp> = {
  PT1H: /T\d\d:00:00\.000Z$/,
  P1D: /T00:00:00\.000Z$/,
  P1W: /T00:00:00\.000Z$/,
  P1M: /-01T00:00:00\.000Z$/,
  P3M: /-(01|04|07|10)-01T00:00:00\.000Z$/,
  P1Y: /-01-01T00:00:00\.000Z$/,
};

/**
 * An epoch-ms timestamp as the UTC date it stands for: `2024-01-31`, with the
 * time only when it has one. With a grain, as that period reads: `2024-01`
 * for a month, `2024 Q1` for a quarter, `2024` for a year. Each still sorts
 * as text in time order, so a category axis keeps its order.
 */
export const formatTemporal = (value: unknown, grain?: TimeGrain): unknown => {
  if (typeof value !== 'number' || !Number.isFinite(value)) return value;
  const iso = new Date(value).toISOString();
  // A dataset timezone or Hours offset moves a bucket off its period's start;
  // naming it by the grain would name the previous period.
  switch (grain && PERIOD_START[grain].test(iso) ? grain : undefined) {
    case 'P1Y':
      return iso.slice(0, 4);
    case 'P3M':
      return `${iso.slice(0, 4)} Q${Math.floor((Number(iso.slice(5, 7)) - 1) / 3) + 1}`;
    case 'P1M':
      return iso.slice(0, 7);
    case 'P1W':
    case 'P1D':
      return iso.slice(0, 10);
    case 'PT1H':
      return `${iso.slice(0, 10)} ${iso.slice(11, 16)}`;
    default:
      return iso.endsWith('T00:00:00.000Z')
        ? iso.slice(0, 10)
        : iso.slice(0, 19).replace('T', ' ');
  }
};

/**
 * `rows` with every temporal column's values as dates rather than numbers,
 * the `grained` column's as its grain reads.
 */
export function withTemporalValues(
  rows: DataRow[],
  coltypes: Record<string, GenericDataType> = {},
  grained?: { column: string; grain: TimeGrain },
): DataRow[] {
  const temporal = Object.keys(coltypes).filter(
    name => coltypes[name] === GenericDataType.Temporal,
  );
  if (temporal.length === 0) return rows;
  return rows.map(row => {
    const next = { ...row };
    temporal.forEach(name => {
      if (name in next) {
        next[name] = formatTemporal(
          next[name],
          grained?.column === name ? grained.grain : undefined,
        );
      }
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
  grained,
  raw = false,
}: {
  canvasId: number;
  placementId: string;
  draftToken?: string;
  /** Read the placement as this version saved it. */
  versionUuid?: string;
  filters: RuntimeFilterValue[];
  /** The binding's grained column, to label its periods. */
  grained?: { column: string; grain: TimeGrain };
  /** Keep temporal values as the epoch milliseconds they arrive as. */
  raw?: boolean;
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
    rows: raw
      ? (dataset?.inline_data ?? [])
      : withTemporalValues(dataset?.inline_data ?? [], coltypes, grained),
    coltypes,
    fields: dataset?.fields,
    monthlyFormats:
      grained?.grain === 'P1M' &&
      coltypes[grained.column] === GenericDataType.Temporal
        ? { [grained.column]: '%b %Y' }
        : undefined,
    query: dataset?.query,
    language: dataset?.language,
  };
}
