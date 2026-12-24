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
import rison from 'rison';
import {
  useCallback,
  type ReactNode,
  useState,
  useEffect,
  useRef,
  useMemo,
  type JSX,
} from 'react';
import { connect, ConnectedProps } from 'react-redux';
import type { AnyAction } from 'redux';
import type { ThunkDispatch } from 'redux-thunk';
import { Radio } from '@superset-ui/core/components/Radio';
import {
  isFeatureEnabled,
  FeatureFlag,
  SupersetClient,
  getClientErrorObject,
  getExtensionsRegistry,
  isPercentD3Format,
} from '@superset-ui/core';
import { GenericDataType } from '@apache-superset/core/common';
import { t } from '@apache-superset/core/translation';
import { css, styled, useTheme } from '@apache-superset/core/theme';
import { Alert } from '@apache-superset/core/components';
import Tabs from '@superset-ui/core/components/Tabs';
import WarningIconWithTooltip from '@superset-ui/core/components/WarningIconWithTooltip';
import TableSelector from 'src/components/TableSelector';
import CheckboxControl from 'src/explore/components/controls/CheckboxControl';
import DateFilterControl from 'src/explore/components/controls/DateFilterControl';
import { getDatasetDefaultTimeFilter } from '@superset-ui/chart-controls';
import TextControl from 'src/explore/components/controls/TextControl';
import TextAreaControl from 'src/explore/components/controls/TextAreaControl';
import withToasts from 'src/components/MessageToasts/withToasts';
import CurrencyControl from 'src/explore/components/controls/CurrencyControl';
import {
  Badge,
  Button,
  Card,
  CertifiedBadge,
  Col,
  Divider,
  EditableTitle,
  Flex,
  FormLabel,
  Icons,
  InfoTooltip,
  Input,
  Loading,
  Row,
  SafeMarkdown,
  Select,
  Tooltip,
  Typography,
  Label,
  Modal,
} from '@superset-ui/core/components';
import { FilterableTable, ListViewFilterOperator } from 'src/components';
import {
  executeQuery,
  formatQuery,
  resetDatabaseState,
} from 'src/database/actions';
import Mousetrap from 'mousetrap';
import { clearDatasetCache } from 'src/utils/cachedSupersetGet';
import { makeUrl } from 'src/utils/navigationUtils';
import SubjectPicker, {
  normalizeSubjectsToPickerValues,
  type SubjectPickerValue,
} from 'src/features/subjects/SubjectPicker';
import { DatabaseSelector } from '../../../DatabaseSelector';
import type { DatabaseObject } from '../../../DatabaseSelector/types';
import SpatialControl from 'src/explore/components/controls/SpatialControl';
import CollectionTable from '../CollectionTable';
import Fieldset from '../Fieldset';
import Field from '../Field';
import {
  clearDanglingPartitionMapping,
  type ColumnMetadata,
  type ColumnUsageEntry,
  describeColumnSync,
  fetchColumnUsage,
  fetchSyncedColumns,
  listColumnUsage,
  updateColumns,
} from '../../utils';
import DatasetUsageTab, { type UsageChart } from './components/DatasetUsageTab';
import {
  PartitionColumnFields,
  PartitionMappingSection,
} from './components/PartitionFilterMapping';
import {
  applyImplicitMappingMove,
  applyMappingMove,
  clearMappingTransforms,
  clearUnmappedTransformsAcrossMove,
  defaultTransformFor,
  discardedMappedTransform,
  nextMappedColumnOverride,
  partitionFilterMappingEnabled,
  partitionMappingErrors,
  resolveMappedColumn,
} from './components/PartitionFilterMapping/utils';
import {
  DEFAULT_COLUMNS_FOLDER_UUID,
  DEFAULT_FOLDERS_COUNT,
  DEFAULT_METRICS_FOLDER_UUID,
  isDefaultFolder,
} from '../../FoldersEditor/constants';
import { validateFolders } from '../../FoldersEditor/folderValidation';
import {
  countAllFolders,
  filterFoldersByValidUuids,
} from '../../FoldersEditor/treeUtils';
import FoldersEditor from '../../FoldersEditor';
import { DatasourceFolder } from 'src/explore/components/DatasourcePanel/types';
import {
  getDatasetCertification,
  isDatasetExtraValid,
  parseExtra,
} from './datasetCertification';

const extensionsRegistry = getExtensionsRegistry();

// Type definitions

interface Currency {
  symbol?: string;
  symbolPosition?: string;
}

interface Metric {
  id?: number;
  uuid?: string;
  metric_name: string;
  expression?: string;
  verbose_name?: string;
  description?: string;
  d3format?: string;
  currency?: Currency;
  certified_by?: string;
  certification_details?: string;
  warning_markdown?: string;
  extra?: string;
}

interface Column {
  id?: number;
  uuid?: string;
  column_name: string;
  verbose_name?: string;
  description?: string;
  expression?: string;
  filterable?: boolean;
  groupby?: boolean;
  is_dttm?: boolean;
  type?: string;
  type_generic?: number;
  advanced_data_type?: string;
  python_date_format?: string;
  json?: string;
  certified_by?: string;
  certification_details?: string;
  is_certified?: boolean;
  partition_value_transform?: string | null;
  partition_transform_is_monotonic?: boolean;
}

interface Database {
  id: number;
  database_name?: string;
  name?: string;
  backend?: string;
}

interface SpatialConfig {
  name: string;
  type: string;
  config: Record<string, unknown> | null;
}

interface DatasourceObject {
  id?: number;
  datasource_name?: string;
  database?: Database;
  catalog?: string;
  schema?: string;
  table_name?: string;
  sql?: string;
  columns: Column[];
  metrics?: Metric[];
  editors: SubjectPickerValue[];
  main_dttm_col?: string;
  currency_code_column?: string;
  filter_select_enabled?: boolean;
  fetch_values_predicate?: string;
  description?: string;
  default_endpoint?: string;
  extra?: string;
  certified_by?: string;
  certification_details?: string;
  dataset_certification_changed?: boolean;
  datasource_type?: string;
  type?: string;
  offset?: number;
  cache_timeout?: number;
  normalize_columns?: boolean;
  always_filter_main_dttm?: boolean;
  partition_column?: string | null;
  partition_mapped_column?: string | null;
  // Engine-supplied pre-fill for a temporal column's value transform. Read-only.
  partition_value_transform_default?: string | null;
  // Whether the engine's tables are partition-directory laid out. Gates whether
  // the partition filter mapping UI is offered at all. Engine-supplied, read-only.
  supports_partition_filter_mapping?: boolean;
  template_params?: string;
  spatials?: SpatialConfig[];
  all_cols?: string[];
  folders?: DatasourceFolder[];
}

/**
 * Lift the certification and warning fields a metric keeps inside its `extra`
 * JSON blob onto the metric itself, which is the shape the editor's fields bind
 * to.
 *
 * Two entry points feed the editor two different metric shapes: the dataset
 * list hands over the API payload, where `extra` is still a JSON string, while
 * Explore hands over its bootstrap payload, where `SqlMetric.data` has already
 * flattened `extra` into `warning_markdown` and dropped the raw string. The
 * parsed blob is therefore only authoritative when `extra` is actually present;
 * otherwise the already-flattened value stands, instead of being reset to an
 * empty field.
 *
 * A malformed `extra` string is treated the same as an absent one (falls
 * through to the already-flattened value) rather than throwing, mirroring
 * the backend's own tolerance for bad `extra` JSON in
 * `CertificationMixin.get_extra_dict()`.
 */
export function hydrateMetricExtra(metric: Metric): Metric {
  const {
    certified_by: certifiedByMetric,
    certification_details: certificationDetails,
  } = metric;
  let parsedExtra;
  if (metric.extra) {
    try {
      parsedExtra = JSON.parse(metric.extra) || {};
    } catch {
      parsedExtra = undefined;
    }
  }
  const {
    certification: {
      details = undefined,
      certified_by: certifiedBy = undefined,
    } = {},
  } = parsedExtra || {};
  const warningMarkdown = parsedExtra
    ? parsedExtra.warning_markdown
    : metric.warning_markdown;
  return {
    ...metric,
    certification_details: certificationDetails || details,
    warning_markdown: warningMarkdown || '',
    certified_by: certifiedBy || certifiedByMetric,
  };
}

interface DatasourceEditorOwnProps {
  datasource: DatasourceObject;
  onChange?: (datasource: DatasourceObject, errors: string[]) => void;
  addSuccessToast: (msg: string) => void;
  addDangerToast: (msg: string) => void;
  setIsEditing?: (isEditing: boolean) => void;
  onPendingSyncChange?: (pending: boolean) => void;
  currencies?: string[];
  timeRangeLimits?: ReactNode;
}

interface QueryResultColumn {
  name: string;
  type: string;
  is_dttm?: boolean;
  type_generic?: number;
  is_hidden?: boolean;
  column_name: string;
}

interface QueryResult {
  status?: string;
  query_id?: string;
  data?: Record<string, unknown>[];
  columns?: QueryResultColumn[];
  selected_columns?: QueryResultColumn[];
  expanded_columns?: QueryResultColumn[];
  query?: {
    id?: string;
  };
}

interface DatabaseState {
  clientId?: string;
  queryRunning?: boolean;
  isLoading?: boolean;
  error?: string;
  queryResult?: QueryResult;
}

interface RootState {
  database?: DatabaseState;
}

interface AbortControllers {
  formatQuery: AbortController | null;
  formatSql: AbortController | null;
  syncMetadata: AbortController | null;
  fetchUsageData: AbortController | null;
}

// Component props interfaces
interface CollectionTabTitleProps {
  title: string;
  collection?: unknown[] | { length: number };
  count?: number;
}

interface ColumnCollectionTableProps {
  columns: Column[];
  onColumnsChange: (columns: Column[]) => void;
  editableColumnName?: boolean;
  showExpression?: boolean;
  allowAddItem?: boolean;
  allowEditDataType?: boolean;
  className?: string;
  itemGenerator?: () => Partial<Column>;
  columnLabelTooltips?: Record<string, string>;
  filterTerm?: string;
  filterFields?: string[];
  /**
   * Partition filter mapping. Only the physical columns table gets these --
   * a calculated column cannot be a partition key.
   */
  datasource?: DatasourceObject;
  onMoveMappingHere?: (columnName: string) => void;
  onRemoveMapping?: () => void;
  onMonotonicChange?: (columnName: string, isMonotonic: boolean) => void;
  /** Relayed from the mapped column's preview; see `PartitionColumnFields`. */
  onPreviewVerdict?: (mirrors: boolean | null) => void;
  expandedColumnName?: string | null;
  /** Bumped per reveal request, so the same column can be asked for twice. */
  expandedColumnNonce?: number;
}

interface StackedFieldProps {
  label: string;
  formElement: ReactNode;
}

interface FormContainerProps {
  children: ReactNode;
}

interface EditorsSelectorProps {
  datasource: DatasourceObject;
  onChange: (editors: SubjectPickerValue[]) => void;
}

const DatasourceContainer = styled.div`
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;

  .change-warning {
    margin: 16px 10px 0;
    color: ${({ theme }) => theme.colorWarning};
  }

  .change-warning .bold {
    font-weight: ${({ theme }) => theme.fontWeightStrong};
  }

  .form-group.has-feedback > .help-block {
    margin-top: 8px;
  }

  .form-group.form-group-md {
    margin-bottom: 8px;
  }
`;

const FlexRowContainer = styled.div`
  align-items: center;
  display: flex;

  svg {
    margin-right: ${({ theme }) => theme.sizeUnit}px;
  }
`;

const StyledTableTabs = styled(Tabs)`
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;

  .ant-tabs-body-holder {
    flex: 1;
    min-height: 0;
    overflow: auto;
    padding-top: ${({ theme }) => theme.paddingMD}px;
  }

  .ant-tabs-body {
    height: 100%;
  }

  .ant-tabs-content-active {
    height: 100%;
  }
`;

const StyledBadge = styled(Badge)`
  .ant-badge-count {
    line-height: ${({ theme }) => theme.sizeUnit * 4}px;
    height: ${({ theme }) => theme.sizeUnit * 4}px;
    margin-left: ${({ theme }) => theme.sizeUnit}px;
  }
`;

const EditLockContainer = styled.div`
  font-size: ${({ theme }) => theme.fontSizeSM}px;
  display: flex;
  align-items: center;
  padding: ${({ theme }) => theme.paddingSM}px 0;
  a {
    padding: 0 10px;
  }
`;

const ColumnButtonWrapper = styled.div`
  text-align: right;
  ${({ theme }) => `margin-bottom: ${theme.sizeUnit * 2}px`}
`;

const StyledLabelWrapper = styled.div`
  display: flex;
  align-items: center;
  /* Space the row's items (certified badge, column-name control, PARTITION tag)
     with a flex gap rather than a span margin: the name is rendered via
     EditableTitle/TextControl, not a plain span, so the old span-only rule left
     the tag touching the name. */
  gap: ${({ theme }) => theme.sizeUnit * 2}px;
`;

// The partition column is a technical key rather than something an analyst
// works with, so its row recedes. Muted, not hidden: an owner who wants the raw
// column exposed can still toggle it back on.
const StyledColumnsTableWrapper = styled.div`
  ${({ theme }) => `
    .partition-column-row > td {
      background-color: ${theme.colorFillQuaternary};
      color: ${theme.colorTextTertiary};
    }
    /* An expanded row sizes to its content, so a long line inside it -- an
       engine error, say, whose length we do not control -- widens the whole
       table and pushes everything past the modal edge. A zero max-width on
       the cell is the standard way to make it respect the table width and
       wrap instead. */
    .ant-table-expanded-row > td {
      max-width: 0;
    }
  `}
`;

const StyledTableTabWrapper = styled.div`
  .table > tbody > tr > td {
    vertical-align: middle;
  }

  &.wide-sql-layout {
    .datasource-key-cell {
      width: 30%;
    }

    .datasource-label-cell {
      width: 20%;
    }

    .datasource-sql-cell {
      width: 50%;
      min-width: 480px;
    }

    .datasource-sql-expression {
      width: 100%;
      min-width: 460px;
      max-width: none;
    }
  }

  .ant-tag {
    margin-top: ${({ theme }) => theme.sizeUnit}px;
  }
`;

const DefaultColumnSettingsContainer = styled.div`
  ${({ theme }) => css`
    margin-bottom: ${theme.sizeUnit * 4}px;
  `}
`;

const DefaultColumnSettingsTitle = styled.h4`
  ${({ theme }) => css`
    margin: 0 0 ${theme.sizeUnit * 2}px 0;
    font-size: ${theme.fontSizeLG}px;
    font-weight: ${theme.fontWeightStrong};
    color: ${theme.colorText};
  `}
`;

const FieldLabelWithTooltip = styled.div`
  ${({ theme }) => css`
    display: flex;
    align-items: center;
    gap: ${theme.sizeUnit}px;
    font-size: ${theme.fontSizeSM}px;
    color: ${theme.colorTextLabel};
  `}
`;

// Mirrors the Select's rendered height (sizeXL line-height plus antd's
// vertical padding and border); the date picker defaults to controlHeight.
// antd derives fontHeight as round(fontSize * lineHeight) but does not type
// it, so it is computed here from typed tokens.
// Remove if the two components are aligned upstream.
const DefaultTimeFilterField = styled(Flex)`
  ${({ theme }) => css`
    button[name='default_time_filter'] {
      height: ${
        theme.sizeXL +
        theme.controlHeight -
        Math.round(theme.fontSize * theme.lineHeight)
      }px;
    }
  `}
`;

const StyledButtonWrapper = styled.span`
  ${({ theme }) => `
    margin-top: ${theme.sizeUnit * 3}px;
    margin-left: ${theme.sizeUnit * 3}px;
    button>span>:first-of-type {
      margin-right: 0;
    }
  `}
`;

const checkboxGenerator = (
  d: unknown,
  onChange: (value: unknown) => void,
): ReactNode => (
  <CheckboxControl
    value={Boolean(d)}
    onChange={value => {
      onChange(value);
    }}
  />
);
const PYTHON_DATETIME_FORMAT_URL =
  'https://docs.python.org/3/library/datetime.html#strftime-strptime-behavior';
const ISO_8601_URL = 'https://en.wikipedia.org/wiki/ISO_8601';

const DATA_TYPES = [
  { value: 'STRING', label: t('STRING') },
  { value: 'NUMERIC', label: t('NUMERIC') },
  { value: 'DATETIME', label: t('DATETIME') },
  { value: 'BOOLEAN', label: t('BOOLEAN') },
];

const TABS_KEYS = {
  SOURCE: 'SOURCE',
  METRICS: 'METRICS',
  COLUMNS: 'COLUMNS',
  CALCULATED_COLUMNS: 'CALCULATED_COLUMNS',
  USAGE: 'USAGE',
  FOLDERS: 'FOLDERS',
  SETTINGS: 'SETTINGS',
  SPATIAL: 'SPATIAL',
};

const DATASOURCE_TYPES_ARR = [
  { key: 'physical', label: t('Physical (table or view)') },
  { key: 'virtual', label: t('Virtual (SQL)') },
];
const DATASOURCE_TYPES: Record<string, { key: string; label: string }> = {};
DATASOURCE_TYPES_ARR.forEach(o => {
  DATASOURCE_TYPES[o.key] = o;
});

function CollectionTabTitle({
  title,
  collection,
  count,
}: CollectionTabTitleProps): JSX.Element {
  const displayCount =
    count !== undefined ? count : collection ? collection.length : 0;
  return (
    <div
      css={{ display: 'flex', alignItems: 'center' }}
      data-test={`collection-tab-${title}`}
    >
      {title} <StyledBadge count={displayCount} showZero />
    </div>
  );
}

function FormContainer({ children }: FormContainerProps): JSX.Element {
  const { colorBgLayout } = useTheme();
  return (
    <Card padded style={{ backgroundColor: colorBgLayout }}>
      {children}
    </Card>
  );
}

function ColumnCollectionTable({
  columns,
  onColumnsChange,
  editableColumnName = false,
  showExpression = false,
  allowAddItem = false,
  allowEditDataType = false,
  itemGenerator = () => ({
    column_name: t('<new column>'),
    filterable: true,
    groupby: true,
  }),
  columnLabelTooltips,
  filterTerm,
  filterFields,
  datasource,
  onMoveMappingHere,
  onRemoveMapping,
  onMonotonicChange,
  onPreviewVerdict,
  expandedColumnName,
  expandedColumnNonce,
}: ColumnCollectionTableProps): JSX.Element {
  const tableColumns = [
    'column_name',
    ...(showExpression ? ['expression'] : []),
    ...(isFeatureEnabled(FeatureFlag.EnableAdvancedDataTypes)
      ? ['advanced_data_type']
      : []),
    'type',
    'is_dttm',
    'filterable',
    'groupby',
  ];

  const renderExpressionCell = (
    v: unknown,
    onChange: (value: unknown) => void,
  ): ReactNode => (
    <TextAreaControl
      initialValue={v as string}
      onChange={onChange}
      className="datasource-sql-expression"
      language="sql"
      offerEditInModal={false}
      minLines={5}
      textAreaStyles={{ minWidth: '100%', maxWidth: 'none' }}
      resize="both"
    />
  );

  const partitionMappingEnabled = partitionFilterMappingEnabled(datasource);
  const partitionColumn = partitionMappingEnabled
    ? datasource?.partition_column
    : null;

  // The two `itemRenderers` variants below differ only in which widget edits
  // the name, so the certified badge and the PARTITION tag are shared here
  // rather than written out four times.
  const renderColumnName =
    (EditControl: 'editableTitle' | 'textControl') =>
    (
      v: unknown,
      onItemChange: (value: any) => void,
      _: unknown,
      record: Column,
    ): ReactNode => (
      <StyledLabelWrapper>
        {record.is_certified && (
          <CertifiedBadge
            certifiedBy={record.certified_by}
            details={record.certification_details}
          />
        )}
        {editableColumnName ? (
          EditControl === 'editableTitle' ? (
            <EditableTitle
              canEdit
              title={v as string}
              onSaveTitle={onItemChange}
            />
          ) : (
            <TextControl value={v as string} onChange={onItemChange} />
          )
        ) : (
          (v as ReactNode)
        )}
        {partitionColumn === record.column_name && (
          <Tooltip
            title={t(
              'Filters on the mapped column are mirrored onto this column so the engine can prune partitions.',
            )}
          >
            <Label data-test="partition-tag">
              <Icons.FilterOutlined iconSize="s" /> {t('PARTITION')}
            </Label>
          </Tooltip>
        )}
      </StyledLabelWrapper>
    );

  return (
    <StyledColumnsTableWrapper>
      <CollectionTable
        tableColumns={tableColumns}
        sortColumns={tableColumns}
        allowDeletes
        allowAddItem={allowAddItem}
        itemGenerator={itemGenerator}
        collection={columns}
        columnLabelTooltips={columnLabelTooltips}
        filterTerm={filterTerm}
        filterFields={filterFields}
        rowClassName={record =>
          partitionColumn === record.column_name ? 'partition-column-row' : ''
        }
        expandItemWhere={
          expandedColumnName
            ? record => record.column_name === expandedColumnName
            : undefined
        }
        expandItemNonce={expandedColumnNonce}
        stickyHeader
        expandFieldset={
          <FormContainer>
            <Fieldset compact>
              {showExpression && (
                <Field
                  fieldKey="expression"
                  label={t('SQL expression')}
                  control={
                    <TextAreaControl
                      language="sql"
                      offerEditInModal={false}
                      maxLines={25}
                      debounceDelay={300}
                    />
                  }
                />
              )}
              <Field
                fieldKey="verbose_name"
                label={t('Label')}
                control={
                  <TextControl
                    controlId="verbose_name"
                    placeholder={t('Label')}
                  />
                }
              />
              <Field
                fieldKey="description"
                label={t('Description')}
                control={
                  <TextControl
                    controlId="description"
                    placeholder={t('Description')}
                  />
                }
              />
              {allowEditDataType && (
                <Field
                  fieldKey="type"
                  label={t('Data type')}
                  control={
                    <Select
                      ariaLabel={t('Data type')}
                      header={<FormLabel>{t('Data type')}</FormLabel>}
                      options={DATA_TYPES}
                      name="type"
                      allowNewOptions
                      allowClear
                    />
                  }
                />
              )}
              {isFeatureEnabled(FeatureFlag.EnableAdvancedDataTypes) ? (
                <Field
                  fieldKey="advanced_data_type"
                  label={t('Advanced data type')}
                  control={
                    <TextControl
                      controlId="advanced_data_type"
                      placeholder={t('Advanced Data type')}
                    />
                  }
                />
              ) : (
                <></>
              )}
              <Field
                fieldKey="python_date_format"
                label={t('Datetime format')}
                description={
                  <SafeMarkdown
                    // i18n: translate the whole sentence, including the link
                    // text; keep the [text](%(…)s) link syntax, the backticks
                    // and both placeholders unchanged
                    source={t(
                      'The pattern of timestamp format. For strings use ' +
                        '[Python datetime string pattern](%(python_url)s) ' +
                        'expression. A pattern that adheres to the ' +
                        '[ISO 8601](%(iso_url)s) standard works on every ' +
                        'database, since its lexicographical ordering ' +
                        'coincides with the chronological ordering. Other ' +
                        'patterns, such as day/month/year, work on string ' +
                        'columns in databases that can parse them, such as ' +
                        'PostgreSQL; elsewhere you will need to define an ' +
                        'expression and type for transforming the string ' +
                        'into a date or timestamp. Note currently time ' +
                        'zones are not supported. If time is stored in epoch ' +
                        'format, put `epoch_s`, `epoch_ms` or `epoch_us`. If ' +
                        'no pattern is specified we fall back to using the ' +
                        'optional defaults on a per database/column name ' +
                        'level via the extra parameter.',
                      {
                        python_url: PYTHON_DATETIME_FORMAT_URL,
                        iso_url: ISO_8601_URL,
                      },
                    )}
                  />
                }
                control={
                  <TextControl
                    controlId="python_date_format"
                    placeholder="%Y-%m-%d"
                  />
                }
              />
              <Field
                fieldKey="certified_by"
                label={t('Certified By')}
                description={t(
                  'Person or group that has certified this metric',
                )}
                control={
                  <TextControl
                    controlId="certified"
                    placeholder={t('Certified by')}
                  />
                }
              />
              <Field
                fieldKey="certification_details"
                label={t('Certification details')}
                description={t('Details of the certification')}
                control={
                  <TextControl
                    controlId="certificationDetails"
                    placeholder={t('Certification details')}
                  />
                }
              />
              {partitionMappingEnabled && datasource ? (
                <Field
                  fieldKey="partition_value_transform"
                  label={t('Partition filter mapping')}
                  // The section keys off the whole column record -- its name
                  // decides which of the three treatments it gets -- not just the
                  // transform it edits.
                  passItemToControl
                  control={
                    <PartitionMappingSection
                      datasource={datasource}
                      onMoveMappingHere={onMoveMappingHere ?? (() => {})}
                      onRemoveMapping={onRemoveMapping ?? (() => {})}
                      onMonotonicChange={onMonotonicChange ?? (() => {})}
                      onPreviewVerdict={onPreviewVerdict}
                    />
                  }
                />
              ) : (
                <></>
              )}
            </Fieldset>
          </FormContainer>
        }
        columnLabels={
          isFeatureEnabled(FeatureFlag.EnableAdvancedDataTypes)
            ? {
                column_name: t('Column'),
                expression: t('SQL expression'),
                advanced_data_type: t('Advanced data type'),
                type: t('Data type'),
                groupby: t('Is dimension'),
                is_dttm: t('Is temporal'),
                filterable: t('Is filterable'),
              }
            : {
                column_name: t('Column'),
                expression: t('SQL expression'),
                type: t('Data type'),
                groupby: t('Is dimension'),
                is_dttm: t('Is temporal'),
                filterable: t('Is filterable'),
              }
        }
        onChange={onColumnsChange}
        itemCellProps={{
          column_name: () => ({ className: 'datasource-key-cell' }),
          expression: () => ({ className: 'datasource-sql-cell' }),
        }}
        itemRenderers={
          isFeatureEnabled(FeatureFlag.EnableAdvancedDataTypes)
            ? {
                column_name: renderColumnName('editableTitle'),
                type: d => (d ? <Label>{String(d)}</Label> : null),
                advanced_data_type: d => <Label>{d as string}</Label>,
                expression: renderExpressionCell,
                is_dttm: checkboxGenerator,
                filterable: checkboxGenerator,
                groupby: checkboxGenerator,
              }
            : {
                column_name: renderColumnName('textControl'),
                type: d => (d ? <Label>{String(d)}</Label> : null),
                expression: renderExpressionCell,
                is_dttm: checkboxGenerator,
                filterable: checkboxGenerator,
                groupby: checkboxGenerator,
              }
        }
      />
    </StyledColumnsTableWrapper>
  );
}

function StackedField({ label, formElement }: StackedFieldProps): JSX.Element {
  return (
    <div>
      <div>
        <strong>{label}</strong>
      </div>
      <div>{formElement}</div>
    </div>
  );
}

function EditorsSelector({
  datasource,
  onChange,
}: EditorsSelectorProps): JSX.Element {
  return (
    <SubjectPicker
      relatedUrl="/api/v1/dataset/related/editors"
      ariaLabel={t('Select editors')}
      value={datasource.editors}
      onChange={value => onChange(value)}
      header={<FormLabel>{t('Editors')}</FormLabel>}
      allowClear
    />
  );
}
const ResultTable =
  extensionsRegistry.get('sqleditor.extension.resultTable') ?? FilterableTable;

// Matches the outermost COUNT(...) call's parens by depth, so a ratio like
// `COUNT(*) / COUNT(*)` isn't misclassified but a nested call like
// `COUNT(DISTINCT COALESCE(a, b))` is still recognized. Parens inside a
// quoted string literal (single- or double-quoted, with a doubled quote as
// an escaped quote) are ignored so they don't desync the depth count.
export const isCountExpression = (expression?: string): boolean => {
  const trimmed = expression?.trim();
  if (!trimmed || !/^count\s*\(/i.test(trimmed) || !trimmed.endsWith(')')) {
    return false;
  }
  let depth = 0;
  let stringDelimiter: string | null = null;
  for (let i = trimmed.indexOf('('); i < trimmed.length; i += 1) {
    const char = trimmed[i];
    if (stringDelimiter) {
      if (char === stringDelimiter && trimmed[i + 1] === stringDelimiter) {
        i += 1;
      } else if (char === stringDelimiter) {
        stringDelimiter = null;
      }
    } else if (char === "'" || char === '"') {
      stringDelimiter = char;
    } else if (char === '(') {
      depth += 1;
    } else if (char === ')') {
      depth -= 1;
      if (depth === 0) {
        return i === trimmed.length - 1;
      }
    }
  }
  return false;
};

function renderMetricFormatWarning(item: Record<string, any>): ReactNode {
  if (
    !isCountExpression(item.expression) ||
    !isPercentD3Format(item.d3format)
  ) {
    return null;
  }
  return (
    <Alert
      css={themeParam => ({ marginBottom: themeParam.sizeUnit * 4 })}
      type="warning"
      showIcon
      message={t(
        'This metric is a count, but its D3 format is a percentage. ' +
          'Percent formats multiply the value by 100, which will make a ' +
          'raw count render as a misleadingly large number.',
      )}
    />
  );
}

// Redux connector types
interface QueryPayload {
  client_id?: string;
  database_id: number;
  runAsync: boolean;
  catalog?: string;
  schema?: string;
  sql: string;
  tmp_table_name: string;
  select_as_cta: boolean;
  ctas_method: string;
  queryLimit: number;
  expand_data: boolean;
}

interface FormatQueryResponse {
  json: {
    result: string;
  };
}

const mapDispatchToProps = (
  dispatch: ThunkDispatch<RootState, unknown, AnyAction>,
) => ({
  runQuery: (payload: QueryPayload) =>
    dispatch(executeQuery(payload as Parameters<typeof executeQuery>[0])),
  resetQuery: () => dispatch(resetDatabaseState()),
  formatQuery: (
    sql: string,
    options: { signal: AbortSignal },
  ): Promise<FormatQueryResponse> =>
    dispatch(
      formatQuery(sql, options),
    ) as unknown as Promise<FormatQueryResponse>,
});

const mapStateToProps = (state: RootState) => ({
  database: state?.database,
});

const connector = connect(mapStateToProps, mapDispatchToProps);
type PropsFromRedux = ConnectedProps<typeof connector>;

type DatasourceEditorProps = DatasourceEditorOwnProps & PropsFromRedux;

function DatasourceEditor({
  datasource: propsDatasource,
  onChange = () => {},
  addSuccessToast,
  addDangerToast,
  setIsEditing = () => {},
  onPendingSyncChange,
  timeRangeLimits,
  database,
  runQuery,
  resetQuery,
  formatQuery: formatQueryAction,
}: DatasourceEditorProps) {
  const theme = useTheme();
  const isComponentMounted = useRef(false);
  const isInitialMount = useRef(true);
  const prevPropsDatasourceRef = useRef(propsDatasource);
  const isSyncingColumnsFromProps = useRef(false);
  const pendingTableSync = useRef(false);
  const abortControllers = useRef<AbortControllers>({
    formatQuery: null,
    formatSql: null,
    syncMetadata: null,
    fetchUsageData: null,
  });

  // Initialize datasource state with transformed editors and metrics
  const [datasource, setDatasource] = useState<DatasourceObject>(() => ({
    ...propsDatasource,
    ...getDatasetCertification(propsDatasource.extra),
    editors: normalizeSubjectsToPickerValues(propsDatasource.editors || []),
    metrics: propsDatasource.metrics?.map(hydrateMetricExtra),
  }));

  const [errors, setErrors] = useState<string[]>([]);
  const [isSqla] = useState(
    propsDatasource.datasource_type === 'table' ||
      propsDatasource.type === 'table',
  );
  // Captured once when the editor opens: onChange round-trips through the
  // parent (e.g. DatasourceModal) and echoes the edit back down as a new
  // `datasource` prop, so comparing against the live prop would immediately
  // erase the "just toggled" signal this baseline is used to detect.
  const [normalizeColumnsBaseline] = useState(
    propsDatasource.normalize_columns,
  );
  const [isEditMode, setIsEditMode] = useState(false);
  const [databaseColumns, setDatabaseColumns] = useState<Column[]>(
    propsDatasource.columns.filter(col => !col.expression),
  );
  const [calculatedColumns, setCalculatedColumns] = useState<Column[]>(
    propsDatasource.columns.filter(col => !!col.expression),
  );
  const [folders, setFolders] = useState<DatasourceFolder[]>(
    propsDatasource.folders || [],
  );
  const [folderCount, setFolderCount] = useState(() => {
    const savedFolders = propsDatasource.folders || [];
    const savedCount = countAllFolders(savedFolders);
    const hasDefaultsSaved = savedFolders.some(f => isDefaultFolder(f.uuid));
    return savedCount + (hasDefaultsSaved ? 0 : DEFAULT_FOLDERS_COUNT);
  });
  const [metadataLoading, setMetadataLoading] = useState(false);
  // Fetched source columns awaiting Apply/Discard; the diff is computed at render.
  const [pendingSync, setPendingSync] = useState<ColumnMetadata[] | null>(null);
  const [columnUsage, setColumnUsage] = useState<
    ColumnUsageEntry[] | 'loading' | 'failed' | null
  >(null);
  // How the next `syncMetadata` call runs: as a preview, or from fetched columns.
  const previewNextSync = useRef(false);
  const prefetchedColumns = useRef<ColumnMetadata[] | null>(null);
  // Lets edit mode cancel a preview without cancelling a table-change sync.
  const previewRequest = useRef<AbortController | null>(null);
  const syncButtonRef = useRef<HTMLElement>(null);
  const applyButtonRef = useRef<HTMLElement>(null);
  const previewWasOpen = useRef(false);
  const [activeTabKey, setActiveTabKey] = useState(TABS_KEYS.SOURCE);
  const [datasourceType, setDatasourceType] = useState(
    propsDatasource.sql
      ? DATASOURCE_TYPES.virtual.key
      : DATASOURCE_TYPES.physical.key,
  );
  const [usageCharts, setUsageCharts] = useState<UsageChart[]>([]);
  const [usageChartsCount, setUsageChartsCount] = useState(0);
  const [metricSearchTerm, setMetricSearchTerm] = useState('');
  const [columnSearchTerm, setColumnSearchTerm] = useState('');
  const [calculatedColumnSearchTerm, setCalculatedColumnSearchTerm] =
    useState('');

  const findDuplicates = useCallback(
    <T,>(arr: T[], accessor: (obj: T) => string): string[] => {
      const seen: Record<string, null> = {};
      const dups: string[] = [];
      arr.forEach((obj: T) => {
        const item = accessor(obj);
        if (item in seen) {
          dups.push(item);
        } else {
          seen[item] = null;
        }
      });
      return dups;
    },
    [],
  );

  const validate = useCallback(
    (callback: (validationErrors: string[]) => void) => {
      let validationErrors: string[] = [];
      let dups: string[];

      // Looking for duplicate column_name
      dups = findDuplicates(datasource.columns, obj => obj.column_name);
      validationErrors = validationErrors.concat(
        dups.map(name => t('Column name [%s] is duplicated', name)),
      );

      // Looking for duplicate metric_name
      dups = findDuplicates(datasource.metrics ?? [], obj => obj.metric_name);
      validationErrors = validationErrors.concat(
        dups.map(name => t('Metric name [%s] is duplicated', name)),
      );

      // Making sure calculatedColumns have an expression defined
      const noFilterCalcCols = calculatedColumns.filter(
        col => !col.expression && !col.json,
      );
      validationErrors = validationErrors.concat(
        noFilterCalcCols.map(col =>
          t('Calculated column [%s] requires an expression', col.column_name),
        ),
      );

      // validate currency code (skip 'AUTO' - it's a placeholder for auto-detection)
      try {
        datasource.metrics?.forEach(
          metric =>
            metric.currency?.symbol &&
            metric.currency.symbol !== 'AUTO' &&
            new Intl.NumberFormat('en-US', {
              style: 'currency',
              currency: metric.currency.symbol,
            }),
        );
      } catch {
        validationErrors = validationErrors.concat([
          t('Invalid currency code in saved metrics'),
        ]);
      }

      // Validate folders
      if (folders?.length > 0) {
        const folderValidation = validateFolders(folders);
        validationErrors = validationErrors.concat(folderValidation.errors);
      }

      // Validate the partition filter mapping. The editor's own two lists
      // rather than `datasource.columns`, because the two only meet in
      // `onChangeInternal` when the payload is assembled -- `datasource.columns`
      // does not carry the transform the owner just typed.
      //
      // Both lists, because this asks what exists and not what may be picked.
      // The backend builds its own column set from every column, so a
      // calculated column is a valid mapped-column override; checking against
      // `databaseColumns` alone called one that is really there missing, and
      // that is a blocking error with no way out -- the partition-column
      // dropdown is physical-only, so reopening such a dataset and changing
      // nothing but its description left Save permanently disabled.
      if (partitionFilterMappingEnabled(datasource)) {
        validationErrors = validationErrors.concat(
          partitionMappingErrors(datasource, [
            ...databaseColumns,
            ...calculatedColumns,
          ])
            // Only the blocking tier disables Save. The implicit self-mapping
            // is reported as a warning at the field instead -- blocking it left
            // a dataset already in that state unsaveable even for a
            // description-only edit.
            .filter(issue => issue.blocking !== false)
            .map(issue => issue.message),
        );
      }

      setErrors(validationErrors);
      callback(validationErrors);
    },
    [datasource, databaseColumns, calculatedColumns, folders, findDuplicates],
  );

  const onChangeInternal = useCallback(
    (validationErrors: string[] = errors) => {
      // Emptying SQL if "Physical" radio button is selected
      const sql =
        datasourceType === DATASOURCE_TYPES.physical.key ? '' : datasource.sql;

      const columns = [...databaseColumns, ...calculatedColumns];

      // Remove deleted column/metric references from folders
      const validUuids = new Set<string>();
      for (const col of columns) {
        if (col.uuid) validUuids.add(col.uuid);
      }
      for (const metric of datasource.metrics ?? []) {
        if (metric.uuid) validUuids.add(metric.uuid);
      }
      const filteredFolders = filterFoldersByValidUuids(folders, validUuids);

      const newDatasource = {
        ...datasource,
        sql,
        columns,
        folders: filteredFolders,
      };

      onChange(newDatasource, validationErrors);
    },
    [
      datasource,
      datasourceType,
      databaseColumns,
      calculatedColumns,
      folders,
      errors,
      onChange,
    ],
  );

  const validateAndChange = useCallback(() => {
    validate(onChangeInternal);
  }, [validate, onChangeInternal]);

  const onDatasourceChange = useCallback((newDatasource: DatasourceObject) => {
    setDatasource(newDatasource);
  }, []);

  const onDatasourcePropChange = useCallback((attr: string, value: unknown) => {
    if (value === undefined) return;
    // Changing the physical table should refresh columns from the new table,
    // matching the legacy class component's tableChangeAndSyncMetadata path.
    if (attr === 'table_name') {
      pendingTableSync.current = true;
    }
    setDatasource(prev => {
      const newDatasource = { ...prev, [attr]: value };
      return newDatasource;
    });
  }, []);

  // The partition mapping capability and its transform pre-fill belong to the
  // engine, and arrive on the dataset payload for the database it was loaded
  // with. Pointing the dataset at another database has to re-derive both from
  // the selected database's engine, or the editor keeps offering (or keeps
  // hiding) partition mapping according to the engine it just left.
  const onDatabaseChange = useCallback((db: DatabaseObject | undefined) => {
    if (db === undefined) return;
    setDatasource(prev => ({
      ...prev,
      database: db,
      supports_partition_filter_mapping: Boolean(
        db.supports_partition_filter_mapping,
      ),
      partition_value_transform_default:
        db.partition_value_transform_default ?? null,
    }));
  }, []);

  // Effect to trigger validation after datasource changes (skip initial mount)
  useEffect(() => {
    if (isInitialMount.current) {
      return;
    }
    if (isComponentMounted.current) {
      validateAndChange();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [datasource]);

  const onChangeEditMode = useCallback(() => {
    if (!isEditMode) {
      // Editing the source can change which table the preview was fetched
      // from, so a preview, open or still loading, no longer applies.
      if (previewRequest.current) {
        previewRequest.current.abort();
        previewRequest.current = null;
        setMetadataLoading(false);
      }
      setPendingSync(null);
    }
    setIsEditing(!isEditMode);
    setIsEditMode(prev => !prev);
  }, [isEditMode, setIsEditing]);

  const onDatasourceTypeChange = useCallback((newDatasourceType: string) => {
    setDatasourceType(newDatasourceType);
  }, []);

  // Effect to call onChange after datasourceType changes (skip initial mount)
  useEffect(() => {
    if (isInitialMount.current) {
      return;
    }
    if (isComponentMounted.current) {
      onChangeInternal();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [datasourceType]);

  const handleFoldersChange = useCallback((newFolders: DatasourceFolder[]) => {
    const userMadeFolders = newFolders.filter(
      f =>
        f.uuid !== DEFAULT_METRICS_FOLDER_UUID &&
        f.uuid !== DEFAULT_COLUMNS_FOLDER_UUID &&
        (f.children?.length ?? 0) > 0,
    );
    setFolders(userMadeFolders);
    setFolderCount(countAllFolders(userMadeFolders));
    setDatasource(prev => ({ ...prev, folders: userMadeFolders }));
  }, []);

  const setColumns = useCallback(
    (
      obj: { databaseColumns?: Column[] } | { calculatedColumns?: Column[] },
    ) => {
      if ('databaseColumns' in obj && obj.databaseColumns) {
        setDatabaseColumns(obj.databaseColumns);
      }
      if ('calculatedColumns' in obj && obj.calculatedColumns) {
        setCalculatedColumns(obj.calculatedColumns);
      }
    },
    [],
  );

  // Which column's row expand to open, for the "map a different column" links.
  // Consumed by the Columns tab, which scrolls the row into view and expands it.
  //
  // Carries a nonce because the request is an event, not a state: clicking the
  // same link twice -- after collapsing the row by hand in between -- asks for
  // the same column name, and a bare string would make the second
  // `setColumnToReveal` a no-op. React would bail out of the render, nothing
  // downstream would see a change, and the row would stay shut.
  const [columnToReveal, setColumnToReveal] = useState<{
    name: string;
    nonce: number;
  } | null>(null);

  // What the mapped column's own preview said, relayed up from its row expand
  // so the dataset-level banner cannot claim a mirror that panel has already
  // refused. Reported rather than lifted: the transform the preview judges is
  // the debounced local one that panel owns. `null` means no verdict yet.
  const [previewMirrors, setPreviewMirrors] = useState<boolean | null>(null);
  // A verdict about the old mapping says nothing about the new one, and the
  // banner now reads a `true` as well as a `false` -- so a mapping moved off a
  // column whose preview passed must not inherit that pass.
  const mappedColumnName = resolveMappedColumn(datasource);
  useEffect(() => {
    setPreviewMirrors(null);
  }, [mappedColumnName, datasource.partition_column]);

  const [modal, modalContextHolder] = Modal.useModal();
  // One confirmation at a time: clearing a select reports through both its
  // `onChange` and its `onClear`, and each would otherwise open a dialog.
  const isConfirmingDiscard = useRef(false);
  // Bumped when the owner cancels, to remount the selects that asked. Superset's
  // `Select` keeps its own copy of the value and only re-reads the prop when it
  // changes, and a cancelled change leaves the prop exactly where it was -- so
  // without this the select would go on showing the choice that was refused.
  const [discardCancelCount, setDiscardCancelCount] = useState(0);

  // Runs `apply` straight away unless the columns it leads to have lost the
  // transform the mapping is mirroring, in which case the owner confirms first
  // and cancelling leaves every field as it was. See
  // `discardedMappedTransform` for why only that transform counts. `apply`
  // still writes through the functional setters, so a confirmation lands on
  // the live column state rather than the snapshot `nextColumns` came from.
  const confirmMappingDiscard = useCallback(
    (nextColumns: Column[], apply: () => void) => {
      const discarded = discardedMappedTransform(
        datasource,
        [...databaseColumns, ...calculatedColumns],
        nextColumns,
      );
      if (!discarded) {
        apply();
        return;
      }
      if (isConfirmingDiscard.current) {
        return;
      }
      isConfirmingDiscard.current = true;
      modal.confirm({
        title: t('Discard the value transform?'),
        content: t(
          'This change discards the value transform on %s. Once you save, filters on %s will no longer be applied to the partition column, so charts on this dataset can scan every partition and time out. Selecting %s again will not restore the transform.',
          discarded,
          discarded,
          discarded,
        ),
        okText: t('Discard transform'),
        okButtonProps: { danger: true },
        cancelText: t('Cancel'),
        autoFocusButton: 'cancel',
        onOk: () => {
          isConfirmingDiscard.current = false;
          apply();
        },
        onCancel: () => {
          isConfirmingDiscard.current = false;
          setDiscardCancelCount(count => count + 1);
        },
      });
    },
    [calculatedColumns, databaseColumns, datasource, modal],
  );

  const handlePartitionColumnChange = useCallback(
    (columnName: string | null) => {
      const next = {
        ...datasource,
        partition_column: columnName,
        partition_mapped_column: nextMappedColumnOverride(
          datasource.partition_mapped_column,
          columnName,
        ),
      };
      // Choosing or clearing the partition column moves which column the
      // mapping mirrors, so the one-transform invariant is enforced on both
      // sides of it -- the same reason the column sync does, and the same
      // reason `DatasetDAO.update` runs its own pass twice. Designating a
      // partition column where there was none makes the default datetime
      // column the mapped one, and a transform stranded there by an earlier
      // writer would otherwise arrive live from a single select. Clearing the
      // partition column leaves no mapped column at all, so no column may hold
      // a transform -- which is what the server does too. When that costs the
      // transform the mapping is mirroring, the owner confirms it first.
      //
      // A transform on a column that is mapped on both sides is untouched, so
      // re-pointing the partition column does not cost the owner what they
      // wrote, and does not ask.
      confirmMappingDiscard(
        [
          ...clearUnmappedTransformsAcrossMove(
            datasource,
            next,
            databaseColumns,
          ),
          ...clearUnmappedTransformsAcrossMove(
            datasource,
            next,
            calculatedColumns,
          ),
        ],
        () => {
          setDatasource(prev => ({
            ...prev,
            partition_column: next.partition_column,
            partition_mapped_column: next.partition_mapped_column,
          }));
          setDatabaseColumns(prev =>
            clearUnmappedTransformsAcrossMove(datasource, next, prev),
          );
          setCalculatedColumns(prev =>
            clearUnmappedTransformsAcrossMove(datasource, next, prev),
          );
          // Deliberately nothing else. Designating a partition column must not
          // touch that column's own `filterable`/`groupby` flags: hiding it from
          // Explore is a per-column decision the owner makes, not a side effect of
          // the mapping, and forcing it here silently changed behaviour for a
          // dataset that already exposes its partition column.
          //
          // No feature-flag gate, unlike `handleMainDttmColChange`: the select that
          // calls this only renders inside `PartitionColumnFields`, which mounts
          // only when the flag is on.
        },
      );
    },
    [calculatedColumns, confirmMappingDiscard, databaseColumns, datasource],
  );

  const handleNavigateToColumn = useCallback((columnName: string) => {
    setActiveTabKey(TABS_KEYS.COLUMNS);
    // Filter to the column as well as expanding it: on a wide table the row
    // would otherwise open somewhere below the fold, which reads as the link
    // having done nothing.
    setColumnSearchTerm(columnName);
    setColumnToReveal(previous => ({
      name: columnName,
      nonce: (previous?.nonce ?? 0) + 1,
    }));
  }, []);

  const handleMoveMappingHere = useCallback(
    (columnName: string) => {
      const moveOnto = (columns: Column[]) =>
        applyMappingMove(
          datasource,
          columns,
          columnName,
          defaultTransformFor(
            datasource,
            columns.find(column => column.column_name === columnName),
          ),
        );
      // The move clears the transform it leaves, even when the column it lands
      // on gets a default of its own -- so it asks first whenever that
      // transform is one the mapping is mirroring.
      confirmMappingDiscard(
        [
          ...moveOnto(databaseColumns),
          ...clearMappingTransforms(calculatedColumns),
        ],
        () => {
          setDatabaseColumns(moveOnto);
          // A calculated column can be the default datetime column, and so can
          // be holding the transform the mapping is being moved off.
          // `applyMappingMove` only sees the physical list.
          setCalculatedColumns(prev => clearMappingTransforms(prev));
          // Always explicit from here: the owner picked this column, so the
          // mapping must not drift back the next time the default datetime
          // column moves.
          setDatasource(prev => ({
            ...prev,
            partition_mapped_column: columnName,
          }));
        },
      );
    },
    [calculatedColumns, confirmMappingDiscard, databaseColumns, datasource],
  );

  const handleRemoveMapping = useCallback(() => {
    // Every column, not just the one that resolved as mapped: with the override
    // gone the mapping falls back to the default datetime column, so a
    // transform left anywhere else would come straight back to life -- which is
    // the one thing "remove" has to rule out. `main_dttm_col` can name a
    // calculated column, so both lists are cleared.
    setDatabaseColumns(prev => clearMappingTransforms(prev));
    setCalculatedColumns(prev => clearMappingTransforms(prev));
    // The partition column stays designated and the override is cleared. A null
    // `partition_mapped_column` means "follow `main_dttm_col`", so when the
    // dataset has a default datetime column the mapping returns to it rather
    // than going away. Only without one does this reach the 1g state -- no
    // mapped column, nothing mirrored onto the partition column. The column's
    // own `filterable`/`groupby` flags are untouched: designating a partition
    // column has never hidden it from Explore (see `handlePartitionColumnChange`).
    setDatasource(prev => ({ ...prev, partition_mapped_column: null }));
  }, []);

  const handleMonotonicChange = useCallback(
    (columnName: string, isMonotonic: boolean) => {
      setDatabaseColumns(prev =>
        prev.map(column =>
          column.column_name === columnName
            ? { ...column, partition_transform_is_monotonic: isMonotonic }
            : column,
        ),
      );
    },
    [],
  );

  const handleMainDttmColChange = useCallback(
    (value?: string) => {
      // Without an override the mapped column *is* the default datetime column,
      // so re-pointing it moves the mapping. The value transform stays behind
      // and is cleared: it was written about the old column, and the mapping
      // arrives inert rather than mirroring an expression nobody checked
      // against its new home. Tested on the partition column plus the absent
      // override rather than on `mappedColumnIsImplicit`, which needs a
      // datetime column already set and so misses the transition that sets the
      // first one.
      //
      // Gated on the flag for the reason `clear_unmapped_partition_transforms`
      // is gated server-side: this discards stored configuration rather than
      // repairing a broken reference, and with the flag off nothing mirrors,
      // so there is no armed mapping to disarm and clearing is pure loss. The
      // backend gate does not cover it either -- the cleared value travels as
      // an explicit null inside the `columns` payload, which `update_columns`
      // writes whatever the flag says. The datetime column select itself is
      // not gated, since it predates this feature.
      //
      // The engine gate applies for the same reason. On an engine without the
      // capability the mapping is hidden and ignored but kept, so it comes
      // back if the dataset is pointed at a supported engine; clearing it here
      // would save the loss as explicit nulls behind a control nobody can see.
      //
      // Changing the default datetime column is rarely meant as a change to
      // the mapping, so when it would cost the transform the mapping mirrors,
      // the owner confirms that first and cancelling keeps the old column.
      if (
        !partitionFilterMappingEnabled(datasource) ||
        !datasource.partition_column ||
        datasource.partition_mapped_column
      ) {
        setDatasource(prev => ({ ...prev, main_dttm_col: value }));
        return;
      }
      const moveFrom = datasource.main_dttm_col;
      confirmMappingDiscard(
        [
          ...applyImplicitMappingMove(databaseColumns, moveFrom, value),
          ...applyImplicitMappingMove(calculatedColumns, moveFrom, value),
        ],
        () => {
          setDatabaseColumns(prev =>
            applyImplicitMappingMove(prev, moveFrom, value),
          );
          // A calculated column can be the default datetime column but can
          // never show a transform, and anything already stored on one still
          // has to go on a move, because it is saved and the query path reads
          // it.
          setCalculatedColumns(prev =>
            applyImplicitMappingMove(prev, moveFrom, value),
          );
          setDatasource(prev => ({ ...prev, main_dttm_col: value }));
        },
      );
    },
    [
      calculatedColumns,
      confirmMappingDiscard,
      databaseColumns,
      datasource.main_dttm_col,
      datasource.partition_column,
      datasource.partition_mapped_column,
      datasource.supports_partition_filter_mapping,
    ],
  );

  // Effect to trigger validation after user-initiated column changes
  // Skips initial mount and prop-sync updates (which don't need validation)
  useEffect(() => {
    if (isInitialMount.current || isSyncingColumnsFromProps.current) {
      isSyncingColumnsFromProps.current = false;
      return;
    }
    if (isComponentMounted.current) {
      validateAndChange();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [databaseColumns, calculatedColumns]);

  const openOnSqlLab = useCallback(() => {
    SupersetClient.postForm('/sqllab/', {
      form_data: JSON.stringify({
        dbid: datasource.database?.id,
        sql: datasource.sql,
        name: datasource.datasource_name,
        schema: datasource.schema,
        autorun: true,
        isDataset: true,
      }),
    });
  }, [datasource]);

  const onQueryRun = useCallback(async () => {
    const databaseId = datasource.database?.id;
    const { sql } = datasource;
    if (!databaseId || !sql) {
      return;
    }
    runQuery({
      client_id: database?.clientId,
      database_id: databaseId,
      runAsync: false,
      catalog: datasource.catalog,
      schema: datasource.schema,
      sql,
      tmp_table_name: '',
      select_as_cta: false,
      ctas_method: 'TABLE',
      queryLimit: 25,
      expand_data: true,
    });
  }, [datasource, database?.clientId, runQuery]);

  const onQueryFormat = useCallback(async () => {
    if (!datasource.sql || !isEditMode) {
      return;
    }

    // Abort previous formatQuery if still pending
    if (abortControllers.current.formatQuery) {
      abortControllers.current.formatQuery.abort();
    }

    abortControllers.current.formatQuery = new AbortController();
    const { signal } = abortControllers.current.formatQuery;

    try {
      const response = await formatQueryAction(datasource.sql, { signal });

      onDatasourcePropChange('sql', response.json.result);
      addSuccessToast(t('SQL was formatted'));
    } catch (error: unknown) {
      if ((error as Error).name === 'AbortError') return;

      const { error: clientError, statusText } = await getClientErrorObject(
        error as Response,
      );

      addDangerToast(
        clientError ||
          statusText ||
          t('An error occurred while formatting SQL'),
      );
    } finally {
      abortControllers.current.formatQuery = null;
    }
  }, [
    datasource.sql,
    isEditMode,
    formatQueryAction,
    onDatasourcePropChange,
    addSuccessToast,
    addDangerToast,
  ]);

  // The live column state, which is what a sync has to merge against.
  // `datasource.columns` is the mount-time snapshot and never moves: no
  // `setDatasource` call writes `columns`, and the props-sync effect only
  // re-seeds the two column states. Merging a sync against it restored
  // whatever the dataset held when the modal opened -- a transform and
  // monotonicity flag just cleared, a `filterable`/`groupby` flag just toggled,
  // a description edited this session -- because `updateColumns` passes an
  // unchanged column through verbatim.
  const currentColumns = useMemo(
    () => [...databaseColumns, ...calculatedColumns],
    [databaseColumns, calculatedColumns],
  );

  // What `syncMetadata` reads once its request comes back. A `useCallback`
  // captures its closure when the sync *starts*, so the state it merges
  // against is whatever existed then, and adding to the dependency list cannot
  // reach an invocation already in flight. Clicking "Remove mapping" while a
  // sync was pending therefore had the response merge against the pre-click
  // snapshot: an unchanged column passes through `updateColumns` verbatim, so
  // the transform and monotonicity flag came back and the mapping the owner
  // had just removed was live again -- and `clearUnmappedTransformsAcrossMove`
  // could not undo it, because both of its sides were snapshots too.
  const currentColumnsRef = useRef(currentColumns);
  const datasourceRef = useRef(datasource);
  useEffect(() => {
    currentColumnsRef.current = currentColumns;
    datasourceRef.current = datasource;
  }, [currentColumns, datasource]);

  const syncMetadata = useCallback(async () => {
    // Abort previous syncMetadata if still pending
    if (abortControllers.current.syncMetadata) {
      abortControllers.current.syncMetadata.abort();
    }

    abortControllers.current.syncMetadata = new AbortController();
    const { signal } = abortControllers.current.syncMetadata;

    setMetadataLoading(true);

    // Read once and reset, so a later sync (e.g. after a table change) runs as
    // a plain sync.
    const preview = previewNextSync.current;
    const prefetched = prefetchedColumns.current;
    previewNextSync.current = false;
    prefetchedColumns.current = null;
    previewRequest.current = preview
      ? abortControllers.current.syncMetadata
      : null;

    try {
      const newCols =
        prefetched ?? (await fetchSyncedColumns(datasource, signal));

      // Everything past the `await` reads the refs rather than the closure;
      // see their declaration.
      const liveColumns = currentColumnsRef.current;
      const liveDatasource = datasourceRef.current;

      const columnChanges = updateColumns(
        liveColumns,
        newCols,
        // A preview reports its changes in the editor; toasts come on Apply.
        preview ? () => {} : addSuccessToast,
      );
      if (preview) {
        if (
          columnChanges.added.length ||
          columnChanges.removed.length ||
          columnChanges.modified.length
        ) {
          setPendingSync(newCols);
          setMetadataLoading(false);
          return;
        }
        // Nothing to review, so nothing is applied: the merge below would
        // still reorder the columns to the source's order. A dangling
        // partition mapping is the exception, because the merge is what
        // clears it.
        if (!clearDanglingPartitionMapping(liveDatasource, liveColumns)) {
          if (liveDatasource.id !== undefined) {
            clearDatasetCache(liveDatasource.id);
          }
          addSuccessToast(t('Metadata has been synced'));
          setMetadataLoading(false);
          return;
        }
      }
      // Merging against the live rows means a column deleted this session but
      // still in the source comes back as "added", with a fresh id -- and the
      // save then tries to create a name the dataset already has ("One or more
      // columns already exist"). Such a column is restored from its saved row
      // instead, so the save updates it, as merging against the saved columns
      // used to.
      const added = new Set(columnChanges.added);
      const savedColumns = new Map(
        (liveDatasource.columns ?? [])
          .filter(col => !col.expression)
          .map(col => [col.column_name, col]),
      );
      const syncedColumns = columnChanges.finalColumns.map(col => {
        const saved = added.has(col.column_name)
          ? savedColumns.get(col.column_name)
          : undefined;
        return saved
          ? { ...saved, type: col.type, is_dttm: saved.is_dttm || col.is_dttm }
          : col;
      });
      // A sync can remove the partition column at the source. Leave the editor
      // showing a mapping that points at a column the table no longer has and
      // the owner has no way to tell why pruning stopped.
      const clearedMapping = clearDanglingPartitionMapping(
        liveDatasource,
        syncedColumns,
      );
      // A sync can move which column the mapping mirrors, so the one-transform
      // invariant has to be enforced against the mapping on *both* sides of it
      // -- see `clearUnmappedTransformsAcrossMove`. Against the repaired
      // mapping alone, dropping the mapped column re-points the mapping at the
      // default datetime column, that column then reads as the mapped one, and
      // a transform some earlier writer stranded on it is kept and goes live:
      // a sync nobody typed into, emitting predicates nobody authored, with the
      // row counts quietly short. `updateColumns` passes an unchanged column
      // through verbatim and `buildPayload` then sends it as if the owner had
      // written it, so the server cannot tell the difference either.
      const syncedDatasource = { ...liveDatasource, ...clearedMapping };
      const enforceMapping = isFeatureEnabled(
        FeatureFlag.PartitionFilterMapping,
      );
      const finalColumns = enforceMapping
        ? clearUnmappedTransformsAcrossMove(
            liveDatasource,
            syncedDatasource,
            syncedColumns,
          )
        : syncedColumns;
      setColumns({
        databaseColumns: finalColumns.filter(
          col => !col.expression,
        ) as Column[],
      });
      if (enforceMapping) {
        // The default datetime column can be a calculated one, which the sync
        // does not touch and `finalColumns` does not carry.
        setCalculatedColumns(prev =>
          clearUnmappedTransformsAcrossMove(
            liveDatasource,
            syncedDatasource,
            prev,
          ),
        );
      }
      if (clearedMapping) {
        onDatasourcePropChange(
          'partition_column',
          clearedMapping.partition_column,
        );
        onDatasourcePropChange(
          'partition_mapped_column',
          clearedMapping.partition_mapped_column,
        );
        addSuccessToast(
          t('The partition filter mapping was cleared: its column is gone'),
        );
      }

      if (liveDatasource.id !== undefined) {
        clearDatasetCache(liveDatasource.id);
      }

      addSuccessToast(t('Metadata has been synced'));
      setMetadataLoading(false);
    } catch (error: unknown) {
      if ((error as Error).name === 'AbortError') {
        if (isComponentMounted.current) {
          setMetadataLoading(false);
        }
        return;
      }

      const { error: clientError, statusText } = await getClientErrorObject(
        error as Response,
      );

      addDangerToast(clientError || statusText || t('An error has occurred'));
      setMetadataLoading(false);
    } finally {
      abortControllers.current.syncMetadata = null;
    }
  }, [
    datasource,
    currentColumns,
    addSuccessToast,
    addDangerToast,
    setColumns,
    onDatasourcePropChange,
  ]);

  // After a physical table change, refresh columns from the new table, matching
  // the legacy class component's tableChangeAndSyncMetadata path. Declared after
  // the validation effect so validation runs first.
  useEffect(() => {
    if (isComponentMounted.current && pendingTableSync.current) {
      pendingTableSync.current = false;
      syncMetadata();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [datasource]);

  const fetchUsageData = useCallback(
    async (
      page = 1,
      pageSize = 25,
      sortColumn = 'changed_on_delta_humanized',
      sortDirection = 'desc',
    ) => {
      // Abort previous fetchUsageData if still pending
      if (abortControllers.current.fetchUsageData) {
        abortControllers.current.fetchUsageData.abort();
      }

      abortControllers.current.fetchUsageData = new AbortController();
      const { signal } = abortControllers.current.fetchUsageData;

      try {
        const queryParams = rison.encode({
          columns: [
            'slice_name',
            'url',
            'certified_by',
            'certification_details',
            'description',
            'editors.id',
            'editors.label',
            'editors.type',
            'changed_on_delta_humanized',
            'changed_on',
            'changed_by.first_name',
            'changed_by.last_name',
            'changed_by.id',
            'dashboards.id',
            'dashboards.dashboard_title',
          ],
          filters: [
            {
              col: 'datasource_id',
              opr: 'eq',
              value: datasource.id,
            },
            {
              col: 'datasource_type',
              opr: 'eq',
              value: datasource.datasource_type || datasource.type,
            },
            ...(isFeatureEnabled(FeatureFlag.SoftDelete)
              ? [
                  {
                    col: 'id',
                    opr: ListViewFilterOperator.ChartDeletedState,
                    value: 'include',
                  },
                ]
              : []),
          ],
          ...(isFeatureEnabled(FeatureFlag.SoftDelete) && {
            include_archived_dashboards: true,
          }),
          order_column: sortColumn,
          order_direction: sortDirection,
          page: page - 1,
          page_size: pageSize,
        });

        const { json = {} } = await SupersetClient.get({
          endpoint: `/api/v1/chart/?q=${queryParams}`,
          signal,
        });

        const charts = json?.result || [];
        const ids = json?.ids || [];

        const chartsWithIds = charts.map(
          (chart: Omit<UsageChart, 'id'>, index: number) => ({
            ...chart,
            id: ids[index],
          }),
        );

        if (!signal.aborted && isComponentMounted.current) {
          setUsageCharts(chartsWithIds);
          setUsageChartsCount(json?.count || 0);
        }

        return {
          charts: chartsWithIds,
          count: json?.count || 0,
          ids,
        };
      } catch (error: unknown) {
        if ((error as Error).name === 'AbortError') throw error;

        const { error: clientError, statusText } = await getClientErrorObject(
          error as Response,
        );

        addDangerToast(
          clientError ||
            statusText ||
            t('An error occurred while fetching usage data'),
        );
        setUsageCharts([]);
        setUsageChartsCount(0);

        return {
          charts: [],
          count: 0,
          ids: [],
        };
      } finally {
        abortControllers.current.fetchUsageData = null;
      }
    },
    [
      datasource.id,
      datasource.datasource_type,
      datasource.type,
      addDangerToast,
    ],
  );

  const handleTabSelect = useCallback((key: string) => {
    setActiveTabKey(key);
  }, []);

  const sortMetrics = useCallback(
    (metrics: Metric[]) =>
      [...metrics].sort(
        ({ id: a }: { id?: number }, { id: b }: { id?: number }) =>
          (b ?? 0) - (a ?? 0),
      ),
    [],
  );

  // Keep the refs read by the (one-shot) Mousetrap handler up to date.
  const isEditModeRef = useRef(isEditMode);
  const onQueryFormatRef = useRef(onQueryFormat);
  useEffect(() => {
    isEditModeRef.current = isEditMode;
    onQueryFormatRef.current = onQueryFormat;
  }, [isEditMode, onQueryFormat]);

  // componentDidMount
  useEffect(() => {
    isComponentMounted.current = true;
    // Mark initial mount as complete after first render cycle
    // This prevents useEffect hooks from firing on mount
    isInitialMount.current = false;
    // Bind ctrl+shift+f once on mount and route through refs so we don't
    // unbind/rebind on every SQL-editor keystroke (onQueryFormat's identity
    // changes with datasource.sql).
    Mousetrap.bind('ctrl+shift+f', e => {
      e.preventDefault();
      if (isEditModeRef.current) {
        onQueryFormatRef.current?.();
      }
      return false;
    });
    fetchUsageData().catch(error => {
      if (error?.name !== 'AbortError') throw error;
    });

    // componentWillUnmount
    return () => {
      isComponentMounted.current = false;

      // Abort all pending requests
      Object.values(abortControllers.current).forEach(controller => {
        if (controller) controller.abort();
      });

      Mousetrap.unbind('ctrl+shift+f');
      resetQuery();
    };
  }, []);

  // componentDidUpdate for props.datasource changes
  // Only run when the props.datasource reference actually changes from parent
  useEffect(() => {
    if (!isComponentMounted.current) return;
    if (prevPropsDatasourceRef.current === propsDatasource) return;
    prevPropsDatasourceRef.current = propsDatasource;

    const newCalculatedColumns = propsDatasource.columns.filter(
      col => !!col.expression,
    );

    if (newCalculatedColumns.length === calculatedColumns.length) {
      const orderedCalculatedColumns: Column[] = [];
      const usedIds = new Set<string | number>();

      calculatedColumns.forEach(currentCol => {
        const id = currentCol.id || currentCol.column_name;
        const updatedCol = newCalculatedColumns.find(
          newCol => (newCol.id || newCol.column_name) === id,
        );
        if (updatedCol) {
          orderedCalculatedColumns.push(updatedCol);
          usedIds.add(id);
        }
      });

      newCalculatedColumns.forEach(newCol => {
        const id = newCol.id || newCol.column_name;
        if (!usedIds.has(id)) {
          orderedCalculatedColumns.push(newCol);
        }
      });

      // Mark that this column update is from prop sync, not user action
      isSyncingColumnsFromProps.current = true;
      setCalculatedColumns(orderedCalculatedColumns);
      setDatabaseColumns(
        propsDatasource.columns.filter(col => !col.expression),
      );
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [propsDatasource]);

  const renderSqlEditorOverlay = useCallback(
    () => (
      <div
        css={themeParam => css`
          position: absolute;
          background: ${themeParam.colorBgLayout};
          align-items: center;
          display: flex;
          height: 100%;
          width: 100%;
          justify-content: center;
        `}
      >
        <div>
          <Loading position="inline-centered" />
          <span
            css={themeParam => css`
              display: block;
              margin: ${themeParam.sizeUnit * 4}px auto;
              width: fit-content;
              color: ${themeParam.colorText};
            `}
          >
            {t('We are working on your query')}
          </span>
        </div>
      </div>
    ),
    [],
  );

  const renderOpenInSqlLabLink = useCallback(
    (isError = false) => (
      <Button
        buttonStyle="link"
        onClick={openOnSqlLab}
        css={themeParam => css`
          color: ${isError ? themeParam.colorErrorText : themeParam.colorText};
          font-size: ${themeParam.fontSizeSM}px;
          font-weight: normal;
          height: auto;
          padding: 0;
          text-decoration: underline;
        `}
      >
        {t('Open in SQL lab')}
      </Button>
    ),
    [openOnSqlLab],
  );

  const renderSqlErrorMessage = useCallback(
    () => (
      <span
        css={themeParam => css`
          font-size: ${themeParam.fontSizeSM}px;
          color: ${themeParam.colorErrorText};
        `}
      >
        {database?.error && t('Error executing query. ')}
        {renderOpenInSqlLabLink(true)}
        {t(' to check for details.')}
      </span>
    ),
    [database?.error, renderOpenInSqlLabLink],
  );

  const applyPendingSync = useCallback(() => {
    prefetchedColumns.current = pendingSync;
    setPendingSync(null);
    syncMetadata();
  }, [pendingSync, syncMetadata]);

  useEffect(() => {
    if (pendingSync) {
      applyButtonRef.current?.focus();
    } else if (previewWasOpen.current) {
      syncButtonRef.current?.focus();
    }
    previewWasOpen.current = !!pendingSync;
  }, [pendingSync]);

  useEffect(() => {
    onPendingSyncChange?.(!!pendingSync);
  }, [pendingSync, onPendingSyncChange]);

  const syncDescription = useMemo(
    () =>
      pendingSync
        ? describeColumnSync(
            currentColumns,
            pendingSync,
            datasource.main_dttm_col,
          )
        : null,
    [pendingSync, currentColumns, datasource.main_dttm_col],
  );
  const affectedColumnsKey = JSON.stringify(
    syncDescription?.affectedColumns ?? [],
  );

  useEffect(() => {
    const columns: string[] = JSON.parse(affectedColumnsKey);
    if (!datasource.id || columns.length === 0) {
      setColumnUsage(null);
      return undefined;
    }
    const controller = new AbortController();
    setColumnUsage('loading');
    fetchColumnUsage(datasource.id, columns, controller.signal)
      .then(usage => setColumnUsage(listColumnUsage(usage)))
      .catch(() => {
        if (!controller.signal.aborted) {
          setColumnUsage('failed');
        }
      });
    return () => controller.abort();
  }, [affectedColumnsKey, datasource.id]);

  const renderColumnUsage = useCallback(() => {
    if (columnUsage === 'loading') {
      return <div>{t('Checking what uses these columns...')}</div>;
    }
    if (columnUsage === 'failed') {
      return <div>{t('Could not check what uses these columns.')}</div>;
    }
    if (!columnUsage || columnUsage.length === 0) {
      return null;
    }
    const renderEntries = (entries: ColumnUsageEntry[]) => (
      <ul>
        {entries.map(entry => (
          <li key={entry.key}>
            {entry.href ? (
              <a
                href={makeUrl(entry.href)}
                target="_blank"
                rel="noopener noreferrer"
              >
                {entry.label}
              </a>
            ) : (
              entry.label
            )}
          </li>
        ))}
      </ul>
    );
    const used = columnUsage.filter(entry => entry.exact);
    const possible = columnUsage.filter(entry => !entry.exact);
    return (
      <div data-test="sync-preview-usage">
        {used.length > 0 && (
          <>
            <div>{t('Used by:')}</div>
            {renderEntries(used)}
          </>
        )}
        {possible.length > 0 && (
          <>
            <div>{t('May be affected:')}</div>
            {renderEntries(possible)}
          </>
        )}
      </div>
    );
  }, [columnUsage]);

  const renderSyncPreview = useCallback(() => {
    if (!pendingSync || !syncDescription) {
      return null;
    }
    const { lines, removesMainDttmCol } = syncDescription;

    return (
      <Alert
        type={removesMainDttmCol ? 'warning' : 'info'}
        closable={false}
        data-test="sync-preview"
        description={
          <Flex vertical gap={(theme?.sizeUnit ?? 4) * 2}>
            <div>
              {lines.map(line => (
                <div key={line}>{line}</div>
              ))}
            </div>
            {renderColumnUsage()}
            <Flex gap={theme?.sizeUnit ?? 4}>
              <Button
                ref={applyButtonRef}
                buttonSize="small"
                buttonStyle="primary"
                onClick={applyPendingSync}
              >
                {t('Apply')}
              </Button>
              <Button
                buttonSize="small"
                buttonStyle="secondary"
                onClick={() => setPendingSync(null)}
              >
                {t('Discard')}
              </Button>
            </Flex>
          </Flex>
        }
      >
        {t('Review the changes from the source before applying them')}
      </Alert>
    );
  }, [
    pendingSync,
    syncDescription,
    renderColumnUsage,
    theme,
    applyPendingSync,
  ]);

  const renderDefaultColumnSettings = useCallback(() => {
    const allColumns = [...databaseColumns, ...calculatedColumns];

    const datetimeColumns = allColumns
      .filter(col => col.is_dttm)
      .map(col => ({
        value: col.column_name,
        label: col.verbose_name || col.column_name,
      }));

    const stringColumns = allColumns
      .filter(
        col =>
          col.type_generic === GenericDataType.String ||
          (col.expression && col.type_generic == null),
      )
      .map(col => ({
        value: col.column_name,
        label: col.verbose_name || col.column_name,
      }));

    const mainDttmColMissing =
      !!datasource.main_dttm_col &&
      !allColumns.some(col => col.column_name === datasource.main_dttm_col);
    // An unset default time filter inherits the instance default. The field is
    // hidden while the Extra JSON is malformed.
    const extra = parseExtra(datasource.extra);
    const showDefaultTimeFilter = isSqla && !!extra;
    const defaultTimeFilter = getDatasetDefaultTimeFilter({ extra });
    const setDefaultTimeFilter = (range?: string) => {
      // An empty range is unset. Leave the Extra JSON as written when the
      // range does not change.
      const default_time_filter = range || undefined;
      if (default_time_filter === defaultTimeFilter) return;
      onDatasourceChange({
        ...datasource,
        extra: JSON.stringify({ ...extra, default_time_filter }),
      });
    };
    const DateFilterComponent =
      extensionsRegistry.get('filter.dateFilterControl') ?? DateFilterControl;

    return (
      <DefaultColumnSettingsContainer data-test="default-column-settings">
        <DefaultColumnSettingsTitle>
          {t('Default Column Settings')}
        </DefaultColumnSettingsTitle>
        <Flex vertical gap={(theme?.sizeUnit ?? 4) * 3}>
          <Row gutter={[16, (theme?.sizeUnit ?? 4) * 3]}>
            <Col xs={24} md={showDefaultTimeFilter ? 12 : 24}>
              <Flex vertical gap={theme?.sizeUnit ?? 4}>
                <FieldLabelWithTooltip>
                  <span>{t('Default datetime column')}</span>
                  <InfoTooltip
                    tooltip={t(
                      'Sets the default temporal column for this dataset. Automatically selected as the time column when building charts that require a time dimension and used in dashboard level time filters.',
                    )}
                  />
                </FieldLabelWithTooltip>
                <Select
                  key={discardCancelCount}
                  ariaLabel={t('Default datetime column')}
                  options={datetimeColumns}
                  value={datasource.main_dttm_col}
                  onChange={value =>
                    handleMainDttmColChange(value as string | undefined)
                  }
                  placeholder={t('Select datetime column')}
                  allowClear
                  data-test="default-datetime-column-select"
                />
                {mainDttmColMissing && (
                  <Alert type="warning" closable={false}>
                    {t(
                      'The default datetime column "%s" is not a column of this dataset. Choose another default datetime column.',
                      datasource.main_dttm_col,
                    )}
                  </Alert>
                )}
              </Flex>
            </Col>
            {showDefaultTimeFilter && (
              <Col xs={24} md={12}>
                <DefaultTimeFilterField vertical gap={theme?.sizeUnit ?? 4}>
                  <FieldLabelWithTooltip>
                    <span id="filter-name-default_time_filter">
                      {t('Default time filter')}
                    </span>
                    <InfoTooltip
                      tooltip={t(
                        'Time range of the time filters Explore adds for this dataset, such as on new charts.',
                      )}
                    />
                  </FieldLabelWithTooltip>
                  <DateFilterComponent
                    name="default_time_filter"
                    placeholder={t('Use instance default')}
                    value={defaultTimeFilter}
                    onChange={setDefaultTimeFilter}
                  />
                  {defaultTimeFilter && (
                    <div>
                      <Button
                        buttonStyle="link"
                        onClick={() => setDefaultTimeFilter()}
                      >
                        {t('Use instance default')}
                      </Button>
                    </div>
                  )}
                </DefaultTimeFilterField>
              </Col>
            )}
          </Row>
          <Flex vertical gap={theme?.sizeUnit ?? 4}>
            <FieldLabelWithTooltip>
              <span>{t('Currency code column')}</span>
              <InfoTooltip
                tooltip={t(
                  "Select the column containing currency codes such as USD, EUR, GBP, etc. Used when building charts when 'Auto-detect' currency formatting is enabled. If this column is not set or if a chart metric contains multiple currencies, charts will fall back to neutral numeric formatting.",
                )}
              />
            </FieldLabelWithTooltip>
            <Select
              ariaLabel={t('Currency code column')}
              options={stringColumns}
              value={datasource.currency_code_column}
              onChange={value =>
                onDatasourceChange({
                  ...datasource,
                  currency_code_column: value as string | undefined,
                })
              }
              placeholder={t('Select currency code column')}
              allowClear
              data-test="currency-code-column-select"
            />
          </Flex>
          {partitionFilterMappingEnabled(datasource) && (
            <PartitionColumnFields
              key={discardCancelCount}
              datasource={datasource}
              columns={databaseColumns}
              allColumns={[...databaseColumns, ...calculatedColumns]}
              onPartitionColumnChange={handlePartitionColumnChange}
              onNavigateToColumn={handleNavigateToColumn}
              previewMirrors={previewMirrors}
            />
          )}
        </Flex>
      </DefaultColumnSettingsContainer>
    );
  }, [
    databaseColumns,
    calculatedColumns,
    discardCancelCount,
    handlePartitionColumnChange,
    handleNavigateToColumn,
    handleMainDttmColChange,
    previewMirrors,
    theme?.sizeUnit,
    datasource,
    onDatasourceChange,
    isSqla,
  ]);

  const renderCertificationFieldset = useCallback(() => {
    const certificationError = !isDatasetExtraValid(datasource.extra)
      ? t('Fix the Extra JSON to edit certification')
      : undefined;

    return isSqla ? (
      <Fieldset
        title={t('Certification')}
        item={datasource}
        onFieldChange={(fieldKey, value) => {
          if (
            fieldKey !== 'certified_by' &&
            fieldKey !== 'certification_details'
          ) {
            return;
          }
          setDatasource(previousDatasource => ({
            ...previousDatasource,
            [fieldKey]: typeof value === 'string' ? value : undefined,
            dataset_certification_changed: true,
          }));
        }}
      >
        <Field
          fieldKey="certified_by"
          label={t('Certified by')}
          description={t('Person or group that has certified this dataset')}
          errorMessage={certificationError}
          control={
            <TextControl
              controlId="dataset_certified_by"
              placeholder={t('Certified by')}
              disabled={Boolean(certificationError)}
            />
          }
        />
        <Field
          fieldKey="certification_details"
          label={t('Certification details')}
          description={t('Details of the dataset certification')}
          errorMessage={certificationError}
          control={
            <TextControl
              controlId="dataset_certification_details"
              placeholder={t('Certification details')}
              disabled={Boolean(certificationError)}
            />
          }
        />
      </Fieldset>
    ) : null;
  }, [datasource, isSqla]);

  const renderSettingsFieldset = useCallback(
    () => (
      <Fieldset
        title={t('Basic')}
        item={datasource}
        onFieldChange={(fieldKey, value) =>
          onDatasourcePropChange(String(fieldKey), value)
        }
      >
        <Field
          fieldKey="description"
          label={t('Description')}
          control={
            <TextAreaControl
              language="markdown"
              offerEditInModal={false}
              resize="vertical"
            />
          }
        />
        <EditorsSelector
          datasource={datasource}
          onChange={newEditors => {
            onDatasourcePropChange('editors', newEditors);
          }}
        />
        <Field
          fieldKey="default_endpoint"
          label={t('Default URL')}
          description={
            <>
              {t(
                'Default URL to redirect to when accessing from the dataset list page. Accepts relative URLs such as',
              )}{' '}
              <Typography.Text code>/dashboard/{'{id}'}/</Typography.Text>
            </>
          }
          control={<TextControl controlId="default_endpoint" />}
        />
        <Field
          inline
          fieldKey="filter_select_enabled"
          label={t('Autocomplete filters')}
          description={t('Whether to populate autocomplete filters options')}
          control={<CheckboxControl />}
        />
        {isSqla && (
          <Field
            fieldKey="fetch_values_predicate"
            label={t('Autocomplete query predicate')}
            description={t(
              'When using "Autocomplete filters", this can be used to improve performance ' +
                'of the query fetching the values. Use this option to apply a ' +
                'predicate (WHERE clause) to the query selecting the distinct ' +
                'values from the table. Typically the intent would be to limit the scan ' +
                'by applying a relative time filter on a partitioned or indexed time-related field.',
            )}
            control={
              <TextAreaControl
                language="sql"
                controlId="fetch_values_predicate"
                minLines={5}
                resize="vertical"
              />
            }
          />
        )}
        {isSqla && (
          <Field
            fieldKey="extra"
            label={t('Extra')}
            description={t(
              'Extra data to specify table metadata, such as ' +
                '`{ "warning_markdown": "This is a warning." }`. ' +
                'Use the Certification fields below for certification metadata.',
            )}
            control={
              <TextAreaControl
                controlId="extra"
                language="json"
                offerEditInModal={false}
                resize="vertical"
              />
            }
          />
        )}
      </Fieldset>
    ),
    [datasource, onDatasourcePropChange, isSqla],
  );

  const renderAdvancedFieldset = useCallback(
    () => (
      <Fieldset
        title={t('Advanced')}
        item={datasource}
        onFieldChange={(fieldKey, value) =>
          onDatasourcePropChange(String(fieldKey), value)
        }
      >
        <Field
          fieldKey="cache_timeout"
          label={t('Cache timeout')}
          description={t(
            'Duration (in seconds) of the caching timeout for charts of this dataset.' +
              ' A timeout of 0 indicates that the cache never expires, and -1 bypasses the cache.' +
              " Note this defaults to the database's timeout, then the global timeout if undefined.",
          )}
          control={<TextControl controlId="cache_timeout" />}
        />
        <Field
          fieldKey="offset"
          label={t('Hours offset')}
          control={<TextControl controlId="offset" />}
          description={t(
            'The number of hours, negative or positive, to shift the time column. This can be used to move UTC time to local time.',
          )}
        />
        {isSqla && (
          <Field
            fieldKey="template_params"
            label={t('Template parameters')}
            description={t(
              'A set of parameters that become available in the query using Jinja templating syntax',
            )}
            control={<TextControl controlId="template_params" />}
          />
        )}
        {datasourceType === DATASOURCE_TYPES.physical.key && (
          <>
            <Field
              inline
              fieldKey="normalize_columns"
              label={t('Normalize column names')}
              description={t(
                'Allow column names to be changed to case insensitive format, if supported (e.g. Oracle, Snowflake).',
              )}
              control={<CheckboxControl />}
            />
            {datasource.normalize_columns && !normalizeColumnsBaseline && (
              <Alert
                css={themeParam => ({ marginBottom: themeParam.sizeUnit * 4 })}
                type="warning"
                showIcon
                message={t(
                  'Changing this setting may change the casing for all columns in this dataset, ' +
                    'which may break any existing charts and dashboard filters that reference the ' +
                    'current column names.',
                )}
              />
            )}
          </>
        )}
        <Field
          inline
          fieldKey="always_filter_main_dttm"
          label={t('Always filter main datetime column')}
          description={t(
            `When the secondary temporal columns are filtered, apply the same filter to the main datetime column.`,
          )}
          control={<CheckboxControl />}
        />
      </Fieldset>
    ),
    [
      datasource,
      onDatasourcePropChange,
      isSqla,
      normalizeColumnsBaseline,
      datasourceType,
    ],
  );

  const renderSourceFieldset = useCallback(
    () => (
      <div>
        <EditLockContainer>
          <button
            type="button"
            css={themeParam => css`
              appearance: none;
              border: none;
              background: none;
              padding: 0;
              font: inherit;
              color: ${themeParam.colorTextTertiary};
            `}
            onClick={onChangeEditMode}
          >
            {isEditMode ? (
              <Icons.UnlockOutlined
                iconSize="xl"
                css={themeParam => css`
                  margin: auto ${themeParam.sizeUnit}px auto 0;
                `}
              />
            ) : (
              <Icons.LockOutlined
                iconSize="xl"
                css={themeParam => ({
                  margin: `auto ${themeParam.sizeUnit}px auto 0`,
                })}
              />
            )}
          </button>
          {!isEditMode && <div>{t('Click the lock to make changes.')}</div>}
          {isEditMode && (
            <div>{t('Click the lock to prevent further changes.')}</div>
          )}
        </EditLockContainer>
        <div
          css={themeParam => css`
            margin-top: ${themeParam.sizeUnit * 3}px;
            display: flex;
            gap: ${themeParam.sizeUnit * 4}px;
          `}
        >
          {DATASOURCE_TYPES_ARR.map(type => (
            <Radio
              key={type.key}
              value={type.key}
              onChange={() => onDatasourceTypeChange(type.key)}
              checked={datasourceType === type.key}
              disabled={!isEditMode}
            >
              {type.label}
            </Radio>
          ))}
        </div>
        <Divider />
        <Fieldset item={datasource} onChange={onDatasourceChange} compact>
          {datasourceType === DATASOURCE_TYPES.virtual.key && (
            <div>
              {isSqla && (
                <>
                  <Col xs={24} md={12}>
                    <Field
                      fieldKey="databaseSelector"
                      label={t('Virtual')}
                      control={
                        <div css={{ marginTop: 8 }}>
                          <DatabaseSelector
                            db={
                              datasource?.database
                                ? {
                                    id: datasource.database.id,
                                    database_name:
                                      datasource.database.database_name ??
                                      datasource.database.name ??
                                      '',
                                    backend: datasource.database.backend,
                                  }
                                : null
                            }
                            catalog={datasource.catalog}
                            schema={datasource.schema}
                            onCatalogChange={catalog =>
                              isEditMode &&
                              onDatasourcePropChange('catalog', catalog)
                            }
                            onSchemaChange={schema =>
                              isEditMode &&
                              onDatasourcePropChange('schema', schema)
                            }
                            onDbChange={db =>
                              isEditMode && onDatabaseChange(db)
                            }
                            formMode={false}
                            handleError={addDangerToast}
                            readOnly={!isEditMode}
                          />
                        </div>
                      }
                    />
                    <div css={{ width: 'calc(100% - 34px)', marginTop: -16 }}>
                      <Field
                        fieldKey="table_name"
                        label={t('Name')}
                        control={
                          <TextControl
                            controlId="table_name"
                            onChange={table => {
                              onDatasourcePropChange('table_name', table);
                            }}
                            placeholder={t('Dataset name')}
                            disabled={!isEditMode}
                          />
                        }
                      />
                    </div>
                  </Col>
                  <Field
                    fieldKey="sql"
                    label={t('SQL')}
                    description={t(
                      'When specifying SQL, the datasource acts as a view. ' +
                        'Superset will use this statement as a subquery while grouping and filtering ' +
                        'on the generated parent queries.' +
                        'If changes are made to your SQL query, ' +
                        'columns in your dataset will be synced when saving the dataset.',
                    )}
                    control={
                      database?.isLoading ? (
                        <>
                          {renderSqlEditorOverlay()}
                          <TextAreaControl
                            hotkeys={[
                              {
                                name: 'formatQuery',
                                key: 'ctrl+shift+f',
                                descr: t('Format SQL query'),
                                func: () => {
                                  onQueryFormat();
                                },
                              },
                            ]}
                            language="sql"
                            offerEditInModal={false}
                            minLines={10}
                            maxLines={Infinity}
                            readOnly={!isEditMode}
                            resize="both"
                          />
                        </>
                      ) : (
                        <TextAreaControl
                          css={themeParam => css`
                            margin-top: ${themeParam.sizeUnit * 3}px;
                          `}
                          hotkeys={[
                            {
                              name: 'formatQuery',
                              key: 'ctrl+shift+f',
                              descr: t('Format SQL query'),
                              func: () => {
                                onQueryFormat();
                              },
                            },
                          ]}
                          language="sql"
                          offerEditInModal={false}
                          minLines={10}
                          maxLines={Infinity}
                          readOnly={!isEditMode}
                          resize="both"
                        />
                      )
                    }
                    additionalControl={
                      <div
                        css={css`
                          position: absolute;
                          right: 0;
                          top: 0;
                          z-index: 2;
                          display: flex;
                        `}
                      >
                        <Button
                          disabled={database?.isLoading}
                          tooltip={t('Open SQL Lab in a new tab')}
                          buttonStyle="secondary"
                          onClick={() => {
                            openOnSqlLab();
                          }}
                          icon={<Icons.ExportOutlined iconSize="s" />}
                        />
                        <Button
                          disabled={database?.isLoading}
                          tooltip={t('Run query')}
                          buttonStyle="primary"
                          onClick={() => {
                            onQueryRun();
                          }}
                          icon={<Icons.CaretRightFilled iconSize="s" />}
                        />
                      </div>
                    }
                  />
                  {database?.queryResult && (
                    <>
                      <div
                        css={themeParam => css`
                          margin-bottom: ${themeParam.sizeUnit}px;
                        `}
                      >
                        <span
                          css={themeParam => css`
                            color: ${themeParam.colorText};
                            font-size: ${themeParam.fontSizeSM}px;
                          `}
                        >
                          {t(
                            'In this view you can preview the first 25 rows. ',
                          )}
                        </span>
                        {renderOpenInSqlLabLink()}
                        <span
                          css={themeParam => css`
                            color: ${themeParam.colorText};
                            font-size: ${themeParam.fontSizeSM}px;
                          `}
                        >
                          {t(' to see details.')}
                        </span>
                      </div>
                      <ResultTable
                        data={database?.queryResult?.data ?? []}
                        queryId={database?.queryResult?.query?.id ?? ''}
                        orderedColumnKeys={
                          database?.queryResult?.columns?.map(
                            col => col.column_name,
                          ) ?? []
                        }
                        expandedColumns={database?.queryResult?.expanded_columns?.map(
                          col => col.column_name,
                        )}
                        height={300}
                      />
                    </>
                  )}
                  {database?.error && renderSqlErrorMessage()}
                </>
              )}
            </div>
          )}
          {datasourceType === DATASOURCE_TYPES.physical.key && (
            <Col xs={24} md={12}>
              {isSqla && (
                <Field
                  fieldKey="tableSelector"
                  label={t('Physical')}
                  control={
                    <div css={{ marginTop: 8 }}>
                      <TableSelector
                        clearable={false}
                        database={
                          datasource.database
                            ? {
                                id: datasource.database.id,
                                database_name:
                                  datasource.database.database_name ??
                                  datasource.database.name ??
                                  '',
                                backend: datasource.database.backend,
                              }
                            : null
                        }
                        handleError={addDangerToast}
                        catalog={datasource.catalog}
                        schema={datasource.schema}
                        tableValue={datasource.table_name}
                        onCatalogChange={
                          isEditMode
                            ? catalog =>
                                onDatasourcePropChange('catalog', catalog)
                            : undefined
                        }
                        onSchemaChange={
                          isEditMode
                            ? schema => onDatasourcePropChange('schema', schema)
                            : undefined
                        }
                        onDbChange={isEditMode ? onDatabaseChange : undefined}
                        onTableSelectChange={
                          isEditMode
                            ? table =>
                                onDatasourcePropChange('table_name', table)
                            : undefined
                        }
                        readOnly={!isEditMode}
                      />
                    </div>
                  }
                  description={t(
                    'The pointer to a physical table (or view). Keep in mind that the chart is ' +
                      'associated to this Superset logical table, and this logical table points ' +
                      'the physical table referenced here.',
                  )}
                />
              )}
            </Col>
          )}
        </Fieldset>
      </div>
    ),
    [
      onChangeEditMode,
      isEditMode,
      datasourceType,
      onDatasourceTypeChange,
      datasource,
      onDatasourceChange,
      isSqla,
      addDangerToast,
      onDatasourcePropChange,
      database,
      renderSqlEditorOverlay,
      onQueryFormat,
      openOnSqlLab,
      onQueryRun,
      renderOpenInSqlLabLink,
      renderSqlErrorMessage,
    ],
  );

  const renderErrors = useCallback(() => {
    if (errors.length > 0) {
      return (
        <Alert
          css={themeParam => ({ marginBottom: themeParam.sizeUnit * 4 })}
          type="error"
          message={
            <>
              {errors.map(err => (
                <div key={err}>{err}</div>
              ))}
            </>
          }
        />
      );
    }
    return null;
  }, [errors]);

  const renderMetricCollection = useCallback(() => {
    const { metrics } = datasource;
    const sortedMetrics = metrics?.length ? sortMetrics(metrics) : [];
    return (
      <div>
        <Input.Search
          placeholder={t('Search metrics by key or label')}
          value={metricSearchTerm}
          onChange={e => setMetricSearchTerm(e.target.value)}
          style={{ marginBottom: 16, width: 300 }}
          allowClear
        />
        <CollectionTable
          tableColumns={['metric_name', 'verbose_name', 'expression']}
          sortColumns={['metric_name', 'verbose_name', 'expression']}
          filterTerm={metricSearchTerm}
          filterFields={['metric_name', 'verbose_name']}
          columnLabels={{
            metric_name: t('Metric Key'),
            verbose_name: t('Label'),
            expression: t('SQL expression'),
          }}
          columnLabelTooltips={{
            metric_name: t(
              'This field is used as a unique identifier to attach ' +
                'the metric to charts. It is also used as the alias in the ' +
                'SQL query.',
            ),
          }}
          pagination={{
            pageSize: 25,
            showSizeChanger: true,
            pageSizeOptions: [10, 25, 50, 100],
          }}
          expandFieldset={
            <FormContainer>
              <Fieldset compact renderWarning={renderMetricFormatWarning}>
                <Field
                  fieldKey="expression"
                  label={t('SQL expression')}
                  control={
                    <TextAreaControl
                      language="sql"
                      offerEditInModal={false}
                      minLines={3}
                      maxLines={25}
                      debounceDelay={300}
                    />
                  }
                />
                <Field
                  fieldKey="description"
                  label={t('Description')}
                  control={
                    <TextControl
                      controlId="description"
                      placeholder={t('Description')}
                    />
                  }
                />
                <Field
                  fieldKey="d3format"
                  label={t('D3 format')}
                  control={
                    <TextControl controlId="d3format" placeholder="%y/%m/%d" />
                  }
                />
                <Field
                  fieldKey="currency"
                  label={t('Metric currency')}
                  control={
                    <CurrencyControl
                      onChange={() => {}}
                      currencySelectOverrideProps={{
                        placeholder: t('Select or type currency symbol'),
                      }}
                      symbolSelectAdditionalStyles={css`
                        max-width: 30%;
                      `}
                    />
                  }
                />
                <Field
                  label={t('Certified by')}
                  fieldKey="certified_by"
                  description={t(
                    'Person or group that has certified this metric',
                  )}
                  control={
                    <TextControl
                      controlId="certified_by"
                      placeholder={t('Certified by')}
                    />
                  }
                />
                <Field
                  label={t('Certification details')}
                  fieldKey="certification_details"
                  description={t('Details of the certification')}
                  control={
                    <TextControl
                      controlId="certification_details"
                      placeholder={t('Certification details')}
                    />
                  }
                />
                <Field
                  label={t('Warning')}
                  fieldKey="warning_markdown"
                  description={t('Optional warning about use of this metric')}
                  control={
                    <TextAreaControl
                      controlId="warning_markdown"
                      language="markdown"
                      offerEditInModal={false}
                      resize="vertical"
                    />
                  }
                />
              </Fieldset>
            </FormContainer>
          }
          collection={sortedMetrics}
          allowAddItem
          onChange={(value: unknown) =>
            onDatasourcePropChange('metrics', value)
          }
          itemGenerator={() => ({
            metric_name: t('<new metric>'),
            verbose_name: '',
            expression: '',
          })}
          itemCellProps={{
            metric_name: () => ({ className: 'datasource-key-cell' }),
            verbose_name: () => ({ className: 'datasource-label-cell' }),
            expression: () => ({ className: 'datasource-sql-cell' }),
          }}
          itemRenderers={{
            metric_name: (v, onItemChange, _, record) => (
              <FlexRowContainer>
                {record.is_certified && (
                  <CertifiedBadge
                    certifiedBy={record.certified_by}
                    details={record.certification_details}
                  />
                )}
                {record.warning_markdown && (
                  <WarningIconWithTooltip
                    warningMarkdown={record.warning_markdown}
                  />
                )}
                <EditableTitle
                  canEdit
                  title={v as string}
                  onSaveTitle={onItemChange}
                  maxWidth={300}
                />
              </FlexRowContainer>
            ),
            verbose_name: (v, onItemChange) => (
              <TextControl value={v as string} onChange={onItemChange} />
            ),
            expression: (v: unknown) => (
              <Tooltip title={t('Expand row to edit')}>
                <Typography.Text
                  code
                  ellipsis
                  css={css`
                    cursor: default;
                  `}
                >
                  {v as string}
                </Typography.Text>
              </Tooltip>
            ),
            description: (v, onItemChange, label) => (
              <StackedField
                label={label}
                formElement={
                  <TextControl value={v as string} onChange={onItemChange} />
                }
              />
            ),
            d3format: (v, onItemChange, label) => (
              <StackedField
                label={label}
                formElement={
                  <TextControl value={v as string} onChange={onItemChange} />
                }
              />
            ),
          }}
          allowDeletes
          stickyHeader
        />
      </div>
    );
  }, [datasource, sortMetrics, onDatasourcePropChange, metricSearchTerm]);

  const sortedMetrics = useMemo(
    () => (datasource.metrics?.length ? sortMetrics(datasource.metrics) : []),
    [datasource.metrics, sortMetrics],
  );

  // Retained to mirror the canonical (class-based) component on master: the
  // Spatial tab definition is kept available even though it is not wired into
  // the rendered tab list. Removing it would also drop its translatable strings
  // and regress existing translations. It is referenced in the `tabItems`
  // dependency list below so it is not reported as an unused local.
  const renderSpatialTab = useCallback(() => {
    const { spatials, all_cols: allCols } = datasource;

    return {
      key: TABS_KEYS.SPATIAL,
      label: <CollectionTabTitle collection={spatials} title={t('Spatial')} />,
      children: (
        <CollectionTable
          tableColumns={['name', 'config']}
          sortColumns={['name']}
          onChange={value => onDatasourcePropChange('spatials', value)}
          itemGenerator={() => ({
            name: t('<new spatial>'),
            type: t('<no type>'),
            config: null,
          })}
          collection={spatials ?? []}
          allowDeletes
          itemRenderers={{
            name: (d, onChange) => (
              <EditableTitle
                canEdit
                title={d as string}
                onSaveTitle={onChange}
              />
            ),
            config: (v, onChange) => (
              <SpatialControl
                value={
                  v as {
                    type: 'latlong' | 'delimited' | 'geohash';
                  }
                }
                onChange={onChange}
                choices={allCols?.map(col => [col, col] as [string, string])}
              />
            ),
          }}
        />
      ),
    };
  }, [datasource, onDatasourcePropChange]);

  const tabItems = useMemo(
    () => [
      {
        key: TABS_KEYS.SOURCE,
        label: t('Source'),
        children: renderSourceFieldset(),
      },
      {
        key: TABS_KEYS.METRICS,
        label: (
          <CollectionTabTitle collection={sortedMetrics} title={t('Metrics')} />
        ),
        children: (
          <StyledTableTabWrapper className="wide-sql-layout">
            {renderMetricCollection()}
          </StyledTableTabWrapper>
        ),
      },
      {
        key: TABS_KEYS.COLUMNS,
        label: (
          <CollectionTabTitle
            collection={databaseColumns}
            title={t('Columns')}
          />
        ),
        children: (
          <StyledTableTabWrapper className="wide-sql-layout">
            {renderDefaultColumnSettings()}
            <DefaultColumnSettingsTitle>
              {t('Column Settings')}
            </DefaultColumnSettingsTitle>
            <ColumnButtonWrapper>
              <StyledButtonWrapper>
                <Button
                  ref={syncButtonRef}
                  buttonSize="small"
                  buttonStyle="tertiary"
                  onClick={() => {
                    previewNextSync.current = true;
                    syncMetadata();
                  }}
                  className="sync-from-source"
                  disabled={isEditMode || metadataLoading || !!pendingSync}
                >
                  <Icons.DatabaseOutlined iconSize="m" />
                  {t('Sync columns from source')}
                </Button>
              </StyledButtonWrapper>
            </ColumnButtonWrapper>
            <Input.Search
              placeholder={t('Search columns by name')}
              value={columnSearchTerm}
              onChange={e => setColumnSearchTerm(e.target.value)}
              style={{ marginBottom: 16, width: 300 }}
              allowClear
            />
            {renderSyncPreview()}
            <ColumnCollectionTable
              className="columns-table"
              columns={databaseColumns}
              filterTerm={columnSearchTerm}
              filterFields={['column_name']}
              onColumnsChange={cols => setColumns({ databaseColumns: cols })}
              columnLabelTooltips={{
                is_dttm: t(
                  'Marks the column as a time column for time range filters ' +
                    'and time grains. If the column type in the database is ' +
                    'not a date or timestamp, set a Datetime format below: ' +
                    'for strings it sets how time range filter values are ' +
                    'written, and for epoch numbers (epoch_s, epoch_ms, ' +
                    'epoch_us) it converts them to timestamps. A Datetime ' +
                    'format does not convert a string column, so on some ' +
                    'databases a time grain on it can fail or return wrong ' +
                    'results; a calculated column that casts the value to a ' +
                    'timestamp avoids this.',
                ),
              }}
              datasource={datasource}
              onMoveMappingHere={handleMoveMappingHere}
              onRemoveMapping={handleRemoveMapping}
              onMonotonicChange={handleMonotonicChange}
              onPreviewVerdict={setPreviewMirrors}
              expandedColumnName={columnToReveal?.name ?? null}
              expandedColumnNonce={columnToReveal?.nonce}
            />
            {metadataLoading && <Loading />}
          </StyledTableTabWrapper>
        ),
      },
      {
        key: TABS_KEYS.CALCULATED_COLUMNS,
        label: (
          <CollectionTabTitle
            collection={calculatedColumns}
            title={t('Calculated columns')}
          />
        ),
        children: (
          <StyledTableTabWrapper className="wide-sql-layout">
            {renderDefaultColumnSettings()}
            <DefaultColumnSettingsTitle>
              {t('Column Settings')}
            </DefaultColumnSettingsTitle>
            <Input.Search
              placeholder={t('Search calculated columns by name')}
              value={calculatedColumnSearchTerm}
              onChange={e => setCalculatedColumnSearchTerm(e.target.value)}
              style={{ marginBottom: 16, width: 300 }}
              allowClear
            />
            <ColumnCollectionTable
              columns={calculatedColumns}
              filterTerm={calculatedColumnSearchTerm}
              filterFields={['column_name']}
              onColumnsChange={cols => setColumns({ calculatedColumns: cols })}
              columnLabelTooltips={{
                column_name: t(
                  'This field is used as a unique identifier to attach ' +
                    'the calculated dimension to charts. It is also used ' +
                    'as the alias in the SQL query.',
                ),
              }}
              editableColumnName
              showExpression
              allowAddItem
              allowEditDataType
              itemGenerator={() => ({
                column_name: t('<new column>'),
                filterable: true,
                groupby: true,
                expression: t('<enter SQL expression here>'),
                expanded: true,
              })}
            />
          </StyledTableTabWrapper>
        ),
      },
      {
        key: TABS_KEYS.USAGE,
        label: (
          <CollectionTabTitle
            collection={{ length: usageChartsCount }}
            title={t('Usage')}
          />
        ),
        children: (
          <StyledTableTabWrapper>
            <DatasetUsageTab
              datasourceId={datasource.id ?? 0}
              charts={usageCharts}
              totalCount={usageChartsCount}
              onFetchCharts={fetchUsageData}
              addDangerToast={addDangerToast}
            />
          </StyledTableTabWrapper>
        ),
      },
      ...(isFeatureEnabled(FeatureFlag.DatasetFolders)
        ? [
            {
              key: TABS_KEYS.FOLDERS,
              label: (
                <CollectionTabTitle count={folderCount} title={t('Folders')} />
              ),
              children: (
                <FoldersEditor
                  folders={folders}
                  // Type cast needed: local Metric interface differs slightly from chart-controls Metric
                  metrics={
                    sortedMetrics as unknown as import('@superset-ui/chart-controls').Metric[]
                  }
                  columns={[...databaseColumns, ...calculatedColumns]}
                  onChange={handleFoldersChange}
                />
              ),
            },
          ]
        : []),
      {
        key: TABS_KEYS.SETTINGS,
        label: t('Settings'),
        children: (
          <Row gutter={timeRangeLimits ? [16, 16] : 16}>
            <Col xs={24} md={12}>
              <FormContainer>
                {renderSettingsFieldset()}
                {renderCertificationFieldset()}
              </FormContainer>
            </Col>
            <Col xs={24} md={12}>
              <FormContainer>{renderAdvancedFieldset()}</FormContainer>
            </Col>
            {timeRangeLimits && (
              <Col span={24}>
                <FormContainer>
                  <Fieldset title={t('Time range limits')}>
                    {timeRangeLimits}
                  </Fieldset>
                </FormContainer>
              </Col>
            )}
          </Row>
        ),
      },
    ],
    [
      renderSourceFieldset,
      sortedMetrics,
      renderMetricCollection,
      databaseColumns,
      renderDefaultColumnSettings,
      renderSyncPreview,
      pendingSync,
      syncMetadata,
      isEditMode,
      datasource,
      setColumns,
      metadataLoading,
      calculatedColumns,
      columnSearchTerm,
      calculatedColumnSearchTerm,
      usageChartsCount,
      usageCharts,
      fetchUsageData,
      addDangerToast,
      folders,
      folderCount,
      handleFoldersChange,
      renderCertificationFieldset,
      handleMoveMappingHere,
      handleRemoveMapping,
      handleMonotonicChange,
      columnToReveal,
      renderSettingsFieldset,
      renderAdvancedFieldset,
      timeRangeLimits,
      // `renderSpatialTab` is intentionally retained (see its definition above)
      // to preserve its translatable strings; referencing it here keeps it from
      // being flagged as an unused local without rendering the Spatial tab.
      renderSpatialTab,
    ],
  );

  return (
    <DatasourceContainer data-test="datasource-editor">
      {modalContextHolder}
      {renderErrors()}
      <Alert
        css={themeParam => ({ marginBottom: themeParam.sizeUnit * 4 })}
        type="warning"
        message={
          <>
            {' '}
            <strong>{t('Be careful.')} </strong>
            {t(
              'Changing these settings will affect all charts using this dataset, including charts owned by other people.',
            )}
          </>
        }
      />
      <StyledTableTabs
        id="table-tabs"
        data-test="edit-dataset-tabs"
        onChange={handleTabSelect}
        // Controlled, not `defaultActiveKey`: antd ignores that after mount, so
        // `handleNavigateToColumn` setting `activeTabKey` moved nothing.
        // Clicking *Customize the value transform* from the Calculated columns
        // tab left the owner on that tab while the hidden Columns table's
        // search and reveal state changed underneath them. `handleTabSelect`
        // above already writes the state back on a click, so this only adds the
        // missing direction: state -> tab.
        activeKey={activeTabKey}
        items={tabItems}
      />
    </DatasourceContainer>
  );
}

export default withToasts(connector(DatasourceEditor));
