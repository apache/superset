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
import type { PlacementData, MonthlyFormats } from './chartData';
import type { CanvasRendererProps } from 'src/core/canvas/types';
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from 'spec/helpers/testing-library';
import { logging } from '@apache-superset/core/utils';
import EchartsRenderer from './EchartsRenderer';

const mockRows = {
  monthlyFormats: undefined as MonthlyFormats | undefined,
  rows: [{ x: 1 }] as Record<string, unknown>[],
  fields: undefined as PlacementData['fields'],
  query: 'SELECT 1',
  language: 'sql',
  datasource: '13__table',
  retry: jest.fn(),
  loading: false,
  error: undefined as string | undefined,
};

jest.mock('../useWidgetRows', () => ({
  ...jest.requireActual('../useWidgetRows'),
  useWidgetRows: () => mockRows,
}));

const mockSetOption = jest.fn();
const mockResize = jest.fn();
const mockDispose = jest.fn();
const mockOn = jest.fn();
const mockGetWidth = jest.fn(() => 620);

jest.mock('echarts', () => ({
  init: () => ({
    setOption: mockSetOption,
    dispose: mockDispose,
    resize: mockResize,
    getWidth: () => mockGetWidth(),
    getHeight: () => 360,
    convertToPixel: (_finder: unknown, value: number) => value * 80,
    containPixel: () => false,
    on: mockOn,
    off: jest.fn(),
  }),
}));

const widget = {
  canvasId: 7,
  nodeId: 'chart',
  widgetType: 'echarts',
  props: { echartsOptions: {} },
  filters: [],
  crossFilters: [],
  customizations: [],
  colors: { labelColors: {} },
  refreshKey: 0,
} as unknown as CanvasRendererProps;

test('the chart opts its canvas out of the widget drag', () => {
  // ECharts paints its own drag targets -- a dataZoom slider, a brush, graph
  // roam -- onto its canvas, where they are pixels rather than elements. The
  // check that stops a press on a control becoming a widget move walks the
  // DOM, so it has nothing to match, and dragging a zoom handle in a plan
  // would move the widget and persist it on release.
  render(<EchartsRenderer {...widget} />, { useRedux: true, useRouter: true });

  expect(screen.getByTestId('canvas-echarts')).toHaveAttribute(
    'data-canvas-no-drag',
  );
});

beforeEach(() => {
  mockSetOption.mockClear();
  mockOn.mockClear();
  mockGetWidth.mockImplementation(() => 620);
  Object.assign(mockRows, {
    rows: [{ x: 1 }],
    monthlyFormats: undefined,
    fields: undefined,
    loading: false,
    error: undefined,
  });
});

test('a chart still loading shows a placeholder, not a blank box', () => {
  Object.assign(mockRows, { rows: [], loading: true });
  render(<EchartsRenderer {...widget} />, { useRedux: true, useRouter: true });

  expect(screen.getByTestId('canvas-widget-loading')).toBeInTheDocument();
});

test('a chart with no rows says so', () => {
  Object.assign(mockRows, { rows: [] });
  render(
    <EchartsRenderer
      {...widget}
      filters={[{ filterNodeId: 'f', value: { values: ['EMEA'] } }]}
    />,
    { useRedux: true, useRouter: true },
  );

  expect(
    screen.getByText('No results for the current filters'),
  ).toBeInTheDocument();
});

test('a failed query keeps its message behind Details', () => {
  Object.assign(mockRows, { rows: [], error: 'column "x" does not exist' });
  render(<EchartsRenderer {...widget} />, { useRedux: true, useRouter: true });

  expect(screen.getByRole('alert')).toHaveTextContent(
    "This widget's data couldn't be loaded.",
  );
  expect(screen.queryByText('column "x" does not exist')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Details' }));
  expect(screen.getByText('column "x" does not exist')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument();
});

const drawnTooltip = async (echartsOptions: Record<string, unknown>) => {
  render(<EchartsRenderer {...widget} props={{ echartsOptions }} />, {
    useRedux: true,
    useRouter: true,
  });
  await waitFor(() => expect(mockSetOption).toHaveBeenCalled());
  return mockSetOption.mock.lastCall?.[0].tooltip;
};

// Canvas cells and groups clip their overflow. Rich-text tooltips are drawn
// on the chart's own canvas, and ECharts confines them to the chart when
// `confine` is unset, so a tooltip never spills past the chart into the
// cell's clipped overflow.
test('the drawn tooltip is rich text left to ECharts confinement', async () => {
  const tooltip = await drawnTooltip({ tooltip: { trigger: 'axis' } });

  expect(tooltip).toMatchObject({ trigger: 'axis', renderMode: 'richText' });
  expect(tooltip).not.toHaveProperty('confine');
});

test('every drawn tooltip of an array is rich text', async () => {
  const tooltips = await drawnTooltip({
    tooltip: [{ trigger: 'axis' }, { trigger: 'item' }],
  });

  expect(tooltips).toEqual([
    expect.objectContaining({ trigger: 'axis', renderMode: 'richText' }),
    expect.objectContaining({ trigger: 'item', renderMode: 'richText' }),
  ]);
  tooltips.forEach((tooltip: Record<string, unknown>) =>
    expect(tooltip).not.toHaveProperty('confine'),
  );
});

test.each([true, false])(
  'resize alone redraws; font/zoom only lay out managed=%s axes',
  async managed => {
    const context = jest
      .spyOn(HTMLCanvasElement.prototype, 'getContext')
      .mockReturnValue({
        measureText: () => ({ width: 20 }),
      } as unknown as CanvasRenderingContext2D);
    const callbacks = new Map<number, FrameRequestCallback>();
    let next = 0;
    const request = jest
      .spyOn(window, 'requestAnimationFrame')
      .mockImplementation(callback => {
        next += 1;
        callbacks.set(next, callback);
        return next;
      });
    const cancel = jest
      .spyOn(window, 'cancelAnimationFrame')
      .mockImplementation(id => {
        callbacks.delete(id);
      });
    let resize = () => {};
    const disconnect = jest.fn();
    const observer = jest
      .spyOn(window, 'ResizeObserver')
      .mockImplementation(callback => {
        const instance = {
          observe: jest.fn(),
          unobserve: jest.fn(),
          disconnect,
        };
        resize = () => callback([], instance);
        return instance;
      });
    const previousFonts = document.fonts;
    const fonts = {
      ready: Promise.resolve(),
      addEventListener: jest.fn(),
      removeEventListener: jest.fn(),
    };
    Object.defineProperty(document, 'fonts', {
      configurable: true,
      value: fonts,
    });
    mockResize.mockClear();
    mockDispose.mockClear();
    try {
      const { unmount } = render(
        <EchartsRenderer
          {...widget}
          title="Card title"
          props={{
            echartsOptions: {
              title: { text: 'Internal title' },
              xAxis: {
                type: 'category',
                data: ['Cars', 'Trains'],
                ...(managed ? {} : { axisLabel: { interval: 'auto' } }),
              },
              yAxis: { type: 'value' },
              series: [{ type: 'bar', data: [1, 2] }],
            },
          }}
        />,
        { useRedux: true, useRouter: true },
      );
      await waitFor(() => expect(fonts.addEventListener).toHaveBeenCalled());
      expect(mockSetOption.mock.calls[0][0].title).not.toHaveProperty('text');
      act(() => {
        resize();
        resize();
      });
      expect(callbacks.size).toBe(1);
      act(() => {
        const pending = [...callbacks.values()];
        callbacks.clear();
        pending.forEach(callback => callback(0));
      });
      expect(mockResize).toHaveBeenCalledTimes(1);
      if (managed)
        expect(mockSetOption).toHaveBeenCalledWith(
          expect.objectContaining({
            xAxis: expect.objectContaining({
              axisLabel: expect.objectContaining({ interval: 0, rotate: 0 }),
            }),
          }),
        );
      const fontLoaded = fonts.addEventListener.mock.calls[0][1] as () => void;
      const zoom = mockOn.mock.calls.find(
        ([event]) => event === 'datazoom',
      )![1] as () => void;
      expect(mockOn).not.toHaveBeenCalledWith(
        'legendselectchanged',
        expect.anything(),
      );
      mockSetOption.mockClear();
      act(() => {
        fontLoaded();
        zoom();
      });
      expect(callbacks.size).toBe(managed ? 1 : 0);
      act(() => {
        const pending = [...callbacks.values()];
        callbacks.clear();
        pending.forEach(callback => callback(0));
      });
      expect(mockResize).toHaveBeenCalledTimes(1);
      expect(mockSetOption).not.toHaveBeenCalled();
      act(() => fontLoaded());
      unmount();
      expect(callbacks.size).toBe(0);
      expect(disconnect).toHaveBeenCalled();
      expect(mockDispose).toHaveBeenCalledTimes(1);
      expect(fonts.removeEventListener).toHaveBeenCalledWith(
        'loadingdone',
        fontLoaded,
      );
      fontLoaded();
      resize();
      expect(callbacks.size).toBe(0);
    } finally {
      Object.defineProperty(document, 'fonts', {
        configurable: true,
        value: previousFonts,
      });
      context.mockRestore();
      request.mockRestore();
      cancel.mockRestore();
      observer.mockRestore();
    }
  },
);

test('a failed label layout is logged and leaves the drawn chart in place', async () => {
  const context = jest
    .spyOn(HTMLCanvasElement.prototype, 'getContext')
    .mockReturnValue({
      measureText: () => ({ width: 20 }),
    } as unknown as CanvasRenderingContext2D);
  const warn = jest.spyOn(logging, 'warn').mockImplementation(() => {});
  let resize = () => {};
  const observer = jest
    .spyOn(window, 'ResizeObserver')
    .mockImplementation(callback => {
      const instance = {
        observe: jest.fn(),
        unobserve: jest.fn(),
        disconnect: jest.fn(),
      };
      resize = () => callback([], instance);
      return instance;
    });
  const frames: FrameRequestCallback[] = [];
  const request = jest
    .spyOn(window, 'requestAnimationFrame')
    .mockImplementation(callback => frames.push(callback));
  mockGetWidth.mockImplementation(() => {
    throw new Error('layout broke');
  });
  try {
    render(
      <EchartsRenderer
        {...widget}
        props={{
          echartsOptions: {
            xAxis: { type: 'category', data: ['Cars', 'Trains'] },
            yAxis: { type: 'value' },
            series: [{ type: 'bar', data: [1, 2] }],
          },
        }}
      />,
      { useRedux: true, useRouter: true },
    );
    await waitFor(() => expect(warn).toHaveBeenCalledTimes(1));
    expect(mockSetOption).toHaveBeenCalledTimes(1);
    expect(screen.queryByText("This chart couldn't be drawn.")).toBeNull();
    act(() => resize());
    act(() => frames.splice(0).forEach(callback => callback(0)));
    expect(warn).toHaveBeenCalledTimes(2);
    expect(screen.queryByText("This chart couldn't be drawn.")).toBeNull();
  } finally {
    context.mockRestore();
    warn.mockRestore();
    observer.mockRestore();
    request.mockRestore();
  }
});

// Vehicle Sales stores North America's territory as NULL; ECharts names a
// null category "null".
test('a null category is drawn as <NULL>, as in Superset charts', async () => {
  Object.assign(mockRows, {
    rows: [
      { territory: 'EMEA', Revenue: 4979272 },
      { territory: null, Revenue: 3852061 },
      { territory: 'APAC', Revenue: 746122 },
      { territory: 'Japan', Revenue: 455173 },
    ],
  });
  render(
    <EchartsRenderer
      {...widget}
      props={{
        echartsOptions: {
          xAxis: {
            type: 'category',
            data: { $bind: { source: 'dimension', alias: 'territory' } },
          },
          yAxis: { type: 'value' },
          tooltip: { trigger: 'axis' },
          series: [
            {
              type: 'bar',
              name: 'Revenue',
              data: { $bind: { source: 'metric', alias: 'Revenue' } },
            },
          ],
        },
      }}
    />,
    { useRedux: true, useRouter: true },
  );
  await waitFor(() => expect(mockSetOption).toHaveBeenCalled());

  const [[drawn]] = mockSetOption.mock.calls;
  expect(drawn.xAxis.data).toEqual(['EMEA', '<NULL>', 'APAC', 'Japan']);
  expect(drawn.series[0].data).toEqual([4979272, 3852061, 746122, 455173]);
});

test.each([true, false])(
  'structured metric lineage respects inheritance %s even when renamed',
  async inheritMetricFormats => {
    mockRows.rows = [{ month: 'Jan', revenue: 1200000 }];
    mockRows.fields = {
      revenue: { role: 'metric', currency: { symbol: 'USD' } },
    };
    render(
      <EchartsRenderer
        {...widget}
        props={{
          inheritMetricFormats,
          chartType: 'bar',
          dataBinding: { metrics: ['revenue'], dimensions: ['month'] },
          customize: { series: { revenue: { displayName: 'Sales' } } },
        }}
      />,
      { useRedux: true, useRouter: true },
    );
    await waitFor(() => expect(mockSetOption).toHaveBeenCalled());
    const option = mockSetOption.mock.calls.at(-1)?.[0];
    expect(option.series[0].name).toBe('Sales');
    expect(
      (option.series[0].tooltip ?? option.tooltip).valueFormatter(1200000),
    ).toBe(inheritMetricFormats ? '$ 1.2M' : '1.2M');
  },
);

test('the drawn monthly category axis uses presentation metadata without changing its values', async () => {
  Object.assign(mockRows, {
    rows: [{ month: '2003-01', amount: 1200000 }],
    fields: { amount: { role: 'metric', currency: { symbol: 'USD' } } },
    monthlyFormats: { month: '%b %Y' },
  });
  render(
    <EchartsRenderer
      {...widget}
      props={{
        chartType: 'line',
        dataBinding: {
          datasetId: 13,
          dimensions: ['month'],
          metrics: ['amount'],
          timeGrain: 'P1M',
        },
      }}
    />,
    { useRedux: true, useRouter: true },
  );
  await waitFor(() => expect(mockSetOption).toHaveBeenCalled());
  const [[{ xAxis, series, tooltip }]] = mockSetOption.mock.calls;
  expect(xAxis.data).toEqual(['2003-01']);
  expect((series[0].tooltip ?? tooltip).valueFormatter(1200000)).toBe('$ 1.2M');
  expect(xAxis.axisLabel.formatter('2003-01')).toBe('Jan 2003');
  expect(xAxis.axisPointer.label.formatter({ value: '2003-01' })).toBe(
    'Jan 2003',
  );
});

test('recovers from a drawing error when the chart options are corrected', async () => {
  mockSetOption.mockImplementationOnce(() => {
    throw new Error('Invalid chart axis');
  });
  const { rerender } = render(<EchartsRenderer {...widget} />, {
    useRedux: true,
    useRouter: true,
  });
  expect(await screen.findByRole('alert')).toHaveTextContent(
    "This chart couldn't be drawn.",
  );
  expect(mockSetOption).toHaveBeenCalledTimes(1);
  rerender(
    <EchartsRenderer
      {...widget}
      props={{ echartsOptions: { series: [{ type: 'pie', data: [12] }] } }}
    />,
  );
  await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
  expect(mockSetOption).toHaveBeenCalledWith(
    expect.objectContaining({
      series: [expect.objectContaining({ type: 'pie' })],
    }),
  );
  expect(screen.getByTestId('canvas-echarts')).toBeVisible();
});
