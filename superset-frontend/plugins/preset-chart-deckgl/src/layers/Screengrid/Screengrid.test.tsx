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
import { fireEvent, render, screen } from '@testing-library/react';
import '@testing-library/jest-dom';
import { supersetTheme, ThemeProvider } from '@apache-superset/core/theme';
import Tooltip from '../../components/Tooltip';
import { getLayer } from './Screengrid';

// maplibre-gl 6 is ESM-only, so jest can't resolve it; DeckGLContainer.tsx
// (pulled in via factory.tsx) calls setWorkerUrl() on it at import time.
jest.mock('maplibre-gl', () => ({ setWorkerUrl: jest.fn() }), {
  virtual: true,
});

test('Escape keeps a ScreenGrid cell dismissed while the pointer moves, but not the next cell', () => {
  const setTooltip = jest.fn();
  const layer = getLayer({
    formData: { slice_id: 1, grid_size: 20 },
    payload: { data: { features: [] } },
    setTooltip,
    setDataMask: () => {},
    onContextMenu: () => {},
    filterState: {},
    datasource: {},
    onSelect: () => {},
    emitCrossFilters: false,
  } as any);
  const onHover = (layer.props as any).onHover as (info: object) => void;

  // Two cells whose tooltips render identical content; only the picked
  // index tells them apart.
  const hoverCell = (index: number, x: number) => {
    onHover({
      picked: true,
      index,
      layer: { id: layer.id },
      x,
      y: 20,
      coordinate: [1, 2],
      object: { value: 5, cellWeight: 5 },
    });
    return setTooltip.mock.calls[setTooltip.mock.calls.length - 1][0];
  };
  const renderTooltip = (tooltip: object) => (
    <ThemeProvider theme={supersetTheme}>
      <Tooltip tooltip={tooltip as any} />
    </ThemeProvider>
  );
  const tooltipShown = () => screen.queryByText(/^Points:/);

  const { rerender } = render(renderTooltip(hoverCell(0, 10)));
  expect(tooltipShown()).toBeInTheDocument();

  fireEvent.keyDown(document, { key: 'Escape' });
  expect(tooltipShown()).not.toBeInTheDocument();

  // Moving within cell A rebuilds the tooltip; the dismissal sticks.
  rerender(renderTooltip(hoverCell(0, 14)));
  expect(tooltipShown()).not.toBeInTheDocument();

  // Cell B has the same content but is a different cell, so it shows.
  rerender(renderTooltip(hoverCell(1, 30)));
  expect(tooltipShown()).toBeInTheDocument();
});
