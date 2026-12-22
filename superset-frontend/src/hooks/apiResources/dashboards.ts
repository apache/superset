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
import { parseDashboardMetadata } from 'src/dashboard/util/dashboardMetadata';
import { Dashboard, Datasource, EmbeddedDashboard } from 'src/dashboard/types';
import { Chart } from 'src/types/Chart';
import { Currency } from '@superset-ui/core';
import { useApiV1Resource, useTransformedResource } from './apiResources';

export const DASHBOARD_GET_COLUMNS = [
  'id',
  'slug',
  'url',
  'dashboard_title',
  'description',
  'localized_title',
  'localized_native_filter_names',
  'published',
  'css',
  'theme',
  'json_metadata',
  'position_json',
  'certified_by',
  'certification_details',
  'changed_by_name',
  'changed_by',
  'changed_on',
  'created_by',
  'charts',
  'editors',
  'viewers',
  'tags',
  'changed_on_delta_humanized',
  'created_on_delta_humanized',
  'is_managed_externally',
  'uuid',
];

export const useDashboard = (idOrSlug: string | number) => {
  const q = rison.encode({ columns: DASHBOARD_GET_COLUMNS });
  return useTransformedResource(
    useApiV1Resource<Dashboard>(`/api/v1/dashboard/${idOrSlug}?q=${q}`),
    dashboard => ({
      ...dashboard,
      // TODO: load these at the API level
      metadata:
        (dashboard.json_metadata &&
          parseDashboardMetadata(dashboard.json_metadata)) ||
        {},
      position_data:
        dashboard.position_json && JSON.parse(dashboard.position_json),
      editors: dashboard.editors || [],
      viewers: dashboard.viewers || [],
    }),
  );
};

// gets the chart definitions for a dashboard
export const useDashboardCharts = (idOrSlug: string | number) =>
  useApiV1Resource<Chart[]>(`/api/v1/dashboard/${idOrSlug}/charts`);

// A stable transform keeps dashboard dataset metadata stable across unrelated
// renders, so consumers do not rebuild chart form data while a query is active.
const addCurrencyFormats = (datasets: Datasource[]) =>
  datasets.map(dataset => ({
    ...dataset,
    currencyFormats: Object.fromEntries(
      (dataset.metrics ?? [])
        .filter(metric => !!metric.currency)
        .map((metric): [string, Currency] => [
          metric.metric_name,
          metric.currency!,
        ]),
    ),
  }));

// gets the datasets for a dashboard
// important: this endpoint only returns the fields in the dataset
// that are necessary for rendering the given dashboard
export const useDashboardDatasets = (idOrSlug: string | number) =>
  useTransformedResource(
    useApiV1Resource<Datasource[]>(`/api/v1/dashboard/${idOrSlug}/datasets`),
    addCurrencyFormats,
  );

export const useEmbeddedDashboard = (idOrSlug: string | number) =>
  useApiV1Resource<EmbeddedDashboard>(`/api/v1/dashboard/${idOrSlug}/embedded`);
