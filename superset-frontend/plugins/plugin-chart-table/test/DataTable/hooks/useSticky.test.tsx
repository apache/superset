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
import { useCallback } from 'react';
import { useTable, Column } from 'react-table';
import { act, render } from '@superset-ui/core/spec';
import useSticky from '../../../src/DataTable/hooks/useSticky';

// A value distinguishable from any real scrollbar width, so the width
// assertions below can detect whether header/footer's wrapper width was
// computed by subtracting this JS-measured probe from `maxWidth` (the old,
// removed `maxWidth - scrollBarSize` behavior) rather than always being the
// unconditional `maxWidth` the fix uses. If that subtraction is ever
// reintroduced, header/footer's `style.width` would read
// `${MAX_WIDTH - MOCKED_SCROLLBAR_PROBE_SIZE}px`, an unmistakably wrong
// value given how large this mock is.
const MOCKED_SCROLLBAR_PROBE_SIZE = 42;

jest.mock('../../../src/DataTable/utils/getScrollBarSize', () => ({
  __esModule: true,
  CUSTOM_SCROLLBAR_SIZE: 8,
  default: () => 0,
  getCustomScrollBarSize: () => MOCKED_SCROLLBAR_PROBE_SIZE,
}));

const MAX_WIDTH = 300;
const MAX_HEIGHT = 120; // small enough that the mocked content forces a vertical scroll

const TOTAL_HEADER_HEIGHT = 30;
const TOTAL_FOOTER_HEIGHT = 30;
// Larger than `MAX_HEIGHT - TOTAL_HEADER_HEIGHT - TOTAL_FOOTER_HEIGHT`, so the
// sticky layout effect computes `hasVerticalScroll: true`.
const FULL_TABLE_HEIGHT = 400;

// An element inside a `display: none` subtree (an inactive dashboard tab,
// for instance) generates no box at all, so every measurement of it reads
// zero. jsdom does no layout, so the fake has to model that itself.
function isInHiddenSubtree(el: HTMLElement) {
  for (let node: HTMLElement | null = el; node; node = node.parentElement) {
    if (node.style?.display === 'none') return true;
  }
  return false;
}

function mockMeasurements(fullTableHeight = FULL_TABLE_HEIGHT, thWidth = 60) {
  jest
    .spyOn(HTMLElement.prototype, 'clientHeight', 'get')
    .mockImplementation(function mockClientHeight(this: HTMLElement) {
      if (isInHiddenSubtree(this)) return 0;
      if (this.tagName === 'THEAD') return TOTAL_HEADER_HEIGHT;
      if (this.tagName === 'TFOOT') return TOTAL_FOOTER_HEIGHT;
      if (this.tagName === 'TABLE') return fullTableHeight;
      return 0;
    });
  jest
    .spyOn(HTMLElement.prototype, 'getBoundingClientRect')
    .mockImplementation(function mockRect(this: HTMLElement) {
      const width =
        this.tagName === 'TH' && !isInHiddenSubtree(this) ? thWidth : 0;
      return {
        width,
        height: 0,
        top: 0,
        left: 0,
        right: width,
        bottom: 0,
        x: 0,
        y: 0,
        toJSON: () => {},
      } as DOMRect;
    });
}

type Row = { category: string; amount: string };

const columns: Column<Row>[] = [
  { Header: 'Category', accessor: 'category' },
  { Header: 'SUM(amount)', accessor: 'amount' },
];

const data: Row[] = Array.from({ length: 8 }, (_, i) => ({
  category: `Category ${i}`,
  amount: `${1234567.891234 + i}`,
}));

function StickyTableHarness({ withImage = false }: { withImage?: boolean }) {
  const getTableSize = useCallback(
    () => ({ width: MAX_WIDTH, height: MAX_HEIGHT }),
    [],
  );
  const { getTableProps, headerGroups, rows, prepareRow, wrapStickyTable } =
    useTable<Row>(
      {
        columns,
        data,
        getTableSize,
      },
      useSticky,
    );

  const renderTable = () => (
    <table {...getTableProps()}>
      <thead>
        {headerGroups.map(hg => (
          <tr {...hg.getHeaderGroupProps()} key={hg.id}>
            {hg.headers.map(col => (
              <th {...col.getHeaderProps()} key={col.id}>
                {col.render('Header')}
              </th>
            ))}
          </tr>
        ))}
      </thead>
      <tbody>
        {rows.map(row => {
          prepareRow(row);
          return (
            <tr {...row.getRowProps()} key={row.id}>
              {row.cells.map(cell => (
                <td {...cell.getCellProps()} key={cell.column.id}>
                  {withImage &&
                  row.index === 0 &&
                  cell.column.id === 'category' ? (
                    <img alt="" src="logo.svg" />
                  ) : (
                    cell.render('Cell')
                  )}
                </td>
              ))}
            </tr>
          );
        })}
      </tbody>
      <tfoot>
        <tr key="footer">
          <th>Summary</th>
          <td>
            <strong>14814904.694808</strong>
          </td>
        </tr>
      </tfoot>
    </table>
  );

  return <div data-test="sticky-root">{wrapStickyTable(renderTable)}</div>;
}

test('sticky header/footer width matches the body, independent of the scrollbar-size probe', () => {
  mockMeasurements();

  const { container } = render(<StickyTableHarness />);

  const root = container.querySelector('[data-test="sticky-root"] > div');
  expect(root).not.toBeNull();
  const [headerDiv, bodyDiv, footerDiv] = Array.from(
    root!.children,
  ) as HTMLDivElement[];

  expect(bodyDiv.style.width).toBe(`${MAX_WIDTH}px`);

  // This is the load-bearing assertion for the reported bug. Before the fix
  // these read `${MAX_WIDTH - MOCKED_SCROLLBAR_PROBE_SIZE}px` (258px) --
  // genuinely narrower than the body, from a real CSS `width` subtraction
  // (`maxWidth - scrollBarSize`), not just a smaller reported `clientWidth`.
  // A wrapper that's actually narrower than the shared, fixed-layout
  // colgroup it has to display gets genuinely clipped by its own
  // `overflow: hidden` (verified with real hit-testing in a real browser --
  // this is not true of the `scrollbarGutter` assertions below). The fix
  // makes header/footer always exactly `maxWidth`, which the colgroup
  // (bounded by the sizer's `clientWidth`, itself bounded by `maxWidth`)
  // can never exceed.
  expect(headerDiv.style.width).toBe(`${MAX_WIDTH}px`);
  expect(footerDiv.style.width).toBe(`${MAX_WIDTH}px`);

  // Secondary, not itself load-bearing for preventing clipping: real
  // hit-testing shows `scrollbar-gutter` on an `overflow: hidden` box
  // changes what `clientWidth` reports without moving where it actually
  // clips, so this doesn't guard against the reported bug by itself. It's
  // asserted because header/footer's reported `clientWidth` still needs to
  // match body's `clientWidth` for their programmatically
  // synced `scrollLeft` (see `onScroll` in `useSticky.tsx`) to reveal the
  // same slice of the row body actually shows, when a horizontal scrollbar
  // is present alongside a vertical one.
  expect(headerDiv.style.scrollbarGutter).toBe(bodyDiv.style.scrollbarGutter);
  expect(footerDiv.style.scrollbarGutter).toBe(bodyDiv.style.scrollbarGutter);
  expect(bodyDiv.style.scrollbarGutter).toBe('stable');

  // Pin the `css={scrollBarStyles}` addition to header/footer directly (part
  // of the same secondary consistency measure as the `scrollbarGutter`
  // assertions above, not the clipping fix). This component carries
  // `/** @jsxImportSource @emotion/react */`, which makes
  // Babel route its `css` prop through Emotion's jsx runtime instead of
  // passing `css` straight through as an inert DOM attribute (the default in
  // this repo's Jest/Babel setup, which -- unlike the webpack/SWC build --
  // doesn't set `importSource: '@emotion/react'` globally). With the pragma
  // in place, an applied `css` prop is observable as a real, non-empty
  // className, so this assertion actually fails without the fix instead of
  // passing regardless of whether `scrollBarStyles` is wired up.
  //
  // Before `css={scrollBarStyles}` was added to header/footer, they had no
  // emotion-generated class at all (`className === ''`) while the body kept
  // its own -- so this fails pre-fix and passes post-fix.
  expect(headerDiv.className).not.toBe('');
  expect(headerDiv.className).toBe(bodyDiv.className);
  expect(footerDiv.className).toBe(bodyDiv.className);

  jest.restoreAllMocks();
});

// The measured `<table>` height includes its header and footer, so a table
// whose total height fits in `MAX_HEIGHT` needs no vertical scrollbar, even
// though it is taller than the body-only space left once the header and
// footer are taken out (`MAX_HEIGHT - TOTAL_HEADER_HEIGHT - TOTAL_FOOTER_HEIGHT`).
test.each([
  ['shorter than', MAX_HEIGHT - 20],
  ['exactly', MAX_HEIGHT],
])(
  'sticky table has no vertical scrollbar when its full height is %s the available height',
  (_label, fullTableHeight) => {
    mockMeasurements(fullTableHeight);
    expect(fullTableHeight).toBeGreaterThan(
      MAX_HEIGHT - TOTAL_HEADER_HEIGHT - TOTAL_FOOTER_HEIGHT,
    );

    try {
      const { container } = render(<StickyTableHarness />);

      const root = container.querySelector(
        '[data-test="sticky-root"] > div',
      ) as HTMLDivElement;
      const [headerDiv, bodyDiv, footerDiv] = Array.from(
        root.children,
      ) as HTMLDivElement[];

      // `scrollbarGutter: 'stable'` is only set when the layout decides it
      // needs a vertical scrollbar.
      expect(bodyDiv.style.scrollbarGutter).toBe('');
      expect(headerDiv.style.scrollbarGutter).toBe('');
      expect(footerDiv.style.scrollbarGutter).toBe('');
      expect(root.style.height).toBe(`${fullTableHeight}px`);
      expect(bodyDiv.style.height).toBe(
        `${fullTableHeight - TOTAL_HEADER_HEIGHT - TOTAL_FOOTER_HEIGHT}px`,
      );
    } finally {
      jest.restoreAllMocks();
    }
  },
);

test('sticky table has a vertical scrollbar when its full height exceeds the available height', () => {
  mockMeasurements(MAX_HEIGHT + 1);

  try {
    const { container } = render(<StickyTableHarness />);

    const root = container.querySelector(
      '[data-test="sticky-root"] > div',
    ) as HTMLDivElement;
    const bodyDiv = root.children[1] as HTMLDivElement;

    expect(bodyDiv.style.scrollbarGutter).toBe('stable');
    expect(root.style.height).toBe(`${MAX_HEIGHT}px`);
  } finally {
    jest.restoreAllMocks();
  }
});

// With columns wider than `MAX_WIDTH`, the horizontal scrollbar takes its own
// height out of the container, so a table that only just fits `MAX_HEIGHT`
// still overflows vertically once that scrollbar is drawn.
test('sticky table has a vertical scrollbar when a horizontal scrollbar pushes it past the available height', () => {
  // Two columns at 200px each overflow the 300px-wide container.
  mockMeasurements(MAX_HEIGHT, 200);

  try {
    const { container } = render(<StickyTableHarness />);

    const root = container.querySelector(
      '[data-test="sticky-root"] > div',
    ) as HTMLDivElement;
    const [headerDiv, bodyDiv, footerDiv] = Array.from(
      root.children,
    ) as HTMLDivElement[];

    expect(bodyDiv.style.scrollbarGutter).toBe('stable');
    expect(headerDiv.style.scrollbarGutter).toBe('stable');
    expect(footerDiv.style.scrollbarGutter).toBe('stable');
    expect(root.style.height).toBe(`${MAX_HEIGHT}px`);
  } finally {
    jest.restoreAllMocks();
  }
});

function installResizeObserverMock() {
  const callbacks: ResizeObserverCallback[] = [];
  const original = globalThis.ResizeObserver;
  globalThis.ResizeObserver = class {
    constructor(callback: ResizeObserverCallback) {
      callbacks.push(callback);
    }

    observe() {}

    unobserve() {}

    disconnect() {}
  } as unknown as typeof ResizeObserver;
  return {
    trigger: () =>
      callbacks.forEach(callback => callback([], {} as ResizeObserver)),
    restore: () => {
      globalThis.ResizeObserver = original;
    },
  };
}

// When useSticky cannot measure, `StickyWrap` renders only its hidden
// "sizer" table (`visibility: hidden`), which still contains a full tbody.
// So count only the data cells a user could actually see.
function visibleDataCellCount(container: HTMLElement) {
  return Array.from(container.querySelectorAll('tbody td')).filter(cell => {
    for (
      let node: HTMLElement | null = cell as HTMLElement;
      node;
      node = node.parentElement
    ) {
      if (node.style?.visibility === 'hidden') return false;
    }
    return true;
  }).length;
}

test('sticky table paints once it gains a box, when first rendered inside a hidden dashboard tab', () => {
  mockMeasurements();
  const resizeObserver = installResizeObserverMock();

  // An inactive dashboard tab keeps its charts mounted under `display: none`,
  // so a chart that (re)mounts while its tab is hidden does its one and only
  // layout measurement against zero-sized boxes.
  const host = document.createElement('div');
  host.style.display = 'none';
  document.body.append(host);

  try {
    render(<StickyTableHarness />, { container: host });

    expect(visibleDataCellCount(host)).toBe(0);

    // Switching to the tab gives the chart a real box. Neither `maxWidth`,
    // `maxHeight`, `setStickyState` nor the scrollbar size changes, so
    // without the ResizeObserver the sticky layout is never recomputed and
    // the chart stays blank until it is force-refreshed or the window is
    // resized.
    host.style.display = '';
    act(() => {
      resizeObserver.trigger();
    });

    expect(visibleDataCellCount(host)).toBe(data.length * columns.length);
  } finally {
    host.remove();
    resizeObserver.restore();
    jest.restoreAllMocks();
  }
});

// Mocks a table whose rendered height can change after the first layout, the
// way rows grow once an `<img>` in a cell finishes loading. Body divs report
// their content height as `scrollHeight` and their styled height as
// `clientHeight`, which is what a browser reports for the scrolling body.
// `roundingOverflow` makes the content that much taller than the height
// measured for it, the way rounded sub-pixel heights can.
function mockGrowingTable(initialHeight: number, roundingOverflow = 0) {
  let tableHeight = initialHeight;
  const headerAndFooter = TOTAL_HEADER_HEIGHT + TOTAL_FOOTER_HEIGHT;
  jest
    .spyOn(HTMLElement.prototype, 'clientHeight', 'get')
    .mockImplementation(function mockClientHeight(this: HTMLElement) {
      if (this.tagName === 'THEAD') return TOTAL_HEADER_HEIGHT;
      if (this.tagName === 'TFOOT') return TOTAL_FOOTER_HEIGHT;
      if (this.tagName === 'TABLE') return tableHeight;
      if (this.tagName === 'DIV') return parseFloat(this.style.height) || 0;
      return 0;
    });
  jest
    .spyOn(HTMLElement.prototype, 'scrollHeight', 'get')
    .mockImplementation(function mockScrollHeight(this: HTMLElement) {
      return this.tagName === 'DIV'
        ? tableHeight - headerAndFooter + roundingOverflow
        : 0;
    });
  jest
    .spyOn(HTMLElement.prototype, 'getBoundingClientRect')
    .mockImplementation(function mockRect(this: HTMLElement) {
      const width = this.tagName === 'TH' ? 60 : 0;
      return {
        width,
        height: 0,
        top: 0,
        left: 0,
        right: width,
        bottom: 0,
        x: 0,
        y: 0,
        toJSON: () => {},
      } as DOMRect;
    });
  return {
    setTableHeight: (height: number) => {
      tableHeight = height;
    },
  };
}

function stickyParts(container: HTMLElement) {
  const root = container.querySelector(
    '[data-test="sticky-root"] > div',
  ) as HTMLDivElement;
  const bodyDiv = root.children[1] as HTMLDivElement;
  return {
    root,
    bodyDiv,
    img: bodyDiv.querySelector('img') as HTMLImageElement,
  };
}

test('sticky table grows to fit rows that get taller once an image in a cell loads', () => {
  const headerAndFooter = TOTAL_HEADER_HEIGHT + TOTAL_FOOTER_HEIGHT;
  const table = mockGrowingTable(80);

  try {
    const { container } = render(<StickyTableHarness withImage />);
    const before = stickyParts(container);
    expect(before.bodyDiv.style.height).toBe(`${80 - headerAndFooter}px`);
    expect(before.img).not.toBeNull();

    // The image arrives after the first measurement and makes its row taller.
    // The table still fits in `MAX_HEIGHT`, so it should grow rather than
    // leave the new content clipped by the old body height.
    table.setTableHeight(110);
    act(() => {
      before.img.dispatchEvent(new Event('load'));
    });

    const after = stickyParts(container);
    expect(after.root.style.height).toBe('110px');
    expect(after.bodyDiv.style.height).toBe(`${110 - headerAndFooter}px`);
  } finally {
    jest.restoreAllMocks();
  }
});

test('sticky table settles when its content stays 1px over after an image re-measure', () => {
  const headerAndFooter = TOTAL_HEADER_HEIGHT + TOTAL_FOOTER_HEIGHT;
  const table = mockGrowingTable(80, 1);

  try {
    const { container } = render(<StickyTableHarness withImage />);

    table.setTableHeight(110);
    act(() => {
      stickyParts(container).img.dispatchEvent(new Event('load'));
    });
    const remeasured = stickyParts(container);
    expect(remeasured.bodyDiv.style.height).toBe(`${110 - headerAndFooter}px`);

    // Re-measuring remounts the body, so a browser loads the image again.
    // The content is still 1px over; another re-measure would never end.
    act(() => {
      remeasured.img.dispatchEvent(new Event('load'));
    });
    expect(stickyParts(container).bodyDiv).toBe(remeasured.bodyDiv);
  } finally {
    jest.restoreAllMocks();
  }
});

test('sticky table that already scrolls vertically keeps its layout when an image loads', () => {
  const table = mockGrowingTable(FULL_TABLE_HEIGHT);

  try {
    const { container } = render(<StickyTableHarness withImage />);
    const before = stickyParts(container);
    expect(before.bodyDiv.style.scrollbarGutter).toBe('stable');

    table.setTableHeight(FULL_TABLE_HEIGHT + 50);
    act(() => {
      before.img.dispatchEvent(new Event('load'));
    });

    // Same body element, so the user's scroll position is kept.
    expect(stickyParts(container).bodyDiv).toBe(before.bodyDiv);
  } finally {
    jest.restoreAllMocks();
  }
});
