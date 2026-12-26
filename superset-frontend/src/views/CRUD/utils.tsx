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

import { logging } from '@apache-superset/core/utils';
import { t } from '@apache-superset/core/translation';
import {
  SupersetClient,
  SupersetClientResponse,
  getClientErrorObject,
  lruCache,
} from '@superset-ui/core';
import { styled } from '@apache-superset/core/theme';
import { isMobileConsumptionEnabled } from 'src/hooks/useIsMobile';
import { Chart } from 'src/types/Chart';
import {
  deletedToastContent,
  rememberArchivedType,
  ToastContent,
  deleteFailedToast,
} from 'src/utils/softDeleteCopy';
import { intersection } from 'lodash-es';
import rison from 'rison';
import type {
  ListViewFetchDataConfig as FetchDataConfig,
  ListViewFilterValue as FilterValue,
} from 'src/components';
import SupersetText from 'src/utils/textUtils';
import { findPermission } from 'src/utils/findPermission';
import { User } from 'src/types/bootstrapTypes';
import {
  TIME_RANGE_ADJUSTMENTS_FINGERPRINT_KEY,
  TIME_RANGE_ADJUSTMENTS_KEY,
  type TimeRangeAdjustment,
} from 'src/components/TimeRangeAdjustmentList/types';
import getBootstrapData from 'src/utils/getBootstrapData';
import { RecentActivity, WelcomeTable } from 'src/features/home/types';
import { normalizeSubjectToPickerValue } from 'src/features/subjects/SubjectPicker/utils';
import { announceIfDeferred } from 'src/core/deferredWrites';
import {
  Dashboard,
  EncryptedExtraField,
  FileEncryptedExtraFields,
  Filter,
  ImportError,
  TableTab,
} from './types';

// Modifies the rison encoding slightly to match the backend's rison encoding/decoding. Applies globally.
// Code pulled from rison.js (https://github.com/Nanonid/rison), rison is licensed under the MIT license.
(() => {
  const risonRef: {
    not_idchar: string;
    not_idstart: string;
    id_ok: RegExp;
    next_id: RegExp;
  } = rison as any;

  const l = [];
  for (let hi = 0; hi < 16; hi += 1) {
    for (let lo = 0; lo < 16; lo += 1) {
      if (hi + lo === 0) continue;
      const c = String.fromCharCode(hi * 16 + lo);
      if (!/\w|[-_./~]/.test(c))
        l.push(`\\u00${hi.toString(16)}${lo.toString(16)}`);
    }
  }

  risonRef.not_idchar = l.join('');
  risonRef.not_idstart = '-0123456789';

  const idrx = `[^${risonRef.not_idstart}${risonRef.not_idchar}][^${risonRef.not_idchar}]*`;

  risonRef.id_ok = new RegExp(`^${idrx}$`);
  risonRef.next_id = new RegExp(idrx, 'g');
})();

export const Actions = styled.div`
  color: ${({ theme }) => theme.colorText};
`;

const createFetchResourceMethod =
  (method: string) =>
  (
    resource: string,
    relation: string,
    handleError: (error: Response) => void,
    user?: { userId?: string | number; firstName: string; lastName: string },
  ) =>
  async (filterValue = '', page: number, pageSize: number) => {
    const resourceEndpoint = `/api/v1/${resource}/${method}/${relation}`;
    const queryParams = rison.encode_uri({
      filter: filterValue,
      page,
      page_size: pageSize,
    });
    const { json = {} } = await SupersetClient.get({
      endpoint: `${resourceEndpoint}?q=${queryParams}`,
    });

    let fetchedLoggedUser = false;
    let loggedUserExtra: Record<string, unknown> | undefined;
    const loggedUser =
      user?.userId === undefined
        ? undefined
        : {
            label: `${user.firstName} ${user.lastName}`,
            value: user.userId,
          };

    const data: {
      label: string;
      value: string | number;
      extra?: Record<string, unknown>;
    }[] = [];
    json?.result
      ?.filter(({ text }: { text: string }) => text.trim().length > 0)
      .forEach(
        ({
          text,
          value,
          extra,
        }: {
          text: string;
          value: string | number;
          extra?: Record<string, unknown>;
        }) => {
          if (
            loggedUser &&
            value === loggedUser.value &&
            text === loggedUser.label
          ) {
            fetchedLoggedUser = true;
            loggedUserExtra = extra;
          } else {
            data.push({
              label: text,
              value,
              extra,
            });
          }
        },
      );

    if (loggedUser && (!filterValue || fetchedLoggedUser)) {
      data.unshift({ ...loggedUser, extra: loggedUserExtra });
    }

    return {
      data,
      totalCount: json?.count,
    };
  };

export const PAGE_SIZE = 5;
const getParams = (filters?: Filter[], selectColumns?: string[]) => {
  const params = {
    order_column: 'changed_on_delta_humanized',
    order_direction: 'desc',
    page: 0,
    page_size: PAGE_SIZE,
    filters,
    select_columns: selectColumns,
  };
  if (!filters) delete params.filters;
  if (!selectColumns) delete params.select_columns;
  return rison.encode(params);
};

export const getEditedObjects = (userId: string | number) => {
  const filters = {
    edited: [
      {
        col: 'changed_by',
        opr: 'rel_o_m',
        value: `${userId}`,
      },
    ],
  };
  const batch = [
    SupersetClient.get({
      endpoint: `/api/v1/dashboard/?q=${getParams(filters.edited)}`,
    }),
    SupersetClient.get({
      endpoint: `/api/v1/chart/?q=${getParams(filters.edited)}`,
    }),
  ];
  return Promise.all(batch)
    .then(([editedCharts, editedDashboards]) => {
      const res = {
        editedDash: editedDashboards.json?.result.slice(0, 3),
        editedChart: editedCharts.json?.result.slice(0, 3),
      };
      return res;
    })
    .catch(err => err);
};

export const getUserEditableObjects = (
  userId: string | number,
  resource: string,
  filters: Filter[] = [
    {
      col: 'id',
      opr: 'is_editable',
      value: 1,
    },
  ],
  selectColumns?: string[],
) =>
  SupersetClient.get({
    endpoint: `/api/v1/${resource}/?q=${getParams(filters, selectColumns)}`,
  }).then(res => res.json?.result);

export const getFilteredChartsandDashboards = (
  addDangerToast: (message: string) => void,
  filters: Filter[],
  dashboardSelectColumns?: string[],
  chartSelectColumns?: string[],
) => {
  const newBatch = [
    SupersetClient.get({
      endpoint: `/api/v1/chart/?q=${getParams(filters, chartSelectColumns)}`,
    }),
    SupersetClient.get({
      endpoint: `/api/v1/dashboard/?q=${getParams(
        filters,
        dashboardSelectColumns,
      )}`,
    }),
  ];
  return Promise.all(newBatch)
    .then(([chartRes, dashboardRes]) => ({
      other: [...chartRes.json.result, ...dashboardRes.json.result],
    }))
    .catch(async response => {
      const { error } = await getClientErrorObject(response);
      const message = t(
        'There was an error fetching the filtered charts and dashboards:',
      );
      addDangerToast(`${message} ${error}`);
      return { other: [] };
    });
};

export const getRecentActivityObjs = (
  userId: string | number,
  recent: string,
  addDangerToast: (message: string) => void,
  filters: Filter[],
) =>
  SupersetClient.get({ endpoint: recent }).then(recentsRes => {
    const res: any = {};
    const distinctRes = lruCache<RecentActivity>(6);
    recentsRes.json.result.reverse().forEach((record: RecentActivity) => {
      distinctRes.set(record.item_url, record);
    });
    return getFilteredChartsandDashboards(addDangerToast, filters).then(
      ({ other }) => {
        res.other = other;
        res.viewed = distinctRes.values().reverse();
        return res;
      },
    );
  });

export const createFetchRelated = createFetchResourceMethod('related');
export const createFetchDistinct = createFetchResourceMethod('distinct');

const createFetchSubjectRelation =
  (relation: string) =>
  (
    resource: string,
    handleError: (error: Response) => void,
    user?: { userId?: string | number; firstName: string; lastName: string },
  ) => {
    const currentUserSubjectId = getBootstrapData()?.common?.user_subject_id;
    const subjectUser =
      currentUserSubjectId === undefined || !user
        ? undefined
        : {
            ...user,
            userId: currentUserSubjectId,
          };
    const fetchRelated = createFetchRelated(
      resource,
      relation,
      handleError,
      subjectUser,
    );
    return async (filterValue = '', page: number, pageSize: number) => {
      const result = await fetchRelated(filterValue, page, pageSize);
      return {
        ...result,
        data: result.data.flatMap(item => {
          const secondaryLabel = item.extra?.secondary_label as
            | string
            | undefined;
          const type = item.extra?.type as number | undefined;
          const value = normalizeSubjectToPickerValue({
            value: item.value,
            text: item.label,
            type,
            secondary_label: secondaryLabel,
          });
          return value
            ? [
                {
                  ...value,
                  title: item.label,
                },
              ]
            : [];
        }),
      };
    };
  };

export const createFetchEditors = createFetchSubjectRelation('editors');
export const createFetchSubjects = createFetchSubjectRelation('subjects');
export const createFetchViewers = createFetchSubjectRelation('viewers');

export function createErrorHandler(
  handleErrorFunc: (
    errMsg?: string | Record<string, string[] | string>,
  ) => void,
) {
  return async (e: SupersetClientResponse | string) => {
    const parsedError = await getClientErrorObject(e);
    // Taking the first error returned from the API
    const errorsArray = parsedError?.errors;
    const config = await SupersetText;
    if (
      errorsArray?.length &&
      config?.ERRORS &&
      errorsArray[0].error_type in config.ERRORS
    ) {
      parsedError.message = config.ERRORS[errorsArray[0].error_type];
    }
    logging.error(e);
    handleErrorFunc(parsedError.message || parsedError.error);
  };
}

export function handleChartDelete(
  { id, slice_name: sliceName }: Chart,
  addSuccessToast: (arg0: string, options?: ToastContent['options']) => void,
  addDangerToast: (arg0: string) => void,
  refreshData: (arg0?: FetchDataConfig | null) => void,
  chartFilter?: string,
  userId?: string | number,
  getData?: (tab: TableTab) => void,
) {
  const filters = {
    pageIndex: 0,
    pageSize: PAGE_SIZE,
    sortBy: [
      {
        id: 'changed_on_delta_humanized',
        desc: true,
      },
    ],
    filters: [
      {
        id: 'created_by',
        operator: 'rel_o_m',
        value: `${userId}`,
      },
    ],
  };
  SupersetClient.delete({
    endpoint: `/api/v1/chart/${id}`,
  }).then(
    response => {
      if (chartFilter === 'Mine') refreshData(filters);
      else if (chartFilter && getData) getData(chartFilter as TableTab);
      else refreshData();
      if (announceIfDeferred(response, addSuccessToast)) return;
      rememberArchivedType('chart');
      const toast = deletedToastContent(sliceName, 'chart');
      addSuccessToast(toast.text, toast.options);
    },
    createErrorHandler(errMsg =>
      addDangerToast(deleteFailedToast(sliceName, errMsg)),
    ),
  );
}

export function handleDashboardDelete(
  { id, dashboard_title: dashboardTitle }: Dashboard,
  refreshData: (config?: FetchDataConfig | null) => void,
  addSuccessToast: (arg0: string, options?: ToastContent['options']) => void,
  addDangerToast: (arg0: string) => void,
  dashboardFilter?: string,
  userId?: string | number,
  getData?: (tab: TableTab) => void,
) {
  return SupersetClient.delete({
    endpoint: `/api/v1/dashboard/${id}`,
  }).then(
    response => {
      const filters = {
        pageIndex: 0,
        pageSize: PAGE_SIZE,
        sortBy: [
          {
            id: 'changed_on_delta_humanized',
            desc: true,
          },
        ],
        filters: [
          {
            id: 'id',
            operator: 'is_editable',
            value: true,
          },
        ],
      };
      if (dashboardFilter === 'Mine') refreshData(filters);
      else if (dashboardFilter === 'Other' && getData)
        getData(dashboardFilter as TableTab);
      else refreshData();
      if (announceIfDeferred(response, addSuccessToast)) return;
      rememberArchivedType('dashboard');
      const toast = deletedToastContent(dashboardTitle, 'dashboard');
      addSuccessToast(toast.text, toast.options);
    },
    createErrorHandler(errMsg =>
      addDangerToast(deleteFailedToast(dashboardTitle, errMsg)),
    ),
  );
}

export function shortenSQL(sql: string, maxLines: number) {
  let lines: string[] = sql.split('\n');
  if (lines.length >= maxLines) {
    lines = lines.slice(0, maxLines);
    lines.push('...');
  }
  return lines.join('\n');
}

// loading card count for homepage
export const loadingCardCount = 5;

const breakpoints = [576, 768, 992, 1200];
export const mq = breakpoints.map(bp => `@media (max-width: ${bp}px)`);

export const CardContainer = styled.div<{
  showThumbnails?: boolean | undefined;
}>`
  ${({ showThumbnails, theme }) => `
    overflow: hidden;
    display: grid;
    justify-content: start;
    grid-gap: ${theme.sizeUnit * 12}px ${theme.sizeUnit * 4}px;
    grid-template-columns: repeat(auto-fit, 300px);
    max-height: ${showThumbnails ? '314' : '148'}px;
    margin-top: ${theme.sizeUnit * -6}px;
    padding: ${
      showThumbnails
        ? `${theme.sizeUnit * 8 + 3}px ${theme.sizeUnit * 20}px`
        : `${theme.sizeUnit * 8 + 1}px ${theme.sizeUnit * 20}px`
    };

    /* Full-width cards on mobile (consumption mode) */
    ${
      isMobileConsumptionEnabled()
        ? `@media (max-width: ${theme.screenSMMax}px) {
      grid-template-columns: 1fr;
      padding-left: ${theme.sizeUnit * 4}px;
      padding-right: ${theme.sizeUnit * 4}px;
    }`
        : ''
    }
  `}
`;

export const CardStyles = styled.div`
  cursor: pointer;
  a {
    text-decoration: none;
  }
  .ant-card-cover > div {
    /* Height is calculated based on 300px width, to keep the same aspect ratio as the 800*450 thumbnails */
    height: 168px;
  }
`;

/**
 * Cards make their whole surface clickable, but `ListViewCard` also renders its
 * cover as a router `<Link>`. A click on the cover is therefore handled twice —
 * once by the link and once by the card wrapper — pushing two identical history
 * entries for a single click, so the Back button only pops the duplicate and
 * leaves the user on the page they tried to leave. Let the link win in that case.
 */
export const isNavigationHandledByLink = (event: {
  target: EventTarget | null;
}): boolean =>
  Boolean((event.target as HTMLElement | null)?.closest?.('a[href]'));

export /* eslint-disable no-underscore-dangle */
const isNeedsPassword = (payload: any) =>
  typeof payload === 'object' &&
  Array.isArray(payload._schema) &&
  !!payload._schema?.find(
    (e: string) => e === 'Must provide a password for the database',
  );

export /* eslint-disable no-underscore-dangle */
const isNeedsSSHPassword = (payload: any) =>
  typeof payload === 'object' &&
  Array.isArray(payload._schema) &&
  !!payload._schema?.find(
    (e: string) => e === 'Must provide a password for the ssh tunnel',
  );

export /* eslint-disable no-underscore-dangle */
const isNeedsSSHPrivateKey = (payload: any) =>
  typeof payload === 'object' &&
  Array.isArray(payload._schema) &&
  !!payload._schema?.find(
    (e: string) => e === 'Must provide a private key for the ssh tunnel',
  );

export /* eslint-disable no-underscore-dangle */
const isNeedsSSHPrivateKeyPassword = (payload: any) =>
  typeof payload === 'object' &&
  Array.isArray(payload._schema) &&
  !!payload._schema?.find(
    (e: string) =>
      e === 'Must provide a private key password for the ssh tunnel',
  );

export const isAlreadyExists = (payload: any) =>
  typeof payload === 'string' &&
  payload.includes('already exists and `overwrite=true` was not passed');

export const getPasswordsNeeded = (errors: Record<string, any>[]) =>
  errors.flatMap(error =>
    Object.entries(error.extra)
      .filter(([, payload]) => isNeedsPassword(payload))
      .map(([fileName]) => fileName),
  );

export const getSSHPasswordsNeeded = (errors: Record<string, any>[]) =>
  errors.flatMap(error =>
    Object.entries(error.extra)
      .filter(([, payload]) => isNeedsSSHPassword(payload))
      .map(([fileName]) => fileName),
  );

export const getSSHPrivateKeysNeeded = (errors: Record<string, any>[]) =>
  errors.flatMap(error =>
    Object.entries(error.extra)
      .filter(([, payload]) => isNeedsSSHPrivateKey(payload))
      .map(([fileName]) => fileName),
  );

export const getSSHPrivateKeyPasswordsNeeded = (
  errors: Record<string, any>[],
) =>
  errors.flatMap(error =>
    Object.entries(error.extra)
      .filter(([, payload]) => isNeedsSSHPrivateKeyPassword(payload))
      .map(([fileName]) => fileName),
  );

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value);

const isTimeRangeAdjustment = (value: unknown): value is TimeRangeAdjustment =>
  isRecord(value) &&
  (value.kind === 'time_range_limit' || value.kind === 'filter_default') &&
  typeof value.dashboard === 'string' &&
  typeof value.name === 'string' &&
  typeof value.field === 'string' &&
  typeof value.old_label === 'string' &&
  typeof value.new_label === 'string';

export const isTimeRangeAdjustments = (
  payload: unknown,
): payload is { [TIME_RANGE_ADJUSTMENTS_KEY]: TimeRangeAdjustment[] } =>
  isRecord(payload) &&
  Array.isArray(payload[TIME_RANGE_ADJUSTMENTS_KEY]) &&
  payload[TIME_RANGE_ADJUSTMENTS_KEY].every(isTimeRangeAdjustment);

const errorExtras = (errors: unknown): Record<string, unknown>[] =>
  Array.isArray(errors)
    ? errors.flatMap(error =>
        isRecord(error) && isRecord(error.extra) ? [error.extra] : [],
      )
    : [];

export const getTimeRangeAdjustments = (
  errors: unknown,
): TimeRangeAdjustment[] =>
  errorExtras(errors).flatMap(extra =>
    Object.values(extra).flatMap(payload =>
      isTimeRangeAdjustments(payload)
        ? payload[TIME_RANGE_ADJUSTMENTS_KEY]
        : [],
    ),
  );

export const getTimeRangeAdjustmentsFingerprint = (
  errors: unknown,
): string | undefined =>
  errorExtras(errors)
    .map(extra => extra[TIME_RANGE_ADJUSTMENTS_FINGERPRINT_KEY])
    .find((value): value is string => typeof value === 'string');

export const getAlreadyExists = (errors: Record<string, any>[]) =>
  errors.flatMap(error =>
    Object.entries(error.extra)
      .filter(([, payload]) => isAlreadyExists(payload))
      .map(([fileName]) => fileName),
  );

// Matches error messages for masked_encrypted_extra fields.
// Format: "Must provide value for masked_encrypted_extra field: $.path (Label)"
// The label in parentheses is optional.
const ENCRYPTED_EXTRA_FIELD_REGEX =
  /^Must provide value for masked_encrypted_extra field: (.+?)(?:\s+\((.+)\))?$/;

export /* eslint-disable no-underscore-dangle */
const isNeedsEncryptedExtraField = (payload: any) =>
  typeof payload === 'object' &&
  Array.isArray(payload._schema) &&
  payload._schema?.some((e: string) => ENCRYPTED_EXTRA_FIELD_REGEX.test(e));

export const getEncryptedExtraFieldsNeeded = (
  errors: Record<string, any>[],
): FileEncryptedExtraFields[] =>
  errors.flatMap(error =>
    Object.entries(error.extra)
      .filter(([, payload]) => isNeedsEncryptedExtraField(payload))
      .map(([fileName, payload]) => ({
        fileName,
        fields: (payload as any)._schema
          .filter((e: string) => ENCRYPTED_EXTRA_FIELD_REGEX.test(e))
          .map((e: string) => {
            const match = e.match(ENCRYPTED_EXTRA_FIELD_REGEX);
            if (!match) return null;
            const [, path] = match;
            return { path, label: match[2] || path };
          })
          .filter(Boolean) as EncryptedExtraField[],
      })),
  );

// Key of a failed import's `extra` listing the fields the server does not
// recognise, beside the per-file keys and `issue_codes`.
const UNKNOWN_FIELDS_KEY = 'unknown_fields';

const NON_FILE_EXTRA_KEYS = new Set([
  'issue_codes',
  UNKNOWN_FIELDS_KEY,
  TIME_RANGE_ADJUSTMENTS_FINGERPRINT_KEY,
]);

/**
 * Lists the fields a failed import does not recognise, as `<file>: <field path>`.
 */
export const getUnknownFields = (errors: ImportError[]): string[] =>
  errors.flatMap(
    error => (error.extra?.[UNKNOWN_FIELDS_KEY] as string[] | undefined) ?? [],
  );

export const hasTerminalValidation = (errors: Record<string, any>[]) =>
  errors.some(error => {
    const extra = error.extra || {};
    const fileErrors = Object.entries(extra).filter(
      ([key]) => !NON_FILE_EXTRA_KEYS.has(key),
    );

    // Unknown fields alone are fixable: the user can choose to skip them.
    // A time range adjustment fingerprint alone asks the user to confirm.
    if (fileErrors.length === 0) {
      return (
        !(UNKNOWN_FIELDS_KEY in extra) &&
        typeof extra[TIME_RANGE_ADJUSTMENTS_FINGERPRINT_KEY] !== 'string'
      );
    }

    return !fileErrors.every(
      ([, payload]) =>
        isNeedsPassword(payload) ||
        isAlreadyExists(payload) ||
        isNeedsSSHPassword(payload) ||
        isNeedsSSHPrivateKey(payload) ||
        isNeedsSSHPrivateKeyPassword(payload) ||
        isNeedsEncryptedExtraField(payload) ||
        isTimeRangeAdjustments(payload),
    );
  });

export const checkUploadExtensions = (
  perm: Array<string>,
  cons: Array<string>,
) => {
  if (perm !== undefined) {
    return intersection(perm, cons).length > 0;
  }
  return false;
};

export const uploadUserPerms = (
  roles: Record<string, [string, string][]>,
  csvExt: Array<string>,
  colExt: Array<string>,
  excelExt: Array<string>,
  allowedExt: Array<string>,
) => {
  const canUploadCSV =
    findPermission('can_upload', 'Database', roles) &&
    checkUploadExtensions(csvExt, allowedExt);
  const canUploadColumnar =
    checkUploadExtensions(colExt, allowedExt) &&
    findPermission('can_upload', 'Database', roles);
  const canUploadExcel =
    checkUploadExtensions(excelExt, allowedExt) &&
    findPermission('can_upload', 'Database', roles);
  return {
    canUploadCSV,
    canUploadColumnar,
    canUploadExcel,
    canUploadData: canUploadCSV || canUploadColumnar || canUploadExcel,
  };
};

export function getFilterValues(
  tab: TableTab,
  welcomeTable: WelcomeTable,
  user?: User,
  otherTabFilters?: Filter[],
): FilterValue[] {
  if (
    tab === TableTab.Created ||
    (welcomeTable === WelcomeTable.SavedQueries && tab === TableTab.Mine)
  ) {
    return [
      {
        id: 'created_by',
        operator: 'rel_o_m',
        value: `${user?.userId}`,
      },
    ];
  }
  if (welcomeTable === WelcomeTable.SavedQueries && tab === TableTab.Favorite) {
    return [
      {
        id: 'id',
        operator: 'saved_query_is_fav',
        value: true,
      },
    ];
  }
  if (tab === TableTab.Mine && user) {
    return [
      {
        id: 'id',
        operator: 'is_editable',
        value: true,
      },
    ];
  }
  if (
    tab === TableTab.Favorite &&
    [WelcomeTable.Dashboards, WelcomeTable.Charts].includes(welcomeTable)
  ) {
    return [
      {
        id: 'id',
        operator:
          welcomeTable === WelcomeTable.Dashboards
            ? 'dashboard_is_favorite'
            : 'chart_is_favorite',
        value: true,
      },
    ];
  }
  if (tab === TableTab.Other) {
    return (otherTabFilters || []).map(flt => ({
      id: flt.col,
      operator: flt.opr,
      value: flt.value,
    }));
  }
  return [];
}
