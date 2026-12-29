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
import { useCallback, useMemo, useRef, useState } from 'react';
import { Link, useHistory } from 'react-router-dom';
import { t } from '@apache-superset/core/translation';
import { styled } from '@apache-superset/core/theme';
import { SupersetClient } from '@superset-ui/core';
import rison from 'rison';
import { useListViewResource } from 'src/views/CRUD/hooks';
import { createErrorHandler, createFetchRelated } from 'src/views/CRUD/utils';
import withToasts from 'src/components/MessageToasts/withToasts';
import SubMenu, { SubMenuProps } from 'src/features/home/SubMenu';
import { SubjectPile } from 'src/features/subjects/SubjectPile';
import {
  CertifiedBadge,
  ConfirmStatusChange,
  DeleteModal,
  Input,
  Modal,
} from '@superset-ui/core/components';
import { Icons } from '@superset-ui/core/components/Icons';
import {
  ListView,
  ListViewActionsBar,
  ListViewFilterOperator as FilterOperator,
  ModifiedInfo,
  type ListViewActionProps,
  type ListViewColumn,
  type ListViewFilters,
  type ListViewProps,
} from 'src/components';
import { QueryObjectColumns } from 'src/views/CRUD/types';
import { CanvasObject } from 'src/features/canvas/types';
import CanvasShareModal from 'src/features/canvas/CanvasShareModal';

const PAGE_SIZE = 25;

/** Row actions stay visible, so Delete can be found without hovering. */
const VisibleActions = styled.div`
  && .actions {
    opacity: 1;
  }
`;

// Defined at module scope so the cells keep a stable component type across
// renders; nested definitions would remount the cells on every render
// (see #45312).
function CanvasTitleCell({
  row: {
    original: {
      url,
      title,
      certified_by: certifiedBy,
      certification_details: certificationDetails,
    },
  },
}: any) {
  return (
    <Link to={url}>
      {certifiedBy && (
        <>
          <CertifiedBadge
            certifiedBy={certifiedBy}
            details={certificationDetails}
          />{' '}
        </>
      )}
      {title}
    </Link>
  );
}

function CanvasEditorsCell({
  row: {
    original: { editors = [] },
  },
}: any) {
  return <SubjectPile subjects={editors} />;
}

function CanvasModifiedCell({
  row: {
    original: { changed_on_delta_humanized: changedOn, changed_by: changedBy },
  },
}: any) {
  return <ModifiedInfo date={changedOn} user={changedBy} />;
}

function CanvasActionsCell({
  canvas: original,
  duplicating,
  onDuplicate,
  onShare,
  onDelete,
}: {
  canvas: CanvasObject;
  duplicating: boolean;
  onDuplicate: (canvas: CanvasObject) => void;
  onShare: (canvas: CanvasObject) => void;
  onDelete: (canvas: CanvasObject) => void;
}) {
  // Duplicating only reads this canvas and creates the caller's own copy, so
  // it is offered to viewers too (the column itself needs can_write). Share
  // and Delete change the canvas, so they're offered on the terms its page
  // offers Share: the row says whether this user may change it.
  const actions: ListViewActionProps[] = [
    {
      label: 'duplicate-action',
      tooltip: t('Duplicate canvas'),
      placement: 'bottom',
      icon: 'CopyOutlined',
      // One copy per click: disabled while its request is in flight.
      disabled: duplicating,
      onClick: () => onDuplicate(original),
    },
  ];
  if (original.can_edit) {
    actions.push(
      {
        label: 'share-action',
        tooltip: t('Share canvas'),
        placement: 'bottom',
        icon: 'UserOutlined',
        onClick: () => onShare(original),
      },
      {
        label: 'delete-action',
        tooltip: t('Delete canvas'),
        placement: 'bottom',
        icon: 'DeleteOutlined',
        onClick: () => onDelete(original),
      },
    );
  }
  return (
    <VisibleActions>
      <ListViewActionsBar actions={actions} />
    </VisibleActions>
  );
}

interface CanvasListProps {
  addDangerToast: (msg: string) => void;
  addSuccessToast: (msg: string) => void;
  user: {
    userId: string | number;
    firstName: string;
    lastName: string;
  };
}

function CanvasList({
  addDangerToast,
  addSuccessToast,
  user,
}: CanvasListProps) {
  const history = useHistory();
  const {
    state: {
      loading,
      resourceCount: canvasCount,
      resourceCollection: canvases,
      bulkSelectEnabled,
    },
    hasPerm,
    fetchData,
    refreshData,
    toggleBulkSelect,
  } = useListViewResource<CanvasObject>(
    'canvas',
    t('canvases'),
    addDangerToast,
    true,
    [],
    undefined,
    true,
    undefined,
    true,
  );
  const [canvasDeleting, setCanvasDeleting] = useState<CanvasObject | null>(
    null,
  );
  const [canvasSharing, setCanvasSharing] = useState<CanvasObject | null>(null);
  const canWrite = hasPerm('can_write');

  // `undefined` while the name modal is closed.
  const [newTitle, setNewTitle] = useState<string>();

  const [creating, setCreating] = useState(false);
  // Bumped on every create and every close, so a response only acts if its
  // modal is still the one open, and a second submit is dropped while one runs.
  const createRequestRef = useRef(0);
  const createInFlightRef = useRef(false);

  const closeNewCanvasModal = () => {
    createRequestRef.current += 1;
    createInFlightRef.current = false;
    setCreating(false);
    setNewTitle(undefined);
  };

  const createCanvas = () => {
    if (createInFlightRef.current) return;
    createInFlightRef.current = true;
    setCreating(true);
    createRequestRef.current += 1;
    const request = createRequestRef.current;
    SupersetClient.post({
      endpoint: '/api/v1/canvas/',
      jsonPayload: { title: newTitle?.trim() || t('Untitled canvas') },
    }).then(
      ({ json }) => {
        if (request !== createRequestRef.current) {
          refreshData();
          return;
        }
        history.push(`/canvas/${json.id}/`);
      },
      createErrorHandler(errMsg => {
        if (request !== createRequestRef.current) return;
        createInFlightRef.current = false;
        setCreating(false);
        addDangerToast(t('There was an issue creating the canvas: %s', errMsg));
      }),
    );
  };

  // Canvases with a duplicate request in flight, by id: the row action
  // is disabled for them, and the ref drops a second click that lands
  // before the disabled state renders.
  const [duplicatingIds, setDuplicatingIds] = useState<ReadonlySet<number>>(
    new Set(),
  );
  const duplicatingRef = useRef<Set<number>>(new Set());

  const duplicateCanvas = useCallback(
    ({ id, title }: CanvasObject) => {
      if (duplicatingRef.current.has(id)) return;
      duplicatingRef.current.add(id);
      setDuplicatingIds(new Set(duplicatingRef.current));
      const settle = () => {
        duplicatingRef.current.delete(id);
        setDuplicatingIds(new Set(duplicatingRef.current));
      };
      SupersetClient.post({
        endpoint: `/api/v1/canvas/${id}/duplicate`,
        jsonPayload: {},
      }).then(
        ({ json }) => {
          settle();
          history.push(`/canvas/${json.id}/`);
        },
        createErrorHandler(errMsg => {
          settle();
          addDangerToast(
            t('There was an issue duplicating %s: %s', title, errMsg),
          );
        }),
      );
    },
    [history, addDangerToast],
  );

  const deleteCanvas = ({ id, title }: CanvasObject) => {
    SupersetClient.delete({ endpoint: `/api/v1/canvas/${id}` }).then(
      () => {
        refreshData();
        setCanvasDeleting(null);
        addSuccessToast(t('Deleted: %s', title));
      },
      createErrorHandler(errMsg =>
        addDangerToast(t('There was an issue deleting %s: %s', title, errMsg)),
      ),
    );
  };

  const bulkDeleteCanvases = (toDelete: CanvasObject[]) => {
    SupersetClient.delete({
      endpoint: `/api/v1/canvas/?q=${rison.encode(toDelete.map(({ id }) => id))}`,
    }).then(
      ({ json = {} }) => {
        refreshData();
        addSuccessToast(json.message);
      },
      createErrorHandler(errMsg =>
        addDangerToast(
          t('There was an issue deleting the selected canvases: %s', errMsg),
        ),
      ),
    );
  };

  const renderActionsCell = useCallback(
    ({ row: { original } }: any) => (
      <CanvasActionsCell
        canvas={original}
        duplicating={duplicatingIds.has(original.id)}
        onDuplicate={duplicateCanvas}
        onShare={setCanvasSharing}
        onDelete={setCanvasDeleting}
      />
    ),
    [duplicateCanvas, duplicatingIds],
  );

  const initialSort = [{ id: 'changed_on', desc: true }];
  const columns = useMemo<ListViewColumn<CanvasObject>[]>(
    () => [
      {
        Cell: CanvasTitleCell,
        Header: t('Title'),
        accessor: 'title',
        layout: 'title',
        id: 'title',
      },
      {
        Cell: CanvasEditorsCell,
        Header: t('Editors'),
        accessor: 'editors',
        disableSortBy: true,
        layout: 'people',
        id: 'editors',
      },
      {
        Cell: CanvasModifiedCell,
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
        hidden: !canWrite,
        layout: 'actions',
      },
      {
        accessor: QueryObjectColumns.ChangedBy,
        hidden: true,
        id: QueryObjectColumns.ChangedBy,
      },
    ],
    [canWrite, renderActionsCell],
  );

  const menuData: SubMenuProps = { name: t('Canvases') };
  const subMenuButtons: SubMenuProps['buttons'] = [];
  if (canWrite) {
    subMenuButtons.push(
      {
        name: t('Bulk select'),
        onClick: toggleBulkSelect,
        buttonStyle: 'secondary',
      },
      {
        name: t('Canvas'),
        buttonStyle: 'primary',
        icon: <Icons.PlusOutlined iconSize="m" />,
        onClick: () => setNewTitle(''),
      },
    );
  }
  menuData.buttons = subMenuButtons;

  const filters: ListViewFilters = useMemo(
    () => [
      {
        Header: t('Search'),
        key: 'search',
        id: 'title',
        input: 'search',
        operator: FilterOperator.CanvasAllText,
      },
      {
        Header: t('Modified by'),
        key: 'changed_by',
        id: 'changed_by',
        input: 'select',
        operator: FilterOperator.RelationOneMany,
        unfilteredLabel: t('All'),
        fetchSelects: createFetchRelated(
          'canvas',
          'changed_by',
          createErrorHandler(errMsg =>
            t('An error occurred while fetching modifiers: %s', errMsg),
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
      <Modal
        show={newTitle !== undefined}
        title={t('New canvas')}
        primaryButtonName={t('Create')}
        onHandledPrimaryAction={createCanvas}
        primaryButtonLoading={creating}
        onHide={closeNewCanvasModal}
        destroyOnHidden
        name="new-canvas"
      >
        <Input
          autoFocus
          aria-label={t('Canvas title')}
          data-test="new-canvas-title"
          placeholder={t('Untitled canvas')}
          value={newTitle ?? ''}
          onChange={event => setNewTitle(event.target.value)}
          onPressEnter={createCanvas}
          maxLength={500}
        />
      </Modal>
      {canvasDeleting && (
        <DeleteModal
          description={t(
            'This deletes the canvas for everyone. The widgets on it are not deleted.',
          )}
          onConfirm={() => deleteCanvas(canvasDeleting)}
          onHide={() => setCanvasDeleting(null)}
          open
          title={t('Delete canvas?')}
        />
      )}
      {canvasSharing && (
        <CanvasShareModal
          addDangerToast={addDangerToast}
          addSuccessToast={addSuccessToast}
          canvasId={canvasSharing.id}
          canvasTitle={canvasSharing.title}
          editors={canvasSharing.editors}
          viewers={canvasSharing.viewers}
          onHide={() => setCanvasSharing(null)}
          onSaved={refreshData}
          show
        />
      )}
      <ConfirmStatusChange
        title={t('Please confirm')}
        description={t(
          'Are you sure you want to delete the selected canvases?',
        )}
        onConfirm={bulkDeleteCanvases}
      >
        {confirmDelete => {
          const bulkActions: ListViewProps['bulkActions'] = canWrite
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
            <ListView<CanvasObject>
              className="canvas-list-view"
              columns={columns}
              count={canvasCount}
              data={canvases}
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

export default withToasts(CanvasList);
