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
import domToImage from 'dom-to-image-more';
import html2canvas from 'html2canvas';
import { getInstanceByDom } from 'echarts/core';
import { isSafari } from 'src/utils/common';
import { forceLoadAllCharts } from './downloadUtils';
import downloadAsImageOptimized, {
  filterCssVariables,
  waitForStableScrollHeight,
} from './downloadAsImage';

jest.mock('dom-to-image-more', () => ({
  __esModule: true,
  default: { toJpeg: jest.fn(), toPng: jest.fn() },
}));

jest.mock('html2canvas', () => ({
  __esModule: true,
  default: jest.fn(),
}));

jest.mock('src/utils/common', () => ({
  ...jest.requireActual('src/utils/common'),
  isSafari: jest.fn(),
}));

jest.mock('echarts/core', () => ({
  __esModule: true,
  getInstanceByDom: jest.fn(),
}));

jest.mock('@apache-superset/core/translation', () => ({
  t: (str: string) => str,
}));

jest.mock('./downloadUtils', () => {
  const actual = jest.requireActual('./downloadUtils');
  return {
    ...actual,
    forceLoadAllCharts: jest.fn(actual.forceLoadAllCharts),
  };
});

const mockToJpeg = domToImage.toJpeg as jest.Mock;
const mockToPng = domToImage.toPng as jest.Mock;
const mockHtml2Canvas = html2canvas as jest.Mock;
const mockIsSafari = isSafari as jest.Mock;
// Passed explicitly to downloadAsImageOptimized below, mirroring how a real
// caller supplies an already-bound `useToasts()` callback.
const mockAddWarningToast = jest.fn();
const mockGetInstanceByDom = getInstanceByDom as jest.Mock;

// document.fonts.ready is not implemented in jsdom; provide a resolved promise
Object.defineProperty(document, 'fonts', {
  value: { ready: Promise.resolve() },
  configurable: true,
});

// Build a synthetic React event that resolves `currentTarget.closest()` to a given element
function syntheticEventFor(el: Element) {
  return { currentTarget: { closest: () => el } } as any;
}

// Build and attach an ag-grid DOM structure; returns cleanup function
function buildAgGridElement() {
  const container = document.createElement('div');
  const agContainer = document.createElement('div');
  agContainer.setAttribute('data-themed-ag-grid', 'true');
  const agRootWrapper = document.createElement('div');
  agRootWrapper.className = 'ag-root-wrapper';
  agContainer.appendChild(agRootWrapper);
  container.appendChild(agContainer);
  document.body.appendChild(container);
  return {
    container,
    agContainer,
    agRootWrapper,
    cleanup: () => document.body.removeChild(container),
  };
}

// Attach a mock GridApi and set the first-data-rendered flag on the container
function attachMockApi(
  agContainer: HTMLElement,
  { firstDataRendered = true } = {},
) {
  const api = { setGridOption: jest.fn() };
  (agContainer as any)._agGridApi = api;
  (agContainer as any)._agGridFirstDataRendered = firstDataRendered;
  return api;
}

beforeEach(() => {
  jest.clearAllMocks();
  // clearAllMocks does not clear a mockReturnValue, so reset the instance lookup explicitly to
  // stop a return value leaking into any clone-path test added after the ECharts ones below.
  mockGetInstanceByDom.mockReset();
  // Default to a non-Safari engine so the dom-to-image paths under test stay in
  // effect; the Safari-specific tests opt in with mockIsSafari.mockReturnValue(true).
  mockIsSafari.mockReturnValue(false);
  mockHtml2Canvas.mockReset();
  mockToJpeg.mockResolvedValue('data:image/jpeg;base64,test');
  mockToPng.mockResolvedValue('data:image/png;base64,test');
});

afterEach(() => {
  jest.useRealTimers();
});

test('waitForStableScrollHeight resolves after 2 consecutive stable scrollHeight readings', async () => {
  jest.useFakeTimers();
  const el = document.createElement('div');
  Object.defineProperty(el, 'scrollHeight', {
    get: () => 100,
    configurable: true,
  });

  const promise = waitForStableScrollHeight(el);
  await jest.runAllTimersAsync();
  await expect(promise).resolves.toBeUndefined();

  jest.useRealTimers();
});

test('waitForStableScrollHeight respects a custom minStablePolls', async () => {
  jest.useFakeTimers();
  const el = document.createElement('div');
  Object.defineProperty(el, 'scrollHeight', {
    get: () => 100,
    configurable: true,
  });

  // With minStablePolls=5 the promise must not resolve after just 2 polls.
  const promise = waitForStableScrollHeight(el, 5000, 5);
  jest.advanceTimersByTime(300);
  let resolved = false;
  promise.then(() => {
    resolved = true;
  });
  // Flush microtasks so the .then() above has a chance to run if resolved
  await Promise.resolve();
  expect(resolved).toBe(false);

  // Now run the remaining polls (2 more stable polls → total 5) and confirm resolution.
  jest.advanceTimersByTime(300);
  await expect(promise).resolves.toBeUndefined();

  jest.useRealTimers();
});

test('waitForStableScrollHeight resets stable count when height changes mid-poll', async () => {
  jest.useFakeTimers();
  const el = document.createElement('div');
  let height = 100;
  Object.defineProperty(el, 'scrollHeight', {
    get: () => height,
    configurable: true,
  });

  const promise = waitForStableScrollHeight(el);
  // Poll 1: height is 100, stableCount becomes 1
  jest.advanceTimersByTime(100);
  // Height changes — stable counter must reset
  height = 200;
  // Run until new height stabilises (2 consecutive 100 ms polls)
  jest.advanceTimersByTime(300);
  await expect(promise).resolves.toBeUndefined();

  jest.useRealTimers();
});

test('waitForStableScrollHeight resolves after maxMs even if height never stabilises', async () => {
  jest.useFakeTimers();
  const el = document.createElement('div');
  let height = 0;
  Object.defineProperty(el, 'scrollHeight', {
    // Always increments so stableFrames never reaches 4
    get: () => {
      height += 1;
      return height;
    },
    configurable: true,
  });

  const promise = waitForStableScrollHeight(el, 200);
  jest.advanceTimersByTime(400); // past the 200 ms deadline
  await expect(promise).resolves.toBeUndefined();

  jest.useRealTimers();
});

test('waitForStableScrollHeight resolves if scrollHeight throws (element removed from DOM)', async () => {
  jest.useFakeTimers();
  const el = document.createElement('div');
  let shouldThrow = false;
  Object.defineProperty(el, 'scrollHeight', {
    get: () => {
      if (shouldThrow) throw new Error('element detached');
      return 100;
    },
    configurable: true,
  });

  const promise = waitForStableScrollHeight(el);
  jest.advanceTimersByTime(100); // poll 1: stable, stableCount = 1
  shouldThrow = true; // simulate DOM removal
  jest.advanceTimersByTime(100); // poll 2: throws → resolves immediately
  await expect(promise).resolves.toBeUndefined();

  jest.useRealTimers();
});

test('shows warning toast when element is not found', async () => {
  const handler = downloadAsImageOptimized(
    'div',
    'test',
    undefined,
    undefined,
    undefined,
    mockAddWarningToast,
  );
  // closest() returning null simulates a selector that matches nothing
  await handler({ currentTarget: { closest: () => null } } as any);

  expect(mockAddWarningToast).toHaveBeenCalledWith(
    'Image download failed, please refresh and try again.',
  );
  expect(mockToJpeg).not.toHaveBeenCalled();
});

test('shows "still loading" toast when grid has not yet rendered its first rows', async () => {
  const { container, agContainer, cleanup } = buildAgGridElement();
  attachMockApi(agContainer, { firstDataRendered: false });

  const handler = downloadAsImageOptimized(
    'div',
    'My Chart',
    undefined,
    undefined,
    undefined,
    mockAddWarningToast,
  );
  await handler(syntheticEventFor(container));

  expect(mockAddWarningToast).toHaveBeenCalledWith(
    'The chart is still loading. Please wait a moment and try again.',
  );
  expect(mockToJpeg).not.toHaveBeenCalled();

  cleanup();
});

test('switches to print layout, captures JPEG, and restores normal layout', async () => {
  jest.useFakeTimers();
  const { container, agContainer, cleanup } = buildAgGridElement();
  const api = attachMockApi(agContainer);

  const handler = downloadAsImageOptimized(
    'div',
    'My Chart',
    undefined,
    undefined,
    undefined,
    mockAddWarningToast,
  );
  const exportPromise = handler(syntheticEventFor(container));
  await jest.runAllTimersAsync();
  await exportPromise;

  expect(api.setGridOption).toHaveBeenCalledWith('domLayout', 'print');
  expect(mockToJpeg).toHaveBeenCalledWith(
    expect.any(HTMLElement),
    expect.objectContaining({ quality: 0.95 }),
  );
  expect(api.setGridOption).toHaveBeenCalledWith('domLayout', 'normal');

  cleanup();
  jest.useRealTimers();
});

test('restores normal layout in finally even when image capture throws', async () => {
  jest.useFakeTimers();
  mockToJpeg.mockRejectedValue(new Error('capture failed'));
  const { container, agContainer, cleanup } = buildAgGridElement();
  const api = attachMockApi(agContainer);

  const handler = downloadAsImageOptimized(
    'div',
    'My Chart',
    undefined,
    undefined,
    undefined,
    mockAddWarningToast,
  );
  const exportPromise = handler(syntheticEventFor(container));
  await jest.runAllTimersAsync();
  await exportPromise;

  expect(api.setGridOption).toHaveBeenCalledWith('domLayout', 'normal');
  expect(mockAddWarningToast).toHaveBeenCalledWith(
    'Image download failed, please refresh and try again.',
  );

  cleanup();
  jest.useRealTimers();
});

test('still captures image when _agGridApi is absent (graceful degradation)', async () => {
  jest.useFakeTimers();
  const { container, agContainer, cleanup } = buildAgGridElement();
  // No API — only the first-data-rendered flag
  (agContainer as any)._agGridFirstDataRendered = true;

  const handler = downloadAsImageOptimized(
    'div',
    'My Chart',
    undefined,
    undefined,
    undefined,
    mockAddWarningToast,
  );
  const exportPromise = handler(syntheticEventFor(container));
  await jest.runAllTimersAsync();
  await exportPromise;

  expect(mockToJpeg).toHaveBeenCalled();
  expect(mockAddWarningToast).not.toHaveBeenCalled();

  cleanup();
  jest.useRealTimers();
});

test('resolves ag-cell min-height to row pixel height when content fits within it', async () => {
  jest.useFakeTimers();
  const { container, agContainer, agRootWrapper, cleanup } =
    buildAgGridElement();
  attachMockApi(agContainer);

  // Build a row with a cell inside the grid
  const row = document.createElement('div');
  row.className = 'ag-row';
  Object.defineProperty(row, 'offsetHeight', {
    get: () => 32,
    configurable: true,
  });
  const cell = document.createElement('div');
  cell.className = 'ag-cell';
  row.appendChild(cell);
  agRootWrapper.appendChild(row);

  let capturedMinHeight = '';
  mockToJpeg.mockImplementation(() => {
    capturedMinHeight = cell.style.minHeight;
    return Promise.resolve('data:image/jpeg;base64,test');
  });

  const handler = downloadAsImageOptimized(
    'div',
    'My Chart',
    undefined,
    undefined,
    undefined,
    mockAddWarningToast,
  );
  const exportPromise = handler(syntheticEventFor(container));
  await jest.runAllTimersAsync();
  await exportPromise;

  // Cell min-height was resolved to the row's pixel height during capture
  expect(capturedMinHeight).toBe('32px');
  // Cell min-height was restored after capture
  expect(cell.style.minHeight).toBe('');

  cleanup();
  jest.useRealTimers();
});

test('uses cell scrollHeight when it exceeds row offsetHeight (stale row heights for off-screen rows)', async () => {
  jest.useFakeTimers();
  const { container, agContainer, agRootWrapper, cleanup } =
    buildAgGridElement();
  attachMockApi(agContainer);

  const row = document.createElement('div');
  row.className = 'ag-row';
  Object.defineProperty(row, 'offsetHeight', {
    get: () => 25,
    configurable: true,
  }); // stale default
  const cell = document.createElement('div');
  cell.className = 'ag-cell';
  Object.defineProperty(cell, 'scrollHeight', {
    get: () => 120,
    configurable: true,
  }); // actual content
  row.appendChild(cell);
  agRootWrapper.appendChild(row);

  let capturedMinHeight = '';
  mockToJpeg.mockImplementation(() => {
    capturedMinHeight = cell.style.minHeight;
    return Promise.resolve('data:image/jpeg;base64,test');
  });

  const handler = downloadAsImageOptimized(
    'div',
    'My Chart',
    undefined,
    undefined,
    undefined,
    mockAddWarningToast,
  );
  const exportPromise = handler(syntheticEventFor(container));
  await jest.runAllTimersAsync();
  await exportPromise;

  // Uses the larger content height, not the stale row height
  expect(capturedMinHeight).toBe('120px');
  expect(cell.style.minHeight).toBe('');

  cleanup();
  jest.useRealTimers();
});

test('derives image width from getColumnState by summing visible column pixel widths', async () => {
  jest.useFakeTimers();
  const { container, agContainer, cleanup } = buildAgGridElement();
  const api = attachMockApi(agContainer);

  // 3 visible columns (200 + 350 + 150 = 700 px) plus one hidden column excluded from sum
  (api as any).getColumnState = jest.fn(() => [
    { colId: 'col1', width: 200, hide: false },
    { colId: 'col2', width: 350, hide: false },
    { colId: 'col3', width: 150, hide: false },
    { colId: 'col4', width: 999, hide: true },
  ]);
  (api as any).applyColumnState = jest.fn();

  let capturedWidth: number | undefined;
  mockToJpeg.mockImplementation(
    (_el: HTMLElement, opts: { width?: number }) => {
      capturedWidth = opts.width;
      return Promise.resolve('data:image/jpeg;base64,test');
    },
  );

  const handler = downloadAsImageOptimized(
    'div',
    'My Chart',
    undefined,
    undefined,
    undefined,
    mockAddWarningToast,
  );
  const exportPromise = handler(syntheticEventFor(container));
  await jest.runAllTimersAsync();
  await exportPromise;

  // Width passed to toJpeg is the sum of visible column widths, not agRootWrapper.offsetWidth
  expect(capturedWidth).toBe(700);
  expect((api as any).getColumnState).toHaveBeenCalled();

  cleanup();
  jest.useRealTimers();
});

test('restores column pixel widths via applyColumnState with flex stripped after print layout', async () => {
  jest.useFakeTimers();
  const { container, agContainer, cleanup } = buildAgGridElement();
  const api = attachMockApi(agContainer);

  const savedState = [
    { colId: 'col1', width: 300, flex: 1, hide: false },
    { colId: 'col2', width: 400, flex: 1.5, hide: false },
  ];
  (api as any).getColumnState = jest.fn(() => savedState);
  (api as any).applyColumnState = jest.fn();

  const handler = downloadAsImageOptimized(
    'div',
    'My Chart',
    undefined,
    undefined,
    undefined,
    mockAddWarningToast,
  );
  const exportPromise = handler(syntheticEventFor(container));
  await jest.runAllTimersAsync();
  await exportPromise;

  // flex must be stripped (set to null) so pixel width is used, not flex ratio
  expect((api as any).applyColumnState).toHaveBeenCalledWith({
    state: [
      { colId: 'col1', width: 300, flex: null },
      { colId: 'col2', width: 400, flex: null },
    ],
    applyOrder: false,
  });

  cleanup();
  jest.useRealTimers();
});

test('restores original column state with flex in finally after capture', async () => {
  jest.useFakeTimers();
  const { container, agContainer, cleanup } = buildAgGridElement();
  const api = attachMockApi(agContainer);

  const savedState = [
    { colId: 'col1', width: 300, flex: 1, hide: false },
    { colId: 'col2', width: 400, flex: 1.5, hide: false },
  ];
  (api as any).getColumnState = jest.fn(() => savedState);
  (api as any).applyColumnState = jest.fn();

  const handler = downloadAsImageOptimized(
    'div',
    'My Chart',
    undefined,
    undefined,
    undefined,
    mockAddWarningToast,
  );
  const exportPromise = handler(syntheticEventFor(container));
  await jest.runAllTimersAsync();
  await exportPromise;

  // Last call must restore the original state (with flex) so the live grid is unaffected
  expect((api as any).applyColumnState.mock.calls.at(-1)[0]).toEqual({
    state: savedState,
    applyOrder: false,
  });

  cleanup();
  jest.useRealTimers();
});

test('falls back to agRootWrapper.offsetWidth when getColumnState returns no visible columns', async () => {
  jest.useFakeTimers();
  const { container, agContainer, agRootWrapper, cleanup } =
    buildAgGridElement();
  const api = attachMockApi(agContainer);

  // All columns hidden → visible sum is 0 → fall back to offsetWidth
  (api as any).getColumnState = jest.fn(() => [
    { colId: 'col1', width: 500, hide: true },
  ]);
  (api as any).applyColumnState = jest.fn();

  Object.defineProperty(agRootWrapper, 'offsetWidth', {
    get: () => 600,
    configurable: true,
  });

  let capturedWidth: number | undefined;
  mockToJpeg.mockImplementation(
    (_el: HTMLElement, opts: { width?: number }) => {
      capturedWidth = opts.width;
      return Promise.resolve('data:image/jpeg;base64,test');
    },
  );

  const handler = downloadAsImageOptimized(
    'div',
    'My Chart',
    undefined,
    undefined,
    undefined,
    mockAddWarningToast,
  );
  const exportPromise = handler(syntheticEventFor(container));
  await jest.runAllTimersAsync();
  await exportPromise;

  expect(capturedWidth).toBe(600);

  cleanup();
  jest.useRealTimers();
});

test('restores ag-cell styles after capture even when toJpeg throws', async () => {
  jest.useFakeTimers();
  mockToJpeg.mockRejectedValue(new Error('capture failed'));
  const { container, agContainer, agRootWrapper, cleanup } =
    buildAgGridElement();
  attachMockApi(agContainer);

  const row = document.createElement('div');
  row.className = 'ag-row';
  Object.defineProperty(row, 'offsetHeight', {
    get: () => 28,
    configurable: true,
  });
  const cell = document.createElement('div');
  cell.className = 'ag-cell';
  cell.style.minHeight = '100%';
  cell.style.overflow = 'visible';
  row.appendChild(cell);
  agRootWrapper.appendChild(row);

  const handler = downloadAsImageOptimized(
    'div',
    'My Chart',
    undefined,
    undefined,
    undefined,
    mockAddWarningToast,
  );
  const exportPromise = handler(syntheticEventFor(container));
  await jest.runAllTimersAsync();
  await exportPromise;

  // Styles restored to original values despite capture error
  expect(cell.style.minHeight).toBe('100%');
  expect(cell.style.overflow).toBe('visible');

  cleanup();
  jest.useRealTimers();
});

test('calls resetRowHeights after print layout to force ag-grid to re-measure rows with stale cached heights', async () => {
  jest.useFakeTimers();
  const { container, agContainer, cleanup } = buildAgGridElement();
  const api = attachMockApi(agContainer);
  (api as any).resetRowHeights = jest.fn();

  const handler = downloadAsImageOptimized(
    'div',
    'My Chart',
    undefined,
    undefined,
    undefined,
    mockAddWarningToast,
  );
  const exportPromise = handler(syntheticEventFor(container));
  await jest.runAllTimersAsync();
  await exportPromise;

  expect(api.setGridOption).toHaveBeenCalledWith('domLayout', 'print');
  expect((api as any).resetRowHeights).toHaveBeenCalled();
  expect(api.setGridOption).toHaveBeenCalledWith('domLayout', 'normal');

  cleanup();
  jest.useRealTimers();
});

test('does not throw when resetRowHeights is absent from the api', async () => {
  jest.useFakeTimers();
  const { container, agContainer, cleanup } = buildAgGridElement();
  attachMockApi(agContainer); // api has only setGridOption, no resetRowHeights

  const handler = downloadAsImageOptimized(
    'div',
    'My Chart',
    undefined,
    undefined,
    undefined,
    mockAddWarningToast,
  );
  const exportPromise = handler(syntheticEventFor(container));
  await jest.runAllTimersAsync();
  await expect(exportPromise).resolves.toBeUndefined();

  cleanup();
  jest.useRealTimers();
});

test('falls through to clone path for dashboard export with a single ag-grid chart', async () => {
  const dashboard = document.createElement('div');
  dashboard.className = 'dashboard';

  const agContainer = document.createElement('div');
  agContainer.setAttribute('data-themed-ag-grid', 'true');
  const agRootWrapper = document.createElement('div');
  agRootWrapper.className = 'ag-root-wrapper';
  agContainer.appendChild(agRootWrapper);
  (agContainer as any)._agGridFirstDataRendered = true;
  dashboard.appendChild(agContainer);
  document.body.appendChild(dashboard);

  const handler = downloadAsImageOptimized(
    '.dashboard',
    'My Dashboard',
    true,
    undefined,
    undefined,
    mockAddWarningToast,
  );
  await handler({ currentTarget: {} } as any);

  expect(mockToJpeg).toHaveBeenCalledWith(
    expect.any(HTMLElement),
    expect.objectContaining({ quality: 0.95 }),
  );
  expect(mockAddWarningToast).not.toHaveBeenCalled();

  document.body.removeChild(dashboard);
});

test('falls through to clone path for dashboard export with multiple ag-grid charts', async () => {
  const dashboard = document.createElement('div');
  dashboard.className = 'dashboard';

  for (let i = 0; i < 2; i += 1) {
    const agContainer = document.createElement('div');
    agContainer.setAttribute('data-themed-ag-grid', 'true');
    const agRootWrapper = document.createElement('div');
    agRootWrapper.className = 'ag-root-wrapper';
    agContainer.appendChild(agRootWrapper);
    (agContainer as any)._agGridFirstDataRendered = true;
    dashboard.appendChild(agContainer);
  }
  document.body.appendChild(dashboard);

  const handler = downloadAsImageOptimized(
    '.dashboard',
    'My Dashboard',
    true,
    undefined,
    undefined,
    mockAddWarningToast,
  );
  await handler({ currentTarget: {} } as any);

  expect(mockToJpeg).toHaveBeenCalledWith(
    expect.any(HTMLElement),
    expect.objectContaining({ quality: 0.95 }),
  );
  expect(mockAddWarningToast).not.toHaveBeenCalled();

  document.body.removeChild(dashboard);
});

// A chart holding a table that scrolls in both axes, in a slot that never clips
function buildScrollableChartElement(rootClassName?: string) {
  const container = document.createElement('div');
  if (rootClassName) {
    container.className = rootClassName;
  }
  const slot = document.createElement('div');
  slot.className = 'chart-slot';
  slot.style.overflow = 'visible';
  slot.style.width = '100px';
  const scrollContainer = document.createElement('div');
  scrollContainer.className = 'scroll-container';
  scrollContainer.style.overflow = 'auto';
  scrollContainer.style.width = '100px';
  scrollContainer.style.height = '50px';
  const wideContent = document.createElement('div');
  wideContent.style.width = '400px';
  wideContent.style.height = '300px';
  wideContent.textContent = 'wide table content';
  scrollContainer.appendChild(wideContent);
  // A sibling that clips via `overflow: clip` rather than a scrolling value
  const clipContainer = document.createElement('div');
  clipContainer.className = 'clip-container';
  clipContainer.style.overflow = 'clip';
  clipContainer.style.width = '100px';
  clipContainer.style.height = '50px';
  slot.appendChild(scrollContainer);
  slot.appendChild(clipContainer);
  container.appendChild(slot);
  document.body.appendChild(container);
  return { container, cleanup: () => document.body.removeChild(container) };
}

test('captures JPEG for non-ag-grid elements via the clone path', async () => {
  const { container, cleanup } = buildScrollableChartElement();

  const handler = downloadAsImageOptimized(
    'div',
    'Bar Chart',
    undefined,
    undefined,
    undefined,
    mockAddWarningToast,
  );
  await handler(syntheticEventFor(container));

  expect(mockToJpeg).toHaveBeenCalledWith(
    expect.any(HTMLElement),
    expect.objectContaining({ quality: 0.95 }),
  );
  // A single chart has no neighbours to overlap, so its scrollable content is
  // expanded on both axes and the whole table makes it into the image
  const clone = mockToJpeg.mock.calls[0][0] as HTMLElement;
  const clonedScrollContainer = clone.querySelector(
    '.scroll-container',
  ) as HTMLElement;
  expect(clonedScrollContainer.style.height).toBe('auto');
  expect(clonedScrollContainer.style.overflow).toBe('visible');
  expect(
    (clone.querySelector('.clip-container') as HTMLElement).style.overflow,
  ).toBe('visible');
  expect(mockAddWarningToast).not.toHaveBeenCalled();

  cleanup();
});

test('dashboard clone path expands scrollable content vertically without unclipping it horizontally', async () => {
  const { container, cleanup } = buildScrollableChartElement('dashboard');

  const handler = downloadAsImageOptimized('div', 'My Dashboard');
  await handler(syntheticEventFor(container));

  const clone = mockToJpeg.mock.calls[0][0] as HTMLElement;
  const clonedScrollContainer = clone.querySelector(
    '.scroll-container',
  ) as HTMLElement;
  // Vertical: grows so every row is captured and the grid reflows around it
  expect(clonedScrollContainer.style.height).toBe('auto');
  expect(clonedScrollContainer.style.overflowY).toBe('visible');
  // Horizontal: stays clipped, otherwise a sideways-scrolling table paints its
  // off-slot columns over the charts next to it in the same dashboard row.
  // `clip`, not `hidden`, so the `visible` above is not promoted to `auto`
  expect(clonedScrollContainer.style.overflowX).toBe('clip');
  // The slot never clipped on screen, so the export must not start clipping it
  const clonedSlot = clone.querySelector('.chart-slot') as HTMLElement;
  expect(clonedSlot.style.overflowX).toBe('');
  expect(clonedSlot.style.overflow).toBe('visible');
  // `overflow: clip` clips just as much as `auto`/`hidden` do, so it is treated
  // the same way rather than left alone
  const clonedClipContainer = clone.querySelector(
    '.clip-container',
  ) as HTMLElement;
  expect(clonedClipContainer.style.overflowX).toBe('clip');
  expect(clonedClipContainer.style.overflowY).toBe('visible');

  cleanup();
});

test('shows warning toast when clone capture throws', async () => {
  mockToJpeg.mockRejectedValue(new Error('clone capture failed'));
  const container = document.createElement('div');
  document.body.appendChild(container);

  const handler = downloadAsImageOptimized(
    'div',
    'Bar Chart',
    undefined,
    undefined,
    undefined,
    mockAddWarningToast,
  );
  await handler(syntheticEventFor(container));

  expect(mockAddWarningToast).toHaveBeenCalledWith(
    'Image download failed, please refresh and try again.',
  );

  document.body.removeChild(container);
});

test('ag-grid path uses theme colorBgContainer as background', async () => {
  jest.useFakeTimers();
  const { container, agContainer, cleanup } = buildAgGridElement();
  attachMockApi(agContainer);

  const theme = { colorBgContainer: '#1a1a2e' } as any;
  const handler = downloadAsImageOptimized(
    'div',
    'My Chart',
    false,
    theme,
    undefined,
    mockAddWarningToast,
  );
  const exportPromise = handler(syntheticEventFor(container));
  await jest.runAllTimersAsync();
  await exportPromise;

  expect(mockToJpeg).toHaveBeenCalledWith(
    expect.any(HTMLElement),
    expect.objectContaining({ bgcolor: '#1a1a2e' }),
  );

  cleanup();
  jest.useRealTimers();
});

test('ag-grid path exports PNG (transparent) via toPng when format is png', async () => {
  jest.useFakeTimers();
  const { container, agContainer, cleanup } = buildAgGridElement();
  attachMockApi(agContainer);

  const theme = { colorBgContainer: '#1a1a2e' } as any;
  const handler = downloadAsImageOptimized(
    'div',
    'My Chart',
    false,
    theme,
    { format: 'png', backgroundType: 'transparent' },
    mockAddWarningToast,
  );
  const exportPromise = handler(syntheticEventFor(container));
  await jest.runAllTimersAsync();
  await exportPromise;

  // format=png must route to toPng (not toJpeg) with a transparent background
  expect(mockToPng).toHaveBeenCalledWith(
    expect.any(HTMLElement),
    expect.objectContaining({ bgcolor: 'transparent' }),
  );
  expect(mockToJpeg).not.toHaveBeenCalled();

  cleanup();
  jest.useRealTimers();
});

test('ag-grid path exports PNG (solid) via toPng using theme background', async () => {
  jest.useFakeTimers();
  const { container, agContainer, cleanup } = buildAgGridElement();
  attachMockApi(agContainer);

  const theme = { colorBgContainer: '#1a1a2e' } as any;
  const handler = downloadAsImageOptimized(
    'div',
    'My Chart',
    false,
    theme,
    { format: 'png', backgroundType: 'solid' },
    mockAddWarningToast,
  );
  const exportPromise = handler(syntheticEventFor(container));
  await jest.runAllTimersAsync();
  await exportPromise;

  expect(mockToPng).toHaveBeenCalledWith(
    expect.any(HTMLElement),
    expect.objectContaining({ bgcolor: '#1a1a2e' }),
  );
  expect(mockToJpeg).not.toHaveBeenCalled();

  cleanup();
  jest.useRealTimers();
});

test('ag-grid path falls back to white background when theme is absent', async () => {
  jest.useFakeTimers();
  const { container, agContainer, cleanup } = buildAgGridElement();
  attachMockApi(agContainer);

  const handler = downloadAsImageOptimized(
    'div',
    'My Chart',
    undefined,
    undefined,
    undefined,
    mockAddWarningToast,
  );
  const exportPromise = handler(syntheticEventFor(container));
  await jest.runAllTimersAsync();
  await exportPromise;

  expect(mockToJpeg).toHaveBeenCalledWith(
    expect.any(HTMLElement),
    expect.objectContaining({ bgcolor: undefined }),
  );

  cleanup();
  jest.useRealTimers();
});

test('clone path falls back to white background when theme is absent', async () => {
  const container = document.createElement('div');
  document.body.appendChild(container);

  const handler = downloadAsImageOptimized(
    'div',
    'Bar Chart',
    undefined,
    undefined,
    undefined,
    mockAddWarningToast,
  );
  await handler(syntheticEventFor(container));

  expect(mockToJpeg).toHaveBeenCalledWith(
    expect.any(HTMLElement),
    expect.objectContaining({ bgcolor: undefined }),
  );

  document.body.removeChild(container);
});

test.each([
  ['jpeg', 'MyChart.jpg'],
  ['png', 'MyChart.png'],
] as const)(
  'downloads a %s under the given filename',
  async (format, expected) => {
    const container = document.createElement('div');
    document.body.appendChild(container);
    let downloadName = '';
    const clickSpy = jest
      .spyOn(HTMLAnchorElement.prototype, 'click')
      .mockImplementation(function (this: HTMLAnchorElement) {
        downloadName = this.download;
      });

    const handler = downloadAsImageOptimized(
      'div',
      'Bar Chart',
      undefined,
      undefined,
      { format, filename: 'MyChart' },
      mockAddWarningToast,
    );
    await handler(syntheticEventFor(container));

    expect(downloadName).toBe(expected);

    clickSpy.mockRestore();
    document.body.removeChild(container);
  },
);

// jsdom does not implement HTMLCanvasElement.getContext, so stub a minimal 2d context.
function stubCanvasContext() {
  const drawImage = jest.fn();
  const spy = jest
    .spyOn(HTMLCanvasElement.prototype, 'getContext')
    .mockReturnValue({ drawImage } as unknown as CanvasRenderingContext2D);
  return { drawImage, restore: () => spy.mockRestore() };
}

test('re-renders an ECharts canvas at PNG_SCALE pixel ratio so the export is crisp', async () => {
  const { restore } = stubCanvasContext();

  const container = document.createElement('div');
  const host = document.createElement('div');
  host.className = 'echarts-host';
  const canvas = document.createElement('canvas');
  // on-screen backing store: CSS 400×300 at devicePixelRatio 1
  canvas.width = 400;
  canvas.height = 300;
  host.appendChild(canvas);
  container.appendChild(host);
  document.body.appendChild(container);

  // Fake ECharts instance whose renderToCanvas returns a 2× (high-res) canvas
  const hiRes = document.createElement('canvas');
  hiRes.width = 800;
  hiRes.height = 600;
  let renderOpts: Record<string, unknown> | undefined;
  const renderToCanvas = jest.fn((opts?: Record<string, unknown>) => {
    renderOpts = opts;
    return hiRes;
  });
  mockGetInstanceByDom.mockReturnValue({ renderToCanvas });

  // Capture the cloned canvas backing store handed to dom-to-image
  let clonedCanvasWidth: number | undefined;
  let clonedCanvasHeight: number | undefined;
  mockToPng.mockImplementation((cloneRoot: HTMLElement) => {
    const c = cloneRoot.querySelector('canvas');
    clonedCanvasWidth = c?.width;
    clonedCanvasHeight = c?.height;
    return Promise.resolve('data:image/png;base64,test');
  });

  const handler = downloadAsImageOptimized(
    'div',
    'Sunburst',
    false,
    undefined,
    { format: 'png' },
    mockAddWarningToast,
  );
  await handler(syntheticEventFor(container));

  // Instance recovered from the canvas's echarts-host ancestor...
  expect(mockGetInstanceByDom).toHaveBeenCalledWith(host);
  // ...and re-rendered at PNG_SCALE (2). No backgroundColor is forced, so the chart keeps its
  // own configured background (matching the on-screen canvas).
  expect(renderToCanvas).toHaveBeenCalled();
  expect(renderOpts).toEqual(expect.objectContaining({ pixelRatio: 2 }));
  expect(renderOpts).not.toHaveProperty('backgroundColor');
  // The cloned canvas dom-to-image serializes is the 2× high-res source
  expect(clonedCanvasWidth).toBe(800);
  expect(clonedCanvasHeight).toBe(600);
  expect(mockToPng).toHaveBeenCalled();

  restore();
  document.body.removeChild(container);
});

test('preserves a non-ECharts canvas at its on-screen resolution (no re-render)', async () => {
  const { drawImage, restore } = stubCanvasContext();

  const container = document.createElement('div');
  const canvas = document.createElement('canvas');
  canvas.width = 400;
  canvas.height = 300;
  container.appendChild(canvas);
  document.body.appendChild(container);

  let clonedCanvasWidth: number | undefined;
  mockToPng.mockImplementation((cloneRoot: HTMLElement) => {
    clonedCanvasWidth = cloneRoot.querySelector('canvas')?.width;
    return Promise.resolve('data:image/png;base64,test');
  });

  const handler = downloadAsImageOptimized(
    'div',
    'Deck Chart',
    false,
    undefined,
    { format: 'png' },
    mockAddWarningToast,
  );
  await handler(syntheticEventFor(container));

  // No echarts-host ancestor → echarts is never imported/consulted and the on-screen bitmap is
  // copied 1:1.
  expect(mockGetInstanceByDom).not.toHaveBeenCalled();
  expect(clonedCanvasWidth).toBe(400);
  expect(drawImage).toHaveBeenCalled();

  restore();
  document.body.removeChild(container);
});

test('falls back to a 1:1 copy when the ECharts instance is gone (getInstanceByDom returns undefined)', async () => {
  const { drawImage, restore } = stubCanvasContext();
  // Disposed / not-yet-initialised chart: the host is in the DOM but has no live instance.
  mockGetInstanceByDom.mockReturnValue(undefined);

  const container = document.createElement('div');
  const host = document.createElement('div');
  host.className = 'echarts-host';
  const canvas = document.createElement('canvas');
  canvas.width = 400;
  canvas.height = 300;
  host.appendChild(canvas);
  container.appendChild(host);
  document.body.appendChild(container);

  let clonedCanvasWidth: number | undefined;
  mockToPng.mockImplementation((cloneRoot: HTMLElement) => {
    clonedCanvasWidth = cloneRoot.querySelector('canvas')?.width;
    return Promise.resolve('data:image/png;base64,test');
  });

  const handler = downloadAsImageOptimized(
    'div',
    'Sunburst',
    false,
    undefined,
    { format: 'png' },
    mockAddWarningToast,
  );
  await handler(syntheticEventFor(container));

  expect(mockGetInstanceByDom).toHaveBeenCalledWith(host);
  // No instance → the on-screen bitmap is copied 1:1 and the export still completes
  expect(clonedCanvasWidth).toBe(400);
  expect(drawImage).toHaveBeenCalled();
  expect(mockToPng).toHaveBeenCalled();
  expect(mockAddWarningToast).not.toHaveBeenCalled();

  restore();
  document.body.removeChild(container);
});

test('falls back to a 1:1 copy (and still exports) when renderToCanvas throws', async () => {
  const { drawImage, restore } = stubCanvasContext();
  // A valid but unhealthy instance (mid-dispose, errored chart) whose re-render throws.
  const renderToCanvas = jest.fn(() => {
    throw new Error('chart is disposing');
  });
  mockGetInstanceByDom.mockReturnValue({ renderToCanvas });

  const container = document.createElement('div');
  const host = document.createElement('div');
  host.className = 'echarts-host';
  const canvas = document.createElement('canvas');
  canvas.width = 400;
  canvas.height = 300;
  host.appendChild(canvas);
  container.appendChild(host);
  document.body.appendChild(container);

  let clonedCanvasWidth: number | undefined;
  mockToPng.mockImplementation((cloneRoot: HTMLElement) => {
    clonedCanvasWidth = cloneRoot.querySelector('canvas')?.width;
    return Promise.resolve('data:image/png;base64,test');
  });

  const handler = downloadAsImageOptimized(
    'div',
    'Sunburst',
    false,
    undefined,
    { format: 'png' },
    mockAddWarningToast,
  );
  await handler(syntheticEventFor(container));

  // The throw is swallowed per-canvas: the export completes via the on-screen 1:1 copy rather
  // than aborting the whole capture.
  expect(renderToCanvas).toHaveBeenCalled();
  expect(clonedCanvasWidth).toBe(400);
  expect(drawImage).toHaveBeenCalled();
  expect(mockToPng).toHaveBeenCalled();
  expect(mockAddWarningToast).not.toHaveBeenCalled();

  restore();
  document.body.removeChild(container);
});

test('re-renders an ECharts host only once when it owns multiple canvas layers', async () => {
  const { restore } = stubCanvasContext();

  const container = document.createElement('div');
  const host = document.createElement('div');
  host.className = 'echarts-host';
  // ECharts may add a second <canvas> for a hover/progressive layer
  host.appendChild(document.createElement('canvas'));
  host.appendChild(document.createElement('canvas'));
  container.appendChild(host);
  document.body.appendChild(container);

  const hiRes = document.createElement('canvas');
  hiRes.width = 800;
  hiRes.height = 600;
  const renderToCanvas = jest.fn(() => hiRes);
  mockGetInstanceByDom.mockReturnValue({ renderToCanvas });

  const handler = downloadAsImageOptimized(
    'div',
    'Sunburst',
    false,
    undefined,
    { format: 'png' },
    mockAddWarningToast,
  );
  await handler(syntheticEventFor(container));

  // Both canvases resolve to the same instance; the flattened render happens once
  expect(renderToCanvas).toHaveBeenCalledTimes(1);

  restore();
  document.body.removeChild(container);
});

// Safari/WebKit cannot rasterize the SVG <foreignObject> that dom-to-image-more
// builds, so image captures route through html2canvas instead.
test('captures via html2canvas on Safari instead of dom-to-image', async () => {
  mockIsSafari.mockReturnValue(true);
  const toDataURL = jest.fn(() => 'data:image/jpeg;base64,safari');
  mockHtml2Canvas.mockResolvedValue({ toDataURL });

  const container = document.createElement('div');
  document.body.appendChild(container);

  const handler = downloadAsImageOptimized('div', 'My Chart');
  await handler(syntheticEventFor(container));

  expect(mockHtml2Canvas).toHaveBeenCalledWith(
    container,
    expect.objectContaining({ useCORS: true, scale: 1, logging: false }),
  );
  expect(toDataURL).toHaveBeenCalledWith('image/jpeg', 0.95);
  expect(mockToJpeg).not.toHaveBeenCalled();
  expect(mockToPng).not.toHaveBeenCalled();
  expect(mockAddWarningToast).not.toHaveBeenCalled();

  document.body.removeChild(container);
});

test('requests a transparent, scaled PNG from html2canvas on Safari', async () => {
  mockIsSafari.mockReturnValue(true);
  const toDataURL = jest.fn(() => 'data:image/png;base64,safari');
  mockHtml2Canvas.mockResolvedValue({ toDataURL });

  const container = document.createElement('div');
  document.body.appendChild(container);

  const handler = downloadAsImageOptimized(
    'div',
    'My Chart',
    false,
    undefined,
    {
      format: 'png',
      backgroundType: 'transparent',
    },
  );
  await handler(syntheticEventFor(container));

  expect(mockHtml2Canvas).toHaveBeenCalledWith(
    container,
    expect.objectContaining({ backgroundColor: null, scale: 2 }),
  );
  expect(toDataURL).toHaveBeenCalledWith('image/png', 0.95);

  document.body.removeChild(container);
});

test('honours the node filter in the html2canvas capture on Safari', async () => {
  mockIsSafari.mockReturnValue(true);
  mockHtml2Canvas.mockResolvedValue({
    toDataURL: jest.fn(() => 'data:image/jpeg;base64,safari'),
  });

  const container = document.createElement('div');
  document.body.appendChild(container);

  const handler = downloadAsImageOptimized('div', 'My Chart');
  await handler(syntheticEventFor(container));

  const [firstCall] = mockHtml2Canvas.mock.calls;
  const [, { ignoreElements }] = firstCall;
  const excluded = document.createElement('div');
  excluded.className = 'header-controls';
  const included = document.createElement('div');
  expect(ignoreElements(excluded)).toBe(true);
  expect(ignoreElements(included)).toBe(false);

  document.body.removeChild(container);
});

test('shows a warning toast when the html2canvas capture rejects on Safari', async () => {
  mockIsSafari.mockReturnValue(true);
  mockHtml2Canvas.mockRejectedValue(new Error('capture failed'));

  const container = document.createElement('div');
  document.body.appendChild(container);

  const handler = downloadAsImageOptimized(
    'div',
    'My Chart',
    undefined,
    undefined,
    undefined,
    mockAddWarningToast,
  );
  await handler(syntheticEventFor(container));

  expect(mockAddWarningToast).toHaveBeenCalledWith(
    'Image download failed, please refresh and try again.',
  );
  expect(mockToJpeg).not.toHaveBeenCalled();

  document.body.removeChild(container);
});

test('keeps ag-grid print layout and full dimensions when capturing on Safari', async () => {
  jest.useFakeTimers();
  mockIsSafari.mockReturnValue(true);
  const { container, agContainer, agRootWrapper, cleanup } =
    buildAgGridElement();
  const api = attachMockApi(agContainer);
  Object.defineProperty(agRootWrapper, 'scrollHeight', {
    get: () => 900,
    configurable: true,
  });
  Object.defineProperty(agRootWrapper, 'offsetWidth', {
    get: () => 700,
    configurable: true,
  });
  const toDataURL = jest.fn(() => 'data:image/jpeg;base64,safari');
  mockHtml2Canvas.mockResolvedValue({ toDataURL });

  const handler = downloadAsImageOptimized('div', 'My Chart');
  const exportPromise = handler(syntheticEventFor(container));
  await jest.runAllTimersAsync();
  await exportPromise;

  expect(api.setGridOption).toHaveBeenCalledWith('domLayout', 'print');
  expect(mockHtml2Canvas).toHaveBeenCalledWith(
    agRootWrapper,
    expect.objectContaining({ height: 900, width: 700, scale: 1 }),
  );
  expect(api.setGridOption).toHaveBeenCalledWith('domLayout', 'normal');
  expect(mockToJpeg).not.toHaveBeenCalled();

  cleanup();
});

test('preserves canvas content in the html2canvas clone on Safari', async () => {
  const { drawImage, restore } = stubCanvasContext();
  mockIsSafari.mockReturnValue(true);
  const container = document.createElement('div');
  const canvas = document.createElement('canvas');
  canvas.width = 400;
  canvas.height = 300;
  container.appendChild(canvas);
  document.body.appendChild(container);
  const toDataURL = jest.fn(() => 'data:image/png;base64,safari');

  mockHtml2Canvas.mockImplementation(
    (
      _element,
      options: { onclone: (document: Document, clone: HTMLElement) => void },
    ) => {
      options.onclone(document, container.cloneNode(true) as HTMLElement);
      return Promise.resolve({ toDataURL });
    },
  );

  const handler = downloadAsImageOptimized(
    'div',
    'Deck Chart',
    false,
    undefined,
    { format: 'png' },
  );
  await handler(syntheticEventFor(container));

  expect(drawImage).toHaveBeenCalledWith(canvas, 0, 0);

  restore();
  document.body.removeChild(container);
});

// `processCloneForVisibility` expands clipped content on the clone, so the source
// element's measurements understate what the capture must cover. html2canvas reads
// width/height only after onclone returns, so the callback must widen them or long
// tables and virtualized lists are cropped to their on-screen size on Safari.
test('widens the Safari capture to the expanded clone size, not the on-screen size', async () => {
  mockIsSafari.mockReturnValue(true);
  const container = document.createElement('div');
  Object.defineProperty(container, 'scrollHeight', {
    get: () => 300,
    configurable: true,
  });
  Object.defineProperty(container, 'scrollWidth', {
    get: () => 400,
    configurable: true,
  });
  document.body.appendChild(container);
  const toDataURL = jest.fn(() => 'data:image/jpeg;base64,safari');

  let captured: { width?: number; height?: number } | undefined;
  mockHtml2Canvas.mockImplementation(
    (
      _element,
      options: {
        width?: number;
        height?: number;
        onclone: (document: Document, clone: HTMLElement) => void;
      },
    ) => {
      // The expanded clone is taller and wider than the element it came from.
      const clone = document.createElement('div');
      Object.defineProperty(clone, 'scrollHeight', {
        get: () => 900,
        configurable: true,
      });
      Object.defineProperty(clone, 'scrollWidth', {
        get: () => 1200,
        configurable: true,
      });
      options.onclone(document, clone);
      captured = options;
      return Promise.resolve({ toDataURL });
    },
  );

  const handler = downloadAsImageOptimized('div', 'Long Table');
  await handler(syntheticEventFor(container));

  expect(captured?.height).toBe(900);
  expect(captured?.width).toBe(1200);

  document.body.removeChild(container);
});

test('keeps the on-screen capture size as a floor when the clone is not larger', async () => {
  mockIsSafari.mockReturnValue(true);
  const container = document.createElement('div');
  Object.defineProperty(container, 'scrollHeight', {
    get: () => 1000,
    configurable: true,
  });
  Object.defineProperty(container, 'scrollWidth', {
    get: () => 800,
    configurable: true,
  });
  document.body.appendChild(container);
  const toDataURL = jest.fn(() => 'data:image/jpeg;base64,safari');

  let captured: { width?: number; height?: number } | undefined;
  mockHtml2Canvas.mockImplementation(
    (
      _element,
      options: {
        width?: number;
        height?: number;
        onclone: (document: Document, clone: HTMLElement) => void;
      },
    ) => {
      // A clone that reports nothing usable must not shrink the capture.
      const clone = document.createElement('div');
      options.onclone(document, clone);
      captured = options;
      return Promise.resolve({ toDataURL });
    },
  );

  const handler = downloadAsImageOptimized('div', 'Chart');
  await handler(syntheticEventFor(container));

  expect(captured?.height).toBe(1000);
  expect(captured?.width).toBe(800);

  document.body.removeChild(container);
});

test('forwards both bound toast callbacks to forceLoadAllCharts', async () => {
  const el = document.createElement('div');
  document.body.appendChild(el);
  const addInfoToast = jest.fn();

  await downloadAsImageOptimized(
    '.dashboard',
    'test',
    false,
    undefined,
    {},
    mockAddWarningToast,
    addInfoToast,
  )(syntheticEventFor(el));

  expect(forceLoadAllCharts).toHaveBeenCalledWith(
    el,
    undefined,
    mockAddWarningToast,
    addInfoToast,
  );
  document.body.removeChild(el);
});

test('filterCssVariables filters out custom CSS properties starting with -- (#45885)', () => {
  const dummyElement = document.createElement('div');
  // Called with (element, propName) by dom-to-image-more
  expect(filterCssVariables(dummyElement, '--ant-color-primary')).toBe(false);
  expect(filterCssVariables(dummyElement, '--custom-var')).toBe(false);
  expect(filterCssVariables(dummyElement, 'color')).toBe(true);
  expect(filterCssVariables(dummyElement, 'background-color')).toBe(true);
  expect(filterCssVariables(dummyElement, 'font-size')).toBe(true);

  // Called directly with (propName)
  expect(filterCssVariables('--ant-color-primary')).toBe(false);
  expect(filterCssVariables('--custom-var')).toBe(false);
  expect(filterCssVariables('color')).toBe(true);
  expect(filterCssVariables('background-color')).toBe(true);
  expect(filterCssVariables('font-size')).toBe(true);
});

test('passes a style filter excluding CSS custom properties to dom-to-image (clone path)', async () => {
  const { container, cleanup } = buildScrollableChartElement();

  const handler = downloadAsImageOptimized(
    'div',
    'Bar Chart',
    undefined,
    undefined,
    undefined,
    mockAddWarningToast,
  );
  await handler(syntheticEventFor(container));

  const [jpegCall] = mockToJpeg.mock.calls;
  const [, options] = jpegCall;
  // Ant Design theming puts ~440 `--*` custom properties on every element, and
  // dom-to-image-more copies all of them onto every cloned node.
  expect(typeof options.filterStyles).toBe('function');
  expect(options.filterStyles(container, '--ant-color-primary')).toBe(false);
  expect(options.filterStyles(container, '--colorBgContainer')).toBe(false);
  // Real properties are copied as their resolved values and must pass through.
  expect(options.filterStyles(container, 'color')).toBe(true);
  expect(options.filterStyles(container, 'font-size')).toBe(true);
  expect(options.filterStyles(container, 'background-color')).toBe(true);

  cleanup();
});

test('passes a style filter excluding CSS custom properties to dom-to-image (ag-grid path)', async () => {
  jest.useFakeTimers();
  const { container, agContainer, cleanup } = buildAgGridElement();
  attachMockApi(agContainer);

  const handler = downloadAsImageOptimized(
    'div',
    'My Chart',
    undefined,
    undefined,
    undefined,
    mockAddWarningToast,
  );
  const exportPromise = handler(syntheticEventFor(container));
  await jest.runAllTimersAsync();
  await exportPromise;

  const [jpegCall] = mockToJpeg.mock.calls;
  const [, options] = jpegCall;
  expect(typeof options.filterStyles).toBe('function');
  expect(options.filterStyles(container, '--ant-color-primary')).toBe(false);
  expect(options.filterStyles(container, 'color')).toBe(true);

  cleanup();
  jest.useRealTimers();
});
