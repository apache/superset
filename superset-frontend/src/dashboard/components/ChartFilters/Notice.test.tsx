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
import { render, screen, userEvent } from 'spec/helpers/testing-library';
import { setChartFilterOverride } from 'src/dashboard/actions/dashboardState';
import { triggerQuery } from 'src/components/Chart/chartAction';
import ChartFiltersNotice from './Notice';

jest.mock('src/dashboard/actions/dashboardState', () => ({
  setChartFilterOverride: jest.fn(() => ({ type: 'override' })),
}));
jest.mock('src/components/Chart/chartAction', () => ({
  triggerQuery: jest.fn(() => ({ type: 'query' })),
}));

const renderNotice = (chartFilterOverrides: object) =>
  render(<ChartFiltersNotice />, {
    useRedux: true,
    initialState: {
      dashboardState: { chartFilterOverrides },
      sliceEntities: { slices: { 1: { slice_name: 'Visits' } } },
    },
  });

test('stays hidden while every chart follows the dashboard', () => {
  renderNotice({ 1: {} });
  expect(screen.queryByRole('button')).not.toBeInTheDocument();
});

test('counts the charts that differ and resets them all', async () => {
  renderNotice({ 1: { clinic: {}, date: {} }, 2: { date: {} } });
  expect(screen.getByText('2 charts differ from global')).toBeInTheDocument();
  await userEvent.click(
    screen.getByRole('button', { name: 'Reset all to global' }),
  );
  expect(setChartFilterOverride).toHaveBeenCalledTimes(3);
  expect(triggerQuery).toHaveBeenCalledWith(true, 1);
  expect(triggerQuery).toHaveBeenCalledWith(true, 2);
});
