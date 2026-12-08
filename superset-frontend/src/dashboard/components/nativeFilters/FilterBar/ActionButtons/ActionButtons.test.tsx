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
import ActionButtons from './index';

const createProps = () => ({
  onApply: jest.fn(),
  onClearAll: jest.fn(),
  dataMaskSelected: {
    DefaultsID: {
      filterState: {
        value: null,
      },
    },
  },
  dataMaskApplied: {
    DefaultsID: {
      id: 'DefaultsID',
      filterState: {
        value: null,
      },
    },
  },
  isApplyDisabled: false,
});

test('should render the "Apply" button', () => {
  const mockedProps = createProps();
  render(<ActionButtons {...mockedProps} />, { useRedux: true });
  expect(screen.getByText('Apply filters')).toBeInTheDocument();
  expect(screen.getByText('Apply filters').parentElement).toBeEnabled();
});

test('should render the "Clear all" button as disabled', () => {
  const mockedProps = createProps();
  render(<ActionButtons {...mockedProps} />, { useRedux: true });
  const clearBtn = screen.getByText('Clear all');
  expect(clearBtn.parentElement).toBeDisabled();
});

test('should render the "Apply" button as disabled', async () => {
  const mockedProps = createProps();
  const applyDisabledProps = {
    ...mockedProps,
    isApplyDisabled: true,
  };
  render(<ActionButtons {...applyDisabledProps} />, { useRedux: true });
  const applyBtn = screen.getByText('Apply filters');
  expect(applyBtn.parentElement).toBeDisabled();
  // The button is disabled via `pointer-events: none`, so a real user could
  // never click it; explicitly opt out of user-event's pointer events check
  // to confirm the disabled button still ignores clicks.
  await userEvent.click(applyBtn, { pointerEventsCheck: 0 });
  expect(mockedProps.onApply).not.toHaveBeenCalled();
});

test('should apply', async () => {
  const mockedProps = createProps();
  render(<ActionButtons {...mockedProps} />, { useRedux: true });
  const applyBtn = screen.getByText('Apply filters');
  expect(mockedProps.onApply).not.toHaveBeenCalled();
  await userEvent.click(applyBtn);
  expect(mockedProps.onApply).toHaveBeenCalled();
});

test('a disabled "Apply" button names the required filters that are empty', async () => {
  const mockedProps = createProps();
  render(
    <ActionButtons
      {...mockedProps}
      isApplyDisabled
      missingRequiredFilterNames={['Channel', 'Region']}
    />,
    { useRedux: true },
  );
  // The button itself takes no pointer events while disabled, so the tooltip
  // is reached through the wrapper around it.
  const wrapper = screen.getByText('Apply filters').closest('button')
    ?.parentElement as HTMLElement;
  expect(wrapper.tagName).toBe('SPAN');
  await userEvent.hover(wrapper);
  expect(
    await screen.findByText(
      'These filters need a value before the changes can be applied: Channel, Region',
    ),
  ).toBeInTheDocument();
});

test('an enabled "Apply" button carries no tooltip wrapper', async () => {
  const mockedProps = createProps();
  render(<ActionButtons {...mockedProps} />, { useRedux: true });
  await userEvent.hover(screen.getByText('Apply filters'));
  expect(
    screen.queryByText(/need a value before the changes can be applied/),
  ).not.toBeInTheDocument();
});
