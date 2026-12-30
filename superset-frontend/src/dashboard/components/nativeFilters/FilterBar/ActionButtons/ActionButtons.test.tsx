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

test('a disabled Apply filters points at the reason it is given', () => {
  render(
    <ActionButtons
      {...createProps()}
      isApplyDisabled
      applyDescribedBy="NATIVE_FILTER-1-limit-error"
    />,
    { useRedux: true },
  );

  const applyButton = screen.getByRole('button', { name: 'Apply filters' });
  expect(applyButton).toBeDisabled();
  expect(applyButton).toHaveAttribute(
    'aria-describedby',
    'NATIVE_FILTER-1-limit-error',
  );
});

test('without the prop Apply filters keeps the default markup', () => {
  render(<ActionButtons {...createProps()} isApplyDisabled />, {
    useRedux: true,
  });

  expect(
    screen.getByRole('button', { name: 'Apply filters' }),
  ).not.toHaveAttribute('aria-describedby');
});

// The Apply button only sits inside a <span> when a tooltip is attached to it;
// otherwise it is a direct child of the buttons container.
const applyButtonParent = () =>
  screen.getByText('Apply filters').closest('button')?.parentElement;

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
  const wrapper = applyButtonParent() as HTMLElement;
  expect(wrapper.tagName).toBe('SPAN');
  await userEvent.hover(wrapper);
  expect(
    await screen.findByText(
      'These filters need a value before the changes can be applied: Channel, Region',
    ),
  ).toBeInTheDocument();
});

test('an enabled "Apply" button carries no tooltip', () => {
  const mockedProps = createProps();
  render(<ActionButtons {...mockedProps} />, { useRedux: true });
  expect(applyButtonParent()?.tagName).toBe('DIV');
});

test('an enabled "Apply" button carries no tooltip even when a required filter is empty', () => {
  const mockedProps = createProps();
  // A pending chart customization keeps Apply live; saying the changes cannot
  // be applied would then be wrong.
  render(
    <ActionButtons
      {...mockedProps}
      isApplyDisabled={false}
      missingRequiredFilterNames={['Channel']}
    />,
    { useRedux: true },
  );
  expect(applyButtonParent()?.tagName).toBe('DIV');
});

test('shows a notice while a chart request is in flight', () => {
  render(<ActionButtons {...createProps()} />, {
    useRedux: true,
    initialState: {
      charts: {
        1: {
          chartStatus: 'loading',
          chartUpdateEndTime: null,
          queryController: new AbortController(),
        },
      },
    },
  });
  expect(screen.getByRole('status', { name: '' })).toHaveTextContent(
    'Loading charts…',
  );
});

test('shows no notice for finished charts or charts not yet requested', () => {
  render(<ActionButtons {...createProps()} />, {
    useRedux: true,
    initialState: {
      charts: {
        1: { chartStatus: 'rendered', queryController: new AbortController() },
        2: { chartStatus: 'loading', queryController: null },
        // queued again but not sent, with the previous run's controller
        3: {
          chartStatus: 'loading',
          chartUpdateEndTime: 1,
          queryController: new AbortController(),
        },
      },
    },
  });
  expect(screen.queryByText('Loading charts…')).not.toBeInTheDocument();
});
