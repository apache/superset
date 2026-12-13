/*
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

import { Behavior, CategoricalColorScale, ChartProps } from '@superset-ui/core';
import { supersetTheme } from '@apache-superset/core/theme';

const RAW_FORM_DATA = {
  some_field: 1,
};

const RAW_DATASOURCE = {
  column_formats: { test: '%s' },
};

const QUERY_DATA = { data: {} };
const QUERIES_DATA = [QUERY_DATA];
const BEHAVIORS = [Behavior.NativeFilter, Behavior.InteractiveChart];

describe('ChartProps', () => {
  test('exists', () => {
    expect(ChartProps).toBeDefined();
  });
  describe('new ChartProps({})', () => {
    test('returns new instance', () => {
      const props = new ChartProps({
        width: 800,
        height: 600,
        formData: RAW_FORM_DATA,
        queriesData: QUERIES_DATA,
        theme: supersetTheme,
      });
      expect(props).toBeInstanceOf(ChartProps);
    });
    test('processes formData and datasource to convert field names to camelCase', () => {
      const props = new ChartProps({
        width: 800,
        height: 600,
        datasource: RAW_DATASOURCE,
        formData: RAW_FORM_DATA,
        queriesData: QUERIES_DATA,
        theme: supersetTheme,
      });
      expect(props.formData.someField as number).toEqual(1);
      expect(props.datasource.columnFormats).toEqual(
        RAW_DATASOURCE.column_formats,
      );
      expect(props.rawFormData).toEqual(RAW_FORM_DATA);
      expect(props.rawDatasource).toEqual(RAW_DATASOURCE);
    });
  });
  describe('ChartProps.createSelector()', () => {
    const selector = ChartProps.createSelector();
    test('returns a selector function', () => {
      expect(selector).toBeInstanceOf(Function);
    });
    test('selector returns previous chartProps if all input fields do not change', () => {
      const props1 = selector({
        width: 800,
        height: 600,
        datasource: RAW_DATASOURCE,
        formData: RAW_FORM_DATA,
        queriesData: QUERIES_DATA,
        behaviors: BEHAVIORS,
        isRefreshing: false,
        theme: supersetTheme,
      });
      const props2 = selector({
        width: 800,
        height: 600,
        datasource: RAW_DATASOURCE,
        formData: RAW_FORM_DATA,
        queriesData: QUERIES_DATA,
        behaviors: BEHAVIORS,
        isRefreshing: false,
        theme: supersetTheme,
      });
      expect(props1).toBe(props2);
    });
    test('selector returns a new chartProps if the 13th field changes', () => {
      /** this test is here to test for selectors that exceed 12 arguments (
       * isRefreshing is the 13th argument, which is missing TS declarations).
       * See: https://github.com/reduxjs/reselect/issues/378
       */

      const props1 = selector({
        width: 800,
        height: 600,
        datasource: RAW_DATASOURCE,
        formData: RAW_FORM_DATA,
        queriesData: QUERIES_DATA,
        behaviors: BEHAVIORS,
        isRefreshing: false,
        theme: supersetTheme,
      });
      const props2 = selector({
        width: 800,
        height: 600,
        datasource: RAW_DATASOURCE,
        formData: RAW_FORM_DATA,
        queriesData: QUERIES_DATA,
        behaviors: BEHAVIORS,
        isRefreshing: true,
        theme: supersetTheme,
      });
      expect(props1).not.toBe(props2);
    });
    test('selector returns a new chartProps if some input fields change and returns memoized chart props', () => {
      const props1 = selector({
        width: 800,
        height: 600,
        datasource: RAW_DATASOURCE,
        formData: RAW_FORM_DATA,
        queriesData: QUERIES_DATA,
        theme: supersetTheme,
      });
      const props2 = selector({
        width: 800,
        height: 600,
        datasource: RAW_DATASOURCE,
        formData: { new_field: 3 },
        queriesData: QUERIES_DATA,
        theme: supersetTheme,
      });
      const props3 = selector({
        width: 800,
        height: 600,
        datasource: RAW_DATASOURCE,
        formData: RAW_FORM_DATA,
        queriesData: QUERIES_DATA,
        theme: supersetTheme,
      });
      expect(props1).not.toBe(props2);
      expect(props1).toBe(props3);
    });
  });
});

test('preserves an optional shared color scale through construction and selector updates', () => {
  const colorScale = new CategoricalColorScale(['#112233', '#445566']);
  const config = { theme: supersetTheme, colorScale };
  expect(new ChartProps(config).colorScale).toBe(colorScale);
  expect(new ChartProps({ theme: supersetTheme }).colorScale).toBeUndefined();

  const selector = ChartProps.createSelector();
  const first = selector(config);
  expect(first.colorScale).toBe(colorScale);
  expect(selector({ ...config })).toBe(first);

  const replacement = new CategoricalColorScale(['#778899']);
  const next = selector({ ...config, colorScale: replacement });
  expect(next).not.toBe(first);
  expect(next.colorScale).toBe(replacement);
  expect(
    selector({ ...config, colorScale: undefined }).colorScale,
  ).toBeUndefined();
});

test('camelizes chart display labels only at the datasource top level', () => {
  const chartDisplayLabels = {
    '12': { country_name: 'Country', sum__SP_POP_TOTL: 'Population' },
  };
  const datasource = { chart_display_labels: chartDisplayLabels };
  const props = new ChartProps({ datasource, theme: supersetTheme });

  expect(props.datasource.chartDisplayLabels).toBe(chartDisplayLabels);
  expect(props.datasource.chartDisplayLabels?.['12']).toEqual({
    country_name: 'Country',
    sum__SP_POP_TOTL: 'Population',
  });
  expect(props.rawDatasource).toBe(datasource);
});

test.each(['Sales', '', null])(
  'Mixed native axis titles hydrate left/right independently: %s',
  title => {
    const formData = {
      viz_type: 'mixed_timeseries',
      x_axis_title: title,
      y_axis_title: title,
      yAxisTitleSecondary: 'Right axis',
      yAxisIndex: 1,
      yAxisIndexB: 0,
    };
    const props = new ChartProps({
      width: 800,
      height: 600,
      formData,
      theme: supersetTheme,
    });
    expect(props.rawFormData.y_axis_title).toBe(title);
    expect(props.formData.xAxisTitle).toBe(title);
    expect(props.formData.yAxisTitle).toBe(title);
    expect(props.formData.yAxisTitleSecondary).toBe('Right axis');
    expect(props.formData.yAxisIndex).toBe(1);
    expect(props.formData.yAxisIndexB).toBe(0);
  },
);
