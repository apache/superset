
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
import { handleKeyboardActivation } from '@superset-ui/core';
import { css, styled, useTheme } from '@apache-superset/core/theme';
import { t } from '@apache-superset/core/translation';
import type { NodeRendererProps } from 'react-arborist';
import {
  Checkbox,
  Icons,
  Tooltip,
  Typography,
} from '@superset-ui/core/components';
import ColumnElement from 'src/SqlLab/components/ColumnElement';
import { ActionButton } from '@superset-ui/core/components/ActionButton';
import copyTextToClipboard from 'src/utils/copy';
import {
  tableReferenceKey,
  type TreeNodeData,
  type TableReference,
  getTableKey,
  parseTreeNodeId,
} from './types';

const StyledColumnNode = styled.div`
  & > .ant-flex {
    flex: 1;
    margin-right: ${({ theme }) => theme.sizeUnit * 4}px;
    cursor: default;
  }

  .col-copy-action {
    opacity: 0;
    flex-shrink: 0;
    margin-left: ${({ theme }) => theme.sizeUnit}px;
  }

  &:hover .col-copy-action {
    opacity: 1;
  }
`;

const getOpacity = (disableCheckbox: boolean | undefined) =>
  disableCheckbox ? 0.6 : 1;

const highlightText = (text: string, keyword: string): React.ReactNode => {
  if (!keyword) {
    return text;
  }

  const lowerText = text.toLowerCase();
  const lowerKeyword = keyword.toLowerCase();
  const index = lowerText.indexOf(lowerKeyword);

  if (index === -1) {
    return text;
  }

  const beforeStr = text.substring(0, index);
  const matchStr = text.substring(index, index + keyword.length);
  const afterStr = text.slice(index + keyword.length);

  return (
    <>
      {beforeStr}
      <span className="highlighted">{matchStr}</span>
      {afterStr}
    </>
  );
};

export interface TreeNodeRendererProps extends NodeRendererProps<TreeNodeData> {
  manuallyOpenedNodes: Record<string, boolean>;
  loadingNodes: Record<string, boolean>;
  searchTerm: string;
  catalog: string | null | undefined;
  pinnedTableKeys: Set<string>;
  pinnedSchemas: Set<string>;
  selectStarMap: Record<string, string>;
  handleRefreshTables: (params: {
    dbId: number;
    catalog: string | null | undefined;
    schema: string;
  }) => void;
  handlePinTable: (
    tableName: string,
    schemaName: string,
    catalogName: string | null,
  ) => void;
  handleUnpinTable: (
    tableName: string,
    schemaName: string,
    catalogName: string | null,
  ) => void;
  handlePinSchema: (schemaName: string) => void;
  handleUnpinSchema: (schemaName: string) => void;
  refreshTableSchema: (id: string) => void;
  sortedTables: Record<string, boolean>;
  toggleSortColumns: (tableId: string) => void;
  showTablePins?: boolean;
  existingTableKeys?: Set<string>;
  onPreviewTable?: (table: TableReference) => void;
  multiSelect?: boolean;
  selectedTables?: TableReference[];
  onSelectionChange?: (tables: TableReference[]) => void;
  maxSelection?: number;
  disabled?: boolean;
}

const TreeNodeRenderer: React.FC<TreeNodeRendererProps> = ({
  node,
  style,
  loadingNodes,
  searchTerm,
  catalog,
  pinnedTableKeys,
  pinnedSchemas,
  selectStarMap,
  handleRefreshTables,
  handlePinTable,
  handleUnpinTable,
  handlePinSchema,
  handleUnpinSchema,
  refreshTableSchema,
  sortedTables,
  toggleSortColumns,
  showTablePins = true,
  existingTableKeys,
  onPreviewTable,
  multiSelect,
  selectedTables = [],
  onSelectionChange,
  maxSelection = 100,
  disabled = false,
}) => {
  const theme = useTheme();
  const { data } = node;

  // Parse node identifiers using the shared, encoded-ID parser.
  // Empty placeholder nodes have their own ID format and are handled below.
  const parsedNode =
    data.type === 'empty' ? null : parseTreeNodeId(data.id);

  const identifier = parsedNode?.type;
  const _dbId = parsedNode?.dbId;
  const parsedSchema = parsedNode?.schema;

  const parsedTable =
    parsedNode?.type === 'table' || parsedNode?.type === 'column'
      ? parsedNode.tableName
      : undefined;

  const schema = data.schema ?? parsedSchema ?? '';
  const tableName = data.type === 'table' ? data.name : parsedTable ?? '';
  const table = { schema, table_name: tableName };

  const isChecked = selectedTables.some(
    value => tableReferenceKey(value) === tableReferenceKey(table),
  );

  const isManuallyOpen = node.isOpen && !node.data.disableCheckbox;
  const isLoading = loadingNodes[data.id] ?? false;
  const isTablePreviewMode = Boolean(onPreviewTable);

  const nodeOpacity =
    isTablePreviewMode && identifier === 'table'
      ? getOpacity(!node.isSelected)
      : getOpacity(data.disableCheckbox);

  const renderIcon = () => {
    if (identifier === 'schema') {
      // Show loading icon when fetching data for schema
      if (isLoading) {
        return <Icons.LoadingOutlined iconSize="l" />;
      }

      return isManuallyOpen ? (
        <Icons.FolderOpenOutlined iconSize="l" />
      ) : (
        <Icons.FolderOutlined iconSize="l" />
      );
    }

    if (identifier === 'table') {
      const TableTypeIcon =
        data.tableType === 'view'
          ? Icons.FunctionOutlined
          : Icons.TableOutlined;

      if (isLoading) {
        return <Icons.LoadingOutlined iconSize="l" />;
      }

      return <TableTypeIcon iconSize="l" />;
    }

    return null;
  };

  // Empty placeholder node - no actions allowed
  if (data.type === 'empty') {
    return (
      <div
        className="tree-node"
        style={{
          ...style,
          opacity: 0.5,
          fontStyle: 'italic',
          cursor: 'default',
        }}
      >
        <span className="tree-node-icon">
          <Icons.FileOutlined iconSize="l" />
        </span>
        <span className="tree-node-title">{data.name}</span>
      </div>
    );
  }

  // Column nodes use ColumnElement
  if (identifier === 'column' && data.columnData) {
    const columnOpacity = isTablePreviewMode
      ? getOpacity(!node.isSelected && !node.parent?.isSelected)
      : 1;

    return (
      <StyledColumnNode
        className="tree-node"
        style={style}
        css={css`
          opacity: ${columnOpacity};
        `}
        data-selected={node.isSelected}
        onClick={e => {
          if (isTablePreviewMode) {
            e.stopPropagation();
          } else {
            node.select();
          }
        }}
      >
        <ColumnElement
          column={data.columnData}
          actions={
            // Pure event-boundary wrapper: only stops the click/keydown from
            // reaching the row's select handler, not itself interactive.
            // eslint-disable-next-line jsx-a11y/no-static-element-interactions
            <span
              className="col-copy-action"
              onClick={e => e.stopPropagation()}
              onKeyDown={e => e.stopPropagation()}
            >
              <ActionButton
                label={`copy-col-${data.name}`}
                tooltip={t('Copy column name')}
                icon={<Icons.CopyOutlined iconSize="m" />}
                onClick={() =>
                  copyTextToClipboard(() => Promise.resolve(data.name))
                }
              />
            </span>
          }
        />
      </StyledColumnNode>
    );
  }

  const showCheckbox =
    data.type === 'table' &&
    (multiSelect ?? Boolean(onSelectionChange)) &&
    onSelectionChange;

  return (
    // react-arborist's row wrapper (an ancestor of this element) already
    // supplies role="treeitem" and roving tabIndex/keyboard nav; this div
    // just forwards clicks/keys to node.select()/toggle(), so adding its
    // own role would create a nested-interactive-role anti-pattern.
    // eslint-disable-next-line jsx-a11y/no-static-element-interactions
    <div
      className="tree-node"
      style={style}
      data-selected={node.isSelected}
      onClick={e => {
        e.stopPropagation();

        if (data.type === 'table' && onPreviewTable) {
          node.select();
          onPreviewTable(table);
        }

        if (node.isLeaf) {
          node.select();
        } else {
          node.toggle();
        }
      }}
      onKeyDown={handleKeyboardActivation(() => {
        if (data.type === 'table' && onPreviewTable) {
          node.select();
          onPreviewTable(table);
        }

        if (node.isLeaf) {
          node.select();
        } else {
          node.toggle();
        }
      })}
    >
      {showCheckbox && (
        <Checkbox
          aria-label={t('Select table %s.%s', schema, tableName)}
          checked={isChecked}
          disabled={
            disabled || (!isChecked && selectedTables.length >= maxSelection)
          }
          onClick={event => event.stopPropagation()}
          onKeyDown={event => event.stopPropagation()}
          onChange={() =>
            onSelectionChange(
              isChecked
                ? selectedTables.filter(
                    value =>
                      tableReferenceKey(value) !== tableReferenceKey(table),
                  )
                : [...selectedTables, table],
            )
          }
        />
      )}

      <span
        className="tree-node-icon"
        css={css`
          opacity: ${nodeOpacity};
        `}
      >
        {renderIcon()}
      </span>

      <Typography.Text
        className="tree-node-title"
        css={css`
          opacity: ${nodeOpacity};
        `}
        ellipsis={{
          tooltip: { title: data.name, placement: 'topLeft' },
        }}
      >
        {highlightText(data.name, searchTerm)}
      </Typography.Text>

      {identifier === 'schema' && (
        // Pure event-boundary wrapper: only stops the click/keydown from
        // reaching the row's select handler, not itself interactive.
        // eslint-disable-next-line jsx-a11y/no-static-element-interactions
        <div
          className="side-action-container"
          onClick={e => e.stopPropagation()}
          onKeyDown={e => e.stopPropagation()}
        >
          {pinnedSchemas.has(schema) && (
            <div className="action-static">
              <ActionButton
                label={`pinned-schema-${schema}`}
                icon={
                  <Icons.PushpinFilled
                    iconSize="m"
                    css={css`
                      color: ${theme.colorTextDescription};
                    `}
                  />
                }
                onClick={() => handleUnpinSchema(schema)}
              />
            </div>
          )}

          <div className="action-hover">
            <ActionButton
              label={`refresh-schema-${schema}`}
              tooltip={t('Force refresh table list')}
              icon={<Icons.SyncOutlined iconSize="m" />}
              onClick={() => {
                handleRefreshTables({
                  dbId: Number(_dbId),
                  catalog,
                  schema,
                });
              }}
            />

            <ActionButton
              label={
                pinnedSchemas.has(schema)
                  ? `unpin-schema-${schema}`
                  : `pin-schema-${schema}`
              }
              tooltip={
                pinnedSchemas.has(schema)
                  ? t('Unpin from top')
                  : t('Pin to top')
              }
              icon={
                pinnedSchemas.has(schema) ? (
                  <Icons.PushpinFilled iconSize="m" />
                ) : (
                  <Icons.PushpinOutlined iconSize="m" />
                )
              }
              onClick={() =>
                pinnedSchemas.has(schema)
                  ? handleUnpinSchema(schema)
                  : handlePinSchema(schema)
              }
            />
          </div>
        </div>
      )}

      {identifier === 'table' &&
        (() => {
          const nodeDbId = Number(_dbId);
          const tableKey = getTableKey(nodeDbId, catalog, schema, tableName);
          const isPinned = pinnedTableKeys.has(tableKey);
          const hasExistingDataset = existingTableKeys?.has(tableKey) ?? false;
          const selectStar = selectStarMap[tableKey];

          return (
            // Pure event-boundary wrapper: only stops the click/keydown from
            // reaching the row's select handler, not itself interactive.
            // eslint-disable-next-line jsx-a11y/no-static-element-interactions
            <div
              className="side-action-container"
              onClick={e => e.stopPropagation()}
              onKeyDown={e => e.stopPropagation()}
            >
              {hasExistingDataset && (
                <Tooltip title={t('This table already has a dataset')}>
                  <Icons.WarningOutlined
                    iconSize="m"
                    aria-label={t('This table already has a dataset')}
                    css={css`
                      color: ${theme.colorWarning};
                      margin-right: ${theme.sizeUnit}px;
                    `}
                  />
                </Tooltip>
              )}

              {isPinned && (
                <div className="action-static">
                  <ActionButton
                    label={`pinned-${schema}-${tableName}`}
                    icon={
                      <Icons.PushpinFilled
                        iconSize="m"
                        css={css`
                          color: ${theme.colorTextDescription};
                        `}
                      />
                    }
                    onClick={() =>
                      handleUnpinTable(tableName, schema, catalog ?? null)
                    }
                  />
                </div>
              )}

              <div className="action-hover">
                {selectStar && (
                  <ActionButton
                    label={`copy-select-${schema}-${tableName}`}
                    tooltip={t('Copy SELECT statement to the clipboard')}
                    icon={<Icons.CopyOutlined iconSize="m" />}
                    onClick={() =>
                      copyTextToClipboard(() => Promise.resolve(selectStar))
                    }
                  />
                )}

                <ActionButton
                  label={`sort-cols-${schema}-${tableName}`}
                  tooltip={
                    sortedTables[data.id]
                      ? t('Sort by original table order')
                      : t('Sort columns alphabetically')
                  }
                  icon={
                    <Icons.SortAscendingOutlined
                      iconSize="m"
                      css={css`
                        color: ${
                          sortedTables[data.id] ? theme.colorPrimary : 'inherit'
                        };
                      `}
                    />
                  }
                  onClick={() => toggleSortColumns(data.id)}
                />

                <ActionButton
                  label={`refresh-schema-${schema}-${tableName}`}
                  tooltip={t('Refresh table schema')}
                  icon={<Icons.SyncOutlined iconSize="m" />}
                  onClick={() => refreshTableSchema(data.id)}
                />

                {showTablePins && (
                  <ActionButton
                    label={
                      isPinned
                        ? `unpin-${schema}-${tableName}`
                        : `pin-${schema}-${tableName}`
                    }
                    tooltip={
                      isPinned
                        ? t('Unpin from the result panel')
                        : t('Pin to the result panel')
                    }
                    icon={
                      isPinned ? (
                        <Icons.PushpinFilled iconSize="m" />
                      ) : (
                        <Icons.PushpinOutlined iconSize="m" />
                      )
                    }
                    onClick={() =>
                      isPinned
                        ? handleUnpinTable(tableName, schema, catalog ?? null)
                        : handlePinTable(tableName, schema, catalog ?? null)
                    }
                  />
                )}

                <ActionButton
                  label={`toggle-${schema}-${tableName}`}
                  tooltip={isManuallyOpen ? t('Collapse') : t('Expand')}
                  icon={
                    isManuallyOpen ? (
                      <Icons.UpOutlined iconSize="m" />
                    ) : (
                      <Icons.DownOutlined iconSize="m" />
                    )
                  }
                  onClick={() => node.toggle()}
                />
              </div>
            </div>
          );
        })()}
    </div>
  );
};

export default TreeNodeRenderer;
