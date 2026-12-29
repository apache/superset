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
import { SimpleAdhocFilter } from '@superset-ui/core';
import { translateToSql } from './translateToSQL';

test.each([
  ['NOT LIKE', 'city', '%New%', "city NOT LIKE '%New%'"],
  ['NOT ILIKE', 'city', '%new%', "city NOT ILIKE '%new%'"],
  ['NOT LIKE', 'city', '0012', "city NOT LIKE '0012'"],
  ['NOT ILIKE', 'city', '0012', "city NOT ILIKE '0012'"],
  ['TEMPORAL_RANGE', 'ds', 'Last week', "ds TEMPORAL_RANGE 'Last week'"],
] as const)(
  'translateToSql keeps the %s operator and its value',
  (operator, subject, comparator, expected) => {
    const filter: SimpleAdhocFilter = {
      expressionType: 'SIMPLE',
      clause: 'WHERE',
      subject,
      operator,
      comparator,
    };
    expect(translateToSql(filter)).toBe(expected);
  },
);
