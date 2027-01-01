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
import { styled } from '@apache-superset/core/theme';
import { Tooltip } from '@superset-ui/core/components';
import { Icons } from '@superset-ui/core/components/Icons';
import { isFilterHidden } from '../../hiddenFilters';

const Marker = styled.span`
  ${({ theme }) => `
    display: inline-flex;
    align-items: center;
    margin-left: ${theme.sizeUnit}px;
    color: ${theme.colorTextTertiary};
  `}
`;

/**
 * Eye-off marker shown next to a hidden filter's name. It only renders for
 * editors; viewers never get the hidden filter's control at all.
 */
export const HiddenFilterIndicator = ({
  filter,
}: {
  filter: { type?: string; hidden?: boolean };
}) => {
  if (!isFilterHidden(filter)) {
    return null;
  }
  return (
    <Tooltip title={t('Hidden from viewers. It still applies to charts.')}>
      <Marker data-test="hidden-filter-indicator">
        <Icons.EyeInvisibleOutlined
          iconSize="s"
          aria-label={t('Hidden from viewers')}
        />
      </Marker>
    </Tooltip>
  );
};
