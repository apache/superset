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
import { GenericDataType } from '@apache-superset/core/common';
import { getTimeFormatter } from '@superset-ui/core';
import { EMPTY_STRING, NULL_STRING } from '../../src/constants';
import {
  getTreeCrossFilterDataMask,
  getTreeCrossFilterKey,
  getTreeDrillFilters,
} from '../../src/Tree/crossFilter';

test('a configured name column is what the cross-filter sends', () => {
  const mask = getTreeCrossFilterDataMask({
    idColumn: 'id_column',
    idValue: 8,
    nameColumn: 'name_column',
    nameValue: 'New York City',
    selectedKeys: [],
  }).dataMask;

  expect(mask.extraFormData.filters).toEqual([
    { col: 'name_column', op: 'IN', val: ['New York City'] },
  ]);
  expect(mask.filterState.label).toBe('New York City');
  expect(mask.filterState.value).toBe('New York City');
  expect(mask.filterState.selectedValues).toEqual([
    getTreeCrossFilterKey('New York City'),
  ]);
});

test('clicking the selected node clears the filter', () => {
  const key = getTreeCrossFilterKey('New York City');
  const mask = getTreeCrossFilterDataMask({
    idColumn: 'id_column',
    idValue: 8,
    nameColumn: 'name_column',
    nameValue: 'New York City',
    selectedKeys: [key],
  }).dataMask;

  expect(mask.extraFormData.filters).toEqual([]);
  expect(mask.filterState.selectedValues).toBeNull();
});

test('the same name on two ids is one cross-filter', () => {
  const first = getTreeCrossFilterDataMask({
    idColumn: 'id_column',
    idValue: 2,
    nameColumn: 'name_column',
    nameValue: 'second_child',
    selectedKeys: [],
  }).dataMask;
  const second = getTreeCrossFilterDataMask({
    idColumn: 'id_column',
    idValue: 3,
    nameColumn: 'name_column',
    nameValue: 'second_child',
    selectedKeys: [],
  }).dataMask;

  expect(first.extraFormData.filters).toEqual([
    { col: 'name_column', op: 'IN', val: ['second_child'] },
  ]);
  expect(first.filterState.selectedValues).toEqual(
    second.filterState.selectedValues,
  );
});

test('a missing name stays distinct from an empty name', () => {
  const missing = getTreeCrossFilterDataMask({
    idColumn: 'id_column',
    idValue: 2,
    nameColumn: 'name_column',
    nameValue: null,
    selectedKeys: [],
  }).dataMask;
  const empty = getTreeCrossFilterDataMask({
    idColumn: 'id_column',
    idValue: 3,
    nameColumn: 'name_column',
    nameValue: '',
    selectedKeys: [],
  }).dataMask;

  expect(missing.extraFormData.filters).toEqual([
    { col: 'name_column', op: 'IS NULL' },
  ]);
  expect(empty.extraFormData.filters).toEqual([
    { col: 'name_column', op: 'IN', val: [''] },
  ]);
  expect(missing.filterState.label).toBe(NULL_STRING);
  expect(empty.filterState.label).toBe(EMPTY_STRING);
});

test('without a name column the chip shows the id', () => {
  const mask = getTreeCrossFilterDataMask({
    idColumn: 'id_column',
    idValue: 2024,
    selectedKeys: [],
  }).dataMask;

  expect(mask.filterState.label).toBe('2024');
  expect(mask.extraFormData.filters).toEqual([
    { col: 'id_column', op: 'IN', val: [2024] },
  ]);
});

test('a bigint id does not share a selection key with the same decimal string', () => {
  const bigintKey = getTreeCrossFilterKey(10n);
  const stringKey = getTreeCrossFilterKey('10');
  const mask = getTreeCrossFilterDataMask({
    idColumn: 'id_column',
    idValue: 10n,
    selectedKeys: [],
  }).dataMask;

  expect(bigintKey).toBe('[{"bigint":"10"}]');
  expect(bigintKey).not.toBe(stringKey);
  expect(mask.extraFormData.filters).toEqual([
    { col: 'id_column', op: 'IN', val: ['10'] },
  ]);
  expect(mask.filterState.selectedValues).toEqual([bigintKey]);
  expect(() => JSON.stringify(mask)).not.toThrow();
});

test('a temporal id is formatted on the chip and drilled as equality', () => {
  const epoch = Date.parse('2024-01-02T00:00:00.000Z');
  const formatted = getTimeFormatter()(new Date(epoch));
  const coltypeMapping = { created: GenericDataType.Temporal };
  const mask = getTreeCrossFilterDataMask({
    idColumn: 'created',
    idValue: epoch,
    selectedKeys: [],
    coltypeMapping,
  }).dataMask;

  expect(mask.filterState.label).toBe(formatted);
  expect(mask.filterState.label).not.toBe(String(epoch));
  expect(
    getTreeDrillFilters({
      idColumn: 'created',
      idValue: epoch,
      coltypeMapping,
    }),
  ).toEqual([
    {
      col: 'created',
      op: '==',
      val: epoch,
      formattedVal: formatted,
    },
  ]);
});

test('drill uses the name column when it is set and the id otherwise', () => {
  expect(
    getTreeDrillFilters({
      idColumn: 'id_column',
      idValue: 7,
      nameColumn: 'name_column',
      nameValue: 'San Francisco',
    }),
  ).toEqual([
    {
      col: 'name_column',
      op: '==',
      val: 'San Francisco',
      formattedVal: 'San Francisco',
    },
  ]);
  expect(
    getTreeDrillFilters({
      idColumn: 'id_column',
      idValue: 7,
    }),
  ).toEqual([
    {
      col: 'id_column',
      op: '==',
      val: 7,
      formattedVal: '7',
    },
  ]);
});

test('drill keeps a null value as IS NULL', () => {
  expect(
    getTreeDrillFilters({
      idColumn: 'id_column',
      idValue: 7,
      nameColumn: 'name_column',
      nameValue: null,
    }),
  ).toEqual([{ col: 'name_column', op: 'IS NULL', formattedVal: NULL_STRING }]);
  expect(getTreeDrillFilters({ idColumn: 'id_column', idValue: null })).toEqual(
    [{ col: 'id_column', op: 'IS NULL', formattedVal: NULL_STRING }],
  );
});
