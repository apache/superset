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

// The Advanced Analytics section used to offer Time Comparison (Time Shift
// + Calculation type) and Resample (Rule + Method) controls, but nothing in
// the plugin consumed them: buildQuery never sent time_offsets or
// post-processing operators for them, transformProps/transformData never
// read them, and the backend QueryObject no longer supports them as query
// fields. Setting them silently changed nothing, so they were removed.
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

test('does not offer Time Comparison or Resample controls (nothing consumes them)', () => {
  const names = getControlNames();
  expect(names).not.toContain('time_compare');
  expect(names).not.toContain('comparison_type');
  expect(names).not.toContain('resample_rule');
  expect(names).not.toContain('resample_method');
});

test('keeps the Rolling Window controls (applied client-side for Advanced Analytics)', () => {
  const names = getControlNames();
  expect(names).toContain('rolling_type');
  expect(names).toContain('rolling_periods');
  expect(names).toContain('min_periods');
});
