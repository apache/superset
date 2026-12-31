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
import { DatabaseSelectorPopover as SharedDatabaseSelectorPopover } from 'src/components/DatabaseSelector';
import useDatabaseSelector from '../SqlEditorTopBar/useDatabaseSelector';

export interface DatabaseSelectorPopoverProps {
  queryEditorId: string;
  /** Renders the icon-only trigger used in the top bar when the sidebar is hidden. */
  compact?: boolean;
}

/**
 * The shared database/catalog/schema popover, bound to a SQL Lab query
 * editor's own selection.
 */
const DatabaseSelectorPopover = ({
  queryEditorId,
  compact = false,
}: DatabaseSelectorPopoverProps) => {
  const dbSelectorProps = useDatabaseSelector(queryEditorId);

  return (
    <SharedDatabaseSelectorPopover
      {...dbSelectorProps}
      compactMode={compact}
      filterBySqlLab
    />
  );
};

export default DatabaseSelectorPopover;
