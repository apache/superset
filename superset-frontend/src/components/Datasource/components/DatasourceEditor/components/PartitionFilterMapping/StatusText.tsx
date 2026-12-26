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
import { useLayoutEffect, useRef, useState } from 'react';
import {
  css,
  isThemeDark,
  styled,
  type SupersetTheme,
} from '@apache-superset/core/theme';
import { Tooltip, Typography } from '@superset-ui/core/components';

/**
 * A help, notice or status line in the partition filter UI.
 *
 * One style for all of them, at the size of the link buttons that sit in the
 * same lines. colorTextSecondary rather than `type="secondary"`: that is
 * colorTextDescription, which is under 4.5:1 on a light background.
 */
const StatusText = styled(Typography.Text)`
  ${({ theme }) => css`
    color: ${theme.colorTextSecondary};
    font-size: ${theme.fontSizeSM}px;
  `}
`;

/** A link inside a line of text: no button padding or height of its own. */
export const inlineLink = css`
  padding: 0;
  height: auto;
`;

/**
 * antd's own keyboard focus ring, for the few focusable elements here that
 * are not antd controls and would otherwise get the browser's.
 */
export const focusRing = (theme: SupersetTheme) => css`
  &:focus-visible {
    outline: ${theme.lineWidthFocus}px solid ${theme.colorPrimaryBorder};
    outline-offset: 1px;
  }
`;

/**
 * The error text shade that reads at 4.5:1 on the card in each theme:
 * colorError itself is 4.1:1 on white and 3.5:1 on the dark card.
 */
export const errorTextColor = (theme: SupersetTheme) =>
  isThemeDark(theme) ? theme.colorErrorTextHover : theme.colorErrorTextActive;

/** A status line that reports an error, in the readable error shade. */
export const ErrorText = styled(StatusText)`
  ${({ theme }) => css`
    color: ${errorTextColor(theme)};
  `}
`;

/**
 * An error on one line: a longer one -- a database's own message -- ends in
 * an ellipsis, with the whole text in a tooltip, reachable by keyboard too.
 */
export function OneLineError({ children }: { children: string }) {
  const ref = useRef<HTMLSpanElement>(null);
  const [truncated, setTruncated] = useState(false);
  useLayoutEffect(() => {
    const element = ref.current;
    if (!element) {
      return undefined;
    }
    const measure = () =>
      setTruncated(element.scrollWidth > element.clientWidth);
    measure();
    if (typeof ResizeObserver === 'undefined') {
      return undefined;
    }
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, [children]);
  return (
    <Tooltip title={truncated ? children : undefined}>
      <span
        ref={ref}
        // Focusable only when cut short: it is then the tooltip's trigger,
        // and tooltips open on focus too.
        // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
        tabIndex={truncated ? 0 : undefined}
        css={(theme: SupersetTheme) => css`
          display: block;
          overflow: hidden;
          text-overflow: ellipsis;
          white-space: nowrap;
          ${focusRing(theme)}
        `}
      >
        {children}
      </span>
    </Tooltip>
  );
}

export default StatusText;
