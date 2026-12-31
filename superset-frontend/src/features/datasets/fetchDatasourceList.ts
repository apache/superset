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
import rison from 'rison';
import {
  FeatureFlag,
  isFeatureEnabled,
  JsonResponse,
  SupersetClient,
} from '@superset-ui/core';
import { Dataset } from './DatasetSelectLabel';

/** Columns requested from the dataset-only endpoint. */
const DATASET_LIST_COLUMNS = [
  'id',
  'table_name',
  'datasource_type',
  'database.database_name',
  'schema',
];

export type DatasourceListPage = {
  result: Dataset[];
  count: number;
};

export type FetchDatasourceListOptions = {
  /** Transport to use; pass a cached variant to share responses. */
  get?: typeof SupersetClient.get;
  /** Request only ordinary datasets when semantic views are unsupported. */
  includeSemanticViews?: boolean;
};

/**
 * Fetches one page of datasources by name, ordered by name.
 *
 * When the SEMANTIC_LAYERS feature flag is enabled, the combined datasource
 * endpoint mixes datasets with semantic views (distinguished by `kind`).
 * Callers that cannot use semantic views request the dataset-only endpoint so
 * pagination counts only compatible rows. Every datasource picker loads through
 * this function so both endpoints stay behind one contract.
 */
export const fetchDatasourceList = (
  search: string,
  page: number,
  pageSize: number,
  {
    get = SupersetClient.get,
    includeSemanticViews = true,
  }: FetchDatasourceListOptions = {},
): Promise<DatasourceListPage> => {
  const useCombinedList =
    includeSemanticViews && isFeatureEnabled(FeatureFlag.SemanticLayers);
  const query = rison.encode_uri({
    ...(useCombinedList ? {} : { columns: DATASET_LIST_COLUMNS }),
    filters: [{ col: 'table_name', opr: 'ct', value: search }],
    page,
    page_size: pageSize,
    order_column: 'table_name',
    order_direction: 'asc',
  });
  const endpoint = useCombinedList
    ? `/api/v1/datasource/?q=${query}`
    : `/api/v1/dataset/?q=${query}`;
  return get({ endpoint }).then((response: JsonResponse) => ({
    result: response.json.result as Dataset[],
    count: response.json.count ?? 0,
  }));
};

/**
 * Fetches a single dataset by its ID.
 *
 * Dataset names are only unique per database, catalog and schema, so callers
 * that know the ID (for example right after creating a dataset) must resolve
 * it by ID rather than by name. Rejects when the dataset does not exist or is
 * not accessible (404).
 */
export const fetchDatasetById = (
  id: number | string,
  { get = SupersetClient.get }: { get?: typeof SupersetClient.get } = {},
): Promise<Dataset> => {
  const query = rison.encode({ columns: DATASET_LIST_COLUMNS });
  return get({
    endpoint: `/api/v1/dataset/${encodeURIComponent(String(id))}?q=${query}`,
  }).then((response: JsonResponse) => response.json.result as Dataset);
};
