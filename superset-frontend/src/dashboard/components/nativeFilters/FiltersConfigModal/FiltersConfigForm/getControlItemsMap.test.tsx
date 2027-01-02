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
import { DatasourceType, Filter, NativeFilterType } from '@superset-ui/core';
import type { CustomControlItem } from '@superset-ui/chart-controls';
import {
  fireEvent,
  render,
  screen,
  userEvent,
} from 'spec/helpers/testing-library';
import type { FormInstance } from '@superset-ui/core/components';
import selectControlPanel from 'src/filters/components/Select/controlPanel';
import getControlItemsMap, { ControlItemsProps } from './getControlItemsMap';
import {
  getControlItems,
  setNativeFilterFieldValues,
  doesColumnMatchFilterType,
} from './utils';

jest.mock('./utils', () => ({
  getControlItems: jest.fn(),
  setNativeFilterFieldValues: jest.fn(),
  doesColumnMatchFilterType: jest.fn(),
}));

// Mock ColumnSelect to test filterValues logic
jest.mock('./ColumnSelect', () => ({
  ColumnSelect: ({
    filterValues,
  }: {
    filterValues: (column: any) => boolean;
  }) => {
    const columns = [
      { name: 'col1', filterable: true },
      { name: 'col2', filterable: false },
      { name: 'col3', filterable: true },
    ];
    return (
      <>
        {columns.filter(filterValues).map(column => (
          <div key={column.name}>{column.name}</div>
        ))}
      </>
    );
  },
}));

const formMock: FormInstance = {
  focusField: () => {},
  getFieldWarning: () => [],
  setFieldValue: () => {},
  scrollToField: () => {},
  getFieldInstance: () => {},
  getFieldValue: () => {},
  getFieldsValue: () => {},
  getFieldError: () => [],
  getFieldsError: () => [],
  isFieldsTouched: () => false,
  isFieldTouched: () => false,
  isFieldValidating: () => false,
  isFieldsValidating: () => false,
  resetFields: () => {},
  setFields: () => {},
  setFieldsValue: () => {},
  validateFields: () => Promise.resolve(),
  submit: () => {},
};

const filterMock: Filter = {
  cascadeParentIds: [],
  defaultDataMask: {},
  id: 'mock',
  name: 'mock',
  scope: {
    rootPath: [],
    excluded: [],
  },
  filterType: '',
  targets: [{}],
  controlValues: {},
  type: NativeFilterType.NativeFilter,
  description: '',
};

const createProps = (): ControlItemsProps => ({
  expanded: false,
  datasetId: 1,
  disabled: false,
  forceUpdate: jest.fn(),
  form: formMock,
  filterId: 'filterId',
  filterToEdit: filterMock,
  filterType: 'filterType',
  formChanged: jest.fn(),
});

const createControlItems = () => [
  null,
  false,
  {},
  { name: 'name_1', config: { renderTrigger: true, resetConfig: true } },
  { name: 'groupby', config: { multiple: true, required: false } },
];

beforeEach(() => {
  jest.clearAllMocks();
});

function renderControlItems(
  controlItemsMap: ReturnType<typeof getControlItemsMap>,
) {
  return render(
    <>
      {Object.values(controlItemsMap.controlItems).map(value => value.element)}
    </>,
  );
}

test('Should render null when has no "formFilter"', () => {
  const props = createProps();
  const controlItemsMap = getControlItemsMap(props);
  const { container } = renderControlItems(controlItemsMap);
  expect(container.children).toHaveLength(0);
});

test('Should render null when has no "formFilter.filterType" is falsy value', () => {
  const props = createProps();
  const controlItemsMap = getControlItemsMap({
    ...props,
    filterType: 'filterType',
  });
  const { container } = renderControlItems(controlItemsMap);
  expect(container.children).toHaveLength(0);
});

test('Should render null empty when "getControlItems" return []', () => {
  const props = createProps();
  (getControlItems as jest.Mock).mockReturnValue([]);
  const controlItemsMap = getControlItemsMap(props);
  const { container } = renderControlItems(controlItemsMap);
  expect(container.children).toHaveLength(0);
});

test('Should render null empty when "getControlItems" return enableSingleValue', () => {
  const props = createProps();
  (getControlItems as jest.Mock).mockReturnValue([
    { name: 'enableSingleValue', config: { renderTrigger: true } },
  ]);
  const controlItemsMap = getControlItemsMap(props);
  const { container } = renderControlItems(controlItemsMap);
  expect(container.children).toHaveLength(0);
});

test('Should render null empty when "controlItems" are falsy', () => {
  const props = createProps();
  const controlItems = [null, false, {}, { config: { renderTrigger: false } }];
  (getControlItems as jest.Mock).mockReturnValue(controlItems);
  const controlItemsMap = getControlItemsMap(props);
  const { container } = renderControlItems(controlItemsMap);
  expect(container.children).toHaveLength(0);
});

test('Should render ControlItems', () => {
  const props = createProps();

  const controlItems = [
    ...createControlItems(),
    { name: 'name_2', config: { renderTrigger: true } },
  ];
  (getControlItems as jest.Mock).mockReturnValue(controlItems);
  const controlItemsMap = getControlItemsMap(props);
  renderControlItems(controlItemsMap);
  expect(screen.getAllByRole('checkbox')).toHaveLength(2);
});

test('Clicking on checkbox', async () => {
  const props = createProps();
  (getControlItems as jest.Mock).mockReturnValue(createControlItems());
  const controlItemsMap = getControlItemsMap(props);
  renderControlItems(controlItemsMap);
  expect(props.forceUpdate).not.toHaveBeenCalled();
  expect(setNativeFilterFieldValues).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole('checkbox'));
  expect(setNativeFilterFieldValues).toHaveBeenCalled();
  expect(props.forceUpdate).toHaveBeenCalled();
});

test('excludes displayFormat from the generic checkbox control items', () => {
  const props = createProps();
  (getControlItems as jest.Mock).mockReturnValue([
    {
      name: 'displayFormat',
      config: { renderTrigger: true, label: 'Display format' },
    },
  ]);
  const controlItemsMap = getControlItemsMap(props);
  expect(controlItemsMap.controlItems).not.toHaveProperty('displayFormat');
  renderControlItems(controlItemsMap);
  expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
});

test('Clicking on checkbox when resetConfig:false', async () => {
  const props = createProps();
  (getControlItems as jest.Mock).mockReturnValue([
    { name: 'name_1', config: { renderTrigger: true, resetConfig: false } },
  ]);
  const controlItemsMap = getControlItemsMap(props);
  renderControlItems(controlItemsMap);
  expect(props.forceUpdate).not.toHaveBeenCalled();
  expect(setNativeFilterFieldValues).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole('checkbox'));
  expect(props.forceUpdate).toHaveBeenCalled();
  expect(setNativeFilterFieldValues).not.toHaveBeenCalled();
});

function mockColumnSelectControlItem() {
  (getControlItems as jest.Mock).mockReturnValue([
    {
      name: 'groupby',
      config: { label: 'Column', multiple: false, required: false },
    },
  ]);
}

test('stores the checked state, not the change event, for a requiredFirst control', async () => {
  const props = createProps();
  // Same flags as the Select filter's real `defaultToFirstItem` control.
  (getControlItems as jest.Mock).mockReturnValue([
    {
      name: 'defaultToFirstItem',
      config: {
        renderTrigger: true,
        requiredFirst: true,
        resetConfig: true,
        affectsDataMask: true,
      },
    },
  ]);
  const controlItemsMap = getControlItemsMap(props);
  renderControlItems(controlItemsMap);

  await userEvent.click(screen.getByRole('checkbox'));
  expect(setNativeFilterFieldValues).toHaveBeenCalledWith(
    props.form,
    props.filterId,
    { requiredFirst: { defaultToFirstItem: true } },
  );

  (setNativeFilterFieldValues as jest.Mock).mockClear();
  await userEvent.click(screen.getByRole('checkbox'));
  expect(setNativeFilterFieldValues).toHaveBeenCalledWith(
    props.form,
    props.filterId,
    { requiredFirst: { defaultToFirstItem: false } },
  );
});

test('only renders filterable columns when doesColumnMatchFilterType returns true', () => {
  mockColumnSelectControlItem();
  (doesColumnMatchFilterType as jest.Mock).mockReturnValue(true);
  const props = {
    ...createProps(),
    formFilter: { filterType: 'filterType' },
  };
  // @ts-expect-error: bypass incomplete formFilter type for test
  const element = getControlItemsMap(props).mainControlItems.groupby
    .element as React.ReactElement;
  render(element);
  expect(screen.getByText('col1')).toBeInTheDocument();
  expect(screen.getByText('col3')).toBeInTheDocument();
  expect(screen.queryByText('col2')).not.toBeInTheDocument();
});

test('renders no columns when doesColumnMatchFilterType returns false', () => {
  mockColumnSelectControlItem();
  (doesColumnMatchFilterType as jest.Mock).mockReturnValue(false);
  const props = {
    ...createProps(),
    formFilter: { filterType: 'filterType' },
  };
  // @ts-expect-error: bypass incomplete formFilter type for test
  const element = getControlItemsMap(props).mainControlItems.groupby
    .element as React.ReactElement;
  render(element);
  expect(screen.queryByText('col1')).not.toBeInTheDocument();
  expect(screen.queryByText('col3')).not.toBeInTheDocument();
  expect(screen.queryByText('col2')).not.toBeInTheDocument();
});
test('passes the datasource type so semantic range filters can require numeric columns', () => {
  mockColumnSelectControlItem();
  (doesColumnMatchFilterType as jest.Mock).mockReturnValue(true);
  const props = {
    ...createProps(),
    datasourceType: DatasourceType.SemanticView,
    formFilter: { filterType: 'filter_range' },
  };
  // @ts-expect-error: bypass incomplete formFilter type for test
  const element = getControlItemsMap(props).mainControlItems.groupby
    .element as React.ReactElement;
  render(element);
  expect(doesColumnMatchFilterType).toHaveBeenCalledWith(
    'filter_range',
    expect.objectContaining({ name: 'col1' }),
    DatasourceType.SemanticView,
  );
});

const findSelectControl = (name: string): CustomControlItem => {
  const control = selectControlPanel.controlPanelSections
    .flatMap(section => section?.controlSetRows ?? [])
    .flat()
    .find(
      (item): item is CustomControlItem =>
        typeof item === 'object' &&
        item !== null &&
        'name' in item &&
        item.name === name,
    );
  if (!control) {
    throw new Error(`Missing select control: ${name}`);
  }
  return control;
};

const renderAutoSelectControl = (controlValues: Record<string, boolean>) => {
  (getControlItems as jest.Mock).mockReturnValue([
    findSelectControl('autoSelectSingleValue'),
  ]);
  const props = {
    ...createProps(),
    filterToEdit: { ...filterMock, controlValues },
    formFilter: { filterType: 'filter_select', controlValues },
  };
  // @ts-expect-error: bypass incomplete formFilter type for test
  renderControlItems(getControlItemsMap(props));
  return screen.getByRole('checkbox', {
    name: /Auto-select when only one value is available/,
  });
};

test('the auto-select control is available on a plain Value filter', () => {
  expect(renderAutoSelectControl({})).toBeEnabled();
});

test.each(['inverseSelection', 'defaultToFirstItem'])(
  'the auto-select control is greyed out with a reason while %s is on',
  async controlName => {
    const checkbox = renderAutoSelectControl({ [controlName]: true });

    expect(checkbox).toBeDisabled();
    // The tooltip hangs on the span around the form item; the disabled
    // checkbox itself takes no pointer events.
    const tooltipTrigger = checkbox.closest('.ant-form-item')
      ?.parentElement as HTMLElement;
    fireEvent.mouseEnter(tooltipTrigger);
    expect(
      await screen.findByText(
        'Not available with "Inverse selection" or "Select first filter value by default".',
      ),
    ).toBeInTheDocument();
  },
);

test('enabling auto-select discards a null configured default', async () => {
  const props = createProps();
  jest
    .mocked(getControlItems)
    .mockReturnValue([findSelectControl('autoSelectSingleValue')]);
  props.filterToEdit = {
    ...filterMock,
    defaultDataMask: { filterState: { value: null } },
  };
  renderControlItems(getControlItemsMap(props));
  await userEvent.click(screen.getByRole('checkbox'));
  expect(setNativeFilterFieldValues).toHaveBeenCalledWith(
    formMock,
    'filterId',
    {
      defaultDataMask: { filterState: {}, extraFormData: {} },
    },
  );
});

test('enabling auto-select discards a empty-array configured default', async () => {
  const props = createProps();
  jest
    .mocked(getControlItems)
    .mockReturnValue([findSelectControl('autoSelectSingleValue')]);
  props.filterToEdit = {
    ...filterMock,
    defaultDataMask: { filterState: { value: [] } },
  };
  renderControlItems(getControlItemsMap(props));
  await userEvent.click(screen.getByRole('checkbox'));
  expect(setNativeFilterFieldValues).toHaveBeenCalledWith(
    formMock,
    'filterId',
    {
      defaultDataMask: { filterState: {}, extraFormData: {} },
    },
  );
});

test('enabling auto-select preserves a nonempty configured default', async () => {
  const props = createProps();
  jest
    .mocked(getControlItems)
    .mockReturnValue([findSelectControl('autoSelectSingleValue')]);
  props.filterToEdit = {
    ...filterMock,
    defaultDataMask: { filterState: { value: ['chosen'] } },
  };
  renderControlItems(getControlItemsMap(props));
  await userEvent.click(screen.getByRole('checkbox'));
  expect(setNativeFilterFieldValues).not.toHaveBeenCalled();
});

const HIDE_WHEN_EMPTY_LABEL = /Hide filter when it has no values/;
const HIDE_WHEN_EMPTY_BLOCKED =
  'Not available with a default value, "Filter value is required" or "Select first filter value by default".';

const renderSelectControl = (
  name: string,
  label: RegExp,
  controlValues: Record<string, boolean>,
  defaultDataMask: Filter['defaultDataMask'] = {},
) => {
  (getControlItems as jest.Mock).mockReturnValue([findSelectControl(name)]);
  const props = {
    ...createProps(),
    filterToEdit: { ...filterMock, controlValues, defaultDataMask },
    formFilter: { filterType: 'filter_select', controlValues, defaultDataMask },
  };
  // @ts-expect-error: bypass incomplete formFilter type for test
  renderControlItems(getControlItemsMap(props));
  return screen.getByRole('checkbox', { name: label });
};

const expectTooltip = async (checkbox: HTMLElement, text: string) => {
  // The tooltip hangs on the span around the form item; the disabled
  // checkbox itself takes no pointer events.
  const tooltipTrigger = checkbox.closest('.ant-form-item')
    ?.parentElement as HTMLElement;
  fireEvent.mouseEnter(tooltipTrigger);
  expect(await screen.findByText(text)).toBeInTheDocument();
};

test('the hide-when-empty control is available on a plain Value filter', () => {
  expect(
    renderSelectControl('hideWhenEmpty', HIDE_WHEN_EMPTY_LABEL, {}),
  ).toBeEnabled();
});

test.each(['enableEmptyFilter', 'defaultToFirstItem'])(
  'the hide-when-empty control is greyed out with a reason while %s is on',
  async controlName => {
    const checkbox = renderSelectControl(
      'hideWhenEmpty',
      HIDE_WHEN_EMPTY_LABEL,
      { [controlName]: true },
    );

    expect(checkbox).toBeDisabled();
    await expectTooltip(checkbox, HIDE_WHEN_EMPTY_BLOCKED);
  },
);

test('the hide-when-empty control is greyed out while the filter has a default value', async () => {
  const checkbox = renderSelectControl(
    'hideWhenEmpty',
    HIDE_WHEN_EMPTY_LABEL,
    {},
    { filterState: { value: ['US'] } },
  );

  expect(checkbox).toBeDisabled();
  await expectTooltip(checkbox, HIDE_WHEN_EMPTY_BLOCKED);
});

test('an empty default value does not block the hide-when-empty control', () => {
  expect(
    renderSelectControl(
      'hideWhenEmpty',
      HIDE_WHEN_EMPTY_LABEL,
      {},
      { filterState: { value: null } },
    ),
  ).toBeEnabled();
});

test.each([
  ['enableEmptyFilter', /Filter value is required/],
  ['defaultToFirstItem', /Select first filter value by default/],
])(
  '%s is greyed out with a reason while hide-when-empty is on',
  async (controlName, label) => {
    const checkbox = renderSelectControl(controlName, label, {
      hideWhenEmpty: true,
    });

    expect(checkbox).toBeDisabled();
    await expectTooltip(
      checkbox,
      'Not available with "Hide filter when it has no values".',
    );
  },
);

test('a checked control stays enabled so a conflicting saved combination can be undone', () => {
  const checkbox = renderSelectControl('hideWhenEmpty', HIDE_WHEN_EMPTY_LABEL, {
    hideWhenEmpty: true,
    enableEmptyFilter: true,
  });

  expect(checkbox).toBeEnabled();
});

test('the hide-when-empty control is greyed out once "Filter has default value" is checked, before a value is picked', () => {
  (getControlItems as jest.Mock).mockReturnValue([
    findSelectControl('hideWhenEmpty'),
  ]);
  const props = {
    ...createProps(),
    hasDefaultValue: true,
    formFilter: { filterType: 'filter_select', controlValues: {} },
  };
  // @ts-expect-error: bypass incomplete formFilter type for test
  renderControlItems(getControlItemsMap(props));

  expect(
    screen.getByRole('checkbox', { name: HIDE_WHEN_EMPTY_LABEL }),
  ).toBeDisabled();
});

test.each([
  ['a scalar 0 default saved outside the modal', { filterState: { value: 0 } }],
  ['no default left in the form', null],
])(
  'the hide-when-empty control follows the form mask when the default checkbox is off: %s',
  (_, defaultDataMask) => {
    (getControlItems as jest.Mock).mockReturnValue([
      findSelectControl('hideWhenEmpty'),
    ]);
    const props = {
      ...createProps(),
      hasDefaultValue: false,
      filterToEdit: {
        ...filterMock,
        controlValues: {},
        defaultDataMask: { filterState: { value: 0 } },
      },
      formFilter: {
        filterType: 'filter_select',
        controlValues: {},
        defaultDataMask,
      },
    };
    // @ts-expect-error: bypass incomplete formFilter type for test
    renderControlItems(getControlItemsMap(props));

    const checkbox = screen.getByRole('checkbox', {
      name: HIDE_WHEN_EMPTY_LABEL,
    });
    expect((checkbox as HTMLInputElement).disabled).toBe(!!defaultDataMask);
  },
);

test('a control checked in this form is still greyed out by a conflicting control', () => {
  (getControlItems as jest.Mock).mockReturnValue([
    findSelectControl('autoSelectSingleValue'),
  ]);
  const props = {
    ...createProps(),
    formFilter: {
      filterType: 'filter_select',
      controlValues: { autoSelectSingleValue: true, inverseSelection: true },
    },
  };
  // @ts-expect-error: bypass incomplete formFilter type for test
  renderControlItems(getControlItemsMap(props));

  expect(
    screen.getByRole('checkbox', {
      name: /Auto-select when only one value is available/,
    }),
  ).toBeDisabled();
});
