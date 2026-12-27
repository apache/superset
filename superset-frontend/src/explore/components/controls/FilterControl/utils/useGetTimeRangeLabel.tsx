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
import { useEffect, useState } from 'react';
import {
  NO_TIME_RANGE,
  fetchTimeRange,
  parseTimeRangeDatasource,
  type TimeRangeDatasource,
} from '@superset-ui/core';
import { Operators } from 'src/explore/constants';
import AdhocFilter from '../AdhocFilter';
import { ExpressionTypes } from '../types';

interface Results {
  actualTimeRange?: string;
  title?: string;
}

export const useGetTimeRangeLabel = (
  adhocFilter: AdhocFilter,
  datasource?: TimeRangeDatasource | Record<string, unknown>,
): Results => {
  const { id: datasourceId, type: datasourceType } =
    parseTimeRangeDatasource(datasource) ?? {};
  const { comparator, expressionType, operator, subject } = adhocFilter;
  const [actualTimeRange, setActualTimeRange] = useState<Results>({});

  // Keyed by what the label is resolved from, not by the objects that carry it:
  // the same dataset passed as a new object must not fetch again, and another
  // dataset must, as its timezone can resolve the same range differently.
  useEffect(() => {
    if (
      operator !== Operators.TemporalRange ||
      expressionType !== ExpressionTypes.Simple
    ) {
      setActualTimeRange({});
      return undefined;
    }
    if (comparator === NO_TIME_RANGE) {
      setActualTimeRange({
        actualTimeRange: `${subject} (${NO_TIME_RANGE})`,
        title: NO_TIME_RANGE,
      });
      return undefined;
    }

    let cancelled = false;
    fetchTimeRange(
      comparator as string,
      subject as string,
      undefined,
      undefined,
      ...(datasourceId !== undefined && datasourceType !== undefined
        ? [{ id: datasourceId, type: datasourceType }]
        : []),
    ).then(({ value, error }) => {
      if (cancelled) {
        return;
      }
      if (error) {
        setActualTimeRange({
          actualTimeRange: `${subject} (${comparator})`,
          title: error,
        });
      } else {
        setActualTimeRange({
          actualTimeRange: value ?? '',
          title: comparator as string | undefined,
        });
      }
    });
    return () => {
      cancelled = true;
    };
  }, [
    comparator,
    datasourceId,
    datasourceType,
    expressionType,
    operator,
    subject,
  ]);

  return actualTimeRange;
};
