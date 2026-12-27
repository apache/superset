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
import { QueryEditor } from '../types';

const untitledQuery = 'Untitled Query';

export const newQueryTabName = (
  queryEditors: QueryEditor[],
  initialTitle = `${untitledQuery} 1`,
): string => {
  const translatedUntitledQuery = t('Untitled Query');
  const untitledQueryPrefix = `${translatedUntitledQuery} `;
  const resultTitle =
    initialTitle === `${untitledQuery} 1`
      ? `${untitledQueryPrefix}1`
      : t(initialTitle);

  if (queryEditors.length > 0) {
    const untitledQueryNumbers = queryEditors.flatMap(qe => {
      if (!qe.name?.startsWith(untitledQueryPrefix)) {
        return [];
      }
      const number = qe.name.slice(untitledQueryPrefix.length);
      return /^\d+$/.test(number) ? [Number(number)] : [];
    });
    if (untitledQueryNumbers.length > 0) {
      const largestNumber: number = Math.max(...untitledQueryNumbers);
      return `${untitledQueryPrefix}${largestNumber + 1}`;
    }
    return resultTitle;
  }

  return resultTitle;
};
