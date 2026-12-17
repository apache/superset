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
import { css, useTheme } from '@apache-superset/core/theme';
import { Button, Flex, Icons } from '@superset-ui/core/components';
import StatusText from './StatusText';
import { partitionRowState } from './utils';
import type { PartitionMappingDatasource } from './types';

interface PartitionRowNoteProps {
  datasource: PartitionMappingDatasource;
  columnName: string;
  /** Scroll up to the partition filter card and highlight it. */
  onEdit: () => void;
}

/**
 * One line in the row expand of the two columns the partition filter uses.
 *
 * It points at the card rather than repeating any of its controls: the filter
 * is configured in one place, and this only says the column takes part.
 */
export default function PartitionRowNote({
  datasource,
  columnName,
  onEdit,
}: PartitionRowNoteProps) {
  const theme = useTheme();
  const state = partitionRowState(datasource, columnName);
  if (state !== 'mapped' && state !== 'partition') {
    return null;
  }
  return (
    <Flex
      align="center"
      justify="space-between"
      gap={theme.sizeUnit * 2}
      data-test="partition-row-note"
      css={css`
        /* As the card's example panel: visible on the expand's own
           background in both themes. */
        background-color: ${theme.colorFillTertiary};
        border-radius: ${theme.borderRadius}px;
        padding: ${theme.sizeUnit * 2}px ${theme.sizeUnit * 3}px;
        margin-bottom: ${theme.sizeUnit * 3}px;
      `}
    >
      {/* The size of its link, as the card's status lines. */}
      <StatusText>
        <Icons.FilterOutlined iconSize="s" aria-hidden />{' '}
        {state === 'mapped'
          ? t('Filters on this column also filter %(partition)s.', {
              partition: datasource.partition_column,
            })
          : t('This is the partition column of the partition filter.')}
      </StatusText>
      <Button
        buttonStyle="link"
        onClick={onEdit}
        css={css`
          padding: 0;
          height: auto;
        `}
      >
        {t('Edit partition filter')}
      </Button>
    </Flex>
  );
}
