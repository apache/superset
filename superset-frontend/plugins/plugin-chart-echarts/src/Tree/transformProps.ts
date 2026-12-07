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
import {
  getMetricLabel,
  DataRecordValue,
  tooltipHtml,
} from '@superset-ui/core';
import type { EChartsCoreOption } from 'echarts/core';
import type { TreeSeriesOption } from 'echarts/charts';
import type {
  TreeSeriesCallbackDataParams,
  TreeSeriesNodeItemOption,
} from 'echarts/types/src/chart/tree/TreeSeries';
import type { OptionName } from 'echarts/types/src/util/types';
import {
  EchartsTreeChartProps,
  EchartsTreeFormData,
  TreeDataRecord,
  TreeTransformedProps,
} from './types';
import { DEFAULT_FORM_DATA, DEFAULT_TREE_SERIES_OPTION } from './constants';
import { Refs } from '../types';
import { OpacityEnum } from '../constants';
import { getDefaultTooltip } from '../utils/tooltip';
import { getColtypesMapping } from '../utils/series';
import { getSelectedCrossFilterKeys } from '../utils/crossFilter';
import { getTreeCrossFilterKey } from './crossFilter';

type TreeNodeOption = TreeSeriesNodeItemOption & {
  nodeId: DataRecordValue;
  nodeName?: DataRecordValue;
};

export function formatTooltip({
  params,
  metricLabel,
}: {
  params: TreeSeriesCallbackDataParams;
  metricLabel: string;
}): string {
  const { value, treeAncestors } = params;
  const treePath = (treeAncestors ?? [])
    .map(pathInfo => pathInfo?.name || '')
    .filter(path => path !== '');
  const row = value ? [metricLabel, String(value)] : [];
  return tooltipHtml([row], treePath.join(' ▸ '));
}

export default function transformProps(
  chartProps: EchartsTreeChartProps,
): TreeTransformedProps {
  const {
    width,
    height,
    formData,
    queriesData,
    theme,
    isRefreshing,
    hooks,
    filterState,
    emitCrossFilters,
  } = chartProps;
  const refs: Refs = {};
  const { setDataMask = () => {}, onContextMenu } = hooks ?? {};
  const queryData = queriesData[0];
  const data: TreeDataRecord[] = queryData?.data || [];
  const coltypeMapping = getColtypesMapping({
    coltypes: queryData?.coltypes ?? [],
    colnames: queryData?.colnames ?? [],
  });
  const selectedKeys = getSelectedCrossFilterKeys(filterState?.selectedValues);

  const {
    id,
    parent,
    name,
    metric = '',
    rootNodeId,
    layout,
    orient,
    symbol,
    symbolSize,
    roam,
    nodeLabelPosition,
    childLabelPosition,
    emphasis,
    initialTreeDepth,
  }: EchartsTreeFormData = { ...DEFAULT_FORM_DATA, ...formData };
  const metricLabel = getMetricLabel(metric);

  const nameColumn = name || id;

  function findNodeName(rootNodeId: DataRecordValue): OptionName {
    let nodeName: DataRecordValue = '';
    data.some(node => {
      if (node[id]!.toString() === rootNodeId) {
        nodeName = node[nameColumn];
        return true;
      }
      return false;
    });
    return nodeName;
  }

  function getTotalChildren(tree: TreeSeriesNodeItemOption) {
    let totalChildren = 0;

    function traverse(tree: TreeSeriesNodeItemOption) {
      tree.children!.forEach(node => {
        traverse(node);
      });
      totalChildren += 1;
    }
    traverse(tree);
    return totalChildren;
  }

  function toChildNode(
    row: TreeDataRecord,
    childNodes: TreeSeriesNodeItemOption[],
  ): TreeNodeOption {
    return {
      name: row[nameColumn],
      children: childNodes,
      value: row[metricLabel],
      nodeId: row[id],
      ...(name ? { nodeName: row[name] } : {}),
    };
  }

  function createTree(rootNodeId: DataRecordValue): TreeNodeOption {
    const rootNodeName = findNodeName(rootNodeId);
    const rootRow = data.find(
      node => node[id] != null && node[id]!.toString() === rootNodeId,
    );
    const tree: TreeNodeOption = {
      name: rootNodeName,
      children: [],
      nodeId: rootRow ? rootRow[id] : rootNodeId,
      ...(name && rootRow ? { nodeName: rootRow[name] } : {}),
    };
    const children: TreeNodeOption[][] = [];
    const indexMap: { [name: string]: number } = {};

    if (!rootNodeName) {
      return tree;
    }

    // index indexMap with node ids
    for (let i = 0; i < data.length; i += 1) {
      const nodeId = data[i][id] as number;
      indexMap[nodeId] = i;
      children[i] = [];
    }

    // generate tree
    for (let i = 0; i < data.length; i += 1) {
      const node = data[i];
      if (node[parent]?.toString() === rootNodeId) {
        tree.children?.push(toChildNode(node, children[i]));
      } else {
        const parentId = node[parent];
        if (data[indexMap[parentId]]) {
          const parentIndex = indexMap[parentId];
          children[parentIndex].push(toChildNode(node, children[i]));
        }
      }
    }

    return tree;
  }

  // Rows left after a filter that removed the configured root. Each row is its
  // own node, so one id split by drill by stays visible instead of keeping
  // only the first group.
  function buildForest(): TreeNodeOption[] {
    const indexesById = new Map<string, number[]>();
    data.forEach((row, index) => {
      const rowId = row[id];
      if (rowId == null) {
        return;
      }
      const key = rowId.toString();
      const indexes = indexesById.get(key) ?? [];
      indexes.push(index);
      indexesById.set(key, indexes);
    });

    const childNodes: TreeNodeOption[][] = data.map(() => []);
    const rootIndexes: number[] = [];
    data.forEach((row, index) => {
      const parentId = row[parent];
      const parentIndexes =
        parentId == null ? undefined : indexesById.get(parentId.toString());
      const parents = parentIndexes?.filter(
        parentIndex => parentIndex !== index,
      );
      if (!parents?.length) {
        rootIndexes.push(index);
        return;
      }
      parents.forEach(parentIndex => {
        childNodes[parentIndex].push(toChildNode(row, childNodes[index]));
      });
    });
    return rootIndexes.map(index =>
      toChildNode(data[index], childNodes[index]),
    );
  }

  const applyCrossFilterStyle = (node: TreeNodeOption): TreeNodeOption => {
    const key = getTreeCrossFilterKey(
      name ? (node.nodeName ?? null) : node.nodeId,
    );
    const dimmed =
      Boolean(emitCrossFilters) &&
      selectedKeys.length > 0 &&
      !selectedKeys.includes(key);
    return {
      ...node,
      ...(dimmed
        ? { itemStyle: { opacity: OpacityEnum.SemiTransparent } }
        : {}),
      children: node.children?.map(child =>
        applyCrossFilterStyle(child as TreeNodeOption),
      ),
    };
  };

  let trees: TreeNodeOption[] = [];
  const rootIsPresent =
    !!rootNodeId &&
    data.some(node => node[id] != null && node[id]!.toString() === rootNodeId);

  if (rootNodeId && rootIsPresent) {
    trees = [createTree(rootNodeId)];
  } else if (rootNodeId) {
    trees = buildForest();
  } else {
    let finalTree: TreeNodeOption | undefined;
    /*
      to select root node,
      1.find parent nodes with only 1 child.
      2.build tree for each such child nodes as root
      3.select tree with most children
    */
    // create map of parent:children
    const parentChildMap: { [name: string]: { [name: string]: any } } = {};
    data.forEach(node => {
      const parentId = node[parent] as string;
      if (parentId in parentChildMap) {
        parentChildMap[parentId].push({ id: node[id] });
      } else {
        parentChildMap[parentId] = [{ id: node[id] }];
      }
    });

    // for each parent node which has only 1 child,find tree and select node with max number of children.
    let maxChildren = 0;
    Object.keys(parentChildMap).forEach(key => {
      if (parentChildMap[key].length === 1) {
        const tree = createTree(parentChildMap[key][0].id);
        const totalChildren = getTotalChildren(tree);
        if (totalChildren > maxChildren) {
          maxChildren = totalChildren;
          finalTree = tree;
        }
      }
    });
    if (finalTree) {
      trees = [finalTree];
    }
  }

  const styledTrees = trees.map(applyCrossFilterStyle);
  // ECharts lays out only the first child of its virtual root. Several roots
  // (a filtered forest, or one id split by drill by) have to sit under one node.
  const seriesData =
    styledTrees.length > 1
      ? [
          {
            name: '',
            symbol: 'none',
            label: { show: false },
            children: styledTrees,
          },
        ]
      : styledTrees;
  // The wrapper is an extra level. -1 already expands every node.
  const seriesDepth =
    styledTrees.length > 1 && initialTreeDepth >= 0
      ? initialTreeDepth + 1
      : initialTreeDepth;
  // Disable animation during refresh to prevent expand/collapse layout animation
  const seriesAnimation = isRefreshing
    ? false
    : DEFAULT_TREE_SERIES_OPTION.animation;

  const series: TreeSeriesOption[] = [
    {
      type: 'tree',
      cursor: emitCrossFilters ? 'pointer' : 'default',
      data: seriesData.length ? seriesData : [{}],
      label: {
        ...DEFAULT_TREE_SERIES_OPTION.label,
        position: nodeLabelPosition,
        color: theme.colorText,
      },
      emphasis: { focus: emphasis },
      animation: seriesAnimation,
      layout,
      orient,
      symbol,
      roam,
      symbolSize,
      lineStyle: {
        color: theme.colorText,
        width: 1.5,
      },
      select: DEFAULT_TREE_SERIES_OPTION.select,
      leaves: { label: { position: childLabelPosition } },
      initialTreeDepth: seriesDepth,
    },
  ];

  const echartOptions: EChartsCoreOption = {
    animationDuration: DEFAULT_TREE_SERIES_OPTION.animationDuration,
    animationEasing: DEFAULT_TREE_SERIES_OPTION.animationEasing,
    series,
    tooltip: {
      ...getDefaultTooltip(refs),
      trigger: 'item',
      triggerOn: 'mousemove',
      formatter: (params: any) =>
        formatTooltip({
          params,
          metricLabel,
        }),
    },
  };

  return {
    formData,
    width,
    height,
    echartOptions,
    refs,
    setDataMask,
    onContextMenu,
    emitCrossFilters,
    filterState,
    coltypeMapping,
  };
}
