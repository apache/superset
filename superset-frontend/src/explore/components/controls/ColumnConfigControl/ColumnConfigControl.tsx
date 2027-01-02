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
import { useMemo, useState } from 'react';
import { t } from '@apache-superset/core/translation';
import { useTheme } from '@apache-superset/core/theme';
import { GenericDataType } from '@apache-superset/core/common';
import {
  COLUMN_NAME_ALIASES,
  ControlComponentProps,
  normalizeColumnConfigKeys,
} from '@superset-ui/chart-controls';
import { Icons } from '@superset-ui/core/components';
import ColumnConfigItem from './ColumnConfigItem';
import {
  ColumnConfigInfo,
  ColumnConfig,
  ColumnConfigFormLayout,
  ColumnConfigFormItem,
  TabLayoutItem,
  isTabLayoutItem,
} from './types';
import { DEFAULT_CONFIG_FORM_LAYOUT } from './constants';
import ControlHeader from '../../ControlHeader';

export type ColumnConfigControlProps<T extends ColumnConfig> =
  ControlComponentProps<Record<string, T>> & {
    columnsPropsObject?: {
      colnames: string[];
      coltypes: GenericDataType[];
      childColumnMap?: Record<string, boolean>;
      timeComparisonColumnMap?: Record<string, boolean>;
      knownKeys?: string[];
    };
    configFormLayout?: ColumnConfigFormLayout;
    excludedConfigKeys?: string[];
    appliedColumnNames?: string[];
    width?: number | string;
    height?: number | string;
  };

/**
 * Max number of columns to show by default.
 */
const MAX_NUM_COLS = 10;

/**
 * Drop the given settings, and any row left empty, from every column type.
 */
function excludeKeys(
  layout: ColumnConfigFormLayout,
  keys?: string[],
): ColumnConfigFormLayout {
  if (!keys?.length) return layout;
  const filterRows = (rows: ColumnConfigFormItem[][]) =>
    rows
      .map(row =>
        row.filter(
          item => !keys.includes(typeof item === 'string' ? item : item.name),
        ),
      )
      .filter(row => row.length > 0);
  return Object.fromEntries(
    Object.entries(layout).map(([type, items]) => [
      type,
      isTabLayoutItem(items[0])
        ? (items as TabLayoutItem[]).map(tab => ({
            ...tab,
            children: filterRows(tab.children),
          }))
        : filterRows(items as ColumnConfigFormItem[][]),
    ]),
  ) as ColumnConfigFormLayout;
}

/**
 * Add per-column config to queried results.
 */
export default function ColumnConfigControl<T extends ColumnConfig>({
  columnsPropsObject,
  appliedColumnNames = [],
  value,
  onChange,
  configFormLayout: fullConfigFormLayout = DEFAULT_CONFIG_FORM_LAYOUT,
  excludedConfigKeys,
  width,
  height,
  ...props
}: ColumnConfigControlProps<T>) {
  const {
    colnames: _colnames,
    coltypes: _coltypes,
    knownKeys,
  } = columnsPropsObject || {};
  let colnames: string[] = [];
  let coltypes: GenericDataType[] = [];
  if (appliedColumnNames.length === 0) {
    colnames = _colnames || [];
    coltypes = _coltypes || [];
  } else {
    const appliedCol = new Set(appliedColumnNames);
    _colnames?.forEach((col, idx) => {
      if (appliedCol.has(col)) {
        colnames.push(col);
        coltypes.push(_coltypes?.[idx] as GenericDataType);
      }
    });
  }
  const theme = useTheme();
  const configFormLayout = useMemo(
    () => excludeKeys(fullConfigFormLayout, excludedConfigKeys),
    [fullConfigFormLayout, excludedConfigKeys],
  );
  // Comparison columns have "visible" in a tab of their own, and they are
  // calculated in the browser, so the server's files don't contain them.
  const comparisonFormLayout = useMemo(
    () => excludeKeys(configFormLayout, ['visible', 'includeInExport']),
    [configFormLayout],
  );
  const columnConfigKnownKeys = useMemo(
    () => [...new Set([...(knownKeys ?? []), ...colnames])],
    [colnames, knownKeys],
  );
  const normalizedValue = useMemo(
    () => normalizeColumnConfigKeys(value, colnames, columnConfigKnownKeys),
    [colnames, columnConfigKnownKeys, value],
  );

  const columnConfigs = useMemo(() => {
    const configs: Record<string, ColumnConfigInfo> = {};
    colnames?.forEach((col, idx) => {
      configs[col] = {
        key: col,
        name: COLUMN_NAME_ALIASES[col] || col,
        type: coltypes?.[idx],
        config: normalizedValue[col] || {},
        isChildColumn: columnsPropsObject?.childColumnMap?.[col] ?? false,
        isTimeComparisonColumn:
          columnsPropsObject?.timeComparisonColumnMap?.[col] ?? false,
      };
    });
    return configs;
  }, [colnames, coltypes, columnsPropsObject?.childColumnMap, normalizedValue]);

  const [showAllColumns, setShowAllColumns] = useState(false);

  const getColumnInfo = (col: string) => columnConfigs[col] || {};

  const setColumnConfig = (col: string, config: T) => {
    if (onChange) {
      const colnamesSet = colnames ? new Set(colnames) : undefined;
      const validConfigs = colnamesSet
        ? Object.fromEntries(
            Object.entries(normalizedValue).filter(([key]) =>
              colnamesSet.has(key),
            ),
          )
        : normalizedValue;
      onChange({
        ...validConfigs,
        [col]: config,
      });
    }
  };

  if (!colnames || colnames.length === 0) return null;

  const needShowMoreButton = colnames.length > MAX_NUM_COLS + 2;
  const cols =
    needShowMoreButton && !showAllColumns
      ? colnames.slice(0, MAX_NUM_COLS)
      : colnames;

  const columnsWithChildInfo = cols.map(col => getColumnInfo(col));

  return (
    <>
      <ControlHeader {...props} />
      <div
        css={{
          border: `1px solid ${theme.colorBorder}`,
          borderRadius: theme.borderRadius,
        }}
      >
        {columnsWithChildInfo.map(col => (
          <ColumnConfigItem
            key={col.key}
            column={col}
            onChange={config => setColumnConfig(col.key, config as T)}
            configFormLayout={
              col.isTimeComparisonColumn
                ? ({
                    [col.type ?? GenericDataType.String]: [
                      {
                        tab: 'General',
                        children: [
                          ['customColumnName'],
                          ['displayTypeIcon'],
                          ['visible'],
                        ],
                      },
                      ...(comparisonFormLayout?.[
                        col.type ?? GenericDataType.String
                      ] ?? []),
                    ],
                  } as ColumnConfigFormLayout)
                : configFormLayout
            }
            width={width}
            height={height}
          />
        ))}
        {needShowMoreButton && (
          <button
            type="button"
            css={{
              appearance: 'none',
              border: 'none',
              background: 'none',
              font: 'inherit',
              width: '100%',
              padding: theme.sizeUnit * 2,
              textAlign: 'center',
              cursor: 'pointer',
              fontSize: theme.fontSizeXS,
              color: theme.colorTextLabel,
              ':hover': {
                backgroundColor: theme.colorFillContentHover,
              },
            }}
            onClick={() => setShowAllColumns(!showAllColumns)}
          >
            {showAllColumns ? (
              <>
                <Icons.UpOutlined /> &nbsp; {t('Show less columns')}
              </>
            ) : (
              <>
                <Icons.DownOutlined /> &nbsp; {t('Show all columns')}
              </>
            )}
          </button>
        )}
      </div>
    </>
  );
}
