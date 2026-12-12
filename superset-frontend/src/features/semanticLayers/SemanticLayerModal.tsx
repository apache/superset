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
import {
  Form,
  Input,
  Select,
  Button,
  Loading,
  Flex,
} from '@superset-ui/core/components';
import { Alert } from '@apache-superset/core/components';
import { Icons } from '@superset-ui/core/components/Icons';
import { JsonForms } from '@jsonforms/react';
import { cellRegistryEntries } from '@great-expectations/jsonforms-antd-renderers';
import {
  StandardModal,
  ModalFormField,
  MODAL_STANDARD_WIDTH,
  MODAL_MEDIUM_WIDTH,
} from 'src/components/Modal';
import { styled } from '@apache-superset/core/theme';
import { renderers } from './jsonFormsHelpers';
import SemanticLayerSetupHelp from './SemanticLayerSetupHelp';
import useSemanticLayerConnect, {
  type SemanticLayerConnectOptions,
} from './useSemanticLayerConnect';

const ModalContent = styled.div`
  padding: ${({ theme }) => theme.sizeUnit * 4}px;

  .ant-form-item {
    margin-bottom: ${({ theme }) => theme.sizeUnit * 4}px;
  }
  .ant-form-item-label {
    padding-bottom: ${({ theme }) => theme.sizeUnit * 2}px;
  }
  .ant-form-item-extra {
    color: ${({ theme }) => theme.colorTextSecondary};
    font-size: ${({ theme }) => theme.fontSizeSM}px;
  }
  .ant-form-item-required::before {
    order: 1;
    margin-inline: ${({ theme }) => theme.sizeUnit / 2}px 0;
  }
  .ant-divider {
    display: none;
  }
`;

export default function SemanticLayerModal(props: SemanticLayerConnectOptions) {
  const { show, onHide } = props;
  const {
    isEditMode,
    isTypeStep,
    name,
    setName,
    selectedType,
    setSelectedType,
    types,
    typeStatus,
    fetchTypes,
    loading,
    saving,
    clearing,
    dirty,
    hasErrors,
    refreshingSchema,
    configSchema,
    uiSchema,
    formData,
    validationMode,
    formMiddleware,
    handleFormChange,
    handleReloadMetadata,
    handleBack,
    handleSave,
  } = useSemanticLayerConnect(props);

  const selectedProvider = types.find(type => type.id === selectedType);
  const selectedTypeName = selectedProvider?.name ?? '';
  const description = selectedProvider?.description;

  const title = isEditMode
    ? t('Edit %s', selectedTypeName || t('Semantic Layer'))
    : isTypeStep
      ? t('New Semantic Layer')
      : t('Configure %s', selectedTypeName);

  return (
    <StandardModal
      show={show}
      onHide={onHide}
      onSave={handleSave}
      title={title}
      icon={isEditMode ? <Icons.EditOutlined /> : <Icons.PlusOutlined />}
      width={isTypeStep ? MODAL_STANDARD_WIDTH : MODAL_MEDIUM_WIDTH}
      saveDisabled={
        isTypeStep
          ? !selectedType || typeStatus !== 'success' || loading
          : loading || saving || clearing || !name.trim() || hasErrors
      }
      saveText={isTypeStep ? undefined : isEditMode ? t('Save') : t('Create')}
      saveLoading={saving}
    >
      <ModalContent>
        <SemanticLayerSetupHelp />
        {loading ? (
          <Flex justify="center" align="center" style={{ minHeight: 200 }}>
            <Loading position="normal" />
          </Flex>
        ) : (
          <>
            {/* COPY-TBD: semantic setup guidance, pending product copy. */}
            {isTypeStep && typeStatus === 'loading' && (
              <p>
                <output>{t('Loading semantic layer types…')}</output>
              </p>
            )}
            {isTypeStep && typeStatus === 'error' && (
              <>
                <Alert
                  type="error"
                  role="alert"
                  showIcon
                  message={t(
                    'Unable to load semantic layer types. Try again or ask your administrator for help.',
                  )}
                />
                <Button onClick={fetchTypes}>{t('Try again')}</Button>
              </>
            )}
            {isTypeStep && typeStatus === 'success' && types.length === 0 && (
              <p>
                <output>
                  {t(
                    'No semantic layer types are available. Ask your administrator to check the semantic layer setup for this deployment.',
                  )}
                </output>
              </p>
            )}
            {isTypeStep &&
              typeStatus === 'success' &&
              types.length > 0 &&
              !selectedType && (
                <p>
                  {t(
                    'Choose a semantic layer type to see its setup information.',
                  )}
                </p>
              )}
            {typeof description === 'string' && description.trim() && (
              <p data-test="semantic-provider-description">{t(description)}</p>
            )}
            {isTypeStep ? (
              <ModalFormField label={t('Type')}>
                <Select
                  ariaLabel={t('Semantic layer type')}
                  placeholder={t('Select a semantic layer type')}
                  value={selectedType}
                  disabled={
                    typeStatus !== 'success' || types.length === 0 || loading
                  }
                  onChange={value => setSelectedType(value as string)}
                  options={types.map(type => ({
                    value: type.id,
                    label: type.name,
                  }))}
                  getPopupContainer={() => document.body}
                />
              </ModalFormField>
            ) : (
              <>
                {isEditMode && (
                  <Button
                    disabled={dirty || saving || clearing || refreshingSchema}
                    loading={clearing}
                    onClick={handleReloadMetadata}
                  >
                    {t('Reload metadata')}
                  </Button>
                )}
                {!isEditMode && (
                  <Button
                    buttonStyle="link"
                    icon={<Icons.CaretLeftOutlined iconSize="s" />}
                    onClick={handleBack}
                  >
                    {t('Back')}
                  </Button>
                )}
                <ModalFormField label={t('Name')} required>
                  <Input
                    disabled={clearing}
                    value={name}
                    onChange={e => setName(e.target.value)}
                    placeholder={t('Name of the semantic layer')}
                  />
                </ModalFormField>
                {configSchema && (
                  // Wrap in a form with autocomplete="off" so browsers do not
                  // autofill credential fields (service token, account, etc.).
                  <Form layout="vertical" autoComplete="off">
                    <JsonForms
                      middleware={formMiddleware}
                      readonly={clearing}
                      schema={configSchema}
                      uischema={uiSchema}
                      data={formData}
                      renderers={renderers}
                      cells={cellRegistryEntries}
                      config={{ refreshingSchema, formData }}
                      validationMode={validationMode}
                      onChange={handleFormChange}
                    />
                  </Form>
                )}
              </>
            )}
          </>
        )}
      </ModalContent>
    </StandardModal>
  );
}
