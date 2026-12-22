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
  ControlPanelState,
  ControlState,
  CustomControlItem,
} from '@superset-ui/chart-controls';
import { DatasourceType, VizType } from '@superset-ui/core';
import { orderByControlSetItem } from '../../src/plugin/controls/orderBy';

const orderByConfig = (orderByControlSetItem as CustomControlItem).config;

const semanticViewOrderingState = (controls: Record<string, unknown>) =>
  ({
    datasource: { type: DatasourceType.SemanticView, columns: [] },
    controls,
  }) as unknown as ControlPanelState;

test("order_by_cols on a semantic view offers only the Handlebars chart's own Columns", () => {
  const { mapStateToProps } = orderByConfig;
  const handlebarsControls = {
    viz_type: { value: VizType.Handlebars },
    all_columns: { value: ['state'] },
  };

  expect(
    mapStateToProps?.(
      semanticViewOrderingState(handlebarsControls),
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

test('order_by_cols on a dataset still offers the dataset ordering choices', () => {
  const choices = [['["name", true]', 'name [asc]']];
  expect(
    orderByConfig.mapStateToProps?.(
      {
        datasource: { type: DatasourceType.Table, order_by_choices: choices },
        controls: {},
      } as unknown as ControlPanelState,
      {} as ControlState,
    ).choices,
  ).toEqual(choices);
});

test('order_by_cols recomputes its choices at render, from the current controls', () => {
  expect(
    orderByConfig.shouldMapStateToProps?.(
      {} as ControlPanelState,
      {} as ControlPanelState,
      {} as ControlState,
    ),
  ).toBe(true);
});
