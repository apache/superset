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
import type {
  DataMaskStateWithId,
  ExtraFormData,
  QueryFormData,
} from '@superset-ui/core';
import type { PartitionFilterMapping } from '@superset-ui/chart-controls';
import {
  isMirroredFilter,
  type MirrorCandidateFilter,
} from 'src/explore/components/PartitionPruningIndicator';
import type {
  CrossFilterIndicator,
  Indicator,
} from '../nativeFilters/selectors';

/**
 * The columns a dashboard time range applies to on this chart.
 *
 * The rule `merge_extra_form_data` applies server-side: a time range replaces
 * the range of *every* time-range filter on the chart -- on the column the
 * dashboard's time column filter names, when there is one -- and a chart with
 * none is filtered on that column, its own time column, or failing those the
 * dataset's default datetime column. The one exception: a chart with a legacy
 * time column keeps its filters' own ranges, and the dashboard's applies to
 * that column alone.
 */
function timeRangeColumns(
  extraFormData: ExtraFormData,
  formData: Partial<QueryFormData> | undefined,
  defaultDatetimeColumn: string | null | undefined,
): (string | undefined)[] {
  const override = extraFormData.granularity_sqla;
  const fallback =
    override ??
    formData?.granularity_sqla ??
    defaultDatetimeColumn ??
    undefined;
  if (formData?.granularity_sqla) {
    return [fallback];
  }
  const subjects = (formData?.adhoc_filters ?? [])
    .filter(
      filter =>
        filter.expressionType === 'SIMPLE' &&
        filter.operator === 'TEMPORAL_RANGE',
    )
    .map(filter => {
      const subject = 'subject' in filter ? filter.subject : undefined;
      return override ?? (typeof subject === 'string' ? subject : undefined);
    });
  return subjects.length ? subjects : [fallback];
}

/** The filters a dashboard filter hands this chart, as Explore would read them. */
function candidateFilters(
  extraFormData: ExtraFormData,
  formData: Partial<QueryFormData> | undefined,
  defaultDatetimeColumn: string | null | undefined,
): MirrorCandidateFilter[] {
  const filters: MirrorCandidateFilter[] = (extraFormData.filters ?? []).map(
    filter => ({
      subject: typeof filter.col === 'string' ? filter.col : undefined,
      operator: filter.op,
      comparator: 'val' in filter ? filter.val : undefined,
      // A grained `==` mirrors nothing (see `isMirroredFilter`), so the grain
      // a cross-filter from a time series carries has to come along.
      grain: filter.grain,
    }),
  );
  const timeRange = extraFormData.time_range;
  if (timeRange) {
    filters.push(
      ...timeRangeColumns(extraFormData, formData, defaultDatetimeColumn).map(
        subject => ({
          subject,
          operator: 'TEMPORAL_RANGE',
          comparator: timeRange,
        }),
      ),
    );
  }
  return filters;
}

/**
 * Whether a filter in the chart's applied-filters popover also narrows the
 * dataset's partition column.
 *
 * The same advisory test Explore's ⚡ makes, on the filters the dashboard
 * filter actually sends -- so the badge shows it on a time range over the
 * mapped column and not on a filter over any other one.
 */
export function indicatorNarrowsPartition(
  indicator: Indicator | CrossFilterIndicator,
  dataMask: DataMaskStateWithId,
  formData: Partial<QueryFormData> | undefined,
  mapping: PartitionFilterMapping | null | undefined,
  defaultDatetimeColumn?: string | null,
): boolean {
  if (!mapping) {
    return false;
  }
  // A cross-filter is held under the chart that emitted it; a native filter
  // under its own id, the first and only entry of its path.
  const id =
    'emitterId' in indicator ? indicator.emitterId : indicator.path?.[0];
  const extraFormData =
    id === undefined ? undefined : dataMask[id]?.extraFormData;
  if (!extraFormData) {
    return false;
  }
  return candidateFilters(extraFormData, formData, defaultDatetimeColumn).some(
    filter => isMirroredFilter(mapping, filter),
  );
}
