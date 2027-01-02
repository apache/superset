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
import { t } from '@apache-superset/core/translation';
import { GenericDataType } from '@apache-superset/core/common';
import { ensureIsArray, validateNonEmpty } from '@superset-ui/core';
import {
  ControlPanelConfig,
  sharedControls,
} from '@superset-ui/chart-controls';
import { DEFAULT_FORM_DATA, SelectFilterOperatorType } from './types';

const {
  enableEmptyFilter,
  inverseSelection,
  multiSelect,
  creatable,
  defaultToFirstItem,
  autoSelectSingleValue,
  searchAllOptions,
  hideWhenEmpty,
  sortAscending,
  operatorType,
} = DEFAULT_FORM_DATA;

type FilterSelectColumn = {
  column_name: string;
  type_generic?: GenericDataType | null;
};

export const getOperatorTypeChoices = (isStringColumn: boolean) => [
  [SelectFilterOperatorType.Exact, t('Exact match (IN)')],
  ...(isStringColumn
    ? [
        [SelectFilterOperatorType.Contains, t('Contains text (ILIKE %x%)')],
        [SelectFilterOperatorType.StartsWith, t('Starts with (ILIKE x%)')],
        [SelectFilterOperatorType.EndsWith, t('Ends with (ILIKE %x)')],
      ]
    : []),
];

export const isStringOperatorColumn = (
  selectedColumn: unknown,
  columns?: FilterSelectColumn[],
) => {
  const [columnName] = ensureIsArray(selectedColumn);
  if (!columnName || !columns) {
    return true;
  }
  const column = columns.find(col => col.column_name === columnName);
  if (!column || column.type_generic == null) {
    return true;
  }
  return column.type_generic === GenericDataType.String;
};

const config: ControlPanelConfig = {
  controlPanelSections: [
    {
      label: t('Query'),
      expanded: true,
      controlSetRows: [
        [
          {
            name: 'groupby',
            config: {
              ...sharedControls.groupby,
              label: t('Column'),
              required: true,
            },
          },
        ],
      ],
    },
    {
      label: t('UI Configuration'),
      expanded: true,
      controlSetRows: [
        [
          {
            name: 'operatorType',
            config: {
              type: 'SelectControl',
              renderTrigger: true,
              affectsDataMask: true,
              label: () => t('Match type'),
              default: operatorType,
              choices: getOperatorTypeChoices(true),
              description: () =>
                t(
                  'Determines how the filter matches values. ' +
                    '"Exact match" uses the IN operator (default). ' +
                    'ILIKE options enable partial text matching with a free-text input. ' +
                    'Warning: ILIKE queries may be slow on large datasets as they cannot use indexes effectively.',
                ),
              mapStateToProps: state => {
                const isStringColumn = isStringOperatorColumn(
                  state.controls?.groupby?.value,
                  state.datasource?.columns as FilterSelectColumn[] | undefined,
                );
                return {
                  choices: getOperatorTypeChoices(isStringColumn),
                  description: isStringColumn
                    ? t(
                        'Determines how the filter matches values. ' +
                          '"Exact match" uses the IN operator (default). ' +
                          'ILIKE options enable partial text matching with a free-text input. ' +
                          'Warning: ILIKE queries may be slow on large datasets as they cannot use indexes effectively.',
                      )
                    : t(
                        'Only exact match is available for non-string columns.',
                      ),
                };
              },
            },
          },
        ],
        [
          {
            name: 'sortAscending',
            config: {
              type: 'CheckboxControl',
              renderTrigger: true,
              label: () => t('Sort ascending'),
              default: sortAscending,
              description: () => t('Check for sorting ascending'),
            },
          },
        ],
        [
          {
            name: 'creatable',
            config: {
              type: 'CheckboxControl',
              label: () => t('Allow creation of new values'),
              default: creatable,
              affectsDataMask: true,
              renderTrigger: true,
            },
          },
        ],
        [
          {
            name: 'multiSelect',
            config: {
              type: 'CheckboxControl',
              label: () => t('Can select multiple values'),
              default: multiSelect,
              resetConfig: true,
              affectsDataMask: true,
              renderTrigger: true,
            },
          },
        ],
        [
          {
            name: 'enableEmptyFilter',
            config: {
              type: 'CheckboxControl',
              label: () => t('Filter value is required'),
              default: enableEmptyFilter,
              renderTrigger: true,
              disabledByControls: ['hideWhenEmpty'],
              disabledTooltip: () =>
                t('Not available with "Hide filter when it has no values".'),
              description: () =>
                t('User must select a value before applying the filter'),
            },
          },
        ],
        [
          {
            name: 'defaultToFirstItem',
            config: {
              type: 'CheckboxControl',
              label: () => t('Select first filter value by default'),
              default: defaultToFirstItem,
              resetConfig: true,
              affectsDataMask: true,
              renderTrigger: true,
              requiredFirst: true,
              disabledByControls: ['hideWhenEmpty'],
              disabledTooltip: () =>
                t('Not available with "Hide filter when it has no values".'),
              description: () =>
                t(
                  "When using this option, default value can't be set. Using this option may impact the load times for your dashboard.",
                ),
            },
          },
        ],
        [
          {
            name: 'autoSelectSingleValue',
            config: {
              type: 'CheckboxControl',
              label: () => t('Auto-select when only one value is available'),
              default: autoSelectSingleValue,
              renderTrigger: true,
              // Both options decide the selection on their own, so this one
              // has nothing to add while either of them is on.
              disabledByControls: ['inverseSelection', 'defaultToFirstItem'],
              disabledTooltip: () =>
                t(
                  'Not available with "Inverse selection" or "Select first filter value by default".',
                ),
              description: () =>
                t(
                  'When the filter has no value and its options narrow to a single value, ' +
                    'for example after a parent filter changes or because of data access rules, ' +
                    'that value is selected automatically. Saved, shared and default values are never replaced.',
                ),
            },
          },
        ],
        [
          {
            name: 'inverseSelection',
            config: {
              type: 'CheckboxControl',
              renderTrigger: true,
              affectsDataMask: true,
              label: () => t('Inverse selection'),
              default: inverseSelection,
              description: () => t('Exclude selected values'),
            },
          },
        ],
        [
          {
            name: 'searchAllOptions',
            config: {
              type: 'CheckboxControl',
              renderTrigger: true,
              affectsDataMask: true,
              label: () => t('Dynamically search all filter values'),
              default: searchAllOptions,
              description: () =>
                t(
                  'By default, each filter loads at most 1000 choices at the initial page load. ' +
                    'Check this box if you have more than 1000 filter values and want to enable dynamically ' +
                    'searching that loads filter values as users type (may add stress to your database).',
                ),
            },
          },
        ],
        [
          {
            name: 'hideWhenEmpty',
            config: {
              type: 'CheckboxControl',
              label: () => t('Hide filter when it has no values'),
              default: hideWhenEmpty,
              renderTrigger: true,
              // A hidden filter must not filter anything, so this option
              // cannot be combined with anything that sets a value on its own.
              disabledByControls: ['enableEmptyFilter', 'defaultToFirstItem'],
              disabledByDefaultValue: true,
              disabledTooltip: () =>
                t(
                  'Not available with a default value, "Filter value is required" or "Select first filter value by default".',
                ),
              description: () =>
                t(
                  'Leave this filter out of the filter bar when its options query returns no values ' +
                    'for the current user, for example because of row level security. ' +
                    'The filter shows again as soon as it has values.',
                ),
            },
          },
        ],
      ],
    },
  ],
  controlOverrides: {
    groupby: {
      multi: false,
      validators: [validateNonEmpty],
    },
  },
};

export default config;
