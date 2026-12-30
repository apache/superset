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
import { colord } from 'colord';
import { Theme, ThemeAlgorithm } from '@apache-superset/core/theme';
import { ColorSchemeEnum, getBasicColorStyle } from '../../src';

const token = { colorSuccess: '#5ac189', colorError: '#e04355' };
const tint = (color: string) => colord(color).alpha(0.3).toRgbString();
const lightTheme = Theme.fromConfig({ token }).theme;
const darkTheme = Theme.fromConfig({
  token,
  algorithm: ThemeAlgorithm.DARK,
}).theme;

test('increase with the Green scheme uses the success background', () => {
  expect(getBasicColorStyle(5, ColorSchemeEnum.Green, lightTheme)).toEqual({
    arrow: '↑',
    arrowColor: ColorSchemeEnum.Green,
    backgroundColor: tint(lightTheme.colorSuccess),
  });
});

test('decrease with the Green scheme uses the error background', () => {
  expect(getBasicColorStyle(-5, ColorSchemeEnum.Green, lightTheme)).toEqual({
    arrow: '↓',
    arrowColor: ColorSchemeEnum.Red,
    backgroundColor: tint(lightTheme.colorError),
  });
});

test('the Red scheme reverses which direction is good', () => {
  expect(getBasicColorStyle(5, ColorSchemeEnum.Red, lightTheme)).toEqual({
    arrow: '↑',
    arrowColor: ColorSchemeEnum.Red,
    backgroundColor: tint(lightTheme.colorError),
  });
  expect(getBasicColorStyle(-5, ColorSchemeEnum.Red, lightTheme)).toEqual({
    arrow: '↓',
    arrowColor: ColorSchemeEnum.Green,
    backgroundColor: tint(lightTheme.colorSuccess),
  });
});

test('no change uses the neutral fill and no arrow', () => {
  expect(getBasicColorStyle(0, ColorSchemeEnum.Green, lightTheme)).toEqual({
    arrow: '',
    arrowColor: '',
    backgroundColor: lightTheme.colorFill,
  });
});

test('backgrounds follow the theme colors', () => {
  const custom = {
    colorSuccess: '#00ff00',
    colorError: '#ff0000',
    colorFill: '#eeeeee',
  };
  expect(
    [5, -5, 0].map(
      n => getBasicColorStyle(n, ColorSchemeEnum.Green, custom).backgroundColor,
    ),
  ).toEqual(['rgba(0, 255, 0, 0.3)', 'rgba(255, 0, 0, 0.3)', '#eeeeee']);
});

test('dark mode gets its own neutral fill, not the old hardcoded colors', () => {
  const light = getBasicColorStyle(0, ColorSchemeEnum.Green, lightTheme);
  const dark = getBasicColorStyle(0, ColorSchemeEnum.Green, darkTheme);
  expect(dark.backgroundColor).toBe(darkTheme.colorFill);
  expect(dark.backgroundColor).not.toBe(light.backgroundColor);
  [5, -5, 0]
    .flatMap(n =>
      [lightTheme, darkTheme].map(t =>
        getBasicColorStyle(n, ColorSchemeEnum.Green, t),
      ),
    )
    .forEach(({ backgroundColor }) =>
      expect(backgroundColor).not.toMatch(
        /rgba\((0,150,0|150,0,0|0,0,0),0\.2\)/,
      ),
    );
});
