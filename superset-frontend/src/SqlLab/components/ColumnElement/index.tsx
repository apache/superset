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
import { FC, ReactNode } from 'react';
import { ClassNames } from '@emotion/react';
import { t } from '@apache-superset/core/translation';
import { styled, useTheme } from '@apache-superset/core/theme';
import { Flex, Tooltip } from '@superset-ui/core/components';
import { Icons, type IconType } from '@superset-ui/core/components/Icons';

const StyledTooltip = (props: any) => {
  const theme = useTheme();
  return (
    <ClassNames>
      {({ css }) => (
        <Tooltip
          overlayClassName={css`
            .ant-tooltip-container {
              max-width: ${theme.sizeUnit * 125}px;
              word-wrap: break-word;
              text-align: center;

              pre {
                background: transparent;
                border: none;
                text-align: left;
                color: ${theme.colorBgLayout};
                font-size: ${theme.fontSizeXS}px;
              }
            }
          `}
          {...props}
        />
      )}
    </ClassNames>
  );
};

const Hr = styled.hr`
  margin-top: ${({ theme }) => theme.sizeUnit * 1.5}px;
`;

const iconMap: Record<string, FC<IconType>> = {
  pk: Icons.KeyOutlined,
  fk: Icons.LinkOutlined,
  index: Icons.BookOutlined,
};

const tooltipTitleMap = {
  pk: t('Primary key'),
  fk: t('Foreign key'),
  index: t('Index'),
};

export type ColumnKeyTypeType = keyof typeof tooltipTitleMap;

interface ColumnElementProps {
  column: {
    name: string;
    keys?: { type: ColumnKeyTypeType }[];
    type: string;
  };
  actions?: ReactNode;
}

const ColumnType = styled.div`
  white-space: nowrap;
  color: ${({ theme }) => theme.colorTextDescription};
  font-size: ${({ theme }) => theme.fontSizeSM}px;
`;

const ColumnElement = ({ column, actions }: ColumnElementProps) => {
  const theme = useTheme();
  let columnName: ReactNode = column.name;
  let icons;
  if (column.keys && column.keys.length > 0) {
    columnName = <strong>{column.name}</strong>;
    icons = column.keys.map((key, i) => {
      const KeyIcon = iconMap[key.type];
      return (
        <span key={i} className="ColumnElement">
          <StyledTooltip
            placement="right"
            title={
              <>
                <strong>{tooltipTitleMap[key.type]}</strong>
                <Hr />
                <pre className="text-small">
                  {JSON.stringify(key, null, '  ')}
                </pre>
              </>
            }
          >
            {' '}
            <KeyIcon iconSize="s" iconColor={theme.colorTextSecondary} />
          </StyledTooltip>
        </span>
      );
    });
  }
  return (
    <Flex align="center" justify="space-between">
      <div data-test="col-name">
        {columnName}
        {icons}
        {actions}
      </div>
      <ColumnType>{column.type}</ColumnType>
    </Flex>
  );
};

export default ColumnElement;
