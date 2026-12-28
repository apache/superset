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

import { useState, useMemo, useEffect, useCallback, useRef } from 'react';
import { useHistory } from 'react-router-dom';
import { t } from '@apache-superset/core/translation';
import {
  SupersetClient,
  makeApi,
  getExtensionsRegistry,
} from '@superset-ui/core';
import { css, styled } from '@apache-superset/core/theme';
import { extendedDayjs } from '@superset-ui/core/utils/dates';
import {
  Tooltip,
  ConfirmStatusChange,
  DeleteModal,
  LastUpdated,
  Loading,
} from '@superset-ui/core/components';
import {
  ModifiedInfo,
  ListView,
  type ListViewColumn,
  ListViewFilterOperator as FilterOperator,
  ListViewActionsBar,
  ImportModal as ImportModelsModal,
  type ListViewActionProps,
  type ListViewProps,
  type ListViewFilters,
} from 'src/components';
import SubMenu, { SubMenuProps } from 'src/features/home/SubMenu';
import { Switch } from '@superset-ui/core/components/Switch';
import { DATETIME_WITH_TIME_ZONE } from 'src/constants';
import withToasts from 'src/components/MessageToasts/withToasts';
import AlertStatusIcon from 'src/features/alerts/components/AlertStatusIcon';
import RecipientIcon from 'src/features/alerts/components/RecipientIcon';
import {
  useListViewResource,
  useSingleViewResource,
} from 'src/views/CRUD/hooks';
import {
  createErrorHandler,
  createFetchRelated,
  createFetchEditors,
} from 'src/views/CRUD/utils';
import { SUBJECT_OPTION_FILTER_PROPS } from 'src/features/subjects/SubjectSelectLabel';
import { SubjectPile } from 'src/features/subjects/SubjectPile';
import { isUserAdmin } from 'src/dashboard/util/permissionUtils';
import AlertReportModal from 'src/features/alerts/AlertReportModal';
import ReportConfigurationModal from 'src/features/alerts/ReportConfigurationModal';
import { AlertObject, AlertState } from 'src/features/alerts/types';
import { useExecuteReportSchedule } from 'src/features/alerts/hooks/useExecuteReportSchedule';
import { QueryObjectColumns } from 'src/views/CRUD/types';
import { Icons } from '@superset-ui/core/components/Icons';
import { WIDER_DROPDOWN_WIDTH } from 'src/components/ListView/utils';
import getBootstrapData from 'src/utils/getBootstrapData';
import handleResourceExport from 'src/utils/export';

const extensionsRegistry = getExtensionsRegistry();

const PAGE_SIZE = 25;

const AlertStateLabel: Record<AlertState, string> = {
  [AlertState.Success]: t('Success'),
  [AlertState.Working]: t('Working'),
  [AlertState.Error]: t('Error'),
  [AlertState.Noop]: t('Not triggered'),
  [AlertState.Grace]: t('On Grace'),
  [AlertState.Retrying]: t('Retrying'),
};

interface AlertListProps {
  addDangerToast: (msg: string) => void;
  addSuccessToast: (msg: string) => void;
  isReportEnabled: boolean;
  user: {
    userId: string | number;
    firstName: string;
    lastName: string;
  };
}
const CONFIRM_OVERWRITE_MESSAGE = t(
  'You are importing one or more alerts or reports that already exist. ' +
    'Overwriting might cause you to lose some of your work. Are you ' +
    'sure you want to overwrite? Imported schedules are created inactive.',
);

const deleteAlerts = makeApi<number[], { message: string }>({
  requestType: 'rison',
  method: 'DELETE',
  endpoint: '/api/v1/report/',
});

const RefreshContainer = styled.div`
  ${({ theme }) => css`
    margin-top: ${theme.sizeUnit}px;
    width: 100%;
    padding: ${theme.sizeUnit * 2}px 0px ${theme.sizeUnit * 3}px;
  `}
`;
const StyledHeaderWithIcon = styled.div`
  display: flex;
  flex-direction: row;
  justify-content: space-between;
  align-items: center;
  > *:first-of-type {
    margin-right: ${({ theme }) => theme.sizeUnit}px;
  }
`;

const HeaderExtension = extensionsRegistry.get('alertsreports.header.icon');

// Defined at module scope so the cells keep a stable component type across
// renders; nested definitions would remount the cells on every render
// (see #45312).
function AlertStatusCell({
  isReportEnabled,
  row: {
    original: { last_state: lastState },
  },
}: {
  isReportEnabled: boolean;
  row: { original: AlertObject };
}) {
  return (
    <AlertStatusIcon
      state={lastState ?? ''}
      isReportEnabled={isReportEnabled}
    />
  );
}

function AlertScheduleCell({
  row: {
    original: { crontab_humanized = '', timezone },
  },
}: any) {
  return (
    <Tooltip title={`${crontab_humanized} (${timezone})`} placement="topLeft">
      <span>{`${crontab_humanized} (${timezone})`}</span>
    </Tooltip>
  );
}

function AlertEditorsCell({
  row: {
    original: { editors = [] },
  },
}: any) {
  return <SubjectPile subjects={editors} />;
}

function AlertModifiedCell({
  row: {
    original: { changed_on_delta_humanized: changedOn, changed_by: changedBy },
  },
}: any) {
  return <ModifiedInfo date={changedOn} user={changedBy} />;
}

function AlertActiveCell({
  alert,
  userSubjects,
  user,
  onToggle,
}: {
  alert: AlertObject;
  userSubjects: Set<number>;
  user: AlertListProps['user'];
  onToggle: (data: AlertObject, checked: boolean) => void;
}) {
  const allowEdit =
    alert.editors
      ?.map((e: any) => e.value || e.id)
      .some((id: number) => userSubjects.has(id)) || isUserAdmin(user);

  return (
    <Switch
      disabled={!allowEdit}
      data-test="toggle-active"
      checked={alert.active}
      onClick={(checked: boolean) => onToggle(alert, checked)}
      size="small"
    />
  );
}

function AlertActionsCell({
  alert,
  canEdit,
  canDelete,
  userSubjects,
  user,
  onEdit,
  onDelete,
  onExecute,
}: {
  alert: AlertObject;
  canEdit: boolean;
  canDelete: boolean;
  userSubjects: Set<number>;
  user: AlertListProps['user'];
  onEdit: (alert: AlertObject) => void;
  onDelete: (alert: AlertObject) => void;
  onExecute: (alert: AlertObject) => void;
}) {
  const history = useHistory();
  const handleEdit = () => onEdit(alert);
  const handleDelete = () => onDelete(alert);
  const handleGotoExecutionLog = () =>
    history.push(`/${(alert.type as string).toLowerCase()}/${alert.id}/log`);

  const allowEdit =
    alert.editors
      ?.map((e: any) => e.value || e.id)
      .some((id: number) => userSubjects.has(id)) || isUserAdmin(user);

  const actions = [
    canEdit
      ? {
          label: 'execution-log-action',
          tooltip: t('Execution log'),
          placement: 'bottom',
          icon: 'FileTextOutlined',
          onClick: handleGotoExecutionLog,
        }
      : null,
    canEdit
      ? {
          label: allowEdit ? 'edit-action' : 'preview-action',
          tooltip: allowEdit ? t('Edit') : t('View'),
          placement: 'bottom',
          icon: allowEdit ? 'EditOutlined' : 'Binoculars',
          onClick: handleEdit,
        }
      : null,
    allowEdit
      ? {
          label: 'trigger-now-action',
          tooltip: t('Trigger now'),
          placement: 'bottom',
          icon: 'ThunderboltOutlined',
          onClick: () => onExecute(alert),
        }
      : null,
    allowEdit && canDelete
      ? {
          label: 'delete-action',
          tooltip: t('Delete'),
          placement: 'bottom',
          icon: 'DeleteOutlined',
          onClick: handleDelete,
        }
      : null,
  ].filter(item => item !== null);

  return <ListViewActionsBar actions={actions as ListViewActionProps[]} />;
}

function AlertList({
  addDangerToast,
  isReportEnabled = false,
  user,
  addSuccessToast,
}: AlertListProps) {
  const title = isReportEnabled ? t('Report') : t('Alert');
  const titlePlural = isReportEnabled ? t('reports') : t('alerts');
  const pathName = isReportEnabled ? 'Reports' : 'Alerts';
  const userSubjects = useMemo(
    () => new Set(getBootstrapData()?.common?.user_subjects ?? []),
    [],
  );
  const initialFilters = useMemo(
    () => [
      {
        id: 'type',
        operator: FilterOperator.Equals,
        value: isReportEnabled ? 'Report' : 'Alert',
      },
    ],
    [isReportEnabled],
  );
  const {
    state: {
      loading,
      resourceCount: alertsCount,
      resourceCollection: alerts,
      bulkSelectEnabled,
      lastFetched,
    },
    hasPerm,
    fetchData,
    setResourceCollection,
    refreshData,
    toggleBulkSelect,
  } = useListViewResource<AlertObject>(
    'report',
    t('report'),
    addDangerToast,
    true,
    undefined,
    initialFilters,
  );

  const { updateResource } = useSingleViewResource<Partial<AlertObject>>(
    'report',
    t('reports'),
    addDangerToast,
  );

  const [alertModalOpen, setAlertModalOpen] = useState<boolean>(false);
  const [configurationModalOpen, setConfigurationModalOpen] =
    useState<boolean>(false);
  const [currentAlert, setCurrentAlert] = useState<Partial<AlertObject> | null>(
    null,
  );
  const [currentAlertDeleting, setCurrentAlertDeleting] =
    useState<AlertObject | null>(null);
  const [preparingExport, setPreparingExport] = useState<boolean>(false);
  const [importingReport, showImportModal] = useState<boolean>(false);

  // Track in-flight execute requests with a ref for race-condition-safe double-click prevention
  const executingIdsRef = useRef<Set<number>>(new Set());
  const { executeReport } = useExecuteReportSchedule();

  const handleExecuteReport = useCallback(
    (alert: AlertObject) => {
      const alertId = alert.id;
      if (!alertId) {
        return;
      }
      // Atomically check-and-set before any async work to prevent duplicate requests
      // from rapid double-clicks that occur before a re-render can update state.
      if (executingIdsRef.current.has(alertId)) {
        return;
      }
      executingIdsRef.current.add(alertId);

      const isReport = alert.type === 'Report';
      executeReport(
        alertId,
        () => {
          addSuccessToast(
            isReport
              ? t('Report "%(alertName)s" triggered successfully', {
                  alertName: alert.name,
                })
              : t('Alert "%(alertName)s" triggered successfully', {
                  alertName: alert.name,
                }),
          );
        },
        error => {
          addDangerToast(
            isReport
              ? t('Failed to trigger report "%(alertName)s": %(error)s', {
                  alertName: alert.name,
                  error,
                })
              : t('Failed to trigger alert "%(alertName)s": %(error)s', {
                  alertName: alert.name,
                  error,
                }),
          );
        },
      )
        .catch(() => {
          // Error already surfaced to the user via the onError callback above.
        })
        .finally(() => {
          executingIdsRef.current.delete(alertId);
        });
    },
    [executeReport, addSuccessToast, addDangerToast],
  );

  // Actions
  const handleAlertEdit = useCallback((alert: AlertObject | null) => {
    setCurrentAlert(alert);
    setAlertModalOpen(true);
  }, []);

  const generateKey = () => `${new Date().getTime()}`;

  const canEdit = hasPerm('can_write');
  const canDelete = hasPerm('can_write');
  const canCreate = hasPerm('can_write');
  const canExport = hasPerm('can_export');
  const canImport = hasPerm('can_write');
  const canConfigure = canEdit && isUserAdmin(user);

  useEffect(() => {
    if (bulkSelectEnabled && canDelete) {
      toggleBulkSelect();
    }
  }, [isReportEnabled]);

  const handleAlertDelete = ({ id, name }: AlertObject) => {
    SupersetClient.delete({
      endpoint: `/api/v1/report/${id}`,
    }).then(
      () => {
        refreshData();
        setCurrentAlertDeleting(null);
        addSuccessToast(t('Deleted: %s', name));
      },
      createErrorHandler(errMsg =>
        addDangerToast(t('There was an issue deleting %s: %s', name, errMsg)),
      ),
    );
  };

  const handleBulkAlertDelete = async (alertsToDelete: AlertObject[]) => {
    try {
      const { message } = await deleteAlerts(
        alertsToDelete.map(({ id }) => id),
      );
      refreshData();
      addSuccessToast(message);
    } catch (e) {
      createErrorHandler(errMsg =>
        addDangerToast(
          t(
            'There was an issue deleting the selected %s: %s',
            titlePlural,
            errMsg,
          ),
        ),
      )(e);
    }
  };

  const handleBulkAlertExport = useCallback(
    async (alertsToExport: AlertObject[]) => {
      const ids = alertsToExport
        .map(({ id }) => id)
        .filter((id): id is number => id !== undefined);
      setPreparingExport(true);
      try {
        await handleResourceExport('report', ids, () => {
          setPreparingExport(false);
        });
      } catch {
        setPreparingExport(false);
        addDangerToast(
          t('There was an issue exporting the selected %s', titlePlural),
        );
      }
    },
    [addDangerToast, titlePlural],
  );

  const handleReportImport = () => {
    showImportModal(false);
    refreshData();
    addSuccessToast(t('Report schedule imported'));
  };

  const initialSort = [{ id: 'name', desc: true }];

  const toggleActive = useCallback(
    (data: AlertObject, checked: boolean) => {
      if (data?.id) {
        const update_id = data.id;
        const original = [...alerts];

        setResourceCollection(
          original.map(alert => {
            if (alert?.id === data.id) {
              return {
                ...alert,
                active: checked,
              };
            }

            return alert;
          }),
        );

        updateResource(update_id, { active: checked }, false, false).then(
          response => {
            if (!response) {
              setResourceCollection(original);
            }
          },
        );
      }
    },
    [alerts, setResourceCollection, updateResource],
  );

  const renderStatusCell = useCallback(
    (props: { row: { original: AlertObject } }) => (
      <AlertStatusCell isReportEnabled={isReportEnabled} {...props} />
    ),
    [isReportEnabled],
  );

  const renderActiveCell = useCallback(
    ({ row: { original } }: { row: { original: AlertObject } }) => (
      <AlertActiveCell
        alert={original}
        userSubjects={userSubjects}
        user={user}
        onToggle={toggleActive}
      />
    ),
    [toggleActive, userSubjects, user],
  );

  const renderActionsCell = useCallback(
    ({ row: { original } }: { row: { original: AlertObject } }) => (
      <AlertActionsCell
        alert={original}
        canEdit={canEdit}
        canDelete={canDelete}
        userSubjects={userSubjects}
        user={user}
        onEdit={handleAlertEdit}
        onDelete={setCurrentAlertDeleting}
        onExecute={handleExecuteReport}
      />
    ),
    [
      canEdit,
      canDelete,
      userSubjects,
      user,
      handleAlertEdit,
      handleExecuteReport,
    ],
  );

  const columns = useMemo<ListViewColumn<AlertObject>[]>(
    () => [
      {
        Cell: renderStatusCell,
        accessor: 'last_state',
        layout: 'statusIcon',
        disableSortBy: true,
        id: 'last_state',
      },
      {
        Cell: ({
          row: {
            original: { last_eval_dttm: lastEvalDttm },
          },
        }: any) =>
          lastEvalDttm
            ? extendedDayjs
                .utc(lastEvalDttm)
                .local()
                .format(DATETIME_WITH_TIME_ZONE)
            : '',
        accessor: 'last_eval_dttm',
        Header: t('Last run'),
        layout: 'timestamp',
        id: 'last_eval_dttm',
      },
      {
        accessor: 'name',
        Header: t('Name'),
        layout: 'title',
        id: 'name',
      },
      {
        Header: t('Schedule'),
        accessor: 'crontab_humanized',
        layout: 'text',
        Cell: AlertScheduleCell,
        id: 'crontab_humanized',
      },
      {
        Cell: ({
          row: {
            original: { recipients },
          },
        }: any) =>
          recipients.map((r: any) => (
            <RecipientIcon key={r.id} type={r.type} />
          )),
        accessor: 'recipients',
        Header: t('Notification method'),
        disableSortBy: true,
        layout: 'iconList',
        id: 'recipients',
      },
      {
        Cell: AlertEditorsCell,
        Header: t('Editors'),
        id: 'editors',
        disableSortBy: true,
        layout: 'people',
      },
      {
        Cell: AlertModifiedCell,
        Header: t('Last modified'),
        accessor: 'changed_on_delta_humanized',
        layout: 'dateRelative',
        id: 'changed_on_delta_humanized',
      },
      {
        Cell: renderActiveCell,
        Header: t('Active'),
        accessor: 'active',
        id: 'active',
        layout: 'flag',
      },
      {
        Cell: renderActionsCell,
        Header: t('Actions'),
        id: 'actions',
        hidden: !canEdit && !canDelete,
        disableSortBy: true,
        layout: 'actions',
      },
      {
        accessor: QueryObjectColumns.ChangedBy,
        hidden: true,
        id: QueryObjectColumns.ChangedBy,
      },
    ],
    [canDelete, canEdit, renderStatusCell, renderActiveCell, renderActionsCell],
  );

  const subMenuButtons: SubMenuProps['buttons'] = [];

  if (canConfigure) {
    subMenuButtons.push({
      icon: <Icons.SettingOutlined iconSize="m" />,
      name: t('Configuration'),
      buttonStyle: 'secondary',
      'data-test': 'report-configuration-button',
      onClick: () => setConfigurationModalOpen(true),
    });
  }

  if (canImport) {
    subMenuButtons.push({
      name: (
        <Tooltip
          id="import-tooltip"
          title={t('Import alerts and reports')}
          placement="bottomRight"
        >
          <Icons.Import
            iconSize="l"
            data-test="import-button"
            aria-label={t('Import alerts and reports')}
          />
        </Tooltip>
      ),
      buttonStyle: 'link',
      onClick: () => showImportModal(true),
    });
  }

  if (canDelete || canExport) {
    subMenuButtons.push({
      name: t('Bulk select'),
      onClick: toggleBulkSelect,
      buttonStyle: 'secondary',
      'data-test': 'bulk-select-toggle',
    });
  }

  if (canCreate) {
    subMenuButtons.push({
      icon: <Icons.PlusOutlined iconSize="m" />,
      name: t(title),
      buttonStyle: 'primary',
      onClick: () => {
        handleAlertEdit(null);
      },
    });
  }

  const emptyState = {
    title: t('No %s yet', titlePlural),
    image: 'filter-results.svg',
    buttonAction: () => handleAlertEdit(null),
    buttonText: canCreate ? (
      <>
        <Icons.PlusOutlined
          iconSize="m"
          data-test="add-annotation-layer-button"
        />
        {title}{' '}
      </>
    ) : null,
  };

  const filters: ListViewFilters = useMemo(
    () => [
      {
        Header: t('Name'),
        key: 'search',
        id: 'name',
        input: 'search',
        operator: FilterOperator.Contains,
        inputName: 'alert_report_list_search',
      },
      {
        Header: t('Editor'),
        key: 'editor',
        id: 'editors',
        input: 'select',
        operator: FilterOperator.RelationManyMany,
        unfilteredLabel: t('All'),
        fetchSelects: createFetchEditors(
          'report',
          createErrorHandler(errMsg =>
            t('An error occurred while fetching editor values: %s', errMsg),
          ),
          user,
        ),
        optionFilterProps: SUBJECT_OPTION_FILTER_PROPS,
        paginate: true,
        popupStyle: { minWidth: WIDER_DROPDOWN_WIDTH },
      },
      {
        Header: t('Status'),
        key: 'status',
        id: 'last_state',
        input: 'select',
        operator: FilterOperator.Equals,
        unfilteredLabel: 'Any',
        selects: [
          {
            label: AlertStateLabel[AlertState.Success],
            value: AlertState.Success,
          },
          {
            label: AlertStateLabel[AlertState.Working],
            value: AlertState.Working,
          },
          { label: AlertStateLabel[AlertState.Error], value: AlertState.Error },
          { label: AlertStateLabel[AlertState.Noop], value: AlertState.Noop },
          { label: AlertStateLabel[AlertState.Grace], value: AlertState.Grace },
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
          'report',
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
    ],
    [],
  );

  const header = HeaderExtension ? (
    <StyledHeaderWithIcon>
      <div>{t('Alerts & reports')}</div>
      <HeaderExtension />
    </StyledHeaderWithIcon>
  ) : (
    t('Alerts & reports')
  );

  return (
    <>
      <SubMenu
        activeChild={pathName}
        name={header}
        tabs={[
          {
            name: 'Alerts',
            label: t('Alerts'),
            url: '/alert/list/',
            usesRouter: true,
            'data-test': 'alert-list',
            id: 'alert-tab',
            'aria-controls': 'alert-list',
          },
          {
            name: 'Reports',
            label: t('Reports'),
            url: '/report/list/',
            usesRouter: true,
            'data-test': 'report-list',
            id: 'report-tab',
            'aria-controls': 'report-list',
          },
        ]}
        buttons={subMenuButtons}
      >
        <RefreshContainer>
          <LastUpdated updatedAt={lastFetched} update={() => refreshData()} />
        </RefreshContainer>
      </SubMenu>
      <AlertReportModal
        alert={currentAlert}
        addDangerToast={addDangerToast}
        layer={currentAlert}
        onHide={() => {
          setAlertModalOpen(false);
          setCurrentAlert(null);
          refreshData();
        }}
        show={alertModalOpen}
        isReport={isReportEnabled}
        key={currentAlert?.id || generateKey()}
      />
      {canConfigure && (
        <ReportConfigurationModal
          show={configurationModalOpen}
          onHide={() => setConfigurationModalOpen(false)}
          addSuccessToast={addSuccessToast}
          addDangerToast={addDangerToast}
        />
      )}
      <ImportModelsModal
        resourceName="report"
        resourceLabel={t('report schedule')}
        passwordsNeededMessage=""
        confirmOverwriteMessage={CONFIRM_OVERWRITE_MESSAGE}
        addDangerToast={addDangerToast}
        addSuccessToast={addSuccessToast}
        onModelImport={handleReportImport}
        show={importingReport}
        onHide={() => showImportModal(false)}
      />
      {currentAlertDeleting && (
        <DeleteModal
          description={t(
            'This action will permanently delete %s.',
            currentAlertDeleting.name,
          )}
          onConfirm={() => {
            if (currentAlertDeleting) {
              handleAlertDelete(currentAlertDeleting);
            }
          }}
          onHide={() => setCurrentAlertDeleting(null)}
          open
          title={t('Delete %s?', title)}
        />
      )}
      <ConfirmStatusChange
        title={t('Please confirm')}
        description={t(
          'Are you sure you want to delete the selected %s?',
          titlePlural,
        )}
        onConfirm={handleBulkAlertDelete}
      >
        {confirmDelete => {
          const bulkActions: ListViewProps['bulkActions'] = [];
          if (canDelete) {
            bulkActions.push({
              key: 'delete',
              name: t('Delete'),
              onSelect: confirmDelete,
              type: 'danger',
            });
          }
          if (canExport) {
            bulkActions.push({
              key: 'export',
              name: t('Export'),
              type: 'primary',
              onSelect: handleBulkAlertExport,
            });
          }
          return (
            <div
              id={isReportEnabled ? 'report-list' : 'alert-list'}
              role="tabpanel"
              aria-labelledby={isReportEnabled ? 'report-tab' : 'alert-tab'}
            >
              <ListView<AlertObject>
                className="alerts-list-view"
                columns={columns}
                count={alertsCount}
                data={alerts}
                emptyState={emptyState}
                fetchData={fetchData}
                filters={filters}
                initialSort={initialSort}
                loading={loading}
                bulkActions={bulkActions}
                bulkSelectEnabled={bulkSelectEnabled}
                disableBulkSelect={toggleBulkSelect}
                refreshData={refreshData}
                addDangerToast={addDangerToast}
                addSuccessToast={addSuccessToast}
                pageSize={PAGE_SIZE}
              />
            </div>
          );
        }}
      </ConfirmStatusChange>
      {preparingExport && <Loading />}
    </>
  );
}

export default withToasts(AlertList);
