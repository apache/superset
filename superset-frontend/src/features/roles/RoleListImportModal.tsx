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
import { FunctionComponent, useRef, useState } from 'react';
import { t } from '@apache-superset/core/translation';
import { Alert } from '@apache-superset/core/components';
import { useTheme } from '@apache-superset/core/theme';
import { Button, Flex, Modal } from '@superset-ui/core/components';
import {
  Upload,
  type UploadChangeParam,
  type UploadFile,
} from '@superset-ui/core/components/Upload';
import { ImportErrorAlert } from 'src/components/ImportModal/ImportErrorAlert';
import { useToasts } from 'src/components/MessageToasts/withToasts';
import { ModalTitleWithIcon } from 'src/components/ModalTitleWithIcon';
import { createErrorHandler } from 'src/views/CRUD/utils';
import { BaseModalProps } from './types';
import { clearPermissionSearchCache, importRoles } from './utils';

type RoleListImportModalProps = BaseModalProps;

// Validation errors from the import endpoint nest by role index and field, as
// in `{0: {permissions: ["Missing data for required field."]}}`. Collect the
// leaf messages together with their path so the error names the role and field.
const MAX_IMPORT_ERROR_MESSAGES = 5;

const formatErrorPath = (segments: Array<string | number>): string =>
  segments
    .map((segment, index) => {
      if (typeof segment === 'number') {
        return index === 0 ? `roles[${segment}]` : `[${segment}]`;
      }
      return index === 0 ? segment : `.${segment}`;
    })
    .join('');

const collectErrorMessages = (
  value: unknown,
  segments: Array<string | number> = [],
  messages: string[] = [],
): string[] => {
  if (messages.length >= MAX_IMPORT_ERROR_MESSAGES) {
    return messages;
  }
  if (typeof value === 'string') {
    const path = formatErrorPath(segments);
    messages.push(path ? `${path}: ${value}` : value);
  } else if (Array.isArray(value)) {
    // Several messages for one field are alternatives, not indexed items.
    value.forEach((item, index) =>
      collectErrorMessages(
        item,
        typeof item === 'string' ? segments : [...segments, index],
        messages,
      ),
    );
  } else if (value && typeof value === 'object') {
    Object.entries(value).forEach(([key, item]) =>
      collectErrorMessages(
        item,
        [...segments, /^\d+$/.test(key) ? Number(key) : key],
        messages,
      ),
    );
  }
  return messages;
};

const formatImportError = (errMsg?: unknown) => {
  const messages = collectErrorMessages(errMsg);
  return messages.length > 0 ? messages.join(' ') : t('Unknown error');
};

const RoleListImportModal: FunctionComponent<RoleListImportModalProps> = ({
  show,
  onHide,
  onSave,
}) => {
  const { addDangerToast, addSuccessToast } = useToasts();
  const theme = useTheme();
  const [fileList, setFileList] = useState<UploadFile[]>([]);
  const [importing, setImporting] = useState(false);
  const [errorMessage, setErrorMessage] = useState('');
  // Identifies the in-flight import; changes on close so a late response from
  // a previous session can't touch the reopened modal.
  const importIdRef = useRef(0);

  const clearModal = () => {
    importIdRef.current += 1;
    setFileList([]);
    setImporting(false);
    setErrorMessage('');
  };

  const hide = () => {
    clearModal();
    onHide();
  };

  const changeFiles = (info: UploadChangeParam) => {
    setErrorMessage('');
    setFileList(
      info.fileList.slice(-1).map(file => ({ ...file, status: 'done' })),
    );
  };

  const onImport = () => {
    const files = fileList
      .map(({ originFileObj }) => originFileObj)
      .filter((file): file is NonNullable<typeof file> => file instanceof File);
    if (files.length !== 1) {
      return;
    }

    setErrorMessage('');
    setImporting(true);
    importIdRef.current += 1;
    const importId = importIdRef.current;
    importRoles(files[0]).then(
      ({ json = {} }) => {
        const message =
          (json as { message?: string }).message ?? t('Roles imported');
        addSuccessToast(message);
        // The import can create permissions that an earlier search cached as
        // absent, so drop the cache before refreshing the consumers.
        clearPermissionSearchCache();
        onSave();
        if (importId === importIdRef.current) {
          hide();
        }
      },
      createErrorHandler(errMsg => {
        const message = t(
          'An error occurred while importing roles: %s',
          formatImportError(errMsg),
        );
        if (importId !== importIdRef.current) {
          // The modal was closed while the import was in flight, so surface
          // the failure outside the modal.
          addDangerToast(message);
          return;
        }
        setImporting(false);
        setErrorMessage(message);
      }),
    );
  };

  return (
    <Modal
      name="roles-import"
      className="roles-import-modal"
      disablePrimaryButton={fileList.length === 0 || importing}
      primaryButtonLoading={importing}
      onHandledPrimaryAction={onImport}
      onHide={hide}
      primaryButtonName={t('Import')}
      width="750px"
      show={show}
      title={<ModalTitleWithIcon title={t('Import roles')} />}
    >
      <Flex
        vertical
        gap={theme.sizeUnit * 2}
        style={{ paddingBlock: theme.sizeUnit * 2 }}
      >
        <Alert type="info" showIcon>
          {t(
            'Permissions are added to existing custom roles; existing permissions are not removed. Permissions and view menus missing from this instance are created. Built-in roles (Admin, Alpha, Gamma, Public, sql_lab) and roles defined in FAB_ROLES are skipped. User and group memberships are not imported.',
          )}
        </Alert>
        <Upload
          name="roleImportFile"
          id="roleImportFile"
          data-test="role-import-file-input"
          accept=".json,application/json"
          fileList={fileList}
          onChange={changeFiles}
          // The file is uploaded when the user confirms the import.
          customRequest={() => {}}
          disabled={importing}
        >
          <Button loading={importing}>{t('Select a JSON file')}</Button>
        </Upload>
      </Flex>
      {errorMessage && (
        <ImportErrorAlert
          errorMessage={errorMessage}
          showDbInstallInstructions={false}
        />
      )}
    </Modal>
  );
};

export default RoleListImportModal;
