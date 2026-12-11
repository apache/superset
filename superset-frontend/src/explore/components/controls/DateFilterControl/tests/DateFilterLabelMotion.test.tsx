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
import { Provider } from 'react-redux';
import configureMockStore from 'redux-mock-store';
import fetchMock from 'fetch-mock';
import {
  render,
  screen,
  userEvent,
  waitFor,
  within,
} from 'spec/helpers/testing-library';
import DateFilterLabel from '..';
import { DateFilterTestKey } from '../utils';
import {
  checkBound,
  checkLimit,
  lookBackFailure,
  lookForwardFailure,
  mockTimeRangeCheck,
  spanFailure,
  type CheckAnswer,
} from 'spec/helpers/timeRangeCheck';

// jsdom has no transition events, so antd skips its leave animation. Turn it
// on: the popover content then stays in the page for a while after closing.
jest.mock('@rc-component/motion/lib/util/motion', () => ({
  ...jest.requireActual('@rc-component/motion/lib/util/motion'),
  supportTransition: true,
}));

const SPAN = checkLimit('dashboard', 3, 'P1M', '3 months');
const LOOK_BACK = checkLimit('dashboard', 13, 'P1M', '13 months');
const LOOK_FORWARD = checkLimit('dashboard', 0, 'P1D', '0 days');

// The server's answers at 2025-05-31 14:30 for `levels` below.
const SERVER: CheckAnswer = {
  limits: {
    earliest_start: checkBound(
      '2024-04-30T00:00:00',
      'Apr 30, 2024 (13 months ago)',
      'Before the earliest start allowed (Apr 30, 2024)',
    ),
    latest_end: checkBound('2025-06-01T00:00:00', 'today', 'After today', {
      zero: true,
    }),
    today_span: SPAN,
    use_last: {
      value: 'DATEADD(DATETIME("today"), -3, month) : today',
      label: '3 months',
    },
    line_parts: 'up to 3 months, within the last 13 months, no future dates',
    line: 'Limit on this dashboard: up to 3 months, within the last 13 months, no future dates.',
  },
  ranges: {
    'Last day': { since: '2025-05-30T00:00:00', until: '2025-05-31T00:00:00' },
    'Last week': { since: '2025-05-24T00:00:00', until: '2025-05-31T00:00:00' },
    'Last month': {
      since: '2025-04-30T00:00:00',
      until: '2025-05-31T00:00:00',
    },
    'Last quarter': {
      since: '2025-02-28T00:00:00',
      until: '2025-05-31T00:00:00',
    },
    'Last year': {
      since: '2024-05-31T00:00:00',
      until: '2025-05-31T00:00:00',
      failures: [spanFailure(SPAN, '12 months', '2025-02-28T00:00:00')],
    },
    'previous calendar week': {
      since: '2025-05-19T00:00:00',
      until: '2025-05-26T00:00:00',
    },
    'previous calendar month': {
      since: '2025-04-01T00:00:00',
      until: '2025-05-01T00:00:00',
    },
    'previous calendar quarter': {
      since: '2025-01-01T00:00:00',
      until: '2025-04-01T00:00:00',
    },
    'previous calendar year': {
      since: '2024-01-01T00:00:00',
      until: '2025-01-01T00:00:00',
      failures: [
        spanFailure(SPAN, '12 months', '2024-10-01T00:00:00'),
        lookBackFailure(
          LOOK_BACK,
          'Apr 30, 2024 (13 months ago)',
          '2024-04-30T00:00:00',
        ),
      ],
    },
    'Current day': {
      since: '2025-05-31T00:00:00',
      until: '2025-06-01T00:00:00',
    },
    'Current week': {
      since: '2025-05-26T00:00:00',
      until: '2025-06-02T00:00:00',
      failures: [
        lookForwardFailure(LOOK_FORWARD, 'today', '2025-06-01T00:00:00'),
      ],
    },
    'week to date': {
      since: '2025-05-26T00:00:00',
      until: '2025-06-01T00:00:00',
    },
    'Current month': {
      since: '2025-05-01T00:00:00',
      until: '2025-06-01T00:00:00',
    },
    'month to date': {
      since: '2025-05-01T00:00:00',
      until: '2025-06-01T00:00:00',
    },
    'Current quarter': {
      since: '2025-04-01T00:00:00',
      until: '2025-07-01T00:00:00',
      failures: [
        lookForwardFailure(LOOK_FORWARD, 'today', '2025-06-01T00:00:00'),
      ],
    },
    'quarter to date': {
      since: '2025-04-01T00:00:00',
      until: '2025-06-01T00:00:00',
    },
    'Current year': {
      since: '2025-01-01T00:00:00',
      until: '2026-01-01T00:00:00',
      failures: [
        spanFailure(SPAN, '12 months', '2025-10-01T00:00:00'),
        lookForwardFailure(LOOK_FORWARD, 'today', '2025-06-01T00:00:00'),
      ],
    },
    'year to date': {
      since: '2025-01-01T00:00:00',
      until: '2025-06-01T00:00:00',
      failures: [spanFailure(SPAN, '5 months', '2025-03-01T00:00:00')],
    },
  },
};

beforeAll(() => fetchMock.mockGlobal());
afterAll(() => fetchMock.hardReset());
beforeEach(() => mockTimeRangeCheck(SERVER));
afterEach(() => fetchMock.clearHistory().removeRoutes());

const levels = [
  {
    source: 'dashboard' as const,
    policy: {
      max_span: { quantity: 3, time_grain: 'P1M' },
      max_look_back: { quantity: 13, time_grain: 'P1M' },
      max_look_forward: { quantity: 0, time_grain: 'P1D' },
    },
  },
];

const trigger = () =>
  within(screen.getByTestId(DateFilterTestKey.PopoverOverlay)).getByRole(
    'button',
  );
const content = () => document.querySelector('.time-range-popover');

function renderPicker() {
  render(
    <Provider store={configureMockStore([thunk])({})}>
      <input aria-label="Other field" />
      <DateFilterLabel
        name="time_range"
        value="Last week"
        onChange={jest.fn()}
        timeRangeLimits={{ levels }}
      />
    </Provider>,
  );
}

async function openPicker() {
  await userEvent.click(trigger());
  await screen.findByText('Actual time range');
  await waitFor(() =>
    expect(screen.getByRole('radio', { name: 'Last week' })).toBeChecked(),
  );
  screen.getByRole('radio', { name: 'Last week' }).focus();
}

async function closedWithAnimation() {
  expect(content()).toBeInTheDocument();
  await waitFor(() => expect(content()).not.toBeInTheDocument(), {
    timeout: 5000,
  });
}

const waitForTriggerFocus = () =>
  waitFor(() => expect(trigger()).toHaveFocus());

test('with the leave animation: Cancel, Apply, Escape and an empty-page click give focus back to the trigger', async () => {
  renderPicker();

  await openPicker();
  await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
  await closedWithAnimation();
  await waitForTriggerFocus();

  await openPicker();
  await userEvent.click(screen.getByRole('radio', { name: 'Last month' }));
  await waitFor(
    () => expect(screen.getByRole('button', { name: 'Apply' })).toBeEnabled(),
    { timeout: 5000 },
  );
  await userEvent.click(screen.getByRole('button', { name: 'Apply' }));
  await closedWithAnimation();
  await waitForTriggerFocus();

  await openPicker();
  await userEvent.type(document.activeElement!, '{Escape}', {
    skipClick: true,
  });
  await closedWithAnimation();
  await waitForTriggerFocus();

  await openPicker();
  await userEvent.click(document.body);
  await closedWithAnimation();
  await waitForTriggerFocus();
}, 60000);

test('with the leave animation: a click on another field keeps its focus', async () => {
  renderPicker();

  await openPicker();
  await userEvent.click(screen.getByLabelText('Other field'));
  await closedWithAnimation();
  expect(screen.getByLabelText('Other field')).toHaveFocus();
}, 30000);

test('with the leave animation: reopening during the leave cancels the pending focus', async () => {
  renderPicker();

  await openPicker();
  await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
  expect(content()).toBeInTheDocument();
  await openPicker();
  const lastWeek = screen.getByRole('radio', { name: 'Last week' });

  await waitFor(() => expect(content()).toBeVisible(), { timeout: 5000 });
  expect(trigger()).toHaveAttribute('aria-expanded', 'true');
  expect(lastWeek).toHaveFocus();
}, 30000);
