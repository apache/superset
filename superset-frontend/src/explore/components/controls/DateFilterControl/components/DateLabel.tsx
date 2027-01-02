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

import { forwardRef, MouseEvent, ReactNode, RefObject } from 'react';

import { css, styled } from '@apache-superset/core/theme';
import { Icons } from '@superset-ui/core/components/Icons';
import { useNonTextContrastColor } from '@superset-ui/core/components';
import { translateTimeRangeLabel } from '../utils';

export type DateLabelProps = {
  name?: string;
  label: ReactNode;
  isActive?: boolean;
  isPlaceholder?: boolean;
  onClick?: (event: MouseEvent) => void;
  // Time range limits on: a focus outline and a hidden decorative icon.
  accessible?: boolean;
  triggerRef?: RefObject<HTMLButtonElement>;
};

const LabelContainer = styled.button<{
  isActive?: boolean;
  isPlaceholder?: boolean;
  accessible?: boolean;
  restBorderColor: string;
}>`
  ${({ theme, isActive, isPlaceholder, accessible, restBorderColor }) => css`
    appearance: none;
    font: inherit;
    width: 100%;
    height: ${theme.sizeUnit * 8}px;

    display: flex;
    align-items: center;
    flex-wrap: nowrap;

    padding: 0 ${theme.sizeUnit * 3}px;

    background-color: ${theme.colorBgContainer};

    border: 1px solid ${isActive ? theme.colorPrimary : restBorderColor};
    border-radius: ${theme.borderRadius}px;

    cursor: pointer;

    transition: border-color 0.3s cubic-bezier(0.65, 0.05, 0.36, 1);
    :hover,
    :focus {
      border-color: ${theme.colorPrimary};
    }

    ${
      accessible &&
      css`
        &:focus-visible {
          outline: ${theme.lineWidthFocus}px solid ${theme.colorPrimaryBorder};
          outline-offset: 1px;
        }
      `
    }

    .date-label-content {
      color: ${isPlaceholder ? theme.colorTextPlaceholder : theme.colorText};
      overflow: hidden;
      text-overflow: ellipsis;
      min-width: 0;
      flex-shrink: 1;
      white-space: nowrap;
    }

    span[role='img'] {
      color: ${isPlaceholder ? theme.colorTextPlaceholder : theme.colorText};
      margin-left: auto;
      padding-left: ${theme.sizeUnit}px;

      & > span[role='img'] {
        line-height: 0;
      }
    }
  `}
`;

export const DateLabel = forwardRef(
  (
    { triggerRef, ...props }: DateLabelProps,
    ref: RefObject<HTMLSpanElement>,
  ) => {
    const restBorderColor = useNonTextContrastColor('colorBorder');
    return (
      <LabelContainer
        ref={triggerRef}
        type="button"
        restBorderColor={restBorderColor}
        {...props}
      >
        <span
          id={`date-label-${props.name}`}
          className="date-label-content"
          ref={ref}
        >
          {typeof props.label === 'string'
            ? translateTimeRangeLabel(props.label)
            : props.label}
        </span>
        <Icons.CalendarOutlined
          iconSize="s"
          aria-hidden={props.accessible || undefined}
        />
      </LabelContainer>
    );
  },
);
