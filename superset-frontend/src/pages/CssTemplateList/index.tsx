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

import { useCallback, useMemo, useState } from 'react';
import { t } from '@apache-superset/core/translation';
import { SupersetClient } from '@superset-ui/core';

import rison from 'rison';
import { useListViewResource } from 'src/views/CRUD/hooks';
import { createErrorHandler, createFetchRelated } from 'src/views/CRUD/utils';
import withToasts from 'src/components/MessageToasts/withToasts';
import SubMenu, { SubMenuProps } from 'src/features/home/SubMenu';
import {
  DeleteModal,
  ConfirmStatusChange,
  Tooltip,
} from '@superset-ui/core/components';
import {
  ModifiedInfo,
  ListView,
  type ListViewColumn,
  ListViewActionsBar,
  ListViewFilterOperator as FilterOperator,
  type ListViewProps,
  type ListViewActionProps,
  type ListViewFilters,
} from 'src/components';

import CssTemplateModal from 'src/features/cssTemplates/CssTemplateModal';
import CssTemplateImportModal from 'src/features/cssTemplates/CssTemplateImportModal';
import { TemplateObject } from 'src/features/cssTemplates/types';
import { QueryObjectColumns } from 'src/views/CRUD/types';
import { Icons } from '@superset-ui/core/components/Icons';
import handleResourceExport from 'src/utils/export';

const PAGE_SIZE = 25;

// Defined at module scope so the cells keep a stable component type across
// renders; nested definitions would remount the cells on every render
// (see #45312).
function CssTemplateModifiedCell({
  row: {
    original: { changed_on_delta_humanized: changedOn, changed_by: changedBy },
  },
}: {
  row: { original: TemplateObject };
}) {
  return <ModifiedInfo date={changedOn ?? ''} user={changedBy} />;
}

function CssTemplateActionsCell({
  row: { original },
  canEdit,
  canExport,
  canDelete,
  onEdit,
  onDelete,
  addDangerToast,
}: {
  row: { original: TemplateObject };
  canEdit: boolean;
  canExport: boolean;
  canDelete: boolean;
  onEdit: (template: TemplateObject) => void;
  onDelete: (template: TemplateObject) => void;
  addDangerToast: (msg: string) => void;
}) {
  const actions = [
    canEdit
      ? {
          label: 'edit-action',
          tooltip: t('Edit template'),
          placement: 'bottom',
          icon: 'EditOutlined',
          onClick: () => onEdit(original),
        }
      : null,
    canExport
      ? {
          label: 'export-action',
          tooltip: t('Export'),
          placement: 'bottom',
          icon: 'DownloadOutlined',
          onClick: () =>
            handleResourceExport(
              'css_template',
              original.id === undefined ? [] : [original.id],
              () => {},
            ).catch(() =>
              addDangerToast(
                t('There was an issue exporting the selected template'),
              ),
            ),
        }
      : null,
    canDelete
      ? {
          label: 'delete-action',
          tooltip: t('Delete template'),
          placement: 'bottom',
          icon: 'DeleteOutlined',
          onClick: () => onDelete(original),
        }
      : null,
  ].filter(item => !!item);

  return <ListViewActionsBar actions={actions as ListViewActionProps[]} />;
}

interface CssTemplatesListProps {
  addDangerToast: (msg: string) => void;
  addSuccessToast: (msg: string) => void;
  user: {
    userId: string | number;
    firstName: string;
    lastName: string;
  };
}

function CssTemplatesList({
  addDangerToast,
  addSuccessToast,
  user,
}: CssTemplatesListProps) {
  const {
    state: {
      loading,
      resourceCount: templatesCount,
      resourceCollection: templates,
      bulkSelectEnabled,
    },
    hasPerm,
    fetchData,
    refreshData,
    toggleBulkSelect,
  } = useListViewResource<TemplateObject>(
    'css_template',
    t('CSS templates'),
    addDangerToast,
  );
  const [cssTemplateModalOpen, setCssTemplateModalOpen] =
    useState<boolean>(false);
  const [currentCssTemplate, setCurrentCssTemplate] =
    useState<TemplateObject | null>(null);

  const [importingCssTemplates, setImportingCssTemplates] =
    useState<boolean>(false);

  const canCreate = hasPerm('can_write');
  const canEdit = hasPerm('can_write');
  const canDelete = hasPerm('can_write');
  const canExport = hasPerm('can_export');
  const canImport = hasPerm('can_write');

  const handleCssTemplatesImport = (message: string) => {
    refreshData();
    addSuccessToast(message);
  };

  const [templateCurrentlyDeleting, setTemplateCurrentlyDeleting] =
    useState<TemplateObject | null>(null);

  const handleTemplateDelete = ({ id, template_name }: TemplateObject) => {
    SupersetClient.delete({
      endpoint: `/api/v1/css_template/${id}`,
    }).then(
      () => {
        refreshData();
        setTemplateCurrentlyDeleting(null);
        addSuccessToast(t('Deleted: %s', template_name));
      },
      createErrorHandler(errMsg =>
        addDangerToast(
          t('There was an issue deleting %s: %s', template_name, errMsg),
        ),
      ),
    );
  };

  const handleBulkTemplateDelete = (templatesToDelete: TemplateObject[]) => {
    SupersetClient.delete({
      endpoint: `/api/v1/css_template/?q=${rison.encode(
        templatesToDelete.map(({ id }) => id),
      )}`,
    }).then(
      ({ json = {} }) => {
        refreshData();
        addSuccessToast(json.message);
      },
      createErrorHandler(errMsg =>
        addDangerToast(
          t('There was an issue deleting the selected templates: %s', errMsg),
        ),
      ),
    );
  };

  const handleBulkExport = (templatesToExport: TemplateObject[]) =>
    handleResourceExport(
      'css_template',
      templatesToExport.flatMap(({ id }) => (id === undefined ? [] : [id])),
      () => {},
    ).catch(() =>
      addDangerToast(t('There was an issue exporting the selected templates')),
    );

  const handleCssTemplateEdit = useCallback((cssTemplate: TemplateObject) => {
    setCurrentCssTemplate(cssTemplate);
    setCssTemplateModalOpen(true);
  }, []);

  const renderActionsCell = useCallback(
    ({ row }: { row: { original: TemplateObject } }) => (
      <CssTemplateActionsCell
        row={row}
        canEdit={canEdit}
        canExport={canExport}
        canDelete={canDelete}
        onEdit={handleCssTemplateEdit}
        onDelete={setTemplateCurrentlyDeleting}
        addDangerToast={addDangerToast}
      />
    ),
    [canEdit, canExport, canDelete, handleCssTemplateEdit, addDangerToast],
  );

  const initialSort = [{ id: 'template_name', desc: true }];
  const columns = useMemo<ListViewColumn<TemplateObject>[]>(
    () => [
      {
        accessor: 'template_name',
        Header: t('Name'),
        layout: 'title',
        id: 'template_name',
      },
      {
        Cell: CssTemplateModifiedCell,
        Header: t('Last modified'),
        accessor: 'changed_on_delta_humanized',
        layout: 'dateRelative',
        disableSortBy: true,
        id: 'changed_on_delta_humanized',
      },
      {
        Cell: renderActionsCell,
        Header: t('Actions'),
        id: 'actions',
        disableSortBy: true,
        hidden: !canEdit && !canDelete && !canExport,
        layout: 'actions',
      },
      {
        accessor: QueryObjectColumns.ChangedBy,
        hidden: true,
        id: QueryObjectColumns.ChangedBy,
      },
    ],
    [canEdit, canDelete, canExport, renderActionsCell],
  );

  const menuData: SubMenuProps = {
    name: t('CSS templates'),
  };

  const subMenuButtons: SubMenuProps['buttons'] = [];

  if (canImport) {
    subMenuButtons.push({
      name: (
        <Tooltip
          id="import-tooltip"
          title={t('Import CSS templates')}
          placement="bottomRight"
        >
          <Icons.Import
            iconSize="l"
            data-test="import-button"
            aria-label={t('Import CSS templates')}
          />
        </Tooltip>
      ),
      buttonStyle: 'link',
      onClick: () => setImportingCssTemplates(true),
    });
  }

  if (canDelete || canExport) {
    subMenuButtons.push({
      name: t('Bulk select'),
      onClick: toggleBulkSelect,
      buttonStyle: 'secondary',
    });
  }

  if (canCreate) {
    subMenuButtons.push({
      name: t('CSS template'),
      buttonStyle: 'primary',
      icon: <Icons.PlusOutlined iconSize="m" />,
      onClick: () => {
        setCurrentCssTemplate(null);
        setCssTemplateModalOpen(true);
      },
    });
  }

  menuData.buttons = subMenuButtons;

  const filters: ListViewFilters = useMemo(
    () => [
      {
        Header: t('Name'),
        key: 'search',
        id: 'template_name',
        input: 'search',
        operator: FilterOperator.Contains,
      },
      {
        Header: t('Modified by'),
        key: 'changed_by',
        id: 'changed_by',
        input: 'select',
        operator: FilterOperator.RelationOneMany,
        unfilteredLabel: t('All'),
        fetchSelects: createFetchRelated(
          'css_template',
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
    [],
  );

  return (
    <>
      <SubMenu {...menuData} />
      <CssTemplateModal
        addDangerToast={addDangerToast}
        cssTemplate={currentCssTemplate}
        onCssTemplateAdd={() => refreshData()}
        onHide={() => setCssTemplateModalOpen(false)}
        show={cssTemplateModalOpen}
      />
      <CssTemplateImportModal
        onCssTemplatesImport={handleCssTemplatesImport}
        onError={addDangerToast}
        onHide={() => setImportingCssTemplates(false)}
        show={importingCssTemplates}
      />
      {templateCurrentlyDeleting && (
        <DeleteModal
          description={t('This action will permanently delete the template.')}
          onConfirm={() => {
            if (templateCurrentlyDeleting) {
              handleTemplateDelete(templateCurrentlyDeleting);
            }
          }}
          onHide={() => setTemplateCurrentlyDeleting(null)}
          open
          title={t('Delete Template?')}
        />
      )}
      <ConfirmStatusChange
        title={t('Please confirm')}
        description={t(
          'Are you sure you want to delete the selected templates?',
        )}
        onConfirm={handleBulkTemplateDelete}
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
              onSelect: handleBulkExport,
            });
          }

          return (
            <ListView<TemplateObject>
              className="css-templates-list-view"
              columns={columns}
              count={templatesCount}
              data={templates}
              fetchData={fetchData}
              filters={filters}
              initialSort={initialSort}
              loading={loading}
              pageSize={PAGE_SIZE}
              bulkActions={bulkActions}
              bulkSelectEnabled={bulkSelectEnabled}
              disableBulkSelect={toggleBulkSelect}
              addDangerToast={addDangerToast}
              addSuccessToast={addSuccessToast}
              refreshData={refreshData}
            />
          );
        }}
      </ConfirmStatusChange>
    </>
  );
}

export default withToasts(CssTemplatesList);
