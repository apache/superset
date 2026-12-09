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
import tinycolor from 'tinycolor2';

/** Minimum contrast WCAG 2.2 SC 1.4.3 requires for normal-size text. */
export const MIN_TEXT_CONTRAST = 4.5;

// `color` composited over the opaque color `base`.
const compositeOver = (color: string, base: tinycolor.ColorFormats.RGB) => {
  const { r, g, b, a } = tinycolor(color).toRgb();
  return tinycolor({
    r: r * a + base.r * (1 - a),
    g: g * a + base.g * (1 - a),
    b: b * a + base.b * (1 - a),
  });
};

/**
 * WCAG contrast ratio of `foreground` on `background`.
 *
 * Translucent colors are composited the way they are drawn: `background` over
 * `page`, then `foreground` over the result. `tinycolor.readability` alone
 * ignores alpha and scores a 50% white as if it were opaque.
 */
export function getContrastRatio(
  foreground: string,
  background: string,
  page: string,
): number {
  const surface = compositeOver(background, tinycolor(page).toRgb());
  return tinycolor.readability(
    compositeOver(foreground, surface.toRgb()),
    surface,
  );
}
