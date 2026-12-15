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
import { fireEvent, render, screen } from 'spec/helpers/testing-library';
import WidgetTitleRow, {
  LEAST_TITLE_EMS,
  markerFit,
  MIN_TITLE_EMS,
} from './WidgetTitleRow';
import type { DraftChange } from './types';

const sizes = { row: 0, title: 0, tag: 0 };

const testOf = (element: HTMLElement) => element.dataset.test ?? '';

beforeAll(() => {
  Object.defineProperty(HTMLElement.prototype, 'clientWidth', {
    configurable: true,
    get(this: HTMLElement) {
      if (testOf(this) === 'canvas-widget-title-row') return sizes.row;
      if (testOf(this) === 'canvas-widget-title') {
        return Math.min(sizes.title, sizes.row);
      }
      return 0;
    },
  });
  Object.defineProperty(HTMLElement.prototype, 'scrollWidth', {
    configurable: true,
    get(this: HTMLElement) {
      return testOf(this) === 'canvas-widget-title' ? sizes.title : 0;
    },
  });
  Object.defineProperty(HTMLElement.prototype, 'offsetWidth', {
    configurable: true,
    get(this: HTMLElement) {
      return this.querySelector('[data-test="canvas-widget-mark"]')
        ? sizes.tag
        : 0;
    },
  });
});

const fit = (rowWidth: number, titleWidth = 80) =>
  markerFit({
    rowWidth,
    titleWidth,
    tagWidth: 60,
    dotWidth: 8,
    gap: 8,
    minTitleWidth: 64,
    leastTitleWidth: 32,
  });

test('the tag stays whole while the title keeps its readable minimum', () => {
  expect(fit(64 + 8 + 60)).toBe('tag');
  expect(fit(64 + 8 + 59)).toBe('dot');
});

test('a short title needs only its own width beside the tag', () => {
  expect(fit(30 + 8 + 60, 30)).toBe('tag');
  expect(fit(30 + 8 + 59, 30)).toBe('dot');
});

test('the dot goes too once the title would lose its last letter', () => {
  expect(fit(32 + 8 + 8)).toBe('dot');
  expect(fit(32 + 8 + 7)).toBe('none');
});

test('the minimums are a few characters of the title font', () => {
  expect(MIN_TITLE_EMS).toBeGreaterThanOrEqual(3);
  expect(MIN_TITLE_EMS).toBeLessThanOrEqual(5);
  expect(LEAST_TITLE_EMS).toBeLessThan(MIN_TITLE_EMS);
});

const KINDS: [DraftChange['kind'], string][] = [
  ['new', 'New'],
  ['edited', 'Edited'],
  ['moved', 'Moved'],
  ['resized', 'Resized'],
];

test.each(KINDS)('a roomy row shows the %s tag in full', (kind, label) => {
  Object.assign(sizes, { row: 300, title: 80, tag: 60 });
  render(<WidgetTitleRow title="Units sold" mark={kind} />);

  const mark = screen.getByTestId('canvas-widget-mark');
  expect(mark).toHaveTextContent(label);
  expect(mark).not.toHaveAttribute('data-collapsed');
});

test.each(KINDS)(
  'a narrow row collapses the %s tag to a labelled dot',
  (kind, label) => {
    Object.assign(sizes, { row: 110, title: 80, tag: 60 });
    render(<WidgetTitleRow title="Units sold" mark={kind} />);

    const dot = screen.getByRole('img', { name: label });
    expect(dot).toHaveAttribute('data-collapsed', 'true');
    expect(dot).toHaveTextContent('');
    expect(screen.getByTestId('canvas-widget-title')).toHaveTextContent(
      'Units sold',
    );
  },
);

test('the dot tells its kind in a tooltip', async () => {
  Object.assign(sizes, { row: 110, title: 80, tag: 60 });
  render(<WidgetTitleRow title="Units sold" mark="resized" />);

  fireEvent.mouseEnter(screen.getByRole('img', { name: 'Resized' }));

  expect(await screen.findByRole('tooltip')).toHaveTextContent('Resized');
});

test('a row with no tag needs no room for one', () => {
  Object.assign(sizes, { row: 40, title: 80, tag: 60 });
  render(<WidgetTitleRow title="Units sold" />);

  expect(screen.queryByTestId('canvas-widget-mark')).not.toBeInTheDocument();
});

test('the full title shows in a tooltip only when it is cut short', async () => {
  Object.assign(sizes, { row: 300, title: 80, tag: 60 });
  const { unmount } = render(<WidgetTitleRow title="Units sold" />);
  fireEvent.mouseEnter(screen.getByTestId('canvas-widget-title'));
  expect(screen.queryByRole('tooltip')).not.toBeInTheDocument();
  unmount();

  Object.assign(sizes, { row: 50, title: 80 });
  render(<WidgetTitleRow title="Units sold" />);
  fireEvent.mouseEnter(screen.getByTestId('canvas-widget-title'));
  expect(await screen.findByRole('tooltip')).toHaveTextContent('Units sold');
});

test('an unmeasured row keeps the tag whole', () => {
  Object.assign(sizes, { row: 0, title: 0, tag: 0 });
  render(<WidgetTitleRow title="Units sold" mark="moved" />);

  expect(screen.getByTestId('canvas-widget-mark')).toHaveTextContent('Moved');
});

test('a row too narrow for any of the title drops the marker', () => {
  Object.assign(sizes, { row: 20, title: 80, tag: 60 });
  render(<WidgetTitleRow title="Units sold" mark="moved" />);

  expect(screen.queryByTestId('canvas-widget-mark')).not.toBeInTheDocument();
  expect(screen.getByTestId('canvas-widget-title')).toHaveTextContent(
    'Units sold',
  );
});
