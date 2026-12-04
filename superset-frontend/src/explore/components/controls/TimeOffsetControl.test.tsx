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
import createMockStore from 'redux-mock-store';
import {
  render,
  screen,
  userEvent,
  waitFor,
} from 'spec/helpers/testing-library';
import { INVALID_DATE } from '@superset-ui/chart-controls';
import { extendedDayjs } from '@superset-ui/core/utils/dates';
import type { EffectiveLimits } from 'src/utils/timeRangeLimits';
import TimeOffsetControls, {
  TimeOffsetControlsProps,
} from './TimeOffsetControl';

const mockStore = createMockStore([]);

const defaultProps: TimeOffsetControlsProps = {
  onChange: jest.fn(),
};

// eslint-disable-next-line no-restricted-globals -- TODO: Migrate from describe blocks
describe('TimeOffsetControls', () => {
  const setup = (initialState = {}) => {
    const store = mockStore({
      explore: {
        form_data: {
          adhoc_filters: [
            {
              operator: 'TEMPORAL_RANGE',
              subject: 'date',
              comparator: '2023-01-01 : 2023-12-31',
            },
          ],
          start_date_offset: '2023-01-01',
          ...initialState,
        },
      },
    });

    const props = { ...defaultProps };

    render(<TimeOffsetControls {...props} />, { store });

    return { store, props };
  };

  test('TimeOffsetControl renders DatePicker when startDate is set', () => {
    setup();
    const datePickerInput = screen.getByRole('textbox');
    expect(datePickerInput).toBeInTheDocument();
    expect(datePickerInput).toHaveValue('2023-01-01');
  });

  // Our Time comparison control depends on this string for supporting date deletion on date picker
  // That's why this test is linked to the TimeOffsetControl component
  test('Dayjs should return "Invalid date" when parsing an invalid date string', () => {
    const invalidDate = extendedDayjs('not-a-date');
    expect(invalidDate.format()).toBe(INVALID_DATE);
  });
});

const EARLIEST_START: EffectiveLimits = {
  maxSpan: [],
  earliestStart: {
    value: extendedDayjs.utc('2022-12-15T00:00:00'),
    limit: {
      source: 'dashboard',
      quantity: 2,
      time_grain: 'P1Y',
      count: 1,
      unit: 'year',
      subDay: false,
    },
  },
  latestEnd: null,
};

const renderOffset = (dayLimits?: EffectiveLimits) => {
  const store = mockStore({
    explore: {
      form_data: {
        adhoc_filters: [
          {
            operator: 'TEMPORAL_RANGE',
            subject: 'date',
            comparator: '2023-01-01 : 2023-12-31',
          },
        ],
        start_date_offset: '2023-01-01',
      },
    },
  });
  render(<TimeOffsetControls onChange={jest.fn()} dayLimits={dayLimits} />, {
    store,
  });
};

const cell = (day: string) =>
  document.querySelector(`td[title="${day}"]`) as HTMLElement;

test('the custom date greys the days before the earliest start, with the reason in a tooltip', async () => {
  renderOffset(EARLIEST_START);
  await userEvent.click(screen.getByRole('textbox'));

  await waitFor(() =>
    expect(cell('2022-12-14')).toHaveClass('ant-picker-cell-disabled'),
  );
  expect(cell('2022-12-15')).not.toHaveClass('ant-picker-cell-disabled');

  await userEvent.hover(
    cell('2022-12-14').querySelector('.ant-picker-cell-inner') as HTMLElement,
  );
  expect(await screen.findByRole('tooltip')).toHaveTextContent(
    'Before the earliest start allowed (Dec 15, 2022)',
  );
});

test('without limits the custom date greys no early day', async () => {
  renderOffset();
  await userEvent.click(screen.getByRole('textbox'));

  await waitFor(() => expect(cell('2022-12-14')).toBeInTheDocument());
  expect(cell('2022-12-14')).not.toHaveClass('ant-picker-cell-disabled');
  await userEvent.hover(
    cell('2022-12-14').querySelector('.ant-picker-cell-inner') as HTMLElement,
  );
  expect(screen.queryByRole('tooltip')).not.toBeInTheDocument();
});
