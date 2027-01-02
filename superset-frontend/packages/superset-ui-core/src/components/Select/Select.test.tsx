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
  act,
  createEvent,
  fireEvent,
  render,
  screen,
  userEvent,
  waitFor,
  within,
} from '@superset-ui/core/spec';
import { formatNumber } from '@superset-ui/core';
import { supersetTheme } from '@apache-superset/core/theme';
import { Constants } from '@superset-ui/core/components';
import { Select } from '.';

type Option = {
  label: string;
  value: number;
  gender: string;
  disabled?: boolean;
};

const ARIA_LABEL = 'Test';
const NEW_OPTION = 'Kyle';
const NO_DATA = 'No data';
const LOADING = 'Loading...';
const OPTIONS: Option[] = [
  { label: 'John', value: 1, gender: 'Male' },
  { label: 'Liam', value: 2, gender: 'Male' },
  { label: 'Olivia', value: 3, gender: 'Female' },
  { label: 'Emma', value: 4, gender: 'Female' },
  { label: 'Noah', value: 5, gender: 'Male' },
  { label: 'Ava', value: 6, gender: 'Female' },
  { label: 'Oliver', value: 7, gender: 'Male' },
  { label: 'ElijahH', value: 8, gender: 'Male' },
  { label: 'Charlotte', value: 9, gender: 'Female' },
  { label: 'Giovanni', value: 10, gender: 'Male' },
  { label: 'Franco', value: 11, gender: 'Male' },
  { label: 'Sandro', value: 12, gender: 'Male' },
  { label: 'Alehandro', value: 13, gender: 'Male' },
  { label: 'Johnny', value: 14, gender: 'Male' },
  { label: 'Nikole', value: 15, gender: 'Female' },
  { label: 'Igor', value: 16, gender: 'Male' },
  { label: 'Guilherme', value: 17, gender: 'Male' },
  { label: 'Irfan', value: 18, gender: 'Male' },
  { label: 'George', value: 19, gender: 'Male' },
  { label: 'Ashfaq', value: 20, gender: 'Male' },
  { label: 'Herme', value: 21, gender: 'Male' },
  { label: 'Cher', value: 22, gender: 'Female' },
  { label: 'Her', value: 23, gender: 'Male' },
].sort((option1, option2) => option1.label.localeCompare(option2.label));
const NULL_OPTION = { label: '<NULL>', value: null } as unknown as {
  label: string;
  value: number;
};

// A dedicated option set for the stableSelectAll tests, kept local so it is
// isolated from tests that mutate the shared OPTIONS array (e.g. toggling
// `disabled`). A search for "Ap" matches a strict subset (Apple, Apricot).
const STABLE_OPTIONS = [
  { label: 'Apple', value: 1 },
  { label: 'Apricot', value: 2 },
  { label: 'Banana', value: 3 },
  { label: 'Blueberry', value: 4 },
  { label: 'Cherry', value: 5 },
  { label: 'Cranberry', value: 6 },
];

// A grouped option list for the stableSelectAll tests: bulk "Select all" must
// target the five leaf options, not the two value-less group headers.
const GROUPED_STABLE_OPTIONS = [
  {
    label: 'Citrus',
    options: [
      { label: 'Orange', value: 1 },
      { label: 'Lemon', value: 2 },
    ],
  },
  {
    label: 'Berries',
    options: [
      { label: 'Strawberry', value: 3 },
      { label: 'Blueberry', value: 4 },
      { label: 'Raspberry', value: 5 },
    ],
  },
];

const defaultProps = {
  allowClear: true,
  ariaLabel: ARIA_LABEL,
  labelInValue: true,
  options: OPTIONS,
  showSearch: true,
};

const getElementByClassName = (className: string) =>
  document.querySelector(className)! as HTMLElement;

const getElementsByClassName = (className: string) =>
  document.querySelectorAll(className)! as NodeListOf<HTMLElement>;

const getSelect = () =>
  screen.getByRole('combobox', { name: new RegExp(ARIA_LABEL, 'i') });

const selectAllButtonText = (length: number) =>
  `Select all (${formatNumber('SMART_NUMBER', length)})`;
const deselectAllButtonText = (length: number) =>
  `Clear (${formatNumber('SMART_NUMBER', length)})`;

const findSelectOption = (text: string) =>
  waitFor(() =>
    within(getElementByClassName('.ant-select-dropdown-list')).getByText(text),
  );

const querySelectOption = (text: string) =>
  waitFor(() =>
    within(getElementByClassName('.ant-select-dropdown-list')).queryByText(
      text,
    ),
  );

const getAllSelectOptions = () =>
  getElementsByClassName('.ant-select-item-option-content');

const findAllSelectOptions = () =>
  waitFor(() => getElementsByClassName('.ant-select-item-option-content'));

const findSelectValue = () =>
  // antd v6: single-mode value is `.ant-select-content-has-value`, multiple-mode
  // tags remain `.ant-select-selection-item`.
  waitFor(() =>
    getElementByClassName(
      '.ant-select-content-has-value, .ant-select-selection-item',
    ),
  );

const findAllSelectValues = () =>
  // antd v6: multiple-mode tags keep `.ant-select-selection-item`, single-mode
  // value is `.ant-select-content-has-value`.
  waitFor(() => [
    ...getElementsByClassName(
      '.ant-select-selection-item, .ant-select-content-has-value',
    ),
  ]);

const clearAll = async () =>
  await userEvent.click(screen.getByLabelText('close-circle'));

const matchOrder = async (expectedLabels: string[]) => {
  const actualLabels: string[] = [];
  (await findAllSelectOptions()).forEach(option => {
    actualLabels.push(option.textContent || '');
  });
  // menu is a virtual list, which means it may not render all options
  expect(actualLabels.slice(0, expectedLabels.length)).toEqual(
    expectedLabels.slice(0, actualLabels.length),
  );
  return true;
};

const type = async (text: string, delay?: number, clear = true) => {
  const select = getSelect();
  if (clear) {
    await userEvent.clear(select);
  }
  return await userEvent.type(select, text, { delay: delay ?? 10 });
};

const clearTypedText = async () => {
  const select = getSelect();
  await userEvent.clear(select);
};

const open = () => waitFor(async () => await userEvent.click(getSelect()));

// userEvent.type()'s `{Escape}` key sequence isn't reliably picked up by
// rc-select's keydown handler under jsdom; dispatch the key event directly.
const closeDropdown = () =>
  fireEvent.keyDown(getSelect(), {
    key: 'Escape',
    code: 'Escape',
    keyCode: 27,
  });

const reopen = async () => {
  closeDropdown();
  await open();
};

test('displays a header', async () => {
  const headerText = 'Header';
  render(<Select {...defaultProps} header={headerText} />);
  expect(screen.getByText(headerText)).toBeInTheDocument();
});

test('adds a new option if the value is not in the options, when options are empty', async () => {
  render(<Select {...defaultProps} options={[]} value={OPTIONS[0]} />);
  await open();
  expect(await findSelectOption(OPTIONS[0].label)).toBeInTheDocument();
  const options = await findAllSelectOptions();
  expect(options).toHaveLength(1);
  options.forEach((option, i) =>
    expect(option).toHaveTextContent(OPTIONS[i].label),
  );
});

test('adds a new option if the value is not in the options, when options have values', async () => {
  render(
    <Select {...defaultProps} options={[OPTIONS[1]]} value={OPTIONS[0]} />,
  );
  await open();
  expect(await findSelectOption(OPTIONS[0].label)).toBeInTheDocument();
  expect(await findSelectOption(OPTIONS[1].label)).toBeInTheDocument();
  const options = await findAllSelectOptions();
  expect(options).toHaveLength(2);
  options.forEach((option, i) =>
    expect(option).toHaveTextContent(OPTIONS[i].label),
  );
});

test('does not add a new option if the value is already in the options', async () => {
  render(
    <Select {...defaultProps} options={[OPTIONS[0]]} value={OPTIONS[0]} />,
  );
  await open();
  expect(await findSelectOption(OPTIONS[0].label)).toBeInTheDocument();
  const options = await findAllSelectOptions();
  expect(options).toHaveLength(1);
});

test('does not add new options when the value is in a nested/grouped option', async () => {
  const options = [
    {
      label: 'Group',
      options: [OPTIONS[0]],
    },
  ];
  render(<Select {...defaultProps} options={options} value={OPTIONS[0]} />);
  await open();
  expect(await findSelectOption(OPTIONS[0].label)).toBeInTheDocument();
  const selectOptions = await findAllSelectOptions();
  expect(selectOptions).toHaveLength(1);
});

test('inverts the selection', async () => {
  render(<Select {...defaultProps} invertSelection />);
  await open();
  await userEvent.click(await findSelectOption(OPTIONS[0].label));
  expect(await screen.findByLabelText('stop')).toBeInTheDocument();
});

test('sort the options by label if no sort comparator is provided', async () => {
  const unsortedOptions = [...OPTIONS].sort(() => Math.random());
  render(<Select {...defaultProps} options={unsortedOptions} />);
  await open();
  const options = await findAllSelectOptions();
  options.forEach((option, key) =>
    expect(option).toHaveTextContent(OPTIONS[key].label),
  );
});

test('should sort selected to top when in single mode', async () => {
  render(<Select {...defaultProps} mode="single" />);
  const originalLabels = OPTIONS.map(option => option.label);
  await open();
  await userEvent.click(await findSelectOption(originalLabels[1]));
  // after selection, keep the original order
  expect(await matchOrder(originalLabels)).toBe(true);

  // order selected to top when reopen
  await reopen();
  let labels = originalLabels.slice();
  labels = labels.splice(1, 1).concat(labels);
  expect(await matchOrder(labels)).toBe(true);

  // keep clicking other items, the updated order should still based on
  // original order
  await userEvent.click(await findSelectOption(originalLabels[5]));
  await matchOrder(labels);
  await reopen();
  labels = originalLabels.slice();
  labels = labels.splice(5, 1).concat(labels);
  expect(await matchOrder(labels)).toBe(true);

  // should revert to original order
  await clearAll();
  await reopen();
  expect(await matchOrder(originalLabels)).toBe(true);
});

test('should sort selected to the top when in multi mode', async () => {
  render(<Select {...defaultProps} mode="multiple" />);
  const originalLabels = OPTIONS.map(option => option.label);
  let labels = originalLabels.slice();

  await open();
  await userEvent.click(await findSelectOption(labels[2]));
  expect(await matchOrder(labels)).toBe(true);

  await reopen();
  labels = labels.splice(2, 1).concat(labels);
  expect(await matchOrder(labels)).toBe(true);

  await open();
  await userEvent.click(await findSelectOption(labels[5]));
  await reopen();
  labels = [labels.splice(0, 1)[0], labels.splice(4, 1)[0]].concat(labels);
  expect(await matchOrder(labels)).toBe(true);

  // should revert to original order
  await clearAll();
  await reopen();
  expect(await matchOrder(originalLabels)).toBe(true);
});

test('order of selected values is preserved until dropdown is closed', async () => {
  render(<Select {...defaultProps} mode="multiple" allowSelectAll={false} />);
  const originalLabels = OPTIONS.map(option => option.label);
  await open();
  await userEvent.click(await findSelectOption(originalLabels[1]));
  await userEvent.click(await findSelectOption(originalLabels[5]));
  expect(await matchOrder(originalLabels)).toBe(true);
});

test('searches for label or value', async () => {
  const [, , , , , , , , , , , option] = OPTIONS;
  render(<Select {...defaultProps} />);
  const search = option.value;
  await type(search.toString());
  const options = await findAllSelectOptions();
  expect(options.length).toBe(1);
  expect(options[0]).toHaveTextContent(option.label);
});

test('search order exact and startWith match first', async () => {
  render(<Select {...defaultProps} />);
  await type('Her');
  await waitFor(() => {
    const options = getAllSelectOptions();
    expect(options.length).toBe(4);
    expect(options[0]?.textContent).toEqual('Her');
    expect(options[1]?.textContent).toEqual('Herme');
    expect(options[2]?.textContent).toEqual('Cher');
    expect(options[3]?.textContent).toEqual('Guilherme');
  });
});

test('ignores case when searching', async () => {
  render(<Select {...defaultProps} />);
  await type('george');
  expect(await findSelectOption('George')).toBeInTheDocument();
});

test('same case should be ranked to the top', async () => {
  render(
    <Select
      {...defaultProps}
      options={[
        { value: 'Cac' },
        { value: 'abac' },
        { value: 'acbc' },
        { value: 'CAc' },
      ]}
    />,
  );
  await type('Ac');
  await waitFor(() => {
    const options = getAllSelectOptions();
    expect(options.length).toBe(4);
    expect(options[0]?.textContent).toEqual('acbc');
    expect(options[1]?.textContent).toEqual('CAc');
    expect(options[2]?.textContent).toEqual('abac');
    expect(options[3]?.textContent).toEqual('Cac');
  });
});

test('ignores special keys when searching', async () => {
  render(<Select {...defaultProps} />);
  await type('{shift}');
  expect(screen.queryByText(LOADING)).not.toBeInTheDocument();
});

test('searches for custom fields', async () => {
  render(<Select {...defaultProps} optionFilterProps={['label', 'gender']} />);
  await type('Liam');
  let options = await findAllSelectOptions();
  expect(options.length).toBe(1);
  expect(options[0]).toHaveTextContent('Liam');
  await type('Female');
  options = await findAllSelectOptions();
  expect(options.length).toBe(6);
  expect(options[0]).toHaveTextContent('Ava');
  expect(options[1]).toHaveTextContent('Charlotte');
  expect(options[2]).toHaveTextContent('Cher');
  expect(options[3]).toHaveTextContent('Emma');
  expect(options[4]).toHaveTextContent('Nikole');
  expect(options[5]).toHaveTextContent('Olivia');
  await type('1');
  expect(
    screen.getByText(NO_DATA, { selector: '.ant-empty-description' }),
  ).toBeInTheDocument();
});

test('removes duplicated values', async () => {
  render(<Select {...defaultProps} mode="multiple" allowNewOptions />);
  const input = getElementByClassName('.ant-select-input');
  const paste = createEvent.paste(input, {
    clipboardData: {
      getData: () => 'a,b,b,b,c,d,d',
    },
  });
  fireEvent(input, paste);
  const values = await findAllSelectValues();
  expect(values.length).toBe(4);
  expect(values[0]).toHaveTextContent('a');
  expect(values[1]).toHaveTextContent('b');
  expect(values[2]).toHaveTextContent('c');
  expect(values[3]).toHaveTextContent('d');
});

test('retains all typed values in multiple mode with allowNewOptions', async () => {
  // 2 predefined options + 3 typed values puts the selection count at
  // eligible + 1, which must not be read as "Select all" mode and collapse
  // one extra tag behind an undercounted "+ 1 ..." placeholder.
  render(
    <Select
      {...defaultProps}
      mode="multiple"
      allowNewOptions
      maxTagCount={2}
      options={OPTIONS.slice(0, 2)}
    />,
  );
  const typedValues = ['v1', 'v2', 'v3'];
  for (const typedValue of typedValues) {
    // eslint-disable-next-line no-await-in-loop
    await type(typedValue);
    // The new option is created by the debounced search handler, so wait for
    // it to appear before confirming it with Enter.
    // eslint-disable-next-line no-await-in-loop
    await findSelectOption(typedValue);
    // userEvent's `{enter}` has no keyCode, which rc-select's option list
    // needs; the keyUp releases rc-select's Enter lock for the next value.
    fireEvent.keyDown(getSelect(), {
      key: 'Enter',
      code: 'Enter',
      keyCode: 13,
    });
    fireEvent.keyUp(getSelect(), { key: 'Enter', code: 'Enter', keyCode: 13 });
  }
  const values = await findAllSelectValues();
  expect(values.length).toBe(3);
  expect(values[0]).toHaveTextContent('v1');
  expect(values[1]).toHaveTextContent('v2');
  expect(values[2]).toHaveTextContent('+ 1 ...');
});

test('typing an unquoted comma splits the value into a chip', async () => {
  render(<Select {...defaultProps} mode="multiple" allowNewOptions />);
  await type('Australia');
  expect(await findSelectOption('Australia')).toBeInTheDocument();
  await type(',', undefined, false);
  const values = await findAllSelectValues();
  expect(values.length).toBe(1);
  expect(values[0]).toHaveTextContent('Australia');
});

test('closing quote and separator arriving in a single input event still create the chip', async () => {
  render(<Select {...defaultProps} mode="multiple" allowNewOptions />);
  await open();
  await type('"Australia, U');
  // dead-key keyboard layouts deliver the closing quote together with the
  // next character in one input event
  fireEvent.change(getSelect(), { target: { value: '"Australia, US",' } });
  await waitFor(() =>
    expect(getElementsByClassName('.ant-select-selection-item')).toHaveLength(
      1,
    ),
  );
  expect(getElementByClassName('.ant-select-selection-item')).toHaveTextContent(
    'Australia, US',
  );
});

test('an options prop update mid-typing keeps the created option tokenizable', async () => {
  const { rerender } = render(
    <Select {...defaultProps} mode="multiple" allowNewOptions />,
  );
  await type('"Australia, US"');
  expect(await findSelectOption('Australia, US')).toBeInTheDocument();
  rerender(
    <Select
      {...defaultProps}
      options={[...OPTIONS]}
      mode="multiple"
      allowNewOptions
    />,
  );
  await type(',', undefined, false);
  await waitFor(() =>
    expect(getElementsByClassName('.ant-select-selection-item')).toHaveLength(
      1,
    ),
  );
  expect(getElementByClassName('.ant-select-selection-item')).toHaveTextContent(
    'Australia, US',
  );
});

test('typing a comma inside double quotes keeps the value as a single chip', async () => {
  render(<Select {...defaultProps} mode="multiple" allowNewOptions />);
  await type('"Australia, US"');
  expect(await findSelectOption('Australia, US')).toBeInTheDocument();
  await type(',', undefined, false);
  const values = await findAllSelectValues();
  expect(values.length).toBe(1);
  expect(values[0]).toHaveTextContent('Australia, US');
});

test('prevents the default paste action when pasted values are consumed', async () => {
  render(<Select {...defaultProps} mode="multiple" allowNewOptions />);
  const input = getElementByClassName('.ant-select-input');
  const paste = createEvent.paste(input, {
    clipboardData: {
      getData: () => `${OPTIONS[0].label},${OPTIONS[1].label}`,
    },
  });
  fireEvent(input, paste);
  await findAllSelectValues();
  expect(paste.defaultPrevented).toBe(true);
});

test('allows the default paste action when nothing is consumable', async () => {
  render(<Select {...defaultProps} mode="multiple" />);
  const input = getElementByClassName('.ant-select-input');
  const paste = createEvent.paste(input, {
    clipboardData: {
      getData: () => 'zzz,yyy',
    },
  });
  fireEvent(input, paste);
  expect(paste.defaultPrevented).toBe(false);
});

test('trims whitespace from pasted comma-separated values', async () => {
  render(<Select {...defaultProps} mode="multiple" allowNewOptions />);
  const input = getElementByClassName('.ant-select-input');
  const paste = createEvent.paste(input, {
    clipboardData: {
      getData: () => 'a, b,  c , d',
    },
  });
  fireEvent(input, paste);
  const values = await findAllSelectValues();
  expect(values.length).toBe(4);
  expect(values[0]).toHaveTextContent('a');
  expect(values[1]).toHaveTextContent('b');
  expect(values[2]).toHaveTextContent('c');
  expect(values[3]).toHaveTextContent('d');
});

test('renders a custom label', async () => {
  const options = [
    { value: 'John', label: <h1>John</h1> },
    { value: 'Liam', label: <h1>Liam</h1> },
    { value: 'Olivia', label: <h1>Olivia</h1> },
  ];
  render(<Select {...defaultProps} options={options} />);
  await open();
  expect(screen.getByRole('heading', { name: 'John' })).toBeInTheDocument();
  expect(screen.getByRole('heading', { name: 'Liam' })).toBeInTheDocument();
  expect(screen.getByRole('heading', { name: 'Olivia' })).toBeInTheDocument();
});

test('searches for a word with a custom label', async () => {
  const options = [
    { value: 'John', label: <h1>John</h1> },
    { value: 'Liam', label: <h1>Liam</h1> },
    { value: 'Olivia', label: <h1>Olivia</h1> },
  ];
  render(<Select {...defaultProps} options={options} />);
  await type('Liam');
  const selectOptions = await findAllSelectOptions();
  expect(selectOptions.length).toBe(1);
  expect(selectOptions[0]).toHaveTextContent('Liam');
});

test('removes a new option if the user does not select it', async () => {
  render(<Select {...defaultProps} allowNewOptions />);
  await type(NEW_OPTION);
  expect(await findSelectOption(NEW_OPTION)).toBeInTheDocument();
  await type('k');
  await waitFor(() =>
    expect(screen.queryByText(NEW_OPTION)).not.toBeInTheDocument(),
  );
});

test('clear all the values', async () => {
  const onClear = jest.fn();
  render(
    <Select
      {...defaultProps}
      mode="multiple"
      value={[OPTIONS[0], OPTIONS[1]]}
      onClear={onClear}
    />,
  );
  await clearAll();
  expect(onClear).toHaveBeenCalled();
  const values = await findAllSelectValues();
  expect(values.length).toBe(0);
});

test('cleans up temporary new option when clearAll is called in allowNewOptions mode', async () => {
  const onClear = jest.fn();
  render(
    <Select
      {...defaultProps}
      mode="multiple"
      allowNewOptions
      value={[{ label: 'Custom Tag', value: 'Custom Tag', isNewOption: true }]}
      onClear={onClear}
    />,
  );
  await clearAll();
  expect(onClear).toHaveBeenCalled();
  const values = await findAllSelectValues();
  expect(values.length).toBe(0);
});

test('marks only the option typed by the user as new', async () => {
  render(<Select {...defaultProps} allowNewOptions />);
  await type('Her');
  await findSelectOption('Her');
  expect(screen.queryByTestId('new-option-badge')).not.toBeInTheDocument();

  await type(NEW_OPTION);
  const newOption = await findSelectOption(NEW_OPTION);
  expect(within(newOption).getByTestId('new-option-badge')).toHaveTextContent(
    'New',
  );
});

test('does not add a new option if allowNewOptions is false', async () => {
  render(<Select {...defaultProps} options={OPTIONS} />);
  await open();
  await type(NEW_OPTION);
  expect(
    await screen.findByText(NO_DATA, { selector: '.ant-empty-description' }),
  ).toBeInTheDocument();
});

test('adds the null option when selected in single mode', async () => {
  render(<Select {...defaultProps} options={[OPTIONS[0], NULL_OPTION]} />);
  await open();
  await userEvent.click(await findSelectOption(NULL_OPTION.label));
  const values = await findAllSelectValues();
  expect(values[0]).toHaveTextContent(NULL_OPTION.label);
});

test('adds the null option when selected in multiple mode', async () => {
  render(
    <Select
      {...defaultProps}
      options={[OPTIONS[0], NULL_OPTION, OPTIONS[2]]}
      mode="multiple"
    />,
  );
  await open();
  await userEvent.click(await findSelectOption(OPTIONS[0].label));
  await userEvent.click(await findSelectOption(NULL_OPTION.label));
  const values = await findAllSelectValues();
  expect(values[0]).toHaveTextContent(OPTIONS[0].label);
  expect(values[1]).toHaveTextContent(NULL_OPTION.label);
});

test('renders the select with default props', () => {
  render(<Select {...defaultProps} />);
  expect(getSelect()).toBeInTheDocument();
});

test('opens the select without any data', async () => {
  render(<Select {...defaultProps} options={[]} />);
  await open();
  expect(
    screen.getByText(NO_DATA, { selector: '.ant-empty-description' }),
  ).toBeInTheDocument();
});

test('makes a selection in single mode', async () => {
  render(<Select {...defaultProps} />);
  const optionText = 'Emma';
  await open();
  await userEvent.click(await findSelectOption(optionText));
  expect(await findSelectValue()).toHaveTextContent(optionText);
});

test('multiple selections in multiple mode', async () => {
  render(<Select {...defaultProps} mode="multiple" />);
  await open();
  const [firstOption, secondOption] = OPTIONS;
  await userEvent.click(await findSelectOption(firstOption.label));
  await userEvent.click(await findSelectOption(secondOption.label));
  const values = await findAllSelectValues();
  expect(values[0]).toHaveTextContent(firstOption.label);
  expect(values[1]).toHaveTextContent(secondOption.label);
});

test('changes the selected item in single mode', async () => {
  const onChange = jest.fn();
  render(<Select {...defaultProps} onChange={onChange} />);
  await open();
  const [firstOption, secondOption] = OPTIONS;
  await userEvent.click(await findSelectOption(firstOption.label));
  expect(await findSelectValue()).toHaveTextContent(firstOption.label);
  expect(onChange).toHaveBeenCalledWith(
    expect.objectContaining({
      label: firstOption.label,
      value: firstOption.value,
    }),
    expect.objectContaining(firstOption),
  );
  // Selecting an option in single mode closes the dropdown, so reopen it
  // before clicking the next option.
  await open();
  await userEvent.click(await findSelectOption(secondOption.label));
  expect(onChange).toHaveBeenCalledWith(
    expect.objectContaining({
      label: secondOption.label,
      value: secondOption.value,
    }),
    expect.objectContaining(secondOption),
  );
  expect(await findSelectValue()).toHaveTextContent(secondOption.label);
});

test('deselects an item in multiple mode', async () => {
  render(<Select {...defaultProps} mode="multiple" />);
  await open();
  const [firstOption, secondOption] = OPTIONS;
  await userEvent.click(await findSelectOption(firstOption.label));
  await userEvent.click(await findSelectOption(secondOption.label));
  let values = await findAllSelectValues();
  expect(values.length).toBe(2);
  expect(values[0]).toHaveTextContent(firstOption.label);
  expect(values[1]).toHaveTextContent(secondOption.label);
  await userEvent.click(await findSelectOption(firstOption.label));
  values = await findAllSelectValues();
  expect(values.length).toBe(1);
  expect(values[0]).toHaveTextContent(secondOption.label);
});

test('adds a new option if none is available and allowNewOptions is true', async () => {
  render(<Select {...defaultProps} allowNewOptions />);
  await open();
  await type(NEW_OPTION);
  expect(await findSelectOption(NEW_OPTION)).toBeInTheDocument();
});

test('shows "No data" when allowNewOptions is false and a new option is entered', async () => {
  render(<Select {...defaultProps} allowNewOptions={false} />);
  await open();
  await type(NEW_OPTION);
  expect(
    await screen.findByText(NO_DATA, { selector: '.ant-empty-description' }),
  ).toBeInTheDocument();
});

test('does not show "No data" when allowNewOptions is true and a new option is entered', async () => {
  render(<Select {...defaultProps} allowNewOptions />);
  await open();
  await type(NEW_OPTION);
  await waitFor(() =>
    expect(screen.queryByText(NO_DATA)).not.toBeInTheDocument(),
  );
});

test('does not show "Loading..." when allowNewOptions is false and a new option is entered', async () => {
  render(<Select {...defaultProps} allowNewOptions={false} />);
  await open();
  await type(NEW_OPTION);
  expect(screen.queryByText(LOADING)).not.toBeInTheDocument();
});

test('does not add a new option if the option already exists', async () => {
  render(<Select {...defaultProps} allowNewOptions />);
  const option = OPTIONS[0].label;
  await open();
  await type(option);
  expect(await findSelectOption(option)).toBeInTheDocument();
});

test('sets a initial value in single mode', async () => {
  render(<Select {...defaultProps} value={OPTIONS[0]} />);
  expect(await findSelectValue()).toHaveTextContent(OPTIONS[0].label);
});

test('sets a initial value in multiple mode', async () => {
  render(
    <Select
      {...defaultProps}
      mode="multiple"
      value={[OPTIONS[0], OPTIONS[1]]}
    />,
  );
  const values = await findAllSelectValues();
  expect(values[0]).toHaveTextContent(OPTIONS[0].label);
  expect(values[1]).toHaveTextContent(OPTIONS[1].label);
});

test('searches for an item', async () => {
  render(<Select {...defaultProps} />);
  const search = 'Oli';
  await type(search);
  const options = await findAllSelectOptions();
  expect(options.length).toBe(2);
  expect(options[0]).toHaveTextContent('Oliver');
  expect(options[1]).toHaveTextContent('Olivia');
});

test('triggers getPopupContainer if passed', async () => {
  const getPopupContainer = jest.fn();
  render(<Select {...defaultProps} getPopupContainer={getPopupContainer} />);
  await open();
  expect(getPopupContainer).toHaveBeenCalled();
});

test('does not render a helper text by default', async () => {
  render(<Select {...defaultProps} />);
  await open();
  expect(screen.queryByRole('note')).not.toBeInTheDocument();
});

test('renders a helper text when one is provided', async () => {
  const helperText = 'Helper text';
  render(<Select {...defaultProps} helperText={helperText} />);
  await open();
  expect(screen.getByRole('note')).toBeInTheDocument();
  expect(screen.queryByText(helperText)).toBeInTheDocument();
});

test('finds an element with a numeric value and does not duplicate the options', async () => {
  const options = [
    { label: 'a', value: 11 },
    { label: 'b', value: 12 },
  ];
  render(<Select {...defaultProps} options={options} allowNewOptions />);
  await open();
  await type('11');
  expect(await findSelectOption('a')).toBeInTheDocument();
  expect(await querySelectOption('11')).not.toBeInTheDocument();
});

test('render "Select all" for multi select', async () => {
  render(<Select {...defaultProps} mode="multiple" options={OPTIONS} />);
  await open();
  expect(
    await screen.findByText(selectAllButtonText(OPTIONS.length)),
  ).toBeInTheDocument();
});

test('does not render "Select all" for single select', async () => {
  render(<Select {...defaultProps} options={OPTIONS} mode="single" />);
  await open();
  expect(
    screen.queryByText(selectAllButtonText(OPTIONS.length)),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByText(selectAllButtonText(OPTIONS.length)),
  ).not.toBeInTheDocument();
});

test('does not render "Select all" for an empty multiple select', async () => {
  render(<Select {...defaultProps} options={[]} mode="multiple" />);
  await open();
  expect(
    screen.queryByText(selectAllButtonText(OPTIONS.length)),
  ).not.toBeInTheDocument();
});

test('Renders "Select all" when searching', async () => {
  render(<Select {...defaultProps} options={OPTIONS} mode="multiple" />);
  await open();
  await type('Select');
  await waitFor(() =>
    expect(
      screen.queryByText(selectAllButtonText(OPTIONS.length)),
    ).not.toBeInTheDocument(),
  );
});

test('selects all values', async () => {
  render(
    <Select
      {...defaultProps}
      options={OPTIONS}
      mode="multiple"
      maxTagCount={0}
    />,
  );
  await open();
  await userEvent.click(
    await screen.findByText(selectAllButtonText(OPTIONS.length)),
  );
  const values = await findAllSelectValues();
  expect(values.length).toBe(1);
  expect(values[0]).toHaveTextContent(`+ ${OPTIONS.length} ...`);
});

test('unselects all values', async () => {
  render(
    <Select
      {...defaultProps}
      options={OPTIONS}
      mode="multiple"
      maxTagCount={0}
    />,
  );
  await open();
  await userEvent.click(
    await screen.findByText(selectAllButtonText(OPTIONS.length)),
  );
  let values = await findAllSelectValues();
  expect(values.length).toBe(1);
  expect(values[0]).toHaveTextContent(`+ ${OPTIONS.length} ...`);
  await userEvent.click(
    await screen.findByText(deselectAllButtonText(OPTIONS.length)),
  );
  values = await findAllSelectValues();
  expect(values.length).toBe(0);
});

test('deselecting a new value also removes it from the options', async () => {
  render(
    <Select
      {...defaultProps}
      options={OPTIONS.slice(0, 10)}
      mode="multiple"
      allowNewOptions
    />,
  );
  await open();
  await type(NEW_OPTION);
  expect(await findSelectOption(NEW_OPTION)).toBeInTheDocument();
  // userEvent's `{enter}` key sequence isn't reliably picked up by
  // rc-select's keydown handler under jsdom; dispatch the key event
  // directly, same as closeDropdown() does for Escape elsewhere in this
  // file. Do this before clearing the search text — it needs to still read
  // "Kyle" for Enter to confirm it as the new selection.
  fireEvent.keyDown(getSelect(), { key: 'Enter', code: 'Enter', keyCode: 13 });
  await clearTypedText();
  await userEvent.click(await findSelectOption(NEW_OPTION));
  expect(await querySelectOption(NEW_OPTION)).not.toBeInTheDocument();
});

test('Renders only 1 tag and an overflow tag in oneLine mode', () => {
  render(
    <Select
      {...defaultProps}
      value={[OPTIONS[0], OPTIONS[1], OPTIONS[2]]}
      mode="multiple"
      oneLine
    />,
  );
  expect(screen.getByText(OPTIONS[0].label)).toBeVisible();
  expect(screen.queryByText(OPTIONS[1].label)).not.toBeInTheDocument();
  expect(screen.queryByText(OPTIONS[2].label)).not.toBeInTheDocument();
  expect(screen.getByText('+ 2 ...')).toBeVisible();
});

test('Renders only an overflow tag if dropdown is open in oneLine mode', async () => {
  render(
    <Select
      {...defaultProps}
      value={[OPTIONS[0], OPTIONS[1], OPTIONS[2]]}
      mode="multiple"
      oneLine
    />,
  );
  await open();

  const withinSelector = within(getElementByClassName('.ant-select-content'));
  await waitFor(() => {
    expect(
      withinSelector.queryByText(OPTIONS[0].label),
    ).not.toBeInTheDocument();
    expect(
      withinSelector.queryByText(OPTIONS[1].label),
    ).not.toBeInTheDocument();
    expect(
      withinSelector.queryByText(OPTIONS[2].label),
    ).not.toBeInTheDocument();
    expect(withinSelector.getByText('+ 3 ...')).toBeVisible();
  });

  closeDropdown();

  expect(await withinSelector.findByText(OPTIONS[0].label)).toBeVisible();
  expect(withinSelector.queryByText(OPTIONS[1].label)).not.toBeInTheDocument();
  expect(withinSelector.queryByText(OPTIONS[2].label)).not.toBeInTheDocument();
  expect(withinSelector.getByText('+ 2 ...')).toBeVisible();
});

// Regression test for the bug described in: https://github.com/apache/superset/issues/39339
// The AntD v6 upgrade renamed `.ant-select-selection-overflow` (the tag
// container) to `.ant-select-content`, and a CSS rule meant only to cap the
// height of individual tags/placeholder text was mistakenly widened to also
// match the renamed container class. That capped the whole multi-row tag
// container to a single line's height, so wrapped rows spilled outside the
// select's border, the dropdown arrow mis-centered against the wrong height,
// and the search input (rendered last in the wrapped row) became invisible
// once the dropdown opened.
test('does not cap the tag container to a single line when tags wrap to multiple rows', () => {
  render(
    <Select
      {...defaultProps}
      value={OPTIONS.slice(0, 8)}
      mode="multiple"
      maxTagCount={6}
    />,
  );
  const content = getElementByClassName('.ant-select-content');
  expect(content).not.toHaveStyle({ maxHeight: '32px' });
});

// Test for checking the issue described in: https://github.com/apache/superset/issues/35132
test('Maintains stable maxTagCount to prevent click target disappearing in oneLine mode', async () => {
  render(
    <Select
      {...defaultProps}
      value={[OPTIONS[0], OPTIONS[1], OPTIONS[2]]}
      mode="multiple"
      oneLine
    />,
  );

  const withinSelector = within(getElementByClassName('.ant-select-content'));
  expect(withinSelector.getByText(OPTIONS[0].label)).toBeVisible();
  expect(withinSelector.getByText('+ 2 ...')).toBeVisible();

  // Use a raw fireEvent mouseDown (single synchronous event, same as what
  // rc-select itself listens for to open the dropdown) rather than
  // userEvent's multi-step interaction so we can observe the DOM in the
  // instant right after, before the dropdown-open effect (which collapses
  // tags to the overflow count) has had a chance to run — this is the exact
  // regression #35132 guarded against.
  fireEvent.mouseDown(getSelect());
  expect(withinSelector.getByText(OPTIONS[0].label)).toBeVisible();

  await waitFor(() => {
    expect(
      withinSelector.queryByText(OPTIONS[0].label),
    ).not.toBeInTheDocument();
    expect(withinSelector.getByText('+ 3 ...')).toBeVisible();
  });

  // Close dropdown
  closeDropdown();

  expect(await withinSelector.findByText(OPTIONS[0].label)).toBeVisible();
  expect(withinSelector.getByText('+ 2 ...')).toBeVisible();
});

test('dropdown width matches input width after tags collapse in oneLine mode', async () => {
  render(
    <div style={{ width: '300px' }}>
      <Select
        {...defaultProps}
        value={[OPTIONS[0], OPTIONS[1], OPTIONS[2]]}
        mode="multiple"
        oneLine
      />
    </div>,
  );

  await open();

  // Wait for RAF to complete and tags to collapse
  await waitFor(() => {
    const withinSelector = within(getElementByClassName('.ant-select-content'));
    expect(
      withinSelector.queryByText(OPTIONS[0].label),
    ).not.toBeInTheDocument();
    expect(withinSelector.getByText('+ 3 ...')).toBeVisible();
  });

  const selectElement = document.querySelector('.ant-select') as HTMLElement;
  expect(selectElement).toBeInTheDocument();

  // Mock the select element's width since JSDOM doesn't perform real layout
  jest.spyOn(selectElement, 'getBoundingClientRect').mockReturnValue({
    width: 300,
    height: 32,
    top: 0,
    left: 0,
    right: 300,
    bottom: 32,
    x: 0,
    y: 0,
    toJSON: () => ({}),
  } as DOMRect);

  // Close and reopen to trigger width measurement with mocked value
  closeDropdown();
  await open();

  const dropdown = document.querySelector(
    '.ant-select-dropdown',
  ) as HTMLElement;
  expect(dropdown).toBeInTheDocument();

  // Verify the dropdown has inline width matching the mocked select width
  await waitFor(() => {
    expect(parseInt(dropdown.style.width, 10)).toBe(300);
  });
});

test('does not render "Select all" when there are 0 or 1 options', async () => {
  const { rerender } = render(
    <Select {...defaultProps} options={[]} mode="multiple" allowNewOptions />,
  );
  await open();
  expect(screen.queryByText(selectAllButtonText(0))).not.toBeInTheDocument();
  rerender(
    <Select
      {...defaultProps}
      options={OPTIONS.slice(0, 1)}
      mode="multiple"
      allowNewOptions
    />,
  );
  await open();
  expect(screen.queryByText(selectAllButtonText(1))).not.toBeInTheDocument();
  rerender(
    <Select
      {...defaultProps}
      options={OPTIONS.slice(0, 2)}
      mode="multiple"
      allowNewOptions
    />,
  );
  await open();
  expect(screen.getByText(selectAllButtonText(2))).toBeInTheDocument();
});

test('do not count unselected disabled options in "Select all"', async () => {
  const options = [...OPTIONS];
  options[0].disabled = true;
  options[1].disabled = true;
  render(
    <Select
      {...defaultProps}
      options={options}
      mode="multiple"
      value={options[0]}
    />,
  );
  await open();
  // We have 2 options disabled but one is selected initially
  // Select all should count one and ignore the other
  expect(
    screen.getByText(selectAllButtonText(OPTIONS.length - 1)),
  ).toBeInTheDocument();
});

test('"Select all" does not count null-valued options', async () => {
  // A nullish-valued option (e.g. <NULL>, value: null) is skipped by
  // handleSelectAll, so it must not be counted in the "Select all" badge or
  // the count overstates the selection. Regression test for #40228. Uses a
  // local options array to stay isolated from tests that mutate OPTIONS.
  const localOptions = [
    { label: 'Alpha', value: 1 },
    { label: 'Bravo', value: 2 },
  ];
  render(
    <Select
      {...defaultProps}
      options={[...localOptions, NULL_OPTION]}
      mode="multiple"
      maxTagCount={0}
    />,
  );
  await open();
  // Three options are visible, but the <NULL> option is not bulk-selectable,
  // so the badge must count only the two real options (would be 3 before fix).
  await userEvent.click(
    await screen.findByText(selectAllButtonText(localOptions.length)),
  );
  // And Select all selects exactly those two — the null option is skipped.
  const values = await findAllSelectValues();
  expect(values.length).toBe(1);
  expect(values[0]).toHaveTextContent(`+ ${localOptions.length} ...`);
});

test('"Select all" counts and selects falsy non-nullish values while skipping null', async () => {
  const onChange = jest.fn();
  const localOptions = [
    { label: '0', value: 0 },
    { label: 'Empty', value: '' },
    { label: '1', value: 1 },
    NULL_OPTION,
  ];
  render(
    <Select
      {...defaultProps}
      options={localOptions}
      mode="multiple"
      onChange={onChange}
    />,
  );
  await open();
  const selectAll = await screen.findByText(selectAllButtonText(3));
  await userEvent.click(selectAll);
  await waitFor(() => expect(onChange).toHaveBeenCalled());
  expect(onChange.mock.calls.at(-1)?.[0]).toEqual([0, '', 1]);
  expect(await screen.findByText(deselectAllButtonText(3))).toBeInTheDocument();
});

test('"Select all" counts an already-selected disabled option with value 0', async () => {
  const onChange = jest.fn();
  const localOptions = [
    { label: 'Zero', value: 0, disabled: true },
    { label: 'One', value: 1 },
    { label: 'Two', value: 2 },
  ];
  render(
    <Select
      {...defaultProps}
      options={localOptions}
      mode="multiple"
      value={[0]}
      onChange={onChange}
    />,
  );
  await open();
  const selectAll = await screen.findByText(selectAllButtonText(3));
  await userEvent.click(selectAll);
  await waitFor(() => expect(onChange).toHaveBeenCalled());
  expect(onChange.mock.calls.at(-1)?.[0]).toEqual([0, 1, 2]);
});

test('stableSelectAll renders and selects option with value 0 when only 2 options exist', async () => {
  const onChange = jest.fn();
  const localOptions = [
    { label: '0', value: 0 },
    { label: '1', value: 1 },
  ];
  render(
    <Select
      {...defaultProps}
      options={localOptions}
      mode="multiple"
      stableSelectAll
      onChange={onChange}
    />,
  );
  await open();
  const selectAll = await screen.findByText(selectAllButtonText(2));
  await userEvent.click(selectAll);
  await waitFor(() => expect(onChange).toHaveBeenCalled());
  expect(onChange.mock.calls.at(-1)?.[0]).toEqual([0, 1]);
});

test('"Deselect all" counts all selected options', async () => {
  render(<Select {...defaultProps} allowNewOptions mode="multiple" />);
  await open();
  await userEvent.click(await findSelectOption('Ava'));
  expect(await screen.findByText(deselectAllButtonText(1))).toBeInTheDocument();
});

test('"Deselect all" counts new selected options', async () => {
  render(<Select {...defaultProps} allowNewOptions mode="multiple" />);
  await open();
  await type(NEW_OPTION);
  await userEvent.click(await findSelectOption(NEW_OPTION));
  await clearTypedText();
  await open();
  await userEvent.click(await findSelectOption('Ava'));
  expect(await screen.findByText(deselectAllButtonText(2))).toBeInTheDocument();
});

test('"Select all" does not count unselected new options', async () => {
  render(<Select {...defaultProps} allowNewOptions mode="multiple" />);
  await open();
  await type('er');
  // We have 5 options matching the search
  expect(await screen.findByText(selectAllButtonText(5))).toBeInTheDocument();
});

test('"Select all" does not affect disabled options', async () => {
  const options = [...OPTIONS];
  options[0].disabled = true;
  options[1].disabled = true;
  render(
    <Select
      {...defaultProps}
      options={options}
      mode="multiple"
      value={options[0]}
    />,
  );
  await open();

  // We have 2 options disabled but one is selected initially
  expect(await findSelectValue()).toHaveTextContent(options[0].label);
  expect(await findSelectValue()).not.toHaveTextContent(options[1].label);

  // Checking Select all shouldn't affect the disabled options
  const selectAll = selectAllButtonText(OPTIONS.length - 1);
  await userEvent.click(await screen.findByText(selectAll));
  expect(await findSelectValue()).toHaveTextContent(options[0].label);
  expect(await findSelectValue()).not.toHaveTextContent(options[1].label);

  // Unchecking Select all shouldn't affect the disabled options
  await userEvent.click(await screen.findByText(selectAll));
  expect(await findSelectValue()).toHaveTextContent(options[0].label);
  expect(await findSelectValue()).not.toHaveTextContent(options[1].label);
});

test('abbreviates large numbers in bulk action buttons', async () => {
  const manyOptions = Array.from({ length: 1500 }, (_, i) => ({
    label: `Option ${i}`,
    value: i,
  }));
  render(<Select {...defaultProps} mode="multiple" options={manyOptions} />);
  await open();
  // SMART_NUMBER format uses lowercase 'k' for thousands (d3-format)
  expect(await screen.findByText('Select all (1.5k)')).toBeInTheDocument();
});

// The stableSelectAll tests advance fake timers past the FAST_DEBOUNCE so the
// component's own search filter narrows `visibleOptions` (and flips
// `isSearching`) before asserting — the exact point at which the un-fixed code
// drops the badge to the search-scoped count. Asserting before that debounce
// fires (as an earlier revision did) would pass against the un-fixed code too.
test('stableSelectAll pins the "Select all" count to the full option set while searching', async () => {
  jest.useFakeTimers({ advanceTimers: true });
  try {
    render(
      <Select
        {...defaultProps}
        options={STABLE_OPTIONS}
        mode="multiple"
        stableSelectAll
      />,
    );
    const select = getSelect();
    await userEvent.click(select);
    // Baseline: the full-column count is shown before any search.
    expect(
      await screen.findByText(selectAllButtonText(STABLE_OPTIONS.length)),
    ).toBeInTheDocument();

    await userEvent.type(select, 'Ap');
    act(() => {
      jest.advanceTimersByTime(Constants.FAST_DEBOUNCE + 50);
    });
    // The visible list narrows to the searched subset...
    await waitFor(() => expect(getAllSelectOptions().length).toBe(2));

    // ...but the badge must still report the full column count.
    expect(
      screen.getByText(selectAllButtonText(STABLE_OPTIONS.length)),
    ).toBeInTheDocument();
    expect(screen.queryByText(selectAllButtonText(2))).not.toBeInTheDocument();
  } finally {
    jest.useRealTimers();
  }
});

test('without stableSelectAll the "Select all" count narrows to the searched subset', async () => {
  jest.useFakeTimers({ advanceTimers: true });
  try {
    render(
      <Select {...defaultProps} options={STABLE_OPTIONS} mode="multiple" />,
    );
    const select = getSelect();
    await userEvent.click(select);
    expect(
      await screen.findByText(selectAllButtonText(STABLE_OPTIONS.length)),
    ).toBeInTheDocument();

    await userEvent.type(select, 'Ap');
    act(() => {
      jest.advanceTimersByTime(Constants.FAST_DEBOUNCE + 50);
    });
    await waitFor(() => expect(getAllSelectOptions().length).toBe(2));

    // Generic consumers keep the search-scoped count.
    expect(screen.getByText(selectAllButtonText(2))).toBeInTheDocument();
    expect(
      screen.queryByText(selectAllButtonText(STABLE_OPTIONS.length)),
    ).not.toBeInTheDocument();
  } finally {
    jest.useRealTimers();
  }
});

test('stableSelectAll selects the entire option set even while a search is active', async () => {
  jest.useFakeTimers({ advanceTimers: true });
  try {
    const onChange = jest.fn();
    render(
      <Select
        {...defaultProps}
        options={STABLE_OPTIONS}
        mode="multiple"
        stableSelectAll
        onChange={onChange}
      />,
    );
    const select = getSelect();
    await userEvent.click(select);
    await screen.findByText(selectAllButtonText(STABLE_OPTIONS.length));

    await userEvent.type(select, 'Ap');
    act(() => {
      jest.advanceTimersByTime(Constants.FAST_DEBOUNCE + 50);
    });
    await waitFor(() => expect(getAllSelectOptions().length).toBe(2));

    await userEvent.click(
      screen.getByText(selectAllButtonText(STABLE_OPTIONS.length)),
    );
    await waitFor(() => expect(onChange).toHaveBeenCalled());
    expect(onChange.mock.calls.at(-1)?.[0]).toHaveLength(STABLE_OPTIONS.length);
  } finally {
    jest.useRealTimers();
  }
});

test('stableSelectAll excludes disabled options from the full-set count while searching', async () => {
  jest.useFakeTimers({ advanceTimers: true });
  try {
    // Cherry is disabled → 5 of the 6 options are selectable.
    const options = STABLE_OPTIONS.map(option =>
      option.label === 'Cherry' ? { ...option, disabled: true } : option,
    );
    render(
      <Select
        {...defaultProps}
        options={options}
        mode="multiple"
        stableSelectAll
      />,
    );
    const select = getSelect();
    await userEvent.click(select);
    expect(await screen.findByText(selectAllButtonText(5))).toBeInTheDocument();

    await userEvent.type(select, 'Ap');
    act(() => {
      jest.advanceTimersByTime(Constants.FAST_DEBOUNCE + 50);
    });
    await waitFor(() => expect(getAllSelectOptions().length).toBe(2));

    // The count reflects the full selectable set (5), not the 2 visible.
    expect(screen.getByText(selectAllButtonText(5))).toBeInTheDocument();
    expect(screen.queryByText(selectAllButtonText(2))).not.toBeInTheDocument();
  } finally {
    jest.useRealTimers();
  }
});

test('stableSelectAll deduplicates already-selected values when selecting the full set', async () => {
  jest.useFakeTimers({ advanceTimers: true });
  try {
    const onChange = jest.fn();
    // Apple (1) is already selected; the "Ap" search narrows the visible list
    // to a subset while "Select all" still targets the whole set.
    render(
      <Select
        {...defaultProps}
        options={STABLE_OPTIONS}
        mode="multiple"
        stableSelectAll
        value={[{ label: 'Apple', value: 1 }]}
        onChange={onChange}
      />,
    );
    const select = getSelect();
    await userEvent.click(select);
    await screen.findByText(selectAllButtonText(STABLE_OPTIONS.length));

    await userEvent.type(select, 'Ap');
    act(() => {
      jest.advanceTimersByTime(Constants.FAST_DEBOUNCE + 50);
    });
    await waitFor(() => expect(getAllSelectOptions().length).toBe(2));

    await userEvent.click(
      screen.getByText(selectAllButtonText(STABLE_OPTIONS.length)),
    );
    await waitFor(() => expect(onChange).toHaveBeenCalled());
    // Full set is 6; the already-selected Apple is not duplicated (a failed
    // dedup would push it again and yield 7).
    expect(onChange.mock.calls.at(-1)?.[0]).toHaveLength(STABLE_OPTIONS.length);
  } finally {
    jest.useRealTimers();
  }
});

test('stableSelectAll keeps "Clear" counting and clearing the full selection while searching', async () => {
  jest.useFakeTimers({ advanceTimers: true });
  try {
    const onChange = jest.fn();
    // Pre-select Banana (3) and Cherry (5); neither matches the "Ap" search.
    render(
      <Select
        {...defaultProps}
        options={STABLE_OPTIONS}
        mode="multiple"
        stableSelectAll
        value={[
          { label: 'Banana', value: 3 },
          { label: 'Cherry', value: 5 },
        ]}
        onChange={onChange}
      />,
    );
    const select = getSelect();
    await userEvent.click(select);
    expect(
      await screen.findByText(deselectAllButtonText(2)),
    ).toBeInTheDocument();

    await userEvent.type(select, 'Ap');
    act(() => {
      jest.advanceTimersByTime(Constants.FAST_DEBOUNCE + 50);
    });
    await waitFor(() => expect(getAllSelectOptions().length).toBe(2));

    // "Clear" still reflects the full selection (2), not the visible subset (0).
    expect(screen.getByText(deselectAllButtonText(2))).toBeInTheDocument();
    expect(
      screen.queryByText(deselectAllButtonText(0)),
    ).not.toBeInTheDocument();

    // Clicking it removes the whole selection even though those values are not
    // in the search results.
    await userEvent.click(screen.getByText(deselectAllButtonText(2)));
    await waitFor(() => expect(onChange).toHaveBeenCalled());
    expect(onChange.mock.calls.at(-1)?.[0]).toHaveLength(0);
  } finally {
    jest.useRealTimers();
  }
});

test('stableSelectAll "Clear" count matches the action for a selected <NULL> value while searching', async () => {
  jest.useFakeTimers({ advanceTimers: true });
  try {
    const onChange = jest.fn();
    // The <NULL> option carries a null value, which "Select all" skips but
    // "Clear" (like the un-gated path) still removes. Pre-select <NULL> and
    // Banana (3); "Ap" hides both. The Clear count must equal what Clear
    // removes — otherwise the label overstates the action.
    render(
      <Select
        {...defaultProps}
        options={[...STABLE_OPTIONS, NULL_OPTION]}
        mode="multiple"
        stableSelectAll
        value={[NULL_OPTION, { label: 'Banana', value: 3 }]}
        onChange={onChange}
      />,
    );
    const select = getSelect();
    await userEvent.click(select);
    expect(
      await screen.findByText(deselectAllButtonText(2)),
    ).toBeInTheDocument();

    await userEvent.type(select, 'Ap');
    act(() => {
      jest.advanceTimersByTime(Constants.FAST_DEBOUNCE + 50);
    });
    await waitFor(() => expect(getAllSelectOptions().length).toBe(2));

    // Count still reflects the full selection (2)...
    expect(screen.getByText(deselectAllButtonText(2))).toBeInTheDocument();
    // ...and clicking removes all of it, including the <NULL> selection.
    await userEvent.click(screen.getByText(deselectAllButtonText(2)));
    await waitFor(() => expect(onChange).toHaveBeenCalled());
    expect(onChange.mock.calls.at(-1)?.[0]).toHaveLength(0);
  } finally {
    jest.useRealTimers();
  }
});

test('stableSelectAll does not read a normal selection as the "Select all" sentinel while searching', async () => {
  jest.useFakeTimers({ advanceTimers: true });
  try {
    // Pre-select four values, then search so exactly three eligible options are
    // visible: selectValue.length (4) === selectAllEligible.length (3) + 1 — the
    // coincidence that used to flip selectAllMode true. stableSelectAll adds real
    // values with no phantom "Select all" slot, so the collapsed-tag count must
    // not subtract one for a sentinel that does not exist.
    render(
      <Select
        {...defaultProps}
        options={STABLE_OPTIONS}
        mode="multiple"
        stableSelectAll
        maxTagCount={2}
        value={[
          { label: 'Apple', value: 1 },
          { label: 'Apricot', value: 2 },
          { label: 'Banana', value: 3 },
          { label: 'Blueberry', value: 4 },
        ]}
      />,
    );
    const select = getSelect();
    await userEvent.click(select);

    await userEvent.type(select, 'erry');
    act(() => {
      jest.advanceTimersByTime(Constants.FAST_DEBOUNCE + 50);
    });
    // Blueberry, Cherry, Cranberry match "erry".
    await waitFor(() => expect(getAllSelectOptions().length).toBe(3));

    // Four selected, two shown → two hidden. The overflow badge must report
    // "+ 2 ...", not the sentinel-undercounted "+ 1 ...".
    expect(screen.getByText('+ 2 ...')).toBeInTheDocument();
    expect(screen.queryByText('+ 1 ...')).not.toBeInTheDocument();
  } finally {
    jest.useRealTimers();
  }
});

test('stableSelectAll counts and selects grouped options by their leaf values', async () => {
  const onChange = jest.fn();
  render(
    <Select
      {...defaultProps}
      options={GROUPED_STABLE_OPTIONS}
      mode="multiple"
      stableSelectAll
      onChange={onChange}
    />,
  );
  const select = getSelect();
  await userEvent.click(select);

  // Five leaf options across two groups. The group headers carry no value, so
  // without flattening the full set the count collapses to zero and the bulk
  // actions disappear entirely.
  const selectAll = await screen.findByText(selectAllButtonText(5));
  expect(selectAll).toBeInTheDocument();

  await userEvent.click(selectAll);
  await waitFor(() => expect(onChange).toHaveBeenCalled());

  const [selectedValues, selectedOptions] = onChange.mock.calls.at(-1) ?? [];
  const valueOf = (item: number | { value: number }) =>
    item && typeof item === 'object' ? item.value : item;
  const sortNumeric = (values: number[]) => [...values].sort((a, b) => a - b);

  // The five leaf values are selected — never the value-less group headers.
  expect(sortNumeric(selectedValues.map(valueOf))).toEqual([1, 2, 3, 4, 5]);
  // The option metadata alongside the values is also the flattened leaf set,
  // not an empty array left over from filtering the group nodes.
  expect(sortNumeric(selectedOptions.map(valueOf))).toEqual([1, 2, 3, 4, 5]);
});

test('dropdown takes full width of the select input for multi select', async () => {
  render(
    <div style={{ width: '400px' }}>
      <Select {...defaultProps} mode="multiple" options={OPTIONS} />
    </div>,
  );
  await open();
  const dropdown = document.querySelector(
    '.ant-select-dropdown',
  ) as HTMLElement;
  expect(dropdown).toBeInTheDocument();
  // When popupMatchSelectWidth is true, antd dynamically matches the
  // trigger width and does not set a fixed inline width on the dropdown.
  const widthValue = parseInt(dropdown.style.width, 10);
  expect(Number.isNaN(widthValue) || widthValue === 0).toBe(true);
});

test('dropdown takes full width of the select input for single select', async () => {
  render(
    <div style={{ width: '400px' }}>
      <Select {...defaultProps} mode="single" options={OPTIONS} />
    </div>,
  );
  await open();
  const dropdown = document.querySelector(
    '.ant-select-dropdown',
  ) as HTMLElement;
  expect(dropdown).toBeInTheDocument();
  const widthValue = parseInt(dropdown.style.width, 10);
  expect(Number.isNaN(widthValue) || widthValue === 0).toBe(true);
});

test('does not fire onChange when searching but no selection', async () => {
  const onChange = jest.fn();
  render(
    <main>
      <Select
        {...defaultProps}
        onChange={onChange}
        mode="multiple"
        allowNewOptions
      />
    </main>,
  );
  await open();
  await type('Joh');
  await userEvent.click(await findSelectOption('John'));
  await userEvent.click(screen.getByRole('main'));
  expect(onChange).toHaveBeenCalledTimes(1);
});

test('fires onChange when clearing the selection in single mode', async () => {
  const onChange = jest.fn();
  render(
    <Select
      {...defaultProps}
      onChange={onChange}
      mode="single"
      value={OPTIONS[0]}
    />,
  );
  await clearAll();
  expect(onChange).toHaveBeenCalledTimes(1);
});

test('fires onChange when clearing the selection in multiple mode', async () => {
  const onChange = jest.fn();
  render(
    <Select
      {...defaultProps}
      onChange={onChange}
      mode="multiple"
      value={OPTIONS[0]}
    />,
  );
  await clearAll();
  expect(onChange).toHaveBeenCalledTimes(1);
});

test('fires onChange when pasting a selection', async () => {
  const onChange = jest.fn();
  render(<Select {...defaultProps} onChange={onChange} />);
  await open();
  const input = getElementByClassName('.ant-select-input');
  const paste = createEvent.paste(input, {
    clipboardData: {
      getData: () => OPTIONS[0].label,
    },
  });
  fireEvent(input, paste);
  expect(onChange).toHaveBeenCalledTimes(1);
});

test('does not duplicate options when using numeric values', async () => {
  render(
    <Select
      {...defaultProps}
      mode="multiple"
      options={[
        { label: '1', value: 1 },
        { label: '2', value: 2 },
      ]}
    />,
  );
  await type('1');
  await waitFor(() => expect(getAllSelectOptions().length).toBe(1));
});

test('pasting an existing option does not duplicate it', async () => {
  render(<Select {...defaultProps} options={[OPTIONS[0]]} />);
  await open();
  const input = getElementByClassName('.ant-select-input');
  const paste = createEvent.paste(input, {
    clipboardData: {
      getData: () => OPTIONS[0].label,
    },
  });
  fireEvent(input, paste);
  expect(await findAllSelectOptions()).toHaveLength(1);
});

test('pasting an existing option does not duplicate it in multiple mode', async () => {
  const options = [
    { label: 'John', value: 1 },
    { label: 'Liam', value: 2 },
    { label: 'Olivia', value: 3 },
  ];
  render(
    <Select
      {...defaultProps}
      options={options}
      mode="multiple"
      allowSelectAll={false}
      allowNewOptions
    />,
  );
  await open();
  const input = getElementByClassName('.ant-select-input');
  const paste = createEvent.paste(input, {
    clipboardData: {
      getData: () => 'John,Liam,Peter',
    },
  });
  fireEvent(input, paste);
  // Only Peter should be added
  expect(await findAllSelectOptions()).toHaveLength(4);
});

test('pasting an non-existent option should not add it if allowNewOptions is false', async () => {
  render(<Select {...defaultProps} options={[]} allowNewOptions={false} />);
  await open();
  const input = getElementByClassName('.ant-select-input');
  const paste = createEvent.paste(input, {
    clipboardData: {
      getData: () => 'John',
    },
  });
  fireEvent(input, paste);
  expect(await findAllSelectOptions()).toHaveLength(0);
});

// Reference for the bug this tests: https://github.com/apache/superset/issues/32645
// Dashboard filters with "Dynamically search all filter values" only load a
// page of options client-side, so a pasted value outside that page used to be
// silently dropped. allowNewOptionsOnPaste keeps such values so the filter can
// still apply them.
test('keeps pasted values outside loaded options when allowNewOptionsOnPaste is true', async () => {
  const onChange = jest.fn();
  render(
    <Select
      {...defaultProps}
      mode="multiple"
      allowNewOptions={false}
      allowNewOptionsOnPaste
      onChange={onChange}
    />,
  );
  const input = getElementByClassName('.ant-select-input');
  const paste = createEvent.paste(input, {
    clipboardData: {
      // Liam is a loaded option; OutsideValue is not in the loaded page.
      getData: () => 'Liam,OutsideValue',
    },
  });
  fireEvent(input, paste);
  await waitFor(() => {
    const values = [
      ...getElementsByClassName('.ant-select-selection-item'),
    ].map(value => value.textContent);
    // The paste handler appends, so the loaded option resolves first.
    expect(values).toEqual(['Liam', 'OutsideValue']);
  });
  // Assert the unloaded value actually reaches the change handler (the value
  // that gets applied to the filter query), not just the rendered label.
  expect(onChange).toHaveBeenCalledWith(
    expect.arrayContaining([
      expect.objectContaining({ value: 'OutsideValue' }),
    ]),
    expect.anything(),
  );
});

test('trims whitespace around pasted comma-separated values', async () => {
  const onChange = jest.fn();
  render(
    <Select
      {...defaultProps}
      mode="multiple"
      allowNewOptions={false}
      allowNewOptionsOnPaste
      onChange={onChange}
    />,
  );
  const input = getElementByClassName('.ant-select-input');
  const paste = createEvent.paste(input, {
    clipboardData: {
      // Note the space after the comma — it must not leak into the value.
      getData: () => 'Liam, OutsideValue',
    },
  });
  fireEvent(input, paste);
  await waitFor(() => {
    const values = [
      ...getElementsByClassName('.ant-select-selection-item'),
    ].map(value => value.textContent);
    expect(values).toEqual(['Liam', 'OutsideValue']);
  });
  expect(onChange).toHaveBeenCalledWith(
    expect.arrayContaining([
      expect.objectContaining({ value: 'OutsideValue' }),
    ]),
    expect.anything(),
  );
});

test('does not create an empty option when pasting blank text', async () => {
  const onChange = jest.fn();
  render(
    <Select
      {...defaultProps}
      mode="multiple"
      allowNewOptions={false}
      allowNewOptionsOnPaste
      onChange={onChange}
    />,
  );
  const input = getElementByClassName('.ant-select-input');
  const paste = createEvent.paste(input, {
    clipboardData: {
      getData: () => '   ',
    },
  });
  fireEvent(input, paste);
  await waitFor(() => {
    const values = [
      ...getElementsByClassName('.ant-select-selection-item'),
    ].map(value => value.textContent);
    expect(values).toEqual([]);
  });
  // No empty-string value should ever reach the handler.
  onChange.mock.calls.forEach(([value]) => {
    expect(value).not.toContain('');
  });
});

test('drops pasted values outside loaded options when allowNewOptionsOnPaste is false', async () => {
  render(<Select {...defaultProps} mode="multiple" allowNewOptions={false} />);
  const input = getElementByClassName('.ant-select-input');
  const paste = createEvent.paste(input, {
    clipboardData: {
      getData: () => 'Liam,OutsideValue',
    },
  });
  fireEvent(input, paste);
  await waitFor(() => {
    const values = [
      ...getElementsByClassName('.ant-select-selection-item'),
    ].map(value => value.textContent);
    expect(values).toEqual(['Liam']);
  });
});

test('does not fire onChange if the same value is selected in single mode', async () => {
  const onChange = jest.fn();
  render(<Select {...defaultProps} onChange={onChange} />);
  const optionText = 'Emma';
  await open();
  expect(onChange).toHaveBeenCalledTimes(0);
  await userEvent.click(await findSelectOption(optionText));
  expect(onChange).toHaveBeenCalledTimes(1);
  // Selecting an option in single mode closes the dropdown, so reopen it
  // before clicking the same option again.
  await open();
  await userEvent.click(await findSelectOption(optionText));
  expect(onChange).toHaveBeenCalledTimes(1);
});

test('does not fire onChange when pasting unmatched text in single mode', async () => {
  const onChange = jest.fn();
  render(<Select {...defaultProps} onChange={onChange} />);
  await open();
  const input = getElementByClassName('.ant-select-input');
  const paste = createEvent.paste(input, {
    clipboardData: {
      getData: () => 'NonExistentOption',
    },
  });
  fireEvent(input, paste);
  expect(onChange).not.toHaveBeenCalled();
  expect(getElementByClassName('.ant-select-content-has-value')).toBeNull();
});

test('does not fire onChange when pasting unmatched text with an existing selection in single mode', async () => {
  const onChange = jest.fn();
  render(<Select {...defaultProps} value={OPTIONS[0]} onChange={onChange} />);
  await open();
  const input = getElementByClassName('.ant-select-input');
  const paste = createEvent.paste(input, {
    clipboardData: {
      getData: () => 'NonExistentOption',
    },
  });
  fireEvent(input, paste);
  expect(onChange).not.toHaveBeenCalled();
});

test('does not fire onChange when pasting the already-selected value in single mode', async () => {
  const onChange = jest.fn();
  render(<Select {...defaultProps} value={OPTIONS[0]} onChange={onChange} />);
  await open();
  const input = getElementByClassName('.ant-select-input');
  const paste = createEvent.paste(input, {
    clipboardData: {
      getData: () => OPTIONS[0].label,
    },
  });
  fireEvent(input, paste);
  expect(onChange).not.toHaveBeenCalled();
});

test('does not fire onChange when pasting unmatched text in multiple mode', async () => {
  const onChange = jest.fn();
  render(<Select {...defaultProps} mode="multiple" onChange={onChange} />);
  await open();
  const input = getElementByClassName('.ant-select-input');
  const paste = createEvent.paste(input, {
    clipboardData: {
      getData: () => 'NonExistentA,NonExistentB',
    },
  });
  fireEvent(input, paste);
  expect(onChange).not.toHaveBeenCalled();
  expect(getElementsByClassName('.ant-select-selection-item')).toHaveLength(0);
});

test('does not fire onChange when pasting only already-selected values in multiple mode', async () => {
  const onChange = jest.fn();
  render(
    <Select
      {...defaultProps}
      mode="multiple"
      value={[OPTIONS[0]]}
      onChange={onChange}
    />,
  );
  await open();
  const input = getElementByClassName('.ant-select-input');
  const paste = createEvent.paste(input, {
    clipboardData: {
      getData: () => OPTIONS[0].label,
    },
  });
  fireEvent(input, paste);
  expect(onChange).not.toHaveBeenCalled();
});

test('fires onChange when pasting an option with numeric value 0 in single mode', async () => {
  const onChange = jest.fn();
  render(
    <Select
      {...defaultProps}
      labelInValue={false}
      options={[
        { label: 'Zero', value: 0 },
        { label: 'One', value: 1 },
      ]}
      onChange={onChange}
    />,
  );
  await open();
  const input = getElementByClassName('.ant-select-input');
  const paste = createEvent.paste(input, {
    clipboardData: {
      getData: () => 'Zero',
    },
  });
  fireEvent(input, paste);
  await waitFor(() => expect(onChange).toHaveBeenCalledTimes(1));
  expect(onChange).toHaveBeenCalledWith(
    0,
    expect.objectContaining({ value: 0 }),
  );
});

test('fires onChange when pasting the null option into an empty single select', async () => {
  const onChange = jest.fn();
  render(
    <Select
      {...defaultProps}
      options={[OPTIONS[0], NULL_OPTION]}
      onChange={onChange}
    />,
  );
  await open();
  const input = getElementByClassName('.ant-select-input');
  const paste = createEvent.paste(input, {
    clipboardData: {
      getData: () => NULL_OPTION.label,
    },
  });
  fireEvent(input, paste);
  await waitFor(() => expect(onChange).toHaveBeenCalledTimes(1));
  expect(onChange).toHaveBeenCalledWith(
    expect.objectContaining({ label: NULL_OPTION.label, value: null }),
    expect.anything(),
  );
});

test('fires onChange when pasting an option into a null-valued single select', async () => {
  const onChange = jest.fn();
  render(<Select {...defaultProps} value={null} onChange={onChange} />);
  await open();
  const input = getElementByClassName('.ant-select-input');
  const paste = createEvent.paste(input, {
    clipboardData: {
      getData: () => OPTIONS[0].label,
    },
  });
  fireEvent(input, paste);
  await waitFor(() => expect(onChange).toHaveBeenCalledTimes(1));
  expect(onChange).toHaveBeenCalledWith(
    expect.objectContaining({ value: OPTIONS[0].value }),
    expect.anything(),
  );
});

test('fires onChange when pasting values in multiple mode with labelInValue false', async () => {
  const onChange = jest.fn();
  render(
    <Select
      {...defaultProps}
      labelInValue={false}
      mode="multiple"
      onChange={onChange}
    />,
  );
  await open();
  const input = getElementByClassName('.ant-select-input');
  const paste = createEvent.paste(input, {
    clipboardData: {
      getData: () => `${OPTIONS[0].label},${OPTIONS[1].label}`,
    },
  });
  fireEvent(input, paste);
  await waitFor(() => expect(onChange).toHaveBeenCalledTimes(1));
  expect(onChange).toHaveBeenCalledWith(
    [OPTIONS[0].value, OPTIONS[1].value],
    expect.anything(),
  );
});

// Reference for the bug this tests: https://github.com/apache/superset/pull/33043#issuecomment-2809419640
test('typing and deleting the last character for a new option displays correctly', async () => {
  jest.useFakeTimers({ advanceTimers: true });
  render(<Select {...defaultProps} allowNewOptions />);

  await open();
  await type('aaa', 0, false);

  jest.runAllTimers();

  await type('{backspace}', 0, false);
  await type('a', 0, false);

  jest.runAllTimers();

  expect(
    screen.queryByText(NO_DATA, { selector: '.ant-empty-description' }),
  ).not.toBeInTheDocument();
  expect(await findSelectOption('aaa')).toBeInTheDocument();

  jest.useRealTimers();
});

const GROUPED_OPTIONS = [
  {
    label: 'Male',
    options: OPTIONS.filter(option => option.gender === 'Male'),
  },
  {
    label: 'Female',
    options: OPTIONS.filter(option => option.gender === 'Female'),
  },
];

test('grouped options search searches within grouped options and shows matching groups', async () => {
  render(<Select {...defaultProps} options={GROUPED_OPTIONS} />);
  await open();

  await type('John');

  expect(await findSelectOption('John')).toBeInTheDocument();
  expect(await findSelectOption('Johnny')).toBeInTheDocument();
  expect(screen.queryByText('Female')).not.toBeInTheDocument();
  expect(screen.queryByText('Olivia')).not.toBeInTheDocument();
  expect(screen.getByText('Male')).toBeInTheDocument();
  expect(screen.queryByText('Female')).not.toBeInTheDocument();
});

test('grouped options search shows multiple groups when search matches both', async () => {
  render(<Select {...defaultProps} options={GROUPED_OPTIONS} />);
  await open();

  await type('er');

  expect(screen.getByText('Male')).toBeInTheDocument();
  expect(screen.getByText('Female')).toBeInTheDocument();
  expect(await findSelectOption('Oliver')).toBeInTheDocument();
  expect(await findSelectOption('Cher')).toBeInTheDocument();
  expect(await findSelectOption('Her')).toBeInTheDocument();
});

test('grouped options search handles case-insensitive search in grouped options', async () => {
  render(<Select {...defaultProps} options={GROUPED_OPTIONS} />);
  await open();

  await type('EMMA');

  expect(await findSelectOption('Emma')).toBeInTheDocument();
  expect(screen.getByText('Female')).toBeInTheDocument();
  expect(screen.queryByText('Male')).not.toBeInTheDocument();
});

test('grouped options search shows no options when search matches nothing in any group', async () => {
  render(<Select {...defaultProps} options={GROUPED_OPTIONS} />);
  await open();

  await type('xyz123');

  expect(screen.queryByText('Male')).not.toBeInTheDocument();
  expect(screen.queryByText('Female')).not.toBeInTheDocument();
  expect(
    screen.getByText(NO_DATA, { selector: '.ant-empty-description' }),
  ).toBeInTheDocument();
});

test('grouped options search works in multiple selection mode with grouped options', async () => {
  render(
    <Select {...defaultProps} options={GROUPED_OPTIONS} mode="multiple" />,
  );
  await open();

  await type('John');

  await userEvent.click(await findSelectOption('John'));

  // Clear search and search for female name
  await clearTypedText();
  await type('Emma');
  await userEvent.click(await findSelectOption('Emma'));

  // Both should be selected
  const values = await findAllSelectValues();
  expect(values).toHaveLength(2);
  expect(values[0]).toHaveTextContent('John');
  expect(values[1]).toHaveTextContent('Emma');
});

test('grouped options search preserves group structure when not searching', async () => {
  render(<Select {...defaultProps} options={GROUPED_OPTIONS} />);
  await open();

  expect(screen.getByText('Male')).toBeInTheDocument();
  expect(screen.getByText('Female')).toBeInTheDocument();
  expect(await findSelectOption('John')).toBeInTheDocument();
  expect(await findSelectOption('Emma')).toBeInTheDocument();
});

test('grouped options search handles empty groups gracefully', async () => {
  const optionsWithEmptyGroup = [
    ...GROUPED_OPTIONS,
    {
      label: 'Empty Group',
      options: [],
    },
  ];

  render(<Select {...defaultProps} options={optionsWithEmptyGroup} />);
  await open();

  await type('John');
  expect(await findSelectOption('John')).toBeInTheDocument();
  expect(screen.queryByText('Empty Group')).not.toBeInTheDocument();
});

test('cancels pending debounce on unmount', async () => {
  const mockOnSearch = jest.fn();
  const { unmount } = render(
    <Select
      {...defaultProps}
      allowNewOptions
      mode="multiple"
      onSearch={mockOnSearch}
    />,
  );

  await type('test');
  await new Promise(resolve => setTimeout(resolve, 300));
  expect(mockOnSearch).toHaveBeenCalledWith('test');
  mockOnSearch.mockClear();
  await type('unmounted');
  unmount();
  await new Promise(resolve => setTimeout(resolve, 400));
  expect(mockOnSearch).not.toHaveBeenCalled();
});

test('renders the option label directly in the option content without a Space wrapper', async () => {
  render(<Select {...defaultProps} />);
  await open();
  const content = getElementByClassName('.ant-select-item-option-content');
  expect(content.querySelector('.ant-space')).toBeNull();
  expect(content.firstChild?.nodeType).toBe(Node.TEXT_NODE);
});

/*
 TODO: Add tests that require scroll interaction. Needs further investigation.
 - Fetches more data when scrolling and more data is available
 - Doesn't fetch more data when no more data is available
 - Requests the correct page and page size
 - Sets the page to zero when a new search is made
 */

test('Select border uses colorTextTertiary for non-text contrast', () => {
  const { container } = render(<Select {...defaultProps} />);
  const root = container.querySelector('.ant-select') as Element;
  expect(getComputedStyle(root).getPropertyValue('--ant-color-border')).toBe(
    supersetTheme.colorTextTertiary,
  );
});

// A single-mode Select must expose its selected label next to its name, so
// that assistive technology reads "Name: Label" whichever way the value is
// supplied (WCAG 4.1.2 Name, Role, Value).
test('announces the selected label when the value is a primitive', () => {
  render(
    <Select
      {...defaultProps}
      labelInValue={false}
      options={OPTIONS}
      value={OPTIONS[0].value}
    />,
  );
  expect(
    screen.getByRole('combobox', {
      name: `${ARIA_LABEL}: ${OPTIONS[0].label}`,
    }),
  ).toBeInTheDocument();
});

test('announces the selected label when the value is a primitive in grouped options', () => {
  render(
    <Select
      {...defaultProps}
      labelInValue={false}
      options={GROUPED_STABLE_OPTIONS}
      value={4}
    />,
  );
  expect(
    screen.getByRole('combobox', { name: `${ARIA_LABEL}: Blueberry` }),
  ).toBeInTheDocument();
});

test('announces the selected label when the value is a labeled value in grouped options', () => {
  render(
    <Select
      {...defaultProps}
      options={GROUPED_STABLE_OPTIONS}
      value={{ value: 4, label: 'Blueberry' }}
    />,
  );
  expect(
    screen.getByRole('combobox', { name: `${ARIA_LABEL}: Blueberry` }),
  ).toBeInTheDocument();
});

test('announces the displayed text when a primitive value is not in the options', () => {
  render(
    <Select {...defaultProps} labelInValue={false} options={[]} value={99} />,
  );
  expect(
    screen.getByRole('combobox', { name: `${ARIA_LABEL}: 99` }),
  ).toBeInTheDocument();
});

test.each([
  [1, 'Numeric'],
  ['1', 'String'],
])(
  'announces the option whose value has the same type as the value %p',
  (value, label) => {
    render(
      <Select
        ariaLabel="Choice"
        labelInValue={false}
        options={[
          { value: 1, label: 'Numeric' },
          { value: '1', label: 'String' },
        ]}
        value={value}
      />,
    );
    expect(
      screen.getByRole('combobox', { name: `Choice: ${label}` }),
    ).toBeInTheDocument();
  },
);

test('announces the label of the matching option for a labeled value without a label', () => {
  render(
    <Select
      {...defaultProps}
      options={[{ value: 2, label: 'Two' }]}
      value={{ value: 2, label: undefined }}
    />,
  );
  expect(
    screen.getByRole('combobox', { name: `${ARIA_LABEL}: Two` }),
  ).toBeInTheDocument();
});

test('announces the value of a labeled value whose label is null', () => {
  render(
    <Select
      {...defaultProps}
      options={[{ value: 3, label: 'Three' }]}
      value={{ value: 3, label: null }}
    />,
  );
  expect(
    screen.getByRole('combobox', { name: `${ARIA_LABEL}: 3` }),
  ).toBeInTheDocument();
});

test('announces the value shown for an option without a label', () => {
  render(
    <Select
      {...defaultProps}
      labelInValue={false}
      options={[{ value: 7 }]}
      value={7}
    />,
  );
  expect(
    screen.getByRole('combobox', { name: `${ARIA_LABEL}: 7` }),
  ).toBeInTheDocument();
});

test('announces the label of an option whose value is null', () => {
  render(
    <Select
      {...defaultProps}
      labelInValue={false}
      options={[NULL_OPTION, ...OPTIONS]}
      value={null as unknown as number}
    />,
  );
  expect(
    screen.getByRole('combobox', {
      name: `${ARIA_LABEL}: ${NULL_OPTION.label}`,
    }),
  ).toBeInTheDocument();
});

test('uses the name alone for a null value without a null option', () => {
  render(
    <Select
      {...defaultProps}
      labelInValue={false}
      options={OPTIONS}
      value={null as unknown as number}
    />,
  );
  expect(
    screen.getByRole('combobox', { name: ARIA_LABEL }),
  ).toBeInTheDocument();
});

test('leaves a select without a name unnamed instead of naming it after its value', () => {
  render(
    <Select labelInValue={false} options={OPTIONS} value={OPTIONS[0].value} />,
  );
  expect(screen.getByRole('combobox')).not.toHaveAttribute('aria-label');
});

test('keeps the form label as the name of a select without a name', () => {
  const idProps = { id: 'form-field' };
  render(
    <>
      <label htmlFor="form-field">Form field</label>
      <Select
        {...idProps}
        labelInValue={false}
        options={OPTIONS}
        value={OPTIONS[0].value}
      />
    </>,
  );
  expect(
    screen.getByRole('combobox', { name: 'Form field' }),
  ).toBeInTheDocument();
});

test('uses the name alone as the accessible name when nothing is selected', () => {
  render(<Select {...defaultProps} labelInValue={false} value={undefined} />);
  expect(
    screen.getByRole('combobox', { name: ARIA_LABEL }),
  ).toBeInTheDocument();
});

test('does not announce the selected label for a non-string option label', () => {
  const options = [{ label: <strong>Bold</strong>, value: 1 }];
  render(
    <Select
      {...defaultProps}
      labelInValue={false}
      options={options as unknown as typeof OPTIONS}
      value={1}
    />,
  );
  expect(
    screen.getByRole('combobox', { name: ARIA_LABEL }),
  ).toBeInTheDocument();
});

test('does not announce selected labels in multiple mode', () => {
  render(
    <Select
      {...defaultProps}
      labelInValue={false}
      mode="multiple"
      options={OPTIONS}
      value={[OPTIONS[0].value, OPTIONS[1].value]}
    />,
  );
  expect(
    screen.getByRole('combobox', { name: ARIA_LABEL }),
  ).toBeInTheDocument();
});

test('keeps announcing the selected label for a consumer-supplied aria-label', () => {
  render(
    <Select
      {...defaultProps}
      ariaLabel={undefined}
      aria-label="Pick a person"
      labelInValue={false}
      options={OPTIONS}
      value={OPTIONS[0].value}
    />,
  );
  expect(
    screen.getByRole('combobox', {
      name: `Pick a person: ${OPTIONS[0].label}`,
    }),
  ).toBeInTheDocument();
});

test('does not double a trailing colon in the accessible name', () => {
  render(
    <Select
      {...defaultProps}
      ariaLabel="Page Size:"
      labelInValue={false}
      options={OPTIONS}
      value={OPTIONS[0].value}
    />,
  );
  expect(
    screen.getByRole('combobox', { name: `Page Size: ${OPTIONS[0].label}` }),
  ).toBeInTheDocument();
});

test('counts the hidden tags in the overflow tag with responsive maxTagCount', () => {
  // jsdom can't measure widths, so rc-overflow never lays the tags out; its
  // hidden measuring rest node is handed every value after the first as omitted.
  render(
    <Select
      {...defaultProps}
      value={[OPTIONS[0], OPTIONS[1], OPTIONS[2], OPTIONS[3], OPTIONS[4]]}
      mode="multiple"
      maxTagCount="responsive"
    />,
  );
  expect(
    getElementByClassName('.ant-select-content-item-rest'),
  ).toHaveTextContent('+ 4 ...');
});
