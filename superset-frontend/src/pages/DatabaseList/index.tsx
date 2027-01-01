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
import { t, tn } from '@apache-superset/core/translation';
import {
  getExtensionsRegistry,
  SupersetClient,
  getClientErrorObject,
  isFeatureEnabled,
  FeatureFlag,
} from '@superset-ui/core';
import { useState, useMemo, useEffect, useCallback, useRef } from 'react';
import type { CellProps } from 'react-table';
import rison from 'rison';
import { useSelector } from 'react-redux';
import { useQueryParams, BooleanParam, StringParam } from 'use-query-params';
import { LocalStorageKeys, setItem } from 'src/utils/localStorageHelpers';
import { useListViewResource } from 'src/views/CRUD/hooks';
import {
  createErrorHandler,
  createFetchRelated,
  uploadUserPerms,
} from 'src/views/CRUD/utils';
import withToasts from 'src/components/MessageToasts/withToasts';
import SubMenu, { SubMenuProps } from 'src/features/home/SubMenu';
import {
  ActionButton,
  DeleteModal,
  Tooltip,
  List,
  Loading,
} from '@superset-ui/core/components';
import {
  ModifiedInfo,
  ListView,
  type ListViewColumn,
  ListViewFilterOperator as FilterOperator,
  ListViewFilters,
  type ListViewFetchDataConfig,
} from 'src/components';
import { Typography } from '@superset-ui/core/components/Typography';
import { getUrlParam } from 'src/utils/urlUtils';
import { ensureAppRoot } from 'src/utils/navigationUtils';
import { URL_PARAMS } from 'src/constants';
import { Icons } from '@superset-ui/core/components/Icons';
import { findPermission } from 'src/utils/findPermission';
import { isUserAdmin } from 'src/dashboard/util/permissionUtils';
import handleResourceExport from 'src/utils/export';
import { ExtensionConfigs } from 'src/features/home/types';
import { UserWithPermissionsAndRoles } from 'src/types/bootstrapTypes';
import type { MenuObjectProps } from 'src/types/bootstrapTypes';
import DatabaseModal from 'src/features/databases/DatabaseModal';
import OAuth2TokensModal from 'src/features/databases/OAuth2TokensModal';
import UploadDataModal from 'src/features/databases/UploadDataModel';
import { DatabaseObject } from 'src/features/databases/types';
import { QueryObjectColumns } from 'src/views/CRUD/types';
import { WIDER_DROPDOWN_WIDTH } from 'src/components/ListView/utils';
import { ModalTitleWithIcon } from 'src/components/ModalTitleWithIcon';
import type User from 'src/types/User';
import {
  canConnectSemanticLayers,
  databaseLabel,
  databaseLabelLower,
  databasesLabel,
} from 'src/features/semanticLayers/label';

const extensionsRegistry = getExtensionsRegistry();
const DatabaseDeleteRelatedExtension = extensionsRegistry.get(
  'database.delete.related',
);
const dbConfigExtraExtension = extensionsRegistry.get(
  'databaseconnection.extraOption',
);

const PAGE_SIZE = 25;
const SEMANTIC_LAYERS_FLAG = 'SEMANTIC_LAYERS' as FeatureFlag;

type ConnectionItem = DatabaseObject & {
  source_type?: 'database' | 'semantic_layer';
  sl_type?: string;
  changed_by?: User;
  changed_on_delta_humanized?: string;
};

interface DatabaseDeleteObject extends DatabaseObject {
  charts: any;
  dashboards: any;
  sqllab_tab_count: number;
  saved_query_count: number;
  datasets: {
    count: number;
    result: { id: number; table_name: string }[];
  };
}

/** How many dependent semantic views the delete confirmation lists by name. */
const MAX_DEPENDENT_VIEWS_LISTED = 10;

/** How many dependent datasets the delete confirmation lists by name. */
const MAX_DEPENDENT_DATASETS_LISTED = 10;

type SemanticLayerDeletePreview =
  | { status: 'loading'; item: ConnectionItem }
  | {
      status: 'loaded';
      item: ConnectionItem;
      dependentViewCount: number;
      dependentViewNames: string[];
      /** Archived views the caller may see; they also block the delete. */
      archivedViewCount: number;
    }
  | { status: 'failed'; item: ConnectionItem };

type ResolvedSemanticLayerDeletePreview = Exclude<
  SemanticLayerDeletePreview,
  { status: 'loading' }
>;

function SemanticLayerViewsNotice({
  preview,
}: {
  preview: ResolvedSemanticLayerDeletePreview;
}) {
  if (preview.status === 'failed') {
    return (
      <p>
        {t(
          'A semantic layer cannot be deleted while it contains semantic views. Its semantic views could not be listed.',
        )}
      </p>
    );
  }

  // A reachable layer always has all of its views counted (the layer's perm
  // and its views' perms travel together), so zero means genuinely empty —
  // never access-filtered.
  if (preview.dependentViewCount === 0 && preview.archivedViewCount > 0) {
    return (
      <p>
        {tn(
          'This semantic layer cannot be deleted because it still contains %s archived semantic view. Open Recently Archived and delete it permanently first.',
          'This semantic layer cannot be deleted because it still contains %s archived semantic views. Open Recently Archived and delete them permanently first.',
          preview.archivedViewCount,
          preview.archivedViewCount,
        )}
      </p>
    );
  }

  if (preview.dependentViewCount === 0) {
    return (
      <p>
        {t(
          'This semantic layer contains no semantic views. This cannot be undone.',
        )}
      </p>
    );
  }

  const listedViewCount = preview.dependentViewNames.length;
  const overflowViewCount = preview.dependentViewCount - listedViewCount;

  return (
    <>
      <p>
        {tn(
          'This semantic layer cannot be deleted because it still contains %s semantic view. Delete it first.',
          'This semantic layer cannot be deleted because it still contains %s semantic views. Delete them first.',
          preview.dependentViewCount,
          preview.dependentViewCount,
        )}
      </p>
      {listedViewCount > 0 && (
        <>
          <h4>{t('Semantic views in this layer')}</h4>
          <List
            split={false}
            size="small"
            dataSource={preview.dependentViewNames}
            renderItem={(name: string, index: number) => (
              <List.Item key={`${index}-${name}`} compact>
                <List.Item.Meta avatar={<span>•</span>} title={name} />
              </List.Item>
            )}
            footer={
              overflowViewCount > 0 && (
                <div>
                  {tn(
                    '... and %s other',
                    '... and %s others',
                    overflowViewCount,
                    overflowViewCount,
                  )}
                </div>
              )
            }
          />
        </>
      )}
    </>
  );
}
/**
 * Names the datasets blocking a connection delete.
 *
 * ``count`` is every dataset that blocks the delete; ``result`` is only the
 * subset the caller may see, because the related_objects endpoint
 * access-filters the names. The two therefore diverge, and the overflow footer
 * counts from what is actually listed rather than assuming a full page.
 */
function DatabaseDatasetDependents({
  datasets,
}: {
  datasets: DatabaseDeleteObject['datasets'];
}) {
  const listed = datasets.result.slice(0, MAX_DEPENDENT_DATASETS_LISTED);
  if (listed.length === 0) {
    // The count still explains the block in the message above; an empty list
    // under a heading would only imply the dependents had vanished.
    return null;
  }
  const unlistedCount = datasets.count - listed.length;

  return (
    <>
      <h4>{t('Affected Datasets')}</h4>
      <List
        split={false}
        size="small"
        dataSource={listed}
        renderItem={(result: { id: number; table_name: string }) => (
          <List.Item key={result.id} compact>
            <List.Item.Meta avatar={<span>•</span>} title={result.table_name} />
          </List.Item>
        )}
        footer={
          unlistedCount > 0 && (
            <div>
              {tn(
                '... and %s other',
                '... and %s others',
                unlistedCount,
                unlistedCount,
              )}
            </div>
          )
        }
      />
    </>
  );
}

interface DatabaseListProps {
  addDangerToast: (msg: string) => void;
  addSuccessToast: (msg: string) => void;
  addInfoToast: (msg: string) => void;
  user: {
    userId: string | number;
    firstName: string;
    lastName: string;
  };
}

function BooleanDisplay({ value }: { value: boolean }) {
  return value ? (
    <Icons.CheckOutlined iconSize="s" />
  ) : (
    <Icons.CloseOutlined iconSize="s" />
  );
}

// Defined at module scope so the cells keep a stable component type across
// renders; nested definitions would remount the cells on every render
// (see #45312).
function DatabaseAllowRunAsyncCell({
  row: { original },
}: CellProps<ConnectionItem>) {
  return original.source_type === 'semantic_layer' ? (
    <span>–</span>
  ) : (
    <BooleanDisplay value={Boolean(original.allow_run_async)} />
  );
}

function DatabaseAllowDmlCell({
  row: { original },
}: CellProps<ConnectionItem>) {
  return original.source_type === 'semantic_layer' ? (
    <span>–</span>
  ) : (
    <BooleanDisplay value={Boolean(original.allow_dml)} />
  );
}

function DatabaseAllowFileUploadCell({
  row: { original },
}: CellProps<ConnectionItem>) {
  return original.source_type === 'semantic_layer' ? (
    <span>–</span>
  ) : (
    <BooleanDisplay value={Boolean(original.allow_file_upload)} />
  );
}

function DatabaseExposeInSqllabCell({
  row: { original },
}: CellProps<ConnectionItem>) {
  return original.source_type === 'semantic_layer' ? (
    <span>–</span>
  ) : (
    <BooleanDisplay value={Boolean(original.expose_in_sqllab)} />
  );
}

function DatabaseLastModifiedCell({
  row: {
    original: { changed_by: changedBy, changed_on_delta_humanized: changedOn },
  },
}: CellProps<ConnectionItem>) {
  return <ModifiedInfo date={changedOn || ''} user={changedBy} />;
}

function DatabaseActionsCell({
  original,
  canEdit,
  canDelete,
  canExport,
  canManageOAuth2Tokens,
  canWriteLayer,
  isLoadingDependents,
  onEdit,
  onDelete,
  onExport,
  onSync,
  onManageOAuth2Tokens,
  onDeleteSemanticLayer,
  onEditSemanticLayer,
}: {
  original: ConnectionItem;
  canEdit: boolean;
  canDelete: boolean;
  canExport: boolean;
  canManageOAuth2Tokens: boolean;
  canWriteLayer: boolean;
  isLoadingDependents: boolean;
  onEdit: (database: ConnectionItem) => void;
  onDelete: (database: ConnectionItem) => void;
  onExport: (database: ConnectionItem) => void;
  onSync: (database: ConnectionItem) => void;
  onManageOAuth2Tokens: (database: ConnectionItem) => void;
  onDeleteSemanticLayer: (item: ConnectionItem) => void;
  onEditSemanticLayer: (uuid: string | null) => void;
}) {
  const isSemanticLayer = original.source_type === 'semantic_layer';

  if (isSemanticLayer) {
    if (!canWriteLayer) return null;
    return (
      <div className="actions">
        <ActionButton
          label={t('Delete')}
          tooltip={
            isLoadingDependents
              ? t('Loading dependent semantic views')
              : t('Delete')
          }
          placement="bottom"
          icon={
            isLoadingDependents ? (
              <Icons.LoadingOutlined iconSize="l" spin />
            ) : (
              <Icons.DeleteOutlined iconSize="l" />
            )
          }
          disabled={isLoadingDependents}
          onClick={() => onDeleteSemanticLayer(original)}
        />
        <ActionButton
          label={t('Edit')}
          tooltip={t('Edit')}
          placement="bottom"
          icon={<Icons.EditOutlined iconSize="l" />}
          onClick={() => onEditSemanticLayer(original.uuid ?? null)}
        />
      </div>
    );
  }

  const handleEdit = () => onEdit(original);
  const handleDelete = () => onDelete(original);
  const handleExport = () => onExport(original);
  const handleSync = () => onSync(original);
  if (!canEdit && !canDelete && !canExport && !canManageOAuth2Tokens) {
    return null;
  }
  return (
    <div className="actions">
      {canEdit && (
        <ActionButton
          label={t('Edit')}
          tooltip={t('Edit')}
          placement="bottom"
          icon={<Icons.EditOutlined data-test="edit-alt" iconSize="l" />}
          dataTest="database-edit"
          onClick={handleEdit}
        />
      )}
      {canExport && (
        <ActionButton
          label={t('Export')}
          tooltip={t('Export')}
          placement="bottom"
          icon={<Icons.DownloadOutlined iconSize="l" />}
          dataTest="database-export"
          onClick={handleExport}
        />
      )}
      {canEdit && (
        <ActionButton
          label={t('Sync Permissions')}
          tooltip={t('Sync Permissions')}
          placement="bottom"
          icon={<Icons.SyncOutlined iconSize="l" />}
          dataTest="database-sync-perm"
          onClick={handleSync}
        />
      )}
      {canManageOAuth2Tokens && original.engine_information?.oauth2_enabled && (
        <ActionButton
          label={t('Manage OAuth2 tokens')}
          tooltip={t('Manage OAuth2 tokens')}
          placement="bottom"
          icon={<Icons.KeyOutlined iconSize="l" />}
          dataTest="database-oauth2-tokens"
          onClick={() => onManageOAuth2Tokens(original)}
        />
      )}
      {canDelete && (
        <ActionButton
          label={t('Delete %s', databaseLabelLower())}
          tooltip={t('Delete %s', databaseLabelLower())}
          placement="bottom"
          icon={<Icons.DeleteOutlined iconSize="l" />}
          dataTest="database-delete"
          onClick={handleDelete}
        />
      )}
    </div>
  );
}

function DatabaseList({
  addDangerToast,
  addInfoToast,
  addSuccessToast,
  user,
}: DatabaseListProps) {
  const [tokensDatabase, setTokensDatabase] = useState<DatabaseObject | null>(
    null,
  );
  const showSemanticLayers = isFeatureEnabled(SEMANTIC_LAYERS_FLAG);

  const fullUser = useSelector<
    { user: UserWithPermissionsAndRoles },
    UserWithPermissionsAndRoles
  >(state => state.user);
  const canReadDatabase = findPermission(
    'can_read',
    'Database',
    fullUser.roles,
  );
  const canManageOAuth2Tokens = findPermission(
    'can_manage_oauth2_tokens',
    'Database',
    fullUser.roles,
  );
  const canReadLayer = findPermission(
    'can_read',
    'SemanticLayer',
    fullUser.roles,
  );
  const canWriteLayer = canConnectSemanticLayers(fullUser.roles);
  // From the user's roles, not `_info`, so a `?connect=` link opening on the
  // first render already knows whether to offer databases. The engine list
  // needs can_read too.
  const canConnectDatabase =
    canReadDatabase && findPermission('can_write', 'Database', fullUser.roles);

  // Standard database list view resource (used when SL flag is OFF)
  const {
    state: {
      loading: dbLoading,
      resourceCount: dbCount,
      resourceCollection: dbCollection,
    },
    hasPerm,
    fetchData: dbFetchData,
    refreshData: dbRefreshData,
  } = useListViewResource<DatabaseObject>(
    'database',
    databaseLabelLower(),
    addDangerToast,
    !showSemanticLayers || canReadDatabase,
  );

  // Combined endpoint state (used when SL flag is ON)
  const [combinedItems, setCombinedItems] = useState<ConnectionItem[]>([]);
  const [combinedCount, setCombinedCount] = useState(0);
  const [combinedLoading, setCombinedLoading] = useState(true);
  const [lastFetchConfig, setLastFetchConfig] =
    useState<ListViewFetchDataConfig | null>(null);

  const combinedFetchData = useCallback(
    (config: ListViewFetchDataConfig) => {
      setLastFetchConfig(config);
      setCombinedLoading(true);
      const { pageIndex, pageSize, sortBy, filters: filterValues } = config;

      const sourceTypeFilter = filterValues.find(f => f.id === 'source_type');
      const otherFilters = filterValues
        .filter(f => f.id !== 'source_type')
        .filter(
          ({ value }) => value !== '' && value !== null && value !== undefined,
        )
        .map(({ id, operator: opr, value }) => ({
          col: id,
          opr,
          value:
            value && typeof value === 'object' && 'value' in value
              ? value.value
              : value,
        }));

      const sourceTypeValue =
        sourceTypeFilter?.value && typeof sourceTypeFilter.value === 'object'
          ? (sourceTypeFilter.value as { value: string }).value
          : (sourceTypeFilter?.value as string | undefined);
      if (sourceTypeValue) {
        otherFilters.push({
          col: 'source_type',
          opr: 'eq',
          value: sourceTypeValue,
        });
      }

      const queryParams = rison.encode_uri({
        order_column: sortBy[0].id,
        order_direction: sortBy[0].desc ? 'desc' : 'asc',
        page: pageIndex,
        page_size: pageSize,
        ...(otherFilters.length ? { filters: otherFilters } : {}),
      });

      return SupersetClient.get({
        endpoint: `/api/v1/semantic_layer/connections/?q=${queryParams}`,
      })
        .then(({ json = {} }) => {
          setCombinedItems(json.result);
          setCombinedCount(json.count);
        })
        .catch(() => {
          addDangerToast(t('An error occurred while fetching connections'));
        })
        .finally(() => {
          setCombinedLoading(false);
        });
    },
    [addDangerToast],
  );

  const combinedRefreshData = useCallback(() => {
    if (lastFetchConfig) {
      return combinedFetchData(lastFetchConfig);
    }
    return undefined;
  }, [lastFetchConfig, combinedFetchData]);

  // Select the right data source based on feature flag
  const loading = showSemanticLayers ? combinedLoading : dbLoading;
  const databaseCount = showSemanticLayers ? combinedCount : dbCount;
  const databases: ConnectionItem[] = showSemanticLayers
    ? combinedItems
    : dbCollection;
  const fetchData = showSemanticLayers ? combinedFetchData : dbFetchData;
  const refreshData = showSemanticLayers ? combinedRefreshData : dbRefreshData;

  const shouldSyncPermsInAsyncMode = useSelector<any, boolean>(
    state => state.common?.conf.SYNC_DB_PERMISSIONS_IN_ASYNC_MODE,
  );
  const showDatabaseModal = getUrlParam(URL_PARAMS.showDatabaseModal);

  const [query, setQuery] = useQueryParams({
    databaseAdded: BooleanParam,
    connect: StringParam,
  });
  const [connectType, setConnectType] = useState<string | undefined>();
  const [connectModalOpen, setConnectModalOpen] = useState(false);
  // `?connect=<type>` opens that semantic layer provider's form, then leaves
  // the URL so a reload does not reopen it.
  useEffect(() => {
    if (!showSemanticLayers || !query.connect) return;
    if (canWriteLayer) {
      setConnectType(query.connect);
      setConnectModalOpen(true);
    }
    setQuery({ connect: undefined }, 'replaceIn');
  }, [showSemanticLayers, canWriteLayer, query.connect, setQuery]);

  const [databaseModalOpen, setDatabaseModalOpen] = useState<boolean>(
    showDatabaseModal || false,
  );
  const [databaseCurrentlyDeleting, setDatabaseCurrentlyDeleting] =
    useState<DatabaseDeleteObject | null>(null);
  const [currentDatabase, setCurrentDatabase] = useState<DatabaseObject | null>(
    null,
  );
  const [csvUploadDataModalOpen, setCsvUploadDataModalOpen] =
    useState<boolean>(false);
  const [excelUploadDataModalOpen, setExcelUploadDataModalOpen] =
    useState<boolean>(false);
  const [columnarUploadDataModalOpen, setColumnarUploadDataModalOpen] =
    useState<boolean>(false);
  const [slCurrentlyEditing, setSlCurrentlyEditing] = useState<string | null>(
    null,
  );
  const [slDeleting, setSLDeleting] = useState(false);
  const slDeleteRequest = useRef(0);
  const [slDeletePreview, setSlDeletePreview] =
    useState<SemanticLayerDeletePreview | null>(null);
  const layerStillHasViews =
    slDeletePreview?.status === 'loaded' &&
    slDeletePreview.dependentViewCount + slDeletePreview.archivedViewCount > 0;

  const [allowUploads, setAllowUploads] = useState<boolean>(false);
  const isAdmin = isUserAdmin(fullUser);
  const showUploads = allowUploads || isAdmin;

  const [preparingExport, setPreparingExport] = useState<boolean>(false);
  const { roles } = fullUser;
  const {
    CSV_EXTENSIONS,
    COLUMNAR_EXTENSIONS,
    EXCEL_EXTENSIONS,
    ALLOWED_EXTENSIONS,
  } = useSelector<any, ExtensionConfigs>(state => state.common.conf);

  useEffect(() => {
    if (query?.databaseAdded) {
      setQuery({ databaseAdded: undefined });
      refreshData();
    }
  }, [query, setQuery, refreshData]);

  const openDatabaseDeleteModal = useCallback(
    (database: DatabaseObject) =>
      SupersetClient.get({
        endpoint: `/api/v1/database/${database.id}/related_objects/`,
      })
        .then(({ json = {} }) => {
          setDatabaseCurrentlyDeleting({
            ...database,
            charts: json.charts,
            dashboards: json.dashboards,
            sqllab_tab_count: json.sqllab_tab_states.count,
            saved_query_count: json.saved_queries?.count ?? 0,
            // Tolerate a backend that predates the datasets block rather than
            // letting the confirmation crash on it.
            datasets: json.datasets ?? { count: 0, result: [] },
          });
        })
        .catch(
          createErrorHandler(errMsg =>
            t(
              'An error occurred while fetching database related data: %s',
              errMsg,
            ),
          ),
        ),
    [],
  );

  // A semantic layer cannot be deleted while it contains semantic views, so
  // the confirmation lists them and blocks the delete, as the database dialog
  // does for datasets. If the lookup fails the modal still opens: the server
  // refuses the delete if views remain. The generation counter drops stale
  // resolutions -- without it a slow lookup could reopen a modal the user
  // already dismissed, or replace a newer row's modal with an older one.
  const slDeleteLookupRef = useRef(0);
  const openSemanticLayerDeleteModal = useCallback((item: ConnectionItem) => {
    slDeleteLookupRef.current += 1;
    slDeleteRequest.current += 1;
    setSLDeleting(false);
    const lookupId = slDeleteLookupRef.current;
    setSlDeletePreview({ status: 'loading', item });
    // Archived views also block the delete; the count is best effort, since
    // the server refuses the delete either way.
    const archivedLookup: Promise<number> = isFeatureEnabled(
      FeatureFlag.SoftDelete,
    )
      ? SupersetClient.get({
          endpoint: `/api/v1/semantic_view/?q=${rison.encode_uri({
            filters: [
              { col: 'semantic_layer_uuid', opr: 'eq', value: item.uuid },
              { col: 'id', opr: 'semantic_view_deleted_state', value: 'only' },
            ],
            page_size: 1,
          })}`,
        }).then(
          ({ json = {} }) => json.count ?? 0,
          () => 0,
        )
      : Promise.resolve(0);
    return Promise.all([
      SupersetClient.get({
        endpoint: `/api/v1/datasource/?q=${rison.encode_uri({
          filters: [
            { col: 'semantic_layer_uuid', opr: 'eq', value: item.uuid },
          ],
          order_column: 'table_name',
          order_direction: 'asc',
          page: 0,
          page_size: MAX_DEPENDENT_VIEWS_LISTED,
        })}`,
      }),
      archivedLookup,
    ])
      .then(([{ json = {} }, archivedViewCount]) => {
        if (slDeleteLookupRef.current !== lookupId) return;
        setSlDeletePreview({
          status: 'loaded',
          item,
          dependentViewCount: json.count ?? 0,
          dependentViewNames: (json.result ?? []).map(
            (view: { table_name: string }) => view.table_name,
          ),
          archivedViewCount,
        });
      })
      .catch(() => {
        if (slDeleteLookupRef.current !== lookupId) return;
        setSlDeletePreview({ status: 'failed', item });
      });
  }, []);

  function handleDatabaseDelete(database: DatabaseObject) {
    const { id, database_name: dbName } = database;
    SupersetClient.delete({
      endpoint: `/api/v1/database/${id}`,
    }).then(
      () => {
        refreshData();
        addSuccessToast(t('Deleted: %s', dbName));

        // Remove any extension-related data
        if (dbConfigExtraExtension?.onDelete) {
          dbConfigExtraExtension.onDelete(database);
        }

        // Delete user-selected db from local storage
        setItem(LocalStorageKeys.Database, null);

        // Close delete modal
        setDatabaseCurrentlyDeleting(null);
      },
      createErrorHandler(errMsg =>
        addDangerToast(t('There was an issue deleting %s: %s', dbName, errMsg)),
      ),
    );
  }

  const handleDatabaseEditModal = useCallback(
    ({
      database = null,
      modalOpen = false,
    }: { database?: DatabaseObject | null; modalOpen?: boolean } = {}) => {
      // Set database and modal
      setCurrentDatabase(database);
      setDatabaseModalOpen(modalOpen);
    },
    [],
  );

  const canCreate = hasPerm('can_write');
  const canEdit = hasPerm('can_write');
  const canDelete = hasPerm('can_write');
  const canExport = hasPerm('can_export');

  const { canUploadCSV, canUploadColumnar, canUploadExcel } = uploadUserPerms(
    roles,
    CSV_EXTENSIONS,
    COLUMNAR_EXTENSIONS,
    EXCEL_EXTENSIONS,
    ALLOWED_EXTENSIONS,
  );

  const isDisabled = isAdmin && !allowUploads;

  const uploadDropdownMenu = [
    {
      label: t('Upload file to database'),
      childs: [
        {
          label: t('Upload CSV'),
          name: 'Upload CSV file',
          url: '#',
          onClick: () => {
            setCsvUploadDataModalOpen(true);
          },
          perm: canUploadCSV && showUploads,
          disable: isDisabled,
        },
        {
          label: t('Upload Excel'),
          name: 'Upload Excel file',
          url: '#',
          onClick: () => {
            setExcelUploadDataModalOpen(true);
          },
          perm: canUploadExcel && showUploads,
          disable: isDisabled,
        },
        {
          label: t('Upload Columnar'),
          name: 'Upload columnar file',
          url: '#',
          onClick: () => {
            setColumnarUploadDataModalOpen(true);
          },
          perm: canUploadColumnar && showUploads,
          disable: isDisabled,
        },
      ],
    },
  ];

  useEffect(() => {
    if (!canReadDatabase) {
      setAllowUploads(false);
      return undefined;
    }
    let active = true;
    const payload = {
      filters: [
        { col: 'allow_file_upload', opr: 'upload_is_enabled', value: true },
      ],
    };
    SupersetClient.get({
      endpoint: `/api/v1/database/?q=${rison.encode(payload)}`,
    })
      .then(({ json }) => {
        // Older GSheets and ClickHouse configurations may allow uploads even
        // though their engines do not support them.
        if (active) {
          setAllowUploads(
            json?.result?.some(
              (database: {
                engine_information?: { supports_file_upload?: boolean };
              }) => database.engine_information?.supports_file_upload,
            ) ?? false,
          );
        }
      })
      .catch(() => {
        if (active) setAllowUploads(false);
      });
    return () => {
      active = false;
    };
  }, [databaseModalOpen, connectModalOpen, canReadDatabase]);

  const filteredDropDown = uploadDropdownMenu.reduce<MenuObjectProps[]>(
    (prev, cur) => {
      // eslint-disable-next-line no-param-reassign
      cur.childs = cur.childs.filter(item => item.perm);
      if (!cur.childs.length) return prev;
      prev.push(cur);
      return prev;
    },
    [],
  );

  const menuData: SubMenuProps = {
    activeChild: 'Databases',
    dropDownLinks: filteredDropDown,
    name: databasesLabel(),
  };

  if ((showSemanticLayers ? canConnectDatabase : canCreate) || canWriteLayer) {
    const openDatabaseModal = () =>
      handleDatabaseEditModal({ modalOpen: true });

    if (showSemanticLayers) {
      // One "+ Data connection" button: its picker lists databases and
      // semantic layers, limited to what the user may connect.
      menuData.buttons = [
        {
          'data-test': 'btn-create-database',
          icon: <Icons.PlusOutlined iconSize="m" />,
          name: databaseLabel(),
          buttonStyle: 'primary',
          onClick: () => {
            setConnectType(undefined);
            setConnectModalOpen(true);
          },
        },
      ];
    } else {
      menuData.buttons = [
        {
          'data-test': 'btn-create-database',
          icon: <Icons.PlusOutlined iconSize="m" />,
          name: databaseLabel(),
          buttonStyle: 'primary',
          onClick: openDatabaseModal,
        },
      ];
    }
  }

  const handleDatabaseExport = useCallback(
    async (database: DatabaseObject) => {
      if (database.id === undefined) {
        return;
      }

      setPreparingExport(true);
      try {
        await handleResourceExport('database', [database.id], () => {
          setPreparingExport(false);
        });
      } catch {
        setPreparingExport(false);
        addDangerToast(
          t('There was an issue exporting the %s', databaseLabelLower()),
        );
      }
    },
    [addDangerToast, setPreparingExport],
  );

  const handleDatabasePermSync = useCallback(
    (database: DatabaseObject) => {
      if (shouldSyncPermsInAsyncMode) {
        addInfoToast(
          t('Validating connectivity for %s', database.database_name),
        );
      } else {
        addInfoToast(t('Syncing permissions for %s', database.database_name));
      }
      SupersetClient.post({
        endpoint: `/api/v1/database/${database.id}/sync_permissions/`,
      }).then(
        ({ response }) => {
          // Sync request
          if (response.status === 200) {
            addSuccessToast(
              t(
                'Permissions successfully synced for %s',
                database.database_name,
              ),
            );
          }
          // Async request
          else {
            addInfoToast(
              t(
                'Syncing permissions for %s in the background',
                database.database_name,
              ),
            );
          }
        },
        createErrorHandler(errMsg =>
          addDangerToast(
            t(
              'An error occurred while syncing permissions for %s: %s',
              database.database_name,
              errMsg,
            ),
          ),
        ),
      );
    },
    [shouldSyncPermsInAsyncMode, addInfoToast, addSuccessToast, addDangerToast],
  );

  const initialSort = [{ id: 'changed_on_delta_humanized', desc: true }];

  async function handleSemanticLayerDelete(item: ConnectionItem) {
    slDeleteRequest.current += 1;
    const request = slDeleteRequest.current;
    setSLDeleting(true);
    try {
      await SupersetClient.delete({
        endpoint: `/api/v1/semantic_layer/${item.uuid}`,
      });
      refreshData();
      addSuccessToast(t('Deleted: %s', item.database_name));
      if (request === slDeleteRequest.current) setSlDeletePreview(null);
    } catch (error) {
      const parsed = await getClientErrorObject(error);
      if (request !== slDeleteRequest.current) return;
      addDangerToast(
        t(
          'There was an issue deleting %s: %s',
          item.database_name,
          parsed.error,
        ),
      );
      // The layer gained views after the dialog counted them; recount so the
      // dialog lists them and blocks the delete.
      if (parsed.status === 422) openSemanticLayerDeleteModal(item);
    } finally {
      if (request === slDeleteRequest.current) setSLDeleting(false);
    }
  }

  const handleEditDatabase = useCallback(
    (database: ConnectionItem) =>
      handleDatabaseEditModal({ database, modalOpen: true }),
    [handleDatabaseEditModal],
  );

  const renderActionsCell = useCallback(
    ({ row: { original } }: CellProps<ConnectionItem>) => (
      <DatabaseActionsCell
        original={original}
        canEdit={canEdit}
        canDelete={canDelete}
        canExport={canExport}
        canManageOAuth2Tokens={canManageOAuth2Tokens}
        canWriteLayer={canWriteLayer}
        isLoadingDependents={
          slDeletePreview?.status === 'loading' &&
          slDeletePreview.item.uuid === original.uuid
        }
        onEdit={handleEditDatabase}
        onDelete={openDatabaseDeleteModal}
        onExport={handleDatabaseExport}
        onSync={handleDatabasePermSync}
        onManageOAuth2Tokens={setTokensDatabase}
        onDeleteSemanticLayer={openSemanticLayerDeleteModal}
        onEditSemanticLayer={setSlCurrentlyEditing}
      />
    ),
    [
      canEdit,
      canDelete,
      canExport,
      canManageOAuth2Tokens,
      canWriteLayer,
      slDeletePreview,
      handleEditDatabase,
      openDatabaseDeleteModal,
      handleDatabaseExport,
      handleDatabasePermSync,
      openSemanticLayerDeleteModal,
    ],
  );

  const columns = useMemo<ListViewColumn<DatabaseObject>[]>(
    () => [
      {
        accessor: 'database_name',
        Header: t('Name'),
        layout: 'title',
        id: 'database_name',
      },
      {
        accessor: 'backend',
        // i18n: the kind of system behind a connection: a database engine
        // (PostgreSQL, MySQL) or a semantic layer; not a server tier or a driver
        Header: t('Backend'),
        layout: 'identifier',
        disableSortBy: true,
        id: 'backend',
      },
      {
        accessor: 'allow_run_async',
        Header: (
          <Tooltip
            id="allow-run-async-header-tooltip"
            title={t('Asynchronous query execution')}
            placement="top"
          >
            <span>{t('AQE')}</span>
          </Tooltip>
        ),
        Cell: DatabaseAllowRunAsyncCell,
        layout: 'flag',
        id: 'allow_run_async',
      },
      {
        accessor: 'allow_dml',
        Header: (
          <Tooltip
            id="allow-dml-header-tooltip"
            title={t('Allow data manipulation language')}
            placement="top"
          >
            <span>{t('DML')}</span>
          </Tooltip>
        ),
        Cell: DatabaseAllowDmlCell,
        layout: 'flag',
        id: 'allow_dml',
      },
      {
        accessor: 'allow_file_upload',
        Header: t('File upload'),
        Cell: DatabaseAllowFileUploadCell,
        layout: 'flag',
        id: 'allow_file_upload',
      },
      {
        accessor: 'expose_in_sqllab',
        Header: t('Expose in SQL Lab'),
        Cell: DatabaseExposeInSqllabCell,
        layout: 'flag',
        id: 'expose_in_sqllab',
      },
      {
        Cell: DatabaseLastModifiedCell,
        Header: t('Last modified'),
        accessor: 'changed_on_delta_humanized',
        layout: 'dateRelative',
        id: 'changed_on_delta_humanized',
      },
      {
        Cell: renderActionsCell,
        Header: t('Actions'),
        id: 'actions',
        layout: 'actionsWide',
        hidden:
          !canEdit &&
          !canDelete &&
          !canExport &&
          !canWriteLayer &&
          !canManageOAuth2Tokens,
        disableSortBy: true,
      },
      {
        accessor: 'source_type',
        hidden: true,
        disableSortBy: true,
        id: 'source_type',
      },
      {
        accessor: QueryObjectColumns.ChangedBy,
        hidden: true,
        id: QueryObjectColumns.ChangedBy,
      },
    ],
    [
      canDelete,
      canEdit,
      canExport,
      canManageOAuth2Tokens,
      canWriteLayer,
      renderActionsCell,
    ],
  );

  const filters: ListViewFilters = useMemo(() => {
    const baseFilters: ListViewFilters = [
      {
        Header: t('Name'),
        key: 'search',
        id: 'database_name',
        input: 'search',
        operator: FilterOperator.Contains,
      },
    ];

    if (showSemanticLayers) {
      baseFilters.push({
        Header: t('Source'),
        key: 'source_type',
        id: 'source_type',
        input: 'select',
        operator: FilterOperator.Equals,
        unfilteredLabel: t('All'),
        selects: [
          ...(canReadDatabase
            ? [{ label: t('Database'), value: 'database' }]
            : []),
          ...(canReadLayer
            ? [{ label: t('Semantic Layer'), value: 'semantic_layer' }]
            : []),
        ],
      });
    }

    if (!showSemanticLayers) {
      baseFilters.push(
        {
          Header: t('Expose in SQL Lab'),
          key: 'expose_in_sql_lab',
          id: 'expose_in_sqllab',
          input: 'select',
          operator: FilterOperator.Equals,
          unfilteredLabel: t('All'),
          selects: [
            { label: t('Yes'), value: true },
            { label: t('No'), value: false },
          ],
        },
        {
          Header: (
            <Tooltip
              id="allow-run-async-filter-header-tooltip"
              title={t('Asynchronous query execution')}
              placement="top"
            >
              <span>{t('AQE')}</span>
            </Tooltip>
          ),
          key: 'allow_run_async',
          id: 'allow_run_async',
          input: 'select',
          operator: FilterOperator.Equals,
          unfilteredLabel: t('All'),
          selects: [
            { label: t('Yes'), value: true },
            { label: t('No'), value: false },
          ],
        },
        {
          Header: t('Modified by'),
          key: 'changed_by',
          id: 'changed_by',
          input: 'select',
          operator: FilterOperator.RelationOneMany,
          unfilteredLabel: t('All'),
          fetchSelects: createFetchRelated(
            'database',
            'changed_by',
            createErrorHandler(errMsg =>
              t(
                'An error occurred while fetching %s values: %s',
                databaseLabelLower(),
                errMsg,
              ),
            ),
            user,
          ),
          paginate: true,
          popupStyle: { minWidth: WIDER_DROPDOWN_WIDTH },
        },
      );
    }

    return baseFilters;
  }, [showSemanticLayers, canReadDatabase, canReadLayer]);

  return (
    <>
      <SubMenu {...menuData} />
      {tokensDatabase && (
        <OAuth2TokensModal
          key={tokensDatabase.id}
          database={tokensDatabase}
          onHide={() => setTokensDatabase(null)}
          addDangerToast={addDangerToast}
          addSuccessToast={addSuccessToast}
        />
      )}
      <DatabaseModal
        databaseId={currentDatabase?.id}
        show={databaseModalOpen}
        onHide={handleDatabaseEditModal}
        onDatabaseAdd={() => {
          refreshData();
        }}
      />
      <UploadDataModal
        addDangerToast={addDangerToast}
        addSuccessToast={addSuccessToast}
        onHide={() => {
          setCsvUploadDataModalOpen(false);
        }}
        show={csvUploadDataModalOpen}
        allowedExtensions={CSV_EXTENSIONS}
        type="csv"
      />
      <UploadDataModal
        addDangerToast={addDangerToast}
        addSuccessToast={addSuccessToast}
        onHide={() => {
          setExcelUploadDataModalOpen(false);
        }}
        show={excelUploadDataModalOpen}
        allowedExtensions={EXCEL_EXTENSIONS}
        type="excel"
      />
      <UploadDataModal
        addDangerToast={addDangerToast}
        addSuccessToast={addSuccessToast}
        onHide={() => {
          setColumnarUploadDataModalOpen(false);
        }}
        show={columnarUploadDataModalOpen}
        allowedExtensions={COLUMNAR_EXTENSIONS}
        type="columnar"
      />
      <DatabaseModal
        kind="connection"
        canConnectDatabase={canConnectDatabase}
        canConnectSemanticLayer={canWriteLayer}
        initialType={connectType}
        show={connectModalOpen}
        onDatabaseAdd={() => {
          refreshData();
        }}
        onSemanticLayerChange={refreshData}
        onHide={() => {
          setConnectModalOpen(false);
          setConnectType(undefined);
          refreshData();
        }}
      />
      <DatabaseModal
        kind="semantic_layer"
        show={!!slCurrentlyEditing}
        onSemanticLayerChange={refreshData}
        onHide={() => {
          setSlCurrentlyEditing(null);
          refreshData();
        }}
        semanticLayerUuid={slCurrentlyEditing ?? undefined}
      />
      {slDeletePreview && slDeletePreview.status !== 'loading' && (
        <DeleteModal
          preserveConfirmationOnConfirm
          loading={slDeleting}
          description={
            <>
              {!layerStillHasViews && (
                <p>
                  {t('Are you sure you want to delete')}{' '}
                  <b>{slDeletePreview.item.database_name}</b>?
                </p>
              )}
              <SemanticLayerViewsNotice preview={slDeletePreview} />
            </>
          }
          onConfirm={() => {
            handleSemanticLayerDelete(slDeletePreview.item);
          }}
          onHide={() => {
            slDeleteRequest.current += 1;
            setSlDeletePreview(null);
          }}
          open
          disablePrimaryButton={layerStillHasViews}
          disableConfirmationInput={layerStillHasViews}
          title={
            <ModalTitleWithIcon
              icon={<Icons.DeleteOutlined />}
              title={t('Delete Semantic Layer?')}
            />
          }
        />
      )}
      {databaseCurrentlyDeleting && (
        <DeleteModal
          description={
            <>
              {/* Datasets block the delete outright (the backend refuses while
                  any dataset still references the database), so the dataset
                  case must not promise a destructive outcome that cannot
                  happen -- it has to say the delete is blocked and name what
                  is blocking it. */}
              {databaseCurrentlyDeleting.datasets.count >= 1 ? (
                <p>
                  {t('The %s', databaseLabelLower())}{' '}
                  <b>{databaseCurrentlyDeleting.database_name}</b>{' '}
                  {tn(
                    'cannot be deleted because %s dataset is still attached to it.',
                    'cannot be deleted because %s datasets are still attached to it.',
                    databaseCurrentlyDeleting.datasets.count,
                    databaseCurrentlyDeleting.datasets.count,
                  )}{' '}
                  {t(
                    'Delete or move active datasets. To remove archived datasets, open Recently Archived and select Delete permanently.',
                  )}
                </p>
              ) : (
                <p>
                  {t('The %s', databaseLabelLower())}{' '}
                  <b>{databaseCurrentlyDeleting.database_name}</b>{' '}
                  {t(
                    'is linked to %s charts that appear on %s dashboards and users have %s SQL Lab tabs using this database open. Are you sure you want to continue? Deleting the database will break those objects.',
                    databaseCurrentlyDeleting.charts.count,
                    databaseCurrentlyDeleting.dashboards.count,
                    databaseCurrentlyDeleting.sqllab_tab_count,
                  )}
                </p>
              )}
              {databaseCurrentlyDeleting.datasets.count === 0 &&
                databaseCurrentlyDeleting.saved_query_count >= 1 && (
                  <p>
                    {tn(
                      '%s saved query on this database will also be permanently deleted, for every user who saved it.',
                      '%s saved queries on this database will also be permanently deleted, for every user who saved them.',
                      databaseCurrentlyDeleting.saved_query_count,
                      databaseCurrentlyDeleting.saved_query_count,
                    )}
                  </p>
                )}
              <DatabaseDatasetDependents
                datasets={databaseCurrentlyDeleting.datasets}
              />
              {databaseCurrentlyDeleting.dashboards.count >= 1 && (
                <>
                  <h4>{t('Affected Dashboards')}</h4>
                  <List
                    split={false}
                    size="small"
                    dataSource={databaseCurrentlyDeleting.dashboards.result.slice(
                      0,
                      10,
                    )}
                    renderItem={(result: { id: number; title: string }) => (
                      <List.Item key={result.id} compact>
                        <List.Item.Meta
                          avatar={<span>•</span>}
                          title={
                            <Typography.Link
                              href={ensureAppRoot(`/dashboard/${result.id}`)}
                              target="_atRiskItem"
                            >
                              {result.title}
                            </Typography.Link>
                          }
                        />
                      </List.Item>
                    )}
                    footer={
                      databaseCurrentlyDeleting.dashboards.result.length >
                        10 && (
                        <div>
                          {t(
                            '... and %s others',
                            databaseCurrentlyDeleting.dashboards.result.length -
                              10,
                          )}
                        </div>
                      )
                    }
                  />
                </>
              )}
              {databaseCurrentlyDeleting.charts.count >= 1 && (
                <>
                  <h4>{t('Affected Charts')}</h4>
                  <List
                    split={false}
                    size="small"
                    dataSource={databaseCurrentlyDeleting.charts.result.slice(
                      0,
                      10,
                    )}
                    renderItem={(result: {
                      id: number;
                      slice_name: string;
                    }) => (
                      <List.Item key={result.id} compact>
                        <List.Item.Meta
                          avatar={<span>•</span>}
                          title={
                            <Typography.Link
                              href={ensureAppRoot(
                                `/explore/?slice_id=${result.id}`,
                              )}
                              target="_atRiskItem"
                            >
                              {result.slice_name}
                            </Typography.Link>
                          }
                        />
                      </List.Item>
                    )}
                    footer={
                      databaseCurrentlyDeleting.charts.result.length > 10 && (
                        <div>
                          {t(
                            '... and %s others',
                            databaseCurrentlyDeleting.charts.result.length - 10,
                          )}
                        </div>
                      )
                    }
                  />
                </>
              )}

              {DatabaseDeleteRelatedExtension && (
                <DatabaseDeleteRelatedExtension
                  database={databaseCurrentlyDeleting}
                />
              )}
            </>
          }
          onConfirm={() => {
            if (databaseCurrentlyDeleting) {
              handleDatabaseDelete(databaseCurrentlyDeleting);
            }
          }}
          onHide={() => setDatabaseCurrentlyDeleting(null)}
          open
          disablePrimaryButton={databaseCurrentlyDeleting.datasets.count >= 1}
          disableConfirmationInput={
            databaseCurrentlyDeleting.datasets.count >= 1
          }
          title={
            <ModalTitleWithIcon
              icon={<Icons.DeleteOutlined />}
              title={t('Delete %s?', databaseLabel())}
            />
          }
        />
      )}

      <ListView<DatabaseObject>
        className="database-list-view"
        columns={columns}
        count={databaseCount}
        data={databases}
        fetchData={fetchData}
        filters={filters}
        initialSort={initialSort}
        loading={loading}
        addDangerToast={addDangerToast}
        addSuccessToast={addSuccessToast}
        refreshData={() => {}}
        pageSize={PAGE_SIZE}
      />

      {preparingExport && <Loading />}
    </>
  );
}

export default withToasts(DatabaseList);
