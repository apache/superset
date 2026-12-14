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
import { render, screen, userEvent } from 'spec/helpers/testing-library';
import { COMMON_RANGE_OPTIONS, DateFilterTestKey } from '../utils';
import { CommonFrame } from '../components';

test('renders the title and one radio per common range', () => {
  render(<CommonFrame onChange={jest.fn()} value="Last month" />);

  expect(screen.getByTestId(DateFilterTestKey.CommonFrame)).toHaveTextContent(
    'Configure Time Range: Last...',
  );
  const radios = screen.getAllByRole('radio');
  const expectedNames = [
    'Last day',
    'Last week',
    'Last month',
    'Last quarter',
    'Last year',
  ];
  expect(radios).toHaveLength(expectedNames.length);
  expectedNames.forEach((name, index) => {
    expect(radios[index]).toHaveAccessibleName(name);
  });
});

test('checks the radio matching the value', () => {
  render(<CommonFrame onChange={jest.fn()} value="Last quarter" />);

  expect(screen.getByLabelText('Last quarter')).toBeChecked();
  expect(screen.getByLabelText('Last week')).not.toBeChecked();
});

test('does not call onChange when the value is a common range', () => {
  const onChange = jest.fn();
  render(<CommonFrame onChange={onChange} value="Last year" />);

  expect(onChange).not.toHaveBeenCalled();
});

test('falls back to Last week when the value is not a common range', () => {
  const onChange = jest.fn();
  render(<CommonFrame onChange={onChange} value="previous calendar week" />);

  expect(onChange).toHaveBeenCalledWith('Last week');
  expect(screen.getByLabelText('Last week')).toBeChecked();
});

test('calls onChange with the selected range', async () => {
  const onChange = jest.fn();
  render(<CommonFrame onChange={onChange} value="Last week" />);

  await userEvent.click(screen.getByLabelText('Last day'));

  expect(onChange).toHaveBeenCalledWith('Last day');
});

const DEFAULT_RANGE_NAMES = COMMON_RANGE_OPTIONS.map(
  option => option.value as string,
);
const CUSTOM_PRESETS = ['Last 5 minutes', 'Last 2 hours'];

test('appends customTimePresets to the default options', () => {
  render(
    <CommonFrame
      onChange={jest.fn()}
      value="Last week"
      customTimePresets={CUSTOM_PRESETS}
    />,
  );

  const radios = screen.getAllByRole('radio');
  const expectedNames = [...DEFAULT_RANGE_NAMES, ...CUSTOM_PRESETS];
  expect(radios).toHaveLength(expectedNames.length);
  // Defaults come first, custom presets are appended in configured order
  expectedNames.forEach((name, index) => {
    expect(radios[index]).toHaveAccessibleName(name);
  });
});

test('preserves a configured custom preset value on render', () => {
  const onChange = jest.fn();
  render(
    <CommonFrame
      onChange={onChange}
      value="Last 5 minutes"
      customTimePresets={CUSTOM_PRESETS}
    />,
  );

  // The custom value is recognised, so it is neither reset nor replaced
  expect(onChange).not.toHaveBeenCalled();
  expect(screen.getByLabelText('Last 5 minutes')).toBeChecked();
  expect(screen.getByLabelText('Last week')).not.toBeChecked();
  expect(screen.getAllByRole('radio')).toHaveLength(
    DEFAULT_RANGE_NAMES.length + CUSTOM_PRESETS.length,
  );
});

test('resets to the default range when the value is not a configured preset', () => {
  const onChange = jest.fn();
  render(
    <CommonFrame
      onChange={onChange}
      // Valid-looking relative range, but not configured on this dashboard
      value="Last 7 minutes"
      customTimePresets={CUSTOM_PRESETS}
    />,
  );

  expect(onChange).toHaveBeenCalledWith('Last week');
  expect(screen.getByLabelText('Last week')).toBeChecked();
  expect(screen.queryByLabelText('Last 7 minutes')).not.toBeInTheDocument();
});

test('resets a custom preset value to the default when no presets are configured', () => {
  const onChange = jest.fn();
  render(<CommonFrame onChange={onChange} value="Last 5 minutes" />);

  expect(onChange).toHaveBeenCalledWith('Last week');
  expect(screen.getByLabelText('Last week')).toBeChecked();
});

test('calls onChange when a custom preset option is selected', async () => {
  const onChange = jest.fn();
  render(
    <CommonFrame
      onChange={onChange}
      value="Last week"
      customTimePresets={CUSTOM_PRESETS}
    />,
  );

  await userEvent.click(screen.getByLabelText('Last 2 hours'));

  expect(onChange).toHaveBeenCalledTimes(1);
  expect(onChange).toHaveBeenCalledWith('Last 2 hours');
});
