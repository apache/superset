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
import type { AriaAttributes } from 'react';
import {
  Radio as AntRadio,
  type CheckboxOptionType,
  type RadioGroupProps,
} from 'antd';

import { Space, type SpaceProps } from '../Space';
import { withNonTextContrast } from '../AntdThemeProvider/NonTextContrastProvider';

const keepDisabled = { keepDisabledColors: true };

const AntRadioGroup = withNonTextContrast(AntRadio.Group, keepDisabled);

export type RadioGroupWrapperProps = Omit<RadioGroupProps, 'options'> & {
  spaceConfig?: {
    direction?: SpaceProps['direction'];
    size?: SpaceProps['size'];
    align?: SpaceProps['align'];
    wrap?: SpaceProps['wrap'];
  };
  options: (CheckboxOptionType &
    Pick<AriaAttributes, 'aria-invalid' | 'aria-describedby'>)[];
};

const RadioGroup = ({
  spaceConfig,
  options,
  ...props
}: RadioGroupWrapperProps) => {
  const content = options.map(
    (option: RadioGroupWrapperProps['options'][number]) => (
      <AntRadio
        key={option.value}
        value={option.value}
        disabled={option.disabled}
        aria-invalid={option['aria-invalid']}
        aria-describedby={option['aria-describedby']}
      >
        {option.label}
      </AntRadio>
    ),
  );
  return (
    <AntRadioGroup {...props}>
      {spaceConfig ? <Space {...spaceConfig}>{content}</Space> : content}
    </AntRadioGroup>
  );
};
export const Radio = Object.assign(
  withNonTextContrast(AntRadio, keepDisabled),
  {
    Group: AntRadioGroup,
    GroupWrapper: RadioGroup,
    Button: withNonTextContrast(AntRadio.Button, keepDisabled),
  },
);
export type {
  RadioChangeEvent,
  RadioGroupProps,
  RadioProps,
  CheckboxOptionType,
} from 'antd';
