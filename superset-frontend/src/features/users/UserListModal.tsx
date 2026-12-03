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
import { ReactNode } from 'react';
import { t } from '@apache-superset/core/translation';
import { extendedDayjs } from '@superset-ui/core/utils/dates';
import { ModalTitleWithIcon } from 'src/components/ModalTitleWithIcon';
import { useToasts } from 'src/components/MessageToasts/withToasts';
import {
  Checkbox,
  Collapse,
  Descriptions,
  FormModal,
  Select,
  Input,
  FormItem,
  FormInstance,
} from '@superset-ui/core/components';
import { Group, Role, UserObject } from 'src/pages/UsersList/types';
import { Actions } from 'src/constants';
import { BaseUserListModalProps, FormValues } from './types';
import {
  createUser,
  updateUser,
  atLeastOneRoleOrGroup,
  getUserDisplayLabel,
  handleUserError,
} from './utils';

const formatAuditDate = (value: string | null) =>
  value ? extendedDayjs.utc(value).format('L LTS') : t('N/A');

export interface UserModalProps extends BaseUserListModalProps {
  roles: Role[];
  isEditMode?: boolean;
  user?: UserObject;
  groups: Group[];
}

function UserListModal({
  show,
  onHide,
  onSave,
  roles,
  isEditMode = false,
  user,
  groups,
}: UserModalProps) {
  const { addDangerToast, addSuccessToast } = useToasts();
  const handleFormSubmit = async (values: FormValues) => {
    if (isEditMode) {
      if (!user) {
        throw new Error('User is required in edit mode');
      }
      try {
        await updateUser(user.id, values);
        addSuccessToast(t('The user has been updated successfully.'));
      } catch (err) {
        await handleUserError(err as Response, Actions.UPDATE, addDangerToast);
      }
    } else {
      try {
        await createUser(values);
        addSuccessToast(t('The user has been created successfully.'));
      } catch (err) {
        await handleUserError(err as Response, Actions.CREATE, addDangerToast);
      }
    }
  };

  const requiredFields = isEditMode
    ? ['first_name', 'last_name', 'username', 'email']
    : [
        'first_name',
        'last_name',
        'username',
        'email',
        'password',
        'confirmPassword',
      ];

  const initialValues = {
    ...user,
    roles: user?.roles?.map(role => role.id) || [],
    groups: user?.groups?.map(group => group.id) || [],
  };

  return (
    <FormModal
      show={show}
      onHide={onHide}
      name={isEditMode ? 'Edit User' : 'Add User'}
      title={
        <ModalTitleWithIcon
          isEditMode={isEditMode}
          title={isEditMode ? t('Edit User') : t('Add User')}
        />
      }
      onSave={onSave}
      formSubmitHandler={handleFormSubmit}
      requiredFields={requiredFields}
      initialValues={initialValues}
    >
      {
        ((_form: FormInstance) => (
          <>
            <FormItem
              name="first_name"
              label={t('First name')}
              rules={[{ required: true, message: t('First name is required') }]}
            >
              <Input
                name="first_name"
                autoComplete="off"
                placeholder={t("Enter the user's first name")}
              />
            </FormItem>
            <FormItem
              name="last_name"
              label={t('Last name')}
              rules={[{ required: true, message: t('Last name is required') }]}
            >
              <Input
                name="last_name"
                autoComplete="off"
                placeholder={t("Enter the user's last name")}
              />
            </FormItem>
            <FormItem
              name="username"
              label={t('Username')}
              rules={[{ required: true, message: t('Username is required') }]}
            >
              <Input
                name="username"
                autoComplete="off"
                placeholder={t("Enter the user's username")}
              />
            </FormItem>
            <FormItem
              name="active"
              label={t('Is active?')}
              valuePropName="checked"
            >
              <Checkbox />
            </FormItem>
            <FormItem
              name="email"
              label={t('Email')}
              rules={[
                { required: true, message: t('Email is required') },
                {
                  type: 'email',
                  message: t('Please enter a valid email address'),
                },
              ]}
            >
              <Input
                name="email"
                autoComplete="off"
                placeholder={t("Enter the user's email")}
              />
            </FormItem>
            <FormItem
              name="roles"
              label={t('Roles')}
              dependencies={['groups']}
              rules={[atLeastOneRoleOrGroup('groups')]}
            >
              <Select
                name="roles"
                mode="multiple"
                placeholder={t('Select roles')}
                options={roles.map(role => ({
                  value: role.id,
                  label: role.name,
                }))}
                getPopupContainer={trigger =>
                  trigger.closest('.ant-modal-container')
                }
              />
            </FormItem>
            <FormItem
              name="groups"
              label={t('Groups')}
              dependencies={['roles']}
              rules={[atLeastOneRoleOrGroup('roles')]}
            >
              <Select
                name="groups"
                mode="multiple"
                placeholder={t('Select groups')}
                options={groups.map(group => ({
                  value: group.id,
                  label: group.name,
                }))}
                getPopupContainer={trigger =>
                  trigger.closest('.ant-modal-container')
                }
              />
            </FormItem>
            <FormItem
              name="password"
              label={isEditMode ? t('New password') : t('Password')}
              extra={
                isEditMode
                  ? t('Leave blank to keep the current password')
                  : undefined
              }
              rules={[
                { required: !isEditMode, message: t('Password is required') },
              ]}
            >
              <Input.Password
                name="password"
                autoComplete="new-password"
                placeholder={
                  isEditMode
                    ? t('Enter a new password')
                    : t("Enter the user's password")
                }
              />
            </FormItem>
            <FormItem
              name="confirmPassword"
              label={
                isEditMode ? t('Confirm new password') : t('Confirm Password')
              }
              dependencies={['password']}
              required={!isEditMode}
              rules={[
                ({ getFieldValue }) => ({
                  validator(_, value) {
                    const password = getFieldValue('password');
                    // In edit mode the password is optional: both fields
                    // empty means "keep the current password".
                    if (isEditMode && !password && !value) {
                      return Promise.resolve();
                    }
                    if (isEditMode && !password && value) {
                      return Promise.reject(
                        new Error(t('Please enter a new password')),
                      );
                    }
                    if (!value) {
                      return Promise.reject(
                        new Error(t('Please confirm your password')),
                      );
                    }
                    if (password === value) {
                      return Promise.resolve();
                    }
                    return Promise.reject(
                      new Error(t('Passwords do not match!')),
                    );
                  },
                }),
              ]}
            >
              <Input.Password
                name="confirmPassword"
                autoComplete="new-password"
                placeholder={
                  isEditMode
                    ? t('Confirm the new password')
                    : t("Confirm the user's password")
                }
              />
            </FormItem>
            {isEditMode && user && (
              <Collapse
                ghost
                items={[
                  {
                    key: 'audit',
                    label: t('Audit info'),
                    children: (
                      <Descriptions
                        bordered
                        size="small"
                        column={1}
                        items={[
                          {
                            key: 'last_login',
                            label: t('Last login'),
                            children: formatAuditDate(user.last_login),
                          },
                          {
                            key: 'login_count',
                            label: t('Login count'),
                            children: user.login_count ?? 0,
                          },
                          {
                            key: 'fail_login_count',
                            label: t('Fail login count'),
                            children: user.fail_login_count ?? 0,
                          },
                          {
                            key: 'created_on',
                            label: t('Created on'),
                            children: formatAuditDate(user.created_on),
                          },
                          {
                            key: 'created_by',
                            label: t('Created by'),
                            children: getUserDisplayLabel(
                              user.created_by ?? {},
                            ),
                          },
                          {
                            key: 'changed_on',
                            label: t('Changed on'),
                            children: formatAuditDate(user.changed_on),
                          },
                          {
                            key: 'changed_by',
                            label: t('Changed by'),
                            children: getUserDisplayLabel(
                              user.changed_by ?? {},
                            ),
                          },
                        ]}
                      />
                    ),
                  },
                ]}
              />
            )}
          </>
        )) as unknown as ReactNode
      }
    </FormModal>
  );
}

export const UserListAddModal = (
  props: Omit<UserModalProps, 'isEditMode' | 'initialValues'>,
) => <UserListModal {...props} isEditMode={false} />;

export const UserListEditModal = (
  props: Omit<UserModalProps, 'isEditMode'> & { user: UserObject },
) => <UserListModal {...props} isEditMode />;

export default UserListModal;
