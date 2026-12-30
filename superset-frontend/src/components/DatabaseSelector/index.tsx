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
  ReactNode,
  useState,
  useMemo,
  useEffect,
  useRef,
  useCallback,
} from 'react';
import { t } from '@apache-superset/core/translation';
import {
  ErrorTypeEnum,
  SupersetClient,
  SupersetError,
} from '@superset-ui/core';
import { styled } from '@apache-superset/core/theme';
import rison from 'rison';
import RefreshLabel from '@superset-ui/core/components/RefreshLabel';
import { useToasts } from 'src/components/MessageToasts/withToasts';
import {
  useCatalogs,
  CatalogOption,
  useSchemas,
  SchemaOption,
} from 'src/hooks/apiResources';
import {
  Select,
  AsyncSelect,
  Label,
  LabeledValue as AntdLabeledValue,
  Button,
  Icons,
  EmptyState,
  Flex,
  Popover,
  Typography,
} from '@superset-ui/core/components';

import { ErrorMessageWithStackTrace } from 'src/components';
import type {
  DatabaseSelectorProps,
  DatabaseValue,
  DatabaseObject,
} from './types';
import { StyledFormLabel } from './styles';
import {
  databaseLabel,
  databasesLabelLower,
} from 'src/features/semanticLayers/label';

const DatabaseSelectorWrapper = styled.div<{ horizontal?: boolean }>`
  ${({ theme, horizontal }) =>
    horizontal
      ? `
      display: flex;
      flex-direction: row;
      column-gap: ${theme.sizeUnit * 2}px;
      align-items: center;
      min-width: 0;
      overflow: hidden;
      border: 1px solid ${theme.colorBorder};
      border-radius: ${theme.borderRadius}px;
      cursor: pointer;
      transition: border-color 0.2s ease;

      &:hover {
        color: ${theme.colorPrimary};
        border-color: ${theme.colorPrimary};

        & > button {
          color: ${theme.colorPrimary};
        }
      }

      & .ant-space-compact button {
        padding: ${theme.sizeUnit * 2}px;
      }

      & > button {
        min-width: 0;
        overflow: hidden;
        padding: 0 ${theme.sizeUnit * 2}px;
        border: 0;
        pointer-events: none;

        & > span {
          overflow: hidden;
          text-overflow: ellipsis;
          white-space: nowrap;
        }
      }
`
      : `
    .refresh {
      display: flex;
      align-items: center;
      width: 30px;
      margin-left: ${theme.sizeUnit}px;
    }

    .section {
      display: flex;
      flex-direction: row;
      align-items: center;
    }

    .select {
      width: calc(100% - 30px - ${theme.sizeUnit}px);
      flex: 1;
    }

      > div {
      margin-bottom: ${theme.sizeUnit * 4}px;
`}
`;

const LabelStyle = styled.div`
  display: flex;
  flex-direction: row;
  align-items: center;
  margin-left: ${({ theme }) => theme.sizeUnit - 2}px;
  min-width: 0;
  overflow: hidden;

  .backend {
    overflow: visible;
    flex-shrink: 0;
  }

  .name {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
`;

const SelectButton = styled(Button, {
  shouldForwardProp: prop => prop !== '$empty',
})<{ $empty: boolean }>`
  color: ${({ theme, $empty }) =>
    $empty ? theme.colorTextPlaceholder : theme.colorTextBase};
`;

export const SelectLabel = ({
  backend,
  databaseName,
}: {
  backend?: string;
  databaseName: string;
}) => (
  <LabelStyle>
    <Label className="backend">{backend || ''}</Label>
    <span className="name" title={databaseName}>
      {databaseName}
    </span>
  </LabelStyle>
);

const EMPTY_CATALOG_OPTIONS: CatalogOption[] = [];
const EMPTY_SCHEMA_OPTIONS: SchemaOption[] = [];

function displayHierarchyOption(option: CatalogOption | SchemaOption) {
  const label = option.value.replace(/%2e/gi, '.');
  return { ...option, label, title: label };
}

interface AntdLabeledValueWithOrder extends AntdLabeledValue {
  order: number;
}

export function DatabaseSelector({
  db,
  formMode = false,
  emptyState,
  getDbList,
  handleError,
  isDatabaseSelectEnabled = true,
  onDbChange,
  onEmptyResults,
  onCatalogChange,
  catalog,
  onSchemaChange,
  schema,
  readOnly = false,
  compactMode = false,
  sqlLabMode = false,
  filterBySqlLab = false,
  showSchema = true,
  onOpenModal,
  onLoadingChange,
}: DatabaseSelectorProps) {
  const showCatalogSelector = !!db?.allow_multi_catalog;
  const [currentDb, setCurrentDb] = useState<DatabaseValue | undefined>();
  const showSchemaSelector =
    (db?.supports_schemas ?? currentDb?.supports_schemas) !== false;
  const [errorPayload, setErrorPayload] = useState<SupersetError | null>();
  const [currentCatalog, setCurrentCatalog] = useState<
    CatalogOption | null | undefined
  >(catalog ? { label: catalog, value: catalog, title: catalog } : undefined);
  const catalogRef = useRef(catalog);
  catalogRef.current = catalog;
  const [currentSchema, setCurrentSchema] = useState<SchemaOption | undefined>(
    schema != null
      ? { label: schema, value: schema, title: schema }
      : undefined,
  );
  const schemaRef = useRef(schema);
  schemaRef.current = schema;
  const { addSuccessToast } = useToasts();

  const sortComparator = useCallback(
    (itemA: AntdLabeledValueWithOrder, itemB: AntdLabeledValueWithOrder) =>
      itemA.order - itemB.order,
    [],
  );

  const loadDatabases = useMemo(
    () =>
      async (
        search: string,
        page: number,
        pageSize: number,
      ): Promise<{
        data: DatabaseValue[];
        totalCount: number;
      }> => {
        const queryParams = rison.encode({
          order_column: 'database_name',
          order_direction: 'asc',
          page,
          page_size: pageSize,
          ...(formMode || !(sqlLabMode || filterBySqlLab)
            ? { filters: [{ col: 'database_name', opr: 'ct', value: search }] }
            : {
                filters: [
                  { col: 'database_name', opr: 'ct', value: search },
                  {
                    col: 'expose_in_sqllab',
                    opr: 'eq',
                    value: true,
                  },
                ],
              }),
        });
        const endpoint = `/api/v1/database/?q=${queryParams}`;
        return SupersetClient.get({ endpoint }).then(({ json }) => {
          const { result, count } = json;
          if (getDbList) {
            getDbList(result);
          }
          if (result.length === 0) {
            if (onEmptyResults) onEmptyResults(search);
          }

          const options = result.map((row: DatabaseObject, order: number) => {
            const engineInformation = (
              row as DatabaseObject & {
                engine_information?: {
                  supports_schemas?: boolean;
                  supports_partition_filter_mapping?: boolean;
                  partition_value_transform_default?: string | null;
                };
              }
            ).engine_information;
            return {
              label: (
                <SelectLabel
                  backend={row.backend}
                  databaseName={row.database_name}
                />
              ),
              value: row.id,
              id: `${row.backend}-${row.database_name}-${row.id}`,
              database_name: row.database_name,
              backend: row.backend,
              allow_multi_catalog: row.allow_multi_catalog,
              supports_schemas: engineInformation?.supports_schemas !== false,
              // Engine capabilities the dataset editor re-derives from when a
              // dataset is pointed at another database.
              supports_partition_filter_mapping:
                engineInformation?.supports_partition_filter_mapping,
              partition_value_transform_default:
                engineInformation?.partition_value_transform_default,
              order,
            };
          });

          return {
            data: options,
            totalCount: count ?? options.length,
          };
        });
      },
    [formMode, getDbList, sqlLabMode, filterBySqlLab, onEmptyResults],
  );

  useEffect(() => {
    setCurrentDb(current =>
      current?.id !== db?.id
        ? db
          ? {
              label: (
                <SelectLabel
                  backend={db.backend}
                  databaseName={db.database_name}
                />
              ),
              value: db.id,
              ...db,
            }
          : undefined
        : current,
    );
  }, [db]);

  function changeSchema(schema: SchemaOption | undefined) {
    setCurrentSchema(schema);
    if (onSchemaChange && schema?.value !== schemaRef.current) {
      onSchemaChange(schema?.value);
    }
  }

  const {
    currentData: schemaData,
    isFetching: loadingSchemas,
    refetch: refetchSchemas,
  } = useSchemas({
    dbId: currentDb?.value,
    catalog: currentCatalog?.value,
    onSuccess: (schemas, isFetched) => {
      setErrorPayload(null);
      if (currentDb?.supports_schemas !== false) {
        if (schemas.length === 1) {
          changeSchema(schemas[0]);
        } else if (
          !schemas.some(
            schemaOption => schemaRef.current === schemaOption.value,
          )
        ) {
          changeSchema(undefined);
        }
      }

      if (isFetched) {
        addSuccessToast('List refreshed');
      }
    },
    onError: error => {
      if (error?.errors) {
        setErrorPayload(error?.errors?.[0]);
      } else {
        handleError(t('There was an error loading the schemas'));
      }
    },
  });

  const schemaOptions = (schemaData || EMPTY_SCHEMA_OPTIONS).map(
    displayHierarchyOption,
  );
  const selectedSchema = currentSchema && displayHierarchyOption(currentSchema);

  function changeCatalog(catalog: CatalogOption | null | undefined) {
    setCurrentCatalog(catalog);
    setCurrentSchema(undefined);
    if (onCatalogChange && catalog?.value !== catalogRef.current) {
      onCatalogChange(catalog?.value);
    }
  }

  const {
    data: catalogData,
    isFetching: loadingCatalogs,
    refetch: refetchCatalogs,
  } = useCatalogs({
    dbId: showCatalogSelector ? currentDb?.value : undefined,
    onSuccess: (catalogs, isFetched) => {
      setErrorPayload(null);
      if (!showCatalogSelector) {
        changeCatalog(null);
      } else if (catalogs.length === 1) {
        changeCatalog(catalogs[0]);
      } else if (
        !catalogs.some(
          catalogOption => catalogRef.current === catalogOption.value,
        )
      ) {
        changeCatalog(undefined);
      }

      if (showCatalogSelector && isFetched) {
        addSuccessToast('List refreshed');
      }
    },
    onError: error => {
      if (showCatalogSelector) {
        if (error?.errors) {
          setErrorPayload(error?.errors?.[0]);
        } else {
          handleError(t('There was an error loading the catalogs'));
        }
      }
    },
  });

  const catalogOptions = (catalogData || EMPTY_CATALOG_OPTIONS).map(
    displayHierarchyOption,
  );
  const selectedCatalog = currentCatalog
    ? displayHierarchyOption(currentCatalog)
    : currentCatalog;
  const sqlLabCompactMode = sqlLabMode && compactMode;

  useEffect(() => {
    onLoadingChange?.(
      (showCatalogSelector && loadingCatalogs) ||
        (showSchemaSelector && loadingSchemas),
    );
  }, [
    onLoadingChange,
    showCatalogSelector,
    showSchemaSelector,
    loadingCatalogs,
    loadingSchemas,
  ]);

  function changeDatabase(
    value: { label: string; value: number } | undefined,
    database: DatabaseValue | undefined,
  ) {
    if (!database) {
      return;
    }
    // the database id is actually stored in the value property; the ID is used
    // for the DOM, so it can't be an integer
    const databaseWithId = { ...database, id: database.value };
    setCurrentDb(databaseWithId);
    setCurrentCatalog(undefined);
    setCurrentSchema(undefined);
    if (onDbChange) {
      onDbChange(databaseWithId);
    }
    if (onCatalogChange) {
      onCatalogChange(undefined);
    }
    if (onSchemaChange) {
      onSchemaChange(undefined);
    }
  }

  function renderSelectRow(
    label: string,
    select: ReactNode,
    refreshBtn: ReactNode,
    sqlLabModeConfig?: {
      icon?: ReactNode;
      displayValue?: ReactNode;
      disabled?: boolean;
      loading?: boolean;
    },
  ) {
    if (sqlLabMode && sqlLabModeConfig) {
      const displayValue = sqlLabModeConfig.displayValue ?? label;
      return (
        <>
          {sqlLabModeConfig.icon}
          <SelectButton
            buttonStyle="tertiary"
            disabled={sqlLabModeConfig.disabled}
            loading={sqlLabModeConfig.loading}
            $empty={!sqlLabModeConfig.displayValue}
          >
            {displayValue}
          </SelectButton>
        </>
      );
    }
    return (
      <>
        <StyledFormLabel>{label}</StyledFormLabel>
        <div className="section">
          <span className="select">{select}</span>
          <span className="refresh">{refreshBtn}</span>
        </div>
      </>
    );
  }

  function renderDatabaseSelect() {
    if (sqlLabMode) {
      return renderSelectRow(
        t(
          'Select %s or type to search %s',
          databaseLabel().toLowerCase(),
          databasesLabelLower(),
        ),
        null,
        null,
        {
          displayValue: currentDb ? (
            <SelectLabel
              backend={currentDb.backend}
              databaseName={currentDb.database_name}
            />
          ) : undefined,
          disabled: !isDatabaseSelectEnabled || readOnly,
        },
      );
    }
    return (
      <div>
        {renderSelectRow(
          databaseLabel(),
          <AsyncSelect
            ariaLabel={t(
              'Select %s or type to search %s',
              databaseLabel().toLowerCase(),
              databasesLabelLower(),
            )}
            optionFilterProps={['database_name', 'value']}
            data-test="select-database"
            lazyLoading={false}
            notFoundContent={emptyState}
            onChange={changeDatabase}
            value={currentDb}
            placeholder={t(
              'Select %s or type to search %s',
              databaseLabel().toLowerCase(),
              databasesLabelLower(),
            )}
            disabled={!isDatabaseSelectEnabled || readOnly}
            options={loadDatabases}
            sortComparator={sortComparator}
          />,
          null,
        )}
      </div>
    );
  }

  function renderCatalogSelect() {
    if (sqlLabMode) {
      return renderSelectRow(
        t('Select catalog or type to search catalogs'),
        null,
        null,
        {
          displayValue: selectedCatalog?.label,
          disabled: !currentDb || readOnly,
          loading: loadingCatalogs,
          icon: <Icons.RightOutlined />,
        },
      );
    }
    const refreshIcon = !readOnly && (
      <RefreshLabel
        onClick={refetchCatalogs}
        tooltipContent={t('Force refresh catalog list')}
      />
    );

    return (
      <>
        {renderSelectRow(
          t('Catalog'),
          <Select
            ariaLabel={t('Select catalog or type to search catalogs')}
            disabled={!currentDb || readOnly}
            labelInValue
            loading={loadingCatalogs}
            name="select-catalog"
            notFoundContent={t('No compatible catalog found')}
            placeholder={t('Select catalog or type to search catalogs')}
            onChange={item => changeCatalog(item as CatalogOption)}
            options={catalogOptions}
            showSearch
            value={selectedCatalog || undefined}
            allowClear
          />,
          refreshIcon,
        )}
      </>
    );
  }

  function renderSchemaSelect() {
    if (sqlLabMode) {
      return renderSelectRow(t('Select schema'), null, null, {
        displayValue: selectedSchema?.label,
        disabled: !currentDb || readOnly,
        loading: loadingSchemas,
        icon: <Icons.RightOutlined />,
      });
    }
    const refreshIcon = !readOnly && (
      <RefreshLabel
        onClick={refetchSchemas}
        tooltipContent={t('Force refresh schema list')}
      />
    );

    return (
      <>
        {renderSelectRow(
          t('Schema'),
          <Select
            ariaLabel={t('Select schema')}
            disabled={!currentDb || readOnly}
            labelInValue
            loading={loadingSchemas}
            name="select-schema"
            notFoundContent={t('No compatible schema found')}
            placeholder={t('Select schema')}
            onChange={item => changeSchema(item as SchemaOption)}
            options={schemaOptions}
            showSearch
            value={selectedSchema}
            allowClear
          />,
          refreshIcon,
        )}
      </>
    );
  }

  function renderError() {
    if (!errorPayload) return null;

    const error = (
      <ErrorMessageWithStackTrace error={errorPayload} source="crud" />
    );
    if (
      !sqlLabMode ||
      currentDb?.backend !== 'bigquery' ||
      errorPayload.error_type !== ErrorTypeEnum.OAUTH2_REDIRECT
    ) {
      return error;
    }

    // Keep the authorization link and dismiss button from opening the
    // surrounding SQL Lab connection picker and fetching schemas again.
    return (
      <div
        role="presentation"
        onClick={event => event.stopPropagation()}
        onKeyDown={event => {
          if (event.key === 'Enter' || event.key === ' ') {
            event.stopPropagation();
          }
        }}
      >
        {error}
      </div>
    );
  }

  return (
    <DatabaseSelectorWrapper
      data-test="DatabaseSelector"
      horizontal={Boolean(sqlLabMode)}
      onClick={sqlLabMode ? onOpenModal : undefined}
      role={sqlLabMode ? 'button' : undefined}
      tabIndex={sqlLabMode ? 0 : undefined}
      onKeyDown={
        sqlLabMode
          ? e => {
              if (e.key === 'Enter' || e.key === ' ') {
                onOpenModal?.();
              }
            }
          : undefined
      }
    >
      {renderDatabaseSelect()}
      {renderError()}
      {!sqlLabCompactMode && showCatalogSelector && renderCatalogSelect()}
      {showSchema &&
        !sqlLabCompactMode &&
        showSchemaSelector &&
        renderSchemaSelect()}
    </DatabaseSelectorWrapper>
  );
}

/** Render SQL Lab's connection/schema summary with a staged selection popover. */
export function DatabaseSelectorPopover({
  db,
  catalog,
  schema,
  onDbChange,
  onCatalogChange,
  onSchemaChange,
  compactMode,
  ...selectorProps
}: Omit<DatabaseSelectorProps, 'sqlLabMode' | 'onOpenModal'>) {
  const [open, setOpen] = useState(false);
  const [selectionSession, setSelectionSession] = useState(0);
  const [draftDb, setDraftDb] = useState<DatabaseObject>();
  const [draftCatalog, setDraftCatalog] = useState<string>();
  const [draftSchema, setDraftSchema] = useState<string>();
  const [loading, setLoading] = useState(false);

  const openSelector = () => {
    setSelectionSession(session => session + 1);
    setDraftDb(db ?? undefined);
    setDraftCatalog(catalog ?? undefined);
    setDraftSchema(schema);
    setLoading(false);
    setOpen(true);
  };

  const applySelection = () => {
    const databaseChanged = draftDb?.id !== db?.id;
    const catalogChanged = draftCatalog !== (catalog ?? undefined);
    if (draftDb && databaseChanged) onDbChange?.(draftDb);
    if (databaseChanged || catalogChanged) onCatalogChange?.(draftCatalog);
    if (databaseChanged || catalogChanged || draftSchema !== schema) {
      onSchemaChange?.(draftSchema);
    }
    setOpen(false);
  };

  return (
    <Popover
      open={open}
      onOpenChange={nextOpen => {
        if (nextOpen) openSelector();
        else setOpen(false);
      }}
      placement="bottomLeft"
      trigger="click"
      content={
        <Flex
          vertical
          gap="middle"
          component="fieldset"
          aria-label={t('Select Database and Schema')}
          style={{
            border: 0,
            margin: 0,
            padding: 0,
            width: 500,
            maxWidth: 'calc(100vw - 32px)',
          }}
        >
          <Typography.Title level={5} style={{ margin: 0 }}>
            {t('Select Database and Schema')}
          </Typography.Title>
          <DatabaseSelector
            {...selectorProps}
            key={`${selectionSession}:${draftDb?.id ?? 'no-db'}:${draftCatalog ?? ''}`}
            db={draftDb}
            catalog={draftCatalog}
            schema={draftSchema}
            emptyState={<EmptyState />}
            onDbChange={nextDb => {
              setDraftDb(nextDb);
              setDraftCatalog(undefined);
              setDraftSchema(undefined);
            }}
            onCatalogChange={nextCatalog => {
              setDraftCatalog(nextCatalog);
              setDraftSchema(undefined);
            }}
            onSchemaChange={setDraftSchema}
            onLoadingChange={setLoading}
          />
          <Flex justify="flex-end" gap="small">
            <Button
              buttonStyle="tertiary"
              onClick={event => {
                event?.stopPropagation();
                setOpen(false);
              }}
            >
              {t('Cancel')}
            </Button>
            <Button
              type="primary"
              disabled={!draftDb || loading}
              onClick={event => {
                event?.stopPropagation();
                applySelection();
              }}
            >
              {t('Select')}
            </Button>
          </Flex>
        </Flex>
      }
    >
      <span data-test="database-selector-trigger">
        <DatabaseSelector
          {...selectorProps}
          key={`${db?.id ?? 'no-db'}:${catalog ?? ''}:${schema ?? ''}`}
          db={db}
          catalog={catalog}
          schema={schema}
          onDbChange={onDbChange}
          onCatalogChange={onCatalogChange}
          onSchemaChange={onSchemaChange}
          sqlLabMode
          compactMode={compactMode}
          onOpenModal={openSelector}
        />
      </span>
    </Popover>
  );
}

export type { DatabaseObject };
