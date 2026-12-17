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

import { renderHook } from '@testing-library/react';
import { autoScrollStep, flipDelta, translationOf, useFlip } from './motion';

test('translationOf reads the offset out of a computed translate', () => {
  expect(translationOf('12px -7.5px')).toEqual({ x: 12, y: -7.5 });
  expect(translationOf('12px')).toEqual({ x: 12, y: 0 });
  expect(translationOf('12px -7.5px 3px')).toEqual({ x: 12, y: -7.5 });
});

test('translationOf is nought for none and empty', () => {
  expect(translationOf('none')).toEqual({ x: 0, y: 0 });
  expect(translationOf('')).toEqual({ x: 0, y: 0 });
});

test('useFlip slides with translate, leaving transform to the stylesheet', () => {
  const grid = document.createElement('div');
  const child = document.createElement('div');
  child.dataset.flipId = 'a';
  grid.appendChild(child);
  let top = 0;
  Object.defineProperties(child, {
    offsetLeft: { get: () => 0 },
    offsetTop: { get: () => top },
    offsetWidth: { get: () => 100 },
    offsetHeight: { get: () => 40 },
  });
  // The flush between the two writes is where the slide starts from.
  const startedAt: string[] = [];
  child.getBoundingClientRect = () => {
    startedAt.push(child.style.translate);
    return new DOMRect();
  };
  const ref = { current: grid };
  const { rerender } = renderHook(() =>
    useFlip(ref, true, undefined, undefined, 'translate 0.2s ease-out'),
  );

  top = 56;
  rerender();

  expect(startedAt).toEqual(['0px -56px']);
  expect(child.style.translate).toBe('');
  expect(child.style.transform).toBe('');
  expect(child.style.transition).toBe('translate 0.2s ease-out');
});

test('flipDelta points from the new box back to where the old one was drawn', () => {
  const was = { left: 0, top: 0, width: 100, height: 40 };
  const is = { left: 0, top: 56, width: 100, height: 40 };
  expect(flipDelta(was, is, { x: 0, y: 0 })).toEqual({ x: 0, y: -56 });
  // Mid-slide, or in the hand: it picks up from where it is drawn.
  expect(flipDelta(was, is, { x: 30, y: 20 })).toEqual({ x: 30, y: -36 });
});

test('flipDelta is nothing when the box is drawn where it already is', () => {
  const box = { left: 10, top: 10, width: 1, height: 1 };
  expect(flipDelta(box, box, { x: 0, y: 0 })).toBeUndefined();
  expect(flipDelta(box, { ...box, left: 40 }, { x: 30, y: 0 })).toBeUndefined();
});

test('autoScrollStep is still away from the edges', () => {
  expect(autoScrollStep(400, 0, 800, 48, 24)).toBe(0);
  expect(autoScrollStep(48, 0, 800, 48, 24)).toBe(0);
  expect(autoScrollStep(752, 0, 800, 48, 24)).toBe(0);
});

test('autoScrollStep scrolls towards the nearer edge, faster the nearer', () => {
  expect(autoScrollStep(24, 0, 800, 48, 24)).toBe(-12);
  expect(autoScrollStep(0, 0, 800, 48, 24)).toBe(-24);
  expect(autoScrollStep(-20, 0, 800, 48, 24)).toBe(-24);
  expect(autoScrollStep(776, 0, 800, 48, 24)).toBe(12);
  expect(autoScrollStep(900, 0, 800, 48, 24)).toBe(24);
});

test('autoScrollStep never scrolls with no margin', () => {
  expect(autoScrollStep(0, 0, 800, 0, 24)).toBe(0);
});
