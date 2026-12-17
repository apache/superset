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

import { inheritsMetricFormats } from '../valueFormat';
import { useEffect, useRef, useState } from 'react';
import type { CanvasRendererProps } from 'src/core/canvas/types';
import { t } from '@apache-superset/core/translation';
import { styled, useTheme } from '@apache-superset/core/theme';
import {
  getCategoricalSchemeRegistry,
  getClientErrorObject,
} from '@superset-ui/core';
import { applyStructuredChrome, EchartsChromeValue } from './chrome';
import { dataFilters, useWidgetRows } from '../useWidgetRows';
import WithQuery from '../WithQuery';
import { WidgetError, WidgetNoData, WidgetSkeleton } from '../WidgetStates';
import { seriesFieldFormats } from './fieldFormats';
import { withNumberFormats } from './numberFormat';
import { withMonthlyFormats } from './temporalFormat';
import { resolveOption } from './resolveBindings';
import { applyStructuredSeries, StructuredProps } from './structuredSeries';
import { themedOption, withLabelColors } from './themedOption';

const Chart = styled.div`
  width: 100%;
  height: 100%;
  min-height: 120px;
`;

const describe = async (error: unknown): Promise<string> => {
  if (error instanceof Error) return error.message;
  const { error: message } = await getClientErrorObject(
    error as Parameters<typeof getClientErrorObject>[0],
  );
  return message ?? t('Unknown error');
};

/**
 * Renders the `echarts` widget: any ECharts option, with `$bind` markers
 * filled from the widget's query and styled by the Superset theme and the
 * canvas's color scheme. ECharts is loaded on first use.
 */
export default function EchartsRenderer(widget: CanvasRendererProps) {
  const { props, refreshKey, colors, title } = widget;
  const theme = useTheme();
  const container = useRef<HTMLDivElement>(null);
  const [error, setError] = useState<string>();
  const data = useWidgetRows(widget, dataFilters(widget), refreshKey);
  const option = (props?.echartsOptions ?? {}) as Record<string, unknown>;
  const optionKey = JSON.stringify([
    option,
    props?.chrome ?? null,
    props?.chartType ?? null,
    props?.customize ?? null,
    props?.dataBinding ?? null,
    inheritsMetricFormats(widget),
    Boolean(title),
  ]);
  const { scheme } = colors;
  const labelColorsKey = JSON.stringify(colors.labelColors);

  useEffect(() => {
    if (data.loading || data.error) return undefined;
    let disposed = false;
    let chart: { dispose: () => void; resize: () => void } | undefined;
    let observer: ResizeObserver | undefined;
    (async () => {
      try {
        const echarts = await import('echarts');
        if (disposed || !container.current) return;
        const structured = applyStructuredSeries(
          option,
          props as StructuredProps | undefined,
        );
        const seriesFields = seriesFieldFormats(
          structured,
          inheritsMetricFormats(widget) ? data.fields : undefined,
        );
        const resolved = resolveOption(
          structured,
          {
            rows: data.rows,
            theme: theme as unknown as Record<string, unknown>,
          },
          option,
        );
        const palette =
          getCategoricalSchemeRegistry().get(scheme)?.colors ?? [];
        const chromed = withMonthlyFormats(
          applyStructuredChrome(
            resolved,
            props?.chrome as EchartsChromeValue | undefined,
          ),
          structured,
          data.monthlyFormats,
        );
        // The canvas titles the placement above the chart; drawing the
        // option's title as well would show it twice.
        const untitled = { ...chromed };
        delete untitled.title;
        const instance = echarts.init(container.current);
        instance.setOption(
          withNumberFormats(
            themedOption(
              withLabelColors(title ? untitled : chromed, colors.labelColors),
              theme,
              palette,
            ),
            seriesFields,
          ),
        );
        chart = instance;
        observer = new ResizeObserver(() => instance.resize());
        observer.observe(container.current);
        setError(undefined);
      } catch (e) {
        if (!disposed) setError(await describe(e));
      }
    })();
    return () => {
      disposed = true;
      observer?.disconnect();
      chart?.dispose();
    };
    // Keys stand in for the objects, which are recreated on every render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [data, optionKey, theme, scheme, labelColorsKey]);

  const bound = data.datasource !== undefined;
  if (bound && data.loading && data.rows.length === 0) {
    return <WidgetSkeleton shape="chart" />;
  }
  if (data.error) {
    return <WidgetError message={data.error} onRetry={data.retry} />;
  }
  return (
    <WithQuery
      query={data.query}
      language={data.language}
      datasource={data.datasource}
    >
      {error ? (
        <WidgetError
          title={t("This chart couldn't be drawn.")}
          message={error}
        />
      ) : bound && data.rows.length === 0 ? (
        <WidgetNoData filtered={dataFilters(widget).length > 0} />
      ) : (
        /*
         * Opted out of the canvas's body drag. ECharts paints its own drag
         * targets -- a dataZoom slider, a brush, graph roam -- onto its
         * canvas, where they are pixels rather than elements, so the check
         * that keeps a press on a control from becoming a widget move has
         * nothing to match. Without this, dragging a zoom handle in a plan
         * also moves the widget and persists it on release.
         */
        <Chart ref={container} data-test="canvas-echarts" data-canvas-no-drag />
      )}
    </WithQuery>
  );
}
