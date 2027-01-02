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
import { ControlPanelsContainerProps, sharedControls } from '../../src';

const { visibility, default: defaultValue } =
  sharedControls.exclude_incomplete_period;

const isVisible = (xAxis: string, datasource = '1__table') =>
  visibility?.(
    {
      controls: {
        x_axis: {
          value: xAxis,
          options: [
            { column_name: 'ds', is_dttm: true },
            { column_name: 'name', is_dttm: false },
          ],
        },
      },
      form_data: { datasource, viz_type: 'echarts_timeseries_line' },
    } as unknown as ControlPanelsContainerProps,
    { name: 'exclude_incomplete_period', type: 'CheckboxControl' },
  );

test('is off by default so existing charts do not change', () => {
  expect(defaultValue).toBe(false);
});

test('is shown for a temporal x-axis only, like the time grain', () => {
  expect(isVisible('ds')).toBe(true);
  expect(isVisible('name')).toBe(false);
});

test('is hidden for semantic views, which do not support it', () => {
  expect(isVisible('ds', '1__semantic_view')).toBe(false);
});
