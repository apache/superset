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
import { Comparator, ConditionJoin } from '@superset-ui/chart-controls';
import { GenericDataType } from '@apache-superset/core/common';
import { createLabel, pruneInvalidConditions } from './utils';
import { ColumnOption, ConditionalFormattingConfig } from './types';

const salesOver5000: ConditionalFormattingConfig = {
  column: 'sales',
  operator: Comparator.GreaterThan,
  targetValue: 5000,
  colorScheme: '#FF0000',
};

const statusOnHold = {
  column: 'status',
  operator: Comparator.Equal,
  targetValue: 'On Hold',
};

test('createLabel formats a single condition as before', () => {
  expect(createLabel(salesOver5000)).toBe('sales > 5000');
  expect(
    createLabel({
      column: 'sales',
      operator: Comparator.Between,
      targetValueLeft: 10,
      targetValueRight: 50,
    }),
  ).toBe('10 < sales < 50');
  expect(createLabel({ column: 'sales', operator: Comparator.None })).toBe(
    'sales',
  );
  expect(createLabel({ column: 'flag', operator: Comparator.IsNull })).toBe(
    'flag is null',
  );
});

test('createLabel uses verboseMap and falls back to the column name', () => {
  expect(createLabel(salesOver5000, { sales: 'Total Sales' })).toBe(
    'Total Sales > 5000',
  );
  expect(createLabel(salesOver5000, { other: 'Other' })).toBe('sales > 5000');
});

test('createLabel joins a complete second condition, defaulting to AND', () => {
  expect(
    createLabel({ ...salesOver5000, additionalCondition: statusOnHold }),
  ).toBe('sales > 5000 AND status = On Hold');
  expect(
    createLabel(
      {
        ...salesOver5000,
        additionalCondition: statusOnHold,
        conditionJoin: ConditionJoin.Or,
      },
      { status: 'Order Status' },
    ),
  ).toBe('sales > 5000 OR Order Status = On Hold');
});

test('createLabel shows only the first condition when the second is incomplete', () => {
  expect(
    createLabel({
      ...salesOver5000,
      additionalCondition: { column: 'status', operator: Comparator.Equal },
    }),
  ).toBe('sales > 5000');
});

const columnOptions: ColumnOption[] = [
  { label: 'sales', value: 'sales', dataType: GenericDataType.Numeric },
  { label: 'status', value: 'status', dataType: GenericDataType.String },
];

test('pruneInvalidConditions returns the same array when nothing changes', () => {
  const configs = [
    salesOver5000,
    { ...salesOver5000, additionalCondition: statusOnHold },
  ];
  expect(pruneInvalidConditions(configs, columnOptions)).toBe(configs);
});

test('pruneInvalidConditions removes rules whose first column is gone', () => {
  const configs = [salesOver5000, { ...salesOver5000, column: 'gone' }];
  const result = pruneInvalidConditions(configs, columnOptions);
  expect(result).not.toBe(configs);
  expect(result).toEqual([salesOver5000]);
});

test('pruneInvalidConditions strips the second condition when its column is gone', () => {
  const configs: ConditionalFormattingConfig[] = [
    {
      ...salesOver5000,
      additionalCondition: { ...statusOnHold, column: 'gone' },
      conditionJoin: ConditionJoin.Or,
    },
  ];
  const result = pruneInvalidConditions(configs, columnOptions);
  expect(result).not.toBe(configs);
  expect(result).toEqual([salesOver5000]);
  expect(result[0]).not.toHaveProperty('additionalCondition');
  expect(result[0]).not.toHaveProperty('conditionJoin');
});

test('pruneInvalidConditions does not mutate its input', () => {
  const config: ConditionalFormattingConfig = {
    ...salesOver5000,
    additionalCondition: { ...statusOnHold, column: 'gone' },
  };
  const configs = [config, { ...salesOver5000, column: 'gone' }];
  const snapshot = JSON.parse(JSON.stringify(configs));
  pruneInvalidConditions(configs, columnOptions);
  expect(configs).toEqual(snapshot);
});
