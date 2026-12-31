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
import { t, tn } from '@apache-superset/core/translation';
import { SupersetClient, getClientErrorObject } from '@superset-ui/core';
import { useListViewResource } from 'src/views/CRUD/hooks';
import RoleListAddModal from 'src/features/roles/RoleListAddModal';
import RoleListEditModal from 'src/features/roles/RoleListEditModal';
import RoleListDuplicateModal from 'src/features/roles/RoleListDuplicateModal';
import RoleListImportModal from 'src/features/roles/RoleListImportModal';
import withToasts from 'src/components/MessageToasts/withToasts';
import SubMenu, { SubMenuProps } from 'src/features/home/SubMenu';
import { ConfirmStatusChange, DeleteModal } from '@superset-ui/core/components';
import {
  ListView,
  type ListViewColumn,
  ListViewFilterOperator as FilterOperator,
  ListViewActionsBar,
  type ListViewProps,
  type ListViewActionProps,
  type ListViewFilters,
} from 'src/components';
import { RolesExportResponse, UserObject } from 'src/features/roles/types';
import { isUserAdmin } from 'src/dashboard/util/permissionUtils';
import { Icons } from '@superset-ui/core/components/Icons';
import { fetchUserOptions } from 'src/features/groups/utils';
import { downloadBlob } from 'src/utils/export';
import { getRefusalMessage } from 'src/features/users/utils';
import {
  exportRoles,
  fetchGroupOptions,
  fetchPermissionOptions,
} from 'src/features/roles/utils';
import { WIDER_DROPDOWN_WIDTH } from 'src/components/ListView/utils';

const PAGE_SIZE = 25;

interface RolesListProps {
  addDangerToast: (msg: string) => void;
  addSuccessToast: (msg: string) => void;
  user: {
    userId: string | number;
    firstName: string;
    lastName: string;
    roles: object;
  };
}

export type RoleObject = {
  id: number;
  name: string;
  permission_ids: number[];
  users?: Array<UserObject>;
  user_ids: number[];
  group_ids: number[];
};

enum ModalType {
  ADD = 'add',
  EDIT = 'edit',
  DUPLICATE = 'duplicate',
  IMPORT = 'import',
}

// Defined at module scope so the cells keep a stable component type across
// renders; nested definitions would remount the cells on every render
// (see #45312).
function RoleNameCell({
  row: {
    original: { name },
  },
}: {
  row: { original: RoleObject };
}) {
  return <span>{name}</span>;
}

function RoleActionsCell({
  role,
  isAdmin,
  onEdit,
  onDuplicate,
  onDelete,
}: {
  role: RoleObject;
  isAdmin: boolean;
  onEdit: (role: RoleObject) => void;
  onDuplicate: (role: RoleObject) => void;
  onDelete: (role: RoleObject) => void;
}) {
  const actions = isAdmin
    ? [
        {
          label: 'role-list-edit-action',
          tooltip: t('Edit role'),
          placement: 'bottom',
          icon: 'EditOutlined',
          onClick: () => onEdit(role),
        },
        {
          label: 'role-list-duplicate-action',
          tooltip: t('Duplicate role'),
          placement: 'bottom',
          icon: 'CopyOutlined',
          onClick: () => onDuplicate(role),
        },
        {
          label: 'role-list-delete-action',
          tooltip: t('Delete role'),
          placement: 'bottom',
          icon: 'DeleteOutlined',
          onClick: () => onDelete(role),
        },
      ]
    : [];

  return <ListViewActionsBar actions={actions as ListViewActionProps[]} />;
}

function RolesList({ addDangerToast, addSuccessToast, user }: RolesListProps) {
  const {
    state: {
      loading,
      resourceCount: rolesCount,
      resourceCollection: roles,
      bulkSelectEnabled,
    },
    fetchData,
    refreshData,
    toggleBulkSelect,
  } = useListViewResource<RoleObject>(
    'security/roles/search',
    t('Role'),
    addDangerToast,
    false,
  );
  const [modalState, setModalState] = useState({
    edit: false,
    add: false,
    duplicate: false,
    import: false,
  });
  const openModal = useCallback(
    (type: ModalType) => setModalState(prev => ({ ...prev, [type]: true })),
    [],
  );
  const closeModal = (type: ModalType) =>
    setModalState(prev => ({ ...prev, [type]: false }));

  const [currentRole, setCurrentRole] = useState<RoleObject | null>(null);
  const [roleCurrentlyDeleting, setRoleCurrentlyDeleting] =
    useState<RoleObject | null>(null);

  const isAdmin = useMemo(() => isUserAdmin(user), [user]);

  const handleRoleDelete = async ({ id, name }: RoleObject) => {
    try {
      await SupersetClient.delete({
        endpoint: `/api/v1/security/roles/${id}`,
      });

      refreshData();
      setRoleCurrentlyDeleting(null);
      addSuccessToast(t('Deleted role: %s', name));
    } catch (error) {
      const refusal = await getRefusalMessage(error);
      addDangerToast(
        refusal
          ? t('There was an issue deleting %s: %s', name, refusal)
          : t('There was an issue deleting %s', name),
      );
    }
  };

  const handleExport = async (rolesToExport: RoleObject[] = []) => {
    try {
      const { json } = await exportRoles(rolesToExport.map(role => role.id));
      const exportedRoles = (json as RolesExportResponse | undefined)?.result;
      // A success status with an unexpected body would otherwise save an
      // empty file while reporting success.
      if (!Array.isArray(exportedRoles)) {
        throw new Error(t('Invalid response from the server'));
      }
      const [timestamp] = new Date()
        .toISOString()
        .replace(/[-:]/g, '')
        .split('.');
      downloadBlob(
        new Blob([JSON.stringify(exportedRoles, null, 2)], {
          type: 'application/json',
        }),
        `roles_export_${timestamp}.json`,
      );
      addSuccessToast(
        tn(
          'Exported %s role(s)',
          'Exported %s role(s)',
          exportedRoles.length,
          exportedRoles.length,
        ),
      );
    } catch (error) {
      // A 403 here usually means can_export_roles has not been registered yet
      // (`superset init`), so surface the server's message.
      const { error: errorMessage } = await getClientErrorObject(error);
      addDangerToast(t('There was an issue exporting roles: %s', errorMessage));
    }
  };

  const handleBulkRolesDelete = async (rolesToDelete: RoleObject[]) => {
    const deletedRoleNames: string[] = [];

    await Promise.all(
      rolesToDelete.map(async role => {
        try {
          await SupersetClient.delete({
            endpoint: `api/v1/security/roles/${role.id}`,
          });

          deletedRoleNames.push(role.name);
        } catch (error) {
          const refusal = await getRefusalMessage(error);
          addDangerToast(
            refusal
              ? t('There was an issue deleting %s: %s', role.name, refusal)
              : t('Error deleting %s', role.name),
          );
        }
      }),
    );

    if (deletedRoleNames.length > 0) {
      addSuccessToast(t('Deleted roles: %s', deletedRoleNames.join(', ')));
    }

    refreshData();
  };

  const initialSort = [{ id: 'name', desc: true }];

  const handleEditRole = useCallback(
    (role: RoleObject) => {
      setCurrentRole(role);
      openModal(ModalType.EDIT);
    },
    [openModal],
  );
  const handleDuplicateRole = useCallback(
    (role: RoleObject) => {
      setCurrentRole(role);
      openModal(ModalType.DUPLICATE);
    },
    [openModal],
  );

  // Stable across renders so the actions cell is not recreated (see #45312).
  const renderActionsCell = useCallback(
    ({ row: { original } }: { row: { original: RoleObject } }) => (
      <RoleActionsCell
        role={original}
        isAdmin={isAdmin}
        onEdit={handleEditRole}
        onDuplicate={handleDuplicateRole}
        onDelete={setRoleCurrentlyDeleting}
      />
    ),
    [isAdmin, handleEditRole, handleDuplicateRole],
  );

  const columns = useMemo<ListViewColumn<RoleObject>[]>(
    () => [
      {
        accessor: 'name',
        id: 'name',
        Header: t('Name'),
        layout: 'title',
        Cell: RoleNameCell,
      },
      {
        accessor: 'user_ids',
        id: 'user_ids',
        Header: t('Users'),
        layout: 'tags',
        hidden: true,
        Cell: ({ row: { original } }: any) => original.user_ids.join(', '),
      },
      {
        accessor: 'group_ids',
        id: 'group_ids',
        Header: t('Groups'),
        layout: 'tags',
        hidden: true,
        Cell: ({ row: { original } }: any) => original.group_ids.join(', '),
      },
      {
        accessor: 'permission_ids',
        id: 'permission_ids',
        Header: t('Permissions'),
        layout: 'tags',
        hidden: true,
        Cell: ({ row: { original } }: any) =>
          original.permission_ids.join(', '),
      },
      {
        Cell: renderActionsCell,
        Header: t('Actions'),
        id: 'actions',
        disableSortBy: true,
        hidden: !isAdmin,
        layout: 'actions',
      },
    ],
    [isAdmin, renderActionsCell],
  );

  const subMenuButtons: SubMenuProps['buttons'] = [];

  if (isAdmin) {
    subMenuButtons.push(
      {
        name: t('Bulk select'),
        onClick: toggleBulkSelect,
        buttonStyle: 'secondary',
      },
      {
        icon: <Icons.UploadOutlined iconSize="m" />,
        name: t('Import'),
        buttonStyle: 'secondary',
        onClick: () => {
          openModal(ModalType.IMPORT);
        },
        'data-test': 'import-roles-button',
      },
      {
        icon: <Icons.DownloadOutlined iconSize="m" />,
        name: t('Export all'),
        buttonStyle: 'secondary',
        onClick: () => handleExport(),
        'data-test': 'export-all-roles-button',
      },
      {
        icon: <Icons.PlusOutlined iconSize="m" />,
        name: t('Role'),
        buttonStyle: 'primary',
        onClick: () => {
          openModal(ModalType.ADD);
        },
        'data-test': 'add-role-button',
      },
    );
  }

  const filters: ListViewFilters = useMemo(
    () => [
      {
        Header: t('Name'),
        key: 'name',
        id: 'name',
        input: 'search',
        operator: FilterOperator.Contains,
        inputName: 'role_list_search',
      },
      {
        Header: t('Users'),
        key: 'user_ids',
        id: 'user_ids',
        input: 'select',
        operator: FilterOperator.RelationOneMany,
        unfilteredLabel: t('All'),
        fetchSelects: async (filterValue, page, pageSize) =>
          fetchUserOptions(filterValue, page, pageSize, addDangerToast),
        popupStyle: { minWidth: WIDER_DROPDOWN_WIDTH },
      },
      {
        Header: t('Permissions'),
        key: 'permission_ids',
        id: 'permission_ids',
        input: 'select',
        operator: FilterOperator.RelationOneMany,
        unfilteredLabel: t('All'),
        fetchSelects: async (filterValue, page, pageSize) =>
          fetchPermissionOptions(filterValue, page, pageSize, addDangerToast),
        popupStyle: { minWidth: WIDER_DROPDOWN_WIDTH },
      },
      {
        Header: t('Groups'),
        key: 'group_ids',
        id: 'group_ids',
        input: 'select',
        operator: FilterOperator.RelationOneMany,
        unfilteredLabel: t('All'),
        fetchSelects: async (filterValue, page, pageSize) =>
          fetchGroupOptions(filterValue, page, pageSize, addDangerToast),
        popupStyle: { minWidth: WIDER_DROPDOWN_WIDTH },
      },
    ],
    [addDangerToast],
  );

  const emptyState = {
    title: t('No roles yet'),
    image: 'filter-results.svg',
    ...(isAdmin && {
      buttonAction: () => {
        openModal(ModalType.ADD);
      },
      buttonText: (
        <>
          <Icons.PlusOutlined iconSize="m" />
          {t('Role')}
        </>
      ),
    }),
  };

  return (
    <>
      <SubMenu name={t('List Roles')} buttons={subMenuButtons} />
      <RoleListAddModal
        onHide={() => closeModal(ModalType.ADD)}
        show={modalState.add}
        onSave={() => {
          refreshData();
          closeModal(ModalType.ADD);
        }}
      />
      <RoleListImportModal
        onHide={() => closeModal(ModalType.IMPORT)}
        show={modalState.import}
        onSave={refreshData}
      />
      {modalState.edit && currentRole && (
        <RoleListEditModal
          role={currentRole}
          show={modalState.edit}
          onHide={() => closeModal(ModalType.EDIT)}
          onSave={() => {
            refreshData();
            closeModal(ModalType.EDIT);
          }}
        />
      )}
      {modalState.duplicate && currentRole && (
        <RoleListDuplicateModal
          role={currentRole}
          show={modalState.duplicate}
          onHide={() => closeModal(ModalType.DUPLICATE)}
          onSave={() => {
            refreshData();
            closeModal(ModalType.DUPLICATE);
          }}
        />
      )}
      {roleCurrentlyDeleting && (
        <DeleteModal
          description={t('This action will permanently delete the role.')}
          onConfirm={() => {
            if (roleCurrentlyDeleting) {
              handleRoleDelete(roleCurrentlyDeleting);
            }
          }}
          onHide={() => setRoleCurrentlyDeleting(null)}
          open
          title={t('Delete Role?')}
        />
      )}
      <ConfirmStatusChange
        title={t('Please confirm')}
        description={t('Are you sure you want to delete the selected roles?')}
        onConfirm={handleBulkRolesDelete}
      >
        {confirmDelete => {
          const bulkActions: ListViewProps['bulkActions'] = isAdmin
            ? [
                {
                  key: 'export',
                  name: t('Export'),
                  onSelect: handleExport,
                  type: 'secondary',
                },
                {
                  key: 'delete',
                  name: t('Delete'),
                  onSelect: confirmDelete,
                  type: 'danger',
                },
              ]
            : [];

          return (
            <ListView<RoleObject>
              className="role-list-view"
              columns={columns}
              count={rolesCount}
              data={roles}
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

export default withToasts(RolesList);
