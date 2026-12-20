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

/**
 * What an extension gets when it asks what a chart's controls are called.
 *
 * The keys inside a chart's `params` are Explore control names, which an
 * extension describing a change has no way to resolve: the control panel
 * registry is the host's. Without this it can only print the raw keys --
 * `adhoc_filters`, `color_by_primary_axis`, `axisTicks`.
 *
 * Read through the same expansion as `controlDefaults`, against the real
 * registry rather than a mocked lookup, which is what lets the last case
 * here hold the two to one answer.
 */

import {
  DatasourceType,
  getChartControlPanelRegistry,
  JsonObject,
} from '@superset-ui/core';
import { charts } from 'src/core/charts';

const fakePluginControls: JsonObject = {
  controlPanelSections: [
    {
      label: 'Fake Control Panel Section',
      expanded: true,
      controlSetRows: [
        [
          {
            name: 'adhoc_filters',
            config: { type: 'AdhocFilterControl', label: 'Filters' },
          },
        ],
        [
          {
            name: 'row_limit',
            config: { type: 'SelectControl', label: 'Row limit' },
          },
        ],
        [
          // A dynamic control's label can be a node or a function. Neither
          // can go into a sentence, and `[object Object]` beside a setting
          // name is worse than the raw key the caller falls back to.
          { name: 'node_label', config: { label: { type: 'span' } } },
          { name: 'fn_label', config: { label: () => 'Computed' } },
          {
            name: 'state_label',
            config: {
              label: (state: { form_data?: { orientation?: string } }) =>
                state.form_data?.orientation === 'horizontal'
                  ? 'Y-Axis'
                  : 'X-Axis',
            },
          },
          {
            name: 'fn_node_label',
            config: { label: () => ({ type: 'span' }) },
          },
          {
            name: 'throwing_label',
            config: {
              label: () => {
                throw new Error('nope');
              },
            },
          },
          { name: 'no_label', config: { type: 'CheckboxControl' } },
        ],
      ],
    },
  ],
};

beforeEach(() => {
  getChartControlPanelRegistry().registerValue(
    'control_labels_fake',
    fakePluginControls,
  );
});

test('a control is returned under its own name, by its label', () => {
  expect(
    charts.controlLabels('control_labels_fake', DatasourceType.Table),
  ).toMatchObject({
    adhoc_filters: 'Filters',
    row_limit: 'Row limit',
  });
});

test('a label that cannot become a string is left out, not stringified', () => {
  const labels = charts.controlLabels(
    'control_labels_fake',
    DatasourceType.Table,
  );

  expect('node_label' in labels).toBe(false);
  expect('fn_node_label' in labels).toBe(false);
  expect('throwing_label' in labels).toBe(false);
  expect('no_label' in labels).toBe(false);
});

test('a label written as a function is resolved, not dropped', () => {
  // `ControlPanelConfig` asks for `() => t('Foo')` over an eager `t('Foo')`,
  // and `i18n-strings/no-eager-t-in-config` autofixes the eager form into
  // it. Reading only plain strings would empty this map as that migration
  // proceeds, silently and with nothing failing.
  const labels = charts.controlLabels(
    'control_labels_fake',
    DatasourceType.Table,
  );

  expect(labels.fn_label).toBe('Computed');
});

test('a label that reads the form state answers for an empty one', () => {
  // Called as `ControlPanelsContainer` calls it. An empty state rather than
  // none, because a label reading `state.form_data?.orientation` throws on
  // `undefined`; on `{}` it answers for the default orientation, which is a
  // better label than the raw control name.
  const labels = charts.controlLabels(
    'control_labels_fake',
    DatasourceType.Table,
  );

  expect(labels.state_label).toBe('X-Axis');
});

test('a visualization type the registry does not know yields nothing', () => {
  // Empty, not a throw: the caller then shows raw keys, which is what it
  // would have shown anyway. Failing here would take the panel down over a
  // cosmetic lookup.
  expect(charts.controlLabels('not-a-viz', DatasourceType.Table)).toEqual({});
});

test('an empty visualization type is not asked about', () => {
  expect(charts.controlLabels('', DatasourceType.Table)).toEqual({});
});

test('the controls Explore puts on every chart are labelled too', () => {
  // The same sections `controlDefaults` reports defaults from. A reader
  // handed `matrixify_enable` in a diff and no label for it falls back to
  // the raw key for a control the author did see a name for in Explore.
  expect(
    charts.controlLabels('control_labels_fake', DatasourceType.Table),
  ).toMatchObject({
    matrixify_enable: 'Enable matrixify',
    matrixify_charts_per_row: 'Charts per row',
  });
});

test('a shared control is labelled from the same config it is defaulted from', () => {
  // The two readers walk one expansion, so a string shorthand resolves
  // against `sharedControls` for both and a `controlOverrides` entry moves
  // both. Read from two registries, a key could be labelled from one and
  // defaulted from the other, and an override would reach only the default.
  getChartControlPanelRegistry().registerValue('control_labels_overridden', {
    controlPanelSections: [
      {
        label: 'Query',
        expanded: true,
        controlSetRows: [['row_limit']],
      },
    ],
    controlOverrides: { row_limit: { label: 'Rows to fetch', default: 100 } },
  });

  expect(
    charts.controlLabels('control_labels_overridden', DatasourceType.Table),
  ).toMatchObject({
    row_limit: 'Rows to fetch',
  });
  expect(
    charts.controlDefaults('control_labels_overridden', DatasourceType.Table),
  ).toMatchObject({
    row_limit: 100,
  });
});

test('a real registered visualization reports its controls', () => {
  // Every other test here queries a panel this file registers, so none of
  // them can notice the walk going empty against a panel Superset actually
  // ships. This one can: `adhoc_filters` reaches `table` as a string
  // shorthand resolved through `sharedControls`, which is the path the
  // eager-to-lazy label migration runs through.
  //
  // Presence, never the copy. A label is Explore's own wording and product
  // may reword it; what must not change silently is whether the control is
  // reported at all.
  // eslint-disable-next-line global-require, @typescript-eslint/no-var-requires
  const tableControlPanel =
    require('@superset-ui/plugin-chart-table/controlPanel').default;
  getChartControlPanelRegistry().registerValue('table', tableControlPanel);

  const labels = charts.controlLabels('table', DatasourceType.Table);

  expect('adhoc_filters' in labels).toBe(true);
  expect(typeof labels.adhoc_filters).toBe('string');
  expect(labels.adhoc_filters.length).toBeGreaterThan(0);
});
