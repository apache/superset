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
import { ReactElement } from 'react';
import memoizeOne, { type MemoizedFn } from 'memoize-one';
import { DataRecord } from '@superset-ui/core';
import { useTheme } from '@apache-superset/core/theme';
import { Icons } from '@superset-ui/core/components/Icons';
import {
  ConditionalFormattingConfig,
  FormattingIcon,
  IconFormatters,
} from '../types';
import {
  getColorFunction,
  getRowColorFunction,
  isConditionComplete,
} from './getColorFormatters';

type IconColorToken = 'colorSuccess' | 'colorWarning' | 'colorError';

const ICON_DEFINITIONS: Record<
  Exclude<FormattingIcon, FormattingIcon.None>,
  { Icon: (typeof Icons)[keyof typeof Icons]; colorToken: IconColorToken }
> = {
  [FormattingIcon.CaretUp]: {
    Icon: Icons.CaretUpOutlined,
    colorToken: 'colorSuccess',
  },
  [FormattingIcon.ArrowRight]: {
    Icon: Icons.ArrowRightOutlined,
    colorToken: 'colorWarning',
  },
  [FormattingIcon.CaretDown]: {
    Icon: Icons.CaretDownOutlined,
    colorToken: 'colorError',
  },
  [FormattingIcon.Check]: {
    Icon: Icons.CheckOutlined,
    colorToken: 'colorSuccess',
  },
  [FormattingIcon.Warning]: {
    Icon: Icons.WarningOutlined,
    colorToken: 'colorWarning',
  },
  [FormattingIcon.Close]: {
    Icon: Icons.CloseOutlined,
    colorToken: 'colorError',
  },
  [FormattingIcon.CheckCircle]: {
    Icon: Icons.CheckCircleOutlined,
    colorToken: 'colorSuccess',
  },
  [FormattingIcon.WarningCircle]: {
    Icon: Icons.ExclamationCircleOutlined,
    colorToken: 'colorWarning',
  },
  [FormattingIcon.CloseCircle]: {
    Icon: Icons.CloseCircleOutlined,
    colorToken: 'colorError',
  },
};

/** Every selectable icon, in the order shown in the control. */
export const FORMATTING_ICON_OPTIONS = Object.keys(ICON_DEFINITIONS) as Exclude<
  FormattingIcon,
  FormattingIcon.None
>[];

/** Renders a formatting icon in its theme color. */
export function RenderFormattingIcon({
  icon,
}: {
  icon: FormattingIcon;
}): ReactElement | null {
  const theme = useTheme();
  if (icon === FormattingIcon.None || !ICON_DEFINITIONS[icon]) {
    return null;
  }
  const { Icon, colorToken } = ICON_DEFINITIONS[icon];
  return (
    <Icon
      iconColor={theme[colorToken]}
      iconSize="m"
      data-test={`formatting-icon-${icon}`}
    />
  );
}

// `getColorFunction` only returns a color when the rule's condition is met, so
// an icon rule reuses it as the matcher and ignores the color it produces. Any
// solid color works; this one is never rendered.
const MATCH_ONLY_COLOR = '#000000';

const isUsableRule = (config: ConditionalFormattingConfig) =>
  config.icon !== undefined &&
  config.icon !== FormattingIcon.None &&
  isConditionComplete(config);

// Shared so charts without icon rules keep a stable reference
const NO_ICON_FORMATTERS: IconFormatters = [];

type GetIconFormatters = (
  columnConfig: ConditionalFormattingConfig[] | undefined,
  data: DataRecord[],
) => IconFormatters;

/**
 * Builds one formatter per rule that has an icon. A formatter returns the
 * rule's icon for a cell value that satisfies the rule's condition, and
 * `undefined` otherwise. Memoized so that unchanged rules and data keep the
 * same reference.
 */
export const getIconFormatters: MemoizedFn<GetIconFormatters> = memoizeOne(
  (columnConfig, data) => {
    const rules = (columnConfig ?? []).filter(isUsableRule);
    if (rules.length === 0) {
      return NO_ICON_FORMATTERS;
    }
    return rules.map(config => {
      const matchConfig = {
        ...config,
        colorScheme: MATCH_ONLY_COLOR,
        useGradient: false,
      };
      const formatter: IconFormatters[number] = {
        column: config.column!,
        columnFormatting: config.columnFormatting,
        iconAlign: config.iconAlign ?? 'prefix',
        getIconFromValue: () => undefined,
      };
      if (isConditionComplete(config.additionalCondition)) {
        const matchesRow = getRowColorFunction(matchConfig, data);
        formatter.getIconFromRow = row =>
          matchesRow(row) === undefined ? undefined : config.icon;
      } else {
        const matches = getColorFunction(
          matchConfig,
          data.map(row => row[config.column!] as number),
        );
        formatter.getIconFromValue = value =>
          matches(value) === undefined ? undefined : config.icon;
      }
      return formatter;
    });
  },
);
