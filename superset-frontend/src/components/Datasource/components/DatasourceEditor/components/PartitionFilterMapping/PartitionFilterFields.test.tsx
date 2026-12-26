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
import { useState } from 'react';
import fetchMock from 'fetch-mock';
import {
  fireEvent,
  render,
  screen,
  userEvent,
  waitFor,
  within,
} from 'spec/helpers/testing-library';
import PartitionFilterFields from './PartitionFilterFields';
import type {
  PartitionMappingColumn,
  PartitionMappingDatasource,
  PartitionValueTransformPreset,
} from './types';

const PREVIEW_URL = 'glob:*/api/v1/dataset/1/partition_mapping/preview/';

const EPOCH_DAY =
  'CAST(floor(unix_timestamp(:value) / 86400) * 86400 AS BIGINT)';

const PRESETS: PartitionValueTransformPreset[] = [
  {
    key: 'epoch_seconds_day',
    label: 'Epoch seconds · day',
    expression: EPOCH_DAY,
    monotonic: true,
    temporal_only: true,
  },
  {
    key: 'same_value',
    label: 'Same value',
    expression: ':value',
    monotonic: true,
    temporal_only: false,
  },
];

const COLUMNS: PartitionMappingColumn[] = [
  {
    column_name: 'event_time',
    type: 'TIMESTAMP',
    is_dttm: true,
    partition_value_transform: EPOCH_DAY,
    partition_transform_is_monotonic: true,
  },
  { column_name: 'start_time', type: 'TIMESTAMP', is_dttm: true },
  { column_name: 'dt_epoch', type: 'BIGINT' },
  { column_name: 'country', type: 'TEXT' },
];

const DATASOURCE: PartitionMappingDatasource = {
  id: 1,
  main_dttm_col: 'event_time',
  partition_column: 'dt_epoch',
  partition_mapped_column: null,
  partition_value_transform_presets: PRESETS,
  engine_name: 'Apache Impala',
};

const handlers = () => ({
  onSetUp: jest.fn(),
  onSourceChange: jest.fn(),
  onPresetChange: jest.fn(),
  onCustomExpression: jest.fn(),
  onTransformChange: jest.fn(),
  onMonotonicChange: jest.fn(),
  onPartitionColumnChange: jest.fn(),
  onRemove: jest.fn(),
});

const renderCard = (
  datasource: PartitionMappingDatasource = DATASOURCE,
  columns: PartitionMappingColumn[] = COLUMNS,
  callbacks = handlers(),
) => {
  render(
    <PartitionFilterFields
      datasource={datasource}
      columns={columns}
      allColumns={columns}
      {...callbacks}
    />,
  );
  return callbacks;
};

const VALID = {
  result: {
    valid: true,
    sample_input:
      "event_time >= '2026-01-01 00:00:00' AND event_time < '2026-02-01 00:00:00'",
    emitted_predicate:
      'dt_epoch >= 1767225600 AND dt_epoch <= 1769904000 OR dt_epoch IS NULL',
  },
};

afterEach(() => {
  fetchMock.clearHistory().removeRoutes();
});

test('with no partition column the card is a single set-up link', async () => {
  const callbacks = renderCard({ ...DATASOURCE, partition_column: null });

  expect(screen.getByText('Partition filter')).toBeInTheDocument();
  expect(screen.queryByTestId('partition-filter')).not.toBeInTheDocument();
  await userEvent.click(
    screen.getByRole('button', { name: /Set up partition filter/ }),
  );
  expect(callbacks.onSetUp).toHaveBeenCalled();
});

test('following the default datetime column reads "(default)", and cannot be cleared', () => {
  fetchMock.post(PREVIEW_URL, VALID);
  renderCard();

  const source = screen.getByTestId('partition-filter-source');
  expect(within(source).getByText('event_time')).toBeInTheDocument();
  expect(within(source).getByText('(default)')).toBeInTheDocument();
  // eslint-disable-next-line testing-library/no-node-access
  expect(source.querySelector('.ant-select-clear')).toBeNull();
});

test('an explicit column drops the suffix, and Clear goes back to following', async () => {
  fetchMock.post(PREVIEW_URL, VALID);
  const columns = COLUMNS.map(column =>
    column.column_name === 'event_time'
      ? { column_name: 'event_time', type: 'TIMESTAMP', is_dttm: true }
      : column.column_name === 'start_time'
        ? {
            ...column,
            partition_value_transform: EPOCH_DAY,
            partition_transform_is_monotonic: true,
          }
        : column,
  );
  const callbacks = renderCard(
    { ...DATASOURCE, partition_mapped_column: 'start_time' },
    columns,
  );

  const source = screen.getByTestId('partition-filter-source');
  expect(within(source).queryByText('(default)')).not.toBeInTheDocument();
  await userEvent.hover(source);
  await userEvent.click(
    // eslint-disable-next-line testing-library/no-node-access
    source.querySelector('.ant-select-clear') as HTMLElement,
  );
  expect(callbacks.onSourceChange).toHaveBeenCalledWith(null);
});

test('with no default datetime column to follow, the source asks to be picked', () => {
  renderCard({ ...DATASOURCE, main_dttm_col: null });

  expect(
    screen.getByText('Pick the column charts filter on.'),
  ).toBeInTheDocument();
});

test('the delete icon is named, and works from the keyboard', async () => {
  fetchMock.post(PREVIEW_URL, VALID);
  const callbacks = renderCard();

  const remove = screen.getByRole('button', {
    name: 'Remove partition filter',
  });
  remove.focus();
  await userEvent.keyboard('{Enter}');
  await userEvent.keyboard(' ');
  expect(callbacks.onRemove).toHaveBeenCalledTimes(2);
});

test('the arrows between the selects are decorative', () => {
  fetchMock.post(PREVIEW_URL, VALID);
  renderCard();

  // eslint-disable-next-line testing-library/no-node-access
  const arrows = document.querySelectorAll('[aria-label="arrow-right"]');
  expect(arrows).toHaveLength(0);
});

/** The Convert select's options, in the order its popup lists them. */
const convertOptions = () =>
  Array.from(
    // eslint-disable-next-line testing-library/no-node-access
    document.querySelectorAll(
      '.ant-select-dropdown:not(.ant-select-dropdown-hidden) .ant-select-item-option',
    ),
  ).map(option => option.textContent);

test('"Custom expression…" is a real option, first, that the keyboard reaches', async () => {
  fetchMock.post(PREVIEW_URL, VALID);
  const callbacks = renderCard();

  const convert = screen.getByRole('combobox', { name: 'Convert the value' });
  await userEvent.click(convert);
  await waitFor(() =>
    expect(convertOptions()).toEqual([
      'Custom expression…',
      'Epoch seconds · day',
      'Same value',
    ]),
  );
  // From the preset in use, one step up is Custom, and Enter chooses it --
  // sent with the key codes rc-select reads.
  fireEvent.keyDown(convert, { key: 'ArrowUp', keyCode: 38, which: 38 });
  await waitFor(() =>
    expect(
      // eslint-disable-next-line testing-library/no-node-access
      document.querySelector('.ant-select-item-option-active')?.textContent,
    ).toBe('Custom expression…'),
  );
  fireEvent.keyDown(convert, { key: 'Enter', keyCode: 13, which: 13 });

  expect(callbacks.onCustomExpression).toHaveBeenCalled();
  expect(callbacks.onPresetChange).not.toHaveBeenCalled();
  expect(
    await screen.findByRole('textbox', { name: 'Expression' }),
  ).toBeInTheDocument();
});

test('a source that is not a date is offered no date preset', async () => {
  fetchMock.post(PREVIEW_URL, VALID);
  renderCard({ ...DATASOURCE, partition_mapped_column: 'country' }, [
    ...COLUMNS.filter(column => column.column_name !== 'event_time'),
    { column_name: 'event_time', type: 'TIMESTAMP', is_dttm: true },
    {
      column_name: 'country',
      type: 'TEXT',
      partition_value_transform: ':value',
      partition_transform_is_monotonic: true,
    },
  ]);

  await userEvent.click(
    screen.getByRole('combobox', { name: 'Convert the value' }),
  );
  await waitFor(() =>
    expect(convertOptions()).toEqual(['Custom expression…', 'Same value']),
  );
});

test('a date preset already on a source that is not a date is an error at Convert', () => {
  renderCard({ ...DATASOURCE, partition_mapped_column: 'country' }, [
    { column_name: 'event_time', type: 'TIMESTAMP', is_dttm: true },
    { column_name: 'dt_epoch', type: 'BIGINT' },
    {
      column_name: 'country',
      type: 'TEXT',
      partition_value_transform: EPOCH_DAY,
      partition_transform_is_monotonic: true,
    },
  ]);

  const convert = screen.getByTestId('partition-filter-convert');
  // Still named, so the error has something to be about.
  expect(within(convert).getByText('Epoch seconds · day')).toBeInTheDocument();
  expect(
    screen.getByText(
      "country isn't a date. Use Same value or a custom expression.",
    ),
  ).toBeInTheDocument();
});

test('setting up with no partition column to suggest leaves the row open to pick one', async () => {
  const callbacks = renderCard({ ...DATASOURCE, partition_column: null });

  await userEvent.click(
    screen.getByRole('button', { name: /Set up partition filter/ }),
  );

  expect(callbacks.onSetUp).toHaveBeenCalled();
  expect(screen.getByTestId('partition-filter')).toBeInTheDocument();
  expect(screen.getByText('Pick the partition column.')).toBeInTheDocument();
  const partition = screen.getByRole('combobox', {
    name: 'Also filter partition column',
  });
  expect(partition).toBeEnabled();
  // The source it will follow is already there.
  expect(
    within(screen.getByTestId('partition-filter-source')).getByText(
      'event_time',
    ),
  ).toBeInTheDocument();
});

test('the delete icon shows its tooltip on keyboard focus too', async () => {
  fetchMock.post(PREVIEW_URL, VALID);
  renderCard();

  screen.getByRole('button', { name: 'Remove partition filter' }).focus();

  expect(
    await screen.findByRole('tooltip', { name: 'Remove partition filter' }),
  ).toBeInTheDocument();
});

test('a reason the server gave for refusing the save shows at its field', () => {
  fetchMock.post(PREVIEW_URL, VALID);
  render(
    <PartitionFilterFields
      datasource={DATASOURCE}
      columns={COLUMNS}
      allColumns={COLUMNS}
      serverIssues={[
        { field: 'partition_column', message: 'dt_epoch is gone.' },
      ]}
      {...handlers()}
    />,
  );

  expect(screen.getByText('dt_epoch is gone.')).toBeInTheDocument();
});

test('the example names the engine, the timezone and both bounds', async () => {
  fetchMock.post(PREVIEW_URL, VALID);
  renderCard();

  const example = await screen.findByTestId('partition-filter-example');
  expect(
    within(example).getByText(VALID.result.emitted_predicate),
  ).toBeInTheDocument();
  expect(
    within(example).getByText(VALID.result.sample_input),
  ).toBeInTheDocument();
  expect(within(example).getByText('UTC')).toBeInTheDocument();
  expect(
    within(example).getByText('Works on Apache Impala'),
  ).toBeInTheDocument();
});

test('a dataset timezone is what the example says values are read in', async () => {
  fetchMock.post(PREVIEW_URL, VALID);
  renderCard({
    ...DATASOURCE,
    extra: JSON.stringify({ timezone: 'America/New_York' }),
  });

  const example = await screen.findByTestId('partition-filter-example');
  expect(within(example).getByText('America/New_York')).toBeInTheDocument();
});

test('without "Keeps date order" the example is a single exact match', async () => {
  fetchMock.post(PREVIEW_URL, VALID);
  const columns = COLUMNS.map(column =>
    column.column_name === 'event_time'
      ? {
          ...column,
          partition_value_transform: 'lower(:value)',
          partition_transform_is_monotonic: false,
        }
      : column,
  );
  renderCard(DATASOURCE, columns);

  await waitFor(() => {
    expect(fetchMock.callHistory.calls(PREVIEW_URL)).toHaveLength(1);
  });
  const body = JSON.parse(
    fetchMock.callHistory.lastCall(PREVIEW_URL)?.options.body as string,
  );
  expect(body.operator).toBe('==');
  expect(body.range_end).toBeUndefined();
});

test('no example is requested while the expression cannot work', async () => {
  fetchMock.post(PREVIEW_URL, VALID);
  const columns = COLUMNS.map(column =>
    column.column_name === 'event_time'
      ? { ...column, partition_value_transform: 'unix_timestamp(event_time)' }
      : column,
  );
  renderCard(DATASOURCE, columns);

  expect(
    await screen.findByText('Add :value where the filter value goes.'),
  ).toBeInTheDocument();
  await new Promise(resolve => setTimeout(resolve, 700));
  expect(fetchMock.callHistory.calls(PREVIEW_URL)).toHaveLength(0);
});

test('a superseded example does not overwrite the current one', async () => {
  // Responses come from a live warehouse query and can arrive out of order.
  let releaseFirst: (value: unknown) => void = () => {};
  let call = 0;
  fetchMock.post(PREVIEW_URL, () => {
    call += 1;
    if (call === 1) {
      return new Promise(resolve => {
        releaseFirst = resolve;
      });
    }
    return {
      body: { result: { ...VALID.result, emitted_predicate: 'dt_epoch = 2' } },
    };
  });
  const custom = (transform: string) =>
    COLUMNS.map(column =>
      column.column_name === 'event_time'
        ? {
            ...column,
            partition_value_transform: transform,
            partition_transform_is_monotonic: false,
          }
        : column,
    );
  const callbacks = handlers();
  const { rerender } = render(
    <PartitionFilterFields
      datasource={DATASOURCE}
      columns={custom('first(:value)')}
      allColumns={custom('first(:value)')}
      {...callbacks}
    />,
  );
  await waitFor(() => {
    expect(fetchMock.callHistory.calls(PREVIEW_URL)).toHaveLength(1);
  });

  rerender(
    <PartitionFilterFields
      datasource={DATASOURCE}
      columns={custom('second(:value)')}
      allColumns={custom('second(:value)')}
      {...callbacks}
    />,
  );
  expect(await screen.findByText('dt_epoch = 2')).toBeInTheDocument();

  releaseFirst({
    body: { result: { ...VALID.result, emitted_predicate: 'dt_epoch = 1' } },
  });
  await waitFor(() => {
    expect(screen.queryByText('dt_epoch = 1')).not.toBeInTheDocument();
  });
  expect(screen.getByText('dt_epoch = 2')).toBeInTheDocument();
});

test('a column that is not saved yet says so instead of previewing', async () => {
  fetchMock.post(PREVIEW_URL, VALID);
  renderCard({
    ...DATASOURCE,
    columns: [{ column_name: 'dt_epoch' }, { column_name: 'country' }],
  });

  expect(
    await screen.findByText(
      /Save the dataset to see an example for this column/,
    ),
  ).toBeInTheDocument();
  expect(fetchMock.callHistory.calls(PREVIEW_URL)).toHaveLength(0);
});

test('a failed request offers Retry rather than an error on the expression', async () => {
  fetchMock.post(PREVIEW_URL, { status: 500, body: { message: 'Boom' } });
  renderCard();

  expect(
    await screen.findByRole('button', { name: 'Retry' }),
  ).toBeInTheDocument();
  expect(
    screen.queryByTestId('partition-filter-example'),
  ).not.toBeInTheDocument();
});

test('"Check against data" is offered only for a numeric partition key', async () => {
  fetchMock.post(PREVIEW_URL, VALID);
  const { unmount } = render(
    <PartitionFilterFields
      datasource={DATASOURCE}
      columns={COLUMNS}
      allColumns={COLUMNS}
      {...handlers()}
    />,
  );
  expect(
    await screen.findByTestId('partition-check-against-data'),
  ).toBeInTheDocument();
  unmount();

  const textKey = COLUMNS.map(column =>
    column.column_name === 'dt_epoch' ? { ...column, type: 'STRING' } : column,
  );
  renderCard(DATASOURCE, textKey);
  await screen.findByTestId('partition-filter-example');
  expect(
    screen.queryByTestId('partition-check-against-data'),
  ).not.toBeInTheDocument();
});

test('"Check against data" is not offered while the card has an error', async () => {
  fetchMock.post(PREVIEW_URL, VALID);
  render(
    <PartitionFilterFields
      datasource={DATASOURCE}
      columns={COLUMNS}
      allColumns={COLUMNS}
      serverIssues={[
        { field: 'partition_column', message: 'dt_epoch is gone.' },
      ]}
      {...handlers()}
    />,
  );
  await screen.findByTestId('partition-filter-example');
  expect(
    screen.queryByTestId('partition-check-against-data'),
  ).not.toBeInTheDocument();
});

test('"Check against data" is not offered when the conversion fails', async () => {
  fetchMock.post(PREVIEW_URL, {
    result: { valid: false, reason: 'engine', error: "Impala can't run this." },
  });
  renderCard();
  expect(await screen.findByText("Impala can't run this.")).toBeInTheDocument();
  expect(
    screen.queryByTestId('partition-check-against-data'),
  ).not.toBeInTheDocument();
});

test('a mismatch shows in the card without blocking the save', async () => {
  fetchMock.post(PREVIEW_URL, ({ options }) =>
    JSON.parse(options.body as string).validation_auto_keys
      ? {
          result: {
            ...VALID.result,
            data_validation: {
              status: 'mismatch',
              checked_rows: 50,
              mismatch_count: 50,
              examples: [
                {
                  source_value: '2026-01-15 10:47:23',
                  stored_key: '1768435200',
                  transformed_value: '1768471200',
                },
              ],
            },
          },
        }
      : VALID,
  );
  const onIssuesChange = jest.fn();
  render(
    <PartitionFilterFields
      datasource={DATASOURCE}
      columns={COLUMNS}
      allColumns={COLUMNS}
      onIssuesChange={onIssuesChange}
      {...handlers()}
    />,
  );

  await userEvent.click(
    await screen.findByTestId('partition-check-against-data'),
  );

  expect(
    await screen.findByText(
      'Mismatch: 2026-01-15 10:47:23 gives 1768471200, but is stored under 1768435200.',
    ),
  ).toBeInTheDocument();
  expect(onIssuesChange).not.toHaveBeenCalledWith(
    expect.arrayContaining([expect.anything()]),
  );
});

test('typing an expression keeps every keystroke through the commit round trip', async () => {
  // The editor echoes a commit back several renders later; an input driven
  // straight off the prop would drop what was typed in the meantime.
  fetchMock.post(PREVIEW_URL, VALID);
  function Harness() {
    const [columns, setColumns] = useState<PartitionMappingColumn[]>(
      COLUMNS.map(column =>
        column.column_name === 'event_time'
          ? {
              ...column,
              partition_value_transform: 'x(:value)',
              partition_transform_is_monotonic: false,
            }
          : column,
      ),
    );
    return (
      <PartitionFilterFields
        datasource={DATASOURCE}
        columns={columns}
        allColumns={columns}
        {...handlers()}
        onTransformChange={transform =>
          setColumns(previous =>
            previous.map(column =>
              column.column_name === 'event_time'
                ? { ...column, partition_value_transform: transform }
                : column,
            ),
          )
        }
      />
    );
  }
  render(<Harness />);

  const input = screen.getByTestId('partition-filter-expression');
  await userEvent.clear(input);
  await userEvent.type(input, 'lower(:value)');
  fireEvent.blur(input);

  await waitFor(() => {
    expect(input).toHaveValue('lower(:value)');
  });
});

test('a calculated column charts filter on is not reported as missing', () => {
  fetchMock.post(PREVIEW_URL, VALID);
  const calculated = {
    column_name: 'calc_time',
    type: 'TIMESTAMP',
    is_dttm: true,
  };
  render(
    <PartitionFilterFields
      datasource={{ ...DATASOURCE, partition_mapped_column: 'calc_time' }}
      columns={COLUMNS}
      allColumns={[...COLUMNS, calculated]}
      {...handlers()}
    />,
  );

  expect(screen.queryByText(/isn't a column in this dataset/)).toBeNull();
});
