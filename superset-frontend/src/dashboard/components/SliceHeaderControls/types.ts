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
import { JsonObject, QueryData, QueryFormData } from '@superset-ui/core';
import type { FilterMetadata } from 'src/utils/exportFilterMetadata';

export interface SliceHeaderControlsProps {
  slice: {
    description: string;
    viz_type: string;
    slice_name: string;
    // The name as rendered in the header: the localized value, or the panel's
    // own title override. Used for strings the viewer reads; slice_name stays
    // the canonical value for edits, filenames and extension payloads.
    // Kept in step with the copy of this interface in ./index.tsx.
    display_name?: string;
    slice_id: number;
    slice_description: string;
    datasource: string;
  };

  componentId: string;
  dashboardId: number;
  chartStatus: string;
  isCached: boolean[];
  cachedDttm: string[] | null;
  /** Resolved cache TTL in seconds for each query; 0 means it never expires. */
  cacheTimeout?: (number | null)[] | null;
  queriedDttm?: string | null;
  isExpanded?: boolean;
  updatedDttm: number | null;
  isFullSize?: boolean;
  isDescriptionExpanded?: boolean;
  formData: QueryFormData;
  exploreUrl: string;

  forceRefresh: (sliceId: number, dashboardId: number) => void;
  logExploreChart?: (sliceId: number) => void;
  logEvent?: (eventName: string, eventData?: object) => void;
  toggleExpandSlice?: (sliceId: number) => void;
  exportCSV?: (
    sliceId: number,
    filterMetadata?: FilterMetadata,
    filename?: string,
  ) => void;
  exportPivotCSV?: (
    sliceId: number,
    filterMetadata?: FilterMetadata,
    filename?: string,
  ) => void;
  exportFullCSV?: (
    sliceId: number,
    filterMetadata?: FilterMetadata,
    filename?: string,
  ) => void;
  /** The CSV export will stream, so it cannot include a separate filters file. */
  csvWillStream?: boolean;
  /** The full CSV export will stream, so it cannot include a filters file. */
  fullCsvWillStream?: boolean;
  exportXLSX?: (sliceId: number, filename?: string) => void;
  exportFullXLSX?: (sliceId: number, filename?: string) => void;
  handleToggleFullSize: () => void;

  addDangerToast: (message: string) => void;
  addSuccessToast: (message: string) => void;
  addWarningToast?: (message: string) => void;

  supersetCanExplore?: boolean;
  supersetCanShare?: boolean;
  supersetCanDownload?: boolean;

  crossFiltersEnabled?: boolean;
  ownState?: JsonObject;
  queriesResponse?: QueryData[] | null;
  chartUpdateStartTime?: number;
  chartUpdateEndTime?: number | null;
}
