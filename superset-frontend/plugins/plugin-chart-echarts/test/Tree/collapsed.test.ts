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
import type { EChartsCoreOption } from 'echarts/core';
import {
  applyCollapsedFlags,
  readCollapsedFlags,
  withCollapsedFlags,
} from '../../src/Tree/collapsed';

type Node = {
  nodeId: string;
  name: string;
  collapsed?: boolean;
  children: Node[];
};

const tree: Node = {
  nodeId: '1',
  name: 'USA',
  children: [
    { nodeId: '2', name: 'CA', children: [] },
    { nodeId: '6', name: 'Los Angeles', children: [] },
  ],
};

test('collapsed flags are copied onto the matching nodes', () => {
  const next = applyCollapsedFlags(
    tree,
    new Map([
      ['["1"]', true],
      ['["6"]', false],
    ]),
  );

  expect(next.collapsed).toBe(true);
  expect(next.children?.[0].collapsed).toBeUndefined();
  expect(next.children?.[1].collapsed).toBe(false);
  expect(next.children?.[1].name).toBe('Los Angeles');
});

test('an open node past the initial depth stays open', () => {
  const options: EChartsCoreOption = {
    series: [{ type: 'tree', data: [tree] }],
  };
  const next = withCollapsedFlags(options, new Map([['["2"]', false]]));
  const series = next.series as {
    data: { children: { collapsed?: boolean }[] }[];
  }[];

  expect(series[0].data[0].children[0].collapsed).toBe(false);
  expect(series[0].data[0].children[1].collapsed).toBeUndefined();
});

test('collapsed flags apply under a root that has no id', () => {
  const options: EChartsCoreOption = {
    series: [
      {
        type: 'tree',
        data: [
          {
            name: '',
            children: [
              { nodeId: '7', name: 'Sales', children: [] },
              { nodeId: '8', name: 'Support', children: [] },
            ],
          },
        ],
      },
    ],
  };
  const next = withCollapsedFlags(options, new Map([['["8"]', true]]));
  const series = next.series as {
    data: { children: { collapsed?: boolean }[] }[];
  }[];

  expect(series[0].data[0].children[0].collapsed).toBeUndefined();
  expect(series[0].data[0].children[1].collapsed).toBe(true);
});

test('collapsed flags apply to every root', () => {
  const options: EChartsCoreOption = {
    series: [
      {
        type: 'tree',
        data: [
          { nodeId: '7', name: 'Sales', children: [] },
          { nodeId: '8', name: 'Support', children: [] },
        ],
      },
    ],
  };
  const next = withCollapsedFlags(options, new Map([['["8"]', true]]));
  const series = next.series as { data: { collapsed?: boolean }[] }[];

  expect(series[0].data[0].collapsed).toBeUndefined();
  expect(series[0].data[1].collapsed).toBe(true);
});

test('the live tree model records a collapsed node', () => {
  const flags = readCollapsedFlags({
    getModel: () => ({
      getSeriesByIndex: () => ({
        getData: () => ({
          tree: {
            eachNode: (_order, cb) => {
              cb({ isExpand: true, dataIndex: -1 });
              cb({ isExpand: false, dataIndex: 0 });
              cb({ isExpand: true, dataIndex: 1 });
            },
          },
          getRawDataItem: index =>
            index === 0 ? { nodeId: '1' } : { nodeId: '2' },
        }),
      }),
    }),
  });

  expect(flags.get('["1"]')).toBe(true);
  expect(flags.get('["2"]')).toBe(false);
  expect(flags.size).toBe(2);
});
