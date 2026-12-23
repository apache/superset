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
import { HandlebarsQueryFormData } from '../../src/types';
import buildQuery from '../../src/plugin/buildQuery';

describe('Handlebars buildQuery', () => {
  const formData: HandlebarsQueryFormData = {
    datasource: '5__table',
    granularitySqla: 'ds',
    groupby: ['foo'],
    viz_type: 'my_chart',
    width: 500,
    height: 500,
  };

  test('should build groupby with series in form data', () => {
    const queryContext = buildQuery(formData);
    const [query] = queryContext.queries;
    expect(query.columns).toEqual(['foo']);
  });

  test('semantic raw mode drops ordering for a column no longer selected', () => {
    const [query] = buildQuery({
      ...formData,
      datasource: '5__semantic_view',
      groupby: [],
      query_mode: QueryMode.Raw,
      all_columns: ['played_at', 'song_name'],
      order_by_cols: ['["artist_name",false]', '["played_at",false]'],
    }).queries;

    expect(query.columns).toEqual(['played_at', 'song_name']);
    expect(query.orderby).toEqual([['played_at', false]]);
  });

  test('raw mode on a dataset keeps an ordering on an unselected column', () => {
    const [query] = buildQuery({
      ...formData,
      groupby: [],
      query_mode: QueryMode.Raw,
      all_columns: ['played_at'],
      order_by_cols: ['["artist_name",false]'],
    }).queries;

    expect(query.orderby).toEqual([['artist_name', false]]);
  });

  test('inferred raw mode on a semantic view drops an unselected ordering', () => {
    const [query] = buildQuery({
      ...formData,
      datasource: '5__semantic_view',
      groupby: [],
      all_columns: ['played_at', 'song_name'],
      order_by_cols: ['["artist_name",false]', '["played_at",false]'],
    }).queries;

    expect(query.orderby).toEqual([['played_at', false]]);
  });

  test('inferred raw mode that still queries metrics keeps the metric ordering', () => {
    const [query] = buildQuery({
      ...formData,
      datasource: '5__semantic_view',
      groupby: [],
      all_columns: ['played_at'],
      metrics: ['count'],
    }).queries;

    expect(query.metrics).toEqual(['count']);
    expect(query.orderby).toEqual([['count', false]]);
  });

  test('an aggregate query on a semantic view keeps its metric ordering', () => {
    const [query] = buildQuery({
      ...formData,
      datasource: '5__semantic_view',
      query_mode: QueryMode.Aggregate,
      metrics: ['count'],
    }).queries;

    expect(query.orderby).toEqual([['count', false]]);
  });
});
