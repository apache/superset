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
import { Radio } from '@superset-ui/core/components/Radio';
import {
  COMMON_RANGE_OPTIONS,
  COMMON_RANGE_SET,
  DateFilterTestKey,
  INCLUDE_TODAY_EXTENSION,
} from 'src/explore/components/controls/DateFilterControl/utils';
import {
  CommonRangeType,
  FrameComponentProps,
} from 'src/explore/components/controls/DateFilterControl/types';

const IncludeTodayWrapper = styled.div`
  margin-top: ${({ theme }) => theme.sizeUnit * 3}px;
`;

export function CommonFrame(props: FrameComponentProps) {
  const includeToday = props.value.includes(INCLUDE_TODAY_EXTENSION);
  const strippedValue = props.value.replace(INCLUDE_TODAY_EXTENSION, '');

  let commonRange = 'Last week';
  if (COMMON_RANGE_SET.has(strippedValue as CommonRangeType)) {
    commonRange = strippedValue;
  } else {
    props.onChange(commonRange);
  }

  const emitChange = (range: string, withToday: boolean) =>
    props.onChange(range + (withToday ? INCLUDE_TODAY_EXTENSION : ''));

  return (
    <>
      <div className="section-title" data-test={DateFilterTestKey.CommonFrame}>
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
        onChange={(e: any) => emitChange(e.target.value, includeToday)}
        options={COMMON_RANGE_OPTIONS}
      />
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
    </>
  );
}
