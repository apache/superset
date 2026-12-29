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
import { styled, css, useTheme } from '@apache-superset/core/theme';
import { t } from '@apache-superset/core/translation';
import { GenericDataType } from '@apache-superset/core/common';
import { useMemo } from 'react';
import { zip } from 'lodash-es';
import { Select, Tooltip } from '@superset-ui/core/components';
import { Icons } from '@superset-ui/core/components/Icons';
import {
  CopyToClipboardButton,
  FilterInput,
} from 'src/explore/components/DataTableControl';
import { applyFormattingToTabularData } from 'src/utils/common';
import { getTimeColumns } from 'src/explore/components/DataTableControl/utils';
import RowCountLabel from 'src/components/RowCountLabel';
import { usePermissions } from 'src/hooks/usePermissions';
import DownloadDropdown from 'src/components/Chart/DrillDetail/DownloadDropdown';
import { TableControlsProps } from '../types';

export const ROW_LIMIT_OPTIONS = [
  { value: 100, label: '100 rows' },
  { value: 500, label: '500 rows' },
  { value: 1000, label: '1k rows' },
  { value: 5000, label: '5k rows' },
  { value: 10000, label: '10k rows' },
];

export const TableControlsWrapper = styled.div`
  ${({ theme }) => `
    display: flex;
    align-items: center;
    padding-top: ${theme.sizeUnit * 2}px;
    padding-bottom: ${theme.sizeUnit * 2}px;
    justify-content: space-between;

    span {
      flex-shrink: 0;
    }
  `}
`;

export const TableControls = ({
  data,
  datasourceId,
  onInputChange,
  filterText,
  columnNames,
  columnLabels,
  columnTypes,
  rowcount,
  rowcountIsLowerBound,
  isLoading,
  canDownload,
  rowLimit,
  rowLimitOptions,
  effectiveRowLimit,
  limitReachedMessage,
  onRowLimitChange,
  onDownloadCSV,
  onDownloadXLSX,
  onReload,
}: TableControlsProps) => {
  const theme = useTheme();
  const originalTimeColumns = getTimeColumns(datasourceId);
  const formattedTimeColumns = zip<string, GenericDataType>(
    columnNames,
    columnTypes,
  )
    .filter(
      ([name, type]) =>
        type === GenericDataType.Temporal &&
        name &&
        !originalTimeColumns.includes(name),
    )
    .map(([colname]) => colname)
    .filter((x): x is string => x !== undefined);
  const formattedData = useMemo(
    () => applyFormattingToTabularData(data, formattedTimeColumns),
    [data, formattedTimeColumns],
  );
  // Copy keys the rows by column name and writes the displayed labels as
  // headers, matching the grid and the CSV/Excel downloads.
  const copyColumns = useMemo(
    () =>
      columnNames.map((name, index) => ({
        name,
        label: columnLabels?.[index],
      })),
    [columnNames, columnLabels],
  );
  const { canCopyClipboard: copyEnabled } = usePermissions();
  return (
    <TableControlsWrapper>
      <FilterInput
        onChangeHandler={onInputChange}
        shouldFocus
        value={filterText}
      />
      <div
        css={css`
          display: flex;
          align-items: center;
          gap: 8px;
        `}
      >
        {onRowLimitChange && (
          <Select
            value={rowLimit}
            onChange={onRowLimitChange}
            options={rowLimitOptions ?? []}
            // Labelled as the applied limit to avoid a second row count next to RowCountLabel.
            prefix={t('Limit')}
            css={css`
              min-width: 160px;
            `}
          />
        )}
        <RowCountLabel
          rowcount={rowcount}
          limit={effectiveRowLimit ?? rowLimit}
          limitReachedMessage={limitReachedMessage}
          loading={isLoading}
          isLowerBound={rowcountIsLowerBound}
        />
        {canDownload && onDownloadCSV && onDownloadXLSX && (
          <DownloadDropdown
            onDownloadCSV={onDownloadCSV}
            onDownloadXLSX={onDownloadXLSX}
          />
        )}
        {copyEnabled ? (
          <CopyToClipboardButton data={formattedData} columns={copyColumns} />
        ) : (
          <Tooltip title={t("You don't have permission to copy to clipboard")}>
            <span>
              <CopyToClipboardButton
                data={formattedData}
                columns={copyColumns}
                disabled
              />
            </span>
          </Tooltip>
        )}
        {onReload && (
          <Tooltip title={t('Reload')}>
            {/* role is auto-computed by BaseIconComponent as "button" since
                onClick is present, so no explicit role needed here. */}
            <Icons.ReloadOutlined
              iconColor={theme.colorIcon}
              iconSize="l"
              aria-label={t('Reload')}
              tabIndex={0}
              onClick={onReload}
            />
          </Tooltip>
        )}
      </div>
    </TableControlsWrapper>
  );
};
