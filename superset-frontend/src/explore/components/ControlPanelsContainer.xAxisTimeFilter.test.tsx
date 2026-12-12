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
  render,
  screen,
  userEvent,
  waitFor,
} from 'spec/helpers/testing-library';
import {
  DatasourceType,
  getChartControlPanelRegistry,
} from '@superset-ui/core';
import { defaultControls, defaultState } from 'src/explore/store';
import { getFormDataFromControls } from 'src/explore/controlUtils';
import {
  ControlPanelsContainer,
  ControlPanelsContainerProps,
} from 'src/explore/components/ControlPanelsContainer';

const VIZ_TYPE = 'x_axis_time_filter_test';
const PROMPT_TITLE = 'The X-axis is not on the filters list';

beforeAll(() => {
  getChartControlPanelRegistry().registerValue(VIZ_TYPE, {
    controlPanelSections: [
      {
        label: 'Query',
        expanded: true,
        controlSetRows: [['adhoc_filters']],
      },
    ],
  });
});

afterAll(() => {
  getChartControlPanelRegistry().remove(VIZ_TYPE);
});

const getProps = (
  xAxis: string,
  declinedXAxis?: string,
  adhocFilters: Record<string, unknown>[] = [],
): ControlPanelsContainerProps & {
  actions: { setControlValue: jest.Mock };
} => {
  const controls = {
    ...defaultControls,
    x_axis_time_filter_declined: {
      type: 'HiddenControl',
      value: declinedXAxis,
    },
  } as ControlPanelsContainerProps['controls'];
  return {
    datasource_type: DatasourceType.Table,
    actions: { setControlValue: jest.fn(), resetSemanticSelections: jest.fn() },
    controls,
    form_data: {
      ...getFormDataFromControls(controls),
      viz_type: VIZ_TYPE,
      x_axis: xAxis,
      adhoc_filters: adhocFilters,
      x_axis_time_filter_declined: declinedXAxis,
    },
    isDatasourceMetaLoading: false,
    exploreState: {
      ...defaultState,
      datasource: {
        id: 1,
        type: DatasourceType.Table,
        main_dttm_col: 'ds',
        columns: [
          { column_name: 'ds', is_dttm: true },
          { column_name: 'created_at', is_dttm: true },
        ],
        metrics: [],
      },
    },
    chart: { queriesResponse: null, chartStatus: 'success' },
  } as unknown as ControlPanelsContainerProps & {
    actions: { setControlValue: jest.Mock };
  };
};

const calledFor = (setControlValue: jest.Mock, controlName: string) =>
  setControlValue.mock.calls.filter(([name]) => name === controlName);

test('answering No records the declined x-axis and adds no filter', async () => {
  const props = getProps('ds');
  render(<ControlPanelsContainer {...props} />, { useRedux: true });

  expect(await screen.findByText(PROMPT_TITLE)).toBeInTheDocument();
  await userEvent.click(screen.getByRole('button', { name: 'No' }));

  expect(props.actions.setControlValue).toHaveBeenCalledWith(
    'x_axis_time_filter_declined',
    'ds',
  );
  expect(calledFor(props.actions.setControlValue, 'adhoc_filters')).toEqual([]);
});

test('answering Yes adds the filter and clears a declined x-axis', async () => {
  const props = getProps('ds', 'created_at');
  render(<ControlPanelsContainer {...props} />, { useRedux: true });

  expect(await screen.findByText(PROMPT_TITLE)).toBeInTheDocument();
  await userEvent.click(screen.getByRole('button', { name: 'Yes' }));

  await waitFor(() => {
    expect(props.actions.setControlValue).toHaveBeenCalledWith(
      'adhoc_filters',
      [
        expect.objectContaining({
          subject: 'ds',
          operator: 'TEMPORAL_RANGE',
          expressionType: 'SIMPLE',
        }),
      ],
    );
  });
  expect(props.actions.setControlValue).toHaveBeenCalledWith(
    'x_axis_time_filter_declined',
    undefined,
  );
});

test('a declined x-axis is not offered its filter again', async () => {
  const props = getProps('ds', 'ds');
  render(<ControlPanelsContainer {...props} />, { useRedux: true });

  expect(
    await screen.findAllByTestId('collapsible-control-panel-header'),
  ).not.toHaveLength(0);
  expect(screen.queryByText(PROMPT_TITLE)).not.toBeInTheDocument();
  expect(
    calledFor(props.actions.setControlValue, 'x_axis_time_filter_declined'),
  ).toEqual([]);
});

test('changing the x-axis resets the declined x-axis and prompts again', async () => {
  const props = getProps('ds', 'ds');
  const { rerender } = render(<ControlPanelsContainer {...props} />, {
    useRedux: true,
  });
  await screen.findAllByTestId('collapsible-control-panel-header');
  expect(screen.queryByText(PROMPT_TITLE)).not.toBeInTheDocument();

  rerender(
    <ControlPanelsContainer
      {...props}
      form_data={{ ...props.form_data, x_axis: 'created_at' }}
    />,
  );

  expect(await screen.findByText(PROMPT_TITLE)).toBeInTheDocument();
  expect(props.actions.setControlValue).toHaveBeenCalledWith(
    'x_axis_time_filter_declined',
    undefined,
    undefined,
    { programmatic: true },
  );
});

test('a filter on the declined x-axis clears the declined x-axis', async () => {
  const props = getProps('ds', 'ds', [
    {
      clause: 'WHERE',
      expressionType: 'SIMPLE',
      operator: 'TEMPORAL_RANGE',
      subject: 'ds',
      comparator: 'Last week',
    },
  ]);
  render(<ControlPanelsContainer {...props} />, { useRedux: true });

  await waitFor(() => {
    expect(props.actions.setControlValue).toHaveBeenCalledWith(
      'x_axis_time_filter_declined',
      undefined,
      undefined,
      { programmatic: true },
    );
  });
  expect(screen.queryByText(PROMPT_TITLE)).not.toBeInTheDocument();
});

test("a dashboard's filter on the declined x-axis keeps the declined x-axis", async () => {
  const props = getProps('ds', 'ds', [
    {
      clause: 'WHERE',
      expressionType: 'SIMPLE',
      operator: 'TEMPORAL_RANGE',
      subject: 'ds',
      comparator: '2004-03-01T00:00:00 : 2004-04-01T00:00:00',
      isExtra: true,
    },
  ]);
  render(<ControlPanelsContainer {...props} />, { useRedux: true });

  expect(
    await screen.findAllByTestId('collapsible-control-panel-header'),
  ).not.toHaveLength(0);
  expect(screen.queryByText(PROMPT_TITLE)).not.toBeInTheDocument();
  expect(
    calledFor(props.actions.setControlValue, 'x_axis_time_filter_declined'),
  ).toEqual([]);
});
