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
  createStore,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
  userEvent,
  selectOption,
} from 'spec/helpers/testing-library';
import reducerIndex from 'spec/helpers/reducerIndex';
import { isFeatureEnabled, FeatureFlag } from '@superset-ui/core';
import type { DatasetObject } from 'src/features/datasets/types';
import DatasourceEditor from '..';
import type { PartitionValueTransformPreset } from '../components/PartitionFilterMapping/types';
import {
  createProps,
  DATASOURCE_ENDPOINT,
  setupDatasourceEditorMocks,
  cleanupAsyncOperations,
  dismissDatasourceWarning,
  type DatasourceEditorProps,
} from './DatasourceEditor.test.utils';

jest.mock('@superset-ui/core', () => ({
  ...jest.requireActual('@superset-ui/core'),
  isFeatureEnabled: jest.fn(),
}));

const PREVIEW_URL = 'glob:*/api/v1/dataset/*/partition_mapping/preview/';

type EditorColumn = DatasetObject['columns'][number] & {
  partition_value_transform?: string | null;
  partition_transform_is_monotonic?: boolean;
};

type EditorDatasource = DatasetObject & {
  partition_column?: string | null;
  partition_mapped_column?: string | null;
  partition_value_transform_presets?: PartitionValueTransformPreset[];
  supports_partition_filter_mapping?: boolean;
  engine_name?: string;
};

const EPOCH_DAY =
  'CAST(floor(unix_timestamp(CAST(:value AS TIMESTAMP)) / 86400) * 86400 AS BIGINT)';

const PRESETS: PartitionValueTransformPreset[] = [
  {
    key: 'epoch_seconds_day',
    label: 'Epoch seconds · day',
    expression: EPOCH_DAY,
    monotonic: true,
    temporal_only: true,
  },
  {
    key: 'date_string',
    label: 'Date string (yyyy-MM-dd)',
    expression: "date_format(CAST(:value AS TIMESTAMP), 'yyyy-MM-dd')",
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

/** The saved columns from the editor's most recent `onChange`. */
const lastSavedColumns = (props: DatasourceEditorProps): EditorColumn[] => {
  const { calls } = props.onChange.mock;
  return calls[calls.length - 1][0].columns as EditorColumn[];
};

/** The dataset from the editor's most recent `onChange`. */
const lastSaved = (props: DatasourceEditorProps) =>
  props.onChange.mock.lastCall?.[0] as EditorDatasource;

const columnNamed = (columns: EditorColumn[], name: string) =>
  columns.find(column => column.column_name === name);

/** What DatasourceModal disables Save on. */
const lastValidationErrors = (props: DatasourceEditorProps): string[] => {
  const { calls } = props.onChange.mock;
  return (calls[calls.length - 1][1] ?? []) as string[];
};

/** Save's tooltip line while the partition filter card shows an error. */
const FIX_TO_SAVE = 'Fix the partition filter to save.';

/** Only the column conversions, so a comparison ignores everything else. */
const conversions = (columns: EditorColumn[]) =>
  Object.fromEntries(
    columns
      .filter(
        column =>
          column.partition_value_transform ||
          column.partition_transform_is_monotonic,
      )
      .map(column => [
        column.column_name,
        [
          column.partition_value_transform,
          Boolean(column.partition_transform_is_monotonic),
        ],
      ]),
  );

const INGEST_TIME = {
  id: 99,
  type: 'DATETIME',
  filterable: true,
  is_dttm: true,
  is_active: true,
  expression: '',
  groupby: true,
  column_name: 'ingest_time',
} as EditorColumn;

/**
 * A Hive-like dataset: `ds` is the default datetime column, `num` (BIGINT)
 * is the partition column, and the filter follows `ds` with "Epoch seconds ·
 * day" unless `overrides` say otherwise.
 */
const configuredProps = (
  overrides: Partial<EditorDatasource> = {},
  transform: string | null = EPOCH_DAY,
  isMonotonic = true,
) => {
  const props = createProps();
  const datasource = props.datasource as EditorDatasource;
  datasource.supports_partition_filter_mapping = true;
  datasource.partition_value_transform_presets = PRESETS;
  datasource.engine_name = 'Apache Hive';
  datasource.main_dttm_col = 'ds';
  datasource.partition_column = 'num';
  datasource.partition_mapped_column = null;
  (datasource.columns as EditorColumn[]).push({ ...INGEST_TIME });
  Object.assign(datasource, overrides);
  const mapped =
    datasource.partition_mapped_column || datasource.main_dttm_col || 'ds';
  const column = columnNamed(datasource.columns as EditorColumn[], mapped);
  if (column && datasource.partition_column) {
    column.partition_value_transform = transform;
    column.partition_transform_is_monotonic = isMonotonic;
  }
  return props;
};

const renderEditor = async (props: DatasourceEditorProps) => {
  const store = createStore(
    { common: { currencies: ['USD', 'GBP', 'EUR'] } },
    reducerIndex,
  );
  render(<DatasourceEditor {...props} />, { store, useRouter: true });
  await dismissDatasourceWarning();
  await userEvent.click(await screen.findByTestId('collection-tab-Columns'));
  await screen.findByTestId('default-column-settings');
};

const card = () => screen.getByTestId('partition-filter');

/** The card's one-line notice of the last change, with its way back. */
const notice = () => screen.queryByTestId('partition-filter-notice');

/** `selectOption`, for a test that has already opened another select. */
const selectInLatest = async (option: string, selectName: string) => {
  await userEvent.click(screen.getByRole('combobox', { name: selectName }));
  const latest = () => {
    // eslint-disable-next-line testing-library/no-node-access
    const lists = document.querySelectorAll('.ant-select-dropdown-list');
    return lists[lists.length - 1] as HTMLElement;
  };
  await userEvent.click(
    await waitFor(() => within(latest()).getByText(option)),
  );
};

beforeEach(() => {
  fetchMock.get(DATASOURCE_ENDPOINT, [], { name: DATASOURCE_ENDPOINT });
  setupDatasourceEditorMocks();
  fetchMock.post(
    PREVIEW_URL,
    {
      result: {
        valid: true,
        sample_input:
          "ds >= '2026-01-01 00:00:00' AND ds < '2026-02-01 00:00:00'",
        emitted_predicate:
          'num >= 1767225600 AND num <= 1769904000 OR num IS NULL',
      },
    },
    { name: PREVIEW_URL },
  );
  // Only this flag: a blanket `true` also turns on advanced data types and
  // dataset folders, which change the DOM these tests read.
  jest
    .mocked(isFeatureEnabled)
    .mockImplementation(flag => flag === FeatureFlag.PartitionFilterMapping);
});

afterEach(async () => {
  await cleanupAsyncOperations();
  fetchMock.clearHistory().removeRoutes();
  jest.mocked(isFeatureEnabled).mockReset();
});

test('setting up pre-fills the whole filter so it works straight away', async () => {
  const props = configuredProps({ partition_column: null }, null);
  await renderEditor(props);

  await userEvent.click(screen.getByTestId('partition-filter-set-up'));

  // Follows the default datetime column; `num` is the first non-temporal
  // integer column; a BIGINT key gets the epoch preset, which keeps order.
  await waitFor(() => {
    expect(lastSaved(props)).toMatchObject({
      partition_column: 'num',
      partition_mapped_column: null,
    });
  });
  expect(conversions(lastSavedColumns(props))).toEqual({
    ds: [EPOCH_DAY, true],
  });
  // The row appearing is the feedback.
  expect(notice()).not.toBeInTheDocument();
  expect(
    within(card()).getByRole('combobox', { name: 'When charts filter on' }),
  ).toBeInTheDocument();
  expect(within(card()).getByText('(default)')).toBeInTheDocument();
  expect(within(card()).getByText('Epoch seconds · day')).toBeInTheDocument();
});

test('the example shows the predicate the backend emits, from one range request', async () => {
  const props = configuredProps();
  await renderEditor(props);

  const example = await screen.findByTestId('partition-filter-example');
  expect(
    within(example).getByText(
      'num >= 1767225600 AND num <= 1769904000 OR num IS NULL',
    ),
  ).toBeInTheDocument();
  expect(within(example).getByText('Works on Apache Hive')).toBeInTheDocument();
  expect(within(example).getByText('UTC')).toBeInTheDocument();
  const body = JSON.parse(
    fetchMock.callHistory.lastCall(PREVIEW_URL)?.options.body as string,
  );
  expect(body).toMatchObject({
    mapped_column: 'ds',
    partition_column: 'num',
    value_transform: EPOCH_DAY,
    sample_values: ['2026-01-01 00:00:00'],
    range_end: '2026-02-01 00:00:00',
    is_monotonic: true,
  });
});

test('remove clears everything, and Undo restores exactly what was there', async () => {
  // An explicit column with a custom expression and no ordering flag: every
  // part of the filter is something the snapshot has to bring back.
  const props = configuredProps(
    { partition_mapped_column: 'state' },
    'lower(:value)',
    false,
  );
  await renderEditor(props);

  await userEvent.click(screen.getByTestId('partition-filter-remove'));

  await waitFor(() => {
    expect(lastSaved(props)).toMatchObject({
      partition_column: null,
      partition_mapped_column: null,
    });
  });
  expect(conversions(lastSavedColumns(props))).toEqual({});
  expect(screen.getByTestId('partition-filter-set-up')).toBeInTheDocument();
  expect(screen.getAllByRole('status')).toContain(notice());
  expect(notice()).toHaveTextContent('Partition filter removed.');

  await userEvent.click(
    within(notice()!).getByRole('button', { name: 'Undo' }),
  );

  await waitFor(() => {
    expect(lastSaved(props)).toMatchObject({
      partition_column: 'num',
      partition_mapped_column: 'state',
    });
  });
  expect(conversions(lastSavedColumns(props))).toEqual({
    state: ['lower(:value)', false],
  });
  expect(notice()).not.toBeInTheDocument();
});

test('Undo goes once the filter is set up again', async () => {
  // It describes the filter that was removed, not the one on screen.
  await renderEditor(configuredProps());

  await userEvent.click(screen.getByTestId('partition-filter-remove'));
  expect(notice()).toHaveTextContent('Partition filter removed.');

  await userEvent.click(screen.getByTestId('partition-filter-set-up'));

  expect(notice()).not.toBeInTheDocument();
});

test('remove never falls back to the default datetime column', async () => {
  const props = configuredProps({ partition_mapped_column: 'ingest_time' });
  await renderEditor(props);

  await userEvent.click(screen.getByTestId('partition-filter-remove'));

  await waitFor(() => {
    expect(lastSaved(props).partition_column).toBeNull();
  });
  // Nothing on `ds`, the default datetime column, and no half-removed card.
  expect(conversions(lastSavedColumns(props))).toEqual({});
  expect(screen.queryByTestId('partition-filter')).not.toBeInTheDocument();
});

test('clearing the partition column removes the filter like the delete icon', async () => {
  const props = configuredProps();
  await renderEditor(props);

  const select = within(card()).getByRole('combobox', {
    name: 'Also filter partition column',
  });
  await userEvent.hover(select);
  await userEvent.click(
    // eslint-disable-next-line testing-library/no-node-access
    select.closest('.ant-select')!.querySelector('.ant-select-clear')!,
  );

  await waitFor(() => {
    expect(lastSaved(props).partition_column).toBeNull();
  });
  expect(conversions(lastSavedColumns(props))).toEqual({});
  expect(notice()).toHaveTextContent('Partition filter removed.');
});

test('A -> B -> A restores the original filter exactly', async () => {
  const props = configuredProps();
  await renderEditor(props);

  await selectOption('ingest_time', 'When charts filter on');
  await waitFor(() => {
    expect(lastSaved(props).partition_mapped_column).toBe('ingest_time');
  });
  // The conversion travelled with the column.
  expect(conversions(lastSavedColumns(props))).toEqual({
    ingest_time: [EPOCH_DAY, true],
  });
  expect(within(card()).queryByText('(default)')).not.toBeInTheDocument();

  await selectOption('ds', 'When charts filter on');
  await waitFor(() => {
    expect(lastSaved(props).partition_mapped_column).toBeNull();
  });
  expect(conversions(lastSavedColumns(props))).toEqual({
    ds: [EPOCH_DAY, true],
  });
  expect(within(card()).getByText('(default)')).toBeInTheDocument();
});

test('each column select leaves out the column picked on the other side', async () => {
  await renderEditor(configuredProps());

  await userEvent.click(
    within(card()).getByRole('combobox', { name: 'When charts filter on' }),
  );
  // eslint-disable-next-line testing-library/no-node-access
  let list = document.querySelector('.ant-select-dropdown-list') as HTMLElement;
  expect(within(list).queryByText('num')).not.toBeInTheDocument();
  expect(within(list).getByText('state')).toBeInTheDocument();
  await userEvent.keyboard('{Escape}');

  await userEvent.click(
    within(card()).getByRole('combobox', {
      name: 'Also filter partition column',
    }),
  );
  await waitFor(() => {
    // eslint-disable-next-line testing-library/no-node-access
    const lists = document.querySelectorAll('.ant-select-dropdown-list');
    list = lists[lists.length - 1] as HTMLElement;
    expect(within(list).getByText('state')).toBeInTheDocument();
  });
  expect(within(list).queryByText('ds')).not.toBeInTheDocument();
});

test('a default datetime change is announced, and Keep pins the old column', async () => {
  const props = configuredProps();
  await renderEditor(props);

  await selectOption('ingest_time', 'Default datetime column');

  await waitFor(() => {
    expect(conversions(lastSavedColumns(props))).toEqual({
      ingest_time: [EPOCH_DAY, true],
    });
  });
  expect(lastSaved(props).partition_mapped_column).toBeNull();
  // No confirm dialog: one line in the card.
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  const changed = within(card()).getByTestId('partition-filter-notice');
  expect(changed).toHaveTextContent(
    'Default datetime column changed, so the partition filter now uses ingest_time.',
  );

  await userEvent.click(
    within(changed).getByRole('button', { name: 'Keep ds' }),
  );

  await waitFor(() => {
    expect(lastSaved(props).partition_mapped_column).toBe('ds');
  });
  expect(conversions(lastSavedColumns(props))).toEqual({
    ds: [EPOCH_DAY, true],
  });
  expect(notice()).not.toBeInTheDocument();
});

test('a filter pinned to a column ignores the default datetime column', async () => {
  const props = configuredProps({ partition_mapped_column: 'state' }, ':value');
  await renderEditor(props);

  await selectOption('ingest_time', 'Default datetime column');

  await waitFor(() => {
    expect(lastSaved(props).main_dttm_col).toBe('ingest_time');
  });
  expect(conversions(lastSavedColumns(props))).toEqual({
    state: [':value', true],
  });
  expect(notice()).not.toBeInTheDocument();
});

test('a stored transform matching a preset reopens under its name', async () => {
  await renderEditor(
    configuredProps(
      {},
      `  ${EPOCH_DAY.toLowerCase().replace(/ \/ /, '   /   ')}  `,
    ),
  );

  expect(within(card()).getByText('Epoch seconds · day')).toBeInTheDocument();
  expect(
    screen.queryByTestId('partition-filter-expression'),
  ).not.toBeInTheDocument();
});

test('anything else reopens as a custom expression showing its SQL', async () => {
  await renderEditor(configuredProps({}, 'unix_timestamp(:value) + 0', true));

  expect(within(card()).getByText('Custom expression…')).toBeInTheDocument();
  expect(screen.getByTestId('partition-filter-expression')).toHaveValue(
    'unix_timestamp(:value) + 0',
  );
  expect(screen.getByTestId('partition-filter-keeps-order')).toBeChecked();
});

test("choosing Custom keeps the preset's SQL and unticks Keeps date order", async () => {
  const props = configuredProps();
  await renderEditor(props);

  await selectOption('Custom expression…', 'Convert the value');

  await waitFor(() => {
    expect(conversions(lastSavedColumns(props))).toEqual({
      ds: [EPOCH_DAY, false],
    });
  });
  expect(screen.getByTestId('partition-filter-expression')).toHaveValue(
    EPOCH_DAY,
  );
  expect(screen.getByTestId('partition-filter-keeps-order')).not.toBeChecked();
  expect(
    screen.getByText(
      'Only exact-match filters are sped up. Tick "Keeps date order" to include date ranges.',
    ),
  ).toBeInTheDocument();
});

test('a ticked Keeps date order survives editing the expression', async () => {
  const props = configuredProps({}, 'unix_timestamp(:value) + 0', false);
  await renderEditor(props);

  await userEvent.click(screen.getByTestId('partition-filter-keeps-order'));
  const input = screen.getByTestId('partition-filter-expression');
  await userEvent.clear(input);
  await userEvent.type(input, 'floor(unix_timestamp(:value) / 3600)');
  await userEvent.tab();

  await waitFor(() => {
    expect(conversions(lastSavedColumns(props))).toEqual({
      ds: ['floor(unix_timestamp(:value) / 3600)', true],
    });
  });
  expect(screen.getByTestId('partition-filter-keeps-order')).toBeChecked();
});

test('choosing a preset writes its SQL and declares date order', async () => {
  const props = configuredProps({}, 'lower(:value)', false);
  await renderEditor(props);

  await selectOption('Date string (yyyy-MM-dd)', 'Convert the value');

  await waitFor(() => {
    expect(conversions(lastSavedColumns(props))).toEqual({
      ds: [PRESETS[1].expression, true],
    });
  });
});

test.each([
  ["unix_timestamp('{{ ds }}')", "Jinja isn't supported here."],
  ['unix_timestamp(ds)', 'Add :value where the filter value goes.'],
])(
  'an expression the editor can judge shows its error inline (%s)',
  async (expression, message) => {
    await renderEditor(configuredProps({}, expression, false));

    expect(await screen.findByText(message)).toBeInTheDocument();
    expect(
      screen.queryByTestId('partition-filter-example'),
    ).not.toBeInTheDocument();
  },
);

test("the database's verdict on an expression shows inline, with no example", async () => {
  fetchMock.removeRoute(PREVIEW_URL);
  fetchMock.post(PREVIEW_URL, {
    result: {
      valid: false,
      reason: 'engine',
      error: 'Invalid function extrct',
    },
  });
  await renderEditor(configuredProps({}, 'extrct(epoch from :value)', true));

  expect(
    await screen.findByText('Invalid function extrct'),
  ).toBeInTheDocument();
  expect(
    screen.queryByTestId('partition-filter-example'),
  ).not.toBeInTheDocument();
});

test('a rate-limited example says it is paused', async () => {
  fetchMock.removeRoute(PREVIEW_URL);
  fetchMock.post(PREVIEW_URL, {
    status: 429,
    body: { message: 'Too many preview requests' },
  });
  await renderEditor(configuredProps());

  expect(
    await screen.findByText('Example paused. It updates again in a moment.'),
  ).toBeInTheDocument();
});

test('a date preset on a column that is not a date blocks the save from the start', async () => {
  // As stored before the editor refused one: the dataset opens unsaveable,
  // and says why at Convert rather than in the form-level alert too.
  const props = configuredProps({ partition_mapped_column: 'state' });
  await renderEditor(props);

  const message = "state isn't a date. Use Same value or a custom expression.";
  expect(within(card()).getByText(message)).toBeInTheDocument();
  expect(
    screen.queryByTestId('partition-filter-example'),
  ).not.toBeInTheDocument();
  await waitFor(() => {
    expect(lastValidationErrors(props)).toEqual([FIX_TO_SAVE]);
  });
  expect(screen.getAllByText(message)).toHaveLength(1);

  // "Same value" is the way out.
  await selectOption('Same value', 'Convert the value');
  await waitFor(() => {
    expect(lastValidationErrors(props)).toEqual([]);
  });
});

test('moving a date preset onto a column that is not a date blocks the save', async () => {
  const props = configuredProps();
  await renderEditor(props);

  await selectOption('state', 'When charts filter on');

  await waitFor(() => {
    expect(lastValidationErrors(props)).toEqual([FIX_TO_SAVE]);
  });
});

test('setting up with no partition column to suggest adds nothing until one is picked', async () => {
  // No name that reads as a partition and no integer column to guess from.
  const props = configuredProps({ partition_column: null }, null);
  props.datasource.columns = props.datasource.columns.filter(
    column => !/INT|NUM|DEC|FLOAT|DOUBLE/i.test(column.type ?? ''),
  );
  await renderEditor(props);

  await userEvent.click(screen.getByTestId('partition-filter-set-up'));

  expect(
    within(card()).getByText('Pick the partition column.'),
  ).toBeInTheDocument();
  expect(within(card()).getByText('(default)')).toBeInTheDocument();

  // A text key: the conversion its type suggests, and now it is added.
  await selectOption('state', 'Also filter partition column');

  await waitFor(() => {
    expect(lastSaved(props)).toMatchObject({
      partition_column: 'state',
      partition_mapped_column: null,
    });
  });
  expect(conversions(lastSavedColumns(props))).toEqual({
    ds: ["date_format(CAST(:value AS TIMESTAMP), 'yyyy-MM-dd')", true],
  });
  expect(
    within(card()).queryByText('Pick the partition column.'),
  ).not.toBeInTheDocument();
});

test('deleting a filter still waiting for its partition column closes the row', async () => {
  const props = configuredProps({ partition_column: null }, null);
  props.datasource.columns = props.datasource.columns.filter(
    column => !/INT|NUM|DEC|FLOAT|DOUBLE/i.test(column.type ?? ''),
  );
  await renderEditor(props);

  await userEvent.click(screen.getByTestId('partition-filter-set-up'));
  // Choices made while it waits, so there is something for delete to clear.
  await selectOption('ingest_time', 'When charts filter on');
  await selectInLatest('Same value', 'Convert the value');
  await waitFor(() => {
    expect(conversions(lastSavedColumns(props))).toEqual({
      ingest_time: [':value', true],
    });
  });

  await userEvent.click(screen.getByTestId('partition-filter-remove'));

  // Back to the empty card, as after any other remove. It was never added,
  // so there is nothing to undo.
  expect(screen.queryByTestId('partition-filter')).not.toBeInTheDocument();
  expect(screen.getByTestId('partition-filter-set-up')).toBeInTheDocument();
  expect(notice()).not.toBeInTheDocument();
  await waitFor(() => {
    expect(lastSaved(props)).toMatchObject({
      partition_column: null,
      partition_mapped_column: null,
    });
  });
  expect(conversions(lastSavedColumns(props))).toEqual({});

  // Set up again starts over, following the default datetime column.
  await userEvent.click(screen.getByTestId('partition-filter-set-up'));
  expect(
    within(card()).getByText('Pick the partition column.'),
  ).toBeInTheDocument();
  expect(within(card()).getByText('(default)')).toBeInTheDocument();
});

test('Keep goes with the next edit to the filter', async () => {
  // Keep is about the column the filter left; once the filter is edited it
  // would overwrite that edit, so the line goes.
  const props = configuredProps();
  await renderEditor(props);

  await selectOption('ingest_time', 'Default datetime column');
  expect(notice()).toHaveTextContent('Keep ds');

  await selectInLatest('Same value', 'Convert the value');

  await waitFor(() => {
    expect(conversions(lastSavedColumns(props))).toEqual({
      ingest_time: [':value', true],
    });
  });
  expect(notice()).not.toBeInTheDocument();
  expect(lastSaved(props).partition_mapped_column).toBeNull();
});

test('Jinja is reported once, at the expression', async () => {
  const props = configuredProps({}, '{{ ds }} + :value');
  await renderEditor(props);
  await userEvent.click(screen.getByTestId('partition-filter-keeps-order'));

  const message = "Jinja isn't supported here.";
  await waitFor(() => {
    expect(lastValidationErrors(props)).toEqual([FIX_TO_SAVE]);
  });
  expect(screen.getAllByText(message)).toHaveLength(1);
});

test('the table tags both columns, and their row expand points at the card', async () => {
  await renderEditor(configuredProps());

  expect(await screen.findByTestId('partition-tag')).toHaveTextContent(
    'Partition',
  );
  expect(screen.getByTestId('mapped-tag')).toHaveTextContent('Mapped');
  // The muted row treatment is gone: the partition column is an ordinary,
  // visible column.
  // eslint-disable-next-line testing-library/no-node-access
  expect(document.querySelector('.partition-column-row')).toBeNull();

  await userEvent.type(
    screen.getByPlaceholderText('Search columns by name'),
    'ds',
  );
  await userEvent.click((await screen.findAllByLabelText(/expand row/i))[0]);
  const note = await screen.findByTestId('partition-row-note');
  expect(note).toHaveTextContent('Filters on this column also filter num.');
  expect(
    within(note).getByRole('button', { name: 'Edit partition filter' }),
  ).toBeInTheDocument();
});

test('a tag scrolls to the card and outlines it, without leaving the tab', async () => {
  const scrollIntoView = jest.fn();
  Element.prototype.scrollIntoView = scrollIntoView;
  await renderEditor(configuredProps());

  await userEvent.click(await screen.findByTestId('mapped-tag'));

  expect(scrollIntoView).toHaveBeenCalledWith({
    behavior: 'smooth',
    block: 'center',
  });
  expect(screen.getByPlaceholderText('Search columns by name')).toHaveValue('');
  // @ts-expect-error jsdom has no scrollIntoView of its own
  delete Element.prototype.scrollIntoView;
});

test('the card is not on the Calculated columns tab', async () => {
  await renderEditor(configuredProps());
  expect(screen.getByTestId('partition-filter')).toBeInTheDocument();

  await userEvent.click(
    screen.getByTestId('collection-tab-Calculated columns'),
  );

  await waitFor(() => {
    expect(screen.queryAllByTestId('partition-filter')).toHaveLength(1);
  });
});

test('with the feature flag off, nothing renders', async () => {
  jest.mocked(isFeatureEnabled).mockImplementation(() => false);
  await renderEditor(configuredProps());

  expect(
    screen.queryByTestId('partition-filter-fields'),
  ).not.toBeInTheDocument();
  expect(screen.queryByTestId('partition-tag')).not.toBeInTheDocument();
  expect(screen.queryByTestId('mapped-tag')).not.toBeInTheDocument();
});

test('on an engine without support, nothing renders', async () => {
  await renderEditor(
    configuredProps({ supports_partition_filter_mapping: false }),
  );

  expect(
    screen.queryByTestId('partition-filter-fields'),
  ).not.toBeInTheDocument();
  expect(screen.queryByTestId('partition-tag')).not.toBeInTheDocument();
});

test('a non-temporal column with no expression blocks the save', async () => {
  const props = configuredProps({ partition_mapped_column: 'state' }, null);
  await renderEditor(props);

  expect(
    screen.getByText('Add an expression that uses :value.'),
  ).toBeInTheDocument();
  // Any edit runs the save gate.
  await userEvent.click(screen.getByTestId('partition-filter-keeps-order'));
  await waitFor(() => {
    expect(lastValidationErrors(props)).toEqual([FIX_TO_SAVE]);
  });
});

test('changing the partition column keeps the conversion and the column flags', async () => {
  const props = configuredProps();
  await renderEditor(props);

  await selectOption('gender', 'Also filter partition column');

  await waitFor(() => {
    expect(lastSaved(props).partition_column).toBe('gender');
  });
  expect(conversions(lastSavedColumns(props))).toEqual({
    ds: [EPOCH_DAY, true],
  });
  // Designating a partition column never touches its own flags.
  expect(columnNamed(lastSavedColumns(props), 'gender')).toMatchObject({
    filterable: true,
    groupby: true,
  });
});

test('with the feature off, re-pointing the default datetime column keeps the transform', async () => {
  // The transform controls, the validation and the partition picker are all
  // flag-gated, but the "Default datetime column" select is not -- it predates
  // this feature. So with the flag off an owner could re-point it, never see a
  // mapping control, and silently lose stored configuration on save. The
  // backend gate does not cover it: the cleared value travels as an explicit
  // null inside the `columns` payload, which `update_columns` writes whatever
  // the flag says.
  jest.mocked(isFeatureEnabled).mockImplementation(() => false);

  const props = createProps();
  props.datasource.main_dttm_col = 'ds';
  props.datasource.partition_column = 'num';
  props.datasource.partition_mapped_column = null;
  const seeded = props.datasource.columns as EditorColumn[];
  columnNamed(seeded, 'ds')!.partition_value_transform =
    'unix_timestamp(:value)';
  columnNamed(seeded, 'ds')!.partition_transform_is_monotonic = true;
  seeded.push({
    id: 99,
    type: 'DATETIME',
    filterable: false,
    is_dttm: true,
    is_active: true,
    expression: '',
    groupby: false,
    column_name: 'ingest_time',
  } as EditorColumn);

  await renderEditor(props);

  await selectOption('ingest_time', 'Default datetime column');

  await waitFor(() => {
    expect(props.onChange).toHaveBeenCalled();
  });
  expect(columnNamed(lastSavedColumns(props), 'ds')).toMatchObject({
    partition_value_transform: 'unix_timestamp(:value)',
    partition_transform_is_monotonic: true,
  });
});

test('on an engine without support, re-pointing the default datetime column keeps the transform', async () => {
  // A mapping stored before the engine gate (or carried over from a supported
  // database) is hidden and ignored on such an engine but kept, so it comes
  // back on a supported one. The ungated "Default datetime column" select must
  // not clear it as explicit nulls the owner never sees.
  const props = createProps();
  props.datasource.main_dttm_col = 'ds';
  props.datasource.partition_column = 'num';
  props.datasource.partition_mapped_column = null;
  props.datasource.supports_partition_filter_mapping = false;
  const seeded = props.datasource.columns as EditorColumn[];
  columnNamed(seeded, 'ds')!.partition_value_transform =
    'unix_timestamp(:value)';
  columnNamed(seeded, 'ds')!.partition_transform_is_monotonic = true;
  seeded.push({
    id: 99,
    type: 'DATETIME',
    filterable: false,
    is_dttm: true,
    is_active: true,
    expression: '',
    groupby: false,
    column_name: 'ingest_time',
  } as EditorColumn);

  await renderEditor(props);

  await selectOption('ingest_time', 'Default datetime column');

  await waitFor(() => {
    expect(props.onChange).toHaveBeenCalled();
  });
  expect(columnNamed(lastSavedColumns(props), 'ds')).toMatchObject({
    partition_value_transform: 'unix_timestamp(:value)',
    partition_transform_is_monotonic: true,
  });
  expect(
    columnNamed(lastSavedColumns(props), 'ingest_time')
      ?.partition_value_transform ?? null,
  ).toBeNull();
});

test('DatasourceEditor source pins syncMetadata to the live column state', () => {
  // Source-pin, for the same reason the sibling pin in `DatasourceEditor.test.tsx`
  // exists: this file's own note records that the sync button cannot be
  // triggered from jest -- `fetchSyncedColumns` goes through `SupersetClient`,
  // and the request never settles under the test harness, so neither toast
  // fires and there is no observable outcome to assert on.
  //
  // What the pin locks is the merge base. `datasource.columns` is the
  // mount-time snapshot and never moves: no `setDatasource` call writes
  // `columns`, and the props-sync effect only re-seeds the two column states.
  // `updateColumns` passes an unchanged column through verbatim, so merging a
  // sync against that snapshot restores whatever the dataset held when the
  // modal opened -- the transform and monotonicity flag the owner just
  // cleared, a `filterable`/`groupby` flag they just toggled, any description
  // edited this session. The merge semantics themselves are covered in
  // `utils/partitionMapping.test.ts`.
  // eslint-disable-next-line global-require
  const { readFileSync } = require('fs');
  // eslint-disable-next-line global-require
  const { join } = require('path');
  const src = readFileSync(
    join(__dirname, '..', 'DatasourceEditor.tsx'),
    'utf8',
  );

  // The merge reads the live state, not the mount-time snapshot -- and reads
  // it through the ref, so an invocation already in flight when the owner
  // changes something sees the change too. A closure capture could not: the
  // callback's `currentColumns` is fixed when the sync starts.
  expect(src).toMatch(/const columnChanges = updateColumns\(\s*liveColumns,/);
  expect(src).not.toMatch(
    /const columnChanges = updateColumns\(\s*datasource\.columns,/,
  );
  expect(src).toMatch(
    /const liveColumns = currentColumnsRef\.current;\s*const liveDatasource = datasourceRef\.current;/,
  );

  // And the live state is both column collections, memoized on both, with the
  // refs tracking that memo and the datasource.
  expect(src).toMatch(
    /const currentColumns = useMemo\(\s*[\s\S]{0,900}?\(\) => \[\.\.\.databaseColumns, \.\.\.calculatedColumns\],\s*\[databaseColumns, calculatedColumns\],/,
  );
  expect(src).toMatch(
    /currentColumnsRef\.current = currentColumns;\s*datasourceRef\.current = datasource;/,
  );
});

test('DatasourceEditor source pins the sync to the mapping it leaves behind', () => {
  // Source-pin, for the reason the pin above gives: the sync button cannot be
  // driven from jest, because `fetchSyncedColumns` goes through
  // `SupersetClient` and the request never settles under the harness. The
  // behaviour of the helper it pins is covered directly in
  // `components/PartitionFilterMapping/utils.test.ts`.
  //
  // What this locks is that the invariant is asked on *both sides* of the
  // move. A sync that drops the mapped column makes
  // `clearDanglingPartitionMapping` null the override, which re-points the
  // mapping at the default datetime column -- so asked only against the
  // repaired mapping, that column reads as the mapped one and a transform some
  // earlier writer stranded on it is kept, and goes live from a sync nobody
  // typed into (NEW-R11-01, then NEW-R12-01 when the first fix answered for the
  // repaired side alone).
  // eslint-disable-next-line global-require
  const { readFileSync } = require('fs');
  // eslint-disable-next-line global-require
  const { join } = require('path');
  const src = readFileSync(
    join(__dirname, '..', 'DatasourceEditor.tsx'),
    'utf8',
  );

  // The repair is resolved into the mapping the move lands on -- off the live
  // datasource, so a mapping removed while the sync was in flight is the one
  // the move starts from.
  expect(src).toMatch(
    /const syncedDatasource = \{ \.\.\.liveDatasource, \.\.\.clearedMapping \};/,
  );
  // Both sides are passed, in that order, and before the columns are set.
  expect(src).toMatch(
    /clearUnmappedTransformsAcrossMove\(\s*liveDatasource,\s*syncedDatasource,\s*syncedColumns,?\s*\)[\s\S]{0,400}?setColumns\(\{/,
  );
  // Never the repaired side alone, which is the shape NEW-R12-01 was.
  expect(src).not.toMatch(
    /clearUnmappedTransforms\(\s*syncedDatasource,\s*syncedColumns/,
  );
  // Calculated columns too: the default datetime column can be one, and the
  // sync does not carry them.
  expect(src).toMatch(
    /setCalculatedColumns\(prev =>\s*clearUnmappedTransformsAcrossMove\(\s*liveDatasource,\s*syncedDatasource,\s*prev,?\s*\),\s*\);/,
  );
});

// Save follows every error the card shows, and comes back once it is fixed.
const typeExpression = async (expression: string) => {
  const input = screen.getByTestId('partition-filter-expression');
  await userEvent.clear(input);
  if (expression) {
    await userEvent.type(input, expression.replace(/[{[]/g, '$&$&'));
  }
  fireEvent.blur(input);
};

const previewAnswers = (result: Record<string, unknown>) => {
  fetchMock.removeRoute(PREVIEW_URL);
  fetchMock.post(PREVIEW_URL, { result }, { name: PREVIEW_URL });
};

const VALID_PREVIEW = {
  valid: true,
  sample_input: "ds = '2026-01-15 10:47:23'",
  emitted_predicate: 'num = 1768435200',
};

test.each([
  ['parse', "Apache Hive can't run this: syntax error at position 17."],
  ['engine', "Apache Hive can't run this: Invalid function extrct"],
  ['validation', 'now() changes between runs. Use :value instead.'],
])(
  "the example's %s error blocks Save until the expression is fixed",
  async (reason, error) => {
    previewAnswers({ valid: false, reason, error });
    const props = configuredProps({}, 'extrct(:value)', false);
    await renderEditor(props);

    expect(await within(card()).findByText(error)).toBeInTheDocument();
    await waitFor(() => {
      expect(lastValidationErrors(props)).toEqual([FIX_TO_SAVE]);
    });

    previewAnswers(VALID_PREVIEW);
    await typeExpression('unix_timestamp(:value)');
    await waitFor(
      () => {
        expect(lastValidationErrors(props)).toEqual([]);
      },
      { timeout: 3000 },
    );
  },
);

test.each([
  ["Jinja isn't supported here.", "unix_timestamp('{{ ds }}')"],
  ['Add :value where the filter value goes.', 'unix_timestamp(ds)'],
  ['Add an expression that uses :value.', ''],
])('"%s" blocks Save until fixed', async (message, expression) => {
  const props = configuredProps({}, 'unix_timestamp(:value)', false);
  await renderEditor(props);

  await typeExpression(expression);
  await waitFor(
    () => {
      expect(lastValidationErrors(props)).toEqual([FIX_TO_SAVE]);
    },
    { timeout: 3000 },
  );
  expect(within(card()).getByText(message)).toBeInTheDocument();

  await typeExpression('unix_timestamp(:value)');
  await waitFor(
    () => {
      expect(lastValidationErrors(props)).toEqual([]);
    },
    { timeout: 3000 },
  );
});

test('a filter waiting for its partition column blocks Save until one is picked', async () => {
  const props = configuredProps({ partition_column: null }, null);
  props.datasource.columns = props.datasource.columns.filter(
    column => !/INT|NUM|DEC|FLOAT|DOUBLE/i.test(column.type ?? ''),
  );
  await renderEditor(props);

  await userEvent.click(screen.getByTestId('partition-filter-set-up'));
  await waitFor(() => {
    expect(lastValidationErrors(props)).toEqual([FIX_TO_SAVE]);
  });

  await selectOption('state', 'Also filter partition column');
  await waitFor(() => {
    expect(lastValidationErrors(props)).toEqual([]);
  });
});

test('a filter with no column to filter on blocks Save from the start', async () => {
  const props = configuredProps({ main_dttm_col: undefined });
  await renderEditor(props);

  expect(
    within(card()).getByText('Pick the column charts filter on.'),
  ).toBeInTheDocument();
  await waitFor(() => {
    expect(lastValidationErrors(props)).toEqual([FIX_TO_SAVE]);
  });
});

test('a loading or paused example does not block Save', async () => {
  fetchMock.removeRoute(PREVIEW_URL);
  fetchMock.post(PREVIEW_URL, new Promise(() => {}), { name: PREVIEW_URL });
  const props = configuredProps({}, 'unix_timestamp(:value)', false);
  await renderEditor(props);
  await userEvent.click(screen.getByTestId('partition-filter-keeps-order'));
  await waitFor(() => {
    expect(lastValidationErrors(props)).toEqual([]);
  });

  fetchMock.removeRoute(PREVIEW_URL);
  fetchMock.post(PREVIEW_URL, 429, { name: PREVIEW_URL });
  await typeExpression('unix_timestamp(:value) + 0');
  await waitFor(
    () => {
      expect(
        within(card()).getByText(
          'Example paused. It updates again in a moment.',
        ),
      ).toBeInTheDocument();
    },
    { timeout: 3000 },
  );
  expect(lastValidationErrors(props)).toEqual([]);
});
