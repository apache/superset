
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
import type { ColumnKeyTypeType } from 'src/SqlLab/components/ColumnElement';

export interface TreeNodeData {
  id: string;
  name: string;
  type: 'schema' | 'table' | 'column' | 'empty';
  tableType?: string;
  schema?: string;
  columnData?: {
    name: string;
    keys?: { type: ColumnKeyTypeType }[];
    type: string;
  };
  children?: TreeNodeData[];
  disableCheckbox?: boolean;
}

export interface FetchLazyTablesParams {
  dbId: string | number;
  catalog: string | null | undefined;
  schema: string;
  forceRefresh: boolean;
}

export interface TableReference {
  schema: string;
  table_name: string;
}

export type ParsedTreeNodeId =
  | {
      type: 'schema';
      dbId: number;
      schema: string;
    }
  | {
      type: 'table';
      dbId: number;
      schema: string;
      tableName: string;
    }
  | {
      type: 'column';
      dbId: number;
      schema: string;
      tableName: string;
      columnName: string;
    };

const encodeNodeSegment = (value: string): string =>
  encodeURIComponent(value);

export const getSchemaNodeId = (
  dbId: number | undefined,
  schema: string,
): string => `schema:${dbId}:${encodeNodeSegment(schema)}`;

export const getTableNodeId = (
  dbId: number | undefined,
  schema: string,
  tableName: string,
): string =>
  `table:${dbId}:${encodeNodeSegment(schema)}:${encodeNodeSegment(tableName)}`;

export const getColumnNodeId = (
  dbId: number | undefined,
  schema: string,
  tableName: string,
  columnName: string,
): string =>
  `column:${dbId}:${encodeNodeSegment(schema)}:${encodeNodeSegment(
    tableName,
  )}:${encodeNodeSegment(columnName)}`;

export const parseTreeNodeId = (
  id: string,
): ParsedTreeNodeId | null => {
  const [type, rawDbId, ...rawSegments] = id.split(':');

  // Reject unsupported node types and malformed database IDs.
  if (
    !['schema', 'table', 'column'].includes(type) ||
    !rawDbId ||
    !/^\d+$/.test(rawDbId)
  ) {
    return null;
  }

  const dbId = Number(rawDbId);

  if (!Number.isSafeInteger(dbId)) {
    return null;
  }

  let segments: string[];

  try {
    segments = rawSegments.map(segment => decodeURIComponent(segment));
  } catch {
    return null;
  }

  if (type === 'schema' && segments.length === 1) {
    return {
      type,
      dbId,
      schema: segments[0],
    };
  }

  if (type === 'table' && segments.length === 2) {
    return {
      type,
      dbId,
      schema: segments[0],
      tableName: segments[1],
    };
  }

  if (type === 'column' && segments.length === 3) {
    return {
      type,
      dbId,
      schema: segments[0],
      tableName: segments[1],
      columnName: segments[2],
    };
  }

  return null;
};

export const tableReferenceKey = (table: TableReference): string =>
  JSON.stringify([table.schema, table.table_name]);

export const getSchemaKey = (
  dbId: number | string | undefined,
  catalog: string | null | undefined,
  schema: string,
): string =>
  JSON.stringify([
    dbId === undefined ? 'undefined' : String(dbId),
    catalog ?? '',
    schema,
  ]);

export const getTableKey = (
  dbId: number | string | undefined,
  catalog: string | null | undefined,
  schema: string,
  tableName: string,
): string =>
  JSON.stringify([
    dbId === undefined ? 'undefined' : String(dbId),
    catalog ?? '',
    schema,
    tableName,
  ]);
