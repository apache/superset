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
  DataRecordValue,
  QueryFormColumn,
  QueryObjectFilterClause,
} from '@superset-ui/core';
import {
  dimensionFilter,
  formatCrossFilterDimensionValue,
  toJsonSafeFilterValue,
  toKeyPart,
} from '../utils/crossFilter';

/** Fields kept on an ECharts tree node and returned from a click. */
export type TreeNodeDatum = {
  /** Typed id. The chart label is `name`, which is not unique. */
  nodeId: DataRecordValue;
  /** Raw name column. Absent when the chart has no name column. */
  nodeName?: DataRecordValue;
};

export function isTreeNodeDatum(data: unknown): data is TreeNodeDatum {
  return typeof data === 'object' && data !== null && 'nodeId' in data;
}

export function getTreeCrossFilterKey(idValue: DataRecordValue): string {
  return JSON.stringify([toKeyPart(idValue)]);
}

function chipLabel(
  idColumn: QueryFormColumn,
  idValue: DataRecordValue,
  nameColumn: QueryFormColumn | undefined,
  nameValue: DataRecordValue | undefined,
  coltypeMapping?: Record<string, number>,
): string {
  // The filter is the id. The chip shows the name the node is drawn with.
  if (nameColumn) {
    return formatCrossFilterDimensionValue(nameColumn, nameValue ?? null, {
      coltypeMapping,
    });
  }
  return formatCrossFilterDimensionValue(idColumn, idValue, { coltypeMapping });
}

export function getTreeCrossFilterDataMask({
  idColumn,
  idValue,
  nameColumn,
  nameValue,
  selectedKeys,
  coltypeMapping,
}: {
  idColumn: QueryFormColumn;
  idValue: DataRecordValue;
  nameColumn?: QueryFormColumn;
  nameValue?: DataRecordValue;
  selectedKeys: string[];
  coltypeMapping?: Record<string, number>;
}) {
  const key = getTreeCrossFilterKey(idValue);
  const isCurrentValueSelected = selectedKeys.includes(key);
  const active = !isCurrentValueSelected;
  const label = active
    ? chipLabel(idColumn, idValue, nameColumn, nameValue, coltypeMapping)
    : null;

  return {
    dataMask: {
      extraFormData: {
        filters: active ? [dimensionFilter(idColumn, idValue)] : [],
      },
      filterState: {
        label,
        value: label,
        selectedValues: active ? [key] : null,
      },
    },
    isCurrentValueSelected,
  };
}

export function getTreeDrillFilters({
  idColumn,
  idValue,
  nameColumn,
  nameValue,
  coltypeMapping,
}: {
  idColumn: QueryFormColumn;
  idValue: DataRecordValue;
  nameColumn?: QueryFormColumn;
  nameValue?: DataRecordValue;
  coltypeMapping?: Record<string, number>;
}): QueryObjectFilterClause[] {
  // The comparison is the id. The menu label is the name the node shows.
  const formattedVal = chipLabel(
    idColumn,
    idValue,
    nameColumn,
    nameValue,
    coltypeMapping,
  );
  if (idValue == null) {
    return [{ col: idColumn, op: 'IS NULL', formattedVal }];
  }
  return [
    {
      col: idColumn,
      op: '==',
      val: toJsonSafeFilterValue(idValue),
      formattedVal,
    },
  ];
}
