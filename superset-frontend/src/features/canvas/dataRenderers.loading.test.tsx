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
import { render, screen } from 'spec/helpers/testing-library';
import { MetricTileRenderer } from './dataRenderers';

// A widget whose rows never arrive: it stays in its loading state, which is
// the only state these tests are about.
jest.mock('./useWidgetRows', () => ({
  ...jest.requireActual('./useWidgetRows'),
  useWidgetRows: () => ({ rows: [], loading: true }),
}));

const widget = {
  canvasId: 7,
  nodeId: 'sales',
  props: { dataBinding: { datasetId: 13, metrics: ['revenue'] } },
  filters: [],
  crossFilters: [],
  customizations: [],
  colors: { labelColors: {} },
  refreshKey: 0,
} as unknown as CanvasRendererProps;

test('a tile waiting for its rows spins in the middle of the box it fills', async () => {
  // The loaded value is centred in the widget's box, so a spinner pinned to
  // the top of that box jumps the moment the rows land. The table has no
  // spinner of its own to place: it hands `loading` to the table component.
  render(<MetricTileRenderer {...widget} />, { useRedux: true });

  const box = (await screen.findByTestId('loading-indicator'))
    .parentElement as HTMLElement;
  const style = getComputedStyle(box);

  expect(style.height).toBe('100%');
  expect(style.display).toBe('flex');
  expect(style.alignItems).toBe('center');
  expect(style.justifyContent).toBe('center');
});
