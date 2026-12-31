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
/* eslint-disable react/sort-prop-types */
import * as d3 from 'd3v3';
import { getSequentialSchemeRegistry } from '@superset-ui/core';

import parcoords from './vendor/parcoords/d3.parcoords';
import divgrid from './vendor/parcoords/divgrid';

type BrushExtents = Record<string, unknown[]>;

interface ParcoordChart {
  width(w: number): ParcoordChart;
  height(h: number): ParcoordChart;
  color(c: Function): ParcoordChart;
  alpha(a: number): ParcoordChart;
  composite(c: string): ParcoordChart;
  data(d: Record<string, unknown>[]): ParcoordChart;
  dimensions(cols: string[]): ParcoordChart;
  types(t: Record<string, string>): ParcoordChart;
  render(): ParcoordChart;
  createAxes(): ParcoordChart;
  shadows(): ParcoordChart;
  reorderable(): ParcoordChart;
  brushMode(mode: string): ParcoordChart;
  brushExtents(extents?: BrushExtents): BrushExtents;
  highlight(d: Record<string, unknown>[]): void;
  unhighlight(): void;
  on(event: string, callback: Function): void;
}

interface ParallelCoordinatesProps {
  data: Record<string, unknown>[];
  width: number;
  height: number;
  colorMetric: string;
  defaultLineColor: string;
  includeSeries: boolean;
  isDarkMode: boolean;
  linearColorScheme: string;
  metrics: string[];
  series: string;
  showDatatable: boolean;
}

const renderStates = new WeakMap<
  HTMLElement,
  {
    chart: ParcoordChart;
    data: Record<string, unknown>[];
    cols: string[];
    effHeight: number;
  }
>();

function ParallelCoordinates(
  element: HTMLElement,
  props: ParallelCoordinatesProps,
) {
  const {
    data,
    width,
    height,
    colorMetric,
    defaultLineColor,
    includeSeries,
    isDarkMode,
    linearColorScheme,
    metrics,
    series,
    showDatatable,
  } = props;

  const cols = includeSeries ? [series].concat(metrics) : metrics;

  const ttypes: Record<string, string> = {};
  ttypes[series] = 'string';
  metrics.forEach(v => {
    ttypes[v] = 'number';
  });

  const colorScale = colorMetric
    ? getSequentialSchemeRegistry()
        .get(linearColorScheme)
        ?.createLinearScale(
          d3.extent(
            data,
            (d: Record<string, unknown>) => d[colorMetric] as number,
          ),
        )
    : null;

  const brightenForDarkMode = (colorStr: string): string => {
    const hsl = d3.hsl(colorStr);
    if (hsl.l < 0.5) {
      hsl.l = Math.min(1, hsl.l + 0.4);
      return hsl.toString();
    }
    return colorStr;
  };

  const color = (d: Record<string, unknown>): string => {
    if (!colorScale) {
      return defaultLineColor;
    }
    const baseColor = (colorScale as Function)(d[colorMetric]) as string;
    return isDarkMode ? brightenForDarkMode(baseColor) : baseColor;
  };

  const container = d3
    .select(element)
    .classed('superset-legacy-chart-parallel-coordinates', true);
  container.selectAll('*').remove();
  const effHeight = showDatatable ? height / 2 : height;

  const previous = renderStates.get(element);
  const brushExtents: BrushExtents =
    previous &&
    previous.data === data &&
    previous.cols.length === cols.length &&
    previous.cols.every((col, i) => col === cols[i])
      ? previous.chart.brushExtents()
      : {};
  if (includeSeries && previous?.effHeight !== effHeight) {
    delete brushExtents[series];
  }

  const div = container
    .append('div')
    .style('height', `${effHeight}px`)
    .classed('parcoords', true);

  const chart = (parcoords()(div.node()) as unknown as ParcoordChart)
    .width(width)
    .color(color)
    .alpha(0.5)
    .composite(isDarkMode ? 'screen' : 'darken')
    .height(effHeight)
    .data(data)
    .dimensions(cols)
    .types(ttypes)
    .render()
    .createAxes()
    .shadows()
    .reorderable()
    .brushMode('1D-axes');

  if (showDatatable) {
    // create data table, row hover highlighting
    const grid = divgrid();
    container
      .append('div')
      .style('height', `${effHeight}px`)
      .datum(data)
      .call(grid)
      .classed('parcoords grid', true)
      .selectAll('.row')
      .on({
        mouseover(d: Record<string, unknown>) {
          chart.highlight([d]);
        },
        mouseout: chart.unhighlight,
      });
    // update data table on brush event
    chart.on('brush', (d: Record<string, unknown>[]) => {
      d3.select('.grid')
        .datum(d)
        .call(grid)
        .selectAll('.row')
        .on({
          mouseover(dd: Record<string, unknown>) {
            chart.highlight([dd]);
          },
          mouseout: chart.unhighlight,
        });
    });
  }

  if (Object.keys(brushExtents).length > 0) {
    chart.brushExtents(brushExtents);
  }
  renderStates.set(element, { chart, data, cols, effHeight });
}

ParallelCoordinates.displayName = 'ParallelCoordinates';

export default ParallelCoordinates;
