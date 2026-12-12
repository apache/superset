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
  Comparator,
  ConditionalFormattingConfig,
  CustomControlItem,
  ControlPanelsContainerProps,
  ControlPanelState,
} from '@superset-ui/chart-controls';
import {
  AdhocMetricSimple,
  AdhocMetricSQL,
  DatasourceType,
  Metric,
  VizType,
} from '@superset-ui/core';
import { GenericDataType } from '@apache-superset/core/common';
import { supersetTheme } from '@apache-superset/core/theme';
import { render, fireEvent } from '../../../../../spec/helpers/testing-library';
import buildQuery from '../../../src/BigNumber/BigNumberTotal/buildQuery';
import controlPanel from '../../../src/BigNumber/BigNumberTotal/controlPanel';
import transformProps from '../../../src/BigNumber/BigNumberTotal/transformProps';
import BigNumberVis from '../../../src/BigNumber/BigNumberViz';
import { COMPLIANCE_RATIO_COLUMN } from '../../../src/BigNumber/constants';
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

function findChartOptionControl(name: string): CustomControlItem | undefined {
  const chartOptionsSection = controlPanel.controlPanelSections.find(
    section => section && section.label === 'Chart Options',
  );
  return chartOptionsSection?.controlSetRows
    .flat()
    .find(
      (item): item is CustomControlItem =>
        typeof item === 'object' &&
        item !== null &&
        'name' in item &&
        item.name === name,
    );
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
    const separatorControl = findChartOptionControl(
      'secondary_metric_separator',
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

  test('injects __ratio__ option and plain-object verboseMap without enabling removeIrrelevantConditions when secondary_metric is set', () => {
    const cfControl = findChartOptionControl('conditional_formatting');

    expect(cfControl).toBeDefined();
    const mapStateToProps = cfControl!.config.mapStateToProps!;

    const exploreWithVerboseMap = {
      controls: { secondary_metric: { value: 'total' } },
      datasource: {
        verbose_map: { completed: 'Completed', total: 'Total' },
      },
    } as unknown as ControlPanelState;

    const successChart = {
      chartStatus: 'success',
      queriesResponse: [
        {
          colnames: ['completed', 'total'],
          coltypes: [GenericDataType.Numeric, GenericDataType.Numeric],
        },
      ],
    };

    const mappedSuccess = mapStateToProps(
      exploreWithVerboseMap,
      {} as never,
      successChart as never,
    );

    expect(mappedSuccess.columnOptions).toEqual([
      {
        value: 'completed',
        label: 'Completed',
        dataType: GenericDataType.Numeric,
      },
      {
        value: 'total',
        label: 'Total',
        dataType: GenericDataType.Numeric,
      },
      {
        value: COMPLIANCE_RATIO_COLUMN,
        label: 'Ratio (%)',
        dataType: GenericDataType.Numeric,
      },
    ]);
    expect(mappedSuccess.verboseMap).toEqual({
      completed: 'Completed',
      total: 'Total',
      [COMPLIANCE_RATIO_COLUMN]: 'Ratio (%)',
    });
    expect(mappedSuccess.removeIrrelevantConditions).toBe(false);

    const exploreWithArrayColumns = {
      controls: { secondary_metric: { value: 'total' } },
      datasource: {
        columns: [{ column_name: 'completed' }, { column_name: 'total' }],
      },
    } as unknown as ControlPanelState;

    const mappedArrayFallback = mapStateToProps(
      exploreWithArrayColumns,
      {} as never,
      successChart as never,
    );
    expect(Array.isArray(mappedArrayFallback.verboseMap)).toBe(false);
    expect(mappedArrayFallback.verboseMap).toEqual({
      [COMPLIANCE_RATIO_COLUMN]: 'Ratio (%)',
    });
    expect(Object.keys(mappedArrayFallback.verboseMap)).toEqual([
      COMPLIANCE_RATIO_COLUMN,
    ]);
  });

  test('omits __ratio__ from columnOptions and verboseMap when secondary_metric is unset', () => {
    const cfControl = findChartOptionControl('conditional_formatting');

    const mapStateToProps = cfControl!.config.mapStateToProps!;
    const exploreWithoutSecondary = {
      controls: { secondary_metric: { value: null } },
      datasource: {
        verbose_map: { completed: 'Completed' },
      },
    } as unknown as ControlPanelState;

    const successChart = {
      chartStatus: 'success',
      queriesResponse: [
        {
          colnames: ['completed'],
          coltypes: [GenericDataType.Numeric],
        },
      ],
    };

    const mapped = mapStateToProps(
      exploreWithoutSecondary,
      {} as never,
      successChart as never,
    );

    expect(mapped.columnOptions).toEqual([
      {
        value: 'completed',
        label: 'Completed',
        dataType: GenericDataType.Numeric,
      },
    ]);
    expect(mapped.verboseMap).toEqual({ completed: 'Completed' });
    expect(mapped.verboseMap).not.toHaveProperty(COMPLIANCE_RATIO_COLUMN);
    expect(mapped.removeIrrelevantConditions).toBe(false);
  });

  test('omits __ratio__ when controls.secondary_metric is cleared to null even if form_data still has secondary_metric', () => {
    const cfControl = findChartOptionControl('conditional_formatting');
    const mapStateToProps = cfControl!.config.mapStateToProps!;

    const exploreWithClearedControl = {
      controls: { secondary_metric: { value: null } },
      form_data: { secondary_metric: 'total' },
      datasource: {
        verbose_map: { completed: 'Completed', total: 'Total' },
      },
    } as unknown as ControlPanelState;

    const successChart = {
      chartStatus: 'success',
      queriesResponse: [
        {
          colnames: ['completed', 'total'],
          coltypes: [GenericDataType.Numeric, GenericDataType.Numeric],
        },
      ],
    };

    const mapped = mapStateToProps(
      exploreWithClearedControl,
      {} as never,
      successChart as never,
    );

    expect(mapped.columnOptions).toEqual([
      {
        value: 'completed',
        label: 'Completed',
        dataType: GenericDataType.Numeric,
      },
    ]);
    expect(mapped.verboseMap).not.toHaveProperty(COMPLIANCE_RATIO_COLUMN);
    expect(mapped.removeIrrelevantConditions).toBe(true);
  });

  test('excludes cleared adhoc secondary_metric and enables removeIrrelevantConditions while preserving primary metric', () => {
    const cfControl = findChartOptionControl('conditional_formatting');
    const mapStateToProps = cfControl!.config.mapStateToProps!;

    const adhocSecondary: AdhocMetricSimple = {
      expressionType: 'SIMPLE',
      column: { column_name: 'total' },
      aggregate: 'SUM',
      label: 'SUM(total)',
    };

    const exploreWithClearedAdhoc = {
      controls: {
        metric: { value: 'completed' },
        secondary_metric: { value: null },
      },
      form_data: {
        metric: 'completed',
        secondary_metric: adhocSecondary,
      },
      datasource: {
        verbose_map: { completed: 'Completed' },
      },
    } as unknown as ControlPanelState;

    const successChart = {
      chartStatus: 'success',
      queriesResponse: [
        {
          colnames: ['completed', 'SUM(total)'],
          coltypes: [GenericDataType.Numeric, GenericDataType.Numeric],
        },
      ],
    };

    const mapped = mapStateToProps(
      exploreWithClearedAdhoc,
      {} as never,
      successChart as never,
    );

    expect(mapped.columnOptions).toEqual([
      {
        value: 'completed',
        label: 'Completed',
        dataType: GenericDataType.Numeric,
      },
    ]);
    expect(mapped.removeIrrelevantConditions).toBe(true);
  });

  test('omits cleared saved secondary_metric and __ratio__ when both controls and form_data are null using chart.latestQueryFormData', () => {
    const cfControl = findChartOptionControl('conditional_formatting');
    const mapStateToProps = cfControl!.config.mapStateToProps!;

    const exploreWithClearedControl = {
      controls: {
        metric: { value: 'completed' },
        secondary_metric: { value: null },
      },
      form_data: {
        metric: 'completed',
        secondary_metric: null,
      },
      datasource: {
        verbose_map: { completed: 'Completed', total: 'Total' },
      },
    } as unknown as ControlPanelState;

    const successChart = {
      chartStatus: 'success',
      latestQueryFormData: {
        metric: 'completed',
        secondary_metric: 'total',
      },
      queriesResponse: [
        {
          colnames: ['completed', 'total'],
          coltypes: [GenericDataType.Numeric, GenericDataType.Numeric],
        },
      ],
    };

    const mapped = mapStateToProps(
      exploreWithClearedControl,
      {} as never,
      successChart as never,
    );

    expect(mapped.columnOptions).toEqual([
      {
        value: 'completed',
        label: 'Completed',
        dataType: GenericDataType.Numeric,
      },
    ]);
    expect(mapped.verboseMap).not.toHaveProperty(COMPLIANCE_RATIO_COLUMN);
    expect(mapped.removeIrrelevantConditions).toBe(true);
  });

  test('omits cleared adhoc secondary_metric and __ratio__ when both controls and form_data are null using chart.latestQueryFormData', () => {
    const cfControl = findChartOptionControl('conditional_formatting');
    const mapStateToProps = cfControl!.config.mapStateToProps!;

    const adhocSecondary: AdhocMetricSimple = {
      expressionType: 'SIMPLE',
      column: { column_name: 'total' },
      aggregate: 'SUM',
      label: 'SUM(total)',
    };

    const exploreWithClearedAdhoc = {
      controls: {
        metric: { value: 'completed' },
        secondary_metric: { value: null },
      },
      form_data: {
        metric: 'completed',
        secondary_metric: null,
      },
      datasource: {
        verbose_map: { completed: 'Completed' },
      },
    } as unknown as ControlPanelState;

    const successChart = {
      chartStatus: 'success',
      latestQueryFormData: {
        metric: 'completed',
        secondary_metric: adhocSecondary,
      },
      queriesResponse: [
        {
          colnames: ['completed', 'SUM(total)'],
          coltypes: [GenericDataType.Numeric, GenericDataType.Numeric],
        },
      ],
    };

    const mapped = mapStateToProps(
      exploreWithClearedAdhoc,
      {} as never,
      successChart as never,
    );

    expect(mapped.columnOptions).toEqual([
      {
        value: 'completed',
        label: 'Completed',
        dataType: GenericDataType.Numeric,
      },
    ]);
    expect(mapped.verboseMap).not.toHaveProperty(COMPLIANCE_RATIO_COLUMN);
    expect(mapped.removeIrrelevantConditions).toBe(true);
  });

  test('does not duplicate __ratio__ option or overwrite verboseMap when a real metric is literally named __ratio__', () => {
    const cfControl = findChartOptionControl('conditional_formatting');
    const mapStateToProps = cfControl!.config.mapStateToProps!;

    const exploreWithLiteralRatio = {
      controls: {
        metric: { value: COMPLIANCE_RATIO_COLUMN },
        secondary_metric: { value: 'total' },
      },
      datasource: {
        verbose_map: {
          [COMPLIANCE_RATIO_COLUMN]: 'Actual Ratio Metric',
          total: 'Total',
        },
      },
    } as unknown as ControlPanelState;

    const successChart = {
      chartStatus: 'success',
      queriesResponse: [
        {
          colnames: [COMPLIANCE_RATIO_COLUMN, 'total'],
          coltypes: [GenericDataType.Numeric, GenericDataType.Numeric],
        },
      ],
    };

    const mapped = mapStateToProps(
      exploreWithLiteralRatio,
      {} as never,
      successChart as never,
    );

    expect(mapped.columnOptions).toEqual([
      {
        value: COMPLIANCE_RATIO_COLUMN,
        label: 'Actual Ratio Metric',
        dataType: GenericDataType.Numeric,
      },
      {
        value: 'total',
        label: 'Total',
        dataType: GenericDataType.Numeric,
      },
    ]);
    expect(mapped.verboseMap).toEqual({
      [COMPLIANCE_RATIO_COLUMN]: 'Actual Ratio Metric',
      total: 'Total',
    });
  });

  test('does not enable removeIrrelevantConditions when clearing secondary_metric while chartStatus is not success', () => {
    const cfControl = findChartOptionControl('conditional_formatting');
    const mapStateToProps = cfControl!.config.mapStateToProps!;

    const exploreWithClearedControl = {
      controls: {
        metric: { value: 'completed' },
        secondary_metric: { value: null },
      },
      form_data: {
        metric: 'completed',
        secondary_metric: null,
      },
      datasource: {
        verbose_map: { completed: 'Completed', total: 'Total' },
      },
    } as unknown as ControlPanelState;

    const loadingChart = {
      chartStatus: 'loading',
      latestQueryFormData: {
        metric: 'completed',
        secondary_metric: 'total',
      },
      queriesResponse: [],
    };
    const failedChart = {
      chartStatus: 'failed',
      latestQueryFormData: {
        metric: 'completed',
        secondary_metric: 'total',
      },
      queriesResponse: [],
    };

    const mappedLoading = mapStateToProps(
      exploreWithClearedControl,
      {} as never,
      loadingChart as never,
    );
    expect(mappedLoading.columnOptions).toEqual([]);
    expect(mappedLoading.removeIrrelevantConditions).toBe(false);

    const mappedFailed = mapStateToProps(
      exploreWithClearedControl,
      {} as never,
      failedChart as never,
    );
    expect(mappedFailed.columnOptions).toEqual([]);
    expect(mappedFailed.removeIrrelevantConditions).toBe(false);
  });

  test('does not inject synthetic __ratio__ or overwrite verboseMap when a non-numeric metric is literally named __ratio__', () => {
    const cfControl = findChartOptionControl('conditional_formatting');
    const mapStateToProps = cfControl!.config.mapStateToProps!;

    const exploreWithNonNumericPrimaryRatio = {
      controls: {
        metric: { value: COMPLIANCE_RATIO_COLUMN },
        secondary_metric: { value: 'total' },
      },
      datasource: {
        verbose_map: {
          [COMPLIANCE_RATIO_COLUMN]: 'Ratio Label',
          total: 'Total',
        },
      },
    } as unknown as ControlPanelState;

    const primaryNonNumericChart = {
      chartStatus: 'success',
      queriesResponse: [
        {
          colnames: [COMPLIANCE_RATIO_COLUMN, 'total'],
          coltypes: [GenericDataType.String, GenericDataType.Numeric],
        },
      ],
    };

    const mappedPrimary = mapStateToProps(
      exploreWithNonNumericPrimaryRatio,
      {} as never,
      primaryNonNumericChart as never,
    );
    expect(mappedPrimary.columnOptions).toEqual([
      {
        value: 'total',
        label: 'Total',
        dataType: GenericDataType.Numeric,
      },
    ]);
    expect(mappedPrimary.verboseMap).toEqual({
      [COMPLIANCE_RATIO_COLUMN]: 'Ratio Label',
      total: 'Total',
    });

    const exploreWithNonNumericSecondaryRatio = {
      controls: {
        metric: { value: 'completed' },
        secondary_metric: { value: COMPLIANCE_RATIO_COLUMN },
      },
      datasource: {
        verbose_map: {
          completed: 'Completed',
          [COMPLIANCE_RATIO_COLUMN]: 'Ratio Label',
        },
      },
    } as unknown as ControlPanelState;

    const secondaryNonNumericChart = {
      chartStatus: 'success',
      queriesResponse: [
        {
          colnames: ['completed', COMPLIANCE_RATIO_COLUMN],
          coltypes: [GenericDataType.Numeric, GenericDataType.String],
        },
      ],
    };

    const mappedSecondary = mapStateToProps(
      exploreWithNonNumericSecondaryRatio,
      {} as never,
      secondaryNonNumericChart as never,
    );
    expect(mappedSecondary.columnOptions).toEqual([
      {
        value: 'completed',
        label: 'Completed',
        dataType: GenericDataType.Numeric,
      },
    ]);
    expect(mappedSecondary.verboseMap).toEqual({
      completed: 'Completed',
      [COMPLIANCE_RATIO_COLUMN]: 'Ratio Label',
    });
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

    expect(container.querySelector('.header-line')?.textContent).toBe('16/N/A');
    expect(container.querySelector('.subtitle-line')).toBeNull();
  });

  test('renders N/A/16 without a No data subtitle when only primary metric is null', () => {
    const chartProps = createChartProps({
      data: [{ completed: null, total: 16 }],
      formData: { secondaryMetric: 'total' },
    });

    const vizProps = transformProps(chartProps);
    const { container } = render(<BigNumberVis {...vizProps} />);

    expect(container.querySelector('.header-line')?.textContent).toBe('N/A/16');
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

describe('BigNumberTotal Compliance Ratio conditional formatting', () => {
  const complianceBandRules: ConditionalFormattingConfig[] = [
    {
      column: COMPLIANCE_RATIO_COLUMN,
      operator: Comparator.GreaterOrEqual,
      targetValue: 90,
      colorScheme: 'colorSuccess',
    },
    {
      column: COMPLIANCE_RATIO_COLUMN,
      operator: Comparator.BetweenOrLeftEqual,
      targetValueLeft: 70,
      targetValueRight: 90,
      colorScheme: 'colorWarning',
    },
    {
      column: COMPLIANCE_RATIO_COLUMN,
      operator: Comparator.LessThan,
      targetValue: 70,
      colorScheme: 'colorError',
    },
  ];

  test.each([
    [16, 16, '16/16', supersetTheme.colorSuccess],
    [16, 20, '16/20', supersetTheme.colorWarning],
    [10, 20, '10/20', supersetTheme.colorError],
    [0, 20, '0/20', supersetTheme.colorError],
    [18, 16, '18/16', supersetTheme.colorSuccess],
  ])(
    'resolves multi-band Compliance Ratio colors for %s/%s without later non-matching rules overwriting matched colors',
    (completed, total, expectedText, expectedColor) => {
      const vizProps = transformProps(
        createChartProps({
          data: [{ completed, total }],
          formData: {
            secondaryMetric: 'total',
            conditionalFormatting: complianceBandRules,
          },
        }),
      );

      const { container } = render(<BigNumberVis {...vizProps} />);
      const headerLine = container.querySelector('.header-line');
      expect(headerLine?.textContent).toBe(expectedText);
      expect(headerLine).toHaveStyle({ color: expectedColor });
    },
  );

  test('evaluates negative-number Compliance Ratio (-10/20 = -50%) against < 70 rule', () => {
    const vizProps = transformProps(
      createChartProps({
        data: [{ completed: -10, total: 20 }],
        formData: {
          secondaryMetric: 'total',
          conditionalFormatting: complianceBandRules,
        },
      }),
    );

    expect(vizProps.colorThresholdValues?.[COMPLIANCE_RATIO_COLUMN]).toBe(-50);

    const { container } = render(<BigNumberVis {...vizProps} />);
    const headerLine = container.querySelector('.header-line');
    expect(headerLine?.textContent).toBe('-10/20');
    expect(headerLine).toHaveStyle({ color: supersetTheme.colorError });
  });

  test('evaluates unclamped Compliance Ratio above 100% for rules targeting > 100', () => {
    const overCapacityRules: ConditionalFormattingConfig[] = [
      ...complianceBandRules,
      {
        column: COMPLIANCE_RATIO_COLUMN,
        operator: Comparator.GreaterThan,
        targetValue: 100,
        colorScheme: 'colorInfo',
      },
    ];

    const vizProps = transformProps(
      createChartProps({
        data: [{ completed: 18, total: 16 }],
        formData: {
          secondaryMetric: 'total',
          conditionalFormatting: overCapacityRules,
        },
      }),
    );

    const { container } = render(<BigNumberVis {...vizProps} />);
    const headerLine = container.querySelector('.header-line');
    expect(headerLine?.textContent).toBe('18/16');
    expect(headerLine).toHaveStyle({ color: supersetTheme.colorInfo });
  });

  test('evaluates rules targeting raw Primary Metric or raw Secondary Metric against their own values', () => {
    const primaryMetricRules: ConditionalFormattingConfig[] = [
      {
        column: 'completed',
        operator: Comparator.LessThan,
        targetValue: 15,
        colorScheme: 'colorError',
      },
      {
        column: 'completed',
        operator: Comparator.GreaterOrEqual,
        targetValue: 15,
        colorScheme: 'colorSuccess',
      },
    ];

    const primaryVizProps = transformProps(
      createChartProps({
        data: [{ completed: 16, total: 100 }],
        formData: {
          secondaryMetric: 'total',
          conditionalFormatting: primaryMetricRules,
        },
      }),
    );
    const { container: primaryContainer } = render(
      <BigNumberVis {...primaryVizProps} />,
    );
    expect(primaryContainer.querySelector('.header-line')).toHaveStyle({
      color: supersetTheme.colorSuccess,
    });

    const secondaryMetricRules: ConditionalFormattingConfig[] = [
      {
        column: 'total',
        operator: Comparator.GreaterOrEqual,
        targetValue: 50,
        colorScheme: 'colorWarning',
      },
      {
        column: 'total',
        operator: Comparator.LessThan,
        targetValue: 50,
        colorScheme: 'colorError',
      },
    ];

    const secondaryVizProps = transformProps(
      createChartProps({
        data: [{ completed: 16, total: 100 }],
        formData: {
          secondaryMetric: 'total',
          conditionalFormatting: secondaryMetricRules,
        },
      }),
    );
    const { container: secondaryContainer } = render(
      <BigNumberVis {...secondaryVizProps} />,
    );
    expect(secondaryContainer.querySelector('.header-line')).toHaveStyle({
      color: supersetTheme.colorWarning,
    });
  });

  test.each([
    [
      'zero denominator (16/0)',
      [{ completed: 16, total: 0 }],
      ['completed', 'total'],
      [GenericDataType.Numeric, GenericDataType.Numeric],
      'completed',
      '16/0',
    ],
    [
      'null secondary metric (16/N/A)',
      [{ completed: 16, total: null }],
      ['completed', 'total'],
      [GenericDataType.Numeric, GenericDataType.Numeric],
      'completed',
      '16/N/A',
    ],
    [
      'null primary metric (N/A/16)',
      [{ completed: null, total: 16 }],
      ['completed', 'total'],
      [GenericDataType.Numeric, GenericDataType.Numeric],
      'completed',
      'N/A/16',
    ],
    [
      'both metrics null (No data)',
      [{ completed: null, total: null }],
      ['completed', 'total'],
      [GenericDataType.Numeric, GenericDataType.Numeric],
      'completed',
      'No data',
    ],
    [
      'empty data ([])',
      [],
      ['completed', 'total'],
      [GenericDataType.Numeric, GenericDataType.Numeric],
      'completed',
      'No data',
    ],
    [
      'non-numeric primary metric (Active/16)',
      [{ status_label: 'Active', total: 16 }],
      ['status_label', 'total'],
      [GenericDataType.String, GenericDataType.Numeric],
      'status_label',
      'Active/16',
    ],
  ])(
    'keeps default theme.colorText without false conditional color for %s',
    (_label, data, colnames, coltypes, metric, expectedText) => {
      const vizProps = transformProps(
        createChartProps({
          data,
          colnames,
          coltypes,
          formData: {
            metric,
            secondaryMetric: 'total',
            conditionalFormatting: complianceBandRules,
          },
        }),
      );

      expect(
        vizProps.colorThresholdValues?.[COMPLIANCE_RATIO_COLUMN],
      ).toBeNull();

      const { container } = render(<BigNumberVis {...vizProps} />);
      const headerLine = container.querySelector('.header-line');
      expect(headerLine?.textContent).toBe(expectedText);
      expect(headerLine).toHaveStyle({ color: supersetTheme.colorText });
    },
  );

  test.each([
    ['Infinity primary metric', Infinity, 20],
    ['Infinity secondary metric', 16, Infinity],
    ['NaN primary metric', Number.NaN, 20],
    ['NaN secondary metric', 16, Number.NaN],
  ])(
    'keeps complianceRatio null and default theme.colorText for %s',
    (_label, completed, total) => {
      const vizProps = transformProps(
        createChartProps({
          data: [{ completed, total }],
          colnames: ['completed', 'total'],
          coltypes: [GenericDataType.Numeric, GenericDataType.Numeric],
          formData: {
            secondaryMetric: 'total',
            conditionalFormatting: complianceBandRules,
          },
        }),
      );

      expect(
        vizProps.colorThresholdValues?.[COMPLIANCE_RATIO_COLUMN],
      ).toBeNull();

      const { container } = render(<BigNumberVis {...vizProps} />);
      expect(container.querySelector('.header-line')).toHaveStyle({
        color: supersetTheme.colorText,
      });
    },
  );

  test.each([
    ['epoch-ms number', Date.UTC(2024, 0, 15)],
    ['ISO date string', '2024-01-15'],
  ])(
    'treats GenericDataType.Temporal primary metric (%s) as non-numeric for complianceRatio and keeps default theme.colorText',
    (_label, temporalValue) => {
      const vizProps = transformProps(
        createChartProps({
          data: [{ latest_date: temporalValue, total: 16 }],
          colnames: ['latest_date', 'total'],
          coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
          formData: {
            metric: 'latest_date',
            secondaryMetric: 'total',
            timeFormat: '%Y-%m-%d',
            yAxisFormat: ',d',
            conditionalFormatting: complianceBandRules,
          },
        }),
      );

      expect(vizProps.colorThresholdValues?.latest_date).toBeNull();
      expect(
        vizProps.colorThresholdValues?.[COMPLIANCE_RATIO_COLUMN],
      ).toBeNull();

      const { container } = render(<BigNumberVis {...vizProps} />);
      const headerLine = container.querySelector('.header-line');
      expect(headerLine?.textContent).toBe('2024-01-15/16');
      expect(headerLine).toHaveStyle({ color: supersetTheme.colorText });
    },
  );

  test.each([
    [
      'Numeric + Temporal (epoch-ms)',
      'latest_date',
      Date.UTC(2024, 0, 15),
      GenericDataType.Temporal,
      '16/2024-01-15',
    ],
    [
      'Numeric + String',
      'status_label',
      'Active',
      GenericDataType.String,
      '16/Active',
    ],
  ])(
    'keeps complianceRatio null, formats primary as number, and preserves theme.colorText for %s',
    (_label, secondaryKey, secondaryValue, secondaryColType, expectedText) => {
      const vizProps = transformProps(
        createChartProps({
          data: [{ completed: 16, [secondaryKey]: secondaryValue }],
          colnames: ['completed', secondaryKey],
          coltypes: [GenericDataType.Numeric, secondaryColType],
          formData: {
            metric: 'completed',
            secondaryMetric: secondaryKey,
            timeFormat: '%Y-%m-%d',
            yAxisFormat: ',d',
            conditionalFormatting: complianceBandRules,
          },
        }),
      );

      expect(vizProps.colorThresholdValues).toEqual({
        completed: 16,
        [secondaryKey]: null,
        [COMPLIANCE_RATIO_COLUMN]: null,
      });

      const { container } = render(<BigNumberVis {...vizProps} />);
      const headerLine = container.querySelector('.header-line');
      expect(headerLine?.textContent).toBe(expectedText);
      expect(headerLine).toHaveStyle({ color: supersetTheme.colorText });
    },
  );

  test('applies forceTimestampFormatting only to primary metric and keeps numeric secondary metric unformatted as timestamp', () => {
    const greenRatioRule: ConditionalFormattingConfig[] = [
      {
        column: COMPLIANCE_RATIO_COLUMN,
        operator: Comparator.GreaterOrEqual,
        targetValue: 90,
        colorScheme: 'colorSuccess',
      },
    ];

    const vizProps = transformProps(
      createChartProps({
        data: [{ epoch_ts: Date.UTC(2024, 0, 15), total: 16 }],
        colnames: ['epoch_ts', 'total'],
        coltypes: [GenericDataType.Numeric, GenericDataType.Numeric],
        formData: {
          metric: 'epoch_ts',
          secondaryMetric: 'total',
          forceTimestampFormatting: true,
          timeFormat: '%Y-%m-%d',
          yAxisFormat: ',d',
          conditionalFormatting: greenRatioRule,
        },
      }),
    );

    expect(vizProps.colorThresholdValues).toEqual({
      epoch_ts: null,
      total: 16,
      [COMPLIANCE_RATIO_COLUMN]: null,
    });

    const { container } = render(<BigNumberVis {...vizProps} />);
    const headerLine = container.querySelector('.header-line');
    expect(headerLine?.textContent).toBe('2024-01-15/16');
    expect(headerLine).toHaveStyle({ color: supersetTheme.colorText });
  });

  test('does not overwrite primary null in colorThresholdValues when metric and secondaryMetric share the same key under forceTimestampFormatting', () => {
    const vizProps = transformProps(
      createChartProps({
        data: [{ epoch_ts: Date.UTC(2024, 0, 15) }],
        colnames: ['epoch_ts'],
        coltypes: [GenericDataType.Numeric],
        formData: {
          metric: 'epoch_ts',
          secondaryMetric: 'epoch_ts',
          forceTimestampFormatting: true,
          timeFormat: '%Y-%m-%d',
          yAxisFormat: ',d',
        },
      }),
    );

    expect(vizProps.colorThresholdValues?.epoch_ts).toBeNull();
    expect(vizProps.colorThresholdValues?.[COMPLIANCE_RATIO_COLUMN]).toBeNull();
  });

  test('preserves matched color across multiple rules in single-metric mode and ignores stale __ratio__ rules', () => {
    const singleMetricRules: ConditionalFormattingConfig[] = [
      {
        column: 'completed',
        operator: Comparator.GreaterOrEqual,
        targetValue: 10,
        colorScheme: 'colorSuccess',
      },
      {
        column: 'completed',
        operator: Comparator.LessThan,
        targetValue: 10,
        colorScheme: 'colorError',
      },
    ];

    const singleVizProps = transformProps(
      createChartProps({
        data: [{ completed: 16 }],
        formData: {
          conditionalFormatting: singleMetricRules,
        },
      }),
    );

    expect(singleVizProps.colorThresholdValues).toBeUndefined();

    const { container: singleContainer } = render(
      <BigNumberVis {...singleVizProps} />,
    );
    expect(singleContainer.querySelector('.header-line')).toHaveStyle({
      color: supersetTheme.colorSuccess,
    });

    const staleRatioVizProps = transformProps(
      createChartProps({
        data: [{ completed: 100 }],
        formData: {
          conditionalFormatting: complianceBandRules,
        },
      }),
    );

    expect(staleRatioVizProps.colorThresholdValues).toBeUndefined();

    const { container: staleContainer } = render(
      <BigNumberVis {...staleRatioVizProps} />,
    );
    expect(staleContainer.querySelector('.header-line')).toHaveStyle({
      color: supersetTheme.colorText,
    });
  });

  test('preserves existing single-metric conditional formatting when saved rule column no longer matches current metric label', () => {
    const renamedAdhocRule: ConditionalFormattingConfig[] = [
      {
        column: 'Old Adhoc Label',
        operator: Comparator.GreaterOrEqual,
        targetValue: 10,
        colorScheme: 'colorSuccess',
      },
    ];

    const vizProps = transformProps(
      createChartProps({
        data: [{ completed: 16 }],
        formData: {
          metric: 'completed',
          conditionalFormatting: renamedAdhocRule,
        },
      }),
    );

    expect(vizProps.colorThresholdValues).toBeUndefined();

    const { container } = render(<BigNumberVis {...vizProps} />);
    expect(container.querySelector('.header-line')).toHaveStyle({
      color: supersetTheme.colorSuccess,
    });
  });

  test.each<[string, AdhocMetricSimple | AdhocMetricSQL, string]>([
    [
      'AdhocMetricSimple',
      {
        expressionType: 'SIMPLE',
        column: { column_name: 'total' },
        aggregate: 'SUM',
        label: 'SUM(total)',
      },
      'SUM(total)',
    ],
    [
      'AdhocMetricSQL',
      {
        expressionType: 'SQL',
        sqlExpression: 'SUM(total)',
        label: 'Total SQL',
        hasCustomLabel: true,
      },
      'Total SQL',
    ],
  ])(
    'supports %s as secondaryMetric across buildQuery, transformProps, rendering, and colorThresholdValues',
    (_kind, secondaryMetric, metricKey) => {
      const queryContext = buildQuery({
        datasource: '1__table',
        viz_type: VizType.BigNumberTotal,
        metric: 'completed',
        secondary_metric: secondaryMetric,
      });
      expect(queryContext.queries).toHaveLength(1);
      expect(queryContext.queries[0].metrics).toEqual([
        'completed',
        secondaryMetric,
      ]);

      const vizProps = transformProps(
        createChartProps({
          data: [{ completed: 16, [metricKey]: 20 }],
          colnames: ['completed', metricKey],
          coltypes: [GenericDataType.Numeric, GenericDataType.Numeric],
          formData: {
            metric: 'completed',
            secondaryMetric,
            conditionalFormatting: complianceBandRules,
          },
          rawFormData: { show_metric_name: true },
          verboseMap: { completed: 'Completed' },
        }),
      );

      expect(vizProps.colorThresholdValues).toEqual({
        completed: 16,
        [metricKey]: 20,
        [COMPLIANCE_RATIO_COLUMN]: 80,
      });

      const { container } = render(<BigNumberVis {...vizProps} />);
      const headerLine = container.querySelector('.header-line');
      expect(headerLine?.textContent).toBe('16/20');
      expect(headerLine).toHaveStyle({ color: supersetTheme.colorWarning });
      expect(container.querySelector('.metric-name')?.textContent).toBe(
        `Completed/${metricKey}`,
      );
    },
  );

  test('drops conditional formatting rules targeting a cleared secondary metric when it matches another datasource metric or query column', () => {
    const clearedSecondaryRule: ConditionalFormattingConfig[] = [
      {
        column: 'total',
        operator: Comparator.LessThan,
        targetValue: 50,
        colorScheme: 'colorError',
      },
    ];

    const fromDatasourceMetrics = transformProps(
      createChartProps({
        data: [{ completed: 16 }],
        metrics: [{ metric_name: 'total' } as Metric],
        formData: {
          metric: 'completed',
          secondaryMetric: undefined,
          conditionalFormatting: clearedSecondaryRule,
        },
      }),
    );
    expect(fromDatasourceMetrics.colorThresholdFormatters).toHaveLength(0);
    const { container: datasourceContainer } = render(
      <BigNumberVis {...fromDatasourceMetrics} />,
    );
    expect(datasourceContainer.querySelector('.header-line')).toHaveStyle({
      color: supersetTheme.colorText,
    });

    const fromStaleQueryData = transformProps(
      createChartProps({
        data: [{ completed: 16, total: 100 }],
        formData: {
          metric: 'completed',
          secondaryMetric: undefined,
          conditionalFormatting: clearedSecondaryRule,
        },
      }),
    );
    expect(fromStaleQueryData.colorThresholdFormatters).toHaveLength(0);
    const { container: staleDataContainer } = render(
      <BigNumberVis {...fromStaleQueryData} />,
    );
    expect(staleDataContainer.querySelector('.header-line')).toHaveStyle({
      color: supersetTheme.colorText,
    });
  });

  test('avoids floating-point underflow at exact percentage boundaries (29/100 matches >= 29)', () => {
    const boundaryRule: ConditionalFormattingConfig[] = [
      {
        column: COMPLIANCE_RATIO_COLUMN,
        operator: Comparator.GreaterOrEqual,
        targetValue: 29,
        colorScheme: 'colorSuccess',
      },
    ];

    const vizProps = transformProps(
      createChartProps({
        data: [{ completed: 29, total: 100 }],
        formData: {
          metric: 'completed',
          secondaryMetric: 'total',
          conditionalFormatting: boundaryRule,
        },
      }),
    );

    expect(vizProps.colorThresholdValues?.[COMPLIANCE_RATIO_COLUMN]).toBe(29);

    const { container } = render(<BigNumberVis {...vizProps} />);
    expect(container.querySelector('.header-line')).toHaveStyle({
      color: supersetTheme.colorSuccess,
    });
  });

  test('preserves rules for a real metric literally named __ratio__ in single-metric and dual-metric modes', () => {
    const singleRule: ConditionalFormattingConfig[] = [
      {
        column: COMPLIANCE_RATIO_COLUMN,
        operator: Comparator.LessThan,
        targetValue: 20,
        colorScheme: 'colorError',
      },
    ];

    const singleVizProps = transformProps(
      createChartProps({
        data: [{ [COMPLIANCE_RATIO_COLUMN]: 10 }],
        formData: {
          metric: COMPLIANCE_RATIO_COLUMN,
          conditionalFormatting: singleRule,
        },
      }),
    );
    expect(singleVizProps.colorThresholdFormatters).toHaveLength(1);
    const { container: singleContainer } = render(
      <BigNumberVis {...singleVizProps} />,
    );
    expect(singleContainer.querySelector('.header-line')).toHaveStyle({
      color: supersetTheme.colorError,
    });

    const dualRule: ConditionalFormattingConfig[] = [
      {
        column: COMPLIANCE_RATIO_COLUMN,
        operator: Comparator.GreaterOrEqual,
        targetValue: 10,
        colorScheme: 'colorSuccess',
      },
    ];

    const dualVizProps = transformProps(
      createChartProps({
        data: [{ [COMPLIANCE_RATIO_COLUMN]: 15, total: 200 }],
        formData: {
          metric: COMPLIANCE_RATIO_COLUMN,
          secondaryMetric: 'total',
          conditionalFormatting: dualRule,
        },
      }),
    );
    expect(dualVizProps.colorThresholdValues?.[COMPLIANCE_RATIO_COLUMN]).toBe(
      15,
    );
    const { container: dualContainer } = render(
      <BigNumberVis {...dualVizProps} />,
    );
    expect(dualContainer.querySelector('.header-line')).toHaveStyle({
      color: supersetTheme.colorSuccess,
    });
  });
});
