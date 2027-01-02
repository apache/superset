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
import { ReactNode, useEffect, useMemo, useRef, useState } from 'react';
import { t } from '@apache-superset/core/translation';
import Tabs from '@superset-ui/core/components/Tabs';
import { RoleObject } from 'src/pages/RolesList';
import {
  EmptyWrapperType,
  FormModal,
  TableView,
  FormInstance,
  Icons,
} from '@superset-ui/core/components';
import {
  BaseModalProps,
  RoleForm,
  RolePermissions,
  SelectOption,
} from 'src/features/roles/types';
import { useToasts } from 'src/components/MessageToasts/withToasts';
import { SupersetClient } from '@superset-ui/core';
import { fetchPaginatedData } from 'src/utils/fetchOptions';
import { type UserObject } from 'src/pages/UsersList/types';
import { ModalTitleWithIcon } from 'src/components/ModalTitleWithIcon';
import {
  GroupsField,
  PermissionsField,
  RoleNameField,
  UsersField,
} from './RoleFormItems';
import {
  updateRoleGroups,
  updateRoleName,
  updateRolePermissions,
  updateRoleUsers,
  formatPermissionLabel,
  sortPermissionOptions,
} from './utils';
import { toUserSelectOption } from 'src/features/groups/utils';
import { getRefusalMessage } from 'src/features/users/utils';

export interface RoleListEditModalProps extends BaseModalProps {
  role: RoleObject;
}

const roleTabs = {
  edit: {
    key: 'edit',
    name: t('Edit Role'),
  },
  users: {
    key: 'users',
    name: t('Users'),
  },
};

const userColumns = [
  {
    accessor: 'first_name',
    Header: t('First Name'),
    id: 'first_name',
  },
  {
    accessor: 'last_name',
    Header: t('Last Name'),
    id: 'last_name',
  },
  {
    accessor: 'username',
    Header: t('User Name'),
    id: 'username',
  },
  {
    accessor: 'email',
    Header: t('Email'),
    id: 'email',
  },
  {
    accessor: 'active',
    Header: t('Is Active?'),
    Cell: ({ value }: { value: boolean }) => (value ? t('Yes') : t('No')),
    id: 'active',
  },
];

function RoleListEditModal({
  show,
  onHide,
  role,
  onSave,
}: RoleListEditModalProps) {
  const { id, name, permission_ids = [], group_ids = [] } = role;
  const stablePermissionIds = useMemo(
    () => permission_ids,
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [JSON.stringify(permission_ids)],
  );
  const stableGroupIds = useMemo(
    () => group_ids,
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [JSON.stringify(group_ids)],
  );
  const [activeTabKey, setActiveTabKey] = useState(roleTabs.edit.key);
  const { addDangerToast, addSuccessToast } = useToasts();
  const [roleUsers, setRoleUsers] = useState<UserObject[]>([]);
  const [rolePermissions, setRolePermissions] = useState<SelectOption[]>([]);
  const [roleGroups, setRoleGroups] = useState<SelectOption[]>([]);
  const [loadingRoleUsers, setLoadingRoleUsers] = useState(true);
  const [loadingRolePermissions, setLoadingRolePermissions] = useState(true);
  const [loadingRoleGroups, setLoadingRoleGroups] = useState(true);
  const [usersHydrated, setUsersHydrated] = useState(false);
  const formRef = useRef<FormInstance | null>(null);
  const permissionFetchSucceeded = useRef(false);
  const groupFetchSucceeded = useRef(false);

  useEffect(() => {
    let cancelled = false;
    const filters = [{ col: 'roles', opr: 'rel_m_m', value: id }];

    fetchPaginatedData({
      endpoint: `/api/v1/security/users/`,
      pageSize: 100,
      setData: (users: UserObject[]) => {
        if (cancelled) return;
        setUsersHydrated(true);
        const seen = new Set<number>();
        setRoleUsers(
          users.filter(u => {
            if (seen.has(u.id)) return false;
            seen.add(u.id);
            return true;
          }),
        );
      },
      filters,
      orderBy: { column: 'id', direction: 'asc' },
      setLoadingState: () => {
        if (!cancelled) setLoadingRoleUsers(false);
      },
      loadingKey: 'roleUsers',
      addDangerToast: message => {
        if (!cancelled) addDangerToast(message);
      },
      errorMessage: t('There was an error loading users.'),
      mapResult: (user: UserObject) => ({
        id: user.id,
        username: user.username,
        first_name: user.first_name,
        last_name: user.last_name,
        email: user.email,
      }),
    });
    return () => {
      cancelled = true;
    };
  }, [addDangerToast, id]);

  useEffect(() => {
    if (!stablePermissionIds.length) {
      setRolePermissions([]);
      setLoadingRolePermissions(false);
      return;
    }

    let cancelled = false;
    setLoadingRolePermissions(true);
    permissionFetchSucceeded.current = false;

    SupersetClient.get({
      endpoint: `/api/v1/security/roles/${id}/permissions/`,
    })
      .then(response => {
        if (cancelled) return;
        permissionFetchSucceeded.current = true;
        const result: RolePermissions[] = response.json.result ?? [];
        setRolePermissions(
          result.map(p => ({
            value: p.id,
            label: formatPermissionLabel(p.permission_name, p.view_menu_name),
          })),
        );
      })
      .catch(() => {
        if (!cancelled) {
          addDangerToast(t('There was an error loading permissions.'));
        }
      })
      .finally(() => {
        if (!cancelled) {
          setLoadingRolePermissions(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [addDangerToast, id, stablePermissionIds]);

  useEffect(() => {
    if (!stableGroupIds.length) {
      setRoleGroups([]);
      setLoadingRoleGroups(false);
      return;
    }

    let cancelled = false;
    setLoadingRoleGroups(true);
    groupFetchSucceeded.current = false;
    const filters = [{ col: 'id', opr: 'in', value: stableGroupIds }];

    fetchPaginatedData({
      endpoint: `/api/v1/security/groups/`,
      pageSize: 100,
      setData: (data: SelectOption[]) => {
        if (cancelled) return;
        groupFetchSucceeded.current = true;
        setRoleGroups(data);
      },
      filters,
      setLoadingState: () => {
        if (!cancelled) setLoadingRoleGroups(false);
      },
      loadingKey: 'roleGroups',
      addDangerToast: message => {
        if (!cancelled) addDangerToast(message);
      },
      errorMessage: t('There was an error loading groups.'),
      mapResult: (group: { id: number; name: string }) => ({
        value: group.id,
        label: group.name,
      }),
    });
    return () => {
      cancelled = true;
    };
  }, [addDangerToast, stableGroupIds, id]);

  useEffect(() => {
    if (!loadingRoleUsers && formRef.current) {
      const userOptions = roleUsers.map(toUserSelectOption);
      formRef.current.setFieldsValue({
        roleUsers: userOptions,
      });
    }
  }, [loadingRoleUsers, roleUsers]);

  useEffect(() => {
    if (
      !loadingRolePermissions &&
      formRef.current &&
      stablePermissionIds.length > 0
    ) {
      const fetchedIds = new Set(rolePermissions.map(p => p.value));
      const missingIds = stablePermissionIds.filter(id => !fetchedIds.has(id));
      // The API returns permissions in database order; sort them, together
      // with any unresolved ID placeholders, so the selected tags read in a
      // predictable, natural order.
      const allPermissions = sortPermissionOptions([
        ...rolePermissions,
        ...missingIds.map(id => ({ value: id, label: String(id) })),
      ]);
      if (missingIds.length > 0 && permissionFetchSucceeded.current) {
        addDangerToast(
          t('Some permissions could not be resolved and are shown as IDs.'),
        );
      }
      formRef.current.setFieldsValue({
        rolePermissions: allPermissions,
      });
    }
  }, [
    loadingRolePermissions,
    rolePermissions,
    stablePermissionIds,
    addDangerToast,
  ]);

  useEffect(() => {
    if (!loadingRoleGroups && formRef.current && stableGroupIds.length > 0) {
      const fetchedIds = new Set(roleGroups.map(g => g.value));
      const missingIds = stableGroupIds.filter(id => !fetchedIds.has(id));
      const allGroups = [
        ...roleGroups,
        ...missingIds.map(id => ({ value: id, label: String(id) })),
      ];
      if (missingIds.length > 0 && groupFetchSucceeded.current) {
        addDangerToast(
          t('Some groups could not be resolved and are shown as IDs.'),
        );
      }
      formRef.current.setFieldsValue({
        roleGroups: allGroups,
      });
    }
  }, [loadingRoleGroups, roleGroups, stableGroupIds, addDangerToast]);

  const mapSelectedIds = (options?: Array<SelectOption | number>) =>
    options?.map(option =>
      typeof option === 'number' ? option : option.value,
    ) || [];

  const hydrationPending =
    loadingRoleUsers || loadingRolePermissions || loadingRoleGroups;
  const saveDisabled = hydrationPending || !usersHydrated;

  // Each request replaces a whole list, and the server refuses one that would
  // leave no active administrator. So the two lists are saved one after the
  // other, and nobody loses the role through the users list before both lists
  // have granted it: first the users with the added ones (nobody removed
  // yet), then the groups, then the users without the removed ones. Moving
  // the only administrator from direct membership to a group, or the other
  // way round, then goes through. A step that fails stops the ones after it.
  const saveRoleMembers = async (userIds: number[], groupIds: number[]) => {
    const currentUserIds = roleUsers.map(user => user.id);
    const adds = userIds.some(userId => !currentUserIds.includes(userId));
    const removes = currentUserIds.some(userId => !userIds.includes(userId));
    if (adds) {
      await updateRoleUsers(
        id,
        removes ? [...new Set([...currentUserIds, ...userIds])] : userIds,
      );
    }
    await updateRoleGroups(id, groupIds);
    if (removes || !adds) await updateRoleUsers(id, userIds);
  };

  const handleFormSubmit = async (values: RoleForm) => {
    if (saveDisabled) throw new Error('Role is not ready to save');
    try {
      const permissionIds = mapSelectedIds(values.rolePermissions);
      const userIds = mapSelectedIds(values.roleUsers);
      const groupIds = mapSelectedIds(values.roleGroups);
      const results = await Promise.allSettled([
        updateRoleName(id, values.roleName),
        updateRolePermissions(id, permissionIds),
        saveRoleMembers(userIds, groupIds),
      ]);
      const failure = results.find(result => result.status === 'rejected');
      if (failure?.status === 'rejected') throw failure.reason;
      addSuccessToast(t('The role has been updated successfully.'));
    } catch (err) {
      addDangerToast(
        (await getRefusalMessage(err)) ??
          t('There was an error updating the role. Please, try again.'),
      );
      throw err;
    }
  };

  const initialValues = {
    roleName: name,
    rolePermissions: permission_ids.map(permissionId => ({
      value: permissionId,
      label: String(permissionId),
    })),
    roleUsers: roleUsers?.map(toUserSelectOption) || [],
    roleGroups: group_ids.map(groupId => ({
      value: groupId,
      label: String(groupId),
    })),
  };

  return (
    <FormModal
      show={show}
      onHide={onHide}
      name="Edit Role"
      title={
        <ModalTitleWithIcon
          title={t('Edit Role')}
          icon={<Icons.EditOutlined />}
        />
      }
      onSave={onSave}
      disablePrimaryButton={saveDisabled}
      formSubmitHandler={handleFormSubmit}
      initialValues={initialValues}
      requiredFields={['roleName']}
    >
      {
        ((form: FormInstance) => {
          formRef.current = form;

          return (
            <Tabs
              activeKey={activeTabKey}
              onChange={activeKey => setActiveTabKey(activeKey)}
            >
              <Tabs.TabPane
                tab={roleTabs.edit.name}
                key={roleTabs.edit.key}
                forceRender
              >
                <>
                  <RoleNameField />
                  <PermissionsField
                    addDangerToast={addDangerToast}
                    loading={loadingRolePermissions}
                    disabled={loadingRolePermissions}
                  />
                  <UsersField
                    addDangerToast={addDangerToast}
                    loading={loadingRoleUsers}
                    disabled={loadingRoleUsers || !usersHydrated}
                  />
                  <GroupsField
                    addDangerToast={addDangerToast}
                    loading={loadingRoleGroups}
                    disabled={loadingRoleGroups}
                  />
                </>
              </Tabs.TabPane>
              <Tabs.TabPane tab={roleTabs.users.name} key={roleTabs.users.key}>
                <TableView
                  columns={userColumns}
                  data={roleUsers}
                  emptyWrapperType={EmptyWrapperType.Small}
                />
              </Tabs.TabPane>
            </Tabs>
          );
        }) as unknown as ReactNode
      }
    </FormModal>
  );
}

export default RoleListEditModal;
