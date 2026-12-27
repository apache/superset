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
  ControlPanelSectionConfig,
  ControlSetItem,
  ControlSetRow,
  isCustomControlItem,
  sections,
} from '@superset-ui/chart-controls';
import controlPanel from '../src/controlPanel';

test('includes the legacy timeseries Time section (buildQuery can be is_timeseries)', () => {
  expect(controlPanel.controlPanelSections).toContain(
    sections.legacyTimeseriesTime,
  );
});

function getControlNames(): string[] {
  const names: string[] = [];
  controlPanel.controlPanelSections?.forEach(
    (section: ControlPanelSectionConfig | null) => {
      section?.controlSetRows?.forEach((row: ControlSetRow) => {
        row.forEach((item: ControlSetItem) => {
          if (isCustomControlItem(item)) {
            names.push(item.name);
          }
        });
      });
    },
  );
  return names;
}

function getAdvancedAnalyticsSection(): ControlPanelSectionConfig {
  const section = controlPanel.controlPanelSections?.find(
    candidate => candidate?.label === 'Advanced Analytics',
  );
  if (!section) {
    throw new Error('Advanced Analytics section not found');
  }
  return section;
}

test('offers the Resample controls (applied client-side for Advanced Analytics)', () => {
  const names = getControlNames();
  expect(names).toContain('resample_rule');
  expect(names).toContain('resample_method');
});

test('shows the Advanced Analytics section only for the Advanced Analytics option', () => {
  const { visibility } = getAdvancedAnalyticsSection();
  expect(visibility).toBeDefined();
  const isVisible = (value: string) =>
    visibility!(
      {
        controls: { time_series_option: { value } },
      } as unknown as Parameters<NonNullable<typeof visibility>>[0],
      {},
    );
  expect(isVisible('adv_anal')).toBe(true);
  expect(isVisible('not_time')).toBe(false);
  expect(isVisible('time_series')).toBe(false);
});

test('keeps the Rolling Window controls (applied client-side for Advanced Analytics)', () => {
  const names = getControlNames();
  expect(names).toContain('rolling_type');
  expect(names).toContain('rolling_periods');
  expect(names).toContain('min_periods');
});
