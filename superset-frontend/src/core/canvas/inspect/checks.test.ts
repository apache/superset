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
import { findChecks } from './checks';

const noRef = () => undefined;

const mount = (html: string): HTMLElement => {
  const root = document.createElement('div');
  root.innerHTML = html;
  document.body.appendChild(root);
  return root;
};

/** Gives an element the box a browser would lay it out in; jsdom has none. */
function layout(
  element: Element,
  box: {
    width: number;
    height: number;
    scrollWidth?: number;
    scrollHeight?: number;
  },
) {
  jest.spyOn(element, 'getBoundingClientRect').mockReturnValue({
    x: 0,
    y: 0,
    top: 0,
    left: 0,
    right: box.width,
    bottom: box.height,
    width: box.width,
    height: box.height,
    toJSON: () => ({}),
  });
  Object.defineProperties(element, {
    clientWidth: { configurable: true, value: box.width },
    clientHeight: { configurable: true, value: box.height },
    scrollWidth: { configurable: true, value: box.scrollWidth ?? box.width },
    scrollHeight: { configurable: true, value: box.scrollHeight ?? box.height },
  });
}

/** Stands in for 2D canvas, which jsdom lacks: every pixel set, or none. */
function canvasPixels(painted: boolean) {
  jest.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(
    () =>
      ({
        drawImage: jest.fn(),
        getImageData: (
          _x: number,
          _y: number,
          width: number,
          height: number,
        ) => ({
          data: new Uint8ClampedArray(width * height * 4).fill(
            painted ? 255 : 0,
          ),
        }),
      }) as unknown as CanvasRenderingContext2D,
  );
}

afterEach(() => {
  jest.restoreAllMocks();
  document.body.innerHTML = '';
});

test('an alert in the widget is reported with its text', () => {
  const root = mount(
    `<div role="alert">This chart couldn't be drawn. <button>Details</button></div>`,
  );
  layout(root, { width: 400, height: 300 });

  expect(findChecks(root, 'settled', noRef)).toEqual([
    {
      kind: 'error',
      message: `Shows an alert: "This chart couldn't be drawn. Details"`,
    },
  ]);
});

test('a field marked invalid says why, when the page says it', () => {
  const root = mount(`
    <input aria-label="Email" aria-invalid="true" aria-errormessage="why" value="x" />
    <span id="why">Enter an email address</span>
  `);
  layout(root, { width: 400, height: 300 });

  expect(findChecks(root, 'settled', noRef)).toEqual([
    {
      kind: 'error',
      message: '"Email" is marked invalid: "Enter an email address"',
    },
  ]);
});

test('a widget that shows nothing is empty', () => {
  const root = mount('<div><div></div></div>');
  layout(root, { width: 400, height: 300 });

  expect(findChecks(root, 'settled', noRef)).toEqual([
    {
      kind: 'empty',
      message: 'Nothing shows: no text, no control and no painted pixel.',
    },
  ]);
});

test('a widget without a size on the page is empty', () => {
  const root = mount('<p>Revenue</p>');

  expect(findChecks(root, 'settled', noRef)).toEqual([
    {
      kind: 'empty',
      message: 'The widget takes no space on the page: it shows nothing.',
    },
  ]);
});

test('a blank chart is reported even beside a title', () => {
  const root = mount(
    '<h3>Revenue</h3><div><canvas width="600" height="300"></canvas></div>',
  );
  layout(root, { width: 640, height: 360 });
  layout(root.querySelector('canvas')!, { width: 600, height: 300 });

  canvasPixels(false);
  expect(findChecks(root, 'settled', noRef)).toEqual([
    {
      kind: 'empty',
      message:
        'A drawing is blank: nothing is painted on its 600x300px canvas.',
    },
  ]);

  canvasPixels(true);
  expect(findChecks(root, 'settled', noRef)).toEqual([]);
});

test('a chart drawn on stacked canvases is blank only when every layer is', () => {
  const root = mount(
    '<div><canvas width="600" height="300"></canvas><canvas width="600" height="300"></canvas></div>',
  );
  layout(root, { width: 640, height: 360 });
  const [chart, hover] = Array.from(root.querySelectorAll('canvas'));
  layout(chart, { width: 600, height: 300 });
  layout(hover, { width: 600, height: 300 });
  jest
    .spyOn(HTMLCanvasElement.prototype, 'getContext')
    .mockImplementation(function getContext(this: HTMLCanvasElement) {
      return {
        drawImage: (source: HTMLCanvasElement) => {
          (this as HTMLCanvasElement & { source?: Element }).source = source;
        },
        getImageData: (
          _x: number,
          _y: number,
          width: number,
          height: number,
        ) => ({
          data: new Uint8ClampedArray(width * height * 4).fill(
            (this as HTMLCanvasElement & { source?: Element }).source === chart
              ? 255
              : 0,
          ),
        }),
      } as unknown as CanvasRenderingContext2D;
    });

  expect(findChecks(root, 'settled', noRef)).toEqual([]);
});

test('content larger than a scrolling box overflows; a clipping box cuts it off', () => {
  const root = mount(`
    <div class="table" style="overflow-x: visible; overflow-y: auto">
      <span class="label" style="overflow-x: hidden; overflow-y: hidden">A very long region name</span>
    </div>
  `);
  layout(root, { width: 400, height: 300 });
  layout(root.querySelector('.table')!, {
    width: 400,
    height: 200,
    scrollHeight: 500,
  });
  layout(root.querySelector('.label')!, {
    width: 80,
    height: 20,
    scrollWidth: 150,
  });

  expect(findChecks(root, 'settled', noRef)).toEqual([
    {
      kind: 'overflow',
      message:
        'The part reading "A very long region name" scrolls: its content is 300px taller than its 400x200px box.',
    },
    {
      kind: 'clipped',
      message:
        'The part reading "A very long region name" is cut off: its content is 70px wider than its 80x20px box.',
    },
  ]);
});

test('a widget still loading says so instead of calling itself empty', () => {
  const root = mount('<div aria-busy="true"></div>');
  layout(root, { width: 400, height: 300 });

  expect(findChecks(root, 'busy', noRef)).toEqual([
    {
      kind: 'busy',
      message:
        'Still loading: part of the widget is marked busy. Inspect it again shortly.',
    },
  ]);
});

test('checks name the element by ref when the outline gave it one', () => {
  const root = mount('<input aria-label="Email" aria-invalid="true" />');
  layout(root, { width: 400, height: 300 });
  const input = root.querySelector('input')!;
  layout(input, { width: 200, height: 32 });

  expect(
    findChecks(root, 'settled', element =>
      element === input ? 'e7' : undefined,
    ),
  ).toEqual([
    { kind: 'error', message: '"Email" is marked invalid.', ref: 'e7' },
  ]);
});

test('at most twenty checks are reported', () => {
  const root = mount(
    Array.from({ length: 25 }, (_, i) => `<p role="alert">Error ${i}</p>`).join(
      '',
    ),
  );
  layout(root, { width: 400, height: 300 });

  expect(findChecks(root, 'settled', noRef)).toHaveLength(20);
});
