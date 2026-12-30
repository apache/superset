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
import type { CanvasRendererProps } from 'src/core/canvas/types';
import { t } from '@apache-superset/core/translation';
import { css, styled } from '@apache-superset/core/theme';
import { Button } from '@superset-ui/core/components';
import { FilterBarContext, useFilterBar } from './filterBar';
import { CanvasBareCardsContext } from './widgetChrome';

/**
 * Rows of a vertical bar's grid, in pixels: one filter per row, its label
 * and control filling it, with the canvas gap between filters. The
 * dashboard converter sizes the bar from this number.
 */
export const VERTICAL_BAR_ROW_UNIT = 56;
/**
 * A horizontal bar's row: a filter spans two, which with the gap between
 * them is its label over its control, so a line of filters fits the panel
 * and its padding inside the bar's own two rows.
 */
export const HORIZONTAL_BAR_ROW_UNIT = 20;
/** A horizontal bar's padding above and below its filters, together. */
const HORIZONTAL_BAR_PADDING = 16;

/**
 * The canvas rows a horizontal bar takes whose filters fill `rows` of its own
 * rows. Mirrors the server's `horizontal_bar_rows`.
 */
export const horizontalBarRows = (
  rows: number,
  gap: number,
  canvasRowUnit: number,
): number =>
  rows
    ? Math.ceil(
        (rows * HORIZONTAL_BAR_ROW_UNIT +
          (rows - 1) * gap +
          HORIZONTAL_BAR_PADDING +
          gap) /
          (canvasRowUnit + gap),
      )
    : 0;

const Bar = styled.div`
  display: flex;
  flex-direction: column;
  height: 100%;
`;

/**
 * A vertical bar is one panel, as the dashboard's is: the filters sit on it
 * rather than each on a card.
 */
const Panel = styled(Bar)`
  ${({ theme }) => css`
    background-color: ${theme.dashboardTileBg ?? theme.colorBgContainer};
    border: ${
      theme.dashboardTileBorder ??
      `${theme.lineWidth}px ${theme.lineType} ${theme.colorBorder}`
    };
    border-radius: ${theme.dashboardTileBorderRadius ?? theme.borderRadius}px;
    padding: ${theme.sizeUnit * 2}px;
  `}
`;

/**
 * A horizontal bar keeps its buttons beside its filters, as a dashboard's
 * does, so they take no row of their own.
 */
// One strip, as the dashboard's horizontal bar: the filters and, level
// with their controls, the buttons.
const Row = styled(Panel)`
  ${({ theme }) => css`
    flex-direction: row;
    align-items: center;
    gap: ${theme.sizeUnit * 4}px;
    padding: ${theme.sizeUnit * 2}px ${theme.sizeUnit * 4}px;

    > :first-child {
      flex: 1 1 auto;
      min-width: 0;
    }
  `}
`;

// Not stretched: a vertical bar's buttons sit right under the filters, as on
// a dashboard, however tall the bar is.
const Grid = styled.div`
  min-height: 0;
`;

// Down by a filter's label and the gap under it, so the buttons line up
// with the controls rather than the labels.
const Actions = styled.div`
  ${({ theme }) => css`
    flex: 0 0 auto;
    display: flex;
    gap: ${theme.sizeUnit * 2}px;
    margin-top: ${theme.fontSizeSM * theme.lineHeightSM + theme.sizeUnit}px;
  `}
`;

/** As the dashboard's panel ends: Apply across the bar, Clear all under it. */
const VerticalActions = styled.div`
  ${({ theme }) => css`
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: ${theme.sizeUnit}px;
    padding: ${theme.sizeUnit * 2}px ${theme.sizeUnit * 2}px 0;

    > button:first-of-type {
      width: 100%;
    }
    > button:last-of-type {
      color: ${theme.colorTextSecondary};
      &:hover {
        color: ${theme.colorPrimaryText};
      }
    }
  `}
`;

/**
 * Renders the `filter.bar` widget: its filters on its own grid and, when it
 * applies them manually, Apply and Clear all below them. Filters publish as
 * they change otherwise.
 */
export default function FilterBarRenderer({
  props,
  renderGrid,
}: CanvasRendererProps) {
  const manual = props?.applyMode === 'manual';
  const vertical = props?.orientation === 'vertical';
  const { api, dirty, apply, clearAll } = useFilterBar(manual);
  const Surface = vertical ? Panel : Row;
  const grid = (
    <CanvasBareCardsContext.Provider value>
      <Grid>
        {renderGrid(
          vertical
            ? { rowUnit: VERTICAL_BAR_ROW_UNIT, stacked: true }
            : { rowUnit: HORIZONTAL_BAR_ROW_UNIT },
        )}
      </Grid>
    </CanvasBareCardsContext.Provider>
  );
  if (!api) return <Surface>{grid}</Surface>;
  return (
    <FilterBarContext.Provider value={api}>
      <Surface>
        {grid}
        {vertical ? (
          <VerticalActions data-test="canvas-filter-bar-actions">
            <Button buttonStyle="primary" onClick={apply} disabled={!dirty}>
              {t('Apply filters')}
            </Button>
            <Button buttonStyle="link" buttonSize="small" onClick={clearAll}>
              {t('Clear all')}
            </Button>
          </VerticalActions>
        ) : (
          <Actions data-test="canvas-filter-bar-actions">
            <Button buttonStyle="secondary" onClick={clearAll}>
              {t('Clear all')}
            </Button>
            <Button buttonStyle="primary" onClick={apply} disabled={!dirty}>
              {t('Apply')}
            </Button>
          </Actions>
        )}
      </Surface>
    </FilterBarContext.Provider>
  );
}
