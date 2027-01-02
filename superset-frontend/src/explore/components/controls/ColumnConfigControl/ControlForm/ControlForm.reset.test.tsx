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
import { JsonObject } from '@superset-ui/core';
import { GenericDataType } from '@apache-superset/core/common';
import {
  act,
  fireEvent,
  render,
  screen,
  userEvent,
} from 'spec/helpers/testing-library';
import ColumnConfigPopover from 'src/explore/components/controls/ColumnConfigControl/ColumnConfigPopover';
import {
  DEFAULT_CONFIG_FORM_LAYOUT,
  SHARED_COLUMN_CONFIG_PROPS,
} from 'src/explore/components/controls/ColumnConfigControl/constants';
import ControlForm, {
  ControlFormItem,
  ControlFormRow,
} from 'src/explore/components/controls/ColumnConfigControl/ControlForm';
import {
  ColumnConfigFormLayout,
  ColumnConfigInfo,
} from 'src/explore/components/controls/ColumnConfigControl/types';

const RESET_LABEL = 'Use the chart-level setting';

const checkbox = (debounceDelay = 0) => (
  <ControlFormItem
    name="showCellBars"
    controlType="Checkbox"
    label="Show cell bars"
    description="Whether to display a bar chart background in table columns"
    defaultValue
    debounceDelay={debounceDelay}
    resettable
  />
);

const form = (
  value: JsonObject,
  onChange: (value: JsonObject) => void = jest.fn(),
) => (
  <ControlForm onChange={onChange} value={value}>
    <ControlFormRow>{checkbox()}</ControlFormRow>
  </ControlForm>
);

const popoverColumn = (config: JsonObject): ColumnConfigInfo => ({
  isChildColumn: false,
  isTimeComparisonColumn: false,
  key: 'my_column',
  name: 'my_column',
  type: GenericDataType.Numeric,
  config,
});

const popoverLayout = {
  [GenericDataType.Numeric]: [
    ['showCellBars', 'colorPositiveNegative'],
    ['d3NumberFormat'],
  ],
} as ColumnConfigFormLayout;

/**
 * The parent does not feed writes back into `value` here, the way a slow or
 * batched parent update leaves the form holding its pending timers. Every
 * write the form emits after a reset can then be inspected.
 */
const debouncedForm = (onChange: (value: JsonObject) => void) => (
  <ControlForm value={{ showCellBars: false }} onChange={onChange}>
    <ControlFormRow>
      <ControlFormItem
        name="title"
        controlType="Input"
        label="Title"
        description={null}
        debounceDelay={250}
      />
    </ControlFormRow>
    <ControlFormRow>{checkbox(200)}</ControlFormRow>
  </ControlForm>
);

test('shows the reset action only for an explicit per-column override', () => {
  const { rerender } = render(form({ showCellBars: false }));
  expect(screen.getByRole('button', { name: RESET_LABEL })).toBeInTheDocument();

  // no explicit value in the column config: the column already follows
  // the chart-level option, so no reset action is offered
  rerender(form({}));
  expect(
    screen.queryByRole('button', { name: RESET_LABEL }),
  ).not.toBeInTheDocument();
});

test('reset deletes the key and keeps the other values', async () => {
  const onChange = jest.fn();
  render(form({ showCellBars: false, d3NumberFormat: '.2f' }, onChange));

  await userEvent.click(screen.getByRole('button', { name: RESET_LABEL }));

  expect(onChange).toHaveBeenCalledTimes(1);
  const [[emitted]] = onChange.mock.calls;
  // `toHaveBeenCalledWith` would also accept `showCellBars: undefined`
  expect(emitted).not.toHaveProperty('showCellBars');
  expect(emitted).toStrictEqual({ d3NumberFormat: '.2f' });
});

test('reset through the popover removes only the reset override', async () => {
  const onChange = jest.fn();
  render(
    <ColumnConfigPopover
      column={popoverColumn({ showCellBars: false, d3NumberFormat: '.2f' })}
      configFormLayout={popoverLayout}
      onChange={onChange}
    />,
  );

  await userEvent.click(screen.getByRole('button', { name: RESET_LABEL }));

  expect(onChange).toHaveBeenCalledTimes(1);
  const [[emitted]] = onChange.mock.calls;
  expect(emitted).not.toHaveProperty('showCellBars');
  expect(emitted).toStrictEqual({ d3NumberFormat: '.2f' });
});

test('toggling the checkbox still writes an explicit value', async () => {
  const onChange = jest.fn();
  render(form({ showCellBars: false }, onChange));

  await userEvent.click(
    screen.getByRole('button', { name: /show cell bars/i }),
  );
  expect(onChange).toHaveBeenCalledWith({ showCellBars: true });
});

test('a pending debounced toggle cannot restore the key after reset', () => {
  jest.useFakeTimers();
  try {
    const onChange = jest.fn();
    render(debouncedForm(onChange));

    // toggle with the production 200ms delay, then reset inside the window
    fireEvent.click(screen.getByRole('checkbox'));
    fireEvent.click(screen.getByRole('button', { name: RESET_LABEL }));
    act(() => {
      jest.advanceTimersByTime(1000);
    });

    expect(onChange).toHaveBeenCalledTimes(1);
    expect(onChange.mock.calls[0][0]).not.toHaveProperty('showCellBars');
  } finally {
    jest.useRealTimers();
  }
});

test('reset keeps edits to other fields that are still pending', () => {
  jest.useFakeTimers();
  try {
    const onChange = jest.fn();
    render(debouncedForm(onChange));

    fireEvent.change(screen.getByRole('textbox'), {
      target: { value: 'New title' },
    });
    fireEvent.click(screen.getByRole('button', { name: RESET_LABEL }));
    act(() => {
      jest.advanceTimersByTime(1000);
    });

    expect(onChange).toHaveBeenCalledTimes(1);
    expect(onChange.mock.calls[0][0]).toStrictEqual({ title: 'New title' });
  } finally {
    jest.useRealTimers();
  }
});

test('reset in one tab keeps a pending edit from the other tab', () => {
  jest.useFakeTimers();
  try {
    const onChange = jest.fn();
    const Controlled = () => {
      const [config, setConfig] = useState<JsonObject>({
        d3NumberFormat: '.1f',
        showCellBars: false,
      });
      return (
        <ColumnConfigPopover
          column={popoverColumn(config)}
          configFormLayout={DEFAULT_CONFIG_FORM_LAYOUT}
          onChange={next => {
            onChange(next);
            setConfig(next);
          }}
        />
      );
    };
    // the "Number formatting" tab's currency control reads from the store
    render(<Controlled />, {
      useRedux: true,
      initialState: { common: { currencies: ['USD'] } },
    });

    // change the D3 format in the "Number formatting" tab ...
    fireEvent.click(screen.getByRole('tab', { name: 'Number formatting' }));
    const [formatInput] = screen.getAllByRole('combobox');
    fireEvent.change(formatInput, { target: { value: '.2f' } });
    // let the select's search debounce add `.2f` as a new option
    act(() => {
      jest.advanceTimersByTime(600);
    });
    fireEvent.click(
      document.querySelector('.ant-select-item-option[title=".2f"]')!,
    );
    act(() => {
      jest.advanceTimersByTime(100);
    });
    // the format write is still pending
    expect(onChange).not.toHaveBeenCalled();

    // ... then reset "Show cell bars" in "Column Settings" before the
    // format's 500ms debounce fires
    fireEvent.click(screen.getByRole('tab', { name: 'Column Settings' }));
    fireEvent.click(screen.getByRole('button', { name: RESET_LABEL }));
    act(() => {
      jest.advanceTimersByTime(1000);
    });

    expect(onChange).toHaveBeenCalled();
    const [finalConfig] = onChange.mock.calls.at(-1)!;
    expect(finalConfig).toHaveProperty('d3NumberFormat', '.2f');
    expect(finalConfig).not.toHaveProperty('showCellBars');
  } finally {
    jest.useRealTimers();
  }
});

test('reset moves focus to the checkbox instead of dropping it', async () => {
  const Controlled = () => {
    const [value, setValue] = useState<JsonObject>({ showCellBars: false });
    return form(value, setValue);
  };
  render(<Controlled />);

  await userEvent.click(screen.getByRole('button', { name: RESET_LABEL }));

  expect(
    screen.queryByRole('button', { name: RESET_LABEL }),
  ).not.toBeInTheDocument();
  expect(screen.getByRole('checkbox')).toHaveFocus();
});

test('the popover falls back to the resolved chart-level value', async () => {
  const Controlled = () => {
    const [config, setConfig] = useState<JsonObject>({
      colorPositiveNegative: false,
    });
    return (
      <ColumnConfigPopover
        column={popoverColumn(config)}
        configFormLayout={popoverLayout}
        // the chart-level "Color +/-" option defaults to on, unlike the
        // per-column spec default
        inheritedValues={{ colorPositiveNegative: true }}
        onChange={setConfig}
      />
    );
  };
  render(<Controlled />);
  const colorCheckbox = () => screen.getAllByRole('checkbox')[1];
  expect(colorCheckbox()).not.toBeChecked();

  await userEvent.click(screen.getByRole('button', { name: RESET_LABEL }));

  expect(colorCheckbox()).toBeChecked();
});

test('resettable marker is set on the chart-mirrored props only', () => {
  expect(SHARED_COLUMN_CONFIG_PROPS.showCellBars.resettable).toBe(true);
  expect(SHARED_COLUMN_CONFIG_PROPS.alignPositiveNegative.resettable).toBe(
    true,
  );
  expect(SHARED_COLUMN_CONFIG_PROPS.colorPositiveNegative.resettable).toBe(
    true,
  );
  expect(SHARED_COLUMN_CONFIG_PROPS.visible).not.toHaveProperty('resettable');
});
