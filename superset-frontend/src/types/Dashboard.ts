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
import User from './User';
import Subject from './Subject';

export interface Dashboard {
  id: number;
  slug?: string | null;
  url: string;
  dashboard_title: string;
  description?: string | null;
  // Title resolved for the viewer's locale (read-only). Mirrors
  // dashboard_title when translation is off or no translation exists.
  localized_title?: string | null;
  // Native filter names resolved for the viewer's locale, keyed by filter id
  // (read-only). Only filters whose name actually translates appear; the
  // canonical name in json_metadata is untouched. Null/absent when translation
  // is off or nothing translates.
  localized_native_filter_names?: Record<string, string> | null;
  thumbnail_url: string | null;
  published: boolean;
  css?: string | null;
  json_metadata?: string | null;
  position_json?: string | null;
  changed_by_name: string;
  changed_by: User;
  changed_on: string;
  charts: string[]; // just chart names, unfortunately...
  editors?: Subject[];
  // Subject ids resolved by a deployment's EXTRA_EDITORS_RESOLVER; the API
  // attaches them after the response schema is dumped, so they survive the
  // `columns` projection. Bare ids, not Subjects.
  extra_editors?: number[];
  viewers?: Subject[];
  is_managed_externally: boolean;
  theme?: {
    id: number;
    theme_name: string;
    json_data: string;
  } | null;
}
