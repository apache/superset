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
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { isEqual, omit } from 'lodash-es';
import {
  parseDashboardMetadata,
  stringifyDashboardMetadata as jsonStringify,
} from 'src/dashboard/util/dashboardMetadata';
import {
  Form,
  Collapse,
  CollapseLabelInModal,
  Icons,
} from '@superset-ui/core/components';
import { useTheme } from '@apache-superset/core/theme';
import { useJsonValidation } from '@superset-ui/core/components/AsyncAceEditor';
import { type TagType } from 'src/components';
import rison from 'rison';
import { t } from '@apache-superset/core/translation';
import {
  ensureIsArray,
  isFeatureEnabled,
  FeatureFlag,
  getCategoricalSchemeRegistry,
  SupersetClient,
  getClientErrorObject,
  type Policy,
} from '@superset-ui/core';

import withToasts from 'src/components/MessageToasts/withToasts';
import {
  mapPickerValuesToSubjects,
  mapSubjectValuesToIds,
  type SubjectPickerValue,
} from 'src/features/subjects/SubjectPicker';
import Subject from 'src/types/Subject';
import { fetchTags, OBJECT_TYPES } from 'src/features/tags/tags';
import {
  applyColors,
  getColorNamespace,
  getFreshLabelsColorMapEntries,
} from 'src/utils/colorScheme';
import { useDispatch, useSelector } from 'react-redux';
import type { AppDispatch } from 'src/views/store';
import {
  setColorScheme,
  setDashboardMetadata,
} from 'src/dashboard/actions/dashboardState';
import {
  dashboardInfoChanged,
  dashboardSaveSucceeded,
} from 'src/dashboard/actions/dashboardInfo';
import { refetchTimeRangeLimitsAfterSave } from 'src/dashboard/actions/timeRangeLimits';
import { areObjectsEqual } from 'src/reduxUtils';
import { AsyncModeOverride } from 'src/utils/asyncMode';
import { StandardModal, useModalValidation } from 'src/components/Modal';
import { announceIfDeferred } from 'src/core/deferredWrites';
import {
  validateRefreshFrequency,
  isMalformedRefreshPolicy,
  POLICY_KEY,
  RefreshBoundKey,
  isPlainObject,
  isStaleLooserRefreshPolicy,
  getStaleRefreshPolicyMessage,
  getRefreshSettingsBaseline,
  omitUnchangedRefreshSettings,
} from '../RefreshFrequency';
import {
  getRefreshSectionFields,
  isPolicyOn,
  parseJsonObject,
  RefreshPolicyValues,
  selectAdminRefreshIntervals,
  selectAdminRefreshLimit,
  useRefreshPolicy,
} from './hooks/useRefreshPolicy';
import {
  BasicInfoSection,
  AccessSection,
  StylingSection,
  RefreshSection,
  AsyncModeSection,
  CertificationSection,
  AdvancedSection,
} from './sections';
import TimeRangeLimitsSection from 'src/components/TimeRangeLimits/TimeRangeLimitsSection';
import useTimeRangeLimits from 'src/components/TimeRangeLimits/useTimeRangeLimits';
import {
  fieldErrorsOf,
  typedKeyText,
} from 'src/components/TimeRangeLimits/policyDraft';
import { saveCheckWarns } from 'src/components/TimeRangeLimits/useSaveCheck';
import { DashboardPageIdContext } from 'src/dashboard/containers/DashboardPage';

const LIMITS_KEY = 'time_range_limits';

// Must match Length(max=50) on custom_time_presets in
// superset/dashboards/schemas.py.
const MAX_CUSTOM_TIME_PRESETS = 50;

type PropertiesModalProps = {
  dashboardId: number;
  dashboardTitle?: string;
  dashboardInfo?: Record<string, any>;
  show?: boolean;
  onHide?: () => void;
  colorScheme?: string;
  onSubmit?: (params: Record<string, any>) => void;
  addSuccessToast: (message: string) => void;
  addDangerToast: (message: string) => void;
  addWarningToast: (message: string) => void;
  onlyApply?: boolean;
  initialSection?: string;
  renderExtraFields?: (context: {
    assetId: number;
    assetType: 'dashboard';
    accessorCount: number;
  }) => {
    content: React.ReactNode;
    saveDisabled?: boolean;
    saveTooltip?: string;
  };
};

type DashboardInfo = {
  id: number;
  title: string;
  slug: string;
  certifiedBy: string;
  certificationDetails: string;
  isManagedExternally: boolean;
  common?: {
    conf?: {
      SUPERSET_DASHBOARD_PERIODICAL_REFRESH_LIMIT?: number;
    };
  };
};

const PropertiesModal = ({
  addSuccessToast,
  addDangerToast,
  addWarningToast,
  colorScheme: currentColorScheme,
  dashboardId,
  dashboardInfo: currentDashboardInfo,
  dashboardTitle,
  onHide = () => {},
  onlyApply = false,
  initialSection = 'basic',
  onSubmit = () => {},
  show = false,
  renderExtraFields,
}: PropertiesModalProps) => {
  const dispatch = useDispatch<AppDispatch>();
  const theme = useTheme();
  const [form] = Form.useForm();
  const adminRefreshIntervals = useSelector(selectAdminRefreshIntervals);
  const adminRefreshLimit = useSelector(selectAdminRefreshLimit);
  const openedPolicy = useRef<unknown>(undefined);

  const [isLoading, setIsLoading] = useState(true);
  const [isApplying, setIsApplying] = useState(false);
  const [colorScheme, setCurrentColorScheme] = useState(currentColorScheme);
  const [jsonMetadata, setJsonMetadata] = useState('');
  const [dashboardInfo, setDashboardInfo] = useState<DashboardInfo>();
  const [customTimePresets, setCustomTimePresets] = useState<string[]>([]);

  // JSON validation for metadata
  const jsonAnnotations = useJsonValidation(jsonMetadata, {
    errorPrefix: 'Invalid JSON metadata',
  });
  const [editors, setEditors] = useState<Subject[]>([]);
  const [viewers, setViewers] = useState<Subject[]>([]);

  const extraFields = useMemo(
    () =>
      renderExtraFields?.({
        assetId: dashboardId,
        assetType: 'dashboard',
        accessorCount: editors.length + viewers.length,
      }),
    [renderExtraFields, dashboardId, editors.length, viewers.length],
  );

  const saveLabel = onlyApply ? t('Apply') : t('Save');
  const [tags, setTags] = useState<TagType[]>([]);
  const [customCss, setCustomCss] = useState('');
  const [refreshFrequency, setRefreshFrequency] = useState<number | null>(0);
  const [asyncMode, setAsyncMode] = useState<AsyncModeOverride>('default');
  const [selectedThemeId, setSelectedThemeId] = useState<number | null>(null);
  const [showChartTimestamps, setShowChartTimestamps] = useState(false);
  const [themes, setThemes] = useState<
    Array<{
      id: number;
      theme_name: string;
      json_data?: string;
    }>
  >([]);
  const categoricalSchemeRegistry = getCategoricalSchemeRegistry();
  const originalDashboardMetadata = useRef<Record<string, any>>({});
  const originalCss = useRef<string | null>(null);
  const cssDebounceTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const refreshPolicyEnabled = isFeatureEnabled(FeatureFlag.AutoRefreshPolicy);
  const refreshPolicy = useRefreshPolicy({
    enabled: refreshPolicyEnabled,
    refreshFrequency,
    setRefreshFrequency,
  });
  const {
    load: loadRefreshPolicy,
    focusField: focusRefreshField,
    sectionErrors: refreshSectionErrors,
    advancedErrors: refreshAdvancedErrors,
  } = refreshPolicy;
  const [activeKey, setActiveKey] = useState<string | string[]>(initialSection);
  const [pendingFocus, setPendingFocus] = useState<{
    field: string | null;
    tries: number;
  } | null>(null);
  const putChangeCount = useRef<number | null>(null);

  const focusFirstRefreshError = (serverErrors: Record<string, string>) => {
    const field =
      getRefreshSectionFields(refreshPolicy.policy).find(
        sectionField => serverErrors[sectionField],
      ) ?? null;
    setActiveKey(field ? 'refresh' : 'advanced');
    setPendingFocus({ field, tries: 0 });
  };
  const savingLimits = useRef(false);

  const isDataReady = !isLoading && dashboardInfo;
  const dashboardPageId = useContext(DashboardPageIdContext);
  const timeRangeLimits = useTimeRangeLimits({
    level: 'dashboard',
    id: dashboardId,
    show,
    keyAsRead: isDataReady
      ? (originalDashboardMetadata.current?.[LIMITS_KEY] ?? null)
      : undefined,
  });
  const limitsEnabled = timeRangeLimits.enabled;

  const handleErrorResponse = async (
    response: Response,
    limitsProposed = false,
  ) => {
    const sentAt = putChangeCount.current;
    putChangeCount.current = null;
    const { error, errors, statusText, message } =
      await getClientErrorObject(response);
    if (
      limitsProposed &&
      response.status === 503 &&
      errors?.some(item => item.extra?.reason_code === 'POLICY_UNAVAILABLE')
    ) {
      timeRangeLimits.setSaveFailed(true);
      return;
    }
    if (limitsEnabled) {
      const fields = fieldErrorsOf(message, `json_metadata.${LIMITS_KEY}.`);
      if (Object.keys(fields).length) {
        timeRangeLimits.setServerErrors(fields);
        if (
          limitsProposed &&
          Object.keys(fields).length === Object.keys(message ?? {}).length
        ) {
          return;
        }
      } else if (
        limitsProposed &&
        (response.status >= 500 || statusText === 'timeout')
      ) {
        timeRangeLimits.setSaveFailed(true);
      }
    }
    let errorText = error || statusText || t('An error has occurred');
    if (
      typeof message === 'object' &&
      'json_metadata' in message &&
      typeof (message as { json_metadata: unknown }).json_metadata === 'string'
    ) {
      errorText = (message as { json_metadata: string }).json_metadata;
    } else if (typeof message === 'string') {
      errorText = message;

      if (message === 'Forbidden') {
        errorText = t('You do not have permission to edit this dashboard');
      }
    }
    if (
      refreshPolicyEnabled &&
      sentAt !== null &&
      sentAt === refreshPolicy.changeCount.current &&
      isPlainObject(message)
    ) {
      const serverErrors = Object.fromEntries(
        Object.entries(message)
          .filter(
            ([field]) =>
              field === 'json_metadata.refresh_frequency' ||
              field === `json_metadata.${POLICY_KEY}` ||
              field.startsWith(`json_metadata.${POLICY_KEY}.`),
          )
          .map(([field, messages]) => [
            field.slice('json_metadata.'.length),
            String(ensureIsArray(messages)[0]),
          ]),
      );
      if (Object.keys(serverErrors).length > 0) {
        refreshPolicy.setServerErrors(serverErrors);
        focusFirstRefreshError(serverErrors);
      }
    }

    addDangerToast(String(errorText));
  };

  const normalizeCustomPresets = (cur: unknown): string[] =>
    Array.isArray(cur)
      ? Array.from(
          new Set(
            cur
              .filter((p): p is string => typeof p === 'string')
              .map(p => p.trim())
              .filter(Boolean),
          ),
        )
      : [];

  const handleDashboardData = useCallback(
    (dashboardData: Record<string, any>) => {
      const {
        id,
        dashboard_title,
        slug,
        certified_by,
        certification_details,
        editors,
        viewers,
        metadata,
        is_managed_externally,
        theme,
        css,
        description,
      } = dashboardData;
      const dashboardInfo = {
        id,
        title: dashboard_title,
        description: description || '',
        slug: slug || '',
        certifiedBy: certified_by || '',
        certificationDetails: certification_details || '',
        isManagedExternally: is_managed_externally || false,
        css: css || '',
        // `metadata` is deliberately left out: this object feeds the form
        // store, which deep-merges every value it is given, and no form field
        // reads metadata. On dashboards with many charts it holds a
        // chart_configuration whose chartsInScope lists grow with the square
        // of the chart count, which made the merge block the main thread.
        // The raw metadata is kept in `jsonMetadata` and
        // `originalDashboardMetadata` instead.
      };

      form.setFieldsValue(dashboardInfo);
      setDashboardInfo(dashboardInfo);
      setEditors(editors || []);
      setViewers(viewers || []);
      setCustomCss(css || '');
      if (originalCss.current === null) {
        originalCss.current = css || '';
      }
      setCurrentColorScheme(metadata?.color_scheme);
      setSelectedThemeId(theme?.id || null);

      const metaDataCopy = omit(metadata, [
        'positions',
        'shared_label_colors',
        'map_label_colors',
        'color_scheme_domain',
        'show_chart_timestamps',
        // Edited via the async-mode dropdown, not the raw JSON editor, so the
        // dropdown is the single source of truth (mirrors show_chart_timestamps).
        'async_mode',
        ...(limitsEnabled ? [LIMITS_KEY] : []),
      ]);

      const rendered = jsonStringify(metaDataCopy);
      setJsonMetadata(rendered);
      // A caller may only have a parsed legacy value (including Infinity).
      // Compare disabled edits with the actual draft presented to the editor.
      openedPolicy.current =
        !refreshPolicyEnabled && metadata?.[POLICY_KEY] !== undefined
          ? parseDashboardMetadata(rendered)[POLICY_KEY]
          : metadata?.[POLICY_KEY];
      setRefreshFrequency(
        metadata?.refresh_frequency === undefined
          ? 0
          : metadata.refresh_frequency,
      );
      setAsyncMode(
        (metadata?.async_mode as AsyncModeOverride | undefined) || 'default',
      );
      loadRefreshPolicy(metadata);
      setShowChartTimestamps(metadata?.show_chart_timestamps ?? false);
      originalDashboardMetadata.current = metadata;
      setCustomTimePresets(
        normalizeCustomPresets(metadata?.custom_time_presets),
      );
    },
    [form, loadRefreshPolicy, refreshPolicyEnabled, limitsEnabled],
  );

  const fetchDashboardDetails = useCallback(() => {
    // We fetch the dashboard details because not all code
    // that renders this component have all the values we need.
    // At some point when we have a more consistent frontend
    // datamodel, the dashboard could probably just be passed as a prop.
    SupersetClient.get({
      endpoint: `/api/v1/dashboard/${dashboardId}`,
    }).then(response => {
      const dashboard = response.json.result;
      const jsonMetadataObj = dashboard.json_metadata?.length
        ? parseDashboardMetadata(dashboard.json_metadata)
        : {};

      handleDashboardData({
        ...dashboard,
        metadata: jsonMetadataObj,
      });

      setIsLoading(false);
    }, handleErrorResponse);
  }, [dashboardId, handleDashboardData]);

  // Returns undefined (rather than {}) when the editor holds invalid JSON,
  // so callers can distinguish "empty/no metadata yet" from "user is
  // mid-edit with unparsable text" and avoid clobbering the latter.
  const parseJsonMetadata = () => {
    try {
      return jsonMetadata?.length ? parseDashboardMetadata(jsonMetadata) : {};
    } catch (_) {
      return undefined;
    }
  };

  const getJsonMetadata = () => parseJsonMetadata() ?? {};

  const handleOnChangeEditors = (values: SubjectPickerValue[]) => {
    setEditors(mapPickerValuesToSubjects(values));
  };

  const handleOnChangeViewers = (values: SubjectPickerValue[]) => {
    setViewers(mapPickerValuesToSubjects(values));
  };

  const handleOnCancel = () => {
    if (cssDebounceTimer.current) {
      clearTimeout(cssDebounceTimer.current);
      cssDebounceTimer.current = null;
    }
    if (originalCss.current !== null) {
      dispatch(dashboardInfoChanged({ css: originalCss.current }));
      dispatch(
        setColorScheme(originalDashboardMetadata.current.color_scheme ?? ''),
      );
    }
    onHide();
  };

  const onColorSchemeChange = (
    colorScheme = '',
    { updateMetadata = true } = {},
  ) => {
    // check that color_scheme is valid
    const colorChoices = categoricalSchemeRegistry.keys();
    const jsonMetadataObj = getJsonMetadata();

    // only fire if the color_scheme is present and invalid
    if (colorScheme && !colorChoices.includes(colorScheme)) {
      addDangerToast(t('A valid color scheme is required'));
      onHide();
      throw new Error('A valid color scheme is required');
    }

    jsonMetadataObj.color_scheme = colorScheme;
    jsonMetadataObj.label_colors = jsonMetadataObj.label_colors || {};

    setCurrentColorScheme(colorScheme);
    dispatch(setColorScheme(colorScheme));

    // update metadata to match selection
    if (updateMetadata) {
      setJsonMetadata(jsonStringify(jsonMetadataObj));
    }
  };

  const onFinish = async () => {
    if (savingLimits.current) {
      return;
    }
    const {
      title,
      description = '',
      slug,
      certifiedBy,
      certificationDetails,
    } = form.getFieldsValue(true);
    let currentJsonMetadata = jsonMetadata;

    // validate currentJsonMetadata
    let metadata;
    try {
      if (
        !currentJsonMetadata.startsWith('{') ||
        !currentJsonMetadata.endsWith('}')
      ) {
        throw new Error();
      }
      metadata = JSON.parse(currentJsonMetadata);
    } catch (error) {
      addDangerToast(t('JSON metadata is invalid!'));
      return;
    }

    let savedLimits: Policy | undefined;
    if (limitsEnabled && onlyApply) {
      setIsApplying(true);
      const result = await timeRangeLimits.save();
      if (result.busy) {
        return;
      }
      setIsApplying(false);
      if (!result.ok) {
        return;
      }
      savedLimits = result.saved;
      if (savedLimits) {
        dispatch(refetchTimeRangeLimitsAfterSave(dashboardId, savedLimits));
      }
    }

    const colorNamespace = getColorNamespace(metadata?.color_namespace);
    // color scheme in json metadata has precedence over selection
    const updatedColorScheme = metadata?.color_scheme || colorScheme;
    const shouldGoFresh =
      updatedColorScheme !== originalDashboardMetadata.current.color_scheme;
    const shouldResetCustomLabels = !areObjectsEqual(
      originalDashboardMetadata.current.label_colors || {},
      metadata?.label_colors || {},
    );
    const currentCustomLabels = Object.keys(metadata?.label_colors || {});
    const prevCustomLabels = Object.keys(
      originalDashboardMetadata.current.label_colors || {},
    );
    const resettableCustomLabels =
      currentCustomLabels.length > 0 ? currentCustomLabels : prevCustomLabels;
    const freshCustomLabels =
      shouldResetCustomLabels && resettableCustomLabels.length > 0
        ? resettableCustomLabels
        : false;
    const jsonMetadataObj = getJsonMetadata();
    // A refresh_frequency edited directly in the Advanced JSON editor takes
    // precedence over the Refresh dropdown state, mirroring how color_scheme is
    // handled above. Nullish coalescing preserves an explicit 0 ("Don't
    // refresh") rather than falling through to the dropdown value (#42116).
    jsonMetadataObj.refresh_frequency =
      jsonMetadataObj.refresh_frequency ?? refreshFrequency;
    // Persist the per-dashboard async override from the dropdown (the sole source
    // of truth — async_mode is omitted from the Advanced JSON editor). 'default'
    // clears it so the deployment default applies.
    if (asyncMode === 'default') {
      delete jsonMetadataObj.async_mode;
    } else {
      jsonMetadataObj.async_mode = asyncMode;
    }
    if (refreshPolicyEnabled) {
      if (isPolicyOn(refreshPolicy.policy))
        jsonMetadataObj.refresh_frequency = refreshFrequency;
      if (refreshPolicy.policy === undefined) {
        delete jsonMetadataObj[POLICY_KEY];
      } else {
        jsonMetadataObj[POLICY_KEY] = refreshPolicy.policy;
      }
    }
    jsonMetadataObj.show_chart_timestamps = Boolean(showChartTimestamps);
    const proposedLimits =
      limitsEnabled && !onlyApply ? timeRangeLimits.proposed : undefined;
    if (limitsEnabled) {
      const key = timeRangeLimits.metadataKey(savedLimits ?? proposedLimits);
      jsonMetadataObj[LIMITS_KEY] = key.remove ? null : key.value;
    }
    jsonMetadataObj.custom_time_presets = customTimePresets;
    const customLabelColors = jsonMetadataObj.label_colors || {};
    const updatedDashboardMetadata = {
      ...originalDashboardMetadata.current,
      label_colors: customLabelColors,
      color_scheme: updatedColorScheme,
      show_chart_timestamps: showChartTimestamps,
      custom_time_presets: customTimePresets,
    };

    originalDashboardMetadata.current = updatedDashboardMetadata;
    applyColors(updatedDashboardMetadata, shouldGoFresh || freshCustomLabels);
    dispatch(
      setDashboardMetadata({
        ...updatedDashboardMetadata,
        map_label_colors: getFreshLabelsColorMapEntries(customLabelColors),
      }),
    );

    onColorSchemeChange(updatedColorScheme, {
      updateMetadata: false,
    });

    if (
      !refreshPolicyEnabled &&
      isEqual(jsonMetadataObj[POLICY_KEY], openedPolicy.current)
    ) {
      delete jsonMetadataObj[POLICY_KEY];
    }
    currentJsonMetadata = jsonStringify(jsonMetadataObj);

    const moreOnSubmitProps: {
      tags?: TagType[];
      viewers?: Subject[];
    } = {};
    const morePutProps: {
      tags?: (string | number | undefined)[];
      viewers?: number[];
    } = {};
    if (isFeatureEnabled(FeatureFlag.EnableViewers)) {
      moreOnSubmitProps.viewers = viewers;
      morePutProps.viewers = mapSubjectValuesToIds(viewers || []);
    }
    if (isFeatureEnabled(FeatureFlag.TaggingSystem)) {
      moreOnSubmitProps.tags = tags;
      morePutProps.tags = tags.map(tag => tag.id);
    }
    const onSubmitProps = {
      id: dashboardId,
      title,
      description,
      slug,
      jsonMetadata: currentJsonMetadata,
      editors,
      colorScheme: currentColorScheme,
      colorNamespace,
      certifiedBy,
      certificationDetails,
      theme: selectedThemeId
        ? themes.find(t => t.id === selectedThemeId)
        : null,
      css: customCss,
      ...moreOnSubmitProps,
    };
    if (onlyApply) {
      setIsApplying(true);
      try {
        onSubmit(onSubmitProps);
        onHide();
        addSuccessToast(t('Dashboard properties updated'));
      } catch (error) {
        console.error('Apply failed:', error);
      } finally {
        setIsApplying(false);
      }
    } else {
      // Keep the full draft for Apply and local state. Only the PUT merges
      // against the latest stored metadata.
      const submitted = omitUnchangedRefreshSettings(
        jsonMetadataObj,
        getRefreshSettingsBaseline(originalDashboardMetadata.current),
        false,
        refreshPolicyEnabled ? adminRefreshLimit : undefined,
      );
      const saveData = {
        dashboard_title: title,
        description: description || null,
        slug: slug || null,
        json_metadata: jsonStringify(submitted),
        editors: mapSubjectValuesToIds(editors || []),
        certified_by: certifiedBy || null,
        certification_details:
          certifiedBy && certificationDetails ? certificationDetails : null,
        css: customCss || null,
        theme_id: selectedThemeId,
        ...morePutProps,
      };

      const savedPolicyMalformed =
        refreshPolicyEnabled &&
        isMalformedRefreshPolicy(jsonMetadataObj[POLICY_KEY]);
      const sendsPolicy =
        refreshPolicyEnabled && Object.hasOwn(submitted, POLICY_KEY);
      const putDashboard = () => {
        putChangeCount.current = refreshPolicy.changeCount.current;
        return SupersetClient.put({
          endpoint: `/api/v1/dashboard/${dashboardId}`,
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(saveData),
        });
      };
      const saveDashboard = sendsPolicy
        ? SupersetClient.get({
            endpoint: `/api/v1/dashboard/${dashboardId}`,
          }).then(response => {
            const stored =
              parseJsonObject(response.json.result?.json_metadata ?? '') ?? {};
            if (
              isStaleLooserRefreshPolicy(
                submitted[POLICY_KEY],
                stored[POLICY_KEY],
                openedPolicy.current,
                adminRefreshIntervals,
                adminRefreshLimit,
              )
            ) {
              addDangerToast(getStaleRefreshPolicyMessage());
              return undefined;
            }
            return putDashboard();
          })
        : putDashboard();
      if (proposedLimits) {
        savingLimits.current = true;
        setIsApplying(true);
      }
      saveDashboard
        .then(
          response => {
            if (!response) {
              return;
            }
            // Nothing was applied, so the properties the dialog is holding are
            // not the dashboard's: `onSubmit` would push them into state as if
            // they were.
            if (announceIfDeferred(response, addSuccessToast)) {
              onHide();
              return;
            }
            if (proposedLimits) {
              dispatch(
                refetchTimeRangeLimitsAfterSave(dashboardId, proposedLimits),
              );
            }
            dispatch(dashboardSaveSucceeded(dashboardId));
            onSubmit(onSubmitProps);
            onHide();
            if (savedPolicyMalformed) {
              addWarningToast(
                t(
                  'The dashboard has been saved, but the auto-refresh policy is still invalid, so auto-refresh stays off. Fix it in Advanced settings, or turn "Allow auto-refresh" on and off again to save a valid value.',
                ),
              );
            } else {
              addSuccessToast(t('The dashboard has been saved'));
            }
          },
          response => handleErrorResponse(response, !!proposedLimits),
        )
        .finally(() => {
          if (proposedLimits) {
            savingLimits.current = false;
            setIsApplying(false);
          }
        });
    }
  };

  // Must be defined before the data-loading effect so it runs first when show
  // becomes true, ensuring handleDashboardData sees null and captures original CSS
  useEffect(() => {
    if (show) {
      originalCss.current = null;
    }
  }, [show]);

  useEffect(() => {
    if (show) {
      // Reset loading state when modal opens
      setIsLoading(true);

      if (!currentDashboardInfo) {
        fetchDashboardDetails();
      } else {
        handleDashboardData(currentDashboardInfo);
        // Data is immediately available, so we can stop loading
        setIsLoading(false);
      }

      // Fetch all assignable themes, including the system default/dark
      // themes (THEME_DEFAULT/THEME_DARK), so they can be pinned to a
      // dashboard like any custom theme.
      const themeQuery = rison.encode({
        columns: ['id', 'theme_name', 'is_system', 'json_data'],
      });
      SupersetClient.get({ endpoint: `/api/v1/theme/?q=${themeQuery}` })
        .then(({ json }) => {
          const fetchedThemes = json.result;
          setThemes(fetchedThemes);
        })
        .catch(() => {
          addDangerToast(
            t('An error occurred while fetching available themes'),
          );
        });
    }
  }, [
    currentDashboardInfo,
    fetchDashboardDetails,
    handleDashboardData,
    show,
    addDangerToast,
  ]);

  useEffect(() => {
    // the title can be changed inline in the dashboard, this catches it
    if (
      dashboardTitle &&
      dashboardInfo &&
      dashboardInfo.title !== dashboardTitle
    ) {
      form.setFieldsValue({
        ...dashboardInfo,
        title: dashboardTitle,
      });
    }
  }, [dashboardInfo, dashboardTitle, form]);

  useEffect(() => {
    if (!isFeatureEnabled(FeatureFlag.TaggingSystem)) return;
    try {
      fetchTags(
        {
          objectType: OBJECT_TYPES.DASHBOARD,
          objectId: dashboardId,
          includeTypes: false,
        },
        (tags: TagType[]) => setTags(tags),
        (error: Response) => {
          addDangerToast(`Error fetching tags: ${error.text}`);
        },
      );
    } catch (error) {
      handleErrorResponse(error);
    }
  }, [dashboardId]);

  const handleChangeTags = (tags: { label: string; value: number }[]) => {
    const parsedTags: TagType[] = ensureIsArray(tags).map(r => ({
      id: r.value,
      name: r.label,
    }));
    setTags(parsedTags);
  };

  const handleClearTags = () => {
    setTags([]);
  };

  // Section handlers for extracted components
  const handleThemeChange = (value: any) => setSelectedThemeId(value || null);
  const writeRefreshJson = (
    { policy, refreshFrequency: frequency }: RefreshPolicyValues,
    isPolicyToggle = false,
  ) => {
    const policyOn = isPolicyOn(policy);
    const metadata = parseJsonObject(jsonMetadata);
    if ((!policyOn && !isPolicyToggle) || !metadata) {
      return;
    }
    if (policy === undefined) {
      delete metadata[POLICY_KEY];
    } else {
      metadata[POLICY_KEY] = policy;
    }
    if (policyOn) {
      metadata.refresh_frequency = frequency;
    }
    setJsonMetadata(jsonStringify(metadata));
    refreshPolicy.rememberJson(metadata);
  };
  const handleRefreshFrequencyChange = (value: number) => {
    if (refreshPolicyEnabled && isPolicyOn(refreshPolicy.policy)) {
      writeRefreshJson(refreshPolicy.setFrequency(value));
      return;
    }
    if (refreshPolicyEnabled) refreshPolicy.setFrequency(value);
    else setRefreshFrequency(value);
    const metadata = parseJsonObject(jsonMetadata);
    if (!metadata) return;
    metadata.refresh_frequency = value;
    setJsonMetadata(jsonStringify(metadata));
    if (refreshPolicyEnabled) refreshPolicy.rememberJson(metadata);
  };
  const handleRefreshPolicyOnChange = (on: boolean) =>
    writeRefreshJson(refreshPolicy.setPolicyOn(on), true);
  const handleRefreshAllowedChange = (on: boolean) =>
    writeRefreshJson(refreshPolicy.setAllowed(on));
  const handleRefreshBoundChange = (
    key: RefreshBoundKey,
    seconds: number | null,
  ) => writeRefreshJson(refreshPolicy.setBound(key, seconds));
  const handleCustomTimePresetsChange = (values: string[]) => {
    const cleanedValues = values.map(v => v.trim()).filter(Boolean);
    setCustomTimePresets(cleanedValues);

    const jsonMetadataObj = parseJsonMetadata();
    if (!jsonMetadataObj) {
      return;
    }
    jsonMetadataObj.custom_time_presets = cleanedValues;
    setJsonMetadata(jsonStringify(jsonMetadataObj));
  };

  const handleJsonMetadataChange = (value: string) => {
    setJsonMetadata(value);
    const metadata = parseJsonObject(value);
    if (metadata && refreshPolicyEnabled) {
      refreshPolicy.setFromJson(metadata);
    }
    try {
      const parsedValue = value?.length ? JSON.parse(value) : {};
      setCustomTimePresets(
        normalizeCustomPresets(parsedValue?.custom_time_presets),
      );
    } catch (_) {
      // mid-edit invalid JSON: leave the Select state alone
    }
  };

  // Helper function for styling section
  const hasCustomLabelsColor = !!Object.keys(
    getJsonMetadata()?.label_colors || {},
  ).length;

  // Regex check for custom time presets. Mirrors CUSTOM_TIME_PRESET_REGEX in
  // superset/dashboards/schemas.py, so the modal rejects whatever the save
  // would.
  const invalidCustomPresets = useMemo(
    () =>
      customTimePresets.filter(
        p =>
          !/^Last [1-9][0-9]{0,3} (second|minute|hour|day|week|month|quarter|year)s?$/.test(
            p,
          ),
      ),
    [customTimePresets],
  );
  // Mirrors the Length(max=50) on custom_time_presets in the backend schema.
  const tooManyCustomPresets =
    customTimePresets.length > MAX_CUSTOM_TIME_PRESETS;

  // Relay error message for custom time presets
  const customTimePresetsError = invalidCustomPresets.length
    ? t(
        'Invalid time preset: %s. Use the format "Last <number> <unit>", e.g. "Last 5 minutes".',
        invalidCustomPresets.join('. '),
      )
    : tooManyCustomPresets
      ? t(
          'Too many time presets: %s. A dashboard can have at most %s.',
          customTimePresets.length,
          MAX_CUSTOM_TIME_PRESETS,
        )
      : undefined;

  // Validation setup
  const modalSections = useMemo(
    () => [
      {
        key: 'basic',
        name: t('General information'),
        validator: () => {
          const errors = [];
          const title = form.getFieldValue('title');

          if (!title || title.trim().length === 0) {
            errors.push(t('Dashboard name is required'));
          }

          return errors;
        },
      },
      {
        key: 'access',
        name: t('Access'),
        validator: () => [],
      },
      {
        key: 'styling',
        name: t('Styling'),
        validator: () => [],
      },
      {
        key: 'refresh',
        name: t('Refresh settings'),
        validator: () => {
          const refreshLimit =
            dashboardInfo?.common?.conf
              ?.SUPERSET_DASHBOARD_PERIODICAL_REFRESH_LIMIT;
          const policyOn =
            refreshPolicyEnabled && isPolicyOn(refreshPolicy.policy);
          if (policyOn) return refreshSectionErrors;
          // Without a policy the Advanced JSON value takes precedence.
          const effectiveRefreshFrequency =
            getJsonMetadata()?.refresh_frequency ?? refreshFrequency;
          return [
            ...validateRefreshFrequency(
              effectiveRefreshFrequency ?? 0,
              refreshLimit,
            ),
            ...refreshSectionErrors,
          ];
        },
      },
      ...(limitsEnabled
        ? [
            {
              key: 'timeRangeLimits',
              name: t('Time range limits'),
              validator: timeRangeLimits.validationErrors,
            },
          ]
        : []),
      {
        key: 'certification',
        name: t('Certification'),
        validator: () => [],
      },
      {
        key: 'advanced',
        name: t('Advanced settings'),
        validator: () => {
          const errors: string[] = [];
          if (jsonAnnotations.length > 0) {
            errors.push(t('Invalid JSON metadata'));
          }
          errors.push(...refreshAdvancedErrors);
          if (invalidCustomPresets.length > 0) {
            errors.push(t('Invalid custom time preset'));
          }
          if (tooManyCustomPresets) {
            errors.push(t('Too many custom time presets'));
          }
          if (limitsEnabled && LIMITS_KEY in getJsonMetadata()) {
            errors.push(typedKeyText());
          }
          return errors;
        },
      },
    ],
    [
      form,
      jsonMetadata,
      jsonAnnotations,
      invalidCustomPresets,
      tooManyCustomPresets,
      refreshFrequency,
      dashboardInfo,
      refreshSectionErrors,
      refreshAdvancedErrors,
      limitsEnabled,
      timeRangeLimits.validationErrors,
    ],
  );

  const {
    validationStatus,
    validateAll,
    validateSection,
    errorTooltip,
    hasErrors,
  } = useModalValidation({
    sections: modalSections,
  });

  // Refresh policy errors alone leave Apply enabled: pressing it moves focus
  // to the first invalid refresh field instead of saving.
  const refreshErrorsOnly =
    refreshPolicyEnabled &&
    refreshSectionErrors.length > 0 &&
    Object.entries(validationStatus).every(([key, section]) =>
      key === 'refresh'
        ? section.errors.length === refreshSectionErrors.length
        : !section.hasErrors,
    );

  const hasRefreshErrors =
    refreshPolicyEnabled &&
    refreshSectionErrors.length + refreshAdvancedErrors.length > 0;
  const limitsWarned =
    !validationStatus.timeRangeLimits?.hasErrors &&
    saveCheckWarns(timeRangeLimits.saveCheck, timeRangeLimits.errors);

  // Debounced live CSS preview so changes are reflected on the dashboard
  // without clicking Apply. Called only on user edits, not on data load.
  const handleCustomCssChange = useCallback(
    (css: string) => {
      setCustomCss(css);
      if (cssDebounceTimer.current) {
        clearTimeout(cssDebounceTimer.current);
        cssDebounceTimer.current = null;
      }
      cssDebounceTimer.current = setTimeout(() => {
        dispatch(dashboardInfoChanged({ css }));
      }, 500);
    },
    [dispatch],
  );

  useEffect(
    () => () => {
      if (cssDebounceTimer.current) {
        clearTimeout(cssDebounceTimer.current);
        cssDebounceTimer.current = null;
      }
    },
    [],
  );

  // Validate basic section when title changes or data loads
  useEffect(() => {
    if (isDataReady) {
      validateSection('basic');
    }
  }, [dashboardTitle, validateSection, isDataReady]);

  // Validate advanced section when JSON changes or data loads
  useEffect(() => {
    if (isDataReady) {
      validateSection('advanced');
    }
  }, [
    jsonMetadata,
    customTimePresets,
    refreshAdvancedErrors,
    validateSection,
    isDataReady,
  ]);

  // Validate refresh section when frequency changes or data loads
  useEffect(() => {
    if (isDataReady) {
      validateSection('refresh');
    }
  }, [refreshFrequency, refreshSectionErrors, validateSection, isDataReady]);

  useEffect(() => {
    if (!pendingFocus) {
      return undefined;
    }
    const editor = pendingFocus.field
      ? null
      : document.querySelector<HTMLElement>(
          '#dashboard-json-metadata textarea',
        );
    editor?.focus();
    const focused = pendingFocus.field
      ? focusRefreshField(pendingFocus.field)
      : Boolean(editor);
    if (focused || pendingFocus.tries >= 10) {
      setPendingFocus(null);
      return undefined;
    }
    const timer = setTimeout(
      () =>
        setPendingFocus(previous =>
          previous ? { ...previous, tries: previous.tries + 1 } : previous,
        ),
      0,
    );
    return () => clearTimeout(timer);
  }, [activeKey, pendingFocus, focusRefreshField]);

  useEffect(() => {
    if (isDataReady && limitsEnabled) {
      validateSection('timeRangeLimits');
    }
  }, [
    timeRangeLimits.errors,
    timeRangeLimits.state,
    timeRangeLimits.removing,
    limitsEnabled,
    validateSection,
    isDataReady,
  ]);

  return (
    <StandardModal
      show={show}
      onHide={handleOnCancel}
      onSave={() => {
        if (refreshErrorsOnly) {
          focusFirstRefreshError(refreshPolicy.errors);
          return;
        }
        if (validateAll()) {
          form.submit();
        }
      }}
      title={t('Dashboard properties')}
      isEditMode
      saveDisabled={
        dashboardInfo?.isManagedExternally ||
        (hasErrors && !refreshErrorsOnly) ||
        extraFields?.saveDisabled ||
        (limitsEnabled &&
          (timeRangeLimits.pending || timeRangeLimits.saveWaiting))
      }
      saveLoading={isApplying}
      contentLoading={isLoading}
      errorTooltip={
        extraFields?.saveDisabled && extraFields?.saveTooltip
          ? extraFields.saveTooltip
          : dashboardInfo?.isManagedExternally
            ? t(
                "This dashboard is managed externally, and can't be edited in Superset",
              )
            : errorTooltip
      }
      saveText={saveLabel}
      wrapProps={{ 'data-test': 'properties-edit-modal' }}
    >
      <Form
        form={form}
        onFinish={onFinish}
        onFieldsChange={() => {
          // Re-validate sections when form fields change
          if (isDataReady) {
            validateSection('basic');
          }
        }}
        data-test="dashboard-edit-properties-form"
        layout="vertical"
        initialValues={dashboardInfo}
      >
        <Collapse
          expandIconPosition="end"
          activeKey={activeKey}
          onChange={setActiveKey}
          accordion
          modalMode
          items={[
            {
              key: 'basic',
              label: (
                <CollapseLabelInModal
                  title={t('General information')}
                  subtitle={t('Dashboard name and URL configuration')}
                  validateCheckStatus={!validationStatus.basic?.hasErrors}
                  testId="basic-section"
                />
              ),
              children: (
                <BasicInfoSection
                  form={form}
                  validationStatus={validationStatus}
                />
              ),
            },
            {
              key: 'access',
              label: (
                <CollapseLabelInModal
                  title={t('Access')}
                  subtitle={t(
                    'Manage dashboard editors and access permissions',
                  )}
                  validateCheckStatus={!validationStatus.access?.hasErrors}
                  testId="access-section"
                />
              ),
              children: (
                <AccessSection
                  isLoading={isLoading}
                  tags={tags}
                  editors={editors}
                  viewers={viewers}
                  onChangeEditors={handleOnChangeEditors}
                  onChangeViewers={handleOnChangeViewers}
                  onChangeTags={handleChangeTags}
                  onClearTags={handleClearTags}
                  renderExtraFields={extraFields}
                />
              ),
            },
            {
              key: 'styling',
              label: (
                <CollapseLabelInModal
                  title={t('Styling')}
                  subtitle={t(
                    'Configure dashboard appearance, colors, and custom CSS',
                  )}
                  validateCheckStatus={!validationStatus.styling?.hasErrors}
                  testId="styling-section"
                />
              ),
              children: (
                <StylingSection
                  themes={themes}
                  selectedThemeId={selectedThemeId}
                  colorScheme={colorScheme}
                  customCss={customCss}
                  hasCustomLabelsColor={hasCustomLabelsColor}
                  showChartTimestamps={showChartTimestamps}
                  jsonMetadata={jsonMetadata}
                  onThemeChange={handleThemeChange}
                  onColorSchemeChange={onColorSchemeChange}
                  onCustomCssChange={handleCustomCssChange}
                  onShowChartTimestampsChange={setShowChartTimestamps}
                  onJsonMetadataChange={setJsonMetadata}
                  addDangerToast={addDangerToast}
                />
              ),
            },
            {
              key: 'refresh',
              label: (
                <CollapseLabelInModal
                  title={t('Refresh settings')}
                  subtitle={t('Configure automatic dashboard refresh')}
                  validateCheckStatus={
                    !validationStatus.refresh?.hasErrors &&
                    Object.keys(refreshPolicy.warnings).length === 0
                  }
                  testId="refresh-section"
                />
              ),
              children: (
                <RefreshSection
                  refreshFrequency={refreshFrequency}
                  onRefreshFrequencyChange={handleRefreshFrequencyChange}
                  policyEnabled={refreshPolicyEnabled}
                  policy={
                    refreshPolicyEnabled ? refreshPolicy.policy : undefined
                  }
                  errors={refreshPolicy.errors}
                  warnings={refreshPolicy.warnings}
                  adminList={refreshPolicy.adminList}
                  onPolicyOnChange={handleRefreshPolicyOnChange}
                  onAllowedChange={handleRefreshAllowedChange}
                  onBoundChange={handleRefreshBoundChange}
                  {...refreshPolicy.refs}
                />
              ),
            },
            ...(isFeatureEnabled(FeatureFlag.GlobalAsyncQueries)
              ? [
                  {
                    key: 'async',
                    label: (
                      <CollapseLabelInModal
                        title={t('Asynchronous query execution')}
                        subtitle={t(
                          'Control whether this dashboard loads chart data ' +
                            'asynchronously',
                        )}
                        testId="async-mode-section"
                      />
                    ),
                    children: (
                      <AsyncModeSection
                        value={asyncMode}
                        onChange={setAsyncMode}
                      />
                    ),
                  },
                ]
              : []),
            ...(limitsEnabled
              ? [
                  {
                    key: 'timeRangeLimits',
                    label: (
                      <CollapseLabelInModal
                        title={
                          limitsWarned ? (
                            <>
                              {t('Time range limits')}{' '}
                              <Icons.WarningOutlined
                                iconColor={theme.colorWarning}
                                aria-hidden
                              />
                            </>
                          ) : (
                            t('Time range limits')
                          )
                        }
                        subtitle={t(
                          'Limit how wide a time range any chart on this dashboard can query',
                        )}
                        validateCheckStatus={
                          limitsWarned ||
                          timeRangeLimits.state === 'loading' ||
                          timeRangeLimits.state === 'noUnits' ||
                          (timeRangeLimits.state === 'failed' &&
                            timeRangeLimits.failure?.source !== 'dashboard')
                            ? undefined
                            : !validationStatus.timeRangeLimits?.hasErrors &&
                              (!timeRangeLimits.unitGone ||
                                timeRangeLimits.removing)
                        }
                        testId="time-range-limits-section"
                      />
                    ),
                    children: (
                      <TimeRangeLimitsSection
                        level="dashboard"
                        global={timeRangeLimits.global}
                        globalLabels={timeRangeLimits.globalLabels}
                        value={timeRangeLimits.value}
                        stored={timeRangeLimits.stored}
                        needsReview={timeRangeLimits.needsReview}
                        eligibleTimeGrains={timeRangeLimits.eligibleTimeGrains}
                        allowedTimeGrains={timeRangeLimits.allowedTimeGrains}
                        timeGrainLabels={timeRangeLimits.timeGrainLabels}
                        errors={timeRangeLimits.errors}
                        state={timeRangeLimits.state}
                        pending={timeRangeLimits.pending}
                        checking={timeRangeLimits.checking}
                        failure={timeRangeLimits.failure}
                        saveFailed={timeRangeLimits.saveFailed}
                        removing={timeRangeLimits.removing}
                        showApplyNote={onlyApply}
                        onChange={timeRangeLimits.onChange}
                        onRetry={timeRangeLimits.retry}
                        onRetrySave={() => {
                          if (hasRefreshErrors) {
                            focusFirstRefreshError(refreshPolicy.errors);
                            return;
                          }
                          form.submit();
                        }}
                        onRemove={timeRangeLimits.remove}
                        saveCheck={timeRangeLimits.saveCheck}
                        onRetryCheck={timeRangeLimits.retryCheck}
                        dashboardPageId={dashboardPageId}
                      />
                    ),
                  },
                ]
              : []),
            {
              key: 'certification',
              label: (
                <CollapseLabelInModal
                  title={t('Certification')}
                  subtitle={t('Add certification details for this dashboard')}
                  validateCheckStatus={
                    !validationStatus.certification?.hasErrors
                  }
                  testId="certification-section"
                />
              ),
              children: <CertificationSection isLoading={isLoading} />,
            },
            {
              key: 'advanced',
              label: (
                <CollapseLabelInModal
                  title={t('Advanced settings')}
                  subtitle={t('JSON metadata and advanced configuration')}
                  validateCheckStatus={!validationStatus.advanced?.hasErrors}
                  testId="advanced-section"
                />
              ),
              children: (
                <AdvancedSection
                  jsonMetadata={jsonMetadata}
                  jsonAnnotations={jsonAnnotations}
                  validationStatus={validationStatus}
                  onJsonMetadataChange={handleJsonMetadataChange}
                  customTimePresets={customTimePresets}
                  onCustomTimePresetsChange={handleCustomTimePresetsChange}
                  customTimePresetsError={customTimePresetsError}
                  extraErrors={refreshAdvancedErrors}
                />
              ),
            },
          ]}
        />
      </Form>
    </StandardModal>
  );
};

export default withToasts(PropertiesModal);
