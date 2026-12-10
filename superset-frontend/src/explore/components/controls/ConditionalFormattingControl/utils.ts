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
  Comparator,
  ConditionJoin,
  FormattingCondition,
  isConditionComplete,
} from '@superset-ui/chart-controls';
import { ColumnOption, ConditionalFormattingConfig } from './types';

const formatCondition = (
  {
    column,
    operator,
    targetValue,
    targetValueLeft,
    targetValueRight,
  }: FormattingCondition,
  verboseMap?: Record<string, string>,
): string => {
  const columnName = (column && verboseMap?.[column]) ?? column;
  switch (operator) {
    case Comparator.None:
      return `${columnName}`;
    case Comparator.Between:
      return `${targetValueLeft} ${Comparator.LessThan} ${columnName} ${Comparator.LessThan} ${targetValueRight}`;
    case Comparator.BetweenOrEqual:
      return `${targetValueLeft} ${Comparator.LessOrEqual} ${columnName} ${Comparator.LessOrEqual} ${targetValueRight}`;
    case Comparator.BetweenOrLeftEqual:
      return `${targetValueLeft} ${Comparator.LessOrEqual} ${columnName} ${Comparator.LessThan} ${targetValueRight}`;
    case Comparator.BetweenOrRightEqual:
      return `${targetValueLeft} ${Comparator.LessThan} ${columnName} ${Comparator.LessOrEqual} ${targetValueRight}`;
    case Comparator.IsTrue:
    case Comparator.IsFalse:
    case Comparator.IsNull:
    case Comparator.IsNotNull:
      return `${columnName} ${operator}`;
    default:
      return `${columnName} ${operator} ${targetValue}`;
  }
};

export function createLabel(
  config: ConditionalFormattingConfig,
  verboseMap?: Record<string, string>,
): string {
  const first = formatCondition(config, verboseMap);
  if (!isConditionComplete(config.additionalCondition)) {
    return first;
  }
  const join = config.conditionJoin ?? ConditionJoin.And;
  const second = formatCondition(config.additionalCondition!, verboseMap);
  return `${first} ${join} ${second}`;
}

export function pruneInvalidConditions(
  configs: ConditionalFormattingConfig[],
  columnOptions: ColumnOption[],
): ConditionalFormattingConfig[] {
  const hasColumn = (column?: string) =>
    columnOptions.some(option => option?.value === column);

  let changed = false;
  const result = configs.reduce<ConditionalFormattingConfig[]>(
    (acc, config) => {
      if (!hasColumn(config?.column)) {
        changed = true;
        return acc;
      }
      if (
        config.additionalCondition &&
        !hasColumn(config.additionalCondition.column)
      ) {
        changed = true;
        const stripped = { ...config };
        delete stripped.additionalCondition;
        delete stripped.conditionJoin;
        acc.push(stripped);
        return acc;
      }
      acc.push(config);
      return acc;
    },
    [],
  );
  // same reference when unchanged, so the caller can skip the state update
  return changed ? result : configs;
}
