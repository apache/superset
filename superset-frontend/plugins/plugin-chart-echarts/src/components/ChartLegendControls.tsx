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
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY
 * KIND, either express or implied.  See the License for the
 * specific language governing permissions and limitations
 * under the License.
 */
import { useLayoutEffect, useRef, useState } from 'react';
import { styled } from '@apache-superset/core/theme';
import { t } from '@apache-superset/core/translation';
import { Icons, Tooltip } from '@superset-ui/core/components';
import { LegendOrientation } from '../types';

export const LEGEND_CONTROLS_VERTICAL_OFFSET = 2;
export const LEGEND_CONTROLS_LEGEND_TOP = 36;

export const LEGEND_CONTROLS_INSET = 8;
export const LEGEND_CONTROLS_GAP = 12;
export const LEGEND_CONTROLS_VERTICAL_GAP = 8;
export const LEGEND_ITEM_ROW_HEIGHT = 20;

export function getMinimumChartLegendControlsWidth(
  showSelectors: boolean,
  showHighlight: boolean,
) {
  const buttonCount = (showSelectors ? 2 : 0) + (showHighlight ? 1 : 0);
  return buttonCount * 28 + Math.max(buttonCount - 1, 0) * 4;
}

export function useChartLegendControlsWidth(
  enabled: boolean,
  controlsKey: string,
) {
  const ref = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);

  useLayoutEffect(() => {
    if (!enabled) {
      setWidth(0);
      return undefined;
    }

    const element = ref.current;
    if (!element) {
      return undefined;
    }

    const measure = () => {
      const measuredWidth = element.getBoundingClientRect().width;
      setWidth(currentWidth =>
        currentWidth === measuredWidth ? currentWidth : measuredWidth,
      );
    };
    measure();

    if (typeof ResizeObserver === 'undefined') {
      return undefined;
    }

    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, [controlsKey, enabled]);

  return { ref, width };
}

const ControlsRow = styled.div<{ overlay?: boolean }>`
  ${({ overlay, theme }) => `
    align-items: center;
    background: ${theme.colorBgContainer};
    display: flex;
    gap: ${theme.sizeUnit}px;
    justify-content: flex-end;
    padding-bottom: ${theme.sizeUnit}px;
    position: ${overlay ? 'static' : 'sticky'};
    top: 0;
    width: ${overlay ? 'max-content' : '100%'};
    z-index: 1;
  `}
`;

const ControlButton = styled.button`
  ${({ theme }) => `
    background: transparent;
    border: 1px solid ${theme.colorBorder};
    border-radius: ${theme.borderRadius}px;
    color: ${theme.colorText};
    cursor: pointer;
    font: inherit;
    min-height: ${theme.sizeUnit * 7}px;
    min-width: ${theme.sizeUnit * 7}px;
    padding: 0 ${theme.sizeUnit * 2}px;

    &:hover {
      color: ${theme.colorPrimary};
    }

    &[aria-pressed='true'] {
      background: ${theme.colorPrimary};
      border-color: ${theme.colorPrimary};
      color: ${theme.colorTextLightSolid};
    }
  `}
`;

export type ChartLegendControlsProps = {
  highlightMode?: boolean;
  orientation?: LegendOrientation;
  onAll: () => void;
  onHighlightToggle?: () => void;
  onInverse: () => void;
  overlay?: boolean;
  showHighlight?: boolean;
  showSelectors: boolean;
};

export default function ChartLegendControls({
  highlightMode = false,
  orientation,
  onAll,
  onHighlightToggle,
  onInverse,
  overlay,
  showHighlight = false,
  showSelectors,
}: ChartLegendControlsProps) {
  if (!showSelectors && !showHighlight) {
    return null;
  }
  const tooltipPlacement =
    orientation === LegendOrientation.Bottom ? 'top' : 'bottom';

  return (
    <ControlsRow overlay={overlay}>
      {showSelectors && (
        <>
          <Tooltip placement={tooltipPlacement} title={t('All')}>
            <ControlButton type="button" aria-label={t('All')} onClick={onAll}>
              <Icons.AppstoreOutlined iconSize="m" aria-hidden />
            </ControlButton>
          </Tooltip>
          <Tooltip placement={tooltipPlacement} title={t('Inverse')}>
            <ControlButton
              type="button"
              aria-label={t('Inverse')}
              onClick={onInverse}
            >
              <Icons.SwapOutlined iconSize="m" aria-hidden />
            </ControlButton>
          </Tooltip>
        </>
      )}
      {showHighlight && (
        <Tooltip placement={tooltipPlacement} title={t('Highlight')}>
          <ControlButton
            type="button"
            aria-label={t('Highlight')}
            aria-pressed={highlightMode}
            onClick={() => onHighlightToggle?.()}
          >
            <Icons.HighlightOutlined iconSize="m" aria-hidden />
          </ControlButton>
        </Tooltip>
      )}
    </ControlsRow>
  );
}
