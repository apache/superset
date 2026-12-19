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
import { JsonObject, StrictJsonValue } from '@superset-ui/core';
import { GenericDataType } from '@apache-superset/core/common';
import { ControlFormItemSpec } from '@superset-ui/chart-controls';
import {
  SHARED_COLUMN_CONFIG_PROPS,
  SharedColumnConfigProp,
} from './constants';
import { ControlFormItemComponents } from './ControlForm';

/**
 * Column formatting configs.
 */
export type ColumnConfig = {
  [
    key in SharedColumnConfigProp
  ]?: (typeof SHARED_COLUMN_CONFIG_PROPS)[key]['value'];
} & Record<string, StrictJsonValue>;

/**
 * All required info about a column to render the
 * formatting.
 */
export interface ColumnConfigInfo {
  isChildColumn: boolean;
  isTimeComparisonColumn: boolean;
  key: string;
  name: string;
  type?: GenericDataType;
  config: JsonObject;
}

type ControlFormItemType = keyof typeof ControlFormItemComponents;

/**
 * Only checkboxes render the reset action, so only they accept `resettable`.
 */
type ResettableSpec =
  | {
      controlType: 'Checkbox';
      /**
       * Marks a checkbox whose value mirrors a chart-level option: when the
       * per-column value is an explicit override, the popover offers a reset
       * action that deletes the key from column_config so the column follows
       * the chart-level setting again.
       */
      resettable?: boolean;
    }
  | {
      controlType: Exclude<ControlFormItemType, 'Checkbox'>;
      resettable?: never;
    };

export type ControlFormItemDefaultSpec =
  ControlFormItemSpec<ControlFormItemType> & ResettableSpec;

export type ColumnConfigFormItem =
  | SharedColumnConfigProp
  | {
      name: SharedColumnConfigProp;
      override: Partial<ControlFormItemDefaultSpec>;
    }
  | { name: string; config: ControlFormItemDefaultSpec };

export type TabLayoutItem = { tab: string; children: ColumnConfigFormItem[][] };

export type ColumnConfigFormLayout = Record<
  GenericDataType,
  ColumnConfigFormItem[][] | TabLayoutItem[]
>;

export function isTabLayoutItem(
  layoutItem: ColumnConfigFormItem[] | TabLayoutItem,
): layoutItem is TabLayoutItem {
  return !!(layoutItem as TabLayoutItem)?.tab;
}
