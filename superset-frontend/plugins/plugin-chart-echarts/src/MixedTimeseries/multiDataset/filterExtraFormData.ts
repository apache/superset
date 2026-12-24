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
  AdhocFilter,
  ensureIsArray,
  ExtraFormData,
  isSimpleAdhocFilter,
  QueryFormData,
  QueryObjectFilterClause,
} from '@superset-ui/core';
import { Dataset } from '@superset-ui/chart-controls';

function datasetColumnNames(dataset: Pick<Dataset, 'columns'>): Set<string> {
  return new Set(
    ensureIsArray(dataset.columns)
      .map(column => column.column_name)
      .filter(
        (name): name is string => typeof name === 'string' && name.length > 0,
      ),
  );
}

function physicalColumnName(column: unknown): string | undefined {
  return typeof column === 'string' && column.length > 0 ? column : undefined;
}

function keepFilterClause(
  filter: QueryObjectFilterClause,
  columns: Set<string>,
): boolean {
  const name = physicalColumnName(filter.col);
  return Boolean(name && columns.has(name));
}

function keepAdhocFilter(filter: AdhocFilter, columns: Set<string>): boolean {
  return isSimpleAdhocFilter(filter) && columns.has(filter.subject);
}

function dropUnknownColumn(
  value: unknown,
  columns: Set<string>,
): string | undefined {
  return typeof value === 'string' && columns.has(value) ? value : undefined;
}

/**
 * Returns Query B form data whose dashboard extra filters only mention columns
 * that exist on Dataset B. Native filters and cross-filters are authored
 * against Dataset A; sending those columns to Dataset B fails the request and
 * takes the whole chart down when B does not have them.
 */
export function filterExtraFormDataForDatasetB(
  formData: QueryFormData,
  datasetB: Pick<Dataset, 'columns'>,
): QueryFormData {
  const extra = (formData as Record<string, unknown>).extra_form_data;
  if (!extra || typeof extra !== 'object') {
    return formData;
  }

  const columns = datasetColumnNames(datasetB);
  const source = extra as ExtraFormData;
  const filtered: ExtraFormData = { ...source };

  if (Array.isArray(source.filters)) {
    filtered.filters = source.filters.filter(filter =>
      keepFilterClause(filter, columns),
    );
  }
  if (Array.isArray(source.adhoc_filters)) {
    filtered.adhoc_filters = source.adhoc_filters.filter(filter =>
      keepAdhocFilter(filter, columns),
    );
  }

  const granularity = dropUnknownColumn(source.granularity_sqla, columns);
  if (source.granularity_sqla !== undefined) {
    if (granularity) {
      filtered.granularity_sqla = granularity;
    } else {
      delete filtered.granularity_sqla;
    }
  }
  const granularityAlt = dropUnknownColumn(
    (source as Record<string, unknown>).granularity,
    columns,
  );
  if ((source as Record<string, unknown>).granularity !== undefined) {
    if (granularityAlt) {
      (filtered as Record<string, unknown>).granularity = granularityAlt;
    } else {
      delete (filtered as Record<string, unknown>).granularity;
    }
  }
  const timeColumn = dropUnknownColumn(source.time_column, columns);
  if (source.time_column !== undefined) {
    if (timeColumn) {
      filtered.time_column = timeColumn;
    } else {
      delete filtered.time_column;
    }
  }

  return {
    ...formData,
    extra_form_data: filtered,
  };
}
