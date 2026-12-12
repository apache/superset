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
import { render, screen, waitFor } from 'spec/helpers/testing-library';
import {
  ControlPanelState,
  ControlState,
  CustomControlItem,
} from '@superset-ui/chart-controls';
import waterfallPanel from '../../../plugins/plugin-chart-echarts/src/Waterfall/controlPanel';
import Control from 'src/explore/components/Control';

const sortControl = waterfallPanel.controlPanelSections
  .flatMap(section => section?.controlSetRows ?? [])
  .flat()
  .find(
    (item): item is CustomControlItem =>
      typeof item === 'object' &&
      item !== null &&
      'name' in item &&
      item.name === 'x_axis_sort',
  )!.config;

const datasource = {
  columns: [{ column_name: 'stage' }, { column_name: 'sort_order' }],
};

// Mirror what Explore does on every state change: run the control's
// mapStateToProps against the current form state and render the registered
// control type with the result.
const renderSortControl = (
  metric: string,
  value: string | null,
  setControlValue: jest.Mock,
) => {
  const state = {
    datasource,
    controls: { metric: { value: metric } },
  } as unknown as ControlPanelState;
  const mapped = sortControl.mapStateToProps!(state, {
    value,
  } as ControlState);
  return (
    <Control
      {...mapped}
      type={sortControl.type}
      name="x_axis_sort"
      label="Sort by"
      value={value}
      actions={{ setControlValue }}
    />
  );
};

test('Waterfall Sort by keeps a value that still matches the metric', () => {
  const setControlValue = jest.fn();
  render(renderSortControl('SUM(profit)', 'SUM(profit)', setControlValue));

  expect(screen.getByText('SUM(profit)')).toBeInTheDocument();
  expect(setControlValue).not.toHaveBeenCalled();
});

test('Waterfall Sort by clears the stored value when the metric changes', async () => {
  const setControlValue = jest.fn();
  const { rerender } = render(
    renderSortControl('SUM(profit)', 'SUM(profit)', setControlValue),
  );
  expect(screen.getByText('SUM(profit)')).toBeInTheDocument();

  rerender(renderSortControl('AVG(profit)', 'SUM(profit)', setControlValue));

  await waitFor(() =>
    expect(setControlValue).toHaveBeenCalledWith(
      'x_axis_sort',
      undefined,
      undefined,
      undefined,
    ),
  );
  expect(screen.queryByText('SUM(profit)')).not.toBeInTheDocument();
});

test('Waterfall Sort by leaves an empty value alone', () => {
  const setControlValue = jest.fn();
  render(renderSortControl('SUM(profit)', null, setControlValue));

  expect(setControlValue).not.toHaveBeenCalled();
});
