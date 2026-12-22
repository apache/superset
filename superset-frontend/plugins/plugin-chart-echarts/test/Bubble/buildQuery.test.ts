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
import buildQuery from '../../src/Bubble/buildQuery';

describe('Bubble buildQuery', () => {
  const formData = {
    datasource: '1__table',
    viz_type: 'echarts_bubble',
    entity: 'customer_name',
    x: 'count',
    y: {
      aggregate: 'sum',
      column: {
        column_name: 'price_each',
      },
      expressionType: 'simple',
      label: 'SUM(price_each)',
    },
    size: {
      aggregate: 'sum',
      column: {
        column_name: 'sales',
      },
      expressionType: 'simple',
      label: 'SUM(sales)',
    },
  };

  test('Should build query without dimension', () => {
    const queryContext = buildQuery(formData);
    const [query] = queryContext.queries;
    expect(query.columns).toEqual(['customer_name']);
    expect(query.metrics).toEqual([
      'count',
      {
        aggregate: 'sum',
        column: {
          column_name: 'price_each',
        },
        expressionType: 'simple',
        label: 'SUM(price_each)',
      },
      {
        aggregate: 'sum',
        column: {
          column_name: 'sales',
        },
        expressionType: 'simple',
        label: 'SUM(sales)',
      },
    ]);
  });
  test('Should build query with dimension', () => {
    const queryContext = buildQuery({ ...formData, series: 'state' });
    const [query] = queryContext.queries;
    expect(query.columns).toEqual(['customer_name', 'state']);
    expect(query.metrics).toEqual([
      'count',
      {
        aggregate: 'sum',
        column: {
          column_name: 'price_each',
        },
        expressionType: 'simple',
        label: 'SUM(price_each)',
      },
      {
        aggregate: 'sum',
        column: {
          column_name: 'sales',
        },
        expressionType: 'simple',
        label: 'SUM(sales)',
      },
    ]);
  });

  test('Should sort by a saved metric', () => {
    const [query] = buildQuery({
      ...formData,
      orderby: 'count',
      order_desc: true,
    }).queries;
    expect(query.orderby).toEqual([['count', false]]);
    expect(query.metrics).toHaveLength(3);
  });

  test('Should sort ascending by a saved metric', () => {
    const [query] = buildQuery({
      ...formData,
      orderby: 'count',
      order_desc: false,
    }).queries;
    expect(query.orderby).toEqual([['count', true]]);
  });

  test('Should sort by a saved metric on a semantic view', () => {
    const [query] = buildQuery({
      ...formData,
      datasource: '1__semantic_view',
      x: 'revenue',
      y: 'orders',
      size: 'customers',
      orderby: 'revenue',
      order_desc: true,
    }).queries;
    expect(query.metrics).toEqual(['revenue', 'orders', 'customers']);
    expect(query.orderby).toEqual([['revenue', false]]);
  });

  test('Should sort by a saved metric whose name starts with a bracket', () => {
    const [query] = buildQuery({
      ...formData,
      x: '[KPI] Revenue',
      orderby: '[KPI] Revenue',
      order_desc: true,
    }).queries;
    expect(query.orderby).toEqual([['[KPI] Revenue', false]]);
  });

  test('Should not add an unselected saved sort metric', () => {
    const [query] = buildQuery({
      ...formData,
      datasource: '1__semantic_view',
      x: 'revenue',
      y: 'orders',
      size: 'customers',
      orderby: 'margin',
      order_desc: true,
    }).queries;
    expect(query.metrics).toEqual(['revenue', 'orders', 'customers']);
    expect(query.orderby).toEqual([['margin', false]]);
  });

  test('Should leave the order unset when no sort is chosen', () => {
    const [query] = buildQuery({ ...formData, order_desc: true }).queries;
    expect(query.orderby).toBeUndefined();
  });

  test('Should still sort by an ad-hoc metric', () => {
    const [query] = buildQuery({
      ...formData,
      orderby: formData.size,
      order_desc: true,
    }).queries;
    expect(query.orderby).toEqual([[formData.size, false]]);
  });
});
