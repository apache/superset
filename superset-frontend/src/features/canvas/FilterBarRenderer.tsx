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
const Row = styled(Bar)`
  flex-direction: row;

  > :first-child {
    flex: 1 1 auto;
    min-width: 0;
  }

  > [data-test='canvas-filter-bar-actions'] {
    flex: 0 0 auto;
    align-self: flex-end;
  }
`;

// Not stretched: a vertical bar's buttons sit right under the filters, as on
// a dashboard, however tall the bar is.
const Grid = styled.div`
  min-height: 0;
`;

const Actions = styled.div`
  ${({ theme }) => css`
    display: flex;
    flex-wrap: wrap;
    justify-content: flex-end;
    gap: ${theme.sizeUnit * 2}px;
    padding: ${theme.sizeUnit}px ${theme.sizeUnit * 2}px;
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
    <CanvasBareCardsContext.Provider value={vertical}>
      <Grid>
        {renderGrid(
          vertical
            ? { rowUnit: VERTICAL_BAR_ROW_UNIT, stacked: true }
            : undefined,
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
            <Button
              buttonStyle="secondary"
              buttonSize="small"
              onClick={clearAll}
            >
              {t('Clear all')}
            </Button>
            <Button
              buttonStyle="primary"
              buttonSize="small"
              onClick={apply}
              disabled={!dirty}
            >
              {t('Apply')}
            </Button>
          </Actions>
        )}
      </Surface>
    </FilterBarContext.Provider>
  );
}
