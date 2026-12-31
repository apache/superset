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
import { useCallback, useState, FormEvent } from 'react';
import { ModalTitleWithIcon } from 'src/components/ModalTitleWithIcon';
import { Radio, RadioChangeEvent } from '@superset-ui/core/components/Radio';
import {
  AsyncSelect,
  Button,
  Checkbox,
  Modal,
  Input,
  type SelectValue,
  Icons,
  Flex,
} from '@superset-ui/core/components';
import { t } from '@apache-superset/core/translation';
import {
  SupersetClient,
  JsonResponse,
  QueryResponse,
  QueryFormData,
  VizType,
  FeatureFlag,
  isFeatureEnabled,
  getClientErrorObject,
} from '@superset-ui/core';
import { styled } from '@apache-superset/core/theme';
import { extendedDayjs as dayjs } from '@superset-ui/core/utils/dates';
import { useAppDispatch } from 'src/SqlLab/hooks/useAppDispatch';
import { useAppSelector } from 'src/SqlLab/hooks/useAppSelector';
import rison from 'rison';
import { createDatasource } from 'src/SqlLab/actions/sqlLab';
import { addDangerToast } from 'src/components/MessageToasts/actions';
import {
  DatasetRadioState,
  EXPLORE_CHART_DEFAULT,
  type DatasetOptionAutocomplete,
} from 'src/SqlLab/types';
import { mountExploreUrl } from 'src/explore/exploreUtils';
import { postFormData } from 'src/explore/exploreUtils/formData';
import { URL_PARAMS } from 'src/constants';
import { isEmpty } from 'lodash-es';
import { clearDatasetCache } from 'src/utils/cachedSupersetGet';
import type Subject from 'src/types/Subject';
import { openInNewTab, redirect } from 'src/utils/navigationUtils';
import { mapSubjectValuesToIds } from 'src/features/subjects/SubjectPicker';

// Derived so it can't drift from what `getClientErrorObject` accepts.
type SaveErrorSource = Parameters<typeof getClientErrorObject>[0];

interface QueryDatabase {
  id?: number;
}

export type ExploreQuery = QueryResponse & {
  database?: QueryDatabase | null | undefined;
};

export interface ISimpleColumn {
  column_name?: string | null;
  name?: string | null;
  type?: string | null;
  is_dttm?: boolean | null;
}

export type Database = {
  backend: string;
  id: number;
  parameter: object;
};

export interface ISaveableDatasource {
  columns: ISimpleColumn[];
  name: string;
  dbId: number;
  sql: string;
  templateParams?: string | object | null;
  catalog?: string | null;
  schema?: string | null;
  database?: Database;
}

interface SaveDatasetModalProps {
  visible: boolean;
  onHide: () => void;
  buttonTextOnSave: string;
  buttonTextOnOverwrite: string;
  modalDescription?: string;
  datasource: ISaveableDatasource;
  openWindow?: boolean;
  formData?: Omit<QueryFormData, 'datasource'>;
}

const Styles = styled.div`
  ${({ theme }) => `
    .sdm-body {
      padding: ${theme.sizeUnit * 4}px ${theme.sizeUnit * 6}px;
    }

    .sdm-prompt {
      margin-bottom: ${theme.sizeUnit * 4}px;
      color: ${theme.colorTextSecondary};
    }

    .sdm-radio-group {
      display: flex;
      flex-direction: column;
      gap: ${theme.sizeUnit * 6}px;
    }

    .sdm-radio-option {
      display: flex;
      flex-direction: column;
      gap: ${theme.sizeUnit * 3}px;
    }

    .sdm-radio {
      margin: 0;
      .ant-radio {
        margin-right: ${theme.sizeUnit * 2}px;
      }
      .ant-radio-wrapper {
        color: ${theme.colorText};
      }
    }

    .sdm-form-field {
      margin-left: 0;
      max-width: 400px;
    }

    .sdm-overwrite-msg {
      padding: ${theme.sizeUnit * 4}px ${theme.sizeUnit * 6}px;
      text-align: center;
      color: ${theme.colorText};
    }
  `}
`;
type UpdateDatasetPayload = {
  dbId: number;
  datasetId: number;
  sql: string;
  columns: Array<Record<string, any>>;
  editors: number[];
  overrideColumns: boolean;
  templateParams?: string;
};

type DatasetOverwriteOption = DatasetOptionAutocomplete & {
  label: string;
};

const updateDataset = async ({
  dbId,
  datasetId,
  sql,
  columns,
  editors,
  overrideColumns,
  templateParams,
}: UpdateDatasetPayload) => {
  const endpoint = `api/v1/dataset/${datasetId}?override_columns=${overrideColumns}`;
  const headers = { 'Content-Type': 'application/json' };
  const body = JSON.stringify({
    sql,
    columns,
    editors,
    database_id: dbId,
    ...(templateParams !== undefined && { template_params: templateParams }),
  });

  const data: JsonResponse = await SupersetClient.put({
    endpoint,
    headers,
    body,
  });

  clearDatasetCache(datasetId);

  return data.json.result;
};

const UNTITLED = t('Untitled Dataset');

/**
 * Datasets are unique by database, catalog, schema and table name, so a label
 * built from anything less can be ambiguous — e.g. `examples.public.sales`.
 */
const qualifiedLabel = (dataset: {
  database?: { database_name?: string };
  catalog?: string | null;
  schema?: string | null;
  table_name: string;
}) =>
  [
    dataset.database?.database_name || undefined,
    dataset.catalog || undefined,
    // Keep the schema slot even when empty, or a catalog-only dataset
    // (`db.reporting..sales`) would read like a schema-only one.
    dataset.schema || '',
    dataset.table_name,
  ]
    .filter(part => part !== undefined)
    .join('.');

/**
 * Break a search typed against those labels into its parts. The trailing part
 * is the table name, unless the user has just typed a separator.
 */
const parseQualifiedSearch = (input: string) => {
  const parts = input.split('.').filter(Boolean);
  return {
    parts,
    tableSearch: input.endsWith('.') ? '' : (parts[parts.length - 1] ?? ''),
  };
};

// The filters param is only used to test jinja templates.
// Remove the special filters entry from the templateParams
// before saving the dataset.
const sanitizeTemplateParams = (
  templateParams: string | object | null | undefined,
): string | undefined => {
  if (typeof templateParams !== 'string') {
    return undefined;
  }
  try {
    const parsed = JSON.parse(templateParams) as Record<string, unknown>;
    // Remove the special _filters entry — it is only used to test jinja templates.
    const { _filters: _ignored, ...clean } = parsed;
    return JSON.stringify(clean);
  } catch (e) {
    // malformed templateParams, do not include it
    return undefined;
  }
};

export const SaveDatasetModal = ({
  visible,
  onHide,
  buttonTextOnSave,
  buttonTextOnOverwrite,
  modalDescription,
  datasource,
  openWindow = true,
  formData = {},
}: SaveDatasetModalProps) => {
  const defaultVizType = useAppSelector(
    state => state.common?.conf?.DEFAULT_VIZ_TYPE || VizType.Table,
  );

  const getDefaultDatasetName = () =>
    `${datasource?.name || UNTITLED} ${dayjs().format('L HH:mm:ss')}`;
  const [datasetName, setDatasetName] = useState(getDefaultDatasetName());
  const [newOrOverwrite, setNewOrOverwrite] = useState(
    DatasetRadioState.SaveNew,
  );
  const [shouldOverwriteDataset, setShouldOverwriteDataset] = useState(false);
  const [datasetToOverwrite, setDatasetToOverwrite] = useState<
    Partial<DatasetOverwriteOption>
  >({});
  const [selectedDatasetToOverwrite, setSelectedDatasetToOverwrite] = useState<
    SelectValue | undefined
  >(undefined);
  const [loading, setLoading] = useState<boolean>(false);

  const dispatch = useAppDispatch();
  const [includeTemplateParameters, setIncludeTemplateParameters] =
    useState(false);

  const createWindow = (url: string) => {
    // `url` is from `mountExploreUrl(..., includeAppRoot=true)`; the
    // navigationUtils helpers re-apply `ensureAppRoot` idempotently.
    if (openWindow) {
      openInNewTab(url);
    } else {
      redirect(url);
    }
  };
  const formDataWithDefaults = {
    ...EXPLORE_CHART_DEFAULT,
    ...formData,
  };
  const handleOverwriteDataset = async () => {
    // if user wants to overwrite a dataset we need to prompt them
    if (!shouldOverwriteDataset) {
      setShouldOverwriteDataset(true);
      return;
    }
    setLoading(true);

    const templateParams = includeTemplateParameters
      ? sanitizeTemplateParams(datasource?.templateParams)
      : undefined;

    try {
      const [, key] = await Promise.all([
        updateDataset({
          dbId: datasource?.dbId,
          datasetId: datasetToOverwrite.datasetId!,
          sql: datasource?.sql,
          columns: datasource?.columns?.map(
            (d: { column_name: string; type: string; is_dttm: boolean }) => ({
              column_name: d.column_name,
              type: d.type,
              is_dttm: d.is_dttm,
            }),
          ),
          editors: mapSubjectValuesToIds(datasetToOverwrite.editors || []),
          overrideColumns: true,
          templateParams,
        }),
        postFormData(datasetToOverwrite.datasetId!, 'table', {
          ...formDataWithDefaults,
          datasource: `${datasetToOverwrite.datasetId}__table`,
          ...(defaultVizType === VizType.Table && {
            all_columns: datasource?.columns?.map(column => column.column_name),
          }),
        }),
      ]);
      setLoading(false);

      const url = mountExploreUrl('base', {
        [URL_PARAMS.formDataKey.name]: key,
      });
      createWindow(url);

      setShouldOverwriteDataset(false);
      setDatasetName(getDefaultDatasetName());
      onHide();
    } catch (error) {
      setLoading(false);
      getClientErrorObject(error).then((e: { error: string }) => {
        dispatch(
          addDangerToast(
            e.error || t('An error occurred while overwriting the dataset'),
          ),
        );
      });
    }
  };

  const loadDatasetOverwriteOptions = useCallback(
    async (input: string, page: number, pageSize: number) => {
      // Only the table part can be filtered server-side — `database` is a
      // relationship the list endpoint cannot match on by name. Sending the
      // whole search as a `table_name` filter matches nothing once the user
      // types a separator; filterAutocompleteOption narrows the qualifiers.
      const { tableSearch } = parseQualifiedSearch(input);

      const queryParams = rison.encode_uri({
        filters: [
          {
            col: 'table_name',
            opr: 'ct',
            value: tableSearch,
          },
          {
            col: 'id',
            opr: 'is_editable',
            value: true,
          },
        ],
        order_column: 'changed_on_delta_humanized',
        order_direction: 'desc',
        page,
        page_size: pageSize,
      });

      return SupersetClient.get({
        endpoint: `/api/v1/dataset/?q=${queryParams}`,
      }).then(response => ({
        data: response.json.result.map(
          (r: {
            table_name: string;
            id: number;
            editors: Subject[];
            database?: { database_name?: string };
            catalog?: string | null;
            schema?: string | null;
          }) => ({
            // `id` is unique; `table_name` is not. Keying by the table name
            // collapses same-named datasets onto a single Select key.
            value: r.id,
            label: qualifiedLabel(r),
            datasetId: r.id,
            editors: r.editors,
          }),
        ),
        totalCount: response.json.count,
      }));
    },
    [],
  );

  const handleSaveInDataset = () => {
    setLoading(true);
    const selectedColumns = datasource?.columns ?? [];

    const templateParams = includeTemplateParameters
      ? sanitizeTemplateParams(datasource?.templateParams)
      : undefined;

    dispatch(
      createDatasource({
        sql: datasource.sql,
        dbId: (datasource.dbId ?? datasource?.database?.id) as number,
        catalog: datasource?.catalog ?? null,
        schema: datasource?.schema ?? '',
        templateParams,
        datasourceName: datasetName.trim(),
      }),
    )
      .then((data: { id: number }) => {
        clearDatasetCache(data.id);

        return postFormData(data.id, 'table', {
          ...formDataWithDefaults,
          datasource: `${data.id}__table`,
          ...(defaultVizType === VizType.Table && {
            all_columns: selectedColumns.map(column => column.column_name),
          }),
        });
      })
      .then((key: string) => {
        setLoading(false);
        const url = mountExploreUrl('base', {
          [URL_PARAMS.formDataKey.name]: key,
        });
        createWindow(url);
        setDatasetName(getDefaultDatasetName());
        onHide();
      })
      .catch((error?: SaveErrorSource) => {
        setLoading(false);
        // `createDatasource` already toasted the server's message and rejects
        // with nothing; only the chart-payload step needs its own.
        if (!error) {
          return;
        }
        getClientErrorObject(error).then(e =>
          dispatch(
            addDangerToast(e.error || t('An error occurred saving dataset')),
          ),
        );
      });
  };

  const handleOverwriteDatasetOption = (
    value: SelectValue,
    option: DatasetOverwriteOption,
  ) => {
    setDatasetToOverwrite(option);
    setSelectedDatasetToOverwrite(value);
  };

  const handleDatasetNameChange = (e: FormEvent<HTMLInputElement>) => {
    // @ts-expect-error
    setDatasetName(e.target.value);
  };

  const handleOverwriteCancel = () => {
    setShouldOverwriteDataset(false);
    setDatasetToOverwrite({});
  };

  const disableSaveAndExploreBtn =
    (newOrOverwrite === DatasetRadioState.SaveNew &&
      datasetName.trim().length === 0) ||
    (newOrOverwrite === DatasetRadioState.OverwriteDataset &&
      isEmpty(selectedDatasetToOverwrite));

  const filterAutocompleteOption = (
    inputValue: string,
    option: DatasetOverwriteOption,
  ) => {
    const label = option.label.toLowerCase();
    // Position-independent: a dataset may or may not have a catalog, and a
    // search skipping a part (`examples.sales`) should still match.
    return parseQualifiedSearch(inputValue.toLowerCase()).parts.every(part =>
      label.includes(part),
    );
  };

  return (
    <Modal
      show={visible}
      name={t('Save or Overwrite Dataset')}
      title={
        <ModalTitleWithIcon
          title={t('Save or Overwrite Dataset')}
          icon={<Icons.SaveOutlined />}
          data-test="save-or-overwrite-dataset-title"
        />
      }
      onHide={onHide}
      footer={
        <Flex align="center" justify="flex-end" gap="8px">
          {isFeatureEnabled(FeatureFlag.EnableTemplateProcessing) && (
            <div style={{ display: 'flex', alignItems: 'center' }}>
              <Checkbox
                checked={includeTemplateParameters}
                onChange={e =>
                  setIncludeTemplateParameters(e.target.checked ?? false)
                }
              />
              <span style={{ marginLeft: '5px' }}>
                {t('Include Template Parameters')}
              </span>
            </div>
          )}
          {newOrOverwrite === DatasetRadioState.SaveNew && (
            <Button
              disabled={disableSaveAndExploreBtn}
              buttonStyle="primary"
              onClick={handleSaveInDataset}
              loading={loading}
            >
              {buttonTextOnSave}
            </Button>
          )}
          {newOrOverwrite === DatasetRadioState.OverwriteDataset && (
            <>
              {shouldOverwriteDataset && (
                <Button onClick={handleOverwriteCancel}>{t('Back')}</Button>
              )}
              <Button
                className="md"
                buttonStyle="primary"
                onClick={handleOverwriteDataset}
                disabled={disableSaveAndExploreBtn}
                loading={loading}
              >
                {buttonTextOnOverwrite}
              </Button>
            </>
          )}
        </Flex>
      }
    >
      <Styles>
        {!shouldOverwriteDataset && (
          <div className="sdm-body">
            {modalDescription && (
              <div className="sdm-prompt">{modalDescription}</div>
            )}
            <Radio.Group
              onChange={(e: RadioChangeEvent) => {
                setNewOrOverwrite(Number(e.target.value));
              }}
              value={newOrOverwrite}
              className="sdm-radio-group"
            >
              <div className="sdm-radio-option">
                <Radio className="sdm-radio" value={1}>
                  {t('Save as new')}
                </Radio>
                <div className="sdm-form-field">
                  <Input
                    value={datasetName}
                    onChange={handleDatasetNameChange}
                    disabled={newOrOverwrite !== 1}
                    placeholder={t('Dataset name')}
                  />
                </div>
              </div>

              <div className="sdm-radio-option">
                <Radio className="sdm-radio" value={2}>
                  {t('Overwrite existing')}
                </Radio>
                <div className="sdm-form-field">
                  <AsyncSelect
                    allowClear
                    showSearch
                    placeholder={t('Select or type dataset name')}
                    ariaLabel={t('Existing dataset')}
                    onChange={handleOverwriteDatasetOption}
                    options={loadDatasetOverwriteOptions}
                    value={selectedDatasetToOverwrite}
                    filterOption={filterAutocompleteOption}
                    disabled={newOrOverwrite !== 2}
                    getPopupContainer={() => document.body}
                  />
                </div>
              </div>
            </Radio.Group>
          </div>
        )}
        {shouldOverwriteDataset && (
          <div className="sdm-overwrite-msg">
            {t('Are you sure you want to overwrite this dataset?')}
          </div>
        )}
      </Styles>
    </Modal>
  );
};
