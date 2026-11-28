/*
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

import { ScaleOrdinal } from 'd3-scale';
import {
  CategoricalColorScale,
  FeatureFlag,
  getLabelsColorMap,
  LabelsColorMapSource,
} from '@superset-ui/core';

describe('CategoricalColorScale', () => {
  beforeEach(() => {
    window.featureFlags = {};
    // the labels color map is a singleton: start every test from a clean
    // explore-sourced state so dashboard-mode tests cannot leak into others
    const labelsColorMap = getLabelsColorMap();
    labelsColorMap.reset();
    labelsColorMap.source = LabelsColorMapSource.Explore;
  });

  test('exists', () => {
    expect(CategoricalColorScale !== undefined).toBe(true);
  });

  describe('new CategoricalColorScale(colors, forcedColors)', () => {
    test('can create new scale when forcedColors is not given', () => {
      const scale = new CategoricalColorScale(['blue', 'red', 'green']);
      expect(scale).toBeInstanceOf(CategoricalColorScale);
    });
    test('can create new scale when forcedColors is given', () => {
      const forcedColors = {};
      const scale = new CategoricalColorScale(
        ['blue', 'red', 'green'],
        forcedColors,
      );
      expect(scale).toBeInstanceOf(CategoricalColorScale);
      expect(scale.forcedColors).toBe(forcedColors);
    });
    test('can refer to colors based on their index', () => {
      const forcedColors = { pig: 1, horse: 5 };
      const scale = new CategoricalColorScale(
        ['blue', 'red', 'green'],
        forcedColors,
      );
      expect(scale.getColor('pig')).toEqual('red');
      expect(forcedColors.pig).toEqual('red');

      // can loop around the scale
      expect(scale.getColor('horse')).toEqual('green');
      expect(forcedColors.horse).toEqual('green');
    });
  });

  describe('.getColor(value, sliceId)', () => {
    let scale: CategoricalColorScale;
    let addSliceSpy: jest.SpyInstance<
      void,
      [label: string, color: string, sliceId: number, colorScheme?: string]
    >;
    let getNextAvailableColorSpy: jest.SpyInstance<
      string,
      [currentLabel: string, currentColor: string, reservedColors?: Set<string>]
    >;

    beforeEach(() => {
      scale = new CategoricalColorScale(['blue', 'red', 'green']);
      // Spy on the addSlice method of labelsColorMapInstance
      addSliceSpy = jest.spyOn(scale.labelsColorMapInstance, 'addSlice');
      getNextAvailableColorSpy = jest
        .spyOn(scale, 'getNextAvailableColor')
        .mockImplementation(color => color);
    });

    afterEach(() => {
      jest.restoreAllMocks();
    });

    test('uses labelsColorMapInstance color map when source is Dashboard, otherwise uses chartLabelsColorMap', () => {
      const sliceId = 123;
      const colorScheme = 'preset';

      // Mock chartLabelsColorMap and labelsColorMapInstance's getColorMap
      const chartColorMap = new Map([['testValueChart', 'chartColor']]);
      const dashboardColorMap = new Map([['testValueDash', 'dashboardColor']]);
      scale.chartLabelsColorMap = chartColorMap;
      jest
        .spyOn(scale.labelsColorMapInstance, 'getColorMap')
        .mockReturnValue(dashboardColorMap);

      // Test when source is Dashboard
      scale.labelsColorMapInstance.source = LabelsColorMapSource.Dashboard;
      const colorFromDashboard = scale.getColor(
        'testValueDash',
        sliceId,
        colorScheme,
      );
      expect(colorFromDashboard).toBe('dashboardColor');

      // Test when source is not Dashboard
      scale.labelsColorMapInstance.source = LabelsColorMapSource.Explore;
      const colorFromChart = scale.getColor(
        'testValueChart',
        sliceId,
        colorScheme,
      );
      expect(colorFromChart).toBe('chartColor');
    });
    test('returns same color for same value', () => {
      const scale = new CategoricalColorScale(['blue', 'red', 'green'], {
        pig: 'red',
        horse: 'green',
      });
      const c1 = scale.getColor('pig');
      const c2 = scale.getColor('horse');
      const c3 = scale.getColor('pig');
      scale.getColor('cow');
      const c5 = scale.getColor('horse');

      expect(c1).toBe(c3);
      expect(c2).toBe(c5);
    });
    test('returns different color for consecutive items', () => {
      const scale = new CategoricalColorScale(['blue', 'red', 'green']);
      const c1 = scale.getColor('pig');
      const c2 = scale.getColor('horse');
      const c3 = scale.getColor('cat');

      expect(c1).not.toBe(c2);
      expect(c2).not.toBe(c3);
      expect(c3).not.toBe(c1);
    });
    test('recycles colors when number of items exceed available colors', () => {
      const colorSet: { [key: string]: number } = {};
      const scale = new CategoricalColorScale(['blue', 'red', 'green']);
      const colors = [
        scale.getColor('pig'),
        scale.getColor('horse'),
        scale.getColor('cat'),
        scale.getColor('cow'),
        scale.getColor('donkey'),
        scale.getColor('goat'),
      ];
      colors.forEach(color => {
        if (colorSet[color]) {
          colorSet[color] += 1;
        } else {
          colorSet[color] = 1;
        }
      });
      // collision avoidance redistributes recycled colors, so counts are
      // not uniform; every color from the palette is still used and no
      // color outside the palette appears
      expect(Object.keys(colorSet)).toHaveLength(3);
      const total = Object.values(colorSet).reduce((sum, n) => sum + n, 0);
      expect(total).toBe(6);
      ['blue', 'red', 'green'].forEach(color => {
        expect(colorSet[color]).toBeGreaterThanOrEqual(1);
      });
    });
    test('get analogous colors when number of items exceed available colors', () => {
      window.featureFlags = {
        [FeatureFlag.UseAnalogousColors]: true,
      };
      const scale = new CategoricalColorScale(['blue', 'red', 'green']);
      scale.getColor('pig');
      scale.getColor('horse');
      scale.getColor('cat');
      scale.getColor('cow');
      scale.getColor('donkey');
      scale.getColor('goat');
      expect(scale.range()).toHaveLength(9);
    });
    test('adds the color and value to chartLabelsColorMap and calls addSlice', () => {
      const value = 'testValue';
      const sliceId = 123;
      const colorScheme = 'preset';

      expect(scale.chartLabelsColorMap.has(value)).toBe(false);

      scale.getColor(value, sliceId, colorScheme);

      expect(scale.chartLabelsColorMap.has(value)).toBe(true);
      expect(scale.chartLabelsColorMap.get(value)).toBeDefined();

      expect(addSliceSpy).toHaveBeenCalledWith(
        value,
        expect.any(String),
        sliceId,
        colorScheme,
      );

      const expectedColor = scale.chartLabelsColorMap.get(value);
      const returnedColor = scale.getColor(value, sliceId);
      expect(returnedColor).toBe(expectedColor);
    });
    test('reassigns colliding colors when no sliceId is provided', () => {
      const PALETTE = ['red', 'blue', 'green'];

      const chartAScale = new CategoricalColorScale(PALETTE);
      const labelsColorMap = chartAScale.labelsColorMapInstance;
      labelsColorMap.reset();
      labelsColorMap.source = LabelsColorMapSource.Dashboard;

      try {
        chartAScale.getColor('Trains', 101, 'testScheme');

        const chartBScale = new CategoricalColorScale(PALETTE);
        // Call getColor without sliceId (or with undefined)
        chartBScale.getColor('Classic Cars', undefined, 'testScheme');
        chartBScale.getColor('Trains', undefined, 'testScheme');

        const classicCarsColor =
          chartBScale.chartLabelsColorMap.get('Classic Cars');
        const trainsColor = chartBScale.chartLabelsColorMap.get('Trains');

        expect(trainsColor).toBe('red');
        expect(classicCarsColor).toBeDefined();
        expect(classicCarsColor).not.toBe('red');
      } finally {
        labelsColorMap.reset();
        labelsColorMap.source = LabelsColorMapSource.Explore;
      }
    });
    test('calls getNextAvailableColor for new labels with used colors', () => {
      scale.labelsColorMapInstance.source = LabelsColorMapSource.Explore;

      scale.getColor('testValue1');
      scale.getColor('testValue2');
      scale.getColor('testValue1');
      scale.getColor('testValue3');
      scale.getColor('testValue4');

      expect(getNextAvailableColorSpy).toHaveBeenCalledWith(
        'testValue4',
        'blue',
        expect.any(Set),
      );

      getNextAvailableColorSpy.mockClear();

      // existing labels reuse their assigned color without reassignment
      scale.getColor('testValue3');

      expect(getNextAvailableColorSpy).not.toHaveBeenCalled();
    });
    test('reassigns non-forced labels when a dashboard-synced label would duplicate their color', () => {
      const dashScale = new CategoricalColorScale(['red', 'blue', 'green']);
      const sliceId = 501;
      const colorScheme = 'preset';

      dashScale.labelsColorMapInstance.source = LabelsColorMapSource.Dashboard;
      jest
        .spyOn(dashScale.labelsColorMapInstance, 'getColorMap')
        .mockReturnValue(new Map([['Trains', 'red']]));

      dashScale.getColor('Classic Cars', sliceId, colorScheme);
      dashScale.getColor('Trains', sliceId, colorScheme);

      expect(dashScale.chartLabelsColorMap.get('Trains')).toBe('red');
      expect(dashScale.chartLabelsColorMap.get('Classic Cars')).not.toBe('red');
      expect(dashScale.chartLabelsColorMap.get('Classic Cars')).toBeDefined();
    });
    test('returns distinct colors within a chart when the dashboard color map is incomplete (issue #36406)', () => {
      const PALETTE = ['lightblue', 'darkblue', 'green'];
      const labelsColorMap = getLabelsColorMap();
      labelsColorMap.source = LabelsColorMapSource.Dashboard;

      // the first chart renders first and claims the head of the palette
      const chart1Scale = new CategoricalColorScale(PALETTE);
      chart1Scale.getColor('Playstation', 1, 'preset');
      chart1Scale.getColor('Xbox', 1, 'preset');

      // the second chart has an extra label missing from the shared color map
      const chart2Scale = new CategoricalColorScale(PALETTE);
      const pcColor = chart2Scale.getColor('PC', 2, 'preset');
      const playstationColor = chart2Scale.getColor('Playstation', 2, 'preset');
      const xboxColor = chart2Scale.getColor('Xbox', 2, 'preset');

      // shared labels keep the color assigned by the first chart
      expect(playstationColor).toBe('lightblue');
      expect(xboxColor).toBe('darkblue');
      // the new label must not be handed a color owned by another label
      expect(new Set([pcColor, playstationColor, xboxColor]).size).toBe(3);
    });
    test('returns distinct colors within a chart when the shared color map is empty (issue #36406)', () => {
      const PALETTE = ['lightblue', 'darkblue', 'green'];
      const labelsColorMap = getLabelsColorMap();
      labelsColorMap.source = LabelsColorMapSource.Dashboard;

      const scale = new CategoricalColorScale(PALETTE);
      const colors = ['PC', 'Playstation', 'Xbox'].map(label =>
        scale.getColor(label, 7, 'preset'),
      );

      expect(colors).toEqual(PALETTE);
    });
    test('keeps forced colors even when they duplicate a shared color (issue #36406)', () => {
      const PALETTE = ['lightblue', 'darkblue', 'green'];
      const labelsColorMap = getLabelsColorMap();
      labelsColorMap.source = LabelsColorMapSource.Dashboard;

      const chart1Scale = new CategoricalColorScale(PALETTE);
      chart1Scale.getColor('Playstation', 1, 'preset');

      // PC is pinned to the same color as the shared Playstation label
      const chart2Scale = new CategoricalColorScale(PALETTE, {
        PC: 'lightblue',
      });
      expect(chart2Scale.getColor('PC', 2, 'preset')).toBe('lightblue');
      expect(chart2Scale.getColor('Playstation', 2, 'preset')).toBe(
        'lightblue',
      );
    });
    test('a new label avoids colors reserved by forced colors (issue #36406)', () => {
      const PALETTE = ['lightblue', 'darkblue', 'green'];
      const labelsColorMap = getLabelsColorMap();
      labelsColorMap.source = LabelsColorMapSource.Dashboard;

      // Xbox has a custom label color matching the head of the palette
      const scale = new CategoricalColorScale(PALETTE, { Xbox: 'lightblue' });
      const pcColor = scale.getColor('PC', 3, 'preset');
      const xboxColor = scale.getColor('Xbox', 3, 'preset');

      expect(xboxColor).toBe('lightblue');
      expect(pcColor).not.toBe('lightblue');
    });

    // Dashboard simulation: each chart gets its own scale (as the color
    // namespace hands out), all charts share the labels color map singleton,
    // and persisted `map_label_colors` reach the scale as forced colors.
    const renderChart = (
      palette: string[],
      forcedColors: Record<string, string>,
      sliceId: number,
      labels: string[],
    ) => {
      const scale = new CategoricalColorScale(palette, forcedColors);
      return labels.map(label => scale.getColor(label, sliceId, 'preset'));
    };
    const hasDuplicates = (colors: string[]) =>
      new Set(colors).size !== colors.length;

    test('dashboard load order: empty color map, chart with a shared label set loads first (issue #36406)', () => {
      const PALETTE = ['c1', 'c2', 'c3'];
      getLabelsColorMap().source = LabelsColorMapSource.Dashboard;

      const chart1 = renderChart(PALETTE, {}, 1, ['Playstation', 'Xbox']);
      const chart2 = renderChart(PALETTE, {}, 2, ['PC', 'Playstation', 'Xbox']);

      expect(hasDuplicates(chart1)).toBe(false);
      expect(hasDuplicates(chart2)).toBe(false);
      expect(chart2.slice(1)).toEqual(chart1);
    });
    test('dashboard load order: empty color map, chart with the extra label loads first (issue #36406)', () => {
      const PALETTE = ['c1', 'c2', 'c3'];
      getLabelsColorMap().source = LabelsColorMapSource.Dashboard;

      const chart2 = renderChart(PALETTE, {}, 2, ['PC', 'Playstation', 'Xbox']);
      const chart1 = renderChart(PALETTE, {}, 1, ['Playstation', 'Xbox']);

      expect(hasDuplicates(chart1)).toBe(false);
      expect(hasDuplicates(chart2)).toBe(false);
      expect(chart2.slice(1)).toEqual(chart1);
    });
    test('dashboard load order: partial color map pinning a shared label, shared-label chart first (issue #36406)', () => {
      const PALETTE = ['c1', 'c2', 'c3'];
      const forcedColors = { Playstation: 'c1' };
      getLabelsColorMap().source = LabelsColorMapSource.Dashboard;

      const chart1 = renderChart(PALETTE, forcedColors, 1, [
        'Playstation',
        'Xbox',
      ]);
      const chart2 = renderChart(PALETTE, forcedColors, 2, [
        'PC',
        'Playstation',
        'Xbox',
      ]);

      expect(hasDuplicates(chart1)).toBe(false);
      expect(hasDuplicates(chart2)).toBe(false);
      expect(chart2.slice(1)).toEqual(chart1);
    });
    test('dashboard load order: partial color map pinning a shared label, extra-label chart first (issue #36406)', () => {
      const PALETTE = ['c1', 'c2', 'c3'];
      const forcedColors = { Xbox: 'c1' };
      getLabelsColorMap().source = LabelsColorMapSource.Dashboard;

      const chart2 = renderChart(PALETTE, forcedColors, 2, [
        'PC',
        'Playstation',
        'Xbox',
      ]);
      const chart1 = renderChart(PALETTE, forcedColors, 1, [
        'Playstation',
        'Xbox',
      ]);

      expect(hasDuplicates(chart1)).toBe(false);
      expect(hasDuplicates(chart2)).toBe(false);
      expect(chart2.slice(1)).toEqual(chart1);
    });
    test('dashboard load order: three charts with overlapping labels get distinct, consistent colors in every load order (issue #36406)', () => {
      const PALETTE = ['c1', 'c2', 'c3', 'c4', 'c5'];
      const chartLabels: Record<number, string[]> = {
        1: ['Playstation', 'Xbox'],
        2: ['PC', 'Playstation', 'Xbox'],
        3: ['Switch', 'PC', 'Xbox', 'Mobile'],
      };
      const loadOrders = [
        [1, 2, 3],
        [1, 3, 2],
        [2, 1, 3],
        [2, 3, 1],
        [3, 1, 2],
        [3, 2, 1],
      ];

      loadOrders.forEach(loadOrder => {
        const labelsColorMap = getLabelsColorMap();
        labelsColorMap.reset();
        labelsColorMap.source = LabelsColorMapSource.Dashboard;

        const colorsByLabel = new Map<string, Set<string>>();
        loadOrder.forEach(sliceId => {
          const labels = chartLabels[sliceId];
          const colors = renderChart(PALETTE, {}, sliceId, labels);

          // no two labels of one chart share a color
          expect([loadOrder, sliceId, hasDuplicates(colors)]).toEqual([
            loadOrder,
            sliceId,
            false,
          ]);
          labels.forEach((label, index) => {
            colorsByLabel.set(
              label,
              (colorsByLabel.get(label) ?? new Set()).add(colors[index]),
            );
          });
        });

        // a label keeps one color across all charts
        colorsByLabel.forEach((colors, label) => {
          expect([loadOrder, label, colors.size]).toEqual([
            loadOrder,
            label,
            1,
          ]);
        });
      });
    });
  });

  describe('.setColor(value, forcedColor)', () => {
    test('overrides default color', () => {
      const scale = new CategoricalColorScale(['blue', 'red', 'green']);
      scale.setColor('pig', 'pink');
      expect(scale.getColor('pig')).toBe('pink');
    });
    test('does override forcedColors', () => {
      const scale1 = new CategoricalColorScale(['blue', 'red', 'green']);
      scale1.setColor('pig', 'black');

      const scale2 = new CategoricalColorScale(['blue', 'red', 'green']);
      scale2.setColor('pig', 'pink');
      expect(scale2.getColor('pig')).toBe('pink');
      expect(scale1.getColor('pig')).toBe('black');
    });
    test('returns the scale', () => {
      const scale = new CategoricalColorScale(['blue', 'red', 'green']);
      const output = scale.setColor('pig', 'pink');
      expect(scale).toBe(output);
    });
  });
  describe('.getColorMap()', () => {
    test('returns correct mapping using least used color', () => {
      const scale1 = new CategoricalColorScale(['blue', 'red', 'green']);
      scale1.setColor('cow', 'black');
      const scale2 = new CategoricalColorScale(
        ['blue', 'red', 'green'],
        scale1.forcedColors,
      );
      scale2.setColor('pig', 'pink');
      scale2.getColor('cow');
      scale2.getColor('pig');
      scale2.getColor('horse');
      expect(scale2.getColorMap()).toEqual({
        cow: 'black',
        pig: 'pink',
        horse: 'blue', // least used color
      });
    });
  });

  describe('.copy()', () => {
    test('returns a copy', () => {
      const scale = new CategoricalColorScale(['blue', 'red', 'green']);
      const copy = scale.copy();
      expect(copy).not.toBe(scale);
      expect(copy('cat')).toEqual(scale('cat'));
      expect(copy.domain()).toEqual(scale.domain());
      expect(copy.range()).toEqual(scale.range());
      expect(copy.unknown()).toEqual(scale.unknown());
    });
  });
  describe('.domain()', () => {
    test('when called without argument, returns domain', () => {
      const scale = new CategoricalColorScale(['blue', 'red', 'green']);
      scale.getColor('pig');
      expect(scale.domain()).toEqual(['pig']);
    });
    test('when called with argument, sets domain', () => {
      const scale = new CategoricalColorScale(['blue', 'red', 'green']);
      scale.domain(['dog', 'pig', 'cat']);
      expect(scale('pig')).toEqual('red');
    });
  });
  describe('.range()', () => {
    test('when called without argument, returns range', () => {
      const scale = new CategoricalColorScale(['blue', 'red', 'green']);
      expect(scale.range()).toEqual(['blue', 'red', 'green']);
    });
    test('when called with argument, sets range', () => {
      const scale = new CategoricalColorScale(['blue', 'red', 'green']);
      scale.range(['pink', 'gray', 'yellow']);
      expect(scale.range()).toEqual(['pink', 'gray', 'yellow']);
    });
  });
  describe('.unknown()', () => {
    test('when called without argument, returns output for unknown value', () => {
      const scale = new CategoricalColorScale(['blue', 'red', 'green']);
      scale.unknown('#666');
      expect(scale.unknown()).toEqual('#666');
    });
    test('when called with argument, sets output for unknown value', () => {
      const scale = new CategoricalColorScale(['blue', 'red', 'green']);
      scale.unknown('#222');
      expect(scale.unknown()).toEqual('#222');
    });
  });

  describe('a CategoricalColorScale instance is also a color function itself', () => {
    test('scale(value) returns same color for same value', () => {
      const scale = new CategoricalColorScale(['blue', 'red', 'green']);
      expect(scale.getColor('pig')).toBe('blue');
      expect(scale('pig')).toBe('blue');
      expect(scale.getColor('cat')).toBe('red');
      expect(scale('cat')).toBe('red');
    });
  });

  describe('.getNextAvailableColor(currentLabel, currentColor)', () => {
    test('returns the current color if it is the least used or equally used among colors', () => {
      const scale = new CategoricalColorScale(['blue', 'red', 'green']);
      scale.getColor('cat');
      scale.getColor('dog');

      // Since 'green' hasn't been used, it's considered the least used.
      expect(scale.getNextAvailableColor('fish', 'blue')).toBe('green');
    });

    test('returns the least used color among all', () => {
      const scale = new CategoricalColorScale(['blue', 'red', 'green']);
      // seed usage directly: getColor would itself redistribute collisions
      scale.chartLabelsColorMap.set('cat', 'blue');
      scale.chartLabelsColorMap.set('dog', 'red');
      scale.chartLabelsColorMap.set('fish', 'green');
      scale.chartLabelsColorMap.set('puppy', 'blue');
      scale.chartLabelsColorMap.set('teddy', 'red');
      // All colors used, so the function should return least used
      expect(scale.getNextAvailableColor('darling', 'red')).toBe('green');
    });

    test('returns the least used color accurately even when some colors are used more frequently', () => {
      const scale = new CategoricalColorScale([
        'blue',
        'red',
        'green',
        'yellow',
      ]);
      // seed usage directly: getColor would itself redistribute collisions
      scale.chartLabelsColorMap.set('cat', 'blue');
      scale.chartLabelsColorMap.set('dog', 'red');
      scale.chartLabelsColorMap.set('frog', 'green');
      scale.chartLabelsColorMap.set('fish', 'yellow');
      scale.chartLabelsColorMap.set('goat', 'blue');
      scale.chartLabelsColorMap.set('horse', 'red');
      scale.chartLabelsColorMap.set('pony', 'green');

      // Yellow is the least used color, so it should be returned.
      expect(scale.getNextAvailableColor('pony', 'blue')).toBe('yellow');
    });
    test('does not return adjacent colors if a non-adjacent color is equally used', () => {
      const scale = new CategoricalColorScale(['blue', 'red', 'green']);
      scale.chartLabelsColorMap.set('label1', 'red'); // Adjacent
      scale.chartLabelsColorMap.set('label2', 'blue'); // currentLabel
      scale.chartLabelsColorMap.set('label3', 'green'); // Adjacent

      // Green and blue are equally used, but green is adjacent and penalized.
      expect(scale.getNextAvailableColor('label2', 'blue')).toBe('blue');
    });
    test('prioritizes a color that has never been used, even if there are adjacent colors', () => {
      const scale = new CategoricalColorScale(['blue', 'red', 'green']);
      scale.getColor('cat'); // blue
      scale.getColor('dog'); // red

      scale.chartLabelsColorMap.set('label1', 'red');
      scale.chartLabelsColorMap.set('label2', 'blue'); // currentLabel

      // Green has never been used, so it is prioritized.
      expect(scale.getNextAvailableColor('label2', 'blue')).toBe('green');
    });
    test('returns the least used or unused color when there are no adjacent labels', () => {
      const scale = new CategoricalColorScale(['blue', 'red', 'green']);
      scale.getColor('cat'); // blue
      scale.getColor('dog'); // red

      // No adjacent labels are defined in chartLabelsColorMap.
      expect(scale.getNextAvailableColor('label2', 'green')).toBe('green');
    });
    test('handles colors that have never been used (fallback to usage count 0)', () => {
      const scale = new CategoricalColorScale(['blue', 'red', 'green']);

      // Do not use "green" at all
      scale.getColor('cat'); // blue
      scale.getColor('dog'); // red

      // "green" has never been used, so usageCount for "green" should fallback to 0
      expect(scale.getNextAvailableColor('label2', 'red')).toBe('green');
    });
    test('handles a color with an explicit usage count of 0', () => {
      const scale = new CategoricalColorScale(['blue', 'red', 'green']);

      // Mock or override getColorUsageCount to return 0 for "blue"
      jest.spyOn(scale, 'getColorUsageCount').mockImplementation(color => {
        if (color === 'blue') return 0; // Explicitly return 0 for "blue"
        return 1; // Return 1 for other colors
      });

      // "blue" should still be a valid option with a usage count of 0
      expect(scale.getNextAvailableColor('label1', 'red')).toBe('blue');
    });
  });

  describe('.isColorUsed(color)', () => {
    test('returns true if the color is already used, false otherwise', () => {
      const scale = new CategoricalColorScale(['blue', 'red', 'green']);
      // Initially, no color is used
      expect(scale.isColorUsed('blue')).toBe(false);
      expect(scale.isColorUsed('red')).toBe(false);
      expect(scale.isColorUsed('green')).toBe(false);

      scale.getColor('item1');

      // Now, 'blue' is used, but 'red' and 'green' are not
      expect(scale.isColorUsed('blue')).toBe(true);
      expect(scale.isColorUsed('red')).toBe(false);
      expect(scale.isColorUsed('green')).toBe(false);

      // Simulate using the 'red' color
      scale.getColor('item2'); // Assigns 'red' to 'item2'

      // Now, 'blue' and 'red' are used
      expect(scale.isColorUsed('blue')).toBe(true);
      expect(scale.isColorUsed('red')).toBe(true);
      expect(scale.isColorUsed('green')).toBe(false);
    });
  });

  describe('.getColorUsageCount(color)', () => {
    test('accurately counts the occurrences of a specific color', () => {
      const scale = new CategoricalColorScale([
        'blue',
        'red',
        'green',
        'yellow',
      ]);
      // No colors are used initially
      expect(scale.getColorUsageCount('blue')).toBe(0);
      expect(scale.getColorUsageCount('red')).toBe(0);
      expect(scale.getColorUsageCount('green')).toBe(0);
      expect(scale.getColorUsageCount('yellow')).toBe(0);

      // Simulate using colors
      scale.getColor('item1');
      scale.getColor('item2');
      scale.getColor('item1');

      // Check the counts after using the colors
      expect(scale.getColorUsageCount('blue')).toBe(1);
      expect(scale.getColorUsageCount('red')).toBe(1);
      expect(scale.getColorUsageCount('green')).toBe(0);
      expect(scale.getColorUsageCount('yellow')).toBe(0);

      // Simulate using colors more
      scale.getColor('item3');
      scale.getColor('item4');
      scale.getColor('item3');

      // Final counts
      expect(scale.getColorUsageCount('blue')).toBe(1);
      expect(scale.getColorUsageCount('red')).toBe(1);
      expect(scale.getColorUsageCount('green')).toBe(1);
      expect(scale.getColorUsageCount('yellow')).toBe(1);
    });
  });

  describe('dashboard shared-dimension color collision', () => {
    let labelsColorMap: ReturnType<typeof getLabelsColorMap>;

    beforeEach(() => {
      const sentinel = new CategoricalColorScale(['red', 'blue', 'green']);
      labelsColorMap = sentinel.labelsColorMapInstance;
      labelsColorMap.reset();
      labelsColorMap.source = LabelsColorMapSource.Dashboard;
    });

    afterEach(() => {
      jest.restoreAllMocks();
      labelsColorMap.reset();
    });

    test('fix: Classic Cars is reassigned when Trains locks red from the dashboard', () => {
      const PALETTE = ['red', 'blue', 'green'];

      const chartAScale = new CategoricalColorScale(PALETTE);
      chartAScale.getColor('Trains', 101, 'testScheme');
      expect(labelsColorMap.getColorMap().get('Trains')).toBe('red');

      const chartBScale = new CategoricalColorScale(PALETTE);
      chartBScale.getColor('Classic Cars', 102, 'testScheme');
      chartBScale.getColor('Trains', 102, 'testScheme');

      const classicCarsColor =
        chartBScale.chartLabelsColorMap.get('Classic Cars');
      const trainsColor = chartBScale.chartLabelsColorMap.get('Trains');

      expect(trainsColor).toBe('red');
      expect(classicCarsColor).toBeDefined();
      expect(classicCarsColor).not.toBe('red');
    });

    test('fix: no series in Chart B share a color when palette has enough colors', () => {
      const PALETTE = ['red', 'blue', 'green'];

      const chartAScale = new CategoricalColorScale(PALETTE);
      chartAScale.getColor('Trains', 101, 'testScheme');

      const chartBScale = new CategoricalColorScale(PALETTE);
      chartBScale.getColor('Classic Cars', 102, 'testScheme');
      chartBScale.getColor('Trains', 102, 'testScheme');

      const colors = Array.from(chartBScale.chartLabelsColorMap.values());
      const uniqueColors = new Set(colors);

      expect(uniqueColors.size).toBe(colors.length);
    });

    test('fix: increments analogous color range for dashboard collisions when UseAnalogousColors is enabled', () => {
      window.featureFlags = {
        [FeatureFlag.UseAnalogousColors]: true,
      };

      const PALETTE = ['red', 'blue', 'green'];

      // the whole palette is claimed by another chart, so a new label in
      // chart B cannot avoid a color owned by a dashboard label
      const chartAScale = new CategoricalColorScale(PALETTE);
      chartAScale.getColor('Trains', 101, 'testScheme');
      chartAScale.getColor('Boats', 101, 'testScheme');
      chartAScale.getColor('Planes', 101, 'testScheme');

      const chartBScale = new CategoricalColorScale(PALETTE);
      const addSliceSpy = jest.spyOn(
        chartBScale.labelsColorMapInstance,
        'addSlice',
      );
      chartBScale.getColor('Classic Cars', 102, 'testScheme');
      chartBScale.getColor('Trains', 102, 'testScheme');

      expect(chartBScale.chartLabelsColorMap.get('Trains')).toBe('red');
      expect(chartBScale.chartLabelsColorMap.get('Classic Cars')).toBeDefined();
      expect(chartBScale.chartLabelsColorMap.get('Classic Cars')).not.toBe(
        'red',
      );
      expect(chartBScale.range()).toHaveLength(6);
      expect(
        addSliceSpy.mock.calls.some(
          ([label, color]) => label === 'Classic Cars' && color !== 'red',
        ),
      ).toBe(true);
    });

    test('fix: forced colors (user-set in dashboard JSON) are never reassigned', () => {
      const PALETTE = ['red', 'blue', 'green'];
      const forcedColors = { 'Classic Cars': 'red' };

      const chartAScale = new CategoricalColorScale(PALETTE);
      chartAScale.getColor('Trains', 101, 'testScheme');

      const chartBScale = new CategoricalColorScale(PALETTE, forcedColors);
      chartBScale.getColor('Classic Cars', 102, 'testScheme');
      chartBScale.getColor('Trains', 102, 'testScheme');

      expect(chartBScale.chartLabelsColorMap.get('Classic Cars')).toBe('red');
    });
  });

  describe("is compatible with D3's ScaleOrdinal", () => {
    test('passes type check', () => {
      const scale: ScaleOrdinal<{ toString(): string }, string> =
        new CategoricalColorScale(['blue', 'red', 'green']);
      expect(scale('pig')).toBe('blue');
    });
  });
});
