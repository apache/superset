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
  CustomControlItem,
  ControlPanelsContainerProps,
} from '@superset-ui/chart-controls';
import { DatasourceType, Metric, VizType } from '@superset-ui/core';
import { GenericDataType } from '@apache-superset/core/common';
import { supersetTheme } from '@apache-superset/core/theme';
import {
  render,
  fireEvent,
} from '../../../../../spec/helpers/testing-library';
import buildQuery from '../../../src/BigNumber/BigNumberTotal/buildQuery';
import controlPanel from '../../../src/BigNumber/BigNumberTotal/controlPanel';
import transformProps from '../../../src/BigNumber/BigNumberTotal/transformProps';
import BigNumberVis from '../../../src/BigNumber/BigNumberViz';
import {
  BigNumberDatum,
  BigNumberTotalChartDataResponseResult,
  BigNumberTotalChartProps,
  BigNumberTotalFormData,
} from '../../../src/BigNumber/types';

function createChartProps({
  data,
  colnames,
  coltypes,
  formData = {},
  rawFormData = {},
  metrics = [],
  verboseMap = {},
  onContextMenu,
  width = 400,
  height = 200,
}: {
  data: BigNumberDatum[];
  colnames?: string[];
  coltypes?: GenericDataType[];
  formData?: Partial<BigNumberTotalFormData>;
  rawFormData?: Record<string, unknown>;
  metrics?: Metric[];
  verboseMap?: Record<string, string>;
  onContextMenu?: jest.Mock;
  width?: number;
  height?: number;
}): BigNumberTotalChartProps {
  const mergedFormData: BigNumberTotalFormData = {
    datasource: '1__table',
    viz_type: VizType.BigNumberTotal,
    metric: 'completed',
    headerFontSize: 0.4,
    subheaderFontSize: 0.15,
    subtitleFontSize: 0.15,
    yAxisFormat: ',d',
    timeFormat: '%Y-%m-%d',
    ...formData,
  };

  return {
    width,
    height,
    annotationData: {},
    datasource: {
      id: 1,
      name: 'test_dataset',
      type: DatasourceType.Table,
      columns: [],
      metrics,
      columnFormats: {},
      currencyFormats: {},
      verboseMap,
    },
    rawDatasource: {},
    rawFormData: {
      datasource: '1__table',
      viz_type: VizType.BigNumberTotal,
      metric: 'completed',
      ...rawFormData,
    },
    hooks: onContextMenu ? { onContextMenu } : {},
    initialValues: {},
    formData: mergedFormData,
    queriesData: [
      {
        data,
        colnames: colnames ?? Object.keys(data[0] ?? {}),
        coltypes:
          coltypes ??
          Object.keys(data[0] ?? {}).map(() => GenericDataType.Numeric),
      } as BigNumberTotalChartDataResponseResult,
    ],
    ownState: {},
    filterState: {},
    behaviors: [],
    theme: supersetTheme,
  };
}

function withMockedSvgGetBBox(fn: () => void) {
  const svgProto = SVGElement.prototype as SVGElement & {
    getBBox?: () => DOMRect;
  };
  const originalGetBBox = svgProto.getBBox;
  svgProto.getBBox = function getBBox(this: SVGElement) {
    const fontSize = parseFloat(this.style.fontSize) || 16;
    const textLength = (this.textContent ?? '').length;
    return {
      x: 0,
      y: 0,
      width: textLength * fontSize * 0.6,
      height: fontSize,
      top: 0,
      left: 0,
      right: textLength * fontSize * 0.6,
      bottom: fontSize,
      toJSON: () => ({}),
    };
  };

  try {
    fn();
  } finally {
    if (originalGetBBox) {
      svgProto.getBBox = originalGetBBox;
    } else {
      delete svgProto.getBBox;
    }
  }
}

describe('BigNumberTotal buildQuery', () => {
  test('emits a single scalar query with only primary metric when secondary_metric is unset', () => {
    const queryContext = buildQuery({
      datasource: '1__table',
      viz_type: VizType.BigNumberTotal,
      metric: 'completed',
    });

    expect(queryContext.queries).toHaveLength(1);
    expect(queryContext.queries[0].metrics).toEqual(['completed']);
  });

  test('emits a single scalar query with both metrics when secondary_metric is set', () => {
    const queryContext = buildQuery({
      datasource: '1__table',
      viz_type: VizType.BigNumberTotal,
      metric: 'completed',
      secondary_metric: 'total',
    });

    expect(queryContext.queries).toHaveLength(1);
    expect(queryContext.queries[0].metrics).toEqual(['completed', 'total']);
  });

  test('deduplicates metrics when primary and secondary reference the same metric', () => {
    const queryContext = buildQuery({
      datasource: '1__table',
      viz_type: VizType.BigNumberTotal,
      metric: 'completed',
      secondary_metric: 'completed',
    });

    expect(queryContext.queries).toHaveLength(1);
    expect(queryContext.queries[0].metrics).toEqual(['completed']);
  });
});

describe('BigNumberTotal controlPanel', () => {
  test('exposes optional secondary_metric in Query section with overridden label', () => {
    const querySection = controlPanel.controlPanelSections.find(
      section => section && section.label === 'Query',
    );
    expect(querySection).toBeDefined();
    expect(querySection!.controlSetRows).toEqual([
      ['metric'],
      ['secondary_metric'],
      ['adhoc_filters'],
    ]);

    const override = controlPanel.controlOverrides?.secondary_metric;
    expect(override).toBeDefined();
    expect(override?.label).toBe('Secondary Metric');
    expect(override?.label).not.toBe('Color Metric');
    expect(override?.default).toBeNull();
    expect(override?.validators).toEqual([]);
    expect(override?.description).toBeTruthy();
  });

  test('exposes secondary_metric_separator in Chart Options with progressive disclosure', () => {
    const chartOptionsSection = controlPanel.controlPanelSections.find(
      section => section && section.label === 'Chart Options',
    );
    expect(chartOptionsSection).toBeDefined();

    const separatorControl = chartOptionsSection!.controlSetRows
      .flat()
      .find(
        (item): item is CustomControlItem =>
          typeof item === 'object' &&
          item !== null &&
          'name' in item &&
          item.name === 'secondary_metric_separator',
      );

    expect(separatorControl).toBeDefined();
    const { config } = separatorControl!;
    expect(config.type).toBe('TextControl');
    expect(config.default).toBe('/');
    expect(config.renderTrigger).toBe(true);
    expect(config.resetOnHide).toBe(false);
    expect(typeof config.visibility).toBe('function');

    const checkVisibility = (value: unknown) =>
      config.visibility!(
        {
          controls:
            value === '__missing__' ? {} : { secondary_metric: { value } },
        } as unknown as ControlPanelsContainerProps,
        {},
      );

    expect(checkVisibility('__missing__')).toBe(false);
    expect(checkVisibility(undefined)).toBe(false);
    expect(checkVisibility(null)).toBe(false);
    expect(checkVisibility('')).toBe(false);
    expect(checkVisibility('total')).toBe(true);
    expect(checkVisibility({ label: 'SUM(total)' })).toBe(true);
  });
});

describe('BigNumberTotal Ratio Display integration', () => {
  test('keeps single-metric rendering unchanged when secondaryMetric is unset', () => {
    const chartProps = createChartProps({
      data: [{ completed: 16 }],
      rawFormData: { show_metric_name: true },
      verboseMap: { completed: 'Completed' },
    });

    const vizProps = transformProps(chartProps);
    expect(vizProps.secondaryMetric).toBeUndefined();

    const { container } = render(<BigNumberVis {...vizProps} />);
    expect(container.querySelector('.header-line')?.textContent).toBe('16');
    expect(container.querySelector('.metric-name')?.textContent).toBe(
      'Completed',
    );
  });

  test('renders X/Y Ratio Display with shared number format, subtitle, and combined metric name', () => {
    const chartProps = createChartProps({
      data: [{ completed: 16, total: 20 }],
      formData: {
        secondaryMetric: 'total',
        yAxisFormat: ',.1f',
        subtitle: 'Active compliance',
      },
      rawFormData: { show_metric_name: true },
      verboseMap: { completed: 'Completed', total: 'Total' },
    });

    const vizProps = transformProps(chartProps);
    const { container } = render(<BigNumberVis {...vizProps} />);

    expect(container.querySelector('.header-line')?.textContent).toBe(
      '16.0/20.0',
    );
    expect(container.querySelector('.metric-name')?.textContent).toBe(
      'Completed/Total',
    );
    expect(container.querySelector('.subtitle-line')?.textContent).toBe(
      'Active compliance',
    );
  });

  test('applies shared currency_format to both metrics in Ratio Display', () => {
    const chartProps = createChartProps({
      data: [{ completed: 16, total: 20 }],
      formData: {
        secondaryMetric: 'total',
        yAxisFormat: ',d',
        currencyFormat: { symbol: 'USD', symbolPosition: 'prefix' },
      },
    });

    const vizProps = transformProps(chartProps);
    const { container } = render(<BigNumberVis {...vizProps} />);

    expect(container.querySelector('.header-line')?.textContent).toBe(
      '$ 16/$ 20',
    );
  });

  test('renders X/0 safely when secondary metric is zero', () => {
    const chartProps = createChartProps({
      data: [{ completed: 16, total: 0 }],
      formData: { secondaryMetric: 'total' },
    });

    const vizProps = transformProps(chartProps);
    const { container } = render(<BigNumberVis {...vizProps} />);

    const headerText = container.querySelector('.header-line')?.textContent;
    expect(headerText).toBe('16/0');
    expect(headerText).not.toContain('NaN');
    expect(headerText).not.toContain('Infinity');
  });

  test('renders 16/N/A without a No data subtitle when only secondary metric is null', () => {
    const chartProps = createChartProps({
      data: [{ completed: 16, total: null }],
      formData: { secondaryMetric: 'total' },
    });

    const vizProps = transformProps(chartProps);
    const { container } = render(<BigNumberVis {...vizProps} />);

    expect(container.querySelector('.header-line')?.textContent).toBe(
      '16/N/A',
    );
    expect(container.querySelector('.subtitle-line')).toBeNull();
  });

  test('renders N/A/16 without a No data subtitle when only primary metric is null', () => {
    const chartProps = createChartProps({
      data: [{ completed: null, total: 16 }],
      formData: { secondaryMetric: 'total' },
    });

    const vizProps = transformProps(chartProps);
    const { container } = render(<BigNumberVis {...vizProps} />);

    expect(container.querySelector('.header-line')?.textContent).toBe(
      'N/A/16',
    );
    expect(container.querySelector('.subtitle-line')).toBeNull();
  });

  test('renders No data when both primary and secondary metrics are null', () => {
    const chartProps = createChartProps({
      data: [{ completed: null, total: null }],
      formData: { secondaryMetric: 'total' },
    });

    const vizProps = transformProps(chartProps);
    const { container } = render(<BigNumberVis {...vizProps} />);

    expect(container.querySelector('.header-line')?.textContent).toBe(
      'No data',
    );
    expect(container.querySelector('.subtitle-line')?.textContent).toContain(
      'No data',
    );
  });

  test('renders X/X when primary and secondary reference the same deduplicated metric', () => {
    const chartProps = createChartProps({
      data: [{ completed: 16 }],
      colnames: ['completed'],
      coltypes: [GenericDataType.Numeric],
      formData: {
        metric: 'completed',
        secondaryMetric: 'completed',
      },
    });

    const vizProps = transformProps(chartProps);
    const { container } = render(<BigNumberVis {...vizProps} />);

    expect(container.querySelector('.header-line')?.textContent).toBe('16/16');
  });

  test('formats numeric secondary metric as a number when primary metric is temporal', () => {
    const chartProps = createChartProps({
      data: [{ latest_date: '2024-01-15', total: 16 }],
      colnames: ['latest_date', 'total'],
      coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
      formData: {
        metric: 'latest_date',
        secondaryMetric: 'total',
        timeFormat: '%Y-%m-%d',
        yAxisFormat: ',d',
      },
    });

    const vizProps = transformProps(chartProps);
    const { container } = render(<BigNumberVis {...vizProps} />);

    expect(container.querySelector('.header-line')?.textContent).toBe(
      '2024-01-15/16',
    );
  });

  test('formats numeric secondary metric as a number when primary metric is a string', () => {
    const chartProps = createChartProps({
      data: [{ status_label: 'Active', total: 16 }],
      colnames: ['status_label', 'total'],
      coltypes: [GenericDataType.String, GenericDataType.Numeric],
      formData: {
        metric: 'status_label',
        secondaryMetric: 'total',
        yAxisFormat: ',d',
      },
    });

    const vizProps = transformProps(chartProps);
    const { container } = render(<BigNumberVis {...vizProps} />);

    expect(container.querySelector('.header-line')?.textContent).toBe(
      'Active/16',
    );
  });

  test('preserves Drill to Detail context menu callback on Ratio Display header', () => {
    const onContextMenu = jest.fn();
    const ancestorHandler = jest.fn();
    const chartProps = createChartProps({
      data: [{ completed: 16, total: 16 }],
      formData: { secondaryMetric: 'total' },
      onContextMenu,
    });

    const vizProps = transformProps(chartProps);
    const { container } = render(
      <div onContextMenu={ancestorHandler}>
        <BigNumberVis {...vizProps} />
      </div>,
    );

    const headerLine = container.querySelector('.header-line');
    expect(headerLine?.textContent).toBe('16/16');
    fireEvent.contextMenu(headerLine!, { clientX: 42, clientY: 84 });

    expect(onContextMenu).toHaveBeenCalledWith(42, 84);
    expect(ancestorHandler).not.toHaveBeenCalled();
  });

  test('auto-scales header font size down for long composite X/Y strings in a narrow container', () => {
    withMockedSvgGetBBox(() => {
      const shortVizProps = transformProps(
        createChartProps({
          data: [{ completed: 1, total: 2 }],
          formData: { secondaryMetric: 'total' },
          width: 120,
          height: 100,
        }),
      );
      const longVizProps = transformProps(
        createChartProps({
          data: [{ completed: 1234567, total: 9876543 }],
          formData: { secondaryMetric: 'total' },
          width: 120,
          height: 100,
        }),
      );

      const { container: shortContainer } = render(
        <BigNumberVis {...shortVizProps} />,
      );
      const { container: longContainer } = render(
        <BigNumberVis {...longVizProps} />,
      );

      const shortHeader = shortContainer.querySelector(
        '.header-line',
      ) as HTMLElement;
      const longHeader = longContainer.querySelector(
        '.header-line',
      ) as HTMLElement;

      expect(shortHeader.textContent).toBe('1/2');
      expect(longHeader.textContent).toBe('1,234,567/9,876,543');

      const shortFontSize = parseFloat(shortHeader.style.fontSize);
      const longFontSize = parseFloat(longHeader.style.fontSize);

      expect(longFontSize).toBeGreaterThan(0);
      expect(longFontSize).toBeLessThan(shortFontSize);
    });
  });

  test('renders custom whitespace-padded Metric Separators in Ratio Display and combined metric name', () => {
    const spacedSlashProps = transformProps(
      createChartProps({
        data: [{ completed: 16, total: 20 }],
        formData: {
          secondaryMetric: 'total',
          secondaryMetricSeparator: ' / ',
        },
        rawFormData: { show_metric_name: true },
        verboseMap: { completed: 'Completed', total: 'Total' },
      }),
    );
    const { container: spacedSlashContainer } = render(
      <BigNumberVis {...spacedSlashProps} />,
    );
    expect(
      spacedSlashContainer.querySelector('.header-line')?.textContent,
    ).toBe('16 / 20');
    expect(
      spacedSlashContainer.querySelector('.metric-name')?.textContent,
    ).toBe('Completed / Total');

    const ofProps = transformProps(
      createChartProps({
        data: [{ completed: 16, total: 20 }],
        formData: {
          secondaryMetric: 'total',
          secondaryMetricSeparator: ' of ',
        },
        rawFormData: { show_metric_name: true },
        verboseMap: { completed: 'Completed', total: 'Total' },
      }),
    );
    const { container: ofContainer } = render(<BigNumberVis {...ofProps} />);
    expect(ofContainer.querySelector('.header-line')?.textContent).toBe(
      '16 of 20',
    );
    expect(ofContainer.querySelector('.metric-name')?.textContent).toBe(
      'Completed of Total',
    );
  });

  test('preserves empty string Metric Separator while defaulting undefined to slash', () => {
    const emptySeparatorProps = transformProps(
      createChartProps({
        data: [{ completed: 16, total: 20 }],
        formData: {
          secondaryMetric: 'total',
          secondaryMetricSeparator: '',
        },
        rawFormData: { show_metric_name: true },
        verboseMap: { completed: 'Completed', total: 'Total' },
      }),
    );
    expect(emptySeparatorProps.secondaryMetric?.separator).toBe('');

    const { container: emptyContainer } = render(
      <BigNumberVis {...emptySeparatorProps} />,
    );
    expect(emptyContainer.querySelector('.header-line')?.textContent).toBe(
      '1620',
    );
    expect(emptyContainer.querySelector('.metric-name')?.textContent).toBe(
      'CompletedTotal',
    );

    const defaultSeparatorProps = transformProps(
      createChartProps({
        data: [{ completed: 16, total: 20 }],
        formData: {
          secondaryMetric: 'total',
          secondaryMetricSeparator: undefined,
        },
        rawFormData: { show_metric_name: true },
        verboseMap: { completed: 'Completed', total: 'Total' },
      }),
    );
    const { container: defaultContainer } = render(
      <BigNumberVis {...defaultSeparatorProps} />,
    );
    expect(defaultContainer.querySelector('.header-line')?.textContent).toBe(
      '16/20',
    );
    expect(defaultContainer.querySelector('.metric-name')?.textContent).toBe(
      'Completed/Total',
    );
  });

  test('auto-scales header font size down when a long custom Metric Separator widens the Ratio Display', () => {
    withMockedSvgGetBBox(() => {
      const shortSepProps = transformProps(
        createChartProps({
          data: [{ completed: 16, total: 20 }],
          formData: {
            secondaryMetric: 'total',
            secondaryMetricSeparator: '/',
          },
          width: 120,
          height: 100,
        }),
      );
      const longSepProps = transformProps(
        createChartProps({
          data: [{ completed: 16, total: 20 }],
          formData: {
            secondaryMetric: 'total',
            secondaryMetricSeparator: ' out of ',
          },
          width: 120,
          height: 100,
        }),
      );

      const { container: shortSepContainer } = render(
        <BigNumberVis {...shortSepProps} />,
      );
      const { container: longSepContainer } = render(
        <BigNumberVis {...longSepProps} />,
      );

      const shortHeader = shortSepContainer.querySelector(
        '.header-line',
      ) as HTMLElement;
      const longHeader = longSepContainer.querySelector(
        '.header-line',
      ) as HTMLElement;

      expect(shortHeader.textContent).toBe('16/20');
      expect(longHeader.textContent).toBe('16 out of 20');

      const shortFontSize = parseFloat(shortHeader.style.fontSize);
      const longFontSize = parseFloat(longHeader.style.fontSize);

      expect(longFontSize).toBeGreaterThan(0);
      expect(longFontSize).toBeLessThan(shortFontSize);
    });
  });
});
