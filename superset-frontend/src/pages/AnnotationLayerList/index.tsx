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
import rison from 'rison';
import { t } from '@apache-superset/core/translation';
import { SupersetClient } from '@superset-ui/core';
import { Link, useHistory } from 'react-router-dom';
import { useListViewResource } from 'src/views/CRUD/hooks';
import { createFetchRelated, createErrorHandler } from 'src/views/CRUD/utils';
import withToasts from 'src/components/MessageToasts/withToasts';
import SubMenu, { SubMenuProps } from 'src/features/home/SubMenu';
import { Typography } from '@superset-ui/core/components/Typography';

import { DeleteModal, ConfirmStatusChange } from '@superset-ui/core/components';
import {
  ModifiedInfo,
  ListView,
  type ListViewColumn,
  ListViewFilterOperator as FilterOperator,
  ListViewActionsBar,
  type ListViewActionProps,
  type ListViewProps,
  type ListViewFilters,
} from 'src/components';
import AnnotationLayerModal from 'src/features/annotationLayers/AnnotationLayerModal';
import { AnnotationLayerObject } from 'src/features/annotationLayers/types';
import { QueryObjectColumns } from 'src/views/CRUD/types';
import { Icons } from '@superset-ui/core/components/Icons';
import { ensureAppRoot, navigateTo } from 'src/utils/navigationUtils';
import { WIDER_DROPDOWN_WIDTH } from 'src/components/ListView/utils';

const PAGE_SIZE = 25;

// Defined at module scope so the cells keep a stable component type across
// renders; nested definitions would remount the cells on every render
// (see #45312).
function AnnotationLayerNameCell({
  row: {
    original: { id, name },
  },
}: {
  row: { original: AnnotationLayerObject };
}) {
  let hasHistory = true;

  try {
    useHistory();
  } catch (err) {
    // If error is thrown, we know not to use <Link> in render
    hasHistory = false;
  }

  if (hasHistory) {
    return <Link to={`/annotationlayer/${id}/annotation`}>{name}</Link>;
  }

  return (
    <Typography.Link href={ensureAppRoot(`/annotationlayer/${id}/annotation`)}>
      {name}
    </Typography.Link>
  );
}

function AnnotationLayerModifiedCell({
  row: {
    original: { changed_on_delta_humanized: changedOn, changed_by: changedBy },
  },
}: {
  row: { original: AnnotationLayerObject };
}) {
  return <ModifiedInfo date={changedOn ?? ''} user={changedBy} />;
}

function AnnotationLayerActionsCell({
  layer,
  canEdit,
  canDelete,
  onEdit,
  onDelete,
}: {
  layer: AnnotationLayerObject;
  canEdit: boolean;
  canDelete: boolean;
  onEdit: (layer: AnnotationLayerObject) => void;
  onDelete: (layer: AnnotationLayerObject) => void;
}) {
  const actions = [
    canEdit
      ? {
          label: 'edit-action',
          tooltip: t('Edit template'),
          placement: 'bottom',
          icon: 'EditOutlined',
          onClick: () => onEdit(layer),
        }
      : null,
    canDelete
      ? {
          label: 'delete-action',
          tooltip: t('Delete template'),
          placement: 'bottom',
          icon: 'DeleteOutlined',
          onClick: () => onDelete(layer),
        }
      : null,
  ].filter(item => !!item);

  return <ListViewActionsBar actions={actions as ListViewActionProps[]} />;
}

interface AnnotationLayersListProps {
  addDangerToast: (msg: string) => void;
  addSuccessToast: (msg: string) => void;
  user: {
    userId: string | number;
    firstName: string;
    lastName: string;
  };
}

function AnnotationLayersList({
  addDangerToast,
  addSuccessToast,
  user,
}: AnnotationLayersListProps) {
  // Probe like the name cell: this list can render outside a Router, where
  // useHistory throws; onLayerAdd falls back to navigateTo there.
  let history: ReturnType<typeof useHistory> | null = null;

  try {
    history = useHistory();
  } catch (err) {
    history = null;
  }

  const {
    state: {
      loading,
      resourceCount: layersCount,
      resourceCollection: layers,
      bulkSelectEnabled,
    },
    hasPerm,
    fetchData,
    refreshData,
    toggleBulkSelect,
  } = useListViewResource<AnnotationLayerObject>(
    'annotation_layer',
    t('Annotation layers'),
    addDangerToast,
  );

  const [annotationLayerModalOpen, setAnnotationLayerModalOpen] =
    useState<boolean>(false);
  const [currentAnnotationLayer, setCurrentAnnotationLayer] =
    useState<AnnotationLayerObject | null>(null);

  const [layerCurrentlyDeleting, setLayerCurrentlyDeleting] =
    useState<AnnotationLayerObject | null>(null);

  const handleLayerDelete = ({ id, name }: AnnotationLayerObject) => {
    SupersetClient.delete({
      endpoint: `/api/v1/annotation_layer/${id}`,
    }).then(
      () => {
        refreshData();
        setLayerCurrentlyDeleting(null);
        addSuccessToast(t('Deleted: %s', name));
      },
      createErrorHandler(errMsg =>
        addDangerToast(t('There was an issue deleting %s: %s', name, errMsg)),
      ),
    );
  };

  const handleBulkLayerDelete = (layersToDelete: AnnotationLayerObject[]) => {
    SupersetClient.delete({
      endpoint: `/api/v1/annotation_layer/?q=${rison.encode(
        layersToDelete.map(({ id }) => id),
      )}`,
    }).then(
      ({ json = {} }) => {
        refreshData();
        addSuccessToast(json.message);
      },
      createErrorHandler(errMsg =>
        addDangerToast(
          t('There was an issue deleting the selected layers: %s', errMsg),
        ),
      ),
    );
  };

  const canCreate = hasPerm('can_write');
  const canEdit = hasPerm('can_write');
  const canDelete = hasPerm('can_write');

  const handleAnnotationLayerEdit = useCallback(
    (layer: AnnotationLayerObject | null) => {
      setCurrentAnnotationLayer(layer);
      setAnnotationLayerModalOpen(true);
    },
    [],
  );

  // Stable across renders so the actions cell is not recreated (see #45312).
  const renderActionsCell = useCallback(
    ({ row: { original } }: { row: { original: AnnotationLayerObject } }) => (
      <AnnotationLayerActionsCell
        layer={original}
        canEdit={canEdit}
        canDelete={canDelete}
        onEdit={handleAnnotationLayerEdit}
        onDelete={setLayerCurrentlyDeleting}
      />
    ),
    [canEdit, canDelete, handleAnnotationLayerEdit],
  );

  const initialSort = [{ id: 'name', desc: true }];
  const columns = useMemo<ListViewColumn<AnnotationLayerObject>[]>(
    () => [
      {
        accessor: 'name',
        Header: t('Name'),
        Cell: AnnotationLayerNameCell,
        layout: 'title',
        id: 'name',
      },
      {
        accessor: 'descr',
        Header: t('Description'),
        layout: 'longtext',
        id: 'descr',
      },
      {
        Cell: AnnotationLayerModifiedCell,
        Header: t('Last modified'),
        accessor: 'changed_on',
        layout: 'dateRelative',
        id: 'changed_on',
      },
      {
        Cell: renderActionsCell,
        Header: t('Actions'),
        id: 'actions',
        disableSortBy: true,
        hidden: !canEdit && !canDelete,
        layout: 'actions',
      },
      {
        accessor: QueryObjectColumns.ChangedBy,
        hidden: true,
        id: QueryObjectColumns.ChangedBy,
      },
    ],
    [canEdit, canDelete, renderActionsCell],
  );

  const subMenuButtons: SubMenuProps['buttons'] = [];

  if (canDelete) {
    subMenuButtons.push({
      name: t('Bulk select'),
      onClick: toggleBulkSelect,
      buttonStyle: 'secondary',
    });
  }

  if (canCreate) {
    subMenuButtons.push({
      icon: <Icons.PlusOutlined iconSize="m" />,
      name: t('Annotation layer'),
      buttonStyle: 'primary',
      onClick: () => {
        handleAnnotationLayerEdit(null);
      },
    });
  }

  const filters: ListViewFilters = useMemo(
    () => [
      {
        Header: t('Name'),
        key: 'search',
        id: 'name',
        input: 'search',
        operator: FilterOperator.Contains,
        inputName: 'annotation_layer_list_search',
      },
      {
        Header: t('Changed by'),
        key: 'changed_by',
        id: 'changed_by',
        input: 'select',
        operator: FilterOperator.RelationOneMany,
        unfilteredLabel: t('All'),
        fetchSelects: createFetchRelated(
          'annotation_layer',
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

  const emptyState = {
    title: t('No annotation layers yet'),
    image: 'filter-results.svg',
    buttonAction: () => handleAnnotationLayerEdit(null),
    buttonText: t('Annotation layer'),
    buttonIcon: <Icons.PlusOutlined iconSize="m" />,
  };

  const onLayerAdd = (id: number) => {
    const path = `/annotationlayer/${id}/annotation`;

    if (history) {
      history.push(path);
    } else {
      navigateTo(path);
    }
  };

  const onModalHide = () => {
    refreshData();
    setAnnotationLayerModalOpen(false);
  };

  return (
    <>
      <SubMenu name={t('Annotation layers')} buttons={subMenuButtons} />
      <AnnotationLayerModal
        addDangerToast={addDangerToast}
        layer={currentAnnotationLayer}
        onLayerAdd={onLayerAdd}
        onHide={onModalHide}
        show={annotationLayerModalOpen}
      />
      {layerCurrentlyDeleting && (
        <DeleteModal
          description={t('This action will permanently delete the layer.')}
          onConfirm={() => {
            if (layerCurrentlyDeleting) {
              handleLayerDelete(layerCurrentlyDeleting);
            }
          }}
          onHide={() => setLayerCurrentlyDeleting(null)}
          open
          title={t('Delete Layer?')}
        />
      )}
      <ConfirmStatusChange
        title={t('Please confirm')}
        description={t('Are you sure you want to delete the selected layers?')}
        onConfirm={handleBulkLayerDelete}
      >
        {confirmDelete => {
          const bulkActions: ListViewProps['bulkActions'] = canDelete
            ? [
                {
                  key: 'delete',
                  name: t('Delete'),
                  onSelect: confirmDelete,
                  type: 'danger',
                },
              ]
            : [];

          return (
            <ListView<AnnotationLayerObject>
              className="annotation-layers-list-view"
              columns={columns}
              count={layersCount}
              data={layers}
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
              emptyState={emptyState}
              refreshData={refreshData}
            />
          );
        }}
      </ConfirmStatusChange>
    </>
  );
}

export default withToasts(AnnotationLayersList);
