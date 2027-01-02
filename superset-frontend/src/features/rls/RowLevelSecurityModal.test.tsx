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
import rison from 'rison';
import {
  act,
  render,
  screen,
  selectOption,
  userEvent,
  waitFor,
} from 'spec/helpers/testing-library';
import {
  registerTestView,
  cleanupExtensions,
} from 'spec/helpers/extensionTestHelpers';
import { addTranslation } from '@apache-superset/core/translation';
import { ViewLocations } from 'src/core/viewLocations';
import RowLevelSecurityModal, {
  RowLevelSecurityModalProps,
} from './RowLevelSecurityModal';
import { FilterType } from './types';

const getRuleEndpoint = 'glob:*/api/v1/rowlevelsecurity/1';
const getRelatedSubjectsEndpoint =
  'glob:*/api/v1/rowlevelsecurity/related/subjects?q*';
const getRelatedTablesEndpoint =
  'glob:*/api/v1/rowlevelsecurity/related/tables?q*';
const postRuleEndpoint = 'glob:*/api/v1/rowlevelsecurity/*';
const putRuleEndpoint = 'glob:*/api/v1/rowlevelsecurity/1';

const mockGetRuleResult = {
  description_columns: {},
  id: 1,
  label_columns: {
    clause: 'Clause',
    description: 'Description',
    filter_type: 'Filter Type',
    group_key: 'Group Key',
    name: 'Name',
    'subjects.id': 'Subjects Id',
    'subjects.label': 'Subjects Label',
    'tables.id': 'Tables Id',
    'tables.table_name': 'Tables Table Name',
  },
  result: {
    clause: 'gender="girl"',
    description: 'test rls rule with RTL',
    filter_type: 'Base',
    group_key: 'g1',
    id: 1,
    name: 'rls 1',
    subjects: [
      {
        id: 1,
        label: 'Admin',
        type: 2,
      },
    ],
    tables: [
      {
        id: 2,
        table_name: 'birth_names',
      },
    ],
  },
  show_columns: [
    'name',
    'description',
    'filter_type',
    'tables.id',
    'tables.table_name',
    'subjects.id',
    'subjects.label',
    'subjects.type',
    'group_key',
    'clause',
  ],
  show_title: 'Show Row Level Security Filter',
};

const mockGetSubjectsResult = {
  count: 3,
  result: [
    {
      extra: { type: 2 },
      text: 'Admin',
      value: 1,
    },
    {
      extra: { type: 2 },
      text: 'Public',
      value: 2,
    },
    {
      extra: { type: 2 },
      text: 'Alpha',
      value: 3,
    },
  ],
};

const mockGetTablesResult = {
  count: 3,
  result: [
    {
      extra: {},
      text: 'wb_health_population',
      value: 1,
    },
    {
      extra: {},
      text: 'birth_names',
      value: 2,
    },
    {
      extra: {},
      text: 'long_lat',
      value: 3,
    },
  ],
};

fetchMock.get(getRuleEndpoint, mockGetRuleResult, { name: 'getRule' });
fetchMock.get(getRelatedSubjectsEndpoint, mockGetSubjectsResult);
fetchMock.get(getRelatedTablesEndpoint, mockGetTablesResult, {
  name: 'getTables',
});
fetchMock.post(postRuleEndpoint, {}, { name: postRuleEndpoint });
fetchMock.put(putRuleEndpoint, {}, { name: putRuleEndpoint });

global.URL.createObjectURL = jest.fn();

const NOOP = () => {};

const addNewRuleDefaultProps: RowLevelSecurityModalProps = {
  addDangerToast: NOOP,
  addSuccessToast: NOOP,
  show: true,
  rule: null,
  onHide: NOOP,
};

async function renderAndWait(props: RowLevelSecurityModalProps) {
  const mounted = act(async () => {
    render(<RowLevelSecurityModal {...props} />, { useRedux: true });
  });
  return mounted;
}

test('Sets correct title for adding new rule', async () => {
  await renderAndWait(addNewRuleDefaultProps);
  const title = screen.getByText('Add Rule');
  expect(title).toBeInTheDocument();
  expect(fetchMock.callHistory.calls(getRuleEndpoint)).toHaveLength(0);
  expect(fetchMock.callHistory.calls(getRelatedTablesEndpoint)).toHaveLength(0);
  expect(fetchMock.callHistory.calls(getRelatedSubjectsEndpoint)).toHaveLength(
    0,
  );
});

test('Sets correct title for editing existing rule', async () => {
  await renderAndWait({
    ...addNewRuleDefaultProps,
    rule: {
      id: 1,
      name: 'test rule',
      filter_type: FilterType.Base,
      tables: [{ id: 1, table_name: 'birth_names' }],
      subjects: [],
    },
  });
  const title = screen.getByText('Edit Rule');
  expect(title).toBeInTheDocument();
  expect(fetchMock.callHistory.calls(getRuleEndpoint)).toHaveLength(1);
  expect(fetchMock.callHistory.calls(getRelatedTablesEndpoint)).toHaveLength(0);
  expect(fetchMock.callHistory.calls(getRelatedSubjectsEndpoint)).toHaveLength(
    0,
  );
});

test('Fills correct values when editing rule', async () => {
  await renderAndWait({
    ...addNewRuleDefaultProps,
    rule: {
      id: 1,
      name: 'rls 1',
      filter_type: FilterType.Base,
    },
  });

  const name = await screen.findByTestId('rule-name-test');
  expect(name).toHaveDisplayValue('rls 1');
  await userEvent.clear(name);
  await userEvent.type(name, 'rls 2');
  expect(name).toHaveDisplayValue('rls 2');

  const filterType = await screen.findByText('Base');
  expect(filterType).toBeInTheDocument();

  const subjects = await screen.findByText('Admin');
  expect(subjects).toBeInTheDocument();

  const tables = await screen.findByText('birth_names');
  expect(tables).toBeInTheDocument();

  const groupKey = await screen.findByTestId('group-key-test');
  expect(groupKey).toHaveValue('g1');
  await userEvent.clear(groupKey);
  await userEvent.type(groupKey, 'g2');
  expect(groupKey).toHaveValue('g2');

  const clause = await screen.findByTestId('clause-test');
  expect(clause).toHaveValue('gender="girl"');
  await userEvent.clear(clause);
  await userEvent.type(clause, 'gender="boy"');
  expect(clause).toHaveValue('gender="boy"');

  const description = await screen.findByTestId('description-test');
  expect(description).toHaveValue('test rls rule with RTL');
  await userEvent.clear(description);
  await userEvent.type(description, 'test description');
  expect(description).toHaveValue('test description');
});

test('Does not allow to create rule without name, tables and clause', async () => {
  jest.setTimeout(10000);
  await renderAndWait(addNewRuleDefaultProps);

  const addButton = screen.getByRole('button', { name: /add/i });
  expect(addButton).toBeDisabled();

  const nameTextBox = screen.getByTestId('rule-name-test');
  await userEvent.type(nameTextBox, 'name');

  expect(addButton).toBeDisabled();

  await selectOption('birth_names', 'Tables');
  expect(addButton).toBeDisabled();

  const clause = await screen.findByTestId('clause-test');
  await userEvent.type(clause, 'gender="girl"');

  expect(addButton).toBeEnabled();
});

test('keeps special characters in the table search', async () => {
  // More tables than one page holds, so the search has to reach the API.
  fetchMock.modifyRoute('getTables', {
    response: { ...mockGetTablesResult, count: 1000 },
  });
  await renderAndWait(addNewRuleDefaultProps);

  await userEvent.type(
    screen.getByRole('combobox', { name: 'Tables' }),
    'R&D #1 C++',
  );

  await waitFor(() => {
    const searches = fetchMock.callHistory
      .calls(getRelatedTablesEndpoint)
      .map(({ url }) => rison.decode(new URL(url).searchParams.get('q')!));
    expect(searches).toContainEqual(
      expect.objectContaining({ filter: 'R&D #1 C++' }),
    );
  });
  fetchMock.modifyRoute('getTables', { response: mockGetTablesResult });
});

test('Creates a new rule', async () => {
  await renderAndWait(addNewRuleDefaultProps);

  const addButton = screen.getByRole('button', { name: /add/i });

  const nameTextBox = screen.getByTestId('rule-name-test');
  await userEvent.type(nameTextBox, 'name');

  await selectOption('birth_names', 'Tables');

  const clause = await screen.findByTestId('clause-test');
  await userEvent.type(clause, 'gender="girl"');

  fetchMock.clearHistory();

  await waitFor(async () => await userEvent.click(addButton), {
    timeout: 10000,
  });

  await waitFor(
    () => {
      expect(fetchMock.callHistory.calls(postRuleEndpoint)).toHaveLength(1);
    },
    { timeout: 10000 },
  );
});

test('Updates existing rule', async () => {
  await renderAndWait({
    ...addNewRuleDefaultProps,
    rule: {
      id: 1,
      name: 'rls 1',
      filter_type: FilterType.Base,
    },
  });

  const addButton = screen.getByRole('button', { name: /save/i });
  await waitFor(async () => await userEvent.click(addButton));

  await waitFor(
    () => {
      const allCalls = fetchMock.callHistory.calls(putRuleEndpoint);
      // Find the PUT request among all calls
      const putCall = allCalls.find(call => call.options?.method === 'put');
      expect(putCall).toBeTruthy();
      const body = JSON.parse(putCall?.options?.body as string);
      expect(body.name).toBe('rls 1');
      expect(body.filter_type).toBe('Base');
      expect(body.tables).toEqual([2]);
      expect(body.subjects).toEqual([1]);
    },
    { timeout: 10000 },
  );
});

test('shows a translated toast after updating a rule', async () => {
  addTranslation('Rule updated', ['Règle mise à jour']);
  fetchMock.removeRoute(putRuleEndpoint);
  fetchMock.put(
    putRuleEndpoint,
    { id: 1, result: { name: 'rls 1' } },
    { name: putRuleEndpoint },
  );
  const addSuccessToast = jest.fn();
  await renderAndWait({
    ...addNewRuleDefaultProps,
    addSuccessToast,
    rule: {
      id: 1,
      name: 'rls 1',
      filter_type: FilterType.Base,
    },
  });

  const saveButton = screen.getByRole('button', { name: /save/i });
  await waitFor(() => expect(saveButton).toBeEnabled());
  await userEvent.click(saveButton);

  await waitFor(() =>
    expect(addSuccessToast).toHaveBeenCalledWith('Règle mise à jour'),
  );
});

test('renders a contributed view above the form when adding a rule', async () => {
  try {
    registerTestView(
      ViewLocations.rls.ruleForm,
      'test.rls.ruleForm.add',
      'Rule form',
      ({ assetId }: { assetId?: number }) => <span>{`form-${assetId}`}</span>,
    );
    await renderAndWait(addNewRuleDefaultProps);

    // A rule being added has no id yet, which is what tells a contributed
    // view it is looking at a creation rather than an edit.
    expect(screen.getByText('form-undefined')).toBeInTheDocument();
  } finally {
    cleanupExtensions();
  }
});

test('hands a contributed view the rule id when editing', async () => {
  try {
    registerTestView(
      ViewLocations.rls.ruleForm,
      'test.rls.ruleForm.edit',
      'Rule form',
      ({ assetId }: { assetId?: number }) => <span>{`form-${assetId}`}</span>,
    );
    await renderAndWait({
      ...addNewRuleDefaultProps,
      rule: {
        id: 1,
        name: 'test rule',
        filter_type: FilterType.Base,
        tables: [{ id: 1, table_name: 'birth_names' }],
        subjects: [],
      },
    });

    expect(await screen.findByText('form-1')).toBeInTheDocument();
  } finally {
    cleanupExtensions();
  }
});

test('hands a contributed view the rule id even if the rule cannot be fetched', async () => {
  // The id comes from the row the list handed over, not from the fetched
  // rule: until the fetch resolves -- and for good, if it never does --
  // the form state is the empty default, and a view reading the id from
  // there would take an edit for a creation.
  fetchMock.modifyRoute('getRule', {
    response: { status: 404, body: { message: 'Rule not found' } },
  });
  try {
    registerTestView(
      ViewLocations.rls.ruleForm,
      'test.rls.ruleForm.fetch-failed',
      'Rule form',
      ({ assetId }: { assetId?: number }) => <span>{`form-${assetId}`}</span>,
    );
    await renderAndWait({
      ...addNewRuleDefaultProps,
      rule: {
        id: 1,
        name: 'test rule',
        filter_type: FilterType.Base,
        tables: [{ id: 1, table_name: 'birth_names' }],
        subjects: [],
      },
    });

    expect(await screen.findByText('form-1')).toBeInTheDocument();
  } finally {
    fetchMock.modifyRoute('getRule', { response: mockGetRuleResult });
    cleanupExtensions();
  }
});

test('renders the form unchanged when nothing is registered', async () => {
  try {
    await renderAndWait(addNewRuleDefaultProps);

    expect(screen.getByText('Add Rule')).toBeInTheDocument();
    expect(screen.getByTestId('rule-name-test')).toBeInTheDocument();
  } finally {
    cleanupExtensions();
  }
});

test('ignores a late response after closing one rule and opening another', async () => {
  const firstRule = { id: 2, name: 'First rule', filter_type: FilterType.Base };
  let resolveFirst!: (response: typeof mockGetRuleResult) => void;
  const pendingRule = new Promise<typeof mockGetRuleResult>(resolve => {
    resolveFirst = resolve;
  });
  fetchMock.get('glob:*/api/v1/rowlevelsecurity/2', () => pendingRule, {
    name: 'firstRule',
  });

  const { rerender } = render(
    <RowLevelSecurityModal {...addNewRuleDefaultProps} rule={firstRule} />,
    { useRedux: true },
  );
  await waitFor(() =>
    expect(fetchMock.callHistory.calls('firstRule')).toHaveLength(1),
  );
  rerender(<RowLevelSecurityModal {...addNewRuleDefaultProps} show={false} />);
  rerender(
    <RowLevelSecurityModal
      {...addNewRuleDefaultProps}
      rule={{ id: 1, name: 'rls 1', filter_type: FilterType.Base }}
    />,
  );

  try {
    expect(await screen.findByText('Admin')).toBeInTheDocument();
  } finally {
    await act(async () => {
      resolveFirst({
        ...mockGetRuleResult,
        result: {
          ...mockGetRuleResult.result,
          ...firstRule,
          subjects: [{ id: 7, label: 'Other group', type: 3 }],
        },
      });
      await fetchMock.callHistory.flush(true);
    });
    fetchMock.removeRoute('firstRule');
  }
  expect(screen.getByTestId('rule-name-test')).toHaveValue('rls 1');
  expect(screen.getByText('Admin')).toBeInTheDocument();
  expect(screen.queryByText('Other group')).not.toBeInTheDocument();
});
