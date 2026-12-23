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
import { SupersetClient } from '@superset-ui/core';
import { useCallback, useMemo, useState } from 'react';
import {
  ActionButton,
  ConfirmStatusChange,
} from '@superset-ui/core/components';
import {
  ModifiedInfo,
  ListView,
  type ListViewColumn,
  ListViewFilterOperator as FilterOperator,
  type ListViewProps,
  type ListViewFilters,
  type ListViewFetchDataConfig as FetchDataConfig,
  ListViewTitleCell,
} from 'src/components';
import { Icons } from '@superset-ui/core/components/Icons';
import withToasts from 'src/components/MessageToasts/withToasts';
import { SubjectPile } from 'src/features/subjects/SubjectPile';
import { SUBJECT_OPTION_FILTER_PROPS } from 'src/features/subjects/SubjectSelectLabel';
import SubMenu, { SubMenuProps } from 'src/features/home/SubMenu';
import rison from 'rison';
import { useListViewResource } from 'src/views/CRUD/hooks';
import RowLevelSecurityModal from 'src/features/rls/RowLevelSecurityModal';
import { RLSObject } from 'src/features/rls/types';
import type Subject from 'src/types/Subject';
import type User from 'src/types/User';
import {
  createErrorHandler,
  createFetchRelated,
  createFetchSubjects,
} from 'src/views/CRUD/utils';
import { QueryObjectColumns } from 'src/views/CRUD/types';
import { WIDER_DROPDOWN_WIDTH } from 'src/components/ListView/utils';
import ViewListExtension from 'src/components/ViewListExtension';
import { ViewLocations } from 'src/core/viewLocations';
import { announceIfDeferred } from 'src/core/deferredWrites';

interface RLSProps {
  addDangerToast: (msg: string) => void;
  addSuccessToast: (msg: string) => void;
  user: {
    userId: string | number;
    firstName: string;
    lastName: string;
  };
}

type RLSListRow = RLSObject & {
  changed_on_delta_humanized: string;
  changed_by?: User;
};

// Defined at module scope so the cells keep a stable component type across
// renders; nested definitions would remount the cells on every render
// (see #45312).
function RLSNameCell({ row: { original } }: { row: { original: RLSListRow } }) {
  return (
    <ListViewTitleCell
      trailing={
        // Beside the name rather than in a column of its own: anything
        // an extension shows here is absent for most rows most of the
        // time, and an always-empty column costs every reader width.
        // `trailing` keeps it clear of the title's ellipsis.
        <ViewListExtension
          viewId={ViewLocations.listView.rls.nameCell}
          viewProps={{ assetId: original.id }}
        />
      }
    >
      {original.name}
    </ListViewTitleCell>
  );
}

function RLSSubjectsCell({
  row: {
    original: { subjects: subjectsList },
  },
}: {
  row: { original: { subjects?: Subject[] } };
}) {
  return <SubjectPile subjects={subjectsList || []} />;
}

function RLSModifiedCell({
  row: {
    original: { changed_on_delta_humanized: changedOn, changed_by: changedBy },
  },
}: {
  row: { original: RLSListRow };
}) {
  return <ModifiedInfo date={changedOn} user={changedBy} />;
}

function RLSActionsCell({
  rule,
  canEdit,
  canWrite,
  onEdit,
  onDelete,
}: {
  rule: RLSListRow;
  canEdit: boolean;
  canWrite: boolean;
  onEdit: (rule: RLSListRow) => void;
  onDelete: (rule: RLSListRow) => void;
}) {
  return (
    <div className="actions">
      {canEdit && (
        <ActionButton
          label={t('Edit')}
          tooltip={t('Edit')}
          placement="bottom"
          icon={<Icons.EditOutlined data-test="edit-alt" iconSize="l" />}
          onClick={() => onEdit(rule)}
        />
      )}
      {canWrite && (
        <ConfirmStatusChange
          title={t('Please confirm')}
          description={
            <>
              {t('Are you sure you want to delete')} <b>{rule.name}</b>
              <ViewListExtension
                viewId={ViewLocations.listView.rls.deleteConfirmation}
                viewProps={{ assetId: rule.id }}
              />
            </>
          }
          onConfirm={() => onDelete(rule)}
        >
          {confirmDelete => (
            <ActionButton
              label={t('Delete')}
              tooltip={t('Delete')}
              placement="bottom"
              icon={
                <Icons.DeleteOutlined
                  data-test="rls-list-trash-icon"
                  iconSize="l"
                />
              }
              onClick={confirmDelete}
            />
          )}
        </ConfirmStatusChange>
      )}
      <ViewListExtension
        viewId={ViewLocations.listView.rls.actions}
        viewProps={{ assetId: rule.id }}
      />
    </div>
  );
}

function RowLevelSecurityList(props: RLSProps) {
  const { addDangerToast, addSuccessToast, user } = props;
  const [ruleModalOpen, setRuleModalOpen] = useState<boolean>(false);
  const [currentRule, setCurrentRule] = useState<RLSObject | null>(null);

  const {
    state: {
      loading,
      resourceCount: rulesCount,
      resourceCollection: rules,
      bulkSelectEnabled,
    },
    hasPerm,
    fetchData,
    refreshData,
    toggleBulkSelect,
  } = useListViewResource<RLSObject>(
    'rowlevelsecurity',
    t('Row Level Security'),
    addDangerToast,
    true,
    undefined,
    undefined,
    true,
  );

  const handleRuleEdit = useCallback((rule: RLSObject | null) => {
    setCurrentRule(rule);
    setRuleModalOpen(true);
  }, []);

  const handleRuleDelete = useCallback(
    (
      { id, name }: RLSObject,
      refreshData: (arg0?: FetchDataConfig | null) => void,
      addSuccessToast: (arg0: string) => void,
      addDangerToast: (arg0: string) => void,
    ) =>
      SupersetClient.delete({
        endpoint: `/api/v1/rowlevelsecurity/${id}`,
      }).then(
        response => {
          refreshData();
          // Still there. "Deleted" would be the one word that is not true.
          if (announceIfDeferred(response, addSuccessToast)) return;
          addSuccessToast(t('Deleted %s', name));
        },
        createErrorHandler(errMsg =>
          addDangerToast(t('There was an issue deleting %s: %s', name, errMsg)),
        ),
      ),
    [],
  );
  function handleBulkRulesDelete(rulesToDelete: RLSObject[]) {
    const ids = rulesToDelete.map(({ id }) => id);
    return SupersetClient.delete({
      endpoint: `/api/v1/rowlevelsecurity/?q=${rison.encode(ids)}`,
    }).then(
      response => {
        refreshData();
        if (announceIfDeferred(response, addSuccessToast)) return;
        addSuccessToast(t(`Deleted`));
      },
      createErrorHandler(errMsg =>
        addDangerToast(t('There was an issue deleting rules: %s', errMsg)),
      ),
    );
  }

  function handleRuleModalHide() {
    setCurrentRule(null);
    setRuleModalOpen(false);
    refreshData();
  }

  const canWrite = hasPerm('can_write');
  const canEdit = hasPerm('can_write');
  const canExport = hasPerm('can_export');

  const handleRuleRowDelete = useCallback(
    (rule: RLSListRow) =>
      handleRuleDelete(rule, refreshData, addSuccessToast, addDangerToast),
    [handleRuleDelete, refreshData, addSuccessToast, addDangerToast],
  );

  // Stable across renders so the actions cell is not recreated (see #45312).
  const renderActionsCell = useCallback(
    ({ row: { original } }: { row: { original: RLSListRow } }) => (
      <RLSActionsCell
        rule={original}
        canEdit={canEdit}
        canWrite={canWrite}
        onEdit={handleRuleEdit}
        onDelete={handleRuleRowDelete}
      />
    ),
    [canEdit, canWrite, handleRuleEdit, handleRuleRowDelete],
  );

  const columns = useMemo<ListViewColumn<RLSObject>[]>(
    () => [
      {
        accessor: 'name',
        // The accessor stays, so sorting and filtering are unchanged; the cell
        // renders the same text and makes room beside it for a contributed
        // view -- a rule held for review has to say so where it is listed.
        Cell: RLSNameCell,
        Header: t('Name'),
        layout: 'title',
        id: 'name',
      },
      {
        accessor: 'filter_type',
        Header: t('Filter Type'),
        layout: 'status',
        id: 'filter_type',
      },
      {
        Cell: RLSSubjectsCell,
        Header: t('Subjects'),
        accessor: 'subjects',
        layout: 'people',
        id: 'subjects',
        disableSortBy: true,
      },
      {
        accessor: 'group_key',
        Header: t('Group Key'),
        layout: 'text',
        id: 'group_key',
      },
      {
        accessor: 'clause',
        Header: t('Clause'),
        layout: 'longtext',
        id: 'clause',
      },
      {
        Cell: RLSModifiedCell,
        Header: t('Last modified'),
        accessor: 'changed_on_delta_humanized',
        layout: 'dateRelative',
        id: 'changed_on_delta_humanized',
      },
      {
        Cell: renderActionsCell,
        Header: t('Actions'),
        id: 'actions',
        hidden: !canEdit && !canWrite && !canExport,
        disableSortBy: true,
        layout: 'actions',
      },
      {
        accessor: QueryObjectColumns.ChangedBy,
        hidden: true,
        id: QueryObjectColumns.ChangedBy,
      },
    ],
    [canEdit, canWrite, canExport, renderActionsCell],
  );

  const emptyState = {
    title: t('No Rules yet'),
    image: 'filter-results.svg',
    buttonAction: () => handleRuleEdit(null),
    buttonIcon: canEdit ? (
      <Icons.PlusOutlined iconSize="m" data-test="add-rule-empty" />
    ) : undefined,
    buttonText: canEdit ? t('Rule') : null,
  };

  const filters: ListViewFilters = useMemo(
    () => [
      {
        Header: t('Search'),
        key: 'search',
        id: 'name',
        input: 'search',
        operator: FilterOperator.RlsAllText,
        inputName: 'rls_list_search',
        placeholder: t('Search rules'),
        toolTipDescription: t(
          'Searches name, description, group key and clause',
        ),
      },
      {
        Header: t('Filter Type'),
        key: 'filter_type',
        id: 'filter_type',
        input: 'select',
        operator: FilterOperator.Equals,
        unfilteredLabel: t('Any'),
        selects: [
          { label: t('Regular'), value: 'Regular' },
          { label: t('Base'), value: 'Base' },
        ],
      },
      {
        Header: t('Subject'),
        key: 'subject',
        id: 'subjects',
        input: 'select',
        operator: FilterOperator.RelationManyMany,
        unfilteredLabel: t('All'),
        fetchSelects: createFetchSubjects(
          'rowlevelsecurity',
          createErrorHandler(errMsg =>
            t(
              'An error occurred while fetching row level security subject values: %s',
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
        Header: t('Modified by'),
        key: 'changed_by',
        id: 'changed_by',
        input: 'select',
        operator: FilterOperator.RelationOneMany,
        unfilteredLabel: t('All'),
        fetchSelects: createFetchRelated(
          'rowlevelsecurity',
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
      },
    ],
    [user],
  );

  const initialSort = [{ id: 'changed_on_delta_humanized', desc: true }];
  const PAGE_SIZE = 25;

  const subMenuButtons: SubMenuProps['buttons'] = [];

  if (canWrite) {
    subMenuButtons.push({
      name: t('Bulk select'),
      buttonStyle: 'secondary',
      'data-test': 'bulk-select',
      onClick: toggleBulkSelect,
    });
    subMenuButtons.push({
      name: t('Rule'),
      icon: <Icons.PlusOutlined iconSize="m" data-test="add-rule" />,
      buttonStyle: 'primary',
      onClick: () => handleRuleEdit(null),
    });
  }

  return (
    <>
      <SubMenu name={t('Row Level Security')} buttons={subMenuButtons} />
      <ConfirmStatusChange
        title={t('Please confirm')}
        description={t('Are you sure you want to delete the selected rules?')}
        onConfirm={handleBulkRulesDelete}
      >
        {confirmDelete => {
          const bulkActions: ListViewProps['bulkActions'] = [];
          if (canWrite) {
            bulkActions.push({
              key: 'delete',
              name: t('Delete'),
              type: 'danger',
              onSelect: confirmDelete,
            });
          }
          return (
            <>
              <RowLevelSecurityModal
                rule={currentRule}
                addDangerToast={addDangerToast}
                onHide={handleRuleModalHide}
                addSuccessToast={addSuccessToast}
                show={ruleModalOpen}
              />
              <ListView<RLSObject>
                className="rls-list-view"
                bulkActions={bulkActions}
                bulkSelectEnabled={bulkSelectEnabled}
                disableBulkSelect={toggleBulkSelect}
                columns={columns}
                count={rulesCount}
                data={rules}
                emptyState={emptyState}
                fetchData={fetchData}
                filters={filters}
                initialSort={initialSort}
                loading={loading}
                addDangerToast={addDangerToast}
                addSuccessToast={addSuccessToast}
                refreshData={() => {}}
                pageSize={PAGE_SIZE}
              />
            </>
          );
        }}
      </ConfirmStatusChange>
    </>
  );
}

export default withToasts(RowLevelSecurityList);
