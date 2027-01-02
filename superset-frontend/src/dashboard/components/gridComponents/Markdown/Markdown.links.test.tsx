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
import { act, render, screen, fireEvent } from 'spec/helpers/testing-library';
import rison from 'rison';
import { getMockStore } from 'spec/fixtures/mockStore';
import { dashboardLayout as mockLayout } from 'spec/fixtures/mockDashboardLayout';
import { subscribeCascadeReinit } from 'src/dashboard/components/nativeFilters/utils';
import { subscribeViewerFilterChange } from 'src/dashboard/util/sharedFilterStateHold';
import MarkdownConnected from './Markdown';
import * as isEmbeddedModule from 'src/dashboard/util/isEmbedded';

// spec/helpers/shim.tsx stubs the markdown pipeline with a raw-text echo;
// these tests need real rendered links.
jest.mock('react-markdown', () => jest.requireActual('react-markdown'));
jest.mock('rehype-raw', () => jest.requireActual('rehype-raw'));
jest.mock('rehype-sanitize', () => jest.requireActual('rehype-sanitize'));

const defaultProps = {
  id: 'id',
  parentId: 'parentId',
  depth: 2,
  parentComponent: mockLayout.present.ROW_ID,
  index: 0,
  editMode: false,
  availableColumnCount: 12,
  columnWidth: 50,
  onResizeStart: jest.fn(),
  onResize: jest.fn(),
  onResizeStop: jest.fn(),
  handleComponentDrop: jest.fn(),
  updateComponents: jest.fn(),
  deleteComponent: jest.fn(),
  logEvent: jest.fn(),
  addDangerToast: jest.fn(),
};

const configuredFilter = (
  id: string,
  cascadeParentIds: string[] = [],
  overrides: object = {},
) => ({
  id,
  filterType: 'filter_select',
  cascadeParentIds,
  targets: [{}],
  controlValues: {},
  ...overrides,
});

const linkTo = (masks: Record<string, unknown>) =>
  `/superset/dashboard/sales/?native_filters=${encodeURIComponent(
    rison.encode(masks),
  )}`;

const maskA = {
  id: 'NATIVE_FILTER-A',
  filterState: { value: ['new'] },
  extraFormData: { filters: [{ col: 'a', op: 'IN', val: ['new'] }] },
};
const maskC = {
  id: 'NATIVE_FILTER-C',
  filterState: { value: ['linked'] },
  extraFormData: { filters: [{ col: 'c', op: 'IN', val: ['linked'] }] },
};
const maskB = {
  id: 'NATIVE_FILTER-B',
  filterState: { value: ['b-new'] },
  extraFormData: { filters: [{ col: 'b', op: 'IN', val: ['b-new'] }] },
};
const sameDashboardHref = linkTo({ 'NATIVE_FILTER-A': maskA });

const setupLink = async (
  href: string,
  overrideProps: { editMode?: boolean } = {},
  hiddenFilterId?: string,
) => {
  const store = getMockStore({
    dashboardInfo: { id: 7, slug: 'sales' },
    nativeFilters: {
      filters: {
        'NATIVE_FILTER-A': configuredFilter(
          'NATIVE_FILTER-A',
          [],
          hiddenFilterId === 'NATIVE_FILTER-A'
            ? { type: 'NATIVE_FILTER', hidden: true }
            : {},
        ),
        'NATIVE_FILTER-B': configuredFilter('NATIVE_FILTER-B'),
        'NATIVE_FILTER-C': configuredFilter('NATIVE_FILTER-C', [
          'NATIVE_FILTER-A',
        ]),
        'NATIVE_FILTER-T': configuredFilter(
          'NATIVE_FILTER-T',
          ['NATIVE_FILTER-A'],
          { filterType: 'filter_time' },
        ),
        'NATIVE_FILTER-F': configuredFilter(
          'NATIVE_FILTER-F',
          ['NATIVE_FILTER-A'],
          { controlValues: { defaultToFirstItem: true } },
        ),
      },
    },
    dataMask: {
      'NATIVE_FILTER-A': { id: 'NATIVE_FILTER-A', filterState: {} },
      'NATIVE_FILTER-B': {
        id: 'NATIVE_FILTER-B',
        filterState: { value: ['keep'] },
      },
      'NATIVE_FILTER-C': {
        id: 'NATIVE_FILTER-C',
        filterState: { value: ['stale'], label: 'stale' },
        extraFormData: { filters: [{ col: 'c', op: 'IN', val: ['stale'] }] },
      },
      'NATIVE_FILTER-T': {
        id: 'NATIVE_FILTER-T',
        filterState: { value: 'Last week' },
        extraFormData: { time_range: 'Last week' },
      },
      'NATIVE_FILTER-F': {
        id: 'NATIVE_FILTER-F',
        filterState: { value: ['first'] },
        extraFormData: { filters: [{ col: 'f', op: 'IN', val: ['first'] }] },
      },
    },
  });
  const dispatchSpy = jest.spyOn(store, 'dispatch');
  const component = {
    ...mockLayout.present.MARKDOWN_ID,
    meta: { ...mockLayout.present.MARKDOWN_ID.meta, code: `[go](${href})` },
  };
  await act(async () => {
    render(
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      <MarkdownConnected
        {...(defaultProps as any)}
        component={component}
        {...overrideProps}
      />,
      { useDnd: true, store },
    );
    await new Promise(resolve => setTimeout(resolve, 0));
  });
  return { store, dispatchSpy, link: await screen.findByText('go') };
};

test('updates only the linked filters in place', async () => {
  const { store, dispatchSpy, link } = await setupLink(sameDashboardHref);
  const notPrevented = fireEvent.click(link);
  expect(notPrevented).toBe(false);
  expect(dispatchSpy).toHaveBeenCalledWith(
    expect.objectContaining({
      type: 'UPDATE_DATA_MASK',
      filterId: 'NATIVE_FILTER-A',
    }),
  );
  const { dataMask } = store.getState();
  expect(dataMask['NATIVE_FILTER-A'].filterState).toEqual({
    value: ['new'],
  });
  expect(dataMask['NATIVE_FILTER-B'].filterState).toEqual({
    value: ['keep'],
  });
});

test('a link cannot change a hidden filter for a viewer', async () => {
  window.featureFlags = { HIDDEN_NATIVE_FILTERS: true };
  const { store, dispatchSpy, link } = await setupLink(
    sameDashboardHref,
    {},
    'NATIVE_FILTER-A',
  );
  fireEvent.click(link);
  expect(dispatchSpy).not.toHaveBeenCalledWith(
    expect.objectContaining({
      type: 'UPDATE_DATA_MASK',
      filterId: 'NATIVE_FILTER-A',
    }),
  );
  expect(store.getState().dataMask['NATIVE_FILTER-A'].filterState).toEqual({});
  window.featureFlags = {};
});

test('a link whose only targets are hidden filters is stopped in place with a toast', async () => {
  window.featureFlags = { HIDDEN_NATIVE_FILTERS: true };
  const { dispatchSpy, link } = await setupLink(
    sameDashboardHref,
    {},
    'NATIVE_FILTER-A',
  );
  const notPrevented = fireEvent.click(link);
  expect(notPrevented).toBe(false);
  const toasts = dispatchSpy.mock.calls.filter(
    ([action]) => (action as { type?: string }).type === 'ADD_TOAST',
  );
  expect(toasts).toHaveLength(1);
  expect(
    (toasts[0][0] as unknown as { payload: { text: string } }).payload.text,
  ).toBe('This link changes filters set by the dashboard owner.');
  window.featureFlags = {};
});

test('a link with hidden and other filters applies the others in place', async () => {
  window.featureFlags = { HIDDEN_NATIVE_FILTERS: true };
  const { store, dispatchSpy, link } = await setupLink(
    linkTo({ 'NATIVE_FILTER-A': maskA, 'NATIVE_FILTER-B': maskB }),
    {},
    'NATIVE_FILTER-A',
  );
  const notPrevented = fireEvent.click(link);
  expect(notPrevented).toBe(false);
  expect(store.getState().dataMask['NATIVE_FILTER-B'].filterState).toEqual({
    value: ['b-new'],
  });
  expect(dispatchSpy).not.toHaveBeenCalledWith(
    expect.objectContaining({ filterId: 'NATIVE_FILTER-A' }),
  );
  window.featureFlags = {};
});

test('an embedded guest is never sent to a page load by a hidden-filter link', async () => {
  window.featureFlags = { HIDDEN_NATIVE_FILTERS: true };
  const embedded = jest
    .spyOn(isEmbeddedModule, 'isEmbedded')
    .mockReturnValue(true);
  // The visible entry has no extraFormData, which normally falls back to a
  // page load.
  const { link } = await setupLink(
    linkTo({
      'NATIVE_FILTER-A': maskA,
      'NATIVE_FILTER-B': { id: 'NATIVE_FILTER-B', filterState: {} },
    }),
    {},
    'NATIVE_FILTER-A',
  );
  expect(fireEvent.click(link)).toBe(false);
  embedded.mockRestore();
  window.featureFlags = {};
});

test('clears the dependents of a changed parent filter', async () => {
  const { store, link } = await setupLink(sameDashboardHref);
  fireEvent.click(link);
  const child = store.getState().dataMask['NATIVE_FILTER-C'];
  expect(child.filterState.value).toBeNull();
  expect(child.filterState.label).toBeUndefined();
  expect(child.extraFormData).toEqual({});
});

test('leaves a dependent time filter alone', async () => {
  const { store, link } = await setupLink(sameDashboardHref);
  fireEvent.click(link);
  expect(store.getState().dataMask['NATIVE_FILTER-T']).toEqual({
    id: 'NATIVE_FILTER-T',
    filterState: { value: 'Last week' },
    extraFormData: { time_range: 'Last week' },
  });
});

test('stages a defaultToFirstItem dependent as uninitialized', async () => {
  const { store, link } = await setupLink(sameDashboardHref);
  fireEvent.click(link);
  const child = store.getState().dataMask['NATIVE_FILTER-F'];
  expect(child.filterState.value).toBeUndefined();
  expect(child.extraFormData).toEqual({});
});

test('asks the filter bar to re-initialize the cleared dependents the link does not set', async () => {
  const listener = jest.fn();
  const unsubscribe = subscribeCascadeReinit(listener);
  const { link } = await setupLink(
    linkTo({
      'NATIVE_FILTER-A': maskA,
      'NATIVE_FILTER-C': maskC,
    }),
  );
  fireEvent.click(link);
  unsubscribe();
  expect(listener).toHaveBeenCalledTimes(1);
  expect(listener).toHaveBeenCalledWith(['NATIVE_FILTER-F']);
});

test('applies a dependent filter value that the link sets', async () => {
  const { store, link } = await setupLink(
    linkTo({
      'NATIVE_FILTER-A': maskA,
      'NATIVE_FILTER-C': maskC,
    }),
  );
  fireEvent.click(link);
  const child = store.getState().dataMask['NATIVE_FILTER-C'];
  expect(child.filterState).toEqual(maskC.filterState);
  expect(child.extraFormData).toEqual(maskC.extraFormData);
});

test('keeps dependents when the parent value is unchanged', async () => {
  const { store, link } = await setupLink(sameDashboardHref);
  fireEvent.click(link);
  store.dispatch({
    type: 'UPDATE_DATA_MASK',
    filterId: 'NATIVE_FILTER-C',
    dataMask: { filterState: { value: ['picked'] } },
  });
  fireEvent.click(link);
  expect(
    store.getState().dataMask['NATIVE_FILTER-C'].filterState.value,
  ).toEqual(['picked']);
});

test('ignores filter ids that this dashboard does not configure', async () => {
  const { store, link } = await setupLink(
    linkTo({
      'NATIVE_FILTER-A': maskA,
      'NATIVE_FILTER-GONE': {
        id: 'NATIVE_FILTER-GONE',
        filterState: { value: ['old'] },
      },
    }),
  );
  expect(fireEvent.click(link)).toBe(false);
  const { dataMask } = store.getState();
  expect(dataMask['NATIVE_FILTER-GONE']).toBeUndefined();
  expect(dataMask['NATIVE_FILTER-A'].filterState).toEqual({ value: ['new'] });
});

test('skips malformed entries and still applies the valid ones', async () => {
  const { store, link } = await setupLink(
    linkTo({
      'NATIVE_FILTER-B': null,
      'NATIVE_FILTER-C': 'not a mask',
      'NATIVE_FILTER-T': ['not', 'a', 'mask'],
      'NATIVE_FILTER-A': maskA,
    }),
  );
  expect(fireEvent.click(link)).toBe(false);
  const { dataMask } = store.getState();
  expect(dataMask['NATIVE_FILTER-A'].filterState).toEqual({ value: ['new'] });
  expect(dataMask['NATIVE_FILTER-B'].filterState).toEqual({ value: ['keep'] });
  expect(dataMask['NATIVE_FILTER-T'].filterState).toEqual({
    value: 'Last week',
  });
});

test('reads a legacy currentState link as filterState', async () => {
  const { store, link } = await setupLink(
    linkTo({
      'NATIVE_FILTER-B': {
        id: 'NATIVE_FILTER-B',
        currentState: { value: ['legacy'] },
        extraFormData: { filters: [{ col: 'b', op: 'IN', val: ['legacy'] }] },
      },
    }),
  );
  fireEvent.click(link);
  const mask = store.getState().dataMask['NATIVE_FILTER-B'];
  expect(mask.filterState).toEqual({ value: ['legacy'] });
  expect(mask).not.toHaveProperty('currentState');
});

test('replaces the applied mask with a full linked mask', async () => {
  const { store, link } = await setupLink(
    linkTo({
      'NATIVE_FILTER-F': {
        filterState: { value: ['other'] },
        extraFormData: { filters: [{ col: 'f', op: 'IN', val: ['other'] }] },
      },
    }),
  );
  store.dispatch({
    type: 'UPDATE_DATA_MASK',
    filterId: 'NATIVE_FILTER-F',
    dataMask: { ownState: { stale: true } },
  });
  expect(fireEvent.click(link)).toBe(false);
  expect(store.getState().dataMask['NATIVE_FILTER-F']).toEqual({
    id: 'NATIVE_FILTER-F',
    filterState: { value: ['other'] },
    extraFormData: { filters: [{ col: 'f', op: 'IN', val: ['other'] }] },
    ownState: {},
  });
});

test.each([
  ['only filterState', { filterState: { value: ['other'] } }],
  [
    'only extraFormData',
    { extraFormData: { filters: [{ col: 'f', op: 'IN', val: ['x'] }] } },
  ],
  ['a malformed filterState', { filterState: null, extraFormData: {} }],
  [
    'an empty extraFormData',
    { filterState: { value: ['other'] }, extraFormData: {} },
  ],
])('leaves a link carrying %s to page load', async (_name, mask) => {
  const { dispatchSpy, link } = await setupLink(
    linkTo({ 'NATIVE_FILTER-A': maskA, 'NATIVE_FILTER-F': mask }),
  );
  // Record whether the handler prevented the click, then stop jsdom from
  // attempting the navigation, which it does not implement.
  let prevented: boolean | undefined;
  window.addEventListener(
    'click',
    event => {
      prevented = event.defaultPrevented;
      event.preventDefault();
    },
    { once: true },
  );
  fireEvent.click(link);
  expect(prevented).toBe(false);
  expect(dispatchSpy).not.toHaveBeenCalledWith(
    expect.objectContaining({ type: 'UPDATE_DATA_MASK' }),
  );
});

test.each([
  ['another search param', `${sameDashboardHref}&standalone=1`],
  [
    'only skipped entries',
    linkTo({
      'NATIVE_FILTER-GONE': maskA,
      'NATIVE_FILTER-B': null,
    }),
  ],
])('leaves a link with %s to page load', async (_name, href) => {
  const { dispatchSpy, link } = await setupLink(href);
  let prevented: boolean | undefined;
  window.addEventListener(
    'click',
    event => {
      prevented = event.defaultPrevented;
      event.preventDefault();
    },
    { once: true },
  );
  fireEvent.click(link);
  expect(prevented).toBe(false);
  expect(dispatchSpy).not.toHaveBeenCalledWith(
    expect.objectContaining({ type: 'UPDATE_DATA_MASK' }),
  );
});

test('releases the shared filter key when it applies a link', async () => {
  const listener = jest.fn();
  const unsubscribe = subscribeViewerFilterChange(listener);
  const { link } = await setupLink(sameDashboardHref);
  fireEvent.click(link);
  unsubscribe();
  expect(listener).toHaveBeenCalledTimes(1);
});

test.each([
  ['a tab anchor', `${sameDashboardHref}#TAB-1`],
  ['an in-page anchor', '#section'],
])('leaves %s to the browser', async (_name, href) => {
  // A logged-out viewer's URL still carries native_filters, so an in-page
  // anchor resolves to a same-dashboard URL with native_filters.
  const previousUrl = window.location.href;
  window.history.pushState({}, '', sameDashboardHref);
  try {
    const { dispatchSpy, link } = await setupLink(href);
    expect(fireEvent.click(link)).toBe(true);
    expect(dispatchSpy).not.toHaveBeenCalledWith(
      expect.objectContaining({ type: 'UPDATE_DATA_MASK' }),
    );
  } finally {
    window.history.pushState({}, '', previousUrl);
  }
});

test('matches the dashboard by id as well as slug', async () => {
  const { link } = await setupLink(sameDashboardHref.replace('/sales/', '/7/'));
  expect(fireEvent.click(link)).toBe(false);
});

test.each([
  ['another dashboard', sameDashboardHref.replace('/sales/', '/other/')],
  ['an external site', `https://example.com${sameDashboardHref}`],
  ['no native_filters', '/superset/dashboard/sales/'],
])('keeps the default behavior for %s', async (_name, href) => {
  const { dispatchSpy, link } = await setupLink(href);
  link.addEventListener('click', e => e.preventDefault(), { once: true });
  fireEvent.click(link);
  expect(dispatchSpy).not.toHaveBeenCalledWith(
    expect.objectContaining({ type: 'UPDATE_DATA_MASK' }),
  );
});

test.each([
  ['ctrl', { ctrlKey: true }],
  ['meta', { metaKey: true }],
  ['shift', { shiftKey: true }],
  ['middle button', { button: 1 }],
])('keeps the default behavior for %s click', async (_name, init) => {
  const { dispatchSpy, link } = await setupLink(sameDashboardHref);
  link.addEventListener('click', e => e.preventDefault(), { once: true });
  fireEvent.click(link, init);
  expect(dispatchSpy).not.toHaveBeenCalledWith(
    expect.objectContaining({ type: 'UPDATE_DATA_MASK' }),
  );
});

test.each(['_blank', '_top', '_parent', 'reports'])(
  'keeps the default behavior for target=%s links',
  async target => {
    const { dispatchSpy, link } = await setupLink(sameDashboardHref);
    (link as HTMLAnchorElement).target = target;
    link.addEventListener('click', e => e.preventDefault(), { once: true });
    fireEvent.click(link);
    expect(dispatchSpy).not.toHaveBeenCalledWith(
      expect.objectContaining({ type: 'UPDATE_DATA_MASK' }),
    );
  },
);

test('updates filters in place for target=_self links', async () => {
  const { link } = await setupLink(sameDashboardHref);
  (link as HTMLAnchorElement).target = '_self';
  expect(fireEvent.click(link)).toBe(false);
});

test('keeps the default behavior in edit mode', async () => {
  const { dispatchSpy, link } = await setupLink(sameDashboardHref, {
    editMode: true,
  });
  link.addEventListener('click', e => e.preventDefault(), { once: true });
  fireEvent.click(link);
  expect(dispatchSpy).not.toHaveBeenCalledWith(
    expect.objectContaining({ type: 'UPDATE_DATA_MASK' }),
  );
});
