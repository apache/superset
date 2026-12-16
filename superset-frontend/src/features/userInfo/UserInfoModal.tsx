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
import { SupersetClient, getClientErrorObject } from '@superset-ui/core';
import { FormModal, FormItem, Input } from '@superset-ui/core/components';
import { useToasts } from 'src/components/MessageToasts/withToasts';
import { User } from 'src/types/bootstrapTypes';
import { BaseUserListModalProps, FormValues } from '../users/types';

export interface UserInfoModalProps extends BaseUserListModalProps {
  isEditMode?: boolean;
  user?: User;
}

// Same reason as OptionWrapper: keeps the field identity across renders.

function EditModeFields() {
  return (
    <>
      <FormItem
        name="first_name"
        label={t('First name')}
        rules={[{ required: true, message: t('First name is required') }]}
      >
        <Input
          name="first_name"
          autoComplete="given-name"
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
          autoComplete="family-name"
          placeholder={t("Enter the user's last name")}
        />
      </FormItem>
    </>
  );
}

function ResetPasswordFields() {
  return (
    <>
      <FormItem
        name="current_password"
        label={t('Current password')}
        extra={t('Required if your account already has a password')}
      >
        <Input.Password
          name="current_password"
          autoComplete="current-password"
          placeholder={t('Enter your current password')}
        />
      </FormItem>
      <FormItem
        name="password"
        label={t('New password')}
        rules={[{ required: true, message: t('Password is required') }]}
      >
        <Input.Password
          name="password"
          autoComplete="new-password"
          placeholder={t("Enter the user's password")}
        />
      </FormItem>
      <FormItem
        name="confirm_password"
        label={t('Confirm Password')}
        dependencies={['password']}
        rules={[
          {
            required: true,
            message: t('Please confirm your password'),
          },
          ({ getFieldValue }) => ({
            validator(_, value) {
              if (!value || getFieldValue('password') === value) {
                return Promise.resolve();
              }
              return Promise.reject(new Error(t('Passwords do not match!')));
            },
          }),
        ]}
      >
        <Input.Password
          name="confirm_password"
          autoComplete="new-password"
          placeholder={t("Confirm the user's password")}
        />
      </FormItem>
    </>
  );
}

function UserInfoModal({
  show,
  onHide,
  onSave,
  isEditMode,
  user,
}: UserInfoModalProps) {
  const { addDangerToast, addSuccessToast } = useToasts();

  const requiredFields = isEditMode
    ? ['first_name', 'last_name']
    : ['password', 'confirm_password'];
  const initialValues = isEditMode
    ? {
        first_name: user?.firstName,
        last_name: user?.lastName,
      }
    : {};
  const handleFormSubmit = async (values: FormValues) => {
    try {
      const {
        confirm_password: _confirm_password,
        current_password,
        ...payload
      } = values;
      await SupersetClient.put({
        endpoint: `/api/v1/me/`,
        // The API verifies current_password only when the account already has
        // a stored password; one without (e.g. from an external auth backend)
        // sets its first password without it, so a blank field is left out
        // rather than sent as an empty string.
        jsonPayload: current_password
          ? { ...payload, current_password }
          : payload,
      });
      addSuccessToast(
        isEditMode
          ? t('The user was updated successfully')
          : t('The password reset was successful'),
      );
    } catch (response) {
      const { error } = await getClientErrorObject(response);
      addDangerToast(
        error || t('Something went wrong while saving the user info'),
      );
      throw response;
    }
  };

  return (
    <FormModal
      show={show}
      onHide={onHide}
      title={isEditMode ? t('Edit user') : t('Reset password')}
      onSave={onSave}
      formSubmitHandler={handleFormSubmit}
      requiredFields={requiredFields}
      initialValues={initialValues}
    >
      {isEditMode ? <EditModeFields /> : <ResetPasswordFields />}
    </FormModal>
  );
}

export const UserInfoResetPasswordModal = (
  props: Omit<UserInfoModalProps, 'isEditMode' | 'user'>,
) => <UserInfoModal {...props} isEditMode={false} />;

export const UserInfoEditModal = (
  props: Omit<UserInfoModalProps, 'isEditMode'> & { user: User },
) => <UserInfoModal {...props} isEditMode />;
