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
import thunk from 'redux-thunk';
import createMockStore from 'redux-mock-store';

import {
  ensureIsArray,
  SupersetClient,
  QueryFormData,
  QueryFormMetric,
} from '@superset-ui/core';
import { GenericDataType } from '@apache-superset/core/common';
import {
  ColumnMeta,
  ControlPanelState,
  dndAdhocFilterControl,
} from '@superset-ui/chart-controls';
import {
  act,
  fireEvent,
  userEvent,
  render,
  screen,
  waitFor,
  within,
} from 'spec/helpers/testing-library';
import { useDroppable } from '@dnd-kit/core';
import AdhocMetric from 'src/explore/components/controls/MetricControl/AdhocMetric';
import AdhocFilter from 'src/explore/components/controls/FilterControl/AdhocFilter';
import { Operators } from 'src/explore/constants';
import {
  DndFilterSelect,
  DndFilterSelectProps,
} from 'src/explore/components/controls/DndColumnSelectControl/DndFilterSelect';
import { PLACEHOLDER_DATASOURCE } from 'src/dashboard/constants';
import { semanticViewDimensionsToColumns } from 'src/utils/semanticViewStructure';
import { Clauses, ExpressionTypes } from '../FilterControl/types';
import { DndItemType } from '../../DndItemType';
import { Datasource } from '../../../types';
import {
  CapturedDroppable,
  captureDroppableData,
  simulateDrop,
} from './dndTestUtils';

jest.mock('src/core/editors', () => ({
  EditorHost: ({ value }: { value: string }) => (
    <div data-test="react-ace">{value}</div>
  ),
}));

jest.mock('@dnd-kit/core', () => ({
  ...jest.requireActual('@dnd-kit/core'),
  useDroppable: jest.fn(),
}));

const captured: CapturedDroppable = { current: undefined };

beforeEach(() => {
  jest.clearAllMocks();
  captured.current = undefined;
  (useDroppable as jest.Mock).mockImplementation(
    captureDroppableData(captured),
  );
});

const defaultProps: Omit<DndFilterSelectProps, 'datasource'> = {
  type: 'DndFilterSelect',
  name: 'Filter',
  value: [],
  columns: [],
  formData: null,
  savedMetrics: [],
  selectedMetrics: [],
  onChange: jest.fn(),
  actions: { setControlValue: jest.fn() },
};

const baseFormData = {
  viz_type: 'my_viz',
  datasource: 'table__1',
};

const mockStore = createMockStore([thunk]);
const store = mockStore({ explore: {} });

function setup({
  value = undefined,
  formData = baseFormData,
  columns = [],
  datasource = PLACEHOLDER_DATASOURCE,
  additionalProps = {},
}: {
  value?: AdhocFilter | AdhocFilter[];
  formData?: QueryFormData;
  columns?: ColumnMeta[];
  datasource?: Datasource;
  additionalProps?: Partial<DndFilterSelectProps>;
} = {}) {
  return (
    <DndFilterSelect
      {...defaultProps}
      datasource={datasource}
      value={ensureIsArray(value)}
      formData={formData}
      columns={columns}
      {...additionalProps}
    />
  );
}

test('renders with default props', async () => {
  render(setup(), { useDndKit: true, store });
  expect(
    await screen.findByText('Drop columns/metrics here or click'),
  ).toBeInTheDocument();
});

test('renders with value', async () => {
  const value = new AdhocFilter({
    sqlExpression: 'COUNT(*)',
    expressionType: ExpressionTypes.Sql,
  });
  render(setup({ value }), {
    useDndKit: true,
    store,
  });
  expect(await screen.findByText('COUNT(*)')).toBeInTheDocument();
});

test('renders the pill using the column verbose_name when one is set', async () => {
  const value = new AdhocFilter({
    expressionType: ExpressionTypes.Simple,
    subject: 'num',
    operator: '>',
    comparator: '500',
    clause: Clauses.Where,
  });
  render(
    setup({
      value,
      columns: [
        {
          id: 1,
          type: 'BIGINT',
          type_generic: GenericDataType.Numeric,
          column_name: 'num',
          verbose_name: 'total_count',
        },
      ],
    }),
    {
      useDndKit: true,
      store,
    },
  );
  expect(await screen.findByText('total_count > 500')).toBeInTheDocument();
});

test('renders options with saved metric', async () => {
  render(
    setup({
      formData: {
        ...baseFormData,
        metrics: ['saved_metric'],
      },
    }),
    {
      useDndKit: true,
      store,
    },
  );
  expect(
    await screen.findByText('Drop columns/metrics here or click'),
  ).toBeInTheDocument();
});

test('renders options with column', async () => {
  render(
    setup({
      columns: [
        {
          id: 1,
          type: 'VARCHAR',
          type_generic: GenericDataType.String,
          column_name: 'Column',
        },
      ],
    }),
    {
      useDndKit: true,
      store,
    },
  );
  expect(
    await screen.findByText('Drop columns/metrics here or click'),
  ).toBeInTheDocument();
});

test('renders options with adhoc metric', async () => {
  const adhocMetric = new AdhocMetric({
    expression: 'AVG(birth_names.num)',
    metric_name: 'avg__num',
  });
  render(
    setup({
      formData: {
        ...baseFormData,
        metrics: [adhocMetric as unknown as QueryFormMetric],
      },
    }),
    {
      useDndKit: true,
      store,
    },
  );
  expect(
    await screen.findByText('Drop columns/metrics here or click'),
  ).toBeInTheDocument();
});

test('cannot drop a column that is not part of the simple column selection', async () => {
  const adhocMetric = new AdhocMetric({
    expression: 'AVG(birth_names.num)',
    metric_name: 'avg__num',
  });
  render(
    setup({
      formData: {
        ...baseFormData,
        metrics: [adhocMetric as unknown as QueryFormMetric],
      },
      columns: [{ column_name: 'order_date' }],
    }),
    {
      useDndKit: true,
      store,
    },
  );

  // A column missing from the simple column selection is rejected by canDrop,
  // so no filter popover opens.
  act(() => {
    simulateDrop(captured, {
      type: DndItemType.Column,
      value: { column_name: 'address_line1' } as any,
    });
  });
  expect(screen.queryByTestId('filter-edit-popover')).not.toBeInTheDocument();

  // An acceptable column opens the popover prefilled with that column.
  act(() => {
    simulateDrop(captured, {
      type: DndItemType.Column,
      value: { column_name: 'order_date' } as any,
    });
  });
  const filterConfigPopup = await screen.findByTestId('filter-edit-popover');
  expect(within(filterConfigPopup).getByText('order_date')).toBeInTheDocument();

  fireEvent.keyDown(filterConfigPopup, {
    key: 'Escape',
    code: 'Escape',
    keyCode: 27,
    charCode: 27,
  });
  await waitFor(() =>
    expect(screen.queryByTestId('filter-edit-popover')).not.toBeInTheDocument(),
  );

  // A metric type is accepted (adhoc metrics are allowed here).
  act(() => {
    simulateDrop(captured, {
      type: DndItemType.Metric,
      value: {
        metric_name: 'metric_a',
        expression: 'AGG(metric_a)',
        uuid: '1',
      } as any,
    });
  });
  const metricPopup = await screen.findByTestId('filter-edit-popover');
  expect(within(metricPopup).getByTestId('react-ace')).toHaveTextContent(
    'AGG(metric_a)',
  );
});

test('when disallow_adhoc_metrics is set, can drop a column from the simple column selection', async () => {
  const adhocMetric = new AdhocMetric({
    expression: 'AVG(birth_names.num)',
    metric_name: 'avg__num',
  });
  render(
    setup({
      formData: {
        ...baseFormData,
        metrics: [adhocMetric as unknown as QueryFormMetric],
      },
      datasource: {
        ...PLACEHOLDER_DATASOURCE,
        extra: '{ "disallow_adhoc_metrics": true }',
      },
      columns: [{ column_name: 'column_a' }, { column_name: 'column_b' }],
    }),
    {
      useDndKit: true,
      store,
    },
  );

  act(() => {
    simulateDrop(captured, {
      type: DndItemType.Column,
      value: { column_name: 'column_b' } as any,
    });
  });

  const filterConfigPopup = await screen.findByTestId('filter-edit-popover');
  expect(within(filterConfigPopup).getByText('column_b')).toBeInTheDocument();
});

test('dropping a temporal column adds a time filter with the dataset default time filter', async () => {
  const column = { column_name: 'ds', is_dttm: true };
  render(
    setup({
      datasource: {
        ...PLACEHOLDER_DATASOURCE,
        columns: [column],
        extra: JSON.stringify({ default_time_filter: 'Last day' }),
      },
      columns: [column],
    }),
    { useDndKit: true, store },
  );

  act(() => {
    simulateDrop(captured, { type: DndItemType.Column, value: column });
  });

  const filterConfigPopup = await screen.findByTestId('filter-edit-popover');
  expect(within(filterConfigPopup).getByText('Last day')).toBeInTheDocument();
});

test('when disallow_adhoc_metrics is set, cannot drop anything but a simple column selection', async () => {
  const adhocMetric = new AdhocMetric({
    expression: 'AVG(birth_names.num)',
    metric_name: 'avg__num',
  });
  render(
    setup({
      formData: {
        ...baseFormData,
        metrics: [adhocMetric as unknown as QueryFormMetric],
      },
      datasource: {
        ...PLACEHOLDER_DATASOURCE,
        extra: '{ "disallow_adhoc_metrics": true }',
      },
      columns: [{ column_name: 'column_a' }, { column_name: 'column_c' }],
    }),
    {
      useDndKit: true,
      store,
    },
  );

  // A metric is rejected when adhoc metrics are disallowed.
  act(() => {
    simulateDrop(captured, {
      type: DndItemType.Metric,
      value: { metric_name: 'metric_a', uuid: '1' } as any,
    });
  });
  expect(screen.queryByTestId('filter-edit-popover')).not.toBeInTheDocument();

  // An adhoc metric option is likewise rejected.
  act(() => {
    simulateDrop(captured, {
      type: DndItemType.AdhocMetricOption,
      value: { metric_name: 'avg__num', uuid: '2' } as any,
    });
  });
  expect(screen.queryByTestId('filter-edit-popover')).not.toBeInTheDocument();

  // A column from the simple selection is accepted.
  act(() => {
    simulateDrop(captured, {
      type: DndItemType.Column,
      value: { column_name: 'column_c' } as any,
    });
  });
  const filterConfigPopup = await screen.findByTestId('filter-edit-popover');
  expect(within(filterConfigPopup).getByText('column_c')).toBeInTheDocument();
});

test('calls onChange when close is clicked and canDelete is true', () => {
  const value1 = new AdhocFilter({
    sqlExpression: 'COUNT(*)',
    expressionType: ExpressionTypes.Sql,
  });
  const value2 = new AdhocFilter({
    expressionType: ExpressionTypes.Simple,
    subject: 'col',
    comparator: 'val',
    operator: Operators.Equals,
  });
  const canDelete = jest.fn();
  canDelete.mockReturnValue(true);
  render(setup({ value: [value1, value2], additionalProps: { canDelete } }), {
    useDndKit: true,
    store,
  });
  fireEvent.click(screen.getAllByTestId('remove-control-button')[0]);
  expect(canDelete).toHaveBeenCalled();
  expect(defaultProps.onChange).toHaveBeenCalledWith([value2]);
});

test('onChange is not called when close is clicked and canDelete is false', () => {
  const value1 = new AdhocFilter({
    sqlExpression: 'COUNT(*)',
    expressionType: ExpressionTypes.Sql,
  });
  const value2 = new AdhocFilter({
    expressionType: ExpressionTypes.Simple,
    subject: 'col',
    comparator: 'val',
    operator: Operators.Equals,
  });
  const canDelete = jest.fn();
  canDelete.mockReturnValue(false);
  render(setup({ value: [value1, value2], additionalProps: { canDelete } }), {
    useDndKit: true,
    store,
  });
  fireEvent.click(screen.getAllByTestId('remove-control-button')[0]);
  expect(canDelete).toHaveBeenCalled();
  expect(defaultProps.onChange).not.toHaveBeenCalled();
});

test('onChange is not called when close is clicked and canDelete is string, warning is displayed', async () => {
  const value1 = new AdhocFilter({
    sqlExpression: 'COUNT(*)',
    expressionType: ExpressionTypes.Sql,
  });
  const value2 = new AdhocFilter({
    expressionType: ExpressionTypes.Simple,
    subject: 'col',
    comparator: 'val',
    operator: Operators.Equals,
  });
  const canDelete = jest.fn();
  canDelete.mockReturnValue('Test warning');
  render(setup({ value: [value1, value2], additionalProps: { canDelete } }), {
    useDndKit: true,
    store,
  });
  fireEvent.click(screen.getAllByTestId('remove-control-button')[0]);
  expect(canDelete).toHaveBeenCalled();
  expect(defaultProps.onChange).not.toHaveBeenCalled();
  expect(await screen.findByText('Test warning')).toBeInTheDocument();
});

test('Filter control commits a compatible Cube dimension as a filter subject', async () => {
  const onChange = jest.fn();
  const semanticColumns = [
    {
      column_name: 'order_date',
      verbose_name: 'Order Date',
      type: 'TIMESTAMP',
      id: 10,
    },
    {
      column_name: 'category',
      verbose_name: 'Product Category',
      type: 'VARCHAR(255)',
      id: 11,
    },
  ] as ColumnMeta[];
  const semanticDatasource = {
    ...PLACEHOLDER_DATASOURCE,
    type: 'semantic_view',
    semantic_view_features: [],
    columns: semanticColumns,
  } as unknown as Datasource;

  const semanticStore = mockStore({
    explore: {
      datasource: {
        type: 'semantic_view',
        id: 1,
        semantic_view_features: [],
      },
    },
  });

  render(
    setup({
      columns: semanticColumns,
      datasource: semanticDatasource,
      additionalProps: { onChange },
    }),
    { useDndKit: true, store: semanticStore },
  );

  fireEvent.click(screen.getByText('Drop columns/metrics here or click'));

  const subjectSelect = await screen.findByRole('combobox', {
    name: 'Select subject',
  });
  fireEvent.mouseDown(subjectSelect);

  const dropdown = await waitFor(() => {
    const list = document.querySelector(
      '.ant-select-dropdown-list',
    ) as HTMLElement;
    if (!list) throw new Error('dropdown not open');
    return list;
  });
  expect(within(dropdown).getByText('Product Category')).toBeInTheDocument();
  fireEvent.click(within(dropdown).getByText('Product Category'));

  const operatorSelect = await screen.findByRole('combobox', {
    name: /^Select operator/,
  });
  fireEvent.mouseDown(operatorSelect);
  const operatorOption = await screen.findByText('Is not null');
  fireEvent.click(operatorOption);

  const saveButton = await screen.findByRole('button', { name: 'Save' });
  await waitFor(() => expect(saveButton).toBeEnabled());
  fireEvent.click(saveButton);

  await waitFor(() => {
    expect(onChange).toHaveBeenCalledWith([
      expect.objectContaining({
        subject: 'category',
        operator: 'IS NOT NULL',
      }),
    ]);
  });
});

test('Explore Filters distinguishes semantic dimensions with duplicate labels', async () => {
  const columns = semanticViewDimensionsToColumns([
    { name: 'CUSTOMERS.REGION', type: 'string', verbose_name: 'Region' },
    { name: 'ORDERS.REGION', type: 'string', verbose_name: 'Region' },
  ]) as ColumnMeta[];
  const datasource = {
    ...PLACEHOLDER_DATASOURCE,
    type: 'semantic_view',
    columns,
  } as unknown as Datasource;
  render(setup({ columns, datasource }), { useDndKit: true, store });

  fireEvent.click(screen.getByText('Drop columns/metrics here or click'));
  const subjectSelect = await screen.findByRole('combobox', {
    name: 'Select subject',
  });
  fireEvent.mouseDown(subjectSelect);
  const dropdown = await waitFor(() => {
    const list = document.querySelector('.ant-select-dropdown-list');
    if (!list) throw new Error('dropdown not open');
    return list as HTMLElement;
  });
  expect(within(dropdown).getAllByTestId('semantic-member-id')).toHaveLength(2);
  await userEvent.type(subjectSelect, 'ORDERS.REGION');
  expect(within(dropdown).getAllByTestId('semantic-member-id')).toHaveLength(1);
  fireEvent.click(within(dropdown).getByText('ORDERS.REGION'));
  expect(
    screen
      .getByTestId('select-element')
      .querySelector('[data-test="semantic-member-id"]'),
  ).toHaveTextContent('ORDERS.REGION');
});

test.each([undefined, 'old-title-version', 'cube-member-id-v1'])(
  'existing filter popover retains form selection provenance %s',
  async version => {
    const get = jest.spyOn(SupersetClient, 'get').mockResolvedValue({
      json: { result: ['US'] },
      response: new Response(),
    });
    try {
      const columns = [
        { column_name: 'country', type: 'VARCHAR', id: 1 },
      ] as ColumnMeta[];
      const datasource = {
        ...PLACEHOLDER_DATASOURCE,
        type: 'semantic_view',
        id: 1,
        columns,
        filter_select: true,
        semantic_selection_version: 'cube-member-id-v1',
        semantic_view_features: [],
      } as unknown as Datasource;
      const value = new AdhocFilter({
        expressionType: ExpressionTypes.Simple,
        subject: 'country',
        operator: 'IN',
        operatorId: Operators.In,
        comparator: ['US'],
        clause: Clauses.Where,
      });
      const mapped = dndAdhocFilterControl.mapStateToProps!(
        {
          slice: { slice_id: 1 },
          form_data: { ...baseFormData, semantic_selection_version: version },
          datasource: datasource as unknown as ControlPanelState['datasource'],
          controls: {},
          common: {},
        },
        { type: 'DndFilterSelect' },
      );
      render(
        setup({
          columns,
          datasource,
          value,
          additionalProps: {
            semanticSelectionVersion: mapped.semanticSelectionVersion,
          },
        }),
        { useDndKit: true, store },
      );
      // The test wrapper's default DndContext starts dragging on pointer-down;
      // Explore requires 5px of movement. Exercise the click without a drag.
      fireEvent.click(screen.getByText(/country/));
      await userEvent.click(
        await screen.findByRole('combobox', { name: 'Comparator option' }),
      );
      await waitFor(() => expect(get).toHaveBeenCalled());
      const endpoint = get.mock.calls.at(-1)?.[0].endpoint;
      expect(
        new URL(endpoint!, 'http://localhost').searchParams.get(
          'semantic_selection_version',
        ),
      ).toBe(version ?? null);
    } finally {
      get.mockRestore();
    }
  },
);
