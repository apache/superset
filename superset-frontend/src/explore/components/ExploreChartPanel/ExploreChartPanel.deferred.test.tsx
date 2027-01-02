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
import { useState } from 'react';
import { flushSync } from 'react-dom';
import { VizType } from '@superset-ui/core';
import {
  act,
  createStore,
  render,
  screen,
  userEvent,
  waitFor,
} from 'spec/helpers/testing-library';
import reducerIndex from 'spec/helpers/reducerIndex';
import ExploreChartPanel, { ExploreChartPanelProps } from './index';

// A chart whose redraw for a given title can be held back, the way a slow
// plugin render would be: rendering a held title suspends until released.
const mockHeldTitles = new Map<
  string,
  { promise: Promise<void>; release: () => void }
>();
const holdChartRender = (title: string) => {
  let resolve = () => {};
  const promise = new Promise<void>(done => {
    resolve = done;
  });
  const release = () => {
    mockHeldTitles.delete(title);
    resolve();
  };
  mockHeldTitles.set(title, { promise, release });
  return release;
};
const mockChartRenders: {
  title: string;
  triggerQuery?: boolean;
  chartStatus?: string;
}[] = [];

// Memoized like the connect()ed ChartContainer it stands in for.
jest.mock('src/components/Chart/ChartContainer', () => ({
  __esModule: true,
  default: jest
    .requireActual('react')
    .memo(
      ({
        formData,
        triggerQuery,
        chartStatus,
      }: {
        formData: { x_axis_title?: string };
        triggerQuery?: boolean;
        chartStatus?: string;
      }) => {
        const title = formData.x_axis_title ?? '';
        const held = mockHeldTitles.get(title);
        if (held) {
          throw held.promise;
        }
        mockChartRenders.push({ title, triggerQuery, chartStatus });
        return <section aria-label="chart">{title}</section>;
      },
    ),
}));
jest.mock('./useResizeDetectorByObserver', () => {
  const panelSize = { ref: { current: null }, width: 800, height: 400 };
  return { __esModule: true, default: () => panelSize };
});

const datasource = {
  type: 'table',
  columns: [],
  metrics: [],
  verbose_map: {},
} as unknown as ExploreChartPanelProps['datasource'];
const actions = {
  setForceQuery: jest.fn(),
  postChartFormData: jest.fn(),
  updateQueryFormData: jest.fn(),
  setControlValue: jest.fn(),
};

// Held by the store, so they keep their identity across renders.
const latestQueryFormData = { viz_type: VizType.Table, datasource: '1__table' };
const queriesResponse: never[] = [];

type ExploreState = {
  title: string;
  triggerQuery?: boolean;
  chartStatus?: string;
};
let setExploreState: (state: ExploreState) => void = () => {};

// Stands in for Explore: a control whose value feeds the chart's form data,
// and the store's flag that asks the chart to run its query.
const ExploreWithTitleControl = () => {
  const [state, setState] = useState<ExploreState>({ title: 'Before' });
  setExploreState = setState;
  const formData = {
    viz_type: VizType.Table,
    datasource: '1__table',
    x_axis_title: state.title,
  };
  const chart = {
    id: 1,
    chartStatus: state.chartStatus ?? 'rendered',
    latestQueryFormData,
    queriesResponse,
    triggerQuery: state.triggerQuery ?? false,
  } as unknown as ExploreChartPanelProps['chart'];
  return (
    <>
      <input
        aria-label="X axis title"
        value={state.title}
        onChange={event => setState({ title: event.target.value })}
      />
      <ExploreChartPanel
        can_overwrite={false}
        can_download={false}
        containerId="deferred-test"
        isStarred={false}
        vizType={VizType.Table}
        sliceName="Deferred chart"
        datasource={datasource}
        form_data={formData}
        chart={chart}
        actions={actions}
        // Explore rebuilds this callback along with its form data.
        onQuery={() => {}}
      />
    </>
  );
};

const renderExplore = () =>
  render(<ExploreWithTitleControl />, {
    store: createStore({}, reducerIndex),
  });

// Lets the tests watch React schedule work outside act(). The updates are
// flushed synchronously, as a click or keystroke is, and a transition then
// renders in a later task.
const withoutAct = async (run: () => Promise<void>) => {
  const env = globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean };
  const previous = env.IS_REACT_ACT_ENVIRONMENT;
  env.IS_REACT_ACT_ENVIRONMENT = false;
  try {
    await run();
  } finally {
    env.IS_REACT_ACT_ENVIRONMENT = previous;
  }
};

afterEach(() => {
  mockHeldTitles.forEach(held => held.release());
  mockChartRenders.length = 0;
});

test('the control commits while the chart still renders, and the chart is marked busy', async () => {
  renderExplore();
  const panelBody = screen.getByTestId('explore-chart-panel-body');
  expect(screen.getByRole('region', { name: 'chart' })).toHaveTextContent(
    'Before',
  );
  expect(panelBody).toHaveAttribute('aria-busy', 'false');

  const release = holdChartRender('After');
  const input = screen.getByRole('textbox', { name: 'X axis title' });
  await userEvent.clear(input);
  await userEvent.type(input, 'After');

  // The input has every keystroke, while the chart, whose render for the new
  // value has not finished, still shows the last one it drew.
  expect(input).toHaveValue('After');
  expect(screen.getByRole('region', { name: 'chart' })).toHaveTextContent(
    'Afte',
  );
  expect(panelBody).toHaveAttribute('aria-busy', 'true');

  await act(async () => {
    release();
  });

  await waitFor(() =>
    expect(screen.getByRole('region', { name: 'chart' })).toHaveTextContent(
      'After',
    ),
  );
  expect(panelBody).toHaveAttribute('aria-busy', 'false');
});

test('a redraw-only change reaches the chart after the urgent render', async () => {
  renderExplore();
  const panelBody = screen.getByTestId('explore-chart-panel-body');

  await withoutAct(async () => {
    flushSync(() => setExploreState({ title: 'After' }));

    expect(screen.getByRole('textbox', { name: 'X axis title' })).toHaveValue(
      'After',
    );
    expect(screen.getByRole('region', { name: 'chart' })).toHaveTextContent(
      'Before',
    );
    expect(panelBody).toHaveAttribute('aria-busy', 'true');

    await waitFor(() =>
      expect(screen.getByRole('region', { name: 'chart' })).toHaveTextContent(
        'After',
      ),
    );
    expect(panelBody).toHaveAttribute('aria-busy', 'false');
  });
});

test('a query trigger reaches the chart in the urgent render, with the form data it was asked for', async () => {
  renderExplore();

  await withoutAct(async () => {
    flushSync(() => setExploreState({ title: 'Queried', triggerQuery: true }));

    expect(screen.getByRole('region', { name: 'chart' })).toHaveTextContent(
      'Queried',
    );
    expect(mockChartRenders.at(-1)).toMatchObject({
      title: 'Queried',
      triggerQuery: true,
    });
  });
});

test('an update that leaves the form data unchanged does not redraw the chart', async () => {
  renderExplore();
  const panelBody = screen.getByTestId('explore-chart-panel-body');
  const chartRenders = mockChartRenders.length;

  await withoutAct(async () => {
    // The harness builds a new form data object on every render, as Explore
    // does on every store update.
    flushSync(() => setExploreState({ title: 'Before' }));

    expect(panelBody).toHaveAttribute('aria-busy', 'false');
    await new Promise(done => setTimeout(done, 0));
    expect(mockChartRenders).toHaveLength(chartRenders);
  });
});

test('a chart that starts loading gets the loading state in the urgent render', async () => {
  renderExplore();

  await withoutAct(async () => {
    // A cached-result refresh posts the query itself, without triggerQuery.
    flushSync(() =>
      setExploreState({ title: 'Before', chartStatus: 'loading' }),
    );

    expect(mockChartRenders.at(-1)).toMatchObject({ chartStatus: 'loading' });
  });
});
