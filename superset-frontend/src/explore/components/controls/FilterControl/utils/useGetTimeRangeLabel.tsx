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
import { NO_TIME_RANGE, fetchTimeRange } from '@superset-ui/core';
import { Operators } from 'src/explore/constants';
import AdhocFilter from '../AdhocFilter';
import { ExpressionTypes } from '../types';

interface Results {
  actualTimeRange?: string;
  title?: string;
}

export const useGetTimeRangeLabel = (
  adhocFilter: AdhocFilter,
  timezone?: string | null,
): Results => {
  const [actualTimeRange, setActualTimeRange] = useState<Results>({});

  useEffect(() => {
    if (
      adhocFilter.operator !== Operators.TemporalRange ||
      adhocFilter.expressionType !== ExpressionTypes.Simple
    ) {
      setActualTimeRange({});
    }
    if (
      adhocFilter.operator === Operators.TemporalRange &&
      adhocFilter.comparator === NO_TIME_RANGE
    ) {
      setActualTimeRange({
        actualTimeRange: `${adhocFilter.subject} (${NO_TIME_RANGE})`,
        title: NO_TIME_RANGE,
      });
    }

    if (
      adhocFilter.operator === Operators.TemporalRange &&
      adhocFilter.expressionType === ExpressionTypes.Simple &&
      adhocFilter.comparator !== NO_TIME_RANGE &&
      actualTimeRange.title !== adhocFilter.comparator
    ) {
      fetchTimeRange(
        adhocFilter.comparator as string,
        adhocFilter.subject as string,
        undefined,
        undefined,
        timezone ?? undefined,
      ).then(({ value, error }) => {
        if (error) {
          setActualTimeRange({
            actualTimeRange: `${adhocFilter.subject} (${adhocFilter.comparator})`,
            title: error,
          });
        } else {
          setActualTimeRange({
            actualTimeRange:
              value && timezone ? `${value} (${timezone})` : (value ?? ''),
            title: adhocFilter.comparator as string | undefined,
          });
        }
      });
    }
  }, [adhocFilter, timezone]);

  return actualTimeRange;
};
