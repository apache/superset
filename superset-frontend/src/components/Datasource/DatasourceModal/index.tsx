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
import { FunctionComponent, useState, useEffect, useCallback } from 'react';
import { useSelector } from 'react-redux';
import { t } from '@apache-superset/core/translation';
import {
  SupersetClient,
  getClientErrorObject,
  SupersetError,
  isFeatureEnabled,
  FeatureFlag,
  DatasourceType,
} from '@superset-ui/core';
import { Alert } from '@apache-superset/core/components';
import { styled, useTheme, css } from '@apache-superset/core/theme';

import {
  Icons,
  Button,
  Checkbox,
  Loading,
  Modal,
  AsyncEsmComponent,
} from '@superset-ui/core/components';
import withToasts from 'src/components/MessageToasts/withToasts';
import { ErrorMessageWithStackTrace } from 'src/components';
import type { DatasetObject } from 'src/features/datasets/types';
import TimeRangeLimitsSection from 'src/components/TimeRangeLimits/TimeRangeLimitsSection';
import useTimeRangeLimits from 'src/components/TimeRangeLimits/useTimeRangeLimits';
import {
  fieldErrorsOf,
  splitExtra,
} from 'src/components/TimeRangeLimits/policyDraft';
import { withCertificationFields } from '../utils';
import { mapSubjectValuesToIds } from 'src/features/subjects/SubjectPicker';
import { announceIfDeferred } from 'src/core/deferredWrites';
import type { DatasourceModalProps } from '../types';
import { setDatasetCertification } from '../components/DatasourceEditor/datasetCertification';
import { partitionIssuesFromResponse } from '../components/DatasourceEditor/components/PartitionFilterMapping/utils';
import type { PartitionMappingIssue } from '../components/DatasourceEditor/components/PartitionFilterMapping/types';

const DatasourceEditor = AsyncEsmComponent(
  () => import('../components/DatasourceEditor'),
);

const MODAL_HEIGHT_VH = 90;
const MODAL_WIDTH_VW = 90;
const MODAL_MAX_WIDTH = 1600;
const TOP_MARGIN_VH = (100 - MODAL_HEIGHT_VH) / 2;

const StyledDatasourceModal = styled(Modal)`
  top: ${TOP_MARGIN_VH}vh;
  padding-bottom: 0;

  && .ant-modal-container {
    display: flex;
    flex-direction: column;
    height: 100%;
    max-height: ${MODAL_HEIGHT_VH}vh;
    margin-top: 0;
    margin-bottom: 0;
    min-height: min(500px, ${MODAL_HEIGHT_VH}vh);
    min-width: min(500px, ${MODAL_WIDTH_VW}vw);
  }

  && .ant-modal-body {
    flex: 1 1 auto;
    min-height: 0;
    overflow: auto;
    display: flex;
    flex-direction: column;
  }

  .ant-tabs-top {
    margin-top: -${({ theme }) => theme.sizeUnit * 4}px;
  }
`;

function splitForLimits<T extends { extra?: string }>(
  source: T,
  enabled: boolean,
): { source: T; keyAsRead: unknown } {
  if (!enabled) {
    return { source, keyAsRead: undefined };
  }
  const { extra, keyAsRead } = splitExtra(source.extra);
  return {
    source: extra === source.extra ? source : { ...source, extra },
    keyAsRead,
  };
}

function certifiedExtra(
  datasource: Pick<
    DatasetObject,
    | 'extra'
    | 'dataset_certification_changed'
    | 'certified_by'
    | 'certification_details'
  >,
): string | undefined {
  return datasource.dataset_certification_changed
    ? setDatasetCertification(datasource.extra, {
        certified_by: datasource.certified_by,
        certification_details: datasource.certification_details,
      })
    : datasource.extra;
}

export function buildExtraJsonObject(
  item: DatasetObject['metrics'][0] | DatasetObject['columns'][0],
) {
  const certification =
    item?.certified_by || item?.certification_details
      ? {
          certified_by: item?.certified_by,
          details: item?.certification_details,
        }
      : undefined;
  return JSON.stringify({
    certification,
    warning_markdown: item?.warning_markdown || undefined,
  });
}

const DatasourceModal: FunctionComponent<DatasourceModalProps> = ({
  addSuccessToast,
  datasource,
  etag,
  onDatasourceSave,
  onHide,
  show,
}) => {
  const theme = useTheme();
  const isSqla =
    datasource.type === DatasourceType.Table ||
    (datasource as { datasource_type?: string }).datasource_type === 'table';
  const limitsOn = isFeatureEnabled(FeatureFlag.TimeRangeLimits) && isSqla;
  const [opened] = useState(() => splitForLimits(datasource, limitsOn));
  const [keyAsRead, setKeyAsRead] = useState<unknown>(opened.keyAsRead);
  const [currentDatasource, setCurrentDatasource] = useState(opened.source);
  // SQL of the server snapshot the form started from. The caller's, unless
  // this modal read the dataset itself — then "did the SQL change?" has to be
  // asked against the snapshot the payload is actually built from.
  const [seededSql, setSeededSql] = useState<string | null | undefined>();
  const [versionEtag, setVersionEtag] = useState(etag);
  const [syncColumns, setSyncColumns] = useState(false);
  const currencies = useSelector<
    {
      common: {
        currencies: string[];
      };
    },
    string[]
  >(state => state.common?.currencies);
  const [errors, setErrors] = useState<any[]>([]);
  const [isSaving, setIsSaving] = useState(false);
  const [isEditing, setIsEditing] = useState<boolean>(false);
  const [hasPendingSync, setHasPendingSync] = useState(false);
  const [modal, contextHolder] = Modal.useModal();
  const [confirmModalOpen, setConfirmModalOpen] = useState(false);
  const [partitionServerIssues, setPartitionServerIssues] = useState<
    PartitionMappingIssue[]
  >([]);
  const [isLoadingDatasource, setIsLoadingDatasource] = useState(false);

  // Callers that read the dataset themselves (the dataset list) hand down the
  // ETag of that read. The rest — Explore, where `datasource` comes from the
  // page's bootstrap state — read it here, and must seed the form from the
  // *same* response: a payload built from an older snapshot than the ETag
  // guarding it would still be accepted, and would still clobber.
  useEffect(() => {
    setVersionEtag(etag);
    if (etag || !show || !datasource.id) {
      return undefined;
    }
    let cancelled = false;
    setIsLoadingDatasource(true);
    SupersetClient.get({
      endpoint: `/api/v1/dataset/${datasource.id}`,
    })
      .then(({ json, response }) => {
        if (cancelled) {
          return;
        }
        const seeded = {
          ...datasource,
          ...json.result,
          columns: withCertificationFields(json.result.columns),
        };
        const split = splitForLimits(seeded, limitsOn);
        setSeededSql(seeded.sql);
        setKeyAsRead(split.keyAsRead);
        setCurrentDatasource(split.source);
        setVersionEtag(response.headers.get('ETag') ?? undefined);
      })
      .catch(() => {
        // The read failed outright, so there is no fresher snapshot to edit
        // and no validator to send. Fall back to the caller's snapshot and an
        // unconditional save, which is what this modal did before the guard.
      })
      .finally(() => {
        if (!cancelled) {
          setIsLoadingDatasource(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [datasource.id, etag, show]);
  // A fresh read wins even when its SQL is `null` (a physical dataset).
  const baselineSql = seededSql === undefined ? datasource.sql : seededSql;
  // The API reports a physical dataset's SQL as `null`, the editor as `''`.
  const sqlChanged = (baselineSql ?? '') !== (currentDatasource.sql ?? '');

  const noTimeColumn = !(
    currentDatasource.columns?.some(column => column.is_dttm) ||
    currentDatasource.main_dttm_col
  );
  const limits = useTimeRangeLimits({
    level: 'dataset',
    id: currentDatasource.id,
    show,
    isSqla,
    keyAsRead,
    noTimeColumn,
  });
  const extraCheck = limits.loading
    ? undefined
    : limits.extraFor(certifiedExtra(currentDatasource));
  const saveErrors = [
    ...errors,
    ...new Set([
      ...limits.validationErrors(),
      ...(extraCheck && !extraCheck.ok && extraCheck.error
        ? [extraCheck.error]
        : []),
    ]),
  ];

  const buildPayload = (datasource: Record<string, any>, extra?: string) => {
    const payload: Record<string, any> = {
      table_name: datasource.table_name,
      database_id: datasource.database?.id,
      sql: datasource.sql,
      filter_select_enabled: datasource.filter_select_enabled,
      fetch_values_predicate: datasource.fetch_values_predicate,
      schema:
        datasource.tableSelector?.schema ??
        datasource.databaseSelector?.schema ??
        datasource.schema ??
        null,
      description: datasource.description,
      main_dttm_col: datasource.main_dttm_col ?? null,
      currency_code_column: datasource.currency_code_column ?? null,
      normalize_columns: datasource.normalize_columns,
      always_filter_main_dttm: datasource.always_filter_main_dttm,
      partition_column: datasource.partition_column ?? null,
      partition_mapped_column: datasource.partition_mapped_column ?? null,
      offset: datasource.offset,
      default_endpoint: datasource.default_endpoint,
      cache_timeout:
        datasource.cache_timeout === '' ? null : datasource.cache_timeout,
      is_sqllab_view: datasource.is_sqllab_view,
      template_params: datasource.template_params,
      extra,
      is_managed_externally: datasource.is_managed_externally,
      external_url: datasource.external_url,
      metrics: datasource?.metrics?.map(
        (metric: DatasetObject['metrics'][0]) => {
          const metricBody: any = {
            expression: metric.expression,
            description: metric.description,
            metric_name: metric.metric_name,
            metric_type: metric.metric_type,
            d3format: metric.d3format || null,
            currency: metric.currency,
            verbose_name: metric.verbose_name,
            warning_text: metric.warning_text,
            uuid: metric.uuid,
            extra: buildExtraJsonObject(metric),
          };
          if (!Number.isNaN(Number(metric.id))) {
            metricBody.id = metric.id;
          }
          return metricBody;
        },
      ),
      columns: datasource?.columns?.map(
        (column: DatasetObject['columns'][0]) => ({
          id: typeof column.id === 'number' ? column.id : undefined,
          column_name: column.column_name,
          type: column.type,
          advanced_data_type: column.advanced_data_type,
          verbose_name: column.verbose_name,
          description: column.description,
          expression: column.expression,
          filterable: column.filterable,
          groupby: column.groupby,
          is_active: column.is_active,
          is_dttm: column.is_dttm,
          python_date_format: column.python_date_format || null,
          partition_value_transform: column.partition_value_transform || null,
          partition_transform_is_monotonic: Boolean(
            column.partition_transform_is_monotonic,
          ),
          uuid: column.uuid,
          extra: buildExtraJsonObject(column),
        }),
      ),
      editors: mapSubjectValuesToIds(datasource.editors || []),
    };
    // Add folders if DATASET_FOLDERS feature is enabled
    if (isFeatureEnabled(FeatureFlag.DatasetFolders) && datasource.folders) {
      payload.folders = datasource.folders;
    }
    // Handle catalog based on database's allow_multi_catalog setting
    // If multi-catalog is disabled, don't include catalog in payload
    // The backend will use the default catalog
    // If multi-catalog is enabled, include the selected catalog
    if (datasource.database?.allow_multi_catalog) {
      payload.catalog = datasource.catalog;
    }
    return payload;
  };
  const onConfirmSave = async () => {
    const extra = limits.extraFor(certifiedExtra(currentDatasource));
    if (!extra.ok) {
      return;
    }
    // Pull out extra fields into the extra object
    setIsSaving(true);
    try {
      const saved = await SupersetClient.put({
        endpoint: `/api/v1/dataset/${currentDatasource.id}?override_columns=${sqlChanged && syncColumns}`,
        jsonPayload: buildPayload(currentDatasource, extra.extra),
        ...(versionEtag ? { headers: { 'If-Match': versionEtag } } : {}),
      });

      // Held. Re-reading would hand the editor the live dataset, silently
      // replacing what the author just wrote with what they changed it from.
      if (announceIfDeferred(saved, addSuccessToast)) {
        onHide();
        return;
      }

      const { json, response } = await SupersetClient.get({
        endpoint: `/api/v1/dataset/${currentDatasource?.id}`,
      });
      setVersionEtag(response.headers.get('ETag') ?? undefined);

      addSuccessToast(t('The dataset has been saved'));
      // eslint-disable-next-line no-param-reassign
      json.result.type = 'table';
      onDatasourceSave({
        ...json.result,
        editors: currentDatasource.editors,
      });
      onHide();
    } catch (response) {
      setIsSaving(false);
      if ((response as Response)?.status === 412) {
        modal.error({
          title: t('Dataset changed since you opened it'),
          okButtonProps: { danger: true, className: 'btn-danger' },
          content: t(
            'Someone else, or another one of your browser tabs, saved this ' +
              'dataset after you opened it. Saving now would undo those ' +
              'changes, so it was cancelled. Copy your edits, close this ' +
              'dialog, and reopen the dataset to reapply them.',
          ),
        });
        return;
      }
      const error = await getClientErrorObject(response);
      // A partition filter field the server refused is shown at that field,
      // in the editor, rather than in a dialog over the confirmation: the
      // reason is about something the owner has to change there. Only when
      // nothing else was refused, or the dialog would hide the rest.
      const fieldMessages: unknown = error.message;
      const partitionIssues = partitionIssuesFromResponse(fieldMessages);
      if (
        partitionIssues.length > 0 &&
        Object.keys(fieldMessages as object).length === partitionIssues.length
      ) {
        setPartitionServerIssues(partitionIssues);
        setConfirmModalOpen(false);
        return;
      }
      let errorResponse: SupersetError | undefined;
      let errorText: string | undefined;
      // sip-40 error response
      if (error?.errors?.length) {
        [errorResponse] = error.errors;
      } else if (typeof error.error === 'string') {
        // backward compatible with old error messages
        errorText = error.error;
      }
      if (limits.enabled) {
        const status = (response as Response | undefined)?.status;
        const fields =
          status === 400 || status === 422
            ? fieldErrorsOf(error.message, 'extra.time_range_limits.')
            : {};
        if (Object.keys(fields).length) {
          limits.setServerErrors(fields);
        } else if (
          status !== 400 &&
          status !== 422 &&
          limits.changed &&
          !noTimeColumn
        ) {
          limits.setSaveFailed(true);
        }
      }
      modal.error({
        title: t('Error saving dataset'),
        okButtonProps: { danger: true, className: 'btn-danger' },
        content: (
          <ErrorMessageWithStackTrace
            error={errorResponse}
            source="crud"
            fallback={errorText}
          />
        ),
      });
    }
  };

  const onDatasourceChange = (data: DatasetObject, err: Array<any>) => {
    // The server's verdict was about the payload it refused; any edit since
    // is a different one.
    setPartitionServerIssues(prev => (prev.length ? [] : prev));
    setCurrentDatasource({
      ...data,
      metrics: data?.metrics.map((metric: DatasetObject['metrics'][0]) => ({
        ...metric,
        is_certified: metric?.certified_by || metric?.certification_details,
      })),
    });
    setErrors(err);
  };

  const getSaveDialog = useCallback(
    () => (
      <div>
        <Alert
          css={theme => ({
            marginTop: theme.marginMD,
            marginBottom: theme.marginSM,
          })}
          type="warning"
          showIcon={false}
          message={t(`The dataset configuration exposed here
                affects all the charts using this dataset.
                Be mindful that changing settings
                here may affect other charts
                in undesirable ways.`)}
        />
        {sqlChanged && (
          <div
            css={theme => ({
              marginBottom: theme.marginMD,
            })}
          >
            <Alert
              css={theme => ({
                marginBottom: theme.marginSM,
              })}
              type="info"
              showIcon={false}
              message={t(`The dataset columns will be automatically synced
              based on the changes in your SQL query. If your changes don't
              impact the column definitions, you might want to skip this step.`)}
            />
            <Checkbox
              checked={syncColumns}
              onChange={() => {
                setSyncColumns(prev => !prev);
              }}
            />
            <span
              css={theme => ({
                marginLeft: theme.marginXS,
              })}
            >
              {t('Automatically sync columns')}
            </span>
          </div>
        )}
        {t('Are you sure you want to save and apply changes?')}
      </div>
    ),
    [sqlChanged, syncColumns],
  );

  useEffect(() => {
    if (sqlChanged) {
      setSyncColumns(true);
    }
  }, [sqlChanged]);

  const onClickSave = () => {
    setConfirmModalOpen(true);
  };

  const handleConfirmModalClose = () => {
    setConfirmModalOpen(false);
  };

  const handleConfirmSave = async () => {
    await onConfirmSave();
    // Note: on success, onConfirmSave calls onHide() which closes parent modal
    // On error, confirmModal stays open so user can see the error and try again or cancel
  };

  return (
    <StyledDatasourceModal
      show={show}
      onHide={onHide}
      width={`${MODAL_WIDTH_VW}vw`}
      maxWidth={`${MODAL_MAX_WIDTH}px`}
      title={
        <span>
          <Icons.EditOutlined
            iconSize="l"
            css={css`
              margin: auto ${theme.sizeUnit * 2}px auto 0;
            `}
            data-test="edit-alt"
          />
          {t('Edit Dataset ')}
          <strong>{currentDatasource.table_name}</strong>
        </span>
      }
      maskClosable={!isEditing}
      footer={
        <>
          <Button
            data-test="datasource-modal-cancel"
            buttonSize="small"
            buttonStyle="secondary"
            onClick={onHide}
          >
            {t('Cancel')}
          </Button>
          <Button
            buttonSize="small"
            buttonStyle="primary"
            data-test="datasource-modal-save"
            onClick={onClickSave}
            disabled={
              isSaving ||
              isLoadingDatasource ||
              limits.loading ||
              limits.saveWaiting ||
              saveErrors.length > 0 ||
              currentDatasource.is_managed_externally ||
              hasPendingSync
            }
            tooltip={
              currentDatasource.is_managed_externally
                ? t(
                    "This dataset is managed externally, and can't be edited in Superset",
                  )
                : saveErrors.length > 0
                  ? saveErrors.join('\n')
                  : hasPendingSync
                    ? t(
                        'Apply or Discard the changes from "Sync columns from source" first.',
                      )
                    : ''
            }
          >
            {t('Save')}
          </Button>
        </>
      }
      responsive
      resizable
      resizableConfig={{
        defaultSize: {
          width: `${MODAL_WIDTH_VW}vw`,
          height: `${MODAL_HEIGHT_VH}vh`,
        },
        maxWidth: `${MODAL_MAX_WIDTH}px`,
        maxHeight: `${MODAL_HEIGHT_VH}vh`,
      }}
      draggable
    >
      {isLoadingDatasource ? (
        <Loading />
      ) : (
        <DatasourceEditor
          showLoadingForImport
          height={500}
          datasource={currentDatasource}
          onChange={onDatasourceChange}
          setIsEditing={setIsEditing}
          onPendingSyncChange={setHasPendingSync}
          currencies={currencies}
          partitionServerIssues={partitionServerIssues}
          timeRangeLimits={
            limits.enabled && (
              <TimeRangeLimitsSection
                level="dataset"
                global={limits.global}
                globalLabels={limits.globalLabels}
                value={limits.value}
                stored={limits.stored}
                needsReview={limits.needsReview}
                eligibleTimeGrains={limits.eligibleTimeGrains}
                allowedTimeGrains={limits.allowedTimeGrains}
                timeGrainLabels={limits.timeGrainLabels}
                errors={limits.errors}
                state={limits.state}
                pending={limits.pending}
                checking={limits.checking}
                failure={limits.failure}
                saveFailed={limits.saveFailed}
                removing={limits.removing}
                showApplyNote={false}
                noTimeColumn={noTimeColumn}
                onChange={limits.onChange}
                onRetry={limits.retry}
                onRetrySave={onClickSave}
                onRemove={limits.remove}
                saveCheck={limits.saveCheck}
                onRetryCheck={limits.retryCheck}
              />
            )
          }
        />
      )}
      {contextHolder}
      <Modal
        title={t('Confirm save')}
        show={confirmModalOpen}
        onHide={handleConfirmModalClose}
        onHandledPrimaryAction={handleConfirmSave}
        primaryButtonName={t('Confirm')}
        primaryButtonLoading={isSaving}
      >
        {getSaveDialog()}
      </Modal>
    </StyledDatasourceModal>
  );
};

export default withToasts(DatasourceModal);
