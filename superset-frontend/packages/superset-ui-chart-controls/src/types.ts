/* eslint-disable camelcase */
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
import { ReactElement, ReactNode, ReactText, ComponentType } from 'react';

import type {
  AdhocColumn,
  Column,
  CurrencyFormatter,
  Currency,
  DatasourceType,
  DataRecord,
  DataRecordValue,
  JsonObject,
  JsonValue,
  Metric,
  NumberFormatter,
  QueryFormColumn,
  QueryFormData,
  QueryFormMetric,
  QueryResponse,
  TimeFormatter,
} from '@superset-ui/core';
import { type RGBColor } from '@superset-ui/core/components';
import { GenericDataType } from '@apache-superset/core/common';
import { sharedControls, sharedControlComponents } from './shared-controls';

export type { Metric } from '@superset-ui/core';
export type { ControlComponentProps } from './shared-controls/components/types';

// eslint-disable-next-line @typescript-eslint/no-explicit-any
type AnyDict = Record<string, any>;
interface Action {
  type: string;
}
interface AnyAction extends Action, AnyDict {}

export type SharedControls = typeof sharedControls;
export type SharedControlAlias = keyof typeof sharedControls;
export type SharedControlComponents = typeof sharedControlComponents;

/** ----------------------------------------------
 * Input data/props while rendering
 * ---------------------------------------------*/
export interface Owner {
  first_name: string;
  id: number;
  last_name: string;
  username: string;
  email?: string;
}

export type ColumnMeta = Omit<Column, 'id'> & {
  id?: number;
} & AnyDict;

export interface Dataset {
  semantic_selection_version?: string | null;
  id: number;
  type: DatasourceType;
  columns: ColumnMeta[];
  metrics: Metric[];
  column_formats: Record<string, string>;
  currency_formats?: Record<string, Currency>;
  verbose_map: Record<string, string>;
  main_dttm_col: string;
  currency_code_column?: string;
  // eg. ['["ds", true]', 'ds [asc]']
  order_by_choices?: [string, string][] | null;
  time_grain_sqla?: [string, string][];
  granularity_sqla?: string;
  datasource_name: string | null;
  name?: string;
  description: string | null;
  uid?: string;
  editors?: Owner[];
  filter_select?: boolean;
  filter_select_enabled?: boolean;
  column_names?: string[];
  catalog?: string;
  schema?: string;
  table_name?: string;
  database?: Record<string, unknown>;
  normalize_columns?: boolean;
  always_filter_main_dttm?: boolean;
  partition_column?: string | null;
  partition_mapped_column?: string | null;
  // Self-contained summary for the partition pruning indicator. Kept separate
  // from `columns` because the dashboard payload prunes columns no chart
  // references, and the partition column is typically referenced by none.
  partition_filter_mapping?: PartitionFilterMapping | null;
  extra?: object | string;
  /**
   * Stable string values of the features a semantic view's provider declares.
   * Only present for semantic views; absent elsewhere.
   */
  semantic_view_features?: string[];
}

export interface PartitionFilterMapping {
  partition_column: string;
  mapped_column: string | null;
  active: boolean;
  /**
   * Whether the last probe of this transform produced a mirror. `active` is a
   * parse, which a misspelled function clears happily, so this is the weaker
   * claim that only the engine can answer. `null`/absent means nothing has
   * probed yet -- honest on a cold cache, and deliberately not `false`.
   */
  evaluable?: boolean | null;
  /** Whether the owner declared the value transform order-preserving. */
  is_monotonic: boolean;
  /**
   * Backend `FilterOperator` values (`==`, `IN`, `TEMPORAL_RANGE`, ...) whose
   * predicates this mapping mirrors. Computed server-side from
   * `is_monotonic` so the operator matrix lives in one place.
   */
  mirrorable_operators: string[];
  /**
   * How much of a filter's value this engine compares on the mapped column.
   * `day` means a `DATE`-typed column whose comparison drops the time of day,
   * so an `=` or `IN` carrying one is declined server-side -- see
   * `hasMirrorableValue`.
   */
  literal_resolution?: 'full' | 'second' | 'day';
  /**
   * Whether the engine compares the mapped column as a date or timestamp.
   * There a value the server cannot read as an instant is declined at every
   * resolution -- see `hasMirrorableValue`. A `TIMESTAMP` and a text column
   * both report `full` resolution, so `literal_resolution` cannot tell them
   * apart.
   */
  mapped_column_is_temporal?: boolean;
  /**
   * Characters this database's driver and engine do not spell the same way in
   * a string literal, so a filter value carrying one is declined server-side
   * -- see `hasMirrorableValue`. Computed server-side because it is a property
   * of the driver and engine pair, which the client cannot see.
   */
  unmirrorable_value_chars?: string[];
}

export interface ControlPanelState {
  compatibility?: import('./utils/semanticGrainChoices').SemanticGrainState['compatibility'];
  slice: {
    slice_id: number;
  };
  form_data: QueryFormData;
  datasource: Dataset | QueryResponse | null;
  controls: ControlStateMapping;
  common: JsonObject;
  metadata?: JsonObject | null;
  initialTimeRange?: string | null;
}

/**
 * The action dispatcher will call Redux `dispatch` internally and return what's
 * returned from `dispatch`, which by default is the original or another action.
 */
export interface ActionDispatcher<
  ARGS extends unknown[],
  A extends Action = AnyAction,
> {
  (...args: ARGS): A;
}

/**
 * Mapping of action dispatchers
 */
export interface ControlPanelActionDispatchers {
  setDatasource: ActionDispatcher<[Dataset]>;
}

/**
 * Additional control props obtained from `mapStateToProps`.
 */
export type ExtraControlProps = {
  value?: JsonValue;
} & AnyDict;

// Ref: superset-frontend/src/explore/store.ts
export type ControlState<
  T = ControlType,
  O extends SelectOption = SelectOption,
> = ControlConfig<T, O> & ExtraControlProps;

export interface ControlStateMapping {
  [key: string]: ControlState;
}

// Ref: superset-frontend/src/explore/components/ControlPanelsContainer.tsx
export interface ControlPanelsContainerProps extends AnyDict {
  actions: ControlPanelActionDispatchers;
  controls: ControlStateMapping;
  exportState: AnyDict;
  form_data: QueryFormData;
}

/** ----------------------------------------------
 * Config for a chart Control
 * ---------------------------------------------*/

// Ref: superset-frontend/src/explore/components/controls/index.ts
export type InternalControlType =
  | 'AnnotationLayerControl'
  | 'BoundsControl'
  | 'CheckboxControl'
  | 'CollectionControl'
  | 'ColorPickerControl'
  | 'ColorSchemeControl'
  | 'DatasourceControl'
  | 'DateFilterControl'
  | 'FixedOrMetricControl'
  | 'ColorBreakpointsControl'
  | 'HeaderGroupsControl'
  | 'HiddenControl'
  | 'JSEditorControl'
  | 'LevelsControl'
  | 'SelectAsyncControl'
  | 'SelectControl'
  | 'SliderControl'
  | 'SpatialControl'
  | 'TextAreaControl'
  | 'TextControl'
  | 'TimeSeriesColumnControl'
  | 'ViewportControl'
  | 'VizTypeControl'
  | 'MetricsControl'
  | 'AdhocFilterControl'
  | 'FilterBoxItemControl'
  | 'DndColumnSelect'
  | 'DndFilterSelect'
  | 'DndMetricSelect'
  | 'CurrencyControl'
  | 'InputNumber'
  | 'Checkbox'
  | 'Select'
  | 'Slider'
  | 'Input'
  | keyof SharedControlComponents; // expanded in `expandControlConfig`

// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type ControlType = InternalControlType | ComponentType<any>;

export type TabOverride = 'data' | 'customize' | 'matrixify' | boolean;

/**
 * Control config specifying how chart controls appear in the control panel, all
 * these configs will be passed to the UI component for control as props.
 *
 * - type: the control type, referencing a React component of the same name
 * - label: the label as shown in the control's header. When the value involves
 *   `t()`/`tn()`, prefer the arrow-function form (`label: () => t('Foo')`) so
 *   the lookup runs at render time rather than at module load — eager
 *   `label: t('Foo')` captures the fallback language before i18n initializes
 *   and does not update on runtime language change. The
 *   `i18n-strings/no-eager-t-in-config` lint rule autofixes this.
 * - description: shown in the info tooltip of the control's header. Same
 *   lazy-form guidance as `label`.
 * - default: the default value when opening a new chart, or changing visualization type
 * - renderTrigger: a bool that defines whether the visualization should be re-rendered
 *    when changed. This should `true` for controls that only affect the rendering (client side)
 *    and don't affect the query or backend data processing as those require to re run a query
 *    and fetch the data
 * - validators: an array of functions that will receive the value of the component and
 *    should return error messages when the value is not valid. The error message gets
 *    bubbled up to the control header, section header and query panel header.
 * - warning: text shown as a tooltip on a warning icon in the control's header
 * - error: text shown as a tooltip on a error icon in the control's header
 * - shouldMapStateToProps: a function that receives the previous and current app state
 *   and determines if the control needs to recalculate it's props based on the new state.
 * - mapStateToProps: a function that receives the App's state and return an object of k/v
 *    to overwrite configuration at runtime. This is useful to alter a component based on
 *    anything external to it, like another control's value. For instance it's possible to
 *    show a warning based on the value of another component. It's also possible to bind
 *    arbitrary data from the redux store to the component this way.
 * - tabOverride: set to 'data' if you want to force a renderTrigger to show up on the `Data`
     tab, or 'customize' if you want it to show up on that tam. Otherwise sections with ALL
     `renderTrigger: true` components will show up on the `Customize` tab.
 * - visibility: a function that uses control panel props to check whether a control should
 *    be visible.
 */
export interface BaseControlConfig<
  T extends ControlType = ControlType,
  O extends SelectOption = SelectOption,
  V = JsonValue,
> extends AnyDict {
  type: T;
  label?:
    | ReactNode
    | ((
        state: ControlPanelState,
        controlState: ControlState,
        // TODO: add strict `chartState` typing (see superset-frontend/src/explore/types)
        chartState?: AnyDict,
      ) => ReactNode);
  description?:
    | ReactNode
    | ((
        state: ControlPanelState,
        controlState: ControlState,
        // TODO: add strict `chartState` typing (see superset-frontend/src/explore/types)
        chartState?: AnyDict,
      ) => ReactNode);
  default?: V;
  initialValue?: V;
  renderTrigger?: boolean;
  validators?: ControlValueValidator<T, O, V>[];
  warning?: ReactNode;
  error?: ReactNode;
  /**
   * Names of *other* controls whose value this control's validation or
   * `mapStateToProps` depends on. When one of them changes, the explore reducer
   * rebuilds this control against the new form data.
   *
   * A control must not name itself: the rebuild reuses the value held before
   * the action, so a self-naming control overwrites the value that action just
   * set. Use `shouldMapStateToProps` to recompute a control's own props.
   */
  validationDependencies?: string[];
  /**
   * For a Sort by control: the controls that hold the chart's metrics. On a
   * semantic view, Sort by offers only those metrics, and removing the sorted
   * metric from them clears the sort. Set it with `sortBySelectedMetrics`, which
   * also lists them in `validationDependencies`. `null` (set by
   * `sortByAnyMetric`) keeps every metric on offer.
   */
  selectedMetricControls?: string[] | null;
  /**
   * Add additional props to chart control.
   */
  shouldMapStateToProps?: (
    prevState: ControlPanelState,
    state: ControlPanelState,
    controlState: ControlState,
    // TODO: add strict `chartState` typing (see superset-frontend/src/explore/types)
    chartState?: AnyDict,
  ) => boolean;
  mapStateToProps?: (
    state: ControlPanelState,
    controlState: ControlState,
    // TODO: add strict `chartState` typing (see superset-frontend/src/explore/types)
    chartState?: AnyDict,
  ) => ExtraControlProps;
  visibility?: (
    props: ControlPanelsContainerProps,
    controlData: AnyDict,
  ) => boolean;
  disableStash?: boolean;
  hidden?:
    | boolean
    | ((props: ControlPanelsContainerProps, controlData: AnyDict) => boolean);
}

export interface ControlValueValidator<
  T = ControlType,
  O extends SelectOption = SelectOption,
  V = unknown,
> {
  (value: V, state?: ControlState<T, O>): boolean | string;
}

/** --------------------------------------------
 * Additional Config for specific control Types
 * --------------------------------------------- */
export type SelectOption = AnyDict | string | [ReactText, ReactNode];

export type SelectControlType =
  | 'SelectControl'
  | 'SelectAsyncControl'
  | 'MetricsControl'
  | 'FixedOrMetricControl'
  | 'AdhocFilterControl'
  | 'FilterBoxItemControl';

export interface FilterOption<T extends SelectOption> {
  label: string;
  value: string;
  data: T;
}

export interface SelectControlConfig<
  O extends SelectOption = SelectOption,
  T extends SelectControlType = SelectControlType,
> extends BaseControlConfig<T, O> {
  clearable?: boolean;
  freeForm?: boolean;
  multi?: boolean;
  valueKey?: string;
  labelKey?: string;
  options?: O[];
  optionRenderer?: (option: O) => ReactNode;
  valueRenderer?: (option: O) => ReactNode;
  filterOption?:
    | ((option: FilterOption<O>, rawInput: string) => boolean)
    | null;
}

export type SharedControlConfig<
  T extends InternalControlType = InternalControlType,
  O extends SelectOption = SelectOption,
> = T extends SelectControlType
  ? SelectControlConfig<O, T>
  : BaseControlConfig<T>;

/** --------------------------------------------
 * Custom controls
 * --------------------------------------------- */
export type CustomControlConfig<P = {}> = BaseControlConfig<ComponentType<P>> &
  // Control supplies onChange and hovered when rendering a custom component.
  Omit<P, 'onChange' | 'hovered'>;

// Catch-all ControlConfig
//  - if T is known control types, return SharedControlConfig,
//  - if T is object, assume a CustomComponent
//  - otherwise assume it's a custom component control
export type ControlConfig<
  T = AnyDict,
  O extends SelectOption = SelectOption,
> = T extends InternalControlType
  ? SharedControlConfig<T, O>
  : T extends object
    ? CustomControlConfig<T> // eslint-disable-next-line @typescript-eslint/no-explicit-any
    : CustomControlConfig<any>;

/** ===========================================================
 * Chart plugin control panel config
 * ========================================================= */
export type SharedSectionAlias =
  | 'annotations'
  | 'colorScheme'
  | 'datasourceAndVizType'
  | 'sqlaTimeSeries'
  | 'NVD3TimeSeries';

export interface OverrideSharedControlItem<
  A extends SharedControlAlias = SharedControlAlias,
> {
  name: A;
  override: Partial<SharedControls[A]>;
}

export type CustomControlItem = {
  name: string;
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  config: BaseControlConfig<any, any, any>;
};

export const isCustomControlItem = (obj: unknown): obj is CustomControlItem =>
  typeof obj === 'object' &&
  obj !== null &&
  typeof ('name' in obj && obj.name) === 'string' &&
  typeof ('config' in obj && obj.config) === 'object' &&
  (obj as CustomControlItem).config !== null;

// use ReactElement instead of ReactNode because `string`, `number`, etc. may
// interfere with other ControlSetItem types
export type ExpandedControlItem = CustomControlItem | ReactElement | null;

export type ControlSetItem =
  | SharedControlAlias
  | OverrideSharedControlItem
  | ExpandedControlItem;

export type ControlSetRow = ControlSetItem[];

// Ref: superset-frontend/src/explore/components/ControlPanelsContainer.tsx
export interface ControlPanelSectionConfig {
  label?: ReactNode;
  description?: ReactNode;
  expanded?: boolean;
  tabOverride?: TabOverride;
  controlSetRows: ControlSetRow[];
  visibility?: (
    props: ControlPanelsContainerProps,
    controlData: AnyDict,
  ) => boolean;
}

export interface StandardizedControls {
  metrics: QueryFormMetric[];
  columns: QueryFormColumn[];
}

export interface StandardizedFormDataInterface {
  // Controls not used in the current viz
  controls: StandardizedControls;
  // Transformation history
  memorizedFormData: Map<string, QueryFormData>;
}

export type QueryStandardizedFormData = QueryFormData & {
  standardizedFormData: StandardizedFormDataInterface;
};

export const isStandardizedFormData = (
  formData: QueryFormData,
): formData is QueryStandardizedFormData =>
  formData?.standardizedFormData?.controls &&
  formData?.standardizedFormData?.memorizedFormData &&
  Array.isArray(formData.standardizedFormData.controls.metrics) &&
  Array.isArray(formData.standardizedFormData.controls.columns);

export interface ControlPanelConfig {
  controlPanelSections: (ControlPanelSectionConfig | null)[];
  controlOverrides?: ControlOverrides;
  sectionOverrides?: SectionOverrides;
  onInit?: (state: ControlStateMapping) => void;
  formDataOverrides?: (formData: QueryFormData) => QueryFormData;
}

export type ControlOverrides = {
  [P in SharedControlAlias]?: Partial<SharedControls[P]>;
};

export type SectionOverrides = {
  [P in SharedSectionAlias]?: Partial<ControlPanelSectionConfig>;
};

export enum Comparator {
  None = 'None',
  GreaterThan = '>',
  LessThan = '<',
  GreaterOrEqual = '≥',
  LessOrEqual = '≤',
  Equal = '=',
  NotEqual = '≠',
  Between = '< x <',
  BetweenOrEqual = '≤ x ≤',
  BetweenOrLeftEqual = '≤ x <',
  BetweenOrRightEqual = '< x ≤',
  BeginsWith = 'begins with',
  EndsWith = 'ends with',
  Containing = 'containing',
  NotContaining = 'not containing',
  IsTrue = 'is true',
  IsFalse = 'is false',
  IsNull = 'is null',
  IsNotNull = 'is not null',
}

export const MultipleValueComparators = [
  Comparator.Between,
  Comparator.BetweenOrEqual,
  Comparator.BetweenOrLeftEqual,
  Comparator.BetweenOrRightEqual,
];

export enum BoundUnit {
  Value = 'value',
  Percent = 'percent',
}

export enum PercentDenominator {
  Sum = 'sum',
  Max = 'max',
}

// How the main condition and the additional condition are combined
export enum ConditionJoin {
  And = 'AND',
  Or = 'OR',
}

// One comparison, same fields as the main condition of a rule
export type FormattingCondition = {
  column?: string;
  operator?: Comparator;
  targetValue?: number | string;
  targetValueLeft?: number;
  targetValueRight?: number;
};

export type ConditionalFormattingConfig = {
  operator?: Comparator;
  targetValue?: number | string;
  targetValueLeft?: number;
  targetValueRight?: number;
  column?: string;
  colorScheme?: RGBColor | string;
  toAllRow?: boolean;
  toTextColor?: boolean;
  useGradient?: boolean;
  columnFormatting?: string;
  objectFormatting?: ObjectFormattingEnum;
  minBound?: number;
  maxBound?: number;
  centerValue?: number;
  lowColor?: RGBColor | string;
  midColor?: RGBColor | string;
  highColor?: RGBColor | string;
  boundUnit?: BoundUnit;
  percentDenominator?: PercentDenominator;
  additionalCondition?: FormattingCondition;
  conditionJoin?: ConditionJoin;
  icon?: FormattingIcon;
  iconAlign?: FormattingIconAlign;
};

/**
 * Icons that a conditional formatting rule can show next to a cell value.
 * The key identifies the icon only; its shape and theme color are resolved
 * in `getIconFormatters`.
 */
export enum FormattingIcon {
  None = 'none',
  CaretUp = 'caretUp',
  ArrowRight = 'arrowRight',
  CaretDown = 'caretDown',
  Check = 'check',
  Warning = 'warning',
  Close = 'close',
  CheckCircle = 'checkCircle',
  WarningCircle = 'warningCircle',
  CloseCircle = 'closeCircle',
}

export type FormattingIconAlign = 'prefix' | 'suffix';

export type IconFormatters = {
  column: string;
  columnFormatting?: string;
  iconAlign: FormattingIconAlign;
  getIconFromValue: (
    value: number | string | boolean | null,
  ) => FormattingIcon | undefined;
  /** Set for rules with a second condition, which are evaluated per row. */
  getIconFromRow?: (row: DataRecord) => FormattingIcon | undefined;
}[];

export type ColorFormatters = {
  column: string;
  toAllRow?: boolean;
  toTextColor?: boolean;
  columnFormatting?: string;
  objectFormatting?: ObjectFormattingEnum;
  // Carried so a consumer can tell whether the rule compares numerically or as
  // text before deciding how to hand the value to getColorFromValue.
  operator?: Comparator;
  // A text column stores its target as a string, and Equal compares it
  // strictly, so the consumer has to know which kind it is holding.
  targetValue?: number | string;
  getColorFromValue: (
    value: number | string | boolean | null,
  ) => string | undefined;
  // Color for a whole row, used by rules with an additional condition
  getColorFromRow?: (row: DataRecord) => string | undefined;
}[];

export type ResolvedColorFormatterResult = {
  backgroundColor?: string;
  color?: string;
};

export function isColumnMeta(column: AnyDict): column is ColumnMeta {
  return !!column && 'column_name' in column;
}

export function isSavedExpression(
  column: AdhocColumn | ColumnMeta,
): column is ColumnMeta {
  return (
    'column_name' in column && 'expression' in column && !!column.expression
  );
}

export function isControlPanelSectionConfig(
  section: ControlPanelSectionConfig | null,
): section is ControlPanelSectionConfig {
  return section !== null;
}

export function isDataset(
  datasource: Dataset | QueryResponse | null | undefined,
): datasource is Dataset {
  return (
    !!datasource && 'columns' in datasource && !('sqlEditorId' in datasource)
  );
}

export function isQueryResponse(
  datasource: Dataset | QueryResponse | null | undefined,
): datasource is QueryResponse {
  return !!datasource && 'results' in datasource && 'sqlEditorId' in datasource;
}

export enum SortSeriesType {
  Name = 'name',
  Max = 'max',
  Min = 'min',
  Sum = 'sum',
  Avg = 'avg',
}

export type LegendPaddingType = {
  top?: number;
  bottom?: number;
  left?: number;
  right?: number;
};

export type SortSeriesData = {
  sort_series_type: SortSeriesType;
  sort_series_ascending: boolean;
};

export type ControlFormValueValidator<V> = (value: V) => string | false;

export type ControlFormItemSpec<T extends ControlType = ControlType> = {
  controlType: T;
  label: ReactNode;
  description: ReactNode;
  placeholder?: string;
  validators?: ControlFormValueValidator<any>[];
  width?: number | string;
  /**
   * Time to delay change propagation.
   */
  debounceDelay?: number;
} & (T extends 'Select'
  ? {
      allowNewOptions?: boolean;
      options: any;
      value?: string;
      defaultValue?: string;
      creatable?: boolean;
      minWidth?: number | string;
      validators?: ControlFormValueValidator<string>[];
      tokenSeparators?: string[];
    }
  : T extends 'RadioButtonControl'
    ? {
        options: [string, ReactNode][];
        value?: string;
        defaultValue?: string;
      }
    : T extends 'Checkbox'
      ? {
          value?: boolean;
          defaultValue?: boolean;
        }
      : T extends 'InputNumber' | 'Slider'
        ? {
            min?: number;
            max?: number;
            step?: number;
            value?: number;
            defaultValue?: number;
            validators?: ControlFormValueValidator<number>[];
          }
        : T extends 'Input'
          ? {
              controlType: 'Input';
              value?: string;
              defaultValue?: string;
              validators?: ControlFormValueValidator<string>[];
            }
          : T extends 'CurrencyControl'
            ? {
                controlType: 'CurrencyControl';
                value?: Currency;
                defaultValue?: Currency;
              }
            : {});

export enum ObjectFormattingEnum {
  BACKGROUND_COLOR = 'BACKGROUND_COLOR',
  TEXT_COLOR = 'TEXT_COLOR',
  CELL_BAR = 'CELL_BAR',
  ENTIRE_ROW = 'ENTIRE_ROW',
}

export enum ColorSchemeEnum {
  Green = 'Green',
  Red = 'Red',
}

/** ----------------------------------------------
 * Shared Table Chart Types
 * Used by plugin-chart-table and plugin-chart-ag-grid-table
 * --------------------------------------------- */

export type CustomFormatter = (value: DataRecordValue) => string;

export type BasicColorFormatterType = {
  backgroundColor: string;
  arrowColor: string;
  mainArrow: string;
};

export type SortByItem = {
  id: string;
  key: string;
  desc?: boolean;
};

export type SearchOption = {
  value: string;
  label: string;
};

export interface ServerPaginationData {
  pageSize?: number;
  currentPage?: number;
  sortBy?: SortByItem[];
  searchText?: string;
  searchColumn?: string;
}

export type TableColumnConfig = {
  d3NumberFormat?: string;
  // Allow null to match JSON round-trips, where an unset value deserializes
  // from the metadata DB as `null` rather than `undefined`.
  d3SmallNumberFormat?: string | null;
  d3TimeFormat?: string;
  columnWidth?: number;
  horizontalAlign?: 'left' | 'right' | 'center';
  showCellBars?: boolean;
  alignPositiveNegative?: boolean;
  colorPositiveNegative?: boolean;
  truncateLongCells?: boolean;
  currencyFormat?: Currency;
  visible?: boolean;
  customColumnName?: string;
  displayTypeIcon?: boolean;
};

export interface DataColumnMeta {
  // `key` is what is called `label` in the input props
  key: string;
  // `label` is verbose column name used for rendering
  label: string;
  // `originalLabel` preserves the original label when time comparison transforms the labels
  originalLabel?: string;
  dataType: GenericDataType;
  formatter?:
    | TimeFormatter
    | NumberFormatter
    | CustomFormatter
    | CurrencyFormatter;
  isMetric?: boolean;
  isPercentMetric?: boolean;
  isNumeric?: boolean;
  config?: TableColumnConfig;
  isChildColumn?: boolean;
  description?: string;
  currencyCodeColumn?: string;
  isFilterable?: boolean;
}
