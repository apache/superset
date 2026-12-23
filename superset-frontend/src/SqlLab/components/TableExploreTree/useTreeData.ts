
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
import { useMemo, useReducer, useCallback, useEffect, useRef } from 'react';
import { useAppDispatch } from 'src/SqlLab/hooks/useAppDispatch';
import { t } from '@apache-superset/core/translation';
import {
  Table,
  type TableMetaData,
  useSchemas,
  useLazyTablesQuery,
  useTablesQuery,
  useLazyTableMetadataQuery,
  useLazyTableExtendedMetadataQuery,
} from 'src/hooks/apiResources';
import { addDangerToast } from 'src/components/MessageToasts/actions';
import {
  getSchemaKey,
  getTableKey,
  getSchemaNodeId,
  getTableNodeId,
  getColumnNodeId,
  parseTreeNodeId,
  type TreeNodeData,
} from './types';
import { ClientErrorObject, SupersetError } from '@superset-ui/core';

export const EMPTY_NODE_ID_PREFIX = 'empty:';

// Identifies the schema node whose table list failed to load, so the tree can
// automatically recover once the underlying Tables cache is refetched (e.g.
// after the OAuth2 redirect dispatches invalidateTags(['Tables'])).
interface ErroredNode {
  schemaKey: string;
  dbId: number;
  catalog: string | null | undefined;
  schema: string;
}

// Reducer state and actions
interface TreeDataState {
  tableData: Record<string, { options: Table[] }>;
  tableSchemaData: Record<string, TableMetaData>;
  loadingNodes: Record<string, boolean>;
  errorPayload: SupersetError | null;
  erroredNode: ErroredNode | null;
}

type TreeDataAction =
  | { type: 'SET_TABLE_DATA'; key: string; data: { options: Table[] } }
  | { type: 'SET_TABLE_SCHEMA_DATA'; key: string; data: TableMetaData }
  | { type: 'CLEAR_TABLE_SCHEMA_DATA'; key: string }
  | { type: 'SET_LOADING_NODE'; nodeId: string; loading: boolean }
  | { type: 'RESET_LOADING_NODES' }
  | {
      type: 'SET_ERROR';
      errorPayload: SupersetError | null;
      erroredNode: ErroredNode | null;
    };

const initialState: TreeDataState = {
  tableData: {},
  tableSchemaData: {},
  loadingNodes: {},
  errorPayload: null,
  erroredNode: null,
};

function treeDataReducer(
  state: TreeDataState,
  action: TreeDataAction,
): TreeDataState {
  switch (action.type) {
    case 'SET_TABLE_DATA':
      return {
        ...state,
        errorPayload: null,
        erroredNode: null,
        tableData: { ...state.tableData, [action.key]: action.data },
      };
    case 'SET_TABLE_SCHEMA_DATA':
      return {
        ...state,
        tableSchemaData: {
          ...state.tableSchemaData,
          [action.key]: action.data,
        },
      };
    case 'CLEAR_TABLE_SCHEMA_DATA': {
      const { [action.key]: _, ...rest } = state.tableSchemaData;
      return { ...state, tableSchemaData: rest };
    }
    case 'SET_LOADING_NODE':
      return {
        ...state,
        loadingNodes: {
          ...state.loadingNodes,
          [action.nodeId]: action.loading,
        },
      };
    case 'RESET_LOADING_NODES':
      return {
        ...state,
        loadingNodes: {},
      };
    case 'SET_ERROR':
      return {
        ...state,
        errorPayload: action.errorPayload,
        erroredNode: action.erroredNode,
      };

    default:
      return state;
  }
}

interface UseTreeDataParams {
  dbId: number | undefined;
  supportsSchemas?: boolean;
  catalog: string | null | undefined;
  pinnedTables: Record<string, TableMetaData | undefined>;
}

interface UseTreeDataResult {
  treeData: TreeNodeData[];
  isFetching: boolean;
  refetch: () => void;
  loadingNodes: Record<string, boolean>;
  selectStarMap: Record<string, string>;
  handleToggle: (id: string, isOpen: boolean) => Promise<void>;
  handleRefreshTables: (params: {
    dbId: number;
    catalog: string | null | undefined;
    schema: string;
  }) => void;
  refreshTableSchema: (id: string) => void;
  errorPayload: SupersetError | null;
}

const createEmptyNode = (parentId: string): TreeNodeData => ({
  id: `${EMPTY_NODE_ID_PREFIX}${parentId}`,
  name: t('No items'),
  type: 'empty',
});

const useTreeData = ({
  dbId,
  catalog,
  pinnedTables,
  supportsSchemas = true,
}: UseTreeDataParams): UseTreeDataResult => {
  const reduxDispatch = useAppDispatch();

  // Schema data from API
  const {
    currentData: schemaOptions,
    isFetching,
    refetch,
  } = useSchemas({ dbId, catalog: catalog || undefined });

  // Lazy query hooks
  const [fetchLazyTables] = useLazyTablesQuery();
  const [fetchTableMetadata] = useLazyTableMetadataQuery();
  const [fetchTableExtendedMetadata] = useLazyTableExtendedMetadataQuery();

  // Combined state for table data, schema data, loading nodes, and data version
  const [state, dispatch] = useReducer(treeDataReducer, initialState);
  const {
    tableData,
    tableSchemaData,
    loadingNodes,
    errorPayload,
    erroredNode,
  } = state;

  const activeSourceRef = useRef({ dbId, catalog });
  activeSourceRef.current = { dbId, catalog };

  const inFlightTableFetchesRef = useRef<Set<string>>(new Set());

  useEffect(() => {
    dispatch({ type: 'RESET_LOADING_NODES' });
  }, [dbId, catalog]);

  // Tables are loaded lazily on node toggle, so a schema whose table list fails
  // (e.g. an OAuth2 auth error) has no active subscription that would recover on
  // cache invalidation. Subscribe to the tables query for the single errored
  // node so that when OAuth2RedirectMessage dispatches invalidateTags(['Tables'])
  // after the redirect, this query refetches automatically. The subscribed
  // entry shares the cache key (dbId + schema) that the lazy fetch already
  // populated with the error, so this reflects that error and does not trigger
  // an eager refetch of its own.
  const erroredTablesResult = useTablesQuery(
    {
      dbId: erroredNode?.dbId,
      catalog: erroredNode?.catalog,
      schema: erroredNode?.schema,
      forceRefresh: false,
    },
    { skip: !erroredNode },
  );

  const wasFetchingErroredRef = useRef(false);

  useEffect(() => {
    // Recover the errored schema node when its subscribed tables query finishes
    // a fetch (driven by the Tables cache invalidation). Keying off the
    // isFetching true->false transition avoids acting on the initial rejected
    // state and on unrelated re-renders. On success, SET_TABLE_DATA repopulates
    // the node and clears the banner; on renewed failure the banner is re-armed.
    if (!erroredNode) {
      wasFetchingErroredRef.current = erroredTablesResult.isFetching;
      return;
    }

    const { isSuccess, isError, isFetching, currentData, error } =
      erroredTablesResult;

    const nodeId = getSchemaNodeId(
      erroredNode.dbId,
      erroredNode.schema,
    );

    if (isFetching && !wasFetchingErroredRef.current) {
      dispatch({ type: 'SET_LOADING_NODE', nodeId, loading: true });
    }

    if (!isFetching && wasFetchingErroredRef.current) {
      if (isSuccess && currentData) {
        dispatch({
          type: 'SET_TABLE_DATA',
          key: erroredNode.schemaKey,
          data: currentData,
        });
      } else if (isError) {
        dispatch({
          type: 'SET_ERROR',
          errorPayload: (error as ClientErrorObject)?.errors?.[0] ?? null,
          erroredNode,
        });
      }

      dispatch({ type: 'SET_LOADING_NODE', nodeId, loading: false });
    }

    wasFetchingErroredRef.current = isFetching;
  }, [erroredTablesResult, erroredNode]);

  // Shared helper: fetch table metadata + extended metadata and store in state.
  // preferCacheValue=true on initial open (use cached data if available),
  // preferCacheValue=false on explicit refresh (bypass cache).
  const fetchAndStoreTableSchema = useCallback(
    (id: string, preferCacheValue: boolean) => {
      const parsedNode = parseTreeNodeId(id);

      if (!parsedNode || parsedNode.type !== 'table') {
        return;
      }

      const {
        dbId: parsedDbId,
        schema,
        tableName: table,
      } = parsedNode;

      const tableKey = getTableKey(parsedDbId, catalog, schema, table);

      if (inFlightTableFetchesRef.current.has(tableKey)) return;

      inFlightTableFetchesRef.current.add(tableKey);
      dispatch({ type: 'SET_LOADING_NODE', nodeId: id, loading: true });

      // .unwrap() causes RTK Query to reject on error so .catch() fires.
      // Without it RTK Query resolves with { error } instead of rejecting.
      Promise.all([
        fetchTableMetadata(
          { dbId: parsedDbId, catalog, schema, table },
          preferCacheValue,
        ).unwrap(),
        fetchTableExtendedMetadata(
          { dbId: parsedDbId, catalog, schema, table },
          preferCacheValue,
        ).unwrap(),
      ])
        .then(([tableMetadata, tableExtendedMetadata]) => {
          if (tableMetadata) {
            dispatch({
              type: 'SET_TABLE_SCHEMA_DATA',
              key: tableKey,
              data: { ...tableMetadata, ...tableExtendedMetadata },
            });
          }
        })
        .catch(() => {
          if (
            activeSourceRef.current.dbId === parsedDbId &&
            activeSourceRef.current.catalog === catalog
          ) {
            reduxDispatch(
              addDangerToast(
                t(
                  'An error occurred while fetching table metadata for %s',
                  table,
                ),
              ),
            );
          }
        })
        .finally(() => {
          inFlightTableFetchesRef.current.delete(tableKey);

          if (
            activeSourceRef.current.dbId === parsedDbId &&
            activeSourceRef.current.catalog === catalog
          ) {
            dispatch({ type: 'SET_LOADING_NODE', nodeId: id, loading: false });
          }
        });
    },
    [catalog, fetchTableExtendedMetadata, fetchTableMetadata, reduxDispatch],
  );

  // Handle async loading when node is toggled open
  const handleToggle = useCallback(
    async (id: string, isOpen: boolean) => {
      // Only fetch when opening a node
      if (!isOpen) return;

      const parsedNode = parseTreeNodeId(id);

      if (!parsedNode) return;

      if (parsedNode.type === 'schema') {
        const { dbId: parsedDbId, schema } = parsedNode;
        const schemaKey = getSchemaKey(parsedDbId, catalog, schema);

        if (!tableData?.[schemaKey]) {
          dispatch({ type: 'SET_LOADING_NODE', nodeId: id, loading: true });

          fetchLazyTables(
            { dbId: parsedDbId, catalog, schema, forceRefresh: false },
            true,
          )
            .unwrap()
            .then(data => {
              if (data) {
                dispatch({ type: 'SET_TABLE_DATA', key: schemaKey, data });
              }
            })
            .catch(error => {
              dispatch({
                type: 'SET_ERROR',
                errorPayload: error?.errors?.[0] ?? null,
                erroredNode: {
                  schemaKey,
                  dbId: parsedDbId,
                  catalog,
                  schema,
                },
              });
            })
            .finally(() => {
              dispatch({
                type: 'SET_LOADING_NODE',
                nodeId: id,
                loading: false,
              });
            });
        }
      }

      if (parsedNode.type === 'table') {
        const {
          dbId: parsedDbId,
          schema,
          tableName: table,
        } = parsedNode;

        const tableKey = getTableKey(parsedDbId, catalog, schema, table);

        // Check pinnedTables first (it's stable)
        if (pinnedTables[tableKey]) return;

        if (!tableSchemaData[tableKey]) {
          fetchAndStoreTableSchema(id, true);
        }
      }
    },
    [
      catalog,
      fetchAndStoreTableSchema,
      fetchLazyTables,
      pinnedTables,
      tableData,
      tableSchemaData,
    ],
  );

  // Force-refresh the table list for a schema and update the tree
  const handleRefreshTables = useCallback(
    ({
      dbId: refreshDbId,
      catalog: refreshCatalog,
      schema,
    }: {
      dbId: number;
      catalog: string | null | undefined;
      schema: string;
    }) => {
      const schemaKey = getSchemaKey(refreshDbId, refreshCatalog, schema);
      const nodeId = getSchemaNodeId(refreshDbId, schema);

      dispatch({ type: 'SET_LOADING_NODE', nodeId, loading: true });

      fetchLazyTables({
        dbId: refreshDbId,
        catalog: refreshCatalog,
        schema,
        forceRefresh: true,
      })
        .unwrap()
        .then(data => {
          dispatch({ type: 'SET_TABLE_DATA', key: schemaKey, data });
        })
        .catch(error => {
          dispatch({
            type: 'SET_ERROR',
            errorPayload: error?.errors?.[0] ?? null,
            erroredNode: {
              schemaKey,
              dbId: refreshDbId,
              catalog: refreshCatalog,
              schema,
            },
          });
        })
        .finally(() => {
          dispatch({ type: 'SET_LOADING_NODE', nodeId, loading: false });
        });
    },
    [fetchLazyTables],
  );

  const refreshTableSchema = useCallback(
    (id: string) => {
      fetchAndStoreTableSchema(id, false);
    },
    [fetchAndStoreTableSchema],
  );

  // Build tree data
  const treeData = useMemo((): TreeNodeData[] => {
    const schemas =
      !supportsSchemas && dbId
        ? [{ value: '', label: t('Tables') }]
        : schemaOptions;

    const data = schemas?.map(schema => {
      const schemaKey = getSchemaKey(dbId, catalog, schema.value);
      const schemaId = getSchemaNodeId(dbId, schema.value);
      const tablesData = tableData?.[schemaKey];
      const tables = tablesData?.options;

      // Determine children for schema node
      let schemaChildren: TreeNodeData[];

      if (!tablesData) {
        // Not loaded yet - empty array makes it expandable
        schemaChildren = [];
      } else if (tables && tables.length > 0) {
        // Has tables
        schemaChildren = tables.map(({ value: tableName, type: tableType }) => {
          const tableKey = getTableKey(dbId, catalog, schema.value, tableName);
          const tableId = getTableNodeId(dbId, schema.value, tableName);

          const columnsData =
            tableSchemaData[tableKey] ?? pinnedTables[tableKey];

          const columns = columnsData?.columns;

          // Determine children for table node
          let tableChildren: TreeNodeData[];

          if (!columnsData) {
            // Not loaded yet
            tableChildren = [];
          } else if (columns && columns.length > 0) {
            // Has columns
            tableChildren = columns.map(col => ({
              id: getColumnNodeId(
                dbId,
                schema.value,
                tableName,
                col.name,
              ),
              name: col.name,
              type: 'column' as const,
              columnData: col,
            }));
          } else {
            // Loaded but empty
            tableChildren = [createEmptyNode(tableId)];
          }

          return {
            id: tableId,
            name: tableName,
            schema: schema.value,
            type: 'table' as const,
            tableType,
            children: tableChildren,
            disableCheckbox: !columnsData,
          };
        });
      } else {
        // Loaded but empty
        schemaChildren = [createEmptyNode(schemaId)];
      }

      return {
        id: schemaId,
        name: schema.label,
        schema: schema.value,
        type: 'schema' as const,
        children: schemaChildren,
        disableCheckbox: !tablesData,
      };
    });

    return data ?? [];
  }, [
    catalog,
    dbId,
    schemaOptions,
    supportsSchemas,
    tableData,
    tableSchemaData,
    pinnedTables,
  ]);

  // Map of tableKey -> selectStar SQL from table metadata
  const selectStarMap = useMemo(() => {
    const map: Record<string, string> = {};

    const addEntry = (key: string, meta: TableMetaData | undefined) => {
      if (meta?.selectStar) {
        map[key] = meta.selectStar;
      }
    };

    Object.entries(tableSchemaData).forEach(([key, meta]) =>
      addEntry(key, meta),
    );

    Object.entries(pinnedTables).forEach(([key, meta]) => addEntry(key, meta));

    return map;
  }, [tableSchemaData, pinnedTables]);

  return {
    treeData,
    isFetching,
    refetch,
    loadingNodes,
    selectStarMap,
    handleToggle,
    handleRefreshTables,
    refreshTableSchema,
    errorPayload,
  };
};

export default useTreeData;
