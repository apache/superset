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

import { useCallback, useEffect, DependencyList } from 'react';
/* eslint camelcase: 0 */
import URI from 'urijs';
import {
  buildQueryContext,
  ensureIsArray,
  getChartBuildQueryRegistry,
  getChartMetadataRegistry,
  QueryFormData,
  SupersetClient,
  SetDataMaskHook,
  JsonObject,
  NO_TIME_RANGE,
} from '@superset-ui/core';
import {
  Dataset,
  getDatasetDefaultTimeFilter,
} from '@superset-ui/chart-controls';
import { availableDomains } from 'src/utils/hostNamesConfig';
import { safeStringify } from 'src/utils/safeStringify';
import { optionLabel } from 'src/utils/common';
import { ensureAppRoot } from 'src/utils/navigationUtils';
import { downloadBlob, getFilenameFromResponse } from 'src/utils/export';
import {
  DOWNLOAD_REASON_FORMATS,
  isDownloadReasonRequired,
  requestDownloadReason,
  withDownloadReason,
} from 'src/utils/downloadReason';
import { URL_PARAMS } from 'src/constants';
import {
  DISABLE_INPUT_OPERATORS,
  MULTI_OPERATORS,
  Operators,
  OPERATOR_ENUM_TO_OPERATOR_TYPE,
  UNSAVED_CHART_ID,
} from 'src/explore/constants';
import { DashboardStandaloneMode } from 'src/dashboard/util/constants';
import { Slice } from 'src/types/Chart';

// Type definitions
export type EndpointType =
  | 'base'
  | 'full'
  | 'json'
  | 'csv'
  | 'query'
  | 'results'
  | 'samples'
  | 'standalone';

/**
 * Ask the backend to cancel the database query registered under `clientId`
 * (the id sent as `client_id` with the chart-data request). The backend only
 * resolves ids within the requesting user's own in-flight queries, so this can
 * only ever cancel our own query. A falsy `stopped` in the response just means
 * nothing was running to cancel, or the engine can't cancel; not an error.
 */
export const stopChartQuery = (
  clientId: string,
  { keepalive = false }: { keepalive?: boolean } = {},
) =>
  SupersetClient.post({
    endpoint: '/api/v1/chart/data/stop',
    jsonPayload: { client_id: clientId },
    keepalive,
  });

interface ExploreState {
  slice?: Slice | null;
  form_data?: Partial<QueryFormData>;
}

interface ChartDataUriParams {
  path: string;
  qs?: Record<string, string>;
  allowDomainSharding?: boolean;
}

interface GetExploreUrlParams {
  formData: QueryFormData & { label_colors?: Record<string, string> };
  endpointType?: EndpointType | string;
  force?: boolean;
  curUrl?: string | null;
  requestParams?: Record<string, string>;
  allowDomainSharding?: boolean;
  method?: 'GET' | 'POST';
  relative?: boolean;
  includeAppRoot?: boolean;
}

interface BuildV1ChartDataPayloadParams {
  formData: QueryFormData;
  force?: boolean;
  // Per-query forced-refresh nonces (the async tasks' UUIDs), assigned to each
  // built query by index for the synchronous read-back of a forced refresh.
  queryForceNonces?: string[];
  resultFormat?: string;
  resultType?: string;
  setDataMask?: SetDataMaskHook;
  ownState?: JsonObject;
  cachedChanges?: JsonObject;
  // Client-generated id for this query, sent as `client_id` so the backend can
  // register the running query and cancel it if the user hits Stop.
  clientId?: string;
}

interface ExportChartParams {
  formData: QueryFormData;
  resultFormat?: string;
  resultType?: string;
  force?: boolean;
  ownState?: JsonObject;
  filename?: string;
  onStartStreamingExport?:
    | ((params: {
        url: string | null;
        payload: QueryFormData | ReturnType<typeof buildQueryContext>;
        exportType: string;
        exportSource: 'chart';
      }) => void)
    | null;
  /** Called when the file starts arriving. */
  onDownloadStart?: () => void;
}

interface SubjectWithColumnName {
  column_name?: string;
  sqlExpression?: string;
}

type ComparatorValue = string | number | boolean | null;

export function getChartKey(explore: ExploreState): number {
  const { slice, form_data } = explore;
  return slice?.slice_id ?? form_data?.slice_id ?? UNSAVED_CHART_ID;
}

let requestCounter = 0;
export function getHostName(allowDomainSharding = false): string {
  let currentIndex = 0;
  if (allowDomainSharding) {
    currentIndex = requestCounter % availableDomains.length;
    requestCounter += 1;

    // if domain sharding is enabled, skip main domain for fetching chart API
    // leave main domain free for other calls like fav star, save change, etc.
    // to make dashboard be responsive when it's loading large number of charts
    if (currentIndex === 0) {
      currentIndex += 1;
      requestCounter += 1;
    }
  }
  return availableDomains[currentIndex];
}

export function getAnnotationJsonUrl(
  slice_id: number | null | undefined,
  force: boolean,
): string | null {
  if (slice_id === null || slice_id === undefined) {
    return null;
  }

  const uri = URI(window.location.search);
  return uri
    .pathname(ensureAppRoot('/api/v1/chart/data'))
    .search({
      form_data: safeStringify({ slice_id }),
      force,
    })
    .toString();
}

export function getURIDirectory(
  endpointType: EndpointType | string = 'base',
  includeAppRoot = true,
): string {
  return includeAppRoot ? ensureAppRoot('/explore/') : '/explore/';
}

export function mountExploreUrl(
  endpointType: EndpointType | string,
  extraSearch: Record<string, string | number> = {},
  force = false,
  includeAppRoot = true,
): string {
  const uri = new URI('/');
  const directory = getURIDirectory(endpointType, includeAppRoot);
  const search = uri.search(true) as Record<string, string | number>;
  Object.keys(extraSearch).forEach(key => {
    search[key] = extraSearch[key];
  });
  if (endpointType === URL_PARAMS.standalone.name) {
    if (force) {
      search.force = '1';
    }
    // Callers pass the active mode through extraSearch (already merged above).
    // Only default when absent — unconditionally writing HideNav downgrades
    // mode 2 (hide nav, keep editor controls) to mode 1 (chart only) on every
    // history.replace an Explore interaction triggers.
    if (search.standalone === undefined) {
      search.standalone = DashboardStandaloneMode.HideNav;
    }
  }
  return uri.directory(directory).search(search).toString();
}

export function getChartDataUri({
  path,
  qs,
  allowDomainSharding = false,
}: ChartDataUriParams): URI {
  // The search params from the window.location are carried through,
  // but can be specified with curUrl (used for unit tests to spoof
  // the window.location).
  let uri = new URI({
    protocol: window.location.protocol.slice(0, -1),
    hostname: getHostName(allowDomainSharding),
    port: window.location.port ? window.location.port : '',
    path: ensureAppRoot(path),
  });
  if (qs) {
    uri = uri.search(qs);
  }
  return uri;
}

/**
 * This gets the minimal url for the given form data.
 * If there are dashboard overrides present in the form data,
 * they will not be included in the url.
 */
export function getExploreUrl({
  formData,
  endpointType = 'base',
  force = false,
  curUrl = null,
  requestParams = {},
  allowDomainSharding = false,
  method = 'POST',
  relative = false,
  includeAppRoot = true,
}: GetExploreUrlParams): string | null {
  if (!formData.datasource) {
    return null;
  }

  // label_colors should not pollute the URL
  // eslint-disable-next-line no-param-reassign
  delete formData.label_colors;

  let uri = relative
    ? new URI('/')
    : getChartDataUri({
        path: '/',
        allowDomainSharding,
      });
  if (curUrl) {
    uri = URI(URI(curUrl).search());
  }

  const directory = getURIDirectory(endpointType, includeAppRoot);

  // Building the querystring (search) part of the URI
  const search = uri.search(true) as Record<string, string>;
  const { slice_id, extra_filters, adhoc_filters, viz_type } = formData;
  if (slice_id) {
    const form_data: Record<string, unknown> = { slice_id };
    if (method === 'GET') {
      form_data.viz_type = viz_type;
      if (extra_filters && extra_filters.length) {
        form_data.extra_filters = extra_filters;
      }
      if (adhoc_filters && adhoc_filters.length) {
        form_data.adhoc_filters = adhoc_filters;
      }
    }
    search.form_data = safeStringify(form_data);
  }
  if (force) {
    search.force = 'true';
  }
  if (endpointType === URL_PARAMS.standalone.name) {
    search.standalone = '1';
  }
  const paramNames = Object.keys(requestParams);
  if (paramNames.length) {
    paramNames.forEach(name => {
      if (Object.hasOwn(requestParams, name)) {
        search[name] = requestParams[name];
      }
    });
  }
  return uri.search(search).directory(directory).toString();
}

export const getQuerySettings = (
  formData: Partial<QueryFormData>,
): [string] => {
  const vizMetadata = formData.viz_type
    ? getChartMetadataRegistry().get(formData.viz_type)
    : undefined;
  return [vizMetadata?.parseMethod ?? 'json-bigint'];
};

export const buildV1ChartDataPayload = async ({
  formData,
  force,
  queryForceNonces,
  resultFormat,
  resultType,
  setDataMask,
  ownState,
  cachedChanges,
  clientId,
}: BuildV1ChartDataPayloadParams): Promise<
  ReturnType<typeof buildQueryContext>
> => {
  const defaultBuildQuery = (buildQueryFormData: QueryFormData) =>
    buildQueryContext(buildQueryFormData, baseQueryObject => [
      {
        ...baseQueryObject,
      },
    ]);
  const registryResult = formData.viz_type
    ? getChartBuildQueryRegistry().get(formData.viz_type)
    : undefined;
  const buildQuery =
    (registryResult ? await registryResult : undefined) ?? defaultBuildQuery;
  const payload = await buildQuery(
    {
      ...formData,
      force,
      result_format: resultFormat,
      result_type: resultType,
    } as QueryFormData,
    {
      ownState,
      hooks: {
        setDataMask: setDataMask ?? (() => {}),
        setCachedChanges: () => {},
      },
      ...(cachedChanges && { extras: { cachedChanges } }),
    },
  );
  // Stamp each query with its forced-refresh nonce (its async task's UUID, from
  // the 202 `task_ids`, index-aligned to queries) for the synchronous read-back.
  if (queryForceNonces?.length && Array.isArray(payload.queries)) {
    payload.queries.forEach((query, index) => {
      if (queryForceNonces[index]) {
        // eslint-disable-next-line no-param-reassign
        (query as { force_nonce?: string }).force_nonce =
          queryForceNonces[index];
      }
    });
  }
  if (clientId) {
    payload.client_id = clientId;
  }
  return payload;
};

export const exportChart = async ({
  formData,
  resultFormat = 'json',
  resultType = 'full',
  force = false,
  ownState = {},
  filename: requestedFilename,
  onStartStreamingExport = null,
  onDownloadStart,
}: ExportChartParams): Promise<void> => {
  // Only tabular downloads (csv/xlsx) are gated server-side; never prompt
  // for JSON exports.
  let downloadReason = '';
  if (
    isDownloadReasonRequired() &&
    DOWNLOAD_REASON_FORMATS.includes(resultFormat)
  ) {
    const reason = await requestDownloadReason();
    if (reason === null) {
      return; // the user cancelled the download reason dialog
    }
    downloadReason = reason;
  }
  const url = withDownloadReason('/api/v1/chart/data', downloadReason);
  const payload = await buildV1ChartDataPayload({
    formData,
    force,
    resultFormat,
    resultType,
    ownState,
  });

  // Check if streaming export handler is provided (from dashboard Chart.tsx)
  if (onStartStreamingExport) {
    // Streaming uses native fetch — apply appRoot prefix here since useStreamingExport
    // does not go through SupersetClient (which would add it automatically).
    onStartStreamingExport({
      url: url ? ensureAppRoot(url) : url,
      payload,
      exportType: resultFormat,
      exportSource: 'chart',
    });
  } else {
    // Use AJAX blob download instead of form submission to enable error handling.
    // SupersetClient.postBlob calls getUrl({ endpoint }) internally, which prepends
    // appRoot — so the URL must NOT be pre-prefixed here.
    try {
      const response = await SupersetClient.postBlob(url as string, {
        form_data: safeStringify(payload),
        ...(requestedFilename ? { filename: requestedFilename } : {}),
      });

      const extension = resultFormat === 'xlsx' ? 'xlsx' : resultFormat;
      const timestamp = new Date()
        .toISOString()
        .replace(/[:.]/g, '-')
        .slice(0, -5);
      const fallbackFilename = `chart_export_${timestamp}.${extension}`;
      const filename = getFilenameFromResponse(response, fallbackFilename);

      // the server has built the file; what is left is transferring it
      onDownloadStart?.();
      const blob = await response.blob();
      downloadBlob(blob, filename);
    } catch (error) {
      if (error instanceof Response) {
        const responseError = new Error(
          `HTTP ${error.status} ${error.statusText}`,
        ) as Error & {
          status: number;
          statusText: string;
          response: Response;
        };
        responseError.status = error.status;
        responseError.statusText = error.statusText;
        responseError.response = error;
        throw responseError;
      }

      const exportError = error as Error & {
        status?: number;
        originalError?: unknown;
      };
      if (!exportError.status) {
        const enhancedError = new Error(
          exportError.message || 'Export failed',
        ) as Error & { status: number; originalError: unknown };
        enhancedError.status = 500;
        enhancedError.originalError = error;
        throw enhancedError;
      }

      throw error;
    }
  }
};

export const exploreChart = (
  formData: QueryFormData,
  requestParams?: Record<string, string>,
): void => {
  const url = getExploreUrl({
    formData,
    endpointType: 'base',
    allowDomainSharding: false,
    requestParams,
  });
  SupersetClient.postForm(
    { url: url as string },
    { form_data: safeStringify(formData) },
  );
};

export const useDebouncedEffect = (
  effect: () => void,
  delay: number,
  deps: DependencyList,
): void => {
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const callback = useCallback(effect, deps);

  useEffect(() => {
    const handler = setTimeout(() => {
      callback();
    }, delay);

    return () => {
      clearTimeout(handler);
    };
  }, [callback, delay]);
};

/** Format a filter for display, or format literals for executable SQL. */
export const getSimpleSQLExpression = (
  subject?: string | SubjectWithColumnName,
  operator?: string,
  comparator?: ComparatorValue | ComparatorValue[],
  { useDisplayValues = true }: { useDisplayValues?: boolean } = {},
): string => {
  const multiOperatorValues = [...MULTI_OPERATORS].map(
    (op: Operators) => OPERATOR_ENUM_TO_OPERATOR_TYPE[op].operation,
  );
  const isMulti = multiOperatorValues.indexOf(operator ?? '') >= 0;
  const disableInputOperatorValues = DISABLE_INPUT_OPERATORS.map(
    (op: Operators) => OPERATOR_ENUM_TO_OPERATOR_TYPE[op].operation,
  );
  const showComparator =
    disableInputOperatorValues.indexOf(operator ?? '') === -1;
  // A dataset column carries column_name. Adhoc SQL carries sqlExpression.
  // The filter pill picks its own label and does not use this text.
  let expression: string =
    typeof subject === 'object'
      ? (subject?.column_name ?? subject?.sqlExpression ?? '')
      : (subject ?? '');
  if (subject && operator) {
    expression += ` ${operator}`;
    const firstValue =
      isMulti && Array.isArray(comparator) ? comparator[0] : comparator;
    const comparatorArray = ensureIsArray(comparator);
    // Pattern operators compare text, so numeric-looking patterns such as
    // '0012' stay quoted.
    const isPatternOperator = [
      'LIKE',
      'ILIKE',
      'NOT LIKE',
      'NOT ILIKE',
    ].includes(operator);
    const isString =
      firstValue !== undefined &&
      (isPatternOperator ||
        typeof firstValue === 'boolean' ||
        Number.isNaN(Number(firstValue)));
    const quote = isString ? "'" : '';
    const [prefix, suffix] = isMulti ? ['(', ')'] : ['', ''];
    if (comparatorArray.length > 0 && showComparator) {
      const formattedComparators = comparatorArray.map(val => {
        if (!useDisplayValues) {
          if (typeof val === 'string') {
            // Chart label maps and pivot keys stringify numeric dimensions
            // (Python str(): '2024', '20.0', '1.50', '1e-05', big integers).
            // Keep plain decimal literals bare for strict numeric comparisons.
            // Pattern operators compare text, so they never take this shortcut.
            if (
              !isPatternOperator &&
              /^-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?$/.test(val)
            ) {
              return val;
            }
            return `'${val.replace(/'/g, "''")}'`;
          }
          if (val === null) {
            return 'NULL';
          }
          if (typeof val === 'boolean') {
            return val ? 'TRUE' : 'FALSE';
          }
          return String(val);
        }
        const label = optionLabel(val);
        // Array-literal values (e.g. ['a', 'b']) are shown as-is rather than
        // quoted/escaped as a string, so array-column filters read naturally.
        const asString = String(label);
        if (asString.startsWith('[') && asString.endsWith(']')) {
          return asString;
        }
        return `${quote}${isString ? asString.replace(/'/g, "''") : label}${quote}`;
      });
      expression += ` ${prefix}${formattedComparators.join(', ')}${suffix}`;
    }
  }
  return expression;
};

export function formatSelectOptions<T extends { toString(): string }>(
  options: T[],
): [T, string][] {
  return options.map(opt => [opt, opt.toString()]);
}

/**
 * Returns the range of the time filter Explore adds while it opens a chart:
 * the dataset's default time filter for a new chart, otherwise the instance
 * default. A `time_range` carried in the form data (for example SQL Lab's
 * `'No filter'`) is ignored, as it was before dataset defaults existed.
 */
export function getInitialTimeRange(
  isNewChart: boolean,
  dataset: Pick<Dataset, 'extra'> | null | undefined,
  defaultTimeFilter?: string,
): string {
  return (
    (isNewChart && getDatasetDefaultTimeFilter(dataset)) ||
    defaultTimeFilter ||
    NO_TIME_RANGE
  );
}
