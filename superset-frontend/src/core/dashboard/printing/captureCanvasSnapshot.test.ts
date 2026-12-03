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

import { dashboard as dashboardApi } from '@apache-superset/core';
import DashboardProvider, { registerContainerType } from '../DashboardProvider';
import {
  captureCanvasSnapshot,
  type CanvasSource,
} from './captureCanvasSnapshot';
import { transformPrintLayout } from './transformPrintLayout';
import type { DashboardNode } from './types';

const provider = DashboardProvider.getInstance();

beforeAll(() => {
  registerContainerType('tabs');
  registerContainerType('tab');
});

beforeEach(() => {
  provider.reset();
});

test('captures every node with its id, type, layout, props, style and child order', () => {
  const rootId = provider.getRoot().id;
  const chart = provider.addWidget(rootId, 0, {
    type: 'echarts',
    layout: { col: 1, row: 1, colSpan: 12, rowSpan: 8 },
    props: { echartsOptions: { title: { text: 'Sales' } } },
    style: { background: 'red' },
  });
  const tabs = provider.addWidget(rootId, 1, { type: 'tabs' });
  const paneA = provider.addWidget(tabs, 0, {
    type: 'tab',
    props: { label: 'Overview' },
  });
  const paneB = provider.addWidget(tabs, 1, { type: 'tab' });
  const text = provider.addWidget(paneA, 0, {
    type: 'markdown',
    props: { content: '# Hi' },
  });

  const snapshot = captureCanvasSnapshot(provider);

  expect(snapshot.rootId).toBe('root');
  expect(Object.keys(snapshot.nodes).sort()).toEqual(
    ['root', chart, tabs, paneA, paneB, text].sort(),
  );
  expect(snapshot.nodes.root.children).toEqual([chart, tabs]);
  expect(snapshot.nodes[tabs].children).toEqual([paneA, paneB]);
  expect(snapshot.nodes[chart]).toEqual({
    id: chart,
    type: 'echarts',
    layout: { col: 1, row: 1, colSpan: 12, rowSpan: 8 },
    props: { echartsOptions: { title: { text: 'Sales' } } },
    style: { background: 'red' },
  });
  expect(snapshot.nodes[text].props).toEqual({ content: '# Hi' });
});

test('the snapshot is detached from the live canvas in both directions', () => {
  const rootId = provider.getRoot().id;
  const chart = provider.addWidget(rootId, 0, {
    type: 'echarts',
    layout: { colSpan: 12 },
    props: { echartsOptions: { series: [] } },
  });

  const snapshot = captureCanvasSnapshot(provider);
  provider.updateLayout(chart, { colSpan: 6 });
  expect(snapshot.nodes[chart].layout).toEqual({ colSpan: 12 });

  const options = snapshot.nodes[chart].props?.echartsOptions as {
    series: unknown[];
  };
  options.series.push(1);
  snapshot.nodes.root.children?.push('ghost');
  expect(provider.getNode(chart)?.props).toEqual({
    echartsOptions: { series: [] },
  });
  expect(provider.getRoot().children).toEqual([chart]);
});

test('capturing and transforming never mutate the provider', () => {
  const rootId = provider.getRoot().id;
  provider.addWidget(rootId, 0, { type: 'echarts', layout: { colSpan: 12 } });
  provider.addWidget(rootId, 1, { type: 'markdown', layout: { colSpan: 12 } });
  const before = JSON.stringify(captureCanvasSnapshot(provider));
  const revision = provider.getRevision();

  transformPrintLayout(captureCanvasSnapshot(provider), {
    paper: 'A4',
    orientation: 'portrait',
    marginsMm: { top: 10, right: 10, bottom: 10, left: 10 },
  });

  expect(provider.getRevision()).toBe(revision);
  expect(JSON.stringify(captureCanvasSnapshot(provider))).toBe(before);
});

test('captures applied filter values and keeps each source scope in the tree', () => {
  const rootId = provider.getRoot().id;
  const filter = provider.addWidget(rootId, 0, {
    type: 'filter.select',
    props: { datasetId: 3, column: 'state', scope: { targets: ['n9'] } },
  });
  const chart = provider.addWidget(rootId, 1, { type: 'echarts' });
  const other = provider.addWidget(rootId, 2, { type: 'filter.select' });
  const resolved = {
    column: 'state',
    operator: 'IN',
    value: ['CA', 'NY'],
    datasource: 3,
  };
  provider.emit(filter, dashboardApi.VALUE_CHANGED_EVENT, {
    selection: ['CA', 'NY'],
    resolved,
  });
  // A chart's cross-filter uses the same payload shape and is a source too.
  provider.emit(chart, dashboardApi.VALUE_CHANGED_EVENT, {
    selection: 'West',
    resolved: null,
  });
  // A value in some other shape is not a filter.
  provider.emit(other, dashboardApi.VALUE_CHANGED_EVENT, 'not-a-filter');

  const snapshot = captureCanvasSnapshot(provider);

  expect(snapshot.filters).toEqual([
    {
      sourceNodeId: filter,
      sourceType: 'filter.select',
      selection: ['CA', 'NY'],
      resolved,
    },
    {
      sourceNodeId: chart,
      sourceType: 'echarts',
      selection: 'West',
      resolved: null,
    },
  ]);
  expect(snapshot.nodes[filter].props?.scope).toEqual({ targets: ['n9'] });
});

test('drops child ids that do not resolve, without touching the source', () => {
  const nodes: Record<string, DashboardNode> = {
    root: { id: 'root', type: 'grid', children: ['a', 'missing'] },
    a: { id: 'a', type: 'markdown' },
  };
  const source: CanvasSource = {
    getRoot: () => nodes.root,
    getNode: id => nodes[id],
    getValue: () => undefined,
  };

  const snapshot = captureCanvasSnapshot(source);

  expect(snapshot.nodes.root.children).toEqual(['a']);
  expect(nodes.root.children).toEqual(['a', 'missing']);
});
