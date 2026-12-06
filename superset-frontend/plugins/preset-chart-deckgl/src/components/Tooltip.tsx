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

import { safeHtmlSpan, useEscapeToClose } from '@superset-ui/core';
import { styled } from '@apache-superset/core/theme';
import { ReactNode, useEffect, useState } from 'react';

export type TooltipProps = {
  tooltip:
    | {
        x: number;
        y: number;
        content: ReactNode;
        /**
         * Stable identity of the hovered object (e.g. layer id + picked
         * index). An Escape dismissal lasts until this changes or the
         * tooltip hides, so it survives cursor moves over the same object.
         */
        id?: string;
      }
    | null
    | undefined;
  variant?: 'default' | 'custom';
};

const StyledDiv = styled.div<{
  top: number;
  left: number;
  variant: 'default' | 'custom';
}>`
  ${({ theme, top, left, variant }) => `
    position: absolute;
    top: ${top}px;
    left: ${left}px;
    z-index: 9;
    /* deck.gl tooltips track the cursor across the canvas: capturing pointer
       events here would block layer hover/click and cause flicker as the
       cursor enters and leaves the floating tooltip. The tooltip can be
       dismissed with Escape (WCAG 1.4.13 "dismissable"), but it cannot be
       hovered itself, so the "hoverable" criterion is not addressed here. */
    pointer-events: none;
    padding: ${theme.sizeUnit * 2}px;
    margin: ${variant === 'default' ? theme.sizeUnit * 2 : theme.sizeUnit * 3}px;
    background: ${theme.colorBgElevated};
    color: ${theme.colorText};
    max-width: 300px;
    font-size: ${theme.fontSizeSM}px;
    border: 1px solid ${theme.colorBorder};
    border-radius: ${theme.borderRadius}px;
    box-shadow: ${theme.boxShadowSecondary};
  `}
`;

export default function Tooltip(props: TooltipProps) {
  const { tooltip, variant = 'default' } = props;
  const [dismissed, setDismissed] = useState(false);

  // Escape hides the tooltip for the object under the cursor. Layers build new
  // content on every mouse move, so content identity can't be used here:
  // reset only when the hovered object changes or the tooltip hides.
  const hoverKey = tooltip ? (tooltip.id ?? '') : null;
  useEffect(() => {
    setDismissed(false);
  }, [hoverKey]);

  useEscapeToClose(!!tooltip && !dismissed, () => setDismissed(true));

  if (!tooltip || dismissed) {
    return null;
  }

  const { x, y, content } = tooltip;
  const safeContent =
    typeof content === 'string' ? safeHtmlSpan(content) : content;

  return (
    <StyledDiv top={y} left={x} variant={variant}>
      {safeContent}
    </StyledDiv>
  );
}
