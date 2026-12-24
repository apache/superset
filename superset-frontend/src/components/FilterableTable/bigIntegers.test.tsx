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
import {
  render,
  screen,
  userEvent,
  waitFor,
  within,
} from 'spec/helpers/testing-library';
import { setupAGGridModules } from '@superset-ui/core/components/ThemedAgGridReact';
import { prepareCopyToClipboardTabularData } from 'src/utils/common';
import { FilterableTable } from '.';
import { sortResults } from './sortResults';
import { renderResultCell } from './utils';

// SQL Lab results are parsed with `json-bigint`, so integers that do not fit
// in a double (BIGINT ids above 2^53, wider integer types) reach the result
// grid as native BigInt values. These tests pin that path: see #44079.
const MAX_INT64 = BigInt('9223372036854775807');
const BELOW_MAX_INT64 = BigInt('9223372036854775806');
const MIN_INT64 = BigInt('-9223372036854775808');
const BEYOND_64_BITS = BigInt('32198334098493770513452193445');

const cellValues = () =>
  Array.from(document.querySelectorAll('[role="gridcell"][col-id="id"]')).map(
    cell => cell.textContent,
  );

test('displays and sorts native BigInt values without rounding', async () => {
  setupAGGridModules();
  const ascending = [
    MIN_INT64,
    -5,
    0,
    42,
    BELOW_MAX_INT64,
    MAX_INT64,
    BEYOND_64_BITS,
  ];
  const unsorted = [
    MAX_INT64,
    42,
    BEYOND_64_BITS,
    -5,
    MIN_INT64,
    0,
    BELOW_MAX_INT64,
  ];
  render(
    <FilterableTable
      orderedColumnKeys={['id']}
      data={unsorted.map(id => ({ id }))}
      height={500}
    />,
  );
  // Every value is shown with all of its digits, in the order it arrived.
  await waitFor(() => expect(cellValues()).toEqual(unsorted.map(String)));
  const header = (
    await within(screen.getByRole('grid')).findByText('id')
  ).closest('[role=button]');
  expect(header).not.toBeNull();
  await userEvent.click(header!);
  await waitFor(() => expect(cellValues()).toEqual(ascending.map(String)));
  await userEvent.click(header!);
  await waitFor(() =>
    expect(cellValues()).toEqual([...ascending].reverse().map(String)),
  );
});

test('filters rows by the digits of a BigInt value', async () => {
  setupAGGridModules();
  render(
    <FilterableTable
      orderedColumnKeys={['id']}
      data={[{ id: MAX_INT64 }, { id: BEYOND_64_BITS }, { id: 7 }]}
      height={500}
      filterText="3219833409849377051345"
    />,
  );
  await waitFor(() => expect(cellValues()).toEqual([String(BEYOND_64_BITS)]));
});

test.each([
  [BELOW_MAX_INT64, MAX_INT64, -1],
  [MAX_INT64, BELOW_MAX_INT64, 1],
  [MAX_INT64, BigInt('9223372036854775807'), 0],
  [MIN_INT64, MAX_INT64, -1],
  [BEYOND_64_BITS, MAX_INT64, 1],
  // 2^53 and 2^53 + 1 are the same double, so they must not compare as numbers
  [BigInt('9007199254740992'), BigInt('9007199254740993'), -1],
  [BigInt('9007199254740993'), 9007199254740992, 1],
  [MAX_INT64, 1.5, 1],
  [MIN_INT64, -1.5, -1],
  [MAX_INT64, '9223372036854775807.5', -1],
  [MAX_INT64, '9223372036854775807', 0],
  [MAX_INT64, 'apple', -1],
  [MAX_INT64, null, -1],
  [null, MAX_INT64, 1],
] as const)('sorts %s vs %s exactly', (a, b, expected) => {
  // BigInt is not part of the declared cell type yet, but it is what the
  // json-bigint parser hands to the grid at runtime.
  expect(sortResults(a as unknown as string, b as unknown as string)).toBe(
    expected,
  );
});

test('renders a BigInt cell as its exact digits', () => {
  expect(
    renderResultCell({
      cellData: BEYOND_64_BITS as unknown as string,
      columnKey: 'id',
    }),
  ).toBe('32198334098493770513452193445');
});

test('copies BigInt cells to the clipboard as exact digits', () => {
  expect(
    prepareCopyToClipboardTabularData(
      [
        { id: MAX_INT64, name: 'a' },
        { id: BEYOND_64_BITS, name: 'b' },
      ],
      ['id', 'name'],
    ),
  ).toBe(
    'id\tname\n9223372036854775807\ta\n32198334098493770513452193445\tb\n',
  );
});
