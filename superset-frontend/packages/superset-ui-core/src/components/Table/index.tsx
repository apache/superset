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
  createContext,
  useContext,
  useEffect,
  useRef,
  useState,
  type FC,
} from 'react';
import { styled } from '@apache-superset/core/theme';
import { logging } from '@apache-superset/core/utils';
import {
  Table as CoreTable,
  type TableProps as CoreTableProps,
} from '@apache-superset/core/components';
import { Loading } from '@superset-ui/core/components';
import InteractiveTableUtils from './utils/InteractiveTableUtils';
import VirtualTable, { type VirtualTableProps } from './VirtualTable';

export { SelectionType, TableSize } from '@apache-superset/core/components';
export type {
  ColumnsType,
  OnChangeFunction,
  SorterResult,
  SortOrder,
  TablePaginationConfig,
} from '@apache-superset/core/components';
export type { VirtualTableProps };

export const SUPERSET_TABLE_COLUMN = 'superset/table-column';

export enum ETableAction {
  Paginate = 'paginate',
  Sort = 'sort',
  Filter = 'filter',
}

/**
 * Core's Table props, with the host's own: Superset's spinner while
 * loading, react-window virtualization and column resizing and reordering,
 * none of which core publishes.
 */
export interface TableProps<RecordType> extends Omit<
  CoreTableProps<RecordType>,
  'loading'
> {
  /**
   * Shows Superset's spinner over the table. A boolean, as host code reads
   * it; core's Table also takes antd's spin settings.
   */
  loading?: boolean;
  /**
   * Controls if columns are resizable by user.
   */
  resizable?: boolean;
  /**
   * EXPERIMENTAL: Controls if columns are re-orderable by user drag drop.
   */
  reorderable?: boolean;
  /**
   * Sets the table to use react-window for scroll virtualization in cases where
   * there are unknown amount of columns, or many, many rows
   */
  virtualize?: boolean;
  /**
   * Will render html safely if set to true, anchor tags and such. Currently
   * only supported for virtualize == true
   */
  allowHTML?: boolean;
}

const StyledVirtualTable = styled(
  VirtualTable as FC<VirtualTableProps<object>>,
)(
  ({ theme }) => `
  .virtual-table .ant-table-container:before,
  .virtual-table .ant-table-container:after {
    display: none;
  }
  .virtual-table-cell {
    box-sizing: border-box;
    padding: ${theme.sizeUnit * 4}px;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
`,
);

// The body reads allowHTML instead of being picked by it: switching it then
// keeps the body mounted, and with it the header cells the column resize and
// reorder listeners are bound to.
const AllowHtmlContext = createContext(false);

const HostVirtualTable = (props: VirtualTableProps<object>) => {
  const allowHTML = useContext(AllowHtmlContext);
  return <StyledVirtualTable {...props} allowHTML={allowHTML} />;
};

export function Table<RecordType extends object>({
  columns,
  loading = false,
  resizable = false,
  reorderable = false,
  virtualize = false,
  allowHTML = false,
  virtualTable,
  ...props
}: TableProps<RecordType>) {
  const wrapperRef = useRef<HTMLDivElement | null>(null);
  const [derivedColumns, setDerivedColumns] = useState(columns);
  const interactiveTableUtils = useRef<InteractiveTableUtils | null>(null);

  // Log use of experimental features
  useEffect(() => {
    if (reorderable === true) {
      logging.warn(
        'EXPERIMENTAL FEATURE ENABLED: The "reorderable" prop of Table is experimental and NOT recommended for use in production deployments.',
      );
    }
    if (resizable === true) {
      logging.warn(
        'EXPERIMENTAL FEATURE ENABLED: The "resizable" prop of Table is experimental and NOT recommended for use in production deployments.',
      );
    }
  }, [reorderable, resizable]);

  useEffect(() => setDerivedColumns(columns), [columns]);

  useEffect(() => {
    if (interactiveTableUtils.current) {
      interactiveTableUtils.current?.clearListeners();
    }
    const table = wrapperRef.current?.getElementsByTagName('table')[0];
    if (table) {
      interactiveTableUtils.current = new InteractiveTableUtils(
        table,
        derivedColumns,
        setDerivedColumns,
      );
      if (reorderable) {
        interactiveTableUtils?.current?.initializeDragDropColumns(
          reorderable,
          table,
        );
      }
      if (resizable) {
        interactiveTableUtils?.current?.initializeResizableColumns(
          resizable,
          table,
        );
      }
    }
    return () => {
      interactiveTableUtils?.current?.clearListeners?.();
    };
    /**
     * We DO NOT want this effect to trigger when derivedColumns changes as it will break functionality
     * The exclusion from the effect dependencies is intentional and should not be modified
     */
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [wrapperRef, reorderable, resizable, virtualize, interactiveTableUtils]);

  return (
    <div ref={wrapperRef}>
      <AllowHtmlContext.Provider value={allowHTML}>
        <CoreTable<RecordType>
          {...props}
          columns={derivedColumns}
          loading={{ spinning: loading, indicator: <Loading /> }}
          virtualTable={virtualize ? HostVirtualTable : virtualTable}
        />
      </AllowHtmlContext.Provider>
    </div>
  );
}

export default Table;
