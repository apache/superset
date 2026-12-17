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
import { useEffect, useState } from 'react';
import type { CanvasRendererProps } from 'src/core/canvas/types';
import { NO_TIME_RANGE, getExtensionsRegistry } from '@superset-ui/core';
import DateFilterControl from 'src/explore/components/controls/DateFilterControl';
import {
  filterSourceOf,
  type DataSource,
  type TimeRangeFilterValue,
} from './echarts/chartData';
import FilterField, { filterLabel } from './FilterField';

const initialRange = (value: unknown): string =>
  typeof value === 'string' && value ? value : NO_TIME_RANGE;

function FilterTimeRange({
  source,
  column,
  nodeId,
  props,
  title,
  setFilterValue,
}: CanvasRendererProps & { source: DataSource; column: string }) {
  // The same extension point the dashboard's native time filter uses, so a
  // deployment's replacement control applies here too.
  const DateFilterComponent =
    getExtensionsRegistry().get('filter.dateFilterControl') ??
    DateFilterControl;
  const [timeRange, setTimeRange] = useState(() =>
    initialRange(props?.defaultTimeRange),
  );

  // As for `filter.select`: always publish, so an empty range clears a value
  // the previous binding left.
  useEffect(() => {
    const { datasetId, semanticViewId } = source;
    const value: TimeRangeFilterValue | null =
      timeRange !== NO_TIME_RANGE
        ? {
            ...(datasetId ? { datasetId } : { semanticViewId }),
            column,
            timeRange,
          }
        : null;
    setFilterValue(value);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [timeRange]);

  return (
    <FilterField label={filterLabel(title, column)}>
      <DateFilterComponent
        name={nodeId}
        value={timeRange}
        onChange={(next?: string) => setTimeRange(initialRange(next))}
      />
    </FilterField>
  );
}

/**
 * A time range picker on one temporal column or semantic dimension. Its value
 * reaches the widgets in its scope as `{datasetId, column, timeRange}`
 * (`semanticViewId` for a semantic view), or clears with no range.
 */
export default function FilterTimeRangeRenderer(widget: CanvasRendererProps) {
  const source = filterSourceOf(widget.props);
  const column =
    typeof widget.props?.column === 'string' ? widget.props.column : '';
  const sourceKey = JSON.stringify([
    widget.canvasId,
    widget.nodeId,
    source,
    column,
  ]);
  return (
    <FilterTimeRange
      key={sourceKey}
      {...widget}
      source={source}
      column={column}
    />
  );
}
