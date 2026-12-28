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
  BinaryQueryObjectFilterClause,
  DataRecordValue,
  getColumnLabel,
  isAdhocColumn,
  isPhysicalColumn,
  QueryFormColumn,
  QueryObjectFilterClause,
  TimeGranularity,
} from '@superset-ui/core';
import { GenericDataType } from '@apache-superset/core/common';
import {
  dimensionFilter,
  formatCrossFilterDimensionValue,
  toJsonSafeFilterValue,
  toKeyPart,
} from '../utils/crossFilter';
import {
  formatNaiveDateTime,
  getTemporalXAxisDrillByFilter,
  parseTemporalValue,
} from '../utils/xAxisDrillByFilter';

export type WaterfallCategory = {
  /** The trailing total of a chart without a breakdown. Not a data category. */
  isGrandTotal: boolean;
  /** Filter the X axis only. Period totals and charts without a breakdown. */
  xOnly: boolean;
  xColumn: QueryFormColumn;
  xValue: DataRecordValue;
  breakdownColumn?: QueryFormColumn;
  breakdownValue?: DataRecordValue;
};

export function getWaterfallCrossFilterKey(
  category: WaterfallCategory,
): string | null {
  if (category.isGrandTotal) {
    return null;
  }
  const xPart = toKeyPart(category.xValue);
  if (category.xOnly || !category.breakdownColumn) {
    return JSON.stringify([xPart]);
  }
  return JSON.stringify([xPart, toKeyPart(category.breakdownValue ?? null)]);
}

export function isWaterfallBarDimmed(
  category: WaterfallCategory,
  selectedKeys: string[],
): boolean {
  if (selectedKeys.length === 0) {
    return false;
  }
  if (category.isGrandTotal) {
    return true;
  }
  const exactKey = getWaterfallCrossFilterKey(category);
  if (exactKey && selectedKeys.includes(exactKey)) {
    return false;
  }
  // An X-only selection (a period total) keeps every bar of that X value.
  const xOnlyKey = JSON.stringify([toKeyPart(category.xValue)]);
  return !selectedKeys.includes(xOnlyKey);
}

type FilterContext = {
  coltypeMapping?: Record<string, number>;
  timeFormat?: string;
  timeGrain?: TimeGranularity;
};

type CategoryDimension = {
  col: QueryFormColumn;
  value: DataRecordValue;
  /** The X axis is the column a time grain buckets. Breakdowns stay exact. */
  bucket: boolean;
};

function isTemporalColumn(
  col: QueryFormColumn,
  coltypeMapping?: Record<string, number>,
): boolean {
  return coltypeMapping?.[getColumnLabel(col)] === GenericDataType.Temporal;
}

/**
 * Puts the grain on an adhoc column. The backend truncates that expression
 * from the column itself and ignores `grain` once the SQL is compiled.
 * `TEMPORAL_RANGE` is not an option: it requires a dataset column.
 */
function adhocBucketColumn(
  col: QueryFormColumn,
  timeGrain: TimeGranularity,
): QueryFormColumn {
  if (!isAdhocColumn(col)) {
    return col;
  }
  return {
    ...col,
    columnType: 'BASE_AXIS',
    timeGrain: col.timeGrain || timeGrain,
  };
}

/**
 * Range covering the clicked bucket. Absent when the column is not temporal,
 * no grain is set, the grain has no frontend bucket bounds, or the column is
 * an adhoc expression.
 */
function temporalBucketFilter(
  col: QueryFormColumn,
  value: DataRecordValue,
  formattedVal: string,
  { coltypeMapping, timeGrain }: FilterContext,
): BinaryQueryObjectFilterClause | undefined {
  if (
    !timeGrain ||
    !isPhysicalColumn(col) ||
    !isTemporalColumn(col, coltypeMapping)
  ) {
    return undefined;
  }
  const filter = getTemporalXAxisDrillByFilter(
    col,
    value,
    timeGrain,
    formattedVal,
  );
  return filter?.op === 'TEMPORAL_RANGE' ? filter : undefined;
}

/**
 * Chart data sends a temporal value as epoch milliseconds. A dataset column
 * turns that into a timestamp literal; an adhoc expression has no native type,
 * so the comparison has to carry a naive datetime instead.
 */
function adhocTemporalValue(
  col: QueryFormColumn,
  value: DataRecordValue,
  coltypeMapping?: Record<string, number>,
): DataRecordValue {
  if (
    value == null ||
    isPhysicalColumn(col) ||
    !isTemporalColumn(col, coltypeMapping)
  ) {
    return value;
  }
  const date = parseTemporalValue(value);
  return date ? formatNaiveDateTime(date) : value;
}

/**
 * `formattedVal` is the drill-menu label. Chart data rejects it: the filter
 * schema only accepts col, op, val, grain and isExtra.
 */
function filterForChartData(
  filter: QueryObjectFilterClause,
): QueryObjectFilterClause {
  if (!('formattedVal' in filter)) {
    return filter;
  }
  const clause = { ...filter };
  delete clause.formattedVal;
  return clause;
}

function drillFilter(
  col: QueryFormColumn,
  value: DataRecordValue,
  formattedVal: string,
  grain?: TimeGranularity,
): QueryObjectFilterClause {
  if (value == null) {
    return { col, op: 'IS NULL', formattedVal };
  }
  return {
    col,
    op: '==',
    val: toJsonSafeFilterValue(value),
    formattedVal,
    // Equality is applied to the truncated column, so a bucket start matches
    // every row in the bucket. TEMPORAL_RANGE would be replaced by the query
    // time range.
    ...(grain ? { grain } : {}),
  };
}

function categoryDimensions(category: WaterfallCategory): CategoryDimension[] {
  const dimensions: CategoryDimension[] = [
    { col: category.xColumn, value: category.xValue, bucket: true },
  ];
  if (!category.xOnly && category.breakdownColumn) {
    dimensions.push({
      col: category.breakdownColumn,
      value: category.breakdownValue ?? null,
      bucket: false,
    });
  }
  return dimensions;
}

function categoryLabel(
  category: WaterfallCategory,
  coltypeMapping?: Record<string, number>,
  timeFormat?: string,
): string {
  return categoryDimensions(category)
    .map(({ col, value }) =>
      formatCrossFilterDimensionValue(col, value, {
        coltypeMapping,
        timeFormat,
      }),
    )
    .join(', ');
}

function crossFilterClause(
  dimension: CategoryDimension,
  context: FilterContext,
): QueryObjectFilterClause {
  const formattedVal = formatCrossFilterDimensionValue(
    dimension.col,
    dimension.value,
    context,
  );
  if (dimension.bucket) {
    const range = temporalBucketFilter(
      dimension.col,
      dimension.value,
      formattedVal,
      context,
    );
    if (range) {
      return filterForChartData(range);
    }
    // Without frontend bucket bounds (e.g. a 6 hour grain), grained equality
    // still matches the whole bucket. A bare IN would match its start only.
    if (
      dimension.value != null &&
      context.timeGrain &&
      isTemporalColumn(dimension.col, context.coltypeMapping)
    ) {
      return filterForChartData(
        drillFilter(
          adhocBucketColumn(dimension.col, context.timeGrain),
          adhocTemporalValue(
            dimension.col,
            dimension.value,
            context.coltypeMapping,
          ),
          formattedVal,
          context.timeGrain,
        ),
      );
    }
  }
  return dimensionFilter(
    dimension.col,
    adhocTemporalValue(dimension.col, dimension.value, context.coltypeMapping),
  );
}

function detailClause(
  dimension: CategoryDimension,
  context: FilterContext,
): QueryObjectFilterClause {
  const formattedVal = formatCrossFilterDimensionValue(
    dimension.col,
    dimension.value,
    context,
  );
  const grain =
    dimension.bucket &&
    dimension.value != null &&
    context.timeGrain &&
    isTemporalColumn(dimension.col, context.coltypeMapping)
      ? context.timeGrain
      : undefined;
  const col =
    grain && !isPhysicalColumn(dimension.col)
      ? adhocBucketColumn(dimension.col, grain)
      : dimension.col;
  return drillFilter(
    col,
    adhocTemporalValue(dimension.col, dimension.value, context.coltypeMapping),
    formattedVal,
    grain,
  );
}

export function getWaterfallCrossFilterDataMask({
  category,
  selectedKeys,
  coltypeMapping,
  timeFormat,
  timeGrain,
}: {
  category: WaterfallCategory;
  selectedKeys: string[];
  coltypeMapping?: Record<string, number>;
  timeFormat?: string;
  timeGrain?: TimeGranularity;
}) {
  const key = getWaterfallCrossFilterKey(category);
  const isCurrentValueSelected = Boolean(key && selectedKeys.includes(key));
  const active = Boolean(key) && !isCurrentValueSelected;
  const context: FilterContext = { coltypeMapping, timeFormat, timeGrain };
  const label = active
    ? categoryLabel(category, coltypeMapping, timeFormat)
    : null;
  const filters: QueryObjectFilterClause[] = active
    ? categoryDimensions(category).map(dimension =>
        crossFilterClause(dimension, context),
      )
    : [];
  const temporalRange = filters.find(
    (filter): filter is BinaryQueryObjectFilterClause =>
      filter.op === 'TEMPORAL_RANGE',
  );

  return {
    dataMask: {
      extraFormData: {
        filters,
        // The backend copies the query time range onto every TEMPORAL_RANGE
        // filter, so the clicked bucket has to be that time range too.
        ...(temporalRange ? { time_range: String(temporalRange.val) } : {}),
      },
      filterState: {
        label,
        value: label,
        selectedValues: active && key ? [key] : null,
      },
    },
    isCurrentValueSelected,
  };
}

export function getWaterfallDrillFilters({
  category,
  coltypeMapping,
  timeFormat,
  timeGrain,
}: {
  category: WaterfallCategory;
  coltypeMapping?: Record<string, number>;
  timeFormat?: string;
  timeGrain?: TimeGranularity;
}): QueryObjectFilterClause[] {
  if (category.isGrandTotal) {
    return [];
  }
  const context: FilterContext = { coltypeMapping, timeFormat, timeGrain };
  // Drill by uses this same X clause. A TEMPORAL_RANGE in that modal is
  // rewritten to the chart's saved time range, so grained equality is what
  // keeps the clicked bucket.
  return categoryDimensions(category).map(dimension =>
    detailClause(dimension, context),
  );
}
