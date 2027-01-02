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
import { getSpotlightLinkColors } from './spotlightLinks';
import type { SupersetTheme } from '../types';

const tokens = (overrides: Partial<SupersetTheme> = {}) =>
  ({
    colorLink: '#227e9a',
    colorLinkHover: '#60a5b3',
    colorLinkActive: '#145973',
    colorBgSpotlight: 'rgba(0, 0, 0, 0.85)',
    colorTextLightSolid: '#ffffff',
    colorBgContainer: '#ffffff',
    ...overrides,
  }) as SupersetTheme;

test('replaces link colors that do not read on the dark surface with its text color', () => {
  // The surface is #262626 over white: the link is 3.26:1 and the pressed
  // color 1.95:1, the hover color is 5.43:1.
  expect(getSpotlightLinkColors(tokens())).toEqual({
    color: '#ffffff',
    hover: '#60a5b3',
    active: '#ffffff',
  });
});

test('keeps a link color that reads on the surface', () => {
  expect(getSpotlightLinkColors(tokens({ colorLink: '#8fd0e8' })).color).toBe(
    '#8fd0e8',
  );
});

test('never replaces a link color with a text color that scores no better', () => {
  // On a light spotlight surface white would be 1.09:1; the link is 4.2:1.
  expect(
    getSpotlightLinkColors(tokens({ colorBgSpotlight: '#f5f5f5' })).color,
  ).toBe('#227e9a');
});

test('scores translucent colors over the surface they are drawn on', () => {
  // 50% white over #424242 is 3.89:1, which opaque white would not be.
  expect(
    getSpotlightLinkColors(
      tokens({
        colorLink: '#ffffff',
        colorLinkHover: 'rgba(255, 255, 255, 0.5)',
        colorBgSpotlight: '#424242',
        colorBgContainer: '#141414',
      }),
    ),
  ).toMatchObject({ color: '#ffffff', hover: '#ffffff' });
});
