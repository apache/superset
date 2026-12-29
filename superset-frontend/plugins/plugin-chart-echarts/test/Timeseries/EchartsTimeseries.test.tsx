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
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react';
import '@testing-library/jest-dom';
import {
  AxisType,
  DTTM_ALIAS,
  TimeGranularity,
  VizType,
} from '@superset-ui/core';
import { supersetTheme, ThemeProvider } from '@apache-superset/core/theme';
import { GenericDataType } from '@apache-superset/core/common';
import { logging } from '@apache-superset/core/utils';
import type { ECElementEvent } from 'echarts/types/src/util/types';
import EchartsTimeseries from '../../src/Timeseries/EchartsTimeseries';
import transformProps from '../../src/Timeseries/transformProps';
import { DEFAULT_FORM_DATA } from '../../src/Timeseries/constants';
import {
  EchartsTimeseriesChartProps,
  EchartsTimeseriesFormData,
  OrientationType,
  TimeseriesChartTransformedProps,
} from '../../src/Timeseries/types';
import type { EchartsProps } from '../../src/types';
import { LegendOrientation, LegendType } from '../../src/types';
import { createEchartsTimeseriesTestChartProps } from '../helpers';

jest.mock('@visx/responsive', () => ({
  ParentSize: ({
    children,
  }: {
    children: (size: object) => React.ReactNode;
  }) => {
    const React = jest.requireActual<typeof import('react')>('react');
    const hostRef = React.useRef<HTMLDivElement>(null);
    const [size, setSize] = React.useState<{
      height: number;
      width: number;
    }>();

    React.useLayoutEffect(() => {
      const frame = hostRef.current?.closest<HTMLElement>('.with-legend');
      const legend = frame?.querySelector<HTMLElement>(
        '[data-test="timeseries-custom-legend"]',
      );
      if (!frame || !legend) {
        return;
      }

      const frameHeight = Number.parseFloat(frame.style.height);
      const frameWidth = Number.parseFloat(frame.style.width);
      const maxHeight = Number.parseFloat(
        globalThis.getComputedStyle(legend).maxHeight,
      );
      const itemCount = legend.querySelectorAll('[aria-pressed]').length;
      const selectorHeight = legend.querySelectorAll('[aria-pressed]').length
        ? 20
        : 0;
      const naturalHeight = selectorHeight + Math.ceil(itemCount / 4) * 20;
      setSize({
        height: frameHeight - Math.min(maxHeight, naturalHeight),
        width: frameWidth,
      });
    }, []);

    return <div ref={hostRef}>{size ? children(size) : null}</div>;
  },
}));

// Percent-change draggable baseline: this is the one piece of the ECharts
// rebuilds with zero prior test coverage despite six separate production
// bugs fixed against it (crash from a non-group graphic element, hardcoded
// colors, NaN from category-axis coercion, baseline resetting on rerender,
// unthrottled setOption calls, a getOption() undefined crash on warm nav).
// Echart itself is mocked as a forwardRef exposing a controllable fake
// EChartsType instance, since the baseline/drag logic drives the chart
// imperatively (setOption/convertToPixel/convertFromPixel) rather than
// through props. Defined inside the mock factory (rather than via
// mockImplementation afterward) because forwardRef() returns a React
// element descriptor, not a plain function a jest mock can invoke.
let mockChart: {
  dispatchAction: jest.Mock;
  setOption: jest.Mock;
  getHeight: jest.Mock;
  getWidth: jest.Mock;
  convertToPixel: jest.Mock;
  convertFromPixel: jest.Mock;
  getModel: jest.Mock;
};
const mockEchart = jest.fn();

jest.mock('../../src/components/Echart', () => {
  const { forwardRef, useEffect, useImperativeHandle } =
    jest.requireActual('react');
  return {
    __esModule: true,
    default: forwardRef((props: EchartsProps, ref: unknown) => {
      mockEchart(props);
      useImperativeHandle(ref, () => ({
        getEchartInstance: () => mockChart,
      }));
      const { height, echartOptions, onOptionsApplied } = props;
      useEffect(() => onOptionsApplied?.(), [echartOptions, onOptionsApplied]);
      return <div data-height={height} data-test="mock-echart" />;
    }),
  };
});

const PX_PER_UNIT = 100;

function setupChartMock() {
  mockChart = {
    dispatchAction: jest.fn(),
    setOption: jest.fn(),
    getHeight: jest.fn(() => 400),
    getWidth: jest.fn(() => 800),
    // A trivial, invertible mapping so drag pixel deltas translate to
    // predictable x-data-value deltas: pixel = x * PX_PER_UNIT.
    convertToPixel: jest.fn((_finder: unknown, x: number) => x * PX_PER_UNIT),
    convertFromPixel: jest.fn(
      (_finder: unknown, px: number) => px / PX_PER_UNIT,
    ),
    // No grid component registered; drawHandle() falls back to the full
    // chart height, matching real behavior when the lookup throws.
    getModel: jest.fn(() => {
      throw new Error('no grid component in this test double');
    }),
  };
}

function getCustomLegend(
  itemCount: number,
  overrides: Record<string, unknown> = {},
) {
  return {
    items: Array.from({ length: itemCount }, (_, index) => ({
      color: `rgb(${index % 255}, 0, 0)`,
      icon: { shape: 'box' as const, opacity: 1 },
      interactive: true,
      name: `Series ${index + 1}`,
      selected: true,
    })),
    orientation: LegendOrientation.Top,
    grid: { bottom: 20, top: 20 },
    showSelectors: true,
    ...overrides,
  };
}

const BASE_SERIES_DATA: [number, number][] = [
  [0, 10],
  [1, 20],
  [2, 30],
];

function renderTimeseries(
  overrides: Partial<TimeseriesChartTransformedProps> = {},
) {
  const props: TimeseriesChartTransformedProps = {
    formData: {
      rebasePercentChange: true,
      vizType: 'echarts_timeseries_line',
    } as any,
    height: 400,
    width: 800,
    echartOptions: { series: [{ data: BASE_SERIES_DATA }] } as any,
    groupby: [],
    labelMap: {},
    selectedValues: {},
    setDataMask: jest.fn(),
    setControlValue: jest.fn(),
    legendData: [],
    onContextMenu: jest.fn(),
    onLegendStateChanged: jest.fn(),
    onFocusedSeries: jest.fn(),
    xValueFormatter: String,
    xAxis: { label: 'x', type: AxisType.Time },
    refs: {},
    emitCrossFilters: false,
    coltypeMapping: {},
    onLegendScroll: jest.fn(),
    ...overrides,
  };
  const view = render(
    <ThemeProvider theme={supersetTheme}>
      <EchartsTimeseries {...props} />
    </ThemeProvider>,
  );
  return {
    ...view,
    rerenderTimeseries: (
      overrides: Partial<TimeseriesChartTransformedProps>,
    ) => {
      Object.assign(props, overrides);
      view.rerender(
        <ThemeProvider theme={supersetTheme}>
          <EchartsTimeseries {...props} />
        </ThemeProvider>,
      );
    },
  };
}

function getLatestEchartProps() {
  const lastCall = mockEchart.mock.calls.at(-1);
  expect(lastCall).toBeDefined();
  const [props] = lastCall as [EchartsProps];
  return props;
}

function advanceClickTimer() {
  jest.advanceTimersByTime(300);
}

// Pulls the graphic descriptor for the draggable baseline handle out of the
// most recent setOption call, mirroring how ECharts itself would read it.
function getBaselineGraphic() {
  const call = mockChart.setOption.mock.calls
    .filter(([option]) => Array.isArray(option?.graphic))
    .at(-1);
  return call?.[0].graphic[0];
}

beforeEach(() => {
  jest.clearAllMocks();
  mockEchart.mockReset();
  setupChartMock();
  jest.spyOn(window, 'requestAnimationFrame').mockImplementation(cb => {
    cb(0);
    return 0;
  });
});

afterEach(() => {
  jest.useRealTimers();
  jest.restoreAllMocks();
});

test('renders fitting content at the allocated height without a scroll viewport', () => {
  const { container } = renderTimeseries();

  expect(screen.getByTestId('mock-echart')).toHaveAttribute(
    'data-height',
    '400',
  );
  expect(container.querySelector('[style*="overflow-y"]')).toBeNull();
});

test('caps a dense custom Plain legend while keeping scrolling inside the legend region', () => {
  renderTimeseries({
    ...({ customLegend: getCustomLegend(200) } as any),
    formData: { rebasePercentChange: false } as any,
  });

  const legend = screen.getByTestId('timeseries-custom-legend');
  expect(legend).toHaveStyle({
    maxHeight: '120px',
    overflowY: 'auto',
  });
  expect(legend.style.height).toBe('');
  expect(screen.getAllByRole('button')).toHaveLength(202);
  expect(screen.getByTestId('mock-echart')).toHaveAttribute(
    'data-height',
    '280',
  );
  expect(legend.closest('.with-legend')).toHaveStyle({
    height: '400px',
    width: '800px',
  });
});

test('lets a short custom Plain legend use its natural height', () => {
  renderTimeseries({
    ...({ customLegend: getCustomLegend(2) } as any),
    formData: { rebasePercentChange: false } as any,
  });

  const legend = screen.getByTestId('timeseries-custom-legend');
  expect(legend).toHaveStyle({ maxHeight: '120px' });
  expect(legend.style.height).toBe('');
  expect(screen.getAllByRole('button')).toHaveLength(4);
  expect(screen.getByTestId('mock-echart')).toHaveAttribute(
    'data-height',
    '360',
  );
});

test.each([
  [99, 99],
  [100, 100],
  [120, 120],
])(
  'does not allocate a custom legend when a %ipx zoomable chart has no usable grid space',
  (height, expectedChartHeight) => {
    renderTimeseries({
      ...({
        customLegend: getCustomLegend(200, {
          grid: { bottom: 80, top: 20 },
        }),
      } as any),
      formData: { rebasePercentChange: false, zoomable: true } as any,
      height,
    });

    expect(
      screen.queryByTestId('timeseries-custom-legend'),
    ).not.toBeInTheDocument();
    expect(screen.getByTestId('mock-echart')).toHaveAttribute(
      'data-height',
      String(expectedChartHeight),
    );
  },
);

test('accounts for axis-title grid reservations when bounding the custom legend', () => {
  renderTimeseries({
    ...({
      customLegend: getCustomLegend(200, {
        grid: { bottom: 80, top: 60 },
      }),
    } as any),
    formData: { rebasePercentChange: false } as any,
    height: 240,
  });

  expect(screen.getByTestId('timeseries-custom-legend')).toHaveStyle({
    maxHeight: '20px',
  });
  expect(screen.getByTestId('mock-echart')).toHaveAttribute(
    'data-height',
    '220',
  );
});

test.each([
  [LegendOrientation.Top, 'column'],
  [LegendOrientation.Bottom, 'column-reverse'],
  [LegendOrientation.Left, 'row'],
  [LegendOrientation.Right, 'row-reverse'],
])('places a custom Plain legend at %s', (orientation, flexDirection) => {
  renderTimeseries({
    ...({
      customLegend: getCustomLegend(2, { orientation }),
    } as any),
    formData: { rebasePercentChange: false } as any,
  });

  expect(
    screen.getByTestId('timeseries-custom-legend').closest('.with-legend'),
  ).toHaveStyle({ flexDirection });
});

test.each([LegendOrientation.Left, LegendOrientation.Right])(
  'fits both titles to the canvas beside a %s Plain legend and restores them on resize',
  orientation => {
    const xAxis = { name: 'Date of observation (September 2026)' };
    const yAxis = {
      name: 'Number of observations per group',
      nameLocation: 'end',
      nameTruncate: { maxWidth: 240 },
      tooltip: { show: true },
    };
    renderTimeseries({
      width: 280,
      customLegend: getCustomLegend(3, { orientation }),
      formData: DEFAULT_FORM_DATA,
      echartOptions: { xAxis, yAxis },
    });
    const redraw = (width: number) => {
      // A 41px left margin (including ticks) and 20px on the right.
      const grid = { getRect: () => ({ x: 41, width: width - 61 }) };
      mockChart.getWidth.mockReturnValue(width);
      mockChart.getModel.mockReturnValue({
        getComponent: () => ({ coordinateSystem: grid }),
      });
      act(() => getLatestEchartProps().eventHandlers?.rendered?.({}));
    };
    redraw(192);
    expect(getLatestEchartProps().echartOptions).toMatchObject({
      xAxis: {
        ...xAxis,
        nameTruncate: { maxWidth: 171 },
        tooltip: { show: true },
      },
      yAxis: { ...yAxis, nameTruncate: { maxWidth: 151 } },
    });
    expect(yAxis.nameTruncate.maxWidth).toBe(240);
    const renders = mockEchart.mock.calls.length;
    redraw(192);
    expect(mockEchart).toHaveBeenCalledTimes(renders);
    redraw(512);
    expect(getLatestEchartProps().echartOptions).toEqual({ xAxis, yAxis });
  },
);

test('settles title fitting on a zoomed chart beside a Plain legend', () => {
  const frames: FrameRequestCallback[] = [];
  jest.spyOn(window, 'requestAnimationFrame').mockImplementation(cb => {
    frames.push(cb);
    return frames.length;
  });
  const xAxis = { name: 'Date of observation (September 2026)' };
  renderTimeseries({
    width: 280,
    customLegend: getCustomLegend(3, { orientation: LegendOrientation.Right }),
    formData: { ...DEFAULT_FORM_DATA, zoomable: true },
    echartOptions: { xAxis },
  });
  mockChart.getWidth.mockReturnValue(192);
  // Wide ticks before the zoom is restored, narrow ones on the zoomed range.
  let gridX = 0;
  mockChart.getModel.mockReturnValue({
    getComponent: () => ({
      coordinateSystem: { getRect: () => ({ x: gridX, width: 172 - gridX }) },
    }),
  });
  const redraw = () =>
    act(() => {
      // Echart's setOption renders the full range, then dispatchAction
      // restores the zoom and ECharts renders again on its next frame.
      gridX = 120;
      getLatestEchartProps().eventHandlers?.rendered?.({});
      gridX = 20;
      getLatestEchartProps().eventHandlers?.rendered?.({});
      frames.splice(0).forEach(frame => frame(0));
    });
  redraw();
  expect(getLatestEchartProps().echartOptions).toMatchObject({
    xAxis: { nameTruncate: { maxWidth: 192 } },
  });
  const renders = mockEchart.mock.calls.length;
  redraw();
  redraw();
  expect(mockEchart).toHaveBeenCalledTimes(renders);
});

test('keeps an array of X axes intact when fitting a Plain legend title', () => {
  const xAxis = [{ name: 'Order date' }, { name: 'Ship date' }];
  renderTimeseries({
    customLegend: getCustomLegend(2, { orientation: LegendOrientation.Right }),
    echartOptions: {
      xAxis,
      yAxis: { name: 'Total sales', nameLocation: 'end' },
    },
  });
  mockChart.getWidth.mockReturnValue(100);
  mockChart.getModel.mockReturnValue({
    getComponent: () => ({
      coordinateSystem: { getRect: () => ({ x: 60, width: 40 }) },
    }),
  });
  act(() => getLatestEchartProps().eventHandlers?.rendered?.({}));
  const { echartOptions } = getLatestEchartProps();
  expect(echartOptions.xAxis).toBe(xAxis);
  expect(echartOptions.yAxis).toMatchObject({ nameTruncate: { maxWidth: 40 } });
});

test('dispatches the native ECharts toggle, All, and Inverse legend actions', () => {
  renderTimeseries({
    ...({ customLegend: getCustomLegend(2) } as any),
    formData: { rebasePercentChange: false } as any,
  });

  fireEvent.click(screen.getByRole('button', { name: 'Series 1' }));
  fireEvent.click(screen.getByRole('button', { name: 'All' }));
  fireEvent.click(screen.getByRole('button', { name: 'Inverse' }));

  expect(mockChart.dispatchAction.mock.calls).toEqual([
    [{ name: 'Series 1', type: 'legendToggleSelect' }],
    [{ type: 'legendAllSelect' }],
    [{ type: 'legendInverseSelect' }],
  ]);
});

test('does not dispatch legend actions for non-interactive color-by-primary-axis items', () => {
  renderTimeseries({
    ...({
      customLegend: getCustomLegend(2, {
        items: getCustomLegend(2).items.map(item => ({
          ...item,
          interactive: false,
        })),
        showSelectors: false,
      }),
    } as any),
    formData: { rebasePercentChange: false } as any,
  });

  const item = screen.getByRole('button', { name: 'Series 1' });
  expect(item).toBeDisabled();
  fireEvent.click(item);

  expect(screen.queryByRole('button', { name: 'All' })).not.toBeInTheDocument();
  expect(
    screen.queryByRole('button', { name: 'Inverse' }),
  ).not.toBeInTheDocument();
  expect(mockChart.dispatchAction).not.toHaveBeenCalled();
});

test('draws the baseline handle at the first x value on mount', () => {
  renderTimeseries();

  const graphic = getBaselineGraphic();
  expect(graphic).toMatchObject({
    id: 'percent-change-baseline',
    type: 'group',
    draggable: true,
  });
  // x=0 -> convertToPixel returns 0 -> handle left edge is centered on it.
  expect(graphic.x).toBe(0 - 4);
});

test('redraws the baseline handle after a Plain legend title-fit redraw', () => {
  renderTimeseries({
    width: 280,
    customLegend: getCustomLegend(3, { orientation: LegendOrientation.Right }),
    echartOptions: {
      series: [{ data: BASE_SERIES_DATA }],
      xAxis: { name: 'Date of observation (September 2026)' },
    },
  });
  const handle = getBaselineGraphic();
  expect(handle).toMatchObject({ id: 'percent-change-baseline' });
  handle.ondrag.call({ x: PX_PER_UNIT - 4, y: 0 });
  handle.ondragend();
  const optionsBeforeFit = getLatestEchartProps().echartOptions;
  mockChart.setOption.mockClear();

  jest.useFakeTimers();
  mockChart.getWidth.mockReturnValue(192);
  const getRect = jest.fn(() => ({ x: 41, width: 131 }));
  mockChart.getModel.mockReturnValue({
    getComponent: () => ({ coordinateSystem: { getRect } }),
  });
  const redraw = () => {
    const { rendered } = getLatestEchartProps().eventHandlers!;
    // A full setOption and the restored series both emit rendered.
    rendered({});
    rendered({});
    jest.advanceTimersByTime(16);
  };
  act(redraw);
  expect(getLatestEchartProps().echartOptions).not.toBe(optionsBeforeFit);
  expect(getBaselineGraphic()).toMatchObject({
    id: 'percent-change-baseline',
    x: PX_PER_UNIT - 4,
  });
  const rebase = mockChart.setOption.mock.calls.find(
    ([option]) => option.series,
  );
  expect(rebase?.[0].series[0].data[1]).toEqual([1, 0]);

  // The same final grid should require only one measurement and no more writes.
  mockChart.setOption.mockClear();
  getRect.mockClear();
  act(redraw);
  expect(getRect).toHaveBeenCalledTimes(1);
  expect(mockChart.setOption).not.toHaveBeenCalled();
});

test('skips title fitting for a Plain side legend without axis titles', () => {
  renderTimeseries({
    customLegend: getCustomLegend(3, { orientation: LegendOrientation.Right }),
  });
  mockChart.getModel.mockClear();
  getLatestEchartProps().eventHandlers?.rendered?.({});
  expect(mockChart.getModel).not.toHaveBeenCalled();
});

test('cancels pending title fitting when switching legends and restores the handle', () => {
  jest.useFakeTimers();
  const customLegend = getCustomLegend(3, {
    orientation: LegendOrientation.Right,
  });
  const { rerenderTimeseries } = renderTimeseries({
    customLegend,
    echartOptions: {
      xAxis: { name: 'Date' },
      series: [{ data: BASE_SERIES_DATA }],
    },
  });
  getLatestEchartProps().eventHandlers?.rendered?.({});
  mockChart.setOption.mockClear();
  rerenderTimeseries({ customLegend: undefined });
  expect(getBaselineGraphic()).toMatchObject({ id: 'percent-change-baseline' });
  mockChart.getModel.mockClear();
  act(() => jest.advanceTimersByTime(16));
  expect(mockChart.getModel).not.toHaveBeenCalled();
  mockChart.setOption.mockClear();
  rerenderTimeseries({ customLegend });
  expect(getBaselineGraphic()).toMatchObject({ id: 'percent-change-baseline' });
});

test('does not draw a baseline when the rebase flag is off', () => {
  renderTimeseries({ formData: { rebasePercentChange: false } as any });

  expect(getBaselineGraphic()).toBeUndefined();
});

test('dragging the handle rebases every series against the snapped x value', () => {
  renderTimeseries();
  const graphic = getBaselineGraphic();
  mockChart.setOption.mockClear();
  // Drag to a pixel position corresponding to x=1 (the middle point): with
  // PX_PER_UNIT=100 and the +4 offset the drag handler subtracts back out,
  // this.x + 4 must convertFromPixel to 1.
  const dragThis = { x: 1 * PX_PER_UNIT - 4, y: 0 };
  graphic.ondrag.call(dragThis);

  const rebaseCall = mockChart.setOption.mock.calls.find(([option]) =>
    Array.isArray(option?.series),
  );
  expect(rebaseCall).toBeDefined();
  const [{ series }] = rebaseCall!;
  // Rebased against x=1 (value 20): (1+v)/(1+20)-1 for each point.
  expect(series[0].data).toEqual([
    [0, (1 + 10) / (1 + 20) - 1],
    [1, 0],
    [2, (1 + 30) / (1 + 20) - 1],
  ]);
});

test('rebases wrapped clamped points like plain tuples', () => {
  renderTimeseries({
    echartOptions: {
      series: [
        {
          data: [[0, 10], { value: [2, 30], originalValue: 33.2 }],
        },
      ],
    } as any,
  });
  const graphic = getBaselineGraphic();
  mockChart.setOption.mockClear();
  // The clamped point's x=2 remains part of the baseline grid even though
  // its data is wrapped to preserve the source value.
  graphic.ondrag.call({ x: 2 * PX_PER_UNIT - 4, y: 0 });

  const rebaseCall = mockChart.setOption.mock.calls.find(([option]) =>
    Array.isArray(option?.series),
  );
  expect(rebaseCall).toBeDefined();
  const [{ series }] = rebaseCall!;
  expect(series[0].data).toEqual([
    [0, (1 + 10) / (1 + 30) - 1],
    [2, 0],
  ]);
});

test('dragging snaps to the nearest known x value rather than an arbitrary pixel', () => {
  renderTimeseries();
  const graphic = getBaselineGraphic();
  mockChart.setOption.mockClear();
  // A pixel position just past x=1 (at 1.4) must snap to 1, not float.
  const dragThis = { x: 1.4 * PX_PER_UNIT - 4, y: 0 };
  graphic.ondrag.call(dragThis);

  const rebaseCall = mockChart.setOption.mock.calls.find(([option]) =>
    Array.isArray(option?.series),
  );
  const [{ series }] = rebaseCall!;
  expect(series[0].data[1]).toEqual([1, 0]);
});

test('dragging to the already-active baseline does not re-issue a redundant rebase', () => {
  renderTimeseries();
  const graphic = getBaselineGraphic();
  mockChart.setOption.mockClear();
  // The baseline starts at x=0; dragging to the same snapped value should
  // not trigger a second series update.
  graphic.ondrag.call({ x: 0 * PX_PER_UNIT - 4, y: 0 });

  const rebaseCall = mockChart.setOption.mock.calls.find(([option]) =>
    Array.isArray(option?.series),
  );
  expect(rebaseCall).toBeUndefined();
});

test('does not draw a baseline when the series has no plottable points', () => {
  renderTimeseries({
    echartOptions: { series: [{ data: [] }] } as any,
  });

  expect(getBaselineGraphic()).toBeUndefined();
});

test('ondragend redraws the handle at its current position', () => {
  renderTimeseries();
  const graphic = getBaselineGraphic();
  mockChart.setOption.mockClear();
  graphic.ondragend();

  expect(
    mockChart.setOption.mock.calls.some(([option]) =>
      Array.isArray(option?.graphic),
    ),
  ).toBe(true);
});

test('preserves the dragged baseline when Highlight is toggled and disabled', async () => {
  const formData = {
    rebasePercentChange: true,
    legendType: LegendType.Scroll,
    showHighlightLegend: true,
    showLegend: true,
    showSelectorLegend: true,
    vizType: VizType.Line,
  };
  const echartOptions = {
    legend: { data: ['Series 1'] },
    series: [{ data: BASE_SERIES_DATA, name: 'Series 1' }],
  };
  const { rerenderTimeseries } = renderTimeseries({
    formData: formData as any,
    echartOptions: echartOptions as any,
  });
  const graphic = getBaselineGraphic();
  graphic.ondrag.call({ x: PX_PER_UNIT - 4, y: 0 });
  graphic.ondragend();

  mockChart.setOption.mockClear();
  fireEvent.click(screen.getByRole('button', { name: 'Highlight' }));

  await waitFor(() => {
    const rebasedCall = mockChart.setOption.mock.calls.find(([option]) =>
      Array.isArray(option?.series),
    );
    expect(rebasedCall?.[0].series[0].data).toEqual([
      [0, (1 + 10) / (1 + 20) - 1],
      [1, 0],
      [2, (1 + 30) / (1 + 20) - 1],
    ]);
    expect(getBaselineGraphic()).toMatchObject({
      id: 'percent-change-baseline',
      x: PX_PER_UNIT - 4,
    });
  });

  mockChart.setOption.mockClear();
  rerenderTimeseries({
    formData: { ...formData, rebasePercentChange: false } as any,
    echartOptions: echartOptions as any,
  });

  expect(mockChart.setOption).not.toHaveBeenCalledWith({
    graphic: [{ id: 'percent-change-baseline', $action: 'remove' }],
  });
});

test('does not mutate chart graphics on unmount', () => {
  const { unmount } = renderTimeseries();
  mockChart.setOption.mockClear();

  unmount();

  expect(mockChart.setOption).not.toHaveBeenCalled();
});

test('does not touch the chart instance when rebase is disabled', () => {
  renderTimeseries({ formData: { rebasePercentChange: false } as any });

  expect(mockChart.setOption).not.toHaveBeenCalled();
});

test('emits TEMPORAL_RANGE cross-filter from time axis label click on day bucket', () => {
  const setDataMask = jest.fn();

  renderTimeseries({
    emitCrossFilters: true,
    setDataMask,
    groupby: [],
    resolvedTimeGrain: TimeGranularity.DAY,
    formData: {
      granularitySqla: 'ds',
      timeGrainSqla: TimeGranularity.DAY,
      vizType: 'echarts_timeseries_line',
    } as any,
    xAxis: {
      label: DTTM_ALIAS,
      type: AxisType.Time,
    },
  });

  const labelClickHandler = getLatestEchartProps().queryEventHandlers?.find(
    ({ query }) => query === 'xAxis',
  )?.handler;
  expect(labelClickHandler).toBeDefined();
  labelClickHandler?.({
    targetType: 'axisLabel',
    value: '2021-01-01',
  } as unknown as ECElementEvent);

  expect(setDataMask.mock.calls[0][0]).toEqual({
    extraFormData: {
      filters: [
        {
          col: 'ds',
          op: 'TEMPORAL_RANGE',
          val: '2021-01-01T00:00:00 : 2021-01-02T00:00:00',
        },
      ],
      time_range: '2021-01-01T00:00:00 : 2021-01-02T00:00:00',
    },
    filterState: {
      label: ['2021-01-01T00:00:00 : 2021-01-02T00:00:00'],
      value: ['2021-01-01T00:00:00 : 2021-01-02T00:00:00'],
      selectedValues: ['2021-01-01T00:00:00 : 2021-01-02T00:00:00'],
      crossFilterSource: 'xAxis',
    },
  });
});

test('emits upper-exclusive TEMPORAL_RANGE from time point click on month bucket', () => {
  jest.useFakeTimers();
  const setDataMask = jest.fn();

  renderTimeseries({
    emitCrossFilters: true,
    setDataMask,
    groupby: [],
    resolvedTimeGrain: TimeGranularity.MONTH,
    formData: {
      granularitySqla: 'ds',
      timeGrainSqla: TimeGranularity.MONTH,
      vizType: 'echarts_timeseries_line',
    } as any,
    xAxis: {
      label: DTTM_ALIAS,
      type: AxisType.Time,
    },
  });

  getLatestEchartProps().eventHandlers?.click?.({
    componentType: 'series',
    seriesName: 'Sales',
    data: [Date.UTC(2021, 0, 1), 100],
    name: '2021-01-01',
    dataIndex: 0,
  });
  advanceClickTimer();

  expect(setDataMask.mock.calls[0][0].extraFormData.filters).toEqual([
    {
      col: 'ds',
      op: 'TEMPORAL_RANGE',
      val: '2021-01-01T00:00:00 : 2021-02-01T00:00:00',
    },
  ]);
  // Target charts' own TEMPORAL_RANGE filters are rewritten from time_range on
  // the backend, so the clicked bucket must be sent as time_range as well.
  expect(setDataMask.mock.calls[0][0].extraFormData.time_range).toBe(
    '2021-01-01T00:00:00 : 2021-02-01T00:00:00',
  );
});

test('uses resolved time grain for temporal point-click cross-filter', () => {
  jest.useFakeTimers();
  const setDataMask = jest.fn();

  renderTimeseries({
    emitCrossFilters: true,
    setDataMask,
    groupby: [],
    resolvedTimeGrain: TimeGranularity.MONTH,
    formData: {
      granularitySqla: 'ds',
      timeGrainSqla: TimeGranularity.DAY,
      extraFormData: {
        time_grain_sqla: TimeGranularity.MONTH,
      },
      vizType: 'echarts_timeseries_line',
    } as any,
    xAxis: {
      label: DTTM_ALIAS,
      type: AxisType.Time,
    },
  });

  getLatestEchartProps().eventHandlers?.click?.({
    componentType: 'series',
    seriesName: 'Sales',
    data: [Date.UTC(2021, 0, 1), 100],
    name: '2021-01-01',
    dataIndex: 0,
  });
  advanceClickTimer();

  expect(setDataMask.mock.calls[0][0].extraFormData.filters).toEqual([
    {
      col: 'ds',
      op: 'TEMPORAL_RANGE',
      val: '2021-01-01T00:00:00 : 2021-02-01T00:00:00',
    },
  ]);
});

test('emits TEMPORAL_RANGE from string-typed time point click value', () => {
  jest.useFakeTimers();
  const setDataMask = jest.fn();

  renderTimeseries({
    emitCrossFilters: true,
    setDataMask,
    groupby: [],
    resolvedTimeGrain: TimeGranularity.MONTH,
    formData: {
      granularitySqla: 'ds',
      timeGrainSqla: TimeGranularity.MONTH,
      vizType: 'echarts_timeseries_line',
    } as any,
    xAxis: {
      label: DTTM_ALIAS,
      type: AxisType.Time,
    },
  });

  getLatestEchartProps().eventHandlers?.click?.({
    componentType: 'series',
    seriesName: 'Sales',
    data: ['2021-01-01T00:00:00Z', 100],
    name: '2021-01-01',
    dataIndex: 0,
  });
  advanceClickTimer();

  expect(setDataMask.mock.calls[0][0].extraFormData.filters).toEqual([
    {
      col: 'ds',
      op: 'TEMPORAL_RANGE',
      val: '2021-01-01T00:00:00 : 2021-02-01T00:00:00',
    },
  ]);
});

test('emits TEMPORAL_RANGE from horizontal time point click using timestamp, not metric', () => {
  jest.useFakeTimers();
  const setDataMask = jest.fn();

  renderTimeseries({
    emitCrossFilters: true,
    setDataMask,
    groupby: [],
    resolvedTimeGrain: TimeGranularity.MONTH,
    formData: {
      orientation: OrientationType.Horizontal,
      granularitySqla: 'ds',
      timeGrainSqla: TimeGranularity.MONTH,
      vizType: 'echarts_timeseries_line',
    } as any,
    xAxis: {
      label: DTTM_ALIAS,
      type: AxisType.Time,
    },
  });

  getLatestEchartProps().eventHandlers?.click?.({
    componentType: 'series',
    seriesName: 'Sales',
    data: [129, Date.UTC(2021, 0, 1)],
    name: '2021-01-01',
    dataIndex: 0,
  });
  advanceClickTimer();

  expect(setDataMask.mock.calls[0][0].extraFormData.filters).toEqual([
    {
      col: 'ds',
      op: 'TEMPORAL_RANGE',
      val: '2021-01-01T00:00:00 : 2021-02-01T00:00:00',
    },
  ]);
});

test('clears temporal X-axis cross-filter when clicking selected bucket again', () => {
  jest.useFakeTimers();
  const setDataMask = jest.fn();
  const selectedRange = '2021-01-01T00:00:00 : 2021-02-01T00:00:00';

  renderTimeseries({
    emitCrossFilters: true,
    setDataMask,
    groupby: [],
    selectedValues: { 0: selectedRange },
    resolvedTimeGrain: TimeGranularity.MONTH,
    formData: {
      granularitySqla: 'ds',
      timeGrainSqla: TimeGranularity.MONTH,
      vizType: 'echarts_timeseries_line',
    } as any,
    xAxis: {
      label: DTTM_ALIAS,
      type: AxisType.Time,
    },
  });

  getLatestEchartProps().eventHandlers?.click?.({
    componentType: 'series',
    seriesName: 'Sales',
    data: [Date.UTC(2021, 0, 1), 100],
    name: '2021-01-01',
    dataIndex: 0,
  });
  advanceClickTimer();

  expect(setDataMask.mock.calls[0][0]).toEqual({
    extraFormData: {
      filters: [],
    },
    filterState: {
      label: undefined,
      value: null,
      selectedValues: null,
    },
  });
});

test('emits empty temporal X-axis data mask when filter grain is missing', () => {
  jest.useFakeTimers();
  const setDataMask = jest.fn();

  renderTimeseries({
    emitCrossFilters: true,
    setDataMask,
    groupby: [],
    formData: {
      granularitySqla: 'ds',
      timeGrainSqla: undefined,
      vizType: 'echarts_timeseries_line',
    } as any,
    xAxis: {
      label: DTTM_ALIAS,
      type: AxisType.Time,
    },
  });

  getLatestEchartProps().eventHandlers?.click?.({
    componentType: 'series',
    seriesName: 'Sales',
    data: [Date.UTC(2021, 0, 1), 100],
    name: '2021-01-01',
    dataIndex: 0,
  });
  advanceClickTimer();

  expect(setDataMask.mock.calls[0][0]).toEqual({
    extraFormData: {
      filters: [],
    },
    filterState: {
      label: undefined,
      value: null,
      selectedValues: null,
    },
  });
});

test('warns and skips temporal cross-filter when string value cannot be parsed', () => {
  jest.useFakeTimers();
  const setDataMask = jest.fn();
  const warn = jest.spyOn(logging, 'warn').mockImplementation();

  renderTimeseries({
    emitCrossFilters: true,
    setDataMask,
    groupby: [],
    resolvedTimeGrain: TimeGranularity.MONTH,
    formData: {
      granularitySqla: 'ds',
      timeGrainSqla: TimeGranularity.MONTH,
      vizType: 'echarts_timeseries_line',
    } as any,
    xAxis: {
      label: DTTM_ALIAS,
      type: AxisType.Time,
    },
  });

  getLatestEchartProps().eventHandlers?.click?.({
    componentType: 'series',
    seriesName: 'Sales',
    data: ['not-a-date', 100],
    name: 'not-a-date',
    dataIndex: 0,
  });
  advanceClickTimer();

  expect(setDataMask).not.toHaveBeenCalled();
  expect(warn).toHaveBeenCalledWith(
    'Unable to parse time axis value for cross-filtering',
    'not-a-date',
  );
});

test('emits temporal X-axis label cross-filter when dimensions are set', () => {
  const setDataMask = jest.fn();

  renderTimeseries({
    emitCrossFilters: true,
    setDataMask,
    groupby: ['country'],
    resolvedTimeGrain: TimeGranularity.MONTH,
    formData: {
      groupby: ['country'],
      granularitySqla: 'ds',
      timeGrainSqla: TimeGranularity.MONTH,
      vizType: 'echarts_timeseries_line',
    } as any,
    xAxis: {
      label: DTTM_ALIAS,
      type: AxisType.Time,
    },
  });

  const labelClickHandler = getLatestEchartProps().queryEventHandlers?.find(
    ({ query }) => query === 'xAxis',
  )?.handler;
  expect(labelClickHandler).toBeDefined();
  labelClickHandler?.({
    targetType: 'axisLabel',
    value: '2021-01-01',
  } as unknown as ECElementEvent);

  expect(setDataMask).toHaveBeenCalledTimes(1);
  expect(setDataMask.mock.calls[0][0].extraFormData.filters).toEqual([
    {
      col: 'ds',
      op: 'TEMPORAL_RANGE',
      val: '2021-01-01T00:00:00 : 2021-02-01T00:00:00',
    },
  ]);
});

test('context menu cross-filter is available for a temporal bar point', async () => {
  const onContextMenu = jest.fn();

  renderTimeseries({
    emitCrossFilters: true,
    onContextMenu,
    groupby: [],
    resolvedTimeGrain: TimeGranularity.MONTH,
    formData: {
      granularitySqla: 'ds',
      timeGrainSqla: TimeGranularity.DAY,
      extraFormData: {
        time_grain_sqla: TimeGranularity.MONTH,
      },
      vizType: 'echarts_timeseries_line',
    } as any,
    xAxis: {
      label: DTTM_ALIAS,
      type: AxisType.Time,
    },
  });

  await getLatestEchartProps().eventHandlers?.contextmenu?.({
    componentType: 'series',
    seriesName: 'Sales',
    data: [Date.UTC(2021, 0, 1), 100],
    name: '2021-01-01',
    event: { stop: jest.fn(), event: { clientX: 10, clientY: 20 } },
  });

  await waitFor(() => {
    expect(onContextMenu).toHaveBeenCalled();
  });

  const [[, , { crossFilter }]] = onContextMenu.mock.calls;
  expect(crossFilter.dataMask.extraFormData.filters).toEqual([
    {
      col: 'ds',
      op: 'TEMPORAL_RANGE',
      val: '2021-01-01T00:00:00 : 2021-02-01T00:00:00',
    },
  ]);
});

test('cross-filters a clamped time point that carries originalValue', () => {
  jest.useFakeTimers();
  const setDataMask = jest.fn();

  renderTimeseries({
    emitCrossFilters: true,
    setDataMask,
    groupby: [],
    resolvedTimeGrain: TimeGranularity.DAY,
    formData: {
      granularitySqla: 'ds',
      timeGrainSqla: TimeGranularity.DAY,
      vizType: 'echarts_timeseries_line',
    } as any,
    xAxis: { label: DTTM_ALIAS, type: AxisType.Time },
  });

  // ECharts passes an empty axis label for time points; the x value has to
  // come from the wrapped tuple rather than from `name`.
  getLatestEchartProps().eventHandlers?.click?.({
    componentType: 'series',
    seriesName: 'Sales',
    data: { value: [Date.UTC(2021, 0, 1), 30], originalValue: 33.2 },
    name: '',
    dataIndex: 0,
  });
  advanceClickTimer();

  expect(setDataMask.mock.calls[0][0].extraFormData.filters).toEqual([
    {
      col: 'ds',
      op: 'TEMPORAL_RANGE',
      val: '2021-01-01T00:00:00 : 2021-01-02T00:00:00',
    },
  ]);
});

test('context menu drills into the time value of a clamped point', async () => {
  const onContextMenu = jest.fn();
  const raw = Date.UTC(2021, 0, 1);

  renderTimeseries({
    onContextMenu,
    groupby: [],
    formData: {
      ...DEFAULT_FORM_DATA,
      datasource: '1__table',
      viz_type: 'echarts_timeseries_line',
      metric: 'count',
      groupby: [],
      granularitySqla: 'ds',
      timeGrainSqla: undefined,
    },
    xAxis: { label: DTTM_ALIAS, type: AxisType.Time },
  });

  await getLatestEchartProps().eventHandlers?.contextmenu?.({
    componentType: 'series',
    seriesName: 'Sales',
    data: { value: [raw, 30], originalValue: 33.2 },
    name: '',
    event: { stop: jest.fn(), event: { clientX: 10, clientY: 20 } },
  });

  const [, , { drillToDetail, drillBy }] = onContextMenu.mock.lastCall;
  expect(drillToDetail).toEqual([
    expect.objectContaining({ col: 'ds', op: '==', val: raw }),
  ]);
  expect(drillBy.xAxisFilters).toEqual([
    {
      col: 'ds',
      op: '==',
      val: '2021-01-01T00:00:00',
      formattedVal: String(raw),
    },
  ]);
});

test.each([undefined, 'PT6H' as TimeGranularity])(
  'temporal drill by compares a naive ISO datetime for grain %s',
  async grain => {
    const onContextMenu = jest.fn();
    renderTimeseries({
      onContextMenu,
      groupby: [],
      formData: {
        ...DEFAULT_FORM_DATA,
        datasource: '1__table',
        viz_type: 'echarts_timeseries_line',
        metric: 'count',
        groupby: [],
        granularitySqla: 'ds',
        timeGrainSqla: grain,
      },
      xAxis: { label: DTTM_ALIAS, type: AxisType.Time },
    });
    const raw = Date.UTC(2024, 9, 7, 6);
    await getLatestEchartProps().eventHandlers?.contextmenu?.({
      componentType: 'series',
      seriesName: 'Sales',
      data: [raw, 100],
      name: '2024-10-07',
      event: { stop: jest.fn(), event: { clientX: 10, clientY: 20 } },
    });
    // Drill by writes adhoc x-axis comparators straight into SQL, where an
    // epoch integer would not compare with a timestamp.
    expect(onContextMenu.mock.lastCall[2].drillBy.xAxisFilters).toEqual([
      {
        col: 'ds',
        op: '==',
        val: '2024-10-07T06:00:00',
        formattedVal: expect.any(String),
      },
    ]);
  },
);

test.each(['line', 'area', 'categorical line'])(
  'Drill by snaps a markerless %s to the clicked temporal bucket',
  async seriesType => {
    const onContextMenu = jest.fn();
    const timestamp = Date.UTC(2003, 9, 1);
    renderTimeseries({
      onContextMenu,
      groupby: [],
      resolvedTimeGrain: TimeGranularity.MONTH,
      formData: { ...DEFAULT_FORM_DATA, granularitySqla: 'order_date' },
      xAxis: {
        label: 'order_date',
        type:
          seriesType === 'categorical line' ? AxisType.Category : AxisType.Time,
      },
      coltypeMapping: { order_date: GenericDataType.Temporal },
      echartOptions: {
        series: [
          {
            type: 'line',
            showSymbol: false,
            ...(seriesType === 'area' ? { areaStyle: {} } : {}),
            data: [
              [Date.UTC(2003, 8, 1), 100],
              [timestamp, 158],
              [Date.UTC(2003, 10, 1), 120],
            ],
          },
        ],
      },
    });
    mockChart.getModel.mockReturnValue({
      getComponent: jest.fn().mockReturnValue({
        getCategories: () => [
          Date.UTC(2003, 8, 1),
          timestamp,
          Date.UTC(2003, 10, 1),
        ],
      }),
    });
    mockChart.convertFromPixel.mockReturnValue([
      seriesType === 'categorical line' ? 1 : timestamp + 86400000,
      158,
    ]);
    await getLatestEchartProps().eventHandlers?.contextmenu?.({
      componentType: 'series',
      seriesIndex: 0,
      seriesName: 'Sales',
      name: '',
      event: {
        stop: jest.fn(),
        offsetX: 100,
        offsetY: 50,
        event: { clientX: 10, clientY: 20 },
      },
    });
    expect(onContextMenu.mock.lastCall[2].drillBy.xAxisFilters).toEqual([
      expect.objectContaining({
        col: 'order_date',
        op: '==',
        val: timestamp,
        grain: TimeGranularity.MONTH,
      }),
    ]);
  },
);

test.each(['order_date', 'Order date'])(
  'forced categorical temporal Drill by formats the bucket with axis label %s',
  async label => {
    const onContextMenu = jest.fn();
    const timestamp = Date.UTC(2003, 9, 1);
    const xAxis = {
      label,
      column: 'order_date',
      type: AxisType.Category,
    };
    renderTimeseries({
      onContextMenu,
      groupby: [],
      resolvedTimeGrain: TimeGranularity.MONTH,
      formData: { ...DEFAULT_FORM_DATA, xAxisForceCategorical: true },
      xAxis,
      coltypeMapping: { order_date: GenericDataType.Temporal },
    });
    await getLatestEchartProps().eventHandlers?.contextmenu?.({
      componentType: 'series',
      seriesIndex: 0,
      seriesName: 'Sales',
      data: [timestamp, 158],
      name: String(timestamp),
      event: { stop: jest.fn(), event: { clientX: 10, clientY: 20 } },
    });
    expect(onContextMenu.mock.lastCall[2].drillBy.xAxisFilters[0]).toEqual({
      col: 'order_date',
      op: '==',
      val: timestamp,
      grain: TimeGranularity.MONTH,
      formattedVal: 'Oct 2003',
    });
  },
);

test('ungrained markerless Timeseries Drill by keeps its series-only scope', async () => {
  const onContextMenu = jest.fn();
  renderTimeseries({
    onContextMenu,
    groupby: [],
    formData: {
      ...DEFAULT_FORM_DATA,
      granularitySqla: 'order_date',
      timeGrainSqla: undefined,
    },
    xAxis: { label: 'order_date', type: AxisType.Time },
    echartOptions: {
      series: [
        {
          type: 'line',
          showSymbol: false,
          data: [[Date.UTC(2003, 9, 1), 158]],
        },
      ],
    },
  });
  mockChart.convertFromPixel.mockReturnValue([Date.UTC(2003, 9, 1), 158]);
  await getLatestEchartProps().eventHandlers?.contextmenu?.({
    componentType: 'series',
    seriesIndex: 0,
    seriesName: 'Sales',
    event: {
      stop: jest.fn(),
      offsetX: 100,
      offsetY: 50,
      event: { clientX: 10, clientY: 20 },
    },
  });
  expect(onContextMenu.mock.lastCall[2].drillBy.xAxisFilters).toBeUndefined();
});

test('ungrained forced-categorical temporal Drill by formats the timestamp label', async () => {
  const onContextMenu = jest.fn();
  const timestamp = Date.UTC(2003, 9, 1);
  renderTimeseries({
    onContextMenu,
    groupby: [],
    resolvedTimeGrain: undefined,
    formData: {
      ...DEFAULT_FORM_DATA,
      timeGrainSqla: undefined,
      xAxisForceCategorical: true,
    },
    xAxis: { label: 'order_date', type: AxisType.Category },
    coltypeMapping: { order_date: GenericDataType.Temporal },
  });
  await getLatestEchartProps().eventHandlers?.contextmenu?.({
    componentType: 'series',
    seriesIndex: 0,
    seriesName: 'Sales',
    data: [timestamp, 158],
    name: String(timestamp),
    event: { stop: jest.fn(), event: { clientX: 10, clientY: 20 } },
  });
  expect(onContextMenu.mock.lastCall[2].drillBy.xAxisFilters).toEqual([
    {
      col: 'order_date',
      op: '==',
      val: '2003-10-01T00:00:00',
      formattedVal: '2003-10-01 00:00:00',
    },
  ]);
});

test('drill to detail skips a metric-prefixed series tuple part when building dimension filters', async () => {
  const onContextMenu = jest.fn();
  renderTimeseries({
    onContextMenu,
    groupby: ['platform'],
    labelMap: {
      'count, 1 year ago, PS4': ['count, 1 year ago', 'PS4'],
    },
    formData: {
      ...DEFAULT_FORM_DATA,
      datasource: '1__table',
      viz_type: 'echarts_timeseries_bar',
      metric: 'count',
      groupby: ['platform'],
    },
    xAxis: { label: 'genre', type: AxisType.Category },
  });

  await getLatestEchartProps().eventHandlers?.contextmenu?.({
    componentType: 'series',
    seriesName: 'count, 1 year ago, PS4',
    data: ['Action', 100],
    name: 'Action',
    event: { stop: jest.fn(), event: { clientX: 10, clientY: 20 } },
  });

  await waitFor(() => {
    expect(onContextMenu).toHaveBeenCalled();
  });
  expect(onContextMenu.mock.lastCall[2].drillToDetail).toEqual([
    { col: 'genre', op: '==', val: 'Action', formattedVal: 'Action' },
    { col: 'platform', op: '==', val: 'PS4', formattedVal: 'PS4' },
  ]);
});

function transformVerboseNameChart() {
  // `sum__sales` gets a verbose name; `count` is given the raw label of
  // `sum__sales`, so its rename would collide and it keeps its raw name
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsTimeseriesFormData,
    EchartsTimeseriesChartProps
  >({
    defaultFormData: DEFAULT_FORM_DATA,
    defaultVizType: 'echarts_timeseries_line',
    formData: {
      metrics: ['sum__sales', 'count'],
      groupby: ['platform'],
      xAxis: 'order_date',
    },
    queriesData: [
      {
        data: [
          {
            order_date: 1,
            'sum__sales, PS4': 50,
            'sum__sales, Xbox': 40,
            'count, PS4': 6,
            'count, Xbox': 4,
          },
        ],
        colnames: [
          'order_date',
          'sum__sales, PS4',
          'sum__sales, Xbox',
          'count, PS4',
          'count, Xbox',
        ],
        coltypes: [
          GenericDataType.Temporal,
          GenericDataType.Numeric,
          GenericDataType.Numeric,
          GenericDataType.Numeric,
          GenericDataType.Numeric,
        ],
        label_map: {
          'sum__sales, PS4': ['sum__sales', 'PS4'],
          'sum__sales, Xbox': ['sum__sales', 'Xbox'],
          'count, PS4': ['count', 'PS4'],
          'count, Xbox': ['count', 'Xbox'],
        },
      } as unknown as EchartsTimeseriesChartProps['queriesData'][number],
    ],
    datasource: {
      verboseMap: { sum__sales: 'NA Sales', count: 'sum__sales' },
    },
  });
  return transformProps(chartProps);
}

test.each([
  ['NA Sales, Xbox', 'Xbox'],
  ['count, PS4', 'PS4'],
])(
  'cross-filters a series renamed by a metric verbose name through its rendered name (%s)',
  (seriesName, platform) => {
    jest.useFakeTimers();
    const setDataMask = jest.fn();
    const transformed = transformVerboseNameChart();
    expect(transformed.legendData).toContain(seriesName);
    renderTimeseries({
      ...transformed,
      emitCrossFilters: true,
      setDataMask,
    });

    getLatestEchartProps().eventHandlers?.click?.({
      componentType: 'series',
      seriesName,
    });
    advanceClickTimer();

    expect(setDataMask).toHaveBeenCalledTimes(1);
    expect(setDataMask.mock.calls[0][0].extraFormData.filters).toEqual([
      { col: 'platform', op: 'IN', val: [platform] },
    ]);
  },
);

test.each([
  ['NA Sales, Xbox', 'Xbox'],
  ['count, PS4', 'PS4'],
])(
  'drills by a series renamed by a metric verbose name through its rendered name (%s)',
  async (seriesName, platform) => {
    const onContextMenu = jest.fn();
    renderTimeseries({
      ...transformVerboseNameChart(),
      onContextMenu,
    });

    await getLatestEchartProps().eventHandlers?.contextmenu?.({
      componentType: 'series',
      seriesName,
      data: [1, 10],
      event: { stop: jest.fn(), event: { clientX: 10, clientY: 20 } },
    });

    await waitFor(() => {
      expect(onContextMenu).toHaveBeenCalled();
    });
    expect(onContextMenu.mock.lastCall[2].drillBy.filters).toEqual([
      { col: 'platform', op: '==', val: platform, formattedVal: platform },
    ]);
  },
);

test('applies shared annotation label collision avoidance on options applied and resize', () => {
  setupChartMock();
  const baseChartProps = createEchartsTimeseriesTestChartProps<
    EchartsTimeseriesFormData,
    EchartsTimeseriesChartProps
  >({
    defaultFormData: DEFAULT_FORM_DATA,
    defaultVizType: VizType.EchartsTimeseriesLine,
    formData: {
      viz_type: VizType.EchartsTimeseriesLine,
      x_axis: 'order_date',
      metrics: ['sum__sales'],
    },
    queriesData: [
      {
        data: [
          { order_date: 10, sum__sales: 10 },
          { order_date: 20, sum__sales: 20 },
        ],
        colnames: ['order_date', 'sum__sales'],
        coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
      } as unknown as EchartsTimeseriesChartProps['queriesData'][number],
    ],
  });
  const transformed = transformProps(baseChartProps);
  const annotationOptions = {
    ...transformed.echartOptions,
    series: [
      {
        id: 'Interval - Window',
        type: 'line' as const,
        markArea: {
          label: { show: true, fontSize: 12, padding: [3, 6] },
          data: [[{ name: 'Release Window', xAxis: 10 }, { xAxis: 20 }]],
        },
      },
      {
        id: 'Event - Deploy',
        type: 'line' as const,
        markLine: {
          label: { show: true, fontSize: 12, padding: [3, 6] },
          data: [{ name: 'Deploy Prod', xAxis: 15 }],
        },
      },
    ],
  };

  mockChart.convertToPixel.mockImplementation(
    (_finder: Record<string, number>, val: number) =>
      val === 10 ? 100 : val === 20 ? 300 : 210,
  );
  mockChart.getModel.mockReturnValue({
    getComponent: () => ({
      coordinateSystem: { getRect: () => ({ x: 0, y: 0, width: 600, height: 300 }) },
    }),
  });

  const { rerender } = render(
    <ThemeProvider theme={supersetTheme}>
      <EchartsTimeseries
        {...transformed}
        width={600}
        height={300}
        echartOptions={annotationOptions}
      />
    </ThemeProvider>,
  );

  expect(mockChart.setOption).toHaveBeenCalledTimes(1);
  const initialPatch = mockChart.setOption.mock.calls[0][0] as {
    series: {
      id: string;
      markArea?: { data: [{ label?: { distance?: number } }, unknown][] };
      markLine?: { data: { label?: { distance?: number[] } }[] };
    }[];
  };
  expect(initialPatch.series[0].markArea?.data[0][0].label?.distance).toBe(5);
  expect(
    initialPatch.series[1].markLine?.data[0].label?.distance?.[1],
  ).toBeGreaterThan(5);

  // Widening the chart so event and interval no longer overlap moves both to lane 0.
  mockChart.convertToPixel.mockImplementation(
    (_finder: Record<string, number>, val: number) =>
      val === 10 ? 500 : val === 20 ? 700 : 120,
  );
  rerender(
    <ThemeProvider theme={supersetTheme}>
      <EchartsTimeseries
        {...transformed}
        width={800}
        height={300}
        echartOptions={annotationOptions}
      />
    </ThemeProvider>,
  );

  expect(mockChart.setOption).toHaveBeenCalledTimes(2);
  const resizedPatch = mockChart.setOption.mock.calls[1][0] as {
    series: {
      id: string;
      markLine?: { data: { label?: { distance?: number[] } }[] };
    }[];
  };
  expect(resizedPatch.series[1].markLine?.data[0].label?.distance).toEqual([
    5, 5,
  ]);
});
