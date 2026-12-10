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
import { useEffect, useRef, useState } from 'react';
import { useHistory } from 'react-router-dom';
import {
  ErrorTypeEnum,
  SupersetClient,
  getClientErrorObject,
  type SupersetError,
} from '@superset-ui/core';
import {
  Button,
  DropdownButton,
  Menu,
  Flex,
  Modal,
  Table,
} from '@superset-ui/core/components';
import { t } from '@apache-superset/core/translation';
import { useTheme } from '@apache-superset/core/theme';
import { Icons } from '@superset-ui/core/components/Icons';
import { useSingleViewResource } from 'src/views/CRUD/hooks';
import { logEvent } from 'src/logger/actions';
import { ErrorMessageWithStackTrace } from 'src/components';
import withToasts from 'src/components/MessageToasts/withToasts';
import {
  LOG_ACTIONS_DATASET_CREATION_EMPTY_CANCELLATION,
  LOG_ACTIONS_DATASET_CREATION_DATABASE_CANCELLATION,
  LOG_ACTIONS_DATASET_CREATION_SCHEMA_CANCELLATION,
  LOG_ACTIONS_DATASET_CREATION_TABLE_CANCELLATION,
  LOG_ACTIONS_DATASET_CREATION_SUCCESS,
} from 'src/logger/LogUtils';
import {
  tableReferenceKey,
  type TableReference,
} from 'src/SqlLab/components/TableExploreTree/types';
import { DatasetObject } from '../types';

interface FooterProps {
  url: string;
  addDangerToast: () => void;
  addSuccessToast: (msg: string) => void;
  datasetObject?: Partial<DatasetObject> | null;
  onDatasetAdd?: (dataset: DatasetObject) => void;
  hasColumns?: boolean;
  datasets?: (string | null | undefined)[] | undefined;
  onBusyChange?: (busy: boolean) => void;
  onRegistered?: () => void;
  onUpdateSelectedTables?: (tables: TableReference[]) => void;
  busy?: boolean;
  allSelectedExist?: boolean;
}

interface RegistrationResult {
  schema?: string | null;
  table_name: string;
  status: 'created' | 'skipped' | 'failed';
  uuid: string | null;
  message: string;
}

const INPUT_FIELDS = ['db', 'schema', 'table_name'];
const LOG_ACTIONS = [
  LOG_ACTIONS_DATASET_CREATION_EMPTY_CANCELLATION,
  LOG_ACTIONS_DATASET_CREATION_DATABASE_CANCELLATION,
  LOG_ACTIONS_DATASET_CREATION_SCHEMA_CANCELLATION,
  LOG_ACTIONS_DATASET_CREATION_TABLE_CANCELLATION,
];

function Footer({
  datasetObject,
  addDangerToast,
  addSuccessToast,
  hasColumns = false,
  datasets,
  onBusyChange,
  onRegistered,
  onUpdateSelectedTables,
  busy = false,
  allSelectedExist = false,
}: FooterProps) {
  const history = useHistory();
  const theme = useTheme();
  const [bulkLoading, setBulkLoading] = useState(false);
  const [bulkResults, setBulkResults] = useState<RegistrationResult[] | null>(
    null,
  );
  const [oauthError, setOauthError] = useState<SupersetError | null>(null);
  const selectedTables =
    datasetObject?.selected_tables ??
    (datasetObject?.table_names ?? []).map(table_name => ({
      schema: datasetObject?.schema ?? '',
      table_name,
    }));
  const isBulk = selectedTables.length > 1;
  const activeSourceRef = useRef({
    dbId: datasetObject?.db?.id,
    catalog: datasetObject?.catalog,
  });
  activeSourceRef.current = {
    dbId: datasetObject?.db?.id,
    catalog: datasetObject?.catalog,
  };
  const activeSelectedTablesRef = useRef(selectedTables);
  activeSelectedTablesRef.current = selectedTables;

  useEffect(() => {
    setOauthError(null);
  }, [datasetObject?.db?.id, datasetObject?.catalog]);
  const { createResource, state } = useSingleViewResource<
    Partial<DatasetObject>
  >('dataset', t('dataset'), addDangerToast);
  const { loading } = state;

  const createLogAction = (dataset: Partial<DatasetObject>) => {
    let totalCount = 0;
    const value = Object.keys(dataset).reduce((total, key) => {
      if (INPUT_FIELDS.includes(key) && dataset[key as keyof DatasetObject]) {
        totalCount += 1;
      }
      return totalCount;
    }, 0);

    return LOG_ACTIONS[value];
  };

  const cancelButtonOnClick = () => {
    if (!datasetObject) {
      logEvent(LOG_ACTIONS_DATASET_CREATION_EMPTY_CANCELLATION, {});
    } else {
      const logAction = createLogAction(datasetObject);
      logEvent(logAction, datasetObject);
    }
    history.goBack();
  };

  const tooltipText = t('Select a database table.');

  const onSave = (createChart: boolean = true) => {
    if (datasetObject) {
      const data = {
        database: datasetObject.db?.id,
        catalog: datasetObject.catalog,
        schema:
          datasetObject.db?.supports_schemas === false
            ? datasetObject.schema || null
            : datasetObject.schema,
        table_name: datasetObject.table_name,
      };
      onBusyChange?.(true);
      createResource(data)
        .then(response => {
          if (!response) {
            return;
          }
          if (typeof response === 'number') {
            logEvent(LOG_ACTIONS_DATASET_CREATION_SUCCESS, datasetObject);
            // When a dataset is created the response we get is its ID number
            if (createChart) {
              addSuccessToast(t('The dataset has been saved'));
              history.push(`/chart/add/?dataset_id=${response}`);
            } else {
              history.push('/tablemodelview/list/');
            }
            onRegistered?.();
          }
        })
        .finally(() => onBusyChange?.(false));
    }
  };

  const onSaveOnly = () => {
    onSave(false);
  };

  const onBulkSave = async () => {
    if (bulkLoading || !datasetObject?.db || selectedTables.length > 100)
      return;
    const requestSource = {
      dbId: datasetObject.db.id,
      catalog: datasetObject.catalog,
    };
    setOauthError(null);
    setBulkLoading(true);
    onBusyChange?.(true);
    const results: RegistrationResult[] = [];
    const processedKeys = new Set<string>();
    let oauthRedirectError: SupersetError | null = null;
    const groups = new Map<string, string[]>();
    selectedTables.forEach(({ schema, table_name }) => {
      groups.set(schema, [...(groups.get(schema) ?? []), table_name]);
    });
    try {
      for (const [schema, tables] of groups) {
        try {
          // Each schema uses the existing bulk API, which commits per table.
          // eslint-disable-next-line no-await-in-loop
          const { json } = await SupersetClient.post({
            endpoint: '/api/v1/dataset/bulk',
            jsonPayload: {
              database: datasetObject.db.id,
              catalog: datasetObject.catalog,
              schema:
                datasetObject.db.supports_schemas === false
                  ? schema || null
                  : schema,
              tables,
            },
          });
          tables.forEach(table_name =>
            processedKeys.add(tableReferenceKey({ schema, table_name })),
          );
          results.push(
            ...(json.results as RegistrationResult[]).map(result => ({
              ...result,
              schema,
            })),
          );
        } catch (err) {
          // eslint-disable-next-line no-await-in-loop
          const parsedError = await getClientErrorObject(err);
          const firstError = parsedError.errors?.[0];
          if (firstError?.error_type === ErrorTypeEnum.OAUTH2_REDIRECT) {
            oauthRedirectError = firstError;
            break;
          }
          tables.forEach(table_name =>
            processedKeys.add(tableReferenceKey({ schema, table_name })),
          );
          results.push(
            ...tables.map(table_name => ({
              schema,
              table_name,
              status: 'failed' as const,
              uuid: null,
              message: t(
                'Request failed. Check the dataset list before retrying.',
              ),
            })),
          );
        }
      }
      const isSameSource =
        activeSourceRef.current.dbId === requestSource.dbId &&
        activeSourceRef.current.catalog === requestSource.catalog;
      if (!isSameSource) {
        return;
      }
      const failedKeys = new Set(
        results
          .filter(result => result.status === 'failed')
          .map(result =>
            tableReferenceKey({
              schema: result.schema ?? '',
              table_name: result.table_name,
            }),
          ),
      );
      if (oauthRedirectError) {
        setOauthError(oauthRedirectError);
        if (results.length > 0) {
          setBulkResults(results);
          onUpdateSelectedTables?.(
            activeSelectedTablesRef.current.filter(table => {
              const key = tableReferenceKey(table);
              return !processedKeys.has(key) || failedKeys.has(key);
            }),
          );
          onRegistered?.();
        }
        return;
      }
      setBulkResults(results);
      onUpdateSelectedTables?.(
        activeSelectedTablesRef.current.filter(table =>
          failedKeys.has(tableReferenceKey(table)),
        ),
      );
      onRegistered?.();
    } finally {
      setBulkLoading(false);
      onBusyChange?.(false);
    }
  };

  const CREATE_DATASET_TEXT = t('Create and explore dataset');
  const CREATE_DATASET_ONLY_TEXT = t('Create dataset');
  const disabledCheck =
    !datasetObject?.table_name ||
    !hasColumns ||
    datasets?.includes(datasetObject?.table_name);

  const dropdownMenu = (
    <Menu
      items={[
        {
          key: 'create-only',
          onClick: onSaveOnly,
          label: CREATE_DATASET_ONLY_TEXT,
        },
      ]}
    />
  );

  return (
    <>
      {oauthError && (
        <ErrorMessageWithStackTrace
          error={oauthError}
          errorMitigationFunction={() => {
            setOauthError(null);
            onBulkSave();
          }}
          source="crud"
        />
      )}
      <Flex align="center" justify="flex-end" gap="8px">
        <Button
          buttonStyle="secondary"
          onClick={cancelButtonOnClick}
          disabled={bulkLoading || busy}
        >
          {t('Cancel')}
        </Button>
        {isBulk ? (
          <Button
            buttonStyle="primary"
            loading={bulkLoading}
            disabled={
              busy ||
              !datasetObject?.db ||
              selectedTables.length > 100 ||
              allSelectedExist
            }
            tooltip={
              selectedTables.length > 100
                ? t('Select up to 100 tables per request.')
                : allSelectedExist
                  ? t('All selected tables already have datasets.')
                  : undefined
            }
            onClick={onBulkSave}
          >
            {t('Create datasets')}
          </Button>
        ) : (
          <DropdownButton
            type="primary"
            disabled={disabledCheck || busy}
            loading={loading}
            tooltip={!datasetObject?.table_name ? tooltipText : undefined}
            onClick={() => onSave(true)}
            popupRender={() => dropdownMenu}
            icon={
              <Icons.DownOutlined
                iconSize="xs"
                iconColor={theme.colorTextLightSolid}
              />
            }
            trigger={['click']}
          >
            {CREATE_DATASET_TEXT}
          </DropdownButton>
        )}
      </Flex>
      <Modal
        show={bulkResults !== null}
        title={t('Dataset registration results')}
        onHide={() => setBulkResults(null)}
        width={800}
        footer={
          <Button
            buttonStyle="primary"
            onClick={() => history.push('/tablemodelview/list/')}
          >
            {t('View datasets')}
          </Button>
        }
      >
        <p>
          {t(
            '%s created, %s skipped, %s failed',
            bulkResults?.filter(result => result.status === 'created').length ??
              0,
            bulkResults?.filter(result => result.status === 'skipped').length ??
              0,
            bulkResults?.filter(result => result.status === 'failed').length ??
              0,
          )}
        </p>
        <Table<RegistrationResult>
          rowKey={result => JSON.stringify([result.schema, result.table_name])}
          data={bulkResults ?? []}
          columns={[
            { title: t('Schema'), dataIndex: 'schema' },
            { title: t('Table or view'), dataIndex: 'table_name' },
            {
              title: t('Status'),
              dataIndex: 'status',
              render: (status: RegistrationResult['status']) =>
                ({
                  created: t('Created'),
                  skipped: t('Skipped'),
                  failed: t('Failed'),
                })[status],
            },
            { title: t('Details'), dataIndex: 'message' },
          ]}
        />
      </Modal>
    </>
  );
}

export default withToasts(Footer);
