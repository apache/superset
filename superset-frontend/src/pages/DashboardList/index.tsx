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
import { t } from '@apache-superset/core/translation';
import {
  isFeatureEnabled,
  FeatureFlag,
  SupersetClient,
} from '@superset-ui/core';
import { styled, css, useTheme } from '@apache-superset/core/theme';
import { useSelector } from 'react-redux';
import { useState, useMemo, useCallback } from 'react';
import { Link } from 'react-router-dom';
import rison from 'rison';
import ViewListExtension from 'src/components/ViewListExtension';
import { ViewLocations } from 'src/core/viewLocations';
import {
  createFetchRelated,
  createFetchEditors,
  createFetchViewers,
  createErrorHandler,
  handleDashboardDelete,
} from 'src/views/CRUD/utils';
import Subject from 'src/types/Subject';
import { SUBJECT_OPTION_FILTER_PROPS } from 'src/features/subjects/SubjectSelectLabel';
import { SubjectPile } from 'src/features/subjects/SubjectPile';
import { ViewersCell } from 'src/features/subjects/ViewersCell';
import { useListViewResource, useFavoriteStatus } from 'src/views/CRUD/hooks';
import { useIsMobile } from 'src/hooks/useIsMobile';
import {
  ActionButton,
  Button,
  CertifiedBadge,
  ConfirmStatusChange,
  DeleteModal,
  FaveStar,
  InfoTooltip,
  Loading,
  PublishedLabel,
  Tooltip,
} from '@superset-ui/core/components';
import {
  TagType,
  TagsList,
  ModifiedInfo,
  ImportModal as ImportModelsModal,
  ListView,
  getListViewStateKey,
  type ListViewColumn,
  ListViewFilterOperator as FilterOperator,
  type ListViewProps,
  type ListViewFilter,
  type ListViewFilters,
  ListViewTitleCell,
} from 'src/components';
import handleResourceExport from 'src/utils/export';
import {
  archiveConfirmContent,
  archiveToastContent,
  rememberArchivedType,
  ToastContent,
  archiveTitle,
  deleteActionLabel,
} from 'src/utils/softDeleteCopy';
import SubMenu, { SubMenuProps } from 'src/features/home/SubMenu';
import { dangerouslyGetItemDoNotUse } from 'src/utils/localStorageHelpers';
import withToasts from 'src/components/MessageToasts/withToasts';
import { Icons } from '@superset-ui/core/components/Icons';
import PropertiesModal from 'src/dashboard/components/PropertiesModal';

import Dashboard from 'src/dashboard/containers/Dashboard';
import {
  Dashboard as CRUDDashboard,
  QueryObjectColumns,
  FileEncryptedExtraFields,
} from 'src/views/CRUD/types';
import { TagTypeEnum } from 'src/components/Tag/TagType';
import { loadTags } from 'src/components/Tag/utils';
import DashboardCard from 'src/features/dashboards/DashboardCard';
import { DashboardStatus } from 'src/features/dashboards/types';
import { UserWithPermissionsAndRoles } from 'src/types/bootstrapTypes';
import { findPermission } from 'src/utils/findPermission';
import { navigateTo } from 'src/utils/navigationUtils';
import { WIDER_DROPDOWN_WIDTH } from 'src/components/ListView/utils';
import { isUserEditorOrAdmin } from 'src/dashboard/util/permissionUtils';
import type { CellProps } from 'react-table';

const PAGE_SIZE = 25;
const PASSWORDS_NEEDED_MESSAGE = t(
  'The passwords for the databases below are needed in order to ' +
    'import them together with the dashboards. Please note that the ' +
    '"Certificate" section of the database configuration is not ' +
    'present in export files, and should be added manually after the ' +
    'import if it is needed.',
);
const CONFIRM_OVERWRITE_MESSAGE = t(
  'You are importing one or more dashboards that already exist. ' +
    'Overwriting might cause you to lose some of your work. Are you ' +
    'sure you want to overwrite?',
);

interface DashboardListProps {
  addDangerToast: (msg: string) => void;
  addSuccessToast: (msg: string, options?: ToastContent['options']) => void;
  user?: UserWithPermissionsAndRoles;
}

export interface Dashboard {
  changed_by_name: string;
  changed_on_delta_humanized: string;
  changed_by: string;
  changed_on?: string;
  dashboard_title: string;
  // Title resolved for the viewer's locale (read-only). The server always
  // sends it when the column is selected, mirroring dashboard_title when
  // translation is off or no translation exists -- so it is a display value,
  // not a signal that a translation was found.
  localized_title?: string | null;
  id: number;
  published: boolean;
  url: string;
  changed_on_utc?: string;
  description?: string;
  thumbnail_url?: string | null;
  editors?: Subject[];
  // Bare subject ids from a deployment's EXTRA_EDITORS_RESOLVER.
  extra_editors?: number[];
  viewers?: Subject[];
  tags: TagType[];
  created_by: object;
}

const Actions = styled.div`
  color: ${({ theme }) => theme.colorIcon};
`;

const DASHBOARD_COLUMNS_TO_FETCH = [
  'id',
  'dashboard_title',
  'localized_title',
  'published',
  'url',
  'slug',
  'description',
  'changed_by',
  'changed_by.id',
  'changed_by.first_name',
  'changed_by.last_name',
  'changed_on_delta_humanized',
  'editors.id',
  'editors.label',
  'editors.img',
  'editors.type',
  'tags.id',
  'tags.name',
  'tags.type',
  'status',
  'certified_by',
  'certification_details',
  'changed_on',
  'changed_on_utc',
  ...(isFeatureEnabled(FeatureFlag.EnableViewers)
    ? ['viewers.id', 'viewers.label', 'viewers.img', 'viewers.type']
    : []),
];

// Defined at module scope so the cells keep a stable component type across
// renders; nested definitions would remount the cells on every render
// (see #45312).
function DashboardFavoriteCell({
  row: {
    original: { id },
  },
  user,
  saveFavoriteStatus,
  favoriteStatus,
}: any) {
  return (
    user?.userId && (
      <FaveStar
        itemId={id}
        saveFaveStar={saveFavoriteStatus}
        isStarred={favoriteStatus[id]}
      />
    )
  );
}

function DashboardNameCell({
  row: {
    original: {
      id,
      url,
      dashboard_title: canonicalTitle,
      localized_title: localizedTitle,
      certified_by: certifiedBy,
      certification_details: certificationDetails,
      description,
    },
  },
}: any) {
  // Master's i18n hook supplies `localized_title`; the link and its
  // tooltip both read the localized one when there is one.
  const dashboardTitle = localizedTitle ?? canonicalTitle;
  return (
    <ListViewTitleCell
      trailing={
        <>
          {description && <InfoTooltip tooltip={description} />}
          <ViewListExtension
            viewId={ViewLocations.listView.dashboard.nameCell}
            viewProps={{ assetId: id }}
          />
        </>
      }
    >
      <Link to={url} title={dashboardTitle}>
        {certifiedBy && (
          <>
            <CertifiedBadge
              certifiedBy={certifiedBy}
              details={certificationDetails}
            />{' '}
          </>
        )}
        {dashboardTitle}
      </Link>
    </ListViewTitleCell>
  );
}

function DashboardStatusCell({
  row: {
    original: { status, id },
  },
}: any) {
  return (
    <>
      <PublishedLabel isPublished={status === DashboardStatus.PUBLISHED} />
      <ViewListExtension
        viewId={ViewLocations.listView.dashboard.statusCell}
        viewProps={{ assetId: id }}
      />
    </>
  );
}

function DashboardTagsCell({
  row: {
    original: { tags = [] },
  },
}: {
  row: {
    original: {
      tags: TagType[];
    };
  };
}) {
  // Only show custom type tags
  return (
    <TagsList
      tags={tags.filter(
        (tag: TagType) =>
          tag.type === 'TagTypes.custom' || tag.type === TagTypeEnum.Custom,
      )}
      maxTags={3}
    />
  );
}

function DashboardEditorsCell({
  row: {
    original: { editors = [] },
  },
}: any) {
  return <SubjectPile subjects={editors} />;
}

function DashboardViewersCell({
  row: {
    original: { viewers = [], published },
  },
}: any) {
  return <ViewersCell viewers={viewers} published={published} />;
}

function DashboardModifiedCell({
  row: {
    original: { changed_on_delta_humanized: changedOn, changed_by: changedBy },
  },
}: any) {
  return <ModifiedInfo date={changedOn} user={changedBy} />;
}

function DashboardActionsCell({
  original,
  user,
  canEdit,
  canExport,
  canDelete,
  softDelete,
  refreshData,
  addSuccessToast,
  addDangerToast,
  openDashboardEditModal,
  handleBulkDashboardExport,
}: {
  original: Dashboard;
  user: DashboardListProps['user'];
  canEdit: boolean;
  canExport: boolean;
  canDelete: boolean;
  softDelete: boolean;
  refreshData: () => void;
  addSuccessToast: DashboardListProps['addSuccessToast'];
  addDangerToast: DashboardListProps['addDangerToast'];
  openDashboardEditModal: (dashboard: Dashboard) => void;
  handleBulkDashboardExport: (dashboardsToExport: Dashboard[]) => void;
}) {
  const allowEdit = isUserEditorOrAdmin(
    user,
    original.editors,
    original.extra_editors,
  );
  const handleDelete = () =>
    handleDashboardDelete(
      original,
      refreshData,
      addSuccessToast,
      addDangerToast,
    );
  const handleEdit = () => openDashboardEditModal(original);
  const handleExport = () => handleBulkDashboardExport([original]);

  return (
    <Actions className="actions">
      {canEdit && (
        <ActionButton
          label={t('Edit')}
          tooltip={
            allowEdit
              ? t('Edit')
              : t(
                  'You must be a dashboard editor in order to edit. Please reach out to a dashboard editor to request modifications or edit access.',
                )
          }
          placement="bottom"
          icon={<Icons.EditOutlined data-test="edit-alt" iconSize="l" />}
          dataTest="dashboard-row-edit"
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
          dataTest="dashboard-row-export"
          onClick={handleExport}
        />
      )}
      {canDelete && (
        <ConfirmStatusChange
          recoverable={softDelete}
          title={
            softDelete
              ? archiveTitle(original.dashboard_title)
              : t('Please confirm')
          }
          description={
            <>
              {softDelete ? (
                archiveConfirmContent('dashboard', t('dashboard'))
              ) : (
                <>
                  {t('Are you sure you want to delete')}{' '}
                  <b>{original.dashboard_title}</b>?
                </>
              )}
              <ViewListExtension
                viewId={ViewLocations.listView.dashboard.deleteConfirmation}
                viewProps={{ assetId: original.id }}
              />
            </>
          }
          onConfirm={handleDelete}
        >
          {confirmDelete => (
            <ActionButton
              label={deleteActionLabel()}
              tooltip={
                allowEdit
                  ? deleteActionLabel()
                  : softDelete
                    ? t(
                        'You must be a dashboard editor in order to archive. Please reach out to a dashboard editor to request modifications or edit access.',
                      )
                    : t(
                        'You must be a dashboard editor in order to delete. Please reach out to a dashboard editor to request modifications or edit access.',
                      )
              }
              placement="bottom"
              icon={
                <Icons.DeleteOutlined
                  iconSize="l"
                  data-test="dashboard-list-trash-icon"
                />
              }
              dataTest="dashboard-row-delete"
              disabled={!allowEdit}
              onClick={confirmDelete}
            />
          )}
        </ConfirmStatusChange>
      )}
      <ViewListExtension
        viewId={ViewLocations.listView.dashboard.actions}
        viewProps={{ assetId: original.id }}
      />
    </Actions>
  );
}

function DashboardList(props: DashboardListProps) {
  const { addDangerToast, addSuccessToast, user } = props;
  const isMobile = useIsMobile();
  const theme = useTheme();
  const [mobileFiltersOpen, setMobileFiltersOpen] = useState(false);
  // Tracks the pending "+ Dashboard" navigation: /dashboard/new/ is a hard
  // navigation (window.location.assign) whose GET creates the dashboard
  // server-side before redirecting to the editor, so the click can look dead
  // for the whole round-trip on large instances. Flipping the button into its
  // loading state gives immediate feedback until the page unloads.
  const [creatingDashboard, setCreatingDashboard] = useState(false);
  const { roles } = useSelector<any, UserWithPermissionsAndRoles>(
    state => state.user,
  );
  const canReadTag = findPermission('can_read', 'Tag', roles);

  const {
    state: {
      loading,
      resourceCount: dashboardCount,
      resourceCollection: dashboards,
      bulkSelectEnabled,
    },
    setResourceCollection: setDashboards,
    hasPerm,
    fetchData,
    toggleBulkSelect,
    refreshData,
  } = useListViewResource<Dashboard>(
    'dashboard',
    t('dashboard'),
    addDangerToast,
    undefined,
    undefined,
    undefined,
    undefined,
    DASHBOARD_COLUMNS_TO_FETCH,
  );
  const dashboardIds = useMemo(() => dashboards.map(d => d.id), [dashboards]);
  const [saveFavoriteStatus, favoriteStatus] = useFavoriteStatus(
    'dashboard',
    dashboardIds,
    addDangerToast,
  );

  const [dashboardToEdit, setDashboardToEdit] = useState<Dashboard | null>(
    null,
  );
  const [dashboardToDelete, setDashboardToDelete] =
    useState<CRUDDashboard | null>(null);

  const [importingDashboard, showImportModal] = useState<boolean>(false);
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

  const openDashboardImportModal = () => {
    showImportModal(true);
  };

  const closeDashboardImportModal = () => {
    showImportModal(false);
  };

  const handleDashboardImport = () => {
    showImportModal(false);
    refreshData();
    addSuccessToast(t('Dashboard imported'));
  };

  // TODO: Fix usage of localStorage keying on the user id
  const userKey =
    user?.userId === undefined
      ? null
      : dangerouslyGetItemDoNotUse(user.userId.toString(), null);

  const canCreate = hasPerm('can_write');
  const canEdit = hasPerm('can_write');
  const canDelete = hasPerm('can_write');
  // When soft-delete is on, deleting archives the dashboard (recoverable), so
  // the confirmation drops the type-DELETE friction and explains the archive.
  const softDelete = isFeatureEnabled(FeatureFlag.SoftDelete);
  const canExport = hasPerm('can_export');

  const initialSort = [{ id: 'changed_on_delta_humanized', desc: true }];

  const openDashboardEditModal = useCallback((dashboard: Dashboard) => {
    setDashboardToEdit(dashboard);
  }, []);

  function handleDashboardEdit(edits: Dashboard) {
    return SupersetClient.get({
      endpoint: `/api/v1/dashboard/${edits.id}`,
    }).then(
      ({ json = {} }) => {
        setDashboards(
          dashboards.map(dashboard => {
            if (dashboard.id === json?.result?.id) {
              const {
                changed_by_name: changedByName,
                changed_by: changedBy,
                dashboard_title: dashboardTitle = '',
                localized_title: localizedTitle,
                slug = '',
                description = '',
                json_metadata: jsonMetadata = '',
                changed_on_delta_humanized: changedOnDeltaHumanized,
                url = '',
                certified_by: certifiedBy = '',
                certification_details: certificationDetails = '',
                editors,
                viewers,
                tags,
              } = json.result;
              return {
                ...dashboard,
                changed_by_name: changedByName,
                changed_by: changedBy,
                dashboard_title: dashboardTitle,
                // Refreshed alongside the canonical title: a translation of the
                // previous title would otherwise keep displaying over the new one.
                localized_title: localizedTitle,
                slug,
                description,
                json_metadata: jsonMetadata,
                changed_on_delta_humanized: changedOnDeltaHumanized,
                url,
                certified_by: certifiedBy,
                certification_details: certificationDetails,
                editors,
                viewers,
                tags,
              };
            }
            return dashboard;
          }),
        );
      },
      createErrorHandler(errMsg =>
        addDangerToast(
          t('An error occurred while fetching dashboards: %s', errMsg),
        ),
      ),
    );
  }

  const handleBulkDashboardExport = useCallback(
    async (dashboardsToExport: Dashboard[]) => {
      const ids = dashboardsToExport.map(({ id }) => id);
      setPreparingExport(true);
      try {
        await handleResourceExport('dashboard', ids, () => {
          setPreparingExport(false);
        });
      } catch (error) {
        setPreparingExport(false);
        addDangerToast(
          t('There was an issue exporting the selected dashboards'),
        );
      }
    },
    [addDangerToast],
  );

  function handleBulkDashboardDelete(dashboardsToDelete: Dashboard[]) {
    return SupersetClient.delete({
      endpoint: `/api/v1/dashboard/?q=${rison.encode(
        dashboardsToDelete.map(({ id }) => id),
      )}`,
    }).then(
      ({ json = {} }) => {
        refreshData();
        rememberArchivedType('dashboard');
        const toast: ToastContent = softDelete
          ? archiveToastContent(
              t('Archived %s item(s)', dashboardsToDelete.length),
              'dashboard',
            )
          : { text: json.message };
        addSuccessToast(toast.text, toast.options);
      },
      createErrorHandler(errMsg =>
        addDangerToast(
          softDelete
            ? t(
                'There was an issue archiving the selected dashboards: %s',
                errMsg,
              )
            : t(
                'There was an issue deleting the selected dashboards: %s',
                errMsg,
              ),
        ),
      ),
    );
  }

  const renderFavoriteCell = useCallback(
    (cellProps: any) => (
      <DashboardFavoriteCell
        {...cellProps}
        user={user}
        saveFavoriteStatus={saveFavoriteStatus}
        favoriteStatus={favoriteStatus}
      />
    ),
    [user, saveFavoriteStatus, favoriteStatus],
  );

  const renderActionsCell = useCallback(
    ({ row: { original } }: CellProps<Dashboard>) => (
      <DashboardActionsCell
        original={original}
        user={user}
        canEdit={canEdit}
        canExport={canExport}
        canDelete={canDelete}
        softDelete={softDelete}
        refreshData={refreshData}
        addSuccessToast={addSuccessToast}
        addDangerToast={addDangerToast}
        openDashboardEditModal={openDashboardEditModal}
        handleBulkDashboardExport={handleBulkDashboardExport}
      />
    ),
    [
      user,
      canEdit,
      canExport,
      canDelete,
      softDelete,
      refreshData,
      addSuccessToast,
      addDangerToast,
      openDashboardEditModal,
      handleBulkDashboardExport,
    ],
  );

  const columns = useMemo<ListViewColumn<Dashboard>[]>(
    () => [
      {
        Cell: renderFavoriteCell,
        Header: '',
        id: 'id',
        disableSortBy: true,
        layout: 'icon',
        hidden: !user?.userId,
      },
      {
        Cell: DashboardNameCell,
        Header: t('Name'),
        accessor: 'dashboard_title',
        layout: 'title',
        id: 'dashboard_title',
      },
      {
        Cell: DashboardStatusCell,
        Header: t('Status'),
        accessor: 'published',
        layout: 'status',
        id: 'published',
        className: 'no-ellipsis',
      },
      {
        Cell: DashboardTagsCell,
        Header: t('Tags'),
        accessor: 'tags',
        disableSortBy: true,
        hidden: !isFeatureEnabled(FeatureFlag.TaggingSystem),
        layout: 'tags',
        id: 'tags',
      },
      {
        Cell: DashboardEditorsCell,
        Header: t('Editors'),
        accessor: 'editors',
        disableSortBy: true,
        layout: 'people',
        id: 'editors',
      },
      ...(isFeatureEnabled(FeatureFlag.EnableViewers)
        ? [
            {
              Cell: DashboardViewersCell,
              Header: t('Viewers'),
              accessor: 'viewers',
              disableSortBy: true,
              layout: 'people' as const,
              id: 'viewers',
            },
          ]
        : []),
      {
        Cell: DashboardModifiedCell,
        Header: t('Last modified'),
        accessor: 'changed_on_delta_humanized',
        layout: 'dateRelative',
        id: 'changed_on_delta_humanized',
      },
      {
        Cell: renderActionsCell,
        Header: t('Actions'),
        id: 'actions',
        layout: 'actions',
        hidden: !canEdit && !canDelete && !canExport,
        disableSortBy: true,
      },
      {
        accessor: QueryObjectColumns.ChangedBy,
        hidden: true,
        id: QueryObjectColumns.ChangedBy,
      },
    ],
    [
      user,
      canEdit,
      canDelete,
      canExport,
      renderFavoriteCell,
      renderActionsCell,
    ],
  );

  const favoritesFilter: ListViewFilter = useMemo(
    () => ({
      Header: t('Favorite'),
      key: 'favorite',
      id: 'id',
      urlDisplay: 'favorite',
      input: 'select',
      operator: FilterOperator.DashboardIsFav,
      unfilteredLabel: t('Any'),
      selects: [
        { label: t('Yes'), value: true },
        { label: t('No'), value: false },
      ],
    }),
    [],
  );

  const filters: ListViewFilters = useMemo(() => {
    const filtersList = [
      {
        Header: t('Name'),
        key: 'search',
        id: 'dashboard_title',
        input: 'search',
        operator: FilterOperator.TitleOrSlug,
      },
      {
        Header: t('Status'),
        key: 'published',
        id: 'published',
        input: 'select',
        operator: FilterOperator.Equals,
        unfilteredLabel: t('Any'),
        selects: [
          { label: t('Published'), value: true },
          { label: t('Draft'), value: false },
        ],
      },
      ...(isFeatureEnabled(FeatureFlag.TaggingSystem) && canReadTag
        ? [
            {
              Header: t('Tag'),
              key: 'tags',
              id: 'tags',
              input: 'select',
              operator: FilterOperator.DashboardTagById,
              selectMode: 'multiple',
              unfilteredLabel: t('All'),
              fetchSelects: loadTags,
            },
          ]
        : []),
      {
        Header: t('Editor'),
        key: 'editor',
        id: 'editors',
        input: 'select',
        operator: FilterOperator.RelationManyMany,
        unfilteredLabel: t('All'),
        fetchSelects: createFetchEditors(
          'dashboard',
          createErrorHandler(errMsg =>
            addDangerToast(
              t(
                'An error occurred while fetching dashboard editor values: %s',
                errMsg,
              ),
            ),
          ),
          user,
        ),
        optionFilterProps: SUBJECT_OPTION_FILTER_PROPS,
        paginate: true,
        popupStyle: { minWidth: WIDER_DROPDOWN_WIDTH },
      },
      ...(isFeatureEnabled(FeatureFlag.EnableViewers)
        ? [
            {
              Header: t('Viewer'),
              key: 'viewer',
              id: 'viewers',
              input: 'select',
              operator: FilterOperator.RelationManyMany,
              unfilteredLabel: t('All'),
              fetchSelects: createFetchViewers(
                'dashboard',
                createErrorHandler(errMsg =>
                  addDangerToast(
                    t(
                      'An error occurred while fetching dashboard viewer values: %s',
                      errMsg,
                    ),
                  ),
                ),
                user,
              ),
              optionFilterProps: SUBJECT_OPTION_FILTER_PROPS,
              paginate: true,
              popupStyle: { minWidth: WIDER_DROPDOWN_WIDTH },
            },
          ]
        : []),
      ...(user?.userId ? [favoritesFilter] : []),
      {
        Header: t('Certified'),
        key: 'certified',
        id: 'id',
        urlDisplay: 'certified',
        input: 'select',
        operator: FilterOperator.DashboardIsCertified,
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
          'dashboard',
          'changed_by',
          createErrorHandler(errMsg =>
            t(
              'An error occurred while fetching dataset datasource values: %s',
              errMsg,
            ),
          ),
          user,
        ),
        paginate: true,
        popupStyle: { minWidth: WIDER_DROPDOWN_WIDTH },
      },
    ] as ListViewFilters;
    return filtersList;
  }, [addDangerToast, canReadTag, favoritesFilter, user]);

  const sortTypes = [
    {
      desc: false,
      id: 'dashboard_title',
      label: t('Alphabetical'),
      value: 'alphabetical',
    },
    {
      desc: true,
      id: 'changed_on_delta_humanized',
      label: t('Recently modified'),
      value: 'recently_modified',
    },
    {
      desc: false,
      id: 'changed_on_delta_humanized',
      label: t('Least recently modified'),
      value: 'least_recently_modified',
    },
  ];

  const renderCard = useCallback(
    (dashboard: Dashboard) => (
      <DashboardCard
        dashboard={dashboard}
        hasPerm={hasPerm}
        bulkSelectEnabled={bulkSelectEnabled}
        showThumbnails={
          userKey
            ? userKey.thumbnails
            : isFeatureEnabled(FeatureFlag.Thumbnails)
        }
        user={user}
        loading={loading}
        openDashboardEditModal={openDashboardEditModal}
        saveFavoriteStatus={saveFavoriteStatus}
        favoriteStatus={favoriteStatus[dashboard.id]}
        handleBulkDashboardExport={handleBulkDashboardExport}
        onDelete={dashboard => setDashboardToDelete(dashboard)}
      />
    ),
    [
      bulkSelectEnabled,
      favoriteStatus,
      hasPerm,
      loading,
      user,
      saveFavoriteStatus,
      userKey,
      handleBulkDashboardExport,
      openDashboardEditModal,
    ],
  );

  const subMenuButtons: SubMenuProps['buttons'] = [];

  if (canCreate) {
    subMenuButtons.push({
      name: (
        <Tooltip
          id="import-tooltip"
          title={t('Import dashboards')}
          placement="bottomRight"
        >
          <Icons.Import
            iconSize="l"
            data-test="import-button"
            aria-label={t('Import dashboards')}
          />
        </Tooltip>
      ),
      buttonStyle: 'link',
      onClick: openDashboardImportModal,
    });
  }

  if (canDelete || canExport) {
    subMenuButtons.push({
      name: t('Bulk select'),
      buttonStyle: 'secondary',
      'data-test': 'bulk-select',
      onClick: toggleBulkSelect,
    });
  }

  if (canCreate) {
    subMenuButtons.push({
      icon: <Icons.PlusOutlined iconSize="m" />,
      name: t('Dashboard'),
      buttonStyle: 'primary',
      loading: creatingDashboard,
      onClick: () => {
        setCreatingDashboard(true);
        navigateTo('/dashboard/new/', { assign: true });
      },
    });
  }
  return (
    <>
      <SubMenu
        name={t('Dashboards')}
        buttons={subMenuButtons}
        leftIcon={
          isMobile ? (
            <Button
              buttonStyle="link"
              onClick={() => setMobileFiltersOpen(true)}
              aria-label={t('Search')}
              css={css`
                padding: 0;
                margin-right: ${theme.sizeUnit * 2}px;
              `}
            >
              <Icons.SearchOutlined iconSize="l" />
            </Button>
          ) : undefined
        }
      />
      <ConfirmStatusChange
        recoverable={softDelete}
        title={
          softDelete ? t('Archive selected dashboards?') : t('Please confirm')
        }
        description={
          softDelete
            ? archiveConfirmContent('dashboard', t('dashboards'), true)
            : t('Are you sure you want to delete the selected dashboards?')
        }
        onConfirm={handleBulkDashboardDelete}
      >
        {confirmDelete => {
          const enableBulkTag = isFeatureEnabled(FeatureFlag.TaggingSystem);
          const bulkActions: ListViewProps['bulkActions'] = [];
          if (canDelete) {
            bulkActions.push({
              key: 'delete',
              name: deleteActionLabel(),
              type: 'danger',
              onSelect: confirmDelete,
            });
          }
          if (canExport) {
            bulkActions.push({
              key: 'export',
              name: t('Export'),
              type: 'primary',
              onSelect: handleBulkDashboardExport,
            });
          }
          return (
            <>
              {dashboardToEdit && (
                <PropertiesModal
                  dashboardId={dashboardToEdit.id}
                  show
                  onHide={() => setDashboardToEdit(null)}
                  onSubmit={handleDashboardEdit}
                />
              )}
              {dashboardToDelete && (
                <DeleteModal
                  recoverable={softDelete}
                  description={
                    <>
                      {softDelete ? (
                        archiveConfirmContent('dashboard', t('dashboard'))
                      ) : (
                        <>
                          {t('Are you sure you want to delete')}{' '}
                          <b>{dashboardToDelete.dashboard_title}</b>?
                        </>
                      )}
                      <ViewListExtension
                        viewId={
                          ViewLocations.listView.dashboard.deleteConfirmation
                        }
                        viewProps={{ assetId: dashboardToDelete.id }}
                      />
                    </>
                  }
                  onConfirm={() => {
                    handleDashboardDelete(
                      dashboardToDelete,
                      refreshData,
                      addSuccessToast,
                      addDangerToast,
                      undefined,
                      user?.userId,
                    );
                    setDashboardToDelete(null);
                  }}
                  onHide={() => setDashboardToDelete(null)}
                  open={!!dashboardToDelete}
                  title={
                    softDelete
                      ? archiveTitle(dashboardToDelete.dashboard_title)
                      : t('Please confirm')
                  }
                />
              )}
              <ListView<Dashboard>
                stateStorageKey={getListViewStateKey('dashboard', user?.userId)}
                bulkActions={bulkActions}
                bulkSelectEnabled={bulkSelectEnabled}
                cardSortSelectOptions={sortTypes}
                className="dashboard-list-view"
                columns={columns}
                count={dashboardCount}
                data={dashboards}
                disableBulkSelect={toggleBulkSelect}
                fetchData={fetchData}
                refreshData={refreshData}
                filters={filters}
                initialSort={initialSort}
                loading={loading}
                pageSize={PAGE_SIZE}
                addSuccessToast={addSuccessToast}
                addDangerToast={addDangerToast}
                showThumbnails={
                  userKey
                    ? userKey.thumbnails
                    : isFeatureEnabled(FeatureFlag.Thumbnails)
                }
                renderCard={renderCard}
                defaultViewMode={
                  isFeatureEnabled(FeatureFlag.ListviewsDefaultCardView)
                    ? 'card'
                    : 'table'
                }
                forceViewMode={isMobile ? 'card' : undefined}
                enableBulkTag={enableBulkTag}
                bulkTagResourceName="dashboard"
                mobileFiltersOpen={mobileFiltersOpen}
                setMobileFiltersOpen={
                  isMobile ? setMobileFiltersOpen : undefined
                }
                mobileFiltersDrawerTitle={t('Search Dashboards')}
              />
            </>
          );
        }}
      </ConfirmStatusChange>

      <ImportModelsModal
        resourceName="dashboard"
        resourceLabel={t('dashboard')}
        passwordsNeededMessage={PASSWORDS_NEEDED_MESSAGE}
        confirmOverwriteMessage={CONFIRM_OVERWRITE_MESSAGE}
        addDangerToast={addDangerToast}
        addSuccessToast={addSuccessToast}
        onModelImport={handleDashboardImport}
        show={importingDashboard}
        onHide={closeDashboardImportModal}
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
}

export default withToasts(DashboardList);
