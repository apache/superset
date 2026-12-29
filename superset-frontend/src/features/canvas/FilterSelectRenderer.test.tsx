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
import { ReactNode, ReactElement, useState } from 'react';
import '@testing-library/jest-dom';
import { ThemeProvider, supersetTheme } from '@apache-superset/core/theme';
import type { CanvasRendererProps } from 'src/core/canvas/types';
import { SupersetClient, JsonResponse } from '@superset-ui/core';
import {
  act,
  fireEvent,
  render as renderComponent,
  screen,
  waitFor,
} from '@testing-library/react';
import { defaultStore } from 'spec/helpers/testing-library';
import { Provider } from 'react-redux';
import FilterSelectRenderer from './FilterSelectRenderer';
import { CanvasDraftContext, CanvasVersionContext } from './useWidgetRows';

jest.mock('@superset-ui/core/components', () => ({
  Typography: {
    Text: ({ children }: { children: ReactNode }) => <span>{children}</span>,
  },
  Select: ({
    options,
    value,
    onChange,
    placeholder,
    disabled,
    oneLine,
    mode,
    ariaLabel,
  }: {
    options: { value: string; label: string }[];
    value: string[] | string | undefined;
    onChange: (value: string[]) => void;
    placeholder: string;
    disabled?: boolean;
    oneLine?: boolean;
    mode?: string;
    ariaLabel: string;
  }) => (
    <>
      <select
        aria-label="values"
        multiple
        disabled={disabled}
        // Layout is beyond jsdom; what it can hold is that the filter asks
        // for the collapsed control. See the reason beside the prop.
        data-one-line={String(Boolean(oneLine))}
        data-mode={mode ?? 'single'}
        data-label={ariaLabel}
        value={Array.isArray(value) ? value : value ? [value] : []}
        onChange={event =>
          onChange(
            Array.from(event.target.selectedOptions, option => option.value),
          )
        }
      >
        {options.map(option => (
          <option key={option.value} value={option.value}>
            {option.label}
          </option>
        ))}
      </select>
      <output data-test="selection">{JSON.stringify(value)}</output>
      <output data-test="placeholder">{placeholder}</output>
    </>
  ),
}));

const render = (
  element: ReactElement,
  options?: { wrapper: (props: { children: ReactNode }) => ReactElement },
) =>
  renderComponent(element, {
    // A store as well as a theme: the filter reports a failed options fetch.
    wrapper: ({ children }) => (
      <Provider store={defaultStore}>
        <ThemeProvider theme={supersetTheme}>
          {options?.wrapper ? (
            <options.wrapper>{children}</options.wrapper>
          ) : (
            children
          )}
        </ThemeProvider>
      </Provider>
    ),
  });

const widget: CanvasRendererProps = {
  canvasId: 1,
  nodeId: 'filter',
  widgetType: 'filter.select',
  props: { datasetId: 13, column: 'region' },
  filters: [],
  crossFilters: [],
  customizations: [],
  setFilterValue: jest.fn(),
  setCrossFilter: jest.fn(),
  crossFiltersEnabled: false,
  setCustomizationValue: jest.fn(),
  events: [],
  publish: jest.fn(),
  colors: { labelColors: {} },
  showTimestamp: false,
  refreshKey: 0,
  childNodes: [],
  renderGrid: () => null,
};

function deferredResult() {
  let resolve!: (response: JsonResponse) => void;
  const promise = new Promise<JsonResponse>(yes => {
    resolve = yes;
  });
  return { promise, resolve };
}
// A dataset filter's options, as the placement data route returns its rows.
const response = (result: (string | null)[]): JsonResponse => ({
  response: new Response(),
  json: {
    result: {
      datasets: [
        {
          inline_data: result.map(value => ({ region: value, country: value })),
        },
      ],
    },
  },
});
// A semantic view's options, from the column values endpoint.
const values = (result: string[]): JsonResponse => ({
  response: new Response(),
  json: { result },
});
beforeEach(() => jest.clearAllMocks());
afterEach(() => jest.restoreAllMocks());

test.each([
  ['dataset', { datasetId: 14, column: 'region' }],
  ['column', { datasetId: 13, column: 'country' }],
])(
  'clears old options and applies the new default when the %s changes',
  async (_name, source) => {
    const next = deferredResult();
    jest
      .spyOn(SupersetClient, 'post')
      .mockResolvedValueOnce(response(['north', 'south']))
      .mockReturnValue(next.promise);
    const initial = {
      ...widget,
      props: { ...widget.props, defaultSelection: ['north'] },
    };
    const { rerender } = render(<FilterSelectRenderer {...initial} />);
    await screen.findByRole('option', { name: 'north' });
    expect(widget.setFilterValue).toHaveBeenCalledWith({
      datasetId: 13,
      column: 'region',
      values: ['north'],
    });
    jest.mocked(widget.setFilterValue).mockClear();
    rerender(
      <FilterSelectRenderer
        {...initial}
        props={{ ...source, defaultSelection: ['west'] }}
      />,
    );
    expect(
      screen.queryByRole('option', { name: 'north' }),
    ).not.toBeInTheDocument();
    expect(screen.getByTestId('selection')).toHaveTextContent('["west"]');
    expect(widget.setFilterValue).toHaveBeenCalledTimes(1);
    expect(widget.setFilterValue).toHaveBeenCalledWith({
      ...source,
      values: ['west'],
    });
    await act(async () => next.resolve(response(['west'])));
    expect(screen.getByRole('option', { name: 'west' })).toBeInTheDocument();
    expect(screen.getByTestId('selection')).toHaveTextContent('["west"]');
  },
);

test('lists and publishes the values of a semantic view dimension', async () => {
  const get = jest
    .spyOn(SupersetClient, 'get')
    .mockResolvedValue(values(['north', 'south']));
  render(
    <FilterSelectRenderer
      {...widget}
      props={{
        semanticViewId: 4,
        semanticSelectionVersion: 'v 2',
        column: 'region',
        defaultSelection: ['north'],
      }}
    />,
  );

  await screen.findByRole('option', { name: 'south' });
  expect(get).toHaveBeenCalledWith({
    endpoint:
      '/api/v1/datasource/semantic_view/4/column/region/values/?semantic_selection_version=v%202',
  });
  expect(widget.setFilterValue).toHaveBeenCalledWith({
    semanticViewId: 4,
    semanticSelectionVersion: 'v 2',
    column: 'region',
    values: ['north'],
  });
});

test('applies no selection and says why when the semantic view selection is outdated', async () => {
  jest.spyOn(SupersetClient, 'get').mockResolvedValue({
    response: new Response(),
    json: { result: [], suggestions_status: 'unavailable_versioned_view' },
  });
  render(
    <FilterSelectRenderer
      {...widget}
      props={{
        semanticViewId: 4,
        semanticSelectionVersion: 'v1',
        column: 'region',
        defaultSelection: ['north'],
      }}
    />,
  );

  expect(
    await screen.findByText(
      "This filter's semantic view changed; an editor has to update the filter.",
    ),
  ).toBeInTheDocument();
  expect(screen.getByRole('listbox')).toBeDisabled();
  expect(screen.getByTestId('selection')).toHaveTextContent('[]');
  expect(widget.setFilterValue).toHaveBeenLastCalledWith(null);
});

test('collapses the selected values onto one line, whatever is selected', () => {
  render(
    <FilterSelectRenderer
      {...widget}
      props={{
        ...widget.props,
        options: ['north', 'west'],
        defaultSelection: ['north', 'west'],
      }}
    />,
  );

  expect(screen.getByRole('listbox')).toHaveAttribute('data-one-line', 'true');
});

test('preserves selection on prop edits and applies defaults on a new source', () => {
  const initial = {
    ...widget,
    props: {
      ...widget.props,
      options: ['north', 'west'],
      defaultSelection: ['north'],
    },
  };
  const { rerender } = render(<FilterSelectRenderer {...initial} />);
  fireEvent.change(screen.getByRole('listbox'), { target: { value: 'west' } });
  expect(screen.getByTestId('selection')).toHaveTextContent('["west"]');
  rerender(
    <FilterSelectRenderer
      {...initial}
      props={{ ...initial.props, defaultSelection: ['other'] }}
    />,
  );
  expect(screen.getByTestId('selection')).toHaveTextContent('["west"]');
  rerender(
    <FilterSelectRenderer
      {...initial}
      props={{ ...initial.props, datasetId: 14, defaultSelection: ['other'] }}
    />,
  );
  expect(screen.getByTestId('selection')).toHaveTextContent('["other"]');
  expect(widget.setFilterValue).toHaveBeenLastCalledWith({
    datasetId: 14,
    column: 'region',
    values: ['other'],
  });
});

test('ignores late option results from the previous source', async () => {
  const old = deferredResult();
  jest
    .spyOn(SupersetClient, 'post')
    .mockReturnValueOnce(old.promise)
    .mockResolvedValueOnce(response(['current']));
  const { rerender } = render(<FilterSelectRenderer {...widget} />);
  rerender(
    <FilterSelectRenderer
      {...widget}
      props={{ datasetId: 14, column: 'region' }}
    />,
  );
  await screen.findByRole('option', { name: 'current' });
  await act(async () => old.resolve(response(['previous'])));
  expect(
    screen.queryByRole('option', { name: 'previous' }),
  ).not.toBeInTheDocument();
  expect(screen.getByRole('option', { name: 'current' })).toBeInTheDocument();
});

test('clears fetched values when switching between static and fetched options', async () => {
  jest
    .spyOn(SupersetClient, 'post')
    .mockResolvedValueOnce(response(['old fetched']))
    .mockReturnValue(new Promise<JsonResponse>(() => {}));
  const { rerender } = render(<FilterSelectRenderer {...widget} />);
  await screen.findByRole('option', { name: 'old fetched' });
  rerender(
    <FilterSelectRenderer
      {...widget}
      props={{ ...widget.props, options: ['static'] }}
    />,
  );
  expect(screen.getByRole('option', { name: 'static' })).toBeInTheDocument();
  rerender(<FilterSelectRenderer {...widget} />);
  expect(screen.queryAllByRole('option')).toHaveLength(0);
});

test('keeps selection when entering and leaving a draft with an unchanged binding', async () => {
  const post = jest
    .spyOn(SupersetClient, 'post')
    .mockResolvedValue(response(['old', 'chosen']));
  let token: string | undefined;
  const Wrapper = ({ children }: { children: ReactNode }) => (
    <CanvasDraftContext.Provider value={token}>
      {children}
    </CanvasDraftContext.Provider>
  );
  const initial = {
    ...widget,
    props: { ...widget.props, defaultSelection: ['old'] },
  };
  const { rerender } = render(<FilterSelectRenderer {...initial} />, {
    wrapper: Wrapper,
  });
  await screen.findByRole('option', { name: 'chosen' });
  fireEvent.change(screen.getByRole('listbox'), {
    target: { value: 'chosen' },
  });
  jest.mocked(widget.setFilterValue).mockClear();
  token = 'draft-token';
  rerender(<FilterSelectRenderer {...initial} />);
  await waitFor(() => expect(post).toHaveBeenCalledTimes(2));
  expect(screen.getByTestId('selection')).toHaveTextContent('["chosen"]');
  token = undefined;
  rerender(<FilterSelectRenderer {...initial} />);
  await waitFor(() => expect(post).toHaveBeenCalledTimes(3));
  expect(screen.getByTestId('selection')).toHaveTextContent('["chosen"]');
  expect(widget.setFilterValue).not.toHaveBeenCalled();
});

test('retains options during refresh and clears them after denial', async () => {
  let reject!: (reason: unknown) => void;
  const pending = new Promise<JsonResponse>((resolve, fail) => {
    reject = fail;
  });
  jest
    .spyOn(SupersetClient, 'post')
    .mockResolvedValueOnce(response(['restricted']))
    .mockReturnValueOnce(pending);
  const { rerender } = render(<FilterSelectRenderer {...widget} />);
  await screen.findByRole('option', { name: 'restricted' });
  rerender(<FilterSelectRenderer {...widget} refreshKey={1} />);
  expect(
    screen.getByRole('option', { name: 'restricted' }),
  ).toBeInTheDocument();
  await act(async () => reject(new Error('source denied')));
  expect(screen.queryAllByRole('option')).toHaveLength(0);
});

test('replaces options only when a refresh succeeds', async () => {
  const pending = deferredResult();
  jest
    .spyOn(SupersetClient, 'post')
    .mockResolvedValueOnce(response(['old']))
    .mockReturnValueOnce(pending.promise);
  const { rerender } = render(<FilterSelectRenderer {...widget} />);
  await screen.findByRole('option', { name: 'old' });
  rerender(<FilterSelectRenderer {...widget} refreshKey={1} />);
  expect(screen.getByRole('option', { name: 'old' })).toBeInTheDocument();
  await act(async () => pending.resolve(response(['new'])));
  expect(screen.queryByRole('option', { name: 'old' })).not.toBeInTheDocument();
  expect(screen.getByRole('option', { name: 'new' })).toBeInTheDocument();
});

test('a fresh renderer without defaults clears a retained parent filter', () => {
  function Parent({ generation }: { generation: number }) {
    const [value, setValue] = useState<unknown>({ values: ['stale'] });
    return (
      <>
        <FilterSelectRenderer
          key={generation}
          {...widget}
          props={{ ...widget.props, options: ['north'] }}
          setFilterValue={setValue}
        />
        <output data-test="parent-filter">{JSON.stringify(value)}</output>
      </>
    );
  }
  const { rerender } = render(<Parent generation={0} />);
  expect(screen.getByTestId('parent-filter')).toHaveTextContent('null');
  fireEvent.change(screen.getByRole('listbox'), { target: { value: 'north' } });
  expect(screen.getByTestId('parent-filter')).toHaveTextContent('north');
  rerender(<Parent generation={1} />);
  expect(screen.getByTestId('selection')).toHaveTextContent('[]');
  expect(screen.getByTestId('parent-filter')).toHaveTextContent('null');
});

test.each(['draft', 'version'])(
  'clears options without resetting selection when %s context changes',
  async context => {
    const pending = deferredResult();
    jest
      .spyOn(SupersetClient, 'post')
      .mockResolvedValueOnce(response(['north']))
      .mockReturnValueOnce(pending.promise);
    let value: string | undefined;
    const Context =
      context === 'draft' ? CanvasDraftContext : CanvasVersionContext;
    const Wrapper = ({ children }: { children: ReactNode }) => (
      <Context.Provider value={value}>{children}</Context.Provider>
    );
    const { rerender } = render(<FilterSelectRenderer {...widget} />, {
      wrapper: Wrapper,
    });
    await screen.findByRole('option', { name: 'north' });
    fireEvent.change(screen.getByRole('listbox'), {
      target: { value: 'north' },
    });
    jest.mocked(widget.setFilterValue).mockClear();
    value = 'another-context';
    rerender(<FilterSelectRenderer {...widget} />);
    expect(screen.queryAllByRole('option')).toHaveLength(0);
    expect(screen.getByTestId('selection')).toHaveTextContent('["north"]');
    expect(widget.setFilterValue).not.toHaveBeenCalled();
    await act(async () => pending.resolve(response(['west'])));
    expect(screen.getByRole('option', { name: 'west' })).toBeInTheDocument();
  },
);

test("reads a dataset filter's options from its placement, as the viewer", async () => {
  const post = jest
    .spyOn(SupersetClient, 'post')
    .mockResolvedValue(response(['north', null, 'south']));
  render(<FilterSelectRenderer {...widget} />, {
    wrapper: ({ children }) => (
      <CanvasDraftContext.Provider value="draft-token">
        {children}
      </CanvasDraftContext.Provider>
    ),
  });

  await screen.findByRole('option', { name: 'south' });
  // Not the column values endpoint, whose permission a viewer may lack.
  expect(post).toHaveBeenCalledWith(
    expect.objectContaining({
      endpoint: '/api/v1/canvas/1/placement/filter/data',
      headers: { 'X-Canvas-Draft': 'draft-token' },
      jsonPayload: { runtime_filters: [] },
    }),
  );
  expect(screen.getAllByRole('option')).toHaveLength(2);
});

test('an excluding single-value filter says so and publishes the exclusion', async () => {
  render(
    <FilterSelectRenderer
      {...widget}
      title="State"
      props={{
        ...widget.props,
        options: ['other', 'CA'],
        defaultSelection: ['other'],
        exclude: true,
        multiple: false,
      }}
    />,
  );

  const select = screen.getByRole('listbox');
  expect(select).toHaveAttribute('data-mode', 'single');
  expect(select).toHaveAttribute('data-label', 'State (excluded)');
  expect(screen.getByTestId('selection')).toHaveTextContent('"other"');
  expect(widget.setFilterValue).toHaveBeenLastCalledWith({
    datasetId: 13,
    column: 'region',
    values: ['other'],
    exclude: true,
  });
});

test('turning exclusion on republishes the selection as an exclusion', () => {
  const initial = {
    ...widget,
    props: { ...widget.props, options: ['north'], defaultSelection: ['north'] },
  };
  const { rerender } = render(<FilterSelectRenderer {...initial} />);
  expect(widget.setFilterValue).toHaveBeenLastCalledWith({
    datasetId: 13,
    column: 'region',
    values: ['north'],
  });

  rerender(
    <FilterSelectRenderer
      {...initial}
      props={{ ...initial.props, exclude: true }}
    />,
  );

  expect(widget.setFilterValue).toHaveBeenLastCalledWith({
    datasetId: 13,
    column: 'region',
    values: ['north'],
    exclude: true,
  });
});

test('turning off multiple values keeps one, shown and published alike', () => {
  const initial = {
    ...widget,
    props: {
      ...widget.props,
      options: ['north', 'south'],
      defaultSelection: ['north', 'south'],
    },
  };
  const { rerender } = render(<FilterSelectRenderer {...initial} />);
  expect(widget.setFilterValue).toHaveBeenLastCalledWith({
    datasetId: 13,
    column: 'region',
    values: ['north', 'south'],
  });

  rerender(
    <FilterSelectRenderer
      {...initial}
      props={{ ...initial.props, multiple: false }}
    />,
  );

  expect(screen.getByTestId('selection')).toHaveTextContent('"north"');
  expect(widget.setFilterValue).toHaveBeenLastCalledWith({
    datasetId: 13,
    column: 'region',
    values: ['north'],
  });
});

test("a time column's options match on its milliseconds and read as dates", async () => {
  jest.spyOn(SupersetClient, 'post').mockResolvedValue({
    response: new Response(),
    json: {
      result: {
        datasets: [
          {
            // Two instants within one second, which a date label alone
            // would merge.
            inline_data: [{ region: 1704110400123 }, { region: 1704110400789 }],
            coltypes: { region: 2 },
          },
        ],
      },
    },
  });
  render(<FilterSelectRenderer {...widget} />);

  const options = await screen.findAllByRole('option', {
    name: '2024-01-01 12:00:00',
  });
  expect(options.map(option => option.getAttribute('value'))).toEqual([
    '1704110400123',
    '1704110400789',
  ]);
  fireEvent.change(screen.getByRole('listbox'), {
    target: { value: '1704110400789' },
  });
  expect(widget.setFilterValue).toHaveBeenLastCalledWith({
    datasetId: 13,
    column: 'region',
    values: ['1704110400789'],
  });
});
