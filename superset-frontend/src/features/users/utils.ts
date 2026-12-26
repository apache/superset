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
import { getClientErrorObject, SupersetClient } from '@superset-ui/core';
import { SelectOption } from 'src/components/ListView';
import { Actions } from 'src/constants';
import { FormValues } from './types';

type AddDangerToast = (message: string) => void;

// Database constraint errors also come back as 422, with the driver's text.
const DATABASE_ERROR = /duplicate (key|entry)/i;

/**
 * The text of a 422 response when the server wrote it for the user, such as
 * the reason a change that would leave no active administrator is refused.
 */
export const refusalMessage = (message: unknown): string | undefined =>
  typeof message === 'string' && message && !DATABASE_ERROR.test(message)
    ? message
    : undefined;

/**
 * The reason the server gave for refusing a change (`refusalMessage` of a 422
 * response), or undefined for any other error.
 */
export const getRefusalMessage = async (
  err: unknown,
): Promise<string | undefined> => {
  if (!(err instanceof Response) || err.status !== 422) {
    return undefined;
  }
  const { message } = await getClientErrorObject(err);
  return refusalMessage(message);
};

export const handleUserError = async (
  err: Response,
  action: Actions.CREATE | Actions.UPDATE,
  addDangerToast: AddDangerToast,
): Promise<never> => {
  let errorMessage =
    action === Actions.CREATE
      ? t('There was an error creating the user. Please, try again.')
      : t('There was an error updating the user. Please, try again.');

  if (err.status === 400 || err.status === 422) {
    const errorData = await getClientErrorObject(err);
    const { message } = errorData;

    if (err.status === 400 && message && errorData.error) {
      errorMessage = errorData.error;
    } else if (
      err.status === 422 &&
      errorData.error?.includes('duplicate key value')
    ) {
      if (errorData.error.includes('ab_user_username_key')) {
        errorMessage = t(
          'This username is already taken. Please choose another one.',
        );
      } else if (errorData.error.includes('ab_user_email_key')) {
        errorMessage = t(
          'This email is already associated with an account. Please choose another one.',
        );
      }
    } else if (err.status === 422) {
      errorMessage = refusalMessage(message) ?? errorMessage;
    }
  }

  addDangerToast(errorMessage);
  throw err;
};

export const createUser = async (values: FormValues) => {
  const { confirmPassword: _confirmPassword, ...payload } = values;
  if (payload.active == null) {
    payload.active = false;
  }
  await SupersetClient.post({
    endpoint: '/api/v1/security/users/',
    jsonPayload: { ...payload },
  });
};

export const updateUser = async (user_Id: number, values: FormValues) => {
  // The password fields are optional when editing: an empty new password
  // means "keep the current one", so it (and its confirmation, which is
  // client-side only) must stay out of the payload.
  const { confirmPassword: _confirmPassword, password, ...payload } = values;
  await SupersetClient.put({
    endpoint: `/api/v1/security/users/${user_Id}`,
    jsonPayload: password ? { ...payload, password } : payload,
  });
};

export const deleteUser = async (userId: number) =>
  SupersetClient.delete({
    endpoint: `/api/v1/security/users/${userId}`,
  });

export const getUserDisplayLabel = (user: {
  first_name?: string;
  last_name?: string;
  username?: string;
}): string =>
  [user.first_name, user.last_name].filter(Boolean).join(' ') ||
  user.username ||
  t('N/A');

export const atLeastOneRoleOrGroup =
  (fieldToCheck: 'roles' | 'groups') =>
  ({
    getFieldValue,
  }: {
    getFieldValue: (field: string) => Array<SelectOption>;
  }) => ({
    validator(_: object, value: Array<SelectOption>) {
      const current = value || [];
      const other = getFieldValue(fieldToCheck) || [];
      if (current.length === 0 && other.length === 0) {
        return Promise.reject(
          new Error(t('Please select at least one role or group')),
        );
      }
      return Promise.resolve();
    },
  });
