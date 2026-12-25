/* eslint-disable camelcase */
/**
 * Licensed to the Apache Software Foundation (ASF) under one
 * or more contributor license agreements. See the NOTICE file
 * distributed with this work for additional information
 * regarding copyright ownership. The ASF licenses this file
 * to you under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *   http://www.apache.org/licenses/LICENSE-2.0
 */

import {
  ControlPanelConfig,
  ControlPanelState,
  ControlPanelsContainerProps,
  ControlState,
  CustomControlItem,
  isCustomControlItem,
  sharedControls,
} from '@superset-ui/chart-controls';
import {
  ComparisonType,
  DatasourceType,
  QueryMode,
  TimeGranularity,
  VizType,
} from '@superset-ui/core';
import config from '../src/controlPanel';
import { buildQueryUncached } from '../src/buildQuery';

function initializeTemporalLookup() {
  const item = config.controlPanelSections
    .flatMap(section => section?.controlSetRows ?? [])
    .flat()
    .find(control =>
      typeof control === 'string'
        ? control === 'temporal_columns_lookup'
        : control &&
          'name' in control &&
          control.name === 'temporal_columns_lookup',
    );
  const control =
    typeof item === 'object' && item && 'config' in item
      ? item.config
      : sharedControls.temporal_columns_lookup;
  const { initialValue } = control;
  expect(typeof initialValue).toBe('function');
  if (typeof initialValue !== 'function') {
    throw new Error('Expected temporal lookup initializer');
  }
  const state = {
    datasource: {
      columns: [
        { column_name: 'metric_time', is_dttm: true },
        { column_name: 'country', is_dttm: false },
        { column_name: 'unknown' },
      ],
    },
  } as unknown as Parameters<typeof initialValue>[1];
  return initialValue({} as ControlState, state);
}

test('Interactive Table Explore metadata distinguishes non-temporal from unknown columns', () => {
  expect(initializeTemporalLookup()).toEqual({
    metric_time: true,
    country: false,
  });
});

test.each(['country', 'metric_time', 'unknown'])(
  'Interactive Table Explore classifies the grain for %s from datasource metadata',
  column => {
    const form = {
      viz_type: VizType.TableAgGrid,
      datasource: '7__semantic_view',
      query_mode: QueryMode.Aggregate,
      groupby: [column],
      metrics: ['count'],
      time_grain_sqla: TimeGranularity.DAY,
      temporal_columns_lookup: initializeTemporalLookup(),
    };
    const original = structuredClone(form);
    const [query] = buildQueryUncached(form).queries;
    if (column === 'country') {
      expect(query.extras).not.toHaveProperty('time_grain_sqla');
    } else {
      expect(query.extras?.time_grain_sqla).toBe(TimeGranularity.DAY);
    }
    expect(form).toEqual(original);
  },
);

type VisibilityFn = (
  props: ControlPanelsContainerProps,
  control?: ControlState,
) => boolean;

function isControlWithVisibility(
  controlItem: unknown,
): controlItem is CustomControlItem & {
  config: Required<CustomControlItem['config']> & { visibility: VisibilityFn };
} {
  return (
    typeof controlItem === 'object' &&
    controlItem !== null &&
    'name' in controlItem &&
    'config' in controlItem &&
    typeof (controlItem as CustomControlItem).config?.visibility === 'function'
  );
}

function getVisibility(
  panel: ControlPanelConfig,
  controlName: string,
): VisibilityFn {
  const item = (panel.controlPanelSections || [])
    .flatMap(section => section?.controlSetRows || [])
    .flat()
    .find(c => isControlWithVisibility(c) && c.name === controlName);

  if (!isControlWithVisibility(item)) {
    throw new Error(`Control "${controlName}" with visibility not found`);
  }
  return item.config.visibility;
}

function mkProps(
  groupbyValue: string[],
  options = [
    { column_name: 'ORDERDATE', is_dttm: true },
    { column_name: 'some_other_col', is_dttm: false },
  ],
): ControlPanelsContainerProps {
  return {
    controls: {
      groupby: { value: groupbyValue, options },
    },
  } as unknown as ControlPanelsContainerProps;
}

function withControls(
  props: ControlPanelsContainerProps,
  controls: Record<string, unknown>,
): ControlPanelsContainerProps {
  return {
    ...props,
    controls: { ...props.controls, ...controls },
  } as unknown as ControlPanelsContainerProps;
}

test('header_groups is always present without a visibility gate', () => {
  const item = (config.controlPanelSections || [])
    .flatMap(section => section?.controlSetRows || [])
    .flat()
    .find(
      control =>
        typeof control === 'object' &&
        control !== null &&
        'name' in control &&
        control.name === 'header_groups',
    ) as CustomControlItem | undefined;

  expect(item).toBeDefined();
  expect(item?.config.visibility).toBeUndefined();
  expect(item?.config.type).toBe('HeaderGroupsControl');
});

test('header_groups mapStateToProps builds time comparison groups', () => {
  const item = (config.controlPanelSections || [])
    .flatMap(section => section?.controlSetRows || [])
    .flat()
    .find(
      control =>
        typeof control === 'object' &&
        control !== null &&
        'name' in control &&
        control.name === 'header_groups',
    ) as CustomControlItem | undefined;

  const exploreState = {
    form_data: {
      metrics: ['revenue'],
      query_mode: QueryMode.Aggregate,
      comparison_type: ComparisonType.Values,
    },
    controls: { time_compare: { value: '1 year ago' } },
  } as unknown as ControlPanelState;

  expect(
    item?.config.shouldMapStateToProps?.(
      exploreState,
      exploreState,
      {} as ControlState,
    ),
  ).toBe(true);
  expect(
    item?.config.mapStateToProps?.(exploreState, {} as ControlState, {
      queriesResponse: null,
    }),
  ).toEqual(
    expect.objectContaining({
      timeComparisonGroups: [
        expect.objectContaining({
          id: 'time-compare-revenue',
          source: 'time_compare',
        }),
      ],
    }),
  );
});

test('header_groups mapStateToProps skips auto groups outside aggregate values comparison', () => {
  const item = (config.controlPanelSections || [])
    .flatMap(section => section?.controlSetRows || [])
    .flat()
    .find(
      control =>
        typeof control === 'object' &&
        control !== null &&
        'name' in control &&
        control.name === 'header_groups',
    ) as CustomControlItem | undefined;
  const timeCompare = { time_compare: { value: '1 year ago' } };

  expect(
    item?.config.mapStateToProps?.(
      {
        form_data: {
          metrics: ['revenue'],
          query_mode: QueryMode.Raw,
          comparison_type: ComparisonType.Values,
        },
        controls: timeCompare,
      } as unknown as ControlPanelState,
      {} as ControlState,
      { queriesResponse: null },
    )?.timeComparisonGroups,
  ).toEqual([]);
  expect(
    item?.config.mapStateToProps?.(
      {
        form_data: {
          metrics: ['revenue'],
          query_mode: QueryMode.Aggregate,
          comparison_type: ComparisonType.Difference,
        },
        controls: timeCompare,
      } as unknown as ControlPanelState,
      {} as ControlState,
      { queriesResponse: null },
    )?.timeComparisonGroups,
  ).toEqual([]);
});

test('time_grain_sqla visibility should be case-insensitive', () => {
  const vis = getVisibility(config, 'time_grain_sqla');
  const controlState = {} as ControlState;

  expect(vis(mkProps(['orderdate']), controlState)).toBe(true);
  expect(vis(mkProps(['ORDERDATE']), controlState)).toBe(true);
  expect(vis(mkProps(['some_other_col']), controlState)).toBe(false);
});

test('time_grain_sqla is hidden in raw records mode', () => {
  const vis = getVisibility(config, 'time_grain_sqla');
  const controlState = {} as ControlState;
  const temporalGroupby = mkProps(['ORDERDATE']);

  expect(
    vis(
      withControls(temporalGroupby, {
        query_mode: { value: QueryMode.Aggregate },
      }),
      controlState,
    ),
  ).toBe(true);

  // `groupby` is kept when the query mode switches to raw records, both in the
  // control state and in a saved chart's form data, so a temporal dimension on
  // its own must not bring the control back.
  expect(
    vis(
      withControls(temporalGroupby, { query_mode: { value: QueryMode.Raw } }),
      controlState,
    ),
  ).toBe(false);

  // Charts saved before the query mode control existed are inferred as raw
  // records from their columns.
  expect(
    vis(
      withControls(temporalGroupby, { all_columns: { value: ['name'] } }),
      controlState,
    ),
  ).toBe(false);
});

test('time_grain_sqla is hidden in raw records mode for an adhoc dimension', () => {
  const vis = getVisibility(config, 'time_grain_sqla');
  const controlState = {} as ControlState;

  // An adhoc column reports temporal without the lookup, so it needs the guard too.
  const adhocGroupby = withControls(mkProps([]), {
    groupby: {
      value: [{ sqlExpression: 'ds', label: 'ds', expressionType: 'SQL' }],
      options: [],
    },
  });

  expect(
    vis(
      withControls(adhocGroupby, {
        query_mode: { value: QueryMode.Aggregate },
      }),
      controlState,
    ),
  ).toBe(true);
  expect(
    vis(
      withControls(adhocGroupby, { query_mode: { value: QueryMode.Raw } }),
      controlState,
    ),
  ).toBe(false);
});

test('show_totals renders in the customize tab atop visual formatting', () => {
  const visualFormatting = config.controlPanelSections.find(
    section => section?.label === 'Visual formatting',
  );
  expect(visualFormatting).toBeDefined();

  const [firstRow] = visualFormatting!.controlSetRows;
  const firstControl = firstRow[0] as CustomControlItem;
  expect(firstControl.name).toBe('show_totals');
  // renderTrigger keeps the whole section classified into the customize tab
  // and must not regress; without it the section moves to the data tab.
  expect(firstControl.config.renderTrigger).toBe(true);
  // No visibility gate: the summary checkbox must render in raw records
  // mode as well as aggregate mode.
  expect(firstControl.config.visibility).toBeUndefined();
});

test('every Visual formatting control is a renderTrigger', () => {
  // A non-renderTrigger control in this section would silently drag the
  // whole section's classification from the customize tab to the data tab.
  const visualFormatting = config.controlPanelSections.find(
    section => section?.label === 'Visual formatting',
  );
  expect(visualFormatting).toBeDefined();

  const controls = visualFormatting!.controlSetRows
    .flat()
    .filter(isCustomControlItem);
  expect(controls.length).toBeGreaterThan(0);

  controls.forEach(control => {
    expect(control.config.renderTrigger).toBe(true);
  });
});

function findControl(
  panel: ControlPanelConfig,
  controlName: string,
): CustomControlItem {
  const item = (panel.controlPanelSections || [])
    .flatMap(section => section?.controlSetRows || [])
    .flat()
    .find(c => isCustomControlItem(c) && c.name === controlName);

  if (!item || !isCustomControlItem(item)) {
    throw new Error(`Control "${controlName}" not found`);
  }
  return item;
}

test('allow_rearrange_columns defaults to false, matching v1, and hides while time_compare is set', () => {
  const control = findControl(config, 'allow_rearrange_columns');
  expect(control.config.type).toBe('CheckboxControl');
  expect(control.config.default).toBe(false);
  expect(control.config.renderTrigger).toBe(true);

  const vis = control.config.visibility as VisibilityFn;
  expect(
    vis({
      controls: { time_compare: { value: [] } },
    } as unknown as ControlPanelsContainerProps),
  ).toBe(true);
  expect(
    vis({
      controls: { time_compare: { value: ['1 year ago'] } },
    } as unknown as ControlPanelsContainerProps),
  ).toBe(false);
});

test('allow_render_html defaults to true, matching v1, and has no visibility gate', () => {
  const control = findControl(config, 'allow_render_html');
  expect(control.config.type).toBe('CheckboxControl');
  expect(control.config.default).toBe(true);
  expect(control.config.renderTrigger).toBe(true);
  expect(control.config.visibility).toBeUndefined();
});

test('json_in_cell defaults to false and has no visibility gate', () => {
  const control = findControl(config, 'json_in_cell');
  expect(control.config.type).toBe('CheckboxControl');
  expect(control.config.default).toBe(false);
  expect(control.config.renderTrigger).toBe(true);
  expect(control.config.visibility).toBeUndefined();
});

test('zebra_striping defaults to false and has no visibility gate', () => {
  // v1 has no equivalent control at all (its striping is unconditional), so
  // there's no "matching v1" default here -- new v2 charts default to v2's
  // own subtle look, and the migration processor is what materializes True
  // for charts migrated from v1.
  const control = findControl(config, 'zebra_striping');
  expect(control.config.type).toBe('CheckboxControl');
  expect(control.config.default).toBe(false);
  expect(control.config.renderTrigger).toBe(true);
  expect(control.config.visibility).toBeUndefined();
});

const PAGED_ROW_LIMIT_PERCENTAGES = {
  query_mode: { value: QueryMode.Aggregate },
  groupby: { value: ['region'] },
  metrics: { value: ['revenue'] },
  percent_metrics: { value: ['revenue'] },
  server_pagination: { value: true },
  percent_metric_calculation: { value: 'row_limit' },
  row_limit: { value: 1000 },
  time_compare: { value: [] },
  comparison_type: { value: 'values' },
};

function percentMetricsWarning(
  controls: Record<string, unknown>,
): string | undefined {
  const control = findControl(config, 'percent_metrics');
  const mapStateToProps = control.config.mapStateToProps!;
  return mapStateToProps(
    {
      controls,
      datasource: { columns: [], metrics: [] },
    } as unknown as ControlPanelState,
    {
      value: (controls.percent_metrics as ControlState)?.value,
    } as ControlState,
  ).warning;
}

test('percent_metrics warns that time comparison fails with paged row-limit percentages', () => {
  expect(
    percentMetricsWarning({
      ...PAGED_ROW_LIMIT_PERCENTAGES,
      time_compare: { value: ['1 year ago'] },
    }),
  ).toMatch(/time comparison, so this chart will show an error/);
});

test('percent_metrics does not claim an error when time comparison has no metric to compare', () => {
  // The chart compares only its regular metrics, so with none the request
  // carries no time offsets and the backend does not refuse it.
  expect(
    percentMetricsWarning({
      ...PAGED_ROW_LIMIT_PERCENTAGES,
      metrics: { value: [] },
      time_compare: { value: ['1 year ago'] },
    }),
  ).toMatch(/Some data sources and databases can't compute this/);
});

test('percent_metrics notes that some sources cannot compute paged row-limit percentages', () => {
  expect(percentMetricsWarning(PAGED_ROW_LIMIT_PERCENTAGES)).toMatch(
    /Some data sources and databases can't compute this/,
  );
});

test('percent_metrics warns about paged row-limit percentages with a row limit of 0', () => {
  expect(
    percentMetricsWarning({
      ...PAGED_ROW_LIMIT_PERCENTAGES,
      row_limit: { value: 0 },
    }),
  ).toMatch(/not just the current page/);
});

test.each([
  ['server pagination is off', { server_pagination: { value: false } }],
  [
    'percentages use all records',
    { percent_metric_calculation: { value: 'all_records' } },
  ],
  ['there are no percentage metrics', { percent_metrics: { value: [] } }],
])('percent_metrics has no warning when %s', (_, override) => {
  expect(
    percentMetricsWarning({ ...PAGED_ROW_LIMIT_PERCENTAGES, ...override }),
  ).toBeUndefined();
});

test('percent_metrics recomputes its warning at render, from the current controls', () => {
  const { shouldMapStateToProps } = findControl(
    config,
    'percent_metrics',
  ).config;
  expect(
    shouldMapStateToProps?.(
      {} as ControlPanelState,
      {} as ControlPanelState,
      {} as ControlState,
    ),
  ).toBe(true);
});

function findOrderByColsControl(): CustomControlItem {
  const item = (config.controlPanelSections || [])
    .flatMap(section => section?.controlSetRows || [])
    .flat()
    .find(
      c =>
        typeof c === 'object' &&
        c !== null &&
        'name' in c &&
        (c as { name: string }).name === 'order_by_cols',
    ) as CustomControlItem | undefined;
  if (!item) {
    throw new Error('order_by_cols control not found');
  }
  return item;
}

const semanticViewOrderingState = (controls: Record<string, unknown>) =>
  ({
    datasource: { type: DatasourceType.SemanticView, columns: [] },
    controls,
  }) as unknown as ControlPanelState;

test("order_by_cols on a semantic view offers only the AG Grid Table's own Columns", () => {
  const { mapStateToProps } = findOrderByColsControl().config;
  const agGridControls = {
    viz_type: { value: VizType.TableAgGrid },
    all_columns: { value: ['state'] },
  };

  expect(
    mapStateToProps?.(
      semanticViewOrderingState(agGridControls),
      {} as ControlState,
    ).choices,
  ).toEqual([
    [JSON.stringify(['state', true]), expect.any(String)],
    [JSON.stringify(['state', false]), expect.any(String)],
  ]);
  // A viz switch first passes the previous chart's controls.
  expect(
    mapStateToProps?.(
      semanticViewOrderingState({ viz_type: { value: VizType.Bar } }),
      {} as ControlState,
    ).choices,
  ).toBeUndefined();
  expect(
    mapStateToProps?.(
      semanticViewOrderingState({
        viz_type: { value: VizType.Table },
        all_columns: { value: ['name'] },
      }),
      {} as ControlState,
    ).choices,
  ).toBeUndefined();
});

test('order_by_cols recomputes its choices at render, from the current controls', () => {
  const { shouldMapStateToProps } = findOrderByColsControl().config;
  expect(
    shouldMapStateToProps?.(
      {} as ControlPanelState,
      {} as ControlPanelState,
      {} as ControlState,
    ),
  ).toBe(true);
});

function aggControlErrors(
  controlName: 'groupby' | 'metrics',
  controls: Record<string, unknown>,
): string[] | undefined {
  const item = (config.controlPanelSections || [])
    .flatMap(section => section?.controlSetRows || [])
    .flat()
    .find(
      c =>
        typeof c === 'object' &&
        c !== null &&
        'name' in c &&
        c.name === controlName,
    ) as
    | {
        override?: {
          mapStateToProps?: (
            state: ControlPanelState,
            controlState: ControlState,
          ) => { externalValidationErrors?: string[] };
        };
      }
    | undefined;
  const mapStateToProps = item?.override?.mapStateToProps;
  if (!mapStateToProps) {
    throw new Error(`Control "${controlName}" has no mapStateToProps`);
  }
  return mapStateToProps(
    {
      controls,
      datasource: { columns: [], metrics: [] },
      form_data: {},
    } as unknown as ControlPanelState,
    {
      value: (controls[controlName] as ControlState)?.value,
    } as ControlState,
  ).externalValidationErrors;
}

const PERCENT_ONLY = {
  query_mode: { value: QueryMode.Aggregate },
  groupby: { value: [] },
  metrics: { value: [] },
  percent_metrics: { value: ['revenue'] },
};

test.each(['groupby', 'metrics'] as const)(
  '%s accepts a chart whose only metrics are percentage metrics',
  controlName => {
    expect(aggControlErrors(controlName, PERCENT_ONLY)).toEqual([]);
  },
);

test.each(['groupby', 'metrics'] as const)(
  '%s still flags a chart with no group by, metrics or percentage metrics',
  controlName => {
    expect(
      aggControlErrors(controlName, {
        ...PERCENT_ONLY,
        percent_metrics: { value: [] },
      }),
    ).toEqual(['Group By, Metrics or Percentage Metrics must have a value']);
  },
);

test.each(['groupby', 'metrics'] as const)(
  '%s re-validates when percentage metrics change',
  controlName => {
    const item = (config.controlPanelSections || [])
      .flatMap(section => section?.controlSetRows || [])
      .flat()
      .find(
        c =>
          typeof c === 'object' &&
          c !== null &&
          'name' in c &&
          c.name === controlName,
      ) as { override?: { rerender?: string[] } } | undefined;
    expect(item?.override?.rerender).toContain('percent_metrics');
  },
);
