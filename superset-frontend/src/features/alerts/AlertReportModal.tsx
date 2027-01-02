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
  ChangeEvent,
  ComponentProps,
  FunctionComponent,
  useState,
  useEffect,
  useMemo,
  useCallback,
  useRef,
  ReactNode,
} from 'react';

import { t } from '@apache-superset/core/translation';
import { logging } from '@apache-superset/core/utils';
import { Alert } from '@apache-superset/core/components';
import {
  isFeatureEnabled,
  FeatureFlag,
  SupersetClient,
  VizType,
  getExtensionsRegistry,
  ClientErrorObject,
  getClientErrorObject,
  DatasourceType,
} from '@superset-ui/core';
import {
  css,
  styled,
  SupersetTheme,
  useTheme,
} from '@apache-superset/core/theme';
import rison from 'rison';
import { useSingleViewResource } from 'src/views/CRUD/hooks';
import DraftDashboardNotice from 'src/features/reports/DraftDashboardNotice';
import reportErrorMessage from 'src/features/reports/reportErrorMessage';
import withToasts from 'src/components/MessageToasts/withToasts';
import { ErrorAlert, ErrorMessageWithStackTrace } from 'src/components';
import SubjectPicker, {
  mapSubjectPickerValuesToIds,
  mapSubjectsToPickerValues,
  normalizeSubjectToPickerValue,
  type SubjectPickerValue,
} from 'src/features/subjects/SubjectPicker';
import type Subject from 'src/types/Subject';
import { SubjectType } from 'src/types/Subject';
// import { Form as AntdForm } from 'src/components/Form';
import { propertyComparator } from '@superset-ui/core/components/Select/utils';
import {
  AsyncSelect,
  Checkbox,
  Collapse,
  CollapseLabelInModal,
  Flex,
  Form as AntdForm,
  InfoTooltip,
  Input,
  InputNumber,
  Loading,
  Select,
  Switch,
  Tooltip,
  TreeSelect,
  Button,
  type CheckboxChangeEvent,
} from '@superset-ui/core/components';

import { navigateTo } from 'src/utils/navigationUtils';

import TimezoneSelector from '@superset-ui/core/components/TimezoneSelector';
import { timezoneOptionsCache } from '@superset-ui/core/components/TimezoneSelector/TimezoneOptionsCache';
import TextAreaControl from 'src/explore/components/controls/TextAreaControl';
import { useCommonConf } from 'src/features/databases/state';
import {
  NotificationMethodOption,
  NotificationSetting,
  AlertObject,
  ChartObject,
  DashboardObject,
  DatabaseObject,
  Extra,
  MetaObject,
  Operator,
  Recipient,
  AlertsReportsConfig,
  ValidationObject,
  Sections,
  TabNode,
  SelectValue,
  ContentType,
  ExtraNativeFilter,
  NativeFilterObject,
  DashboardTabsResponse,
  RunAsUser,
} from 'src/features/alerts/types';
import { StatusMessage } from 'src/filters/components/common';
import { useSelector } from 'react-redux';
import { UserWithPermissionsAndRoles } from 'src/types/bootstrapTypes';
import getBootstrapData from 'src/utils/getBootstrapData';
import { getChartDataRequest } from 'src/components/Chart/chartAction';
import DateFilterControl from 'src/explore/components/controls/DateFilterControl';
import { Icons } from '@superset-ui/core/components/Icons';
import { StandardModal, ModalFormField } from 'src/components/Modal';
import { isUserAdmin } from 'src/dashboard/util/permissionUtils';
import NumberInput from './components/NumberInput';
import { AlertReportCronScheduler } from './components/AlertReportCronScheduler';
import { NotificationMethod } from './components/NotificationMethod';
import {
  getNotificationMethodOptions,
  supportsSftpRecipients,
  supportsTeamsRecipients,
} from './notificationMethods';
import { buildErrorTooltipMessage } from './buildErrorTooltipMessage';
import { useReportConfiguration } from './hooks/useReportConfiguration';
import useDashboardFilterLimits from './hooks/useDashboardFilterLimits';
import ReportTimeRangeFilter from './components/ReportTimeRangeFilter';

const EXECUTOR_TYPE_OPTIONS = [
  { value: 'fixed_user', label: t('Specific user') },
];

const CONTENT_EXECUTOR_TYPE_OPTIONS = [
  { value: 'legacy', label: t('Application default') },
  ...EXECUTOR_TYPE_OPTIONS,
];

const TIMEOUT_MIN = 1;
const COLLAPSE_ANIMATION_DURATION = 220;
const TEXT_BASED_VISUALIZATION_TYPES = [
  VizType.PivotTable,
  'table',
  VizType.PairedTTest,
];

type NativeFilterOption = { value: string; label: string; disabled?: boolean };

// Report filter values are fetched as dataset queries, so filters on a
// semantic view are not offered. One already saved on the report keeps its
// saved values (report runs still apply them); it stays listed, disabled, so
// its row keeps a readable name.
const isSemanticViewFilter = (filter: NativeFilterObject): boolean =>
  (filter.targets ?? []).some(
    target => target.datasourceType === DatasourceType.SemanticView,
  );

const toNativeFilterOptions = (
  filters: NativeFilterObject[],
  savedFilterIds: Set<string>,
): NativeFilterOption[] =>
  filters.flatMap(filter => {
    if (!isSemanticViewFilter(filter)) {
      return [{ value: filter.id, label: filter.name }];
    }
    return savedFilterIds.has(filter.id)
      ? [
          {
            value: filter.id,
            label: t('%s (semantic view, not selectable)', filter.name),
            disabled: true,
          },
        ]
      : [];
  });

const StyledDivider = styled.span`
  margin: 0 ${({ theme }) => theme.sizeUnit * 3}px;
  color: ${({ theme }) => theme.colorSplit};
  font-weight: ${({ theme }) => theme.fontWeightStrong};
  font-size: ${({ theme }) => theme.fontSize}px;
  align-content: center;
`;

export interface AlertReportModalProps {
  addSuccessToast: (msg: string) => void;
  addDangerToast: (msg: string) => void;
  alert?: AlertObject | null;
  isReport?: boolean;
  onAdd?: (alert?: AlertObject) => void;
  onHide: () => void;
  show: boolean;
}

type AlertFormState = Partial<
  Omit<AlertObject, 'editors' | 'run_as' | 'run_alert_query_as'> & {
    run_as?: MetaObject | null;
    run_alert_query_as?: MetaObject | null;
    editors?: SubjectPickerValue[];
  }
>;

const DEFAULT_WORKING_TIMEOUT = 3600;
const DEFAULT_CRON_VALUE = '0 0 * * *'; // every day
const DEFAULT_RETENTION = 90;
const EMAIL_REGEX =
  /^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9](?:[a-zA-Z0-9-]*[a-zA-Z0-9])?(?:\.[a-zA-Z0-9](?:[a-zA-Z0-9-]*[a-zA-Z0-9])?)*$/;

const DEFAULT_NOTIFICATION_METHODS: NotificationMethodOption[] = [
  NotificationMethodOption.Email,
  NotificationMethodOption.Webhook,
];
const DEFAULT_NOTIFICATION_FORMAT = 'PNG';
const DEFAULT_EXTRA_DASHBOARD_OPTIONS: Extra = {
  dashboard: {
    anchor: '',
  },
};

const CONDITIONS = [
  {
    label: t('< (Smaller than)'),
    value: '<',
  },
  {
    label: t('> (Larger than)'),
    value: '>',
  },
  {
    label: t('<= (Smaller or equal)'),
    value: '<=',
  },
  {
    label: t('>= (Larger or equal)'),
    value: '>=',
  },
  {
    label: t('== (Is equal)'),
    value: '==',
  },
  {
    label: t('!= (Is not equal)'),
    value: '!=',
  },
  {
    label: t('Not null'),
    value: 'not null',
  },
];

const RETENTION_OPTIONS = [
  {
    label: t('None'),
    value: 0,
  },
  {
    label: t('30 days'),
    value: 30,
  },
  {
    label: t('60 days'),
    value: 60,
  },
  {
    label: t('90 days'),
    value: 90,
  },
];

const CONTENT_TYPE_OPTIONS = [
  {
    label: t('Dashboard'),
    value: 'dashboard',
  },
  {
    label: t('Chart'),
    value: 'chart',
  },
];
const FORMAT_OPTIONS = {
  pdf: {
    label: t('Send as PDF'),
    value: 'PDF',
  },
  png: {
    label: t('Send as PNG'),
    value: 'PNG',
  },
  csv: {
    label: t('Send as CSV'),
    value: 'CSV',
  },
  xlsx: {
    label: t('Send as Excel'),
    value: 'XLSX',
  },
  txt: {
    label: t('Send as text'),
    value: 'TEXT',
  },
};

type FORMAT_OPTIONS_KEY = keyof typeof FORMAT_OPTIONS;

type RelatedUserOption = {
  value: number;
  text: string;
  extra?: { email?: string; active?: boolean };
};

const userToOption = (
  user?: RunAsUser | MetaObject | null,
): MetaObject | undefined => {
  if (!user) {
    return undefined;
  }
  if ('value' in user && user.value !== undefined) {
    return user as MetaObject;
  }
  const { id, first_name: firstName, last_name: lastName } = user as RunAsUser;
  return { value: id, label: `${firstName} ${lastName}`.trim() };
};

// Apply to final text input components of each collapse panel
const noMarginBottom = css`
  margin-bottom: 0;
`;

// StyledModal replaced with StandardModal from shared components
// Additional styles for inline containers
const AdditionalStyles = (theme: SupersetTheme) => css`
  [data-test='info-tooltip-icon'] {
    margin-left: ${theme.sizeUnit}px;
  }

  .inline-container {
    display: flex;
    flex-direction: row;
    align-items: center;

    &.wrap {
      flex-wrap: wrap;
    }

    > div {
      flex: 1 1 auto;
    }
  }
  .select-with-open-btn {
    display: flex;
    align-items: center;

    & > div:first-child {
      flex: 1 1 auto !important;
      width: auto !important;
      min-width: 0; /* allow overflow handling */
    }

    /* keep button compact and pinned to the right */
    & > div:last-child {
      flex: 0 0 auto !important;
      width: auto !important;
      margin-left: ${theme.sizeUnit}px;
      display: flex;
      align-items: center;
      justify-content: center;
    }

    /* ensure inner select fills available space */
    & > div:first-child > * {
      width: 100% !important;
    }
  }
`;

const StyledTreeSelect = styled(TreeSelect)`
  width: 100%;
`;

const StyledSwitchContainer = styled.div`
  display: flex;
  align-items: center;
  margin-top: 10px;

  .switch-label {
    margin-left: 10px;
  }
`;

// Temporary: keeping StyledInputContainer for gradual migration to ModalFormField
export const StyledInputContainer = styled.div`
  ${({ theme }) => css`
    flex: 1;
    margin-top: 0px;
    margin-bottom: ${theme.sizeUnit * 4}px;

    .helper {
      display: block;
      color: ${theme.colorTextTertiary};
      font-size: ${theme.fontSizeSM}px;
      padding: ${theme.sizeUnit}px 0;
      text-align: left;
    }

    .required {
      margin-left: ${theme.sizeUnit / 2}px;
      color: ${theme.colorError};
    }

    .control-label {
      margin-bottom: ${theme.sizeUnit * 2}px;
      color: ${theme.colorText};
      font-size: ${theme.fontSize}px;
    }

    .input-container {
      display: flex;
      align-items: center;

      > div {
        width: 100%;
      }
    }

    input,
    textarea {
      flex: 1 1 auto;
    }

    input[disabled] {
      color: ${theme.colorTextDisabled};
    }

    textarea {
      height: 300px;
      resize: none;
    }

    input::placeholder,
    textarea::placeholder {
      color: ${theme.colorTextPlaceholder};
    }

    textarea,
    input[type='text'],
    input[type='number'] {
      padding: ${theme.sizeUnit}px ${theme.sizeUnit * 2}px;
      border-style: none;
      border: 1px solid ${theme.colorBorder};
      border-radius: ${theme.borderRadius}px;

      &[name='description'] {
        flex: 1 1 auto;
      }
    }

    .input-label {
      margin-left: 10px;
    }

    .filters {
      margin: ${theme.sizeUnit * 3}px 0;

      .filters-container {
        display: flex;
        align-items: flex-start;
        margin: ${theme.sizeUnit * 2}px 0;
      }

      .filters-dash-container {
        display: flex;
        flex-direction: column;
        max-width: 174px;
        flex: 1;
        margin-right: ${theme.sizeUnit * 4}px;

        .control-label {
          flex: 1;
          margin-bottom: ${theme.sizeUnit * 2}px;

          .label-with-tooltip {
            margin-right: ${theme.sizeUnit * 2}px;
          }
        }
      }

      .filters-dash-select {
        flex: 1;
      }

      .filters-dashvalue-container {
        display: flex;
        flex-direction: column;
        flex: 1;
        min-width: 200px;
      }

      .filters-delete {
        display: flex;
        margin-top: ${theme.sizeUnit * 10}px;
        margin-left: ${theme.sizeUnit * 4}px;
      }

      .filters-trashcan {
        display: 'flex';
        color: ${theme.colorIcon};
      }
    }
  `}
`;

// Notification Method components
const StyledNotificationAddButton = styled.div`
  ${({ theme }) => css`
    color: ${theme.colorPrimaryText};
    cursor: pointer;

    i {
      margin-right: ${theme.sizeUnit * 2}px;
    }

    &.disabled {
      color: ${theme.colorTextDisabled};
      cursor: default;
    }
  `}
`;

const StyledNotificationMethodWrapper = styled.div`
  .inline-container .input-container {
    margin-left: 0;
  }
`;

const inputSpacer = (theme: SupersetTheme) => css`
  margin-right: ${theme.sizeUnit * 3}px;
`;

type NotificationAddStatus = 'active' | 'disabled' | 'hidden';

interface NotificationMethodAddProps {
  status: NotificationAddStatus;
  onClick: () => void;
}

export const TRANSLATIONS = {
  // Panel titles
  GENERAL_TITLE: t('General information'),
  ALERT_CONDITION_TITLE: t('Alert condition'),
  ALERT_CONTENTS_TITLE: t('Alert contents'),
  REPORT_CONTENTS_TITLE: t('Report contents'),
  SCHEDULE_TITLE: t('Schedule'),
  NOTIFICATION_TITLE: t('Notification method'),
  // Error text
  NAME_ERROR_TEXT: t('name'),
  EDITORS_ERROR_TEXT: t('editors'),
  RUN_AS_ERROR_TEXT: t('run as'),
  CONTENT_ERROR_TEXT: t('content type'),
  DATABASE_ERROR_TEXT: t('database'),
  SQL_ERROR_TEXT: t('sql'),
  ALERT_CONDITION_ERROR_TEXT: t('alert condition'),
  CRONTAB_ERROR_TEXT: t('crontab'),
  WORKING_TIMEOUT_ERROR_TEXT: t('working timeout'),
  RECIPIENTS_ERROR_TEXT: t('recipients'),
  EMAIL_SUBJECT_ERROR_TEXT: t('email subject'),
  EMAIL_VALIDATION_ERROR_TEXT: t('invalid email'),
  ERROR_TOOLTIP_MESSAGE: t(
    'Not all required fields are complete. Please provide the following:',
  ),
  NATIVE_FILTER_COLUMN_ERROR_TEXT: t('Native filter column is required'),
  NATIVE_FILTER_NO_VALUES_ERROR_TEXT: t('Native filter values has no values'),
};

const NotificationMethodAdd: FunctionComponent<NotificationMethodAddProps> = ({
  status = 'active',
  onClick,
}) => {
  if (status === 'hidden') {
    return null;
  }

  const checkStatus = () => {
    if (status !== 'disabled') {
      onClick();
    }
  };

  return (
    <StyledNotificationAddButton className={status} onClick={checkStatus}>
      <Icons.PlusOutlined iconSize="m" />
      {status === 'active'
        ? t('Add another notification method')
        : t('Add delivery method')}
    </StyledNotificationAddButton>
  );
};

/**
 * Collect every tab id in the tree, depth-first, a parent immediately before
 * its own sub-tabs.
 *
 * A report anchors one screenshot per tab id, and the backend does not expand
 * a parent anchor into its sub-tabs — an anchored parent renders with its
 * nested tabs falling back to their first child. So a nested tab missing from
 * this list is never captured and never delivered.
 */
const collectTabValues = (nodes: TabNode[]): string[] =>
  nodes.flatMap(node => [node.value, ...collectTabValues(node.children ?? [])]);

const AlertReportModal: FunctionComponent<AlertReportModalProps> = ({
  addDangerToast,
  onAdd,
  onHide,
  show,
  alert = null,
  isReport = false,
  addSuccessToast,
}) => {
  const theme = useTheme();
  const extensionsRegistry = getExtensionsRegistry();
  const DateFilterControlExtension = extensionsRegistry.get(
    'filter.dateFilterControl',
  );
  const DateFilterComponent = DateFilterControlExtension ?? DateFilterControl;
  const currentUser = useSelector<any, UserWithPermissionsAndRoles>(
    state => state.user,
  );
  const currentUserSubjectId = getBootstrapData()?.common?.user_subject_id;
  // Check config for alternate notification methods setting
  const conf = useCommonConf();
  const configuredNotificationMethods: NotificationMethodOption[] =
    conf?.ALERT_REPORTS_NOTIFICATION_METHODS || DEFAULT_NOTIFICATION_METHODS;

  const [disableSave, setDisableSave] = useState<boolean>(true);

  const [currentAlert, setCurrentAlert] = useState<AlertFormState | null>();
  const [isHidden, setIsHidden] = useState<boolean>(true);
  // Inline General errors show only once the user has touched the field, so
  // a new alert does not open with errors. They read the current values
  // rather than validationStatus, which only catches up in an effect after
  // render and would briefly announce a stale "required" error.
  const [touchedFields, setTouchedFields] = useState<{
    name?: boolean;
    editors?: boolean;
  }>({});
  const markTouched = (field: 'name' | 'editors') =>
    setTouchedFields(prev => (prev[field] ? prev : { ...prev, [field]: true }));

  const [activeCollapsePanel, setActiveCollapsePanel] = useState<
    string | string[]
  >('general');
  // Only delay TimezoneSelector for new alerts; render immediately for existing ones
  const [shouldRenderTimezoneSelector, setShouldRenderTimezoneSelector] =
    useState<boolean>(false);

  const [contentType, setContentType] = useState<string>('dashboard');
  const [reportFormat, setReportFormat] = useState<string>(
    DEFAULT_NOTIFICATION_FORMAT,
  );
  const [forceScreenshot, setForceScreenshot] = useState<boolean>(false);

  const [isScreenshot, setIsScreenshot] = useState<boolean>(false);
  useEffect(() => {
    setIsScreenshot(reportFormat === 'PNG' || reportFormat === 'PDF');
  }, [reportFormat]);
  const isNoAttachment = reportFormat === 'NONE';

  // Dropdown options
  const [conditionNotNull, setConditionNotNull] = useState<boolean>(false);
  const [sourceOptions, setSourceOptions] = useState<MetaObject[]>([]);
  const [dashboardOptions, setDashboardOptions] = useState<MetaObject[]>([]);
  const [chartOptions, setChartOptions] = useState<MetaObject[]>([]);
  const [tabOptions, setTabOptions] = useState<TabNode[]>([]);
  const [nativeFilterOptions, setNativeFilterOptions] = useState<
    NativeFilterOption[]
  >([]);
  // Deleted filters already warned about in this modal, so an edit that
  // refetches the dashboard's filters does not warn about them again.
  const warnedDeletedFiltersRef = useRef<Set<string>>(new Set());
  const [tabNativeFilters, setTabNativeFilters] = useState<
    Partial<Record<string, NativeFilterObject[]>>
  >({});
  const [nativeFilterData, setNativeFilterData] = useState<ExtraNativeFilter[]>(
    [
      {
        nativeFilterId: null,
        filterName: '',
        filterType: '',
        columnLabel: '',
        columnName: '',
        filterValues: [],
      },
    ],
  );

  const [loadingNativeFilterIds, setLoadingNativeFilterIds] = useState<
    Set<string>
  >(() => new Set());
  const requestIdRef = useRef<Record<string, number>>({});
  const [nativeFilterErrors, setNativeFilterErrors] = useState<
    Record<
      string,
      | {
          error: ClientErrorObject;
          isNetworkError: boolean;
          retry: () => void;
        }
      | undefined
    >
  >({});
  // Validation
  const [validationStatus, setValidationStatus] = useState<ValidationObject>({
    [Sections.General]: {
      hasErrors: false,
      name: TRANSLATIONS.GENERAL_TITLE,
      errors: [],
    },
    [Sections.Content]: {
      hasErrors: false,
      name: isReport
        ? TRANSLATIONS.REPORT_CONTENTS_TITLE
        : TRANSLATIONS.ALERT_CONTENTS_TITLE,
      errors: [],
    },
    [Sections.Alert]: {
      hasErrors: false,
      name: TRANSLATIONS.ALERT_CONDITION_TITLE,
      errors: [],
    },
    [Sections.Schedule]: {
      hasErrors: false,
      name: TRANSLATIONS.SCHEDULE_TITLE,
      errors: [],
    },
    [Sections.Notification]: {
      hasErrors: false,
      name: TRANSLATIONS.NOTIFICATION_TITLE,
      errors: [],
    },
  });
  const [errorTooltipMessage, setErrorTooltipMessage] = useState<ReactNode>('');

  const updateValidationStatus = (section: Sections, errors: string[]) => {
    setValidationStatus(currentValidationData => ({
      ...currentValidationData,
      [section]: {
        hasErrors: errors.length > 0,
        name: currentValidationData[section].name,
        errors,
      },
    }));
  };

  // Chart metadata
  const [chartVizType, setChartVizType] = useState<string>('');

  const reportOrAlert = isReport ? 'report' : 'alert';
  const isEditMode = alert !== null;
  // Global Alerts & Reports configuration (SIP-209). While it loads, fall back
  // to the legacy feature flag so the form renders the same as before.
  const { configuration: reportConfiguration } = useReportConfiguration(show);
  const attachmentsEnabledForAlerts = reportConfiguration
    ? Boolean(reportConfiguration.alerts_attach_reports)
    : isFeatureEnabled(FeatureFlag.AlertsAttachReports);
  const formatOptionEnabled = attachmentsEnabledForAlerts || isReport;
  const attachmentControlsVisible =
    isReport || (attachmentsEnabledForAlerts && reportFormat !== 'NONE');
  const teamsIntegrationAvailable = configuredNotificationMethods.includes(
    NotificationMethodOption.Teams,
  );
  const teamsSupported = supportsTeamsRecipients(
    isReport,
    attachmentsEnabledForAlerts,
    reportFormat,
  );
  const sftpAvailable = configuredNotificationMethods.includes(
    NotificationMethodOption.Sftp,
  );
  const sftpSupported = supportsSftpRecipients(
    isReport,
    contentType === ContentType.Chart,
    reportFormat,
  );
  const allowedNotificationMethods = useMemo(
    () =>
      configuredNotificationMethods.filter(
        method =>
          (method !== NotificationMethodOption.Teams || teamsSupported) &&
          (method !== NotificationMethodOption.Sftp || sftpSupported),
      ),
    [configuredNotificationMethods, teamsSupported, sftpSupported],
  );
  const [previousAttachmentFormat, setPreviousAttachmentFormat] = useState(
    DEFAULT_NOTIFICATION_FORMAT,
  );
  const tabsEnabled = isFeatureEnabled(FeatureFlag.AlertReportTabs);
  const filtersEnabled = isFeatureEnabled(FeatureFlag.AlertReportsFilter);
  const dynamicExecutorEnabled = isFeatureEnabled(
    FeatureFlag.AlertReportDynamicExecutor,
  );
  const isAdmin = isUserAdmin(currentUser);
  const [runAsSelf, setRunAsSelf] = useState(false);
  useEffect(() => setRunAsSelf(false), [show, alert?.id]);
  const restrictedExecutor =
    dynamicExecutorEnabled &&
    !isAdmin &&
    isEditMode &&
    !runAsSelf &&
    (currentAlert?.run_as_type !== 'fixed_user' ||
      !currentAlert?.run_as ||
      currentAlert.run_as.value !== currentUser.userId ||
      (currentAlert.run_as_type != null &&
        currentAlert.run_as_type !== 'fixed_user') ||
      (currentAlert.run_alert_query_as != null &&
        currentAlert.run_alert_query_as.value !== currentUser.userId) ||
      (currentAlert?.run_alert_query_as_type != null &&
        (currentAlert.run_alert_query_as_type !== 'fixed_user' ||
          !currentAlert.run_alert_query_as)));
  const currentUserOption: MetaObject | undefined = currentUser?.userId
    ? {
        value: currentUser.userId,
        label: `${currentUser.firstName} ${currentUser.lastName}`.trim(),
      }
    : undefined;

  const [notificationSettings, setNotificationSettings] = useState<
    NotificationSetting[]
  >([]);
  const [emailSubject, setEmailSubject] = useState<string>('');
  const [emailError, setEmailError] = useState(false);

  const availableNotificationMethods = getNotificationMethodOptions(
    allowedNotificationMethods,
    notificationSettings,
  );
  const notificationAddState: NotificationAddStatus = notificationSettings.some(
    setting => !setting.method,
  )
    ? 'disabled'
    : 'active';

  const onNotificationAdd = () => {
    setNotificationSettings([
      ...notificationSettings,
      { recipients: '', options: availableNotificationMethods },
    ]);
  };

  const {
    ALERT_REPORTS_DEFAULT_WORKING_TIMEOUT,
    ALERT_REPORTS_DEFAULT_CRON_VALUE,
    ALERT_REPORTS_DEFAULT_RETENTION,
    ALERT_REPORTS_RUN_AS_TOOLTIP,
  } = useSelector<any, AlertsReportsConfig>(state => {
    const conf = state.common?.conf;
    return {
      ALERT_REPORTS_DEFAULT_WORKING_TIMEOUT:
        conf?.ALERT_REPORTS_DEFAULT_WORKING_TIMEOUT ?? DEFAULT_WORKING_TIMEOUT,
      ALERT_REPORTS_DEFAULT_CRON_VALUE:
        conf?.ALERT_REPORTS_DEFAULT_CRON_VALUE ?? DEFAULT_CRON_VALUE,
      ALERT_REPORTS_DEFAULT_RETENTION:
        conf?.ALERT_REPORTS_DEFAULT_RETENTION ?? DEFAULT_RETENTION,
      ALERT_REPORTS_RUN_AS_TOOLTIP: conf?.ALERT_REPORTS_RUN_AS_TOOLTIP ?? null,
    };
  });

  const defaultAlert: AlertFormState = {
    active: true,
    creation_method: 'alerts_reports',
    crontab: ALERT_REPORTS_DEFAULT_CRON_VALUE,
    extra: DEFAULT_EXTRA_DASHBOARD_OPTIONS,
    log_retention: ALERT_REPORTS_DEFAULT_RETENTION,
    working_timeout: ALERT_REPORTS_DEFAULT_WORKING_TIMEOUT,
    name: '',
    editors: [],
    recipients: [],
    sql: '',
    email_subject: '',
    validator_config_json: {},
    validator_type: '',
    force_screenshot: false,
    include_cta: true,
    grace_period: undefined,
    ...(dynamicExecutorEnabled && {
      run_as_type: 'fixed_user',
      run_alert_query_as_type: null,
      run_as: currentUserOption,
      run_alert_query_as: undefined,
    }),
    ...(isFeatureEnabled(FeatureFlag.AlertReportsRetry) && {
      retry_on_failure: false,
      retry_max_attempts: 3,
      send_failed_reports: false,
      retry_notify_owners: true,
      retry_notify_recipients: false,
    }),
  };

  const fetchDashboardFilterValues = async (
    dashboardId: number | string | undefined,
    columnName: string,
    datasetId: number | string | null,
    vizType = 'filter_select',
    adhocFilters: any[] = [],
  ) => {
    if (vizType === 'filter_time') {
      return;
    }

    const filterValues = {
      formData: {
        datasource: `${datasetId}__table`,
        groupby: [columnName],
        metrics: ['count'],
        row_limit: 1000,
        showSearch: true,
        viz_type: vizType,
        type: 'NATIVE_FILTER',
        dashboardId,
        adhoc_filters: adhocFilters,
      },
      force: false,
      ownState: {},
    };

    const data = await getChartDataRequest(filterValues).then(response => {
      const rawData = response.json.result[0].data;
      let filteredData = rawData;

      if (vizType === 'filter_timecolumn') {
        // filter for time columns types
        filteredData = rawData.filter((item: any) => item.dtype === 2);
      }

      return filteredData.map((item: any) => {
        if (vizType === 'filter_timegrain') {
          return {
            value: item.duration,
            label: item.name,
          };
        }

        if (vizType === 'filter_timecolumn') {
          return {
            value: item.column_name,
            label: item.verbose_name || item.column_name,
          };
        }

        return {
          value: item[columnName],
          label: item[columnName],
        };
      });
    });

    // eslint-disable-next-line consistent-return
    return data;
  };

  /** Track option requests by filter identity so deleting rows cannot misroute responses. */
  const loadNativeFilterOptions = (
    nativeFilterId: string,
    fetchOptions: () => Promise<SelectValue[] | undefined>,
  ) => {
    const requestId = (requestIdRef.current[nativeFilterId] ?? 0) + 1;
    requestIdRef.current[nativeFilterId] = requestId;
    setNativeFilterErrors(current => ({
      ...current,
      [nativeFilterId]: undefined,
    }));
    setNativeFilterData(current =>
      current.map(filter =>
        filter.nativeFilterId === nativeFilterId
          ? { ...filter, optionFilterValues: undefined }
          : filter,
      ),
    );
    setLoadingNativeFilterIds(current => new Set(current).add(nativeFilterId));

    const isLatestRequest = () =>
      requestId === requestIdRef.current[nativeFilterId];
    const handlers = {
      updateOptions: (optionFilterValues: SelectValue[] | undefined) => {
        setNativeFilterData(current =>
          current.map(filter =>
            filter.nativeFilterId === nativeFilterId && isLatestRequest()
              ? { ...filter, optionFilterValues }
              : filter,
          ),
        );
      },
      handleError: async (
        error: Parameters<typeof getClientErrorObject>[0],
      ) => {
        const clientError = await getClientErrorObject(error);
        if (isLatestRequest()) {
          logging.warn('Failed to load filter values', clientError);
          setNativeFilterErrors(current => ({
            ...current,
            [nativeFilterId]: {
              error: clientError,
              retry: () => {
                if (isLatestRequest()) {
                  loadNativeFilterOptions(nativeFilterId, fetchOptions);
                }
              },
              isNetworkError:
                error instanceof TypeError &&
                !clientError.status &&
                !clientError.errors?.length,
            },
          }));
        }
      },
      finishLoading: () => {
        setLoadingNativeFilterIds(current => {
          if (!isLatestRequest()) return current;
          const next = new Set(current);
          next.delete(nativeFilterId);
          return next;
        });
      },
    };
    fetchOptions()
      .then(handlers.updateOptions)
      .catch(handlers.handleError)
      .finally(handlers.finishLoading);
  };

  /** Invalidate responses when their selected filter is cleared or removed. */
  const invalidateNativeFilterRequest = (nativeFilterId: string | null) => {
    if (nativeFilterId) {
      setNativeFilterErrors(current => ({
        ...current,
        [nativeFilterId]: undefined,
      }));
      requestIdRef.current[nativeFilterId] =
        (requestIdRef.current[nativeFilterId] ?? 0) + 1;
      setLoadingNativeFilterIds(current => {
        const next = new Set(current);
        next.delete(nativeFilterId);
        return next;
      });
    }
  };

  const addNativeFilterOptions = (nativeFilters: NativeFilterObject[]) => {
    nativeFilterData.map(nativeFilter => {
      if (!nativeFilter.nativeFilterId) return;
      const filter = nativeFilters.find(
        f => f.id === nativeFilter.nativeFilterId,
      );
      if (!filter || isSemanticViewFilter(filter)) return;

      const [{ datasetId }] = filter.targets;
      const filterName = filter.name;
      const columnName = filter.targets[0].column?.name || filterName;
      const dashboardId = currentAlert?.dashboard?.value;
      const { filterType } = filter;

      if (filterType === 'filter_time') {
        return;
      }

      setNativeFilterData(current =>
        current.map(filter =>
          filter.nativeFilterId === nativeFilter.nativeFilterId
            ? { ...filter, filterType, filterName }
            : filter,
        ),
      );
      loadNativeFilterOptions(nativeFilter.nativeFilterId, () =>
        fetchDashboardFilterValues(
          dashboardId,
          columnName,
          datasetId,
          filterType,
          filter.adhoc_filters,
        ),
      );
    });
  };

  // Every filter the dashboard has. The options a row is offered can be scoped
  // to the selected tab, so an id missing from them is not proof the filter is
  // gone; only its absence from this list is. ``undefined`` while the
  // dashboard's filters are unknown, which settles nothing either way.
  const liveFilterIds = useMemo(
    () =>
      tabNativeFilters.all
        ? new Set(tabNativeFilters.all.map(({ id }) => id))
        : undefined,
    [tabNativeFilters],
  );

  // A filter deleted from the dashboard after the report was saved, under the
  // name the report saved for it.
  const deletedFilterAt = (
    idx: number,
  ): { id: string; name: string } | undefined => {
    const { nativeFilterId, filterName } = nativeFilterData[idx] ?? {};
    if (
      !nativeFilterId ||
      !liveFilterIds ||
      liveFilterIds.has(nativeFilterId)
    ) {
      return undefined;
    }
    return { id: nativeFilterId, name: filterName || t('Unnamed filter') };
  };

  const filterNativeFilterOptions = (currentIdx?: number) => {
    const options = nativeFilterOptions.filter(
      option =>
        !nativeFilterData.some(
          (filter, idx) =>
            filter.nativeFilterId === option.value && idx !== currentIdx,
        ),
    );
    // A deleted filter matches no live option, and with none the Select falls
    // back to rendering the raw id -- all the row used to say about it. Give
    // it back the saved name, disabled so it cannot be picked again, and only
    // on its own row so it stays out of the other pickers. The marker stays
    // short because the control is 174px wide: a longer one ellipsizes away
    // on any but the shortest filter name. The toast carries the rest.
    const deleted =
      currentIdx === undefined ? undefined : deletedFilterAt(currentIdx);
    return deleted
      ? [
          ...options,
          {
            value: deleted.id,
            label: t('%s (deleted)', deleted.name),
            disabled: true,
          },
        ]
      : options;
  };

  // Naming the filter in its row is not enough on its own: neither a send
  // nor a save goes through until it is removed or replaced. One warning per
  // filter -- the dashboard's filters are refetched whenever the form changes.
  useEffect(() => {
    if (
      !filtersEnabled ||
      !attachmentControlsVisible ||
      contentType !== ContentType.Dashboard
    ) {
      return;
    }
    const unwarned = nativeFilterData
      .map((_filter, idx) => deletedFilterAt(idx))
      .filter(
        (deleted): deleted is { id: string; name: string } =>
          !!deleted && !warnedDeletedFiltersRef.current.has(deleted.id),
      );
    if (!unwarned.length) {
      return;
    }
    unwarned.forEach(({ id }) => warnedDeletedFiltersRef.current.add(id));
    addDangerToast(
      t(
        'A dashboard filter this report uses no longer exists: %(filters)s. The report will not be sent until you remove or replace it.',
        { filters: unwarned.map(({ name }) => name).join(', ') },
      ),
    );
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    liveFilterIds,
    nativeFilterData,
    filtersEnabled,
    attachmentControlsVisible,
    contentType,
    addDangerToast,
  ]);

  const updateNotificationSetting = (
    index: number,
    changes: Partial<NotificationSetting>,
  ) => {
    setNotificationSettings(settings =>
      settings.map((setting, idx) =>
        idx === index ? { ...setting, ...changes } : setting,
      ),
    );
  };
  const removeNotificationSetting = (index: number) => {
    setNotificationSettings(
      notificationSettings.filter((_, idx) => idx !== index),
    );
  };

  const updateAnchorState = (value: any) => {
    setCurrentAlert(currentAlertData => {
      const dashboardState = currentAlertData?.extra?.dashboard;
      const extra = {
        dashboard: {
          ...dashboardState,
          anchor: value,
        },
      };
      return {
        ...currentAlertData,
        extra,
      };
    });
  };

  // Alert fetch logic
  const {
    state: { loading, resource, error: fetchError },
    fetchResource,
    createResource,
    updateResource,
    clearError,
  } = useSingleViewResource<AlertObject>('report', t('report'), addDangerToast);

  // Functions
  const hide = () => {
    clearError();
    setIsHidden(true);
    onHide();
    setNotificationSettings([]);
    setCurrentAlert({ ...defaultAlert });
  };

  const getRecipients = () => {
    // Notification Settings
    const recipients: Recipient[] = [];

    notificationSettings.forEach(setting => {
      if (setting.method && setting.recipients.length) {
        recipients.push({
          recipient_config_json: {
            target: setting.recipients,
            ...(setting.method === NotificationMethodOption.Sftp &&
              setting.path && { path: setting.path }),
            ...(setting.method !== NotificationMethodOption.Teams &&
              setting.method !== NotificationMethodOption.Sftp && {
                ccTarget: setting.cc,
                bccTarget: setting.bcc,
              }),
          },
          type: setting.method,
        });
      }
    });

    return recipients;
  };

  const effectiveReportFormat =
    !isReport &&
    !attachmentControlsVisible &&
    (!isEditMode ||
      notificationSettings.some(
        setting => setting.method === NotificationMethodOption.Teams,
      ))
      ? 'NONE'
      : reportFormat || DEFAULT_NOTIFICATION_FORMAT;

  const onSave = () => {
    const recipients = getRecipients();
    const shouldEnableForceScreenshot =
      contentType === ContentType.Chart && !isReport;

    if (currentAlert?.extra?.dashboard) {
      // Filter out empty native filters (where both filter name and values are empty/null)
      const validNativeFilters = nativeFilterData.filter(filter => {
        const hasFilterName =
          filter.filterName && filter.filterName.trim() !== '';
        const hasFilterValues =
          filter.filterValues && filter.filterValues.length > 0;
        // Keep filter if it has either a name or values (or both)
        return hasFilterName || hasFilterValues;
      });

      currentAlert.extra.dashboard.nativeFilters = validNativeFilters.map(
        ({
          columnName,
          columnLabel,
          nativeFilterId,
          filterValues,
          filterType,
          filterName,
        }) => ({
          filterName,
          filterType,
          columnName,
          columnLabel,
          nativeFilterId,
          filterValues,
        }),
      );
    }

    const data: any = {
      ...currentAlert,
      type: isReport ? 'Report' : 'Alert',
      force_screenshot: shouldEnableForceScreenshot || forceScreenshot,
      include_cta: currentAlert?.include_cta ?? true,
      validator_type: conditionNotNull ? 'not null' : 'operator',
      validator_config_json: conditionNotNull
        ? {}
        : currentAlert?.validator_config_json,
      chart:
        contentType === ContentType.Chart ? currentAlert?.chart?.value : null,
      dashboard:
        contentType === ContentType.Dashboard
          ? currentAlert?.dashboard?.value
          : null,
      custom_width: isScreenshot ? currentAlert?.custom_width : undefined,
      database: currentAlert?.database?.value,
      editors: mapSubjectPickerValuesToIds(currentAlert?.editors || []),
      recipients,
      report_format: effectiveReportFormat,
      extra: contentType === ContentType.Dashboard ? currentAlert?.extra : {},
    };

    if (!attachmentControlsVisible && isEditMode) {
      // Hidden settings stay stored; only the format controls attachment delivery.
      delete data.chart;
      delete data.dashboard;
      delete data.extra;
      delete data.custom_width;
      delete data.force_screenshot;
    }

    if (data.recipients && !data.recipients.length) {
      delete data.recipients;
    }

    // Preserve existing identities unless an admin chooses or the user takes over.
    delete data.run_as;
    delete data.run_alert_query_as;
    delete data.run_as_type;
    delete data.run_alert_query_as_type;
    if (dynamicExecutorEnabled && isAdmin) {
      data.run_as_type = currentAlert?.run_as_type ?? null;
      data.run_as =
        data.run_as_type === 'fixed_user'
          ? (currentAlert?.run_as?.value ?? null)
          : null;
      if (
        isEditMode &&
        !isReport &&
        (!attachmentsEnabledForAlerts || reportFormat === 'NONE') &&
        currentAlert?.run_alert_query_as_type &&
        currentAlert?.run_as?.value === resource?.run_as?.id &&
        currentAlert?.run_as_type === resource?.run_as_type
      ) {
        delete data.run_as;
        delete data.run_as_type;
      }
      if (!isReport) {
        data.run_alert_query_as_type =
          currentAlert?.run_alert_query_as_type ?? null;
        data.run_alert_query_as =
          data.run_alert_query_as_type === 'fixed_user'
            ? (currentAlert?.run_alert_query_as?.value ?? null)
            : null;
      }
    }

    if (dynamicExecutorEnabled && !isAdmin && runAsSelf) {
      data.run_as = currentUser.userId;
      data.run_as_type = 'fixed_user';
      if (!isReport) {
        data.run_alert_query_as = currentUser.userId;
        data.run_alert_query_as_type = 'fixed_user';
      }
    }

    data.context_markdown = 'string';
    if (isEditMode) {
      // Edit
      if (currentAlert?.id) {
        const update_id = currentAlert.id;

        delete data.id;
        delete data.created_by;
        delete data.last_eval_dttm;
        delete data.last_state;
        delete data.last_value;
        delete data.last_value_row_json;

        updateResource(update_id, data, true, true, () => true, true)
          .then(response => {
            if (!response) {
              return;
            }

            addSuccessToast(t('%s updated', data.type));

            if (onAdd) {
              onAdd();
            }

            hide();
          })
          .catch(() => {
            // The resource hook keeps the validation error in the form.
          });
      }
    } else if (currentAlert) {
      // Create
      createResource(data, true).then(response => {
        if (!response) {
          return;
        }

        addSuccessToast(t('%s updated', data.type));

        if (onAdd) {
          onAdd(response);
        }

        hide();
      });
    }
  };

  // Fetch data to populate form dropdowns
  const getSourceData = useCallback(
    (db?: MetaObject) => {
      const database = db || currentAlert?.database;

      if (!database || database.label) {
        return null;
      }

      let result;

      // Cycle through source options to find the selected option
      sourceOptions.forEach(source => {
        if (source.value === database.value || source.value === database.id) {
          result = source;
        }
      });

      return result;
    },
    [currentAlert?.database, sourceOptions],
  );

  // Updating alert/report state
  const updateAlertState = (name: string, value: any) => {
    setCurrentAlert(currentAlertData => ({
      ...currentAlertData,
      [name]: value,
    }));
  };

  const loadSourceOptions = useMemo(
    () =>
      (input = '', page: number, pageSize: number) => {
        const query = rison.encode_uri({
          filter: input,
          page,
          page_size: pageSize,
        });
        return SupersetClient.get({
          endpoint: `/api/v1/report/related/database?q=${query}`,
        }).then(response => {
          const list = response.json.result.map(
            (item: { value: number; text: string }) => ({
              value: item.value,
              label: item.text,
            }),
          );
          setSourceOptions(list);
          return { data: list, totalCount: response.json.count };
        });
      },
    [],
  );

  const loadRunAsOptions = useMemo(
    () =>
      (relation: 'run_as' | 'run_alert_query_as') =>
      (input = '', page: number, pageSize: number) => {
        const query = rison.encode_uri({
          filter: input,
          page,
          page_size: pageSize,
          order_column: 'first_name',
          order_direction: 'asc',
        });
        return SupersetClient.get({
          endpoint: `/api/v1/report/related/${relation}?q=${query}`,
        }).then(response => {
          const results = (response.json?.result ?? []) as RelatedUserOption[];
          const list = results
            .filter(user => user.extra?.active !== false)
            .map(({ value, text, extra }) => ({
              value,
              label: extra?.email ? `${text} <${extra.email}>` : text,
            }));
          return { data: list, totalCount: response.json?.count ?? 0 };
        });
      },
    [],
  );
  const loadRunAsUserOptions = useMemo(
    () => loadRunAsOptions('run_as'),
    [loadRunAsOptions],
  );
  const loadRunAlertQueryAsUserOptions = useMemo(
    () => loadRunAsOptions('run_alert_query_as'),
    [loadRunAsOptions],
  );

  const dashboard = currentAlert?.dashboard;
  const {
    limitsFor: dashboardFilterLimits,
    retry: retryDashboardFilterLimits,
  } = useDashboardFilterLimits(
    filtersEnabled && isReport && dashboard?.value
      ? Number(dashboard.value)
      : undefined,
    currentAlert?.extra?.dashboard,
  );
  useEffect(() => {
    if (!tabsEnabled && !filtersEnabled) return;

    if (dashboard?.value) {
      SupersetClient.get({
        endpoint: `/api/v1/dashboard/${dashboard.value}/tabs`,
      })
        .then(response => {
          const {
            tab_tree: tabTree,
            all_tabs: allTabs,
            native_filters: loadedFilters,
          }: DashboardTabsResponse = response.json.result;
          // The endpoint leaves `all` out when the dashboard has no filters.
          const nativeFilters: DashboardTabsResponse['native_filters'] =
            loadedFilters && { all: [], ...loadedFilters };
          const allTabsWithOrder = collectTabValues(tabTree);
          // select tree only works with string value
          const allTabsAnchor = JSON.stringify(allTabsWithOrder);
          // What an "All Tabs" report saved before nested sub-tabs were
          // collected holds in its anchor: the top-level ids alone. Read
          // before the synthetic node below joins the tree.
          const topLevelTabs = tabTree.map(tab => tab.value);

          // Only show all tabs when there are more than one tab
          if (allTabsWithOrder.length > 1) {
            tabTree.push({
              title: 'All Tabs',
              value: allTabsAnchor,
            });
          }

          setTabOptions(tabTree);
          setTabNativeFilters(nativeFilters ?? {});
          const savedFilterIds = new Set(
            (currentAlert?.extra?.dashboard?.nativeFilters ?? []).flatMap(
              ({ nativeFilterId }) => (nativeFilterId ? [nativeFilterId] : []),
            ),
          );

          if (isEditMode && nativeFilters?.all) {
            // update options for all filters
            addNativeFilterOptions(nativeFilters.all);
            // Also set the available filter options for the add button
            setNativeFilterOptions(
              toNativeFilterOptions(nativeFilters.all, savedFilterIds),
            );
          }
          const anchor = currentAlert?.extra?.dashboard?.anchor;
          // Clearing a deleted tab silently left the field reading "Select a
          // tab" with no hint that the report had lost the tab it targeted,
          // so say what happened and that the report needs a new one.
          const clearDeletedAnchor = () => {
            updateAnchorState(undefined);
            // Only explain it when the tab picker is actually shown. Without
            // one there is nothing to reselect, and with tabs off a dashboard
            // switch leaves the previous dashboard's anchor behind, so the
            // message would claim a tab was deleted when none was.
            if (tabsEnabled && attachmentControlsVisible) {
              addDangerToast(
                t(
                  'The dashboard tab this report was sending no longer exists. Select a tab before saving, or the report will send the whole dashboard.',
                ),
              );
            }
          };
          // activeTabs can hold the same deleted ids, and saving them back
          // gets the whole edit refused with "Invalid tab ids".
          const storedActiveTabs = currentAlert?.extra?.dashboard?.activeTabs;
          if (storedActiveTabs?.some(tab => !allTabs || !(tab in allTabs))) {
            setCurrentAlert(currentAlertData => ({
              ...currentAlertData,
              extra: {
                ...currentAlertData?.extra,
                dashboard: {
                  ...currentAlertData?.extra?.dashboard,
                  activeTabs: storedActiveTabs.filter(
                    tab => !!allTabs && tab in allTabs,
                  ),
                },
              },
            }));
          }
          if (anchor) {
            try {
              const parsedAnchor = JSON.parse(anchor);
              if (!Array.isArray(parsedAnchor)) {
                // only show filters scoped to anchor
                const anchorFilters: NativeFilterObject[] =
                  nativeFilters?.[anchor] ?? [];
                setNativeFilterOptions(
                  toNativeFilterOptions(anchorFilters, savedFilterIds),
                );
              }
              if (Array.isArray(parsedAnchor)) {
                // An "All Tabs" report saved before nested sub-tabs were
                // collected still names real tabs, so it passes the subset
                // check below while matching no option in the tree: the
                // picker would show a raw value and re-saving would keep the
                // nested tabs out. Carry it over to the expanded list.
                // The length guard matters twice over: it keeps this a no-op
                // for a dashboard with no nested tabs, where the two lists
                // are already equal, and it stops the rewrite from matching
                // its own result, which would re-trigger this effect for as
                // long as the modal stayed open.
                const isLegacyAllTabs =
                  allTabsWithOrder.length > topLevelTabs.length &&
                  parsedAnchor.length === topLevelTabs.length &&
                  parsedAnchor.every((tab, i) => tab === topLevelTabs[i]);
                if (isLegacyAllTabs) {
                  updateAnchorState(allTabsAnchor);
                } else {
                  // Check if all elements in parsedAnchor list are in allTabs
                  const isValidSubset =
                    allTabs && parsedAnchor.every(tab => tab in allTabs);
                  if (!isValidSubset) {
                    clearDeletedAnchor();
                  }
                }
              } else {
                throw new Error('Parsed value is not an array');
              }
            } catch (error) {
              if (!allTabs || !(anchor in allTabs)) {
                clearDeletedAnchor();
              }
            }
          } else if (nativeFilters?.all) {
            setNativeFilterOptions(
              toNativeFilterOptions(nativeFilters.all, savedFilterIds),
            );
          }
        })
        .catch(() => {
          addDangerToast(t('There was an error retrieving dashboard tabs.'));
        });
    }
  }, [
    dashboard,
    tabsEnabled,
    filtersEnabled,
    attachmentControlsVisible,
    currentAlert?.extra,
    addDangerToast,
  ]);

  const databaseLabel = currentAlert?.database && !currentAlert.database.label;
  useEffect(() => {
    // Find source if current alert has one set
    if (databaseLabel) {
      updateAlertState('database', getSourceData());
    }
  }, [databaseLabel, getSourceData]);

  const loadDashboardOptions = useMemo(
    () =>
      (input = '', page: number, pageSize: number) => {
        const query = rison.encode_uri({
          filter: input,
          page,
          page_size: pageSize,
        });
        return SupersetClient.get({
          endpoint: `/api/v1/report/related/dashboard?q=${query}`,
        }).then(response => {
          const list = response.json.result.map(
            (item: {
              value: number;
              text: string;
              extra?: { published?: boolean };
            }) => ({
              value: item.value,
              label:
                item.extra?.published === false
                  ? t('%s (Draft)', item.text)
                  : item.text,
            }),
          );
          setDashboardOptions(list);
          return { data: list, totalCount: response.json.count };
        });
      },
    [],
  );

  const getDashboardData = (db?: MetaObject) => {
    const dashboard = db || currentAlert?.dashboard;

    if (!dashboard || dashboard.label) {
      return null;
    }

    let result;

    // Cycle through dashboard options to find the selected option
    dashboardOptions.forEach(dash => {
      if (dash.value === dashboard.value || dash.value === dashboard.id) {
        result = dash;
      }
    });

    return result;
  };

  const getChartData = useCallback(
    (chartData?: MetaObject) => {
      const chart = chartData || currentAlert?.chart;

      if (!chart || chart.label) {
        return null;
      }

      let result;

      // Cycle through chart options to find the selected option
      chartOptions.forEach(slice => {
        if (slice.value === chart.value || slice.value === chart.id) {
          result = slice;
        }
      });

      return result;
    },
    [chartOptions, currentAlert?.chart],
  );

  const noChartLabel = currentAlert?.chart && !currentAlert?.chart.label;
  useEffect(() => {
    // Find source if current alert has one set
    if (noChartLabel) {
      updateAlertState('chart', getChartData());
    }
  }, [getChartData, noChartLabel]);

  const loadChartOptions = useMemo(
    () =>
      (input = '', page: number, pageSize: number) => {
        const query = rison.encode_uri({
          filter: input,
          page,
          page_size: pageSize,
        });
        return SupersetClient.get({
          endpoint: `/api/v1/report/related/chart?q=${query}`,
        }).then(response => {
          const list = response.json.result.map(
            (item: { value: number; text: string }) => ({
              value: item.value,
              label: item.text,
            }),
          );

          setChartOptions(list);
          return { data: list, totalCount: response.json.count };
        });
      },
    [],
  );

  const getChartVisualizationType = (chart: SelectValue) => {
    if (!chart || typeof chart !== 'object' || chart.value === undefined) {
      return;
    }
    return SupersetClient.get({
      endpoint: `/api/v1/chart/${chart.value}`,
    }).then(response => setChartVizType(response.json.result.viz_type));
  };

  const updateEmailSubject = () => {
    const chartLabel = currentAlert?.chart?.label;
    const dashboardLabel = currentAlert?.dashboard?.label;
    if (!currentAlert?.name) {
      setEmailSubject('');
      return;
    }
    switch (contentType) {
      case ContentType.Chart:
        setEmailSubject(`${currentAlert?.name}: ${chartLabel || ''}`);
        break;

      case ContentType.Dashboard:
        setEmailSubject(`${currentAlert?.name}: ${dashboardLabel || ''}`);
        break;

      default:
        setEmailSubject('');
    }
  };

  // Handle input/textarea updates
  const onInputChange = (
    event: ChangeEvent<HTMLTextAreaElement | HTMLInputElement>,
  ) => {
    const {
      target: { type, value, name },
    } = event;
    const parsedValue = type === 'number' ? parseInt(value, 10) || null : value;

    updateAlertState(name, parsedValue);

    if (name === 'name') {
      markTouched('name');
      updateEmailSubject();
    }
  };

  const handleAddFilterField = () => {
    setNativeFilterData([
      ...nativeFilterData,
      {
        nativeFilterId: null,
        columnLabel: '',
        columnName: '',
        filterValues: [],
      },
    ]);
  };

  const handleRemoveFilterField = (filterIdx: number) => {
    invalidateNativeFilterRequest(
      nativeFilterData[filterIdx]?.nativeFilterId ?? null,
    );
    setNativeFilterData(current =>
      current.filter((_, idx) => idx !== filterIdx),
    );
  };

  const onCustomWidthChange = (value: number | string | null | undefined) => {
    const numValue =
      value === null ||
      value === undefined ||
      (typeof value === 'string' && Number.isNaN(Number(value)))
        ? null
        : Number(value);
    updateAlertState('custom_width', numValue);
  };

  const onTimeoutVerifyChange = (
    event: ChangeEvent<HTMLTextAreaElement | HTMLInputElement>,
  ) => {
    const { target } = event;
    const value = +target.value;

    // Need to make sure grace period is not lower than TIMEOUT_MIN
    if (value === 0) {
      updateAlertState(target.name, undefined);
    } else {
      updateAlertState(
        target.name,
        value ? Math.max(value, TIMEOUT_MIN) : value,
      );
    }
  };

  const onSQLChange = (value: string) => {
    updateAlertState('sql', value || '');
  };

  const onEditorsChange = (value: SubjectPickerValue[]) => {
    markTouched('editors');
    updateAlertState('editors', value || []);
  };

  const onRunAsChange: NonNullable<
    ComponentProps<typeof AsyncSelect>['onChange']
  > = value => {
    updateAlertState('run_as', value || null);
  };

  const onRunAlertQueryAsChange: NonNullable<
    ComponentProps<typeof AsyncSelect>['onChange']
  > = value => {
    updateAlertState('run_alert_query_as', value || null);
  };

  const onSourceChange = (value: Array<SelectValue>) => {
    updateAlertState('database', value || []);
  };

  const onDashboardChange = (dashboard: SelectValue) => {
    updateAlertState('dashboard', dashboard || undefined);
    updateAlertState('chart', null);
    if (tabsEnabled) {
      setTabOptions([]);
      updateAnchorState('');
    }
    if (tabsEnabled || filtersEnabled) {
      setNativeFilterOptions([]);
    }
    if (filtersEnabled) {
      Object.keys(requestIdRef.current).forEach(invalidateNativeFilterRequest);
      setLoadingNativeFilterIds(new Set());
      setNativeFilterErrors({});
      setNativeFilterData([
        {
          filterName: '',
          filterType: '',
          nativeFilterId: null,
          columnLabel: '',
          columnName: '',
          filterValues: [],
        },
      ]);
    }
  };

  const openDashboardInNewTab = (dashboardId?: number | string | null) => {
    if (!dashboardId) return;
    navigateTo(`/dashboard/${dashboardId}/`, { newWindow: true });
  };

  const onChartChange = (chart: SelectValue) => {
    getChartVisualizationType(chart);
    updateAlertState('chart', chart || undefined);
    updateAlertState('dashboard', null);
  };

  const openChartInNewTab = (chartId?: number | string | null) => {
    if (!chartId) return;
    navigateTo(`/explore/?slice_id=${chartId}`, { newWindow: true });
  };

  const onActiveSwitch = (checked: boolean) => {
    updateAlertState('active', checked);
  };

  const onConditionChange = (op: Operator) => {
    setConditionNotNull(op === 'not null');

    const config = {
      op,
      threshold: currentAlert
        ? currentAlert.validator_config_json?.threshold
        : undefined,
    };

    updateAlertState('validator_config_json', config);
  };

  const onThresholdChange = (value: number | null) => {
    const config = {
      op: currentAlert ? currentAlert.validator_config_json?.op : undefined,
      threshold: value,
    };

    updateAlertState('validator_config_json', config);
  };

  const onLogRetentionChange = (retention: number) => {
    updateAlertState('log_retention', retention);
  };

  const onTimezoneChange = (timezone: string) => {
    updateAlertState('timezone', timezone);
  };

  const onContentTypeChange = (value: string) => {
    // When switch content type, reset force_screenshot to false
    setForceScreenshot(false);
    setContentType(value);
  };

  const onFormatChange = (value: string) => {
    setReportFormat(value);
  };
  const onForceScreenshotChange = (e: CheckboxChangeEvent) => {
    setForceScreenshot(e.target.checked);
  };

  const onChangeDashboardFilter = (idx: number, nativeFilterId: string) => {
    if (
      !nativeFilterId ||
      nativeFilterId === 'undefined' ||
      nativeFilterId === 'null'
    )
      return;

    // find specific filter tied to the selected filter
    const filters = Object.values(tabNativeFilters).flatMap(arr => arr ?? []);
    const filter = filters.find(f => f.id === nativeFilterId);
    if (!filter || isSemanticViewFilter(filter)) return;

    const { filterType, adhoc_filters: adhocFilters } = filter;
    const filterAlreadyExist = nativeFilterData.some(
      filter => filter.nativeFilterId === nativeFilterId,
    );

    if (filterAlreadyExist) {
      addDangerToast(t('This filter already exist on the report'));
      return;
    }

    const filterName = filter.name;

    let columnName: string;
    if (
      filterType === 'filter_time' ||
      filterType === 'filter_timecolumn' ||
      filterType === 'filter_timegrain'
    ) {
      columnName = filter.name;
    } else {
      columnName = filter.targets[0].column.name;
    }

    const datasetId = filter.targets[0].datasetId || null;

    const columnLabel = nativeFilterOptions.filter(
      filter => filter.value === nativeFilterId,
    )[0].label;
    const dashboardId = currentAlert?.dashboard?.value;

    // Get values tied to the selected filter
    const filterValues = {
      formData: {
        datasource: `${datasetId}__table`,
        groupby: [columnName],
        metrics: ['count'],
        row_limit: 1000,
        showSearch: true,
        viz_type: 'filter_select',
        type: 'NATIVE_FILTER',
        dashboardId,
        adhoc_filters: adhocFilters,
      },
      force: false,
      ownState: {},
    };

    invalidateNativeFilterRequest(
      nativeFilterData[idx]?.nativeFilterId ?? null,
    );

    setNativeFilterData(current =>
      current.map((currentFilter, index) =>
        index === idx
          ? {
              ...currentFilter,
              filterName,
              filterType,
              nativeFilterId,
              columnLabel,
              columnName,
              optionFilterValues: [],
              filterValues: [],
            }
          : currentFilter,
      ),
    );
    loadNativeFilterOptions(nativeFilterId, () => {
      if (
        filterType === 'filter_time' ||
        filterType === 'filter_timecolumn' ||
        filterType === 'filter_timegrain'
      ) {
        return fetchDashboardFilterValues(
          dashboardId,
          columnName,
          datasetId,
          filterType,
          adhocFilters,
        );
      }

      return getChartDataRequest(filterValues).then(response =>
        response.json.result[0].data.map(
          (item: Record<string, string | number>) => ({
            value: item[columnName],
            label: item[columnName],
          }),
        ),
      );
    });
  };

  const onChangeDashboardFilterValue = (
    idx: number,
    filterValues:
      | SelectValue
      | SelectValue[]
      | string
      | string[]
      | number
      | number[],
  ) => {
    let values: any;
    if (typeof filterValues === 'string') {
      values = [filterValues];
    } else {
      values = filterValues;
    }

    setNativeFilterData(
      nativeFilterData.map((filter, index) =>
        index === idx ? { ...filter, filterValues: values } : filter,
      ),
    );
  };

  // Make sure notification settings has the required info
  const checkNotificationSettings = () => {
    if (!notificationSettings.length) {
      return false;
    }

    const hasTeamsRecipients = notificationSettings.some(
      setting => setting.method === NotificationMethodOption.Teams,
    );
    const sftpSettings = notificationSettings.filter(
      setting => setting.method === NotificationMethodOption.Sftp,
    );
    // Match the backend's delivery-change check so unavailable integrations do
    // not prevent pausing or editing metadata on an existing alert.
    const normalizeRecipients = (
      recipients: {
        type: string;
        recipient_config_json: string | Recipient['recipient_config_json'];
      }[],
    ) =>
      JSON.stringify(
        recipients
          .map(({ type, recipient_config_json: config }) => {
            const parsed =
              typeof config === 'string' ? JSON.parse(config) : config;
            return JSON.stringify([
              type,
              Object.entries(parsed)
                .filter(
                  ([key, value]) =>
                    value !== undefined &&
                    !(
                      type !== NotificationMethodOption.Teams &&
                      ['ccTarget', 'bccTarget', 'path'].includes(key) &&
                      value === ''
                    ),
                )
                .sort(([left], [right]) => left.localeCompare(right)),
            ]);
          })
          .sort(),
      );
    const deliveryUnchanged =
      (hasTeamsRecipients || sftpSettings.length > 0) &&
      isEditMode &&
      resource &&
      !(currentAlert?.active && !resource.active) &&
      resource.type === (isReport ? 'Report' : 'Alert') &&
      resource.report_format === effectiveReportFormat &&
      normalizeRecipients(resource.recipients || []) ===
        normalizeRecipients(getRecipients());
    const invalidTeamsRecipients =
      hasTeamsRecipients &&
      ((!deliveryUnchanged &&
        (!teamsSupported || !teamsIntegrationAvailable)) ||
        notificationSettings.some(
          setting =>
            setting.method === NotificationMethodOption.Teams &&
            !setting.recipients,
        ));
    if (invalidTeamsRecipients) return false;
    if (
      sftpSettings.some(
        setting =>
          !setting.recipients ||
          (!deliveryUnchanged && (!sftpSupported || !sftpAvailable)),
      )
    ) {
      return false;
    }

    let hasInfo = false;

    notificationSettings.forEach(setting => {
      if (!!setting.method && setting.recipients?.length) {
        hasInfo = true;
      }
    });

    return hasInfo;
  };

  const checkEmailFormat = () => {
    if (!notificationSettings.length) {
      return true;
    }

    const validateEmails = (emails: string): boolean => {
      if (!emails) return true; // No emails to validate
      return emails
        .split(/[,;]/)
        .every(email => EMAIL_REGEX.test(email.trim()));
    };

    // Use array method to check conditions
    return notificationSettings.every(setting => {
      if (!!setting.method && setting.method === 'Email') {
        return (
          (!setting.recipients?.length || validateEmails(setting.recipients)) &&
          (!setting.cc || validateEmails(setting.cc)) &&
          (!setting.bcc || validateEmails(setting.bcc))
        );
      }
      return true; // Non-Email methods are considered valid
    });
  };

  const renderFilterValueSelect = (filter: ExtraNativeFilter, idx: number) => {
    if (!filter) return null;
    const { filterType, filterValues } = filter;
    if (filterType === 'filter_range') {
      const min = filterValues?.[0];
      const max = filterValues?.[1];
      return (
        <div>
          <div className="inline-container">
            <InputNumber
              value={min}
              onChange={value => {
                setNativeFilterData(
                  nativeFilterData.map((f: any) =>
                    f.nativeFilterId === filter.nativeFilterId
                      ? { ...f, filterValues: [value, filterValues?.[1]] }
                      : f,
                  ),
                );
              }}
            />
            <StyledDivider>-</StyledDivider>
            <InputNumber
              value={max}
              onChange={value => {
                setNativeFilterData(
                  nativeFilterData.map((f: any) =>
                    f.nativeFilterId === filter.nativeFilterId
                      ? { ...f, filterValues: [filterValues?.[0], value] }
                      : f,
                  ),
                );
              }}
            />
          </div>
          <StatusMessage status="help">
            {t('Enter minimum and maximum values for the range filter')}
          </StatusMessage>
        </div>
      );
    }
    const filterError = nativeFilterErrors[filter.nativeFilterId ?? ''];
    if (filterError) {
      const { error, isNetworkError, retry } = filterError;
      return (
        <ErrorMessageWithStackTrace
          error={error.errors?.[0]}
          compact
          closable={false}
          errorMitigationFunction={retry}
          oauth2RetryKey={`report-filter-${filter.nativeFilterId}`}
          fallback={
            <ErrorAlert
              errorType={
                isNetworkError ? t('Network error') : t('Cannot load filter')
              }
              message={
                isNetworkError
                  ? t('Network error while attempting to fetch resource')
                  : t('Sorry, something went wrong. Try again later.')
              }
              type="error"
              compact
            />
          }
        />
      );
    }
    let mode = 'multiple';
    if (filterType === 'filter_time') {
      return (
        <ReportTimeRangeFilter
          DateFilterComponent={DateFilterComponent}
          filterId={filter.nativeFilterId ?? `time_range-${idx}`}
          limits={dashboardFilterLimits(
            Object.values(tabNativeFilters)
              .flatMap(filters => filters ?? [])
              .find(({ id }) => id === filter.nativeFilterId)?.chartsInScope,
          )}
          onRetry={retryDashboardFilterLimits}
          onChange={timeRange => {
            setNativeFilterData(
              nativeFilterData.map((f: any) =>
                filter.nativeFilterId === f.nativeFilterId
                  ? {
                      ...f,
                      filterValues: [timeRange],
                    }
                  : f,
              ),
            );
          }}
          value={filterValues?.[0]} // only showing first value in the array for filter_time
        />
      );
    }
    const isLoading = loadingNativeFilterIds.has(filter.nativeFilterId ?? '');

    if (
      filterType === 'filter_timegrain' ||
      filterType === 'filter_timecolumn'
    ) {
      mode = 'single';
    }

    return (
      <Select
        ariaLabel={t('Select Value')}
        placeholder={t('Select Value')}
        loading={isLoading}
        disabled={isLoading || !filter?.optionFilterValues}
        value={filter?.filterValues}
        options={filter?.optionFilterValues || []}
        onChange={value =>
          onChangeDashboardFilterValue(
            idx,
            value as
              | string
              | string[]
              | number
              | number[]
              | SelectValue
              | SelectValue[],
          )
        }
        mode={mode as 'multiple' | 'single'}
        onClear={() => {
          // reset filter values on filter clear
          onChangeDashboardFilterValue(idx, []);
        }}
        allowClear
      />
    );
  };

  const validateGeneralSection = () => {
    const errors = [];
    if (!currentAlert?.name?.length) {
      errors.push(TRANSLATIONS.NAME_ERROR_TEXT);
    }
    if (!currentAlert?.editors?.length) {
      errors.push(TRANSLATIONS.EDITORS_ERROR_TEXT);
    }
    const needsContentExecutor =
      isReport ||
      (attachmentsEnabledForAlerts && reportFormat !== 'NONE') ||
      !currentAlert?.run_alert_query_as_type;
    const contentExecutorChanged =
      !isEditMode ||
      currentAlert?.run_as_type !== resource?.run_as_type ||
      currentAlert?.run_as?.value !== resource?.run_as?.id;
    if (
      dynamicExecutorEnabled &&
      isAdmin &&
      (((needsContentExecutor || contentExecutorChanged) &&
        currentAlert?.run_as_type === 'fixed_user' &&
        !currentAlert?.run_as?.value) ||
        (!isReport &&
          currentAlert?.run_alert_query_as_type === 'fixed_user' &&
          !currentAlert?.run_alert_query_as?.value))
    ) {
      errors.push(TRANSLATIONS.RUN_AS_ERROR_TEXT);
    }
    updateValidationStatus(Sections.General, errors);
  };
  const validateContentSection = () => {
    const errors: string[] = [];
    if (!attachmentControlsVisible) {
      updateValidationStatus(Sections.Content, errors);
      return;
    }
    if (!(
      (contentType === ContentType.Dashboard && !!currentAlert?.dashboard) ||
      (contentType === ContentType.Chart && !!currentAlert?.chart)
    )) {
      errors.push(TRANSLATIONS.CONTENT_ERROR_TEXT);
    }

    // validate native filter
    nativeFilterData.forEach(filter => {
      const columnNameCheck = !filter.columnName || filter.columnName === '';
      const filterValuesCheck =
        !filter.filterValues || filter.filterValues.length === 0;

      if (columnNameCheck && filterValuesCheck) {
        // if both columnName and filterValues are null or empty, skip validation
        return;
      }

      // check if native filter columnName is null or empty
      if (columnNameCheck) {
        errors.push(TRANSLATIONS.NATIVE_FILTER_COLUMN_ERROR_TEXT);
      }
      // check if native filter values is null or empty
      if (filterValuesCheck) {
        errors.push(TRANSLATIONS.NATIVE_FILTER_NO_VALUES_ERROR_TEXT);
      }
    });

    updateValidationStatus(Sections.Content, errors);
  };
  const validateAlertSection = () => {
    const errors = [];
    if (!currentAlert?.database) {
      errors.push(TRANSLATIONS.DATABASE_ERROR_TEXT);
    }
    if (!currentAlert?.sql?.length) {
      errors.push(TRANSLATIONS.SQL_ERROR_TEXT);
    }
    if (!(
      (conditionNotNull || !!currentAlert?.validator_config_json?.op) &&
      (conditionNotNull ||
        currentAlert?.validator_config_json?.threshold !== undefined)
    )) {
      errors.push(TRANSLATIONS.ALERT_CONDITION_ERROR_TEXT);
    }
    updateValidationStatus(Sections.Alert, errors);
  };

  const validateScheduleSection = () => {
    const errors = [];
    if (!currentAlert?.crontab?.length) {
      errors.push(TRANSLATIONS.CRONTAB_ERROR_TEXT);
    }
    if (!currentAlert?.working_timeout) {
      errors.push(TRANSLATIONS.WORKING_TIMEOUT_ERROR_TEXT);
    }

    updateValidationStatus(Sections.Schedule, errors);
  };

  const validateNotificationSection = () => {
    const errors = [];
    const hasErrors = !checkNotificationSettings();

    if (hasErrors) {
      errors.push(TRANSLATIONS.RECIPIENTS_ERROR_TEXT);
    } else {
      // Check for email format errors
      const hasValidationErrors = !checkEmailFormat();
      if (hasValidationErrors) {
        errors.push(TRANSLATIONS.EMAIL_VALIDATION_ERROR_TEXT);
      }
    }

    if (emailError) {
      errors.push(TRANSLATIONS.EMAIL_SUBJECT_ERROR_TEXT);
    }

    // Update validation status with combined errors
    updateValidationStatus(Sections.Notification, errors);
  };

  const validateAll = () => {
    validateGeneralSection();
    validateContentSection();
    if (!isReport) validateAlertSection();
    validateScheduleSection();
    validateNotificationSection();
  };

  const enforceValidation = () => {
    const sections = [
      Sections.General,
      Sections.Content,
      isReport ? undefined : Sections.Alert,
      Sections.Schedule,
      Sections.Notification,
    ];

    const hasErrors = sections.some(
      section => section && validationStatus[section].hasErrors,
    );
    const tooltip = hasErrors ? buildErrorTooltipMessage(validationStatus) : '';
    setErrorTooltipMessage(tooltip);
    setDisableSave(hasErrors);
  };

  // Initialize
  useEffect(() => {
    const currentUserEditor =
      currentUserSubjectId !== undefined && currentUser
        ? normalizeSubjectToPickerValue({
            value: currentUserSubjectId,
            text: `${currentUser.firstName} ${currentUser.lastName}`,
            type: SubjectType.User,
            secondary_label: currentUser.email,
          })
        : undefined;

    if (
      isEditMode &&
      (!currentAlert?.id || alert?.id !== currentAlert.id || (isHidden && show))
    ) {
      if (alert?.id !== null && !loading && !fetchError) {
        const id = alert.id || 0;
        fetchResource(id);
      }
    } else if (
      !isEditMode &&
      (!currentAlert || currentAlert.id || (isHidden && show))
    ) {
      setReportFormat(DEFAULT_NOTIFICATION_FORMAT);
      setPreviousAttachmentFormat(DEFAULT_NOTIFICATION_FORMAT);
      setCurrentAlert({
        ...defaultAlert,
        editors: currentUserEditor ? [currentUserEditor] : [],
      });
      setNotificationSettings([
        {
          recipients: '',
          cc: '',
          bcc: '',
          options: allowedNotificationMethods,
          method: NotificationMethodOption.Email,
        },
      ]);
    }
  }, [alert]);

  useEffect(() => {
    if (resource) {
      // Render TimezoneSelector immediately in edit mode (data is already loaded)
      setShouldRenderTimezoneSelector(true);

      // Add native filter settings
      if (resource.extra?.dashboard?.nativeFilters) {
        const filters = resource.extra.dashboard.nativeFilters;
        setNativeFilterData(filters);
        // Seed options from saved data so names display while dashboard metadata loads
        const savedOptions = filters
          .filter(f => f.nativeFilterId && f.filterName)
          .map(f => ({ value: f.nativeFilterId!, label: f.filterName! }));
        if (savedOptions.length > 0) {
          setNativeFilterOptions(savedOptions);
        }
      }

      // Add notification settings
      const settings = (resource.recipients || []).map(setting => {
        const config =
          typeof setting.recipient_config_json === 'string'
            ? JSON.parse(setting.recipient_config_json)
            : setting.recipient_config_json;
        return {
          method: setting.type,
          recipients: config.target || setting.recipient_config_json,
          options: allowedNotificationMethods,
          cc: config.ccTarget || '',
          bcc: config.bccTarget || '',
          path: config.path || '',
        };
      });

      setNotificationSettings(settings);
      setContentType(
        resource.chart ? ContentType.Chart : ContentType.Dashboard,
      );
      setReportFormat(resource.report_format || DEFAULT_NOTIFICATION_FORMAT);
      setPreviousAttachmentFormat(
        resource.report_format && resource.report_format !== 'NONE'
          ? resource.report_format
          : DEFAULT_NOTIFICATION_FORMAT,
      );
      const validatorConfig =
        typeof resource.validator_config_json === 'string'
          ? JSON.parse(resource.validator_config_json)
          : resource.validator_config_json;

      setConditionNotNull(resource.validator_type === 'not null');

      if (resource.chart) {
        setChartVizType((resource.chart as ChartObject).viz_type);
      }
      setForceScreenshot(resource.force_screenshot);

      setCurrentAlert({
        ...resource,
        chart: resource.chart
          ? getChartData(resource.chart) || {
              value: (resource.chart as ChartObject).id,
              label: (resource.chart as ChartObject).slice_name,
            }
          : undefined,
        dashboard: resource.dashboard
          ? getDashboardData(resource.dashboard) || {
              value: (resource.dashboard as DashboardObject).id,
              label: (resource.dashboard as DashboardObject).dashboard_title,
            }
          : undefined,
        database: resource.database
          ? getSourceData(resource.database) || {
              value: (resource.database as DatabaseObject).id,
              label: (resource.database as DatabaseObject).database_name,
            }
          : undefined,
        editors: mapSubjectsToPickerValues(
          (resource.editors || []) as Subject[],
        ),
        run_as_type: resource.run_as_type,
        run_alert_query_as_type: resource.run_alert_query_as_type,
        run_as: userToOption(resource.run_as),
        run_alert_query_as: userToOption(resource.run_alert_query_as),
        validator_config_json:
          resource.validator_type === 'not null'
            ? {
                op: 'not null',
              }
            : validatorConfig,
      });
    }
  }, [resource]);

  // Validation
  const currentAlertSafe = currentAlert || {};
  useEffect(() => {
    validateAll();
    updateEmailSubject();
  }, [
    currentAlertSafe.name,
    currentAlertSafe.active,
    resource,
    isReport,
    currentAlertSafe.editors,
    currentAlertSafe.run_as,
    currentAlertSafe.run_as_type,
    currentAlertSafe.run_alert_query_as,
    currentAlertSafe.run_alert_query_as_type,
    currentAlertSafe.database,
    currentAlertSafe.sql,
    currentAlertSafe.validator_config_json,
    currentAlertSafe.crontab,
    currentAlertSafe.working_timeout,
    currentAlertSafe.dashboard,
    currentAlertSafe.chart,
    contentType,
    attachmentControlsVisible,
    reportFormat,
    teamsSupported,
    teamsIntegrationAvailable,
    sftpSupported,
    sftpAvailable,
    nativeFilterData,
    notificationSettings,
    conditionNotNull,
    emailError,
  ]);
  useEffect(() => {
    enforceValidation();
  }, [validationStatus]);

  // Show/hide
  if (isHidden && show) {
    setIsHidden(false);
    setTouchedFields({});
  }

  const getTitleText = () => {
    let titleText;

    switch (true) {
      case isEditMode && isReport:
        titleText = t('Edit report');
        break;
      case isEditMode:
        titleText = t('Edit alert');
        break;
      case isReport:
        titleText = t('Add report');
        break;
      default:
        titleText = t('Add alert');
        break;
    }

    return titleText;
  };

  const handleErrorUpdate = (hasError: boolean) => {
    setEmailError(hasError);
  };

  return (
    <StandardModal
      show={show}
      onHide={hide}
      onSave={onSave}
      saveDisabled={disableSave}
      saveText={isEditMode ? t('Save') : t('Add')}
      errorTooltip={errorTooltipMessage}
      title={getTitleText()}
      isEditMode={isEditMode}
      width={500}
      wrapProps={{ 'data-test': 'alert-report-modal' }}
    >
      <div css={AdditionalStyles(theme)}>
        {fetchError && (
          <Alert
            type="error"
            showIcon
            message={t('Could not save this schedule')}
            description={reportErrorMessage(fetchError)}
          />
        )}
        <Collapse
          expandIconPosition="end"
          activeKey={activeCollapsePanel}
          onChange={key => {
            setActiveCollapsePanel(key);
            // Delay rendering TimezoneSelector until after panel animation completes
            // Skip delay if options are already cached (instant render on subsequent opens)
            const isSchedulePanel = Array.isArray(key)
              ? key.includes('schedule')
              : key === 'schedule';
            if (isSchedulePanel) {
              const isCached = timezoneOptionsCache.isCached();
              if (isCached) {
                // Options are cached, render immediately
                setShouldRenderTimezoneSelector(true);
              } else {
                // First time, delay to avoid blocking panel animation
                setTimeout(() => {
                  setShouldRenderTimezoneSelector(true);
                }, COLLAPSE_ANIMATION_DURATION); // Match Collapse animation duration
              }
            }
          }}
          accordion
          modalMode
          items={[
            {
              key: 'general',
              label: (
                <CollapseLabelInModal
                  title={TRANSLATIONS.GENERAL_TITLE}
                  subtitle={t(
                    'Set up basic details, such as name and description.',
                  )}
                  validateCheckStatus={
                    !validationStatus[Sections.General].hasErrors
                  }
                  testId="general-information-panel"
                />
              ),
              children: (
                <div className="header-section">
                  <ModalFormField
                    label={isReport ? t('Report name') : t('Alert name')}
                    required
                    error={
                      currentAlert &&
                      touchedFields.name &&
                      !currentAlert.name?.length
                        ? isReport
                          ? t('Report name is required')
                          : t('Alert name is required')
                        : undefined
                    }
                  >
                    <Input
                      name="name"
                      placeholder={
                        isReport
                          ? t('Enter report name')
                          : t('Enter alert name')
                      }
                      value={currentAlert ? currentAlert.name : ''}
                      onChange={onInputChange}
                      onBlur={() => markTouched('name')}
                    />
                  </ModalFormField>
                  <ModalFormField
                    label={t('Editors')}
                    required
                    error={
                      currentAlert &&
                      touchedFields.editors &&
                      !currentAlert.editors?.length
                        ? t('At least one editor is required')
                        : undefined
                    }
                  >
                    <SubjectPicker
                      relatedUrl="/api/v1/report/related/editors"
                      ariaLabel={t('Editors')}
                      allowClear
                      placeholder={t('Select editors')}
                      value={currentAlert?.editors || []}
                      onChange={onEditorsChange}
                      dataTest="editors-select"
                    />
                  </ModalFormField>
                  <ModalFormField label={t('Description')}>
                    <Input
                      name="description"
                      value={currentAlert ? currentAlert.description || '' : ''}
                      placeholder={t(
                        'Include description to be sent with %s',
                        reportOrAlert,
                      )}
                      onChange={onInputChange}
                    />
                  </ModalFormField>
                  <StyledSwitchContainer>
                    <Switch
                      checked={currentAlert ? currentAlert.active : false}
                      defaultChecked
                      onChange={onActiveSwitch}
                    />
                    <div className="switch-label">
                      {isReport ? t('Report is active') : t('Alert is active')}
                    </div>
                  </StyledSwitchContainer>
                </div>
              ),
            },
            ...(isReport
              ? []
              : [
                  {
                    key: 'condition',
                    label: (
                      <CollapseLabelInModal
                        title={TRANSLATIONS.ALERT_CONDITION_TITLE}
                        subtitle={t(
                          'Define the database, SQL query, and triggering conditions for alert.',
                        )}
                        validateCheckStatus={
                          !validationStatus[Sections.Alert].hasErrors
                        }
                        testId="alert-condition-panel"
                      />
                    ),
                    children: (
                      <div>
                        {dynamicExecutorEnabled && isAdmin && (
                          <ModalFormField
                            label={t('Run alert query as')}
                            tooltip={t(
                              'The user whose database credentials are used to run the alert condition query. Defaults to the "Run as" user.',
                            )}
                            testId="run-alert-query-as-field"
                          >
                            <Flex vertical gap={theme.sizeUnit * 2}>
                              <Select
                                ariaLabel={t('Run alert query as type')}
                                options={[
                                  {
                                    value: 'inherit',
                                    label: t('Same as "Run as"'),
                                  },
                                  ...EXECUTOR_TYPE_OPTIONS,
                                ]}
                                value={
                                  currentAlert?.run_alert_query_as_type ??
                                  'inherit'
                                }
                                disabled={!isAdmin}
                                onChange={value =>
                                  updateAlertState(
                                    'run_alert_query_as_type',
                                    value === 'inherit' ? null : value,
                                  )
                                }
                              />
                              {currentAlert?.run_alert_query_as_type ===
                                'fixed_user' && (
                                <AsyncSelect
                                  ariaLabel={t('Run alert query as')}
                                  name="run_alert_query_as"
                                  allowClear={isAdmin}
                                  disabled={!isAdmin}
                                  placeholder={t('Same as "Run as"')}
                                  value={
                                    currentAlert?.run_alert_query_as?.value !==
                                      undefined &&
                                    currentAlert?.run_alert_query_as?.value !==
                                      null
                                      ? {
                                          value:
                                            currentAlert.run_alert_query_as
                                              .value,
                                          label:
                                            currentAlert.run_alert_query_as
                                              .label,
                                        }
                                      : undefined
                                  }
                                  options={loadRunAlertQueryAsUserOptions}
                                  onChange={onRunAlertQueryAsChange}
                                />
                              )}
                            </Flex>
                          </ModalFormField>
                        )}
                        <StyledInputContainer>
                          <div className="control-label">
                            {t('Database')}
                            <span className="required">*</span>
                          </div>
                          <div className="input-container">
                            <AsyncSelect
                              ariaLabel={t('Database')}
                              name="source"
                              placeholder={t('Select database')}
                              value={
                                currentAlert?.database?.label &&
                                currentAlert?.database?.value
                                  ? {
                                      value: currentAlert.database.value,
                                      label: currentAlert.database.label,
                                    }
                                  : undefined
                              }
                              options={loadSourceOptions}
                              onChange={onSourceChange}
                            />
                          </div>
                        </StyledInputContainer>
                        <StyledInputContainer>
                          <div className="control-label">
                            {t('SQL Query')}
                            <InfoTooltip
                              tooltip={t(
                                'The result of this query must be a value capable of numeric interpretation e.g. 1, 1.0, or "1" (compatible with Python\'s float() function).',
                              )}
                            />
                            <span className="required">*</span>
                          </div>
                          <TextAreaControl
                            name="sql"
                            language="sql"
                            offerEditInModal={false}
                            minLines={15}
                            maxLines={15}
                            onChange={onSQLChange}
                            readOnly={false}
                            initialValue={resource?.sql}
                            key={currentAlert?.id}
                          />
                        </StyledInputContainer>
                        <div
                          className="inline-container wrap"
                          css={css`
                            gap: ${theme.sizeUnit}px;
                          `}
                        >
                          <StyledInputContainer css={noMarginBottom}>
                            <div className="control-label" css={inputSpacer}>
                              {t('Trigger Alert If...')}
                              <span className="required">*</span>
                            </div>
                            <div className="input-container">
                              <Select
                                ariaLabel={t('Condition')}
                                onChange={onConditionChange}
                                placeholder={t('Condition')}
                                value={
                                  currentAlert?.validator_config_json?.op ||
                                  undefined
                                }
                                options={CONDITIONS}
                              />
                            </div>
                          </StyledInputContainer>
                          <StyledInputContainer css={noMarginBottom}>
                            <div className="control-label">
                              {t('Value')}{' '}
                              {!conditionNotNull && (
                                <span className="required">*</span>
                              )}
                            </div>
                            <div className="input-container">
                              <InputNumber
                                disabled={conditionNotNull}
                                name="threshold"
                                value={
                                  currentAlert?.validator_config_json
                                    ?.threshold !== undefined &&
                                  !conditionNotNull
                                    ? currentAlert.validator_config_json
                                        .threshold
                                    : ''
                                }
                                min={0}
                                placeholder={t('Value')}
                                onChange={onThresholdChange}
                              />
                            </div>
                          </StyledInputContainer>
                        </div>
                      </div>
                    ),
                  },
                ]),
            {
              key: 'contents',
              label: (
                <CollapseLabelInModal
                  title={
                    isReport
                      ? TRANSLATIONS.REPORT_CONTENTS_TITLE
                      : TRANSLATIONS.ALERT_CONTENTS_TITLE
                  }
                  subtitle={t('Customize data source, filters, and layout.')}
                  validateCheckStatus={
                    !validationStatus[Sections.Content].hasErrors
                  }
                  testId="contents-panel"
                />
              ),
              children: (
                <>
                  {dynamicExecutorEnabled && !isAdmin && (
                    <Alert
                      type={restrictedExecutor ? 'warning' : 'info'}
                      showIcon
                      message={
                        restrictedExecutor
                          ? t('Content and recipient edits are restricted')
                          : t('Content and permissions')
                      }
                      description={
                        restrictedExecutor ? (
                          <>
                            <p>
                              {isReport
                                ? t(
                                    'You can edit the name and schedule, but changing the delivered content or recipients requires updating it to execute with your permissions. Only admins can select other users.',
                                  )
                                : t(
                                    'You can edit the name and schedule. Changing the alert condition requires its query to execute with your permissions. Changing the attachment content or recipients requires updating it to execute with your permissions. Only admins can select other users.',
                                  )}
                            </p>
                            <Button
                              disabled={!currentUserOption}
                              onClick={() => {
                                setRunAsSelf(true);
                                setCurrentAlert(previous =>
                                  previous
                                    ? {
                                        ...previous,
                                        run_as: currentUserOption,
                                        run_as_type: 'fixed_user',
                                        run_alert_query_as: isReport
                                          ? null
                                          : currentUserOption,
                                        run_alert_query_as_type: isReport
                                          ? null
                                          : 'fixed_user',
                                      }
                                    : previous,
                                );
                              }}
                            >
                              {t('Execute using my permissions')}
                            </Button>
                          </>
                        ) : (
                          t(
                            'This schedule will use your permissions. You need access to its content and, for alerts, its condition query. Changes take effect when you save.',
                          )
                        )
                      }
                    />
                  )}
                  {dynamicExecutorEnabled && isAdmin && (
                    <ModalFormField
                      label={t('Run as')}
                      required={
                        isAdmin && currentAlert?.run_as_type === 'fixed_user'
                      }
                      tooltip={
                        ALERT_REPORTS_RUN_AS_TOOLTIP ||
                        t(
                          'The user whose permissions and database credentials are used to render this %s. Application default uses ALERT_REPORTS_EXECUTORS. Only admins can pick another user.',
                          reportOrAlert,
                        )
                      }
                      testId="run-as-field"
                    >
                      <Flex vertical gap={theme.sizeUnit * 2}>
                        <Select
                          ariaLabel={t('Run as type')}
                          options={CONTENT_EXECUTOR_TYPE_OPTIONS}
                          value={currentAlert?.run_as_type ?? 'legacy'}
                          disabled={!isAdmin}
                          onChange={value =>
                            updateAlertState(
                              'run_as_type',
                              value === 'legacy' ? null : value,
                            )
                          }
                        />
                        {currentAlert?.run_as_type === 'fixed_user' && (
                          <AsyncSelect
                            ariaLabel={t('Run as')}
                            name="run_as"
                            allowClear={isAdmin}
                            disabled={!isAdmin}
                            placeholder={t('Select user')}
                            value={
                              currentAlert?.run_as?.value !== undefined &&
                              currentAlert?.run_as?.value !== null
                                ? {
                                    value: currentAlert.run_as.value,
                                    label: currentAlert.run_as.label,
                                  }
                                : undefined
                            }
                            options={loadRunAsUserOptions}
                            onChange={onRunAsChange}
                          />
                        )}
                      </Flex>
                    </ModalFormField>
                  )}
                  {!isReport && attachmentsEnabledForAlerts && (
                    <StyledSwitchContainer>
                      <Switch
                        aria-label={t('Include attachment')}
                        checked={reportFormat !== 'NONE'}
                        onChange={checked => {
                          if (checked) {
                            setReportFormat(previousAttachmentFormat);
                          } else {
                            setPreviousAttachmentFormat(reportFormat);
                            setReportFormat('NONE');
                          }
                        }}
                      />
                      <div className="switch-label">
                        {t('Include attachment')}
                      </div>
                    </StyledSwitchContainer>
                  )}
                  {!attachmentControlsVisible && (
                    <p>
                      {t(
                        'No attachment will be generated. Saved attachment settings are retained.',
                      )}
                    </p>
                  )}
                  {attachmentControlsVisible && (
                    <>
                      <StyledInputContainer>
                        <div className="control-label">
                          {t('Content type')}
                          <span className="required">*</span>
                        </div>
                        <Select
                          ariaLabel={t('Select content type')}
                          onChange={onContentTypeChange}
                          value={contentType}
                          options={CONTENT_TYPE_OPTIONS}
                          placeholder={t('Select content type')}
                        />
                      </StyledInputContainer>
                      <StyledInputContainer>
                        {contentType === ContentType.Chart ? (
                          <>
                            <div className="control-label">
                              {t('Select chart')}
                              <span className="required">*</span>
                            </div>
                            <div className="input-container select-with-open-btn">
                              <div>
                                <AsyncSelect
                                  ariaLabel={t('Chart')}
                                  name="chart"
                                  allowClear
                                  value={
                                    currentAlert?.chart?.label &&
                                    currentAlert?.chart?.value
                                      ? {
                                          value: currentAlert.chart.value,
                                          label: currentAlert.chart.label,
                                        }
                                      : undefined
                                  }
                                  options={loadChartOptions}
                                  onChange={onChartChange}
                                  placeholder={t('Select chart to use')}
                                />
                              </div>
                              <div>
                                <Tooltip title={t('Open chart in new tab')}>
                                  <Button
                                    aria-label={t('Open chart in new tab')}
                                    onClick={() =>
                                      openChartInNewTab(
                                        currentAlert?.chart?.value,
                                      )
                                    }
                                    icon={<Icons.LinkOutlined iconSize="s" />}
                                    buttonSize="small"
                                    disabled={!currentAlert?.chart?.value}
                                  />
                                </Tooltip>
                              </div>
                            </div>
                          </>
                        ) : (
                          <>
                            <div className="control-label">
                              {t('Select dashboard')}
                              <span className="required">*</span>
                            </div>
                            <div className="input-container select-with-open-btn">
                              <div>
                                <AsyncSelect
                                  ariaLabel={t('Dashboard')}
                                  name="dashboard"
                                  value={
                                    currentAlert?.dashboard?.label &&
                                    currentAlert?.dashboard?.value
                                      ? {
                                          value: currentAlert.dashboard.value,
                                          label: currentAlert.dashboard.label,
                                        }
                                      : undefined
                                  }
                                  options={loadDashboardOptions}
                                  onChange={onDashboardChange}
                                  placeholder={t('Select dashboard to use')}
                                />
                              </div>
                              <div>
                                <Tooltip title={t('Open dashboard in new tab')}>
                                  <Button
                                    aria-label={t('Open dashboard in new tab')}
                                    onClick={() =>
                                      openDashboardInNewTab(
                                        currentAlert?.dashboard?.value,
                                      )
                                    }
                                    icon={<Icons.LinkOutlined iconSize="s" />}
                                    buttonSize="small"
                                    disabled={!currentAlert?.dashboard?.value}
                                  />
                                </Tooltip>
                              </div>
                            </div>
                            <DraftDashboardNotice
                              dashboardId={currentAlert?.dashboard?.value}
                              usesDefaultExecutor={
                                !dynamicExecutorEnabled ||
                                (isAdmin && !currentAlert?.run_as_type)
                              }
                              runsAsCurrentUser={
                                dynamicExecutorEnabled &&
                                ((!isAdmin && (!isEditMode || runAsSelf)) ||
                                  currentAlert?.run_as?.value ===
                                    currentUser.userId)
                              }
                              executorName={
                                dynamicExecutorEnabled &&
                                typeof currentAlert?.run_as?.label === 'string'
                                  ? currentAlert.run_as.label
                                  : undefined
                              }
                              canChooseExecutor={
                                dynamicExecutorEnabled && isAdmin
                              }
                            />
                          </>
                        )}
                      </StyledInputContainer>

                      <StyledInputContainer
                        css={
                          ['PDF', 'TEXT', 'CSV', 'XLSX', 'NONE'].includes(
                            reportFormat,
                          ) && noMarginBottom
                        }
                      >
                        {formatOptionEnabled && (
                          <>
                            <div className="control-label">
                              {t('Content format')}
                              <span className="required">*</span>
                            </div>
                            <Select
                              ariaLabel={t('Select format')}
                              onChange={onFormatChange}
                              value={reportFormat}
                              options={
                                contentType === ContentType.Dashboard
                                  ? ['pdf', 'png'].map(
                                      key =>
                                        FORMAT_OPTIONS[
                                          key as FORMAT_OPTIONS_KEY
                                        ],
                                    )
                                  : /* If chart is of text based viz type: show text
                                     format option */
                                    TEXT_BASED_VISUALIZATION_TYPES.includes(
                                        chartVizType,
                                      )
                                    ? Object.values(FORMAT_OPTIONS)
                                    : ['pdf', 'png', 'csv', 'xlsx'].map(
                                        key =>
                                          FORMAT_OPTIONS[
                                            key as FORMAT_OPTIONS_KEY
                                          ],
                                      )
                              }
                              placeholder={t('Select format')}
                            />
                          </>
                        )}
                      </StyledInputContainer>
                      {tabsEnabled && contentType === ContentType.Dashboard && (
                        <StyledInputContainer>
                          <>
                            <div className="control-label">
                              {t('Select tab')}
                            </div>
                            <StyledTreeSelect
                              disabled={tabOptions?.length === 0}
                              treeData={tabOptions}
                              value={currentAlert?.extra?.dashboard?.anchor}
                              onSelect={updateAnchorState}
                              placeholder={t('Select a tab')}
                            />
                          </>
                        </StyledInputContainer>
                      )}
                      {filtersEnabled &&
                        contentType === ContentType.Dashboard && (
                          <StyledInputContainer>
                            <AntdForm
                              className="filters"
                              name="form"
                              autoComplete="off"
                            >
                              <AntdForm.List
                                name="filters"
                                initialValue={nativeFilterData} // only show one filter field on create
                              >
                                {(fields, { add, remove }) => (
                                  <div>
                                    {fields.map(({ key, name: idx }) => (
                                      <div
                                        className="filters-container"
                                        key={key}
                                      >
                                        <div className="filters-dash-container">
                                          <div className="control-label">
                                            <span className="label-with-tooltip">
                                              {t('Dashboard Filter')}
                                            </span>
                                            <InfoTooltip
                                              tooltip={t(
                                                'Choose from existing dashboard filters and select a value to refine your report results.',
                                              )}
                                            />
                                          </div>
                                          <Select
                                            disabled={
                                              nativeFilterOptions?.length < 1 &&
                                              !nativeFilterData[idx]?.filterName
                                            }
                                            ariaLabel={t('Select Filter')}
                                            placeholder={t('Select Filter')}
                                            value={
                                              nativeFilterData[idx]
                                                ?.nativeFilterId
                                            }
                                            options={filterNativeFilterOptions(
                                              idx,
                                            )}
                                            onChange={value =>
                                              onChangeDashboardFilter(
                                                idx,
                                                String(value),
                                              )
                                            }
                                            onClear={() => {
                                              invalidateNativeFilterRequest(
                                                nativeFilterData[idx]
                                                  ?.nativeFilterId ?? null,
                                              );
                                              const updatedFilters = [
                                                ...nativeFilterData,
                                              ];
                                              updatedFilters[idx] = {
                                                nativeFilterId: null,
                                                columnLabel: '',
                                                columnName: '',
                                                filterName: '',
                                                filterValues: [],
                                              };
                                              setNativeFilterData(
                                                updatedFilters,
                                              );
                                            }}
                                            css={css`
                                              flex: 1;
                                            `}
                                            oneLine
                                            allowClear
                                          />
                                        </div>
                                        <div className="filters-dashvalue-container">
                                          <div className="control-label">
                                            {t('Value')}
                                          </div>
                                          {renderFilterValueSelect(
                                            nativeFilterData[idx],
                                            idx,
                                          )}
                                        </div>
                                        {(idx !== 0 || isEditMode) && (
                                          <div className="filters-delete">
                                            <Icons.DeleteOutlined
                                              iconSize="xl"
                                              className="filters-trashcan"
                                              onClick={() => {
                                                handleRemoveFilterField(idx);
                                                remove(idx);
                                              }}
                                            />
                                          </div>
                                        )}
                                      </div>
                                    ))}
                                    {filterNativeFilterOptions().length > 0 && (
                                      <Button
                                        buttonStyle="link"
                                        onClick={() => {
                                          handleAddFilterField();
                                          add();
                                        }}
                                      >
                                        + {t('Apply another dashboard filter')}
                                      </Button>
                                    )}
                                  </div>
                                )}
                              </AntdForm.List>
                            </AntdForm>
                          </StyledInputContainer>
                        )}
                      {isScreenshot && (
                        <StyledInputContainer
                          css={
                            !isReport &&
                            contentType === ContentType.Chart &&
                            noMarginBottom
                          }
                        >
                          <div className="control-label">
                            {t('Screenshot width')}
                          </div>
                          <div className="input-container">
                            <InputNumber
                              name="custom_width"
                              value={currentAlert?.custom_width || undefined}
                              min={600}
                              max={2400}
                              placeholder={t('Input custom width in pixels')}
                              onChange={onCustomWidthChange}
                            />
                          </div>
                        </StyledInputContainer>
                      )}
                      {(isReport || contentType === ContentType.Dashboard) &&
                        !isNoAttachment && (
                          <div className="inline-container">
                            <Checkbox
                              data-test="bypass-cache"
                              checked={forceScreenshot}
                              onChange={onForceScreenshotChange}
                            >
                              {t('Ignore cache when generating report')}
                            </Checkbox>
                          </div>
                        )}
                    </>
                  )}
                  <div className="inline-container">
                    <Checkbox
                      data-test="include-cta"
                      checked={currentAlert?.include_cta !== false}
                      onChange={(e: CheckboxChangeEvent) =>
                        updateAlertState('include_cta', e.target.checked)
                      }
                    >
                      {t('Include a link back to Superset')}
                    </Checkbox>
                    <InfoTooltip
                      tooltip={t(
                        'When unchecked, the "Explore in Superset" link is omitted from the delivered notifications.',
                      )}
                    />
                  </div>
                </>
              ),
            },
            {
              key: 'schedule',
              label: (
                <CollapseLabelInModal
                  title={TRANSLATIONS.SCHEDULE_TITLE}
                  subtitle={t(
                    'Define delivery schedule, timezone, and frequency settings.',
                  )}
                  validateCheckStatus={
                    !validationStatus[Sections.Schedule].hasErrors
                  }
                  testId="schedule-panel"
                />
              ),
              children: (
                <>
                  <AlertReportCronScheduler
                    value={currentAlert?.crontab || ''}
                    onChange={newVal => updateAlertState('crontab', newVal)}
                  />
                  <StyledInputContainer>
                    <div className="control-label">
                      {t('Timezone')} <span className="required">*</span>
                    </div>
                    {shouldRenderTimezoneSelector ? (
                      <TimezoneSelector
                        onTimezoneChange={onTimezoneChange}
                        timezone={currentAlert?.timezone}
                        minWidth="100%"
                      />
                    ) : (
                      <Loading size="s" muted position="normal" />
                    )}
                  </StyledInputContainer>
                  <StyledInputContainer>
                    <div className="control-label">
                      {t('Log retention')}
                      <span className="required">*</span>
                    </div>
                    <div className="input-container">
                      <Select
                        ariaLabel={t('Log retention')}
                        placeholder={t('Log retention')}
                        onChange={onLogRetentionChange}
                        value={currentAlert?.log_retention}
                        options={RETENTION_OPTIONS}
                        sortComparator={propertyComparator('value')}
                      />
                    </div>
                  </StyledInputContainer>
                  <StyledInputContainer css={noMarginBottom}>
                    {isReport ? (
                      <>
                        <div className="control-label">
                          {t('Working timeout')}
                          <span className="required">*</span>
                        </div>
                        <div className="input-container">
                          <NumberInput
                            min={1}
                            name="working_timeout"
                            value={currentAlert?.working_timeout || ''}
                            placeholder={t('Time in seconds')}
                            onChange={onTimeoutVerifyChange}
                            timeUnit={t('seconds')}
                          />
                        </div>
                      </>
                    ) : (
                      <>
                        <div className="control-label">{t('Grace period')}</div>
                        <div className="input-container">
                          <NumberInput
                            min={1}
                            name="grace_period"
                            value={currentAlert?.grace_period || ''}
                            placeholder={t('Time in seconds')}
                            onChange={onTimeoutVerifyChange}
                            timeUnit={t('seconds')}
                          />
                        </div>
                      </>
                    )}
                  </StyledInputContainer>
                </>
              ),
            },
            {
              key: 'notification',
              label: (
                <CollapseLabelInModal
                  title={TRANSLATIONS.NOTIFICATION_TITLE}
                  subtitle={t('Choose notification method and recipients.')}
                  validateCheckStatus={
                    !validationStatus[Sections.Notification].hasErrors
                  }
                  testId="notification-method-panel"
                />
              ),
              children: (
                <>
                  {notificationSettings.map((notificationSetting, i) => (
                    <StyledNotificationMethodWrapper
                      key={`NotificationMethod-${i}`}
                    >
                      <NotificationMethod
                        setting={{
                          ...notificationSetting,
                          options: getNotificationMethodOptions(
                            allowedNotificationMethods,
                            notificationSettings,
                            i,
                          ),
                        }}
                        teamsSupported={teamsSupported}
                        teamsIntegrationAvailable={teamsIntegrationAvailable}
                        sftpSupported={sftpSupported}
                        sftpAvailable={sftpAvailable}
                        index={i}
                        onUpdate={updateNotificationSetting}
                        onRemove={removeNotificationSetting}
                        onInputChange={onInputChange}
                        email_subject={currentAlert?.email_subject || ''}
                        defaultSubject={emailSubject || ''}
                        setErrorSubject={handleErrorUpdate}
                      />
                    </StyledNotificationMethodWrapper>
                  ))}
                  {availableNotificationMethods.length > 0 && (
                    <NotificationMethodAdd
                      data-test="notification-add"
                      status={notificationAddState}
                      onClick={onNotificationAdd}
                    />
                  )}
                </>
              ),
            },
            ...(isFeatureEnabled(FeatureFlag.AlertReportsRetry)
              ? [
                  {
                    key: 'error-handling',
                    label: (
                      <CollapseLabelInModal
                        title={t('Error handling')}
                        subtitle={t(
                          'Configure retries when alert or report generation fails before delivery.',
                        )}
                        testId="error-handling-panel"
                      />
                    ),
                    children: (
                      <div className="header-section">
                        <StyledSwitchContainer
                          css={css`
                            margin-bottom: ${theme.sizeUnit * 4}px;
                          `}
                        >
                          <Switch
                            checked={!!currentAlert?.retry_on_failure}
                            onChange={(checked: boolean) => {
                              updateAlertState('retry_on_failure', checked);
                              if (!checked) {
                                updateAlertState('send_failed_reports', false);
                                updateAlertState('retry_notify_owners', true);
                                updateAlertState(
                                  'retry_notify_recipients',
                                  false,
                                );
                                updateAlertState('retry_max_attempts', 3);
                              }
                            }}
                          />
                          <div className="switch-label">
                            {t('Enable Retries')}
                          </div>
                          <InfoTooltip
                            tooltip={t(
                              'Retry generation failures before delivery starts. Alerts re-check their condition on each attempt. Delivery failures are not replayed.',
                            )}
                          />
                        </StyledSwitchContainer>
                        {currentAlert?.retry_on_failure && (
                          <>
                            <ModalFormField label={t('Maximum Retry Attempts')}>
                              <InputNumber
                                min={1}
                                max={10}
                                value={currentAlert?.retry_max_attempts ?? 3}
                                onChange={(value: number | null) =>
                                  updateAlertState(
                                    'retry_max_attempts',
                                    value ?? 3,
                                  )
                                }
                              />
                            </ModalFormField>
                            <StyledSwitchContainer
                              css={css`
                                margin-bottom: ${theme.sizeUnit * 4}px;
                              `}
                            >
                              <Switch
                                checked={!!currentAlert?.send_failed_reports}
                                onChange={(checked: boolean) =>
                                  updateAlertState(
                                    'send_failed_reports',
                                    checked,
                                  )
                                }
                              />
                              <div className="switch-label">
                                {t('Send Failed Reports')}
                              </div>
                              <InfoTooltip
                                tooltip={t(
                                  'Notify all recipients when the report fails after exhausting all retry attempts.',
                                )}
                              />
                            </StyledSwitchContainer>
                            <ModalFormField label={t('Failure Notifications')}>
                              <Checkbox
                                checked={
                                  currentAlert?.retry_notify_owners ?? true
                                }
                                onChange={(e: CheckboxChangeEvent) =>
                                  updateAlertState(
                                    'retry_notify_owners',
                                    e.target.checked,
                                  )
                                }
                              >
                                {t('Owners')}
                              </Checkbox>
                              <Checkbox
                                checked={
                                  !!currentAlert?.retry_notify_recipients
                                }
                                onChange={(e: CheckboxChangeEvent) =>
                                  updateAlertState(
                                    'retry_notify_recipients',
                                    e.target.checked,
                                  )
                                }
                              >
                                {t('Report Recipients')}
                              </Checkbox>
                            </ModalFormField>
                          </>
                        )}
                      </div>
                    ),
                  },
                ]
              : []),
          ]}
        />
      </div>
    </StandardModal>
  );
};

export default withToasts(AlertReportModal);
