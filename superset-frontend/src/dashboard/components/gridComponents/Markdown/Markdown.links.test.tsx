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
import MarkdownConnected from './Markdown';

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

const configuredFilter = (id: string, cascadeParentIds: string[] = []) => ({
  id,
  filterType: 'filter_select',
  cascadeParentIds,
  targets: [{}],
  controlValues: {},
});

const linkTo = (masks: Record<string, { id: string; filterState: object }>) =>
  `/superset/dashboard/sales/?native_filters=${encodeURIComponent(
    rison.encode(masks),
  )}`;

const maskA = {
  id: 'NATIVE_FILTER-A',
  filterState: { value: ['new'] },
  extraFormData: { filters: [{ col: 'a', op: 'IN', val: ['new'] }] },
};
const sameDashboardHref = linkTo({ 'NATIVE_FILTER-A': maskA });

const setupLink = async (
  href: string,
  overrideProps: { editMode?: boolean } = {},
) => {
  const store = getMockStore({
    dashboardInfo: { id: 7, slug: 'sales' },
    nativeFilters: {
      filters: {
        'NATIVE_FILTER-A': configuredFilter('NATIVE_FILTER-A'),
        'NATIVE_FILTER-B': configuredFilter('NATIVE_FILTER-B'),
        'NATIVE_FILTER-C': configuredFilter('NATIVE_FILTER-C', [
          'NATIVE_FILTER-A',
        ]),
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

test('clears the dependents of a changed parent filter', async () => {
  const { store, link } = await setupLink(sameDashboardHref);
  fireEvent.click(link);
  const child = store.getState().dataMask['NATIVE_FILTER-C'];
  expect(child.filterState.value).toBeNull();
  expect(child.filterState.label).toBeUndefined();
  expect(child.extraFormData).toEqual({});
});

test('applies a dependent filter value that the link sets', async () => {
  const { store, link } = await setupLink(
    linkTo({
      'NATIVE_FILTER-A': maskA,
      'NATIVE_FILTER-C': {
        id: 'NATIVE_FILTER-C',
        filterState: { value: ['linked'] },
      },
    }),
  );
  fireEvent.click(link);
  const child = store.getState().dataMask['NATIVE_FILTER-C'];
  expect(child.filterState).toEqual({ value: ['linked'] });
  // The stale clause is dropped so the filter bar re-applies the new value.
  expect(child.extraFormData).toEqual({});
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
