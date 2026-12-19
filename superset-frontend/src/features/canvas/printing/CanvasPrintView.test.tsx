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
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

import { SupersetClient } from '@superset-ui/core';
import { act, render, waitFor } from 'spec/helpers/testing-library';
import CanvasPrintView from './CanvasPrintView';
import { transformPrintLayout } from './transformPrintLayout';
import type { CanvasSnapshot } from './types';

const mockResize = jest.fn();
const mockSetOption = jest.fn();
let mockFinish: () => void;
jest.mock('echarts', () => ({
  init: () => ({
    on: (event: string, callback: () => void) => {
      if (event === 'finished') mockFinish = callback;
    },
    resize: mockResize,
    setOption: mockSetOption,
    dispose: jest.fn(),
  }),
}));

test.each([28, 68])(
  'reserves %i px for the title and waits for chart completion',
  async titleHeight => {
    const snapshot: CanvasSnapshot = {
      version: 2,
      rootId: 'root',
      jobId: 'job',
      nodes: {
        root: { id: 'root', type: 'grid', children: ['sales'] },
        sales: {
          id: 'sales',
          type: 'echarts',
          props: {
            title: 'Monthly sales by region',
            dataBinding: { datasetId: 1 },
            echartsOptions: { series: [{ type: 'pie', data: [12] }] },
          },
        },
      },
      placements: { sales: { col: 1, row: 1, colSpan: 24, rowSpan: 100 } },
      gridColumns: {},
      colors: { labelColors: {} },
      filters: [],
    };
    const layout = transformPrintLayout(snapshot, {
      paper: 'A4',
      orientation: 'portrait',
      marginsMm: { top: 10, right: 10, bottom: 10, left: 10 },
    });
    const measure = jest
      .spyOn(HTMLHeadingElement.prototype, 'getBoundingClientRect')
      .mockReturnValue({ height: titleHeight } as DOMRect);
    const query = jest.spyOn(SupersetClient, 'post').mockResolvedValue({
      json: { result: { rows: [{ value: 12 }], coltypes: [0] } },
      response: new Response(),
    });
    mockSetOption.mockClear();
    try {
      const { container } = render(
        <CanvasPrintView snapshot={snapshot} layout={layout} />,
      );
      const report = container.querySelector('.canvas-print-document');
      await waitFor(() => expect(mockSetOption).toHaveBeenCalled());
      expect(query).toHaveBeenCalled();
      expect(mockResize).toHaveBeenLastCalledWith(
        expect.objectContaining({
          height: layout.area.contentHeightPx - titleHeight,
        }),
      );
      await act(async () => {
        await document.fonts?.ready;
        await new Promise(resolve =>
          requestAnimationFrame(() => requestAnimationFrame(resolve)),
        );
      });
      expect(report).toHaveAttribute('data-print-status', 'loading');
      act(() => mockFinish());
      await waitFor(() =>
        expect(report).toHaveAttribute('data-print-status', 'ready'),
      );
    } finally {
      measure.mockRestore();
      query.mockRestore();
    }
  },
);
