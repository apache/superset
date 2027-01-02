/*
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
import CloudLayout from 'd3-cloud';
import type { CanvasFactory, CloudSprite } from 'd3-cloud';

export type PlainObject = Record<string, unknown>;

/**
 * A placed word, ready to render. It keeps the fields of the data row it
 * came from, so encoders can still read them (e.g. the color field).
 */
export type Word = {
  text: string;
  size: number;
  x?: number;
  y?: number;
  rotate?: number;
  font?: string;
  weight?: string | number;
};

export interface WordAccessors {
  text: (d: PlainObject) => string;
  font: (d: PlainObject) => string;
  fontWeight: (d: PlainObject) => string | number;
  fontSize: (d: PlainObject) => number;
  rotate: (d: PlainObject) => number;
}

export type WordSprite = CloudSprite<PlainObject, never>;

/**
 * A layout bounded to its size, as d3-cloud 1.x was. 2.x lets words overflow
 * the layout size by default.
 */
export function createWordCloudLayout(canvas?: CanvasFactory): CloudLayout {
  const layout = new CloudLayout().overflow(false);
  return canvas ? layout.canvas(canvas) : layout;
}

/**
 * Rasterizes one sprite per data row, largest first. Accessors run in data
 * order (rotation draws from a seeded random source), and font sizes are
 * truncated to whole pixels, both as d3-cloud 1.x did. Rows whose text can't
 * be drawn are skipped rather than failing the whole chart.
 */
export function createSprites(
  layout: CloudLayout,
  data: PlainObject[],
  accessors: WordAccessors,
  padding: number,
): WordSprite[] {
  const prepared = data.map(datum => ({
    datum,
    text: accessors.text(datum),
    font: accessors.font(datum),
    weight: accessors.fontWeight(datum),
    size: Math.trunc(Number(accessors.fontSize(datum))) || 0,
    rotate: accessors.rotate(datum),
  }));
  // Array.prototype.sort is stable, so equal sizes keep their data order
  prepared.sort((a, b) => b.size - a.size);

  const sprites: WordSprite[] = [];
  prepared.forEach(({ datum, text, font, weight, size, rotate }) => {
    if (!text || size <= 0) {
      return;
    }
    try {
      const sprite = layout.getSprite(text, {
        datum,
        font,
        weight,
        size,
        rotate,
        padding,
      });
      if (sprite) {
        sprites.push(sprite);
      }
    } catch {
      // d3-cloud 2.x throws on a font the canvas rejects; 1.x drew such words
      // in the previous font. Leave the word out instead.
    }
  });
  return sprites;
}

/**
 * Places sprites in order on a cleared layout of the given size and returns
 * the words that fit, centered on [0, 0].
 */
export function placeWords(
  layout: CloudLayout,
  sprites: WordSprite[],
  size: [number, number],
): Word[] {
  layout.size(size).clear();
  const words: Word[] = [];
  sprites.forEach(sprite => {
    const placed = layout.place(sprite);
    if (placed) {
      words.push({
        ...placed.datum,
        text: placed.text,
        size: placed.size,
        x: placed.x,
        y: placed.y,
        rotate: placed.rotate,
        font: placed.font,
        weight: placed.weight,
      });
    }
  });
  return words;
}
