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
 * @fileoverview What a `<canvas>` shows, read without touching it.
 *
 * The canvas is copied onto a small canvas of our own and read there. Asking
 * the canvas itself for a 2D context would fix its kind for good, and break
 * a WebGL library that hasn't drawn yet.
 */

const PROBE_SIZE = 64;

/**
 * The canvas's pixels, scaled down, or undefined when they can't be read: a
 * canvas tainted by another origin's images, or a browser without 2D canvas.
 */
function sample(canvas: HTMLCanvasElement): Uint8ClampedArray | undefined {
  if (!canvas.width || !canvas.height) return new Uint8ClampedArray();
  const probe = canvas.ownerDocument.createElement('canvas');
  probe.width = Math.min(canvas.width, PROBE_SIZE);
  probe.height = Math.min(canvas.height, PROBE_SIZE);
  try {
    const context = probe.getContext('2d', { willReadFrequently: true });
    if (!context) return undefined;
    context.drawImage(canvas, 0, 0, probe.width, probe.height);
    return context.getImageData(0, 0, probe.width, probe.height).data;
  } catch {
    return undefined;
  }
}

/**
 * Whether anything is drawn on the canvas. True when that can't be told, so
 * an unreadable canvas is never reported as blank.
 */
export function isPainted(canvas: HTMLCanvasElement): boolean {
  const pixels = sample(canvas);
  if (pixels === undefined) return true;
  for (let alpha = 3; alpha < pixels.length; alpha += 4) {
    if (pixels[alpha] > 0) return true;
  }
  return false;
}

/** A short digest of what the canvas shows, to tell when it stops changing. */
export function digest(canvas: HTMLCanvasElement): string {
  const pixels = sample(canvas);
  if (pixels === undefined) return '?';
  let hash = 0x811c9dc5;
  for (let i = 0; i < pixels.length; i += 1) {
    hash = Math.imul(hash ^ pixels[i], 0x01000193);
  }
  return `${canvas.width}x${canvas.height}:${(hash >>> 0).toString(36)}`;
}
