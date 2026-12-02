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
import { type JsonObject } from '@superset-ui/core';
import { type ReactNode } from 'react';

export interface SortColumn {
  id: string;
  desc?: boolean;
}

export interface SelectOption {
  label: ReactNode;
  value: any;
  // Plain-text representation of the option. Callers should set this when
  // `label` is a ReactNode so that the option can be serialized (e.g. into
  // URL filter state) without losing the human-readable name.
  title?: string;
  [key: string]: unknown;
}

export interface CardSortSelectOption {
  desc: boolean;
  id: any;
  label: string;
  value: any;
}

export interface ListViewFilter {
  Header: ReactNode;
  key: string;
  id: string;
  toolTipDescription?: string;
  urlDisplay?: string;
  operator?: ListViewFilterOperator;
  /**
   * How the filter is presented in the filter bar:
   * - `search`: the list's global search box, always visible ahead of the
   *   pills. Use at most one per list, with an all-text `operator` that the
   *   API resolves to a server-defined set of columns, and name those columns
   *   in `toolTipDescription`. Any further `search` filter renders like `text`.
   * - `text`: a free-text condition on a single field, rendered as a pill
   *   labelled with `Header` that opens a text input. Set `numeric` when the
   *   field is an integer column, so the input takes digits only.
   * - `select`, `datetime_range`, `numerical_range`: pills opening an option
   *   list, a date range picker or a min/max pair.
   */
  input?:
    | 'text'
    | 'textarea'
    | 'select'
    | 'checkbox'
    | 'search'
    | 'datetime_range'
    | 'numerical_range';
  unfilteredLabel?: string;
  selects?: SelectOption[];
  onFilterOpen?: () => void;
  onFilterUpdate?: (value?: any) => void;
  fetchSelects?: (
    filterValue: string,
    page: number,
    pageSize: number,
  ) => Promise<{ data: SelectOption[]; totalCount: number }>;
  optionFilterProps?: string[];
  paginate?: boolean;
  loading?: boolean;
  dateFilterValueType?: 'unix' | 'iso';
  min?: number;
  max?: number;
  popupStyle?: React.CSSProperties;
  autoComplete?: string;
  inputName?: string;
  placeholder?: string;
  numeric?: boolean;
}

export type ListViewFilters = ListViewFilter[];

export type ViewModeType = 'card' | 'table';

export type InnerFilterValue =
  | string
  | boolean
  | number
  | null
  | undefined
  | string[]
  | number[]
  | { label: ReactNode; value: string | number }
  | [number | null, number | null];

export interface ListViewFilterValue {
  id: string;
  urlDisplay?: string;
  operator?: string;
  value: InnerFilterValue;
}

export interface ListViewFetchDataConfig {
  pageIndex: number;
  pageSize: number;
  sortBy: SortColumn[];
  filters: ListViewFilterValue[];
  extraQueryParams?: JsonObject;
}

export interface InternalFilter extends ListViewFilterValue {
  Header?: string;
}

export enum ListViewFilterOperator {
  StartsWith = 'sw',
  EndsWith = 'ew',
  Contains = 'ct',
  Equals = 'eq',
  NotStartsWith = 'nsw',
  NotEndsWith = 'new',
  NotContains = 'nct',
  NotEquals = 'neq',
  GreaterThan = 'gt',
  LessThan = 'lt',
  RelationManyMany = 'rel_m_m',
  RelationOneMany = 'rel_o_m',
  TitleOrSlug = 'title_or_slug',
  NameOrDescription = 'name_or_description',
  AllText = 'all_text',
  ChartAllText = 'chart_all_text',
  CanvasAllText = 'canvas_all_text',
  UserAllText = 'user_all_text',
  UserRegistrationAllText = 'user_registration_all_text',
  GroupAllText = 'group_all_text',
  RlsAllText = 'rls_all_text',
  ChartDatasource = 'chart_datasource',
  DatasetIsNullOrEmpty = 'dataset_is_null_or_empty',
  Between = 'between',
  DashboardIsFav = 'dashboard_is_favorite',
  ChartIsFav = 'chart_is_favorite',
  TagIsFav = 'tag_is_favorite',
  ChartIsCertified = 'chart_is_certified',
  DashboardIsCertified = 'dashboard_is_certified',
  DatasetIsCertified = 'dataset_is_certified',
  DashboardHasCreatedBy = 'dashboard_has_created_by',
  ChartHasCreatedBy = 'chart_has_created_by',
  DashboardTagByName = 'dashboard_tags',
  DashboardTagById = 'dashboard_tag_id',
  ChartTagByName = 'chart_tags',
  ChartTagById = 'chart_tag_id',
  SavedQueryTagByName = 'saved_query_tags',
  SavedQueryTagById = 'saved_query_tag_id',
  ChartDeletedState = 'chart_deleted_state',
  ChartDeletedRecency = 'chart_deleted_recency',
  DashboardDeletedState = 'dashboard_deleted_state',
  DashboardDeletedRecency = 'dashboard_deleted_recency',
  DatasetDeletedState = 'dataset_deleted_state',
  DatasetDeletedRecency = 'dataset_deleted_recency',
}
