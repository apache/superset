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

/**
 * @fileoverview Physical page units to CSS pixels.
 *
 * Every layout number downstream is a CSS pixel, which is what Chromium's
 * print pipeline lays out in: 1 CSS px = 1/96 in, so 1 mm = 96 / 25.4 px
 * (about 3.7795). Page settings arrive in millimetres and are converted
 * exactly once, here.
 */

import type {
  MarginsMm,
  PaperSizeMm,
  PaperSizeName,
  PrintSettings,
  PrintableArea,
} from './types';

export const CSS_PX_PER_INCH = 96;
export const MM_PER_INCH = 25.4;

/** Portrait dimensions of the supported named paper sizes. */
export const PAPER_SIZES_MM: Record<PaperSizeName, PaperSizeMm> = {
  A4: { widthMm: 210, heightMm: 297 },
  A3: { widthMm: 297, heightMm: 420 },
  Letter: { widthMm: 215.9, heightMm: 279.4 },
  Legal: { widthMm: 215.9, heightMm: 355.6 },
  Tabloid: { widthMm: 279.4, heightMm: 431.8 },
};

export const mmToPx = (mm: number): number =>
  (mm / MM_PER_INCH) * CSS_PX_PER_INCH;

/**
 * Floors a pixel length, tolerating floating-point error from the mm
 * conversion so that, e.g., 959.9999999 counts as 960 rather than 959.
 */
const floorPx = (px: number): number => Math.floor(px + 1e-6);

/**
 * The printable content box for `settings`, in CSS px. Widths are floored so
 * a layout computed against them never overflows the page by a fraction of
 * a pixel and triggers a spurious extra page or horizontal clip.
 */
export function resolvePrintableArea(settings: PrintSettings): PrintableArea {
  const paper =
    typeof settings.paper === 'string'
      ? PAPER_SIZES_MM[settings.paper]
      : settings.paper;
  const landscape = settings.orientation === 'landscape';
  const widthMm = landscape ? paper.heightMm : paper.widthMm;
  const heightMm = landscape ? paper.widthMm : paper.heightMm;
  const m: MarginsMm = settings.marginsMm;

  if (
    ![widthMm, heightMm].every(value => Number.isFinite(value) && value > 0) ||
    ![m.top, m.right, m.bottom, m.left].every(
      value => Number.isFinite(value) && value >= 0,
    )
  ) {
    throw new Error(
      '[print] Page dimensions and margins must be finite and valid',
    );
  }

  const marginsPx: MarginsMm = {
    top: mmToPx(m.top),
    right: mmToPx(m.right),
    bottom: mmToPx(m.bottom),
    left: mmToPx(m.left),
  };
  const pageWidthPx = mmToPx(widthMm);
  const pageHeightPx = mmToPx(heightMm);
  const contentWidthPx = floorPx(
    pageWidthPx - marginsPx.left - marginsPx.right,
  );
  const contentHeightPx = floorPx(
    pageHeightPx - marginsPx.top - marginsPx.bottom,
  );

  if (
    ![
      pageWidthPx,
      pageHeightPx,
      contentWidthPx,
      contentHeightPx,
      ...Object.values(marginsPx),
    ].every(Number.isFinite) ||
    pageWidthPx > 6000 ||
    pageHeightPx > 6000 ||
    contentWidthPx <= 0 ||
    contentHeightPx <= 0
  ) {
    throw new Error('[print] Margins leave no printable area on the page');
  }

  return {
    pageWidthPx,
    pageHeightPx,
    marginsPx,
    contentWidthPx,
    contentHeightPx,
  };
}
