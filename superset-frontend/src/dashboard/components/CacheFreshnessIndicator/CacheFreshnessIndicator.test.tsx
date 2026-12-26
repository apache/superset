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
import { useDashboardStateStore } from 'src/dashboard/stores';
import { CacheFreshnessIndicator } from '.';

// cached_dttm is UTC. Newer cache entries end in +00:00; entries written by
// older versions have no zone suffix at all.
const hoursAgo = (hours: number) =>
  new Date(Date.now() - hours * 3600 * 1000).toISOString().split('.')[0];
const hoursAgoWithOffset = (hours: number) => `${hoursAgo(hours)}+00:00`;

type Query = Record<string, unknown>;

const query = (overrides: Query = {}): Query => ({
  is_cached: false,
  cached_dttm: null,
  cache_timeout: 300,
  ...overrides,
});

const chart = (
  queries: Query | Query[],
  chartStatus = 'rendered',
): Record<string, unknown> => ({
  chartStatus,
  queriesResponse: (Array.isArray(queries) ? queries : [queries]).map(query),
});

const setup = (
  charts: Record<number, Record<string, unknown>>,
  {
    userCanEdit = false,
    sliceIds = Object.keys(charts).map(Number),
  }: { userCanEdit?: boolean; sliceIds?: number[] } = {},
) => {
  useDashboardStateStore.setState({ sliceIds });
  return render(<CacheFreshnessIndicator userCanEdit={userCanEdit} />, {
    useRedux: true,
    initialState: { charts },
  });
};

const indicator = () => screen.queryByTestId('cache-freshness-indicator');

test('renders nothing when no chart was served from cache', () => {
  setup({ 1: chart({}), 2: chart({}, 'success') });
  expect(indicator()).not.toBeInTheDocument();
});

test('ignores stale cached responses of charts that are loading again', () => {
  setup({ 1: chart({ is_cached: true, cached_dttm: hoursAgo(2) }, 'loading') });
  expect(indicator()).not.toBeInTheDocument();
});

test('ignores failed charts', () => {
  setup({ 1: chart({ is_cached: true, cached_dttm: hoursAgo(2) }, 'failed') });
  expect(indicator()).not.toBeInTheDocument();
});

test('ignores charts that are not on this dashboard', () => {
  setup(
    {
      1: chart({ is_cached: true, cached_dttm: hoursAgo(5) }),
      2: chart({ is_cached: true, cached_dttm: hoursAgo(1) }),
    },
    { sliceIds: [2] },
  );
  expect(
    screen.getByText('Cached data: up to an hour old'),
  ).toBeInTheDocument();
});

test('ignores cached responses without a usable timestamp', () => {
  setup({
    1: chart({ is_cached: true, cached_dttm: null }),
    2: chart({ is_cached: true, cached_dttm: 'not a date' }),
  });
  expect(indicator()).not.toBeInTheDocument();
});

test('reads timestamps with and without a zone suffix as UTC', () => {
  setup({
    1: chart({ is_cached: true, cached_dttm: hoursAgo(1) }),
    2: chart({ is_cached: true, cached_dttm: hoursAgoWithOffset(3) }),
  });
  expect(
    screen.getByText('Cached data: up to 3 hours old'),
  ).toBeInTheDocument();
});

test('shows the age of the oldest cached chart and the counts', async () => {
  setup({
    1: chart({ is_cached: true, cached_dttm: hoursAgo(1) }),
    2: chart({ is_cached: true, cached_dttm: hoursAgo(2) }, 'success'),
    3: chart({}),
  });
  expect(
    screen.getByText('Cached data: up to 2 hours old'),
  ).toBeInTheDocument();
  await userEvent.hover(screen.getByTestId('cache-freshness-indicator'));
  expect(
    await screen.findByText('2 loaded charts served from cache'),
  ).toBeInTheDocument();
  expect(
    screen.getByText('1 loaded chart freshly queried'),
  ).toBeInTheDocument();
});

test('counts a partially cached multi-query chart as cached', async () => {
  setup({
    1: chart([{}, { is_cached: true, cached_dttm: hoursAgo(2) }]),
  });
  expect(
    screen.getByText('Cached data: up to 2 hours old'),
  ).toBeInTheDocument();
  await userEvent.hover(screen.getByTestId('cache-freshness-indicator'));
  expect(
    await screen.findByText('1 loaded chart served from cache'),
  ).toBeInTheDocument();
  expect(screen.queryByText(/freshly queried/)).not.toBeInTheDocument();
});

test('shows the tooltip on keyboard focus and exposes it as a label', async () => {
  setup({ 1: chart({ is_cached: true, cached_dttm: hoursAgo(2) }) });
  await userEvent.tab();
  expect(indicator()).toHaveFocus();
  expect(
    await screen.findByText('1 loaded chart served from cache'),
  ).toBeInTheDocument();
  expect(indicator()).toHaveAttribute(
    'aria-label',
    'Cached data: up to 2 hours old. 1 loaded chart served from cache',
  );
});

test('tells editors about charts whose cache never expires', async () => {
  setup(
    {
      1: chart({ is_cached: true, cached_dttm: hoursAgo(1), cache_timeout: 0 }),
      2: chart({ cache_timeout: 0 }),
    },
    { userCanEdit: true },
  );
  await userEvent.hover(screen.getByTestId('cache-freshness-indicator'));
  expect(
    await screen.findByText(
      '2 charts have a cache timeout of 0, so their cached data never expires.',
    ),
  ).toBeInTheDocument();
});

test('does not tell viewers about charts whose cache never expires', async () => {
  setup({
    1: chart({ is_cached: true, cached_dttm: hoursAgo(1), cache_timeout: 0 }),
  });
  await userEvent.hover(screen.getByTestId('cache-freshness-indicator'));
  expect(
    await screen.findByText('1 loaded chart served from cache'),
  ).toBeInTheDocument();
  expect(screen.queryByText(/never expires/)).not.toBeInTheDocument();
  expect(indicator()).not.toHaveAttribute(
    'aria-label',
    expect.stringMatching(/never expires/),
  );
});
