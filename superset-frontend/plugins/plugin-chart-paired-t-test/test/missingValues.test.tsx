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
import type { ComponentProps } from 'react';
import type { ChartProps } from '@superset-ui/core';
import { fireEvent, render, screen } from 'spec/helpers/testing-library';
import transformProps from '../src/transformProps';
import PairedTTest from '../src/PairedTTest';

const DAY = 24 * 60 * 60 * 1000;

const toRows = (group: string, values: (number | null)[]) =>
  values.map((value, i) => ({ __timestamp: i * DAY, group, metric: value }));

const renderChart = (rows: Record<string, unknown>[]) => {
  const chartProps = {
    formData: {
      groupby: ['group'],
      metrics: ['metric'],
      significanceLevel: 0.05,
      liftvaluePrecision: '4',
      pvaluePrecision: '6',
    },
    queriesData: [{ data: rows }],
  } as unknown as ChartProps;
  const props = transformProps(chartProps) as unknown as ComponentProps<
    typeof PairedTTest
  >;
  return render(<PairedTTest {...props} />);
};

const cellsOf = (group: string) =>
  Array.from(
    screen.getByText(group).closest('tr')!.querySelectorAll('td'),
    cell => cell.textContent,
  );

const CONTROL = [100, 102, 98, 101, 99, 100, 103, 97];
const TREATMENT = [103, 104, 101, 103, 102, 104, 105];

// Expected p-values and lifts come from scipy.stats.ttest_rel on the seven
// timestamps that both groups have.
test('leaves out a timestamp that has no row in one group', () => {
  renderChart([...toRows('a', CONTROL), ...toRows('b', TREATMENT)]);

  expect(cellsOf('b')).toEqual(['b', '0.000078', '2.7027', 'true']);
});

test('leaves out a timestamp whose metric is null', () => {
  renderChart([...toRows('a', CONTROL), ...toRows('b', [...TREATMENT, null])]);

  expect(cellsOf('b')).toEqual(['b', '0.000078', '2.7027', 'true']);
});

test('leaves out a timestamp that is missing in the control group', () => {
  renderChart([...toRows('a', CONTROL), ...toRows('b', TREATMENT)]);

  fireEvent.click(screen.getByText('b').closest('tr')!);

  expect(cellsOf('a')).toEqual(['a', '0.000078', '-2.6316', 'true']);
});

test('still counts a value of zero', () => {
  renderChart([...toRows('a', CONTROL), ...toRows('b', [...TREATMENT, 0])]);

  expect(cellsOf('b')).toEqual(['b', '0.459799', '-9.7500', 'false']);
});

test('shows no result for groups without a common timestamp', () => {
  renderChart([
    { __timestamp: 0, group: 'a', metric: 10 },
    { __timestamp: DAY, group: 'b', metric: 20 },
  ]);

  expect(cellsOf('b')).toEqual(['b', 'NaN', 'NaN', 'false']);
});
