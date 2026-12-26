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
import { useContext, type ReactNode } from 'react';
import { t } from '@apache-superset/core/translation';
import { css, styled } from '@apache-superset/core/theme';
import ChangeTag from './ChangeTag';
import { WidgetMarkContext } from './changeMarks';

/**
 * A floor only where the box has the room, so a narrow placement does not
 * spill over its neighbour.
 */
const Wrapper = styled.div`
  ${({ theme }) => css`
    display: flex;
    flex-direction: column;
    gap: ${theme.sizeUnit}px;
    min-width: min(100%, ${theme.sizeUnit * 50}px);
  `}
`;

/**
 * The label and, in a draft, the change tag beside it. Held at the label's
 * height so the control below does not move when a tag appears.
 */
const LabelRow = styled.div`
  ${({ theme }) => css`
    display: flex;
    align-items: center;
    gap: ${theme.marginXS}px;
    min-width: 0;
    height: ${theme.fontSizeSM * theme.lineHeightSM}px;

    .ant-tag {
      flex: none;
      margin: 0;
    }
  `}
`;

const Label = styled.span`
  ${({ theme }) => css`
    flex: 0 1 auto;
    min-width: 0;
    color: ${theme.colorTextSecondary};
    font-size: ${theme.fontSizeSM}px;
    font-weight: ${theme.fontWeightNormal};
    line-height: ${theme.lineHeightSM};
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  `}
`;

/** `order_date` as "Order date", for a filter nobody named. */
export const humanize = (column: string): string => {
  const words = column.replace(/[_-]+/g, ' ').trim().toLowerCase();
  return words.charAt(0).toUpperCase() + words.slice(1);
};

/** What a filter is called: its widget's name, else its column's. */
export const filterLabel = (title: string | undefined, column: string) =>
  title || humanize(column) || t('Filter');

/** A filter control under its small, muted label. */
export default function FilterField({
  label,
  children,
}: {
  label: string;
  children: ReactNode;
}) {
  const mark = useContext(WidgetMarkContext);
  return (
    <Wrapper>
      <LabelRow>
        <Label title={label} data-test="canvas-filter-label">
          {label}
        </Label>
        {mark && mark !== 'removed' && (
          <ChangeTag
            kind={mark}
            className="canvas-widget-mark"
            data-test="canvas-widget-mark"
          />
        )}
      </LabelRow>
      {children}
    </Wrapper>
  );
}
