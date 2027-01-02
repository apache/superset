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

/**
 * Whether a filter value carries no selection.
 *
 * `null` is a cleared value, `undefined` an uninitialized one, and an empty
 * array is a selection of nothing. Every caller that asks "does this filter
 * have a value" has to agree on this, or one of them reads a staged clear as a
 * selection.
 *
 * Nulls inside the array are the one place the filter's type matters. A range
 * spells cleared as `[null, null]`, so for it an all-null array is empty. A
 * select's `[null]` is the opposite: `<NULL>` is one of the options, and
 * picking it is a selection like any other. Pass the type wherever it is
 * known, so a required select set to `<NULL>` is not read as needing a value.
 *
 * This lives next to the dataMask reducer rather than in the filter bar so
 * that hydration and the filter bar cannot drift apart on what "empty" means.
 */
export const isEmptyFilterValue = (value: unknown, filterType?: string) =>
  value === null ||
  value === undefined ||
  (Array.isArray(value) &&
    (value.length === 0 ||
      (filterType === 'filter_range' && value.every(item => item === null))));
