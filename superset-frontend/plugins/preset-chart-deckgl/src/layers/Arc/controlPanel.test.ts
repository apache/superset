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
import type {
  ControlPanelsContainerProps,
  CustomControlItem,
} from '@superset-ui/chart-controls';
import controlPanel from './controlPanel';

const findControl = (name: string): CustomControlItem | undefined =>
  (controlPanel.controlPanelSections ?? [])
    .flatMap(section => section?.controlSetRows ?? [])
    .flat()
    .find(
      (item): item is CustomControlItem =>
        typeof item === 'object' &&
        item !== null &&
        'name' in item &&
        item.name === name,
    );

const panelProps = (widthMetric: unknown) =>
  ({
    controls: { width_metric: { value: widthMetric } },
  }) as unknown as ControlPanelsContainerProps;

test.each(['min_width', 'max_width'])(
  '%s has no validators, so clearing it never blocks Update chart while hidden',
  name => {
    const control = findControl(name);
    expect(control).toBeDefined();
    expect(control?.config.validators ?? []).toHaveLength(0);
  },
);

test.each(['min_width', 'max_width'])(
  '%s is shown only when a width metric is set',
  name => {
    const visibility = findControl(name)?.config.visibility;
    expect(visibility?.(panelProps('count'), {})).toBe(true);
    expect(visibility?.(panelProps(undefined), {})).toBe(false);
  },
);
