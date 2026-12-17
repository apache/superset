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

import { mmToPx, resolvePrintableArea } from './units';

const NO_MARGINS = { top: 0, right: 0, bottom: 0, left: 0 };

test.each([-1, NaN, Infinity, -Infinity])(
  'rejects invalid margin %s',
  value => {
    expect(() =>
      resolvePrintableArea({
        paper: 'A4',
        orientation: 'portrait',
        marginsMm: { ...NO_MARGINS, left: value },
      }),
    ).toThrow('finite and valid');
  },
);

test.each([0, -1, NaN, Infinity])(
  'rejects invalid paper dimension %s',
  value => {
    expect(() =>
      resolvePrintableArea({
        paper: { widthMm: value, heightMm: 100 },
        orientation: 'portrait',
        marginsMm: NO_MARGINS,
      }),
    ).toThrow('finite and valid');
  },
);

test('rejects a positive remaining width that floors to zero pixels', () => {
  expect(() =>
    resolvePrintableArea({
      paper: 'A4',
      orientation: 'portrait',
      marginsMm: { ...NO_MARGINS, left: 209.99 },
    }),
  ).toThrow('no printable area');
});

test('converts millimetres to CSS px at 96px per inch', () => {
  expect(mmToPx(25.4)).toBe(96);
  expect(mmToPx(254)).toBe(960);
});

test('A4 portrait with 10mm margins leaves a 718 x 1046 CSS px content box', () => {
  const area = resolvePrintableArea({
    paper: 'A4',
    orientation: 'portrait',
    marginsMm: { top: 10, right: 10, bottom: 10, left: 10 },
  });
  expect(area.pageWidthPx).toBeCloseTo(793.7, 1);
  expect(area.contentWidthPx).toBe(718);
  expect(area.contentHeightPx).toBe(1046);
});

test('landscape swaps page width and height', () => {
  const portrait = resolvePrintableArea({
    paper: 'Letter',
    orientation: 'portrait',
    marginsMm: NO_MARGINS,
  });
  const landscape = resolvePrintableArea({
    paper: 'Letter',
    orientation: 'landscape',
    marginsMm: NO_MARGINS,
  });
  expect(landscape.pageWidthPx).toBe(portrait.pageHeightPx);
  expect(landscape.pageHeightPx).toBe(portrait.pageWidthPx);
});

test('rejects margins that leave no printable area', () => {
  expect(() =>
    resolvePrintableArea({
      paper: { widthMm: 100, heightMm: 100 },
      orientation: 'portrait',
      marginsMm: { top: 10, right: 50, bottom: 10, left: 50 },
    }),
  ).toThrow('no printable area');
});

test('rejects finite paper values that overflow when converted to pixels', () => {
  expect(() =>
    resolvePrintableArea({
      paper: { widthMm: 1e308, heightMm: 297 },
      orientation: 'portrait',
      marginsMm: { top: 10, right: 10, bottom: 10, left: 10 },
    }),
  ).toThrow();
});
