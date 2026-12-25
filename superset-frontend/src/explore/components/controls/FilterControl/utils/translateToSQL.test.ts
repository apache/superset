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
import { AdhocFilter } from '@superset-ui/core';
import { translateToSql } from './translateToSQL';

test('translates NOT LIKE and NOT ILIKE simple adhoc filters', () => {
  const notLikeFilter: AdhocFilter = {
    clause: 'WHERE',
    expressionType: 'SIMPLE',
    subject: 'city',
    operator: 'NOT LIKE',
    comparator: '%New%',
  };
  const notIlikeFilter: AdhocFilter = {
    clause: 'WHERE',
    expressionType: 'SIMPLE',
    subject: 'city',
    operator: 'NOT ILIKE',
    comparator: '%new%',
  };

  expect(translateToSql(notLikeFilter)).toBe("city NOT LIKE '%New%'");
  expect(translateToSql(notIlikeFilter)).toBe("city NOT ILIKE '%new%'");
});

test('translates TEMPORAL_RANGE simple adhoc filters', () => {
  const temporalFilter: AdhocFilter = {
    clause: 'WHERE',
    expressionType: 'SIMPLE',
    subject: 'ds',
    operator: 'TEMPORAL_RANGE',
    comparator: '2024-01-01 : 2024-02-01',
  };

  expect(translateToSql(temporalFilter)).toBe(
    "ds TEMPORAL_RANGE '2024-01-01 : 2024-02-01'",
  );
});

test('translates LATEST PARTITION filter using datasource metadata', () => {
  const latestPartitionFilter = {
    clause: 'WHERE',
    expressionType: 'SIMPLE',
    subject: 'ds',
    operator: 'LATEST PARTITION',
    datasource: { schema: 'analytics', datasource_name: 'events' },
  } as unknown as AdhocFilter;

  expect(translateToSql(latestPartitionFilter)).toBe(
    "ds = '{{ presto.latest_partition('analytics.events') }}'",
  );
});

test('throws when LATEST PARTITION filter is missing datasource', () => {
  const latestPartitionFilter = {
    clause: 'WHERE',
    expressionType: 'SIMPLE',
    subject: 'ds',
    operator: 'LATEST PARTITION',
  } as unknown as AdhocFilter;

  expect(() => translateToSql(latestPartitionFilter)).toThrow(
    'LATEST PARTITION filter requires datasource',
  );
});

test('uses verbose column name when columns metadata is provided', () => {
  const filter: AdhocFilter = {
    clause: 'WHERE',
    expressionType: 'SIMPLE',
    subject: 'ds',
    operator: '==',
    comparator: '2024-01-01',
  };

  expect(
    translateToSql(filter, {
      columns: [{ column_name: 'ds', verbose_name: 'Event Date' }],
    }),
  ).toBe("Event Date = '2024-01-01'");
});

test('returns sqlExpression for free-form adhoc filters', () => {
  const sqlFilter: AdhocFilter = {
    clause: 'WHERE',
    expressionType: 'SQL',
    sqlExpression: 'amount > 100',
  };

  expect(translateToSql(sqlFilter)).toBe('amount > 100');
});
