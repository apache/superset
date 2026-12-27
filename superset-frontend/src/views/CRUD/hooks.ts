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
import { useState, useEffect, useCallback, useRef } from 'react';
import { t } from '@apache-superset/core/translation';
import {
  makeApi,
  SupersetClient,
  JsonObject,
  ErrorTypeEnum,
  getClientErrorObject,
} from '@superset-ui/core';

import {
  createErrorHandler,
  getAlreadyExists,
  getPasswordsNeeded,
  hasTerminalValidation,
  getSSHPasswordsNeeded,
  getSSHPrivateKeysNeeded,
  getSSHPrivateKeyPasswordsNeeded,
  getEncryptedExtraFieldsNeeded,
  getTimeRangeAdjustments,
  getTimeRangeAdjustmentsFingerprint,
  getUnknownFields,
} from 'src/views/CRUD/utils';
import type { TimeRangeAdjustment } from 'src/components/TimeRangeAdjustmentList/types';
import type {
  ListViewFetchDataConfig as FetchDataConfig,
  ListViewFilterValue as FilterValue,
} from 'src/components';
import { Chart, Slice } from 'src/types/Chart';
import copyTextToClipboard from 'src/utils/copy';
import { getShareableUrl } from 'src/utils/navigationUtils';
import SupersetText from 'src/utils/textUtils';
import { DatabaseObject } from 'src/features/databases/types';
import {
  subscribeRealtime,
  subscribeRealtimeOpen,
} from 'src/middleware/realtime';
import {
  FavoriteStatus,
  FileEncryptedExtraFields,
  ImportResourceName,
} from './types';

// Realtime list views coalesce a burst of entity-change nudges into at most one
// batched row fetch per this window, bounding backend load under heavy churn.
export const REALTIME_REFETCH_DEBOUNCE_MS = 1000;

interface ListViewResourceState<D extends object = any> {
  loading: boolean;
  collection: D[];
  count: number;
  permissions: string[];
  lastFetchDataConfig: FetchDataConfig | null;
  bulkSelectEnabled: boolean;
  lastFetched?: string;
}

const reservedListQueryParams = new Set([
  'filters',
  'order_column',
  'order_direction',
  'page',
  'page_size',
  'select_columns',
]);

const parsedErrorMessage = (
  errorMessage: Record<string, string[] | string> | string,
) => {
  if (typeof errorMessage === 'string') {
    return errorMessage;
  }
  return Object.entries(errorMessage)
    .map(([key, value]) => {
      if (Array.isArray(value)) {
        return `(${key}) ${value.join(', ')}`;
      }
      return `(${key}) ${value}`;
    })
    .join('\n');
};

export function useListViewResource<D extends object = any>(
  resource: string,
  resourceLabel: string, // resourceLabel for translations
  handleErrorMsg: (errorMsg: string) => void,
  infoEnable = true,
  defaultCollectionValue: D[] = [],
  baseFilters?: FilterValue[], // must be memoized
  initialLoadingState = true,
  selectColumns?: string[],
  // Realtime: when enabled, the list subscribes to the entity-change nudge
  // channel and live-patches only its currently-displayed rows (see the
  // realtime effect below).
  enableRealtime = false,
) {
  const [state, setState] = useState<ListViewResourceState<D>>({
    count: 0,
    collection: defaultCollectionValue,
    loading: initialLoadingState,
    lastFetchDataConfig: null,
    permissions: [],
    bulkSelectEnabled: false,
  });

  const updateState = useCallback(
    (update: Partial<ListViewResourceState<D>>) => {
      setState(currentState => ({ ...currentState, ...update }));
    },
    [],
  );

  function toggleBulkSelect() {
    updateState({ bulkSelectEnabled: !state.bulkSelectEnabled });
  }

  const handleErrorMsgRef = useRef(handleErrorMsg);
  useEffect(() => {
    handleErrorMsgRef.current = handleErrorMsg;
  });

  useEffect(() => {
    if (!infoEnable) return;
    SupersetClient.get({
      endpoint: `/api/v1/${resource}/_info?q=${rison.encode({
        keys: ['permissions'],
      })}`,
    }).then(
      ({ json: infoJson = {} }) => {
        updateState({
          permissions: infoJson.permissions,
        });
      },
      createErrorHandler(errMsg =>
        handleErrorMsgRef.current(
          t(
            'An error occurred while fetching %s info: %s',
            resourceLabel,
            errMsg,
          ),
        ),
      ),
    );
  }, [infoEnable, resource, resourceLabel, updateState]);

  const hasPerm = useCallback(
    (perm: string) => {
      if (!state.permissions.length) {
        return false;
      }

      return Boolean(state.permissions.some(p => p === perm));
    },
    [state.permissions],
  );

  const lastFetchDataConfigRef = useRef<FetchDataConfig | null>(null);
  const latestRequestIdRef = useRef(0);

  const fetchData = useCallback(
    ({
      pageIndex,
      pageSize,
      sortBy,
      filters: filterValues,
      extraQueryParams,
    }: FetchDataConfig) => {
      const requestId = latestRequestIdRef.current + 1;
      latestRequestIdRef.current = requestId;
      const isLatest = () => latestRequestIdRef.current === requestId;
      const config: FetchDataConfig = {
        filters: filterValues,
        pageIndex,
        pageSize,
        sortBy,
        extraQueryParams,
      };
      lastFetchDataConfigRef.current = config;
      // set loading state, cache the last config for refreshing data.
      updateState({
        lastFetchDataConfig: config,
        loading: true,
      });
      const filterExps = (baseFilters || [])
        .concat(filterValues)
        .filter(
          ({ value }) => value !== '' && value !== null && value !== undefined,
        )
        .map(({ id, operator: opr, value }) => ({
          col: id,
          opr,
          value: Array.isArray(value)
            ? value.map(v =>
                v && typeof v === 'object' && 'value' in v ? v.value : v,
              )
            : value && typeof value === 'object' && 'value' in value
              ? value.value
              : value,
        }));

      const safeExtraQueryParams = Object.fromEntries(
        Object.entries(extraQueryParams ?? {}).filter(
          ([key]) => !reservedListQueryParams.has(key),
        ),
      );
      const queryParams = rison.encode_uri({
        ...safeExtraQueryParams,
        order_column: sortBy[0].id,
        order_direction: sortBy[0].desc ? 'desc' : 'asc',
        page: pageIndex,
        page_size: pageSize,
        ...(filterExps.length ? { filters: filterExps } : {}),
        ...(selectColumns?.length ? { select_columns: selectColumns } : {}),
      });

      return SupersetClient.get({
        endpoint: `/api/v1/${resource}/?q=${queryParams}`,
      })
        .then(
          ({ json = {} }) => {
            if (!isLatest()) {
              return;
            }
            updateState({
              collection: json.result,
              count: json.count,
              lastFetched: new Date().toISOString(),
            });
          },
          createErrorHandler(errMsg => {
            if (isLatest()) {
              handleErrorMsg(
                t(
                  'An error occurred while fetching %ss: %s',
                  resourceLabel,
                  errMsg,
                ),
              );
            }
          }),
        )
        .finally(() => {
          if (isLatest()) {
            updateState({ loading: false });
          }
        });
    },
    [
      baseFilters,
      handleErrorMsg,
      resource,
      resourceLabel,
      selectColumns,
      updateState,
    ],
  );

  const refreshData = useCallback(
    (provideConfig?: FetchDataConfig) => {
      if (lastFetchDataConfigRef.current) {
        return fetchData(lastFetchDataConfigRef.current);
      }
      if (provideConfig) {
        return fetchData(provideConfig);
      }
      return null;
    },
    [fetchData],
  );

  // Realtime list updates: on an entity-change nudge for a row currently on
  // screen, debounce-collect the ids and batch-refetch just those rows through
  // the normal authorized list endpoint (authz/RLS still apply), merging them in
  // place. Update-only — no new-row insertion — and best-effort, so a downed
  // socket just defers the update to the next normal fetch.
  const collectionRef = useRef(state.collection);
  collectionRef.current = state.collection;

  useEffect(() => {
    if (!enableRealtime) return undefined;

    const pendingIds = new Set<string>();
    let debounceId: ReturnType<typeof setTimeout> | undefined;

    // Nudges carry the row's integer primary key (see superset/tasks/manager.py),
    // which is also what the list endpoint filters on.
    const rowId = (row: D): string =>
      String((row as Record<string, unknown>).id);
    const isDisplayed = (id: string): boolean =>
      collectionRef.current.some(row => rowId(row) === id);

    // Batch-fetch the given displayed rows and merge them in place (keep order,
    // count, and untouched row references so React re-renders only changed rows).
    const patchRows = (ids: string[]) => {
      if (!ids.length) return;
      // Snapshot the latest full-fetch request id; if a newer page/filter/refresh
      // (fetchData) lands before this background patch resolves, discard the patch
      // so a stale reconcile snapshot can't overwrite fresher rows by id.
      const requestId = latestRequestIdRef.current;
      const query = rison.encode_uri({
        filters: [{ col: 'id', opr: 'in', value: ids }],
        page: 0,
        page_size: ids.length,
      });
      SupersetClient.get({ endpoint: `/api/v1/${resource}/?q=${query}` })
        .then(({ json = {} }) => {
          if (latestRequestIdRef.current !== requestId) return;
          const fetched: D[] = json.result ?? [];
          if (!fetched.length) return;
          const byId = new Map(fetched.map(row => [rowId(row), row]));
          setState(current => ({
            ...current,
            collection: current.collection.map(
              row => byId.get(rowId(row)) ?? row,
            ),
          }));
        })
        .catch(() => {
          // Best-effort: a failed patch just leaves the stale rows until the
          // next normal fetch; never surface a toast for a background refresh.
        });
    };

    const flush = () => {
      debounceId = undefined;
      // Re-check membership: the collection may have changed (paged/filtered)
      // since the nudges arrived, so only fetch rows still on screen.
      const ids = [...pendingIds].filter(isDisplayed);
      pendingIds.clear();
      patchRows(ids);
    };

    // `entity.changed` nudges are broadcast for every entity type; filter to this
    // list's resource by the payload's entity_type before matching rows.
    const unsubscribe = subscribeRealtime(
      'entity.changed',
      (payload: unknown) => {
        if (!payload || typeof payload !== 'object') return;
        const { entity_type: entityType, id } = payload as {
          entity_type?: unknown;
          id?: unknown;
        };
        if (entityType !== resource || id == null) return;
        const idStr = String(id);
        if (!isDisplayed(idStr)) return;
        pendingIds.add(idStr);
        if (debounceId === undefined) {
          debounceId = setTimeout(flush, REALTIME_REFETCH_DEBOUNCE_MS);
        }
      },
    );

    // Nudges are lossy and not replayed, so after recovering from a dropped
    // socket refetch the currently-displayed rows once to reconcile anything
    // missed while disconnected. Only on a real `reconnect`, not the initial
    // connect (rows were just fetched). In-place merge, no full-list redraw.
    const unsubscribeOpen = subscribeRealtimeOpen(reason => {
      if (reason !== 'reconnect') return;
      patchRows(collectionRef.current.map(rowId));
    });

    return () => {
      unsubscribe();
      unsubscribeOpen();
      if (debounceId !== undefined) clearTimeout(debounceId);
    };
  }, [enableRealtime, resource]);

  return {
    state: {
      loading: state.loading,
      resourceCount: state.count,
      resourceCollection: state.collection,
      bulkSelectEnabled: state.bulkSelectEnabled,
      lastFetched: state.lastFetched,
    },
    setResourceCollection: (update: D[]) =>
      updateState({
        collection: update,
      }),
    hasPerm,
    fetchData,
    toggleBulkSelect,
    refreshData,
  };
}

// In the same vein as above, a hook for viewing a single instance of a resource (given id)
interface SingleViewResourceState<D extends object = any> {
  loading: boolean;
  resource: D | null;
  error: any | null;
}

export function useSingleViewResource<
  D extends object = any,
  P extends object = D,
>(
  resourceName: string,
  resourceLabel: string, // resourceLabel for translations
  handleErrorMsg: (errorMsg: string) => void,
  pathSuffix = '',
) {
  const [state, setState] = useState<SingleViewResourceState<D>>({
    loading: false,
    resource: null,
    error: null,
  });

  const updateState = useCallback(
    (update: Partial<SingleViewResourceState<D>>) => {
      setState(currentState => ({ ...currentState, ...update }));
    },
    [],
  );

  const fetchResource = useCallback(
    (resourceID: number, shouldApplyResponse: () => boolean = () => true) => {
      // Set loading state
      updateState({
        loading: true,
      });

      const baseEndpoint = `/api/v1/${resourceName}/${resourceID}`;
      const endpoint =
        pathSuffix !== '' ? `${baseEndpoint}/${pathSuffix}` : baseEndpoint;
      return SupersetClient.get({
        endpoint,
      })
        .then(
          ({ json = {} }) => {
            if (shouldApplyResponse()) {
              updateState({
                resource: json.result,
                error: null,
              });
            }
            return json.result;
          },
          createErrorHandler((errMsg: Record<string, string[] | string>) => {
            if (!shouldApplyResponse()) return;
            handleErrorMsg(
              t(
                'An error occurred while fetching %ss: %s',
                resourceLabel,
                parsedErrorMessage(errMsg),
              ),
            );

            updateState({
              error: errMsg,
            });
          }),
        )
        .finally(() => {
          updateState({ loading: false });
        });
    },
    [handleErrorMsg, pathSuffix, resourceName, resourceLabel, updateState],
  );

  const createResource = useCallback(
    (
      resource: P,
      hideToast = false,
      shouldApplyResponse: () => boolean = () => true,
    ) => {
      // Set loading state
      updateState({
        loading: true,
      });

      return SupersetClient.post({
        endpoint: `/api/v1/${resourceName}/`,
        body: JSON.stringify(resource),
        headers: { 'Content-Type': 'application/json' },
      })
        .then(
          ({ json = {} }) => {
            if (shouldApplyResponse()) {
              updateState({
                resource: { id: json.id, ...json.result },
                error: null,
              });
            }
            return json.id;
          },
          createErrorHandler((errMsg: Record<string, string[] | string>) => {
            if (!shouldApplyResponse()) return;
            // we did not want toasts for db-connection-ui but did not want to disable it everywhere
            if (!hideToast) {
              handleErrorMsg(
                t(
                  'An error occurred while creating %ss: %s',
                  resourceLabel,
                  parsedErrorMessage(errMsg),
                ),
              );
            }

            updateState({
              error: errMsg,
            });
          }),
        )
        .finally(() => {
          updateState({ loading: false });
        });
    },
    [handleErrorMsg, resourceName, resourceLabel, updateState],
  );

  const updateResource = useCallback(
    (
      resourceID: number,
      resource: P,
      hideToast = false,
      setLoading = true,
      shouldApplyResponse: () => boolean = () => true,
      rejectOnError = false,
    ) => {
      // Set loading state
      if (setLoading) {
        updateState({
          loading: true,
        });
      }

      return SupersetClient.put({
        endpoint: `/api/v1/${resourceName}/${resourceID}`,
        body: JSON.stringify(resource),
        headers: { 'Content-Type': 'application/json' },
      })
        .then(
          ({ json = {} }) => {
            if (shouldApplyResponse()) {
              updateState({
                resource: { ...json.result, id: json.id },
                error: null,
              });
            }
            return json.result;
          },
          createErrorHandler(errMsg => {
            if (!shouldApplyResponse()) return errMsg;
            if (!hideToast) {
              handleErrorMsg(
                t(
                  'An error occurred while fetching %ss: %s',
                  resourceLabel,
                  JSON.stringify(errMsg),
                ),
              );
            }

            updateState({
              error: errMsg,
            });

            if (rejectOnError) throw errMsg;
            return errMsg;
          }),
        )
        .finally(() => {
          if (setLoading) {
            updateState({ loading: false });
          }
        });
    },
    [handleErrorMsg, resourceName, resourceLabel, updateState],
  );

  const clearError = () =>
    updateState({
      error: null,
    });

  return {
    state,
    setResource: (update: D) =>
      updateState({
        resource: update,
      }),
    fetchResource,
    createResource,
    updateResource,
    clearError,
  };
}

interface ImportResourceState {
  loading: boolean;
  passwordsNeeded: string[];
  alreadyExists: string[];
  sshPasswordNeeded: string[];
  sshPrivateKeyNeeded: string[];
  sshPrivateKeyPasswordNeeded: string[];
  encryptedExtraFieldsNeeded: FileEncryptedExtraFields[];
  timeRangeAdjustments: TimeRangeAdjustment[];
  timeRangeAdjustmentsFingerprint?: string;
  timeRangeAdjustmentsChanged?: boolean;
  /** Fields the server does not recognise, as `<file>: <field path>`. */
  unknownFields: string[];
  /** Fields skipped by the last successful import, as `<file>: <field path>`. */
  importWarnings: string[];
  failed: boolean;
}

interface ImportResponseJson {
  message?: string;
  warnings?: string[];
}

// Resources whose import errors already end with a recovery step and a
// log reference from the server, so the generic recovery text is left off.
const SERVER_RECOVERY_RESOURCES = new Set<ImportResourceName>([
  'chart',
  'dashboard',
  'database',
  'dataset',
  'saved_query',
]);

export function useImportResource(
  resourceName: ImportResourceName,
  resourceLabel: string, // resourceLabel for translations
  handleErrorMsg: (errorMsg: string) => void,
) {
  const [state, setState] = useState<ImportResourceState>({
    loading: false,
    passwordsNeeded: [],
    alreadyExists: [],
    sshPasswordNeeded: [],
    sshPrivateKeyNeeded: [],
    sshPrivateKeyPasswordNeeded: [],
    encryptedExtraFieldsNeeded: [],
    timeRangeAdjustments: [],
    unknownFields: [],
    importWarnings: [],
    failed: false,
  });

  const updateState = useCallback((update: Partial<ImportResourceState>) => {
    setState(currentState => ({ ...currentState, ...update }));
  }, []);

  const importResource = useCallback(
    async (
      bundle: File,
      databasePasswords: Record<string, string> = {},
      sshTunnelPasswords: Record<string, string> = {},
      sshTunnelPrivateKey: Record<string, string> = {},
      sshTunnelPrivateKeyPasswords: Record<string, string> = {},
      encryptedExtraSecrets: Record<string, Record<string, string>> = {},
      overwrite = false,
      overwriteAll = false,
      ignoreUnknownFields = false,
      timeRangeAdjustmentsFingerprint?: string,
    ) => {
      // Set loading state
      updateState({
        loading: true,
        failed: false,
        importWarnings: [],
      });

      const RECOVERY_TEXT = t(
        'Check the import file and destination connection settings. If the problem continues, contact an administrator with the error and time of the import.',
      );

      const formData = new FormData();
      formData.append('formData', bundle);

      /* The import bundle never contains database passwords; if required
       * they should be provided by the user during import.
       */
      if (databasePasswords) {
        formData.append('passwords', JSON.stringify(databasePasswords));
      }
      /* If the imported model already exists the user needs to confirm
       * that they want to overwrite it.
       */
      if (overwrite) {
        formData.append('overwrite', 'true');
        // this will be rechecked in the backend
        // but no harm to only send it if overwrite is true
        formData.append('overwrite_all', overwriteAll ? 'true' : 'false');
      }
      if (timeRangeAdjustmentsFingerprint) {
        formData.append('adjust_time_ranges', 'true');
        formData.append(
          'time_range_adjustments_fingerprint',
          timeRangeAdjustmentsFingerprint,
        );
      }
      /* The import bundle may contain ssh tunnel passwords; if required
       * they should be provided by the user during import.
       */
      if (sshTunnelPasswords) {
        formData.append(
          'ssh_tunnel_passwords',
          JSON.stringify(sshTunnelPasswords),
        );
      }
      /* The import bundle may contain ssh tunnel private_key; if required
       * they should be provided by the user during import.
       */
      if (sshTunnelPrivateKey) {
        formData.append(
          'ssh_tunnel_private_keys',
          JSON.stringify(sshTunnelPrivateKey),
        );
      }
      /* The import bundle may contain ssh tunnel private_key_password; if required
       * they should be provided by the user during import.
       */
      if (sshTunnelPrivateKeyPasswords) {
        formData.append(
          'ssh_tunnel_private_key_passwords',
          JSON.stringify(sshTunnelPrivateKeyPasswords),
        );
      }
      /* The import bundle may contain masked_encrypted_extra; if required
       * the secrets should be provided by the user during import.
       */
      if (
        encryptedExtraSecrets &&
        Object.keys(encryptedExtraSecrets).length > 0
      ) {
        formData.append(
          'encrypted_extra_secrets',
          JSON.stringify(encryptedExtraSecrets),
        );
      }
      /* The import bundle may contain fields this Superset version does not
       * recognise; the user can choose to skip them.
       */
      if (ignoreUnknownFields) {
        formData.append('ignore_unknown_fields', 'true');
      }

      return SupersetClient.post({
        endpoint: `/api/v1/${resourceName}/import/`,
        body: formData,
        headers: { Accept: 'application/json' },
      })
        .then(({ json }) => {
          const { warnings = [] } = json as ImportResponseJson;
          updateState({
            passwordsNeeded: [],
            alreadyExists: [],
            sshPasswordNeeded: [],
            sshPrivateKeyNeeded: [],
            sshPrivateKeyPasswordNeeded: [],
            encryptedExtraFieldsNeeded: [],
            timeRangeAdjustments: [],
            timeRangeAdjustmentsFingerprint: undefined,
            timeRangeAdjustmentsChanged: false,
            unknownFields: [],
            importWarnings: warnings,
            failed: false,
          });
          return true;
        })
        .catch(response =>
          getClientErrorObject(response).then(error => {
            updateState({
              failed: true,
            });
            if (!error.errors) {
              handleErrorMsg(
                t(
                  'An error occurred while importing %s: %s',
                  resourceLabel,
                  [error.message || error.error, RECOVERY_TEXT].join('\n'),
                ),
              );
              return false;
            }
            if (hasTerminalValidation(error.errors)) {
              handleErrorMsg(
                t(
                  'An error occurred while importing %s: %s',
                  resourceLabel,
                  [
                    ...error.errors.map(payload => payload.message),
                    ...(SERVER_RECOVERY_RESOURCES.has(resourceName)
                      ? []
                      : [RECOVERY_TEXT]),
                  ].join('\n'),
                ),
              );
            } else {
              updateState({
                passwordsNeeded: getPasswordsNeeded(error.errors),
                sshPasswordNeeded: getSSHPasswordsNeeded(error.errors),
                sshPrivateKeyNeeded: getSSHPrivateKeysNeeded(error.errors),
                sshPrivateKeyPasswordNeeded: getSSHPrivateKeyPasswordsNeeded(
                  error.errors,
                ),
                encryptedExtraFieldsNeeded: getEncryptedExtraFieldsNeeded(
                  error.errors,
                ),
                alreadyExists: getAlreadyExists(error.errors),
                timeRangeAdjustments: getTimeRangeAdjustments(error.errors),
                timeRangeAdjustmentsFingerprint:
                  getTimeRangeAdjustmentsFingerprint(error.errors),
                timeRangeAdjustmentsChanged: Boolean(
                  timeRangeAdjustmentsFingerprint,
                ),
                unknownFields: getUnknownFields(error.errors),
              });
            }
            return false;
          }),
        )
        .finally(() => {
          updateState({ loading: false });
        });
    },
    [handleErrorMsg, resourceLabel, resourceName, updateState],
  );

  const resetImportState = useCallback(() => {
    updateState({
      loading: false,
      failed: false,
      passwordsNeeded: [],
      alreadyExists: [],
      sshPasswordNeeded: [],
      sshPrivateKeyNeeded: [],
      sshPrivateKeyPasswordNeeded: [],
      encryptedExtraFieldsNeeded: [],
      timeRangeAdjustments: [],
      timeRangeAdjustmentsFingerprint: undefined,
      timeRangeAdjustmentsChanged: false,
      unknownFields: [],
      importWarnings: [],
    });
  }, [updateState]);

  return { state, importResource, resetImportState };
}

type FavoriteStatusResponse = {
  result: Array<{
    id: string;
    value: boolean;
  }>;
};

const favoriteApis = {
  chart: makeApi<Array<string | number>, FavoriteStatusResponse>({
    requestType: 'rison',
    method: 'GET',
    endpoint: '/api/v1/chart/favorite_status/',
  }),
  dashboard: makeApi<Array<string | number>, FavoriteStatusResponse>({
    requestType: 'rison',
    method: 'GET',
    endpoint: '/api/v1/dashboard/favorite_status/',
  }),
  tag: makeApi<Array<string | number>, FavoriteStatusResponse>({
    requestType: 'rison',
    method: 'GET',
    endpoint: '/api/v1/tag/favorite_status/',
  }),
};

export function useFavoriteStatus(
  type: 'chart' | 'dashboard' | 'tag',
  ids: Array<string | number>,
  handleErrorMsg: (message: string) => void,
) {
  const [favoriteStatus, setFavoriteStatus] = useState<FavoriteStatus>({});

  const updateFavoriteStatus = useCallback(
    (update: FavoriteStatus) =>
      setFavoriteStatus(currentState => ({ ...currentState, ...update })),
    [],
  );

  useEffect(() => {
    if (!ids.length) {
      return;
    }
    favoriteApis[type](ids).then(
      ({ result }) => {
        const update = result.reduce<Record<string, boolean>>(
          (acc, element) => {
            acc[element.id] = element.value;
            return acc;
          },
          {},
        );
        updateFavoriteStatus(update);
      },
      createErrorHandler(errMsg =>
        handleErrorMsg(
          t('There was an error fetching the favorite status: %s', errMsg),
        ),
      ),
    );
  }, [ids, type, handleErrorMsg, updateFavoriteStatus]);

  const saveFaveStar = useCallback(
    (id: number, isStarred: boolean) => {
      const endpoint = `/api/v1/${type}/${id}/favorites/`;
      const apiCall = isStarred
        ? SupersetClient.delete({
            endpoint,
          })
        : SupersetClient.post({ endpoint });

      apiCall.then(
        () => {
          updateFavoriteStatus({
            [id]: !isStarred,
          });
        },
        createErrorHandler(errMsg =>
          handleErrorMsg(
            t('There was an error saving the favorite status: %s', errMsg),
          ),
        ),
      );
    },
    [handleErrorMsg, type, updateFavoriteStatus],
  );

  return [saveFaveStar, favoriteStatus] as const;
}

export const useChartEditModal = (
  setCharts: (charts: Array<Chart>) => void,
  charts: Array<Chart>,
) => {
  const [sliceCurrentlyEditing, setSliceCurrentlyEditing] =
    useState<Slice | null>(null);

  const openChartEditModal = useCallback((chart: Chart) => {
    setSliceCurrentlyEditing({
      slice_id: chart.id,
      slice_name: chart.slice_name,
      description: chart.description,
      cache_timeout: chart.cache_timeout,
      certified_by: chart.certified_by,
      certification_details: chart.certification_details,
      is_managed_externally: chart.is_managed_externally,
    });
  }, []);

  const closeChartEditModal = useCallback(() => {
    setSliceCurrentlyEditing(null);
  }, []);

  function handleChartUpdated(edits: Chart) {
    // update the chart in our state with the edited info
    // ``edits`` is the chart re-fetched after the save, so it already carries
    // localized_name resolved for the new canonical name; the spread keeps it.
    const newCharts = charts.map((chart: Chart) =>
      chart.id === edits.id ? { ...chart, ...edits } : chart,
    );
    setCharts(newCharts);
  }

  return {
    sliceCurrentlyEditing,
    handleChartUpdated,
    openChartEditModal,
    closeChartEditModal,
  };
};

export const copyQueryLink = (
  id: number,
  addDangerToast: (arg0: string) => void,
  addSuccessToast: (arg0: string) => void,
) => {
  copyTextToClipboard(() =>
    Promise.resolve(getShareableUrl(`/sqllab?savedQueryId=${id}`)),
  )
    .then(() => {
      addSuccessToast(t('Link Copied!'));
    })
    .catch(() => {
      addDangerToast(t('Sorry, your browser does not support copying.'));
    });
};

export const getDatabaseImages = () => SupersetText?.DB_IMAGES;

export const getConnectionAlert = () => SupersetText?.DB_CONNECTION_ALERTS;
export const getDatabaseDocumentationLinks = () =>
  SupersetText.DB_CONNECTION_DOC_LINKS;

export const testDatabaseConnection = (
  connection: Partial<DatabaseObject>,
  handleErrorMsg: (errorMsg: string) => void,
  addSuccessToast: (arg0: string) => void,
) => {
  SupersetClient.post({
    endpoint: 'api/v1/database/test_connection/',
    body: JSON.stringify(connection),
    headers: { 'Content-Type': 'application/json' },
  }).then(
    () => {
      addSuccessToast(t('Connection looks good!'));
    },
    createErrorHandler((errMsg: Record<string, string[] | string> | string) => {
      handleErrorMsg(parsedErrorMessage(errMsg));
    }),
  );
};

export function useAvailableDatabases() {
  const [availableDbs, setAvailableDbs] = useState<JsonObject | null>(null);
  const [failed, setFailed] = useState(false);
  // Only the latest request may update the list.
  const latestRequest = useRef(0);

  const getAvailable = useCallback(() => {
    latestRequest.current += 1;
    const request = latestRequest.current;
    setFailed(false);
    SupersetClient.get({
      endpoint: `/api/v1/database/available/`,
    })
      .then(({ json }) => {
        if (request === latestRequest.current) setAvailableDbs(json);
      })
      .catch(() => {
        if (request !== latestRequest.current) return;
        // An empty list ends the loading state; the flag says why it's empty.
        setFailed(true);
        setAvailableDbs({ databases: [] });
      });
  }, []);

  return [availableDbs, getAvailable, failed] as const;
}

const transformDB = (db: Partial<DatabaseObject> | null) => {
  if (db && Array.isArray(db?.catalog)) {
    return {
      ...db,
      catalog: Object.assign(
        {},
        ...db.catalog.map((x: { name: string; value: string }) => ({
          [x.name]: x.value,
        })),
      ),
    };
  }
  return db;
};

// Types that say the connection doesn't work (rejected credentials, an
// unreachable host or port), whether a connection was tried or an engine
// spec's pre-check found it; as opposed to missing or malformed values.
const CONNECTION_FAILURE_TYPES = new Set<string>([
  ErrorTypeEnum.CONNECTION_INVALID_USERNAME_ERROR,
  ErrorTypeEnum.CONNECTION_INVALID_PASSWORD_ERROR,
  ErrorTypeEnum.CONNECTION_INVALID_HOSTNAME_ERROR,
  ErrorTypeEnum.CONNECTION_PORT_CLOSED_ERROR,
  ErrorTypeEnum.CONNECTION_HOST_DOWN_ERROR,
  ErrorTypeEnum.CONNECTION_ACCESS_DENIED_ERROR,
  ErrorTypeEnum.CONNECTION_UNKNOWN_DATABASE_ERROR,
  ErrorTypeEnum.CONNECTION_DATABASE_PERMISSIONS_ERROR,
  ErrorTypeEnum.CONNECTION_DATABASE_TIMEOUT,
]);

/** The connection doesn't work, as opposed to a value that must change. */
const isAttemptFailure = (err: JsonObject) =>
  !err.extra?.missing &&
  !err.extra?.ssh_tunnel &&
  !err.extra?.catalog &&
  !err.extra?.credential_required &&
  (CONNECTION_FAILURE_TYPES.has(err.error_type) || !err.extra?.invalid);

export function useDatabaseValidation() {
  const [validationErrors, setValidationErrors] = useState<JsonObject | null>(
    null,
  );
  const [isValidating, setIsValidating] = useState(false);
  const [hasValidated, setHasValidated] = useState(false);
  const latestRequestIdRef = useRef(0);

  const getValidation = useCallback(
    async (database: Partial<DatabaseObject> | null, onCreate = false) => {
      const requestId = latestRequestIdRef.current + 1;
      latestRequestIdRef.current = requestId;
      const isLatest = () => latestRequestIdRef.current === requestId;
      setIsValidating(true);

      try {
        await SupersetClient.post({
          endpoint: '/api/v1/database/validate_parameters/',
          body: JSON.stringify(transformDB(database)),
          headers: { 'Content-Type': 'application/json' },
        });
        // Stale responses return ``null`` so callers can tell the result
        // apart from a real, current outcome and skip caching it.
        if (!isLatest()) return null;
        setValidationErrors(null);
        setIsValidating(false);
        setHasValidated(true);
        return [];
      } catch (error) {
        if (typeof error.json === 'function') {
          return error.json().then(({ errors = [] }) => {
            const shownErrors = errors.filter(
              (err: { error_type: string; extra?: JsonObject }) => {
                const allowed = [
                  'CONNECTION_MISSING_PARAMETERS_ERROR',
                  'CONNECTION_ACCESS_DENIED_ERROR',
                  'INVALID_PAYLOAD_SCHEMA_ERROR',
                ];
                // SSH-tunnel section errors carry their own ``ssh_tunnel``
                // marker and need to surface during blur validation too,
                // otherwise feature-gate failures become invisible
                // blockers (the save guard would still trip but with no
                // hint about why).
                if (err.extra?.ssh_tunnel) return true;
                return allowed.includes(err.error_type) || onCreate;
              },
            );
            // When nothing else is wrong (no missing or malformed values),
            // the fields a connection failure blames are hints, not blockers:
            // the user may retry as is, e.g. after a server-side fix.
            const attemptFailed =
              shownErrors.length > 0 && shownErrors.every(isAttemptFailure);
            const parsedErrors = shownErrors.reduce(
              (acc: JsonObject, err2: any) => {
                const { message, extra } = err2;

                if (extra?.catalog) {
                  const { idx } = extra.catalog;
                  acc[idx] = {
                    ...acc[idx],
                    ...(extra.catalog.name ? { name: message } : {}),
                    ...(extra.catalog.url ? { url: message } : {}),
                  };
                  return acc;
                }

                if (extra?.ssh_tunnel) {
                  // Field-level errors come in via ``extra.missing``;
                  // section-level errors (e.g. feature flag disabled) do
                  // not name a specific field, so preserve the server
                  // message under a reserved ``_error`` key so the SSH
                  // form can render it instead of silently dropping it.
                  const missingFields = extra.missing ?? [];
                  acc.ssh_tunnel = {
                    ...acc.ssh_tunnel,
                    ...Object.fromEntries(
                      missingFields.map((field: string) => [
                        field,
                        'This is a required field',
                      ]),
                    ),
                    ...(missingFields.length === 0 && message
                      ? { _error: message }
                      : {}),
                  };
                  return acc;
                }

                if (extra?.invalid) {
                  extra.invalid.forEach((field: string) => {
                    acc[field] = message;
                  });
                }

                if (extra?.missing) {
                  extra.missing.forEach((field1: string) => {
                    acc[field1] = 'This is a required field';
                  });
                }

                // A connection-wide reason, once found, is what the alert shows.
                if (extra?.issue_codes?.length && !acc.error_type) {
                  acc.description = message || extra.issue_codes[0]?.message;
                }

                // An error that names no field (e.g. a driver's
                // ``GENERIC_DB_ENGINE_ERROR``) is about the connection as a
                // whole, and so is a failed attempt that blames some fields
                // (e.g. a wrong password) or a refusal to reuse a stored
                // credential. Keep its type and reason so the modal can
                // show them.
                if (
                  (attemptFailed ||
                    extra?.credential_required ||
                    (!extra?.invalid && !extra?.missing)) &&
                  !acc.error_type
                ) {
                  acc.error_type = err2.error_type;
                  acc.description = message || extra?.issue_codes?.[0]?.message;
                  // Nothing was tried: the stored credential can't be reused
                  // for a changed destination.
                  if (extra?.credential_required) {
                    acc.credential_required = extra.credential_required;
                  }
                }

                return acc;
              },
              {},
            );
            if (attemptFailed && parsedErrors.error_type) {
              parsedErrors.connection_failed = true;
            }

            if (!isLatest()) return null;
            setValidationErrors(parsedErrors);
            setIsValidating(false);
            setHasValidated(true);
            return parsedErrors;
          });
        }

        console.error('Unexpected error during validation:', error);
        // A request that produced no usable response (network drop, no JSON
        // body) is not a completed validation cycle, so ``hasValidated``
        // must stay false: otherwise the Connect button would enable
        // without any real result. The blur snapshot is not cached for
        // ``null`` results, so the next blur retries.
        if (isLatest()) {
          setIsValidating(false);
          setHasValidated(false);
        }
        return null;
      }
    },
    [setValidationErrors],
  );

  return [
    validationErrors,
    getValidation,
    setValidationErrors,
    isValidating,
    hasValidated,
    setHasValidated,
  ] as const;
}

export const reportSelector = (
  state: Record<string, any>,
  resourceType: string,
  resourceId?: number,
) => {
  if (resourceId) {
    return state.reports[resourceType]?.[resourceId];
  }
  return null;
};
