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

import {
  getContrastingColor,
  addAlpha,
  hexToRgb,
  rgbToHex,
  rgbaToHex,
  forceHexAlpha,
  getAnalogousColors,
} from '@superset-ui/core';

test('color utils getContrastingColor when called with 3-digit hex color', () => {
  const color = getContrastingColor('#000');
  expect(color).toBe('#FFF');
});

test('color utils getContrastingColor when called with 6-digit hex color', () => {
  const color = getContrastingColor('#000000');
  expect(color).toBe('#FFF');
});

test('color utils getContrastingColor when called with no # prefix hex color', () => {
  const color = getContrastingColor('000000');
  expect(color).toBe('#FFF');
});

test('color utils getContrastingColor when called with rgb color', () => {
  const color = getContrastingColor('rgb(0, 0, 0)');
  expect(color).toBe('#FFF');
});

test('color utils getContrastingColor when called with thresholds', () => {
  const color1 = getContrastingColor('rgb(255, 255, 255)');
  const color2 = getContrastingColor('rgb(255, 255, 255)', 255);
  expect(color1).toBe('#000');
  expect(color2).toBe('#FFF');
});

test('color utils getContrastingColor when called with other CSS colors', () => {
  expect(getContrastingColor('rgba(0, 0, 0, 0.1)')).toBe('#FFF');
  expect(getContrastingColor('hsl(0, 0%, 100%)')).toBe('#000');
  expect(getContrastingColor('white')).toBe('#000');
});

test('color utils getContrastingColor when called with invalid color, throw error', () => {
  expect(() => {
    getContrastingColor('#00000');
  }).toThrow();
  expect(() => {
    getContrastingColor('not a color');
  }).toThrow();
});

test('color utils addAlpha adds 20% opacity to black', () => {
  expect(addAlpha('#000000', 0.2)).toBe('#00000033');
});
test('color utils addAlpha adds 50% opacity to white', () => {
  expect(addAlpha('#FFFFFF', 0.5)).toBe('#FFFFFF80');
});
test('color utils addAlpha should apply transparent alpha', () => {
  expect(addAlpha('#000000', 0)).toBe('#00000000');
});
test('color utils addAlpha should apply fully opaque', () => {
  expect(addAlpha('#000000', 1)).toBe('#000000FF');
});
test('color utils addAlpha opacity should be between 0 and 1', () => {
  expect(() => {
    addAlpha('#000000', 2);
  }).toThrow();
  expect(() => {
    addAlpha('#000000', -1);
  }).toThrow();
});

test('color utils hexToRgb convert 3 digits hex', () => {
  expect(hexToRgb('#fff')).toBe('rgb(255, 255, 255)');
});
test('color utils hexToRgb convert 6 digits hex', () => {
  expect(hexToRgb('#ffffff')).toBe('rgb(255, 255, 255)');
});
test('color utils hexToRgb convert invalid hex', () => {
  expect(hexToRgb('#ffffffffffffff')).toBe('rgb(0, 0, 0)');
});

test('color utils rgbToHex convert rgb to hex - white', () => {
  expect(rgbToHex(255, 255, 255)).toBe('#ffffff');
});
test('color utils rgbToHex convert rgb to hex - black', () => {
  expect(rgbToHex(0, 0, 0)).toBe('#000000');
});

test('color utils rgbaToHex omits the alpha channel for opaque colors', () => {
  expect(rgbaToHex({ r: 255, g: 0, b: 0 })).toBe('#ff0000');
  expect(rgbaToHex({ r: 255, g: 0, b: 0, a: 1 })).toBe('#ff0000');
});
test('color utils rgbaToHex appends the alpha channel for translucent colors', () => {
  expect(rgbaToHex({ r: 0, g: 150, b: 0, a: 0.2 })).toBe('#00960033');
  expect(rgbaToHex({ r: 0, g: 0, b: 0, a: 0.5 })).toBe('#00000080');
});
test('color utils rgbaToHex fully transparent colors keep an explicit 00 alpha', () => {
  expect(rgbaToHex({ r: 255, g: 255, b: 255, a: 0 })).toBe('#ffffff00');
});
test('color utils rgbaToHex zero-pads single-digit channels', () => {
  expect(rgbaToHex({ r: 1, g: 2, b: 3 })).toBe('#010203');
});
test('color utils rgbaToHex rounds fractional channel values', () => {
  expect(rgbaToHex({ r: 254.6, g: 0.4, b: 0 })).toBe('#ff0000');
});
test('color utils rgbaToHex clamps out-of-range channel and alpha values', () => {
  expect(rgbaToHex({ r: 300, g: -10, b: 0 })).toBe('#ff0000');
  expect(rgbaToHex({ r: 0, g: 0, b: 0, a: 1.5 })).toBe('#000000');
  expect(rgbaToHex({ r: 0, g: 0, b: 0, a: -0.5 })).toBe('#00000000');
});

test('color utils forceHexAlpha appends 60% alpha to a 6-digit hex string', () => {
  expect(forceHexAlpha('#ff0000')).toBe('#ff000099');
});
test('color utils forceHexAlpha adds the # prefix when missing', () => {
  expect(forceHexAlpha('ff0000')).toBe('#ff000099');
});
test('color utils forceHexAlpha replaces the existing alpha on an 8-digit hex string', () => {
  expect(forceHexAlpha('#ff000033')).toBe('#ff000099');
});
test('color utils forceHexAlpha converts an RGBColor object using 60% alpha', () => {
  expect(forceHexAlpha({ r: 255, g: 0, b: 0 })).toBe('#ff000099');
});
test('color utils forceHexAlpha overrides the alpha of a translucent RGBColor object', () => {
  expect(forceHexAlpha({ r: 0, g: 150, b: 0, a: 0.2 })).toBe('#00960099');
});
test('color utils forceHexAlpha expands a shorthand 3-digit hex string before adding alpha', () => {
  expect(forceHexAlpha('#fff')).toBe('#ffffff99');
});
test('color utils forceHexAlpha expands a shorthand 4-digit hex string before replacing alpha', () => {
  expect(forceHexAlpha('#ff03')).toBe('#ffff0099');
});

// Expected values come from the previous implementation,
// so the generated palettes stay the same
test('color utils getAnalogousColors interleaves the analogous colors of each base color', () => {
  expect(getAnalogousColors(['#1f77b4', '#ff7f0e'], 3)).toEqual([
    '#1f77b4',
    '#ff7f0e',
    '#1f59b4',
    '#ffaf0e',
    '#1f3bb4',
    '#ffdf0e',
  ]);
});

test('color utils getAnalogousColors keeps the hue spread for an odd number of colors', () => {
  expect(getAnalogousColors(['#e04355'], 4)).toEqual([
    '#e04365',
    '#e04345',
    '#e06043',
    '#e08043',
  ]);
});
