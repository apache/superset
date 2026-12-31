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
  useRef,
  useEffect,
  useMemo,
  forwardRef,
  useImperativeHandle,
  useLayoutEffect,
  useCallback,
  useContext,
  Ref,
  useState,
} from 'react';
import { useSelector } from 'react-redux';
import {
  ensureIsArray,
  FeatureFlag,
  isFeatureEnabled,
} from '@superset-ui/core';
import { useNonTextContrastColor } from '@superset-ui/core/components';
import type GlobalModel from 'echarts/types/src/model/Global';
import type CartesianAxisModel from 'echarts/types/src/coord/cartesian/AxisModel';

import { styled, useTheme } from '@apache-superset/core/theme';
import { use, init, EChartsType, registerLocale } from 'echarts/core';
import {
  SankeyChart,
  PieChart,
  BarChart,
  FunnelChart,
  GaugeChart,
  GraphChart,
  LineChart,
  ScatterChart,
  RadarChart,
  BoxplotChart,
  CandlestickChart,
  TreeChart,
  TreemapChart,
  HeatmapChart,
  SunburstChart,
  CustomChart,
} from 'echarts/charts';
import { CanvasRenderer, SVGRenderer } from 'echarts/renderers';
import {
  TooltipComponent,
  TitleComponent,
  GridComponent,
  VisualMapComponent,
  LegendComponent,
  type LegendComponentOption,
  DataZoomComponent,
  type DataZoomComponentOption,
  ToolboxComponent,
  GraphicComponent,
  AriaComponent,
  MarkAreaComponent,
  MarkLineComponent,
  MarkPointComponent,
  PolarComponent,
} from 'echarts/components';
import { LabelLayout, LegacyGridContainLabel } from 'echarts/features';
import { EchartsHandler, EchartsProps, EchartsStylesProps } from '../types';
import { DEFAULT_LOCALE } from '../constants';
import { mergeEchartsThemeOverrides } from '../utils/themeOverrides';
import { ChartLegendNamesContext } from './ChartLegendNamesContext';
import { loadLocale } from './echartsLocale';
import type { SpacedXAxisFormatter } from '../utils/formatters';

// Define this interface here to avoid creating a dependency back to superset-frontend,
// TODO: to move the type to @superset-ui/core
interface ExplorePageState {
  common?: {
    locale?: string;
  };
  dashboardState?: {
    isRefreshing?: boolean;
  };
}

const Styles = styled.div<EchartsStylesProps>`
  height: ${({ height }) => height};
  width: ${({ width }) => width};
`;

// eslint-disable-next-line react-hooks/rules-of-hooks -- This is ECharts' use function, not a React hook
use([
  CanvasRenderer,
  SVGRenderer,
  BarChart,
  BoxplotChart,
  CandlestickChart,
  CustomChart,
  FunnelChart,
  GaugeChart,
  GraphChart,
  HeatmapChart,
  LineChart,
  PieChart,
  RadarChart,
  SankeyChart,
  ScatterChart,
  SunburstChart,
  TreeChart,
  TreemapChart,
  AriaComponent,
  DataZoomComponent,
  GraphicComponent,
  GridComponent,
  MarkAreaComponent,
  MarkLineComponent,
  MarkPointComponent,
  PolarComponent,
  LegendComponent,
  ToolboxComponent,
  TooltipComponent,
  TitleComponent,
  VisualMapComponent,
  LabelLayout,
  // Superset chart options rely on `grid.containLabel`, which echarts 6
  // ignores (clipping axis labels) unless this legacy feature is registered.
  LegacyGridContainLabel,
]);

// Report/thumbnail screenshots use standalone=3. Legacy chart capture URLs may
// still carry standalone="true"; live embeds use 1/2 and keep animation.
// See superset/utils/screenshots.py.
export function isReportScreenshotMode(): boolean {
  try {
    const standalone = new URLSearchParams(window.location.search).get(
      'standalone',
    );
    return standalone === 'true' || standalone === '3';
  } catch {
    return false;
  }
}

// Report-screenshot readiness contract (see superset/utils/screenshot_utils.py).
// `echarts-host` marks the canvas host element; `echarts-render-finished` is
// toggled OFF before each setOption and ON in the ECharts `finished` event --
// the only signal that the canvas is fully painted (chartStatus/onRenderSuccess
// both fire pre-paint). The readiness gate treats a host that lacks
// `echarts-render-finished` as not-yet-painted so it never captures a blank chart.
export const ECHARTS_HOST_CLASS = 'echarts-host';
export const ECHARTS_RENDER_FINISHED_CLASS = 'echarts-render-finished';

function Echart(
  {
    width,
    height,
    echartOptions,
    onOptionsApplied,
    eventHandlers,
    queryEventHandlers,
    zrEventHandlers,
    selectedValues = {},
    refs,
    vizType,
  }: EchartsProps,
  ref: Ref<EchartsHandler>,
) {
  const theme = useTheme();
  const axisLineColor = useNonTextContrastColor('colorSplit');
  const divRef = useRef<HTMLDivElement>(null);
  if (refs) {
    // eslint-disable-next-line no-param-reassign
    refs.divRef = divRef;
  }
  const [didMount, setDidMount] = useState(false);
  const chartRef = useRef<EChartsType>();
  const currentSelection = useMemo(
    () => Object.keys(selectedValues) || [],
    [selectedValues],
  );
  const previousSelection = useRef<string[]>([]);

  const reportLegendNames = useContext(ChartLegendNamesContext);
  const legend = echartOptions.legend as
    | LegendComponentOption
    | LegendComponentOption[]
    | undefined;
  useEffect(() => {
    if (!reportLegendNames) return;

    const legends = ensureIsArray(legend).filter(option =>
      Array.isArray(option?.data),
    );
    const names = legends
      .flatMap(option => option.data ?? [])
      .map(item => (typeof item === 'string' ? item : item?.name))
      .filter((name): name is string => typeof name === 'string');
    reportLegendNames(legends.length ? [...new Set(names)] : undefined);
  }, [legend, reportLegendNames]);

  useImperativeHandle(ref, () => ({
    getEchartInstance: () => chartRef.current,
  }));

  const locale = useSelector(
    (state: ExplorePageState) => state?.common?.locale ?? DEFAULT_LOCALE,
  ).toUpperCase();
  const isDashboardRefreshing = useSelector((state: ExplorePageState) =>
    Boolean(state?.dashboardState?.isRefreshing),
  );

  const handleSizeChange = useCallback(
    ({ width, height }: { width: number; height: number }) => {
      if (chartRef.current) {
        chartRef.current.resize({ width, height });
      }
    },
    [],
  );

  useEffect(() => {
    loadLocale(locale).then(localeObj => {
      if (localeObj) {
        registerLocale(locale, localeObj);
      }
      if (!divRef.current) return;
      if (!chartRef.current) {
        // Accessibility option: when ACCESSIBLE_CHART_RENDERING is enabled, use the
        // SVG renderer so chart text stays as real text (scalable, recolors
        // with theme tokens) instead of being rasterized into a canvas
        // bitmap. Default stays on canvas because SVG can be slower for
        // very large series; deployments that prioritise a11y opt in via
        // the feature flag.
        const renderer = isFeatureEnabled(FeatureFlag.AccessibleChartRendering)
          ? 'svg'
          : 'canvas';
        // Pass width and height to init to avoid "Can't get DOM width or height" warning
        // since the DOM element may not have its dimensions yet when init is called
        chartRef.current = init(divRef.current, null, {
          locale,
          renderer,
          width,
          height,
        });
        // Paint marker for the report-screenshot readiness gate. `finished`
        // is the only event that guarantees the chart is fully drawn.
        chartRef.current.on('finished', () => {
          divRef.current?.classList.add(ECHARTS_RENDER_FINISHED_CLASS);
        });
      }
      // did mount
      handleSizeChange({ width, height });
      setDidMount(true);
    });
  }, [locale, width, height, handleSizeChange]);

  // Replace listeners before resize can emit 'rendered' for the new layout.
  useLayoutEffect(() => {
    const chart = chartRef.current;
    if (!didMount || !chart) return undefined;

    const handlers = Object.entries(eventHandlers ?? {});
    handlers.forEach(([name, handler]) => chart.on(name, handler));
    queryEventHandlers?.forEach(({ name, query, handler }) => {
      chart.on(name, query, handler);
    });

    return () => {
      if (chart.isDisposed?.()) return;
      handlers.forEach(([name, handler]) => chart.off(name, handler));
      queryEventHandlers?.forEach(({ name, handler }) => {
        chart.off(name, handler);
      });
    };
  }, [didMount, eventHandlers, queryEventHandlers]);

  useEffect(() => {
    if (didMount) {
      Object.entries(zrEventHandlers || {}).forEach(([name, handler]) => {
        chartRef.current?.getZr().off(name);
        chartRef.current?.getZr().on(name, handler);
      });

      const getEchartsTheme = (options: any) => {
        const antdTheme = theme;
        const echartsTheme = {
          textStyle: {
            color: antdTheme.colorText,
            fontFamily: antdTheme.fontFamily,
          },
          title: {
            textStyle: { color: antdTheme.colorText },
          },
          legend: {
            textStyle: { color: antdTheme.colorTextSecondary },
            pageTextStyle: {
              color: antdTheme.colorTextSecondary,
            },
            pageIconColor: antdTheme.colorTextSecondary,
            pageIconInactiveColor: antdTheme.colorTextDisabled,
            inactiveColor: antdTheme.colorTextDisabled,
          },
          tooltip: {
            backgroundColor: antdTheme.colorBgContainer,
            textStyle: { color: antdTheme.colorText },
          },
          axisPointer: {
            lineStyle: { color: antdTheme.colorPrimary },
            label: { color: antdTheme.colorText },
          },
        } as any;
        const axisDefaults = {
          axisLine: { lineStyle: { color: axisLineColor } },
          axisLabel: { color: antdTheme.colorTextSecondary },
          splitLine: { lineStyle: { color: axisLineColor } },
          minorSplitLine: {
            lineStyle: { color: antdTheme.colorBorderSecondary },
          },
        };
        if (options?.xAxis) echartsTheme.xAxis = axisDefaults;
        if (options?.yAxis) echartsTheme.yAxis = axisDefaults;
        return echartsTheme;
      };

      const baseTheme = getEchartsTheme(echartOptions);
      // Array-shaped axes (e.g. dual y-axis) replace an object-shaped theme
      // default wholesale when merged, so lay the defaults under each axis
      // entry first; the chart's explicit axis settings still win.
      const withPerAxisDefaults = (axisKey: 'xAxis' | 'yAxis') => {
        const axes = echartOptions?.[axisKey];
        if (!Array.isArray(axes) || !baseTheme[axisKey]) return {};
        return {
          [axisKey]: axes.map(axis =>
            mergeEchartsThemeOverrides(baseTheme[axisKey], axis),
          ),
        };
      };
      const themedAxisOptions = {
        ...withPerAxisDefaults('xAxis'),
        ...withPerAxisDefaults('yAxis'),
      };
      const globalOverrides = theme.echartsOptionsOverrides || {};
      const chartOverrides = vizType
        ? theme.echartsOptionsOverridesByChartType?.[vizType] || {}
        : {};

      // Disable animation on auto-refresh and screenshots. Screenshots have no
      // "render finished" signal, so a running draw can be captured mid-frame,
      // producing partial/blank charts.
      const animationOverride =
        isDashboardRefreshing || isReportScreenshotMode()
          ? {
              animation: false,
              animationDuration: 0,
            }
          : {};

      // ECharts' built-in ARIA descriptions are off by default so behavior
      // doesn't change for existing deployments; a theme or chart's options
      // can opt in (or further customize aria handling) by overriding this.
      const ariaDefault = { aria: { enabled: false } };

      const themedEchartOptions = mergeEchartsThemeOverrides(
        ariaDefault,
        baseTheme,
        echartOptions,
        themedAxisOptions,
        globalOverrides,
        chartOverrides,
        animationOverride,
      );

      const notMerge = !isDashboardRefreshing;
      const xAxes = ensureIsArray(themedEchartOptions.xAxis) as {
        axisLabel?: { formatter?: unknown };
      }[];
      xAxes.forEach((axis, index) => {
        const formatter = axis?.axisLabel?.formatter;
        if (typeof formatter === 'function' && 'getAxisLayout' in formatter) {
          (formatter as SpacedXAxisFormatter).getAxisLayout = () => {
            const chart = chartRef.current as unknown as
              | {
                  getModel: () => GlobalModel | undefined;
                }
              | undefined;
            const model = chart?.getModel()?.getComponent('xAxis', index) as
              | CartesianAxisModel
              | undefined;
            if (!model?.axis) return undefined;
            const [domainMin, domainMax] = model.axis.scale.getExtent();
            const [start, end] = model.axis.getExtent();
            const customValues =
              model.axis.getLabelModel().option?.customValues;
            const ticks = customValues
              ? customValues
                  .map(value => model.axis.scale.parse(value))
                  .filter(value => value >= domainMin && value <= domainMax)
              : model.axis.scale.getTicks().map(tick => tick.value);
            return {
              domainMin,
              domainMax,
              plotWidthPx: Math.abs(end - start),
              minLabelValue: ticks[0],
              maxLabelValue: ticks.at(-1),
            };
          };
        }
      });
      chartRef.current?.dispatchAction({ type: 'hideTip' });
      // setOption(notMerge:true) replaces the dataZoom config, dropping any
      // range the user has engaged. Preserve it across the call.
      const previousZoom = notMerge
        ? (
            chartRef.current?.getOption() as {
              dataZoom?: DataZoomComponentOption[];
            }
          )?.dataZoom
        : undefined;
      // Clear the paint marker before (re)drawing; the `finished` handler
      // re-adds it once the new frame is fully rendered.
      divRef.current?.classList.remove(ECHARTS_RENDER_FINISHED_CLASS);
      chartRef.current?.setOption(themedEchartOptions, {
        notMerge,
        replaceMerge: notMerge ? undefined : ['series'],
        // lazyUpdate defers render, causing tooltip crashes on stale shapes (#39247)
        lazyUpdate: false,
      });
      if (previousZoom?.length) {
        // Skip restore when the new option reshapes dataZoom (different count
        // means index-based restore could land on the wrong component).
        const newZoom = (
          chartRef.current?.getOption() as {
            dataZoom?: DataZoomComponentOption[];
          }
        )?.dataZoom;
        if (newZoom?.length === previousZoom.length) {
          const batch = previousZoom
            .map((dz, dataZoomIndex) => ({
              dataZoomIndex,
              start: dz.start,
              end: dz.end,
              startValue: dz.startValue,
              endValue: dz.endValue,
            }))
            .filter(b => {
              const hasAny =
                b.start !== undefined ||
                b.end !== undefined ||
                b.startValue !== undefined ||
                b.endValue !== undefined;
              if (!hasAny) return false;
              // Default full-range zoom is functionally identical to the
              // fresh state setOption already produces — skip the dispatch.
              const isDefaultRange =
                b.start === 0 &&
                b.end === 100 &&
                b.startValue === undefined &&
                b.endValue === undefined;
              return !isDefaultRange;
            });
          if (batch.length) {
            chartRef.current?.dispatchAction({ type: 'dataZoom', batch });
          }
        }
      }
      return onOptionsApplied?.();
    }
    return undefined;
    // eslint-disable-next-line react-hooks/exhaustive-deps -- isDashboardRefreshing intentionally excluded to prevent extra setOption calls
  }, [
    didMount,
    echartOptions,
    onOptionsApplied,
    eventHandlers,
    queryEventHandlers,
    zrEventHandlers,
    theme,
    axisLineColor,
    vizType,
  ]);

  // Clear tooltip on refresh start to avoid stale content (#39247)
  useEffect(() => {
    if (didMount && isDashboardRefreshing && chartRef.current) {
      chartRef.current.dispatchAction({ type: 'hideTip' });
      chartRef.current.dispatchAction({
        type: 'updateAxisPointer',
        currTrigger: 'leave',
      });
    }
  }, [didMount, isDashboardRefreshing]);

  useEffect(() => () => chartRef.current?.dispose(), []);

  // highlighting
  useEffect(() => {
    if (!chartRef.current) return;
    chartRef.current.dispatchAction({
      type: 'downplay',
      dataIndex: previousSelection.current.filter(
        value => !currentSelection.includes(value),
      ),
    });
    if (currentSelection.length) {
      chartRef.current.dispatchAction({
        type: 'highlight',
        dataIndex: currentSelection,
      });
    }
    previousSelection.current = currentSelection;
  }, [currentSelection]);

  useLayoutEffect(() => {
    handleSizeChange({ width, height });
  }, [width, height, handleSizeChange]);

  return (
    <Styles
      ref={divRef}
      className={ECHARTS_HOST_CLASS}
      height={height}
      width={width}
    />
  );
}

export default forwardRef(Echart);
