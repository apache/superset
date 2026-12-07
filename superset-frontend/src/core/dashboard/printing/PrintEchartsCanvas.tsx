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

import { useEffect, useRef } from 'react';
// ChartWidget registers the ECharts modules used by its chart options.
import '../widgets/ChartWidget';
import * as echarts from 'echarts/core';
import type { ECharts, EChartsCoreOption } from 'echarts/core';

interface PrintEchartsCanvasProps {
  width: number;
  height: number;
  option: EChartsCoreOption;
  onFinished: () => void;
  onError: (message: string) => void;
}

export default function PrintEchartsCanvas({
  width,
  height,
  option,
  onFinished,
  onError,
}: PrintEchartsCanvasProps) {
  const divRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<ECharts>();
  const pendingRender = useRef(false);
  const onFinishedRef = useRef(onFinished);
  const onErrorRef = useRef(onError);

  useEffect(() => {
    onFinishedRef.current = onFinished;
    onErrorRef.current = onError;
  }, [onFinished, onError]);

  useEffect(() => {
    if (!divRef.current) return undefined;
    const chart = echarts.init(divRef.current);
    chartRef.current = chart;
    chart.on('finished', () => {
      if (pendingRender.current) {
        pendingRender.current = false;
        onFinishedRef.current();
      }
    });
    return () => {
      chart.dispose();
      chartRef.current = undefined;
    };
  }, []);

  useEffect(() => {
    chartRef.current?.resize({ width, height });
  }, [width, height]);

  useEffect(() => {
    pendingRender.current = true;
    try {
      chartRef.current?.setOption({ ...option, animation: false }, true);
    } catch (error) {
      pendingRender.current = false;
      onErrorRef.current(
        error instanceof Error ? error.message : String(error),
      );
    }
  }, [option]);

  return <div ref={divRef} style={{ width, height }} />;
}
