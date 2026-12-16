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

/**
 * The Chart model as returned from the API
 */

import { QueryFormData } from '@superset-ui/core';
import { TagType } from 'src/components';
import Subject from './Subject';

export type ChartLinkedDashboard = {
  id: number;
  dashboard_title: string;
  archived?: boolean;
};

export interface Chart {
  id: number;
  url: string;
  viz_type: string;
  slice_name: string;
  // Name resolved for the viewer's locale (read-only). Mirrors slice_name
  // when translation is off or no translation exists.
  localized_name?: string | null;
  creator: string;
  changed_on: string;
  changed_on_delta_humanized?: string;
  changed_on_utc?: string;
  certified_by?: string;
  certification_details?: string;
  description: string | null;
  cache_timeout: number | null;
  thumbnail_url?: string;
  editors?: Subject[];
  // Bare subject ids from a deployment's EXTRA_EDITORS_RESOLVER.
  extra_editors?: number[];
  viewers?: Subject[];
  tags?: TagType[];
  last_saved_at?: string;
  last_saved_by?: {
    id: number;
    first_name: string;
    last_name: string;
  };
  // Dataset identity from `ChartGetResponseSchema`. Returned to any chart
  // viewer, so these describe a dataset the viewer may not be entitled to
  // see — `params`/`query_context` embed its columns, metric SQL and the
  // literal values its filters compare against.
  datasource_name_text?: string;
  datasource_url?: string;
  datasource_uuid?: string | null;
  params?: string;
  query_context?: string;
  form_data: {
    viz_type: string;
  };
  is_managed_externally: boolean;

  // TODO: Update API spec to describe `dashboards` key
  dashboards: ChartLinkedDashboard[];
}

export type Slice = {
  id?: number;
  slice_id: number;
  uuid?: string;
  slice_name: string;
  localized_name?: string | null;
  changed_on?: string;
  description: string | null;
  cache_timeout: number | null;
  certified_by?: string;
  certification_details?: string;
  form_data?: QueryFormData;
  query_context?: object;
  is_managed_externally: boolean;
  editors?: number[];
  extra_editors?: number[];
  viewers?: number[];
  datasource?: string;
  datasource_id?: number;
};

export default Chart;
