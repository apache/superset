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
import {
  render,
  screen,
  fireEvent,
  waitFor,
  userEvent,
  within,
} from 'spec/helpers/testing-library';
import { colord } from 'colord';
import {
  BoundUnit,
  ColorSchemeEnum,
  Comparator,
  ConditionJoin,
  FormattingIcon,
  ObjectFormattingEnum,
  PercentDenominator,
} from '@superset-ui/chart-controls';
import { GenericDataType } from '@apache-superset/core/common';
import { FormattingPopoverContent } from './FormattingPopoverContent';

const mockOnChange = jest.fn();

const columns = [
  { label: 'Column 1', value: 'column1', dataType: GenericDataType.Numeric },
  { label: 'Column 2', value: 'column2', dataType: GenericDataType.Numeric },
];

const columnsStringType = [
  { label: 'Column 1', value: 'column1', dataType: GenericDataType.String },
  { label: 'Column 2', value: 'column2', dataType: GenericDataType.String },
];

const columnsBooleanType = [
  { label: 'Column 1', value: 'column1', dataType: GenericDataType.Boolean },
  { label: 'Column 2', value: 'column2', dataType: GenericDataType.Boolean },
];

const mixColumns = [
  { label: 'Name', value: 'name', dataType: GenericDataType.String },
  { label: 'Sales', value: 'sales', dataType: GenericDataType.Numeric },
  { label: 'Active', value: 'active', dataType: GenericDataType.Boolean },
];

const extraColorChoices = [
  {
    label: 'Colors',
    colors: [ColorSchemeEnum.Green, ColorSchemeEnum.Red],
  },
];

// This form uses `requiredMark="optional"`, so antd appends a literal
// "(optional)" suffix inside the <label> of any non-required field (see
// antd's FormItemLabel.js). Min bound/Max bound are intentionally optional,
// so every label query for them — positive or negative — needs `exact: false`
// to match regardless of that suffix.
const boundLabelOptions = { exact: false };

const getBoundInputs = () => ({
  minBoundInput: screen.getByLabelText('Min bound', boundLabelOptions),
  maxBoundInput: screen.getByLabelText('Max bound', boundLabelOptions),
});

// The shared `selectOption` helper (spec/helpers/testing-library) resolves
// the open dropdown via `document.querySelector('.ant-select-dropdown-list')`
// -- the first match anywhere in the document -- which is safe only when a
// test opens a single Select. This `Select` (from `@superset-ui/core/components`)
// portals its popup to <body>, and antd never removes a closed dropdown's list
// node afterward, so a stale closed list from an earlier Select would win any
// *unscoped* "first match" query. Scope explicitly to the target Select's own
// open popup.
const selectFieldOption = async (option: string, selectName: string) => {
  const trigger = await screen.findByRole('combobox', { name: selectName });
  await userEvent.click(trigger);
  // closed dropdowns keep a hidden node, so only an open one is a match
  const dropdown = await waitFor(() => {
    const open = Array.from(
      document.querySelectorAll<HTMLElement>('.ant-select-dropdown'),
    ).filter(el => !el.classList.contains('ant-select-dropdown-hidden'));
    expect(open.length).toBeGreaterThan(0);
    return open[open.length - 1];
  });
  const item = await within(dropdown).findByText(option);
  await userEvent.click(item);
};

test('renders FormattingPopoverContent component', () => {
  render(
    <FormattingPopoverContent
      onChange={mockOnChange}
      columns={columns}
      extraColorChoices={extraColorChoices}
    />,
  );

  // Assert that the component renders correctly
  expect(screen.getByLabelText('Column')).toBeInTheDocument();
  expect(screen.getByLabelText('Color scheme')).toBeInTheDocument();
  expect(screen.getByLabelText('Operator')).toBeInTheDocument();
  expect(screen.queryByLabelText('Left value')).not.toBeInTheDocument();
  expect(screen.queryByLabelText('Right value')).not.toBeInTheDocument();
  expect(screen.getByText('Apply')).toBeInTheDocument();
});

test('calls onChange when Apply button is clicked', async () => {
  render(
    <FormattingPopoverContent
      onChange={mockOnChange}
      columns={columns}
      extraColorChoices={extraColorChoices}
    />,
  );

  // Simulate user interaction by clicking the Apply button
  fireEvent.click(screen.getByText('Apply'));

  // Assert that the onChange function is called with the correct config
  await waitFor(() => {
    expect(mockOnChange).toHaveBeenCalled();
  });
});

test('renders the correct input fields based on the selected operator', async () => {
  render(
    <FormattingPopoverContent
      onChange={mockOnChange}
      columns={columns}
      extraColorChoices={extraColorChoices}
    />,
  );

  // Select the 'Between' operator
  fireEvent.change(screen.getAllByLabelText('Operator')[0], {
    target: { value: Comparator.Between },
  });
  fireEvent.click(await screen.findByTitle('< x <'));

  // Assert that the left and right value inputs are rendered
  expect(await screen.findByLabelText('Left value')).toBeInTheDocument();
  expect(await screen.findByLabelText('Right value')).toBeInTheDocument();
});

test('renders None for operator when Green for increase is selected', async () => {
  const { container } = render(
    <FormattingPopoverContent
      onChange={mockOnChange}
      columns={columns}
      extraColorChoices={extraColorChoices}
    />,
  );

  const colorPickerTrigger = container.querySelector(
    '.ant-color-picker-trigger',
  );
  expect(colorPickerTrigger).toBeInTheDocument();
  await userEvent.click(colorPickerTrigger!);

  await waitFor(() => {
    expect(
      document.querySelector('.ant-color-picker-presets-items'),
    ).toBeInTheDocument();
  });

  const presets = document.querySelectorAll('.ant-color-picker-presets-color');
  // The extra "Colors" group (Green, Red) is last; Green renders the live
  // theme success color rather than a fixed rgba, so locate it by position.
  const greenPreset = presets[presets.length - 2];

  expect(greenPreset).toBeDefined();
  expect(greenPreset).toBeInTheDocument();
  const safeGreenPreset = greenPreset as HTMLElement;

  expect(safeGreenPreset).toBeInTheDocument();
  await userEvent.click(safeGreenPreset);

  const operatorInput = screen.getByLabelText('Operator');
  expect(operatorInput).toBeInTheDocument();

  const operatorSelect = operatorInput.closest('.ant-select-content');
  expect(operatorSelect).toBeInTheDocument();
  expect(operatorSelect).toHaveTextContent(/none/i);
});

test('displays the correct input fields based on the selected string type operator', async () => {
  render(
    <FormattingPopoverContent
      onChange={mockOnChange}
      columns={columnsStringType}
      extraColorChoices={extraColorChoices}
    />,
  );

  fireEvent.change(screen.getAllByLabelText('Operator')[0], {
    target: { value: Comparator.BeginsWith },
  });
  fireEvent.click(await screen.findByTitle('begins with'));
  expect(await screen.findByLabelText('Target value')).toBeInTheDocument();
});

test('does not display the input fields when selected a boolean type operator', async () => {
  render(
    <FormattingPopoverContent
      onChange={mockOnChange}
      columns={columnsBooleanType}
      extraColorChoices={extraColorChoices}
    />,
  );

  fireEvent.change(screen.getAllByLabelText('Operator')[0], {
    target: { value: Comparator.IsTrue },
  });
  fireEvent.click(await screen.findByTitle('is true'));
  expect(await screen.queryByLabelText('Target value')).toBeNull();
});

test('displays Use gradient checkbox', () => {
  render(
    <FormattingPopoverContent
      onChange={mockOnChange}
      columns={columns}
      allColumns={columns}
    />,
  );

  expect(screen.getByText('Use gradient')).toBeInTheDocument();
});

// Helper function to find the "Use gradient" checkbox
// The checkbox and text are in sibling columns within the same row
const findUseGradientCheckbox = (): HTMLInputElement => {
  const useGradientText = screen.getByText('Use gradient');
  // Find the common parent row that contains both the text and checkbox
  let rowElement: HTMLElement | null = useGradientText.parentElement;
  while (rowElement) {
    const checkbox = rowElement.querySelector('input[type="checkbox"]');
    if (checkbox && rowElement.textContent?.includes('Use gradient')) {
      return checkbox as HTMLInputElement;
    }
    rowElement = rowElement.parentElement;
  }
  throw new Error('Could not find Use gradient checkbox');
};

test('Use gradient checkbox defaults to checked', () => {
  render(
    <FormattingPopoverContent
      onChange={mockOnChange}
      columns={columns}
      allColumns={columns}
    />,
  );

  const checkbox = findUseGradientCheckbox();
  expect(checkbox).toBeChecked();
});

test('Use gradient checkbox can be toggled', async () => {
  render(
    <FormattingPopoverContent
      onChange={mockOnChange}
      columns={columns}
      allColumns={columns}
    />,
  );

  const checkbox = findUseGradientCheckbox();
  expect(checkbox).toBeChecked();

  // Uncheck the checkbox
  fireEvent.click(checkbox);
  expect(checkbox).not.toBeChecked();

  // Check the checkbox again
  fireEvent.click(checkbox);
  expect(checkbox).toBeChecked();
});

test('The Use Gradient check box is not displayed for string and boolean and is displayed for numeric data types.', () => {
  render(
    <FormattingPopoverContent
      onChange={mockOnChange}
      columns={columnsStringType}
      allColumns={columnsStringType}
    />,
  );

  expect(screen.queryByText('Use gradient')).not.toBeInTheDocument();

  render(
    <FormattingPopoverContent
      onChange={mockOnChange}
      columns={columnsBooleanType}
      allColumns={columnsBooleanType}
    />,
  );

  expect(screen.queryByText('Use gradient')).not.toBeInTheDocument();

  render(
    <FormattingPopoverContent
      onChange={mockOnChange}
      columns={columns}
      allColumns={columns}
    />,
  );

  expect(screen.queryByText('Use gradient')).toBeInTheDocument();
});

test('should display formatting column and object fields when allColumns is provided and non-empty', async () => {
  render(
    <FormattingPopoverContent
      columns={mixColumns}
      allColumns={mixColumns}
      onChange={mockOnChange}
    />,
  );

  await waitFor(() => {
    expect(screen.getByText('Formatting column')).toBeInTheDocument();
    expect(screen.getByText('Formatting object')).toBeInTheDocument();
  });
});

test('should hide formatting fields when allColumns is empty', async () => {
  render(
    <FormattingPopoverContent
      columns={mixColumns}
      allColumns={[]}
      onChange={mockOnChange}
    />,
  );

  await waitFor(() => {
    expect(screen.queryByText('Formatting column')).not.toBeInTheDocument();
    expect(screen.queryByText('Formatting object')).not.toBeInTheDocument();
  });
});

test('should hide formatting fields when color scheme is Green', async () => {
  render(
    <FormattingPopoverContent
      config={{ colorScheme: extraColorChoices[0].colors[0] }}
      columns={mixColumns}
      allColumns={mixColumns}
      onChange={mockOnChange}
    />,
  );

  await waitFor(() => {
    expect(screen.queryByText('Formatting column')).not.toBeInTheDocument();
    expect(screen.queryByText('Formatting object')).not.toBeInTheDocument();
  });
});

test('should not display tooltip when extraColorChoices is not provided', async () => {
  render(
    <FormattingPopoverContent onChange={mockOnChange} columns={columns} />,
  );

  const colorSchemeFormItem = screen
    .getByText('Color scheme')
    .closest('.ant-form-item');
  expect(colorSchemeFormItem).toBeInTheDocument();
  const tooltipIcon = colorSchemeFormItem?.querySelector(
    '.ant-form-item-tooltip',
  );
  expect(tooltipIcon).not.toBeInTheDocument();
});

test('should display tooltip icon when extraColorChoices is provided', () => {
  render(
    <FormattingPopoverContent
      onChange={mockOnChange}
      columns={columns}
      extraColorChoices={extraColorChoices}
    />,
  );

  const colorSchemeFormItem = screen
    .getByText('Color scheme')
    .closest('.ant-form-item');
  expect(colorSchemeFormItem).toBeInTheDocument();

  const tooltipIcon = colorSchemeFormItem?.querySelector(
    '.ant-form-item-tooltip',
  );
  expect(tooltipIcon).toBeInTheDocument();

  const questionIcon = tooltipIcon?.querySelector(
    '[aria-label="question-circle"]',
  );
  expect(questionIcon).toBeInTheDocument();
});

test('should not display tooltip icon when extraColorChoices is empty', () => {
  render(
    <FormattingPopoverContent
      onChange={mockOnChange}
      columns={columns}
      extraColorChoices={[]}
    />,
  );

  const colorSchemeFormItem = screen
    .getByText('Color scheme')
    .closest('.ant-form-item');
  expect(colorSchemeFormItem).toBeInTheDocument();
  const tooltipIcon = colorSchemeFormItem?.querySelector(
    '.ant-form-item-tooltip',
  );
  expect(tooltipIcon).not.toBeInTheDocument();
});

test('hides formatting column and formatting object when metricOnly is true', () => {
  const mockColumns = [
    { label: 'Sales', value: 'sales', dataType: GenericDataType.Numeric },
  ];

  render(
    <FormattingPopoverContent
      onChange={mockOnChange}
      columns={mockColumns}
      allColumns={mockColumns}
      metricOnly
    />,
  );

  expect(screen.getByLabelText('Column')).toBeInTheDocument();
  expect(screen.getByLabelText('Color scheme')).toBeInTheDocument();
  expect(screen.getByLabelText('Operator')).toBeInTheDocument();
  expect(screen.queryByText('Use gradient')).toBeInTheDocument();
  expect(screen.queryByText('Formatting column')).not.toBeInTheDocument();
  expect(screen.queryByText('Formatting object')).not.toBeInTheDocument();
});

test('shows formatting column and formatting object when metricOnly is false', () => {
  const mockColumns = [
    { label: 'Sales', value: 'sales', dataType: GenericDataType.Numeric },
  ];

  render(
    <FormattingPopoverContent
      onChange={mockOnChange}
      columns={mockColumns}
      allColumns={mockColumns}
      metricOnly={false}
    />,
  );

  expect(screen.getByLabelText('Column')).toBeInTheDocument();
  expect(screen.getByLabelText('Color scheme')).toBeInTheDocument();
  expect(screen.getByLabelText('Operator')).toBeInTheDocument();
  expect(screen.queryByText('Use gradient')).toBeInTheDocument();
  expect(screen.queryByText('Formatting column')).toBeInTheDocument();
  expect(screen.queryByText('Formatting object')).toBeInTheDocument();
});

test('omits stale formatting targets on submit when metricOnly is true', async () => {
  mockOnChange.mockClear();
  const mockColumns = [
    { label: 'Sales', value: 'sales', dataType: GenericDataType.Numeric },
  ];

  render(
    <FormattingPopoverContent
      onChange={mockOnChange}
      columns={mockColumns}
      allColumns={mockColumns}
      metricOnly
      config={{
        column: 'sales',
        columnFormatting: 'stale_column',
        objectFormatting: ObjectFormattingEnum.BACKGROUND_COLOR,
      }}
    />,
  );

  fireEvent.click(screen.getByText('Apply'));

  await waitFor(() => {
    expect(mockOnChange).toHaveBeenCalled();
  });

  const [[submitted]] = mockOnChange.mock.calls;
  expect(submitted).not.toHaveProperty('columnFormatting');
  expect(submitted).not.toHaveProperty('objectFormatting');
});
test('shows min/max bound fields for the default None operator on a numeric column', () => {
  render(
    <FormattingPopoverContent
      onChange={mockOnChange}
      columns={columns}
      extraColorChoices={extraColorChoices}
    />,
  );

  const { minBoundInput, maxBoundInput } = getBoundInputs();
  expect(minBoundInput).toBeInTheDocument();
  expect(maxBoundInput).toBeInTheDocument();
});

test('shows only the Max bound field when a greater-than operator is selected', async () => {
  render(
    <FormattingPopoverContent
      onChange={mockOnChange}
      columns={columns}
      extraColorChoices={extraColorChoices}
    />,
  );

  fireEvent.change(screen.getAllByLabelText('Operator')[0], {
    target: { value: Comparator.GreaterThan },
  });
  fireEvent.click(await screen.findByTitle('>'));

  expect(await screen.findByLabelText('Target value')).toBeInTheDocument();
  // getColorFunction only reads maxBound for `>`, so minBound is not
  // user-facing (and would have no effect) for this operator.
  expect(
    screen.getByLabelText('Max bound', boundLabelOptions),
  ).toBeInTheDocument();
  expect(
    screen.queryByLabelText('Min bound', boundLabelOptions),
  ).not.toBeInTheDocument();
});

test('shows only the Min bound field when a less-than operator is selected', async () => {
  render(
    <FormattingPopoverContent
      onChange={mockOnChange}
      columns={columns}
      extraColorChoices={extraColorChoices}
    />,
  );

  fireEvent.change(screen.getAllByLabelText('Operator')[0], {
    target: { value: Comparator.LessThan },
  });
  fireEvent.click(await screen.findByTitle('<'));

  expect(await screen.findByLabelText('Target value')).toBeInTheDocument();
  // getColorFunction only reads minBound for `<`, so maxBound is not
  // user-facing (and would have no effect) for this operator.
  expect(
    screen.getByLabelText('Min bound', boundLabelOptions),
  ).toBeInTheDocument();
  expect(
    screen.queryByLabelText('Max bound', boundLabelOptions),
  ).not.toBeInTheDocument();
});

test('hides min/max bound fields for operators that already take two values', async () => {
  render(
    <FormattingPopoverContent
      onChange={mockOnChange}
      columns={columns}
      extraColorChoices={extraColorChoices}
    />,
  );

  fireEvent.change(screen.getAllByLabelText('Operator')[0], {
    target: { value: Comparator.Between },
  });
  fireEvent.click(await screen.findByTitle('< x <'));

  expect(await screen.findByLabelText('Left value')).toBeInTheDocument();
  expect(
    screen.queryByLabelText('Min bound', boundLabelOptions),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByLabelText('Max bound', boundLabelOptions),
  ).not.toBeInTheDocument();
});

test('hides min/max bound fields on string columns', () => {
  render(
    <FormattingPopoverContent
      onChange={mockOnChange}
      columns={columnsStringType}
      extraColorChoices={extraColorChoices}
    />,
  );

  expect(
    screen.queryByLabelText('Min bound', boundLabelOptions),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByLabelText('Max bound', boundLabelOptions),
  ).not.toBeInTheDocument();
});

test('shows no validation error for a valid min/max bound pair', async () => {
  const onChange = jest.fn();
  render(
    <FormattingPopoverContent
      onChange={onChange}
      columns={columns}
      extraColorChoices={extraColorChoices}
    />,
  );

  const { minBoundInput, maxBoundInput } = getBoundInputs();

  await userEvent.type(minBoundInput, '5');
  fireEvent.blur(minBoundInput);
  await userEvent.type(maxBoundInput, '10');
  fireEvent.blur(maxBoundInput);
  fireEvent.blur(minBoundInput);

  fireEvent.click(screen.getByText('Apply'));

  await waitFor(() => {
    expect(onChange).toHaveBeenCalled();
  });

  expect(
    screen.queryByText('Min bound should be smaller than max bound'),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByText('Max bound should be greater than min bound'),
  ).not.toBeInTheDocument();
});

test('shows a validation error when min bound is greater than max bound', async () => {
  const onChange = jest.fn();
  render(
    <FormattingPopoverContent
      onChange={onChange}
      columns={columns}
      extraColorChoices={extraColorChoices}
    />,
  );

  const { minBoundInput, maxBoundInput } = getBoundInputs();

  await userEvent.type(minBoundInput, '10');
  fireEvent.blur(minBoundInput);
  await userEvent.type(maxBoundInput, '5');
  fireEvent.blur(maxBoundInput);
  fireEvent.blur(minBoundInput);

  expect(
    await screen.findByText('Min bound should be smaller than max bound'),
  ).toBeInTheDocument();
  expect(
    await screen.findByText('Max bound should be greater than min bound'),
  ).toBeInTheDocument();

  fireEvent.click(screen.getByText('Apply'));
  expect(onChange).not.toHaveBeenCalled();
});

test('submits typed minBound/maxBound values to onChange with the correct field names', async () => {
  const onChange = jest.fn();
  render(
    <FormattingPopoverContent
      onChange={onChange}
      columns={columns}
      extraColorChoices={extraColorChoices}
    />,
  );

  const { minBoundInput, maxBoundInput } = getBoundInputs();

  await userEvent.type(minBoundInput, '5');
  fireEvent.blur(minBoundInput);
  await userEvent.type(maxBoundInput, '10');
  fireEvent.blur(maxBoundInput);

  fireEvent.click(screen.getByText('Apply'));

  await waitFor(() => {
    expect(onChange).toHaveBeenCalled();
  });

  const [[lastCallPayload]] = onChange.mock.calls;
  expect(lastCallPayload.minBound).toBe(5);
  expect(lastCallPayload.maxBound).toBe(10);
});

test('clearing optional bounds restores undefined values', async () => {
  const onChange = jest.fn();
  render(
    <FormattingPopoverContent
      config={{
        column: 'column1',
        operator: Comparator.None,
        colorScheme: '#FF0000',
        minBound: 5,
        maxBound: 10,
      }}
      onChange={onChange}
      columns={columns}
      extraColorChoices={extraColorChoices}
    />,
  );

  const { minBoundInput, maxBoundInput } = getBoundInputs();
  await userEvent.clear(minBoundInput);
  fireEvent.blur(minBoundInput);
  await userEvent.clear(maxBoundInput);
  fireEvent.blur(maxBoundInput);

  fireEvent.click(screen.getByText('Apply'));

  await waitFor(() => {
    expect(onChange).toHaveBeenCalled();
  });
  expect(onChange.mock.calls[0][0].minBound).toBeUndefined();
  expect(onChange.mock.calls[0][0].maxBound).toBeUndefined();
});

test('requires max bound to be greater than a greater-than target', async () => {
  const onChange = jest.fn();
  render(
    <FormattingPopoverContent
      onChange={onChange}
      columns={columns}
      extraColorChoices={extraColorChoices}
    />,
  );

  fireEvent.change(screen.getAllByLabelText('Operator')[0], {
    target: { value: Comparator.GreaterThan },
  });
  fireEvent.click(await screen.findByTitle('>'));

  const targetInput = await screen.findByLabelText('Target value');
  const maxBoundInput = screen.getByLabelText('Max bound', boundLabelOptions);
  await userEvent.type(targetInput, '100');
  await userEvent.type(maxBoundInput, '90');
  fireEvent.blur(maxBoundInput);

  expect(
    await screen.findByText('Max bound should be greater than target value'),
  ).toBeInTheDocument();
  fireEvent.click(screen.getByText('Apply'));
  expect(onChange).not.toHaveBeenCalled();
});

test('requires min bound to be smaller than a less-than target', async () => {
  const onChange = jest.fn();
  render(
    <FormattingPopoverContent
      onChange={onChange}
      columns={columns}
      extraColorChoices={extraColorChoices}
    />,
  );

  fireEvent.change(screen.getAllByLabelText('Operator')[0], {
    target: { value: Comparator.LessThan },
  });
  fireEvent.click(await screen.findByTitle('<'));

  const targetInput = await screen.findByLabelText('Target value');
  const minBoundInput = screen.getByLabelText('Min bound', boundLabelOptions);
  await userEvent.type(targetInput, '100');
  await userEvent.type(minBoundInput, '110');
  fireEvent.blur(minBoundInput);

  expect(
    await screen.findByText('Min bound should be smaller than target value'),
  ).toBeInTheDocument();
  fireEvent.click(screen.getByText('Apply'));
  expect(onChange).not.toHaveBeenCalled();
});

test('does not compare a percentage max bound directly with an absolute target', async () => {
  const onChange = jest.fn();
  render(
    <FormattingPopoverContent
      onChange={onChange}
      columns={columns}
      extraColorChoices={extraColorChoices}
    />,
  );

  await selectFieldOption('>', 'Operator');
  await userEvent.type(await screen.findByLabelText('Target value'), '1000');
  await selectFieldOption('% of column', 'Bound unit');
  const maxBoundInput = screen.getByLabelText('Max bound', boundLabelOptions);
  await userEvent.type(maxBoundInput, '100');
  fireEvent.blur(maxBoundInput);

  expect(
    screen.queryByText('Max bound should be greater than target value'),
  ).not.toBeInTheDocument();
  fireEvent.click(screen.getByText('Apply'));
  await waitFor(() => expect(onChange).toHaveBeenCalled());
});

test('does not compare a percentage min bound directly with an absolute target', async () => {
  const onChange = jest.fn();
  render(
    <FormattingPopoverContent
      onChange={onChange}
      columns={columns}
      extraColorChoices={extraColorChoices}
    />,
  );

  await selectFieldOption('<', 'Operator');
  await userEvent.type(await screen.findByLabelText('Target value'), '-1000');
  await selectFieldOption('% of column', 'Bound unit');
  const minBoundInput = screen.getByLabelText('Min bound', boundLabelOptions);
  await userEvent.type(minBoundInput, '100');
  fireEvent.blur(minBoundInput);

  expect(
    screen.queryByText('Min bound should be smaller than target value'),
  ).not.toBeInTheDocument();
  fireEvent.click(screen.getByText('Apply'));
  await waitFor(() => expect(onChange).toHaveBeenCalled());
});

test('shows Center value and Low/Mid/High color fields for the default None operator on a numeric column', () => {
  render(
    <FormattingPopoverContent
      onChange={mockOnChange}
      columns={columns}
      extraColorChoices={extraColorChoices}
    />,
  );

  expect(
    screen.getByLabelText('Center value', boundLabelOptions),
  ).toBeInTheDocument();
  expect(screen.getByLabelText('Low color')).toBeInTheDocument();
  expect(screen.getByLabelText('Mid color')).toBeInTheDocument();
  expect(screen.getByLabelText('High color')).toBeInTheDocument();
});

test('hides Center value and Low/Mid/High color fields for a boundable directional operator', async () => {
  render(
    <FormattingPopoverContent
      onChange={mockOnChange}
      columns={columns}
      extraColorChoices={extraColorChoices}
    />,
  );

  fireEvent.change(screen.getAllByLabelText('Operator')[0], {
    target: { value: Comparator.GreaterThan },
  });
  fireEvent.click(await screen.findByTitle('>'));

  expect(await screen.findByLabelText('Target value')).toBeInTheDocument();
  expect(
    screen.queryByLabelText('Center value', boundLabelOptions),
  ).not.toBeInTheDocument();
  expect(screen.queryByLabelText('Low color')).not.toBeInTheDocument();
  expect(screen.queryByLabelText('Mid color')).not.toBeInTheDocument();
  expect(screen.queryByLabelText('High color')).not.toBeInTheDocument();
});

test('hides Center value and color fields on string columns', () => {
  render(
    <FormattingPopoverContent
      onChange={mockOnChange}
      columns={columnsStringType}
      extraColorChoices={extraColorChoices}
    />,
  );

  expect(
    screen.queryByLabelText('Center value', boundLabelOptions),
  ).not.toBeInTheDocument();
  expect(screen.queryByLabelText('Low color')).not.toBeInTheDocument();
});

test.each([
  [10, 'Center value should be greater than min bound'],
  [40, 'Center value should be smaller than max bound'],
])(
  'rejects Center value %s when it equals a bound',
  async (centerValue, expectedError) => {
    const onChange = jest.fn();
    render(
      <FormattingPopoverContent
        onChange={onChange}
        columns={columns}
        extraColorChoices={extraColorChoices}
      />,
    );

    const { minBoundInput, maxBoundInput } = getBoundInputs();
    await userEvent.type(minBoundInput, '10');
    fireEvent.blur(minBoundInput);
    await userEvent.type(maxBoundInput, '40');
    fireEvent.blur(maxBoundInput);

    const centerValueInput = screen.getByLabelText(
      'Center value',
      boundLabelOptions,
    );
    await userEvent.type(centerValueInput, String(centerValue));
    fireEvent.blur(centerValueInput);
    fireEvent.click(screen.getByText('Apply'));

    expect(await screen.findByText(expectedError)).toBeInTheDocument();
    expect(onChange).not.toHaveBeenCalled();
  },
);

test('validates Center value against Min bound and Max bound when both are set', async () => {
  render(
    <FormattingPopoverContent
      onChange={mockOnChange}
      columns={columns}
      extraColorChoices={extraColorChoices}
    />,
  );

  const { minBoundInput, maxBoundInput } = getBoundInputs();
  await userEvent.type(minBoundInput, '0');
  fireEvent.blur(minBoundInput);
  await userEvent.type(maxBoundInput, '100');
  fireEvent.blur(maxBoundInput);

  const centerValueInput = screen.getByLabelText(
    'Center value',
    boundLabelOptions,
  );
  await userEvent.type(centerValueInput, '150');
  fireEvent.blur(centerValueInput);

  expect(
    await screen.findByText('Center value should be smaller than max bound'),
  ).toBeInTheDocument();
});

// Opens the given ColorPickerControl's popover, clicks the preset swatch at
// `presetIndex`, and returns the hex color that swatch actually represents
// (read from its own inline `style.background`, normalized via `colord`
// so it's comparable to the hex string ColorPickerControl's
// `outputFormat="hex"` produces). Returning the *actual* clicked color
// (rather than just asserting "some string came back") lets the caller
// verify each of the three fields resolved to the swatch it was individually
// told to click, not merely that all three happened to end up non-empty.
// The `ariaLabel` prop on ColorPickerControl lands directly on the
// `.ant-color-picker-trigger` element (see ColorTrigger in antd), so
// `getByLabelText` resolves the correct trigger among the several color
// pickers rendered in this form without any extra scoping.
//
// Each picker's popover stays mounted (unclosed) after a swatch is picked,
// so with three pickers on the page there can be more than one
// `.ant-color-picker-presets-items` panel present at once by the time this
// runs a second or third time. Rather than a plain `querySelector` (which
// would grab whichever panel happens to be first in the DOM — possibly a
// stale one from an earlier pick), wait for the panel *count* to grow past
// what it was before this trigger was clicked, then act on the newest
// (last) panel, which is the one this click just opened.
const pickPresetColorAt = async (label: string, presetIndex: number) => {
  const panelSelector = '.ant-color-picker-presets-items';
  const panelCountBefore = document.querySelectorAll(panelSelector).length;

  const trigger = screen.getByLabelText(label);
  expect(trigger).toHaveClass('ant-color-picker-trigger');
  await userEvent.click(trigger);

  await waitFor(() => {
    expect(document.querySelectorAll(panelSelector).length).toBeGreaterThan(
      panelCountBefore,
    );
  });

  const panels = document.querySelectorAll(panelSelector);
  const newestPanel = panels[panels.length - 1];
  const presets = newestPanel.querySelectorAll(
    '.ant-color-picker-presets-color',
  );
  const preset = presets[presetIndex] as HTMLElement;
  expect(preset).toBeInTheDocument();

  const swatch = preset.querySelector(
    '.ant-color-picker-color-block-inner',
  ) as HTMLElement;
  expect(swatch).toBeInTheDocument();
  const clickedColor = colord(swatch.style.background).toHex();

  await userEvent.click(preset);
  return clickedColor;
};

test('selecting Low/Mid/High colors submits the exact colors clicked to onChange, independently per field', async () => {
  const onChange = jest.fn();
  render(
    <FormattingPopoverContent
      onChange={onChange}
      columns={columns}
      extraColorChoices={extraColorChoices}
    />,
  );

  // Distinct preset indices per field are the whole point of this test: it
  // proves the three fields wire independently, not merely that each ends
  // up holding some string (which selecting the same swatch three times
  // would also satisfy).
  const lowExpected = await pickPresetColorAt('Low color', 0);
  const midExpected = await pickPresetColorAt('Mid color', 1);
  const highExpected = await pickPresetColorAt('High color', 2);

  // Sanity check: if the default categorical scheme ever collapsed to fewer
  // distinct colors, the assertions below could pass vacuously.
  expect(new Set([lowExpected, midExpected, highExpected]).size).toBe(3);

  fireEvent.click(screen.getByText('Apply'));

  await waitFor(() => {
    expect(onChange).toHaveBeenCalled();
  });

  const [[payload]] = onChange.mock.calls;
  expect(colord(payload.lowColor).toHex()).toEqual(lowExpected);
  expect(colord(payload.midColor).toHex()).toEqual(midExpected);
  expect(colord(payload.highColor).toHex()).toEqual(highExpected);
});

test('keeps Use gradient available for complete diverging configs', async () => {
  const onChange = jest.fn();
  render(
    <FormattingPopoverContent
      onChange={onChange}
      columns={columns}
      allColumns={columns}
      extraColorChoices={extraColorChoices}
    />,
  );

  expect(screen.getByText('Use gradient')).toBeInTheDocument();

  const centerValueInput = screen.getByLabelText(
    'Center value',
    boundLabelOptions,
  );
  await userEvent.type(centerValueInput, '50');
  fireEvent.blur(centerValueInput);

  await pickPresetColorAt('Low color', 0);
  await pickPresetColorAt('Mid color', 1);
  await pickPresetColorAt('High color', 2);

  const gradientCheckbox = screen.getByRole('checkbox');
  expect(screen.getByText('Use gradient')).toBeInTheDocument();
  await userEvent.click(gradientCheckbox);
  fireEvent.click(screen.getByText('Apply'));

  await waitFor(() => expect(onChange).toHaveBeenCalled());
  expect(onChange.mock.calls[0][0].useGradient).toBe(false);
});

test('shows the percent denominator select only when Bound unit is set to percent, for both None and a directional operator', async () => {
  const { rerender } = render(
    <FormattingPopoverContent
      onChange={jest.fn()}
      columns={columns}
      extraColorChoices={extraColorChoices}
    />,
  );

  expect(screen.getByLabelText('Bound unit')).toBeInTheDocument();
  expect(
    screen.queryByLabelText('Percent denominator'),
  ).not.toBeInTheDocument();

  await selectFieldOption('% of column', 'Bound unit');
  expect(screen.getByLabelText('Percent denominator')).toBeInTheDocument();

  await selectFieldOption('Value', 'Bound unit');
  expect(
    screen.queryByLabelText('Percent denominator'),
  ).not.toBeInTheDocument();

  // Also present for a directional operator (only Max bound shows for '>',
  // per getBoundVisibility) -- Bound unit isn't None-specific.
  await selectFieldOption('>', 'Operator');
  expect(screen.getByLabelText('Bound unit')).toBeInTheDocument();

  rerender(
    <FormattingPopoverContent
      onChange={jest.fn()}
      columns={columnsStringType}
      extraColorChoices={extraColorChoices}
    />,
  );
  // String columns never show bound fields, so Bound unit must not appear.
  expect(screen.queryByLabelText('Bound unit')).not.toBeInTheDocument();
});

test('submits boundUnit and percentDenominator to onChange with the correct field names', async () => {
  const onChange = jest.fn();
  render(
    <FormattingPopoverContent
      onChange={onChange}
      columns={columns}
      extraColorChoices={extraColorChoices}
    />,
  );

  await selectFieldOption('% of column', 'Bound unit');
  await selectFieldOption('Column sum', 'Percent denominator');

  fireEvent.click(screen.getByText('Apply'));

  await waitFor(() => {
    expect(onChange).toHaveBeenCalled();
  });

  const [[payload]] = onChange.mock.calls;
  expect(payload.boundUnit).toBe('percent');
  expect(payload.percentDenominator).toBe('sum');
});

test('defaults percentDenominator to Column max once switched to percent mode without picking one', async () => {
  const onChange = jest.fn();
  render(
    <FormattingPopoverContent
      onChange={onChange}
      columns={columns}
      extraColorChoices={extraColorChoices}
    />,
  );

  await selectFieldOption('% of column', 'Bound unit');

  // Left untouched, the select must show the same explicit default used by
  // getColorFunction rather than an ambiguous blank state.
  expect(screen.getByText('Column max')).toBeInTheDocument();

  fireEvent.click(screen.getByText('Apply'));

  await waitFor(() => {
    expect(onChange).toHaveBeenCalled();
  });

  const [[payload]] = onChange.mock.calls;
  expect(payload.percentDenominator).toBe('max');
});

test('defaults to Value and Column max when never touched', async () => {
  const onChange = jest.fn();
  render(
    <FormattingPopoverContent
      onChange={onChange}
      columns={columns}
      extraColorChoices={extraColorChoices}
    />,
  );

  fireEvent.click(screen.getByText('Apply'));

  await waitFor(() => {
    expect(onChange).toHaveBeenCalled();
  });

  const [[payload]] = onChange.mock.calls;
  expect(payload.boundUnit).toBe('value');
  expect(payload.percentDenominator).toBeUndefined();
});

test('disables the % of column option when serverPagination is true', async () => {
  const onChange = jest.fn();
  render(
    <FormattingPopoverContent
      onChange={onChange}
      columns={columns}
      extraColorChoices={extraColorChoices}
      serverPagination
    />,
  );

  const trigger = await screen.findByRole('combobox', { name: 'Bound unit' });
  await userEvent.click(trigger);
  const option = await screen.findByText('% of column');
  await userEvent.click(option);

  // The disabled option must not be selected: the denominator select stays
  // hidden and the submitted config keeps Bound unit at its Value default.
  expect(
    screen.queryByLabelText('Percent denominator'),
  ).not.toBeInTheDocument();

  fireEvent.click(screen.getByText('Apply'));

  await waitFor(() => {
    expect(onChange).toHaveBeenCalled();
  });

  expect(onChange.mock.calls[0][0].boundUnit).toBe('value');
});

test('keeps formatting values when the formatting block remounts', async () => {
  const { rerender } = render(
    <FormattingPopoverContent
      onChange={mockOnChange}
      columns={columns}
      allColumns={columns}
    />,
  );

  const objectSelect = screen.getByLabelText('Select object name');
  fireEvent.change(objectSelect, { target: { value: 'TEXT_COLOR' } });
  fireEvent.click(await screen.findByTitle('text color'));

  const columnSelect = screen.getByLabelText('Select column name');
  fireEvent.change(columnSelect, { target: { value: 'column2' } });
  fireEvent.click(await screen.findByTitle('Column 2'));

  // Unmount the formatting block, then mount it again
  rerender(
    <FormattingPopoverContent onChange={mockOnChange} columns={columns} />,
  );
  expect(screen.queryByLabelText('Select object name')).not.toBeInTheDocument();
  rerender(
    <FormattingPopoverContent
      onChange={mockOnChange}
      columns={columns}
      allColumns={columns}
    />,
  );

  // The user's selections survive the remount instead of resetting to the
  // initialValue
  await waitFor(() => {
    expect(
      screen
        .getByLabelText('Select object name')
        .closest('.ant-select')
        ?.querySelector('.ant-select-content'),
    ).toHaveTextContent('text color');
  });
  await waitFor(() => {
    expect(
      screen
        .getByLabelText('Select column name')
        .closest('.ant-select')
        ?.querySelector('.ant-select-content'),
    ).toHaveTextContent('Column 2');
  });
});

test('keeps the gradient selection when the gradient row remounts', async () => {
  render(
    <FormattingPopoverContent
      onChange={mockOnChange}
      columns={columns}
      allColumns={columns}
    />,
  );

  const gradientCheckbox = findUseGradientCheckbox();
  fireEvent.click(gradientCheckbox);
  expect(gradientCheckbox).not.toBeChecked();

  const objectSelect = screen.getByLabelText('Select object name');
  // Switch away from background color to unmount the gradient row
  fireEvent.change(objectSelect, { target: { value: 'TEXT_COLOR' } });
  fireEvent.click(await screen.findByTitle('text color'));
  await waitFor(() => {
    expect(screen.queryByText('Use gradient')).not.toBeInTheDocument();
  });

  // Switch back to remount the gradient row
  fireEvent.change(objectSelect, { target: { value: 'BACKGROUND_COLOR' } });
  fireEvent.click(await screen.findByTitle('background color'));

  await waitFor(() => {
    expect(findUseGradientCheckbox()).not.toBeChecked();
  });
});

test('opens a saved rule with the stored operator, target value, bound unit, and percent denominator', async () => {
  render(
    <FormattingPopoverContent
      config={{
        column: 'column1',
        operator: Comparator.GreaterThan,
        targetValue: 5,
        boundUnit: BoundUnit.Percent,
        percentDenominator: PercentDenominator.Sum,
      }}
      columns={columns}
      allColumns={columns}
      onChange={mockOnChange}
    />,
  );

  await waitFor(() => {
    expect(
      screen
        .getByLabelText('Operator')
        .closest('.ant-select')
        ?.querySelector('.ant-select-content'),
    ).toHaveTextContent('>');
  });
  expect(screen.getByLabelText('Target value')).toHaveValue('5');
  await waitFor(() => {
    expect(
      screen
        .getByLabelText('Bound unit')
        .closest('.ant-select')
        ?.querySelector('.ant-select-content'),
    ).toHaveTextContent('% of column');
  });
  await waitFor(() => {
    expect(
      screen
        .getByLabelText('Percent denominator')
        .closest('.ant-select')
        ?.querySelector('.ant-select-content'),
    ).toHaveTextContent('Column sum');
  });
});

test('does not show Add condition without allowAdditionalCondition', () => {
  render(
    <FormattingPopoverContent
      config={{
        column: 'column1',
        operator: Comparator.GreaterThan,
        targetValue: 5,
      }}
      columns={columns}
      onChange={mockOnChange}
    />,
  );

  expect(screen.getByText('Apply')).toBeInTheDocument();
  expect(screen.queryByText('Add condition')).not.toBeInTheDocument();
});

test('does not show Add condition when the main operator is None', () => {
  render(
    <FormattingPopoverContent
      config={{
        column: 'column1',
        operator: Comparator.None,
      }}
      columns={columns}
      onChange={mockOnChange}
      allowAdditionalCondition
    />,
  );

  expect(screen.getByText('Apply')).toBeInTheDocument();
  expect(screen.queryByText('Add condition')).not.toBeInTheDocument();
});

test('shows Add condition for a comparison operator, and clicking it shows the second condition and hides Use gradient', async () => {
  render(
    <FormattingPopoverContent
      config={{
        column: 'column1',
        operator: Comparator.GreaterThan,
        targetValue: 5,
      }}
      columns={columns}
      allColumns={columns}
      onChange={mockOnChange}
      allowAdditionalCondition
    />,
  );

  expect(await screen.findByText('Use gradient')).toBeInTheDocument();
  const addButton = screen.getByText('Add condition');
  expect(addButton).toBeInTheDocument();
  expect(screen.queryByLabelText('Join')).not.toBeInTheDocument();

  await userEvent.click(addButton);

  expect(await screen.findByLabelText('Join')).toBeInTheDocument();
  expect(screen.getByLabelText('Second column')).toBeInTheDocument();
  expect(screen.getByLabelText('Second operator')).toBeInTheDocument();
  expect(screen.getByText('Remove condition')).toBeInTheDocument();
  expect(screen.queryByText('Add condition')).not.toBeInTheDocument();
  expect(screen.queryByText('Use gradient')).not.toBeInTheDocument();
});

test('hides the bound fields once a second condition is added', async () => {
  render(
    <FormattingPopoverContent
      config={{
        column: 'column1',
        operator: Comparator.GreaterThan,
        targetValue: 5,
      }}
      columns={columns}
      allColumns={columns}
      onChange={mockOnChange}
      allowAdditionalCondition
    />,
  );

  expect(await screen.findByLabelText('Bound unit')).toBeInTheDocument();

  await userEvent.click(screen.getByText('Add condition'));

  expect(await screen.findByLabelText('Join')).toBeInTheDocument();
  expect(screen.queryByLabelText('Bound unit')).not.toBeInTheDocument();
});

test('drops the bounds from a rule that has a second condition', async () => {
  const onChange = jest.fn();
  render(
    <FormattingPopoverContent
      config={{
        column: 'column1',
        operator: Comparator.GreaterThan,
        targetValue: 5,
        maxBound: 50,
      }}
      columns={columns}
      allColumns={columns}
      onChange={onChange}
      allowAdditionalCondition
    />,
  );

  await userEvent.click(await screen.findByText('Add condition'));
  await screen.findByLabelText('Join');
  const [, secondTarget] = screen.getAllByLabelText('Target value');
  await userEvent.type(secondTarget, '3');

  fireEvent.click(screen.getByText('Apply'));

  await waitFor(() => {
    expect(onChange).toHaveBeenCalled();
  });

  const [[payload]] = onChange.mock.calls;
  expect(payload.additionalCondition).toBeDefined();
  expect(payload.maxBound).toBeUndefined();
});

test('rejects a second between condition whose left value is not smaller than the right', async () => {
  const onChange = jest.fn();
  render(
    <FormattingPopoverContent
      config={{
        column: 'column1',
        operator: Comparator.GreaterThan,
        targetValue: 5,
      }}
      columns={columns}
      allColumns={columns}
      onChange={onChange}
      allowAdditionalCondition
    />,
  );

  await userEvent.click(await screen.findByText('Add condition'));
  await selectFieldOption('< x <', 'Second operator');
  await userEvent.type(await screen.findByLabelText('Left value'), '50');
  await userEvent.type(screen.getByLabelText('Right value'), '10');

  fireEvent.click(screen.getByText('Apply'));

  expect(
    await screen.findByText(
      'This value should be smaller than the right target value',
    ),
  ).toBeInTheDocument();
  expect(onChange).not.toHaveBeenCalled();
});

test('keeps the second condition when saved where the second condition UI is off', async () => {
  const onChange = jest.fn();
  render(
    <FormattingPopoverContent
      config={{
        column: 'column1',
        operator: Comparator.GreaterThan,
        targetValue: 5,
        additionalCondition: {
          column: 'column2',
          operator: Comparator.LessThan,
          targetValue: 3,
        },
        conditionJoin: ConditionJoin.Or,
      }}
      columns={columns}
      onChange={onChange}
    />,
  );

  fireEvent.click(await screen.findByText('Apply'));

  await waitFor(() => {
    expect(onChange).toHaveBeenCalled();
  });

  const [[payload]] = onChange.mock.calls;
  expect(payload.additionalCondition).toEqual({
    column: 'column2',
    operator: Comparator.LessThan,
    targetValue: 3,
  });
  expect(payload.conditionJoin).toBe(ConditionJoin.Or);
});

describe('formatting icon', () => {
  const selectIcon = async (icon: FormattingIcon) => {
    await userEvent.click(
      await screen.findByRole('combobox', { name: 'Formatting icon' }),
    );
    const dropdown = await waitFor(() => {
      const open = Array.from(
        document.querySelectorAll<HTMLElement>('.ant-select-dropdown'),
      ).filter(el => !el.classList.contains('ant-select-dropdown-hidden'));
      expect(open.length).toBeGreaterThan(0);
      return open[open.length - 1];
    });
    await userEvent.click(
      await within(dropdown).findByTestId(`formatting-icon-${icon}`),
    );
  };

  const renderWithIcons = (props = {}) =>
    render(
      <FormattingPopoverContent
        onChange={mockOnChange}
        columns={columns}
        extraColorChoices={extraColorChoices}
        showFormattingIcon
        {...props}
      />,
    );

  beforeEach(() => mockOnChange.mockClear());

  test('hides the icon fields unless the chart supports icons', () => {
    render(
      <FormattingPopoverContent
        onChange={mockOnChange}
        columns={columns}
        extraColorChoices={extraColorChoices}
      />,
    );

    expect(
      screen.queryByRole('combobox', { name: 'Formatting icon' }),
    ).not.toBeInTheDocument();
    expect(screen.queryByText('No color')).not.toBeInTheDocument();
    expect(screen.queryByText('Position')).not.toBeInTheDocument();
  });

  test('shows the icon fields when the chart supports icons', () => {
    renderWithIcons();

    expect(
      screen.getByRole('combobox', { name: 'Formatting icon' }),
    ).toBeInTheDocument();
    expect(screen.getByText('Position')).toBeInTheDocument();
    expect(screen.getByLabelText('Prefix')).toBeChecked();
    expect(screen.getByLabelText('Suffix')).not.toBeChecked();
    expect(screen.getByLabelText('No color')).not.toBeChecked();
  });

  test('saves the chosen icon and position next to the color', async () => {
    renderWithIcons();

    await selectIcon(FormattingIcon.Check);
    await userEvent.click(screen.getByLabelText('Suffix'));
    fireEvent.click(screen.getByText('Apply'));

    await waitFor(() => expect(mockOnChange).toHaveBeenCalledTimes(1));
    expect(mockOnChange).toHaveBeenCalledWith(
      expect.objectContaining({
        icon: FormattingIcon.Check,
        iconAlign: 'suffix',
        colorScheme: expect.anything(),
      }),
    );
  });

  test('does not save an icon when none is chosen', async () => {
    renderWithIcons();

    fireEvent.click(screen.getByText('Apply'));

    await waitFor(() => expect(mockOnChange).toHaveBeenCalledTimes(1));
    const [[saved]] = mockOnChange.mock.calls;
    expect(saved).not.toHaveProperty('icon');
    expect(saved).not.toHaveProperty('iconAlign');
    expect(saved).toHaveProperty('colorScheme');
  });

  test('"No color" saves an icon-only rule without a color', async () => {
    renderWithIcons();

    await userEvent.click(screen.getByLabelText('No color'));
    await selectIcon(FormattingIcon.CaretUp);
    fireEvent.click(screen.getByText('Apply'));

    await waitFor(() => expect(mockOnChange).toHaveBeenCalledTimes(1));
    const [[saved]] = mockOnChange.mock.calls;
    expect(saved.icon).toBe(FormattingIcon.CaretUp);
    expect(saved).not.toHaveProperty('colorScheme');
  });

  test('"No color" requires an icon', async () => {
    renderWithIcons();

    await userEvent.click(screen.getByLabelText('No color'));
    fireEvent.click(screen.getByText('Apply'));

    expect(await screen.findByText('Required')).toBeInTheDocument();
    expect(mockOnChange).not.toHaveBeenCalled();
  });

  test('reopens an icon-only rule with "No color" checked', () => {
    renderWithIcons({
      config: {
        column: 'column1',
        operator: Comparator.GreaterThan,
        targetValue: 1,
        icon: FormattingIcon.Close,
        iconAlign: 'suffix',
      },
    });

    expect(screen.getByLabelText('No color')).toBeChecked();
    expect(screen.getByLabelText('Suffix')).toBeChecked();
  });
});
