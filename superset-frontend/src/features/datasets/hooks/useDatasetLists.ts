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
import { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import { t } from '@apache-superset/core/translation';
import { SupersetClient } from '@superset-ui/core';
import { logging } from '@apache-superset/core/utils';
import rison from 'rison';
import { addDangerToast } from 'src/components/MessageToasts/actions';
import { DatasetObject } from 'src/features/datasets/AddDataset/types';
import type { DatabaseObject } from 'src/components';

type DatasetListDatabase = Partial<
  Pick<DatabaseObject, 'id' | 'database_name' | 'supports_schemas'>
>;

/**
 * Retrieves all pages of dataset results
 */
const useDatasetsList = (
  db: DatasetListDatabase | undefined,
  schema: string | null | undefined,
  refreshKey = 0,
  catalog?: string | null,
  fetchAllSchemas = false,
) => {
  const [datasets, setDatasets] = useState<DatasetObject[]>([]);
  const requestVersion = useRef(0);
  const supportsSchemas = db?.supports_schemas !== false;
  const encodedSchema = schema != null ? encodeURIComponent(schema) : null;

  const getDatasetsList = useCallback(
    async (filters: object[], version: number) => {
      let results: DatasetObject[] = [];
      let page = 0;
      let count;

      // If count is undefined or less than results, we need to
      // asynchronously retrieve a page of dataset results
      while (count === undefined || results.length < count) {
        const queryParams = rison.encode_uri({ filters, page, page_size: 100 });
        try {
          // eslint-disable-next-line no-await-in-loop
          const response = await SupersetClient.get({
            endpoint: `/api/v1/dataset/?q=${queryParams}`,
          });

          // Reassign local count to response's count
          ({ count } = response.json);

          const {
            json: { result },
          } = response;

          results = [...results, ...result];

          page += 1;
        } catch (error) {
          addDangerToast(t('There was an error fetching dataset'));
          logging.error(t('There was an error fetching dataset'), error);
          break;
        }
      }

      if (version === requestVersion.current) setDatasets(results);
    },
    [],
  );

  useEffect(() => {
    const filters = [
      { col: 'database', opr: 'rel_o_m', value: db?.id },
      ...(supportsSchemas && !fetchAllSchemas
        ? [{ col: 'schema', opr: 'eq', value: encodedSchema }]
        : []),
      ...(catalog !== undefined
        ? [{ col: 'catalog', opr: 'eq', value: catalog }]
        : []),
      { col: 'sql', opr: 'dataset_is_null_or_empty', value: true },
    ];

    requestVersion.current += 1;
    const version = requestVersion.current;
    setDatasets([]);
    if (
      db?.id !== undefined &&
      (fetchAllSchemas || schema != null || !supportsSchemas)
    ) {
      getDatasetsList(filters, version);
    }
  }, [
    db?.id,
    schema,
    encodedSchema,
    supportsSchemas,
    fetchAllSchemas,
    getDatasetsList,
    refreshKey,
    catalog,
  ]);

  const datasetNames = useMemo(
    () => datasets?.map(dataset => dataset.table_name),
    [datasets],
  );

  return { datasets, datasetNames };
};

export default useDatasetsList;
