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
import '@testing-library/jest-dom';
import { fireEvent, render, screen } from '@testing-library/react';
import { getExtensionsRegistry } from '@superset-ui/core';
import type { CanvasRendererProps } from 'src/core/canvas/types';
import FilterTimeRangeRenderer from './FilterTimeRangeRenderer';

jest.mock(
  'src/explore/components/controls/DateFilterControl',
  () =>
    ({
      value,
      onChange,
      customTimePresets,
      plainRange,
    }: {
      value: string;
      onChange: (value: string) => void;
      customTimePresets?: string[];
      plainRange?: boolean;
    }) => (
      <>
        <input
          aria-label="time range"
          value={value}
          onChange={event => onChange(event.target.value)}
        />
        <output aria-label="presets">
          {(customTimePresets ?? []).join('|')}
        </output>
        {plainRange && <output aria-label="plain range" />}
      </>
    ),
);

const widget: CanvasRendererProps = {
  canvasId: 1,
  nodeId: 'dates',
  widgetType: 'filter.time_range',
  props: { datasetId: 13, column: 'order_date' },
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

beforeEach(() => jest.clearAllMocks());

test('publishes the default range on first render', () => {
  render(
    <FilterTimeRangeRenderer
      {...widget}
      props={{ ...widget.props, defaultTimeRange: 'Last quarter' }}
    />,
  );

  expect(screen.getByLabelText('time range')).toHaveValue('Last quarter');
  expect(widget.setFilterValue).toHaveBeenLastCalledWith({
    datasetId: 13,
    column: 'order_date',
    timeRange: 'Last quarter',
  });
});

test('clears its value without a range', () => {
  render(<FilterTimeRangeRenderer {...widget} />);

  expect(screen.getByLabelText('time range')).toHaveValue('No filter');
  expect(widget.setFilterValue).toHaveBeenLastCalledWith(null);
});

test('publishes the range the viewer picks, and clears on No filter', () => {
  render(<FilterTimeRangeRenderer {...widget} />);

  fireEvent.change(screen.getByLabelText('time range'), {
    target: { value: 'Last month' },
  });
  expect(widget.setFilterValue).toHaveBeenLastCalledWith({
    datasetId: 13,
    column: 'order_date',
    timeRange: 'Last month',
  });

  fireEvent.change(screen.getByLabelText('time range'), {
    target: { value: 'No filter' },
  });
  expect(widget.setFilterValue).toHaveBeenLastCalledWith(null);
});

test('publishes a semantic view source, with the version its column was picked under', () => {
  render(
    <FilterTimeRangeRenderer
      {...widget}
      props={{
        semanticViewId: 4,
        semanticSelectionVersion: 'v1',
        column: 'order_date',
        defaultTimeRange: 'Last week',
      }}
    />,
  );

  expect(widget.setFilterValue).toHaveBeenLastCalledWith({
    semanticViewId: 4,
    semanticSelectionVersion: 'v1',
    column: 'order_date',
    timeRange: 'Last week',
  });
});

test('renders the replacement control a deployment registers', () => {
  const registry = getExtensionsRegistry();
  registry.set('filter.dateFilterControl', () => <span>custom control</span>);
  try {
    render(<FilterTimeRangeRenderer {...widget} />);
    expect(screen.getByText('custom control')).toBeInTheDocument();
  } finally {
    registry.set('filter.dateFilterControl', undefined);
  }
});

test('publishes a global range without a dataset and column', () => {
  render(
    <FilterTimeRangeRenderer
      {...widget}
      title="When"
      props={{ defaultTimeRange: 'Last year' }}
    />,
  );

  expect(screen.getByText('When')).toBeInTheDocument();
  expect(widget.setFilterValue).toHaveBeenLastCalledWith({
    timeRange: 'Last year',
  });
});

test('offers Last 7/30/90 days and 12 months, reads ranges in plain dates', () => {
  render(<FilterTimeRangeRenderer {...widget} />);

  expect(screen.getByLabelText('presets')).toHaveTextContent(
    'Last 7 days|Last 30 days|Last 90 days|Last 12 months',
  );
  expect(screen.getByLabelText('plain range')).toBeInTheDocument();
});

test('a named range outside the quick ranges is shown by its name', () => {
  render(
    <FilterTimeRangeRenderer
      {...widget}
      props={{ ...widget.props, defaultTimeRange: 'Last 6 months' }}
    />,
  );

  expect(screen.getByLabelText('presets')).toHaveTextContent(
    'Last 12 months|Last 6 months',
  );
});
