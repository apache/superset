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
import { QueryMode } from '@superset-ui/core';
import { configure } from '@apache-superset/core/translation';
import extractQueryFields from '../../src/query/extractQueryFields';
import { NUM_METRIC } from '../fixtures';

configure();

describe('extractQueryFields', () => {
  test('should return default object', () => {
    expect(extractQueryFields({})).toEqual({
      columns: [],
      metrics: [],
      orderby: undefined,
    });
  });

  test('should group single value to arrays', () => {
    expect(
      extractQueryFields({
        metric: 'my_metric',
        columns: 'abc',
        orderby: '["ccc",true]',
      }),
    ).toEqual({
      metrics: ['my_metric'],
      columns: ['abc'],
      orderby: [['ccc', true]],
    });
  });

  test('should combine field aliases', () => {
    expect(
      extractQueryFields(
        {
          metric: 'metric_1',
          metric_2: 'metric_2',
          my_custom_metric: 'my_custom_metric',
        },
        { my_custom_metric: 'metrics' },
      ).metrics,
    ).toEqual(['metric_1', 'metric_2', 'my_custom_metric']);
  });

  test('should extract butterfly chart metrics', () => {
    expect(
      extractQueryFields({
        groupby: ['category'],
        left_metric: 'left_sum',
        right_metric: 'right_sum',
      }).metrics,
    ).toEqual(['left_sum', 'right_sum']);
  });

  test('should extract candlestick OHLC metrics', () => {
    expect(
      extractQueryFields({
        x_axis: 'date',
        open: 'open',
        close: 'close',
        high: 'high',
        low: 'low',
      }).metrics,
    ).toEqual(['open', 'close', 'high', 'low']);
  });

  test('should extract columns', () => {
    expect(extractQueryFields({ columns: 'col_1' })).toEqual({
      columns: ['col_1'],
      metrics: [],
      orderby: undefined,
    });
  });

  test('should extract groupby as columns and set empty metrics', () => {
    expect(extractQueryFields({ groupby: 'col_1' })).toEqual({
      columns: ['col_1'],
      metrics: [],
      orderby: undefined,
    });
  });

  test('should remove duplicate metrics', () => {
    expect(
      extractQueryFields({
        metrics: ['col_1', { ...NUM_METRIC }, { ...NUM_METRIC }],
      }),
    ).toEqual({
      columns: [],
      metrics: ['col_1', NUM_METRIC],
      orderby: undefined,
    });
  });

  test('should extract custom columns fields', () => {
    expect(
      extractQueryFields(
        { series: 'col_1', metric: 'metric_1' },
        { series: 'groupby' },
      ),
    ).toEqual({
      columns: ['col_1'],
      metrics: ['metric_1'],
      orderby: undefined,
    });
  });

  test('should merge custom groupby into columns', () => {
    expect(
      extractQueryFields(
        { groupby: 'col_1', series: 'col_2', metric: 'metric_1' },
        { series: 'groupby' },
      ),
    ).toEqual({
      columns: ['col_1', 'col_2'],
      metrics: ['metric_1'],
      orderby: undefined,
    });
  });

  test('should ignore null values', () => {
    expect(
      extractQueryFields({ series: ['a'], columns: null }).columns,
    ).toEqual(['a']);
  });

  test('should ignore groupby and metrics when in raw QueryMode', () => {
    expect(
      extractQueryFields({
        columns: ['a'],
        groupby: ['b'],
        metric: ['m'],
        query_mode: QueryMode.Raw,
      }),
    ).toEqual({
      columns: ['a'],
      metrics: undefined,
      orderby: undefined,
    });
  });

  test('should ignore columns when in aggregate QueryMode', () => {
    expect(
      extractQueryFields({
        columns: ['a'],
        groupby: [],
        metric: ['m'],
        query_mode: QueryMode.Aggregate,
      }),
    ).toEqual({
      metrics: ['m'],
      columns: [],
      orderby: undefined,
    });
    expect(
      extractQueryFields({
        columns: ['a'],
        groupby: ['b'],
        metric: ['m'],
        query_mode: QueryMode.Aggregate,
      }),
    ).toEqual({
      metrics: ['m'],
      columns: ['b'],
      orderby: undefined,
    });
  });

  test('should parse orderby if needed', () => {
    expect(
      extractQueryFields({
        columns: ['a'],
        order_by_cols: ['["foo",false]', '["bar",true]'],
        orderby: [['abc', true]],
      }),
    ).toEqual({
      columns: ['a'],
      metrics: [],
      orderby: [
        ['foo', false],
        ['bar', true],
        ['abc', true],
      ],
    });
  });

  test('should throw error if parse orderby failed', () => {
    expect(() => {
      extractQueryFields({
        order_by_cols: ['ccc'],
      });
    }).toThrow('invalid orderby');
  });

  test('should throw error for a broken serialized option', () => {
    expect(() => {
      extractQueryFields({
        order_by_cols: ['["foo", false]', '["bar", true'],
      });
    }).toThrow('invalid orderby');
  });

  test('should throw error for a broken option in an aliased field', () => {
    expect(() => {
      extractQueryFields({ my_sort: ['ccc'] }, { my_sort: 'orderby' });
    }).toThrow('invalid orderby');
  });

  test.each([
    'my_metric',
    'SUM(sales)',
    '[KPI] Revenue',
    '2024',
    'true',
    '{"a": 1}',
    ' padded ',
  ])('should keep the saved metric name %j from a sort-by control', name => {
    expect(extractQueryFields({ orderby: name }).orderby).toEqual([name]);
    expect(extractQueryFields({ orderby: [name] }).orderby).toEqual([name]);
  });

  test('should keep an ad-hoc metric from a sort-by control', () => {
    expect(extractQueryFields({ orderby: NUM_METRIC }).orderby).toEqual([
      NUM_METRIC,
    ]);
  });

  test('should keep the field order of column options and a sort metric', () => {
    expect(
      extractQueryFields({
        order_by_cols: ['["foo", false]'],
        orderby: 'my_metric',
      }).orderby,
    ).toEqual([['foo', false], 'my_metric']);
  });
});
