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
import { FunctionComponent, useEffect, useState, ChangeEvent } from 'react';
import { t } from '@apache-superset/core/translation';
import { styled, css } from '@apache-superset/core/theme';
import { useImportResource } from 'src/views/CRUD/hooks';
import {
  Upload,
  type UploadChangeParam,
  type UploadFile,
} from '@superset-ui/core/components/Upload';
import { Button, Input, Checkbox, Modal } from '@superset-ui/core/components';
import { ModalTitleWithIcon } from 'src/components/ModalTitleWithIcon';
import {
  TimeRangeAdjustmentList,
  type TimeRangeAdjustment,
} from 'src/components/TimeRangeAdjustmentList';
import { ImportErrorAlert } from './ImportErrorAlert';
import type { ImportModelsModalProps } from './types';
import isPrivateKeyField from './isPrivateKeyField';
import {
  ImportUnknownFields,
  useImportWarningsToast,
} from './ImportUnknownFields';

const HelperMessage = styled.div`
  display: block;
  color: ${({ theme }) => theme.colorTextSecondary};
  font-size: ${({ theme }) => theme.fontSizeSM}px;
`;

const StyledContainer = styled.div`
  ${({ theme }) => css`
    padding-top: ${theme.sizeUnit * 2}px;
    padding-bottom: ${theme.sizeUnit * 2}px;

    & > div {
      margin: ${theme.sizeUnit}px 0;
    }

    .confirm-overwrite {
      margin-bottom: ${theme.sizeUnit * 2}px;
    }
    input[type='text'],
    input[type='number'] {
      &[name='name'] {
        flex: 0 1 auto;
        width: 40%;
      }

      &[name='sqlalchemy_uri'] {
        margin-right: ${theme.sizeUnit * 3}px;
      }
    }
  `}
`;

export const ImportModal: FunctionComponent<ImportModelsModalProps> = ({
  resourceName,
  resourceLabel,
  passwordsNeededMessage,
  confirmOverwriteMessage,
  onModelImport,
  show,
  onHide,
  passwordFields = [],
  setPasswordFields = () => {},
  sshTunnelPasswordFields = [],
  setSSHTunnelPasswordFields = () => {},
  sshTunnelPrivateKeyFields = [],
  setSSHTunnelPrivateKeyFields = () => {},
  sshTunnelPrivateKeyPasswordFields = [],
  setSSHTunnelPrivateKeyPasswordFields = () => {},
  encryptedExtraFields = [],
  setEncryptedExtraFields = () => {},
}) => {
  const [isHidden, setIsHidden] = useState<boolean>(true);
  const [passwords, setPasswords] = useState<Record<string, string>>({});
  const [needsOverwriteConfirm, setNeedsOverwriteConfirm] =
    useState<boolean>(false);
  const [overwriteAll, setOverwriteAll] = useState<boolean>(false);
  const [confirmedOverwrite, setConfirmedOverwrite] = useState<boolean>(false);
  const [ignoreUnknownFields, setIgnoreUnknownFields] =
    useState<boolean>(false);
  const [fileList, setFileList] = useState<UploadFile[]>([]);
  const [importingModel, setImportingModel] = useState<boolean>(false);
  const [errorMessage, setErrorMessage] = useState<string>();
  const [sshTunnelPasswords, setSSHTunnelPasswords] = useState<
    Record<string, string>
  >({});
  const [sshTunnelPrivateKeys, setSSHTunnelPrivateKeys] = useState<
    Record<string, string>
  >({});
  const [sshTunnelPrivateKeyPasswords, setSSHTunnelPrivateKeyPasswords] =
    useState<Record<string, string>>({});
  const [encryptedExtraSecrets, setEncryptedExtraSecrets] = useState<
    Record<string, Record<string, string>>
  >({});
  const [timeRangeAdjustments, setTimeRangeAdjustments] = useState<
    TimeRangeAdjustment[]
  >([]);
  const [adjustFingerprint, setAdjustFingerprint] = useState<string>();
  const needsAdjustConfirm = Boolean(adjustFingerprint);

  const clearModal = () => {
    setFileList([]);
    setPasswordFields([]);
    setPasswords({});
    setNeedsOverwriteConfirm(false);
    setOverwriteAll(false);
    setConfirmedOverwrite(false);
    setIgnoreUnknownFields(false);
    setImportingModel(false);
    setErrorMessage('');
    setSSHTunnelPasswordFields([]);
    setSSHTunnelPrivateKeyFields([]);
    setSSHTunnelPrivateKeyPasswordFields([]);
    setSSHTunnelPasswords({});
    setSSHTunnelPrivateKeys({});
    setSSHTunnelPrivateKeyPasswords({});
    setEncryptedExtraFields([]);
    setEncryptedExtraSecrets({});
    setTimeRangeAdjustments([]);
    setAdjustFingerprint(undefined);
  };

  const handleErrorMsg = (msg: string) => {
    setErrorMessage(msg);
  };

  const {
    state: {
      alreadyExists,
      passwordsNeeded,
      sshPasswordNeeded,
      sshPrivateKeyNeeded,
      sshPrivateKeyPasswordNeeded,
      encryptedExtraFieldsNeeded,
      timeRangeAdjustments: timeRangeAdjustmentsNeeded,
      timeRangeAdjustmentsFingerprint,
      timeRangeAdjustmentsChanged,
      unknownFields,
      importWarnings,
    },
    importResource,
    resetImportState,
  } = useImportResource(resourceName, resourceLabel, handleErrorMsg);
  useImportWarningsToast(importWarnings);

  useEffect(() => {
    if (unknownFields.length > 0) {
      setImportingModel(false);
    }
  }, [unknownFields]);

  useEffect(() => {
    setTimeRangeAdjustments(timeRangeAdjustmentsNeeded);
    setAdjustFingerprint(timeRangeAdjustmentsFingerprint);
    if (timeRangeAdjustmentsFingerprint) {
      setImportingModel(false);
    }
  }, [timeRangeAdjustmentsNeeded, timeRangeAdjustmentsFingerprint]);

  useEffect(() => {
    setPasswordFields(passwordsNeeded);
    if (passwordsNeeded.length > 0) {
      setImportingModel(false);
    }
  }, [passwordsNeeded, setPasswordFields]);

  useEffect(() => {
    setNeedsOverwriteConfirm(alreadyExists.length > 0);
    if (alreadyExists.length > 0) {
      setImportingModel(false);
    }
  }, [alreadyExists, setNeedsOverwriteConfirm]);

  useEffect(() => {
    setSSHTunnelPasswordFields(sshPasswordNeeded);
    if (sshPasswordNeeded.length > 0) {
      setImportingModel(false);
    }
  }, [sshPasswordNeeded, setSSHTunnelPasswordFields]);

  useEffect(() => {
    setSSHTunnelPrivateKeyFields(sshPrivateKeyNeeded);
    if (sshPrivateKeyNeeded.length > 0) {
      setImportingModel(false);
    }
  }, [sshPrivateKeyNeeded, setSSHTunnelPrivateKeyFields]);

  useEffect(() => {
    setSSHTunnelPrivateKeyPasswordFields(sshPrivateKeyPasswordNeeded);
    if (sshPrivateKeyPasswordNeeded.length > 0) {
      setImportingModel(false);
    }
  }, [sshPrivateKeyPasswordNeeded, setSSHTunnelPrivateKeyPasswordFields]);

  useEffect(() => {
    setEncryptedExtraFields(encryptedExtraFieldsNeeded);
    if (encryptedExtraFieldsNeeded.length > 0) {
      setImportingModel(false);
    }
  }, [encryptedExtraFieldsNeeded, setEncryptedExtraFields]);

  // Functions
  const hide = () => {
    setIsHidden(true);
    onHide();
    clearModal();
    resetImportState();
  };

  const onUpload = () => {
    if (!(fileList[0]?.originFileObj instanceof File)) {
      return;
    }

    setErrorMessage('');
    setImportingModel(true);
    importResource(
      fileList[0].originFileObj,
      passwords,
      sshTunnelPasswords,
      sshTunnelPrivateKeys,
      sshTunnelPrivateKeyPasswords,
      encryptedExtraSecrets,
      confirmedOverwrite,
      overwriteAll,
      ignoreUnknownFields,
      adjustFingerprint,
    ).then(result => {
      setImportingModel(false);
      if (result) {
        clearModal();
        onModelImport();
      }
    });
  };

  const changeFile = (info: UploadChangeParam) => {
    if (info.file.uid !== fileList[0]?.uid) {
      clearModal();
      resetImportState();
    }
    setFileList([
      {
        ...info.file,
        status: 'done',
      },
    ]);
  };

  const removeFile = () => {
    clearModal();
    resetImportState();
    return false;
  };

  const confirmOverwrite = (event: ChangeEvent<HTMLInputElement>) => {
    const targetValue = (event.currentTarget?.value as string) ?? '';
    setConfirmedOverwrite(targetValue.toUpperCase() === t('OVERWRITE'));
  };

  const renderPasswordFields = () => {
    if (
      passwordFields.length === 0 &&
      sshTunnelPasswordFields.length === 0 &&
      sshTunnelPrivateKeyFields.length === 0 &&
      sshTunnelPrivateKeyPasswordFields.length === 0 &&
      encryptedExtraFields.length === 0
    ) {
      return null;
    }

    const files = [
      ...new Set([
        ...passwordFields,
        ...sshTunnelPasswordFields,
        ...sshTunnelPrivateKeyFields,
        ...sshTunnelPrivateKeyPasswordFields,
      ]),
    ];

    return (
      <>
        <h5>{t('Database passwords')}</h5>
        <HelperMessage>{passwordsNeededMessage}</HelperMessage>
        {files.map(fileName => (
          <>
            {passwordFields?.indexOf(fileName) >= 0 && (
              <StyledContainer key={`password-for-${fileName}`}>
                <div className="control-label">
                  {t('%s PASSWORD', fileName.slice(10))}
                  <span className="required">*</span>
                </div>
                <Input
                  name={`password-${fileName}`}
                  autoComplete="off"
                  type="password"
                  value={passwords[fileName]}
                  onChange={event =>
                    setPasswords({
                      ...passwords,
                      [fileName]: event.target.value,
                    })
                  }
                />
              </StyledContainer>
            )}
            {sshTunnelPasswordFields?.indexOf(fileName) >= 0 && (
              <StyledContainer key={`ssh_tunnel_password-for-${fileName}`}>
                <div className="control-label">
                  {t('%s SSH TUNNEL PASSWORD', fileName.slice(10))}
                  <span className="required">*</span>
                </div>
                <Input
                  name={`ssh_tunnel_password-${fileName}`}
                  autoComplete="off"
                  type="password"
                  value={sshTunnelPasswords[fileName]}
                  onChange={event =>
                    setSSHTunnelPasswords({
                      ...sshTunnelPasswords,
                      [fileName]: event.target.value,
                    })
                  }
                  data-test="ssh_tunnel_password"
                />
              </StyledContainer>
            )}
            {sshTunnelPrivateKeyFields?.indexOf(fileName) >= 0 && (
              <StyledContainer key={`ssh_tunnel_private_key-for-${fileName}`}>
                <div className="control-label">
                  {t('%s SSH TUNNEL PRIVATE KEY', fileName.slice(10))}
                  <span className="required">*</span>
                </div>
                <Input.TextArea
                  name={`ssh_tunnel_private_key-${fileName}`}
                  autoComplete="off"
                  value={sshTunnelPrivateKeys[fileName]}
                  onChange={event =>
                    setSSHTunnelPrivateKeys({
                      ...sshTunnelPrivateKeys,
                      [fileName]: event.target.value,
                    })
                  }
                  data-test="ssh_tunnel_private_key"
                />
              </StyledContainer>
            )}
            {sshTunnelPrivateKeyPasswordFields?.indexOf(fileName) >= 0 && (
              <StyledContainer
                key={`ssh_tunnel_private_key_password-for-${fileName}`}
              >
                <div className="control-label">
                  {t('%s SSH TUNNEL PRIVATE KEY PASSWORD', fileName.slice(10))}
                  <span className="required">*</span>
                </div>
                <Input
                  name={`ssh_tunnel_private_key_password-${fileName}`}
                  autoComplete="off"
                  type="password"
                  value={sshTunnelPrivateKeyPasswords[fileName]}
                  onChange={event =>
                    setSSHTunnelPrivateKeyPasswords({
                      ...sshTunnelPrivateKeyPasswords,
                      [fileName]: event.target.value,
                    })
                  }
                  data-test="ssh_tunnel_private_key_password"
                />
              </StyledContainer>
            )}
          </>
        ))}
        {encryptedExtraFields.map(({ fileName, fields }) => (
          <StyledContainer key={`encrypted-extra-for-${fileName}`}>
            <div className="control-label">
              {t('%s ENCRYPTED EXTRA', fileName.slice(10))}
            </div>
            {fields.map(field => (
              <div key={`${fileName}-${field.path}`}>
                <div className="control-label">
                  {field.label}
                  <span className="required">*</span>
                </div>
                {/* A PEM key is unusable without its newlines. */}
                {isPrivateKeyField(field.path) ? (
                  <Input.TextArea
                    rows={4}
                    name={`encrypted-extra-${fileName}-${field.path}`}
                    value={encryptedExtraSecrets[fileName]?.[field.path] || ''}
                    onChange={event =>
                      setEncryptedExtraSecrets({
                        ...encryptedExtraSecrets,
                        [fileName]: {
                          ...encryptedExtraSecrets[fileName],
                          [field.path]: event.target.value,
                        },
                      })
                    }
                    data-test="encrypted_extra_secret"
                  />
                ) : (
                  <Input.Password
                    name={`encrypted-extra-${fileName}-${field.path}`}
                    value={encryptedExtraSecrets[fileName]?.[field.path] || ''}
                    onChange={event =>
                      setEncryptedExtraSecrets({
                        ...encryptedExtraSecrets,
                        [fileName]: {
                          ...encryptedExtraSecrets[fileName],
                          [field.path]: event.target.value,
                        },
                      })
                    }
                    data-test="encrypted_extra_secret"
                  />
                )}
              </div>
            ))}
          </StyledContainer>
        ))}
      </>
    );
  };

  const renderOverwriteConfirmation = () => {
    if (!needsOverwriteConfirm) {
      return null;
    }

    const confirmationWord = t('OVERWRITE');

    return (
      <>
        <StyledContainer>
          <div className="confirm-overwrite">{confirmOverwriteMessage}</div>
          <div className="control-label">
            {t('Type "%s" to confirm', confirmationWord)}
          </div>
          <Input
            data-test="overwrite-modal-input"
            id="overwrite"
            type="text"
            onChange={confirmOverwrite}
          />
          {resourceName === 'dashboard' && needsOverwriteConfirm && (
            <Checkbox
              checked={overwriteAll}
              onChange={e => setOverwriteAll(e.target.checked)}
            >
              {t(
                'Also overwrite all assets (charts, datasets, databases and annotation layers). Dataset columns, metrics and annotations missing from the file are deleted.',
              )}
            </Checkbox>
          )}
        </StyledContainer>
      </>
    );
  };

  const renderTimeRangeAdjustments = () => {
    if (!needsAdjustConfirm) {
      return null;
    }
    if (timeRangeAdjustments.length === 0) {
      return (
        <StyledContainer data-test="time-range-adjustments">
          <div>
            {t(
              'The changes needed changed since you reviewed them. No changes are needed any more.',
            )}
          </div>
        </StyledContainer>
      );
    }

    return (
      <StyledContainer data-test="time-range-adjustments">
        {timeRangeAdjustmentsChanged && (
          <div>
            {t(
              'The changes needed changed since you reviewed them. Review the new list.',
            )}
          </div>
        )}
        <div>
          {t(
            "The time ranges in this file don't fit the time range limits. Importing it makes these changes:",
          )}
        </div>
        <TimeRangeAdjustmentList
          adjustments={timeRangeAdjustments}
          showDashboard
        />
        <div>
          {t(
            'Adjust and import to import with these changes, or cancel to import nothing.',
          )}
        </div>
      </StyledContainer>
    );
  };

  const primaryButtonName = () => {
    if (needsAdjustConfirm && timeRangeAdjustments.length > 0) {
      return t('Adjust and import');
    }
    return needsOverwriteConfirm && !needsAdjustConfirm
      ? t('Overwrite')
      : t('Import');
  };

  // Show/hide
  if (isHidden && show) {
    setIsHidden(false);
  }

  return (
    <Modal
      name="model"
      className="import-model-modal"
      disablePrimaryButton={
        fileList.length === 0 ||
        (needsOverwriteConfirm && !confirmedOverwrite) ||
        (unknownFields.length > 0 && !ignoreUnknownFields) ||
        importingModel
      }
      onHandledPrimaryAction={onUpload}
      onHide={hide}
      primaryButtonName={primaryButtonName()}
      primaryButtonStyle={needsOverwriteConfirm ? 'danger' : 'primary'}
      width="750px"
      show={show}
      title={<ModalTitleWithIcon title={t('Import %s', resourceLabel)} />}
    >
      <StyledContainer>
        <Upload
          name="modelFile"
          id="modelFile"
          data-test="model-file-input"
          accept=".yaml,.json,.yml,.zip"
          fileList={fileList}
          onChange={changeFile}
          onRemove={removeFile}
          // upload is handled by hook
          customRequest={() => {}}
          disabled={importingModel}
        >
          <Button loading={importingModel}>{t('Select file')}</Button>
        </Upload>
      </StyledContainer>
      {errorMessage && (
        <ImportErrorAlert
          errorMessage={errorMessage}
          showDbInstallInstructions={false}
        />
      )}
      {renderPasswordFields()}
      {unknownFields.length > 0 && (
        <StyledContainer>
          <ImportUnknownFields
            unknownFields={unknownFields}
            ignoreUnknownFields={ignoreUnknownFields}
            onIgnoreUnknownFieldsChange={setIgnoreUnknownFields}
          />
        </StyledContainer>
      )}
      {renderOverwriteConfirmation()}
      {renderTimeRangeAdjustments()}
    </Modal>
  );
};

export type { ImportModelsModalProps };
