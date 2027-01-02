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
import { CONTRIBUTION_SUFFIX } from './constants';

export const getContributionLabel = (metricLabel: string) =>
  `${metricLabel}${CONTRIBUTION_SUFFIX}`;

const OTHER_KEY_PREFIX = '__other__';

/**
 * Identity of a pie slice in `labelMap` and in the persisted
 * `filterState.selectedValues`.
 *
 * The aggregated "Other" slice is prefixed to set it apart from a category
 * named "Other". A category label that itself starts with the prefix has the
 * prefix doubled, so no category can produce the aggregated slice's key. All
 * remaining labels are their own key.
 */
export const getSliceKey = (name: string, isOther = false): string =>
  isOther || name.startsWith(OTHER_KEY_PREFIX)
    ? `${OTHER_KEY_PREFIX}${name}`
    : name;
