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
  ControlSetItem,
  Dataset,
  semanticViewOrderByChoices,
} from '@superset-ui/chart-controls';
import { DatasourceType, VizType } from '@superset-ui/core';
import { t } from '@apache-superset/core/translation';
import { isEmpty } from 'lodash-es';
import { isAggMode, isRawMode } from './shared';

export const orderByControlSetItem: ControlSetItem = {
  name: 'order_by_cols',
  config: {
    type: 'SelectControl',
    label: t('Ordering'),
    description: t('Order results by selected columns'),
    multi: true,
    default: [],
    mapStateToProps: ({ datasource, controls }) => {
      // A semantic view can only order by columns in the query.
      if (datasource?.type === DatasourceType.SemanticView) {
        // A viz switch first builds these controls against the previous
        // chart's controls, whose Columns are missing or differ. Leave the
        // choices unset there so the saved Ordering is checked only against
        // this chart's Columns.
        if (
          !controls?.all_columns ||
          (controls.viz_type && controls.viz_type.value !== VizType.Handlebars)
        ) {
          return {};
        }
        return {
          choices: semanticViewOrderByChoices(controls?.all_columns?.value),
        };
      }
      return {
        choices: datasource?.hasOwnProperty('order_by_choices')
          ? (datasource as Dataset)?.order_by_choices
          : datasource?.columns || [],
      };
    },
    // Recompute the choices at render: restoring this chart from browser
    // history builds its controls in one pass, against the previous chart's
    // controls.
    shouldMapStateToProps: () => true,
    visibility: isRawMode,
    resetOnHide: false,
  },
};

export const orderDescendingControlSetItem: ControlSetItem = {
  name: 'order_desc',
  config: {
    type: 'CheckboxControl',
    label: t('Sort descending'),
    default: true,
    description: t('Whether to sort descending or ascending'),
    visibility: ({ controls }) =>
      !!(
        isAggMode({ controls }) &&
        controls?.timeseries_limit_metric.value &&
        !isEmpty(controls?.timeseries_limit_metric.value)
      ),
    resetOnHide: false,
  },
};
