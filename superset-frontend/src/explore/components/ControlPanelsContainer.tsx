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
/* eslint camelcase: 0 */
import {
  cloneElement,
  isValidElement,
  ReactNode,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { t } from '@apache-superset/core/translation';
import {
  ensureIsArray,
  getChartControlPanelRegistry,
  QueryFormData,
  DatasourceType,
  isDefined,
  isAdhocColumn,
  JsonValue,
  usePrevious,
  isFeatureEnabled,
  FeatureFlag,
  VizType,
} from '@superset-ui/core';
import {
  styled,
  css,
  SupersetTheme,
  useTheme,
} from '@apache-superset/core/theme';
import {
  ControlPanelSectionConfig,
  ControlState,
  CustomControlItem,
  Dataset,
  ExpandedControlItem,
  isCustomControlItem,
  getHeaderGroupsControlProps,
  headerGroupsHaveSameContent,
  isTemporalColumn,
  sections,
  syncTimeComparisonGroups,
  type HeaderGroupConfig,
} from '@superset-ui/chart-controls';
import { useDispatch, useSelector } from 'react-redux';
import {
  requestTimeRangeFocus,
  type TimeRangeFocusRequest,
} from 'src/explore/actions/timeRangeLimitsActions';
import { kebabCase, isEqual } from 'lodash-es';

import {
  Collapse,
  Loading,
  Label,
  Tooltip,
} from '@superset-ui/core/components';
import Tabs from '@superset-ui/core/components/Tabs';
import { PluginContext } from 'src/components';
import { useConfirmModal } from 'src/hooks/useConfirmModal';
import { useToasts } from 'src/components/MessageToasts/withToasts';

import { getSectionsToRender } from 'src/explore/controlUtils';
import { ExploreActions } from 'src/explore/actions/exploreActions';
import { ChartState, ExplorePageState } from 'src/explore/types';
import { Icons } from '@superset-ui/core/components/Icons';
import ControlRow from './ControlRow';
import Control from './Control';
import { ExploreAlert } from './ExploreAlert';
import { RunQueryButton } from './RunQueryButton';
import { CONTROL_SECTIONS_ID, Operators } from '../constants';
import { Clauses } from './controls/FilterControl/types';
import { presetOptions } from './controls/DateFilterControl/components/limitFields';
import type { DayBounds } from 'src/utils/timeRangeLimits';
import { useDefaultTimeFilter } from './controls/DateFilterControl/utils';
import StashFormDataContainer from './StashFormDataContainer';

const TABS_KEYS = {
  DATA: 'DATA',
  CUSTOMIZE: 'CUSTOMIZE',
  MATRIXIFY: 'MATRIXIFY',
};

const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [contenteditable="true"], [tabindex]:not([tabindex="-1"])';

const TIME_COMPARE_CONTROLS = ['time_compare', 'time_compare_b'];

const controlField = (control: Element) => {
  const header = control.querySelector('.ControlHeader');
  return Array.from(control.querySelectorAll<HTMLElement>(FOCUSABLE)).find(
    element =>
      !header ||
      (!header.contains(element) &&
        !!(
          header.compareDocumentPosition(element) &
          Node.DOCUMENT_POSITION_FOLLOWING
        )),
  );
};

const controlItemName = (item: unknown): string | null => {
  if (typeof item === 'string') {
    return item;
  }
  if (isValidElement(item)) {
    return (item.props as { name?: string }).name ?? null;
  }
  if (item && typeof item === 'object' && 'name' in item) {
    return String((item as { name: unknown }).name);
  }
  return null;
};

// Table charts don't support matrixify feature
const MATRIXIFY_INCOMPATIBLE_CHARTS = new Set([
  VizType.Table,
  VizType.TableAgGrid,
  VizType.PivotTable,
  VizType.TimeTable,
  VizType.TimePivot,
]);

export type ControlPanelsContainerProps = {
  exploreState: ExplorePageState['explore'];
  actions: Pick<ExploreActions, 'setControlValue' | 'resetSemanticSelections'>;
  datasource_type: DatasourceType;
  chart: ChartState & { legendNames?: string[] };
  controls: Record<string, ControlState>;
  form_data: QueryFormData;
  isDatasourceMetaLoading: boolean;
  errorMessage: ReactNode;
  buttonErrorMessage?: ReactNode; // Error message for RunQueryButton (includes all errors)
  onQuery: () => void;
  onStop: () => void;
  canStopQuery: boolean;
  chartIsStale: boolean;
  runQueryDescribedBy?: string;
};

export type ExpandedControlPanelSectionConfig = Omit<
  ControlPanelSectionConfig,
  'controlSetRows'
> & {
  controlSetRows: ExpandedControlItem[][];
};

const iconStyles = css`
  &.anticon {
    font-size: unset;
    .anticon {
      line-height: unset;
      vertical-align: unset;
    }
  }
`;

function PanelHeader({
  label,
  description,
  hasErrors,
}: Pick<ControlPanelSectionConfig, 'label' | 'description'> & {
  hasErrors: boolean;
}) {
  const theme = useTheme();
  return (
    <span data-test="collapsible-control-panel-header">
      <span
        css={(theme: SupersetTheme) => css`
          font-size: ${theme.fontSize}px;
          font-weight: ${theme.fontWeightStrong};
          line-height: 1.3;
        `}
      >
        {typeof label === 'function' ? (label as () => ReactNode)() : label}
      </span>{' '}
      {description && (
        <Tooltip
          id={String(label)}
          title={
            typeof description === 'function'
              ? (description as () => ReactNode)()
              : description
          }
        >
          <Icons.InfoCircleOutlined css={iconStyles} />
        </Tooltip>
      )}
      {hasErrors && (
        <Tooltip
          id={`${kebabCase('validation-errors')}-tooltip`}
          title={t('This section contains validation errors')}
        >
          <Icons.ExclamationCircleOutlined iconColor={theme.colorError} />
        </Tooltip>
      )}
    </span>
  );
}

const actionButtonsContainerStyles = (theme: SupersetTheme) => css`
  display: flex;
  flex-direction: column;
  align-items: center;
  padding: ${theme.sizeUnit * 4}px;
  background: ${theme.colorBgContainer};
  flex-shrink: 0;

  & > button {
    min-width: 156px;
  }
`;

const Styles = styled.div`
  position: relative;
  height: 100%;
  width: 100%;
  display: flex;
  flex-direction: column;

  /* Resizable adds overflow-y: auto as a style to this div */
  /* To override it, we need to use !important */
  overflow: visible !important;

  #controlSections {
    flex: 1;
    overflow: auto;
  }

  .tab-content {
    overflow: visible;
    flex: 1 1 100%;
  }

  /* Ensure Ant Design tabs allow content to expand */
  .ant-tabs-body {
    overflow: visible;
    height: auto;
  }

  .ant-tabs-body-holder {
    overflow: visible;
    height: auto;
  }

  .ant-tabs-content {
    overflow: visible;
    height: auto;
  }

  /* Ensure collapse components can expand */
  .ant-collapse-panel {
    overflow: visible;
  }

  .ant-collapse-body {
    overflow: visible;
  }

  .Select__menu {
    max-width: 100%;
  }
  .type-label {
    margin-right: ${({ theme }) => theme.sizeUnit * 3}px;
    width: ${({ theme }) => theme.sizeUnit * 7}px;
    display: inline-block;
    text-align: center;
    font-weight: ${({ theme }) => theme.fontWeightStrong};
  }
`;

const isTimeSection = (section: ControlPanelSectionConfig): boolean =>
  !!section.label && sections.legacyTimeseriesTime.label === section.label;

const hasTimeColumn = (datasource: Dataset): boolean =>
  datasource?.columns?.some(c => c.is_dttm);
const sectionsToExpand = (
  sections: ControlPanelSectionConfig[],
  datasource: Dataset,
): string[] =>
  // avoid expanding time section if datasource doesn't include time column
  sections.reduce(
    (acc, section) =>
      (section.expanded || !section.label) &&
      (!isTimeSection(section) || hasTimeColumn(datasource))
        ? [...acc, String(section.label)]
        : acc,
    [] as string[],
  );

function getState(
  vizType: string,
  datasource: Dataset,
  datasourceType: DatasourceType,
) {
  const querySections: ControlPanelSectionConfig[] = [];
  const customizeSections: ControlPanelSectionConfig[] = [];
  const matrixifySections: ControlPanelSectionConfig[] = [];
  let matrixifyEnableControl: ControlPanelSectionConfig | null = null;

  getSectionsToRender(vizType, datasourceType).forEach(section => {
    if (!section) return;
    if (section.tabOverride === 'matrixify') {
      // Separate the enable control from other sections
      if (section.label === t('Enable Matrixify')) {
        matrixifyEnableControl = section;
      } else {
        matrixifySections.push(section);
      }
    } else if (
      section.tabOverride === 'data' ||
      section.controlSetRows.some(rows =>
        rows.some(
          control =>
            control &&
            typeof control === 'object' &&
            'config' in control &&
            control.config &&
            (!control.config.renderTrigger ||
              control.config.tabOverride === 'data'),
        ),
      )
    ) {
      querySections.push(section);
    } else if (section.controlSetRows && section.controlSetRows.length > 0) {
      customizeSections.push(section);
    }
  });

  const expandedQuerySections: string[] = sectionsToExpand(
    querySections,
    datasource,
  );
  const expandedCustomizeSections: string[] = sectionsToExpand(
    customizeSections,
    datasource,
  );
  const expandedMatrixifySections: string[] = sectionsToExpand(
    matrixifySections,
    datasource,
  );

  return {
    expandedQuerySections,
    expandedCustomizeSections,
    expandedMatrixifySections,
    querySections,
    customizeSections,
    matrixifySections,
    matrixifyEnableControl,
  };
}

function useResetOnChangeRef(initialValue: () => any, resetOnChangeValue: any) {
  const value = useRef(initialValue());
  const prevResetOnChangeValue = useRef(resetOnChangeValue);
  if (prevResetOnChangeValue.current !== resetOnChangeValue) {
    value.current = initialValue();
    prevResetOnChangeValue.current = resetOnChangeValue;
  }

  return value;
}

export const ControlPanelsContainer = (props: ControlPanelsContainerProps) => {
  const theme = useTheme();
  const pluginContext = useContext(PluginContext);
  const { showConfirm, ConfirmModal } = useConfirmModal();
  const { addWarningToast } = useToasts();

  const prevState = usePrevious(props.exploreState);
  const prevDatasource = usePrevious(props.exploreState.datasource);
  const prevChartStatus = usePrevious(props.chart.chartStatus);

  const [showDatasourceAlert, setShowDatasourceAlert] = useState(false);
  const [activeTabKey, setActiveTabKey] = useState<string>(TABS_KEYS.DATA);

  const containerRef = useRef<HTMLDivElement>(null);

  const controlsTransferred = useSelector<
    ExplorePageState,
    string[] | undefined
  >(state => state.explore.controlsTransferred);

  const defaultTimeFilter = useDefaultTimeFilter(props.exploreState.datasource);

  const { form_data, actions } = props;
  const { setControlValue } = actions;
  const { x_axis, adhoc_filters, granularity_sqla } = form_data;
  // The x-axis whose time filter the author declined: a dashboard time range
  // then adds none for it, as the prompt below says.
  const declinedXAxis = form_data.x_axis_time_filter_declined;
  const canRecordDeclinedXAxis = Boolean(
    props.controls.x_axis_time_filter_declined,
  );
  const xAxisTimeFilters =
    adhoc_filters?.filter(
      filter =>
        filter.expressionType === 'SIMPLE' &&
        filter.operator === Operators.TemporalRange &&
        filter.subject === x_axis,
    ) ?? [];
  const hasXAxisTimeFilter = xAxisTimeFilters.length > 0;
  // A dashboard's filter (a cross-filter appended as extra) is not the
  // chart's own, so it does not answer the offer to add one.
  const hasOwnXAxisTimeFilter = xAxisTimeFilters.some(
    filter => !filter.isExtra,
  );

  const previousXAxis = usePrevious(x_axis);

  const hasHeaderGroupsControl = Boolean(props.controls.header_groups);
  const headerGroupsValue = props.controls.header_groups?.value;
  const exploreDatasource = props.exploreState.datasource;
  const exploreFormData = props.exploreState.form_data;
  const exploreControls = props.exploreState.controls;
  const timeCompareValue = exploreControls?.time_compare?.value;
  const queryModeValue = exploreControls?.query_mode?.value;
  const comparisonTypeValue = exploreControls?.comparison_type?.value;
  const queryColnames = props.chart.queriesResponse?.[0]?.colnames;

  // HeaderGroupsControl is on the Customize tab and is not mounted until that
  // tab is opened. Sync time-comparison auto-groups into form_data here so
  // enabling Time Comparison updates the chart without visiting Customize.
  useEffect(() => {
    if (!hasHeaderGroupsControl || !setControlValue) {
      return;
    }
    const current = ensureIsArray(headerGroupsValue) as HeaderGroupConfig[];
    const { timeComparisonGroups } = getHeaderGroupsControlProps(
      {
        datasource: exploreDatasource,
        form_data: {
          metrics: exploreFormData?.metrics,
          percent_metrics: exploreFormData?.percent_metrics,
          groupby: exploreFormData?.groupby,
          all_columns: exploreFormData?.all_columns,
          query_mode: exploreFormData?.query_mode,
          comparison_type: exploreFormData?.comparison_type,
          time_compare: exploreFormData?.time_compare,
        },
        controls: {
          time_compare: { value: timeCompareValue },
          query_mode: { value: queryModeValue },
          comparison_type: { value: comparisonTypeValue },
        },
      },
      {
        queriesResponse: queryColnames ? [{ colnames: queryColnames }] : null,
      },
    );
    const next = syncTimeComparisonGroups(current, timeComparisonGroups);
    if (!headerGroupsHaveSameContent(current, next)) {
      setControlValue('header_groups', next, undefined, {
        programmatic: true,
      });
    }
  }, [
    exploreDatasource,
    comparisonTypeValue,
    exploreFormData?.all_columns,
    exploreFormData?.comparison_type,
    exploreFormData?.groupby,
    exploreFormData?.metrics,
    exploreFormData?.percent_metrics,
    exploreFormData?.query_mode,
    exploreFormData?.time_compare,
    hasHeaderGroupsControl,
    headerGroupsValue,
    queryColnames,
    queryModeValue,
    setControlValue,
    timeCompareValue,
  ]);

  useEffect(() => {
    if (
      canRecordDeclinedXAxis &&
      declinedXAxis &&
      ((previousXAxis !== undefined &&
        x_axis !== previousXAxis &&
        declinedXAxis !== x_axis) ||
        (declinedXAxis === x_axis && hasOwnXAxisTimeFilter))
    ) {
      // A new x-axis is offered its time filter again, and a filter of the
      // chart's own added on the declined x-axis answers the offer.
      setControlValue('x_axis_time_filter_declined', undefined, undefined, {
        programmatic: true,
      });
    }
  }, [
    canRecordDeclinedXAxis,
    declinedXAxis,
    hasOwnXAxisTimeFilter,
    previousXAxis,
    setControlValue,
    x_axis,
  ]);

  useEffect(() => {
    if (
      x_axis &&
      x_axis !== previousXAxis &&
      isTemporalColumn(x_axis, props.exploreState.datasource)
    ) {
      if (!hasXAxisTimeFilter && declinedXAxis !== x_axis) {
        showConfirm({
          title: t('The X-axis is not on the filters list'),
          body: t(
            `The X-axis is not on the filters list which will prevent it from being used in time range filters in dashboards. Would you like to add it to the filters list?`,
          ),
          onConfirm: () => {
            setControlValue('adhoc_filters', [
              ...(adhoc_filters || []),
              {
                clause: Clauses.Where,
                subject: x_axis,
                operator: Operators.TemporalRange,
                comparator: defaultTimeFilter,
                expressionType: 'SIMPLE',
              },
            ]);
            if (canRecordDeclinedXAxis && declinedXAxis) {
              setControlValue('x_axis_time_filter_declined', undefined);
            }
          },
          // Closing the prompt without Yes also leaves the x-axis unfiltered.
          onCancel: canRecordDeclinedXAxis
            ? () => setControlValue('x_axis_time_filter_declined', x_axis)
            : undefined,
          confirmText: t('Yes'),
          cancelText: t('No'),
        });
      }
    }
  }, [
    x_axis,
    adhoc_filters,
    canRecordDeclinedXAxis,
    declinedXAxis,
    hasXAxisTimeFilter,
    setControlValue,
    defaultTimeFilter,
    previousXAxis,
    props.exploreState.datasource,
    showConfirm,
  ]);

  useEffect(() => {
    if (
      x_axis &&
      (previousXAxis === undefined || x_axis !== previousXAxis) &&
      isAdhocColumn(x_axis) &&
      !granularity_sqla
    ) {
      addWarningToast(
        t(
          `The X-axis is a SQL expression, so time range filtering is not ` +
            `applied automatically. Without a time filter, queries may scan ` +
            `the entire table. Add a filter on your dataset's time column in ` +
            `the Filters section to limit the rows read.`,
        ),
      );
    }
  }, [x_axis, previousXAxis, granularity_sqla, addWarningToast]);

  useEffect(() => {
    let shouldUpdateControls = false;
    const removeDatasourceWarningFromControl = (
      value: JsonValue | undefined,
    ) => {
      if (
        typeof value === 'object' &&
        isDefined(value) &&
        'datasourceWarning' in value &&
        value.datasourceWarning === true
      ) {
        shouldUpdateControls = true;
        return { ...value, datasourceWarning: false };
      }
      return value;
    };
    if (
      props.chart.chartStatus === 'success' &&
      prevChartStatus !== 'success'
    ) {
      controlsTransferred?.forEach(controlName => {
        shouldUpdateControls = false;
        if (!isDefined(props.controls[controlName])) {
          return;
        }
        const alteredControls = Array.isArray(props.controls[controlName].value)
          ? ensureIsArray(props.controls[controlName].value)?.map(
              removeDatasourceWarningFromControl,
            )
          : removeDatasourceWarningFromControl(
              props.controls[controlName].value,
            );
        if (shouldUpdateControls) {
          props.actions.setControlValue(
            controlName,
            alteredControls,
            undefined,
            {
              programmatic: true,
            },
          );
        }
      });
    }
  }, [
    controlsTransferred,
    prevChartStatus,
    props.actions,
    props.chart.chartStatus,
    props.controls,
  ]);

  useEffect(() => {
    if (
      prevDatasource &&
      prevDatasource.type !== DatasourceType.Query &&
      (props.exploreState.datasource?.id !== prevDatasource.id ||
        props.exploreState.datasource?.type !== prevDatasource.type)
    ) {
      setShowDatasourceAlert(true);
      containerRef.current?.scrollTo(0, 0);
    }
  }, [
    props.exploreState.datasource?.id,
    props.exploreState.datasource?.type,
    prevDatasource,
  ]);

  const {
    expandedQuerySections,
    expandedCustomizeSections,
    expandedMatrixifySections,
    querySections,
    customizeSections,
    matrixifySections,
    matrixifyEnableControl,
  } = useMemo(
    () =>
      getState(
        form_data.viz_type,
        props.exploreState.datasource,
        props.datasource_type,
      ),
    [props.exploreState.datasource, form_data.viz_type, props.datasource_type],
  );

  const optionReasons = props.exploreState.timeRangeCheck?.optionReasons;
  const timeCompare = props.controls.time_compare;
  const timeCompareB = props.controls.time_compare_b;
  const timeCompareOptions = useMemo(() => {
    const result: Record<string, ReturnType<typeof presetOptions>> = {};
    [timeCompare, timeCompareB].forEach((control, index) => {
      const name = TIME_COMPARE_CONTROLS[index];
      const choices = control?.choices as [string, string][] | undefined;
      if (!choices || !optionReasons?.[name]) {
        return;
      }
      const reasons = { ...optionReasons[name] };
      ensureIsArray(control.value).forEach(selected => {
        delete reasons[String(selected)];
      });
      if (Object.keys(reasons).length) {
        result[name] = presetOptions(
          choices.map(([value, label]) => ({ value, label })),
          '',
          reasons,
        );
      }
    });
    return result;
  }, [optionReasons, timeCompare, timeCompareB]);

  const earliestStart = props.exploreState.timeRangeCheck?.earliestStart;
  const offsetDayLimits = useMemo(
    (): DayBounds | undefined =>
      earliestStart
        ? { earliest_start: earliestStart, latest_end: null }
        : undefined,
    [earliestStart],
  );

  // Time range limits: focus the first control a blocked run marked, on the
  // Data tab, opening its section through the controlled Collapse.
  const dispatch = useDispatch();
  const focusRequest = useSelector<
    ExplorePageState,
    TimeRangeFocusRequest | null | undefined
  >(state => state.explore.timeRangeFocusRequest);
  const limitsOn = isFeatureEnabled(FeatureFlag.TimeRangeLimits);
  const [openQuerySections, setOpenQuerySections] = useState<string[]>(
    () => expandedQuerySections,
  );
  const [focusControl, setFocusControl] = useState<string>();
  const querySectionRefs = useRef<Record<string, HTMLDivElement | null>>({});
  useEffect(() => {
    if (!limitsOn || !focusRequest) {
      return;
    }
    dispatch(requestTimeRangeFocus(null));
    const section = querySections.find(item =>
      item.controlSetRows.flat().some(control => {
        const name = controlItemName(control);
        return name !== null && focusRequest.controls.includes(name);
      }),
    );
    const name = section?.controlSetRows
      .flat()
      .map(controlItemName)
      .find(item => item !== null && focusRequest.controls.includes(item));
    if (!section || !name) {
      return;
    }
    setActiveTabKey(TABS_KEYS.DATA);
    setOpenQuerySections(keys =>
      Array.from(new Set([...keys, String(section.label)])),
    );
    setFocusControl(name);
  }, [limitsOn, focusRequest, dispatch, querySections, expandedQuerySections]);

  useEffect(() => {
    if (!limitsOn || !focusControl || activeTabKey !== TABS_KEYS.DATA) {
      return;
    }
    const section = querySections.find(item =>
      item.controlSetRows
        .flat()
        .some(control => controlItemName(control) === focusControl),
    );
    const sectionNode =
      section && querySectionRefs.current[String(section.label)];
    if (!sectionNode) {
      setFocusControl(undefined);
      return;
    }
    const control = sectionNode.querySelector(
      `.Control[data-test="${focusControl}"]`,
    );
    const target =
      control &&
      (controlField(control) ?? control.querySelector<HTMLElement>(FOCUSABLE));
    if (target) {
      target.focus();
    }
    setFocusControl(undefined);
  }, [limitsOn, focusControl, activeTabKey, querySections, openQuerySections]);

  const resetTransferredControls = useCallback(() => {
    ensureIsArray(props.exploreState.controlsTransferred).forEach(controlName =>
      props.actions.setControlValue(
        controlName,
        props.controls[controlName].default,
      ),
    );
  }, [props.actions, props.exploreState.controlsTransferred, props.controls]);

  const handleClearFormClick = useCallback(() => {
    resetTransferredControls();
    setShowDatasourceAlert(false);
  }, [resetTransferredControls]);

  const handleContinueClick = useCallback(() => {
    setShowDatasourceAlert(false);
  }, []);

  const shouldRecalculateControlState = ({
    name,
    config,
  }: CustomControlItem): boolean => {
    const { controls, chart, exploreState } = props;

    return Boolean(
      config.shouldMapStateToProps?.(
        prevState || exploreState,
        exploreState,
        controls[name],
        chart,
      ),
    );
  };

  const renderControl = ({ name, config }: CustomControlItem) => {
    const { controls, chart, exploreState } = props;
    const { visibility, hidden, disableStash, ...restConfig } = config;

    // If the control item is not an object, we have to look up the control data from
    // the centralized controls file.
    // When it is an object we read control data straight from `config` instead
    const controlData = {
      ...restConfig,
      ...controls[name],
      ...(shouldRecalculateControlState({ name, config })
        ? config?.mapStateToProps?.(exploreState, controls[name], chart)
        : // for other controls, `mapStateToProps` is already run in
          // controlUtils/getControlState.ts
          undefined),
      name,
    };
    const {
      validationErrors,
      label: baseLabel,
      description: baseDescription,
      ...restProps
    } = controlData as ControlState & {
      validationErrors?: any[];
    };

    const isVisible = visibility
      ? visibility.call(config, props, controlData)
      : undefined;

    const isHidden =
      typeof hidden === 'function'
        ? hidden.call(config, props, controlData)
        : hidden;

    const label =
      typeof baseLabel === 'function'
        ? baseLabel(exploreState, controls[name], chart)
        : baseLabel;

    const description =
      typeof baseDescription === 'function'
        ? baseDescription(exploreState, controls[name], chart)
        : baseDescription;

    if (name.includes('adhoc_filters')) {
      restProps.canDelete = (
        valueToBeDeleted: Record<string, any>,
        values: Record<string, any>[],
      ) => {
        const isTemporalRange = (filter: Record<string, any>) =>
          filter.operator === Operators.TemporalRange;
        if (!controls?.time_range?.value && isTemporalRange(valueToBeDeleted)) {
          const count = values.filter(isTemporalRange).length;
          if (count === 1) {
            // if the temporal filter has the default time range, prevent
            // deletion, otherwise reset it to the default time range
            if (valueToBeDeleted.comparator === defaultTimeFilter) {
              return t(
                `You cannot delete the last temporal filter as it's used for time range filters in dashboards.`,
              );
            }
            props.actions.setControlValue(
              name,
              values.map(val => {
                if (isEqual(val, valueToBeDeleted)) {
                  return {
                    ...val,
                    comparator: defaultTimeFilter,
                  };
                }
                return val;
              }),
            );
            return false;
          }
        }
        return true;
      };
    }

    return (
      <StashFormDataContainer
        shouldStash={isVisible === false && disableStash !== true}
        fieldNames={[name]}
        key={`control-container-${name}`}
      >
        <Control
          key={`control-${name}`}
          name={name}
          label={label}
          description={description}
          validationErrors={validationErrors}
          actions={props.actions}
          isVisible={isVisible}
          hidden={isHidden}
          {...restProps}
          {...(timeCompareOptions[name] && {
            options: timeCompareOptions[name],
          })}
          {...(name === 'start_date_offset' &&
            limitsOn &&
            offsetDayLimits && { dayLimits: offsetDayLimits })}
        />
      </StashFormDataContainer>
    );
  };

  const sectionHasHadNoErrors = useResetOnChangeRef(
    () => ({}),
    form_data.viz_type,
  );

  const renderControlPanelSection = (
    section: ExpandedControlPanelSectionConfig,
  ) => {
    const { controls, chart, exploreState, form_data, actions } = props;
    const { label, description, visibility } = section;

    // Section label can be a ReactNode but in some places we want to
    // have a string ID. Using forced type conversion for now,
    // should probably add a `id` field to sections in the future.
    const sectionId = String(label);
    const isVisible = visibility?.call(this, props, controls) !== false;
    const hasErrors = section.controlSetRows.some(rows =>
      rows.some(item => {
        const controlName =
          typeof item === 'string'
            ? item
            : item && 'name' in item
              ? item.name
              : null;
        return (
          controlName &&
          controlName in controls &&
          controls[controlName].validationErrors &&
          controls[controlName].validationErrors.length > 0
        );
      }),
    );

    if (!hasErrors) {
      sectionHasHadNoErrors.current[sectionId] = true;
    }

    let isInSubSection = false;
    const PanelChildren = (
      <>
        <StashFormDataContainer
          key={`sectionId-${sectionId}`}
          shouldStash={!isVisible}
          fieldNames={section.controlSetRows
            .flat()
            .map(item =>
              item && typeof item === 'object'
                ? 'name' in item
                  ? item.name
                  : ''
                : String(item || ''),
            )
            .filter(Boolean)}
        />
        {isVisible && (
          <div style={{ paddingLeft: theme.sizeUnit * 2 }}>
            {section.controlSetRows.map((controlSets, i) => {
              // Detect sub-section header rows (React elements with no name prop)
              const isSubSectionHeaderRow = controlSets.some(
                item =>
                  isValidElement(item) &&
                  !(item as React.ReactElement<Record<string, unknown>>).props
                    ?.name,
              );
              if (isSubSectionHeaderRow) {
                isInSubSection = true;
              }

              const renderedControls = controlSets
                .map(controlItem => {
                  if (!controlItem) {
                    // When the item is invalid
                    return null;
                  }
                  if (isValidElement(controlItem)) {
                    // When the item is a React element
                    const element = controlItem as React.ReactElement<
                      Record<string, unknown>
                    >;

                    const controlName = (element.props as { name: string })
                      .name;
                    if (!controlName) {
                      return element;
                    }
                    const controlState = controls[controlName];

                    return cloneElement(element, {
                      ...(element.props as Record<string, unknown>),
                      actions,
                      controls,
                      chart,
                      exploreState,
                      form_data,
                      ...(controlState && {
                        value: controlState.value,
                        validationErrors: controlState.validationErrors,
                        default: controlState.default,
                        onChange: (value: unknown, errors: unknown[]) =>
                          setControlValue(controlName, value, errors),
                      }),
                    });
                  }
                  if (
                    isCustomControlItem(controlItem) &&
                    controlItem.name !== 'datasource'
                  ) {
                    return renderControl(controlItem);
                  }
                  return null;
                })
                .filter(x => x !== null);
              // don't show the row if it is empty
              if (renderedControls.length === 0) {
                return null;
              }
              // Indent controls within sub-sections for visual hierarchy
              const paddingLeft =
                isInSubSection && !isSubSectionHeaderRow
                  ? theme.sizeUnit * 3
                  : 0;
              return paddingLeft ? (
                <div key={`controlsetrow-${i}`} style={{ paddingLeft }}>
                  <ControlRow controls={renderedControls} />
                </div>
              ) : (
                <ControlRow
                  key={`controlsetrow-${i}`}
                  controls={renderedControls}
                />
              );
            })}
          </div>
        )}
      </>
    );

    return {
      key: String(section.label),
      label: (
        <PanelHeader
          label={label}
          description={description}
          hasErrors={hasErrors}
        />
      ),
      children: PanelChildren,
      className: section.label ? '' : 'hidden-collapse-header',
      style: { display: isVisible ? 'block' : 'none' },
    };
  };

  const hasControlsTransferred =
    ensureIsArray(props.exploreState.controlsTransferred).length > 0;

  const DatasourceAlert = useCallback(
    () =>
      hasControlsTransferred ? (
        <ExploreAlert
          title={t('Keep control settings?')}
          bodyText={t(
            "You've changed datasets. Any controls with data (columns, metrics) that match this new dataset have been retained.",
          )}
          primaryButtonAction={handleContinueClick}
          secondaryButtonAction={handleClearFormClick}
          primaryButtonText={t('Continue')}
          secondaryButtonText={t('Clear form')}
          type="info"
        />
      ) : (
        <ExploreAlert
          title={t('No form settings were maintained')}
          bodyText={t(
            'We were unable to carry over any controls when switching to this new dataset.',
          )}
          primaryButtonAction={handleContinueClick}
          primaryButtonText={t('Continue')}
          type="warning"
        />
      ),
    [handleClearFormClick, handleContinueClick, hasControlsTransferred],
  );

  const dataTabHasHadNoErrors = useResetOnChangeRef(
    () => false,
    form_data.viz_type,
  );

  const dataTabTitle = useMemo(() => {
    if (!props.errorMessage) {
      dataTabHasHadNoErrors.current = true;
    }

    return (
      <>
        <span>{t('Data')}</span>
        {props.errorMessage && (
          <span
            css={(theme: SupersetTheme) => css`
              margin-left: ${theme.sizeUnit * 2}px;
            `}
          >
            {' '}
            <Tooltip
              id="query-error-tooltip"
              placement="right"
              title={props.errorMessage}
            >
              <Icons.ExclamationCircleOutlined
                data-test="query-error-tooltip-trigger"
                iconColor={theme.colorError}
                iconSize="s"
              />
            </Tooltip>
          </span>
        )}
      </>
    );
  }, [
    theme.colorErrorText,
    theme.colorWarningText,
    dataTabHasHadNoErrors,
    props.errorMessage,
  ]);

  const requiresSemanticReselection = Boolean(
    props.exploreState.datasource?.semantic_selection_version &&
    form_data.semantic_selection_version !==
      props.exploreState.datasource.semantic_selection_version,
  );
  const showCustomizeTab = customizeSections.length > 0;
  const showMatrixifyTab =
    !requiresSemanticReselection &&
    isFeatureEnabled(FeatureFlag.Matrixify) &&
    !MATRIXIFY_INCOMPATIBLE_CHARTS.has(form_data.viz_type as VizType);

  // Check if matrixify is enabled in form_data
  const matrixifyIsEnabled =
    form_data.matrixify_enable === true &&
    ((form_data.matrixify_mode_rows !== undefined &&
      form_data.matrixify_mode_rows !== 'disabled') ||
      (form_data.matrixify_mode_columns !== undefined &&
        form_data.matrixify_mode_columns !== 'disabled'));

  // Auto-switch to Matrixify tab when it's enabled
  useEffect(() => {
    if (requiresSemanticReselection) {
      setActiveTabKey(TABS_KEYS.DATA);
    } else if (showMatrixifyTab && matrixifyIsEnabled) {
      setActiveTabKey(TABS_KEYS.MATRIXIFY);
    }
  }, [requiresSemanticReselection, showMatrixifyTab, matrixifyIsEnabled]);

  // Check if matrixify sections have validation errors
  const matrixifyHasErrors = useMemo(() => {
    if (!showMatrixifyTab) return false;

    return matrixifySections.some(section =>
      section.controlSetRows.some(rows =>
        rows.some(item => {
          const controlName =
            typeof item === 'string'
              ? item
              : item && 'name' in item
                ? item.name
                : null;
          return (
            controlName &&
            controlName in props.controls &&
            props.controls[controlName].validationErrors &&
            props.controls[controlName].validationErrors.length > 0
          );
        }),
      ),
    );
  }, [showMatrixifyTab, matrixifySections, props.controls]);

  // Create Matrixify tab label with Beta tag and validation errors
  const matrixifyTabLabel = useMemo(
    () => (
      <>
        <span>{t('Matrixify')}</span>
        {matrixifyHasErrors && (
          <span
            css={(theme: SupersetTheme) => css`
              margin-left: ${theme.sizeUnit * 2}px;
            `}
          >
            {' '}
            <Tooltip
              id="matrixify-validation-error-tooltip"
              placement="right"
              title={t('This section contains validation errors')}
            >
              <Icons.ExclamationCircleOutlined
                data-test="matrixify-validation-error-tooltip-trigger"
                iconColor={theme.colorError}
                iconSize="s"
              />
            </Tooltip>
          </span>
        )}{' '}
        <Tooltip
          title={t(
            'This feature is experimental and may change or have limitations',
          )}
          placement="top"
        >
          <Label
            type="info"
            css={css`
              margin-left: ${theme.sizeUnit}px;
              font-size: ${theme.fontSizeSM}px;
            `}
          >
            {t('beta')}
          </Label>
        </Tooltip>
      </>
    ),
    [
      matrixifyHasErrors,
      theme.colorErrorText,
      theme.sizeUnit,
      theme.fontSizeSM,
    ],
  );

  const controlPanelRegistry = getChartControlPanelRegistry();
  if (!controlPanelRegistry.has(form_data.viz_type) && pluginContext.loading) {
    return <Loading />;
  }

  return (
    <>
      <Styles ref={containerRef}>
        <Tabs
          id={CONTROL_SECTIONS_ID}
          data-test="control-tabs"
          allowOverflow={false}
          activeKey={activeTabKey}
          onChange={(key: string) => setActiveTabKey(key)}
          items={[
            {
              key: TABS_KEYS.DATA,
              label: dataTabTitle,
              children: (
                <>
                  {requiresSemanticReselection && (
                    <ExploreAlert
                      title={t('Re-pick fields for this chart')}
                      bodyText={t(
                        "This chart was saved with an older format of field names for this semantic view, so the fields it refers to can't be confirmed. Re-pick the metrics and dimensions to keep using it. The saved chart doesn't change until you save.",
                      )}
                      primaryButtonText={t('Re-pick fields')}
                      primaryButtonAction={() =>
                        actions.resetSemanticSelections(form_data.slice_id)
                      }
                      type="warning"
                    />
                  )}
                  {showDatasourceAlert && <DatasourceAlert />}
                  {!requiresSemanticReselection && (
                    <Collapse
                      defaultActiveKey={expandedQuerySections}
                      {...(limitsOn
                        ? {
                            activeKey: openQuerySections,
                            onChange: (keys: string | string[]) =>
                              setOpenQuerySections(ensureIsArray(keys)),
                          }
                        : {})}
                      expandIconPosition="end"
                      ghost
                      bordered
                      items={querySections.map(
                        (section: ExpandedControlPanelSectionConfig) => {
                          const item = renderControlPanelSection(section);
                          return limitsOn
                            ? {
                                ...item,
                                forceRender: section.controlSetRows
                                  .flat()
                                  .some(
                                    control =>
                                      controlItemName(control) === focusControl,
                                  ),
                                children: (
                                  <div
                                    ref={node => {
                                      querySectionRefs.current[item.key] = node;
                                    }}
                                  >
                                    {item.children}
                                  </div>
                                ),
                              }
                            : item;
                        },
                      )}
                    />
                  )}
                </>
              ),
            },
            ...(showCustomizeTab
              ? [
                  {
                    key: TABS_KEYS.CUSTOMIZE,
                    label: t('Customize'),
                    children: (
                      <Collapse
                        defaultActiveKey={expandedCustomizeSections}
                        expandIconPosition="end"
                        ghost
                        bordered
                        items={customizeSections.map(renderControlPanelSection)}
                      />
                    ),
                  },
                ]
              : []),
            ...(showMatrixifyTab
              ? [
                  {
                    key: TABS_KEYS.MATRIXIFY,
                    label: matrixifyTabLabel,
                    children: (
                      <>
                        {/* Render Enable Matrixify control outside collapsible sections */}
                        {matrixifyEnableControl &&
                          (
                            matrixifyEnableControl as ControlPanelSectionConfig
                          ).controlSetRows.map(
                            (controlSetRow: CustomControlItem[], i: number) => (
                              <div
                                key={`matrixify-enable-${i}`}
                                css={css`
                                  padding: ${theme.sizeUnit * 4}px;
                                  border-bottom: 1px solid ${theme.colorBorder};
                                `}
                              >
                                {controlSetRow.map(
                                  (control: CustomControlItem, j: number) => {
                                    if (
                                      !control ||
                                      typeof control === 'string'
                                    ) {
                                      return null;
                                    }
                                    return (
                                      <div key={`control-${i}-${j}`}>
                                        {renderControl(control)}
                                      </div>
                                    );
                                  },
                                )}
                              </div>
                            ),
                          )}
                        <Collapse
                          defaultActiveKey={expandedMatrixifySections}
                          expandIconPosition="end"
                          ghost
                          bordered
                          items={matrixifySections.map(
                            renderControlPanelSection,
                          )}
                        />
                      </>
                    ),
                  },
                ]
              : []),
          ]}
        />
        <div css={actionButtonsContainerStyles}>
          <RunQueryButton
            describedBy={props.runQueryDescribedBy}
            onQuery={props.onQuery}
            onStop={props.onStop}
            errorMessage={props.buttonErrorMessage || props.errorMessage}
            loading={props.chart.chartStatus === 'loading'}
            isNewChart={!props.chart.queriesResponse}
            canStopQuery={props.canStopQuery}
            chartIsStale={props.chartIsStale}
          />
        </div>
      </Styles>
      {ConfirmModal}
    </>
  );
};

export default ControlPanelsContainer;
