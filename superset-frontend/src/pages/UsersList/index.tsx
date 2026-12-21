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

import { useCallback, useEffect, useMemo, useState } from 'react';
import { t } from '@apache-superset/core/translation';
import { getClientErrorObject } from '@superset-ui/core';
import { useListViewResource } from 'src/views/CRUD/hooks';
import SubMenu, { SubMenuProps } from 'src/features/home/SubMenu';
import { ActionsBar, ActionProps } from 'src/components/ListView/ActionsBar';
import {
  Tooltip,
  Icons,
  DeleteModal,
  ConfirmStatusChange,
  Modal,
} from '@superset-ui/core/components';
import {
  ListView,
  type ListViewColumn,
  ListViewProps,
  ListViewFilterOperator,
  ListViewFilters,
} from 'src/components';
import { isUserAdmin } from 'src/dashboard/util/permissionUtils';
import {
  UserListAddModal,
  UserListEditModal,
} from 'src/features/users/UserListModal';
import { useToasts } from 'src/components/MessageToasts/withToasts';
import {
  deleteUser,
  requestAdminPasswordReset,
} from 'src/features/users/utils';
import { fetchPaginatedData } from 'src/utils/fetchOptions';
import getBootstrapData from 'src/utils/getBootstrapData';
import type { UsersListProps, Group, Role, UserObject } from './types';

const PAGE_SIZE = 25;

// Flask-AppBuilder auth type for database-backed accounts, the only ones
// with local passwords that password recovery supports.
const AUTH_DB = 1;

enum ModalType {
  ADD = 'add',
  EDIT = 'edit',
}

const isActiveOptions = [
  {
    label: 'Yes',
    value: true,
  },
  {
    label: 'No',
    value: false,
  },
];

function UsersList({ user }: UsersListProps) {
  const { addDangerToast, addSuccessToast } = useToasts();
  const {
    state: {
      loading,
      resourceCount: usersCount,
      resourceCollection: users,
      bulkSelectEnabled,
    },
    fetchData,
    refreshData,
    toggleBulkSelect,
  } = useListViewResource<UserObject>(
    'security/users',
    t('User'),
    addDangerToast,
  );
  const [modalState, setModalState] = useState({
    edit: false,
    add: false,
  });
  const openModal = (type: ModalType) =>
    setModalState(prev => ({ ...prev, [type]: true }));
  const closeModal = (type: ModalType) =>
    setModalState(prev => ({ ...prev, [type]: false }));

  const [currentUser, setCurrentUser] = useState<UserObject | null>(null);
  const [userCurrentlyDeleting, setUserCurrentlyDeleting] =
    useState<UserObject | null>(null);
  const [userCurrentlyResetting, setUserCurrentlyResetting] =
    useState<UserObject | null>(null);
  // The user whose reset request is in flight, if any. Scoped to that user
  // so a slow request cannot close another user's dialog or lend it a
  // spinner when the admin cancels and opens a different one meanwhile.
  const [resettingUserId, setResettingUserId] = useState<number | null>(null);
  const [bulkDeleting, setBulkDeleting] = useState(false);
  const bootstrapData = getBootstrapData();
  const passwordRecoveryEnabled =
    bootstrapData.common.conf.AUTH_TYPE === AUTH_DB &&
    Boolean(bootstrapData.common.conf.PASSWORD_RECOVERY_ENABLED);
  const [loadingState, setLoadingState] = useState({
    roles: true,
    groups: true,
  });
  const [roles, setRoles] = useState<Role[]>([]);
  const [groups, setGroups] = useState<Group[]>([]);
  const loginCountStats = useMemo(() => {
    if (!users || users.length === 0) return { min: 0, max: 0 };

    const loginCounts = users.map(user => user.login_count ?? 0);
    return {
      min: Math.min(...loginCounts),
      max: Math.max(...loginCounts),
    };
  }, [users]);
  const failLoginCountStats = useMemo(() => {
    if (!users || users.length === 0) return { min: 0, max: 0 };

    const failLoginCounts = users.map(user => user.fail_login_count ?? 0);
    return {
      min: Math.min(...failLoginCounts),
      max: Math.max(...failLoginCounts),
    };
  }, [users]);

  const isAdmin = useMemo(() => isUserAdmin(user), [user]);

  const fetchRoles = useCallback(() => {
    fetchPaginatedData({
      endpoint: '/api/v1/security/roles/',
      setData: setRoles,
      setLoadingState,
      loadingKey: 'roles',
      addDangerToast,
      errorMessage: t('Error while fetching roles'),
    });
  }, [addDangerToast]);

  const fetchGroups = useCallback(() => {
    fetchPaginatedData({
      endpoint: '/api/v1/security/groups/',
      setData: setGroups,
      setLoadingState,
      loadingKey: 'groups',
      addDangerToast,
      errorMessage: t('Error while fetching groups'),
    });
  }, [addDangerToast]);

  useEffect(() => {
    fetchRoles();
  }, [fetchRoles]);

  useEffect(() => {
    fetchGroups();
  }, [fetchGroups]);

  const handleUserDelete = async ({ id, username }: UserObject) => {
    try {
      await deleteUser(id);
      refreshData();
      setUserCurrentlyDeleting(null);
      addSuccessToast(t('Deleted user: %s', username));
    } catch (error) {
      const { error: errMsg } = await getClientErrorObject(error);
      addDangerToast(t('There was an issue deleting %s: %s', username, errMsg));
    }
  };

  const handlePasswordReset = async ({ id, email }: UserObject) => {
    if (resettingUserId !== null) {
      return;
    }
    setResettingUserId(id);
    try {
      await requestAdminPasswordReset(id);
      // Close only the dialog this request was started from; the admin may
      // have cancelled it and opened another user's meanwhile.
      setUserCurrentlyResetting(current =>
        current?.id === id ? null : current,
      );
      addSuccessToast(t('Password reset email sent to %s', email));
    } catch (error) {
      let errorMessage = t(
        'There was an issue sending a password reset email to %s',
        email,
      );
      if (error instanceof Response) {
        const errorData = await getClientErrorObject(error).catch(() => null);
        const message = errorData?.message;
        if (typeof message === 'string' && message) {
          errorMessage = message;
        }
      }
      addDangerToast(errorMessage);
    } finally {
      setResettingUserId(current => (current === id ? null : current));
    }
  };

  const handleBulkUsersDelete = async (usersToDelete: UserObject[]) => {
    const deletedUserNames: string[] = [];

    // One at a time: deletes of users who reference each other lock the same
    // rows in opposite order when they run in parallel. The list stays in its
    // loading state until the last one is done.
    setBulkDeleting(true);
    try {
      for (const user of usersToDelete) {
        try {
          // eslint-disable-next-line no-await-in-loop
          await deleteUser(user.id);
          deletedUserNames.push(user.username);
        } catch (error) {
          // eslint-disable-next-line no-await-in-loop
          const { error: errMsg } = await getClientErrorObject(error);
          addDangerToast(
            t('There was an issue deleting %s: %s', user.username, errMsg),
          );
        }
      }
      if (deletedUserNames.length > 0) {
        addSuccessToast(t('Deleted users: %s', deletedUserNames.join(', ')));
      }
    } finally {
      setBulkDeleting(false);
      refreshData();
    }
  };

  const initialSort = [{ id: 'username', desc: true }];
  const columns = useMemo<ListViewColumn<UserObject>[]>(
    () => [
      {
        accessor: 'first_name',
        id: 'first_name',
        Header: t('First name'),
        layout: 'text',
        Cell: ({
          row: {
            original: { first_name },
          },
        }: any) => <span>{first_name}</span>,
      },
      {
        accessor: 'last_name',
        id: 'last_name',
        Header: t('Last name'),
        layout: 'text',
        Cell: ({
          row: {
            original: { last_name },
          },
        }: any) => <span>{last_name}</span>,
      },
      {
        accessor: 'username',
        id: 'username',
        Header: t('Username'),
        layout: 'title',
        Cell: ({
          row: {
            original: { username },
          },
        }: any) => <span>{username}</span>,
      },
      {
        accessor: 'email',
        id: 'email',
        Header: t('Email'),
        layout: 'text',
        Cell: ({
          row: {
            original: { email },
          },
        }: any) => <span>{email}</span>,
      },
      {
        accessor: 'active',
        id: 'active',
        Header: t('Is active?'),
        layout: 'flag',
        Cell: ({
          row: {
            original: { active },
          },
        }: any) => <span>{active ? 'Yes' : 'No'}</span>,
      },
      {
        accessor: 'roles',
        id: 'roles',
        Header: t('Roles'),
        layout: 'tags',
        Cell: ({
          row: {
            original: { roles },
          },
        }: any) => (
          <Tooltip
            title={
              roles?.map((role: Role) => role.name).join(', ') || t('No roles')
            }
          >
            <span>{roles?.map((role: Role) => role.name).join(', ')}</span>
          </Tooltip>
        ),
        disableSortBy: true,
      },
      {
        accessor: 'groups',
        Header: t('Groups'),
        id: 'groups',
        layout: 'tags',
        Cell: ({
          row: {
            original: { groups },
          },
        }: any) => (
          <Tooltip
            title={
              groups?.map((group: Group) => group.name).join(', ') ||
              t('No groups')
            }
          >
            <span>{groups?.map((group: Group) => group.name).join(', ')}</span>
          </Tooltip>
        ),
        disableSortBy: true,
      },
      {
        accessor: 'login_count',
        id: 'login_count',
        Header: t('Login count'),
        hidden: true,
        layout: 'count',
        Cell: ({ row: { original } }: any) => original.login_count ?? 0,
      },
      {
        accessor: 'fail_login_count',
        id: 'fail_login_count',
        Header: t('Fail login count'),
        hidden: true,
        layout: 'count',
        Cell: ({ row: { original } }: any) => original.fail_login_count ?? 0,
      },
      {
        accessor: 'created_on',
        id: 'created_on',
        Header: t('Created on'),
        hidden: true,
        layout: 'timestamp',
        Cell: ({
          row: {
            original: { created_on },
          },
        }: any) => created_on,
      },
      {
        accessor: 'changed_on',
        id: 'changed_on',
        Header: t('Changed on'),
        hidden: true,
        layout: 'timestamp',
        Cell: ({
          row: {
            original: { changed_on },
          },
        }: any) => changed_on,
      },
      {
        accessor: 'last_login',
        id: 'last_login',
        Header: t('Last login'),
        hidden: true,
        layout: 'timestamp',
        Cell: ({
          row: {
            original: { last_login },
          },
        }: any) => last_login,
      },
      {
        Cell: ({ row: { original } }: any) => {
          const handleEdit = () => {
            setCurrentUser(original);
            openModal(ModalType.EDIT);
          };
          const handleDelete = () => setUserCurrentlyDeleting(original);
          const handleResetPassword = () => setUserCurrentlyResetting(original);
          const actions = isAdmin
            ? [
                {
                  label: 'user-list-edit-action',
                  tooltip: t('Edit user'),
                  placement: 'bottom',
                  icon: 'EditOutlined',
                  onClick: handleEdit,
                },
                ...(passwordRecoveryEnabled
                  ? [
                      {
                        label: 'user-list-reset-password-action',
                        tooltip: t('Send password reset email'),
                        placement: 'bottom',
                        icon: 'KeyOutlined',
                        onClick: handleResetPassword,
                      },
                    ]
                  : []),
                {
                  label: 'role-list-delete-action',
                  tooltip: t('Delete user'),
                  placement: 'bottom',
                  icon: 'DeleteOutlined',
                  onClick: handleDelete,
                },
              ]
            : [];

          return <ActionsBar actions={actions as ActionProps[]} />;
        },
        Header: t('Actions'),
        id: 'actions',
        disableSortBy: true,
        hidden: !isAdmin,
        layout: 'actions',
      },
    ],
    [isAdmin, passwordRecoveryEnabled],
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
        icon: <Icons.PlusOutlined iconSize="m" />,
        name: t('User'),
        buttonStyle: 'primary',
        onClick: () => {
          openModal(ModalType.ADD);
        },
        loading: loadingState.roles || loadingState.groups,
        'data-test': 'add-user-button',
      },
    );
  }

  const filters: ListViewFilters = useMemo(
    () => [
      {
        Header: t('Search'),
        key: 'search',
        id: 'username',
        input: 'search',
        operator: ListViewFilterOperator.UserAllText,
        placeholder: t('Search users'),
        toolTipDescription: t(
          'Searches first name, last name, username and email',
        ),
      },
      {
        Header: t('Is active?'),
        key: 'active',
        id: 'active',
        input: 'select',
        operator: ListViewFilterOperator.Equals,
        unfilteredLabel: t('All'),
        selects: isActiveOptions?.map(option => ({
          label: option.label,
          value: option.value,
        })),
      },
      {
        Header: t('Roles'),
        key: 'roles',
        id: 'roles',
        input: 'select',
        operator: ListViewFilterOperator.RelationManyMany,
        unfilteredLabel: t('All'),
        selects: roles?.map(role => ({
          label: role.name,
          value: role.id,
        })),
        loading: loadingState.roles,
      },
      {
        Header: t('Groups'),
        key: 'groups',
        id: 'groups',
        input: 'select',
        operator: ListViewFilterOperator.RelationManyMany,
        unfilteredLabel: t('All'),
        selects: groups?.map(group => ({
          label: group.name,
          value: group.id,
        })),
        loading: loadingState.groups,
      },
      {
        Header: t('Created on'),
        key: 'created_on',
        id: 'created_on',
        input: 'datetime_range',
        operator: ListViewFilterOperator.Between,
        dateFilterValueType: 'iso',
      },
      {
        Header: t('Changed on'),
        key: 'changed_on',
        id: 'changed_on',
        input: 'datetime_range',
        operator: ListViewFilterOperator.Between,
        dateFilterValueType: 'iso',
      },
      {
        Header: t('Last login'),
        key: 'last_login',
        id: 'last_login',
        input: 'datetime_range',
        operator: ListViewFilterOperator.Between,
        dateFilterValueType: 'iso',
      },
      {
        Header: t('Login count'),
        key: 'login_count',
        id: 'login_count',
        input: 'numerical_range',
        operator: ListViewFilterOperator.Between,
        min: loginCountStats.min,
        max: loginCountStats.max,
      },
      {
        Header: t('Fail login count'),
        key: 'fail_login_count',
        id: 'fail_login_count',
        input: 'numerical_range',
        operator: ListViewFilterOperator.Between,
      },
    ],
    [
      loadingState.roles,
      roles,
      groups,
      loadingState.groups,
      loginCountStats,
      failLoginCountStats,
    ],
  );

  const emptyState = {
    title: t('No users yet'),
    image: 'filter-results.svg',
    ...(isAdmin && {
      buttonAction: () => {
        openModal(ModalType.ADD);
      },
      buttonText: (
        <>
          <Icons.PlusOutlined iconSize="m" />
          {t('User')}
        </>
      ),
    }),
  };

  return (
    <>
      <SubMenu name={t('List Users')} buttons={subMenuButtons} />
      <UserListAddModal
        onHide={() => closeModal(ModalType.ADD)}
        show={modalState.add}
        onSave={() => {
          refreshData();
          closeModal(ModalType.ADD);
        }}
        roles={roles}
        groups={groups}
      />
      {modalState.edit && currentUser && (
        <UserListEditModal
          user={currentUser}
          show={modalState.edit}
          onHide={() => closeModal(ModalType.EDIT)}
          onSave={() => {
            refreshData();
            closeModal(ModalType.EDIT);
          }}
          roles={roles}
          groups={groups}
        />
      )}

      {userCurrentlyDeleting && (
        <DeleteModal
          description={t('This action will permanently delete the user.')}
          onConfirm={() => {
            if (userCurrentlyDeleting) {
              handleUserDelete(userCurrentlyDeleting);
            }
          }}
          onHide={() => setUserCurrentlyDeleting(null)}
          open
          title={t('Delete User?')}
        />
      )}

      {userCurrentlyResetting && (
        <Modal
          onHide={() => setUserCurrentlyResetting(null)}
          onHandledPrimaryAction={() => {
            if (userCurrentlyResetting) {
              handlePasswordReset(userCurrentlyResetting);
            }
          }}
          primaryButtonName={t('Send email')}
          primaryButtonStyle="primary"
          primaryButtonLoading={resettingUserId === userCurrentlyResetting.id}
          disablePrimaryButton={
            resettingUserId !== null &&
            resettingUserId !== userCurrentlyResetting.id
          }
          show
          title={t('Send password reset email?')}
          destroyOnHidden
          centered
        >
          {t(
            'A password reset email will be sent to %s. The user can use the link in the email to choose a new password.',
            userCurrentlyResetting.email,
          )}
        </Modal>
      )}
      <ConfirmStatusChange
        title={t('Please confirm')}
        description={t('Are you sure you want to delete the selected users?')}
        onConfirm={handleBulkUsersDelete}
      >
        {confirmDelete => {
          const bulkActions: ListViewProps['bulkActions'] = isAdmin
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
            <ListView<UserObject>
              className="user-list-view"
              columns={columns}
              count={usersCount}
              data={users}
              fetchData={fetchData}
              filters={filters}
              initialSort={initialSort}
              loading={loading || bulkDeleting}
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

export default UsersList;
