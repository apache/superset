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
  createEvent,
  fireEvent,
  render,
  userEvent,
  screen,
  waitFor,
  within,
  act,
} from '@superset-ui/core/spec';
import { supersetTheme } from '@apache-superset/core/theme';
import { AsyncSelect } from '.';

const ARIA_LABEL = 'Test';
const NEW_OPTION = 'Kyle';
const NO_DATA = 'No data';
const LOADING = 'Loading...';
const OPTIONS = [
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

const loadOptions = async (search: string, page: number, pageSize: number) => {
  const totalCount = OPTIONS.length;
  const start = page * pageSize;
  const deleteCount =
    start + pageSize < totalCount ? pageSize : totalCount - start;
  const searchValue = search.trim().toLowerCase();
  const optionFilterProps = ['label', 'value', 'gender'];
  const data = OPTIONS.filter(option =>
    optionFilterProps.some(prop => {
      const optionProp = option?.[prop as keyof typeof option]
        ? String(option[prop as keyof typeof option])
            .trim()
            .toLowerCase()
        : '';
      return optionProp.includes(searchValue);
    }),
  ).splice(start, deleteCount);
  return {
    data,
    totalCount: OPTIONS.length,
  };
};

const defaultProps = {
  allowClear: true,
  ariaLabel: ARIA_LABEL,
  labelInValue: true,
  options: loadOptions,
  pageSize: 10,
  showSearch: true,
};

const getElementByClassName = (className: string) =>
  document.querySelector(className)! as HTMLElement;

const getElementsByClassName = (className: string) =>
  document.querySelectorAll(className)! as NodeListOf<HTMLElement>;

const getSelect = () =>
  screen.getByRole('combobox', { name: new RegExp(ARIA_LABEL, 'i') });

const getAllSelectOptions = () =>
  getElementsByClassName('.ant-select-item-option-content');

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
  waitFor(() =>
    getElementsByClassName(
      '.ant-select-selection-item, .ant-select-content-has-value',
    ),
  );

// The search fetch runs behind two real-clock debounces (250 ms + 500 ms), which
// leaves little slack in waitFor's 1000 ms window on a loaded CI runner. Tests
// that type opt into a fake clock, which waitFor advances while it polls.
let user: Pick<typeof userEvent, 'click' | 'clear' | 'type'> = userEvent;
let fakeClock = false;
const useFakeClock = () => {
  jest.useFakeTimers();
  fakeClock = true;
  user = userEvent.setup({ advanceTimers: jest.advanceTimersByTime });
};

afterEach(() => {
  if (fakeClock) {
    act(() => {
      jest.runOnlyPendingTimers();
    });
    jest.useRealTimers();
    fakeClock = false;
    user = userEvent;
  }
});

const clearAll = async () =>
  await user.click(screen.getByLabelText('close-circle'));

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

const type = async (text: string) => {
  const select = getSelect();
  await user.clear(select);
  // userEvent.type() rejects an empty string as a key sequence; clear()
  // above already leaves the input empty, so there's nothing left to type.
  if (text === '') return undefined;
  return await user.type(select, text, { delay: 10 });
};

const open = async () => {
  await user.click(getSelect());
};

// userEvent.type()'s `{Escape}` key sequence isn't reliably picked up by
// rc-select's keydown handler under jsdom; dispatch the key event directly.
const closeDropdown = () =>
  fireEvent.keyDown(getSelect(), {
    key: 'Escape',
    code: 'Escape',
    keyCode: 27,
  });

test('displays a header', async () => {
  const headerText = 'Header';
  render(<AsyncSelect {...defaultProps} header={headerText} />);
  expect(screen.getByText(headerText)).toBeInTheDocument();
});

test('adds a new option if the value is not in the options, when options are empty', async () => {
  const loadOptions = jest.fn(async () => ({ data: [], totalCount: 0 }));
  render(
    <AsyncSelect {...defaultProps} options={loadOptions} value={OPTIONS[0]} />,
  );
  await open();
  expect(await findSelectOption(OPTIONS[0].label)).toBeInTheDocument();
  const options = await findAllSelectOptions();
  expect(options).toHaveLength(1);
  options.forEach((option, i) =>
    expect(option).toHaveTextContent(OPTIONS[i].label),
  );
});

test('adds a new option if the value is not in the options, when options have values', async () => {
  const loadOptions = jest.fn(async () => ({
    data: [OPTIONS[1]],
    totalCount: 1,
  }));
  render(
    <AsyncSelect {...defaultProps} options={loadOptions} value={OPTIONS[0]} />,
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

test('keeps the extra props of a selected value that is not in the options', async () => {
  // A React-element label gives the virtualized list no accessible name, so
  // the option rebuilt from the selected value must keep its aria-label.
  const loadOptions = jest.fn(async () => ({
    data: [OPTIONS[1]],
    totalCount: 100,
  }));
  const value = {
    value: 42,
    label: <span>Amy</span>,
    title: 'Amy',
    'aria-label': 'Amy',
  };
  render(
    <AsyncSelect
      {...defaultProps}
      mode="multiple"
      options={loadOptions}
      value={[value]}
    />,
  );
  await open();
  expect(
    await screen.findByRole('option', { name: 'Amy' }),
  ).toBeInTheDocument();
  expect(screen.queryByRole('option', { name: '42' })).not.toBeInTheDocument();
});

test('keeps the extra props of an option picked from search results after the search clears', async () => {
  useFakeClock();
  // Selecting stores only { label, value }. Once the search clears and the
  // base page (which lacks the pick) is restored, the option rebuilt from the
  // selection must still carry the picked option's aria-label, and its title
  // and filter props so a later search can still match it client-side.
  const amy = {
    value: 42,
    label: <span>Amy</span>,
    title: 'Amy Adams',
    'aria-label': 'Amy',
    email: 'aadams@example.com',
  };
  const loadOptions = jest.fn(async (search: string) =>
    search === 'Amy'
      ? { data: [amy], totalCount: 1 }
      : { data: [OPTIONS[1]], totalCount: 100 },
  );
  render(
    <AsyncSelect
      {...defaultProps}
      mode="multiple"
      options={loadOptions}
      optionFilterProps={['title', 'email']}
    />,
  );
  await open();
  await type('Amy');
  await user.click(await findSelectOption('Amy'));

  await waitFor(() =>
    expect(
      screen.getByRole('option', { name: OPTIONS[1].label }),
    ).toBeInTheDocument(),
  );
  expect(screen.getByRole('option', { name: 'Amy' })).toBeInTheDocument();
  expect(screen.queryByRole('option', { name: '42' })).not.toBeInTheDocument();

  // Neither search returns Amy, so she can only match on the remembered
  // title or email.
  await type('Adams');
  await waitFor(() =>
    expect(loadOptions).toHaveBeenCalledWith('Adams', 0, expect.any(Number)),
  );
  expect(
    await screen.findByRole('option', { name: 'Amy' }),
  ).toBeInTheDocument();
  expect(
    screen.queryByRole('option', { name: OPTIONS[1].label }),
  ).not.toBeInTheDocument();

  await type('aadams@');
  await waitFor(() =>
    expect(loadOptions).toHaveBeenCalledWith('aadams@', 0, expect.any(Number)),
  );
  expect(
    await screen.findByRole('option', { name: 'Amy' }),
  ).toBeInTheDocument();
  expect(
    screen.queryByRole('option', { name: OPTIONS[1].label }),
  ).not.toBeInTheDocument();
});

test('does not add a new option if the value is already in the options', async () => {
  const loadOptions = jest.fn(async () => ({
    data: [OPTIONS[0]],
    totalCount: 1,
  }));
  render(
    <AsyncSelect {...defaultProps} options={loadOptions} value={OPTIONS[0]} />,
  );
  await open();
  expect(await findSelectOption(OPTIONS[0].label)).toBeInTheDocument();
  const options = await findAllSelectOptions();
  expect(options).toHaveLength(1);
});

test('inverts the selection', async () => {
  render(<AsyncSelect {...defaultProps} invertSelection />);
  await open();
  await user.click(await findSelectOption(OPTIONS[0].label));
  expect(await screen.findByLabelText('stop')).toBeInTheDocument();
});

test('sort the options by label if no sort comparator is provided', async () => {
  const loadUnsortedOptions = jest.fn(async () => ({
    data: [...OPTIONS].sort(() => Math.random()),
    totalCount: 2,
  }));
  render(<AsyncSelect {...defaultProps} options={loadUnsortedOptions} />);
  await open();
  const options = await findAllSelectOptions();
  options.forEach((option, key) =>
    expect(option).toHaveTextContent(OPTIONS[key].label),
  );
});

test('sort the options using a custom sort comparator', async () => {
  const sortComparator = (
    option1: (typeof OPTIONS)[0],
    option2: (typeof OPTIONS)[0],
  ) => option1.gender.localeCompare(option2.gender);
  render(<AsyncSelect {...defaultProps} sortComparator={sortComparator} />);
  await open();
  const options = await findAllSelectOptions();
  const optionsPage = OPTIONS.slice(0, defaultProps.pageSize);
  const sortedOptions = optionsPage.sort(sortComparator);
  options.forEach((option, key) => {
    expect(option).toHaveTextContent(sortedOptions[key].label);
  });
});

test('should sort selected to top when in single mode', async () => {
  render(<AsyncSelect {...defaultProps} mode="single" />);
  const originalLabels = OPTIONS.map(option => option.label);
  await open();
  await user.click(await findSelectOption(originalLabels[1]));
  // after selection, keep the original order
  expect(await matchOrder(originalLabels)).toBe(true);

  // order selected to top when reopen
  closeDropdown();
  await open();
  let labels = originalLabels.slice();
  labels = labels.splice(1, 1).concat(labels);
  expect(await matchOrder(labels)).toBe(true);

  // keep clicking other items, the updated order should still based on
  // original order
  await user.click(await findSelectOption(originalLabels[5]));
  await matchOrder(labels);
  closeDropdown();
  await open();
  labels = originalLabels.slice();
  labels = labels.splice(5, 1).concat(labels);
  expect(await matchOrder(labels)).toBe(true);

  // should revert to original order
  await clearAll();
  closeDropdown();
  await open();
  expect(await matchOrder(originalLabels)).toBe(true);
});

test('should sort selected to the top when in multi mode', async () => {
  render(<AsyncSelect {...defaultProps} mode="multiple" />);
  const originalLabels = OPTIONS.map(option => option.label);
  let labels = originalLabels.slice();

  await open();
  await user.click(await findSelectOption(labels[1]));
  expect(await matchOrder(labels)).toBe(true);

  closeDropdown();
  await open();
  labels = labels.splice(1, 1).concat(labels);
  expect(await matchOrder(labels)).toBe(true);

  await open();
  await user.click(await findSelectOption(labels[5]));
  closeDropdown();
  await open();
  labels = [labels.splice(0, 1)[0], labels.splice(4, 1)[0]].concat(labels);
  expect(await matchOrder(labels)).toBe(true);

  // should revert to original order
  await clearAll();
  closeDropdown();
  await open();
  expect(await matchOrder(originalLabels)).toBe(true);
});

test('searches for label or value', async () => {
  useFakeClock();
  const [, , , , , , , , , , , option] = OPTIONS;
  render(<AsyncSelect {...defaultProps} />);
  const search = option.value;
  await type(search.toString());
  expect(await findSelectOption(option.label)).toBeInTheDocument();
  const options = await findAllSelectOptions();
  expect(options.length).toBe(1);
  expect(options[0]).toHaveTextContent(option.label);
});

test('search order exact and startWith match first', async () => {
  useFakeClock();
  render(<AsyncSelect {...defaultProps} />);
  await open();
  await type('Her');
  expect(await findSelectOption('Guilherme')).toBeInTheDocument();
  const options = await findAllSelectOptions();
  expect(options.length).toBe(4);
  expect(options[0]).toHaveTextContent('Her');
  expect(options[1]).toHaveTextContent('Herme');
  expect(options[2]).toHaveTextContent('Cher');
  expect(options[3]).toHaveTextContent('Guilherme');
});

test('ignores case when searching', async () => {
  useFakeClock();
  render(<AsyncSelect {...defaultProps} />);
  await type('george');
  expect(await findSelectOption('George')).toBeInTheDocument();
});

test('same case should be ranked to the top', async () => {
  useFakeClock();
  const loadOptions = jest.fn(async () => ({
    data: [
      { value: 'Cac' },
      { value: 'abac' },
      { value: 'acbc' },
      { value: 'CAc' },
    ],
    totalCount: 4,
  }));
  render(<AsyncSelect {...defaultProps} options={loadOptions} />);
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
  useFakeClock();
  render(<AsyncSelect {...defaultProps} />);
  await type('{shift}');
  expect(screen.queryByText(LOADING)).not.toBeInTheDocument();
});

test('searches for custom fields', async () => {
  useFakeClock();
  render(
    <AsyncSelect {...defaultProps} optionFilterProps={['label', 'gender']} />,
  );
  await open();
  await type('Liam');
  // Liam is on the second page. need to wait to fetch options
  expect(await findSelectOption('Liam')).toBeInTheDocument();
  let options = await findAllSelectOptions();
  expect(options.length).toBe(1);
  expect(options[0]).toHaveTextContent('Liam');
  await type('Female');
  // Olivia is on the second page. need to wait to fetch options
  expect(await findSelectOption('Olivia')).toBeInTheDocument();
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
    await screen.findByText(NO_DATA, { selector: '.ant-empty-description' }),
  ).toBeInTheDocument();
});

test('removes duplicated values', async () => {
  render(<AsyncSelect {...defaultProps} mode="multiple" allowNewOptions />);
  const input = getElementByClassName('.ant-select-input');
  const paste = createEvent.paste(input, {
    clipboardData: {
      getData: () => 'a,b,b,b,c,d,d',
    },
  });
  fireEvent(input, paste);
  await waitFor(async () => {
    const values = await findAllSelectValues();
    expect(values.length).toBe(4);
    expect(values[0]).toHaveTextContent('a');
    expect(values[1]).toHaveTextContent('b');
    expect(values[2]).toHaveTextContent('c');
    expect(values[3]).toHaveTextContent('d');
  });
});

test('trims whitespace from pasted comma-separated values', async () => {
  render(<AsyncSelect {...defaultProps} mode="multiple" allowNewOptions />);
  const input = getElementByClassName('.ant-select-input');
  const paste = createEvent.paste(input, {
    clipboardData: {
      getData: () => 'a, b,  c , d',
    },
  });
  fireEvent(input, paste);
  await waitFor(async () => {
    const values = await findAllSelectValues();
    expect(values.length).toBe(4);
    expect(values[0]).toHaveTextContent('a');
    expect(values[1]).toHaveTextContent('b');
    expect(values[2]).toHaveTextContent('c');
    expect(values[3]).toHaveTextContent('d');
  });
});

test('renders a custom label', async () => {
  const loadOptions = jest.fn(async () => ({
    data: [
      { value: 'John', label: <h1>John</h1> },
      { value: 'Liam', label: <h1>Liam</h1> },
      { value: 'Olivia', label: <h1>Olivia</h1> },
    ],
    totalCount: 3,
  }));
  render(<AsyncSelect {...defaultProps} options={loadOptions} />);
  await open();
  expect(screen.getByRole('heading', { name: 'John' })).toBeInTheDocument();
  expect(screen.getByRole('heading', { name: 'Liam' })).toBeInTheDocument();
  expect(screen.getByRole('heading', { name: 'Olivia' })).toBeInTheDocument();
});

test('searches for a word with a custom label', async () => {
  useFakeClock();
  const loadOptions = jest.fn(async () => ({
    data: [
      { value: 'John', label: <h1>John</h1> },
      { value: 'Liam', label: <h1>Liam</h1> },
      { value: 'Olivia', label: <h1>Olivia</h1> },
    ],
    totalCount: 3,
  }));
  render(<AsyncSelect {...defaultProps} options={loadOptions} />);
  await type('Liam');
  const selectOptions = await findAllSelectOptions();
  expect(selectOptions.length).toBe(1);
  expect(selectOptions[0]).toHaveTextContent('Liam');
});

test('removes a new option if the user does not select it', async () => {
  useFakeClock();
  render(<AsyncSelect {...defaultProps} allowNewOptions />);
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
    <AsyncSelect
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
    <AsyncSelect
      {...defaultProps}
      mode="multiple"
      allowNewOptions
      value={[
        { label: 'Custom Item', value: 'Custom Item', isNewOption: true },
      ]}
      onClear={onClear}
    />,
  );
  await clearAll();
  expect(onClear).toHaveBeenCalled();
  const values = await findAllSelectValues();
  expect(values.length).toBe(0);
});

test('deduplicates pasted values against loaded options when allowNewOptions is enabled', async () => {
  render(<AsyncSelect {...defaultProps} mode="multiple" allowNewOptions />);
  await open();
  const input = getElementByClassName('.ant-select-input');
  const paste = createEvent.paste(input, {
    clipboardData: {
      getData: () => `${OPTIONS[0].label},${OPTIONS[0].label},BrandNewItem`,
    },
  });
  fireEvent(input, paste);
  await waitFor(async () => {
    const values = await findAllSelectValues();
    expect(values.length).toBe(2);
    expect(values[0]).toHaveTextContent(OPTIONS[0].label);
    expect(values[1]).toHaveTextContent('BrandNewItem');
  });
});

test('does not add a new option if allowNewOptions is false', async () => {
  useFakeClock();
  render(<AsyncSelect {...defaultProps} />);
  await open();
  await type(NEW_OPTION);
  expect(
    await screen.findByText(NO_DATA, { selector: '.ant-empty-description' }),
  ).toBeInTheDocument();
});

test('adds the null option when selected in single mode', async () => {
  const loadOptions = jest.fn(async () => ({
    data: [OPTIONS[0], NULL_OPTION],
    totalCount: 2,
  }));
  render(<AsyncSelect {...defaultProps} options={loadOptions} />);
  await open();
  await user.click(await findSelectOption(NULL_OPTION.label));
  const values = await findAllSelectValues();
  expect(values[0]).toHaveTextContent(NULL_OPTION.label);
});

test('adds the null option when selected in multiple mode', async () => {
  const loadOptions = jest.fn(async () => ({
    data: [OPTIONS[0], NULL_OPTION],
    totalCount: 2,
  }));
  render(
    <AsyncSelect {...defaultProps} options={loadOptions} mode="multiple" />,
  );
  await open();
  await user.click(await findSelectOption(OPTIONS[0].label));
  await user.click(await findSelectOption(NULL_OPTION.label));
  const values = await findAllSelectValues();
  expect(values[0]).toHaveTextContent(OPTIONS[0].label);
  expect(values[1]).toHaveTextContent(NULL_OPTION.label);
});

test('renders the select with default props', () => {
  render(<AsyncSelect {...defaultProps} />);
  expect(getSelect()).toBeInTheDocument();
});

test('opens the select without any data', async () => {
  render(
    <AsyncSelect
      {...defaultProps}
      options={async () => ({ data: [], totalCount: 0 })}
    />,
  );
  await open();
  expect(
    await screen.findByText(NO_DATA, { selector: '.ant-empty-description' }),
  ).toBeInTheDocument();
});

test('displays the loading indicator when opening', async () => {
  // userEvent's click is now a real async interaction, which gives the
  // (near-instant) default `loadOptions` mock time to resolve before this
  // test ever gets a chance to observe the loading state. Control the
  // options promise manually so the loading indicator has a window in
  // which it's guaranteed to be visible.
  let resolveOptions: (value: {
    data: typeof OPTIONS;
    totalCount: number;
  }) => void = () => {};
  const pendingOptions = new Promise<{
    data: typeof OPTIONS;
    totalCount: number;
  }>(resolve => {
    resolveOptions = resolve;
  });
  render(<AsyncSelect {...defaultProps} options={() => pendingOptions} />);
  await user.click(getSelect());

  await waitFor(() => {
    expect(screen.getByText(LOADING)).toBeInTheDocument();
  });

  resolveOptions({ data: OPTIONS, totalCount: OPTIONS.length });

  await waitFor(() => {
    expect(screen.queryByText(LOADING)).not.toBeInTheDocument();
  });
});

test('makes a selection in single mode', async () => {
  render(<AsyncSelect {...defaultProps} />);
  const optionText = 'Emma';
  await open();
  await user.click(await findSelectOption(optionText));
  expect(await findSelectValue()).toHaveTextContent(optionText);
});

test('multiple selections in multiple mode', async () => {
  render(<AsyncSelect {...defaultProps} mode="multiple" />);
  await open();
  const [firstOption, secondOption] = OPTIONS;
  await user.click(await findSelectOption(firstOption.label));
  await user.click(await findSelectOption(secondOption.label));
  const values = await findAllSelectValues();
  expect(values[0]).toHaveTextContent(firstOption.label);
  expect(values[1]).toHaveTextContent(secondOption.label);
});

test('changes the selected item in single mode', async () => {
  const onChange = jest.fn();
  render(<AsyncSelect {...defaultProps} onChange={onChange} />);
  await open();
  const [firstOption, secondOption] = OPTIONS;
  await user.click(await findSelectOption(firstOption.label));
  expect(onChange).toHaveBeenCalledWith(
    expect.objectContaining({
      label: firstOption.label,
      value: firstOption.value,
    }),
    expect.objectContaining(firstOption),
  );
  expect(await findSelectValue()).toHaveTextContent(firstOption.label);
  // The virtual list re-aligns to the newly-selected option and briefly sets
  // `pointer-events: none` on itself while doing so; opt out of user-event's
  // pointer events check for this click since it's a testing artifact, not
  // a real interaction blocker.
  await user.click(await findSelectOption(secondOption.label), {
    pointerEventsCheck: 0,
  });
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
  render(<AsyncSelect {...defaultProps} mode="multiple" />);
  await open();
  const [, , option3] = OPTIONS;
  const [, , , , , , , option8] = OPTIONS;
  await user.click(await findSelectOption(option8.label));
  await user.click(await findSelectOption(option3.label));

  let options = await findAllSelectOptions();
  expect(options).toHaveLength(Math.min(defaultProps.pageSize, OPTIONS.length));
  expect(options[0]).toHaveTextContent(OPTIONS[0].label);
  expect(options[1]).toHaveTextContent(OPTIONS[1].label);

  closeDropdown();
  await open();

  // should rank selected options to the top after menu closes
  options = await findAllSelectOptions();
  expect(options).toHaveLength(Math.min(defaultProps.pageSize, OPTIONS.length));
  expect(options[0]).toHaveTextContent(option3.label);
  expect(options[1]).toHaveTextContent(option8.label);

  let values = await findAllSelectValues();
  expect(values).toHaveLength(2);
  // should keep the order by which the options were selected
  expect(values[0]).toHaveTextContent(option8.label);
  expect(values[1]).toHaveTextContent(option3.label);

  await user.click(await findSelectOption(option3.label));
  values = await findAllSelectValues();
  expect(values.length).toBe(1);
  expect(values[0]).toHaveTextContent(option8.label);
});

test('adds a new option if none is available and allowNewOptions is true', async () => {
  useFakeClock();
  render(<AsyncSelect {...defaultProps} allowNewOptions />);
  await open();
  await type(NEW_OPTION);
  expect(await findSelectOption(NEW_OPTION)).toBeInTheDocument();
});

test('does not add a new option if the option already exists', async () => {
  useFakeClock();
  render(<AsyncSelect {...defaultProps} allowNewOptions />);
  const option = OPTIONS[0].label;
  await open();
  await type(option);
  await waitFor(() => {
    const array = within(
      getElementByClassName('.ant-select-dropdown-list'),
    ).getAllByText(option);
    expect(array.length).toBe(1);
  });
});

test('shows "No data" when allowNewOptions is false and a new option is entered', async () => {
  useFakeClock();
  render(<AsyncSelect {...defaultProps} allowNewOptions={false} showSearch />);
  await open();
  await type(NEW_OPTION);
  expect(
    await screen.findByText(NO_DATA, { selector: '.ant-empty-description' }),
  ).toBeInTheDocument();
});

test('does not show "No data" when allowNewOptions is true and a new option is entered', async () => {
  useFakeClock();
  render(<AsyncSelect {...defaultProps} allowNewOptions />);
  await open();
  await type(NEW_OPTION);
  await waitFor(() =>
    expect(
      screen.queryByText(NO_DATA, { selector: '.ant-empty-description' }),
    ).not.toBeInTheDocument(),
  );
});

test('sets a initial value in single mode', async () => {
  render(<AsyncSelect {...defaultProps} value={OPTIONS[0]} />);
  expect(await findSelectValue()).toHaveTextContent(OPTIONS[0].label);
});

test('sets a initial value in multiple mode', async () => {
  render(
    <AsyncSelect
      {...defaultProps}
      mode="multiple"
      value={[OPTIONS[0], OPTIONS[1]]}
    />,
  );
  const values = await findAllSelectValues();
  expect(values[0]).toHaveTextContent(OPTIONS[0].label);
  expect(values[1]).toHaveTextContent(OPTIONS[1].label);
});

test('searches for matches in both loaded and unloaded pages', async () => {
  useFakeClock();
  render(<AsyncSelect {...defaultProps} />);
  await open();
  await type('and');

  let options = await findAllSelectOptions();
  expect(options.length).toBe(1);
  expect(options[0]).toHaveTextContent('Alehandro');

  await screen.findByText('Sandro');
  options = await findAllSelectOptions();
  expect(options.length).toBe(2);
  expect(options[0]).toHaveTextContent('Alehandro');
  expect(options[1]).toHaveTextContent('Sandro');
});

test('searches for an item in a page not loaded', async () => {
  useFakeClock();
  const mock = jest.fn(loadOptions);
  render(<AsyncSelect {...defaultProps} options={mock} />);
  const search = 'Sandro';
  await open();
  await type(search);
  await waitFor(() => expect(mock).toHaveBeenCalledTimes(2));
  const options = await findAllSelectOptions();
  expect(options.length).toBe(1);
  expect(options[0]).toHaveTextContent(search);
});

test('does not fetches data when rendering', async () => {
  const loadOptions = jest.fn(async () => ({ data: [], totalCount: 0 }));
  render(<AsyncSelect {...defaultProps} options={loadOptions} />);
  expect(loadOptions).not.toHaveBeenCalled();
});

test('fetches data when opening', async () => {
  const loadOptions = jest.fn(async () => ({ data: [], totalCount: 0 }));
  render(<AsyncSelect {...defaultProps} options={loadOptions} />);
  await open();
  expect(loadOptions).toHaveBeenCalled();
});

test('fetches data only after a search input is entered if fetchOnlyOnSearch is true', async () => {
  useFakeClock();
  const loadOptions = jest.fn(async () => ({ data: [], totalCount: 0 }));
  render(
    <AsyncSelect {...defaultProps} options={loadOptions} fetchOnlyOnSearch />,
  );
  await open();
  await waitFor(() => expect(loadOptions).not.toHaveBeenCalled());
  await type('search');
  await waitFor(() => expect(loadOptions).toHaveBeenCalled());
});

test('displays an error message when an exception is thrown while fetching', async () => {
  const error = 'Fetch error';
  const loadOptions = async () => {
    throw new Error(error);
  };
  render(<AsyncSelect {...defaultProps} options={loadOptions} />);
  await open();
  expect(screen.getByText(error)).toBeInTheDocument();
});

test('clears a previous fetch error once a later fetch succeeds', async () => {
  useFakeClock();
  const error = 'Fetch error';
  const loadOptions = jest.fn(async (search: string) => {
    if (search === 'fail') {
      throw new Error(error);
    }
    // Report more results than are loaded so every new search hits the server.
    return { data: [{ label: search, value: search }], totalCount: 100 };
  });
  render(<AsyncSelect {...defaultProps} options={loadOptions} />);
  await open();
  await type('fail');
  expect(await screen.findByText(error)).toBeInTheDocument();

  await type('retry');
  expect(await findSelectOption('retry')).toBeInTheDocument();
  expect(screen.queryByText(error)).not.toBeInTheDocument();
});

test('clears a previous fetch error when the next page comes from cache', async () => {
  useFakeClock();
  const error = 'Fetch error';
  const loadOptions = jest.fn(
    async (search: string, page: number, pageSize: number) => {
      if (search === 'fail') {
        throw new Error(error);
      }
      return defaultProps.options(search, page, pageSize);
    },
  );
  render(<AsyncSelect {...defaultProps} options={loadOptions} />);
  await open();
  await findSelectOption(OPTIONS[0].label);

  await type('fail');
  expect(await screen.findByText(error)).toBeInTheDocument();

  // Clearing the input re-requests the first page, which is already cached
  // and therefore never reaches the network.
  await user.clear(getSelect());
  expect(await findSelectOption(OPTIONS[0].label)).toBeInTheDocument();
  expect(screen.queryByText(error)).not.toBeInTheDocument();
});

test('ignores a late failure from a search the user has moved on from', async () => {
  useFakeClock();
  const error = 'Fetch error';
  let rejectSlow: (reason: Error) => void = () => {};
  const loadOptions = jest.fn(async (search: string) => {
    if (search === 'slow') {
      return new Promise<never>((_, reject) => {
        rejectSlow = reject;
      });
    }
    return { data: [{ label: search, value: search }], totalCount: 100 };
  });
  render(<AsyncSelect {...defaultProps} options={loadOptions} />);
  await open();
  await type('slow');
  await waitFor(() => expect(loadOptions).toHaveBeenCalledWith('slow', 0, 10));

  await type('fast');
  expect(await findSelectOption('fast')).toBeInTheDocument();

  rejectSlow(new Error(error));
  await waitFor(() => expect(loadOptions).toHaveBeenCalledTimes(3));
  expect(screen.queryByText(error)).not.toBeInTheDocument();
  expect(await findSelectOption('fast')).toBeInTheDocument();
});

test('still surfaces a base-fetch failure that lands mid-search', async () => {
  useFakeClock();
  const error = 'Fetch error';
  let rejectBase: (reason: Error) => void = () => {};
  const loadOptions = jest.fn(async (search: string) => {
    if (search === '') {
      // Defer the base page so it can fail after the user starts searching.
      return new Promise<never>((_, reject) => {
        rejectBase = reject;
      });
    }
    return { data: [{ label: search, value: search }], totalCount: 100 };
  });
  render(<AsyncSelect {...defaultProps} options={loadOptions} />);
  await open();
  await type('abc');
  expect(await findSelectOption('abc')).toBeInTheDocument();

  // Base fetches keep the accumulator and allValuesLoaded up to date even
  // mid-search, so their failures must surface too.
  rejectBase(new Error(error));
  expect(await screen.findByText(error)).toBeInTheDocument();
});

test('does not fire a new request for the same search input', async () => {
  useFakeClock();
  const loadOptions = jest.fn(async () => ({ data: [], totalCount: 0 }));
  render(
    <AsyncSelect {...defaultProps} options={loadOptions} fetchOnlyOnSearch />,
  );
  await type('search');
  await waitFor(() => expect(loadOptions).toHaveBeenCalledTimes(1));
  await type('search');
  await waitFor(() => expect(loadOptions).toHaveBeenCalledTimes(1));
});

test('does not fire a new request if all values have been fetched', async () => {
  useFakeClock();
  const mock = jest.fn(loadOptions);
  const search = 'George';
  const pageSize = OPTIONS.length;
  render(<AsyncSelect {...defaultProps} options={mock} pageSize={pageSize} />);
  await open();
  expect(mock).toHaveBeenCalledTimes(1);
  await type(search);
  expect(await findSelectOption(search)).toBeInTheDocument();
  expect(mock).toHaveBeenCalledTimes(1);
});

test('fires a new request if all values have not been fetched', async () => {
  useFakeClock();
  const mock = jest.fn(loadOptions);
  const pageSize = OPTIONS.length / 2;
  render(<AsyncSelect {...defaultProps} options={mock} pageSize={pageSize} />);
  await open();
  expect(mock).toHaveBeenCalledTimes(1);
  await type('or');

  // `George` is on the first page so when it appears the API has not been called again
  expect(await findSelectOption('George')).toBeInTheDocument();
  expect(mock).toHaveBeenCalledTimes(1);

  // `Igor` is on the second paged API request
  expect(await findSelectOption('Igor')).toBeInTheDocument();
  expect(mock).toHaveBeenCalledTimes(2);
});

test('does not render a helper text by default', async () => {
  render(<AsyncSelect {...defaultProps} />);
  await open();
  expect(screen.queryByRole('note')).not.toBeInTheDocument();
});

test('renders a helper text when one is provided', async () => {
  const helperText = 'Helper text';
  render(<AsyncSelect {...defaultProps} helperText={helperText} />);
  await open();
  expect(screen.getByRole('note')).toBeInTheDocument();
  expect(screen.queryByText(helperText)).toBeInTheDocument();
});

test('finds an element with a numeric value and does not duplicate the options', async () => {
  useFakeClock();
  const options = jest.fn(async () => ({
    data: [
      { label: 'a', value: 11 },
      { label: 'b', value: 12 },
    ],
    totalCount: 2,
  }));
  render(<AsyncSelect {...defaultProps} options={options} allowNewOptions />);
  await open();
  await type('11');
  expect(await findSelectOption('a')).toBeInTheDocument();
  expect(await querySelectOption('11')).not.toBeInTheDocument();
});

test('Renders only 1 tag and an overflow tag in oneLine mode', () => {
  render(
    <AsyncSelect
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
    <AsyncSelect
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

test('does not fire onChange when searching but no selection', async () => {
  useFakeClock();
  const onChange = jest.fn();
  render(
    <main>
      <AsyncSelect
        {...defaultProps}
        onChange={onChange}
        mode="multiple"
        allowNewOptions
      />
    </main>,
  );
  await open();
  await type('Joh');
  await user.click(await findSelectOption('John'));
  await user.click(screen.getByRole('main'));
  expect(onChange).toHaveBeenCalledTimes(1);
});

test('fires onChange when clearing the selection in single mode', async () => {
  const onChange = jest.fn();
  render(
    <AsyncSelect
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
    <AsyncSelect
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
  render(<AsyncSelect {...defaultProps} onChange={onChange} />);
  await open();
  const input = getElementByClassName('.ant-select-input');
  const paste = createEvent.paste(input, {
    clipboardData: {
      getData: () => OPTIONS[0].label,
    },
  });
  fireEvent(input, paste);
  await waitFor(() => expect(onChange).toHaveBeenCalledTimes(1));
});

test('replaces cached options with search results instead of merging', async () => {
  useFakeClock();
  const page0Data = Array.from({ length: 10 }, (_, i) => ({
    label: `Option ${i}`,
    value: i,
  }));
  const searchData = [{ label: 'Search Match', value: 100 }];
  const loadOptions = jest.fn(async (search: string) => {
    if (search === '') {
      return { data: page0Data, totalCount: 100 };
    }
    return { data: searchData, totalCount: 1 };
  });

  render(<AsyncSelect {...defaultProps} options={loadOptions} />);
  await open();
  await waitFor(() => expect(loadOptions).toHaveBeenCalledTimes(1));

  let options = await findAllSelectOptions();
  expect(options).toHaveLength(10);

  await type('search');
  await waitFor(() => expect(loadOptions).toHaveBeenCalledTimes(2));

  options = await findAllSelectOptions();
  expect(options).toHaveLength(1);
  expect(options[0]).toHaveTextContent('Search Match');
});

test('shows all options when filterOption is false', async () => {
  useFakeClock();
  const page0Data = Array.from({ length: 10 }, (_, i) => ({
    label: `Base ${i}`,
    value: i,
  }));
  const searchData = Array.from({ length: 5 }, (_, i) => ({
    label: `Server ${i}`,
    value: 100 + i,
  }));
  const loadOptions = jest.fn(async (search: string) =>
    search === ''
      ? { data: page0Data, totalCount: 100 }
      : { data: searchData, totalCount: 5 },
  );

  render(
    <AsyncSelect
      {...defaultProps}
      options={loadOptions}
      filterOption={false}
    />,
  );
  await open();
  await waitFor(() => expect(loadOptions).toHaveBeenCalledTimes(1));

  await type('zzz_no_match');
  await waitFor(() => expect(loadOptions).toHaveBeenCalledTimes(2));

  const options = await findAllSelectOptions();
  expect(options).toHaveLength(5);
  expect(options[0]).toHaveTextContent('Server 0');
});

test('renders a server-matched option whose label diverges from the search term when filterOption is false (regression for #42041)', async () => {
  useFakeClock();
  // Mirrors the real permissions-search bug: the remote fetch legitimately
  // matches the raw, underscore-containing value (e.g. a schema name like
  // "stg_silver"), but the returned option's displayed label has had
  // underscores replaced with spaces (see formatPermissionLabel in
  // features/roles/utils.ts). filterOption defaults to true, which
  // re-filters already-matched options against that same relabeled text
  // client-side, so the underscore search term never matches and the
  // legitimately fetched option gets hidden -- this is why
  // PermissionsField (features/roles/RoleFormItems.tsx) sets
  // filterOption={false}: the loader is already the authoritative filter,
  // and its match doesn't depend on the label used to render the option.
  const searchData = [{ label: 'stg silver', value: 100 }];
  const loadOptions = jest.fn(async (search: string) =>
    // totalCount must exceed the empty initial page here, otherwise
    // AsyncSelect marks allValuesLoaded and short-circuits every later
    // fetch, including the search request this test depends on.
    search === ''
      ? { data: [], totalCount: 1 }
      : { data: searchData, totalCount: 1 },
  );

  render(
    <AsyncSelect
      {...defaultProps}
      options={loadOptions}
      filterOption={false}
    />,
  );
  await open();

  await type('stg_silver');
  await waitFor(() =>
    expect(loadOptions).toHaveBeenCalledWith(
      'stg_silver',
      expect.anything(),
      expect.anything(),
    ),
  );

  // The backend legitimately matched and returned this option (asserted
  // above); it should render in the dropdown despite the search term using
  // underscores while the label uses spaces.
  expect(await findSelectOption('stg silver')).toBeInTheDocument();
});

test('preserves new option entry across search fetch when allowNewOptions is on', async () => {
  useFakeClock();
  const page0Data = Array.from({ length: 10 }, (_, i) => ({
    label: `Option ${i}`,
    value: i,
  }));
  const loadOptions = jest.fn(async (search: string) => {
    if (search === '') {
      return { data: page0Data, totalCount: 100 };
    }
    return { data: [], totalCount: 0 };
  });

  render(
    <AsyncSelect {...defaultProps} options={loadOptions} allowNewOptions />,
  );
  await open();
  await waitFor(() => expect(loadOptions).toHaveBeenCalledTimes(1));

  await type('newval');
  await waitFor(() => expect(loadOptions).toHaveBeenCalledTimes(2));

  const options = await findAllSelectOptions();
  expect(options).toHaveLength(1);
  expect(options[0]).toHaveTextContent('newval');
  // Stale page-0 options must not bleed through.
  expect(screen.queryByText('Option 0')).not.toBeInTheDocument();
});

test('does not preserve a new option when a case-insensitive match is returned', async () => {
  const loadOptions = jest.fn(async (search: string) => {
    if (search === '') {
      return { data: [], totalCount: 1 };
    }
    return {
      data: [{ label: 'Test Dashboard', value: 1 }],
      totalCount: 1,
    };
  });

  render(
    <AsyncSelect
      {...defaultProps}
      options={loadOptions}
      allowNewOptions
      caseSensitiveNewOptionMatching={false}
    />,
  );
  await open();
  await type('test dashboard');
  await waitFor(() => expect(loadOptions).toHaveBeenCalledTimes(2));

  expect(await findSelectOption('Test Dashboard')).toBeInTheDocument();
  expect(await findAllSelectOptions()).toHaveLength(1);
});

test('drops new option entry when fetched search options contain a matching label (regression for #44873)', async () => {
  useFakeClock();
  const page0Data = Array.from({ length: 10 }, (_, i) => ({
    label: `Option ${i}`,
    value: i,
  }));
  const searchData = [{ label: 'Matching Option', value: 42 }];
  const loadOptions = jest.fn(async (search: string) => {
    if (search === '') {
      return { data: page0Data, totalCount: 100 };
    }
    return { data: searchData, totalCount: 1 };
  });

  render(
    <AsyncSelect {...defaultProps} options={loadOptions} allowNewOptions />,
  );
  await open();
  await waitFor(() => expect(loadOptions).toHaveBeenCalledTimes(1));

  await type('Matching Option');
  await waitFor(() => expect(loadOptions).toHaveBeenCalledTimes(2));

  const options = await findAllSelectOptions();
  // Drops optimistic new option entry when server returns a match for the label
  expect(options).toHaveLength(1);
  expect(options[0]).toHaveTextContent('Matching Option');
  expect(screen.queryByText('Option 0')).not.toBeInTheDocument();
});

test('drops optimistic new option when paginated mergeData contains matching label', async () => {
  useFakeClock();
  const initialData = [{ label: 'Existing 1', value: 1 }];
  const nextPageData = [{ label: 'Created Later', value: 99 }];
  const loadOptions = jest.fn(async (_search: string, page: number) => {
    if (page === 0) {
      return { data: initialData, totalCount: 20 };
    }
    return { data: nextPageData, totalCount: 20 };
  });

  render(
    <AsyncSelect {...defaultProps} options={loadOptions} allowNewOptions />,
  );
  await open();
  await waitFor(() => expect(loadOptions).toHaveBeenCalledTimes(1));

  // Type a term that will match next page's label
  await type('Created Later');
  await waitFor(() => expect(loadOptions).toHaveBeenCalledTimes(2));

  // Optimistic option is present with "new" badge before pagination
  const optionsBefore = await findAllSelectOptions();
  expect(
    Array.from(optionsBefore).some(opt =>
      opt.textContent?.includes('Created Later'),
    ),
  ).toBe(true);
  expect(screen.getByTestId('new-option-badge')).toBeInTheDocument();

  // Wait for loading to finish so handlePagination's `!isLoading` gate is open
  await waitFor(() =>
    expect(document.querySelector('.ant-select-suffix .ant-spin')).toBeNull(),
  );

  // Trigger pagination by dispatching a scroll event on the virtual-list container
  const holder = document.querySelector(
    '.ant-select-dropdown-list-holder',
  ) as HTMLElement | null;
  if (!holder) throw new Error('virtual-list holder not rendered');
  Object.defineProperty(holder, 'scrollHeight', {
    configurable: true,
    get: () => 1000,
  });
  Object.defineProperty(holder, 'offsetHeight', {
    configurable: true,
    get: () => 200,
  });
  Object.defineProperty(holder, 'clientHeight', {
    configurable: true,
    get: () => 200,
  });
  Object.defineProperty(holder, 'scrollTop', {
    configurable: true,
    get: () => 900,
    set: () => {},
  });
  fireEvent.scroll(holder);

  await waitFor(() =>
    expect(loadOptions).toHaveBeenCalledWith(
      'Created Later',
      1,
      expect.anything(),
    ),
  );

  // After next page loads and mergeData fires, duplicate optimistic
  // option is dropped and server option (without "new" badge) remains.
  await waitFor(async () => {
    const matchingOptions = screen.getAllByText('Created Later');
    expect(matchingOptions).toHaveLength(1);
    expect(screen.queryByTestId('new-option-badge')).not.toBeInTheDocument();
  });
});

test('restores base options when search is cleared', async () => {
  useFakeClock();
  const page0Data = Array.from({ length: 10 }, (_, i) => ({
    label: `Option ${i}`,
    value: i,
  }));
  const searchData = [{ label: 'Search Match', value: 100 }];
  const loadOptions = jest.fn(async (search: string) => {
    if (search === '') {
      return { data: page0Data, totalCount: 100 };
    }
    return { data: searchData, totalCount: 1 };
  });

  render(<AsyncSelect {...defaultProps} options={loadOptions} />);
  await open();
  await waitFor(() => expect(loadOptions).toHaveBeenCalledTimes(1));

  await type('search');
  await waitFor(() => expect(loadOptions).toHaveBeenCalledTimes(2));
  let options = await findAllSelectOptions();
  expect(options).toHaveLength(1);
  expect(options[0]).toHaveTextContent('Search Match');

  // type() clears the input before typing, so passing '' clears the search.
  await type('');
  await waitFor(async () => {
    options = await findAllSelectOptions();
    expect(options).toHaveLength(10);
  });
  expect(options[0]).toHaveTextContent('Option 0');
  expect(screen.queryByText('Search Match')).not.toBeInTheDocument();
});

test('replaces results when switching between two searches', async () => {
  useFakeClock();
  const page0Data = Array.from({ length: 10 }, (_, i) => ({
    label: `Option ${i}`,
    value: i,
  }));
  const loadOptions = jest.fn(async (search: string) => {
    if (search === '') {
      return { data: page0Data, totalCount: 100 };
    }
    return {
      data: [{ label: `Match-${search}`, value: `v-${search}` }],
      totalCount: 1,
    };
  });

  render(<AsyncSelect {...defaultProps} options={loadOptions} />);
  await open();
  await waitFor(() => expect(loadOptions).toHaveBeenCalledTimes(1));

  await type('alpha');
  await waitFor(async () => {
    const options = await findAllSelectOptions();
    expect(options).toHaveLength(1);
    expect(options[0]).toHaveTextContent('Match-alpha');
  });

  await type('beta');
  await waitFor(async () => {
    const options = await findAllSelectOptions();
    expect(options).toHaveLength(1);
    expect(options[0]).toHaveTextContent('Match-beta');
  });
  expect(screen.queryByText('Match-alpha')).not.toBeInTheDocument();
});

test('refetches a dropped search response when the same search is repeated', async () => {
  useFakeClock();
  type OptionRow = { label: string; value: string | number };
  type PageResponse = { data: OptionRow[]; totalCount: number };
  // Resolves the in-flight loadOptions promise of the calling test.
  let resolveAlpha: ((value: PageResponse) => void) | null = null;
  const page0Data: OptionRow[] = Array.from({ length: 10 }, (_, i) => ({
    label: `Option ${i}`,
    value: i,
  }));
  const alphaData: OptionRow[] = [{ label: 'Match-alpha', value: 'va' }];
  const betaData: OptionRow[] = [{ label: 'Match-beta', value: 'vb' }];

  const loadOptions = jest.fn((search: string) => {
    if (search === '') {
      return Promise.resolve<PageResponse>({
        data: page0Data,
        totalCount: 100,
      });
    }
    if (search === 'alpha') {
      // First call: hold the promise so it resolves only after beta returns.
      // Second call (after beta): resolve immediately so the cache MUST allow
      // a refetch.
      if (!resolveAlpha) {
        return new Promise<PageResponse>(resolve => {
          resolveAlpha = resolve;
        });
      }
      return Promise.resolve<PageResponse>({ data: alphaData, totalCount: 1 });
    }
    return Promise.resolve<PageResponse>({ data: betaData, totalCount: 1 });
  });

  render(<AsyncSelect {...defaultProps} options={loadOptions} />);
  await open();
  await waitFor(() => expect(loadOptions).toHaveBeenCalledWith('', 0, 10));

  await type('alpha');
  await waitFor(() => expect(loadOptions).toHaveBeenCalledWith('alpha', 0, 10));
  // alpha's promise is held; switch to beta which resolves first.
  await type('beta');
  await waitFor(async () => {
    const options = await findAllSelectOptions();
    expect(options).toHaveLength(1);
    expect(options[0]).toHaveTextContent('Match-beta');
  });

  // Release the stale alpha response. It must be dropped — its key must not
  // be cached, or returning to "alpha" later would short-circuit the fetch.
  resolveAlpha!({ data: alphaData, totalCount: 1 });
  await waitFor(async () => {
    // Beta is still showing because alpha's response was dropped.
    const options = await findAllSelectOptions();
    expect(options[0]).toHaveTextContent('Match-beta');
  });

  // Returning to "alpha" must re-trigger the fetch (cache wasn't poisoned).
  const callsBeforeAlphaReturn = loadOptions.mock.calls.filter(
    args => args[0] === 'alpha',
  ).length;
  await type('alpha');
  await waitFor(() => {
    const callsAfter = loadOptions.mock.calls.filter(
      args => args[0] === 'alpha',
    ).length;
    expect(callsAfter).toBeGreaterThan(callsBeforeAlphaReturn);
  });
  await waitFor(async () => {
    const options = await findAllSelectOptions();
    expect(options[0]).toHaveTextContent('Match-alpha');
  });
});

test('keeps loading indicator while a newer request is in flight after a stale response is dropped', async () => {
  useFakeClock();
  // Regression for the P2 race: the `.finally` block that clears isLoading
  // must not fire when a stale (dropped) response resolves while a newer
  // request is still in flight. Otherwise the spinner disappears mid-search
  // and the undebounced scroll-pagination handler can fire against stale
  // totalCount before page 0 of the active search lands.
  type OptionRow = { label: string; value: string | number };
  type PageResponse = { data: OptionRow[]; totalCount: number };
  // Initialized to no-op so the finally block can always call them, even if
  // an assertion in the try throws before the corresponding mock ran.
  let resolveAlpha: (value: PageResponse) => void = () => {};
  let resolveBeta: (value: PageResponse) => void = () => {};
  const page0Data: OptionRow[] = Array.from({ length: 10 }, (_, i) => ({
    label: `Option ${i}`,
    value: i,
  }));
  const alphaData: OptionRow[] = [{ label: 'Match-alpha', value: 'va' }];
  const betaData: OptionRow[] = [{ label: 'Match-beta', value: 'vb' }];

  const loadOptions = jest.fn((search: string) => {
    if (search === '') {
      return Promise.resolve<PageResponse>({
        data: page0Data,
        totalCount: 100,
      });
    }
    if (search === 'alpha') {
      return new Promise<PageResponse>(resolve => {
        resolveAlpha = resolve;
      });
    }
    return new Promise<PageResponse>(resolve => {
      resolveBeta = resolve;
    });
  });

  const isSpinnerVisible = (): boolean =>
    Boolean(document.querySelector('.ant-select-suffix .ant-spin'));

  try {
    render(<AsyncSelect {...defaultProps} options={loadOptions} />);
    await open();
    await waitFor(() => expect(loadOptions).toHaveBeenCalledWith('', 0, 10));

    // Type 'alpha' — alpha fetch is held, loading should be true.
    await type('alpha');
    await waitFor(() =>
      expect(loadOptions).toHaveBeenCalledWith('alpha', 0, 10),
    );
    await waitFor(() => expect(isSpinnerVisible()).toBe(true));

    // Type 'beta' — beta fetch is also held; both are in flight.
    await type('beta');
    await waitFor(() =>
      expect(loadOptions).toHaveBeenCalledWith('beta', 0, 10),
    );
    expect(isSpinnerVisible()).toBe(true);

    // Release the stale alpha response. It is dropped at the early-return
    // (search !== inputValueRef.current), but the in-flight counter is still
    // non-zero because beta is pending — spinner must stay visible.
    resolveAlpha({ data: alphaData, totalCount: 1 });
    // Yield a microtask so alpha's .then/.finally runs, then re-assert.
    await Promise.resolve();
    expect(isSpinnerVisible()).toBe(true);

    // Release beta. Now the in-flight counter drops to 0 and the spinner
    // clears.
    resolveBeta({ data: betaData, totalCount: 1 });
    await waitFor(() => expect(isSpinnerVisible()).toBe(false));
    const options = await findAllSelectOptions();
    expect(options).toHaveLength(1);
    expect(options[0]).toHaveTextContent('Match-beta');
  } finally {
    // Defensive: never leave a held promise that could hang a parallel worker
    // if an assertion above threw. Promise resolve is idempotent.
    resolveAlpha({ data: alphaData, totalCount: 1 });
    resolveBeta({ data: betaData, totalCount: 1 });
  }
});

test('re-shows search results when the same search term is repeated after a clear', async () => {
  useFakeClock();
  // Regression: a prior fix cached search responses' totalCount in
  // fetchedQueries. After restore-on-clear had replaced selectOptions with
  // the base list, re-typing a previously-resolved term would hit the cache
  // short-circuit and leave selectOptions stale (empty / base-only).
  const page0Data = Array.from({ length: 10 }, (_, i) => ({
    label: `Option ${i}`,
    value: i,
  }));
  const alphaData = [{ label: 'Match-alpha', value: 'va' }];
  const loadOptions = jest.fn(async (search: string) => {
    if (search === '') {
      // totalCount > data.length so allValuesLoaded stays false and the
      // search path is not bypassed by the "all loaded" short-circuit.
      return { data: page0Data, totalCount: 100 };
    }
    return { data: alphaData, totalCount: 1 };
  });

  render(<AsyncSelect {...defaultProps} options={loadOptions} />);
  await open();
  await waitFor(() => expect(loadOptions).toHaveBeenCalledWith('', 0, 10));

  await type('alpha');
  await waitFor(async () => {
    const options = await findAllSelectOptions();
    expect(options).toHaveLength(1);
    expect(options[0]).toHaveTextContent('Match-alpha');
  });

  await type('');
  await waitFor(() =>
    expect(screen.queryByText('Match-alpha')).not.toBeInTheDocument(),
  );

  const callsBefore = loadOptions.mock.calls.filter(
    args => args[0] === 'alpha',
  ).length;
  await type('alpha');
  await waitFor(() => {
    const callsAfter = loadOptions.mock.calls.filter(
      args => args[0] === 'alpha',
    ).length;
    expect(callsAfter).toBeGreaterThan(callsBefore);
  });
  await waitFor(async () => {
    const options = await findAllSelectOptions();
    expect(options).toHaveLength(1);
    expect(options[0]).toHaveTextContent('Match-alpha');
  });
});

test('appends page>1 results during an active search and discards them when search changes', async () => {
  useFakeClock();
  // Covers the production branch `else { mergeData(data) }` in fetchPage that
  // fires when search is non-empty AND page > 0 — i.e. user scrolled within
  // a multi-page search result. Switching to a new search must replace, not
  // retain, the prior search's accumulated pages.
  type OptionRow = { label: string; value: string | number };
  const pageSize = 5;
  const aliceData: OptionRow[] = Array.from({ length: 5 }, (_, i) => ({
    label: `Alice-${i}`,
    value: `a${i}`,
  }));
  const alicePage1: OptionRow[] = Array.from({ length: 3 }, (_, i) => ({
    label: `Alice-${i + 5}`,
    value: `a${i + 5}`,
  }));
  const bobData: OptionRow[] = [{ label: 'Bob-0', value: 'b0' }];

  const loadOptions = jest.fn(
    async (
      search: string,
      page: number,
    ): Promise<{
      data: OptionRow[];
      totalCount: number;
    }> => {
      if (search === '') {
        return { data: [], totalCount: 100 };
      }
      if (search === 'alice') {
        if (page === 0) return { data: aliceData, totalCount: 8 };
        return { data: alicePage1, totalCount: 8 };
      }
      return { data: bobData, totalCount: 1 };
    },
  );

  render(
    <AsyncSelect {...defaultProps} pageSize={pageSize} options={loadOptions} />,
  );
  await open();

  await type('alice');
  await waitFor(() =>
    expect(loadOptions).toHaveBeenCalledWith('alice', 0, pageSize),
  );
  await waitFor(async () => {
    const options = await findAllSelectOptions();
    expect(options).toHaveLength(5);
  });
  // Wait for loading to finish so handlePagination's `!isLoading` gate is
  // open before we fire scroll.
  await waitFor(() =>
    expect(document.querySelector('.ant-select-suffix .ant-spin')).toBeNull(),
  );

  // Trigger pagination by dispatching a scroll event on the virtual-list
  // scroll container. jsdom returns 0 for layout properties by default, so
  // override the relevant ones before firing scroll. rc-virtual-list reads
  // scrollTop via e.currentTarget in its onFallbackScroll handler, which
  // then forwards to onPopupScroll (handlePagination here).
  const holder = document.querySelector(
    '.ant-select-dropdown-list-holder',
  ) as HTMLElement | null;
  if (!holder) throw new Error('virtual-list holder not rendered');
  Object.defineProperty(holder, 'scrollHeight', {
    configurable: true,
    get: () => 1000,
  });
  Object.defineProperty(holder, 'offsetHeight', {
    configurable: true,
    get: () => 200,
  });
  Object.defineProperty(holder, 'clientHeight', {
    configurable: true,
    get: () => 200,
  });
  Object.defineProperty(holder, 'scrollTop', {
    configurable: true,
    get: () => 900,
    set: () => {},
  });
  fireEvent.scroll(holder);

  await waitFor(() =>
    expect(loadOptions).toHaveBeenCalledWith('alice', 1, pageSize),
  );
  await waitFor(async () => {
    const options = await findAllSelectOptions();
    // Page 0 (5) + page 1 (3) merged
    expect(options).toHaveLength(8);
  });

  // Switching to a new search must replace the accumulated pages, not retain
  // them.
  await type('bob');
  await waitFor(() =>
    expect(loadOptions).toHaveBeenCalledWith('bob', 0, pageSize),
  );
  await waitFor(async () => {
    const options = await findAllSelectOptions();
    expect(options).toHaveLength(1);
    expect(options[0]).toHaveTextContent('Bob-0');
  });
  expect(screen.queryByText('Alice-0')).not.toBeInTheDocument();
  expect(screen.queryByText('Alice-7')).not.toBeInTheDocument();
});

test('does not duplicate options when using numeric values', async () => {
  useFakeClock();
  render(
    <AsyncSelect
      {...defaultProps}
      mode="multiple"
      options={async () => ({
        data: [
          { label: '1', value: 1 },
          { label: '2', value: 2 },
        ],
        totalCount: 2,
      })}
    />,
  );
  await type('1');
  await waitFor(() => expect(getAllSelectOptions().length).toBe(1));
});

test('pasting an existing option does not duplicate it', async () => {
  const options = jest.fn(async () => ({
    data: [OPTIONS[0]],
    totalCount: 1,
  }));
  render(<AsyncSelect {...defaultProps} options={options} />);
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
  const options = jest.fn(async () => ({
    data: [
      { label: 'John', value: 1 },
      { label: 'Liam', value: 2 },
      { label: 'Olivia', value: 3 },
    ],
    totalCount: 3,
  }));
  render(
    <AsyncSelect
      {...defaultProps}
      options={options}
      mode="multiple"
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
  await waitFor(async () =>
    // Only Peter should be added
    expect(await findAllSelectOptions()).toHaveLength(4),
  );
});

test('pasting an non-existent option should not add it if allowNewOptions is false', async () => {
  render(
    <AsyncSelect
      {...defaultProps}
      allowNewOptions={false}
      options={async () => ({ data: [], totalCount: 0 })}
    />,
  );
  await open();
  const input = getElementByClassName('.ant-select-input');
  const paste = createEvent.paste(input, {
    clipboardData: {
      getData: () => 'John',
    },
  });
  await waitFor(() => fireEvent(input, paste));
  expect(await findAllSelectOptions()).toHaveLength(0);
});

test('onChange is called with the value property when pasting an option that was not loaded yet', async () => {
  const onChange = jest.fn();
  render(<AsyncSelect {...defaultProps} onChange={onChange} />);
  await open();
  const input = getElementByClassName('.ant-select-input');
  const lastOption = OPTIONS[OPTIONS.length - 1];
  const paste = createEvent.paste(input, {
    clipboardData: {
      getData: () => lastOption.label,
    },
  });
  fireEvent(input, paste);
  await waitFor(() =>
    expect(onChange).toHaveBeenCalledWith(
      expect.objectContaining({ value: lastOption.value }),
      expect.anything(),
    ),
  );
});

test('pasting matches the title of options with a React label', async () => {
  const onChange = jest.fn();
  const options = jest.fn(async () => ({
    data: [
      { label: <span>Jane Smith</span>, title: 'Jane Smith', value: 1 },
      { label: <span>Bob Jones</span>, title: 'Bob Jones', value: 2 },
    ],
    totalCount: 2,
  }));
  render(
    <AsyncSelect
      {...defaultProps}
      options={options}
      mode="multiple"
      onChange={onChange}
    />,
  );
  await open();
  const input = getElementByClassName('.ant-select-input');
  const paste = createEvent.paste(input, {
    clipboardData: {
      getData: () => 'Jane Smith,Bob Jones',
    },
  });
  fireEvent(input, paste);
  await waitFor(() =>
    expect(onChange).toHaveBeenCalledWith(
      [
        expect.objectContaining({ value: 1 }),
        expect.objectContaining({ value: 2 }),
      ],
      expect.anything(),
    ),
  );
});

test('pasting matches the title of a React-label option that was not loaded yet', async () => {
  const onChange = jest.fn();
  const jane = {
    label: <span>Jane Smith</span>,
    title: 'Jane Smith',
    value: 1,
  };
  const bob = { label: <span>Bob Jones</span>, title: 'Bob Jones', value: 2 };
  const options = jest.fn(async (search: string) => ({
    data: search === 'Bob Jones' ? [bob] : [jane],
    totalCount: 2,
  }));
  render(
    <AsyncSelect {...defaultProps} options={options} onChange={onChange} />,
  );
  await open();
  const input = getElementByClassName('.ant-select-input');
  const paste = createEvent.paste(input, {
    clipboardData: {
      getData: () => 'Bob Jones',
    },
  });
  fireEvent(input, paste);
  await waitFor(() =>
    expect(onChange).toHaveBeenCalledWith(
      expect.objectContaining({ value: 2 }),
      expect.anything(),
    ),
  );
  expect(options).toHaveBeenCalledWith('Bob Jones', 0, expect.any(Number));
});

test('keeps the extra props of a pasted option that is not on the loaded page', async () => {
  // A paste resolved by its own fetch never lands in the options, so the
  // option rebuilt from the selection must still carry its aria-label.
  const amy = {
    value: 42,
    label: <span>Amy</span>,
    title: 'Amy',
    'aria-label': 'Amy',
  };
  const loadOptions = jest.fn(async (search: string) =>
    search === ''
      ? { data: [OPTIONS[1]], totalCount: 100 }
      : { data: [amy], totalCount: 1 },
  );
  render(
    <AsyncSelect {...defaultProps} mode="multiple" options={loadOptions} />,
  );
  await open();
  await findSelectOption(OPTIONS[1].label);
  const input = getElementByClassName('.ant-select-input');
  const paste = createEvent.paste(input, {
    clipboardData: {
      getData: () => 'Amy',
    },
  });
  fireEvent(input, paste);

  expect(
    await screen.findByRole('option', { name: 'Amy' }),
  ).toBeInTheDocument();
  expect(screen.queryByRole('option', { name: '42' })).not.toBeInTheDocument();
});

test('typing the title of a React-label option and a comma selects it', async () => {
  useFakeClock();
  const onChange = jest.fn();
  const options = jest.fn(async () => ({
    data: [
      { label: <span>Jane Smith</span>, title: 'Jane Smith', value: 1 },
      { label: <span>Bob Jones</span>, title: 'Bob Jones', value: 2 },
    ],
    totalCount: 2,
  }));
  render(
    <AsyncSelect
      {...defaultProps}
      options={options}
      mode="multiple"
      onChange={onChange}
    />,
  );
  await open();
  await findSelectOption('Bob Jones');
  await type('Jane Smith,');
  await waitFor(() =>
    expect(onChange).toHaveBeenCalledWith(
      [expect.objectContaining({ value: 1 })],
      expect.anything(),
    ),
  );
});

test('does not fire onChange if the same value is selected in single mode', async () => {
  const onChange = jest.fn();
  render(<AsyncSelect {...defaultProps} onChange={onChange} />);
  const optionText = 'Emma';
  await open();
  expect(onChange).toHaveBeenCalledTimes(0);
  await user.click(await findSelectOption(optionText));
  expect(onChange).toHaveBeenCalledTimes(1);
  // The virtual list re-aligns to the selected option and briefly sets
  // `pointer-events: none` on itself while doing so; opt out of user-event's
  // pointer events check for this click since it's a testing artifact, not
  // a real interaction blocker.
  await user.click(await findSelectOption(optionText), {
    pointerEventsCheck: 0,
  });
  expect(onChange).toHaveBeenCalledTimes(1);
});

test('does not fire onChange when pasting unmatched text in single mode', async () => {
  const onChange = jest.fn();
  const loadOptionsSpy = jest.fn(loadOptions);
  render(
    <AsyncSelect
      {...defaultProps}
      options={loadOptionsSpy}
      onChange={onChange}
    />,
  );
  await open();
  const input = getElementByClassName('.ant-select-input');
  const paste = createEvent.paste(input, {
    clipboardData: {
      getData: () => 'NonExistentOption',
    },
  });
  fireEvent(input, paste);
  await waitFor(() =>
    expect(loadOptionsSpy).toHaveBeenCalledWith(
      'NonExistentOption',
      0,
      expect.any(Number),
    ),
  );
  await act(async () => {
    await Promise.resolve();
  });
  expect(onChange).not.toHaveBeenCalled();
  expect(getElementByClassName('.ant-select-content-has-value')).toBeNull();
});

test('does not fire onChange when pasting unmatched text with an existing selection in single mode', async () => {
  const onChange = jest.fn();
  const loadOptionsSpy = jest.fn(loadOptions);
  render(
    <AsyncSelect
      {...defaultProps}
      options={loadOptionsSpy}
      value={OPTIONS[0]}
      onChange={onChange}
    />,
  );
  await open();
  const input = getElementByClassName('.ant-select-input');
  const paste = createEvent.paste(input, {
    clipboardData: {
      getData: () => 'NonExistentOption',
    },
  });
  fireEvent(input, paste);
  await waitFor(() =>
    expect(loadOptionsSpy).toHaveBeenCalledWith(
      'NonExistentOption',
      0,
      expect.any(Number),
    ),
  );
  await act(async () => {
    await Promise.resolve();
  });
  expect(onChange).not.toHaveBeenCalled();
});

test('does not fire onChange when pasting the already-selected value in single mode', async () => {
  const onChange = jest.fn();
  render(
    <AsyncSelect {...defaultProps} value={OPTIONS[0]} onChange={onChange} />,
  );
  await open();
  const input = getElementByClassName('.ant-select-input');
  const paste = createEvent.paste(input, {
    clipboardData: {
      getData: () => OPTIONS[0].label,
    },
  });
  fireEvent(input, paste);
  await act(async () => {
    await Promise.resolve();
  });
  expect(onChange).not.toHaveBeenCalled();
});

test('does not fire onChange when pasting unmatched text in multiple mode', async () => {
  const onChange = jest.fn();
  const loadOptionsSpy = jest.fn(loadOptions);
  render(
    <AsyncSelect
      {...defaultProps}
      mode="multiple"
      options={loadOptionsSpy}
      onChange={onChange}
    />,
  );
  await open();
  const input = getElementByClassName('.ant-select-input');
  const paste = createEvent.paste(input, {
    clipboardData: {
      getData: () => 'NonExistentA,NonExistentB',
    },
  });
  fireEvent(input, paste);
  await waitFor(() =>
    expect(loadOptionsSpy).toHaveBeenCalledWith(
      'NonExistentA',
      0,
      expect.any(Number),
    ),
  );
  await act(async () => {
    await Promise.resolve();
  });
  expect(onChange).not.toHaveBeenCalled();
  expect(getElementsByClassName('.ant-select-selection-item')).toHaveLength(0);
});

test('does not fire onChange when pasting only already-selected values in multiple mode', async () => {
  const onChange = jest.fn();
  render(
    <AsyncSelect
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
  await act(async () => {
    await Promise.resolve();
  });
  expect(onChange).not.toHaveBeenCalled();
});

test('fires onChange when pasting the null option into an empty single select', async () => {
  const onChange = jest.fn();
  const loadNullOptions = jest.fn(async () => ({
    data: [OPTIONS[0], NULL_OPTION],
    totalCount: 2,
  }));
  render(
    <AsyncSelect
      {...defaultProps}
      options={loadNullOptions}
      onChange={onChange}
    />,
  );
  await open();
  await findSelectOption(NULL_OPTION.label);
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
  render(<AsyncSelect {...defaultProps} value={null} onChange={onChange} />);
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

test('cancels pending debounce on unmount', async () => {
  useFakeClock();
  const mockOnSearch = jest.fn();

  const { unmount } = render(
    <AsyncSelect
      {...defaultProps}
      allowNewOptions
      mode="multiple"
      onSearch={mockOnSearch}
    />,
  );

  await type('test');
  await act(async () => {
    jest.advanceTimersByTime(300);
  });
  expect(mockOnSearch).toHaveBeenCalledWith('test');
  mockOnSearch.mockClear();
  await type('unmounted');
  unmount();
  await act(async () => {
    jest.advanceTimersByTime(300);
  });
  expect(mockOnSearch).not.toHaveBeenCalled();
});

test.each([
  ['My dashboard', 'My dashboard', 123],
  ['test dashboard', 'Test Dashboard', 456],
  ['  Spaced Name  ', 'Spaced Name', 999],
])(
  'uses the server option when its label matches a new option (%s)',
  async (search, label, value) => {
    const loadOptions = jest.fn(async (query: string) =>
      query === search
        ? { data: [{ label, value }], totalCount: 1 }
        : { data: [], totalCount: 100 },
    );
    const onChange = jest.fn();

    render(
      <AsyncSelect
        {...defaultProps}
        allowNewOptions
        caseSensitiveNewOptionMatching={false}
        filterOption={false}
        onChange={onChange}
        options={loadOptions}
      />,
    );

    await open();
    await type(search);
    await waitFor(() =>
      expect(loadOptions).toHaveBeenCalledWith(
        search,
        0,
        defaultProps.pageSize,
      ),
    );
    const options = await findAllSelectOptions();
    expect(options).toHaveLength(1);
    expect(options[0]).toHaveTextContent(label);

    await userEvent.click(await findSelectOption(label));
    await waitFor(() =>
      expect(onChange).toHaveBeenCalledWith(
        expect.objectContaining({ label, value }),
        expect.objectContaining({ label, value }),
      ),
    );
  },
);

test('preserves a new option when the server response has no matching label', async () => {
  const loadOptions = jest.fn(async (search: string) =>
    search === 'New Dashboard'
      ? { data: [{ label: 'Other Dashboard', value: 789 }], totalCount: 1 }
      : { data: [], totalCount: 100 },
  );

  render(
    <AsyncSelect
      {...defaultProps}
      allowNewOptions
      filterOption={false}
      options={loadOptions}
    />,
  );

  await open();
  await type('New Dashboard');
  await waitFor(() =>
    expect(loadOptions).toHaveBeenCalledWith(
      'New Dashboard',
      0,
      defaultProps.pageSize,
    ),
  );
  const options = await findAllSelectOptions();
  expect(options).toHaveLength(2);
  expect(options[0]).toHaveTextContent('New Dashboard');
  expect(options[1]).toHaveTextContent('Other Dashboard');
});

test('replaces an unselected new option when its casing changes', async () => {
  const loadOptions = jest.fn(async () => ({
    data: [],
    totalCount: 100,
  }));

  render(
    <AsyncSelect
      {...defaultProps}
      allowNewOptions
      caseSensitiveNewOptionMatching={false}
      filterOption={false}
      options={loadOptions}
    />,
  );

  await open();
  await type('my dashboard');
  await waitFor(() =>
    expect(loadOptions).toHaveBeenCalledWith(
      'my dashboard',
      0,
      defaultProps.pageSize,
    ),
  );
  expect(await findSelectOption('my dashboard')).toBeInTheDocument();

  await type('My Dashboard');
  await waitFor(() =>
    expect(loadOptions).toHaveBeenCalledWith(
      'My Dashboard',
      0,
      defaultProps.pageSize,
    ),
  );
  const options = await findAllSelectOptions();
  expect(options).toHaveLength(1);
  expect(options[0]).toHaveTextContent('My Dashboard');
});

test('removes a new option when a pending base fetch returns a matching label in case-insensitive mode', async () => {
  let resolveBase: (value: {
    data: { label: string; value: number }[];
    totalCount: number;
  }) => void = () => {};
  const loadOptions = jest.fn((search: string) => {
    if (!search) {
      return new Promise<{
        data: { label: string; value: number }[];
        totalCount: number;
      }>(resolve => {
        resolveBase = resolve;
      });
    }
    return Promise.resolve({ data: [], totalCount: 100 });
  });

  render(
    <AsyncSelect
      {...defaultProps}
      allowNewOptions
      caseSensitiveNewOptionMatching={false}
      filterOption={false}
      options={loadOptions}
    />,
  );

  await open();
  await type('My dashboard');
  await waitFor(() =>
    expect(loadOptions).toHaveBeenCalledWith(
      'My dashboard',
      0,
      defaultProps.pageSize,
    ),
  );

  resolveBase({
    data: [{ label: 'my dashboard', value: 123 }],
    totalCount: 1,
  });
  await waitFor(() => {
    const options = getAllSelectOptions();
    expect(options).toHaveLength(1);
    expect(options[0]).toHaveTextContent('my dashboard');
  });
});

test('preserves a differently cased new option when a pending base fetch returns in default mode', async () => {
  let resolveBase: (value: {
    data: { label: string; value: number }[];
    totalCount: number;
  }) => void = () => {};
  const loadOptions = jest.fn((search: string) => {
    if (!search) {
      return new Promise<{
        data: { label: string; value: number }[];
        totalCount: number;
      }>(resolve => {
        resolveBase = resolve;
      });
    }
    return Promise.resolve({ data: [], totalCount: 100 });
  });

  render(
    <AsyncSelect
      {...defaultProps}
      allowNewOptions
      filterOption={false}
      options={loadOptions}
    />,
  );

  await open();
  await type('My dashboard');
  await waitFor(() =>
    expect(loadOptions).toHaveBeenCalledWith(
      'My dashboard',
      0,
      defaultProps.pageSize,
    ),
  );

  resolveBase({
    data: [{ label: 'my dashboard', value: 123 }],
    totalCount: 1,
  });
  await waitFor(() => {
    const options = getAllSelectOptions();
    expect(options).toHaveLength(2);
    expect(options[0]).toHaveTextContent('My dashboard');
    expect(document.querySelector('[aria-label="my dashboard"]')).toBeTruthy();
  });
});

test('preserves a selected new option when a matching search response arrives', async () => {
  let resolveSearch: (value: {
    data: { label: string; value: number }[];
    totalCount: number;
  }) => void = () => {};
  const loadOptions = jest.fn((search: string) => {
    if (search === 'My dashboard') {
      return new Promise<{
        data: { label: string; value: number }[];
        totalCount: number;
      }>(resolve => {
        resolveSearch = resolve;
      });
    }
    return Promise.resolve({ data: [], totalCount: 100 });
  });
  const onChange = jest.fn();

  render(
    <AsyncSelect
      {...defaultProps}
      allowNewOptions
      autoClearSearchValue={false}
      caseSensitiveNewOptionMatching={false}
      filterOption={false}
      mode="multiple"
      onChange={onChange}
      options={loadOptions}
    />,
  );

  await open();
  await type('My dashboard');
  await waitFor(() =>
    expect(loadOptions).toHaveBeenCalledWith(
      'My dashboard',
      0,
      defaultProps.pageSize,
    ),
  );
  await userEvent.click(await findSelectOption('My dashboard'), {
    pointerEventsCheck: 0,
  });
  expect(await findSelectValue()).toHaveTextContent('My dashboard');

  resolveSearch({
    data: [{ label: 'my dashboard', value: 123 }],
    totalCount: 1,
  });
  await waitFor(() => expect(getAllSelectOptions()).toHaveLength(2));
  expect(await findSelectValue()).toHaveTextContent('My dashboard');
});

test('drops a deselected new option that matches a server option in case-insensitive mode', async () => {
  type Page = { data: { label: string; value: number }[]; totalCount: number };
  let resolveBase: (value: Page) => void = () => {};
  const loadOptions = jest.fn((search: string) =>
    search
      ? Promise.resolve<Page>({ data: [], totalCount: 0 })
      : new Promise<Page>(resolve => {
          resolveBase = resolve;
        }),
  );

  render(
    <AsyncSelect
      {...defaultProps}
      allowNewOptions
      caseSensitiveNewOptionMatching={false}
      options={loadOptions}
    />,
  );

  await open();
  await type('My dashboard');
  await userEvent.click(await findSelectOption('My dashboard'), {
    pointerEventsCheck: 0,
  });
  expect(await findSelectValue()).toHaveTextContent('My dashboard');

  // The base list lands after the new option was picked.
  resolveBase({
    data: [
      { label: 'my dashboard', value: 1 },
      { label: 'Other', value: 2 },
    ],
    totalCount: 2,
  });
  await open();
  await userEvent.click(await findSelectOption('Other'), {
    pointerEventsCheck: 0,
  });
  await waitFor(async () =>
    expect(await findSelectValue()).toHaveTextContent('Other'),
  );

  await open();
  await waitFor(() => {
    const labels = Array.from(getAllSelectOptions()).map(
      option => option.textContent,
    );
    expect(labels).toEqual(expect.arrayContaining(['my dashboard', 'Other']));
    expect(labels).toHaveLength(2);
  });
});

test('renders the option label directly in the option content without a Space wrapper', async () => {
  render(<AsyncSelect {...defaultProps} />);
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

test('AsyncSelect border uses colorTextTertiary for non-text contrast', async () => {
  const { container } = render(<AsyncSelect {...defaultProps} />);
  const root = container.querySelector('.ant-select') as Element;
  expect(getComputedStyle(root).getPropertyValue('--ant-color-border')).toBe(
    supersetTheme.colorTextTertiary,
  );
});

test('announces the selected label when the value is a primitive', async () => {
  render(
    <AsyncSelect
      {...defaultProps}
      labelInValue={false}
      lazyLoading={false}
      value={OPTIONS[0].value}
    />,
  );
  expect(
    await screen.findByRole('combobox', {
      name: `${ARIA_LABEL}: ${OPTIONS[0].label}`,
    }),
  ).toBeInTheDocument();
});

test('announces the selected label when the value is a labeled value', async () => {
  render(<AsyncSelect {...defaultProps} value={OPTIONS[0]} />);
  expect(
    await screen.findByRole('combobox', {
      name: `${ARIA_LABEL}: ${OPTIONS[0].label}`,
    }),
  ).toBeInTheDocument();
});

test.each([
  [1, 'Numeric'],
  ['1', 'String'],
])(
  'announces the option whose value has the same type as the value %p',
  async (value, label) => {
    const mixedTypeOptions = async () => ({
      data: [
        { value: 1, label: 'Numeric' },
        { value: '1', label: 'String' },
      ],
      totalCount: 2,
    });
    render(
      <AsyncSelect
        ariaLabel="Choice"
        labelInValue={false}
        lazyLoading={false}
        options={mixedTypeOptions}
        value={value}
      />,
    );
    expect(
      await screen.findByRole('combobox', { name: `Choice: ${label}` }),
    ).toBeInTheDocument();
  },
);

test.each([
  [
    'a labeled value without a label',
    { value: 2, label: undefined },
    [{ value: 2, label: 'Two' }],
    'Two',
  ],
  ['an option without a label', 7, [{ value: 7 }], '7'],
  [
    'an option whose value is null',
    null,
    [{ value: null, label: '<NULL>' }],
    '<NULL>',
  ],
])(
  'announces the displayed text for %s',
  async (_description, value, data, text) => {
    render(
      <AsyncSelect
        ariaLabel="Choice"
        labelInValue={false}
        lazyLoading={false}
        options={async () => ({ data, totalCount: data.length })}
        value={value as never}
      />,
    );
    expect(
      await screen.findByRole('combobox', { name: `Choice: ${text}` }),
    ).toBeInTheDocument();
  },
);

test('uses the name alone for a null value without a null option', async () => {
  render(
    <AsyncSelect
      ariaLabel="Choice"
      labelInValue={false}
      lazyLoading={false}
      options={async () => ({
        data: [{ value: 1, label: 'One' }],
        totalCount: 1,
      })}
      value={null as never}
    />,
  );
  expect(
    await screen.findByRole('combobox', { name: 'Choice' }),
  ).toBeInTheDocument();
});

test('leaves a select without a name unnamed instead of naming it after its value', async () => {
  render(
    <AsyncSelect
      labelInValue={false}
      lazyLoading={false}
      options={loadOptions}
      pageSize={10}
      value={OPTIONS[0].value}
    />,
  );
  expect(await screen.findByRole('combobox')).not.toHaveAttribute('aria-label');
});

test('keeps the form label as the name of a select without a name', async () => {
  const idProps = { id: 'form-field' };
  render(
    <>
      <label htmlFor="form-field">Form field</label>
      <AsyncSelect
        {...idProps}
        labelInValue={false}
        lazyLoading={false}
        options={loadOptions}
        pageSize={10}
        value={OPTIONS[0].value}
      />
    </>,
  );
  expect(
    await screen.findByRole('combobox', { name: 'Form field' }),
  ).toBeInTheDocument();
});
