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
import { addHiddenColumns } from './addHiddenColumns';

const hidden = { config: { visible: false } };

const keysWithHidden = (
  shown: string[],
  columns: Parameters<typeof addHiddenColumns>[1],
) =>
  addHiddenColumns(
    shown.map(key => ({ key })),
    columns,
    ({ key }) => ({ key }),
  ).map(({ key }) => key);

test('addHiddenColumns puts a hidden column after the one it follows in the query', () => {
  const columns = [
    { key: 'a', ...hidden },
    { key: 'b' },
    { key: 'c', ...hidden },
    { key: 'd', ...hidden },
    { key: 'e', config: { visible: true } },
  ];

  expect(keysWithHidden(['b', 'e'], columns)).toEqual([
    'a',
    'b',
    'c',
    'd',
    'e',
  ]);
  // The order on screen wins over the order of the query.
  expect(keysWithHidden(['e', 'b'], columns)).toEqual([
    'a',
    'e',
    'b',
    'c',
    'd',
  ]);
});

test('addHiddenColumns leaves out columns that are missing for another reason', () => {
  expect(
    keysWithHidden(
      ['a'],
      [
        { key: 'a' },
        { key: 'removed by the viewer' },
        { key: '# metric', originalLabel: 'metric', ...hidden },
      ],
    ),
  ).toEqual(['a']);
});

test('addHiddenColumns returns nothing when the table shows no column', () => {
  expect(keysWithHidden([], [{ key: 'a', ...hidden }])).toEqual([]);
});
