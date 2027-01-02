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
import { useCallback, useRef } from 'react';
import {
  AxisType,
  BinaryQueryObjectFilterClause,
  DTTM_ALIAS,
  DataRecordValue,
  ensureIsArray,
  getColumnLabel,
  getNumberFormatter,
  getTimeFormatter,
} from '@superset-ui/core';
import { GenericDataType } from '@apache-superset/core/common';
import { EchartsMixedTimeseriesChartTransformedProps } from './types';
import Echart from '../components/Echart';
import { EchartsHandler, EventHandlers } from '../types';
import { formatSeriesName } from '../utils/series';
import {
  getCategoryAxisValues,
  getTemporalBucketDrillByFilter,
  getTimeAxisDrillByValue,
  parseTemporalValue,
} from '../utils/xAxisDrillByFilter';
import {
  getTimeAxisCrossFilter,
  getTimestampFromTimeAxisValue,
  getXAxisCrossFilter,
} from '../utils/xAxisCrossFilter';
import { useLegendEventHandlers } from '../utils/legendEventHandlers';

const keepValue = <T,>(value: T): T => value;

export default function EchartsMixedTimeseries({
  height,
  width,
  echartOptions,
  setDataMask,
  labelMap,
  labelMapB,
  groupby,
  groupbyB,
  selectedValues,
  formData,
  emitCrossFilters,
  seriesBreakdown,
  onContextMenu,
  onFocusedSeries,
  xValueFormatter,
  xAxis,
  resolvedTimeGrain,
  refs,
  coltypeMapping,
  onLegendStateChanged,
  onLegendScroll,
}: EchartsMixedTimeseriesChartTransformedProps) {
  const filterColumn = xAxis.column ?? xAxis.label;
  // Filters compare with the clock of the dataset, so a click on one of two hours
  // with the same name selects both.
  const { toWallTime = keepValue } = xAxis;
  const echartRef = useRef<EchartsHandler | null>(null);
  // eslint-disable-next-line no-param-reassign
  refs.echartRef = echartRef;
  const isFirstQuery = useCallback(
    (seriesIndex: number) => seriesIndex < seriesBreakdown,
    [seriesBreakdown],
  );

  const getCrossFilterDataMask = useCallback(
    (seriesName: string, seriesIndex: number) => {
      const selected: string[] = Object.values(selectedValues || {});
      let values: string[];
      if (selected.includes(seriesName)) {
        values = selected.filter(v => v !== seriesName);
      } else {
        values = [seriesName];
      }

      const currentGroupBy = isFirstQuery(seriesIndex) ? groupby : groupbyB;
      const currentLabelMap = isFirstQuery(seriesIndex) ? labelMap : labelMapB;
      const groupbyValues = values
        .map(value => currentLabelMap?.[value])
        .filter(value => !!value);

      return {
        dataMask: {
          extraFormData: {
            // An empty lookup result means the clicked series could not be
            // resolved through the label map; emitting column filters anyway
            // would produce bogus `IS NULL` clauses (an empty array makes the
            // `every` below vacuously true), so clear the filters instead.
            filters:
              values.length === 0 || groupbyValues.length === 0
                ? []
                : currentGroupBy.map((col, idx) => {
                    const val: DataRecordValue[] = groupbyValues.map(v => {
                      const metricsCount = v.length - currentGroupBy.length;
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
            value: !groupbyValues.length ? null : groupbyValues,
            selectedValues: values.length ? values : null,
          },
        },
        isCurrentValueSelected: selected.includes(seriesName),
      };
    },
    [groupby, groupbyB, isFirstQuery, labelMap, labelMapB, selectedValues],
  );

  // Each query filters by its dimensions, or by the x-axis when it has none.
  const getClickCrossFilter = useCallback(
    ({
      componentType,
      data,
      event,
      name,
      seriesName,
      seriesIndex,
    }: Parameters<EventHandlers[string]>[0]) => {
      const currentGroupBy = isFirstQuery(seriesIndex) ? groupby : groupbyB;
      if (currentGroupBy.length > 0) {
        return getCrossFilterDataMask(seriesName, seriesIndex);
      }
      if (componentType !== 'series') {
        return undefined;
      }
      // A click on the line itself only names the series, so resolve its
      // position to the nearest point.
      const chart = echartRef.current?.getEchartInstance();
      const isCategory = xAxis.type === AxisType.Category;
      const pointValue = getTimeAxisDrillByValue(
        data,
        ensureIsArray(echartOptions.series)[seriesIndex],
        data === undefined && event
          ? chart?.convertFromPixel({ seriesIndex }, [
              event.offsetX,
              event.offsetY,
            ])
          : undefined,
        0,
        isCategory,
        data === undefined && isCategory
          ? getCategoryAxisValues(chart, 0)
          : undefined,
      );
      const xValue = toWallTime(pointValue === undefined ? name : pointValue);
      if (
        (typeof xValue !== 'string' && typeof xValue !== 'number') ||
        (xValue === '' && data === undefined)
      ) {
        return undefined;
      }

      const selected: string[] = Object.values(selectedValues || {});
      const isTemporal =
        xAxis.type === AxisType.Time ||
        coltypeMapping?.[getColumnLabel(filterColumn)] ===
          GenericDataType.Temporal;
      if (isTemporal) {
        const col =
          filterColumn === DTTM_ALIAS
            ? (formData.extraFormData?.granularity_sqla ??
              formData.granularitySqla)
            : filterColumn;
        const timestamp = getTimestampFromTimeAxisValue(xValue);
        return col && resolvedTimeGrain && timestamp !== undefined
          ? getTimeAxisCrossFilter(timestamp, col, resolvedTimeGrain, selected)
          : undefined;
      }
      return isCategory
        ? getXAxisCrossFilter(xValue, filterColumn, selected)
        : undefined;
    },
    [
      coltypeMapping,
      echartOptions.series,
      filterColumn,
      formData.extraFormData?.granularity_sqla,
      formData.granularitySqla,
      getCrossFilterDataMask,
      groupby,
      groupbyB,
      isFirstQuery,
      resolvedTimeGrain,
      selectedValues,
      toWallTime,
      xAxis.type,
    ],
  );

  const legendEventHandlers = useLegendEventHandlers(
    onLegendStateChanged,
    onLegendScroll,
  );

  const eventHandlers: EventHandlers = {
    ...legendEventHandlers,
    click: props => {
      const crossFilter = emitCrossFilters
        ? getClickCrossFilter(props)
        : undefined;
      if (crossFilter) {
        setDataMask(crossFilter.dataMask);
      }
    },
    mouseout: () => {
      onFocusedSeries(null);
    },
    mouseover: params => {
      onFocusedSeries(params.seriesName);
    },
    contextmenu: async eventParams => {
      if (onContextMenu) {
        eventParams.event.stop();
        const { data, seriesName, seriesIndex } = eventParams;
        const pointerEvent = eventParams.event.event;
        const drillToDetailFilters: BinaryQueryObjectFilterClause[] = [];
        const drillByFilters: BinaryQueryObjectFilterClause[] = [];
        const isFirst = isFirstQuery(seriesIndex);
        const currentGroupBy = isFirst ? formData.groupby : formData.groupbyB;
        const seriesValues = (isFirst ? labelMap : labelMapB)[seriesName] || [];
        // Label map values may carry metric/offset labels ahead of the
        // dimension values — anchor from the tail, like getCrossFilterDataMask.
        const metricsCount = seriesValues.length - currentGroupBy.length;
        if (data && xAxis.type === AxisType.Time) {
          drillToDetailFilters.push({
            col:
              filterColumn === DTTM_ALIAS
                ? formData.granularitySqla
                : filterColumn,
            grain: formData.timeGrainSqla,
            op: '==',
            val: toWallTime(data[0]),
            formattedVal: xValueFormatter(toWallTime(data[0])),
          });
        }
        if (
          data &&
          xAxis.type === AxisType.Category &&
          eventParams.name != null
        ) {
          drillToDetailFilters.push({
            col: filterColumn,
            op: '==',
            val: toWallTime(eventParams.name),
            formattedVal: String(toWallTime(eventParams.name)),
          });
        }
        if (metricsCount >= 0) {
          currentGroupBy.forEach((dimension, i) => {
            const value = seriesValues[metricsCount + i];
            drillToDetailFilters.push({
              col: dimension,
              op: '==',
              val: value,
              formattedVal: String(value),
            });
            drillByFilters.push({
              col: dimension,
              op: '==',
              val: value,
              formattedVal: formatSeriesName(value, {
                timeFormatter: getTimeFormatter(formData.dateFormat),
                numberFormatter: getNumberFormatter(formData.numberFormat),
                coltype: coltypeMapping?.[getColumnLabel(dimension)],
              }),
            });
          });
        }
        const xAxisFilters: BinaryQueryObjectFilterClause[] = [];
        const xAxisColumn =
          filterColumn === DTTM_ALIAS
            ? (formData.extraFormData?.granularity_sqla ??
              formData.granularitySqla)
            : filterColumn;
        const isTemporalCategory =
          xAxis.type === AxisType.Category &&
          coltypeMapping?.[getColumnLabel(filterColumn)] ===
            GenericDataType.Temporal;
        if (
          (xAxis.type === AxisType.Time || isTemporalCategory) &&
          xAxisColumn
        ) {
          const place = getTimeAxisDrillByValue(
            data,
            Array.isArray(echartOptions.series)
              ? echartOptions.series[seriesIndex]
              : echartOptions.series,
            data
              ? undefined
              : echartRef.current
                  ?.getEchartInstance()
                  ?.convertFromPixel({ seriesIndex }, [
                    eventParams.event.offsetX,
                    eventParams.event.offsetY,
                  ]),
            0,
            isTemporalCategory,
            isTemporalCategory && data === undefined
              ? getCategoryAxisValues(echartRef.current?.getEchartInstance(), 0)
              : undefined,
          );
          const xValue = toWallTime(place);
          const filter = getTemporalBucketDrillByFilter(
            // Persist a real column for legacy charts: Explore populates
            // x_axis on edit, so '__timestamp' would stop resolving there.
            xAxisColumn,
            xValue,
            resolvedTimeGrain,
            getTimeFormatter(
              undefined,
              resolvedTimeGrain,
            )(parseTemporalValue(xValue)),
          );
          if (filter?.grain) {
            xAxisFilters.push(filter);
          }
        } else if (xAxis.type === AxisType.Category && xAxisColumn) {
          // Line/area events carry only the series identity. Resolve their
          // pixel position through the shared category axis, not a data index.
          const rawValue = getTimeAxisDrillByValue(
            data,
            Array.isArray(echartOptions.series)
              ? echartOptions.series[seriesIndex]
              : echartOptions.series,
            data === undefined
              ? echartRef.current
                  ?.getEchartInstance()
                  ?.convertFromPixel({ seriesIndex }, [
                    eventParams.event.offsetX,
                    eventParams.event.offsetY,
                  ])
              : undefined,
            0,
            true,
            data === undefined
              ? getCategoryAxisValues(echartRef.current?.getEchartInstance(), 0)
              : undefined,
          );
          const categoryValue =
            rawValue === undefined ? eventParams.name : rawValue;
          if (
            categoryValue === null ||
            typeof categoryValue === 'string' ||
            typeof categoryValue === 'number' ||
            typeof categoryValue === 'boolean'
          ) {
            xAxisFilters.push({
              col: xAxisColumn,
              op: '==',
              val: categoryValue,
              formattedVal: String(categoryValue),
            });
          }
        }
        onContextMenu(pointerEvent.clientX, pointerEvent.clientY, {
          drillToDetail: drillToDetailFilters,
          crossFilter: getClickCrossFilter(eventParams),
          drillBy: {
            filters: drillByFilters,
            groupbyFieldName: isFirst ? 'groupby' : 'groupby_b',
            adhocFilterFieldName: isFirst ? 'adhoc_filters' : 'adhoc_filters_b',
            ...(xAxisFilters.length > 0 && { xAxisFilters }),
          },
        });
      }
    },
  };

  return (
    <Echart
      refs={refs}
      ref={echartRef}
      height={height}
      width={width}
      echartOptions={echartOptions}
      eventHandlers={eventHandlers}
      vizType={formData.vizType}
    />
  );
}
