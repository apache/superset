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
import { omit } from 'lodash-es';
import {
  ensureIsArray,
  getChartControlPanelRegistry,
  JsonValue,
  QueryFormColumn,
  QueryFormData,
  QueryFormMetric,
} from '@superset-ui/core';
import {
  ControlStateMapping,
  getStandardizedControls,
  isStandardizedFormData,
  StandardizedControls,
  StandardizedFormDataInterface,
} from '@superset-ui/chart-controls';
import { getControlsState } from 'src/explore/store';
import { getFormDataFromControls } from './getFormDataFromControls';

export const sharedMetricsKey = [
  'metric', // via sharedControls, scalar
  'metrics', // via sharedControls, array
  'metric_2', // via sharedControls, scalar
  'size', // via sharedControls, scalar
  'x', // via sharedControls, scalar
  'y', // via sharedControls, scalar
  'secondary_metric', // via sharedControls, scalar
  'open', // candlestick
  'close', // candlestick
  'high', // candlestick
  'low', // candlestick
];
export const sharedColumnsKey = [
  'groupby', // via sharedControls, array
  'columns', // via sharedControls, array
  'groupbyColumns', // via pivot table v2, array
  'groupbyRows', // via pivot table v2, array
  'entity', // via sharedControls, scalar
  'series', // via sharedControls, scalar
  'series_columns', // via sharedControls, array
];

export const publicControls = [
  // time section
  'granularity_sqla', // via sharedControls
  'time_grain_sqla', // via sharedControls
  'time_range', // via sharedControls
  // filters
  'adhoc_filters', // via sharedControls
  // subquery limit(series limit)
  'limit', // via sharedControls
  // order by clause
  'timeseries_limit_metric', // via sharedControls
  'series_limit_metric', // via sharedControls
  // desc or asc in order by clause
  'order_desc', // via sharedControls
  // outer query limit
  'row_limit', // via sharedControls
  // x asxs column
  'x_axis', // via sharedControls
  // advanced analytics - rolling window
  'rolling_type', // via sections.advancedAnalytics
  'rolling_periods', // via sections.advancedAnalytics
  'min_periods', // via sections.advancedAnalytics
  // advanced analytics - time comparison
  'time_compare', // via sections.advancedAnalytics
  'comparison_type', // via sections.advancedAnalytics
  // advanced analytics - resample
  'resample_rule', // via sections.advancedAnalytics
  'resample_method', // via sections.advancedAnalytics
  'resample_fill_time_range', // via sections.advancedAnalytics
  // advanced analytics - trend line
  'show_linear_trend', // via sections.advancedAnalytics
  // dashboard context
  'dashboardId', // preserve dashboard context when changing viz type
];

export interface StandardizedFormDataExploreState {
  form_data: QueryFormData;
  controls?: ControlStateMapping | Record<string, unknown>;
  datasource?: { type: string } | { type: string; [key: string]: unknown };
  common?: {
    conf: {
      DEFAULT_VIZ_TYPE?: string;
    };
  };
  compatibility?: unknown;
}

export interface TransformedFormData {
  formData: QueryFormData;
  controlsState: ControlStateMapping;
}

export class StandardizedFormData {
  private sfd: StandardizedFormDataInterface;

  constructor(sourceFormData: QueryFormData) {
    /*
     * Support form_data for smooth switching between different viz
     * */
    const formData = Object.freeze(sourceFormData);

    // generates an ordered map, the key is viz_type and the value is form_data. the last item is current viz.
    const mfd = formData?.standardizedFormData?.memorizedFormData;
    const vizType = formData.viz_type;
    let memorizedFormData = new Map<string, QueryFormData>();
    let controls: StandardizedControls;
    if (
      Array.isArray(mfd) &&
      mfd.length > 0 &&
      formData.datasource === mfd.slice(-1)[0][1]?.datasource
    ) {
      memorizedFormData = new Map(
        formData.standardizedFormData.memorizedFormData,
      );
      if (memorizedFormData.has(vizType)) {
        memorizedFormData.delete(vizType);
      }
      memorizedFormData.set(vizType, formData);
      controls = StandardizedFormData.getStandardizedControls(formData);
    } else {
      // reset the `memorizedFormData` if a request between different datasource.
      const restFormData = omit(
        formData,
        'standardizedFormData',
      ) as QueryFormData;
      memorizedFormData.set(vizType, restFormData);
      controls = StandardizedFormData.getStandardizedControls(restFormData);
    }

    this.sfd = {
      controls,
      memorizedFormData,
    };
  }

  static getStandardizedControls(
    formData: QueryFormData,
  ): StandardizedControls {
    // 1. initial StandardizedControls
    const controls: StandardizedControls = {
      metrics: [],
      columns: [],
    };

    // 2. collect current sharedControls
    Object.entries(formData).forEach(([key, value]) => {
      if (sharedMetricsKey.includes(key)) {
        controls.metrics.push(...ensureIsArray<QueryFormMetric>(value));
      }
      if (sharedColumnsKey.includes(key)) {
        controls.columns.push(...ensureIsArray<QueryFormColumn>(value));
      }
    });

    // 3. append inherit sharedControls
    if (isStandardizedFormData(formData)) {
      const { metrics, columns } = formData.standardizedFormData.controls;
      controls.metrics.push(...metrics);
      controls.columns.push(...columns);
    }

    return controls;
  }

  // Time shifts only meaningful for viz types whose "Time shift" control offers
  // them (Big Number / Table period-over-period). Other viz types reuse the same
  // `time_compare` key without these choices.
  private static specialTimeShifts = ['inherit', 'custom'];

  // Drop `time_compare` markers the target viz can't honor so they don't carry
  // over as un-removable tags when switching chart types.
  static dropUnsupportedTimeShifts(
    controlsState: Record<string, unknown>,
  ): void {
    const control = controlsState?.time_compare as
      | { value?: unknown; choices?: unknown }
      | undefined;
    if (!control || !Array.isArray(control.value)) {
      return;
    }
    const supportedChoices = new Set(
      ensureIsArray(control.choices)
        .filter(
          (choice): choice is [string, string] =>
            Array.isArray(choice) && typeof choice[0] === 'string',
        )
        .map(choice => choice[0]),
    );
    const filtered = control.value.filter(
      (shift: unknown) =>
        typeof shift !== 'string' ||
        !StandardizedFormData.specialTimeShifts.includes(shift) ||
        supportedChoices.has(shift),
    );
    if (filtered.length !== control.value.length) {
      control.value = filtered.length ? filtered : null;
    }
  }

  private getLatestFormData(vizType: string): QueryFormData {
    if (this.has(vizType)) {
      return this.get(vizType);
    }
    return this.memorizedFormData.slice(-1)[0][1];
  }

  private get standardizedControls() {
    return this.sfd.controls;
  }

  private get memorizedFormData() {
    return Array.from(this.sfd.memorizedFormData.entries());
  }

  serialize() {
    return {
      controls: this.standardizedControls,
      memorizedFormData: this.memorizedFormData,
    };
  }

  has(vizType: string): boolean {
    return this.sfd.memorizedFormData.has(vizType);
  }

  get(vizType: string): QueryFormData {
    return this.sfd.memorizedFormData.get(vizType) as QueryFormData;
  }

  transform(
    targetVizType: string,
    exploreState: StandardizedFormDataExploreState,
  ): TransformedFormData {
    /*
     * Transform form_data between different viz. Return new form_data and controlsState.
     * 1. get memorized form_data by viz type or get previous form_data
     * 2. collect public control values
     * 3. generate initial targetControlsState
     * 4. attach `standardizedFormData` to the initial form_data
     * 5. call formDataOverrides to transform initial form_data if the plugin was defined
     * 6. use final form_data to generate controlsState
     * 7. to refresh validator message
     * */
    const latestFormData = this.getLatestFormData(targetVizType);
    const publicFormData: Record<string, JsonValue | undefined> = {};
    publicControls.forEach(key => {
      if (key in exploreState.form_data) {
        publicFormData[key] = exploreState.form_data[key];
      }
    });
    const datasource = exploreState.datasource ?? {
      type: latestFormData.datasource?.split('__')[1] ?? '',
      columns: [],
      metrics: [],
    };
    const controlsStateArg = {
      ...exploreState,
      datasource,
    } as Parameters<typeof getControlsState>[0];
    const targetControlsState = getControlsState(controlsStateArg, {
      ...latestFormData,
      ...publicFormData,
      viz_type: targetVizType,
    });
    StandardizedFormData.dropUnsupportedTimeShifts(targetControlsState);
    const targetFormData = {
      ...getFormDataFromControls(targetControlsState as ControlStateMapping),
      // Preserve dashboard context when switching viz types.
      ...(publicFormData.dashboardId && {
        dashboardId: publicFormData.dashboardId,
      }),
      standardizedFormData: this.serialize(),
    };

    let rv: TransformedFormData = {
      formData: targetFormData,
      controlsState: targetControlsState as ControlStateMapping,
    };

    const controlPanel = getChartControlPanelRegistry().get(targetVizType);
    if (controlPanel?.formDataOverrides) {
      getStandardizedControls().setStandardizedControls(targetFormData);
      const transformed = {
        ...controlPanel.formDataOverrides(targetFormData),
        standardizedFormData: {
          controls: { ...getStandardizedControls().controls },
          memorizedFormData: this.memorizedFormData,
        },
      };
      getStandardizedControls().clear();
      rv = {
        formData: transformed,
        controlsState: getControlsState(
          controlsStateArg,
          transformed,
        ) as ControlStateMapping,
      };
    }

    // refresh validator message against the target chart's form data, so a
    // control that reads other controls' values sees the new chart's values
    rv.controlsState = getControlsState(
      {
        ...controlsStateArg,
        controls: rv.controlsState,
        // Keep dashboard colour context and legacy time fields that the
        // target's adhoc-filter initializer needs but may not have as controls.
        form_data: {
          ...Object.fromEntries(
            Object.entries(exploreState.form_data ?? {}).filter(([key]) =>
              [
                'dashboard_color_scheme',
                'label_colors',
                'shared_label_colors',
                'map_label_colors',
                'color_namespace',
                'granularity_sqla',
                'time_range',
              ].includes(key),
            ),
          ),
          ...rv.formData,
        },
      } as Parameters<typeof getControlsState>[0],
      rv.formData as Parameters<typeof getControlsState>[1],
    ) as ControlStateMapping;
    return rv;
  }
}
