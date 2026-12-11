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
import { getContrastRatio, MIN_TEXT_CONTRAST } from './contrast';

test('scores opaque colors like the WCAG ratio', () => {
  expect(getContrastRatio('#000000', '#ffffff', '#ffffff')).toBeCloseTo(21, 5);
  expect(getContrastRatio('#ffffff', '#ffffff', '#ffffff')).toBeCloseTo(1, 5);
  expect(getContrastRatio('#227e9a', '#ffffff', '#ffffff')).toBeGreaterThan(
    MIN_TEXT_CONTRAST,
  );
});

test('composites a translucent background over the page', () => {
  // 85% black over white is #262626, which white text reads at 15.13:1; scored
  // as plain black it would be 21:1.
  expect(
    getContrastRatio('#ffffff', 'rgba(0, 0, 0, 0.85)', '#ffffff'),
  ).toBeCloseTo(15.13, 2);
});

test('composites a translucent foreground over the background', () => {
  // 50% white over #424242 is #a0a0a0: 3.89:1. Scored as opaque white it would
  // be 10.05:1.
  expect(
    getContrastRatio('rgba(255, 255, 255, 0.5)', '#424242', '#141414'),
  ).toBeCloseTo(3.89, 2);
  expect(getContrastRatio('#ffffff', '#424242', '#141414')).toBeCloseTo(
    10.05,
    2,
  );
});
