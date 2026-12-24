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
import { VizType } from '@superset-ui/core';
import {
  semanticViewOrderByProps,
  semanticViewRawOrderby,
} from '../../src/utils/semanticViewSortMetrics';

test('semanticViewOrderByProps offers asc and desc for each selected column', () => {
  expect(
    semanticViewOrderByProps(
      {
        viz_type: { value: VizType.Table },
        all_columns: { value: ['state', 'name', 'state'] },
      },
      VizType.Table,
    ),
  ).toEqual({
    choices: [
      [JSON.stringify(['state', true]), expect.any(String)],
      [JSON.stringify(['state', false]), expect.any(String)],
      [JSON.stringify(['name', true]), expect.any(String)],
      [JSON.stringify(['name', false]), expect.any(String)],
    ],
  });
});

test('semanticViewOrderByProps offers choices when viz_type is not a control', () => {
  expect(
    semanticViewOrderByProps(
      { all_columns: { value: ['state'] } },
      VizType.Handlebars,
    ).choices,
  ).toHaveLength(2);
});

test.each([
  ['no controls', undefined],
  [
    'no Columns control yet (one-pass rebuild)',
    { viz_type: { value: VizType.TableAgGrid } },
  ],
  [
    "another chart's controls (viz switch)",
    { viz_type: { value: VizType.Bar }, all_columns: { value: ['state'] } },
  ],
])(
  'semanticViewOrderByProps leaves the choices unset with %s',
  (_, controls) => {
    expect(semanticViewOrderByProps(controls, VizType.TableAgGrid)).toEqual({});
  },
);

test('semanticViewRawOrderby keeps only orderings on selected physical columns', () => {
  expect(
    semanticViewRawOrderby(
      [
        ['artist_name', false],
        ['played_at', false],
        ['song_name', true],
      ],
      ['played_at', 'song_name'],
    ),
  ).toEqual([
    ['played_at', false],
    ['song_name', true],
  ]);
});

test('semanticViewRawOrderby drops adhoc orderings and handles empty input', () => {
  expect(
    semanticViewRawOrderby(
      [
        [
          {
            sqlExpression: 'played_at',
            label: 'played_at',
            expressionType: 'SQL',
          },
          true,
        ],
      ],
      ['played_at'],
    ),
  ).toEqual([]);
  expect(semanticViewRawOrderby(undefined, ['played_at'])).toEqual([]);
  expect(semanticViewRawOrderby([['played_at', true]], undefined)).toEqual([]);
});
