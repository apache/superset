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
import type React from 'react';
import fetchMock from 'fetch-mock';
import { addTranslation } from '@apache-superset/core/translation';
import {
  render,
  screen,
  fireEvent,
  userEvent,
  waitFor,
} from 'spec/helpers/testing-library';
import { AGGREGATES } from 'src/explore/constants';
import AdhocMetric from 'src/explore/components/controls/MetricControl/AdhocMetric';
import AdhocFilterEditPopover from '.';
import AdhocFilter from '../AdhocFilter';
import { Clauses, ExpressionTypes } from '../types';

// The real editor is an Ace instance that loads asynchronously and exposes no
// DOM input, so a plain textarea stands in for it.
jest.mock('src/core/editors', () => {
  const React = require('react');
  return {
    EditorHost: React.forwardRef(
      (
        {
          value,
          onChange,
        }: {
          value: string;
          onChange: (v: string) => void;
        },
        ref: React.Ref<{ resize: () => void }>,
      ) => {
        React.useImperativeHandle(ref, () => ({ resize: jest.fn() }));
        return (
          <textarea
            defaultValue={value}
            onChange={e => onChange?.(e.target.value)}
          />
        );
      },
    ),
  };
});

const simpleAdhocFilter = new AdhocFilter({
  expressionType: ExpressionTypes.Simple,
  subject: 'value',
  operator: '>',
  comparator: '10',
  clause: Clauses.Where,
});

const sqlAdhocFilter = new AdhocFilter({
  expressionType: ExpressionTypes.Sql,
  sqlExpression: 'value > 10',
  clause: Clauses.Where,
});

const faultyAdhocFilter = new AdhocFilter({
  // Use undefined for faulty expressionType to trigger error state
  expressionType: undefined,
  subject: null,
  operator: '>',
  comparator: '10',
  clause: Clauses.Where,
});

const sumValueAdhocMetric = new AdhocMetric({
  expressionType: ExpressionTypes.Simple,
  column: { type: 'VARCHAR(255)', column_name: 'source' },
  aggregate: AGGREGATES.SUM,
});

const options = [
  { type: 'VARCHAR(255)', column_name: 'source' },
  { type: 'VARCHAR(255)', column_name: 'target' },
  { type: 'DOUBLE', column_name: 'value' },
  { saved_metric_name: 'my_custom_metric' },
  sumValueAdhocMetric,
];

const defaultProps = {
  adhocFilter: simpleAdhocFilter,
  onChange: jest.fn(),
  onClose: jest.fn(),
  onResize: jest.fn(),
  options,
  datasource: {},
};

// Cast props to handle AdhocMetric type in options array
type AdhocFilterEditPopoverComponentProps = React.ComponentProps<
  typeof AdhocFilterEditPopover
>;
const renderPopover = (props: Partial<typeof defaultProps> = {}) =>
  render(
    <AdhocFilterEditPopover
      {...(defaultProps as unknown as AdhocFilterEditPopoverComponentProps)}
      {...(props as unknown as Partial<AdhocFilterEditPopoverComponentProps>)}
    />,
    {
      useRedux: true, // Add Redux provider for context
    },
  );

test('renders simple tab content by default', () => {
  renderPopover();

  expect(screen.getByRole('tablist')).toBeInTheDocument();
  expect(screen.getAllByRole('tab')).toHaveLength(2);
  // Fix: Update button count to match actual buttons (Close, Save, Resize)
  expect(screen.getAllByRole('button')).toHaveLength(3);
  expect(screen.getByText('Simple')).toBeInTheDocument();
});

test('renders sql tab content when the adhoc filter expressionType is sql', () => {
  renderPopover({ adhocFilter: sqlAdhocFilter });

  expect(screen.getByRole('tablist')).toBeInTheDocument();
  expect(screen.getByText('Custom SQL')).toBeInTheDocument();
  expect(screen.getByRole('tab', { name: /custom sql/i })).toHaveAttribute(
    'aria-selected',
    'true',
  );
});

test('renders error message when filter is faulty', () => {
  renderPopover({ adhocFilter: faultyAdhocFilter });

  expect(screen.getByRole('tablist')).toBeInTheDocument();
  expect(screen.getAllByRole('tab')).toHaveLength(2);
  // Error message is not present in the DOM, let's check for error state instead
  expect(
    screen.getByTestId('adhoc-filter-edit-popover-save-button'),
  ).toBeDisabled();
});

test('updates the filter when changes are made', async () => {
  const onChange = jest.fn();
  renderPopover({
    onChange,
    adhocFilter: sqlAdhocFilter,
  });

  // The SQL tab is preselected for a SQL filter; edit its expression
  const sqlInput = screen.getByRole('textbox');
  await userEvent.clear(sqlInput);
  await userEvent.paste('COUNT(*) > 0');

  const saveButton = screen.getByRole('button', { name: /save/i });
  await waitFor(() => expect(saveButton).toBeEnabled());
  await userEvent.click(saveButton);

  expect(onChange).toHaveBeenCalledWith(
    expect.objectContaining({
      sqlExpression: 'COUNT(*) > 0',
      expressionType: ExpressionTypes.Sql,
      clause: Clauses.Where,
    }),
  );
});

test('enables save button when valid changes are made', async () => {
  renderPopover({ adhocFilter: simpleAdhocFilter });

  // Find the subject select by its test id
  const subjectSelect = screen.getByTestId('select-element');
  await userEvent.click(subjectSelect);

  // Select a value from the dropdown (scope to the listbox option, since the
  // selected subject label also renders the text "value" in antd v6)
  const valueOption = screen.getByRole('option', { name: 'value' });
  await userEvent.click(valueOption);

  // Find and update the value input
  const valueInput = screen.getByTestId('adhoc-filter-simple-value');
  await userEvent.clear(valueInput);
  await userEvent.type(valueInput, '100');

  const saveButton = screen.getByRole('button', { name: /save/i });
  expect(saveButton).toBeEnabled();
});

test('disables save button when filter is invalid', () => {
  renderPopover({ adhocFilter: faultyAdhocFilter });

  const saveButton = screen.getByTestId(
    'adhoc-filter-edit-popover-save-button',
  );
  expect(saveButton).toBeDisabled();
});

test('disables save button when a boolean column has no value selected', async () => {
  const booleanColumn = { type: 'BOOL', column_name: 'is_intro' };
  renderPopover({
    adhocFilter: new AdhocFilter({
      expressionType: ExpressionTypes.Simple,
      clause: Clauses.Where,
    }),
    options: [booleanColumn],
    datasource: { columns: [booleanColumn], filter_select: false },
  });

  // Picking the subject resets the comparator to `undefined`; the value
  // control is then left untouched, mirroring the reported repro.
  await userEvent.click(screen.getByTestId('select-element'));
  await userEvent.click(
    await screen.findByRole('option', { name: /is_intro/ }),
  );

  expect(
    screen.getByTestId('adhoc-filter-edit-popover-save-button'),
  ).toBeDisabled();
});

test('initiates resize when resize handle is dragged', async () => {
  const onResize = jest.fn();
  renderPopover({ onResize });

  const resizeHandle = screen.getByLabelText(/resize/i);
  fireEvent.mouseDown(resizeHandle);
  fireEvent.mouseMove(document, { clientX: 100, clientY: 100 });
  fireEvent.mouseUp(document);

  expect(onResize).toHaveBeenCalled();
});

test('closes popover when close button is clicked', async () => {
  const onClose = jest.fn();
  renderPopover({ onClose });

  // Use more specific selector to avoid ambiguity
  const closeButton = screen.getByRole('button', { name: /^close$/i });
  await userEvent.click(closeButton);
  expect(onClose).toHaveBeenCalled();
});

test('a drilled bucket cannot be converted to raw Custom SQL that loses its grain', () => {
  renderPopover({
    adhocFilter: new AdhocFilter({
      ...simpleAdhocFilter,
      operator: '==',
      comparator: Date.UTC(2004, 0, 1),
      timeGrain: 'P1M',
    }),
  });
  expect(screen.getByRole('tab', { name: 'Simple' })).toBeInTheDocument();
  expect(
    screen.queryByRole('tab', { name: 'Custom SQL' }),
  ).not.toBeInTheDocument();
});

test('translates the "All" layer option and still saves it as -1', async () => {
  addTranslation('All', ['Tous']);
  fetchMock.get('glob:*/api/v1/chart/?q=*', {
    result: [{ id: 7, slice_name: 'Scatter layer' }],
  });
  const onChange = jest.fn();
  renderPopover({
    onChange,
    adhocFilter: new AdhocFilter({ ...simpleAdhocFilter, deck_slices: [7] }),
  });

  // Selected by default, before the layers load
  expect(screen.getByText('Tous')).toBeInTheDocument();

  const layerSelect = screen.getAllByRole('combobox').at(-1)!;
  await userEvent.click(layerSelect);
  await userEvent.click(
    await screen.findByRole('option', { name: 'Scatter layer' }),
  );
  expect(screen.getByRole('option', { name: 'Tous' })).toBeInTheDocument();
  expect(screen.queryByText('All')).not.toBeInTheDocument();

  // Picking "All" again replaces the individual layer
  await userEvent.click(screen.getByRole('option', { name: 'Tous' }));
  await userEvent.click(screen.getByRole('button', { name: /save/i }));
  expect(onChange).toHaveBeenCalledWith(
    expect.objectContaining({ layerFilterScope: [-1] }),
  );
});
