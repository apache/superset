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
  AdhocFilter,
  isFreeFormAdhocFilter,
  isSimpleAdhocFilter,
  LatestPartitionAdhocFilter,
  SimpleAdhocFilter,
} from '@superset-ui/core';
import {
  OPERATOR_ENUM_TO_OPERATOR_TYPE,
  Operators,
} from 'src/explore/constants';
import { getSimpleSQLExpression } from 'src/explore/exploreUtils';

export const OPERATORS_TO_SQL = {
  '==': '=',
  '!=': '<>',
  '>': '>',
  '<': '<',
  '>=': '>=',
  '<=': '<=',
  IN: 'IN',
  'NOT IN': 'NOT IN',
  LIKE: 'LIKE',
  'NOT LIKE': 'NOT LIKE',
  ILIKE: 'ILIKE',
  'NOT ILIKE': 'NOT ILIKE',
  REGEX: 'REGEX',
  'IS NOT NULL': 'IS NOT NULL',
  'IS NULL': 'IS NULL',
  'IS TRUE': 'IS TRUE',
  'IS FALSE': 'IS FALSE',
  TEMPORAL_RANGE: 'TEMPORAL_RANGE',
  // Element-level array operators (shown as filter labels; not executable SQL —
  // the Custom SQL tab is hidden for these).
  CONTAINS_ANY: 'CONTAINS ANY',
  CONTAINS_ALL: 'CONTAINS ALL',
  IS_EMPTY: 'IS EMPTY',
  IS_NOT_EMPTY: 'IS NOT EMPTY',
  LENGTH_EQUALS: 'LENGTH =',
  LENGTH_GREATER_THAN: 'LENGTH >',
  LENGTH_LESS_THAN: 'LENGTH <',
  LENGTH_GREATER_THAN_OR_EQUALS: 'LENGTH >=',
  LENGTH_LESS_THAN_OR_EQUALS: 'LENGTH <=',
  'LATEST PARTITION': ({ datasource }: LatestPartitionAdhocFilter) => {
    if (!datasource?.schema || !datasource?.datasource_name) {
      return 'LATEST PARTITION';
    }
    return `= '{{ presto.latest_partition('${datasource.schema}.${datasource.datasource_name}') }}'`;
  },
};

export interface VerboseColumn {
  column_name?: string;
  verbose_name?: string | null;
}

// Resolves the display label for a filter's subject: the verbose_name of the
// matching column when one is supplied, falling back to the technical
// subject used for SQL generation.
const getDisplaySubject = (
  subject: string | { column_name?: string } | null | undefined,
  columns?: VerboseColumn[],
) => {
  if (!columns) {
    return subject ?? undefined;
  }
  const columnName =
    typeof subject === 'object' ? subject?.column_name : subject;
  const verboseName = columns.find(
    column => column.column_name === columnName,
  )?.verbose_name;
  return verboseName || (subject ?? undefined);
};

export const translateToSql = (
  adhocFilter: AdhocFilter,
  {
    useSimple,
    columns,
    useDisplayValues = true,
  }: {
    useSimple?: boolean;
    columns?: VerboseColumn[];
    useDisplayValues?: boolean;
  } = {},
) => {
  if (isSimpleAdhocFilter(adhocFilter) || useSimple) {
    const { subject, operator } = adhocFilter as SimpleAdhocFilter;
    const comparator =
      'comparator' in adhocFilter ? adhocFilter.comparator : undefined;
    const latestPartitionOp =
      OPERATOR_ENUM_TO_OPERATOR_TYPE[Operators.LatestPartition].operation;
    const op =
      operator &&
      // 'LATEST PARTITION' supported callback only
      (operator as string) === latestPartitionOp
        ? OPERATORS_TO_SQL['LATEST PARTITION'](
            adhocFilter as LatestPartitionAdhocFilter,
          )
        : operator
          ? OPERATORS_TO_SQL[operator]
          : undefined;
    return getSimpleSQLExpression(
      getDisplaySubject(subject, columns),
      op,
      comparator,
      { useDisplayValues },
    );
  }
  if (isFreeFormAdhocFilter(adhocFilter)) {
    return adhocFilter.sqlExpression;
  }
  return '';
};
