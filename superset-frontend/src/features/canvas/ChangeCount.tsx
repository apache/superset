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
import { useState } from 'react';
import { t } from '@apache-superset/core/translation';
import { css, styled } from '@apache-superset/core/theme';
import { Icons, Popover } from '@superset-ui/core/components';
import ChangeTag from './ChangeTag';
import type { DraftChange } from './types';

/** The count, as a quiet disclosure: it opens a list in place. */
const Count = styled.button<{ $open: boolean }>`
  ${({ theme, $open }) => css`
    display: inline-flex;
    align-items: center;
    gap: ${theme.sizeUnit}px;
    height: ${theme.controlHeight}px;
    padding: 0 ${theme.sizeUnit * 2}px;
    border: none;
    border-radius: ${theme.borderRadius}px;
    background: ${$open ? theme.colorFillSecondary : 'transparent'};
    color: ${theme.colorTextSecondary};
    cursor: pointer;
    transition: background-color ${theme.motionDurationMid};

    &:hover {
      background: ${theme.colorFillTertiary};
    }

    &:focus-visible {
      outline: 2px solid ${theme.colorPrimaryBorder};
      outline-offset: -2px;
    }
  `}
`;

/**
 * Three columns sized once for the whole list -- what happened, to what, by
 * whom -- so every name begins at the same place.
 */
const Changes = styled.div`
  ${({ theme }) => css`
    min-width: ${theme.sizeUnit * 60}px;
    max-height: ${theme.sizeUnit * 80}px;
    overflow-y: auto;
    display: grid;
    grid-template-columns: auto 1fr auto;
    align-items: baseline;
    column-gap: ${theme.sizeUnit * 2}px;
    row-gap: ${theme.sizeUnit * 2}px;
  `}
`;

/** One change; its cells belong to the list's grid. */
const Change = styled.div`
  ${({ theme }) => css`
    display: contents;

    > * {
      white-space: nowrap;
    }

    .change-who {
      color: ${theme.colorTextTertiary};
    }
  `}
`;

/** How many changes a draft holds, opening the list of them. */
export default function ChangeCount({
  changes,
  titles = {},
}: {
  changes: DraftChange[];
  titles?: Record<string, string>;
}) {
  const [open, setOpen] = useState(false);
  if (changes.length === 0) return null;
  return (
    <Popover
      trigger="click"
      placement="bottomRight"
      open={open}
      onOpenChange={setOpen}
      content={
        <Changes data-test="canvas-change-list">
          {changes.map((change, index) => (
            // Nothing identifies a change: the same widget can be moved twice.
            // eslint-disable-next-line react/no-array-index-key
            <Change key={index}>
              <ChangeTag kind={change.kind} />
              <span>{titles[change.nodeId] ?? change.nodeId}</span>
              <span className="change-who">
                {change.by === 'ai' ? t('AI') : t('You')}
              </span>
            </Change>
          ))}
        </Changes>
      }
    >
      <Count type="button" $open={open} data-test="canvas-draft-changes">
        {t('%s change(s)', changes.length)}
        <Icons.DownOutlined iconSize="xs" />
      </Count>
    </Popover>
  );
}
