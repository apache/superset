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
import { NULL_STRING } from '../../src/constants';
import {
  getTreeCrossFilterDataMask,
  getTreeCrossFilterKey,
  getTreeDrillFilters,
} from '../../src/Tree/crossFilter';

test('a node filters its id and the chip shows the name', () => {
  const mask = getTreeCrossFilterDataMask({
    idColumn: 'id_column',
    idValue: '2',
    nameColumn: 'name_column',
    nameValue: 'first_child',
    selectedKeys: [],
  }).dataMask;

  expect(mask.extraFormData.filters).toEqual([
    { col: 'id_column', op: 'IN', val: ['2'] },
  ]);
  expect(mask.filterState.label).toBe('first_child');
  expect(mask.filterState.selectedValues).toEqual([getTreeCrossFilterKey('2')]);
});

test('clicking the selected node clears the filter', () => {
  const key = getTreeCrossFilterKey('2');
  const mask = getTreeCrossFilterDataMask({
    idColumn: 'id_column',
    idValue: '2',
    nameColumn: 'name_column',
    nameValue: 'first_child',
    selectedKeys: [key],
  }).dataMask;

  expect(mask.extraFormData.filters).toEqual([]);
  expect(mask.filterState.selectedValues).toBeNull();
});

test('a missing name stays distinct from an empty name', () => {
  const missing = getTreeCrossFilterDataMask({
    idColumn: 'id_column',
    idValue: '2',
    nameColumn: 'name_column',
    nameValue: null,
    selectedKeys: [],
  }).dataMask;
  const empty = getTreeCrossFilterDataMask({
    idColumn: 'id_column',
    idValue: '3',
    nameColumn: 'name_column',
    nameValue: '',
    selectedKeys: [],
  }).dataMask;

  expect(missing.filterState.label).toBe(NULL_STRING);
  expect(empty.filterState.label).toBe('<empty string>');
  expect(missing.filterState.selectedValues).not.toEqual(
    empty.filterState.selectedValues,
  );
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

test('drill label uses the node name and the comparison uses the id', () => {
  expect(
    getTreeDrillFilters({
      idColumn: 'id_column',
      idValue: 6,
      nameColumn: 'name_column',
      nameValue: 'Los Angeles',
    }),
  ).toEqual([
    {
      col: 'id_column',
      op: '==',
      val: 6,
      formattedVal: 'Los Angeles',
    },
  ]);
  expect(
    getTreeDrillFilters({
      idColumn: 'id_column',
      idValue: 1,
      nameColumn: 'name_column',
      nameValue: null,
    }),
  ).toEqual([
    { col: 'id_column', op: '==', val: 1, formattedVal: NULL_STRING },
  ]);
});

test('drill to detail keeps a null id as IS NULL', () => {
  expect(getTreeDrillFilters({ idColumn: 'id_column', idValue: null })).toEqual(
    [{ col: 'id_column', op: 'IS NULL', formattedVal: NULL_STRING }],
  );
});
