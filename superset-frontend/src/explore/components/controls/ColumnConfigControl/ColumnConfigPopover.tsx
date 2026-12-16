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
import { JsonObject } from '@superset-ui/core';
import { GenericDataType } from '@apache-superset/core/common';
import Tabs from '@superset-ui/core/components/Tabs';
import {
  SHARED_COLUMN_CONFIG_PROPS,
  SharedColumnConfigProp,
} from './constants';
import {
  ColumnConfig,
  ColumnConfigFormItem,
  ColumnConfigFormLayout,
  ColumnConfigInfo,
  ControlFormItemDefaultSpec,
  isTabLayoutItem,
  TabLayoutItem,
} from './types';
import ControlForm, {
  ControlFormItem,
  ControlFormRow,
  useControlFormStore,
} from './ControlForm';

export type ColumnConfigPopoverProps = {
  column: ColumnConfigInfo;
  configFormLayout: ColumnConfigFormLayout;
  onChange: (value: ColumnConfig) => void;
  /**
   * Resolved chart-level values for the fields a column can override. A field
   * without a per-column value shows this instead of its static default.
   */
  inheritedValues?: JsonObject;
  width?: number | string;
  height?: number | string;
};

export default function ColumnConfigPopover({
  column,
  configFormLayout,
  onChange,
  inheritedValues,
}: ColumnConfigPopoverProps) {
  // Every tab edits the same column config, so the tabs share one store of
  // pending edits: a write from one tab then carries the edits still waiting
  // to flush in another, instead of overwriting them with a stale snapshot.
  const store = useControlFormStore(column.config, onChange);
  const renderRow = (row: ColumnConfigFormItem[], i: number) => (
    <ControlFormRow key={i}>
      {row.map(meta => {
        const key = typeof meta === 'string' ? meta : meta.name;
        const override =
          typeof meta === 'string'
            ? {}
            : 'override' in meta
              ? meta.override
              : meta.config;
        const props = {
          ...(key in SHARED_COLUMN_CONFIG_PROPS
            ? SHARED_COLUMN_CONFIG_PROPS[key as SharedColumnConfigProp]
            : undefined),
          ...override,
          ...(inheritedValues?.[key] !== undefined
            ? { defaultValue: inheritedValues[key] }
            : undefined),
        } as ControlFormItemDefaultSpec;
        return <ControlFormItem key={key} name={key} {...props} />;
      })}
    </ControlFormRow>
  );

  const layout =
    configFormLayout[
      column.type === undefined ? GenericDataType.String : column.type
    ];

  if (isTabLayoutItem(layout[0])) {
    const tabItems = (layout as TabLayoutItem[])
      .filter(isTabLayoutItem)
      .map((item: TabLayoutItem, i: number) => ({
        key: i.toString(),
        label: item.tab,
        children: (
          <ControlForm onChange={onChange} value={column.config} store={store}>
            {item.children.map(
              (row: ColumnConfigFormItem[], rowIndex: number) =>
                renderRow(row, rowIndex),
            )}
          </ControlForm>
        ),
      }));

    return <Tabs items={tabItems} />;
  }
  return (
    <ControlForm onChange={onChange} value={column.config} store={store}>
      {(layout as ColumnConfigFormItem[][]).map(
        (row: ColumnConfigFormItem[], i: number) => renderRow(row, i),
      )}
    </ControlForm>
  );
}
