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

/**
 * @fileoverview Freezes the Canvas document and its live filter values into
 * a detached, serializable `CanvasSnapshot`.
 *
 * Reads only — through the same granular accessors extensions use
 * (`getRoot`/`getNode`/`getValue`). Nothing here mutates the provider.
 */

import { dashboard as dashboardApi } from '@apache-superset/core';
import type { FilterValueChangedPayload } from '../filterVocabulary';
import {
  PRINT_CONTRACT_VERSION,
  type CanvasSnapshot,
  type CapturedFilterValue,
  type DashboardNode,
} from './types';

/** The read-only slice of `DashboardProvider` capture depends on. */
export interface CanvasSource {
  getRoot(): DashboardNode;
  getNode(id: string): DashboardNode | undefined;
  getValue(nodeId: string, eventType: string): unknown;
}

/**
 * Deep-copies a node through JSON so the snapshot shares no references with
 * the live store and is guaranteed to survive a trip to the backend
 * unchanged. Keys whose value is `undefined` (e.g. a `col` cleared by a
 * move) are dropped, which is exactly how the grid already reads them.
 */
const detach = <T>(value: T): T => JSON.parse(JSON.stringify(value)) as T;

/** Whether `value` is shaped like a `FilterValueChangedPayload`. */
function isFilterPayload(value: unknown): value is FilterValueChangedPayload {
  return (
    typeof value === 'object' &&
    value !== null &&
    'resolved' in value &&
    'selection' in value
  );
}

/**
 * Captures every node reachable from the root, keeping ids, types, layout,
 * props, style and child order, plus every node's applied filter value.
 *
 * A filter source is any node publishing a `FilterValueChangedPayload` on
 * `VALUE_CHANGED_EVENT` — the same test `getActiveFiltersForDataset` uses,
 * so a chart's cross-filter is captured exactly like a `filter.select`. A
 * draft selection a `filter.bar` child has not applied yet is not on the
 * bus and therefore, correctly, not captured.
 *
 * Children that point at missing nodes are dropped from the copied
 * `children` array, so every id in the snapshot resolves.
 */
export function captureCanvasSnapshot(source: CanvasSource): CanvasSnapshot {
  const root = source.getRoot();
  const nodes: Record<string, DashboardNode> = {};
  const filters: CapturedFilterValue[] = [];

  const visit = (node: DashboardNode): void => {
    if (nodes[node.id]) return;
    const copy = detach(node);
    nodes[node.id] = copy;

    const value = source.getValue(node.id, dashboardApi.VALUE_CHANGED_EVENT);
    if (isFilterPayload(value)) {
      filters.push({
        sourceNodeId: node.id,
        sourceType: node.type,
        selection: detach(value.selection ?? null),
        resolved: detach(value.resolved ?? null),
      });
    }

    if (copy.children) {
      const present: string[] = [];
      copy.children.forEach(childId => {
        const child = source.getNode(childId);
        if (child) {
          present.push(childId);
          visit(child);
        }
      });
      copy.children = present;
    }
  };

  visit(root);

  return {
    version: PRINT_CONTRACT_VERSION,
    rootId: root.id,
    nodes,
    filters,
  };
}
