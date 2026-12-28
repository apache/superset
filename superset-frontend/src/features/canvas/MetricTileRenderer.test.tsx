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
import type { PlacementData } from './echarts/chartData';
import {
  getNumberFormatter,
  getNumberFormatterRegistry,
} from '@superset-ui/core';
import type { CanvasRendererProps } from 'src/core/canvas/types';
import { render, screen } from 'spec/helpers/testing-library';
import { formatMetric, MetricTileRenderer, NO_VALUE } from './dataRenderers';

const mockRows = {
  rows: [] as Record<string, unknown>[],
  fields: undefined as PlacementData['fields'],
  loading: false,
  error: undefined as string | undefined,
};

jest.mock('./useWidgetRows', () => ({
  ...jest.requireActual('./useWidgetRows'),
  useWidgetRows: () => ({ ...mockRows, retry: jest.fn() }),
}));

const tile = (props: Record<string, unknown> = {}, title?: string) =>
  ({
    canvasId: 7,
    nodeId: 'kpi',
    widgetType: 'metric-tile',
    props: { dataBinding: { metrics: ['revenue'] }, ...props },
    title,
    filters: [],
    crossFilters: [],
    refreshKey: 0,
  }) as unknown as CanvasRendererProps;

beforeEach(() =>
  Object.assign(mockRows, {
    rows: [],
    fields: undefined,
    loading: false,
    error: undefined,
  }),
);

test('a metric is shortened, with the full figure kept for its tooltip', () => {
  expect(formatMetric(1234567)).toEqual({ short: '1.23M', full: '1,234,567' });
  expect(formatMetric(1234.5, 2)).toEqual({
    short: '1,234.50',
    full: '1,234.50',
  });
});

test('a missing metric reads as a dash, not "null"', () => {
  expect(formatMetric(null).short).toBe(NO_VALUE);
  expect(formatMetric(undefined).short).toBe(NO_VALUE);
});

test('a titled tile shows its value once and no second label', () => {
  mockRows.rows = [{ revenue: 1234567 }];
  render(<MetricTileRenderer {...tile({ label: 'Revenue' }, 'Revenue')} />, {
    useRedux: true,
  });

  expect(screen.getByText('1.23M')).toBeInTheDocument();
  expect(screen.queryByText('Revenue')).not.toBeInTheDocument();
});

test('an untitled tile names its value below it', () => {
  mockRows.rows = [{ revenue: 10 }];
  render(<MetricTileRenderer {...tile({ label: 'Revenue' })} />, {
    useRedux: true,
  });

  expect(screen.getByText('Revenue')).toBeInTheDocument();
});

test('a null metric shows a dash', () => {
  mockRows.rows = [{ revenue: null }];
  render(<MetricTileRenderer {...tile({}, 'Revenue')} />, { useRedux: true });

  expect(screen.getByText(NO_VALUE)).toBeInTheDocument();
});

test('a null metric shows its dash bare, without prefix or suffix', () => {
  mockRows.rows = [{ revenue: null }];
  render(
    <MetricTileRenderer {...tile({ prefix: '$', suffix: '%' }, 'Revenue')} />,
    { useRedux: true },
  );

  expect(screen.getByTestId('canvas-metric-value')).toHaveTextContent(
    new RegExp(`^${NO_VALUE}$`),
  );
});

test('a loading tile shows a placeholder', () => {
  mockRows.loading = true;
  render(<MetricTileRenderer {...tile({}, 'Revenue')} />, { useRedux: true });

  expect(screen.getByTestId('canvas-widget-loading')).toBeInTheDocument();
});

test('a prefix and suffix sit flush against the value', () => {
  mockRows.rows = [{ revenue: 10000000 }];
  render(
    <MetricTileRenderer {...tile({ prefix: '$', suffix: '+' }, 'Revenue')} />,
    { useRedux: true },
  );

  expect(screen.getByText('$10M+')).toBeInTheDocument();
});

test.each([{ prefix: '$' }, { suffix: ' USD' }])(
  'legacy affixes never double inherited currency: %p',
  affix => {
    mockRows.rows = [{ revenue: 1200000 }];
    mockRows.fields = {
      revenue: {
        role: 'metric',
        d3format: '$,.3s',
        currency: { symbol: 'USD' },
      },
    };
    render(<MetricTileRenderer {...tile(affix)} />, { useRedux: true });
    expect(screen.getByTestId('canvas-metric-value')).toHaveTextContent(
      `${affix.prefix ?? ''}1.2M${affix.suffix ?? ''}`,
    );
  },
);

test('a tile inherits saved formats and reacts to metadata replacement', () => {
  mockRows.rows = [{ revenue: 10032628.85 }];
  mockRows.fields = {
    revenue: {
      role: 'metric',
      d3format: ',.2f',
      currency: { symbol: 'USD', symbolPosition: 'prefix' },
    },
  };
  const { rerender } = render(<MetricTileRenderer {...tile()} />, {
    useRedux: true,
  });
  expect(screen.getByTestId('canvas-metric-value')).toHaveTextContent(
    '$ 10,032,628.85',
  );
  mockRows.fields = undefined;
  rerender(<MetricTileRenderer {...tile()} />);
  expect(screen.getByTestId('canvas-metric-value')).toHaveTextContent('10M');
});

test('a migrated tile preserves legacy formatting despite saved formats', () => {
  mockRows.rows = [{ revenue: 1200000 }];
  mockRows.fields = {
    revenue: { role: 'metric', d3format: ',.2f', currency: { symbol: 'USD' } },
  };
  render(
    <MetricTileRenderer
      {...tile({ inheritMetricFormats: false, prefix: '$' })}
    />,
    { useRedux: true },
  );
  expect(screen.getByTestId('canvas-metric-value')).toHaveTextContent('$1.2M');
});

test.each(['$,.f', '$f', 'USD', 'EUR', 'GBP', ' USD', '.1%'])(
  'any legacy affix suppresses the entire inherited format %s',
  d3format => {
    mockRows.rows = [{ revenue: 1200000 }];
    mockRows.fields = {
      revenue: { role: 'metric', d3format, currency: { symbol: 'EUR' } },
    };
    render(<MetricTileRenderer {...tile({ suffix: ' USD' })} />, {
      useRedux: true,
    });
    expect(screen.getByTestId('canvas-metric-value')).toHaveTextContent(
      '1.2M USD',
    );
  },
);

test('a percent affix never doubles an inherited percentage', () => {
  mockRows.rows = [{ revenue: 0.123 }];
  mockRows.fields = { revenue: { role: 'metric', d3format: '.1%' } };
  render(<MetricTileRenderer {...tile({ suffix: '%' })} />, { useRedux: true });
  expect(screen.getByTestId('canvas-metric-value')).toHaveTextContent(
    /^0.123%$/,
  );
});

test('an unupgraded old-version payload never enables inheritance', () => {
  mockRows.rows = [{ revenue: 1200000 }];
  mockRows.fields = {
    revenue: { role: 'metric', currency: { symbol: 'USD' } },
  };
  render(<MetricTileRenderer {...tile()} schemaVersion={1} />, {
    useRedux: true,
  });
  expect(screen.getByTestId('canvas-metric-value')).toHaveTextContent(/^1.2M$/);
});

test.each(['USD', 'EUR', 'GBP', ' USD', '€', '£'])(
  'currency text affix %s suppresses inherited number and currency formats',
  prefix => {
    mockRows.rows = [{ revenue: 1200000 }];
    mockRows.fields = {
      revenue: {
        role: 'metric',
        d3format: ',.2f',
        currency: { symbol: 'USD' },
      },
    };
    render(<MetricTileRenderer {...tile({ prefix })} />, { useRedux: true });
    expect(screen.getByTestId('canvas-metric-value').textContent).toBe(
      `${prefix}1.2M`,
    );
  },
);

test.each([true, false])(
  'explicit compact formatting works with inheritance %s',
  inheritMetricFormats => {
    mockRows.rows = [{ revenue: 10032628.85 }];
    render(
      <MetricTileRenderer
        {...tile({
          dataBinding: {
            metrics: [
              {
                expressionType: 'SQL',
                sqlExpression: 'SUM(amount)',
                label: 'revenue',
              },
            ],
          },
          inheritMetricFormats,
          numberFormat: '$.2s',
          decimals: 2,
        })}
      />,
      { useRedux: true },
    );
    expect(screen.getByTestId('canvas-metric-value')).toHaveTextContent('$10M');
  },
);

test('explicit currency wins over saved currency', () => {
  mockRows.rows = [{ revenue: 1200000 }];
  mockRows.fields = {
    revenue: { role: 'metric', d3format: ',.2f', currency: { symbol: 'EUR' } },
  };
  render(
    <MetricTileRenderer
      {...tile({
        numberFormat: '.2s',
        currencyFormat: { symbol: 'USD', symbolPosition: 'prefix' },
      })}
    />,
    { useRedux: true },
  );
  expect(screen.getByTestId('canvas-metric-value')).toHaveTextContent('$ 1.2M');
});

test.each([
  ['$,.f', '$,.4f'],
  ['$f', '$,d'],
])(
  'explicit registered alias %s retains its real formatter semantics',
  (alias, canonical) => {
    const registry = getNumberFormatterRegistry();
    const previous = registry.has(alias) ? registry.get(alias) : undefined;
    registry.registerValue(alias, getNumberFormatter(canonical));
    try {
      mockRows.rows = [{ revenue: 1200000 }];
      render(<MetricTileRenderer {...tile({ numberFormat: alias })} />, {
        useRedux: true,
      });
      expect(screen.getByTestId('canvas-metric-value').textContent).toBe(
        getNumberFormatter(canonical)(1200000),
      );
    } finally {
      registry.remove(alias);
      if (previous) registry.registerValue(alias, previous);
    }
  },
);
