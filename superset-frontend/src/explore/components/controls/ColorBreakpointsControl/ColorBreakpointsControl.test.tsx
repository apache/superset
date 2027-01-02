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
import { render, screen, waitFor } from 'spec/helpers/testing-library';
import userEvent from '@testing-library/user-event';
import ColorBreakpointsControl from '.';
import { ColorBreakpointType, ColorBreakpointsControlProps } from './types';

interface Props extends ColorBreakpointsControlProps {
  name: string;
  label: string;
  value: ColorBreakpointType[];
  onChange: jest.Mock;
  breakpoints: ColorBreakpointType[];
}

const createProps = (): Props => ({
  name: 'ColorBreakpointsControl',
  label: 'Color Breakpoints',
  value: [],
  onChange: jest.fn(),
  breakpoints: [],
  actions: {
    setControlValue: jest.fn(),
  },
  type: 'ColorBreakpointsControl',
});

const renderComponent = (props: Partial<Props> = {}) =>
  render(<ColorBreakpointsControl {...createProps()} {...props} />, {
    useDnd: true,
  });

beforeEach(() => {
  jest.clearAllMocks();
});

test('should render with default props', () => {
  renderComponent();
  expect(screen.getByText('Click to add new breakpoint')).toBeInTheDocument();
});

test('should render existing breakpoints', () => {
  const existingBreakpoint: ColorBreakpointType = {
    id: 0,
    color: { r: 255, g: 0, b: 0, a: 1 },
    minValue: 0,
    maxValue: 100,
  };

  renderComponent({ value: [existingBreakpoint] });
  expect(screen.getByText('0 - 100')).toBeInTheDocument();
});

test('should handle empty breakpoints array', () => {
  renderComponent({ value: [] });
  expect(screen.getByText('Click to add new breakpoint')).toBeInTheDocument();
});

test('should handle multiple breakpoints', () => {
  const breakpoints: ColorBreakpointType[] = [
    {
      id: 0,
      color: { r: 255, g: 0, b: 0, a: 1 },
      minValue: 0,
      maxValue: 50,
    },
    {
      id: 1,
      color: { r: 0, g: 255, b: 0, a: 1 },
      minValue: 50,
      maxValue: 100,
    },
  ];

  renderComponent({ value: breakpoints });
  expect(screen.getByText('0 - 50')).toBeInTheDocument();
  expect(screen.getByText('50 - 100')).toBeInTheDocument();
});

test('should call onChange when component state updates', () => {
  const onChange = jest.fn();
  renderComponent({ onChange });

  expect(onChange).toHaveBeenCalledWith([]);
});

test('should show new breakpoint button when no breakpoints exist', () => {
  renderComponent();
  const ghostButton = screen.getByText('Click to add new breakpoint');
  expect(ghostButton).toBeInTheDocument();
});

test('should handle new breakpoint button click and popover visibility state', async () => {
  renderComponent();

  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();

  const addButton = screen.getByText('Click to add new breakpoint');
  await userEvent.click(addButton);

  expect(screen.getByRole('dialog')).toBeInTheDocument();
});

test('should save new breakpoint and update state', async () => {
  const onChange = jest.fn();
  renderComponent({ onChange });

  const addButton = screen.getByText('Click to add new breakpoint');
  await userEvent.click(addButton);

  const minInput = screen.getByTestId('min-value-input');
  const maxInput = screen.getByTestId('max-value-input');

  await userEvent.type(minInput, '10');
  await userEvent.type(maxInput, '90');

  await waitFor(() => {
    const saveButton = screen.getByTestId('save-button');
    expect(saveButton).toBeEnabled();
  });

  const saveButton = screen.getByTestId('save-button');
  await userEvent.click(saveButton);

  expect(onChange).toHaveBeenCalledWith(
    expect.arrayContaining([
      expect.objectContaining({
        minValue: 10,
        maxValue: 90,
        id: 0,
      }),
    ]),
  );

  await waitFor(() => {
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });
});

test('should remove breakpoint when delete is triggered', async () => {
  const existingBreakpoint: ColorBreakpointType = {
    id: 0,
    color: { r: 255, g: 0, b: 0, a: 1 },
    minValue: 0,
    maxValue: 100,
  };
  const onChange = jest.fn();

  renderComponent({ value: [existingBreakpoint], onChange });

  const removeButton = screen.getByTestId('remove-control-button');
  await userEvent.click(removeButton);

  expect(onChange).toHaveBeenCalledWith([]);
});

test('should edit existing breakpoint when clicked', async () => {
  const existingBreakpoint: ColorBreakpointType = {
    id: 0,
    color: { r: 255, g: 0, b: 0, a: 1 },
    minValue: 0,
    maxValue: 100,
  };
  const onChange = jest.fn();

  renderComponent({ value: [existingBreakpoint], onChange });

  const breakpointOption = screen.getByText('0 - 100');
  await userEvent.click(breakpointOption);

  expect(screen.getByRole('dialog')).toBeInTheDocument();
  expect(screen.getByDisplayValue('0')).toBeInTheDocument();
  expect(screen.getByDisplayValue('100')).toBeInTheDocument();
});

test('should handle DndSelectLabel props correctly', () => {
  renderComponent();

  const dndSelectLabel = screen
    .getByText('Click to add new breakpoint')
    .closest('div');
  expect(dndSelectLabel).toBeInTheDocument();
});

test('should assign incremental IDs to new breakpoints', async () => {
  const onChange = jest.fn();
  renderComponent({ onChange });

  const addButton = screen.getByText('Click to add new breakpoint');
  await userEvent.click(addButton);

  const minInput = screen.getByTestId('min-value-input');
  const maxInput = screen.getByTestId('max-value-input');

  await userEvent.type(minInput, '0');
  await userEvent.type(maxInput, '50');

  await waitFor(() => {
    const saveButton = screen.getByTestId('save-button');
    expect(saveButton).toBeEnabled();
  });

  const saveButton = screen.getByTestId('save-button');
  await userEvent.click(saveButton);

  expect(onChange).toHaveBeenCalledWith([expect.objectContaining({ id: 0 })]);
});

test('should detect overlap when editing a breakpoint added after deleting another', async () => {
  const initialBreakpoints: ColorBreakpointType[] = [
    {
      id: 0,
      color: { r: 255, g: 0, b: 0, a: 1 },
      minValue: 0,
      maxValue: 10,
    },
    {
      id: 1,
      color: { r: 0, g: 255, b: 0, a: 1 },
      minValue: 11,
      maxValue: 20,
    },
    {
      id: 2,
      color: { r: 0, g: 0, b: 255, a: 1 },
      minValue: 21,
      maxValue: 30,
    },
  ];
  const onChange = jest.fn();

  renderComponent({ value: initialBreakpoints, onChange });

  // Delete 0 - 10
  const removeButtons = screen.getAllByTestId('remove-control-button');
  await userEvent.click(removeButtons[0]);

  expect(screen.queryByText('0 - 10')).not.toBeInTheDocument();

  // Add 31 - 40 (receives unique id: 3)
  await userEvent.click(screen.getByText('Click to add new breakpoint'));
  await userEvent.type(screen.getByTestId('min-value-input'), '31');
  await userEvent.type(screen.getByTestId('max-value-input'), '40');

  await waitFor(() => {
    expect(screen.getByTestId('save-button')).toBeEnabled();
  });

  await userEvent.click(screen.getByTestId('save-button'));

  await waitFor(() => {
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });
  expect(screen.getByText('31 - 40')).toBeInTheDocument();

  // Edit 31 - 40 to 31 - 41 and save this valid edit
  await userEvent.click(screen.getByText('31 - 40'));
  expect(screen.getByRole('dialog')).toBeInTheDocument();

  const validEditMaxInput = screen.getByTestId('max-value-input');
  await userEvent.clear(validEditMaxInput);
  await userEvent.type(validEditMaxInput, '41');

  await waitFor(() => {
    expect(screen.getByTestId('save-button')).toBeEnabled();
  });

  await userEvent.click(screen.getByTestId('save-button'));

  await waitFor(() => {
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });
  expect(screen.getByText('31 - 41')).toBeInTheDocument();
  expect(onChange).toHaveBeenLastCalledWith(
    expect.arrayContaining([
      expect.objectContaining({ id: 3, minValue: 31, maxValue: 41 }),
    ]),
  );

  // Edit 31 - 41 to 25 - 35 (overlaps with 21 - 30)
  await userEvent.click(screen.getByText('31 - 41'));
  expect(screen.getByRole('dialog')).toBeInTheDocument();

  const minInput = screen.getByTestId('min-value-input');
  const maxInput = screen.getByTestId('max-value-input');

  await userEvent.clear(minInput);
  await userEvent.type(minInput, '25');
  await userEvent.clear(maxInput);
  await userEvent.type(maxInput, '35');

  await waitFor(() => {
    expect(
      screen.getAllByText('The values overlap other breakpoint values').length,
    ).toBeGreaterThan(0);
    expect(screen.getByTestId('save-button')).toBeDisabled();
  });
});

test('should normalize persisted duplicate breakpoint IDs and detect overlap on edit', async () => {
  const duplicateIdBreakpoints: ColorBreakpointType[] = [
    {
      id: 2,
      color: { r: 255, g: 0, b: 0, a: 1 },
      minValue: 21,
      maxValue: 30,
    },
    {
      id: 2,
      color: { r: 0, g: 255, b: 0, a: 1 },
      minValue: 31,
      maxValue: 40,
    },
  ];
  const onChange = jest.fn();

  renderComponent({ value: duplicateIdBreakpoints, onChange });

  // Edit the second breakpoint (31 - 40) to 25 - 40 (overlaps with 21 - 30)
  await userEvent.click(screen.getByText('31 - 40'));
  expect(screen.getByRole('dialog')).toBeInTheDocument();

  const minInput = screen.getByTestId('min-value-input');
  await userEvent.clear(minInput);
  await userEvent.type(minInput, '25');

  await waitFor(() => {
    expect(
      screen.getAllByText('The values overlap other breakpoint values').length,
    ).toBeGreaterThan(0);
    expect(screen.getByTestId('save-button')).toBeDisabled();
  });
});
