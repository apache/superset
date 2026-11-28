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
import { extent as d3Extent, range as d3Range } from 'd3-array';
import { select as d3Select } from 'd3-selection';
import {
  DataMask,
  FilterState,
  getSequentialSchemeRegistry,
} from '@superset-ui/core';
import { SupersetTheme } from '@apache-superset/core/theme';
import { t } from '@apache-superset/core/translation';
import CalHeatMapImport from './vendor/cal-heatmap';
import {
  convertLocalTimestampToUTC,
  convertUTCTimestampToLocal,
  getFormattedUTCTime,
} from './utils';
import {
  CalendarGranularity,
  getCrossFilterDataMask,
  getTemporalRange,
  isCellSelected,
} from './crossFilter';

// The vendor file is @ts-nocheck, so its export lacks type info.
// Define a minimal constructor interface for use in this file.
interface CalHeatMapInstance {
  init(config: Record<string, unknown>): void;
  highlight(dates: Date[]): boolean;
  fill(): void;
  destroy(): null;
}

const calendarInstances = new WeakMap<HTMLElement, CalHeatMapInstance[]>();

export function destroyCalendarInstances(element: HTMLElement) {
  calendarInstances.get(element)?.forEach(calendar => calendar.destroy());
  calendarInstances.delete(element);
}
const CalHeatMap = CalHeatMapImport as unknown as new () => CalHeatMapInstance;

interface CalendarData {
  data: Record<string, Record<string, number>>;
  domain: string;
  range: number;
  start: number;
  subdomain: string;
}

interface CalendarProps {
  setDataMask?: (dataMask: DataMask) => void;
  filterState?: FilterState;
  emitCrossFilters?: boolean;
  temporalColumn?: string;
  data: CalendarData;
  height: number;
  cellPadding?: number;
  cellRadius?: number;
  cellSize?: number;
  domainGranularity: string;
  linearColorScheme: string;
  showLegend: boolean;
  showMetricName: boolean;
  showValues: boolean;
  steps: number;
  subdomainGranularity: string;
  timeFormatter: (ts: number | string) => string;
  valueFormatter: (value: number) => string;
  verboseMap: Record<string, string>;
  theme: SupersetTheme;
  colorRangeEnd?: number;
  colorRangeStart?: number;
}

function Calendar(element: HTMLElement, props: CalendarProps) {
  const {
    setDataMask,
    filterState,
    emitCrossFilters,
    temporalColumn,
    data,
    height,
    cellPadding = 3,
    cellRadius = 0,
    cellSize = 10,
    domainGranularity,
    linearColorScheme,
    showLegend,
    showMetricName,
    showValues,
    steps,
    subdomainGranularity,
    timeFormatter,
    valueFormatter,
    verboseMap,
    theme,
    colorRangeEnd,
    colorRangeStart,
  } = props;

  destroyCalendarInstances(element);
  const instances: CalHeatMapInstance[] = [];
  calendarInstances.set(element, instances);

  const container = d3Select(element)
    .classed('superset-legacy-chart-calendar', true)
    .style('height', height);
  container.selectAll('*').remove();
  const div = container.append('div');

  // Days without data carry a null value; their label stays empty.
  const subDomainTextFormat = showValues
    ? (_date: Date, value: number | null) =>
        value == null ? '' : valueFormatter(value)
    : null;
  const dateFormatter = (date: Date, format: string) =>
    getFormattedUTCTime(date.getTime(), format);

  const metricsData = data.data;

  const METRIC_TEXT = t('Metric');

  const granularity = (['min', 'hour', 'day', 'week', 'month'] as const).find(
    value => value === subdomainGranularity,
  );
  const domainGranularityValue = (
    ['hour', 'day', 'week', 'month', 'year'] as const
  ).find(value => value === domainGranularity);
  const canCrossFilter = Boolean(
    emitCrossFilters && setDataMask && temporalColumn && granularity,
  );
  let selection = filterState;

  /** Find the cells that should stay highlighted. */
  const getHighlightDates = (): Date[] => {
    const range = selection?.value?.[0];
    if (!canCrossFilter || !granularity || typeof range !== 'string') {
      return [];
    }
    const [start, end] = range
      .split(' : ')
      .map(value => Date.parse(`${value}Z`));
    if (
      !Number.isFinite(start) ||
      !Number.isFinite(end) ||
      (!isCellSelected(selection, start, granularity) &&
        (!domainGranularityValue ||
          !isCellSelected(selection, start, domainGranularityValue)))
    ) {
      return [];
    }
    const dates: Date[] = [];
    const firstCell = new Date(start);
    if (granularity === 'week') {
      // Include the week that starts before the selected month or year.
      firstCell.setUTCDate(
        firstCell.getUTCDate() - ((firstCell.getUTCDay() + 6) % 7),
      );
    }
    for (let timestamp = firstCell.getTime(); timestamp < end;) {
      dates.push(new Date(convertUTCTimestampToLocal(timestamp)));
      const [, next] = getTemporalRange(timestamp, granularity).split(' : ');
      timestamp = Date.parse(`${next}Z`);
    }
    return dates;
  };

  /** Mark the selected header as pressed. */
  const updateDomainLabels = () => {
    const enabled = canCrossFilter && domainGranularityValue !== undefined;
    const isSelected = (timestamp: number) =>
      enabled &&
      isCellSelected(
        selection,
        convertLocalTimestampToUTC(timestamp),
        domainGranularityValue,
      );
    container
      .selectAll<SVGTextElement, number>('.graph-label')
      .classed('hover_cursor', enabled)
      .classed('calendar-selected-domain', isSelected)
      .attr('role', enabled ? 'button' : null)
      .attr('tabindex', enabled ? 0 : null)
      .attr('aria-pressed', timestamp =>
        enabled ? String(isSelected(timestamp)) : null,
      );
  };

  /** Filter the dashboard to the clicked bucket and update the highlights. */
  const onClick = (
    date: Date,
    bucketGranularity: CalendarGranularity | undefined,
  ) => {
    if (!canCrossFilter || !setDataMask || !bucketGranularity) {
      return;
    }
    const timestamp = convertLocalTimestampToUTC(date.getTime());
    if (!Number.isFinite(timestamp)) {
      return;
    }
    const dataMask = getCrossFilterDataMask({
      timestamp,
      granularity: bucketGranularity,
      temporalColumn,
      filterState: selection,
    });
    selection = dataMask.filterState;
    setDataMask(dataMask);
    const dates = getHighlightDates();
    container.classed('calendar-has-selection', dates.length > 0);
    instances.forEach(instance => {
      if (!instance.highlight(dates)) {
        // Clearing the highlight takes a separate redraw.
        instance.fill();
      }
    });
    updateDomainLabels();
  };

  /** Let users select a whole group from its header. */
  const bindDomainLabels = () => {
    updateDomainLabels();
    const labels = container.selectAll<SVGTextElement, number>('.graph-label');
    labels
      .on('click.calendar-cross-filter', null)
      .on('keydown.calendar-cross-filter', null);
    if (!canCrossFilter || !domainGranularityValue) {
      return;
    }
    labels
      .on('click.calendar-cross-filter', (_event, timestamp) =>
        onClick(new Date(timestamp), domainGranularityValue),
      )
      .on(
        'keydown.calendar-cross-filter',
        (event: KeyboardEvent, timestamp) => {
          if (event.key === 'Enter' || event.key === ' ') {
            event.preventDefault();
            onClick(new Date(timestamp), domainGranularityValue);
          }
        },
      );
  };

  container.classed('calendar-has-selection', getHighlightDates().length > 0);

  Object.keys(metricsData).forEach(metric => {
    const calContainer = div.append('div');
    if (showMetricName) {
      calContainer.text(`${METRIC_TEXT}: ${verboseMap[metric] || metric}`);
    }
    const timestamps = metricsData[metric];
    const useCustomColorRange =
      Number.isFinite(colorRangeStart) && Number.isFinite(colorRangeEnd);
    const rawExtents = useCustomColorRange
      ? ([
          Math.min(colorRangeStart as number, colorRangeEnd as number),
          Math.max(colorRangeStart as number, colorRangeEnd as number),
        ] as [number, number])
      : d3Extent(Object.keys(timestamps), key => timestamps[key]);
    // Guard against undefined extents (empty data)
    const extents: [number, number] =
      rawExtents[0] != null && rawExtents[1] != null
        ? [rawExtents[0], rawExtents[1]]
        : [0, 1];
    // Guard against division by zero when steps <= 1
    const step = steps > 1 ? (extents[1] - extents[0]) / (steps - 1) : 0;
    const colorScheme = getSequentialSchemeRegistry().get(linearColorScheme);
    const colorScale = colorScheme
      ? colorScheme.createLinearScale(extents)
      : () => '#ccc'; // fallback if scheme not found

    const legend = d3Range(steps).map(i => extents[0] + step * i);
    const legendColors = legend.map(x => colorScale(x));

    const cal = new CalHeatMap();
    instances.push(cal);
    cal.init({
      start: convertUTCTimestampToLocal(data.start),
      data: timestamps,
      itemSelector: calContainer.node(),
      legendVerticalPosition: 'top',
      cellSize,
      cellPadding,
      cellRadius,
      legendCellSize: cellSize,
      legendCellPadding: 2,
      legendCellRadius: cellRadius,
      tooltip: true,
      domain: domainGranularity,
      subDomain: subdomainGranularity,
      range: data.range,
      browsing: true,
      legend,
      legendColors: {
        colorScale,
        min: legendColors[0],
        max: legendColors[legendColors.length - 1],
        empty: theme.colorBgElevated,
      },
      displayLegend: showLegend,
      itemName: '',
      valueFormatter,
      timeFormatter,
      dateFormatter,
      subDomainTextFormat,
      onClick: canCrossFilter
        ? (date: Date) => onClick(date, granularity)
        : null,
      highlight: getHighlightDates(),
      afterLoad: bindDomainLabels,
      afterLoadNextDomain: bindDomainLabels,
      afterLoadPreviousDomain: bindDomainLabels,
    });
  });
}

Calendar.displayName = 'Calendar';

export default Calendar;
