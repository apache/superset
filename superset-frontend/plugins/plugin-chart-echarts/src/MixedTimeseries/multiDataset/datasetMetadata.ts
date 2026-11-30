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
import { SupersetClient } from '@superset-ui/core';
import { Dataset } from '@superset-ui/chart-controls';

/**
 * Dataset metadata, keyed by datasource uid ("<id>__<type>"). Shared by the
 * control panel and the run-time checks so a dataset is fetched once.
 */
export const datasetMetadataCache = new Map<string, Dataset>();
const datasetMetadataRequests = new Map<string, Promise<Dataset>>();

/**
 * Loads dataset metadata from the explore API, caching the result and sharing
 * one in-flight request per dataset.
 *
 * @throws Error when the response carries no dataset
 */
export function fetchDatasetMetadata(uid: string): Promise<Dataset> {
  const cached = datasetMetadataCache.get(uid);
  if (cached) return Promise.resolve(cached);
  const pending = datasetMetadataRequests.get(uid);
  if (pending) return pending;

  const [id, type = 'table'] = uid.split('__');
  const request = SupersetClient.get({
    endpoint: `/api/v1/explore/?datasource_id=${encodeURIComponent(
      id,
    )}&datasource_type=${encodeURIComponent(type)}`,
  })
    .then(({ json }) => {
      const dataset = json?.result?.dataset as Dataset | undefined;
      if (!dataset) {
        throw new Error(`No dataset metadata returned for ${uid}`);
      }
      datasetMetadataCache.set(uid, dataset);
      return dataset;
    })
    .finally(() => {
      datasetMetadataRequests.delete(uid);
    });
  datasetMetadataRequests.set(uid, request);
  return request;
}
