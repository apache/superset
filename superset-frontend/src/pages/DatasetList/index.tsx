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
import { styled, useTheme, css } from '@apache-superset/core/theme';
import {
  FunctionComponent,
  useState,
  useMemo,
  useCallback,
  useEffect,
  useRef,
  Key,
  type JSX,
} from 'react';
import type { CellProps } from 'react-table';
import { Link, useHistory } from 'react-router-dom';
import rison from 'rison';
import {
  createFetchRelated,
  createFetchDistinct,
  createFetchEditors,
  createErrorHandler,
} from 'src/views/CRUD/utils';
import { SUBJECT_OPTION_FILTER_PROPS } from 'src/features/subjects/SubjectSelectLabel';
import { SubjectPile } from 'src/features/subjects/SubjectPile';
import { useListViewResource } from 'src/views/CRUD/hooks';
import {
  ActionButton,
  Button,
  ConfirmStatusChange,
  CertifiedBadge,
  DeleteModal,
  Modal,
  Dropdown,
  Tooltip,
  InfoTooltip,
  DatasetTypeLabel,
  Loading,
  List,
  RlsBadge,
  type RlsFilterSummary,
} from '@superset-ui/core/components';
import {
  DatasourceModal,
  withCertificationFields,
  GenericLink,
  ImportModal as ImportModelsModal,
  ModifiedInfo,
  ListView,
  getListViewStateKey,
  ListViewFilterOperator as FilterOperator,
  type ListViewProps,
  type ListViewColumn,
  type ListViewFilters,
  type ListViewFetchDataConfig,
  ListViewTitleCell,
} from 'src/components';
import type { SelectOption } from 'src/components/ListView/types';
import { Typography } from '@superset-ui/core/components/Typography';
import handleResourceExport from 'src/utils/export';
import { ensureAppRoot, stripAppRoot } from 'src/utils/navigationUtils';
import {
  archiveConfirmContent,
  archiveToastContent,
  rememberArchivedType,
  archiveTitle,
  datasetArchiveImpact,
  deleteActionLabel,
  deletedToastContent,
  ToastContent,
  deleteFailedToast,
} from 'src/utils/softDeleteCopy';
import SubMenu, { SubMenuProps, ButtonProps } from 'src/features/home/SubMenu';
import Subject from 'src/types/Subject';
import withToasts from 'src/components/MessageToasts/withToasts';
import { Icons } from '@superset-ui/core/components/Icons';
import WarningIconWithTooltip from '@superset-ui/core/components/WarningIconWithTooltip';
import { findPermission } from 'src/utils/findPermission';
import { isUserEditorOrAdmin } from 'src/dashboard/util/permissionUtils';
import {
  PAGE_SIZE,
  SORT_BY,
  PASSWORDS_NEEDED_MESSAGE,
  CONFIRM_OVERWRITE_MESSAGE,
} from 'src/features/datasets/constants';
import DuplicateDatasetModal from 'src/features/datasets/DuplicateDatasetModal';
import type DatasetType from 'src/types/Dataset';
import SemanticViewEditModal from 'src/features/semanticViews/SemanticViewEditModal';
import AddSemanticViewModal from 'src/features/semanticViews/AddSemanticViewModal';
import DatabaseModal from 'src/features/databases/DatabaseModal';
import {
  canConnectSemanticLayers,
  datasetLabel,
  datasetLabelLower,
  datasetsLabel,
  datasetsLabelLower,
  databaseLabel,
} from 'src/features/semanticLayers/label';
import { useSelector } from 'react-redux';
import {
  QueryObjectColumns,
  FileEncryptedExtraFields,
} from 'src/views/CRUD/types';
import { WIDER_DROPDOWN_WIDTH } from 'src/components/ListView/utils';
import { ModalTitleWithIcon } from 'src/components/ModalTitleWithIcon';
import SemanticDeleteBlockers, {
  SemanticDeleteError,
} from 'src/features/semanticLayers/SemanticDeleteBlockers';
import type {
  BootstrapData,
  UserWithPermissionsAndRoles,
} from 'src/types/bootstrapTypes';
import type User from 'src/types/User';
import ViewListExtension from 'src/components/ViewListExtension';
import { ViewLocations } from 'src/core/viewLocations';
import { announceIfDeferred } from 'src/core/deferredWrites';

// Keep saved Default URLs compatible with the prefix-free SPA route.
const normalizeLegacyDashboardUrl = (url: string) =>
  url.replace(/^\/superset(?=\/dashboard(?:\/|$))/, '');

const SEMANTIC_LAYERS_FLAG = 'SEMANTIC_LAYERS' as FeatureFlag;
type DatasetExtra = {
  certification?: {
    certified_by?: string;
    details?: string;
  };
  warning_markdown?: string;
};

type FilterSelectOption = SelectOption | null | undefined;

const extensionsRegistry = getExtensionsRegistry();
const DatasetDeleteRelatedExtension = extensionsRegistry.get(
  'dataset.delete.related',
);

const Actions = styled.div`
  ${({ theme }) => css`
    color: ${theme.colorIcon};
  `}
`;

type Dataset = {
  changed_by_name: string;
  changed_by: User;
  changed_on_delta_humanized: string;
  database: {
    id: string;
    database_name: string;
  } | null;
  kind: 'physical' | 'virtual' | 'semantic_view';
  source_type?: 'database' | 'semantic_layer';
  can_modify?: boolean;
  explore_url: string;
  id: number;
  editors: Array<Subject>;
  schema: string | null;
  table_name: string;
  description?: string | null;
  cache_timeout?: number | null;
  extra?: string | DatasetExtra | null;
  sql?: string | null;
  rls_filters?: RlsFilterSummary[];
};

interface VirtualDataset extends Dataset {
  kind: 'virtual';
  extra: string | DatasetExtra;
  sql: string;
}

/**
 * The one predicate for "this row is a semantic view". Load-bearing for the
 * delete paths: the bulk handler routes rows to the semantic_view endpoint by
 * it, and the confirm modal decides by the same call whether to explain the
 * semantic-view archive rule. `kind`, not the optional `source_type`: `kind`
 * is required here and a schema Constant on the wire.
 */
const isSemanticView = (d: Pick<Dataset, 'kind'>): boolean =>
  d.kind === 'semantic_view';

interface DatasetListProps {
  addDangerToast: (msg: string) => void;
  addSuccessToast: (msg: string, options?: ToastContent['options']) => void;
  user?: UserWithPermissionsAndRoles;
}

type RelatedObjects = {
  count: number;
  restricted_count?: number;
  result: Array<Record<string, unknown>>;
};

type DatasetRelatedObjects = {
  charts: RelatedObjects;
  dashboards: RelatedObjects;
};

interface SemanticViewBlockerDetails extends Omit<
  SemanticDeleteError,
  'error'
> {
  id: number;
}

/** The `related_objects` answer for a semantic view about to be archived. */
interface SemanticViewImpact {
  total: number;
  inaccessible_count: number;
  blocking_reports: {
    total: number;
    dependents: SemanticDeleteError['dependents'];
    inaccessible_count: number;
  };
}

/**
 * What archiving a semantic view affects: charts and dashboards show an error
 * until it is restored, and an alert or report on it blocks the archive.
 */
type SemanticViewImpactLookup =
  | { status: 'idle' | 'loading' | 'failed' }
  | { status: 'done'; impact: SemanticViewImpact };

const SemanticViewArchiveImpact: FunctionComponent<{
  lookup: SemanticViewImpactLookup;
}> = ({ lookup }) => {
  if (lookup.status === 'loading') {
    return <p>{t('Checking for affected charts and dashboards…')}</p>;
  }
  if (lookup.status === 'failed') {
    return (
      <p>
        {t(
          'Could not check which charts and dashboards use this semantic view. Archiving it may make them unavailable.',
        )}
      </p>
    );
  }
  if (lookup.status !== 'done') return null;
  const { impact } = lookup;
  const { blocking_reports: blocking } = impact;
  if (blocking.total > 0) {
    return (
      <SemanticDeleteBlockers
        error={{
          error: t(
            'An alert or report uses this semantic view. Remove or repoint it before archiving the view.',
          ),
          dependents: blocking.dependents,
          inaccessible_count: blocking.inaccessible_count,
        }}
      />
    );
  }
  if (impact.total === 0) return null;
  return (
    <p>
      {tn(
        '%s chart, dashboard or filter uses this semantic view and will show an error until it is restored.',
        '%s charts, dashboards or filters use this semantic view and will show an error until it is restored.',
        impact.total,
        impact.total,
      )}
    </p>
  );
};

type BulkRelatedLookup =
  | { status: 'idle' | 'loading' | 'failed' }
  | { status: 'done'; related: DatasetRelatedObjects };

/**
 * The "Affected Dashboards" / "Affected Charts" lists rendered inside a dataset
 * delete confirmation, capped at 10 each with an overflow footer. Shared by the
 * single-row delete modal and the bulk-delete confirm. `count` is the full
 * number of dependents; `result` only holds the ones the user can see.
 */
const AffectedObjectsList: FunctionComponent<DatasetRelatedObjects> = ({
  charts,
  dashboards,
}) => (
  <>
    {dashboards.count >= 1 && (
      <>
        <h4>{t('Affected Dashboards')}</h4>
        <List
          split={false}
          size="small"
          dataSource={dashboards.result.slice(0, 10)}
          renderItem={(result: {
            id: Key | null | undefined;
            title: string;
          }) => (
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
            dashboards.result.length > 10 && (
              <div>{t('... and %s others', dashboards.result.length - 10)}</div>
            )
          }
        />
        {(dashboards.restricted_count ?? 0) > 0 && (
          <p>
            {tn(
              '%s additional restricted dashboard',
              '%s additional restricted dashboards',
              dashboards.restricted_count,
              dashboards.restricted_count,
            )}
          </p>
        )}
      </>
    )}
    {charts.count >= 1 && (
      <>
        <h4>{t('Affected Charts')}</h4>
        <List
          split={false}
          size="small"
          dataSource={charts.result.slice(0, 10)}
          renderItem={(result: {
            id: Key | null | undefined;
            slice_name: string;
          }) => (
            <List.Item key={result.id} compact>
              <List.Item.Meta
                avatar={<span>•</span>}
                title={
                  <Typography.Link
                    href={ensureAppRoot(`/explore/?slice_id=${result.id}`)}
                    target="_atRiskItem"
                  >
                    {result.slice_name}
                  </Typography.Link>
                }
              />
            </List.Item>
          )}
          footer={
            charts.result.length > 10 && (
              <div>{t('... and %s others', charts.result.length - 10)}</div>
            )
          }
        />
        {(charts.restricted_count ?? 0) > 0 && (
          <p>
            {tn(
              '%s additional restricted chart',
              '%s additional restricted charts',
              charts.restricted_count,
              charts.restricted_count,
            )}
          </p>
        )}
      </>
    )}
  </>
);

// `undefined` means the stored JSON did not parse; a missing or null
// `extra` parses to itself.
const parseDatasetExtra = (
  extra: Dataset['extra'],
): DatasetExtra | null | undefined => {
  try {
    return typeof extra === 'string'
      ? JSON.parse(extra)
      : (extra as DatasetExtra | null);
  } catch {
    return undefined;
  }
};

function DatasetNameCell({
  row: {
    original: {
      id,
      extra,
      table_name: datasetTitle,
      description,
      explore_url: exploreURL,
      rls_filters: rlsFilters,
    },
  },
  preventUnsafeDefaultUrls,
}: CellProps<Dataset> & { preventUnsafeDefaultUrls: boolean }) {
  // `explore_url` arrives router-relative from the backend (already
  // carrying the application root under a subdirectory deployment).
  // react-router's <Link>/<GenericLink> resolve `to` against the
  // Router basename, which re-prefixes the root — so strip it here to
  // avoid a doubled `/superset/superset/...`. External
  // `default_endpoint` URLs pass through unchanged.
  const exploreTo = normalizeLegacyDashboardUrl(stripAppRoot(exploreURL));
  let titleLink: JSX.Element;
  if (preventUnsafeDefaultUrls) {
    titleLink = (
      <Link data-test="internal-link" to={exploreTo} title={datasetTitle}>
        {datasetTitle}
      </Link>
    );
  } else {
    titleLink = (
      // exploreUrl can be a link to Explore or an external link
      // in the first case use SPA routing, else use HTML anchor
      <GenericLink to={exploreTo} title={datasetTitle}>
        {datasetTitle}
      </GenericLink>
    );
  }
  const parsedExtra = parseDatasetExtra(extra);
  if (parsedExtra === undefined && typeof extra === 'string') {
    return titleLink;
  }
  return (
    <ListViewTitleCell
      leading={
        <>
          {parsedExtra?.certification && (
            <CertifiedBadge
              certifiedBy={parsedExtra.certification.certified_by}
              details={parsedExtra.certification.details}
              size="l"
            />
          )}
          {parsedExtra?.warning_markdown && (
            <WarningIconWithTooltip
              warningMarkdown={parsedExtra.warning_markdown}
              size="l"
            />
          )}
          {rlsFilters && rlsFilters.length > 0 && (
            <RlsBadge rlsFilters={rlsFilters} size="l" />
          )}
        </>
      }
      trailing={
        <>
          {description && <InfoTooltip tooltip={description} />}
          <ViewListExtension
            viewId={ViewLocations.listView.dataset.nameCell}
            viewProps={{ assetId: id }}
          />
        </>
      }
    >
      {titleLink}
    </ListViewTitleCell>
  );
}

function DatasetTypeCell({
  row: {
    original: { kind },
  },
}: CellProps<Dataset>) {
  return (
    <DatasetTypeLabel
      datasetType={kind}
      label={isSemanticView({ kind }) ? t('Semantic View') : undefined}
    />
  );
}

function DatasetEditorsCell({
  row: {
    original: { editors = [] },
  },
}: CellProps<Dataset>) {
  return <SubjectPile subjects={editors} />;
}

function DatasetLastModifiedCell({
  row: {
    original: { changed_on_delta_humanized: changedOn, changed_by: changedBy },
  },
}: CellProps<Dataset>) {
  return <ModifiedInfo date={changedOn} user={changedBy} />;
}

interface DatasetActionsCellProps extends CellProps<Dataset> {
  user?: UserWithPermissionsAndRoles;
  canEdit: boolean;
  canDelete: boolean;
  canExport: boolean;
  canDuplicate: boolean;
  deletePermissionError: (dataset: Dataset) => string | undefined;
  onSemanticViewDelete: (dataset: Dataset) => void;
  onSemanticViewEdit: (dataset: Dataset) => void;
  onEdit: (dataset: Dataset) => void;
  onDelete: (dataset: Dataset) => void;
  onExport: (datasets: Dataset[]) => void;
  onDuplicate: (dataset: VirtualDataset) => void;
}

function DatasetActionsCell({
  row: { original },
  user,
  canEdit,
  canDelete,
  canExport,
  canDuplicate,
  deletePermissionError,
  onSemanticViewDelete,
  onSemanticViewEdit,
  onEdit,
  onDelete,
  onExport,
  onDuplicate,
}: DatasetActionsCellProps) {
  const allowEdit = isSemanticView(original)
    ? original.can_modify === true
    : isUserEditorOrAdmin(user, original.editors);
  const deleteError = deletePermissionError(original);

  // Semantic view: show edit and delete buttons
  if (isSemanticView(original)) {
    if (!canEdit && !canDelete && !allowEdit) return null;
    return (
      <Actions className="actions">
        {(canDelete || allowEdit) && (
          <ActionButton
            label={t('Delete')}
            tooltip={deleteError ?? t('Delete')}
            placement="bottom"
            icon={<Icons.DeleteOutlined iconSize="l" />}
            dataTest="dataset-row-delete"
            disabled={!allowEdit}
            onClick={() => onSemanticViewDelete(original)}
          />
        )}
        {(canEdit || allowEdit) && (
          <ActionButton
            label={t('Edit')}
            tooltip={
              allowEdit
                ? t('Edit')
                : t('You do not have permission to modify this semantic view.')
            }
            placement="bottom"
            icon={<Icons.EditOutlined iconSize="l" />}
            dataTest="dataset-row-edit"
            disabled={!allowEdit}
            onClick={() => onSemanticViewEdit(original)}
          />
        )}
      </Actions>
    );
  }

  // Dataset: full set of actions
  const handleEdit = () => onEdit(original);
  const handleDelete = () => onDelete(original);
  const handleExport = () => onExport([original]);
  const handleDuplicate = () => {
    if (original.kind === 'virtual' && original.sql) {
      onDuplicate(original as VirtualDataset);
    }
  };
  if (!canEdit && !canDelete && !canExport && !canDuplicate) {
    return null;
  }
  return (
    <Actions className="actions">
      {canEdit && (
        <ActionButton
          label={t('Edit')}
          tooltip={
            allowEdit
              ? t('Edit')
              : t(
                  'You must be a dataset editor in order to edit. Please reach out to a dataset editor to request modifications or edit access.',
                )
          }
          placement="bottom"
          icon={<Icons.EditOutlined iconSize="l" />}
          dataTest="dataset-row-edit"
          disabled={!allowEdit}
          onClick={handleEdit}
        />
      )}
      {canExport && (
        <ActionButton
          label={t('Export')}
          tooltip={t('Export')}
          placement="bottom"
          icon={<Icons.DownloadOutlined iconSize="l" />}
          dataTest="dataset-row-export"
          onClick={handleExport}
        />
      )}
      {canDuplicate && original.kind === 'virtual' && (
        <ActionButton
          label={t('Duplicate')}
          tooltip={t('Duplicate')}
          placement="bottom"
          icon={<Icons.CopyOutlined iconSize="l" />}
          dataTest="dataset-row-duplicate"
          onClick={handleDuplicate}
        />
      )}
      {canDelete && (
        <ActionButton
          label={deleteActionLabel()}
          tooltip={deleteError ?? deleteActionLabel()}
          placement="bottom"
          icon={<Icons.DeleteOutlined iconSize="l" />}
          dataTest="dataset-row-delete"
          disabled={!allowEdit}
          onClick={handleDelete}
        />
      )}
      <ViewListExtension
        viewId={ViewLocations.listView.dataset.actions}
        viewProps={{ assetId: original.id }}
      />
    </Actions>
  );
}

const DatasetList: FunctionComponent<DatasetListProps> = ({
  addDangerToast,
  addSuccessToast,
  user,
}) => {
  const history = useHistory();
  const theme = useTheme();
  const {
    state: { bulkSelectEnabled },
    hasPerm,
    toggleBulkSelect,
  } = useListViewResource<Dataset>(
    'dataset',
    datasetLabelLower(),
    addDangerToast,
  );

  // Combined endpoint state
  // Semantic views in a pending bulk delete follow their own blocking rule
  // (alerts and reports), which the confirm copy explains. Captured when the
  // bulk action fires, before the modal opens.
  const [pendingBulkSemanticCount, setPendingBulkSemanticCount] = useState(0);
  // A refused bulk delete deletes nothing; the views without dependents can be
  // deleted after a second confirmation.
  const [bulkDeleteRefusal, setBulkDeleteRefusal] = useState<{
    blocked: Dataset[];
    unblocked: Dataset[];
    error: SemanticDeleteError;
    details: SemanticViewBlockerDetails[];
  } | null>(null);
  // Dependents of the current bulk selection, so the bulk confirm can warn
  // about the blast radius the same way the single-row delete modal does.
  const [bulkRelatedLookup, setBulkRelatedLookup] = useState<BulkRelatedLookup>(
    { status: 'idle' },
  );
  // Bumped on every lookup so a slow response for a previous selection is
  // dropped instead of overwriting the current one.
  const bulkRelatedLookupId = useRef(0);
  const [datasets, setDatasets] = useState<Dataset[]>([]);
  const [datasetCount, setDatasetCount] = useState(0);
  const [loading, setLoading] = useState(true);
  const [lastFetchConfig, setLastFetchConfig] =
    useState<ListViewFetchDataConfig | null>(null);
  // Track the current type and connection filter values so cascade-clear logic
  // can inspect them when a different filter changes.
  const currentTypeFilter = useRef<unknown>(undefined);
  const currentConnectionFilter = useRef<unknown>(undefined);

  // Ref wired to ListView's filter controls for programmatic per-filter clearing.
  const filtersRef = useRef<{
    clearFilters: () => void;
    clearFilterById: (id: string) => void;
  }>(null);

  /**
   * Cascade-clear incompatible filters when one filter changes.
   *
   * Rules:
   * - Selecting a DB connection → clear "Semantic View" type
   * - Selecting a SL connection → clear "Physical" / "Virtual" type
   * - Selecting Physical/Virtual type → clear any SL connection
   * - Selecting Semantic View type → clear any DB connection
   * - Selecting Source=Database → clear SL connection + Semantic View type
   * - Selecting Source=Semantic Layer → clear DB connection + Physical/Virtual type
   */
  const cascadeClear = useCallback(
    (changed: 'source' | 'type' | 'connection', newValue: unknown) => {
      if (!isFeatureEnabled(SEMANTIC_LAYERS_FLAG)) return;

      const isSlConnection = (v: unknown) =>
        typeof v === 'string' && v.startsWith('sl:');
      const isDbConnection = (v: unknown) =>
        v !== undefined && v !== null && v !== '' && !isSlConnection(v);
      const isSemanticViewType = (v: unknown) => v === 'semantic_view';
      const isPhysicalVirtualType = (v: unknown) => v === true || v === false;

      if (changed === 'connection') {
        if (
          isSlConnection(newValue) &&
          isPhysicalVirtualType(currentTypeFilter.current)
        ) {
          filtersRef.current?.clearFilterById('sql');
        }
        if (
          isDbConnection(newValue) &&
          isSemanticViewType(currentTypeFilter.current)
        ) {
          filtersRef.current?.clearFilterById('sql');
        }
      }

      if (changed === 'type') {
        if (
          isSemanticViewType(newValue) &&
          isDbConnection(currentConnectionFilter.current)
        ) {
          filtersRef.current?.clearFilterById('database');
        }
        if (
          isPhysicalVirtualType(newValue) &&
          isSlConnection(currentConnectionFilter.current)
        ) {
          filtersRef.current?.clearFilterById('database');
        }
      }

      if (changed === 'source') {
        const src = newValue as string;
        if (src === 'database') {
          if (isSemanticViewType(currentTypeFilter.current)) {
            filtersRef.current?.clearFilterById('sql');
          }
          if (isSlConnection(currentConnectionFilter.current)) {
            filtersRef.current?.clearFilterById('database');
          }
        }
        if (src === 'semantic_layer') {
          if (isPhysicalVirtualType(currentTypeFilter.current)) {
            filtersRef.current?.clearFilterById('sql');
          }
          if (isDbConnection(currentConnectionFilter.current)) {
            filtersRef.current?.clearFilterById('database');
          }
        }
      }
    },
    [],
  );

  const canReadLayer = findPermission('can_read', 'SemanticLayer', user?.roles);

  const currentSourceFilter = useMemo(() => {
    // Without semantic layers there is no Source control, so a saved Source in
    // the URL must not narrow the Database options to "semantic layers only".
    if (!isFeatureEnabled(SEMANTIC_LAYERS_FLAG)) return '';
    const sourceTypeFilter = lastFetchConfig?.filters.find(
      filter => filter.id === 'source_type',
    );
    if (
      sourceTypeFilter?.value &&
      typeof sourceTypeFilter.value === 'object' &&
      'value' in sourceTypeFilter.value
    ) {
      return sourceTypeFilter.value.value as string;
    }
    return (sourceTypeFilter?.value as string | undefined) ?? '';
  }, [lastFetchConfig]);

  /**
   * Fetches "Data connection" filter options — a combined list of databases
   * and semantic layers.
   *
   * Semantic layer values are prefixed with "sl:" so that fetchData can tell
   * them apart from integer database IDs and route to the correct API filter.
   */
  const fetchConnectionOptions = useCallback(
    async (filterValue = '', page: number, pageSize: number) => {
      const showDatabases = currentSourceFilter !== 'semantic_layer';
      const showSemanticLayers =
        isFeatureEnabled(SEMANTIC_LAYERS_FLAG) &&
        canReadLayer &&
        currentSourceFilter !== 'database';

      const [dbResult, slResult] = await Promise.all([
        showDatabases
          ? createFetchRelated(
              'dataset',
              'database',
              createErrorHandler(errMsg =>
                t(
                  'An error occurred while fetching %s: %s',
                  datasetsLabelLower(),
                  errMsg,
                ),
              ),
            )(filterValue, page, pageSize)
          : Promise.resolve({ data: [], totalCount: 0 }),
        showSemanticLayers
          ? SupersetClient.get({
              endpoint: `/api/v1/semantic_layer/?q=${rison.encode_uri({
                ...(filterValue
                  ? {
                      filters: [{ col: 'name', opr: 'ct', value: filterValue }],
                    }
                  : {}),
                page: 0,
                page_size: 100,
              })}`,
            })
              .then(({ json = {} }) => ({
                data: (json?.result ?? []).map(
                  (layer: { uuid: string; name: string }) => ({
                    label: layer.name,
                    // "sl:" prefix distinguishes semantic layers from DB integer IDs
                    value: `sl:${layer.uuid}`,
                  }),
                ),
                totalCount: json?.count ?? 0,
              }))
              .catch(() => ({ data: [], totalCount: 0 }))
          : Promise.resolve({ data: [], totalCount: 0 }),
      ]);

      return {
        // Semantic layers first, then databases
        data: [...slResult.data, ...dbResult.data],
        totalCount: slResult.totalCount + dbResult.totalCount,
      };
    },
    [currentSourceFilter, canReadLayer],
  );

  const fetchData = useCallback(
    (config: ListViewFetchDataConfig) => {
      setLastFetchConfig(config);
      setLoading(true);
      const { pageIndex, pageSize, sortBy, filters: filterValues } = config;
      // The Source control and the semantic-layer connections only exist with
      // SEMANTIC_LAYERS on, but a saved URL can still carry them. The dataset API
      // rejects both, and with the control hidden the user could not clear them.
      const semanticLayersEnabled = isFeatureEnabled(SEMANTIC_LAYERS_FLAG);

      // Separate source_type and database/connection filters for special handling
      const sourceTypeFilter = filterValues.find(f => f.id === 'source_type');
      const databaseFilter = filterValues.find(f => f.id === 'database');

      // Keep the cascade refs in step with the applied filters. Filters restored
      // from the URL (Back, a shared link) never fire onFilterUpdate, so without
      // this cascadeClear would compare against nothing.
      const selectValue = (id: string) => {
        const value = filterValues.find(f => f.id === id)?.value;
        return value && typeof value === 'object' && 'value' in value
          ? value.value
          : value;
      };
      currentTypeFilter.current = selectValue('sql');
      currentConnectionFilter.current = selectValue('database');

      // A saved Type = Semantic View has no option without semantic layers, and
      // the dataset API would read the string as "physical". Drop it like the
      // connection below, and clear it from the filter state.
      const savedSemanticType =
        !semanticLayersEnabled &&
        filterValues.some(
          f =>
            f.id === 'sql' &&
            (f.value && typeof f.value === 'object' && 'value' in f.value
              ? f.value.value
              : f.value) === 'semantic_view',
        );
      if (savedSemanticType) {
        filtersRef.current?.clearFilterById('sql');
      }

      // Track source filter for conditional Type filter visibility
      const otherFilters = filterValues
        .filter(f => f.id !== 'source_type' && f.id !== 'database')
        .filter(f => !(savedSemanticType && f.id === 'sql'))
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

      // Add source_type filter for the combined endpoint
      const sourceTypeValue =
        sourceTypeFilter?.value && typeof sourceTypeFilter.value === 'object'
          ? (sourceTypeFilter.value as { value: string }).value
          : (sourceTypeFilter?.value as string | undefined);
      if (sourceTypeValue && semanticLayersEnabled) {
        otherFilters.push({
          col: 'source_type',
          opr: 'eq',
          value: sourceTypeValue,
        });
      }

      // Translate the "Data connection" filter: values prefixed with "sl:" are
      // semantic layer UUIDs; plain values are database IDs.
      if (databaseFilter?.value !== undefined && databaseFilter.value !== '') {
        const raw =
          databaseFilter.value &&
          typeof databaseFilter.value === 'object' &&
          'value' in databaseFilter.value
            ? (databaseFilter.value as { value: unknown }).value
            : databaseFilter.value;
        if (typeof raw === 'string' && raw.startsWith('sl:')) {
          if (semanticLayersEnabled) {
            otherFilters.push({
              col: 'semantic_layer_uuid',
              opr: 'eq',
              value: raw.slice(3),
            });
          } else {
            // Drop the stale connection from the filter state too, so it does
            // not linger in the filter bar or come back on the next refetch.
            filtersRef.current?.clearFilterById('database');
          }
        } else if (raw !== null && raw !== undefined && raw !== '') {
          otherFilters.push({
            col: 'database',
            opr: databaseFilter.operator,
            value: raw as string | number,
          });
        }
      }

      const queryParams = rison.encode_uri({
        order_column: sortBy[0].id,
        order_direction: sortBy[0].desc ? 'desc' : 'asc',
        page: pageIndex,
        page_size: pageSize,
        ...(otherFilters.length ? { filters: otherFilters } : {}),
      });

      return SupersetClient.get({
        // The combined endpoint only exists to list semantic views next to
        // datasets. Without semantic layers every row is a dataset, so use the
        // canonical dataset API, as the Databases list does: it supports every
        // filter on this page and is gated by the Dataset permission alone.
        endpoint: `${
          isFeatureEnabled(SEMANTIC_LAYERS_FLAG)
            ? '/api/v1/datasource/'
            : '/api/v1/dataset/'
        }?q=${queryParams}`,
      })
        .then(({ json = {} }) => {
          setDatasets(json.result);
          setDatasetCount(json.count);
        })
        .catch(() => {
          addDangerToast(
            t('An error occurred while fetching %s', datasetsLabelLower()),
          );
        })
        .finally(() => {
          setLoading(false);
        });
    },
    [addDangerToast],
  );

  const refreshData = useCallback(() => {
    if (lastFetchConfig) {
      return fetchData(lastFetchConfig);
    }
    return undefined;
  }, [lastFetchConfig, fetchData]);

  const [datasetCurrentlyDeleting, setDatasetCurrentlyDeleting] = useState<
    | (Dataset & {
        charts: RelatedObjects;
        dashboards: RelatedObjects;
      })
    | null
  >(null);

  const [datasetCurrentlyEditing, setDatasetCurrentlyEditing] =
    useState<Dataset | null>(null);
  const [datasetCurrentlyEditingEtag, setDatasetCurrentlyEditingEtag] =
    useState<string | undefined>();

  const [datasetCurrentlyDuplicating, setDatasetCurrentlyDuplicating] =
    useState<VirtualDataset | null>(null);

  const [svCurrentlyEditing, setSvCurrentlyEditing] = useState<Dataset | null>(
    null,
  );

  const [svDeleteError, setSVDeleteError] =
    useState<SemanticDeleteError | null>(null);
  const [svDeleting, setSVDeleting] = useState(false);
  const svDeleteRequest = useRef(0);
  const [svCurrentlyDeleting, setSvCurrentlyDeleting] =
    useState<Dataset | null>(null);
  // With soft delete on, deleting a semantic view archives it. What uses the
  // view is shown before the archive; active alerts and reports block it.
  const [svImpact, setSvImpact] = useState<SemanticViewImpactLookup>({
    status: 'idle',
  });
  const svImpactRequest = useRef(0);
  // Blocked by a schedule the lookup found, or by a refusal from the server.
  const svArchiveBlocked =
    (svImpact.status === 'done' &&
      svImpact.impact.blocking_reports.total > 0) ||
    svDeleteError !== null;

  const [semanticSetup, setSemanticSetup] = useState<
    'closed' | 'view' | 'layer'
  >('closed');
  const [layerCreatedSignal, setLayerCreatedSignal] = useState(0);
  // A layer the connect flow's finish step hands to the semantic view dialog.
  const [connectedLayerUuid, setConnectedLayerUuid] = useState<string>();
  const newDatasourceButtonRef = useRef<HTMLButtonElement>(null);
  const canCreateLayer = canConnectSemanticLayers(user?.roles);
  const [importingDataset, showImportModal] = useState<boolean>(false);
  const [passwordFields, setPasswordFields] = useState<string[]>([]);
  const [preparingExport, setPreparingExport] = useState<boolean>(false);
  const [sshTunnelPasswordFields, setSSHTunnelPasswordFields] = useState<
    string[]
  >([]);
  const [sshTunnelPrivateKeyFields, setSSHTunnelPrivateKeyFields] = useState<
    string[]
  >([]);
  const [
    sshTunnelPrivateKeyPasswordFields,
    setSSHTunnelPrivateKeyPasswordFields,
  ] = useState<string[]>([]);
  const [encryptedExtraFields, setEncryptedExtraFields] = useState<
    FileEncryptedExtraFields[]
  >([]);

  const PREVENT_UNSAFE_DEFAULT_URLS_ON_DATASET = useSelector<
    BootstrapData,
    boolean
  >(
    state =>
      state.common?.conf?.PREVENT_UNSAFE_DEFAULT_URLS_ON_DATASET || false,
  );

  const openDatasetImportModal = () => {
    showImportModal(true);
  };

  const closeDatasetImportModal = () => {
    showImportModal(false);
  };

  const handleDatasetImport = () => {
    showImportModal(false);
    refreshData();
    addSuccessToast(t('%s imported', datasetLabel()));
  };

  const canEdit = hasPerm('can_write');
  const canDelete = hasPerm('can_write');
  const canModifySemanticView = datasets.some(
    dataset => isSemanticView(dataset) && dataset.can_modify === true,
  );
  // When soft-delete is on, deleting archives the dataset (recoverable), so the
  // confirmation drops the type-DELETE friction and explains the archive (the
  // linked charts/dashboards warning is preserved).
  const softDelete = isFeatureEnabled(FeatureFlag.SoftDelete);
  const deletePermissionError = useCallback(
    (dataset: Dataset): string | undefined => {
      if (isSemanticView(dataset)) {
        return dataset.can_modify === true
          ? undefined
          : t('You do not have permission to modify this semantic view.');
      }
      if (canDelete && isUserEditorOrAdmin(user, dataset.editors))
        return undefined;
      return softDelete
        ? t(
            'You must be a dataset editor in order to archive. Please reach out to a dataset editor to request modifications or edit access.',
          )
        : t(
            'You must be a dataset editor in order to delete. Please reach out to a dataset editor to request modifications or edit access.',
          );
    },
    [user, softDelete, canDelete],
  );
  const canCreate = hasPerm('can_write');
  const canDuplicate = hasPerm('can_duplicate');
  const canExport = hasPerm('can_export');

  useEffect(() => {
    if (
      canCreate &&
      isFeatureEnabled(SEMANTIC_LAYERS_FLAG) &&
      new URLSearchParams(history.location.search).get('create') ===
        'semantic_view'
    ) {
      const params = new URLSearchParams(history.location.search);
      params.delete('create');
      setConnectedLayerUuid(params.get('semantic_layer') ?? undefined);
      params.delete('semantic_layer');
      history.replace({ ...history.location, search: params.toString() });
      setSemanticSetup('view');
    }
  }, [canCreate, history]);

  const initialSort = SORT_BY;

  const openDatasetEditModal = useCallback(
    ({ id }: Dataset) => {
      SupersetClient.get({
        endpoint: `/api/v1/dataset/${id}`,
      })
        .then(({ json = {}, response }) => {
          setDatasetCurrentlyEditingEtag(
            response.headers.get('ETag') ?? undefined,
          );
          json.result.columns = withCertificationFields(json.result.columns);
          setDatasetCurrentlyEditing(json.result);
        })
        .catch(() => {
          addDangerToast(
            t(
              'An error occurred while fetching %s related data',
              datasetLabelLower(),
            ),
          );
        });
    },
    [addDangerToast],
  );

  const openDatasetDeleteModal = useCallback(
    (dataset: Dataset) =>
      SupersetClient.get({
        endpoint: `/api/v1/dataset/${dataset.id}/related_objects`,
      })
        .then(({ json = {} }) => {
          setDatasetCurrentlyDeleting({
            ...dataset,
            charts: json.charts,
            dashboards: json.dashboards,
          });
        })
        .catch(
          createErrorHandler(errMsg =>
            t(
              'An error occurred while fetching dataset related data: %s',
              errMsg,
            ),
          ),
        ),
    [],
  );

  const openDatasetDuplicateModal = useCallback((dataset: VirtualDataset) => {
    setDatasetCurrentlyDuplicating(dataset);
  }, []);

  const fetchBulkRelatedObjects = useCallback((selected: Dataset[]) => {
    // Semantic views share the id space with datasets and have their own
    // per-view related_objects lookup, so only regular datasets are checked
    // here; the modal explains the semantic-view rule instead.
    const ids = selected.filter(d => !isSemanticView(d)).map(({ id }) => id);
    bulkRelatedLookupId.current += 1;
    const lookupId = bulkRelatedLookupId.current;
    if (ids.length === 0) {
      setBulkRelatedLookup({ status: 'idle' });
      return;
    }
    setBulkRelatedLookup({ status: 'loading' });
    SupersetClient.get({
      endpoint: `/api/v1/dataset/related_objects/?q=${rison.encode(ids)}`,
    })
      .then(({ json }) => {
        if (lookupId === bulkRelatedLookupId.current) {
          setBulkRelatedLookup({
            status: 'done',
            related: { charts: json.charts, dashboards: json.dashboards },
          });
        }
      })
      .catch(() => {
        if (lookupId === bulkRelatedLookupId.current) {
          setBulkRelatedLookup({ status: 'failed' });
        }
      });
  }, []);

  const handleBulkDatasetExport = useCallback(
    async (datasetsToExport: Dataset[]) => {
      // The combined Datasources list mixes regular datasets (SqlaTable) with
      // semantic views, which live in their own table with an independent id
      // sequence. The dataset export endpoint looks rows up by bare numeric
      // id against ``tables`` only — passing a semantic-view id silently
      // returns whatever SqlaTable happens to share that id. Until a proper
      // semantic-view export path exists, partition the selection and only
      // ship dataset ids over to ``/api/v1/dataset/export/``.
      const datasetRows = datasetsToExport.filter(d => !isSemanticView(d));
      const semanticViewCount = datasetsToExport.length - datasetRows.length;

      if (datasetRows.length === 0) {
        addDangerToast(
          t(
            'Exporting semantic views is not supported yet. ' +
              'Deselect the semantic-view rows and try again.',
          ),
        );
        return;
      }

      if (semanticViewCount > 0) {
        addDangerToast(
          t(
            'Exporting semantic views is not supported yet — ' +
              '%s semantic-view row(s) were skipped.',
            semanticViewCount,
          ),
        );
      }

      const ids = datasetRows.map(({ id }) => id);
      setPreparingExport(true);
      try {
        await handleResourceExport('dataset', ids, () => {
          setPreparingExport(false);
        });
      } catch {
        setPreparingExport(false);
        addDangerToast(
          t(
            'There was an issue exporting the selected %s',
            datasetsLabelLower(),
          ),
        );
      }
    },
    [addDangerToast, setPreparingExport],
  );

  const handleSemanticViewDelete = useCallback(
    (sv: Dataset) => {
      svDeleteRequest.current += 1;
      svImpactRequest.current += 1;
      const request = svImpactRequest.current;
      setSVDeleteError(null);
      setSVDeleting(false);
      setSvCurrentlyDeleting(sv);
      if (!softDelete) {
        setSvImpact({ status: 'idle' });
        return;
      }
      setSvImpact({ status: 'loading' });
      SupersetClient.get({
        endpoint: `/api/v1/semantic_view/${sv.id}/related_objects`,
      }).then(
        ({ json }) => {
          if (request === svImpactRequest.current) {
            setSvImpact({ status: 'done', impact: json as SemanticViewImpact });
          }
        },
        () => {
          // The archive stays allowed; the server refuses it if a schedule
          // depends on the view.
          if (request === svImpactRequest.current) {
            setSvImpact({ status: 'failed' });
          }
        },
      );
    },
    [softDelete],
  );

  const handleSemanticViewDeleteConfirm = async () => {
    if (!svCurrentlyDeleting) return;
    const { id, table_name: tableName } = svCurrentlyDeleting;
    svDeleteRequest.current += 1;
    const request = svDeleteRequest.current;
    setSVDeleting(true);
    try {
      await SupersetClient.delete({ endpoint: `/api/v1/semantic_view/${id}` });
      refreshData();
      rememberArchivedType('semantic_view');
      const toast: ToastContent = deletedToastContent(
        tableName,
        'semantic_view',
      );
      addSuccessToast(toast.text, toast.options);
      if (request === svDeleteRequest.current) setSvCurrentlyDeleting(null);
    } catch (error) {
      const parsed = await getClientErrorObject(error);
      if (request !== svDeleteRequest.current) return;
      if (parsed.status === 409) {
        setSVDeleteError(parsed);
      } else {
        addDangerToast(deleteFailedToast(tableName, parsed.error));
      }
    } finally {
      if (request === svDeleteRequest.current) setSVDeleting(false);
    }
  };

  const renderNameCell = useCallback(
    (props: CellProps<Dataset>) => (
      <DatasetNameCell
        {...props}
        preventUnsafeDefaultUrls={PREVENT_UNSAFE_DEFAULT_URLS_ON_DATASET}
      />
    ),
    [PREVENT_UNSAFE_DEFAULT_URLS_ON_DATASET],
  );

  const renderActionsCell = useCallback(
    (props: CellProps<Dataset>) => (
      <DatasetActionsCell
        {...props}
        user={user}
        canEdit={canEdit}
        canDelete={canDelete}
        canExport={canExport}
        canDuplicate={canDuplicate}
        deletePermissionError={deletePermissionError}
        onSemanticViewDelete={handleSemanticViewDelete}
        onSemanticViewEdit={setSvCurrentlyEditing}
        onEdit={openDatasetEditModal}
        onDelete={openDatasetDeleteModal}
        onExport={handleBulkDatasetExport}
        onDuplicate={openDatasetDuplicateModal}
      />
    ),
    [
      user,
      canEdit,
      canDelete,
      canExport,
      canDuplicate,
      deletePermissionError,
      handleSemanticViewDelete,
      openDatasetEditModal,
      openDatasetDeleteModal,
      handleBulkDatasetExport,
      openDatasetDuplicateModal,
    ],
  );

  const columns = useMemo<ListViewColumn<Dataset>[]>(
    () => [
      {
        accessor: 'id',
        id: 'id',
        hidden: true,
        disableSortBy: true,
      },
      {
        Cell: renderNameCell,
        Header: t('Name'),
        accessor: 'table_name',
        layout: 'title',
        id: 'table_name',
      },
      {
        Cell: DatasetTypeCell,
        Header: t('Type'),
        accessor: 'kind',
        disableSortBy: true,
        layout: 'status',
        id: 'kind',
      },
      {
        Cell: ({
          row: {
            original: { database },
          },
        }: CellProps<Dataset>) => database?.database_name || '-',
        Header: databaseLabel(),
        accessor: 'database.database_name',
        layout: 'identifier',
        id: 'database.database_name',
      },
      {
        Cell: ({
          row: {
            original: { schema },
          },
        }: CellProps<Dataset>) => schema || '-',
        Header: t('Schema'),
        accessor: 'schema',
        layout: 'identifier',
        id: 'schema',
      },
      {
        accessor: 'database',
        disableSortBy: true,
        hidden: true,
        id: 'database',
      },
      {
        Cell: DatasetEditorsCell,
        Header: t('Editors'),
        id: 'editors',
        disableSortBy: true,
        layout: 'people',
      },
      {
        Cell: DatasetLastModifiedCell,
        Header: t('Last modified'),
        accessor: 'changed_on_delta_humanized',
        layout: 'dateRelative',
        id: 'changed_on_delta_humanized',
      },
      {
        accessor: 'sql',
        hidden: true,
        disableSortBy: true,
        id: 'sql',
      },
      {
        accessor: 'source_type',
        hidden: true,
        disableSortBy: true,
        id: 'source_type',
      },
      {
        Cell: renderActionsCell,
        Header: t('Actions'),
        id: 'actions',
        layout: 'actions',
        hidden:
          !canEdit && !canDelete && !canDuplicate && !canModifySemanticView,
        disableSortBy: true,
      },
      {
        accessor: QueryObjectColumns.ChangedBy,
        hidden: true,
        id: QueryObjectColumns.ChangedBy,
      },
    ],
    [
      canEdit,
      canDelete,
      canDuplicate,
      canModifySemanticView,
      renderNameCell,
      renderActionsCell,
    ],
  );

  const filterTypes: ListViewFilters = useMemo(
    () => [
      ...(isFeatureEnabled(SEMANTIC_LAYERS_FLAG)
        ? [
            {
              Header: t('Source'),
              key: 'source_type',
              id: 'source_type',
              input: 'select' as const,
              operator: FilterOperator.Equals,
              unfilteredLabel: t('All'),
              selects: [
                { label: t('Database'), value: 'database' },
                { label: t('Semantic Layer'), value: 'semantic_layer' },
              ],
              onFilterUpdate: (option?: FilterSelectOption) => {
                cascadeClear('source', option?.value);
              },
            },
          ]
        : []),
      {
        Header: t('Name'),
        key: 'search',
        id: 'table_name',
        input: 'search',
        operator: FilterOperator.Contains,
      },
      ...(isFeatureEnabled(SEMANTIC_LAYERS_FLAG)
        ? [
            {
              Header: t('Type'),
              key: 'sql',
              id: 'sql',
              input: 'select' as const,
              operator: FilterOperator.DatasetIsNullOrEmpty,
              unfilteredLabel: 'All',
              selects: [
                ...(currentSourceFilter !== 'semantic_layer'
                  ? [
                      { label: t('Physical'), value: true },
                      { label: t('Virtual'), value: false },
                    ]
                  : []),
                ...(currentSourceFilter !== 'database'
                  ? [{ label: t('Semantic View'), value: 'semantic_view' }]
                  : []),
              ],
              onFilterUpdate: (option?: FilterSelectOption) => {
                currentTypeFilter.current = option?.value;
                cascadeClear('type', option?.value);
              },
            },
          ]
        : [
            {
              Header: t('Type'),
              key: 'sql',
              id: 'sql',
              input: 'select' as const,
              operator: FilterOperator.DatasetIsNullOrEmpty,
              unfilteredLabel: 'All',
              selects: [
                { label: t('Physical'), value: true },
                { label: t('Virtual'), value: false },
              ],
            },
          ]),
      {
        Header: databaseLabel(),
        key: 'database',
        id: 'database',
        input: 'select' as const,
        operator: FilterOperator.RelationOneMany,
        unfilteredLabel: 'All',
        fetchSelects: fetchConnectionOptions,
        paginate: true,
        popupStyle: { minWidth: WIDER_DROPDOWN_WIDTH },
        onFilterUpdate: (option?: FilterSelectOption) => {
          currentConnectionFilter.current = option?.value;
          cascadeClear('connection', option?.value);
        },
      },
      {
        Header: t('Schema'),
        key: 'schema',
        id: 'schema',
        input: 'select',
        operator: FilterOperator.Equals,
        unfilteredLabel: 'All',
        fetchSelects: createFetchDistinct(
          'dataset',
          'schema',
          createErrorHandler(errMsg =>
            t('An error occurred while fetching schema values: %s', errMsg),
          ),
        ),
        paginate: true,
        popupStyle: { minWidth: WIDER_DROPDOWN_WIDTH },
      },
      {
        Header: t('Editor'),
        key: 'editor',
        id: 'editors',
        input: 'select',
        operator: FilterOperator.RelationManyMany,
        unfilteredLabel: 'All',
        fetchSelects: createFetchEditors(
          'dataset',
          createErrorHandler(errMsg =>
            t(
              'An error occurred while fetching dataset editor values: %s',
              errMsg,
            ),
          ),
          user,
        ),
        optionFilterProps: SUBJECT_OPTION_FILTER_PROPS,
        paginate: true,
        popupStyle: { minWidth: WIDER_DROPDOWN_WIDTH },
      },
      {
        Header: t('Certified'),
        key: 'certified',
        id: 'id',
        urlDisplay: 'certified',
        input: 'select',
        operator: FilterOperator.DatasetIsCertified,
        unfilteredLabel: t('Any'),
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
          'dataset',
          'changed_by',
          createErrorHandler(errMsg =>
            t(
              'An error occurred while fetching %s values: %s',
              datasetLabelLower(),
              errMsg,
            ),
          ),
          user,
        ),
        paginate: true,
        popupStyle: { minWidth: WIDER_DROPDOWN_WIDTH },
      },
    ],
    [user, currentSourceFilter],
  );

  const menuData: SubMenuProps = {
    activeChild: 'Datasets',
    name: datasetsLabel(),
  };

  const buttonArr: Array<ButtonProps> = [];

  if (canCreate) {
    buttonArr.push({
      name: (
        <Tooltip
          id="import-tooltip"
          title={t('Import %s', datasetsLabelLower())}
          placement="bottomRight"
        >
          <Icons.Import
            iconColor={theme.colorPrimary}
            data-test="import-button"
            iconSize="l"
            aria-label={t('Import %s', datasetsLabelLower())}
          />
        </Tooltip>
      ),
      buttonStyle: 'link',
      onClick: openDatasetImportModal,
    });
  }

  if (canDelete || canModifySemanticView || canExport) {
    buttonArr.push({
      name: t('Bulk select'),
      onClick: toggleBulkSelect,
      buttonStyle: 'secondary',
    });
  }

  if (canCreate) {
    if (isFeatureEnabled(SEMANTIC_LAYERS_FLAG)) {
      buttonArr.push({
        name: t('New'),
        buttonStyle: 'primary',
        component: (
          <Dropdown
            menu={{
              items: [
                {
                  key: 'dataset',
                  label: t('Dataset'),
                  onClick: () => history.push('/dataset/add/'),
                },
                {
                  key: 'semantic-view',
                  label: t('Semantic View'),
                  onClick: () => setSemanticSetup('view'),
                },
              ],
            }}
            trigger={['click']}
          >
            <Button
              ref={newDatasourceButtonRef}
              data-test="btn-create-new"
              buttonStyle="primary"
              icon={<Icons.PlusOutlined iconSize="m" />}
            >
              {t('New')}
              <Icons.DownOutlined
                iconSize="s"
                css={css`
                  margin-left: ${theme.sizeUnit * 1.5}px;
                  margin-right: -${theme.sizeUnit * 2}px;
                `}
              />
            </Button>
          </Dropdown>
        ),
      });
    } else {
      buttonArr.push({
        icon: <Icons.PlusOutlined iconSize="m" />,
        name: datasetLabel(),
        onClick: () => {
          history.push('/dataset/add/');
        },
        buttonStyle: 'primary',
      });
    }
  }

  menuData.buttons = buttonArr;

  const closeDatasetDeleteModal = () => {
    setDatasetCurrentlyDeleting(null);
  };

  const closeDatasetEditModal = () => {
    setDatasetCurrentlyEditing(null);
  };

  const closeDatasetDuplicateModal = () => {
    setDatasetCurrentlyDuplicating(null);
  };

  const handleDatasetDelete = ({ id, table_name: tableName }: Dataset) => {
    SupersetClient.delete({
      endpoint: `/api/v1/dataset/${id}`,
    }).then(
      response => {
        refreshData();
        setDatasetCurrentlyDeleting(null);
        // Nothing was archived, so nothing should be remembered as archived:
        // that is what sends the reader to an empty Recently Archived.
        if (announceIfDeferred(response, addSuccessToast)) return;
        rememberArchivedType('dataset');
        const toast = deletedToastContent(tableName, 'dataset');
        addSuccessToast(toast.text, toast.options);
      },
      createErrorHandler(errMsg =>
        addDangerToast(deleteFailedToast(tableName, errMsg)),
      ),
    );
  };

  const showSemanticDeleteRefusal = async (
    error: Parameters<typeof getClientErrorObject>[0],
    semanticViews: Dataset[],
  ) => {
    const parsed = await getClientErrorObject(error);
    if (parsed.status !== 409) {
      const names = semanticViews.map(view => view.table_name).join(', ');
      addDangerToast(deleteFailedToast(names, parsed.error));
      return;
    }
    const { blocked_view_ids: blockedIds, blocked_views: details } =
      parsed as SemanticDeleteError & {
        blocked_view_ids?: number[];
        blocked_views?: SemanticViewBlockerDetails[];
      };
    const named = Array.isArray(blockedIds)
      ? semanticViews.filter(view => blockedIds.includes(view.id))
      : [];
    // Without attribution, no selected view is safe to retry separately.
    const blocked = named.length ? named : semanticViews;
    setBulkDeleteRefusal({
      blocked,
      unblocked: semanticViews.filter(view => !blocked.includes(view)),
      error: parsed,
      details: Array.isArray(details) ? details : [],
    });
  };

  const handleBulkDatasetDelete = (datasetsToDelete: Dataset[]) => {
    bulkRelatedLookupId.current += 1;
    setBulkRelatedLookup({ status: 'idle' });
    // Misrouting here sends a semantic-view id to the dataset delete
    // endpoint, which looks rows up by bare numeric id against `tables`
    // only (see the export handler's comment) — hence the shared predicate.
    const datasets = datasetsToDelete.filter(d => !isSemanticView(d));
    const semanticViews = datasetsToDelete.filter(isSemanticView);

    const promises: Promise<unknown>[] = [];

    if (datasets.length) {
      promises.push(
        SupersetClient.delete({
          endpoint: `/api/v1/dataset/?q=${rison.encode(
            datasets.map(({ id }) => id),
          )}`,
        }),
      );
    }

    if (semanticViews.length) {
      promises.push(
        SupersetClient.delete({
          endpoint: `/api/v1/semantic_view/?q=${rison.encode(
            semanticViews.map(({ id }) => id),
          )}`,
        }),
      );
    }

    Promise.allSettled(promises).then(async results => {
      const failures = results.filter(r => r.status === 'rejected');
      // Always refresh so the list reflects whatever actually got deleted.
      refreshData();
      if (failures.length === 0) {
        const message = softDelete
          ? t('Archived %s item(s)', datasetsToDelete.length)
          : t('Deleted %s item(s)', datasetsToDelete.length);
        const archivedType: 'dataset' | 'semantic_view' = datasets.length
          ? 'dataset'
          : 'semantic_view';
        if (softDelete) rememberArchivedType(archivedType);
        const toast: ToastContent = softDelete
          ? archiveToastContent(message, archivedType)
          : { text: message };
        addSuccessToast(toast.text, toast.options);
      } else {
        const semanticResult = semanticViews.length
          ? results[results.length - 1]
          : undefined;
        if (semanticResult?.status === 'rejected') {
          await showSemanticDeleteRefusal(semanticResult.reason, semanticViews);
        }
        if (datasets.length && results[0].status === 'fulfilled') {
          // The datasets went through even though the semantic views did not.
          const message = softDelete
            ? t('Archived %s item(s)', datasets.length)
            : t('Deleted %s item(s)', datasets.length);
          rememberArchivedType('dataset');
          const toast: ToastContent = softDelete
            ? archiveToastContent(message, 'dataset')
            : { text: message };
          addSuccessToast(toast.text, toast.options);
        }
        if (datasets.length && results[0].status === 'rejected') {
          addDangerToast(
            softDelete
              ? t(
                  'There was an issue archiving the selected %s',
                  datasetsLabelLower(),
                )
              : t(
                  'There was an issue deleting the selected %s',
                  datasetsLabelLower(),
                ),
          );
        }
      }
    });
  };

  const handleUnblockedRetry = () => {
    if (!bulkDeleteRefusal) return;
    const { unblocked } = bulkDeleteRefusal;
    setBulkDeleteRefusal(null);
    SupersetClient.delete({
      endpoint: `/api/v1/semantic_view/?q=${rison.encode(
        unblocked.map(({ id }) => id),
      )}`,
    }).then(
      () => {
        refreshData();
        addSuccessToast(
          softDelete
            ? tn(
                'Archived %s semantic view',
                'Archived %s semantic views',
                unblocked.length,
                unblocked.length,
              )
            : tn(
                'Deleted %s semantic view',
                'Deleted %s semantic views',
                unblocked.length,
                unblocked.length,
              ),
        );
      },
      error => {
        refreshData();
        return showSemanticDeleteRefusal(error, unblocked);
      },
    );
  };

  const bulkRefusalDetails = bulkDeleteRefusal?.blocked.map(view => {
    const detail = bulkDeleteRefusal.details.find(item => item.id === view.id);
    return (
      <section key={view.id} aria-label={view.table_name}>
        <h4>{view.table_name}</h4>
        <SemanticDeleteBlockers
          error={
            detail
              ? { ...detail, error: bulkDeleteRefusal.error.error }
              : bulkDeleteRefusal.blocked.length === 1
                ? bulkDeleteRefusal.error
                : { error: bulkDeleteRefusal.error.error }
          }
        />
      </section>
    );
  });

  const handleDatasetDuplicate = (newDatasetName: string) => {
    if (datasetCurrentlyDuplicating === null) {
      addDangerToast(
        t('There was an issue duplicating the %s.', datasetLabelLower()),
      );
    }

    SupersetClient.post({
      endpoint: `/api/v1/dataset/duplicate`,
      jsonPayload: {
        base_model_id: datasetCurrentlyDuplicating?.id,
        table_name: newDatasetName,
      },
    }).then(
      () => {
        setDatasetCurrentlyDuplicating(null);
        refreshData();
      },
      createErrorHandler(errMsg =>
        addDangerToast(
          t(
            'There was an issue duplicating the selected %s: %s',
            datasetsLabelLower(),
            errMsg,
          ),
        ),
      ),
    );
  };

  return (
    <>
      <SubMenu {...menuData} />
      {datasetCurrentlyDeleting && (
        <DeleteModal
          recoverable={softDelete}
          description={
            <>
              {softDelete && (
                <p>{archiveConfirmContent('dataset', datasetLabelLower())}</p>
              )}
              {softDelete &&
                datasetCurrentlyDeleting.charts.count === 0 &&
                datasetCurrentlyDeleting.dashboards.count === 0 && (
                  <p>
                    {t(
                      'No charts or dashboards depend on the selected %s.',
                      datasetLabelLower(),
                    )}
                  </p>
                )}
              {softDelete ? (
                (datasetCurrentlyDeleting.charts.count > 0 ||
                  datasetCurrentlyDeleting.dashboards.count > 0) && (
                  <p>
                    {datasetArchiveImpact(
                      datasetLabelLower(),
                      datasetCurrentlyDeleting.charts.count,
                      datasetCurrentlyDeleting.dashboards.count,
                    )}
                  </p>
                )
              ) : (
                <p>
                  {t('The %s', datasetLabelLower())}
                  <b> {datasetCurrentlyDeleting.table_name} </b>
                  {t(
                    'is linked to %s charts and %s dashboards. Are you sure you want to continue? Deleting the dataset will break those objects.',
                    datasetCurrentlyDeleting.charts.count,
                    datasetCurrentlyDeleting.dashboards.count,
                  )}
                </p>
              )}
              <AffectedObjectsList
                charts={datasetCurrentlyDeleting.charts}
                dashboards={datasetCurrentlyDeleting.dashboards}
              />
              {DatasetDeleteRelatedExtension && (
                <DatasetDeleteRelatedExtension
                  dataset={datasetCurrentlyDeleting}
                />
              )}
              <ViewListExtension
                viewId={ViewLocations.listView.dataset.deleteConfirmation}
                viewProps={{ assetId: datasetCurrentlyDeleting.id }}
              />
            </>
          }
          onConfirm={() => {
            if (datasetCurrentlyDeleting) {
              handleDatasetDelete(datasetCurrentlyDeleting);
            }
          }}
          onHide={closeDatasetDeleteModal}
          open
          title={
            softDelete
              ? archiveTitle(datasetCurrentlyDeleting.table_name)
              : t('Delete %s?', datasetLabel())
          }
        />
      )}
      {svCurrentlyDeleting && (
        <DeleteModal
          preserveConfirmationOnConfirm
          loading={svDeleting}
          recoverable={softDelete}
          disablePrimaryButton={svArchiveBlocked}
          description={
            softDelete ? (
              <>
                <p>
                  {archiveConfirmContent('semantic_view', t('semantic view'))}
                </p>
                <SemanticViewArchiveImpact lookup={svImpact} />
                {svDeleteError && (
                  <SemanticDeleteBlockers error={svDeleteError} />
                )}
              </>
            ) : (
              <>
                <p>
                  {t('Are you sure you want to delete')}{' '}
                  <b>{svCurrentlyDeleting.table_name}</b>?{' '}
                  {t('This cannot be undone.')}
                </p>
                {svDeleteError && (
                  <SemanticDeleteBlockers error={svDeleteError} />
                )}
              </>
            )
          }
          onConfirm={handleSemanticViewDeleteConfirm}
          onHide={() => {
            svDeleteRequest.current += 1;
            setSvCurrentlyDeleting(null);
          }}
          open
          title={
            <ModalTitleWithIcon
              icon={<Icons.DeleteOutlined />}
              title={
                softDelete
                  ? archiveTitle(svCurrentlyDeleting.table_name)
                  : t('Delete Semantic View?')
              }
            />
          }
        />
      )}
      {bulkDeleteRefusal && bulkDeleteRefusal.unblocked.length > 0 && (
        <DeleteModal
          open
          recoverable={softDelete}
          title={
            softDelete
              ? t('Archive the other semantic views?')
              : t('Delete the other semantic views?')
          }
          description={
            <>
              <p>
                {softDelete
                  ? t(
                      'No semantic views were archived because alerts or reports depend on %s.',
                      bulkDeleteRefusal.blocked
                        .map(view => view.table_name)
                        .join(', '),
                    )
                  : t(
                      'No semantic views were deleted because other assets depend on %s.',
                      bulkDeleteRefusal.blocked
                        .map(view => view.table_name)
                        .join(', '),
                    )}{' '}
                {softDelete
                  ? tn(
                      'Archive the other semantic view, %s? You can restore it from Recently Archived.',
                      'Archive the other semantic views, %s? You can restore them from Recently Archived.',
                      bulkDeleteRefusal.unblocked.length,
                      bulkDeleteRefusal.unblocked
                        .map(view => view.table_name)
                        .join(', '),
                    )
                  : tn(
                      'Delete the other semantic view, %s? This cannot be undone.',
                      'Delete the other semantic views, %s? This cannot be undone.',
                      bulkDeleteRefusal.unblocked.length,
                      bulkDeleteRefusal.unblocked
                        .map(view => view.table_name)
                        .join(', '),
                    )}
              </p>
              {bulkRefusalDetails}
            </>
          }
          onConfirm={handleUnblockedRetry}
          onHide={() => setBulkDeleteRefusal(null)}
        />
      )}
      {bulkDeleteRefusal && bulkDeleteRefusal.unblocked.length === 0 && (
        <Modal
          show
          title={
            softDelete
              ? t('Cannot archive semantic views')
              : t('Cannot delete semantic views')
          }
          onHide={() => setBulkDeleteRefusal(null)}
          footer={
            <Button onClick={() => setBulkDeleteRefusal(null)}>
              {t('Close')}
            </Button>
          }
        >
          {bulkRefusalDetails}
        </Modal>
      )}
      {datasetCurrentlyEditing && (
        <DatasourceModal
          datasource={datasetCurrentlyEditing}
          etag={datasetCurrentlyEditingEtag}
          onDatasourceSave={refreshData}
          onHide={closeDatasetEditModal}
          show
        />
      )}
      <DuplicateDatasetModal
        dataset={datasetCurrentlyDuplicating as DatasetType | null}
        onHide={closeDatasetDuplicateModal}
        onDuplicate={handleDatasetDuplicate}
      />
      <SemanticViewEditModal
        show={!!svCurrentlyEditing}
        onHide={() => setSvCurrentlyEditing(null)}
        onSave={refreshData}
        addDangerToast={addDangerToast}
        addSuccessToast={addSuccessToast}
        semanticView={svCurrentlyEditing}
      />
      {semanticSetup === 'view' && (
        <AddSemanticViewModal
          show
          layerCreatedSignal={layerCreatedSignal}
          initialLayerUuid={connectedLayerUuid}
          onHide={() => {
            setConnectedLayerUuid(undefined);
            setSemanticSetup('closed');
            newDatasourceButtonRef.current?.focus();
          }}
          onCreateLayer={
            canCreateLayer ? () => setSemanticSetup('layer') : undefined
          }
          onSuccess={refreshData}
          addDangerToast={addDangerToast}
          addSuccessToast={addSuccessToast}
        />
      )}
      {semanticSetup === 'layer' && (
        <DatabaseModal
          kind="semantic_layer"
          show
          onHide={() => setSemanticSetup('view')}
          onSemanticLayerChange={() =>
            setLayerCreatedSignal(signal => signal + 1)
          }
          onSemanticLayerConnected={(layerUuid: string) => {
            setConnectedLayerUuid(layerUuid);
            setSemanticSetup('view');
          }}
        />
      )}
      <ConfirmStatusChange
        // Datasets and semantic views both archive while soft delete is on.
        recoverable={softDelete}
        title={
          softDelete
            ? t('Archive selected %s?', datasetsLabelLower())
            : t('Please confirm')
        }
        description={
          <>
            {softDelete
              ? archiveConfirmContent('dataset', datasetsLabelLower(), true)
              : t(
                  'Are you sure you want to delete the selected %s?',
                  datasetsLabelLower(),
                )}
            {bulkRelatedLookup.status === 'loading' && (
              <p>{t('Checking for affected charts and dashboards…')}</p>
            )}
            {bulkRelatedLookup.status === 'failed' && (
              <p>
                {softDelete
                  ? t(
                      'Could not check which charts and dashboards depend on the selected %s. Archiving them may make charts unavailable.',
                      datasetsLabelLower(),
                    )
                  : t(
                      'Could not check which charts and dashboards depend on the selected %s. Deleting them may break charts and dashboards.',
                      datasetsLabelLower(),
                    )}
              </p>
            )}
            {bulkRelatedLookup.status === 'done' &&
              (bulkRelatedLookup.related.charts.count > 0 ||
              bulkRelatedLookup.related.dashboards.count > 0 ? (
                <>
                  <p>
                    {softDelete
                      ? datasetArchiveImpact(
                          datasetsLabelLower(),
                          bulkRelatedLookup.related.charts.count,
                          bulkRelatedLookup.related.dashboards.count,
                          true,
                        )
                      : t(
                          'The selected %s are linked to %s and %s. Deleting them will break those objects.',
                          datasetsLabelLower(),
                          tn(
                            '%s chart',
                            '%s charts',
                            bulkRelatedLookup.related.charts.count,
                            bulkRelatedLookup.related.charts.count,
                          ),
                          tn(
                            '%s dashboard',
                            '%s dashboards',
                            bulkRelatedLookup.related.dashboards.count,
                            bulkRelatedLookup.related.dashboards.count,
                          ),
                        )}
                  </p>
                  <AffectedObjectsList
                    charts={bulkRelatedLookup.related.charts}
                    dashboards={bulkRelatedLookup.related.dashboards}
                  />
                </>
              ) : (
                pendingBulkSemanticCount === 0 && (
                  <p>
                    {t(
                      'No charts or dashboards depend on the selected %s.',
                      datasetsLabelLower(),
                    )}
                  </p>
                )
              ))}
            {pendingBulkSemanticCount > 0 && (
              <p>
                {softDelete
                  ? t(
                      'Archiving is blocked while an alert or report uses a selected semantic view. Charts and dashboards on archived semantic views show an error until the views are restored.',
                    )
                  : t(
                      'Deletion is blocked while any assets depend on the selected semantic views, including archived assets. Remove or repoint them first. Use Recently Archived to restore and repoint archived assets, or delete them permanently, or ask an admin for help.',
                    )}
              </p>
            )}
          </>
        }
        onConfirm={handleBulkDatasetDelete}
        disablePrimaryButton={bulkRelatedLookup.status === 'loading'}
      >
        {confirmDelete => {
          const bulkActions: ListViewProps['bulkActions'] = [];
          if (canDelete || canModifySemanticView) {
            bulkActions.push({
              key: 'delete',
              name: deleteActionLabel(),
              onSelect: (selected: Dataset[]) => {
                const reasons = [
                  ...new Set(
                    selected
                      .filter(dataset => isSemanticView(dataset) || !canDelete)
                      .map(deletePermissionError)
                      .filter(Boolean),
                  ),
                ];
                if (reasons.length) {
                  addDangerToast(
                    [
                      ...reasons,
                      t('Deselect the items you cannot modify and try again.'),
                    ].join(' '),
                  );
                  return;
                }
                setPendingBulkSemanticCount(
                  selected.filter(isSemanticView).length,
                );
                fetchBulkRelatedObjects(selected);
                confirmDelete(selected);
              },
              type: 'danger',
            });
          }
          if (canExport) {
            bulkActions.push({
              key: 'export',
              name: t('Export'),
              type: 'primary',
              onSelect: handleBulkDatasetExport,
            });
          }
          return (
            <ListView<Dataset>
              stateStorageKey={getListViewStateKey('dataset', user?.userId)}
              className="dataset-list-view"
              columns={columns}
              data={datasets}
              count={datasetCount}
              pageSize={PAGE_SIZE}
              fetchData={fetchData}
              filters={filterTypes}
              filtersRef={filtersRef}
              loading={loading}
              initialSort={initialSort}
              bulkActions={bulkActions}
              bulkSelectEnabled={bulkSelectEnabled}
              disableBulkSelect={toggleBulkSelect}
              addDangerToast={addDangerToast}
              addSuccessToast={addSuccessToast}
              refreshData={refreshData}
              renderBulkSelectCopy={selected => {
                const { virtualCount, physicalCount, semanticViewCount } =
                  selected.reduce(
                    (acc, e) => {
                      if (e.original.kind === 'physical')
                        acc.physicalCount += 1;
                      else if (e.original.kind === 'virtual') {
                        acc.virtualCount += 1;
                      } else if (isSemanticView(e.original)) {
                        acc.semanticViewCount += 1;
                      }
                      return acc;
                    },
                    { virtualCount: 0, physicalCount: 0, semanticViewCount: 0 },
                  );

                if (!selected.length) {
                  return t('0 Selected');
                }
                if (virtualCount && !physicalCount && !semanticViewCount) {
                  return t(
                    '%s Selected (Virtual)',
                    selected.length,
                    virtualCount,
                  );
                }
                if (physicalCount && !virtualCount && !semanticViewCount) {
                  return t(
                    '%s Selected (Physical)',
                    selected.length,
                    physicalCount,
                  );
                }

                const labels = [];
                if (physicalCount) labels.push(t('%s Physical', physicalCount));
                if (virtualCount) labels.push(t('%s Virtual', virtualCount));
                if (semanticViewCount) {
                  labels.push(t('%s Semantic View', semanticViewCount));
                }

                return t(
                  '%s Selected (%s)',
                  selected.length,
                  labels.join(', '),
                );
              }}
            />
          );
        }}
      </ConfirmStatusChange>

      <ImportModelsModal
        resourceName="dataset"
        resourceLabel={datasetLabelLower()}
        passwordsNeededMessage={PASSWORDS_NEEDED_MESSAGE}
        confirmOverwriteMessage={CONFIRM_OVERWRITE_MESSAGE}
        addDangerToast={addDangerToast}
        addSuccessToast={addSuccessToast}
        onModelImport={handleDatasetImport}
        show={importingDataset}
        onHide={closeDatasetImportModal}
        passwordFields={passwordFields}
        setPasswordFields={setPasswordFields}
        sshTunnelPasswordFields={sshTunnelPasswordFields}
        setSSHTunnelPasswordFields={setSSHTunnelPasswordFields}
        sshTunnelPrivateKeyFields={sshTunnelPrivateKeyFields}
        setSSHTunnelPrivateKeyFields={setSSHTunnelPrivateKeyFields}
        sshTunnelPrivateKeyPasswordFields={sshTunnelPrivateKeyPasswordFields}
        setSSHTunnelPrivateKeyPasswordFields={
          setSSHTunnelPrivateKeyPasswordFields
        }
        encryptedExtraFields={encryptedExtraFields}
        setEncryptedExtraFields={setEncryptedExtraFields}
      />
      {preparingExport && <Loading />}
    </>
  );
};

export default withToasts(DatasetList);
