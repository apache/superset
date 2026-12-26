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
  BinaryQueryObjectFilterClause,
  ContextMenuFilters,
  DataMask,
  QueryFormColumn,
  QueryFormData,
  getColumnLabel,
  getNumberFormatter,
  getTimeFormatter,
} from '@superset-ui/core';

import {
  BaseTransformedProps,
  CrossFilterTransformedProps,
  EventHandlers,
} from '../types';
import { formatSeriesName } from './series';

type EventData = {
  /**
   * The item's `labelMap` key, for charts where the rendered name doesn't
   * identify an item on its own (e.g. the aggregated "Other" slice of a pie).
   */
  selectionKey?: string;
};

export type Event = {
  name: string;
  data?: EventData;
  event: { stop: () => void; event: PointerEvent };
};

// An aggregated item maps to a list of rows instead of a single row.
const isAggregatedEntry = (
  entry: string[] | string[][] | undefined,
): entry is string[][] => Array.isArray(entry?.[0]);

const getCrossFilterDataMask =
  (
    selectedValues: Record<number, string>,
    groupby: QueryFormColumn[],
    labelMap: Record<string, string[] | string[][]>,
  ) =>
  (value: string) => {
    const selected = Object.values(selectedValues);
    const isCurrentValueSelected = selected.includes(value);

    // Not every click lands on a real category. A pie renders its total as a
    // graphic text when showTotal is on, rolls small sectors into an
    // aggregated "Other" slice, and a sector can have an empty name -- none of
    // which has a labelMap entry. Building a data mask from one produced
    // filters with no values, and since `[].every(...)` is true, every groupby
    // column came out as `IS NULL`, so downstream charts filtered on nothing.
    // Emit no cross-filter at all for those, matching what
    // contextMenuEventHandler already does when labelMap has no entry.
    if (!value || (!isCurrentValueSelected && !labelMap[value])) {
      return undefined;
    }

    // Filters are emitted per column, so for several groupby columns they would
    // also match combinations of the aggregated values that are not part of the
    // aggregated item. Only allow clearing such a selection, not making one.
    if (
      !isCurrentValueSelected &&
      groupby.length > 1 &&
      isAggregatedEntry(labelMap[value])
    ) {
      return undefined;
    }

    const values = isCurrentValueSelected
      ? selected.filter(v => v !== value)
      : [value];

    const groupbyValues = values.flatMap(value => {
      const entry = labelMap[value];
      if (isAggregatedEntry(entry)) {
        return entry;
      }
      return entry ? [entry] : [];
    });

    // If any selected value has no labelMap entry (e.g. pie "Total" pseudo-element)
    if (values.some(v => !labelMap[v])) {
      return undefined;
    }

    return {
      dataMask: {
        extraFormData: {
          filters:
            values.length === 0 || groupbyValues.length === 0
              ? []
              : groupby.map((col, idx) => {
                  const val = groupbyValues.map(v => {
                    const metricsCount = v.length - groupby.length;
                    return v[metricsCount + idx];
                  });
                  if (val.every(vv => vv == null))
                    return {
                      col,
                      op: 'IS NULL' as const,
                    };
                  return {
                    col,
                    op: 'IN' as const,
                    val: val as (string | number | boolean)[],
                  };
                }),
        },
        filterState: {
          value: groupbyValues.length ? groupbyValues : null,
          selectedValues: values.length ? values : null,
        },
      },
      isCurrentValueSelected,
    };
  };

export const clickEventHandler =
  (
    getCrossFilterDataMask: (
      value: string,
    ) => ContextMenuFilters['crossFilter'],
    setDataMask: (dataMask: DataMask) => void,
    emitCrossFilters?: boolean,
  ) =>
  ({ name, data }: { name: string; data?: EventData }) => {
    if (!emitCrossFilters) {
      return;
    }
    // Ignore clicks on pseudo-elements that carry no name (e.g. empty labels).
    if (!name) {
      return;
    }
    const dataMask = getCrossFilterDataMask(
      data?.selectionKey ?? name,
    )?.dataMask;
    if (dataMask) {
      setDataMask(dataMask);
    }
  };

export const contextMenuEventHandler =
  (
    groupby: (BaseTransformedProps<any> &
      CrossFilterTransformedProps)['groupby'],
    onContextMenu: BaseTransformedProps<any>['onContextMenu'],
    labelMap: Record<string, string[] | string[][]>,
    getCrossFilterDataMask: (
      value: string,
    ) => ContextMenuFilters['crossFilter'],
    formData: QueryFormData,
    coltypeMapping?: Record<string, number>,
  ) =>
  (e: Event) => {
    if (onContextMenu) {
      e.event.stop();
      const pointerEvent = e.event.event;
      const drillFilters: BinaryQueryObjectFilterClause[] = [];
      const key = e.data?.selectionKey ?? e.name;
      if (groupby.length > 0) {
        const values = labelMap[key];
        if (!values) {
          return;
        }
        // For aggregated "Other" rows, drill-to-detail is ambiguous because the
        // slice represents multiple underlying rows — emit empty drill filters
        // and rely on crossFilter only.
        if (!isAggregatedEntry(values)) {
          groupby.forEach((dimension, i) => {
            const val = values[values.length - groupby.length + i];
            drillFilters.push({
              col: dimension,
              op: '==',
              val,
              formattedVal: formatSeriesName(val, {
                timeFormatter: getTimeFormatter(formData.dateFormat),
                numberFormatter: getNumberFormatter(formData.numberFormat),
                coltype: coltypeMapping?.[getColumnLabel(dimension)],
              }),
            });
          });
        }
      }
      onContextMenu(pointerEvent.clientX, pointerEvent.clientY, {
        drillToDetail: drillFilters,
        crossFilter:
          groupby.length > 0 ? getCrossFilterDataMask(key) : undefined,
        // Without filters, drilling by an aggregated item would cover the whole chart.
        drillBy: isAggregatedEntry(labelMap[key])
          ? undefined
          : { filters: drillFilters, groupbyFieldName: 'groupby' },
      });
    }
  };

export const allEventHandlers = (
  transformedProps: BaseTransformedProps<QueryFormData> &
    CrossFilterTransformedProps<string[] | string[][]>,
) => {
  const {
    groupby,
    onContextMenu,
    setDataMask,
    labelMap,
    emitCrossFilters,
    selectedValues,
    coltypeMapping,
    formData,
  } = transformedProps;
  const eventHandlers: EventHandlers = {
    click:
      groupby.length > 0
        ? clickEventHandler(
            getCrossFilterDataMask(selectedValues, groupby, labelMap),
            setDataMask,
            emitCrossFilters,
          )
        : () => {},
    contextmenu: contextMenuEventHandler(
      groupby,
      onContextMenu,
      labelMap,
      getCrossFilterDataMask(selectedValues, groupby, labelMap),
      formData,
      coltypeMapping,
    ),
  };
  return eventHandlers;
};
