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
import type { ReactNode } from 'react';
import { t } from '@apache-superset/core/translation';
import {
  Button,
  Flex,
  Form,
  Input,
  Loading,
  Typography,
} from '@superset-ui/core/components';
import { Alert } from '@apache-superset/core/components';
import { JsonForms } from '@jsonforms/react';
import { cellRegistryEntries } from '@great-expectations/jsonforms-antd-renderers';
import { ModalFormField } from 'src/components/Modal';
import { styled } from '@apache-superset/core/theme';
import {
  EditHeaderSubtitle,
  EditHeaderTitle,
  StyledFooterButton,
  StyledFormHeader,
  StyledStickyHeader,
} from '../databases/DatabaseModal/styles';
import { renderers } from './jsonFormsHelpers';
import { getSemanticLayerDocsUrl } from './SemanticLayerSetupHelp';
import { providerLabel } from './providerDisplay';
import type useSemanticLayerConnect from './useSemanticLayerConnect';

const StepContent = styled.div`
  padding: ${({ theme }) => theme.sizeUnit * 4}px;

  .ant-alert {
    margin-top: ${({ theme }) => theme.sizeUnit * 4}px;
  }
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

const STEP_COUNT = 3;

type SemanticLayerFlow = ReturnType<typeof useSemanticLayerConnect>;

export interface SemanticLayerStepsOptions {
  onHide: () => void;
  /**
   * The finish step's "Add semantic views" action for the new layer; the
   * button is hidden when omitted.
   */
  onAddViews?: (layerUuid: string) => void;
  /** The finish step's Finish action; closes when omitted. */
  onFinish?: (layerUuid: string) => void;
}

export interface SemanticLayerSteps {
  /** The host shows these steps instead of its own picker. */
  active: boolean;
  title: string;
  header: ReactNode;
  body: ReactNode;
  footer: ReactNode;
  /** Edit mode's Advanced tab, like Edit database; null otherwise. */
  advanced: ReactNode;
}

/**
 * Steps 2 and 3 of connecting a semantic layer, and the edit form, as pieces
 * the database modal places in its own header, body and footer. The host
 * renders step 1 with `SemanticLayerPicker`.
 */
export default function semanticLayerSteps(
  flow: SemanticLayerFlow,
  { onHide, onAddViews, onFinish }: SemanticLayerStepsOptions,
): SemanticLayerSteps {
  const {
    configurationDirty,
    configurationActions,
    runningActionId,
    handleConfigurationAction,
    view,
    created,
    name,
    setName,
    selectedType,
    types,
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
    saveError,
    editCreated,
  } = flow;
  const provider = types.find(type => type.id === selectedType);
  const busy = loading || saving || clearing || refreshingSchema;
  const configurationRequired =
    (!created && view !== 'edit') || configurationDirty;
  const requiredActionPending =
    configurationRequired &&
    configurationActions.some(
      action => action.required && action.status !== 'connected',
    );
  const docsUrl = getSemanticLayerDocsUrl();

  const stepHeader = (current: number, title: string, sub?: ReactNode) => (
    <StyledStickyHeader>
      <StyledFormHeader>
        <p className="helper-top">
          {t('STEP %(stepCurr)s OF %(stepLast)s', {
            stepCurr: current,
            stepLast: STEP_COUNT,
          })}
        </p>
        <Typography.Title level={4}>{title}</Typography.Title>
        {sub && <p className="helper-bottom">{sub}</p>}
      </StyledFormHeader>
    </StyledStickyHeader>
  );

  const description = provider?.description;
  const form = (
    <StepContent>
      {typeof description === 'string' && description.trim() && (
        <p data-test="semantic-provider-description">{t(description)}</p>
      )}
      <ModalFormField label={t('Display Name')} required>
        <Input
          aria-label={t('Display Name')}
          disabled={clearing || saving}
          value={name}
          onChange={event => setName(event.target.value)}
        />
      </ModalFormField>
      {configurationActions.map(action => (
        <ModalFormField key={action.id} label={action.label}>
          <Button
            buttonStyle="secondary"
            disabled={
              busy || action.status === 'connected' || runningActionId !== null
            }
            loading={runningActionId === action.id}
            onClick={() => handleConfigurationAction(action)}
          >
            {action.status === 'connected' ? t('Connected') : action.label}
          </Button>
          {action.message && <div>{action.message}</div>}
        </ModalFormField>
      ))}
      {configSchema && (
        // Wrap in a form with autocomplete="off" so browsers do not
        // autofill credential fields (service token, account, etc.).
        <Form layout="vertical" autoComplete="off">
          <JsonForms
            middleware={formMiddleware}
            // The save request already holds the form values.
            readonly={clearing || saving}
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
      {saveError && (
        <Alert
          type="error"
          role="alert"
          showIcon
          closable={false}
          message={saveError}
        />
      )}
    </StepContent>
  );

  const finish = onAddViews && (
    <StepContent>
      <Button
        buttonStyle="secondary"
        disabled={!created}
        onClick={() => created && onAddViews(created.uuid)}
      >
        {t('Add semantic views')}
      </Button>
    </StepContent>
  );

  const saveButton = (label: string) => (
    <StyledFooterButton
      key="save"
      buttonStyle="primary"
      onClick={handleSave}
      loading={saving}
      disabled={
        busy ||
        !name.trim() ||
        (hasErrors && configurationRequired) ||
        requiredActionPending
      }
    >
      {label}
    </StyledFooterButton>
  );

  const pieces = (): Pick<SemanticLayerSteps, 'header' | 'body' | 'footer'> => {
    switch (view) {
      case 'connected':
        return {
          header: stepHeader(
            3,
            t('Semantic layer connected'),
            onAddViews &&
              t('Add semantic views to chart its metrics and dimensions.'),
          ),
          body: finish,
          footer: (
            <>
              <StyledFooterButton
                key="back"
                buttonStyle="secondary"
                disabled={loading || saving}
                onClick={editCreated}
              >
                {t('Back')}
              </StyledFooterButton>
              <StyledFooterButton
                key="finish"
                buttonStyle="primary"
                disabled={loading}
                onClick={() =>
                  created && onFinish ? onFinish(created.uuid) : onHide()
                }
              >
                {t('Finish')}
              </StyledFooterButton>
            </>
          ),
        };
      case 'edit':
        return {
          header: (
            <StyledFormHeader>
              <EditHeaderTitle>{provider?.name}</EditHeaderTitle>
              <EditHeaderSubtitle>{name}</EditHeaderSubtitle>
            </StyledFormHeader>
          ),
          body: form,
          footer: (
            <>
              <StyledFooterButton
                key="close"
                buttonStyle="secondary"
                onClick={onHide}
              >
                {t('Close')}
              </StyledFooterButton>
              {saveButton(t('Save'))}
            </>
          ),
        };
      case 'create':
        return {
          header: stepHeader(
            2,
            t('Enter your %(provider)s connection details', {
              provider: provider ? providerLabel(provider) : '',
            }),
            docsUrl && (
              <a href={docsUrl} target="_blank" rel="noopener noreferrer">
                {t('Semantic layer setup guide')}
              </a>
            ),
          ),
          body: form,
          footer: (
            <>
              <StyledFooterButton
                key="back"
                buttonStyle="secondary"
                // A save in flight finishes on the step it started from.
                disabled={saving}
                onClick={handleBack}
              >
                {t('Back')}
              </StyledFooterButton>
              {/* After Back from the finish step this updates that layer. */}
              {saveButton(created ? t('Save') : t('Connect'))}
            </>
          ),
        };
      case 'picker':
        // The host renders the picker itself.
        return { header: null, body: null, footer: null };
    }
  };
  const { header, body, footer } = pieces();

  const reloadMetadata = (
    <StepContent>
      <Flex vertical gap="small" align="flex-start">
        <Typography.Text type="secondary">
          {t('Clear cached metadata so it is fetched again on next use.')}
        </Typography.Text>
        <Button
          buttonStyle="secondary"
          disabled={dirty || saving || clearing || refreshingSchema}
          loading={clearing}
          onClick={handleReloadMetadata}
        >
          {t('Reload metadata')}
        </Button>
      </Flex>
    </StepContent>
  );

  return {
    active: view !== 'picker' || loading,
    title:
      view === 'edit'
        ? t('Edit semantic layer')
        : t('Connect a semantic layer'),
    // While a request loads, the step shows a spinner and keeps its footer.
    header: loading ? null : header,
    body: loading ? (
      <Flex justify="center" align="center" style={{ minHeight: 200 }}>
        <Loading position="normal" />
      </Flex>
    ) : (
      body
    ),
    footer,
    // Once the edit form has loaded, like Edit database.
    advanced:
      view === 'edit' && !loading && configSchema ? reloadMetadata : null,
  };
}
