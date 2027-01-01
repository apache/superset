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
import { TableColumnConfig } from '../types';

type HideableColumn = {
  key: string;
  originalLabel?: string;
  config?: Pick<TableColumnConfig, 'visible'>;
};

/**
 * Adds the columns with "Display column in the chart" turned off to the ones a
 * table shows, for "Export Current View": not being displayed does not take a
 * column out of the exported files, "Include in export" does.
 *
 * Each one follows the column it comes after in the query, so the order on
 * screen is kept. The columns of a time comparison (the ones with an
 * `originalLabel`) have no "Include in export" setting, so a hidden one stays
 * out. When the table shows no column at all there is no view to export, and
 * the result is empty too.
 */
export function addHiddenColumns<
  S extends { key: string },
  C extends HideableColumn,
>(shown: S[], columns: C[], toShown: (column: C) => S): S[] {
  if (shown.length === 0) {
    return [];
  }
  const result = [...shown];
  let position = 0;
  columns.forEach(column => {
    const index = result.findIndex(({ key }) => key === column.key);
    if (index !== -1) {
      position = index + 1;
    } else if (
      column.config?.visible === false &&
      column.originalLabel === undefined
    ) {
      result.splice(position, 0, toShown(column));
      position += 1;
    }
  });
  return result;
}
