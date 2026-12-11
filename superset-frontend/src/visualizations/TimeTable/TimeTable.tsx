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
  useCallback,
  useMemo,
  useRef,
  useState,
  useEffect,
  ReactNode,
} from 'react';
import { InfoTooltip, TableView } from '@superset-ui/core/components';
import { t } from '@apache-superset/core/translation';
import { styled } from '@apache-superset/core/theme';
import {
  sortNumberWithMixedTypes,
  processTimeTableData,
  calculateCellValue,
} from './utils';
import { ValueCell, LeftCell, Sparkline } from './components';
import type { ColumnConfig, TimeTableProps } from './types';

const RESIZE_DEBOUNCE_MS = 500;

// @z-index-above-dashboard-charts + 1 = 11
const TimeTableStyles = styled.div<{ height?: number; hideTable?: boolean }>`
  ${props => props.hideTable && 'display: none;'}
  height: ${props => props.height}px;
  overflow: auto;

  th {
    z-index: 11 !important; /* to cover sparkline */
  }
`;

function TimeTableColumnHeader({
  label,
  tooltip,
  index,
}: {
  label?: string;
  tooltip?: string;
  index: number;
}) {
  return (
    <>
      {label}{' '}
      {tooltip && (
        <InfoTooltip
          tooltip={tooltip}
          label={`tt-col-${index}`}
          placement="top"
        />
      )}
    </>
  );
}

const TimeTable = ({
  className = '',
  height,
  data,
  columnConfigs,
  rowType,
  rows,
  url = '',
  orderDesc = true,
}: TimeTableProps) => {
  // Hide TableView as soon as the window starts resizing, and only show it
  // again once resizing has stopped for RESIZE_DEBOUNCE_MS.
  const resizeTimerRef = useRef<ReturnType<typeof setTimeout> | undefined>(
    undefined,
  );
  const [isSizeStable, setIsSizeStable] = useState(true);

  useEffect(() => {
    const handleResize = () => {
      setIsSizeStable(false);
      clearTimeout(resizeTimerRef.current);
      resizeTimerRef.current = setTimeout(() => {
        setIsSizeStable(true);
      }, RESIZE_DEBOUNCE_MS);
    };

    window.addEventListener('resize', handleResize);

    return () => {
      window.removeEventListener('resize', handleResize);
      clearTimeout(resizeTimerRef.current);
    };
  }, []);

  const renderColumnHeader = useCallback(
    (columnConfig: ColumnConfig, index: number) => (
      <TimeTableColumnHeader
        label={columnConfig.label}
        tooltip={columnConfig.tooltip}
        index={index}
      />
    ),
    [],
  );

  const memoizedColumns = useMemo(
    () => [
      {
        accessor: 'metric',
        Header: t('Metric'),
        id: 'metric', // REQUIRED: TableView needs both accessor and id to render rows
      },
      ...columnConfigs.map((columnConfig, i) => ({
        accessor: columnConfig.key,
        id: columnConfig.key, // REQUIRED: TableView needs both accessor and id to render rows
        cellProps: columnConfig.colType === 'spark' && {
          style: { width: '1%' },
        },
        Header: () => renderColumnHeader(columnConfig, i),
        sortType: sortNumberWithMixedTypes,
      })),
    ],
    [columnConfigs, renderColumnHeader],
  );

  const memoizedRows = useMemo(() => {
    const { entries, reversedEntries } = processTimeTableData(data);

    return rows.map(row => {
      const valueField = row.label || row.metric_name || '';
      const cellValues = columnConfigs.reduce<Record<string, ReactNode>>(
        (acc, columnConfig) => {
          if (columnConfig.colType === 'spark') {
            return {
              ...acc,
              [columnConfig.key]: (
                <Sparkline
                  valueField={valueField}
                  column={columnConfig}
                  entries={entries}
                />
              ),
            };
          }

          const { value, errorMsg } = calculateCellValue(
            valueField,
            columnConfig,
            reversedEntries,
          );

          return {
            ...acc,
            [columnConfig.key]: (
              <ValueCell
                value={value}
                errorMsg={errorMsg}
                column={columnConfig}
              />
            ),
          };
        },
        {},
      );
      return {
        ...row,
        ...cellValues,
        metric: <LeftCell row={row} rowType={rowType} url={url} />,
      };
    });
  }, [columnConfigs, data, rowType, rows, url]);

  const defaultSort = useMemo(
    () =>
      rowType === 'column' && columnConfigs.length
        ? [
            {
              id: columnConfigs[0].key,
              desc: orderDesc,
            },
          ]
        : [],
    [rowType, columnConfigs, orderDesc],
  );

  return (
    <TimeTableStyles
      data-test="time-table"
      className={className}
      height={height}
      hideTable={!isSizeStable}
    >
      <TableView
        // initialSortBy is only read on mount, and sort_desc is a render
        // trigger (no re-query), so remount when the default sort changes.
        key={`${columnConfigs[0]?.key}-${orderDesc}`}
        className="table-no-hover"
        columns={memoizedColumns}
        data={memoizedRows}
        initialSortBy={defaultSort}
        withPagination={false}
      />
    </TimeTableStyles>
  );
};

export default TimeTable;
