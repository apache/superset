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
/* eslint-disable react-hooks/rules-of-hooks */
import {
  ColumnMeta,
  D3_TIME_FORMAT_DOCS,
  D3_TIME_FORMAT_OPTIONS,
  Metric,
} from '@superset-ui/chart-controls';
import { t } from '@apache-superset/core/translation';
import {
  Behavior,
  ChartDataResponseResult,
  Column,
  DatasourceType,
  ensureIsArray,
  Filter,
  ChartCustomization,
  ChartCustomizationType,
  getChartMetadataRegistry,
  JsonResponse,
  NativeFilterType,
  ClientErrorObject,
  getClientErrorObject,
  getExtensionsRegistry,
  selectClientErrorMessage,
  isFeatureEnabled,
  FeatureFlag,
  SupersetClient,
} from '@superset-ui/core';
import { styled, useTheme, css } from '@apache-superset/core/theme';
import { GenericDataType } from '@apache-superset/core/common';
import { debounce, isEqual } from 'lodash-es';
import {
  forwardRef,
  useCallback,
  useEffect,
  useImperativeHandle,
  useMemo,
  useRef,
  useState,
  ReactNode,
  RefObject,
  memo,
} from 'react';
import rison from 'rison';
import { Alert } from '@apache-superset/core/components';
import {
  PluginFilterSelectCustomizeProps,
  SelectFilterOperatorType,
} from 'src/filters/components/Select/types';
import { useSelector } from 'react-redux';
import { requestChartDataResolved } from 'src/components/Chart/chartAction';
import isSemanticRange from 'src/filters/components/Range/isSemanticRange';
import {
  Constants,
  Button,
  FormItem,
  type FormInstance,
  Collapse,
  Icons,
  Select,
  Tooltip,
  InfoTooltip,
  Flex,
  Input,
  Loading,
} from '@superset-ui/core/components';
import { BasicErrorAlert, ErrorMessageWithStackTrace } from 'src/components';
import { useToasts } from 'src/components/MessageToasts/withToasts';
import { Radio } from '@superset-ui/core/components/Radio';
import Tabs from '@superset-ui/core/components/Tabs';
import {
  Chart,
  ChartsState,
  DatasourcesState,
  RootState,
} from 'src/dashboard/types';
import DateFilterControl from 'src/explore/components/controls/DateFilterControl';
import AdhocFilterControl from 'src/explore/components/controls/FilterControl/AdhocFilterControl';
import type AdhocFilterClass from 'src/explore/components/controls/FilterControl/AdhocFilter';
import { useAsyncModeOverride } from 'src/utils/asyncMode';
import { SingleValueType } from 'src/filters/components/Range/SingleValueType';
import { RangeDisplayMode } from 'src/filters/components/Range/types';
import {
  getFormData,
  FILTERS_WITH_ADHOC_FILTERS,
  limitsUnavailableMessage,
  mergeExtraFormData,
} from 'src/dashboard/components/nativeFilters/utils';
import {
  getCssClassError,
  getCssIdError,
  type CssHooks,
} from 'src/dashboard/util/cssHooks';
import {
  useGetUsedCssIds,
  type EditedFilterHooks,
} from 'src/dashboard/util/useUsedCssIds';
import { DatasetSelectLabel } from 'src/features/datasets/DatasetSelectLabel';
import { ChartCustomizationPlugins } from 'src/constants';
import {
  filterSupportsDependencies,
  getFiltersConfigModalTestId,
} from '../FiltersConfigModal';
import {
  ChartCustomizationsFormItem,
  FilterRemoval,
  NativeFiltersForm,
} from '../types';
import type { DashboardTimeRangeLimitsState } from '../useDashboardTimeRangeLimits';
import { CollapsibleControl } from './CollapsibleControl';
import {
  isUnboundedRangeError,
  useDefaultTimeRangeCheck,
  useFilterLimitsStatus,
  usePreFilterTimeRangeCheck,
  usePreviewHoldEffects,
  usePreviewRequests,
  useScopedTimeRangeLimits,
} from './useFilterTimeRangeLimits';
import {
  DefaultLimitsAlert,
  LimitsUnavailableAlert,
  PreviewAfterSaveAlert,
} from './TimeRangeLimitsAlerts';
import { partitionedTimeRangeColumn } from './partitionedTimeRange';
import { ColumnSelect, getDatasourceKey } from './ColumnSelect';
import DatasetSelect from './DatasetSelect';
import DefaultValue from './DefaultValue';
import FilterScope from './FilterScope/FilterScope';
import { displayControlBindingKey } from '../../useDisplayControlDatasource';
import getControlItemsMap from './getControlItemsMap';
import RemovedFilter from './RemovedFilter';
import { useBackendFormUpdate, useDefaultValue } from './state';
import {
  hasTemporalColumns,
  getTimeGrainOptions,
  isValidFilterValue,
  mostUsedDataset,
  DatasourceBinding,
  setNativeFilterFieldValues,
  shouldShowTimeRangePicker,
  useForceUpdate,
  fetchSemanticViewStructure,
  semanticViewDimensionsToColumns,
  doesChartMatchFilterDatasource,
} from './utils';
import { FILTER_SUPPORTED_TYPES, INPUT_WIDTH } from './constants';
import DependencyList from './DependencyList';
import { datasetLabel } from 'src/features/semanticLayers/label';

const FORM_ITEM_WIDTH = 260;

const StyledSettings = styled.div`
  ${({ theme }) => `
    .ant-form-item {
      margin-bottom: ${theme.sizeUnit * 2}px;
    }
  `}
`;
const StartFieldSelectionButton = styled(Button)`
  max-width: 100%;
  height: auto;
  min-height: ${({ theme }) => theme.controlHeight}px;
  padding-block: ${({ theme }) => theme.sizeUnit}px;
  white-space: normal;
`;
const StyledContainer = styled.div`
  ${({ theme }) => `
    display: flex;
    flex-direction: row-reverse;
    justify-content: space-between;
    padding: 0px ${theme.sizeUnit * 4}px;
  `}
`;

const StyledRowContainer = styled(Flex)`
  padding: ${({ theme }) => theme.sizeUnit * 4}px;
`;

type ControlKey = keyof PluginFilterSelectCustomizeProps;

const controlsOrder: ControlKey[] = [
  'enableEmptyFilter',
  'defaultToFirstItem',
  'creatable',
  'multiSelect',
  'searchAllOptions',
  'inverseSelection',
];

export const StyledFormItem = styled(FormItem)<{ expanded: boolean }>`
  width: ${({ expanded }) => (expanded ? '49%' : `${FORM_ITEM_WIDTH}px`)};
`;

/** The pre-filter a new filter on a partition-mapped dataset starts with. */
export const PARTITIONED_DATASET_DEFAULT_TIME_RANGE = 'Last week';

export const StyledRowFormItem = styled(FormItem)<{ expanded: boolean }>`
  min-width: ${({ expanded }) => (expanded ? '50%' : `${FORM_ITEM_WIDTH}px`)};
`;

export const StyledRowSubFormItem = styled(FormItem)<{ expanded: boolean }>`
  min-width: ${({ expanded }) => (expanded ? '50%' : `${FORM_ITEM_WIDTH}px`)};
`;

export const StyledLabel = styled.span`
  ${({ theme }) => `
    font-size: ${theme.fontSizeSM}px;
    color: ${theme.colorTextSecondary};
  `}
`;

const DefaultValueContainer = styled.div`
  display: flex;
  flex-direction: row;
  align-items: flex-start;
`;

const StyledAsterisk = styled.span`
  ${({ theme }) => `
  color: ${theme.colorError};
  font-size: ${theme.fontSizeSM}px;
  margin-left: ${theme.sizeUnit - 1}px;

  &:before {
    content: '*';
  `}
`;

const FilterTypeInfo = styled.div<{ expanded: boolean }>`
  ${({ theme, expanded }) => `
    width: ${expanded ? '49%' : `${FORM_ITEM_WIDTH}px`};
    font-size: ${theme.fontSizeSM}px;
    color: ${theme.colorTextSecondary};
    margin:
      ${theme.sizeUnit * 2}px
      0px
      ${theme.sizeUnit * 4}px
      ${theme.sizeUnit * 4}px;
  `}
`;

const FilterTabs = {
  configuration: {
    key: 'configuration',
    name: t('Settings'),
  },
  scoping: {
    key: 'scoping',
    name: t('Scoping'),
  },
};

export const FilterPanels = {
  configuration: {
    key: 'configuration',
    name: t('Filter Configuration'),
  },
  settings: {
    key: 'settings',
    name: t('Filter Settings'),
  },
};

export const CustomizationPanels = {
  configuration: {
    key: 'configuration',
    name: t('Display control configuration'),
  },
  settings: {
    key: 'settings',
    name: t('Display control settings'),
  },
};

export interface FiltersConfigFormHandle {
  changeTab: (tab: 'configuration' | 'scoping') => void;
}

export interface FiltersConfigFormProps {
  expanded: boolean;
  filterId: string;
  filterToEdit?: Filter;
  customizationToEdit?: ChartCustomization;
  itemType?: 'filter' | 'chartCustomization';
  removedFilters: Record<string, FilterRemoval>;
  restoreFilter: (filterId: string) => void;
  onModifyFilter: (filterId: string) => void;
  form: FormInstance<NativeFiltersForm>;
  getAvailableFilters: (
    filterId: string,
  ) => { label: string; value: string; type: string | undefined }[];
  handleActiveFilterPanelChange: (activeFilterPanel: string | string[]) => void;
  activeFilterPanelKeys: string | string[];
  isActive: boolean;
  setErroredFilters: (f: (filters: string[]) => string[]) => void;
  validateDependencies: () => void;
  getDependencySuggestion: (filterId: string) => string;
  timeRangeLimits?: DashboardTimeRangeLimitsState;
}

const getOptionDataTest = (
  prefix: string,
  value: string | number | undefined,
) =>
  `${prefix}-${String(value ?? 'undefined').replace(/[^a-zA-Z0-9_-]/g, '-')}`;

type TypeOption = { label?: ReactNode; value?: string | number };

const renderCustomizationTypeOption = (option: TypeOption) => (
  <span
    data-test={getOptionDataTest('customization-type-option', option.value)}
  >
    {option.label || option.value}
  </span>
);

const renderFilterTypeOption = (option: TypeOption) => (
  <span data-test={getOptionDataTest('filter-type-option', option.value)}>
    {option.label || option.value}
  </span>
);

// TODO: Rename the filter plugins and remove this mapping
const FILTER_TYPE_NAME_MAPPING = {
  [t('Select filter')]: t('Value'),
  [t('Range filter')]: t('Numerical range'),
  [t('Time filter')]: t('Time range'),
  [t('Time column')]: t('Time column'),
  [t('Time grain')]: t('Time grain'),
  [t('Group By')]: t('Group by'),
};

/**
 * The configuration form for a specific filter.
 * Assigns field values to `filters[filterId]` in the form.
 */
const FiltersConfigForm = (
  {
    expanded,
    filterId,
    filterToEdit,
    customizationToEdit,
    itemType = 'filter',
    removedFilters,
    form,
    getAvailableFilters,
    activeFilterPanelKeys,
    restoreFilter,
    handleActiveFilterPanelChange,
    setErroredFilters,
    onModifyFilter,
    validateDependencies,
    getDependencySuggestion,
    isActive,
    timeRangeLimits,
  }: FiltersConfigFormProps,
  ref: RefObject<FiltersConfigFormHandle>,
) => {
  const theme = useTheme();
  const getUsedCssIds = useGetUsedCssIds(filterId);
  const isChartCustomization = itemType === 'chartCustomization';
  const isRemoved = !!removedFilters[filterId];
  const [error, setError] = useState<ClientErrorObject>();
  const [metrics, setMetrics] = useState<Metric[]>([]);
  const [activeTabKey, setActiveTabKey] = useState<string>(
    FilterTabs.configuration.key,
  );
  const dashboardId = useSelector<RootState, number>(
    state => state.dashboardInfo.id,
  );
  const customTimePresets = useSelector<RootState, string[] | undefined>(
    state => state.dashboardInfo?.metadata?.custom_time_presets,
  );
  const asyncModeOverride = useAsyncModeOverride();
  const { addDangerToast } = useToasts();
  const [undoFormValues, setUndoFormValues] = useState<Record<
    string,
    any
  > | null>(null);
  const forceUpdate = useForceUpdate(isActive);

  const getEditedFilterHooks = (): EditedFilterHooks => {
    const edited: EditedFilterHooks = {};
    Object.entries<CssHooks | undefined>(
      form.getFieldValue('filters') ?? {},
    ).forEach(([id, values]) => {
      if (values && 'cssId' in values) {
        edited[id] = { cssId: values.cssId };
      }
    });
    Object.keys(removedFilters).forEach(id => {
      if (removedFilters[id]) {
        edited[id] = null;
      }
    });
    return edited;
  };
  const preview = usePreviewRequests({
    limitsFlag: isFeatureEnabled(FeatureFlag.TimeRangeLimits),
    form,
    filterId,
    setError,
    forceUpdate,
  });
  const [datasetDetails, setDatasetDetails] = useState<Record<string, any>>();
  const defaultFormFilter = useMemo(() => ({}), []);
  const filters = form.getFieldValue('filters');
  const formValues = filters?.[filterId];
  const formFilter = formValues || undoFormValues || defaultFormFilter;
  const formFilterWithTimeGrains = formFilter as typeof formFilter & {
    time_grains?: string[];
  };
  const savedTimeGrains =
    filterToEdit?.time_grains ?? customizationToEdit?.time_grains;

  const handleModifyFilter = useCallback(() => {
    if (onModifyFilter) {
      onModifyFilter(filterId);
    }
  }, [onModifyFilter, filterId]);

  const dependencies: string[] =
    formFilter?.dependencies || filterToEdit?.cascadeParentIds || [];

  const nativeFilterAndCustomizationItems = getChartMetadataRegistry().items;
  const nativeFilterVizTypes = Object.entries(nativeFilterAndCustomizationItems)
    // @ts-expect-error
    .filter(([, { value }]) => value.behaviors?.includes(Behavior.NativeFilter))
    .map(([key]) => key as keyof typeof FILTER_SUPPORTED_TYPES);

  const chartCustomizationVizTypes = Object.entries(
    nativeFilterAndCustomizationItems,
  )
    // @ts-expect-error
    .filter(([, { value }]) =>
      value.behaviors?.includes(Behavior.ChartCustomization),
    )
    .map(([key]) => key as ChartCustomizationPlugins);

  const loadedDatasets = useSelector<RootState, DatasourcesState>(
    ({ datasources }) => datasources,
  );
  const loadedDatasourceValues = Object.values(loadedDatasets);
  const ordinaryDatasets = loadedDatasourceValues.filter(
    dataset =>
      (dataset.datasource_type || dataset.type) !== DatasourceType.SemanticView,
  );
  const hasSemanticDataset = loadedDatasourceValues.some(
    dataset =>
      (dataset.datasource_type || dataset.type) === DatasourceType.SemanticView,
  );

  const charts = useSelector<RootState, ChartsState>(({ charts }) => charts);

  const doLoadedDatasetsHaveTemporalColumns = useMemo(
    () =>
      Object.values(loadedDatasets).some(dataset =>
        hasTemporalColumns(dataset),
      ),
    [loadedDatasets],
  );

  // The datasource chosen in the form. Its type comes from the selected
  // value's own kind, so id and type are always read from the same value; the
  // hidden type field is the fallback for values that carry no kind.
  const formSelection: DatasourceBinding | undefined = formFilter?.dataset
    ?.value
    ? {
        id: formFilter.dataset.value,
        type:
          formFilter.dataset.kind === 'semantic_view'
            ? DatasourceType.SemanticView
            : formFilter.datasourceType || DatasourceType.Table,
      }
    : undefined;

  const showTimeRangePicker = useMemo(() => {
    // Dashboard datasources are keyed by uid (`<id>__<type>`); an id-only
    // lookup could find a same-numbered datasource of the other type.
    const currentDataset = formSelection
      ? loadedDatasets[
          displayControlBindingKey(formSelection.id, formSelection.type)
        ]
      : undefined;
    return shouldShowTimeRangePicker(currentDataset);
  }, [formSelection?.id, formSelection?.type, loadedDatasets]);

  const itemTypeField =
    formFilter?.filterType ||
    (isChartCustomization
      ? customizationToEdit?.filterType
      : filterToEdit?.filterType || 'filter_select');

  const scopedTimeRangeLimits = useScopedTimeRangeLimits(
    timeRangeLimits,
    formFilter?.scope ?? filterToEdit?.scope,
  );
  const limitsStatus = useFilterLimitsStatus({
    timeRangeLimits: scopedTimeRangeLimits,
    isChartCustomization,
    itemTypeField,
    defaultValue: formFilter?.defaultDataMask?.filterState?.value,
  });
  const {
    limitsFlag,
    limitsLoading,
    limitsFailed,
    optionQueryHeld,
    optionQueryHeldRef,
    defaultRequiredByLimits,
  } = limitsStatus;

  const hasDataset =
    // @ts-expect-error
    !!nativeFilterAndCustomizationItems[itemTypeField]?.value?.datasourceCount;

  // The Dynamic Group By customization lets builders curate which columns
  // viewers may group by via a column allowlist (stored in controlValues).
  const isDynamicGroupBy =
    isChartCustomization &&
    itemTypeField === ChartCustomizationPlugins.DynamicGroupBy;

  // Set when the bound datasource fails to load: the form stays unbound, with
  // an empty, usable datasource select, until the editor chooses a datasource.
  const [loadFailed, setLoadFailed] = useState(false);
  // The datasource select is memoized with its first-render props and ignores
  // later value changes; remounting it after a failure shows the cleared value.
  const [datasetSelectKey, setDatasetSelectKey] = useState(0);

  // Id and type always come from the same source: datasets and semantic views
  // have independent id sequences, so a type taken from elsewhere would bind a
  // different object.
  const resolveBinding = (): DatasourceBinding | undefined => {
    if (
      isDynamicGroupBy &&
      formSelection?.type === DatasourceType.SemanticView
    ) {
      return undefined;
    }
    if (formSelection) {
      return formSelection;
    }
    const savedTarget = isChartCustomization
      ? customizationToEdit?.targets?.[0]
      : filterToEdit?.targets?.[0];
    if (
      isDynamicGroupBy &&
      savedTarget?.datasourceType === DatasourceType.SemanticView
    ) {
      return undefined;
    }
    // Customizations treat a legacy `0` id as unresolved; filters accept any id.
    const savedId = isChartCustomization
      ? savedTarget?.datasetId || undefined
      : savedTarget?.datasetId;
    if (savedId != null) {
      // Targets saved before semantic views existed carry no type: they are
      // SQL datasets.
      return {
        id: savedId,
        type: savedTarget?.datasourceType || DatasourceType.Table,
      };
    }
    const defaultBinding = mostUsedDataset(loadedDatasets, charts);
    if (
      isDynamicGroupBy &&
      defaultBinding?.type === DatasourceType.SemanticView
    ) {
      const [dataset] = ordinaryDatasets;
      return dataset
        ? { id: dataset.id, type: DatasourceType.Table }
        : undefined;
    }
    return defaultBinding;
  };

  const effectiveBinding = loadFailed ? undefined : resolveBinding();
  const datasetId = effectiveBinding?.id;
  const datasourceType = effectiveBinding?.type ?? DatasourceType.Table;
  // The datasource select is memoized with its first-render props, so its
  // change handler reads the live binding here rather than a stale closure.
  const bindingRef = useRef({ datasetId, datasourceType });
  useEffect(() => {
    bindingRef.current = { datasetId, datasourceType };
  }, [datasetId, datasourceType]);

  const formChanged = useCallback(() => {
    form.setFields([
      {
        name: 'changed',
        value: true,
      },
    ]);
    handleModifyFilter();
  }, [form, handleModifyFilter]);

  const debouncedFormChanged = useCallback(
    debounce(formChanged, Constants.SLOW_DEBOUNCE),
    [],
  );

  const {
    controlItems = {},
    mainControlItems = {},
    defaultControlValues = {},
  } = formFilter
    ? getControlItemsMap({
        expanded,
        datasetId,
        datasourceType,
        disabled: false,
        forceUpdate,
        formChanged,
        form,
        filterId,
        filterType: itemTypeField,
        filterToEdit,
        customizationToEdit,
        formFilter,
        removed: isRemoved,
      })
    : {};
  const hasColumn = !!mainControlItems.groupby;

  const nativeFilterItem =
    nativeFilterAndCustomizationItems[itemTypeField] ?? {};
  // @ts-expect-error
  const enableNoResults = !!nativeFilterItem.value?.enableNoResults;

  const hasMetrics = hasColumn && !!metrics.length;

  const hasFilledDataset =
    !hasDataset || (datasetId && (formFilter?.column || !hasColumn));

  // Use itemTypeField, not formFilter?.filterType directly: the latter can
  // be undefined on the first render before the antd Form hydrates (see
  // itemTypeField's own fallback chain above), which would otherwise hide
  // this section and the cascade-dependency section for a filter type that
  // does support them.
  const hasAdditionalFilters =
    FILTERS_WITH_ADHOC_FILTERS.includes(itemTypeField);

  const canDependOnOtherFilters = filterSupportsDependencies(itemTypeField);

  const isDataDirty = formFilter?.isDataDirty ?? true;

  const setNativeFilterFieldValuesWrapper = (values: object) => {
    setNativeFilterFieldValues(form, filterId, values);
    setError(undefined);
    forceUpdate();
  };

  const setErrorWrapper = (error: ClientErrorObject) => {
    setNativeFilterFieldValues(form, filterId, {
      defaultValueQueriesData: null,
    });
    setError(error);
    forceUpdate();
  };

  // Calculates the dependencies default values to be used
  // to extract the available values to the filter
  let dependenciesDefaultValues = {};
  if (dependencies && dependencies.length > 0 && filters) {
    dependencies.forEach(dependency => {
      const extraFormData = filters[dependency]?.defaultDataMask?.extraFormData;
      dependenciesDefaultValues = mergeExtraFormData(
        dependenciesDefaultValues,
        extraFormData,
      );
    });
  }

  const dependenciesText = JSON.stringify(dependenciesDefaultValues);

  const refreshHandler = useCallback(
    (force = false) => {
      if (!hasDataset || !datasetId) {
        forceUpdate();
        return;
      }
      if (optionQueryHeldRef.current) {
        preview.wasHeld.current = true;
        forceUpdate();
        return;
      }
      const formData = getFormData({
        datasetId,
        datasourceType,
        dashboardId,
        groupby: formFilter?.column,
        ...formFilter,
        filterType: itemTypeField,
        ...(limitsFlag && filterToEdit ? { id: filterId } : {}),
      });
      formData.extra_form_data = dependenciesDefaultValues;
      const { signal, isStale } = preview.start();

      setNativeFilterFieldValuesWrapper({
        defaultValueQueriesData: null,
        isDataDirty: false,
      });
      // Manual semantic ranges need no provider bounds, including defaults.
      const query = isSemanticRange(formData)
        ? Promise.resolve([{ data: [{}] }])
        : requestChartDataResolved(
            {
              formData,
              force,
              requestParams: {
                async_mode_override: asyncModeOverride,
                ...(signal && { signal }),
              },
            },
            signal,
          );
      query
        .then(queriesResponse => {
          if (isStale()) {
            return;
          }
          preview.setNeedsSave(false);
          setNativeFilterFieldValuesWrapper({
            defaultValueQueriesData:
              queriesResponse as ChartDataResponseResult[],
          });
        })
        .catch((error: Response) => {
          getClientErrorObject(error).then(clientErrorObject => {
            if (isStale()) {
              return;
            }
            if (
              limitsFlag &&
              isUnboundedRangeError(clientErrorObject.errors?.[0])
            ) {
              preview.needsSaveError(clientErrorObject);
              return;
            }
            preview.setNeedsSave(false);
            setErrorWrapper(clientErrorObject);
          });
        });
    },
    [
      datasetId,
      datasourceType,
      itemTypeField,
      dashboardId,
      filterId,
      forceUpdate,
      form,
      formFilter,
      hasDataset,
      dependenciesText,
      limitsFlag,
      filterToEdit,
    ],
  );

  // TODO: refreshHandler changes itself because of the dependencies. Needs refactor.
  useEffect(() => {
    // With limits, a preview sent before the form has its type is never
    // exempt, so it waits for the full call below.
    if (limitsFlag) {
      if (!formFilter?.filterType) {
        return;
      }
      preview.fullPreviewSent.current = true;
    }
    refreshHandler();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dependenciesText]);

  usePreviewHoldEffects({
    preview,
    limitsFlag,
    optionQueryHeld,
    filterType: formFilter?.filterType,
    hasDataset,
    datasetId,
    refreshHandler,
    setError,
  });

  const newFormData = getFormData({
    datasetId,
    datasourceType,
    groupby: hasColumn ? formFilter?.column : undefined,
    ...formFilter,
  });

  newFormData.extra_form_data = dependenciesDefaultValues;
  if (isDynamicGroupBy) {
    // Lets the default-value picker offer only columns viewers can group by.
    newFormData.groupableColumns = (
      formFilter as Partial<ChartCustomizationsFormItem> | undefined
    )?.groupableColumns;
  }

  const selectionsReset =
    !!formFilter?.semantic_selection_version &&
    formFilter.semantic_selection_version !==
      (filterToEdit ?? customizationToEdit)?.targets?.[0]
        ?.semantic_selection_version;
  // A control must not be saved against a versioned semantic view without the
  // view's current selection version. This applies only when the editor
  // changed the control in this session: a new control, a changed type,
  // datasource or column, or a version that no longer matches the saved one (a
  // datasource change clears it, even if the editor then returns to the saved
  // binding). An untouched saved control is left to load as it always has, so
  // opening it never blocks unrelated saves.
  const initialTarget = (filterToEdit ?? customizationToEdit)?.targets?.[0];
  const bindingEdited =
    !initialTarget ||
    // A type change clears the column and starts new member selections.
    itemTypeField !== (filterToEdit ?? customizationToEdit)?.filterType ||
    initialTarget.datasetId !== datasetId ||
    (initialTarget.datasourceType || DatasourceType.Table) !== datasourceType ||
    // Only a different chosen column counts. The column select clears a saved
    // column the view no longer offers; an empty column is not a new selection
    // (and a control that needs one is held by its required rule).
    (formFilter?.column != null &&
      formFilter.column !== initialTarget.column?.name) ||
    (formFilter?.semantic_selection_version ?? undefined) !==
      (initialTarget.semantic_selection_version ?? undefined);
  const selectionVersionStale =
    !!datasetDetails?.semantic_selection_version &&
    formFilter?.semantic_selection_version !==
      datasetDetails.semantic_selection_version;
  // Until the view's structure loads, its version is unknown, so an edited
  // binding waits rather than saving without one.
  const selectionVersionBlocksSave =
    !isRemoved &&
    hasDataset &&
    datasourceType === DatasourceType.SemanticView &&
    bindingEdited &&
    (!datasetDetails || selectionVersionStale);
  // A save attempt leaves the rejection on the hidden field, and the modal keeps
  // Save disabled while any field of this control has an error. Once Start, a
  // datasource change or the saved column lifts the block, clear that error and
  // re-enable Save unless another field of this control still has one.
  useEffect(() => {
    const versionPath: ['filters', string, 'semantic_selection_version'] = [
      'filters',
      filterId,
      'semantic_selection_version',
    ];
    if (selectionVersionBlocksSave || !form.getFieldError(versionPath).length) {
      return;
    }
    form.setFields([{ name: versionPath, errors: [] }]);
    const otherErrors = form
      .getFieldsError()
      .some(field => field.name[1] === filterId && field.errors.length > 0);
    if (!otherErrors) {
      setErroredFilters(prev => prev.filter(id => id !== filterId));
    }
  }, [selectionVersionBlocksSave, filterId, form, setErroredFilters]);

  const [hasDefaultValue, isRequired, defaultValueTooltip, setHasDefaultValue] =
    useDefaultValue(
      formFilter,
      selectionsReset ? undefined : filterToEdit,
      selectionsReset ? undefined : customizationToEdit,
      defaultRequiredByLimits,
    );

  const {
    defaultCheck,
    defaultValueMessage,
    defaultValueHelp,
    pickerLimits,
    rejectLimitsFailed,
    validateDefaultTimeRange,
  } = useDefaultTimeRangeCheck({
    status: limitsStatus,
    form,
    filterId,
    setErroredFilters,
  });
  if (pickerLimits) {
    newFormData.timeRangeLimits = pickerLimits;
  }
  const {
    preFilterPickerLimits,
    preFilterTimeRangeHelp,
    validatePreFilterTimeRange,
  } = usePreFilterTimeRangeCheck({
    status: limitsStatus,
    form,
    filterId,
    datasetId,
    datasourceType,
  });

  const showDataset =
    !datasetId || datasetDetails || formFilter?.dataset?.label;

  const updateFormValues = useCallback(
    (values: Record<string, unknown>, triggerFormChange = true) => {
      setNativeFilterFieldValues(form, filterId, values);
      if (triggerFormChange) formChanged();
    },
    [filterId, form, formChanged],
  );

  // The datasource the allowlist in the form was chosen for. Starts as the
  // saved control's datasource (undefined for a new control) and follows the
  // columns ColumnSelect loads. It lets seeding detect a dataset change on its
  // own instead of relying on the dataset picker's reset, which is skipped when
  // the builder switches back to the dataset they started with.
  const allowlistDatasourceKey = useRef<string | undefined>(
    customizationToEdit?.targets?.[0]?.datasetId != null
      ? getDatasourceKey(
          customizationToEdit.targets[0].datasetId,
          customizationToEdit.targets[0].datasourceType,
        )
      : undefined,
  );

  // Seed a Dynamic Group By control's allowlist with every groupable column so
  // it defaults to "all selected" (builders can then deselect to restrict).
  // Seeds when no allowlist is set yet (a freshly created control, or a legacy
  // control that never stored one) and whenever columns load for a different
  // datasource than the allowlist was chosen for, because column names are
  // dataset-specific. An existing selection for the same datasource, including
  // a deliberately narrowed or emptied one, is never overwritten. The column
  // names come from the same source that populates the multi-select options,
  // so the default matches exactly what the builder can choose from.
  //
  // The full groupable set is also recorded in the form-only
  // `groupableColumns` field. On save, an allowlist that still selects every
  // groupable column collapses back to unset (see
  // collapseFullColumnsAllowlist), so the seed never freezes a snapshot of
  // the dataset's columns into the saved config.
  const seedGroupByAllowlist = useCallback(
    (columnNames: string[], datasourceKey: string) => {
      if (!isDynamicGroupBy) {
        return;
      }
      const datasourceChanged =
        allowlistDatasourceKey.current !== undefined &&
        allowlistDatasourceKey.current !== datasourceKey;
      allowlistDatasourceKey.current = datasourceKey;
      const currentControlValues =
        form.getFieldValue(['filters', filterId, 'controlValues']) || {};
      const shouldSeed =
        columnNames.length > 0 &&
        (datasourceChanged ||
          currentControlValues.columnsAllowlist === undefined);
      setNativeFilterFieldValues(form, filterId, {
        groupableColumns: columnNames,
        ...(shouldSeed
          ? {
              controlValues: {
                ...currentControlValues,
                columnsAllowlist: columnNames,
              },
            }
          : {}),
      });
      forceUpdate();
    },
    [isDynamicGroupBy, form, filterId, forceUpdate],
  );

  // Allowlisted columns the loaded dataset can no longer offer (dropped, or no
  // longer groupable). Viewers never see them, so the builder is warned.
  const groupableColumns = (
    formFilter as Partial<ChartCustomizationsFormItem> | undefined
  )?.groupableColumns;
  const unavailableAllowlistColumns =
    isDynamicGroupBy && groupableColumns?.length
      ? ensureIsArray<string>(
          formFilter?.controlValues?.columnsAllowlist,
        ).filter(column => !groupableColumns.includes(column))
      : [];

  const hasPreFilter =
    !!formFilter?.adhoc_filters?.length ||
    !!formFilter?.time_range ||
    (!selectionsReset &&
      (!!filterToEdit?.adhoc_filters?.length || !!filterToEdit?.time_range));

  const hasTimeGrainPreFilter = !!(
    formFilterWithTimeGrains?.time_grains?.length ||
    (!selectionsReset && savedTimeGrains?.length)
  );

  const hasEnableSingleValue =
    formFilter?.controlValues?.enableSingleValue !== undefined ||
    filterToEdit?.controlValues?.enableSingleValue !== undefined;

  let enableSingleValue = filterToEdit?.controlValues?.enableSingleValue;
  if (formFilter?.controlValues?.enableSingleMaxValue !== undefined) {
    ({ enableSingleValue } = formFilter.controlValues);
  }

  const hasSorting =
    typeof formFilter?.controlValues?.sortAscending === 'boolean' ||
    typeof filterToEdit?.controlValues?.sortAscending === 'boolean' ||
    typeof customizationToEdit?.controlValues?.sortAscending === 'boolean';

  let sort =
    filterToEdit?.controlValues?.sortAscending ??
    customizationToEdit?.controlValues?.sortAscending;
  if (typeof formFilter?.controlValues?.sortAscending === 'boolean') {
    sort = formFilter.controlValues.sortAscending;
  }

  const showDefaultValue = isChartCustomization
    ? !hasDataset || !isDataDirty
    : !hasDataset ||
      (!isDataDirty && hasFilledDataset) ||
      !mainControlItems.groupby;

  const onSortChanged = (value: boolean | undefined) => {
    const previous = form.getFieldValue('filters')?.[filterId].controlValues;
    setNativeFilterFieldValues(form, filterId, {
      controlValues: {
        ...previous,
        sortAscending: value,
      },
    });
    forceUpdate();
  };

  const onEnableSingleValueChanged = (value: SingleValueType | undefined) => {
    const previous = form.getFieldValue('filters')?.[filterId].controlValues;
    setNativeFilterFieldValues(form, filterId, {
      controlValues: {
        ...previous,
        enableSingleValue: value,
      },
    });
    forceUpdate();
  };

  const currentOperatorType: SelectFilterOperatorType =
    formFilter?.controlValues?.operatorType ??
    filterToEdit?.controlValues?.operatorType ??
    SelectFilterOperatorType.Exact;

  const currentDisplayFormat: string | undefined =
    formFilter?.controlValues?.displayFormat ??
    filterToEdit?.controlValues?.displayFormat;

  const selectedColumnIsString = useMemo(() => {
    const columnName = formFilter?.column;
    if (!columnName || !datasetDetails?.columns) return true;
    const colMeta = datasetDetails.columns.find(
      (c: { column_name: string }) => c.column_name === columnName,
    );
    if (!colMeta) return true;
    return colMeta.type_generic === GenericDataType.String;
  }, [formFilter?.column, datasetDetails?.columns]);

  const onOperatorTypeChanged = (value: SelectFilterOperatorType) => {
    const previous = form.getFieldValue('filters')?.[filterId].controlValues;
    setNativeFilterFieldValues(form, filterId, {
      controlValues: {
        ...previous,
        operatorType: value,
      },
      defaultDataMask: null,
    });
    formChanged();
    forceUpdate();
  };

  const onDisplayFormatChanged = (value?: string) => {
    const previous = form.getFieldValue('filters')?.[filterId].controlValues;
    setNativeFilterFieldValues(form, filterId, {
      controlValues: {
        ...previous,
        displayFormat: value || undefined,
      },
    });
    formChanged();
    forceUpdate();
  };

  const prevColumnRef = useRef(formFilter?.column);
  const datasetLoaded = !!datasetDetails?.columns;
  useEffect(() => {
    const columnChanged = prevColumnRef.current !== formFilter?.column;
    if (
      (columnChanged || datasetLoaded) &&
      !selectedColumnIsString &&
      currentOperatorType !== SelectFilterOperatorType.Exact
    ) {
      onOperatorTypeChanged(SelectFilterOperatorType.Exact);
    }
    prevColumnRef.current = formFilter?.column;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [formFilter?.column, selectedColumnIsString, datasetLoaded]);

  const validatePreFilter = () =>
    setTimeout(
      () =>
        form.validateFields([
          ['filters', filterId, 'adhoc_filters'],
          ['filters', filterId, 'time_range'],
        ]),
      0,
    );

  const hasTimeRange =
    formFilter?.time_range && formFilter.time_range !== 'No filter';

  const hasAdhoc = formFilter?.adhoc_filters?.length > 0;

  const defaultToFirstItem = formFilter?.controlValues?.defaultToFirstItem;

  const initialDefaultValue =
    !selectionsReset &&
    itemTypeField ===
      (isChartCustomization
        ? customizationToEdit?.filterType
        : filterToEdit?.filterType)
      ? isChartCustomization
        ? customizationToEdit?.defaultDataMask
        : filterToEdit?.defaultDataMask
      : null;

  const preFilterValidator = () => {
    if (hasTimeRange || hasAdhoc) {
      return Promise.resolve();
    }
    return Promise.reject(new Error(t('Pre-filter is required')));
  };

  const availableFilters = useMemo(
    () => getAvailableFilters(filterId),
    [getAvailableFilters, filterId, filters],
  );
  const hasAvailableFilters = availableFilters.length > 0;
  const hasTimeDependency = availableFilters
    .filter(filter => filter.type === 'filter_time')
    .some(filter => dependencies?.includes(filter.value));

  const extensionsRegistry = getExtensionsRegistry();

  const DateFilterControlExtension = extensionsRegistry.get(
    'filter.dateFilterControl',
  );

  const DateFilterComponent = DateFilterControlExtension ?? DateFilterControl;

  useEffect(() => {
    if (!datasetId) {
      return undefined;
    }
    // Responses for a binding that is no longer current are ignored, so a
    // slow load can never describe a different datasource.
    let current = true;
    // Until this binding loads, the previous datasource's details must not
    // describe it.
    setDatasetDetails(undefined);
    setMetrics([]);
    const keepTypeInStep = () => {
      // The hidden type field registers once; keep it in step with the
      // binding that loaded so saves and default-value queries carry it.
      if (
        form.getFieldValue(['filters', filterId, 'datasourceType']) !==
        datasourceType
      ) {
        setNativeFilterFieldValues(form, filterId, { datasourceType });
      }
    };
    const handleLoadFailure = async (
      error: Parameters<typeof getClientErrorObject>[0],
    ) => {
      const message = selectClientErrorMessage(
        await getClientErrorObject(error),
        t('An error has occurred'),
        { 403: t('You do not have permission to edit this dashboard') },
      );
      if (!current) return;
      // Matches the column select's message, so one failure shows one toast.
      addDangerToast(message, { noDuplicate: true });
      setDatasetDetails(undefined);
      setMetrics([]);
      setNativeFilterFieldValues(form, filterId, {
        dataset: undefined,
        datasetInfo: undefined,
      });
      setLoadFailed(true);
      setDatasetSelectKey(key => key + 1);
    };
    if (datasourceType === DatasourceType.SemanticView) {
      fetchSemanticViewStructure(datasetId)
        .then(
          ({
            name: svName,
            dimensions,
            metrics: svMetrics,
            semantic_selection_version,
          }) => {
            if (!current) return;
            const fields: Partial<ChartCustomizationsFormItem> | undefined =
              form.getFieldValue(['filters', filterId]);
            // Only a new, selection-free control can adopt the loaded format.
            // Saved controls and selections carried from another datasource
            // still require the explicit reset/reselection path.
            if (
              !filterToEdit &&
              !customizationToEdit &&
              semantic_selection_version &&
              !fields?.semantic_selection_version &&
              !fields?.column &&
              !fields?.adhoc_filters?.length &&
              !fields?.granularity_sqla &&
              !fields?.time_grains?.length &&
              !fields?.sortMetric &&
              !fields?.controlValues?.sortMetric &&
              !fields?.dependencies?.length &&
              fields?.defaultValue == null &&
              !Object.keys(fields?.defaultDataMask ?? {}).length
            ) {
              setNativeFilterFieldValues(form, filterId, {
                semantic_selection_version,
              });
            }
            const columns = semanticViewDimensionsToColumns(dimensions);
            // The /structure wire carries no metric uuid, and this state's
            // consumers key on metric_name/verbose_name without reading
            // uuid — so the cast is narrowed to exactly that one absent
            // property; every other field stays compiler-checked.
            const mappedMetrics = svMetrics.map(
              (m: { name: string; definition: string }) => ({
                metric_name: m.name,
                expression: m.definition,
              }),
            ) as Omit<Metric, 'uuid'>[] as Metric[];
            setMetrics(mappedMetrics);
            setDatasetDetails({
              semantic_selection_version,
              columns,
              metrics: mappedMetrics,
              datasource_type: DatasourceType.SemanticView,
              type: DatasourceType.SemanticView,
              filter_select: true,
              filter_select_enabled: true,
              time_grain_sqla: [],
              main_dttm_col: null,
              id: datasetId,
              table_name: svName,
            });
            keepTypeInStep();
          },
        )
        .catch(handleLoadFailure);
    } else {
      const endpoint = `/api/v1/dataset/${datasetId}?q=${rison.encode({
        columns: [
          'columns.column_name',
          'columns.expression',
          'columns.filterable',
          'columns.is_dttm',
          'columns.type',
          'columns.type_generic',
          'columns.verbose_name',
          'database.id',
          'database.database_name',
          'datasource_type',
          'filter_select_enabled',
          'id',
          'is_sqllab_view',
          'main_dttm_col',
          'metrics.metric_name',
          'metrics.verbose_name',
          'partition_filter_mapping',
          'schema',
          'sql',
          'table_name',
          'time_grain_sqla',
        ],
      })}`;
      // Not `cachedSupersetGet`: its cache never expires, and this response
      // carries the partition mapping's verdict, which changes without the
      // dataset changing -- a cached copy kept offering the default time range
      // for a transform the engine had since refused.
      SupersetClient.get({ endpoint })
        .then((response: JsonResponse) => {
          if (!current) return;
          setMetrics(response.json?.result?.metrics);
          const dataset = response.json?.result;
          // modify the response to fit structure expected by AdhocFilterControl
          dataset.type = dataset.datasource_type;
          dataset.filter_select = true;
          setDatasetDetails(dataset);
          keepTypeInStep();
        })
        .catch(handleLoadFailure);
    }
    return () => {
      current = false;
    };
  }, [datasetId, datasourceType]);

  // A partition-mapped dataset can be large enough that listing a filter's
  // values without a time range -- a scan of every partition -- times out, so
  // a new filter starts with a time range on the mapped column, which is
  // mirrored onto the partition column (see `partitionedTimeRangeColumn` for
  // when). Applied once per dataset, so an owner who clears it is not
  // overruled.
  const partitionDefaultAppliedFor = useRef<number | undefined>();
  const [partitionTimeRangeDefaulted, setPartitionTimeRangeDefaulted] =
    useState(false);
  useEffect(() => {
    const mappedColumn = partitionedTimeRangeColumn(datasetDetails);
    if (
      filterToEdit ||
      isChartCustomization ||
      !hasAdditionalFilters ||
      !datasetId ||
      !mappedColumn ||
      partitionDefaultAppliedFor.current === datasetId ||
      formFilter?.time_range ||
      formFilter?.granularity_sqla ||
      formFilter?.adhoc_filters?.length
    ) {
      return;
    }
    partitionDefaultAppliedFor.current = datasetId;
    setNativeFilterFieldValues(form, filterId, {
      preFilter: true,
      time_range: PARTITIONED_DATASET_DEFAULT_TIME_RANGE,
      granularity_sqla: mappedColumn,
    });
    setPartitionTimeRangeDefaulted(true);
    forceUpdate();
    formChanged();
  }, [datasetDetails]);

  useImperativeHandle(ref, () => ({
    changeTab(tab: 'configuration' | 'scoping') {
      setActiveTabKey(tab);
    },
  }));

  useBackendFormUpdate(form, filterId);

  useEffect(() => {
    const shouldRefresh = isChartCustomization
      ? hasDataset && hasDefaultValue && isDataDirty
      : hasDataset && hasFilledDataset && hasDefaultValue && isDataDirty;

    if (shouldRefresh) {
      refreshHandler();
    }
  }, [
    hasDataset,
    hasFilledDataset,
    hasDefaultValue,
    isDataDirty,
    refreshHandler,
    showDataset,
    isChartCustomization,
  ]);

  const initiallyExcludedCharts = useMemo(() => {
    const excluded: number[] = [];
    if (formFilter?.dataset?.value === undefined) {
      return [];
    }

    Object.values(charts).forEach((chart: Chart) => {
      const chartDatasetUid = chart.form_data?.datasource;
      if (chartDatasetUid === undefined) {
        return;
      }

      const matchesFilterDatasource = doesChartMatchFilterDatasource(
        chartDatasetUid,
        loadedDatasets,
        formFilter.dataset.value,
        formSelection?.type,
      );

      if (!matchesFilterDatasource) {
        excluded.push(chart.id);
      }
    });
    return excluded;
  }, [
    JSON.stringify(Object.values(charts).map(chart => chart.id)),
    formFilter?.dataset?.value,
    formSelection?.type,
    JSON.stringify(loadedDatasets),
  ]);

  useEffect(() => {
    // just removed, saving current form items for eventual undo
    if (isRemoved) {
      setUndoFormValues(formValues);
    }
  }, [isRemoved]);

  useEffect(() => {
    // the filter was just restored after undo
    if (undoFormValues && !isRemoved) {
      setNativeFilterFieldValues(form, filterId, undoFormValues);
      setUndoFormValues(null);
    }
  }, [formValues, filterId, form, isRemoved, undoFormValues]);

  const showPreviewAlert =
    preview.needsSave &&
    (!hasDefaultValue ||
      isValidFilterValue(
        formFilter?.defaultDataMask?.filterState?.value,
        formFilter?.filterType === 'filter_range',
      ));
  const slotError = showPreviewAlert ? undefined : error;

  if (isRemoved) {
    return <RemovedFilter onClick={() => restoreFilter(filterId)} />;
  }

  const timeColumn = (
    <StyledRowFormItem
      expanded={expanded}
      name={['filters', filterId, 'granularity_sqla']}
      label={
        <>
          <StyledLabel>{t('Time column')}</StyledLabel>&nbsp;
          <InfoTooltip
            placement="top"
            tooltip={
              hasTimeDependency
                ? t('Time column to apply dependent temporal filter to')
                : t('Time column to apply time range to')
            }
          />
        </>
      }
      initialValue={filterToEdit?.granularity_sqla}
    >
      <ColumnSelect
        allowClear
        form={form}
        formField="granularity_sqla"
        filterId={filterId}
        filterValues={(column: Column) => !!column.is_dttm}
        datasetId={datasetId}
        datasourceType={datasourceType}
        onChange={column => {
          // We need reset default value when column changed
          setNativeFilterFieldValues(form, filterId, {
            granularity_sqla: column,
          });
          forceUpdate();
          formChanged();
        }}
      />
    </StyledRowFormItem>
  );
  return (
    <Tabs
      allowOverflow={false}
      contentHeight={`calc(100vh - ${theme.sizeUnit * 55}px)`}
      contentPadding={css`
        padding-top: ${theme.sizeUnit * 4}px;
      `}
      activeKey={activeTabKey}
      onChange={activeKey => setActiveTabKey(activeKey)}
      items={[
        {
          key: FilterTabs.configuration.key,
          label: FilterTabs.configuration.name,
          forceRender: true,
          children: (
            <>
              <FormItem
                hidden
                name={['filters', filterId, 'semantic_selection_version']}
                rules={[
                  {
                    validator: () =>
                      selectionVersionBlocksSave
                        ? Promise.reject(
                            new Error(
                              t('Choose current semantic filter fields'),
                            ),
                          )
                        : Promise.resolve(),
                  },
                ]}
                initialValue={
                  (filterToEdit ?? customizationToEdit)?.targets?.[0]
                    ?.semantic_selection_version
                }
              />
              {selectionVersionStale && (
                <Alert
                  type="warning"
                  styles={{
                    root: { flexWrap: 'wrap', rowGap: theme.sizeUnit * 2 },
                    section: { flex: '1 1 0%', minWidth: 0 },
                    actions: {
                      marginInlineStart: 0,
                      minWidth: 0,
                      maxWidth: '100%',
                      flexBasis: '100%',
                      order: 1,
                    },
                  }}
                  message={t('Choose current semantic filter fields')}
                  description={
                    <>
                      {selectionVersionBlocksSave && (
                        <>
                          {t(
                            'This filter cannot be saved until you start field selection.',
                          )}{' '}
                        </>
                      )}
                      {t(
                        'Start field selection using current member IDs. This clears any existing field selections, pre-filters, sorting, defaults and dependencies. Saved display titles cannot be recovered automatically.',
                      )}
                    </>
                  }
                  action={
                    <StartFieldSelectionButton
                      onClick={() => {
                        setNativeFilterFieldValues(form, filterId, {
                          semantic_selection_version:
                            datasetDetails.semantic_selection_version,
                          column: undefined,
                          adhoc_filters: [],
                          time_range: undefined,
                          time_grains: [],
                          preFilter: false,
                          preFilterTimegrain: false,
                          granularity_sqla: undefined,
                          sortMetric: null,
                          defaultDataMask: {},
                          dependencies: [],
                          defaultValue: undefined,
                          // Plugin defaults, not blanks, for the mounted controls.
                          controlValues: defaultControlValues,
                        });
                        setHasDefaultValue(false);
                        forceUpdate();
                        formChanged();
                      }}
                    >
                      {t('Start field selection')}
                    </StartFieldSelectionButton>
                  }
                />
              )}
              <StyledSettings>
                <StyledContainer>
                  <StyledFormItem
                    expanded={expanded}
                    name={['filters', filterId, 'name']}
                    label={
                      <StyledLabel>
                        {isChartCustomization
                          ? t('Display control name')
                          : t('Filter name')}
                      </StyledLabel>
                    }
                    initialValue={
                      isChartCustomization
                        ? customizationToEdit?.name
                        : filterToEdit?.name
                    }
                    rules={[
                      { required: !isRemoved, message: t('Name is required') },
                    ]}
                  >
                    <Input
                      {...getFiltersConfigModalTestId('name-input')}
                      onChange={debouncedFormChanged}
                    />
                  </StyledFormItem>
                  {isChartCustomization ? (
                    <StyledFormItem
                      expanded={expanded}
                      name={['filters', filterId, 'filterType']}
                      rules={[
                        {
                          required: !isRemoved,
                          message: t('Type is required'),
                        },
                      ]}
                      initialValue={customizationToEdit?.filterType}
                      label={
                        <StyledLabel>{t('Display control type')}</StyledLabel>
                      }
                    >
                      <Select
                        ariaLabel={t('Customization type')}
                        options={chartCustomizationVizTypes
                          .filter(
                            pluginKey =>
                              ordinaryDatasets.length > 0 ||
                              !hasSemanticDataset ||
                              customizationToEdit?.filterType === pluginKey ||
                              pluginKey !==
                                ChartCustomizationPlugins.DynamicGroupBy,
                          )
                          .map(pluginKey => {
                            const item =
                              nativeFilterAndCustomizationItems[pluginKey];
                            const name =
                              item && 'value' in item
                                ? item.value.name
                                : undefined;
                            return {
                              value: pluginKey,
                              label: name || pluginKey,
                            };
                          })}
                        optionRender={renderCustomizationTypeOption}
                        onChange={value => {
                          setNativeFilterFieldValues(form, filterId, {
                            filterType: value,
                            controlValues: {},
                            defaultDataMask: null,
                            column: null,
                            ...(value ===
                              ChartCustomizationPlugins.DynamicGroupBy &&
                            datasourceType === DatasourceType.SemanticView
                              ? {
                                  dataset: undefined,
                                  datasetInfo: undefined,
                                  datasourceType: undefined,
                                }
                              : {}),
                          });
                          if (
                            value ===
                              ChartCustomizationPlugins.DynamicGroupBy &&
                            datasourceType === DatasourceType.SemanticView
                          ) {
                            setDatasetDetails(undefined);
                          }
                          forceUpdate();
                          formChanged();
                        }}
                      />
                    </StyledFormItem>
                  ) : (
                    <StyledFormItem
                      expanded={expanded}
                      name={['filters', filterId, 'filterType']}
                      rules={[
                        {
                          required: !isRemoved,
                          message: t('Name is required'),
                        },
                      ]}
                      initialValue={filterToEdit?.filterType || 'filter_select'}
                      label={<StyledLabel>{t('Filter Type')}</StyledLabel>}
                      {...getFiltersConfigModalTestId('filter-type')}
                    >
                      <Select
                        ariaLabel={t('Filter type')}
                        options={nativeFilterVizTypes.map(filterType => {
                          const name =
                            // @ts-expect-error
                            nativeFilterAndCustomizationItems[filterType]?.value
                              .name;
                          const mappedName = name
                            ? FILTER_TYPE_NAME_MAPPING[name]
                            : undefined;
                          const isDisabled =
                            FILTER_SUPPORTED_TYPES[filterType]?.length === 1 &&
                            FILTER_SUPPORTED_TYPES[filterType]?.includes(
                              GenericDataType.Temporal,
                            ) &&
                            !doLoadedDatasetsHaveTemporalColumns;
                          return {
                            value: filterType,
                            label: isDisabled ? (
                              <Tooltip
                                title={t(
                                  'Datasets do not contain a temporal column',
                                )}
                              >
                                {mappedName || name}
                              </Tooltip>
                            ) : (
                              mappedName || name
                            ),
                            disabled: isDisabled,
                          };
                        })}
                        optionRender={renderFilterTypeOption}
                        onChange={value => {
                          setNativeFilterFieldValues(form, filterId, {
                            filterType: value,
                            defaultDataMask: null,
                            column: null,
                          });
                          if (limitsFlag) {
                            preview.reset();
                          }
                          forceUpdate();
                          formChanged();
                        }}
                      />
                    </StyledFormItem>
                  )}
                </StyledContainer>
                {formFilter?.filterType === 'filter_time' && (
                  <FilterTypeInfo expanded={expanded}>
                    {t(`Dashboard time range filters apply to temporal columns defined in
          the filter section of each chart. Add temporal columns to the chart
          filters to have this dashboard filter impact those charts.`)}
                  </FilterTypeInfo>
                )}
                {formFilter?.filterType === 'filter_time' &&
                  limitsStatus.checkDefaultTimeRange &&
                  defaultCheck?.status === 'checked' && (
                    <StyledRowContainer vertical>
                      <DefaultLimitsAlert
                        check={defaultCheck}
                        onEditProperties={timeRangeLimits?.editProperties}
                      />
                    </StyledRowContainer>
                  )}
                {((formFilter?.filterType === 'filter_time' && limitsFailed) ||
                  optionQueryHeld) && (
                  <FilterTypeInfo expanded={expanded}>
                    <LimitsUnavailableAlert onRetry={timeRangeLimits?.retry} />
                  </FilterTypeInfo>
                )}
                {hasDataset && (
                  <StyledRowContainer justify="space-between">
                    {showDataset ? (
                      <StyledFormItem
                        key={`${datasetSelectKey}-${isDynamicGroupBy}`}
                        expanded={expanded}
                        name={['filters', filterId, 'dataset']}
                        label={<StyledLabel>{datasetLabel()}</StyledLabel>}
                        initialValue={
                          datasetDetails
                            ? {
                                label: datasetDetails.database
                                  ? DatasetSelectLabel({
                                      id: datasetDetails.id,
                                      table_name: datasetDetails.table_name,
                                      schema: datasetDetails.schema,
                                      database: {
                                        database_name:
                                          datasetDetails.database.database_name,
                                      },
                                    })
                                  : (datasetDetails.table_name ??
                                    datasetDetails.id),
                                value: datasetDetails.id,
                                kind:
                                  datasourceType === DatasourceType.SemanticView
                                    ? 'semantic_view'
                                    : undefined,
                              }
                            : undefined
                        }
                        rules={[
                          {
                            required: !isRemoved,
                            message:
                              datasetLabel() === t('Datasource')
                                ? t('Datasource is required')
                                : t('Dataset is required'),
                          },
                        ]}
                        {...getFiltersConfigModalTestId('datasource-input')}
                      >
                        <DatasetSelect
                          excludeSemanticViews={isDynamicGroupBy}
                          onChange={(value: {
                            label: string | React.ReactNode;
                            value: number;
                            kind?: string;
                          }) => {
                            const newDatasourceType =
                              value.kind === 'semantic_view'
                                ? DatasourceType.SemanticView
                                : DatasourceType.Table;
                            if (
                              value.value !== bindingRef.current.datasetId ||
                              newDatasourceType !==
                                bindingRef.current.datasourceType
                            ) {
                              // An explicit choice retries a datasource
                              // whose earlier load failed.
                              setLoadFailed(false);
                              setNativeFilterFieldValues(form, filterId, {
                                dataset: value,
                                datasetInfo: value,
                                datasourceType: newDatasourceType,
                                defaultDataMask: null,
                                column: null,
                                semantic_selection_version: undefined,
                                // Columns are dataset-specific, so clear the
                                // Group By allowlist when the dataset changes to
                                // avoid stale entries. Clearing it to undefined
                                // lets seedGroupByAllowlist re-seed the default
                                // (all groupable columns) once the new dataset's
                                // columns load.
                                ...(isDynamicGroupBy
                                  ? {
                                      controlValues: {
                                        ...formFilter?.controlValues,
                                        columnsAllowlist: undefined,
                                      },
                                      groupableColumns: undefined,
                                    }
                                  : {}),
                              });
                              if (limitsFlag) {
                                preview.reset();
                              }
                            }
                            forceUpdate();
                            formChanged();
                          }}
                        />
                      </StyledFormItem>
                    ) : (
                      <StyledFormItem
                        expanded={expanded}
                        label={<StyledLabel>{datasetLabel()}</StyledLabel>}
                      >
                        <Loading position="inline-centered" />
                      </StyledFormItem>
                    )}
                    {hasDataset &&
                      !isChartCustomization &&
                      Object.keys(mainControlItems).map(
                        key => mainControlItems[key].element,
                      )}
                  </StyledRowContainer>
                )}
                <Collapse
                  modalMode
                  defaultActiveKey={activeFilterPanelKeys}
                  onChange={key => {
                    handleActiveFilterPanelChange(key);
                  }}
                  expandIconPosition="end"
                  key={`native-filter-config-${filterId}`}
                  items={[
                    ...(itemTypeField !== 'filter_time'
                      ? [
                          {
                            key: `${filterId}-${FilterPanels.configuration.key}`,
                            forceRender: true,
                            label: isChartCustomization
                              ? CustomizationPanels.configuration.name
                              : FilterPanels.configuration.name,
                            children: (
                              <>
                                {isDynamicGroupBy &&
                                  hasDataset &&
                                  showDataset && (
                                    <>
                                      {/* Registers the form-only groupableColumns
                                        field so validateFields returns it to the
                                        save transform. */}
                                      <FormItem
                                        hidden
                                        name={[
                                          'filters',
                                          filterId,
                                          'groupableColumns',
                                        ]}
                                      />
                                      <StyledRowFormItem
                                        expanded={expanded}
                                        name={[
                                          'filters',
                                          filterId,
                                          'controlValues',
                                          'columnsAllowlist',
                                        ]}
                                        initialValue={
                                          customizationToEdit?.controlValues
                                            ?.columnsAllowlist
                                        }
                                        label={
                                          <>
                                            <StyledLabel>
                                              {t('Groupable columns')}
                                            </StyledLabel>
                                            &nbsp;
                                            <InfoTooltip
                                              placement="top"
                                              tooltip={t(
                                                'Columns viewers can choose to group charts by.',
                                              )}
                                            />
                                          </>
                                        }
                                        extra={t(
                                          'Leave empty, or keep every column selected, to let viewers group by any groupable column, including columns added to the dataset later.',
                                        )}
                                        validateStatus={
                                          unavailableAllowlistColumns.length
                                            ? 'warning'
                                            : undefined
                                        }
                                        help={
                                          unavailableAllowlistColumns.length
                                            ? t(
                                                'Not in this dataset, so viewers will not see: %s',
                                                unavailableAllowlistColumns.join(
                                                  ', ',
                                                ),
                                              )
                                            : undefined
                                        }
                                        data-test="groupby-columns-allowlist"
                                      >
                                        <ColumnSelect
                                          mode="multiple"
                                          allowClear
                                          form={form}
                                          filterId={filterId}
                                          datasetId={datasetId}
                                          datasourceType={datasourceType}
                                          // Match the viewer, which offers every
                                          // column not explicitly marked
                                          // non-filterable (filterable can be
                                          // null for legacy columns).
                                          filterValues={(column: Column) =>
                                            column?.filterable !== false
                                          }
                                          onColumnsLoaded={seedGroupByAllowlist}
                                          showVerboseNames
                                          placeholder={t(
                                            'All groupable columns',
                                          )}
                                          onChange={() => {
                                            forceUpdate();
                                            formChanged();
                                          }}
                                        />
                                      </StyledRowFormItem>
                                    </>
                                  )}
                                {canDependOnOtherFilters &&
                                  (hasAvailableFilters ||
                                    dependencies.length > 0) && (
                                    <StyledRowFormItem
                                      expanded={expanded}
                                      name={[
                                        'filters',
                                        filterId,
                                        'dependencies',
                                      ]}
                                      initialValue={dependencies}
                                    >
                                      <DependencyList
                                        availableFilters={availableFilters}
                                        dependencies={dependencies}
                                        onDependenciesChange={dependencies => {
                                          setNativeFilterFieldValues(
                                            form,
                                            filterId,
                                            {
                                              dependencies,
                                            },
                                          );
                                          forceUpdate();
                                          validateDependencies();
                                          formChanged();
                                        }}
                                        getDependencySuggestion={() =>
                                          getDependencySuggestion(filterId)
                                        }
                                      >
                                        {hasTimeDependency
                                          ? timeColumn
                                          : undefined}
                                      </DependencyList>
                                    </StyledRowFormItem>
                                  )}
                                {hasDataset && hasAdditionalFilters && (
                                  <FormItem
                                    name={['filters', filterId, 'preFilter']}
                                  >
                                    <CollapsibleControl
                                      key={`pre-filter-${selectionsReset}-${partitionTimeRangeDefaulted}`}
                                      initialValue={hasPreFilter}
                                      title={t('Pre-filter available values')}
                                      tooltip={t(`Add filter clauses to control the filter's source query,
                    though only in the context of the autocomplete i.e., these conditions
                    do not impact how the filter is applied to the dashboard. This is useful
                    when you want to improve the query's performance by only scanning a subset
                    of the underlying data or limit the available values displayed in the filter.`)}
                                      onChange={checked => {
                                        formChanged();
                                        if (checked) {
                                          validatePreFilter();
                                        }
                                      }}
                                    >
                                      <StyledRowSubFormItem
                                        expanded={expanded}
                                        name={[
                                          'filters',
                                          filterId,
                                          'adhoc_filters',
                                        ]}
                                        css={{ width: INPUT_WIDTH }}
                                        initialValue={
                                          filterToEdit?.adhoc_filters
                                        }
                                        required
                                        rules={[
                                          {
                                            validator: preFilterValidator,
                                          },
                                        ]}
                                      >
                                        <AdhocFilterControl
                                          columns={
                                            datasetDetails?.columns?.filter(
                                              (c: ColumnMeta) => c.filterable,
                                            ) || []
                                          }
                                          savedMetrics={
                                            datasetDetails?.metrics || []
                                          }
                                          datasource={datasetDetails}
                                          onChange={(
                                            filters: AdhocFilterClass[],
                                          ) => {
                                            setNativeFilterFieldValues(
                                              form,
                                              filterId,
                                              {
                                                adhoc_filters: filters,
                                              },
                                            );
                                            forceUpdate();
                                            formChanged();
                                            validatePreFilter();
                                          }}
                                          label={
                                            <span>
                                              <StyledLabel>
                                                {t('Pre-filter')}
                                              </StyledLabel>
                                              {!hasTimeRange && (
                                                <StyledAsterisk />
                                              )}
                                            </span>
                                          }
                                        />
                                      </StyledRowSubFormItem>
                                      {showTimeRangePicker && (
                                        <StyledRowFormItem
                                          expanded={expanded}
                                          name={[
                                            'filters',
                                            filterId,
                                            'time_range',
                                          ]}
                                          label={
                                            <StyledLabel>
                                              {t('Time range')}
                                            </StyledLabel>
                                          }
                                          initialValue={
                                            (!selectionsReset &&
                                              filterToEdit?.time_range) ||
                                            t('No filter')
                                          }
                                          required={!hasAdhoc}
                                          rules={[
                                            {
                                              validator: preFilterValidator,
                                            },
                                            {
                                              validator:
                                                validatePreFilterTimeRange,
                                            },
                                          ]}
                                          help={preFilterTimeRangeHelp}
                                        >
                                          <DateFilterComponent
                                            name="time_range"
                                            timeRangeLimits={
                                              preFilterPickerLimits
                                            }
                                            customTimePresets={
                                              customTimePresets
                                            }
                                            onChange={timeRange => {
                                              setNativeFilterFieldValues(
                                                form,
                                                filterId,
                                                {
                                                  time_range: timeRange,
                                                },
                                              );
                                              forceUpdate();
                                              formChanged();
                                              validatePreFilter();
                                            }}
                                          />
                                        </StyledRowFormItem>
                                      )}
                                      {hasTimeRange && !hasTimeDependency
                                        ? timeColumn
                                        : undefined}
                                      {partitionTimeRangeDefaulted &&
                                        hasTimeRange && (
                                          <Alert
                                            type="info"
                                            showIcon
                                            data-test="partitioned-dataset-time-range-default"
                                            message={t(
                                              'This dataset is partitioned. Listing filter values without a time range reads every partition, so a time range is set by default. Clear it to list values from all time.',
                                            )}
                                          />
                                        )}
                                    </CollapsibleControl>
                                  </FormItem>
                                )}
                                {(itemTypeField === 'filter_timegrain' ||
                                  itemTypeField ===
                                    'chart_customization_timegrain') &&
                                  hasDataset &&
                                  datasetDetails?.time_grain_sqla &&
                                  datasetDetails.time_grain_sqla.length > 0 && (
                                    <FormItem
                                      name={[
                                        'filters',
                                        filterId,
                                        'preFilterTimegrain',
                                      ]}
                                    >
                                      <CollapsibleControl
                                        key={`time-grain-filter-${selectionsReset}`}
                                        initialValue={hasTimeGrainPreFilter}
                                        title={t('Pre-filter available values')}
                                        tooltip={t(
                                          'Select which time grains are available in the filter control. This is a UI allow list only and does not add extra conditions to the underlying queries.',
                                        )}
                                        onChange={checked => {
                                          if (!checked) {
                                            setNativeFilterFieldValues(
                                              form,
                                              filterId,
                                              { time_grains: undefined },
                                            );
                                            forceUpdate();
                                          }
                                          formChanged();
                                        }}
                                      >
                                        <FormItem
                                          name={[
                                            'filters',
                                            filterId,
                                            'time_grains',
                                          ]}
                                          initialValue={
                                            selectionsReset
                                              ? undefined
                                              : savedTimeGrains
                                          }
                                          {...getFiltersConfigModalTestId(
                                            'time-grain-allowlist',
                                          )}
                                        >
                                          <Select
                                            mode="multiple"
                                            ariaLabel={t('Time grain options')}
                                            options={getTimeGrainOptions(
                                              datasetDetails.time_grain_sqla,
                                            )}
                                            sortComparator={() => 0}
                                            onChange={(values: string[]) => {
                                              setNativeFilterFieldValues(
                                                form,
                                                filterId,
                                                {
                                                  time_grains:
                                                    values.length > 0 &&
                                                    values.length <
                                                      datasetDetails
                                                        .time_grain_sqla.length
                                                      ? values
                                                      : undefined,
                                                },
                                              );
                                              forceUpdate();
                                              formChanged();
                                            }}
                                            css={{ width: INPUT_WIDTH }}
                                          />
                                        </FormItem>
                                      </CollapsibleControl>
                                    </FormItem>
                                  )}
                                {itemTypeField !== 'filter_range' ? (
                                  <FormItem
                                    name={['filters', filterId, 'sortFilter']}
                                    initialValue={hasSorting}
                                  >
                                    <CollapsibleControl
                                      initialValue={hasSorting}
                                      title={
                                        isChartCustomization
                                          ? t('Sort display control values')
                                          : t('Sort filter values')
                                      }
                                      onChange={checked => {
                                        onSortChanged(checked || undefined);
                                        formChanged();
                                      }}
                                    >
                                      <StyledRowFormItem
                                        expanded={expanded}
                                        name={[
                                          'filters',
                                          filterId,
                                          'controlValues',
                                          'sortAscending',
                                        ]}
                                        initialValue={sort}
                                        label={
                                          <StyledLabel>
                                            {t('Sort type')}
                                          </StyledLabel>
                                        }
                                      >
                                        <Radio.GroupWrapper
                                          options={[
                                            {
                                              value: true,
                                              label: t('Sort ascending'),
                                            },
                                            {
                                              value: false,
                                              label: t('Sort descending'),
                                            },
                                          ]}
                                          onChange={value => {
                                            onSortChanged(value.target.value);
                                            formChanged();
                                          }}
                                        />
                                      </StyledRowFormItem>
                                      {hasMetrics && !isChartCustomization && (
                                        <StyledRowSubFormItem
                                          expanded={expanded}
                                          name={[
                                            'filters',
                                            filterId,
                                            'controlValues',
                                            'sortMetric',
                                          ]}
                                          initialValue={
                                            filterToEdit?.controlValues
                                              ?.sortMetric ??
                                            customizationToEdit?.controlValues
                                              ?.sortMetric
                                          }
                                          label={
                                            <>
                                              <StyledLabel>
                                                {t('Sort Metric')}
                                              </StyledLabel>
                                              &nbsp;
                                              <InfoTooltip
                                                placement="top"
                                                tooltip={t(
                                                  'If a metric is specified, sorting will be done based on the metric value',
                                                )}
                                              />
                                            </>
                                          }
                                          data-test="field-input"
                                        >
                                          <Select
                                            allowClear
                                            ariaLabel={t('Sort metric')}
                                            name="sortMetric"
                                            options={metrics.map(
                                              (metric: Metric) => ({
                                                value: metric.metric_name,
                                                label:
                                                  metric.verbose_name ??
                                                  metric.metric_name,
                                              }),
                                            )}
                                            onChange={value => {
                                              const previous =
                                                form.getFieldValue('filters')?.[
                                                  filterId
                                                ].controlValues || {};
                                              setNativeFilterFieldValues(
                                                form,
                                                filterId,
                                                {
                                                  controlValues: {
                                                    ...previous,
                                                    sortMetric: value,
                                                  },
                                                },
                                              );
                                              forceUpdate();
                                              formChanged();
                                            }}
                                          />
                                        </StyledRowSubFormItem>
                                      )}
                                    </CollapsibleControl>
                                  </FormItem>
                                ) : (
                                  <>
                                    <FormItem
                                      name={[
                                        'filters',
                                        filterId,
                                        'rangeFilter',
                                      ]}
                                    >
                                      <CollapsibleControl
                                        initialValue={hasEnableSingleValue}
                                        title={t('Single Value')}
                                        onChange={checked => {
                                          onEnableSingleValueChanged(
                                            checked
                                              ? SingleValueType.Exact
                                              : undefined,
                                          );
                                          formChanged();
                                        }}
                                      >
                                        <StyledRowFormItem
                                          expanded={expanded}
                                          name={[
                                            'filters',
                                            filterId,
                                            'controlValues',
                                            'enableSingleValue',
                                          ]}
                                          initialValue={enableSingleValue}
                                          label={
                                            <StyledLabel>
                                              {t('Single value type')}
                                            </StyledLabel>
                                          }
                                        >
                                          <Radio.GroupWrapper
                                            onChange={value => {
                                              onEnableSingleValueChanged(
                                                value.target.value,
                                              );
                                              formChanged();
                                            }}
                                            options={[
                                              {
                                                label: t('Minimum'),
                                                value: SingleValueType.Minimum,
                                              },
                                              {
                                                label: t('Exact'),
                                                value: SingleValueType.Exact,
                                              },
                                              {
                                                label: t('Maximum'),
                                                value: SingleValueType.Maximum,
                                              },
                                            ]}
                                          />
                                        </StyledRowFormItem>
                                      </CollapsibleControl>
                                    </FormItem>

                                    <FormItem
                                      name={['filters', filterId, 'rangeType']}
                                      hidden={
                                        datasourceType ===
                                        DatasourceType.SemanticView
                                      }
                                    >
                                      <StyledRowFormItem
                                        expanded={expanded}
                                        name={[
                                          'filters',
                                          filterId,
                                          'controlValues',
                                          'rangeDisplayMode',
                                        ]}
                                        initialValue={
                                          formFilter?.controlValues
                                            ?.rangeDisplayMode ||
                                          filterToEdit?.controlValues
                                            ?.rangeDisplayMode ||
                                          RangeDisplayMode.SliderAndInput
                                        }
                                        label={
                                          <StyledLabel>
                                            {t('Range Type')}
                                          </StyledLabel>
                                        }
                                      >
                                        <Select
                                          ariaLabel={t('Range Type')}
                                          options={[
                                            {
                                              value: RangeDisplayMode.Slider,
                                              label: t('Slider'),
                                            },
                                            {
                                              value: RangeDisplayMode.Input,
                                              label: t('Range Inputs'),
                                            },
                                            {
                                              value:
                                                RangeDisplayMode.SliderAndInput,
                                              label: t(
                                                'Slider and range input',
                                              ),
                                            },
                                          ]}
                                          onChange={value => {
                                            const previous =
                                              form.getFieldValue('filters')?.[
                                                filterId
                                              ].controlValues || {};
                                            const rangeDisplayMode =
                                              value ||
                                              RangeDisplayMode.SliderAndInput;
                                            setNativeFilterFieldValues(
                                              form,
                                              filterId,
                                              {
                                                controlValues: {
                                                  ...previous,
                                                  rangeDisplayMode,
                                                },
                                              },
                                            );

                                            forceUpdate();
                                            formChanged();
                                          }}
                                        />
                                      </StyledRowFormItem>
                                    </FormItem>
                                  </>
                                )}
                              </>
                            ),
                          },
                        ]
                      : []),
                    {
                      label: isChartCustomization
                        ? CustomizationPanels.settings.name
                        : FilterPanels.settings.name,
                      key: `${filterId}-${FilterPanels.settings.key}`,
                      forceRender: true,
                      children: (
                        <>
                          <StyledFormItem
                            expanded={expanded}
                            name={['filters', filterId, 'description']}
                            initialValue={
                              isChartCustomization
                                ? customizationToEdit?.description
                                : filterToEdit?.description
                            }
                            label={
                              <StyledLabel>{t('Description')}</StyledLabel>
                            }
                          >
                            <Input.TextArea onChange={debouncedFormChanged} />
                          </StyledFormItem>
                          {!isChartCustomization && (
                            <>
                              <StyledFormItem
                                expanded={expanded}
                                name={['filters', filterId, 'cssId']}
                                initialValue={
                                  (filterToEdit as Filter | undefined)?.cssId
                                }
                                label={<StyledLabel>{t('CSS ID')}</StyledLabel>}
                                rules={[
                                  {
                                    validator: (_, value?: string) => {
                                      const error = getCssIdError(
                                        value,
                                        getUsedCssIds(getEditedFilterHooks()),
                                      );
                                      return error
                                        ? Promise.reject(new Error(error))
                                        : Promise.resolve();
                                    },
                                  },
                                ]}
                              >
                                <Input onChange={debouncedFormChanged} />
                              </StyledFormItem>
                              <StyledFormItem
                                expanded={expanded}
                                name={['filters', filterId, 'cssClass']}
                                initialValue={
                                  (filterToEdit as Filter | undefined)?.cssClass
                                }
                                label={
                                  <StyledLabel>{t('CSS classes')}</StyledLabel>
                                }
                                rules={[
                                  {
                                    validator: (_, value?: string) => {
                                      const error = getCssClassError(value);
                                      return error
                                        ? Promise.reject(new Error(error))
                                        : Promise.resolve();
                                    },
                                  },
                                ]}
                              >
                                <Input onChange={debouncedFormChanged} />
                              </StyledFormItem>
                            </>
                          )}
                          <FormItem
                            name={['filters', filterId, 'type']}
                            hidden
                            initialValue={
                              isChartCustomization
                                ? ChartCustomizationType.ChartCustomization
                                : NativeFilterType.NativeFilter
                            }
                          />
                          <FormItem
                            name={['filters', filterId, 'datasourceType']}
                            hidden
                            initialValue={datasourceType}
                          />
                          <FormItem
                            name={[
                              'filters',
                              filterId,
                              'defaultValueQueriesData',
                            ]}
                            hidden
                            initialValue={null}
                          />
                          {!isChartCustomization &&
                            itemTypeField === 'filter_select' && (
                              <StyledRowFormItem
                                expanded={expanded}
                                name={[
                                  'filters',
                                  filterId,
                                  'controlValues',
                                  'operatorType',
                                ]}
                                initialValue={currentOperatorType}
                                label={
                                  <>
                                    <StyledLabel>{t('Match type')}</StyledLabel>
                                    &nbsp;
                                    <InfoTooltip
                                      placement="top"
                                      tooltip={t(
                                        'Warning: ILIKE queries may be slow on large datasets as they cannot use indexes effectively.',
                                      )}
                                    />
                                  </>
                                }
                              >
                                <Select
                                  ariaLabel={t('Match type')}
                                  options={[
                                    {
                                      value: SelectFilterOperatorType.Exact,
                                      label: t('Exact match (IN)'),
                                    },
                                    ...(selectedColumnIsString
                                      ? [
                                          {
                                            value:
                                              SelectFilterOperatorType.Contains,
                                            label: t(
                                              'Contains text (ILIKE %x%)',
                                            ),
                                          },
                                          {
                                            value:
                                              SelectFilterOperatorType.StartsWith,
                                            label: t('Starts with (ILIKE x%)'),
                                          },
                                          {
                                            value:
                                              SelectFilterOperatorType.EndsWith,
                                            label: t('Ends with (ILIKE %x)'),
                                          },
                                        ]
                                      : []),
                                  ]}
                                  onChange={value => {
                                    onOperatorTypeChanged(
                                      value as SelectFilterOperatorType,
                                    );
                                  }}
                                />
                              </StyledRowFormItem>
                            )}
                          {!isChartCustomization &&
                            itemTypeField === 'filter_time' && (
                              <StyledRowFormItem
                                expanded={expanded}
                                name={[
                                  'filters',
                                  filterId,
                                  'controlValues',
                                  'displayFormat',
                                ]}
                                initialValue={currentDisplayFormat}
                                label={
                                  <>
                                    <StyledLabel>
                                      {t('Display format')}
                                    </StyledLabel>
                                    &nbsp;
                                    <InfoTooltip
                                      placement="top"
                                      tooltip={D3_TIME_FORMAT_DOCS}
                                    />
                                  </>
                                }
                              >
                                <Select
                                  allowClear
                                  allowNewOptions
                                  ariaLabel={t('Display format')}
                                  options={D3_TIME_FORMAT_OPTIONS.map(
                                    ([value, label]) => ({ value, label }),
                                  )}
                                  placeholder={t('Default')}
                                  onChange={value =>
                                    onDisplayFormatChanged(value as string)
                                  }
                                />
                              </StyledRowFormItem>
                            )}
                          <FormItem
                            name={['filters', filterId, 'defaultValue']}
                          >
                            <CollapsibleControl
                              checked={hasDefaultValue}
                              disabled={
                                isRequired ||
                                defaultToFirstItem ||
                                defaultRequiredByLimits
                              }
                              initialValue={hasDefaultValue}
                              title={
                                isChartCustomization
                                  ? t('Display control has default value')
                                  : defaultRequiredByLimits
                                    ? t(
                                        'Filter has default value (required while time range limits are on)',
                                      )
                                    : t('Filter has default value')
                              }
                              tooltip={defaultValueTooltip}
                              onChange={value => {
                                setHasDefaultValue(value);
                                if (!value) {
                                  setNativeFilterFieldValues(form, filterId, {
                                    defaultDataMask: null,
                                  });
                                } else {
                                  // When the checkbox is checked, explicitly set an empty default data mask
                                  // for range filters to trigger validation
                                  if (
                                    formFilter?.filterType === 'filter_range'
                                  ) {
                                    setNativeFilterFieldValues(form, filterId, {
                                      defaultDataMask: {
                                        extraFormData: {},
                                        filterState: {
                                          value: [null, null],
                                        },
                                      },
                                    });
                                  }
                                  // Validate immediately when the checkbox is checked
                                  form.validateFields([
                                    ['filters', filterId, 'defaultDataMask'],
                                  ]);
                                }
                                formChanged();
                              }}
                            >
                              {!isRemoved && (
                                <StyledRowSubFormItem
                                  expanded={expanded}
                                  name={[
                                    'filters',
                                    filterId,
                                    'defaultDataMask',
                                  ]}
                                  initialValue={initialDefaultValue}
                                  data-test="default-input"
                                  label={
                                    <StyledLabel>
                                      {t('Default Value')}
                                    </StyledLabel>
                                  }
                                  required={hasDefaultValue}
                                  help={defaultValueHelp}
                                  rules={[
                                    {
                                      validator: () => {
                                        if (limitsFailed) {
                                          return rejectLimitsFailed();
                                        }
                                        // For range filters, check if at least one of the values in the array is non-null
                                        const value =
                                          formFilter?.defaultDataMask
                                            ?.filterState?.value;
                                        const isRangeFilter =
                                          formFilter?.filterType ===
                                          'filter_range';

                                        // Check if value exists and is valid
                                        const hasValidValue =
                                          isValidFilterValue(
                                            value,
                                            isRangeFilter,
                                          );

                                        if (
                                          hasValidValue &&
                                          limitsStatus.checkDefaultTimeRange
                                        ) {
                                          return validateDefaultTimeRange();
                                        }

                                        if (hasValidValue) {
                                          const formValidationFields =
                                            form.getFieldsError();
                                          setErroredFilters(
                                            prevErroredFilters => {
                                              if (
                                                prevErroredFilters.length &&
                                                !formValidationFields.some(
                                                  f => f.errors.length > 0,
                                                )
                                              ) {
                                                return [];
                                              }
                                              return prevErroredFilters;
                                            },
                                          );
                                          return Promise.resolve();
                                        }

                                        setErroredFilters(
                                          prevErroredFilters => {
                                            if (
                                              prevErroredFilters.includes(
                                                filterId,
                                              )
                                            ) {
                                              return prevErroredFilters;
                                            }
                                            return [
                                              ...prevErroredFilters,
                                              filterId,
                                            ];
                                          },
                                        );
                                        return Promise.reject(
                                          new Error(
                                            t('Please choose a valid value'),
                                          ),
                                        );
                                      },
                                    },
                                  ]}
                                >
                                  {optionQueryHeld ? (
                                    <DefaultValueContainer>
                                      <BasicErrorAlert
                                        title={t('Cannot load filter')}
                                        body={limitsUnavailableMessage()}
                                        level="error"
                                      />
                                    </DefaultValueContainer>
                                  ) : slotError || showDefaultValue ? (
                                    <DefaultValueContainer>
                                      {slotError ? (
                                        <ErrorMessageWithStackTrace
                                          error={slotError.errors?.[0]}
                                          fallback={
                                            <BasicErrorAlert
                                              title={t('Cannot load filter')}
                                              body={slotError.error}
                                              level="error"
                                            />
                                          }
                                        />
                                      ) : (
                                        <DefaultValue
                                          setDataMask={dataMask => {
                                            if (
                                              !isEqual(
                                                initialDefaultValue?.filterState
                                                  ?.value,
                                                dataMask?.filterState?.value,
                                              )
                                            ) {
                                              formChanged();
                                            }
                                            setNativeFilterFieldValues(
                                              form,
                                              filterId,
                                              {
                                                defaultDataMask: dataMask,
                                              },
                                            );
                                            form.validateFields([
                                              [
                                                'filters',
                                                filterId,
                                                'defaultDataMask',
                                              ],
                                            ]);
                                            forceUpdate();
                                          }}
                                          hasDefaultValue={hasDefaultValue}
                                          filterId={filterId}
                                          hasDataset={hasDataset}
                                          form={form}
                                          formData={newFormData}
                                          enableNoResults={enableNoResults}
                                          limitsLoading={limitsLoading}
                                          validateMessage={defaultValueMessage}
                                        />
                                      )}
                                      {hasDataset && datasetId && (
                                        <Tooltip
                                          title={t(
                                            'Refresh the default values',
                                          )}
                                        >
                                          <Icons.SyncOutlined
                                            iconSize="xl"
                                            iconColor={theme.colorPrimary}
                                            css={css`
                                              margin-left: ${
                                                theme.sizeUnit * 2
                                              }px;
                                              margin-top: ${
                                                theme.sizeUnit * 1.5
                                              }px;
                                            `}
                                            onClick={() => refreshHandler(true)}
                                          />
                                        </Tooltip>
                                      )}
                                    </DefaultValueContainer>
                                  ) : (
                                    t(
                                      'Fill all required fields to enable "Default Value"',
                                    )
                                  )}
                                </StyledRowSubFormItem>
                              )}
                            </CollapsibleControl>
                          </FormItem>
                          {showPreviewAlert && <PreviewAfterSaveAlert />}
                          {Object.keys(controlItems)
                            .sort(
                              (a, b) =>
                                controlsOrder.indexOf(a as ControlKey) -
                                controlsOrder.indexOf(b as ControlKey),
                            )
                            .map(key => controlItems[key].element)}
                        </>
                      ),
                    },
                  ]}
                />
              </StyledSettings>
            </>
          ),
        },
        {
          key: FilterTabs.scoping.key,
          label: FilterTabs.scoping.name,
          forceRender: true,
          children: (
            <FilterScope
              updateFormValues={updateFormValues}
              pathToFormValue={['filters', filterId]}
              forceUpdate={forceUpdate}
              filterScope={
                isChartCustomization
                  ? customizationToEdit?.scope
                  : filterToEdit?.scope
              }
              formFilterScope={formFilter?.scope}
              initiallyExcludedCharts={initiallyExcludedCharts}
            />
          ),
        },
      ]}
    />
  );
};

export default memo(
  forwardRef<FiltersConfigFormHandle, FiltersConfigFormProps>(
    FiltersConfigForm,
  ),
);
