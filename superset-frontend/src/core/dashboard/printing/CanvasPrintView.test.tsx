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

import { useEffect as mockUseEffect } from 'react';
import * as echarts from 'echarts/core';
import { act, render, screen, waitFor } from 'spec/helpers/testing-library';
import DashboardProvider from '../DashboardProvider';
import { fetchQueryData } from '../chartData';
import { captureCanvasSnapshot } from './captureCanvasSnapshot';
import type { CanvasSnapshot, PrintSettings } from './types';
import { PRINT_CONTRACT_VERSION } from './types';
import CanvasPrintView from './CanvasPrintView';
import { transformPrintLayout } from './transformPrintLayout';

jest.mock('../chartData', () => ({
  __esModule: true,
  fetchQueryData: jest.fn(),
}));

let mockMarkdownReady = true;
let mockCompleteMarkdown: (() => void) | undefined;
jest.mock('@superset-ui/core/components/SafeMarkdown/SafeMarkdown', () => ({
  SafeMarkdown: function MockMarkdown({
    source,
    onReady,
  }: {
    source: string;
    onReady?: () => void;
  }) {
    mockUseEffect(() => {
      mockCompleteMarkdown = onReady;
      if (mockMarkdownReady) onReady?.();
    }, [onReady]);
    return mockMarkdownReady ? source : null;
  },
}));

jest.mock('echarts/core', () => ({
  __esModule: true,
  use: jest.fn(),
  init: jest.fn(() => {
    const handlers = new Map<string, () => void>();
    return {
      on: jest.fn((event: string, handler: () => void) =>
        handlers.set(event, handler),
      ),
      resize: jest.fn(),
      setOption: jest.fn(() => handlers.get('finished')?.()),
      dispose: jest.fn(),
    };
  }),
}));

const mockFetchQueryData = jest.mocked(fetchQueryData);
const provider = DashboardProvider.getInstance();

const SETTINGS: PrintSettings = {
  paper: { widthMm: 254, heightMm: 254 },
  orientation: 'portrait',
  marginsMm: { top: 0, right: 0, bottom: 0, left: 0 },
};

function createSnapshot(
  type: string,
  props: Record<string, unknown> = {},
): CanvasSnapshot {
  return {
    version: PRINT_CONTRACT_VERSION,
    rootId: 'root',
    nodes: {
      root: {
        id: 'root',
        type: 'grid',
        layout: { columns: 24, gap: 16 },
        children: ['widget'],
      },
      widget: { id: 'widget', type, props },
    },
    filters: [],
  };
}

function renderSnapshot(snapshot: CanvasSnapshot) {
  const layout = transformPrintLayout(snapshot, SETTINGS);
  return render(<CanvasPrintView snapshot={snapshot} layout={layout} />);
}

beforeEach(() => {
  mockMarkdownReady = true;
  mockFetchQueryData.mockReset();
  provider.reset();
});

test('does not report ready while the Markdown renderer is still loading', async () => {
  mockMarkdownReady = false;
  renderSnapshot(createSnapshot('markdown', { content: 'Delayed content' }));
  expect(
    document.querySelector('[data-print-status="ready"]'),
  ).not.toBeInTheDocument();
  act(() => {
    mockMarkdownReady = true;
    mockCompleteMarkdown?.();
  });
  await waitFor(() =>
    expect(
      document.querySelector('[data-print-status="ready"]'),
    ).toBeInTheDocument(),
  );
});

test('renders Markdown from the detached snapshot and reports readiness', async () => {
  const snapshot = createSnapshot('markdown', {
    content: '## Snapshot content',
  });
  renderSnapshot(snapshot);

  expect(await screen.findByText('## Snapshot content')).toBeInTheDocument();
  await waitFor(() => {
    expect(
      document.querySelector('[data-print-status="ready"]'),
    ).toBeInTheDocument();
  });
});

test('applies margins to every page instead of padding only the document', () => {
  const settings = {
    ...SETTINGS,
    marginsMm: { top: 25.4, right: 12.7, bottom: 25.4, left: 12.7 },
  };
  const snapshot = createSnapshot('markdown', { content: 'Content' });
  const layout = transformPrintLayout(snapshot, settings);
  const { container } = render(
    <CanvasPrintView snapshot={snapshot} layout={layout} />,
  );
  const css = container.querySelector('style')?.textContent;
  expect(css).toMatch(/@page\s*\{[^}]*margin: 96px 48px 96px 48px;/);
  expect(css).toContain(`width: ${layout.area.contentWidthPx}px`);
  expect(css).toMatch(/\.canvas-print-document\s*\{[^}]*padding: 0;/);
  expect(css).toContain('table-layout: fixed');
});

test('renders a successful empty table as semantic HTML', async () => {
  mockFetchQueryData.mockResolvedValue({
    columns: ['account'],
    rows: [],
  });
  const snapshot = createSnapshot('ag-grid-table', {
    dataBinding: { datasetId: 7 },
  });
  renderSnapshot(snapshot);

  expect(await screen.findByText('No rows returned.')).toBeInTheDocument();
  await waitFor(() => {
    expect(
      document.querySelector('[data-print-status="ready"]'),
    ).toBeInTheDocument();
  });
  expect(document.querySelector('table thead')).toBeInTheDocument();
});

test('prints balloons as labelled static SVG rather than an unsupported widget', async () => {
  mockFetchQueryData.mockResolvedValue({
    columns: ['region', 'count'],
    rows: [{ region: 'West', count: 12 }],
  });
  const { container } = renderSnapshot(
    createSnapshot('balloons', {
      dataBinding: { datasetId: 7, dimensions: ['region'], metrics: ['count'] },
    }),
  );
  expect(
    await screen.findByRole('img', { name: 'West: 12' }),
  ).toBeInTheDocument();
  expect(container.querySelector('ellipse')).toBeInTheDocument();
  await waitFor(() =>
    expect(
      container.querySelector('[data-print-status="ready"]'),
    ).toBeInTheDocument(),
  );
});

test('prints filter selections as text without live dropdown controls', async () => {
  const snapshot = createSnapshot('filter.select', {
    column: 'region',
    datasetId: 7,
  });
  snapshot.filters = [
    {
      sourceNodeId: 'widget',
      sourceType: 'filter.select',
      selection: ['West'],
      resolved: {
        column: 'region',
        operator: 'EQUALS',
        value: 'West',
        datasource: 7,
      },
    },
  ];
  const { container } = renderSnapshot(snapshot);
  expect(container.querySelector('.canvas-print-filter')).toHaveTextContent(
    'region: ["West"]',
  );
  expect(screen.queryByRole('combobox')).not.toBeInTheDocument();
  await waitFor(() =>
    expect(
      container.querySelector('[data-print-status="ready"]'),
    ).toBeInTheDocument(),
  );
});

test('a chart rendering exception fails the print document instead of waiting forever', async () => {
  jest.mocked(echarts.init).mockImplementationOnce(
    () =>
      ({
        on: jest.fn(),
        resize: jest.fn(),
        dispose: jest.fn(),
        setOption: () => {
          throw new Error('Missing chart axis');
        },
      }) as unknown as ReturnType<typeof echarts.init>,
  );
  mockFetchQueryData.mockResolvedValue({
    columns: ['count'],
    rows: [{ count: 1 }],
  });
  const { container } = renderSnapshot(
    createSnapshot('echarts', {
      dataBinding: { datasetId: 7, metrics: ['count'] },
      chartType: 'bar',
    }),
  );
  expect(await screen.findByRole('alert')).toHaveTextContent(
    'Missing chart axis',
  );
  await waitFor(() =>
    expect(
      container.querySelector('[data-print-status="failed"]'),
    ).toBeInTheDocument(),
  );
});

test('renders all returned table rows in semantic HTML for pagination', async () => {
  const rows = Array.from({ length: 100 }, (_, index) => ({
    account: `account-${index + 1}`,
  }));
  mockFetchQueryData.mockResolvedValue({
    columns: ['account'],
    rows,
  });
  renderSnapshot(
    createSnapshot('ag-grid-table', {
      dataBinding: { datasetId: 7 },
    }),
  );

  await waitFor(() => {
    expect(document.querySelectorAll('tbody tr')).toHaveLength(100);
  });
});

test('uses the captured filter values when fetching widget data', async () => {
  mockFetchQueryData.mockResolvedValue({
    columns: ['account'],
    rows: [{ account: 'north' }],
  });
  const snapshot = createSnapshot('ag-grid-table', {
    dataBinding: { datasetId: 7 },
  });
  snapshot.nodes.root.children = ['filter', 'widget'];
  snapshot.nodes.filter = {
    id: 'filter',
    type: 'filter.select',
    props: { scope: { targets: ['widget'] } },
  };
  snapshot.filters.push({
    sourceNodeId: 'filter',
    sourceType: 'filter.select',
    selection: 'north',
    resolved: {
      column: 'region',
      operator: 'EQUALS',
      value: 'north',
      datasource: 7,
    },
  });

  renderSnapshot(snapshot);

  await screen.findByRole('cell', { name: 'north' });
  expect(mockFetchQueryData).toHaveBeenCalledWith(
    expect.objectContaining({
      datasetId: 7,
      filters: [
        {
          expressionType: 'SIMPLE',
          subject: 'region',
          clause: 'WHERE',
          operator: '==',
          comparator: 'north',
        },
      ],
    }),
  );
});

test('waits for the chart renderer to finish before reporting ready', async () => {
  mockFetchQueryData.mockResolvedValue({
    columns: ['revenue'],
    rows: [{ revenue: 10 }],
  });
  const snapshot = createSnapshot('echarts', {
    dataBinding: { datasetId: 7, metrics: ['revenue'] },
    echartsOptions: {
      series: [
        {
          type: 'bar',
          data: { $bind: { source: 'metric', alias: 'revenue' } },
        },
      ],
    },
  });
  renderSnapshot(snapshot);

  await waitFor(() => {
    expect(
      document.querySelector('[data-print-status="ready"]'),
    ).toBeInTheDocument();
  });
});

test('shows failed query state and prevents the document from reporting ready', async () => {
  mockFetchQueryData.mockRejectedValue(new Error('Query was denied'));
  const snapshot = createSnapshot('ag-grid-table', {
    dataBinding: { datasetId: 7 },
  });
  renderSnapshot(snapshot);

  expect(await screen.findByRole('alert')).toHaveTextContent(
    'Query was denied',
  );
  await waitFor(() => {
    expect(
      document.querySelector('[data-print-status="failed"]'),
    ).toBeInTheDocument();
  });
});

test('rendering does not modify the active Canvas provider', () => {
  const rootId = provider.getRoot().id;
  const widgetId = provider.addWidget(rootId, 0, {
    type: 'markdown',
    props: { content: 'Provider remains untouched.' },
  });
  const snapshot = captureCanvasSnapshot(provider);
  const revision = provider.getRevision();

  renderSnapshot(snapshot);

  expect(provider.getRevision()).toBe(revision);
  expect(provider.getNode(widgetId)?.props?.content).toBe(
    'Provider remains untouched.',
  );
});

test('identifies unsupported widget types instead of omitting them', async () => {
  renderSnapshot(createSnapshot('extension.unknown'));

  expect(await screen.findByRole('alert')).toHaveTextContent(
    'Unsupported widget type: extension.unknown',
  );
  await waitFor(() => {
    expect(
      document.querySelector('[data-print-status="failed"]'),
    ).toBeInTheDocument();
  });
});
