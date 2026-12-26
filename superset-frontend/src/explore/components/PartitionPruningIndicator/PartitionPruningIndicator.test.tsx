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
import fetchMock from 'fetch-mock';
import {
  render,
  screen,
  userEvent,
  waitFor,
} from 'spec/helpers/testing-library';
import PartitionPruningIndicator, {
  isMirroredColumn,
  isMirroredFilter,
} from '.';

const ACTIVE = {
  partition_column: 'dt_epoch',
  mapped_column: 'event_time',
  active: true,
  is_monotonic: true,
  mirrorable_operators: ['<', '<=', '==', '>', '>=', 'IN', 'TEMPORAL_RANGE'],
};

// Same mapping with a transform whose ordering the owner did not vouch for.
const NON_MONOTONIC = {
  ...ACTIVE,
  is_monotonic: false,
  mirrorable_operators: ['==', 'IN'],
};

const equalsFilter = {
  expressionType: 'SIMPLE',
  subject: 'event_time',
  operator: '==',
  comparator: '2024-01-01',
};

test('the glyph appears for an active mapping', () => {
  render(<PartitionPruningIndicator mapping={ACTIVE} />);

  expect(screen.getByTestId('partition-pruning-indicator')).toBeInTheDocument();
});

test('an inactive mapping shows nothing', () => {
  // Configured but inert -- no transform yet. Claiming the query is pruning
  // when it is not would be worse than staying quiet.
  const { container } = render(
    <PartitionPruningIndicator mapping={{ ...ACTIVE, active: false }} />,
  );

  expect(container).toBeEmptyDOMElement();
});

test('no mapping at all shows nothing', () => {
  const { container } = render(<PartitionPruningIndicator mapping={null} />);

  expect(container).toBeEmptyDOMElement();
});

test('the tooltip says what got faster and how to see it', async () => {
  render(<PartitionPruningIndicator mapping={ACTIVE} />);

  await userEvent.hover(screen.getByTestId('partition-pruning-indicator'));

  expect(
    await screen.findByText(
      'Faster: this filter also narrows dt_epoch, so only matching partitions are read. Click to view the query.',
    ),
  ).toBeInTheDocument();
});

test('the glyph is a lightning bolt in the primary colour', () => {
  render(<PartitionPruningIndicator mapping={ACTIVE} />);

  expect(
    screen
      .getByTestId('partition-pruning-indicator')
      // eslint-disable-next-line testing-library/no-node-access
      .querySelector('[aria-label="thunderbolt"], .anticon-thunderbolt'),
  ).not.toBeNull();
});

test('clicking the glyph opens View query for the chart being explored', async () => {
  fetchMock.post('glob:*/api/v1/chart/data*', {
    result: [{ query: 'SELECT 1 WHERE dt_epoch >= 1', language: 'sql' }],
  });
  const formData = {
    datasource: '1__table',
    viz_type: 'table',
    slice_id: 0,
  };
  const onParentClick = jest.fn();
  render(
    // eslint-disable-next-line jsx-a11y/click-events-have-key-events, jsx-a11y/no-static-element-interactions
    <div onClick={onParentClick}>
      <PartitionPruningIndicator mapping={ACTIVE} />
    </div>,
    {
      useRedux: true,
      initialState: {
        explore: { form_data: formData, slice: null },
        charts: { 0: { latestQueryFormData: formData } },
      },
    },
  );

  await userEvent.click(screen.getByTestId('partition-pruning-indicator'));

  expect(await screen.findByText('View query')).toBeInTheDocument();
  await waitFor(() => {
    expect(
      fetchMock.callHistory.calls('glob:*/api/v1/chart/data*'),
    ).toHaveLength(1);
  });
  // The chip around the glyph opens its filter editor on a click; the glyph
  // keeps its own clicks.
  expect(onParentClick).not.toHaveBeenCalled();
  fetchMock.clearHistory().removeRoutes();
});

test('View query shows the filter as edited, before the chart is run again', async () => {
  // The glyph sits on the chip as it reads now; the last run's SQL would
  // show the old range and its old partition keys under it.
  fetchMock.post('glob:*/api/v1/chart/data*', {
    result: [{ query: 'SELECT 1', language: 'sql' }],
  });
  const range = (comparator: string) => [
    {
      expressionType: 'SIMPLE',
      clause: 'WHERE',
      subject: 'end_of_call',
      operator: 'TEMPORAL_RANGE',
      comparator,
    },
  ];
  const lastRun = {
    datasource: '1__table',
    viz_type: 'table',
    slice_id: 0,
    adhoc_filters: range('2026-01-01 : 2026-02-01'),
  };
  render(<PartitionPruningIndicator mapping={ACTIVE} />, {
    useRedux: true,
    initialState: {
      explore: {
        form_data: lastRun,
        slice: null,
        controls: {
          datasource: { value: '1__table' },
          viz_type: { value: 'table' },
          adhoc_filters: { value: range('2026-02-01 : 2026-03-01') },
        },
      },
      charts: { 0: { latestQueryFormData: lastRun } },
    },
  });

  await userEvent.click(screen.getByTestId('partition-pruning-indicator'));

  await waitFor(() => {
    expect(
      fetchMock.callHistory.calls('glob:*/api/v1/chart/data*'),
    ).toHaveLength(1);
  });
  const body = fetchMock.callHistory.lastCall('glob:*/api/v1/chart/data*')
    ?.options.body as string;
  expect(body).toContain('2026-02-01 : 2026-03-01');
  expect(body).not.toContain('2026-01-01 : 2026-02-01');
  fetchMock.clearHistory().removeRoutes();
});

test('Escape closes View query opened from the glyph', async () => {
  fetchMock.post('glob:*/api/v1/chart/data*', {
    result: [{ query: 'SELECT 1', language: 'sql' }],
  });
  const formData = { datasource: '1__table', viz_type: 'table', slice_id: 0 };
  render(<PartitionPruningIndicator mapping={ACTIVE} />, {
    useRedux: true,
    initialState: {
      explore: { form_data: formData, slice: null },
      charts: { 0: { latestQueryFormData: formData } },
    },
  });

  await userEvent.click(screen.getByTestId('partition-pruning-indicator'));
  expect(await screen.findByText('View query')).toBeInTheDocument();
  await userEvent.keyboard('{Escape}');

  await waitFor(() =>
    expect(screen.queryByText('View query')).not.toBeInTheDocument(),
  );
  fetchMock.clearHistory().removeRoutes();
});

test('only the mapped column counts as mirrored', () => {
  // The model allows exactly one mapped column, so every other filter on the
  // chart -- including one on the partition column itself -- gets no glyph.
  expect(isMirroredColumn(ACTIVE, 'event_time')).toBe(true);
  expect(isMirroredColumn(ACTIVE, 'country')).toBe(false);
  expect(isMirroredColumn(ACTIVE, 'dt_epoch')).toBe(false);
});

test('nothing is mirrored when the mapping is inactive or absent', () => {
  expect(isMirroredColumn({ ...ACTIVE, active: false }, 'event_time')).toBe(
    false,
  );
  expect(isMirroredColumn(null, 'event_time')).toBe(false);
  expect(isMirroredColumn(ACTIVE, undefined)).toBe(false);
});

test('a filter naming the mapped column is not mirrored on its own', () => {
  // The query path rejects negations outright: the transform need not be
  // injective, so `country != 'US'` would mirror to a predicate that drops rows
  // the original filter keeps.
  expect(isMirroredFilter(ACTIVE, equalsFilter)).toBe(true);
  expect(isMirroredFilter(ACTIVE, { ...equalsFilter, operator: '!=' })).toBe(
    false,
  );
  expect(isMirroredFilter(ACTIVE, { ...equalsFilter, operator: 'LIKE' })).toBe(
    false,
  );
  expect(
    isMirroredFilter(ACTIVE, { ...equalsFilter, subject: 'country' }),
  ).toBe(false);
});

test('range operators wait on the monotonicity declaration', () => {
  const greaterThan = { ...equalsFilter, operator: '>' };

  expect(isMirroredFilter(ACTIVE, greaterThan)).toBe(true);
  expect(isMirroredFilter(NON_MONOTONIC, greaterThan)).toBe(false);
  // Equality mirrors under any transform, monotonic or not.
  expect(isMirroredFilter(NON_MONOTONIC, equalsFilter)).toBe(true);
});

test('a free-form SQL filter is never mirrored', () => {
  // It is appended verbatim as `extras.where`; the backend never sees an
  // (operator, value) pair to mirror.
  expect(
    isMirroredFilter(ACTIVE, {
      expressionType: 'SQL',
      subject: 'event_time',
      operator: '==',
      comparator: '2024-01-01',
    }),
  ).toBe(false);
});

test('a filter with no usable value is not mirrored', () => {
  expect(isMirroredFilter(ACTIVE, { ...equalsFilter, comparator: null })).toBe(
    false,
  );
  // An empty string is *not* excluded: the backend's mirror collector skips
  // only `None`, so `col = ''` mirrors and hiding the glyph contradicted the
  // SQL it stands next to.
  expect(isMirroredFilter(ACTIVE, { ...equalsFilter, comparator: '' })).toBe(
    true,
  );
  // `<NULL>` is the sentinel Explore writes for a real NULL, which
  // `filter_values_handler` converts back to `None` server-side -- so it is as
  // unmirrorable as `null`, by the same rule.
  expect(
    isMirroredFilter(ACTIVE, { ...equalsFilter, comparator: '<NULL>' }),
  ).toBe(false);
  expect(
    isMirroredFilter(ACTIVE, {
      ...equalsFilter,
      operator: 'IN',
      comparator: ['a', '<NULL>'],
    }),
  ).toBe(false);
  expect(
    isMirroredFilter(ACTIVE, {
      ...equalsFilter,
      operator: 'IN',
      comparator: [],
    }),
  ).toBe(false);
  // A null inside an IN list widens the real predicate to
  // `col IS NULL OR col IN (...)`, which the mirror cannot express.
  expect(
    isMirroredFilter(ACTIVE, {
      ...equalsFilter,
      operator: 'IN',
      comparator: ['a', null],
    }),
  ).toBe(false);
  expect(
    isMirroredFilter(ACTIVE, {
      ...equalsFilter,
      operator: 'IN',
      comparator: ['a', 'b'],
    }),
  ).toBe(true);
});

test('a temporal range of "No filter" resolves to no bounds and no glyph', () => {
  const temporal = { ...equalsFilter, operator: 'TEMPORAL_RANGE' };

  expect(
    isMirroredFilter(ACTIVE, { ...temporal, comparator: 'Last week' }),
  ).toBe(true);
  expect(
    isMirroredFilter(ACTIVE, { ...temporal, comparator: 'No filter' }),
  ).toBe(false);
  expect(
    isMirroredFilter(NON_MONOTONIC, { ...temporal, comparator: 'Last week' }),
  ).toBe(false);
});

test('a filter carrying a time grain is not mirrored', () => {
  // Drill-to-detail sends `==` on a bucket start plus the chart's grain, so the
  // real predicate compares the truncated column and every row in the bucket
  // matches. `_collect_partition_mirror_filter` is skipped entirely for those,
  // so the glyph would promise pruning the query does not do.
  expect(isMirroredFilter(ACTIVE, { ...equalsFilter, grain: 'P1W' })).toBe(
    false,
  );
  expect(
    isMirroredFilter(ACTIVE, {
      ...equalsFilter,
      operator: 'IN',
      comparator: ['a'],
      grain: 'P1D',
    }),
  ).toBe(false);
});

test('a grained time range still mirrors, by widening its bounds', () => {
  // The one grained case the query path does mirror -- both bounds are widened
  // by a bucket, which is never narrower than the truncated predicate.
  expect(
    isMirroredFilter(ACTIVE, {
      expressionType: 'SIMPLE',
      subject: 'event_time',
      operator: 'TEMPORAL_RANGE',
      comparator: 'Last week',
      grain: 'P1W',
    }),
  ).toBe(true);
});

test('the glyph explains itself to a keyboard user', async () => {
  // The glyph's only explanation is its tooltip, so without a tab stop and an
  // accessible name there was no way to discover why it is there.
  render(<PartitionPruningIndicator mapping={ACTIVE} />);

  const glyph = screen.getByRole('button', {
    name: /this filter also narrows dt_epoch/,
  });

  await userEvent.tab();
  expect(glyph).toHaveFocus();
});

test('an equality carrying a time of day is not mirrored at day resolution', () => {
  // The engine compares a DATE column on its date part alone, so the filter
  // keeps the whole day while a mirror derived from the time keeps one instant
  // of it. The query path declines rather than emit something narrower than the
  // filter, and the glyph has to say the same thing.
  const DAY = { ...ACTIVE, literal_resolution: 'day' as const };

  expect(
    isMirroredFilter(DAY, {
      ...equalsFilter,
      comparator: '2024-01-01 10:08:11',
    }),
  ).toBe(false);
  expect(
    isMirroredFilter(DAY, { ...equalsFilter, comparator: '2024-01-01T10:08' }),
  ).toBe(false);
  expect(
    isMirroredFilter(DAY, {
      ...equalsFilter,
      operator: 'IN',
      comparator: ['2024-01-01', '2024-01-02 09:00:00'],
    }),
  ).toBe(false);
});

test('a value carrying a UTC offset is not mirrored at any resolution', () => {
  // `_mirror_probe_input` declines an offset-bearing instant ahead of the
  // full-resolution return, because a transform such as
  // `CAST(:value AS TIMESTAMP)` drops the offset rather than converting
  // through it. So this is declined on a column the engine compares in full,
  // which the resolution gates never looked at -- the glyph promised pruning
  // the query does not do.
  const FULL = { ...ACTIVE, literal_resolution: 'full' as const };
  const DAY = { ...ACTIVE, literal_resolution: 'day' as const };

  for (const comparator of [
    '2024-01-01T01:00:00+01:00',
    '2024-01-01T01:00:00+0100',
    '2024-01-01T00:00:00Z',
    '2024-01-01 00:00:00-05:00',
  ]) {
    expect(isMirroredFilter(FULL, { ...equalsFilter, comparator })).toBe(false);
    expect(
      isMirroredFilter(FULL, { ...equalsFilter, operator: '>=', comparator }),
    ).toBe(false);
    expect(isMirroredFilter(DAY, { ...equalsFilter, comparator })).toBe(false);
  }

  // One member is the whole list's problem, as it is server-side.
  expect(
    isMirroredFilter(FULL, {
      ...equalsFilter,
      operator: 'IN',
      comparator: ['2024-01-01', '2024-01-02T01:00:00+01:00'],
    }),
  ).toBe(false);

  // And an offsetless instant on a full-resolution column still mirrors, so
  // the new gate has not swallowed the ordinary case.
  expect(
    isMirroredFilter(FULL, {
      ...equalsFilter,
      comparator: '2024-01-01T01:00:00',
    }),
  ).toBe(true);
});

test('a value carrying a character this database spells ambiguously is not mirrored', () => {
  // The probe evaluates the transform at a literal, and on Hive and Spark the
  // driver's doubled apostrophe and the engine's backslash escape disagree
  // about where that literal ends -- so `literal_round_trips` declines such a
  // value for every operator and every resolution. The server reports which
  // characters are affected, because it is a property of the driver and engine
  // pair that the client cannot work out.
  const AMBIGUOUS = { ...ACTIVE, unmirrorable_value_chars: ["'", '\\'] };

  expect(
    isMirroredFilter(AMBIGUOUS, { ...equalsFilter, comparator: "O'Brien" }),
  ).toBe(false);
  expect(
    isMirroredFilter(AMBIGUOUS, { ...equalsFilter, comparator: 'a\\b' }),
  ).toBe(false);
  // One member is the whole list's problem, as it is server-side.
  expect(
    isMirroredFilter(AMBIGUOUS, {
      ...equalsFilter,
      operator: 'IN',
      comparator: ['us', "O'Brien"],
    }),
  ).toBe(false);

  // Only the characters the server named: Postgres disagrees about the
  // backslash alone, and a quote-bearing value still mirrors there.
  const BACKSLASH_ONLY = { ...ACTIVE, unmirrorable_value_chars: ['\\'] };
  expect(
    isMirroredFilter(BACKSLASH_ONLY, {
      ...equalsFilter,
      comparator: "O'Brien",
    }),
  ).toBe(true);
  expect(
    isMirroredFilter(BACKSLASH_ONLY, { ...equalsFilter, comparator: 'a\\b' }),
  ).toBe(false);

  // And where the driver and the engine agree the server names nothing, so
  // the gate has not swallowed the ordinary case.
  expect(
    isMirroredFilter(ACTIVE, { ...equalsFilter, comparator: "O'Brien" }),
  ).toBe(true);
  expect(
    isMirroredFilter(
      { ...ACTIVE, unmirrorable_value_chars: [] },
      { ...equalsFilter, comparator: 'a\\b' },
    ),
  ).toBe(true);
});

test('a date, or a date at midnight, still mirrors at day resolution', () => {
  // The decline is about a *lost* time of day, not about DATE columns: where the
  // value sits on the day boundary the engine's comparison and the mirror's
  // value agree.
  const DAY = { ...ACTIVE, literal_resolution: 'day' as const };

  expect(isMirroredFilter(DAY, equalsFilter)).toBe(true);
  expect(
    isMirroredFilter(DAY, {
      ...equalsFilter,
      comparator: '2024-01-01T00:00:00',
    }),
  ).toBe(true);
  expect(
    isMirroredFilter(DAY, {
      ...equalsFilter,
      operator: 'IN',
      comparator: ['2024-01-01', '2024-01-02'],
    }),
  ).toBe(true);
});

test('a range at day resolution still mirrors, by widening to the day', () => {
  // A bound has somewhere to widen to where an equality does not, so the glyph
  // stays on it.
  const DAY = { ...ACTIVE, literal_resolution: 'day' as const };

  expect(
    isMirroredFilter(DAY, {
      ...equalsFilter,
      operator: '>=',
      comparator: '2024-01-01 10:08:11',
    }),
  ).toBe(true);
});

test('a value the server cannot read as an instant shows nothing', () => {
  // The server reads ISO 8601 only, because `06/07/2026` as July 6 or June 7 is
  // a coin flip. On a DATE column it therefore cannot place the value at all,
  // and declines for every operator rather than probe the transform at an
  // instant the engine never compares -- a bound included, because there is no
  // instant to widen. The glyph has to say the same thing.
  const DAY = { ...ACTIVE, literal_resolution: 'day' as const };

  [
    '07/06/2026 10:08:11',
    '2026/07/06 10:08:11',
    'July 6 2026 10:08:11',
  ].forEach(comparator => {
    expect(isMirroredFilter(DAY, { ...equalsFilter, comparator })).toBe(false);
    expect(
      isMirroredFilter(DAY, { ...equalsFilter, operator: '>=', comparator }),
    ).toBe(false);
  });
  expect(
    isMirroredFilter(DAY, {
      ...equalsFilter,
      operator: 'IN',
      comparator: ['2026-07-06', '07/07/2026 09:00:00'],
    }),
  ).toBe(false);
});

test('a sub-second engine declines an unreadable value too', () => {
  // What `second` resolution drops is a part no pattern in this file can see,
  // so an unreadable value is declined there for the same reason as at `day`.
  // The time-of-day gate does not apply: midnight says nothing about the
  // sub-second part.
  const SECOND = { ...ACTIVE, literal_resolution: 'second' as const };

  expect(
    isMirroredFilter(SECOND, {
      ...equalsFilter,
      comparator: '07/06/2026 10:08:11',
    }),
  ).toBe(false);
  expect(
    isMirroredFilter(SECOND, {
      ...equalsFilter,
      comparator: '2026-07-06 10:08:11',
    }),
  ).toBe(true);
});

test('a non-string comparator is left to the other gates', () => {
  // Matching the server's `datetime.fromisoformat` acceptance set in the browser
  // is not achievable, so both patterns here only ever fire on text. An
  // epoch-millisecond value is turned into engine SQL server-side, at the
  // engine's own resolution, so it mirrors whatever the column's resolution is.
  const DAY = { ...ACTIVE, literal_resolution: 'day' as const };

  expect(
    isMirroredFilter(DAY, { ...equalsFilter, comparator: 1704103691000 }),
  ).toBe(true);
});

test('a summary with no resolution, or full resolution, is unaffected', () => {
  // Every engine that compares the whole value, which is most of them.
  expect(
    isMirroredFilter(ACTIVE, {
      ...equalsFilter,
      comparator: '2024-01-01 10:08:11',
    }),
  ).toBe(true);
  expect(
    isMirroredFilter(
      { ...ACTIVE, literal_resolution: 'full' as const },
      { ...equalsFilter, comparator: '2024-01-01 10:08:11' },
    ),
  ).toBe(true);
  // Including the non-ISO text that loses its mirror at day resolution, where
  // the summary does not say the column is temporal: a text column compares
  // the string as typed, so there is nothing for the glyph to withhold.
  expect(
    isMirroredFilter(ACTIVE, {
      ...equalsFilter,
      comparator: '07/06/2026 10:08:11',
    }),
  ).toBe(true);
  expect(
    isMirroredFilter(
      { ...ACTIVE, literal_resolution: 'full' as const },
      { ...equalsFilter, comparator: '07/06/2026 10:08:11' },
    ),
  ).toBe(true);
});

test('an unreadable value on a timestamp column shows nothing', () => {
  // A TIMESTAMP and a text column both compare the whole value, so
  // `literal_resolution` reads `full` for both. On the TIMESTAMP the server
  // probes the instant a string denotes, and a non-ISO string has none, so it
  // declines -- the summary says which kind of column it is.
  const TIMESTAMP = {
    ...ACTIVE,
    literal_resolution: 'full' as const,
    mapped_column_is_temporal: true,
  };
  const TEXT = { ...TIMESTAMP, mapped_column_is_temporal: false };

  expect(
    isMirroredFilter(TIMESTAMP, {
      ...equalsFilter,
      comparator: '07/06/2026 10:08:11',
    }),
  ).toBe(false);
  expect(
    isMirroredFilter(TIMESTAMP, {
      ...equalsFilter,
      operator: '>=',
      comparator: '07/06/2026 10:08:11',
    }),
  ).toBe(false);
  expect(
    isMirroredFilter(TIMESTAMP, {
      ...equalsFilter,
      operator: 'IN',
      comparator: ['2026-07-06 10:08:11', '07/07/2026 09:00:00'],
    }),
  ).toBe(false);
  expect(
    isMirroredFilter(TIMESTAMP, {
      ...equalsFilter,
      comparator: '2026-07-06 10:08:11',
    }),
  ).toBe(true);
  expect(
    isMirroredFilter(TEXT, {
      ...equalsFilter,
      comparator: '07/06/2026 10:08:11',
    }),
  ).toBe(true);
});

test('a transform the database rejects shows nothing', () => {
  // `active` is a parse, and `no_such_fn(:value)` parses happily, so it was
  // active while the probe failed at query time and the mirror was dropped.
  // Promising a speed-up that never happens is the thing this glyph must not
  // do.
  const REFUSED = { ...ACTIVE, evaluable: false };

  const { container } = render(<PartitionPruningIndicator mapping={REFUSED} />);

  expect(container).toBeEmptyDOMElement();
  expect(isMirroredColumn(REFUSED, 'event_time')).toBe(false);
  expect(isMirroredFilter(REFUSED, equalsFilter)).toBe(false);
});

test('a mapping nothing has probed yet keeps the glyph', () => {
  // A cold cache is not a failure. Going quiet until some chart happens to run
  // would trade one wrong claim for another.
  const UNPROBED = { ...ACTIVE, evaluable: null };

  render(<PartitionPruningIndicator mapping={UNPROBED} />);

  expect(screen.getByTestId('partition-pruning-indicator')).toBeInTheDocument();
  expect(isMirroredFilter(UNPROBED, equalsFilter)).toBe(true);
});
