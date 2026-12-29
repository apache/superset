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
import type { EChartsCoreOption, EChartsType } from 'echarts';
import {
  applyAnnotationLabelLayout,
  bindAnnotationLabelLayout,
  computeAnnotationLabelPlacements,
} from '../../src/utils/annotationLayout';

function createMockChart({
  pixelMap,
  gridRect = { x: 0, y: 0, width: 600, height: 300 },
}: {
  pixelMap: Record<string | number, number>;
  gridRect?: { x: number; y: number; width: number; height: number };
}) {
  const listeners = new Map<string, Set<() => void>>();
  const chart = {
    setOption: jest.fn(),
    convertToPixel: jest.fn(
      (_finder: Record<string, number>, value: string | number) =>
        pixelMap[value],
    ),
    getModel: jest.fn(() => ({
      getComponent: () => ({
        coordinateSystem: { getRect: () => gridRect },
      }),
    })),
    on: jest.fn((event: string, handler: () => void) => {
      if (!listeners.has(event)) listeners.set(event, new Set());
      listeners.get(event)?.add(handler);
    }),
    off: jest.fn((event: string, handler: () => void) => {
      listeners.get(event)?.delete(handler);
    }),
    isDisposed: jest.fn(() => false),
    emit: (event: string) => {
      listeners.get(event)?.forEach(fn => fn());
    },
  };
  return chart as unknown as EChartsType & {
    setOption: jest.Mock;
    convertToPixel: jest.Mock;
    on: jest.Mock;
    off: jest.Mock;
    emit: (event: string) => void;
  };
}

test('keeps non-overlapping event and interval labels in lane 0', () => {
  const placements = computeAnnotationLabelPlacements([
    {
      kind: 'interval',
      seriesId: 'Interval - Maintenance',
      dataIndex: 0,
      text: 'Maint',
      anchorPx: 400,
      endPx: 520,
      width: 60,
      height: 20,
    },
    {
      kind: 'event',
      seriesId: 'Event - Deploy',
      dataIndex: 0,
      text: 'Deploy',
      anchorPx: 120,
      width: 60,
      height: 20,
    },
  ]);

  expect(placements).toEqual([
    {
      kind: 'interval',
      seriesId: 'Interval - Maintenance',
      dataIndex: 0,
      lane: 0,
      offset: 5,
    },
    {
      kind: 'event',
      seriesId: 'Event - Deploy',
      dataIndex: 0,
      lane: 0,
      offset: 5,
    },
  ]);
});

test('stacks overlapping interval and event labels without overlap', () => {
  const placements = computeAnnotationLabelPlacements([
    {
      kind: 'interval',
      seriesId: 'Interval - Window',
      dataIndex: 0,
      text: 'Window',
      anchorPx: 150,
      endPx: 350,
      width: 100,
      height: 22,
    },
    {
      kind: 'event',
      seriesId: 'Event - Layer A',
      dataIndex: 0,
      text: 'Event 1',
      anchorPx: 260,
      width: 100,
      height: 22,
    },
    {
      kind: 'event',
      seriesId: 'Event - Layer B',
      dataIndex: 0,
      text: 'Event 2',
      anchorPx: 270,
      width: 100,
      height: 22,
    },
  ]);

  const byId = new Map(placements.map(p => [p.seriesId, p]));
  expect(byId.get('Interval - Window')).toMatchObject({ lane: 0, offset: 5 });
  expect(byId.get('Event - Layer A')).toMatchObject({ lane: 1, offset: 31 });
  expect(byId.get('Event - Layer B')).toMatchObject({ lane: 2, offset: 57 });
});

test('accounts for multi-line labels when stacking vertical lanes', () => {
  const placements = computeAnnotationLabelPlacements([
    {
      kind: 'event',
      seriesId: 'Event - Multi',
      dataIndex: 0,
      text: 'Line 1\nLine 2\nLine 3',
      anchorPx: 200,
      width: 80,
      height: 54,
    },
    {
      kind: 'event',
      seriesId: 'Event - Multi',
      dataIndex: 1,
      text: 'Next',
      anchorPx: 210,
      width: 80,
      height: 20,
    },
  ]);

  const first = placements.find(p => p.dataIndex === 0);
  const second = placements.find(p => p.dataIndex === 1);
  expect(first).toMatchObject({ lane: 0, offset: 5 });
  expect(second).toMatchObject({ lane: 1, offset: 63 });
});

test('stacks more than four overlapping events across distinct lanes without wrapping', () => {
  const items = [0, 1, 2, 3, 4].map(index => ({
    kind: 'event' as const,
    seriesId: 'Event - Dense',
    dataIndex: index,
    text: `E${index}`,
    anchorPx: 200 + index * 2,
    width: 80,
    height: 20,
  }));

  const placements = computeAnnotationLabelPlacements(items);
  expect(placements.map(p => p.lane)).toEqual([0, 1, 2, 3, 4]);
  expect(placements.map(p => p.offset)).toEqual([5, 29, 53, 77, 101]);
});

test('clamps lane offset inside the plot extent on short charts', () => {
  const placements = computeAnnotationLabelPlacements(
    [
      {
        kind: 'interval',
        seriesId: 'Interval - Window',
        dataIndex: 0,
        text: 'Window',
        anchorPx: 100,
        endPx: 300,
        width: 100,
        height: 20,
      },
      {
        kind: 'event',
        seriesId: 'Event - A',
        dataIndex: 0,
        text: 'Event A',
        anchorPx: 220,
        width: 100,
        height: 20,
      },
      {
        kind: 'event',
        seriesId: 'Event - B',
        dataIndex: 0,
        text: 'Event B',
        anchorPx: 230,
        width: 100,
        height: 20,
      },
    ],
    { maxExtent: 50 },
  );

  expect(placements.every(p => p.offset <= 25)).toBe(true);
});

test('stacks horizontal chart labels using label widths along the X axis', () => {
  const placements = computeAnnotationLabelPlacements(
    [
      {
        kind: 'interval',
        seriesId: 'Interval - H',
        dataIndex: 0,
        text: 'Interval',
        anchorPx: 100,
        endPx: 160,
        width: 90,
        height: 22,
      },
      {
        kind: 'event',
        seriesId: 'Event - H',
        dataIndex: 0,
        text: 'Event',
        anchorPx: 105,
        width: 70,
        height: 22,
      },
    ],
    { isHorizontal: true, maxExtent: 400 },
  );

  const interval = placements.find(p => p.kind === 'interval');
  const event = placements.find(p => p.kind === 'event');
  expect(interval).toMatchObject({ lane: 0, offset: 5 });
  expect(event).toMatchObject({ lane: 1, offset: 99 });
});

test('applyAnnotationLabelLayout patches visible event and interval series and ignores hidden labels', () => {
  const chart = createMockChart({
    pixelMap: { 10: 150, 20: 350, 15: 260 },
  });

  const options: EChartsCoreOption = {
    series: [
      {
        id: 'Interval - Release',
        markArea: {
          label: { show: true, fontSize: 12, padding: [3, 6] },
          data: [[{ name: 'Release Window', xAxis: 10 }, { xAxis: 20 }]],
        },
      },
      {
        id: 'Event - Deploy',
        markLine: {
          label: { show: true, fontSize: 12, padding: [3, 6] },
          data: [{ name: 'Deploy Prod', xAxis: 15 }],
        },
      },
      {
        id: 'Event - Hidden',
        markLine: {
          label: { show: false, fontSize: 12, padding: [3, 6] },
          data: [{ name: 'Hidden', xAxis: 15 }],
        },
      },
    ],
  };

  applyAnnotationLabelLayout(chart, options, { force: true });

  expect(chart.setOption).toHaveBeenCalledTimes(1);
  const patchArg = chart.setOption.mock.calls[0][0] as {
    series: {
      id: string;
      markArea?: {
        data: [
          {
            label?: { distance?: number };
            emphasis?: { label?: { distance?: number } };
          },
          unknown,
        ][];
      };
      markLine?: {
        data: {
          label?: { distance?: number[] };
          emphasis?: { label?: { distance?: number[] } };
        }[];
      };
    }[];
  };
  expect(patchArg.series.map(s => s.id)).toEqual([
    'Interval - Release',
    'Event - Deploy',
  ]);
  const intervalOffset = patchArg.series[0].markArea?.data[0][0].label?.distance;
  const eventDistance = patchArg.series[1].markLine?.data[0].label?.distance;
  expect(intervalOffset).toBe(5);
  expect(patchArg.series[0].markArea?.data[0][0].emphasis?.label?.distance).toBe(
    intervalOffset,
  );
  expect(eventDistance?.[0]).toBe(5);
  expect(eventDistance?.[1]).toBeGreaterThan(5);
  expect(patchArg.series[1].markLine?.data[0].emphasis?.label?.distance).toEqual(
    eventDistance,
  );
});

function estimateExpectedWidth(text: string, fontSize = 12, padX = 6) {
  return Math.ceil(text.length * fontSize * 0.62) + padX * 2;
}

test('applyAnnotationLabelLayout aligns horizontal interval and event X spans to the right edge without overlap', () => {
  const gridRect = { x: 0, y: 0, width: 400, height: 300 };
  const gridCenter = gridRect.x + gridRect.width / 2;
  const gridRight = gridRect.x + gridRect.width;
  const chart = createMockChart({
    pixelMap: { 10: 100, 20: 180, 15: 105 },
    gridRect,
  });

  const intervalText = 'Release Window';
  const eventText = 'Deploy Event';
  const intervalWidth = estimateExpectedWidth(intervalText);
  const eventWidth = estimateExpectedWidth(eventText);

  const options: EChartsCoreOption = {
    series: [
      {
        id: 'Interval - Window',
        markArea: {
          label: { show: true, fontSize: 12, padding: [3, 6] },
          data: [[{ name: intervalText, yAxis: 10 }, { yAxis: 20 }]],
        },
      },
      {
        id: 'Event - Event',
        markLine: {
          label: { show: true, fontSize: 12, padding: [3, 6] },
          data: [{ name: eventText, yAxis: 15 }],
        },
      },
    ],
  };

  applyAnnotationLabelLayout(chart, options, { force: true });

  const patchArg = chart.setOption.mock.calls[0][0] as {
    series: {
      id: string;
      markArea?: {
        data: [
          {
            label?: { offset?: [number, number] };
            emphasis?: { label?: { offset?: [number, number] } };
          },
          unknown,
        ][];
      };
      markLine?: {
        data: { label?: { distance?: [number, number] } }[];
      };
    }[];
  };

  const intervalOffset = patchArg.series[0].markArea?.data[0][0].label?.offset;
  const eventDistance = patchArg.series[1].markLine?.data[0].label?.distance;
  expect(intervalOffset?.[1]).toBe(0);
  expect(patchArg.series[0].markArea?.data[0][0].emphasis?.label?.offset).toEqual(
    intervalOffset,
  );
  expect(eventDistance?.[1]).toBe(5);

  // Actual rendered X spans: markArea centered at gridCenter + offset[0],
  // markLine right-aligned at gridRight - distance[0].
  const intervalDx = intervalOffset?.[0] ?? 0;
  const intervalSpan: [number, number] = [
    gridCenter + intervalDx - intervalWidth / 2,
    gridCenter + intervalDx + intervalWidth / 2,
  ];
  const eventRight = gridRight - (eventDistance?.[0] ?? 0);
  const eventSpan: [number, number] = [eventRight - eventWidth, eventRight];

  expect(intervalSpan[1]).toBe(gridRight - 5);
  expect(intervalSpan[0]).toBeGreaterThanOrEqual(gridRect.x + 5);
  expect(eventSpan[0]).toBeGreaterThanOrEqual(gridRect.x + 5);
  expect(eventSpan[1]).toBeLessThanOrEqual(intervalSpan[0] - 4);
});

test('applyAnnotationLabelLayout clamps multiple overlapping horizontal intervals inside the grid', () => {
  const gridRect = { x: 20, y: 0, width: 320, height: 300 };
  const gridLeft = gridRect.x;
  const gridCenter = gridRect.x + gridRect.width / 2;
  const gridRight = gridRect.x + gridRect.width;
  const chart = createMockChart({
    pixelMap: { 10: 100, 20: 160, 11: 102, 21: 162, 12: 104, 22: 164 },
    gridRect,
  });

  const labelText = 'Maintenance Window';
  const labelWidth = estimateExpectedWidth(labelText);

  const options: EChartsCoreOption = {
    series: [
      {
        id: 'Interval - Overlap',
        markArea: {
          label: { show: true, fontSize: 12, padding: [3, 6] },
          data: [
            [{ name: labelText, yAxis: 10 }, { yAxis: 20 }],
            [{ name: labelText, yAxis: 11 }, { yAxis: 21 }],
            [{ name: labelText, yAxis: 12 }, { yAxis: 22 }],
          ],
        },
      },
    ],
  };

  applyAnnotationLabelLayout(chart, options, { force: true });

  const patchArg = chart.setOption.mock.calls[0][0] as {
    series: {
      markArea: {
        data: [{ label: { offset: [number, number] } }, unknown][];
      };
    }[];
  };

  const spans = patchArg.series[0].markArea.data.map(([start]) => {
    const dx = start.label.offset[0];
    return [gridCenter + dx - labelWidth / 2, gridCenter + dx + labelWidth / 2] as [
      number,
      number,
    ];
  });

  // Every rendered interval label span stays within [gridLeft + 5, gridRight - 5].
  spans.forEach(([left, right]) => {
    expect(left).toBeGreaterThanOrEqual(gridLeft + 5);
    expect(right).toBeLessThanOrEqual(gridRight - 5);
  });
  // First two intervals fit without clamping and must not overlap.
  expect(spans[0][1]).toBe(gridRight - 5);
  expect(spans[1][1]).toBeLessThanOrEqual(spans[0][0] - 4);
});

test('applyAnnotationLabelLayout recalculates horizontal markArea offset on grid resize even when lane stays unchanged', () => {
  const gridRect = { x: 0, y: 0, width: 400, height: 300 };
  const chart = createMockChart({
    pixelMap: { 10: 100, 20: 160 },
    gridRect,
  });

  const labelText = 'Release Window';
  const labelWidth = estimateExpectedWidth(labelText);
  const options: EChartsCoreOption = {
    series: [
      {
        id: 'Interval - Resize',
        markArea: {
          label: { show: true, fontSize: 12, padding: [3, 6] },
          data: [[{ name: labelText, yAxis: 10 }, { yAxis: 20 }]],
        },
      },
    ],
  };

  applyAnnotationLabelLayout(chart, options);
  expect(chart.setOption).toHaveBeenCalledTimes(1);
  const firstDx =
    chart.setOption.mock.calls[0][0].series[0].markArea.data[0][0].label
      .offset[0];
  expect(firstDx).toBe(400 / 2 - 5 - labelWidth / 2);

  // Resize grid from 400 to 600; lane 0 offset remains 5, so cache key must
  // still invalidate because horizontal markArea offset depends on gridWidth.
  gridRect.width = 600;
  applyAnnotationLabelLayout(chart, options);
  expect(chart.setOption).toHaveBeenCalledTimes(2);
  const secondDx =
    chart.setOption.mock.calls[1][0].series[0].markArea.data[0][0].label
      .offset[0];
  expect(secondDx).toBe(600 / 2 - 5 - labelWidth / 2);
  expect(secondDx - firstDx).toBe(100);
});

test('applyAnnotationLabelLayout returns finite horizontal markArea offset when label is wider than grid', () => {
  const gridRect = { x: 0, y: 0, width: 60, height: 300 };
  const chart = createMockChart({
    pixelMap: { 10: 100, 20: 160 },
    gridRect,
  });

  const labelText = 'Very Long Horizontal Interval Label Exceeding Grid Width';
  const labelWidth = estimateExpectedWidth(labelText);
  expect(labelWidth).toBeGreaterThan(gridRect.width - 10);

  const options: EChartsCoreOption = {
    series: [
      {
        id: 'Interval - Oversized',
        markArea: {
          label: { show: true, fontSize: 12, padding: [3, 6] },
          data: [[{ name: labelText, yAxis: 10 }, { yAxis: 20 }]],
        },
      },
    ],
  };

  applyAnnotationLabelLayout(chart, options, { force: true });
  expect(chart.setOption).toHaveBeenCalledTimes(1);
  const offset = chart.setOption.mock.calls[0][0].series[0].markArea.data[0][0]
    .label.offset as [number, number];
  expect(Number.isFinite(offset[0])).toBe(true);
  expect(offset[1]).toBe(0);
  // Right edge anchored at gridRight - BASE_DISTANCE (consistent with markLine).
  expect(gridRect.width / 2 + offset[0] + labelWidth / 2).toBe(
    gridRect.width - 5,
  );
});

test('bindAnnotationLabelLayout recalculates on datazoom and cleans up listener', () => {
  const pixelMap: Record<number, number> = { 10: 100, 20: 120 };
  const chart = createMockChart({ pixelMap });

  const options: EChartsCoreOption = {
    series: [
      {
        id: 'Event - Releases',
        markLine: {
          label: { show: true, fontSize: 12, padding: [3, 6] },
          data: [
            { name: 'Release 1', xAxis: 10 },
            { name: 'Release 2', xAxis: 20 },
          ],
        },
      },
    ],
  };

  const cleanup = bindAnnotationLabelLayout(chart, options);
  expect(chart.setOption).toHaveBeenCalledTimes(1);
  const initialDistances = chart.setOption.mock.calls[0][0].series[0].markLine.data.map(
    (item: { label: { distance: number[] } }) => item.label.distance[1],
  );
  expect(initialDistances[0]).toBe(5);
  expect(initialDistances[1]).toBeGreaterThan(5);

  // Zooming in separates pixel positions so both fit on lane 0.
  pixelMap[10] = 100;
  pixelMap[20] = 400;
  chart.emit('datazoom');

  expect(chart.setOption).toHaveBeenCalledTimes(2);
  const zoomedDistances = chart.setOption.mock.calls[1][0].series[0].markLine.data.map(
    (item: { label: { distance: number[] } }) => item.label.distance[1],
  );
  expect(zoomedDistances).toEqual([5, 5]);

  // Repeating with unchanged positions skips redundant setOption.
  chart.emit('datazoom');
  expect(chart.setOption).toHaveBeenCalledTimes(2);

  cleanup?.();
  expect(chart.off).toHaveBeenCalledWith('datazoom', expect.any(Function));
});

test('skips setOption when there are no visible annotation series', () => {
  const chart = createMockChart({ pixelMap: {} });
  applyAnnotationLabelLayout(
    chart,
    { series: [{ id: 'Sales', type: 'line', data: [] }] },
    { force: true },
  );
  expect(chart.setOption).not.toHaveBeenCalled();
});

test('reuses bounded rows for 15 evenly spaced events in a 600x240 chart without overlap or clipping', () => {
  const maxHeight = 240;
  const labelWidth = 80;
  const labelHeight = 22;
  const items = Array.from({ length: 15 }, (_, index) => ({
    kind: 'event' as const,
    seriesId: 'Event - Timeline',
    dataIndex: index,
    text: `Event ${index + 1}`,
    anchorPx: 40 + index * 40,
    width: labelWidth,
    height: labelHeight,
  }));

  const placements = computeAnnotationLabelPlacements(items, {
    maxExtent: maxHeight,
  });

  expect(placements).toHaveLength(15);
  const usedLanes = new Set(placements.map(p => p.lane));
  // 80px labels at 40px spacing only require 3 reusable rows (not 15).
  expect(usedLanes.size).toBe(3);

  // Every label stays well inside the 240px plot height (no y=241 / y=277 clipping).
  placements.forEach(p => {
    expect(p.offset).toBeGreaterThanOrEqual(5);
    expect(p.offset + labelHeight).toBeLessThanOrEqual(maxHeight - 5);
  });

  // Verify no two labels assigned to the same lane overlap horizontally.
  const spanByIndex = new Map(
    items.map(item => [
      item.dataIndex,
      [item.anchorPx - 5 - labelWidth, item.anchorPx - 5] as [number, number],
    ]),
  );
  usedLanes.forEach(lane => {
    const laneSpans = placements
      .filter(p => p.lane === lane)
      .map(p => spanByIndex.get(p.dataIndex)!)
      .sort((a, b) => a[0] - b[0]);
    for (let i = 1; i < laneSpans.length; i += 1) {
      expect(laneSpans[i][0]).toBeGreaterThanOrEqual(laneSpans[i - 1][1] + 4);
    }
  });
});

test('keeps separated events in lane 0 on a short-height chart', () => {
  const maxHeight = 60;
  const labelHeight = 20;
  const placements = computeAnnotationLabelPlacements(
    [0, 1, 2, 3].map(index => ({
      kind: 'event' as const,
      seriesId: 'Event - Separated',
      dataIndex: index,
      text: `E${index + 1}`,
      anchorPx: 110 + index * 140,
      width: 60,
      height: labelHeight,
    })),
    { maxExtent: maxHeight },
  );

  expect(placements.map(p => p.lane)).toEqual([0, 0, 0, 0]);
  expect(placements.map(p => p.offset)).toEqual([5, 5, 5, 5]);
  placements.forEach(p => {
    expect(p.offset + labelHeight).toBeLessThanOrEqual(maxHeight - 5);
  });
});

test('distributes overflowing dense events across bounded in-bounds rows instead of clamping all to one row', () => {
  const maxHeight = 65;
  const labelHeight = 22;
  // Two rows fit cleanly: lane 0 (5..27), lane 1 (31..53). A 3rd row (57..79)
  // would exceed maxHeight - 5 (60).
  const placements = computeAnnotationLabelPlacements(
    [0, 1, 2, 3, 4].map(index => ({
      kind: 'event' as const,
      seriesId: 'Event - DenseShort',
      dataIndex: index,
      text: `Event ${index + 1}`,
      anchorPx: 200 + index * 2,
      width: 90,
      height: labelHeight,
    })),
    { maxExtent: maxHeight },
  );

  const usedLanes = new Set(placements.map(p => p.lane));
  expect(usedLanes).toEqual(new Set([0, 1]));

  const distinctOffsets = new Set(placements.map(p => p.offset));
  expect(distinctOffsets).toEqual(new Set([5, 31]));
  placements.forEach(p => {
    expect(p.offset + labelHeight).toBeLessThanOrEqual(maxHeight - 5);
  });
});
