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
import { getExtensionsRegistry } from '@superset-ui/core';
import {
  fireEvent,
  render,
  screen,
  selectOption,
  userEvent,
  within,
} from 'spec/helpers/testing-library';
import type {
  ActivityRecord,
  SaveGroup,
  TimelineEntry,
  VersionedEntityType,
} from './types';
import { buildTimeline } from './grouping';
import { VERSION_HISTORY_TRIGGER_IDS } from './constants';
import type { UseVersionActivityResult } from './useVersionActivity';
import VersionHistoryPanel, {
  VersionHistoryPanelProps,
} from './VersionHistoryPanel';

const record = (overrides: Partial<ActivityRecord> = {}): ActivityRecord => ({
  version_uuid: 'v-1',
  entity_kind: 'chart',
  entity_uuid: 'e-1',
  entity_name: 'My chart',
  entity_deleted: false,
  entity_deletion_state: null,
  source: 'self',
  transaction_id: 10,
  action_kind: null,
  issued_at: '2025-12-05T17:18:00',
  changed_by: { id: 1, first_name: 'Ada', last_name: 'Lovelace' },
  kind: 'metric',
  operation: 'add',
  path: ['params', 'metrics', 'Revenue'],
  from_value: null,
  to_value: { label: 'Revenue' },
  summary: '',
  impact: null,
  ...overrides,
});

const group = (overrides: Partial<SaveGroup> = {}): SaveGroup => ({
  type: 'group',
  transactionId: 10,
  versionUuid: 'v-1',
  issuedAt: '2025-12-05T17:18:00',
  changedBy: { id: 1, first_name: 'Ada', last_name: 'Lovelace' },
  actionKind: null,
  records: [record()],
  ...overrides,
});

const activity = (
  timeline: TimelineEntry[],
  overrides: Partial<UseVersionActivityResult> = {},
): UseVersionActivityResult => ({
  records: [],
  timeline,
  // Mirrors the hook's default: the newest group of an unfiltered timeline.
  newestGroup:
    (timeline.find(entry => entry.type === 'group') as SaveGroup | undefined) ??
    null,
  currentVersionStatus: timeline.some(entry => entry.type === 'group')
    ? 'known'
    : 'empty',
  isListCurrent: true,
  count: timeline.length,
  isLoading: false,
  error: null,
  hasMore: false,
  truncated: false,
  loadMore: jest.fn(),
  refresh: jest.fn(),
  ...overrides,
});

const defaultProps = (
  timeline: TimelineEntry[],
  entityType: VersionedEntityType = 'chart',
): VersionHistoryPanelProps => ({
  entityType,
  activity: activity(timeline),
  include: 'all',
  // Explicit rather than relying on the default, which fails closed.
  canRestore: true,
  onIncludeChange: jest.fn(),
  searchTerm: '',
  onSearchChange: jest.fn(),
  previewedTransactionId: null,
  onClose: jest.fn(),
  onPreview: jest.fn(),
  onExitPreview: jest.fn(),
  onRestore: jest.fn(),
  onOpenAsNew: jest.fn(),
});

/** A pair of dashboard saves: the newest (current) and an older one. */
const dashboardPair = () => {
  const older = group({
    records: [record({ entity_kind: 'dashboard', kind: 'chart' })],
  });
  const newest = group({
    transactionId: 20,
    versionUuid: 'v-2',
    issuedAt: '2025-12-08T17:18:00',
    records: [
      record({
        entity_kind: 'dashboard',
        kind: 'chart',
        transaction_id: 20,
        issued_at: '2025-12-08T17:18:00',
      }),
    ],
  });
  return { newest, older };
};

test.each(['chart', 'dashboard'] as const)(
  'Escape closes %s version history and returns focus to the actions button',
  entityType => {
    const props = defaultProps([], entityType);
    render(
      <>
        <button type="button" id={VERSION_HISTORY_TRIGGER_IDS[entityType]}>
          Page actions
        </button>
        <VersionHistoryPanel {...props} focusCloseOnOpen />
      </>,
    );

    const close = screen.getByRole('button', { name: 'Close version history' });
    expect(close).toHaveFocus();

    fireEvent.keyDown(close, { key: 'Escape' });

    expect(props.onClose).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('button', { name: 'Page actions' })).toHaveFocus();
  },
);

test('preserves existing focus when history opens automatically', () => {
  render(<button type="button">Page actions</button>);
  const actions = screen.getByRole('button', { name: 'Page actions' });
  actions.focus();

  render(<VersionHistoryPanel {...defaultProps([])} />);

  expect(
    screen.getByRole('button', { name: 'Close version history' }),
  ).toBeVisible();
  expect(actions).toHaveFocus();
});

test('chart groups expand to show granular action rows', async () => {
  const props = defaultProps([group()]);
  render(<VersionHistoryPanel {...props} />);

  const header = screen.getByRole('button', {
    name: 'Dec 5, 2025, 12:18 PM',
  });
  expect(header).toHaveAttribute('aria-expanded', 'false');
  expect(
    screen.queryByText("Applied 'Revenue' metric"),
  ).not.toBeInTheDocument();

  await userEvent.click(header);
  expect(header).toHaveAttribute('aria-expanded', 'true');
  expect(screen.getByText("Applied 'Revenue' metric")).toBeInTheDocument();
});

test('long groups cap visible rows behind a show-more expander', async () => {
  const records = Array.from({ length: 12 }, (_, i) =>
    record({
      kind: 'field',
      operation: 'edit',
      path: ['params', `field_${i}`],
    }),
  );
  const props = defaultProps([group({ records })]);
  render(<VersionHistoryPanel {...props} />);

  await userEvent.click(
    screen.getByRole('button', { name: 'Dec 5, 2025, 12:18 PM' }),
  );
  expect(screen.getAllByTestId('version-history-action-row')).toHaveLength(10);

  await userEvent.click(
    screen.getByRole('button', { name: 'Show 2 more changes' }),
  );
  expect(screen.getAllByTestId('version-history-action-row')).toHaveLength(12);
});

// Dashboards share the chart container model:
// the save's date/time heads the group and expands to descriptive per-change
// rows — no compact "Filters"/"Edit mode" category headline.
test('dashboard groups head with the save date and expand to descriptive rows', async () => {
  const props = defaultProps(
    [
      group({
        records: [
          record({
            entity_kind: 'dashboard',
            kind: 'filter',
            path: ['json_metadata', 'native_filter_configuration', 'NATIVE_1'],
          }),
        ],
      }),
    ],
    'dashboard',
  );
  render(<VersionHistoryPanel {...props} />);

  const header = screen.getByRole('button', { name: 'Dec 5, 2025, 12:18 PM' });
  expect(header).toBeInTheDocument();
  expect(
    screen.queryByText("Added filter on 'Revenue'"),
  ).not.toBeInTheDocument();

  await userEvent.click(header);
  expect(screen.getByText("Added filter on 'Revenue'")).toBeInTheDocument();
});

test('a group without a versionUuid offers no kebab at all', async () => {
  // Restore and open-as-new both name a specific version; the container
  // handlers silently no-op on a null versionUuid, so offering the menu
  // reads as breakage. No kebab beats a dead menu.
  const versionless = group({ transactionId: 3, versionUuid: null });
  const props = defaultProps([versionless], 'dashboard');
  render(<VersionHistoryPanel {...props} />);

  expect(
    screen.queryByRole('button', { name: 'More actions' }),
  ).not.toBeInTheDocument();

  // Expanding the group must not surface per-row kebabs either.
  await userEvent.click(screen.getByText('Ada Lovelace', { exact: false }));
  expect(
    screen.queryByRole('button', { name: 'More actions' }),
  ).not.toBeInTheDocument();
});

test('the group kebab restores and forks the version', async () => {
  const { newest, older } = dashboardPair();
  const props = defaultProps([newest, older], 'dashboard');
  render(<VersionHistoryPanel {...props} />);

  // The newest save is the live one; act on the older save's kebab.
  const olderKebab = () =>
    screen.getAllByRole('button', { name: 'More actions' })[1];
  await userEvent.click(olderKebab());
  await userEvent.click(await screen.findByText('Restore this version'));
  expect(props.onRestore).toHaveBeenCalledWith(older);

  await userEvent.click(olderKebab());
  await userEvent.click(await screen.findByText('Open as new dashboard'));
  expect(props.onOpenAsNew).toHaveBeenCalledWith(older);
});

test('previewing a change row in an older dashboard group calls onPreview', async () => {
  const { newest, older } = dashboardPair();
  const props = defaultProps([newest, older], 'dashboard');
  render(<VersionHistoryPanel {...props} />);

  // Expand the older save (the newest is the live one), then click one of its
  // change rows: the row, not the header, drives the preview.
  await userEvent.click(
    screen.getByRole('button', { name: 'Dec 5, 2025, 12:18 PM' }),
  );
  await userEvent.click(screen.getByTestId('version-history-action-row'));
  expect(props.onPreview).toHaveBeenCalledWith(older);
});

test('an active search never treats the newest match as the live version', async () => {
  // The search filtered out the true newest save; the visible newest match
  // is an older version and keeps the actions of a historical save.
  const trueNewest = group({ transactionId: 99, versionUuid: 'v-99' });
  const olderMatch = group({ transactionId: 5, versionUuid: 'v-5' });
  const props = defaultProps([olderMatch]);
  props.searchTerm = 'rename';
  props.activity = activity([olderMatch], { newestGroup: trueNewest });
  render(<VersionHistoryPanel {...props} />);

  await userEvent.click(screen.getByRole('button', { name: 'More actions' }));
  expect(await screen.findByText('Restore this version')).toBeInTheDocument();
});

test('the live save is a dated row without a Current tag, still not restorable', async () => {
  // The design marks the current state only in the "Current version"
  // section; a "Current" tag on the newest dated row duplicated it. The
  // newest save is still the live state: no restore, only Open as new.
  const { newest, older } = dashboardPair();
  const props = defaultProps([newest, older], 'dashboard');
  render(<VersionHistoryPanel {...props} />);

  expect(screen.queryByText('Current')).not.toBeInTheDocument();
  const groups = screen.getAllByTestId('version-history-save-group');
  expect(groups).toHaveLength(2);
  expect(within(groups[0]).getByText('Latest save')).toBeVisible();
  expect(within(groups[1]).queryByText('Latest save')).not.toBeInTheDocument();
  await userEvent.click(
    screen.getAllByRole('button', { name: 'More actions' })[0],
  );
  expect(await screen.findByText('Open as new dashboard')).toBeInTheDocument();
  expect(screen.queryByText('Restore this version')).not.toBeInTheDocument();
});

test('with a Current version section, it alone marks the current state', async () => {
  const { newest, older } = dashboardPair();
  const props = defaultProps([newest, older], 'dashboard');
  const groupBackgrounds = () =>
    screen
      .getAllByTestId('version-history-save-group')
      .map(el => getComputedStyle(el).backgroundColor);

  const { rerender } = render(<VersionHistoryPanel {...props} />);
  const [activeBg, restingBg] = groupBackgrounds();
  expect(activeBg).not.toBe(restingBg);
  const currentHeader = screen.getByRole('button', { current: true });
  currentHeader.focus();
  expect(currentHeader).toHaveFocus();
  expect(currentHeader).toHaveAttribute('tabindex', '0');
  expect(
    screen.getAllByTestId('version-history-save-group')[0],
  ).not.toHaveAttribute('aria-current');

  // Unsaved edits show the section; the live dated row is no longer lit.
  const sessionEntries = [
    {
      label: 'Unsaved dashboard edits',
      controlName: 'dashboard',
      ts: 0,
      user: null,
    },
  ];
  rerender(<VersionHistoryPanel {...props} sessionEntries={sessionEntries} />);
  expect(
    screen.getByRole('button', { name: 'Current version' }),
  ).toBeInTheDocument();
  expect(groupBackgrounds()).toEqual([restingBg, restingBg]);
  expect(screen.queryByText('Current')).not.toBeInTheDocument();
  expect(screen.getByText('Latest save')).toBeVisible();
  expect(
    screen.queryByRole('button', { current: true }),
  ).not.toBeInTheDocument();
  expect(
    screen
      .getAllByTestId('version-history-save-group')
      .filter(el => el.hasAttribute('aria-current')),
  ).toHaveLength(0);

  // A preview still moves the single highlight to the previewed save.
  rerender(
    <VersionHistoryPanel
      {...props}
      sessionEntries={sessionEntries}
      previewedTransactionId={older.transactionId}
    />,
  );
  expect(groupBackgrounds()).toEqual([restingBg, activeBg]);
});

test('previewing a change row in the current version exits an active preview', async () => {
  const { newest, older } = dashboardPair();
  const props = defaultProps([newest, older], 'dashboard');
  props.previewedTransactionId = older.transactionId;
  render(<VersionHistoryPanel {...props} />);

  // Expand the current (newest) save and click a change row: the live version
  // has nothing to preview, so it exits the active preview instead.
  await userEvent.click(
    screen.getByRole('button', { name: 'Dec 8, 2025, 12:18 PM' }),
  );
  await userEvent.click(screen.getByTestId('version-history-action-row'));
  expect(props.onPreview).not.toHaveBeenCalled();
  expect(props.onExitPreview).toHaveBeenCalled();
});

test('the current version kebab omits restore but keeps open as new', async () => {
  const { newest, older } = dashboardPair();
  const props = defaultProps([newest, older], 'dashboard');
  render(<VersionHistoryPanel {...props} />);

  await userEvent.click(
    screen.getAllByRole('button', { name: 'More actions' })[0],
  );
  expect(await screen.findByText('Open as new dashboard')).toBeInTheDocument();
  expect(screen.queryByText('Restore this version')).not.toBeInTheDocument();
});

test('an unavailable current-version probe explains and withholds restore', async () => {
  const { newest, older } = dashboardPair();
  const props = defaultProps([newest, older], 'dashboard');
  props.activity = activity([newest, older], {
    newestGroup: null,
    currentVersionStatus: 'unavailable',
  });
  render(<VersionHistoryPanel {...props} />);
  expect(
    screen.queryAllByRole('button', { name: 'Preview this version' }),
  ).toHaveLength(0);

  expect(
    screen.getByText(
      'The current version could not be identified. Restore is temporarily unavailable.',
    ),
  ).toBeInTheDocument();

  await userEvent.click(
    screen.getAllByRole('button', { name: 'More actions' })[1],
  );
  expect(await screen.findByText('Open as new dashboard')).toBeInTheDocument();
  expect(screen.queryByText('Restore this version')).not.toBeInTheDocument();
});

test.each<VersionedEntityType>(['chart', 'dashboard'])(
  '%s starting snapshot remains previewable when the current-version probe fails',
  async entityType => {
    const starting = group({ records: [], creationKind: 'pre_tracking' });
    const props = defaultProps([starting], entityType);
    props.activity = activity([starting], {
      newestGroup: null,
      currentVersionStatus: 'unavailable',
    });
    render(<VersionHistoryPanel {...props} />);

    expect(
      screen.getByText(
        'The current version could not be identified. Restore is temporarily unavailable.',
      ),
    ).toBeInTheDocument();
    await userEvent.click(
      screen.getByRole('button', { name: 'Preview this version' }),
    );
    expect(props.onPreview).toHaveBeenCalledWith(starting);
    await userEvent.click(screen.getByRole('button', { name: 'More actions' }));
    expect(
      await screen.findByText(`Open as new ${entityType}`),
    ).toBeInTheDocument();
    expect(screen.queryByText('Restore this version')).not.toBeInTheDocument();
    expect(props.onRestore).not.toHaveBeenCalled();
  },
);

test('a loading current-version probe withholds restore without an error', async () => {
  const { newest, older } = dashboardPair();
  const props = defaultProps([newest, older], 'dashboard');
  props.activity = activity([newest, older], {
    newestGroup: null,
    currentVersionStatus: 'loading',
  });
  render(<VersionHistoryPanel {...props} />);
  expect(
    screen.queryAllByRole('button', { name: 'Preview this version' }),
  ).toHaveLength(0);

  expect(
    screen.queryByText(/current version could not be identified/i),
  ).not.toBeInTheDocument();
  await userEvent.click(
    screen.getAllByRole('button', { name: 'More actions' })[1],
  );
  expect(screen.queryByText('Restore this version')).not.toBeInTheDocument();
});

test('a list that failed to reload explains and withholds restore', async () => {
  const { newest, older } = dashboardPair();
  const props = defaultProps([newest, older], 'dashboard');
  props.activity = activity([newest, older], {
    isListCurrent: false,
    error: 'Server error',
  });
  render(<VersionHistoryPanel {...props} />);

  expect(screen.getByText('Server error')).toBeInTheDocument();
  expect(
    screen.getByText(
      'The version list could not be reloaded, so Restore is unavailable.',
    ),
  ).toBeInTheDocument();
  await userEvent.click(
    screen.getAllByRole('button', { name: 'More actions' })[1],
  );
  expect(await screen.findByText('Open as new dashboard')).toBeInTheDocument();
  expect(screen.queryByText('Restore this version')).not.toBeInTheDocument();
});

test('Retry reloads a list that failed to reload and keeps the preview', async () => {
  const { newest, older } = dashboardPair();
  const props = defaultProps([newest, older], 'dashboard');
  props.previewedTransactionId = older.transactionId;
  props.activity = activity([newest, older], {
    isListCurrent: false,
    error: 'Server error',
  });
  render(<VersionHistoryPanel {...props} />);

  await userEvent.click(screen.getByRole('button', { name: 'Retry' }));

  expect(props.activity.refresh).toHaveBeenCalledTimes(1);
  expect(props.onExitPreview).not.toHaveBeenCalled();
  expect(props.onClose).not.toHaveBeenCalled();
});

test('Retry keeps keyboard focus while the retry runs and after it fails', async () => {
  const { newest, older } = dashboardPair();
  const props = defaultProps([newest, older], 'dashboard');
  const failed = activity([newest, older], {
    isListCurrent: false,
    error: 'Server error',
  });
  const { rerender } = render(
    <VersionHistoryPanel {...props} activity={failed} />,
  );

  const retry = screen.getByRole('button', { name: 'Retry' });
  retry.focus();
  await userEvent.keyboard('{Enter}');
  expect(failed.refresh).toHaveBeenCalledTimes(1);

  // refresh() puts the probe and the list back in flight.
  rerender(
    <VersionHistoryPanel
      {...props}
      activity={activity([newest, older], {
        isListCurrent: false,
        isLoading: true,
        newestGroup: null,
        currentVersionStatus: 'loading',
        refresh: failed.refresh,
      })}
    />,
  );
  const busyRetry = screen.getByRole('button', { name: /Retry/ });
  expect(busyRetry).toHaveFocus();
  expect(busyRetry).toHaveAttribute('aria-busy', 'true');

  rerender(
    <VersionHistoryPanel
      {...props}
      activity={{ ...failed, error: 'Server error again' }}
    />,
  );
  expect(screen.getByRole('button', { name: 'Retry' })).toHaveFocus();
  expect(screen.getByRole('button', { name: 'Retry' })).not.toHaveAttribute(
    'aria-busy',
    'true',
  );
});

test('a successful Retry moves focus to the version list', async () => {
  const { newest, older } = dashboardPair();
  const props = defaultProps([newest, older], 'dashboard');
  const failed = activity([newest, older], {
    isListCurrent: false,
    error: 'Server error',
  });
  const { rerender } = render(
    <VersionHistoryPanel {...props} activity={failed} />,
  );

  screen.getByRole('button', { name: 'Retry' }).focus();
  await userEvent.keyboard('{Enter}');
  rerender(
    <VersionHistoryPanel
      {...props}
      activity={activity([newest, older], {
        isListCurrent: false,
        isLoading: true,
        newestGroup: null,
        currentVersionStatus: 'loading',
      })}
    />,
  );
  rerender(
    <VersionHistoryPanel {...props} activity={activity([newest, older])} />,
  );

  expect(
    screen.queryByText(/version list could not be reloaded/i),
  ).not.toBeInTheDocument();
  expect(screen.getByTestId('version-history-list')).toHaveFocus();
});

test('a list still reloading withholds restore without a warning', async () => {
  const { newest, older } = dashboardPair();
  const props = defaultProps([newest, older], 'dashboard');
  props.activity = activity([newest, older], {
    isListCurrent: false,
    isLoading: true,
  });
  render(<VersionHistoryPanel {...props} />);

  expect(
    screen.queryByText(/version list could not be reloaded/i),
  ).not.toBeInTheDocument();
  await userEvent.click(
    screen.getAllByRole('button', { name: 'More actions' })[1],
  );
  expect(await screen.findByText('Open as new dashboard')).toBeInTheDocument();
  expect(screen.queryByText('Restore this version')).not.toBeInTheDocument();
});

test('a failed "Load more" keeps restore on the loaded versions', async () => {
  const { newest, older } = dashboardPair();
  const props = defaultProps([newest, older], 'dashboard');
  props.activity = activity([newest, older], {
    hasMore: true,
    error: 'Server error',
  });
  render(<VersionHistoryPanel {...props} />);

  await userEvent.click(
    screen.getAllByRole('button', { name: 'More actions' })[1],
  );
  expect(await screen.findByText('Restore this version')).toBeInTheDocument();
  expect(
    screen.queryByText(/version list could not be reloaded/i),
  ).not.toBeInTheDocument();
});

test('header preview follows current-version probe transitions', () => {
  const { newest, older } = dashboardPair();
  const props = defaultProps([newest, older], 'dashboard');
  const { rerender } = render(
    <VersionHistoryPanel
      {...props}
      activity={activity([newest, older], {
        newestGroup: null,
        currentVersionStatus: 'loading',
      })}
    />,
  );
  expect(
    screen.queryAllByRole('button', { name: 'Preview this version' }),
  ).toHaveLength(0);
  rerender(<VersionHistoryPanel {...props} />);
  expect(
    screen.getAllByRole('button', { name: 'Preview this version' }),
  ).toHaveLength(1);
  rerender(
    <VersionHistoryPanel
      {...props}
      activity={activity([newest, older], {
        newestGroup: null,
        currentVersionStatus: 'unavailable',
      })}
    />,
  );
  expect(
    screen.queryAllByRole('button', { name: 'Preview this version' }),
  ).toHaveLength(0);
});

// Search is server-side: the panel forwards the term to the container, which
// debounces it and refetches; the panel renders whatever matches come back.
test('typing in the search box forwards the term to the container', async () => {
  const props = defaultProps([group()]);
  render(<VersionHistoryPanel {...props} />);

  await userEvent.type(
    screen.getByRole('textbox', { name: 'Search actions' }),
    'z',
  );
  expect(props.onSearchChange).toHaveBeenCalledWith('z');
});

test('an empty result while searching reports no matches', () => {
  const props = defaultProps([]);
  props.searchTerm = 'zzz';
  render(<VersionHistoryPanel {...props} />);

  expect(screen.getByText('No actions found')).toBeInTheDocument();
  expect(screen.getByText('Try a different search term')).toBeInTheDocument();
});

test('the include filter calls back with the selected scope', async () => {
  const props = defaultProps([group()]);
  render(<VersionHistoryPanel {...props} />);

  await selectOption('Related items only', 'Filter version history');
  expect(props.onIncludeChange).toHaveBeenCalledWith('related');
});

test.each([
  ['chart', 'This chart only'],
  ['dashboard', 'This dashboard only'],
] as const)(
  'the %s panel stacks search and scope filter, each on a full-width row',
  (entityType, selfScopeLabel) => {
    // Half of the 320px panel is too narrow for the scope labels in the
    // control and in its option list (the list matches the control's
    // width). jsdom has no layout, so this pins the stacking that gives each
    // control the full row; truncation itself is checked visually.
    const props = defaultProps([group()], entityType);
    props.include = 'self';
    render(<VersionHistoryPanel {...props} />);

    const controls = screen.getByTestId('version-history-controls');
    expect(controls).toContainElement(
      screen.getByRole('textbox', { name: 'Search actions' }),
    );
    expect(controls).toContainElement(
      screen.getByRole('combobox', { name: /^Filter version history(: |$)/ }),
    );
    expect(controls).toHaveStyleRule('flex-direction', 'column');
    expect(controls).toHaveStyleRule('align-items', 'stretch');
    expect(within(controls).getByTitle(selfScopeLabel)).toBeInTheDocument();
  },
);

test('an empty timeline shows the no-history empty state', () => {
  const props = defaultProps([]);
  render(<VersionHistoryPanel {...props} />);
  expect(screen.getByText('No history yet')).toBeInTheDocument();
  expect(
    screen.getByText('Saved changes will appear here'),
  ).toBeInTheDocument();
});

const relatedEntry = (overrides: Partial<ActivityRecord>): TimelineEntry => {
  const relatedRecord = record({ source: 'related', ...overrides });
  return { type: 'related', record: relatedRecord, records: [relatedRecord] };
};

test('related rows link to the entity unless it was deleted', () => {
  const props = defaultProps([
    relatedEntry({
      entity_kind: 'dataset',
      entity_name: 'Sales',
      entity_uuid: 'ds-1',
      transaction_id: 11,
      summary: 'Dataset updated: Sales',
    }),
    relatedEntry({
      entity_kind: 'chart',
      entity_name: 'Trend',
      entity_uuid: 'c-2',
      entity_deleted: true,
      transaction_id: 12,
      summary: 'Chart updated: Trend',
    }),
  ]);
  props.onOpenRelated = jest.fn();
  render(<VersionHistoryPanel {...props} />);

  expect(screen.getByRole('button', { name: 'Sales' })).toBeInTheDocument();
  expect(
    screen.queryByRole('button', { name: 'Trend' }),
  ).not.toBeInTheDocument();
  expect(screen.getByText(/\(deleted\)/)).toBeInTheDocument();
});

test('a related row spanning several kinds of change gets a neutral linked headline', () => {
  // Server order: newest sequence first, so the metric record leads.
  const sales = {
    source: 'related' as const,
    entity_kind: 'dataset' as const,
    entity_name: 'Sales',
    entity_uuid: 'ds-1',
    transaction_id: 40,
  };
  const props = defaultProps(
    buildTimeline([
      record({
        ...sales,
        kind: 'metric',
        summary: 'Dataset metric changed: Sales',
      }),
      record({
        ...sales,
        kind: 'column',
        summary: 'Dataset column changed: Sales',
      }),
      record({ ...sales, kind: 'field', summary: 'Dataset updated: Sales' }),
    ]),
  );
  props.onOpenRelated = jest.fn();
  render(<VersionHistoryPanel {...props} />);

  expect(screen.getByRole('button', { name: 'Sales' })).toBeInTheDocument();
  expect(screen.getByText(/Dataset updated:/)).toBeInTheDocument();
  expect(screen.queryByText(/metric changed/)).not.toBeInTheDocument();
});

test('same-transaction related cascades roll up into one pluralized row', async () => {
  const timeline = buildTimeline(
    Array.from({ length: 10 }, (_, i) =>
      record({
        source: 'related',
        entity_kind: 'chart',
        entity_uuid: `c-${i}`,
        entity_name: `Chart ${i}`,
        transaction_id: 30,
        summary: `Chart updated: Chart ${i}`,
      }),
    ),
  );
  const props = defaultProps(timeline);
  render(<VersionHistoryPanel {...props} />);

  expect(screen.getAllByTestId('version-history-related-row')).toHaveLength(1);
  const headline = screen.getByText('10 charts updated');

  // The rolled-up entity names are listed in a tooltip.
  await userEvent.hover(headline);
  expect(await screen.findByText('Chart 7')).toBeInTheDocument();
});

test('a clipped history says so once the last page is reached', () => {
  const props = defaultProps([group()]);
  props.activity = activity([group()], { hasMore: false, truncated: true });
  render(<VersionHistoryPanel {...props} />);

  expect(
    screen.getByText(/Older history exists but is beyond/),
  ).toBeInTheDocument();
});

test('a complete history shows no truncation notice', () => {
  const props = defaultProps([group()]);
  render(<VersionHistoryPanel {...props} />);

  expect(
    screen.queryByText(/Older history exists but is beyond/),
  ).not.toBeInTheDocument();
});

test('load more requests the next page', async () => {
  const loadMore = jest.fn();
  const props = defaultProps([group()]);
  props.activity = activity([group()], { hasMore: true, loadMore });
  render(<VersionHistoryPanel {...props} />);

  await userEvent.click(screen.getByRole('button', { name: 'Load more' }));
  expect(loadMore).toHaveBeenCalled();
});

test('a restore at the head of the timeline surfaces a notice', async () => {
  const props = defaultProps([
    group({
      transactionId: 20,
      actionKind: 'restore',
      issuedAt: '2025-12-08T17:18:00',
    }),
    group(),
  ]);
  render(<VersionHistoryPanel {...props} />);

  await userEvent.click(
    screen.getByRole('button', { name: 'Current version' }),
  );
  expect(
    screen.getByText('Restored version · Dec 8, 2025, 12:18 PM'),
  ).toBeInTheDocument();
});

test('the close button dismisses the panel', async () => {
  const props = defaultProps([group()]);
  render(<VersionHistoryPanel {...props} />);
  await userEvent.click(
    screen.getByRole('button', { name: 'Close version history' }),
  );
  expect(props.onClose).toHaveBeenCalled();
});

test('exactly one group is highlighted: the previewed one while previewing, else the current one', () => {
  const { newest, older } = dashboardPair();
  const props = defaultProps([newest, older], 'dashboard');
  const groupBackgrounds = () =>
    screen
      .getAllByTestId('version-history-save-group')
      .map(el => getComputedStyle(el).backgroundColor);

  const { rerender } = render(<VersionHistoryPanel {...props} />);

  // At rest: the current (newest, first) group carries the treatment alone.
  const [activeBg, restingBg] = groupBackgrounds();
  expect(activeBg).not.toBe(restingBg);

  // Previewing the older group moves the single highlight there — the
  // current group must NOT stay lit (the double-highlight regression).
  rerender(
    <VersionHistoryPanel
      {...props}
      previewedTransactionId={older.transactionId}
    />,
  );
  expect(groupBackgrounds()).toEqual([restingBg, activeBg]);

  // Closing the preview returns the single highlight to the current group.
  rerender(<VersionHistoryPanel {...props} previewedTransactionId={null} />);
  expect(groupBackgrounds()).toEqual([activeBg, restingBg]);
});

const footerRegistry = getExtensionsRegistry();

afterEach(() => {
  footerRegistry.set('versionHistory.panel.footer', undefined);
});

test.each(['chart', 'dashboard'] as const)(
  'renders the optional footer after empty %s history',
  entityType => {
    footerRegistry.set(
      'versionHistory.panel.footer',
      ({ entityType: kind }) => (
        <div role="note">Extra {kind} history information</div>
      ),
    );
    render(<VersionHistoryPanel {...defaultProps([], entityType)} />);
    const empty = screen.getByText('No history yet');
    const footer = screen.getByRole('note');
    expect(footer).toHaveTextContent(`Extra ${entityType} history information`);
    expect(
      empty.compareDocumentPosition(footer) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  },
);

test('renders the optional footer below history pagination', () => {
  footerRegistry.set('versionHistory.panel.footer', () => (
    <div role="note">Extra history information</div>
  ));
  const props = defaultProps([group()]);
  props.activity.hasMore = true;
  render(<VersionHistoryPanel {...props} />);
  const more = screen.getByRole('button', { name: 'Load more' });
  expect(
    more.compareDocumentPosition(screen.getByRole('note')) &
      Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
});

test('keeps the empty history visible when a footer extension throws', () => {
  footerRegistry.set('versionHistory.panel.footer', () => {
    throw new Error('Footer failed');
  });
  render(<VersionHistoryPanel {...defaultProps([])} />);
  expect(screen.getByText('No history yet')).toBeInTheDocument();
});

test('leaves the panel unchanged when no footer is registered', () => {
  footerRegistry.set('versionHistory.panel.footer', undefined);
  render(<VersionHistoryPanel {...defaultProps([])} />);
  expect(screen.getByText('No history yet')).toBeInTheDocument();
  expect(screen.queryByRole('note')).not.toBeInTheDocument();
});

test('an archive-only dashboard shows activity without a fabricated content version', () => {
  const timeline = buildTimeline([
    record({
      source: 'related',
      kind: '__archive__',
      operation: 'announce',
      version_uuid: null,
      entity_deletion_state: 'soft_deleted',
      path: null,
      to_value: null,
    }),
  ]);
  render(<VersionHistoryPanel {...defaultProps(timeline, 'dashboard')} />);
  expect(screen.getByText('Chart archived: My chart')).toBeInTheDocument();
  expect(screen.queryByText('No history yet')).not.toBeInTheDocument();
  expect(screen.queryByText('Original version')).not.toBeInTheDocument();
  expect(screen.queryByText('Restore this version')).not.toBeInTheDocument();
  expect(screen.queryByText('Preview')).not.toBeInTheDocument();
});
