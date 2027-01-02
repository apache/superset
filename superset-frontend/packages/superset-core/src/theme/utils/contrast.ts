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
import { colord, extend, type RgbColor } from 'colord';
import namesPlugin from 'colord/plugins/names';

// theme configs can use color names such as `white`
extend([namesPlugin]);

/** Minimum contrast WCAG 2.2 SC 1.4.3 requires for normal-size text. */
export const MIN_TEXT_CONTRAST = 4.5;

// `color` composited over the opaque color `base`, in the 8-bit channels a
// screen draws it in.
const compositeOver = (color: string, base: RgbColor): RgbColor => {
  const { r, g, b, a } = colord(color).toRgb();
  const channel = (value: number, under: number) =>
    Math.round(value * a + under * (1 - a));
  return {
    r: channel(r, base.r),
    g: channel(g, base.g),
    b: channel(b, base.b),
  };
};

// WCAG 2.2 relative luminance of an opaque color.
const relativeLuminance = ({ r, g, b }: RgbColor): number => {
  const channel = (value: number) => {
    const part = value / 255;
    return part <= 0.03928 ? part / 12.92 : ((part + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b);
};

/**
 * WCAG contrast ratio of `foreground` on `background`.
 *
 * Translucent colors are composited the way they are drawn: `background` over
 * `page`, then `foreground` over the result. A ratio taken from the colors as
 * given ignores alpha and scores a 50% white as if it were opaque. The ratio
 * itself is computed here because colord's `contrast()` truncates it to two
 * decimals, which a threshold comparison should not depend on.
 */
export function getContrastRatio(
  foreground: string,
  background: string,
  page: string,
): number {
  const surface = compositeOver(background, colord(page).toRgb());
  const [darker, lighter] = [
    relativeLuminance(compositeOver(foreground, surface)),
    relativeLuminance(surface),
  ].sort((first, second) => first - second);
  return (lighter + 0.05) / (darker + 0.05);
}
