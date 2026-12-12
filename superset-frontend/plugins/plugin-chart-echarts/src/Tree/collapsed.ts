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
import { DataRecordValue } from '@superset-ui/core';
import type { EChartsCoreOption } from 'echarts/core';
import { getTreeCrossFilterKey } from './crossFilter';

type CollapsibleNode = {
  nodeId: DataRecordValue;
  children?: unknown[];
  collapsed?: boolean;
};

type ExpandedNode = {
  isExpand: boolean;
  dataIndex: number;
};

/**
 * The chart model after a click. `getModel` is the ECharts instance method.
 * Typed narrowly so a test can pass a stub.
 */
export type CollapsedChart = {
  getModel: () => {
    getSeriesByIndex: (index: number) =>
      | {
          getData: () => {
            tree?: {
              eachNode: (
                order: 'preorder',
                cb: (node: ExpandedNode) => void,
              ) => void;
            };
            getRawDataItem: (index: number) => { nodeId?: DataRecordValue };
          };
        }
      | undefined;
  };
};

function isCollapsibleNode(value: unknown): value is CollapsibleNode {
  return typeof value === 'object' && value !== null && 'nodeId' in value;
}

export function applyCollapsedFlags<T extends CollapsibleNode>(
  node: T,
  collapsed: ReadonlyMap<string, boolean>,
): T {
  const flag = collapsed.get(getTreeCrossFilterKey(node.nodeId));
  return {
    ...node,
    ...(flag === undefined ? {} : { collapsed: flag }),
    ...(node.children
      ? {
          children: node.children.map(child =>
            isCollapsibleNode(child)
              ? applyCollapsedFlags(child, collapsed)
              : child,
          ),
        }
      : {}),
  };
}

/** A wrapper root has no id. Its children still carry collapsed flags. */
function applyToDataItem(
  item: unknown,
  collapsed: ReadonlyMap<string, boolean>,
): unknown {
  if (isCollapsibleNode(item)) {
    return applyCollapsedFlags(item, collapsed);
  }
  if (!item || typeof item !== 'object' || !('children' in item)) {
    return item;
  }
  const { children } = item as { children?: unknown[] };
  if (!children) {
    return item;
  }
  return {
    ...item,
    children: children.map(child => applyToDataItem(child, collapsed)),
  };
}

/**
 * `collapsed` on each node, taken from the live tree. ECharts keeps the open
 * and closed state on the model (`isExpand`) and drops it on the next
 * `setOption` unless the new data repeats it.
 */
export function readCollapsedFlags(
  chart: CollapsedChart,
): Map<string, boolean> {
  const collapsed = new Map<string, boolean>();
  const data = chart.getModel().getSeriesByIndex(0)?.getData();
  data?.tree?.eachNode('preorder', node => {
    if (node.dataIndex < 0) {
      return;
    }
    const raw = data.getRawDataItem(node.dataIndex);
    if (raw?.nodeId == null) {
      return;
    }
    collapsed.set(getTreeCrossFilterKey(raw.nodeId), !node.isExpand);
  });
  return collapsed;
}

export function withCollapsedFlags(
  options: EChartsCoreOption,
  collapsed: ReadonlyMap<string, boolean>,
): EChartsCoreOption {
  if (collapsed.size === 0 || !Array.isArray(options.series)) {
    return options;
  }
  const [first, ...rest] = options.series;
  if (!first || typeof first !== 'object') {
    return options;
  }
  const data = (first as { data?: unknown[] }).data ?? [];
  return {
    ...options,
    series: [
      {
        ...first,
        data: data.map(item => applyToDataItem(item, collapsed)),
      },
      ...rest,
    ],
  };
}
