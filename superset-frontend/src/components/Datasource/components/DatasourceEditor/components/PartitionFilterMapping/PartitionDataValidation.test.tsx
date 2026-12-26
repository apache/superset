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

import fetchMock from 'fetch-mock';
import {
  fireEvent,
  render,
  screen,
  userEvent,
  waitFor,
} from 'spec/helpers/testing-library';
import PartitionDataValidation from './PartitionDataValidation';
import type { PartitionDataValidationResult } from './types';

const endpoint = 'glob:*/api/v1/dataset/1/partition_mapping/preview/';
const props = {
  datasetId: 1,
  mappedColumn: 'event_time',
  partitionColumn: 'dt_epoch',
  valueTransform: 'unix_timestamp(:value)',
  isMonotonic: true,
  sampleValues: ['2026-01-15 10:47:23'],
  operator: '>=',
};
afterEach(() => fetchMock.clearHistory().removeRoutes());

const answer = (dataValidation: PartitionDataValidationResult) => ({
  result: { valid: true, data_validation: dataValidation },
});

const MATCHED = answer({
  status: 'matched',
  checked_rows: 150,
  partitions_checked: 3,
});
const NO_DATA = answer({
  status: 'no_data',
  message: 'No rows to check in partition keys 1768431600, 1768435200.',
});

const link = () => screen.getByTestId('partition-check-against-data');
const body = () =>
  JSON.parse(fetchMock.callHistory.lastCall(endpoint)?.options.body as string);

test('one click checks the partitions around the example', async () => {
  fetchMock.post(endpoint, MATCHED);
  render(<PartitionDataValidation {...props} />);
  expect(screen.queryByRole('textbox')).not.toBeInTheDocument();

  await userEvent.click(link());

  expect(
    await screen.findByText('Matched 150 sampled rows in 3 partitions.'),
  ).toBeInTheDocument();
  expect(body()).toMatchObject({
    validation_auto_keys: true,
    sample_values: ['2026-01-15 10:47:23'],
  });
  expect(body()).not.toHaveProperty('validation_partition_values');
  // No keys to ask for when the example's partitions answered.
  expect(
    screen.queryByTestId('partition-check-other-keys'),
  ).not.toBeInTheDocument();
});

test('the link shows the check running', async () => {
  let respond: (value: object) => void = () => {};
  fetchMock.post(
    endpoint,
    () =>
      new Promise(resolve => {
        respond = resolve;
      }),
  );
  render(<PartitionDataValidation {...props} />);

  await userEvent.click(link());

  await waitFor(() => expect(link()).toHaveClass('ant-btn-loading'));
  respond(MATCHED);
  await waitFor(() => expect(link()).not.toHaveClass('ant-btn-loading'));
});

test('a mismatch names its first row, with every row in a tooltip', async () => {
  fetchMock.post(
    endpoint,
    answer({
      status: 'mismatch',
      checked_rows: 50,
      mismatch_count: 12,
      partitions_checked: 1,
      examples: [
        {
          source_value: '2026-01-15 10:47:23',
          stored_key: '1768435200',
          transformed_value: '1768471200',
        },
        {
          source_value: '2026-01-15 11:02:10',
          stored_key: '1768435200',
          transformed_value: '1768474800',
        },
      ],
    }),
  );
  render(<PartitionDataValidation {...props} />);

  await userEvent.click(link());

  const line = await screen.findByText(
    'Mismatch: 2026-01-15 10:47:23 gives 1768471200, but is stored under 1768435200.',
  );
  await userEvent.hover(line);
  expect(
    await screen.findByText('12 of 50 sampled rows differ, including:'),
  ).toBeInTheDocument();
  expect(
    screen.getByText(
      '2026-01-15 11:02:10 gives 1768474800, but is stored under 1768435200.',
    ),
  ).toBeInTheDocument();
});

test('no data offers other keys, which are checked as typed', async () => {
  fetchMock.post(endpoint, NO_DATA);
  render(<PartitionDataValidation {...props} />);

  await userEvent.click(link());
  const line = await screen.findByText('No data in these partitions.');
  await userEvent.hover(line);
  expect(
    await screen.findByText(
      'No rows to check in partition keys 1768431600, 1768435200.',
    ),
  ).toBeInTheDocument();
  await userEvent.click(screen.getByTestId('partition-check-other-keys'));

  const input = screen.getByRole('textbox', {
    name: 'Existing partition keys',
  });
  expect(input).toHaveFocus();
  expect(
    screen.queryByTestId('partition-check-other-keys'),
  ).not.toBeInTheDocument();
  fetchMock.removeRoutes().post(endpoint, MATCHED);
  // Beyond Number's exact range: sent as typed.
  fireEvent.change(input, { target: { value: '9007199254740993' } });
  await userEvent.click(screen.getByTestId('partition-check-keys'));

  expect(
    await screen.findByText('Matched 150 sampled rows in 3 partitions.'),
  ).toBeInTheDocument();
  expect(body().validation_partition_values).toEqual(['9007199254740993']);
  expect(body()).not.toHaveProperty('validation_auto_keys');
});

test('other keys must be one to three whole numbers', async () => {
  fetchMock.post(endpoint, NO_DATA);
  render(<PartitionDataValidation {...props} />);
  await userEvent.click(link());
  await userEvent.click(
    await screen.findByTestId('partition-check-other-keys'),
  );
  const input = screen.getByRole('textbox');
  const button = screen.getByTestId('partition-check-keys');

  expect(button).toBeDisabled();
  // Nothing typed yet is not a mistake to explain.
  expect(
    screen.queryByTestId('partition-validation-disabled'),
  ).not.toBeInTheDocument();
  for (const value of [
    'abc',
    '1,2,3,4',
    '12345678901234567890',
    '9223372036854775808',
  ]) {
    fireEvent.change(input, { target: { value } });
    expect(button).toBeDisabled();
    expect(
      screen.getByTestId('partition-validation-disabled'),
    ).toHaveTextContent('Enter up to three whole-number partition keys.');
  }
  fireEvent.change(input, {
    target: { value: '-9223372036854775808, 9223372036854775807' },
  });
  expect(button).toBeEnabled();
  expect(
    screen.queryByTestId('partition-validation-disabled'),
  ).not.toBeInTheDocument();
});

test.each([
  ['an error answer', { status: 500, body: { message: 'Engine is down.' } }],
  [
    'an inconclusive check',
    answer({ status: 'inconclusive', message: 'Engine is down.' }),
  ],
])('%s reads as a failed check, its reason in a tooltip', async (_, reply) => {
  fetchMock.post(endpoint, reply);
  render(<PartitionDataValidation {...props} />);

  await userEvent.click(link());

  const line = await screen.findByText('The check failed.');
  expect(screen.queryByText(/Matched/)).not.toBeInTheDocument();
  await userEvent.hover(line);
  expect(await screen.findByText('Engine is down.')).toBeInTheDocument();
  // Other keys may read where these could not.
  expect(screen.getByTestId('partition-check-other-keys')).toBeInTheDocument();
});

test('a refused conversion is never reported as matched', async () => {
  fetchMock.post(
    endpoint,
    answer({ status: 'refused', message: 'Filters will not be mirrored.' }),
  );
  render(<PartitionDataValidation {...props} />);

  await userEvent.click(link());

  expect(await screen.findByText('The check failed.')).toBeInTheDocument();
  expect(screen.queryByText(/Matched/)).not.toBeInTheDocument();
  // Other keys cannot change a verdict about the conversion itself.
  expect(
    screen.queryByTestId('partition-check-other-keys'),
  ).not.toBeInTheDocument();
});

test('changing the mapping clears the result and the other keys', async () => {
  fetchMock.post(endpoint, NO_DATA);
  const { rerender } = render(<PartitionDataValidation {...props} />);
  await userEvent.click(link());
  await userEvent.click(
    await screen.findByTestId('partition-check-other-keys'),
  );
  expect(screen.getByRole('textbox')).toBeInTheDocument();

  for (const change of [
    { valueTransform: 'floor(:value/3600)*3600' },
    { mappedColumn: 'other_time' },
    { partitionColumn: 'other_key' },
  ]) {
    rerender(<PartitionDataValidation {...props} {...change} />);
    expect(
      screen.queryByTestId('partition-validation-result'),
    ).not.toBeInTheDocument();
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
  }
  // Nor does going back bring the old verdict back.
  rerender(<PartitionDataValidation {...props} />);
  expect(
    screen.queryByTestId('partition-validation-result'),
  ).not.toBeInTheDocument();
});

test('a late answer cannot describe a changed mapping', async () => {
  let respond: (value: object) => void = () => {};
  fetchMock.post(
    endpoint,
    () =>
      new Promise(resolve => {
        respond = resolve;
      }),
  );
  const { rerender } = render(<PartitionDataValidation {...props} />);
  await userEvent.click(link());
  rerender(<PartitionDataValidation {...props} partitionColumn="other_key" />);

  respond(MATCHED);
  // Let the answer arrive.
  await new Promise(resolve => {
    setTimeout(resolve, 20);
  });

  expect(link()).not.toHaveClass('ant-btn-loading');
  expect(screen.queryByText(/Matched/)).not.toBeInTheDocument();
});
