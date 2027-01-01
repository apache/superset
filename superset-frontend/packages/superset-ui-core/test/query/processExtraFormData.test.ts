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
import { overrideExtraFormData } from '../../src/query/processExtraFormData';

test('dimension overrides preserve other fields and do not mutate sibling extras', () => {
  const extras = { dimension_grains: { order: 'calendar:fiscal', ship: null } };
  const query = { datasource: '1__semantic_view', viz_type: 'table', extras };
  expect(
    overrideExtraFormData(query, {
      dimension_grains: { order: 'calendar:retail' },
    }).extras,
  ).toEqual({ dimension_grains: { order: 'calendar:retail', ship: null } });
  expect(extras.dimension_grains.order).toBe('calendar:fiscal');
  expect(
    overrideExtraFormData(
      { datasource: '1__semantic_view', viz_type: 'table' },
      { dimension_grains: {} },
    ),
  ).not.toHaveProperty('extras');
});

test('overrideExtraFormData should assign allowed nonexistent value', () => {
  expect(
    overrideExtraFormData(
      {
        granularity: 'something',
        viz_type: 'custom',
        datasource: 'table_1',
      },
      {
        time_range: '100 years ago',
      },
    ),
  ).toEqual({
    granularity: 'something',
    viz_type: 'custom',
    datasource: 'table_1',
    time_range: '100 years ago',
  });
});

test('overrideExtraFormData should override allowed preexisting value', () => {
  expect(
    overrideExtraFormData(
      {
        granularity: 'something',
        viz_type: 'custom',
        datasource: 'table_1',
        time_range: '100 years ago',
      },
      {
        time_range: '50 years ago',
      },
    ),
  ).toEqual({
    granularity: 'something',
    viz_type: 'custom',
    datasource: 'table_1',
    time_range: '50 years ago',
  });
});

test('overrideExtraFormData should not override non-allowed value', () => {
  expect(
    overrideExtraFormData(
      {
        granularity: 'something',
        viz_type: 'custom',
        datasource: 'table_1',
        time_range: '100 years ago',
      },
      {
        // @ts-expect-error
        viz_type: 'other custom viz',
      },
    ),
  ).toEqual({
    granularity: 'something',
    viz_type: 'custom',
    datasource: 'table_1',
    time_range: '100 years ago',
  });
});

test('overrideExtraFormData should override preexisting extra value', () => {
  expect(
    overrideExtraFormData(
      {
        granularity: 'something',
        viz_type: 'custom',
        datasource: 'table_1',
        time_range: '100 years ago',
        extras: {
          time_grain_sqla: 'PT1H',
        },
      },
      { time_grain_sqla: 'P1D' },
    ),
  ).toEqual({
    granularity: 'something',
    viz_type: 'custom',
    datasource: 'table_1',
    time_range: '100 years ago',
    extras: {
      time_grain_sqla: 'P1D',
    },
  });
});

test('overrideExtraFormData should add extra override value', () => {
  expect(
    overrideExtraFormData(
      {
        granularity: 'something',
        viz_type: 'custom',
        datasource: 'table_1',
        time_range: '100 years ago',
      },
      {
        time_grain_sqla: 'PT1H',
      },
    ),
  ).toEqual({
    granularity: 'something',
    viz_type: 'custom',
    datasource: 'table_1',
    time_range: '100 years ago',
    extras: {
      time_grain_sqla: 'PT1H',
    },
  });
});
