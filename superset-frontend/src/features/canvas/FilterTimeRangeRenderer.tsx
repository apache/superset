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
import { useEffect, useMemo, useState } from 'react';
import type { CanvasRendererProps } from 'src/core/canvas/types';
import { NO_TIME_RANGE, getExtensionsRegistry } from '@superset-ui/core';
import { t } from '@apache-superset/core/translation';
import DateFilterControl from 'src/explore/components/controls/DateFilterControl';
import {
  filterSourceOf,
  type DataSource,
  type TimeRangeFilterValue,
} from './echarts/chartData';
import FilterField, { filterLabel } from './FilterField';
import { useFilterPublisher } from './filterBar';

const initialRange = (value: unknown): string =>
  typeof value === 'string' && value ? value : NO_TIME_RANGE;

// Offered under "Last" beside the picker's day/week/month/quarter/year.
export const QUICK_RANGES = [
  'Last 7 days',
  'Last 30 days',
  'Last 90 days',
  'Last 12 months',
];

const NAMED_RANGE = /^Last [0-9]+ (day|week|month|quarter|year)s?$/;

/**
 * The quick ranges, plus the current range when it is a named one like `Last
 * 6 months`, so the filter shows its name rather than the dates it covers.
 */
export const rangePresets = (timeRange: string): string[] =>
  NAMED_RANGE.test(timeRange) && !QUICK_RANGES.includes(timeRange)
    ? [...QUICK_RANGES, timeRange]
    : QUICK_RANGES;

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
  const presets = useMemo(() => rangePresets(timeRange), [timeRange]);
  const publish = useFilterPublisher(nodeId, setFilterValue, () =>
    setTimeRange(NO_TIME_RANGE),
  );

  // As for `filter.select`: always publish, so an empty range clears a value
  // the previous binding left. Without a column the range is global: it
  // carries no dataset, so saved charts apply it on their own time column.
  useEffect(() => {
    let value: TimeRangeFilterValue | null = null;
    if (timeRange !== NO_TIME_RANGE) {
      value = column ? { ...source, column, timeRange } : { timeRange };
    }
    publish(value);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [timeRange]);

  return (
    <FilterField
      label={column ? filterLabel(title, column) : title || t('Time range')}
    >
      <DateFilterComponent
        name={nodeId}
        value={timeRange}
        onChange={(next?: string) => setTimeRange(initialRange(next))}
        customTimePresets={presets}
        plainRange
      />
    </FilterField>
  );
}

/**
 * A time range picker on one temporal column or semantic dimension, or on
 * every saved chart's own time column when it names none. Its value reaches
 * the widgets in its scope as `{datasetId, column, timeRange}`
 * (`semanticViewId` and the `semanticSelectionVersion` its column was picked
 * under for a semantic view, `{timeRange}` alone for the global form), or
 * clears with no range. The server refuses a range picked under an older
 * version of the view, as the select filter refuses its values.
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
