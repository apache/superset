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
import type { CanvasLike } from 'd3-cloud';
import {
  createSprites,
  createWordCloudLayout,
  placeWords,
  PlainObject,
  Word,
  WordAccessors,
} from '../src/chart/layout';

// jsdom has no 2D canvas, so these tests run the real d3-cloud layout on a
// minimal canvas stand-in. Each fillText call inks a solid box of
// CHAR_WIDTH * size per character by `size` pixels, so placed words can be
// checked against the same boxes.
const CHAR_WIDTH = 0.6;
const ASCENT = 0.8;

function textBox(word: Word) {
  const width = word.text.length * word.size * CHAR_WIDTH;
  return {
    x0: word.x! - width / 2,
    x1: word.x! + width / 2,
    y0: word.y! - word.size * ASCENT,
    y1: word.y! + word.size * (1 - ASCENT),
  };
}

function createFakeCanvas(): CanvasLike {
  let width = 1;
  let height = 1;
  let pixels = new Uint8ClampedArray(4);
  let offset = { x: 0, y: 0 };
  const saved: Array<typeof offset> = [];
  let font = '10px serif';
  const fontSize = () => Number(/([\d.]+)px/.exec(font)?.[1] ?? 10);

  const fill = (x: number, y: number, w: number, h: number, alpha: number) => {
    const xStart = Math.max(0, Math.floor(x));
    const xEnd = Math.min(width, Math.ceil(x + w));
    const yStart = Math.max(0, Math.floor(y));
    const yEnd = Math.min(height, Math.ceil(y + h));
    for (let row = yStart; row < yEnd; row += 1) {
      for (let col = xStart; col < xEnd; col += 1) {
        pixels[(row * width + col) * 4 + 3] = alpha;
      }
    }
  };

  const context = {
    fillStyle: '',
    strokeStyle: '',
    lineWidth: 1,
    lineJoin: '',
    textAlign: '',
    get font() {
      return font;
    },
    set font(value: string) {
      // Like a real canvas, ignore fonts it can't parse
      if (!value.includes('unparseable')) {
        font = value;
      }
    },
    save() {
      saved.push({ ...offset });
    },
    restore() {
      offset = saved.pop() ?? { x: 0, y: 0 };
    },
    translate(x: number, y: number) {
      offset = { x: offset.x + x, y: offset.y + y };
    },
    rotate() {},
    clearRect(x: number, y: number, w: number, h: number) {
      fill(x, y, w, h, 0);
    },
    measureText(text: string) {
      return { width: text.length * fontSize() * CHAR_WIDTH };
    },
    fillText(text: string, x: number, y: number) {
      const size = fontSize();
      const w = text.length * size * CHAR_WIDTH;
      fill(offset.x + x - w / 2, offset.y + y - size * ASCENT, w, size, 255);
    },
    strokeText() {},
    getImageData(x: number, y: number, w: number, h: number) {
      const data = new Uint8ClampedArray(w * h * 4);
      for (let row = 0; row < h; row += 1) {
        const start = ((y + row) * width + x) * 4;
        data.set(pixels.subarray(start, start + w * 4), row * w * 4);
      }
      return { data };
    },
  };

  const resize = () => {
    pixels = new Uint8ClampedArray(width * height * 4);
  };

  return {
    get width() {
      return width;
    },
    set width(value: number) {
      width = value;
      resize();
    },
    get height() {
      return height;
    },
    set height(value: number) {
      height = value;
      resize();
    },
    getContext: () => context,
  };
}

const accessors: WordAccessors = {
  text: d => String(d.name ?? ''),
  font: d => String(d.font ?? 'Arial'),
  fontWeight: () => 'bold',
  fontSize: d => Number(d.value),
  rotate: () => 0,
};

const layoutFor = () => createWordCloudLayout(createFakeCanvas);

const data: PlainObject[] = [
  { name: 'small', value: 12, series: 'a' },
  { name: 'largest', value: 40, series: 'b' },
  { name: 'medium', value: 24, series: 'c' },
  { name: 'tiny', value: 10, series: 'd' },
];

test('places every word inside the layout, without overlap, largest first', () => {
  const layout = layoutFor();
  const sprites = createSprites(layout, data, accessors, 2);
  const words = placeWords(layout, sprites, [400, 300]);

  expect(words.map(w => w.text)).toEqual([
    'largest',
    'medium',
    'small',
    'tiny',
  ]);

  const boxes = words.map(textBox);
  boxes.forEach(box => {
    expect(box.x0).toBeGreaterThanOrEqual(-200);
    expect(box.x1).toBeLessThanOrEqual(200);
    expect(box.y0).toBeGreaterThanOrEqual(-150);
    expect(box.y1).toBeLessThanOrEqual(150);
  });
  boxes.forEach((a, i) =>
    boxes.slice(i + 1).forEach(b => {
      const overlaps = a.x0 < b.x1 && b.x0 < a.x1 && a.y0 < b.y1 && b.y0 < a.y1;
      expect(overlaps).toBe(false);
    }),
  );
});

test('keeps data fields on placed words and truncates font sizes', () => {
  const layout = layoutFor();
  const sprites = createSprites(
    layout,
    [{ name: 'alpha', value: 20.9, series: 'x' }],
    accessors,
    2,
  );
  const [word] = placeWords(layout, sprites, [400, 300]);

  expect(word).toMatchObject({
    name: 'alpha',
    series: 'x',
    text: 'alpha',
    size: 20,
    font: 'Arial',
    weight: 'bold',
    rotate: 0,
  });
  expect(Number.isFinite(word.x)).toBe(true);
  expect(Number.isFinite(word.y)).toBe(true);
});

test('skips rows without text, without a positive size, or with a rejected font', () => {
  const layout = layoutFor();
  const sprites = createSprites(
    layout,
    [
      { name: '', value: 20 },
      { name: 'zero', value: 0 },
      { name: 'nan', value: 'not a number' },
      { name: 'badfont', value: 20, font: 'unparseable' },
      { name: 'kept', value: 20 },
    ],
    accessors,
    2,
  );

  expect(sprites.map(s => s.text)).toEqual(['kept']);
});

test('drops words that do not fit instead of overflowing the layout', () => {
  const layout = layoutFor();
  const sprites = createSprites(layout, data, accessors, 2);
  const words = placeWords(layout, sprites, [120, 40]);

  expect(words.length).toBeLessThan(data.length);
  words.map(textBox).forEach(box => {
    expect(box.x0).toBeGreaterThanOrEqual(-60);
    expect(box.x1).toBeLessThanOrEqual(60);
  });
});

test('reuses sprites across layout sizes', () => {
  const layout = layoutFor();
  const sprites = createSprites(layout, data, accessors, 2);

  expect(placeWords(layout, sprites, [120, 40]).length).toBeLessThan(
    data.length,
  );
  expect(placeWords(layout, sprites, [400, 300])).toHaveLength(data.length);
});
