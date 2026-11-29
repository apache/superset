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
import { EchartsTreemapColorConvention } from './types';

/** Color used for a value of exactly 0 (dark enough for white labels). */
export const NEUTRAL_COLOR = '#4c545e';
const KR_INCREASE = '#d63c3c';
const KR_DECREASE = '#2b62c4';
const US_INCREASE = '#30aa5a';
const US_DECREASE = '#de3c40';

export const DEFAULT_COLOR_RANGE = 5;

/** Border of cells that match the highlight condition (team mockup). */
export const HIGHLIGHT_BORDER_COLOR = '#FCC700';
export const HIGHLIGHT_BORDER_WIDTH = 3;

/**
 * Colors for increase / decrease, per convention.
 * - kr: increase red, decrease blue (Korean stock market style)
 * - us: increase green, decrease red (US stock market style)
 */
export function getConventionColors(
  convention: EchartsTreemapColorConvention = EchartsTreemapColorConvention.Kr,
): { increase: string; decrease: string } {
  return convention === EchartsTreemapColorConvention.Us
    ? { increase: US_INCREASE, decrease: US_DECREASE }
    : { increase: KR_INCREASE, decrease: KR_DECREASE };
}

function hexToRgb(hex: string): [number, number, number] {
  const value = parseInt(hex.slice(1), 16);
  // eslint-disable-next-line no-bitwise
  return [(value >> 16) & 255, (value >> 8) & 255, value & 255];
}

function rgbToHex([r, g, b]: [number, number, number]): string {
  return `#${[r, g, b]
    .map(c => Math.round(c).toString(16).padStart(2, '0'))
    .join('')}`;
}

function mix(from: string, to: string, ratio: number): string {
  const a = hexToRgb(from);
  const b = hexToRgb(to);
  return rgbToHex([
    a[0] + (b[0] - a[0]) * ratio,
    a[1] + (b[1] - a[1]) * ratio,
    a[2] + (b[2] - a[2]) * ratio,
  ]);
}

/**
 * Formats a value with an explicit sign for positive numbers (+2.1),
 * as usual for changes.
 */
export function formatSigned(
  formatter: (value: number) => string,
  value: number,
): string {
  const formatted = formatter(value);
  return value > 0 && !formatted.startsWith('+') ? `+${formatted}` : formatted;
}

/**
 * Returns a normalized color range: a positive finite number,
 * falling back to DEFAULT_COLOR_RANGE for invalid input.
 */
export function normalizeColorRange(range: unknown): number {
  const parsed = typeof range === 'string' ? parseFloat(range) : range;
  return typeof parsed === 'number' && Number.isFinite(parsed) && parsed > 0
    ? parsed
    : DEFAULT_COLOR_RANGE;
}

/**
 * Diverging color centered at 0.
 * - value 0 (or not a number) -> neutral gray
 * - |value| / range decides how close the color gets to the
 *   increase / decrease color
 * - |value| >= range -> the darkest color (clamped)
 */
export function getDivergingColor(
  value: number | null | undefined,
  range: number,
  convention: EchartsTreemapColorConvention = EchartsTreemapColorConvention.Kr,
): string {
  if (typeof value !== 'number' || !Number.isFinite(value) || value === 0) {
    return NEUTRAL_COLOR;
  }
  const { increase, decrease } = getConventionColors(convention);
  const ratio = Math.min(Math.abs(value) / normalizeColorRange(range), 1);
  return mix(NEUTRAL_COLOR, value > 0 ? increase : decrease, ratio);
}
