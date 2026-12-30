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
import { t } from '@apache-superset/core/translation';
import { styled } from '@apache-superset/core/theme';
import { Checkbox } from '@superset-ui/core/components';
import { CheckboxChangeEvent } from '@superset-ui/core/components/Checkbox/types';
import { Radio, RadioChangeEvent } from '@superset-ui/core/components/Radio';
import {
  COMMON_RANGE_OPTIONS,
  COMMON_RANGE_SET,
  DateFilterTestKey,
  INCLUDE_TODAY_EXTENSION,
  splitIncludeToday,
} from 'src/explore/components/controls/DateFilterControl/utils';
import {
  CommonRangeType,
  FrameComponentProps,
} from 'src/explore/components/controls/DateFilterControl/types';
import { defaultPreset, presetGroup, presetOptions } from './limitFields';

const IncludeTodayWrapper = styled.div`
  margin-top: ${({ theme }) => theme.sizeUnit * 3}px;
`;

export function CommonFrame(props: FrameComponentProps) {
  const presets = props.limits?.presets;
  const customPresets = props.customTimePresets ?? [];
  const { range: strippedValue, includeToday } = splitIncludeToday(props.value);

  const existingPresets = new Set(
    COMMON_RANGE_OPTIONS.map(option => option.value),
  );

  const customOptions = Array.from(new Set(customPresets))
    .filter(preset => !existingPresets.has(preset))
    .map(preset => ({
      value: preset,
      label: preset,
    }));

  const activeOptions = [...COMMON_RANGE_OPTIONS, ...customOptions];

  let commonRange = defaultPreset(COMMON_RANGE_OPTIONS, 'Last week', presets);
  if (
    COMMON_RANGE_SET.has(strippedValue as CommonRangeType) ||
    customPresets.includes(props.value)
  ) {
    commonRange = strippedValue;
  } else {
    props.onChange(commonRange);
  }
  const options = presetOptions(
    activeOptions,
    commonRange,
    presets,
    props.limits,
  );
  const group = presetGroup(props.limits, options);

  // The marker applies to the built-in "Last ..." ranges only: a custom preset
  // can be sub-day (e.g. "Last 5 minutes"), where an end at tomorrow is wrong.
  const supportsIncludeToday = COMMON_RANGE_SET.has(
    commonRange as CommonRangeType,
  );
  const emitChange = (range: string, withToday: boolean) =>
    props.onChange(
      range +
        (withToday && COMMON_RANGE_SET.has(range as CommonRangeType)
          ? INCLUDE_TODAY_EXTENSION
          : ''),
    );

  return (
    <>
      <div
        className="section-title"
        data-test={DateFilterTestKey.CommonFrame}
        id={group.titleId}
      >
        {t('Configure Time Range: Last...')}
      </div>
      <Radio.GroupWrapper
        spaceConfig={{
          direction: 'vertical',
          size: 15,
          align: 'start',
          wrap: false,
        }}
        size="large"
        value={commonRange}
        onChange={(e: RadioChangeEvent) =>
          emitChange(e.target.value, includeToday)
        }
        options={options}
        {...group.groupProps}
      />
      {group.note}
      {supportsIncludeToday && (
        <IncludeTodayWrapper>
          <Checkbox
            checked={includeToday}
            onChange={(e: CheckboxChangeEvent) =>
              emitChange(commonRange, e.target.checked)
            }
          >
            {t('Include today')}
          </Checkbox>
        </IncludeTodayWrapper>
      )}
    </>
  );
}
