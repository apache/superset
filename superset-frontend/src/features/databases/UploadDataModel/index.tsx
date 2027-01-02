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
import {
  FunctionComponent,
  useEffect,
  useMemo,
  useRef,
  useState,
  ReactNode,
} from 'react';

import { t } from '@apache-superset/core/translation';
import {
  getClientErrorObject,
  selectClientErrorMessage,
  SupersetClient,
} from '@superset-ui/core';
import { SupersetTheme } from '@apache-superset/core/theme';
import {
  Button,
  Collapse,
  Form,
  Select,
  AsyncSelect,
  Modal,
  Row,
  Col,
  Input,
  InputNumber,
  Upload,
  type UploadChangeParam,
  type UploadFile,
  Typography,
} from '@superset-ui/core/components';
import { Switch, SwitchProps } from '@superset-ui/core/components/Switch';
import { Icons } from '@superset-ui/core/components/Icons';
import rison from 'rison';
import withToasts from 'src/components/MessageToasts/withToasts';
import { ModalTitleWithIcon } from 'src/components/ModalTitleWithIcon';
import {
  antDModalNoPaddingStyles,
  antDModalStyles,
  formStyles,
  StyledFormItem,
  StyledSwitchContainer,
} from './styles';
import ColumnsPreview from './ColumnsPreview';
import StyledFormItemWithTip from './StyledFormItemWithTip';
import { isBuiltInUploadFormat } from './uploadFormats';

type UploadType = 'csv' | 'excel' | 'columnar';

interface UploadDataModalProps {
  addDangerToast: (msg: string) => void;
  addSuccessToast: (msg: string) => void;
  onHide: () => void;
  show: boolean;
  allowedExtensions: string[];
  type: string;
  formatName?: string;
  fileListOverride?: File[];
}

const CSVSpecificFields = [
  'delimiter',
  'skip_initial_space',
  'skip_blank_lines',
  'day_first',
  'column_data_types',
  'column_dates',
  'decimal_character',
  'null_values',
  'index_column',
  'header_row',
  'rows_to_read',
  'skip_rows',
];

const ExcelSpecificFields = [
  'sheet_name',
  'column_dates',
  'decimal_character',
  'null_values',
  'index_column',
  'header_row',
  'rows_to_read',
  'skip_rows',
];

const ColumnarSpecificFields: string[] = [];

const AllSpecificFields = [
  ...CSVSpecificFields,
  ...ExcelSpecificFields,
  ...ColumnarSpecificFields,
];

const UploadTypeToSpecificFields: Record<UploadType, string[]> = {
  csv: CSVSpecificFields,
  excel: ExcelSpecificFields,
  columnar: ColumnarSpecificFields,
};

const getSpecificFields = (type: string) =>
  isBuiltInUploadFormat(type) ? UploadTypeToSpecificFields[type] : [];

const isFieldATypeSpecificField = (field: string, type: string) =>
  getSpecificFields(type).includes(field);

interface UploadSource {
  id: string;
  name: string;
}

interface UploadMetadata {
  items?: { sheet_name: string; column_names: string[] }[];
  sources?: UploadSource[];
}

interface UploadInfo {
  table_name: string;
  schema: string;
  sheet_name?: string;
  delimiter: string;
  already_exists: string;
  skip_initial_space: boolean;
  skip_blank_lines: boolean;
  day_first: boolean;
  decimal_character: string;
  null_values: Array<string>;
  header_row: string;
  rows_to_read: string | null;
  skip_rows: string;
  column_dates: Array<string>;
  index_column: string | null;
  dataframe_index: boolean;
  index_label: string;
  columns_read: Array<string>;
  column_data_types: string;
}

const defaultUploadInfo: UploadInfo = {
  table_name: '',
  schema: '',
  sheet_name: undefined,
  delimiter: ',',
  already_exists: 'fail',
  skip_initial_space: false,
  skip_blank_lines: false,
  day_first: false,
  decimal_character: '.',
  null_values: [],
  header_row: '0',
  rows_to_read: null,
  skip_rows: '0',
  column_dates: [],
  index_column: null,
  dataframe_index: false,
  index_label: '',
  columns_read: [],
  column_data_types: '',
};

const extensionsToLabel: Record<UploadType, string> = {
  csv: 'CSV',
  excel: 'Excel',
  columnar: 'Columnar',
};

export const validateUploadFileExtension = (
  file: Pick<UploadFile, 'name'>,
  allowedExtensions: string[],
) => {
  const extensionMatch = file.name.match(/.+\.([^.]+)$/);
  if (!extensionMatch) {
    return false;
  }

  const fileType = extensionMatch[1].toLowerCase();
  const lowerCaseAllowedExtensions = allowedExtensions.map(ext =>
    ext.toLowerCase(),
  );
  return lowerCaseAllowedExtensions.includes(fileType);
};

interface StyledSwitchContainerProps extends SwitchProps {
  label: string;
  dataTest: string;
  children?: ReactNode;
}

const SwitchContainer = ({
  label,
  dataTest,
  children,
  ...switchProps
}: StyledSwitchContainerProps) => (
  <StyledSwitchContainer>
    <Switch data-test={dataTest} {...switchProps} />
    <div className="switch-label">{label}</div>
    {children}
  </StyledSwitchContainer>
);

function UploadDataModalTitle({
  type,
  formatName,
}: {
  type: string;
  formatName?: string;
}) {
  const uploadTitles = {
    csv: t('CSV upload'),
    excel: t('Excel upload'),
    columnar: t('Columnar upload'),
  };
  const title = isBuiltInUploadFormat(type)
    ? uploadTitles[type]
    : t('%(format)s upload', { format: formatName ?? type });
  return <ModalTitleWithIcon title={title} />;
}

const UploadDataModal: FunctionComponent<UploadDataModalProps> = ({
  addDangerToast,
  addSuccessToast,
  onHide,
  show,
  allowedExtensions,
  type = 'csv',
  formatName,
  fileListOverride,
}) => {
  const [form] = Form.useForm();
  const [currentDatabaseId, setCurrentDatabaseId] = useState<number>(0);
  const [fileList, setFileList] = useState<UploadFile[]>([]);
  const [columns, setColumns] = useState<string[]>([]);
  const isExtension = !isBuiltInUploadFormat(type);
  const [sources, setSources] = useState<UploadSource[]>();
  const metadataRequest = useRef<AbortController | null>(null);
  useEffect(() => () => metadataRequest.current?.abort(), []);
  const [sheetNames, setSheetNames] = useState<string[]>([]);
  const [sheetsColumnNames, setSheetsColumnNames] = useState<
    Record<string, string[]>
  >({});
  const [delimiter, setDelimiter] = useState<string>(',');
  const [isLoading, setIsLoading] = useState<boolean>(false);
  const [currentSchema, setCurrentSchema] = useState<string | undefined>();
  const [currentDataframeIndex, setCurrentDataframeIndex] =
    useState<boolean>(false);
  const [previewUploadedFile, setPreviewUploadedFile] = useState<boolean>(true);
  const [fileLoading, setFileLoading] = useState<boolean>(false);
  const [activeKey, setActiveKey] = useState<string | string[]>('general');

  const createTypeToEndpointMap = (databaseId: number) =>
    `/api/v1/database/${databaseId}/upload/`;

  const nullValuesOptions = [
    {
      value: '""',
      label: 'Empty Strings ""',
    },
    {
      value: 'None',
      label: 'None',
    },
    {
      value: 'nan',
      label: 'nan',
    },
    {
      value: 'null',
      label: 'null',
    },
    {
      value: 'N/A',
      label: 'N/A',
    },
  ];

  const delimiterOptions = [
    {
      value: ',',
      label: 'Comma ","',
    },
    {
      value: ';',
      label: 'Semicolon ";"',
    },
    {
      value: '\t',
      label: 'Tab "\\t"',
    },
    {
      value: '|',
      label: 'Pipe',
    },
  ];

  const tableAlreadyExistsOptions = [
    {
      value: 'fail',
      label: 'Fail',
    },
    {
      value: 'replace',
      label: 'Replace',
    },
    {
      value: 'append',
      label: 'Append',
    },
  ];

  const onChangePreviewUploadedFile = (value: boolean) => {
    setPreviewUploadedFile(value);
  };

  const onChangeDatabase = (database: { value: number; label: string }) => {
    setCurrentDatabaseId(database?.value);
    setCurrentSchema(undefined);
    form.setFieldsValue({ schema: undefined });
  };

  const onChangeSchema = (schema: { value: string; label: string }) => {
    setCurrentSchema(schema?.value);
  };

  const onChangeDelimiter = (value: string) => {
    setDelimiter(value);
  };

  const clearModal = () => {
    metadataRequest.current?.abort();
    setSources(undefined);
    setFileList([]);
    setColumns([]);
    setCurrentSchema('');
    setCurrentDatabaseId(0);
    setSheetNames([]);
    setIsLoading(false);
    setDelimiter(',');
    setPreviewUploadedFile(true);
    setFileLoading(false);
    setSheetsColumnNames({});
    setCurrentDataframeIndex(false);
    form.resetFields();
  };

  const loadDatabaseOptions = useMemo(
    () =>
      (input = '', page: number, pageSize: number) => {
        const query = rison.encode_uri({
          filters: [
            {
              col: 'allow_file_upload',
              opr: 'eq',
              value: true,
            },
          ],
          page,
          page_size: pageSize,
        });
        return SupersetClient.get({
          endpoint: `/api/v1/database/?q=${query}`,
        }).then(response => {
          const list = response.json.result.map(
            (item: { id: number; database_name: string }) => ({
              value: item.id,
              label: item.database_name,
            }),
          );
          return { data: list, totalCount: response.json.count };
        });
      },
    [],
  );

  const loadSchemaOptions = useMemo(
    () =>
      (_input = '', _page: number, _pageSize: number) => {
        if (!currentDatabaseId) {
          return Promise.resolve({ data: [], totalCount: 0 });
        }
        return SupersetClient.get({
          endpoint: `/api/v1/database/${currentDatabaseId}/schemas/?q=(upload_allowed:!t)`,
        }).then(response => {
          const list = response.json.result.map((item: string) => ({
            value: item,
            label: item,
          }));
          return { data: list, totalCount: response.json.count };
        });
      },
    [currentDatabaseId],
  );

  const resetFileMetadata = () => {
    metadataRequest.current?.abort();
    setFileLoading(false);
    setSources(undefined);
    setColumns([]);
    setSheetNames([]);
    setSheetsColumnNames({});
    form.setFieldsValue({ sheet_name: undefined, source_id: undefined });
  };

  const loadFileMetadata = (file: File) => {
    const sheetName = form.getFieldValue('sheet_name');
    resetFileMetadata();
    if (!isExtension && !previewUploadedFile) {
      // Keep a sheet name typed by hand, but not one from the previous file.
      if (!sheetNames.includes(sheetName)) {
        form.setFieldsValue({ sheet_name: sheetName });
      }
      return;
    }
    if (!validateUploadFileExtension(file, allowedExtensions)) {
      return;
    }
    const controller = new AbortController();
    metadataRequest.current = controller;
    const formData = new FormData();
    formData.append('file', file);
    if (type === 'csv') {
      formData.append('delimiter', delimiter);
    }
    formData.append('type', type);
    setFileLoading(true);
    SupersetClient.post({
      endpoint: '/api/v1/database/upload_metadata/',
      body: formData,
      headers: { Accept: 'application/json' },
      signal: controller.signal,
    })
      .then(({ json }) => {
        if (controller.signal.aborted) return;

        const metadata = json.result as UploadMetadata | undefined;
        if (isExtension) {
          setSources(metadata?.sources ?? []);
          return;
        }
        const items = metadata?.items ?? [];
        setColumns(items[0]?.column_names ?? []);
        if (type === 'excel' && items.length) {
          const names = items.map(item => item.sheet_name);
          setSheetNames(names);
          form.setFieldsValue({ sheet_name: names[0] });
          setSheetsColumnNames(
            Object.fromEntries(
              items.map(item => [item.sheet_name, item.column_names]),
            ),
          );
        }
      })
      .catch(response =>
        getClientErrorObject(response).then(error => {
          if (!controller.signal.aborted) {
            addDangerToast(
              selectClientErrorMessage(error, t('Unable to inspect the file.')),
            );
          }
        }),
      )
      .finally(() => {
        if (!controller.signal.aborted) setFileLoading(false);
      });
  };

  const getAllFieldsNotInType = (): string[] => {
    const specificFields = getSpecificFields(type);
    return [...AllSpecificFields].filter(
      field => !specificFields.includes(field),
    );
  };

  const appendFormData = (
    formData: FormData,
    data: Record<string, unknown>,
  ) => {
    const allFieldsNotInType = getAllFieldsNotInType();
    Object.entries(data).forEach(([key, value]) => {
      if (
        !allFieldsNotInType.includes(key) &&
        !(isExtension && key === 'columns_read') &&
        value !== undefined &&
        value !== null
      ) {
        formData.append(key, String(value));
      }
    });
  };

  const onClose = () => {
    clearModal();
    onHide();
  };

  const onFinish = () => {
    const fields = form.getFieldsValue();
    delete fields.database;
    fields.schema = currentSchema;
    const mergedValues = { ...defaultUploadInfo, ...fields };
    if (
      isExtension &&
      !sources?.some(source => source.id === fields.source_id)
    ) {
      return;
    }
    const formData = new FormData();
    const file = fileList[0]?.originFileObj;
    if (file) {
      formData.append('file', file);
    }
    appendFormData(formData, mergedValues);
    setIsLoading(true);
    const endpoint = createTypeToEndpointMap(currentDatabaseId);
    formData.append('type', type);
    return SupersetClient.post({
      endpoint,
      body: formData,
      headers: { Accept: 'application/json' },
    })
      .then(() => {
        addSuccessToast(t('Data imported'));
        setIsLoading(false);
        onClose();
      })
      .catch(response =>
        getClientErrorObject(response).then(error => {
          addDangerToast(error.error || 'Error');
        }),
      )
      .finally(() => {
        setIsLoading(false);
      });
  };

  const onRemoveFile = (removedFile: UploadFile) => {
    setFileList(fileList.filter(file => file.uid !== removedFile.uid));
    resetFileMetadata();
    return false;
  };

  const onSheetNameChange = (value: string) => {
    setColumns(sheetsColumnNames[value] ?? []);
  };

  const columnsToOptions = () =>
    columns.map(column => ({
      value: column,
      label: column,
    }));

  const sheetNamesToOptions = () =>
    sheetNames.map(sheetName => ({
      value: sheetName,
      label: sheetName,
    }));

  const onChangeFile = (info: UploadChangeParam) => {
    const file = info.file.originFileObj;
    if (!file) return;
    setFileList([{ ...info.file, status: 'done' }]);
    loadFileMetadata(file);
  };

  useEffect(() => {
    if (show && fileListOverride?.length) {
      setFileList(
        fileListOverride.map(file => ({
          uid: file.name,
          name: file.name,
          originFileObj: file as UploadFile['originFileObj'],
          status: 'done' as const,
        })),
      );
      loadFileMetadata(fileListOverride[0]);
    }
  }, [fileListOverride, show]);

  useEffect(() => {
    const file = fileList[0]?.originFileObj;
    if (type === 'csv' && file instanceof File && previewUploadedFile) {
      loadFileMetadata(file);
    }
  }, [delimiter]);

  // Reset active panel to 'general' when modal is shown
  useEffect(() => {
    if (show) {
      setActiveKey('general');
    }
  }, [show]);

  const hasInvalidExtension =
    fileList.length > 0 &&
    !validateUploadFileExtension(fileList[0], allowedExtensions);
  const invalidExtensionMessage = t(
    'Upload a file with a valid extension. Valid: [%s]',
    allowedExtensions.join(','),
  );

  const validateUpload = () => {
    if (fileList.length === 0) {
      return Promise.reject(t('Uploading a file is required'));
    }
    if (hasInvalidExtension) {
      return Promise.reject(invalidExtensionMessage);
    }
    return Promise.resolve();
  };

  const validateDatabase = (
    _: unknown,
    value: { value: number; label: string } | null | undefined,
  ) => {
    if (!value?.value) {
      return Promise.reject(t('Selecting a database is required'));
    }
    return Promise.resolve();
  };

  const fileLabel = isBuiltInUploadFormat(type)
    ? extensionsToLabel[type]
    : (formatName ?? type);

  return (
    <Modal
      css={(theme: SupersetTheme) => [
        antDModalNoPaddingStyles,
        antDModalStyles(theme),
        formStyles(theme),
      ]}
      primaryButtonLoading={isLoading}
      disablePrimaryButton={isExtension && (fileLoading || !sources?.length)}
      name="database"
      data-test="upload-modal"
      onHandledPrimaryAction={form.submit}
      onHide={onClose}
      width="500px"
      primaryButtonName={t('Upload')}
      centered
      show={show}
      title={<UploadDataModalTitle type={type} formatName={formatName} />}
    >
      <Form
        form={form}
        onFinish={onFinish}
        data-test="dashboard-edit-properties-form"
        layout="vertical"
        initialValues={defaultUploadInfo}
      >
        <Collapse
          expandIconPosition="end"
          accordion
          activeKey={activeKey}
          onChange={key => setActiveKey(key)}
          defaultActiveKey="general"
          modalMode
          items={[
            {
              key: 'general',
              label: (
                <Typography.Text strong>
                  {t('General information')}
                </Typography.Text>
              ),
              children: (
                <>
                  <Row>
                    <Col span={24}>
                      <StyledFormItem
                        label={t('%(label)s file', {
                          label: fileLabel,
                        })}
                        name="file"
                        required
                        extra={
                          isExtension && hasInvalidExtension
                            ? invalidExtensionMessage
                            : undefined
                        }
                        rules={[{ validator: validateUpload }]}
                      >
                        <Upload
                          name="modelFile"
                          id="modelFile"
                          data-test="model-file-input"
                          accept={allowedExtensions
                            .map(ext => `.${ext}`)
                            .join(',')}
                          fileList={fileList}
                          onChange={onChangeFile}
                          onRemove={onRemoveFile}
                          // upload is handled by hook
                          customRequest={() => {}}
                        >
                          <Button
                            aria-label={t('Select')}
                            icon={<Icons.UploadOutlined />}
                            loading={fileLoading}
                          >
                            {t('Select')}
                          </Button>
                        </Upload>
                      </StyledFormItem>
                    </Col>
                  </Row>
                  {isExtension ? (
                    <Row>
                      <Col span={24}>
                        <StyledFormItem
                          label={t('Source')}
                          name="source_id"
                          rules={[
                            {
                              required: true,
                              message: t('Selecting a source is required'),
                            },
                          ]}
                          extra={
                            sources?.length === 0
                              ? t('No sources were found in this file.')
                              : undefined
                          }
                        >
                          <Select
                            ariaLabel={t('Select a source')}
                            placeholder={t('Select a source to upload')}
                            loading={fileLoading}
                            disabled={!sources?.length}
                            options={(sources ?? []).map(source => ({
                              value: source.id,
                              label: source.name,
                            }))}
                          />
                        </StyledFormItem>
                      </Col>
                    </Row>
                  ) : (
                    <>
                      <Row>
                        <Col span={24}>
                          <StyledFormItem>
                            <SwitchContainer
                              label={t('Preview uploaded file')}
                              dataTest="previewUploadedFile"
                              onChange={onChangePreviewUploadedFile}
                              checked={previewUploadedFile}
                            />
                          </StyledFormItem>
                        </Col>
                      </Row>
                      {previewUploadedFile && (
                        <Row>
                          <Col span={24}>
                            <ColumnsPreview columns={columns} />
                          </Col>
                        </Row>
                      )}
                    </>
                  )}
                  <Row>
                    <Col span={24}>
                      <StyledFormItem
                        label={t('Database')}
                        required
                        name="database"
                        rules={[{ validator: validateDatabase }]}
                      >
                        <AsyncSelect
                          ariaLabel={t('Select a database')}
                          options={loadDatabaseOptions}
                          onChange={onChangeDatabase}
                          allowClear
                          placeholder={t(
                            'Select a database to upload the file to',
                          )}
                        />
                      </StyledFormItem>
                    </Col>
                  </Row>
                  <Row>
                    <Col span={24}>
                      <StyledFormItem label={t('Schema')} name="schema">
                        <AsyncSelect
                          ariaLabel={t('Select a schema')}
                          options={loadSchemaOptions}
                          onChange={onChangeSchema}
                          allowClear
                          placeholder={t(
                            'Select a schema if the database supports this',
                          )}
                        />
                      </StyledFormItem>
                    </Col>
                  </Row>
                  <Row>
                    <Col span={24}>
                      <StyledFormItem
                        label={t('Table name')}
                        name="table_name"
                        required
                        rules={[
                          {
                            required: true,
                            message: t('Table name is required'),
                          },
                        ]}
                      >
                        <Input
                          aria-label={t('Table Name')}
                          name="table_name"
                          data-test="properties-modal-name-input"
                          type="text"
                          placeholder={t('Name of table to be created')}
                        />
                      </StyledFormItem>
                    </Col>
                  </Row>
                  {isFieldATypeSpecificField('delimiter', type) && (
                    <Row>
                      <Col span={24}>
                        <StyledFormItemWithTip
                          label={t('Delimiter')}
                          tip={t('Select a delimiter for this data')}
                          name="delimiter"
                        >
                          <Select
                            ariaLabel={t('Choose a delimiter')}
                            options={delimiterOptions}
                            onChange={onChangeDelimiter}
                            allowNewOptions
                          />
                        </StyledFormItemWithTip>
                      </Col>
                    </Row>
                  )}
                  {isFieldATypeSpecificField('sheet_name', type) && (
                    <Row>
                      <Col span={24}>
                        <StyledFormItem
                          label={t('Sheet name')}
                          name="sheet_name"
                        >
                          <Select
                            ariaLabel={t('Choose sheet name')}
                            options={sheetNamesToOptions()}
                            onChange={onSheetNameChange}
                            allowNewOptions
                            placeholder={t(
                              'Select a sheet name from the uploaded file',
                            )}
                          />
                        </StyledFormItem>
                      </Col>
                    </Row>
                  )}
                </>
              ),
            },
            {
              key: 'file-settings',
              label: (
                <Typography.Text strong>{t('File settings')}</Typography.Text>
              ),
              children: (
                <>
                  <Row>
                    <Col span={24}>
                      <StyledFormItemWithTip
                        label={t('If table already exists')}
                        tip={t(
                          'What should happen if the table already exists',
                        )}
                        name="already_exists"
                      >
                        <Select
                          ariaLabel={t('Choose already exists')}
                          options={tableAlreadyExistsOptions}
                          onChange={() => {}}
                        />
                      </StyledFormItemWithTip>
                    </Col>
                  </Row>
                  {isFieldATypeSpecificField('column_dates', type) && (
                    <Row>
                      <Col span={24}>
                        <StyledFormItem
                          label={t('Columns to be parsed as dates')}
                          name="column_dates"
                        >
                          <Select
                            ariaLabel={t(
                              'Choose columns to be parsed as dates',
                            )}
                            mode="multiple"
                            options={columnsToOptions()}
                            allowClear
                            allowNewOptions
                            placeholder={t(
                              'A comma separated list of columns that should be parsed as dates',
                            )}
                          />
                        </StyledFormItem>
                      </Col>
                    </Row>
                  )}
                  {isFieldATypeSpecificField('decimal_character', type) && (
                    <Row>
                      <Col span={24}>
                        <StyledFormItemWithTip
                          label={t('Decimal character')}
                          tip={t('Character to interpret as decimal point')}
                          name="decimal_character"
                        >
                          <Input type="text" />
                        </StyledFormItemWithTip>
                      </Col>
                    </Row>
                  )}
                  {isFieldATypeSpecificField('null_values', type) && (
                    <Row>
                      <Col span={24}>
                        <StyledFormItemWithTip
                          label={t('Null Values')}
                          tip={t(
                            'Choose values that should be treated as null. Warning: Hive database supports only a single value',
                          )}
                          name="null_values"
                        >
                          <Select
                            mode="multiple"
                            options={nullValuesOptions}
                            allowClear
                            allowNewOptions
                          />
                        </StyledFormItemWithTip>
                      </Col>
                    </Row>
                  )}
                  {isFieldATypeSpecificField('skip_initial_space', type) && (
                    <Row>
                      <Col span={24}>
                        <StyledFormItem name="skip_initial_space">
                          <SwitchContainer
                            label={t('Skip spaces after delimiter')}
                            dataTest="skipInitialSpace"
                          />
                        </StyledFormItem>
                      </Col>
                    </Row>
                  )}
                  {isFieldATypeSpecificField('skip_blank_lines', type) && (
                    <Row>
                      <Col span={24}>
                        <StyledFormItem name="skip_blank_lines">
                          <SwitchContainer
                            label={t(
                              'Skip blank lines rather than interpreting them as Not A Number values',
                            )}
                            dataTest="skipBlankLines"
                          />
                        </StyledFormItem>
                      </Col>
                    </Row>
                  )}
                  {isFieldATypeSpecificField('day_first', type) && (
                    <Row>
                      <Col span={24}>
                        <StyledFormItem name="day_first">
                          <SwitchContainer
                            label={t(
                              'DD/MM format dates, international and European format',
                            )}
                            dataTest="dayFirst"
                          />
                        </StyledFormItem>
                      </Col>
                    </Row>
                  )}
                </>
              ),
            },
            {
              key: 'columns',
              label: <Typography.Text strong>{t('Columns')}</Typography.Text>,
              children: (
                <>
                  {!isExtension && (
                    <Row>
                      <Col span={24}>
                        <StyledFormItem
                          label={t('Columns to read')}
                          name="columns_read"
                        >
                          <Select
                            ariaLabel={t('Choose columns to read')}
                            mode="multiple"
                            options={columnsToOptions()}
                            allowClear
                            allowNewOptions
                            placeholder={t(
                              'List of the column names that should be read',
                            )}
                          />
                        </StyledFormItem>
                      </Col>
                    </Row>
                  )}
                  {isFieldATypeSpecificField('column_data_types', type) && (
                    <Row>
                      <Col span={24}>
                        <StyledFormItemWithTip
                          label={t('Column data types')}
                          tip={t(
                            'A dictionary with column names and their data types if you need to change the defaults. Example: {"user_id":"int"}. Check Python\'s Pandas library for supported data types.',
                          )}
                          name="column_data_types"
                        >
                          <Input
                            aria-label={t('Column data types')}
                            type="text"
                          />
                        </StyledFormItemWithTip>
                      </Col>
                    </Row>
                  )}
                  <Row>
                    <Col span={24}>
                      <StyledFormItem name="dataframe_index">
                        <SwitchContainer
                          label={t('Create dataframe index')}
                          dataTest="dataFrameIndex"
                          onChange={setCurrentDataframeIndex}
                        />
                      </StyledFormItem>
                    </Col>
                  </Row>
                  {currentDataframeIndex &&
                    isFieldATypeSpecificField('index_column', type) && (
                      <Row>
                        <Col span={24}>
                          <StyledFormItemWithTip
                            label={t('Index column')}
                            tip={t(
                              'Column to use as the index of the dataframe. If None is given, Index label is used.',
                            )}
                            name="index_column"
                          >
                            <Select
                              ariaLabel={t('Choose index column')}
                              options={columns.map(column => ({
                                value: column,
                                label: column,
                              }))}
                              allowClear
                              allowNewOptions
                            />
                          </StyledFormItemWithTip>
                        </Col>
                      </Row>
                    )}
                  {currentDataframeIndex && (
                    <Row>
                      <Col span={24}>
                        <StyledFormItemWithTip
                          label={t('Index label')}
                          tip={t(
                            "Label for the index column. Don't use an existing column name.",
                          )}
                          name="index_label"
                        >
                          <Input aria-label={t('Index label')} type="text" />
                        </StyledFormItemWithTip>
                      </Col>
                    </Row>
                  )}
                </>
              ),
            },
            ...(isFieldATypeSpecificField('header_row', type) &&
            isFieldATypeSpecificField('rows_to_read', type) &&
            isFieldATypeSpecificField('skip_rows', type)
              ? [
                  {
                    key: 'rows',
                    label: (
                      <Typography.Text strong>{t('Rows')}</Typography.Text>
                    ),
                    children: (
                      <Row>
                        <Col span={8}>
                          <StyledFormItemWithTip
                            label={t('Header row')}
                            tip={t(
                              'Row containing the headers to use as column names (0 is first line of data).',
                            )}
                            name="header_row"
                            rules={[
                              {
                                required: true,
                                message: t('Header row is required'),
                              },
                            ]}
                          >
                            <InputNumber
                              aria-label={t('Header row')}
                              type="text"
                              min={0}
                            />
                          </StyledFormItemWithTip>
                        </Col>
                        <Col span={8}>
                          <StyledFormItemWithTip
                            label={t('Rows to read')}
                            tip={t(
                              'Number of rows of file to read. Leave empty (default) to read all rows',
                            )}
                            name="rows_to_read"
                          >
                            <InputNumber
                              aria-label={t('Rows to read')}
                              min={1}
                            />
                          </StyledFormItemWithTip>
                        </Col>
                        <Col span={8}>
                          <StyledFormItemWithTip
                            label={t('Skip rows')}
                            tip={t('Number of rows to skip at start of file.')}
                            name="skip_rows"
                            rules={[
                              {
                                required: true,
                                message: t('Skip rows is required'),
                              },
                            ]}
                          >
                            <InputNumber aria-label={t('Skip rows')} min={0} />
                          </StyledFormItemWithTip>
                        </Col>
                      </Row>
                    ),
                  },
                ]
              : []),
          ]}
        />
      </Form>
    </Modal>
  );
};

export default withToasts(UploadDataModal);
