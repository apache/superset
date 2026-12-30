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
import { cloneElement, type ReactElement } from 'react';
import { Dropdown } from '@apache-superset/core/components';
import type { NoAnimationDropdownProps } from './types';

export {
  Dropdown,
  IconOrientation,
  MenuDotsDropdown,
} from '@apache-superset/core/components';
export type {
  DropdownProps,
  MenuDotsDropdownProps,
} from '@apache-superset/core/components';
export type { NoAnimationDropdownProps } from './types';

export const NoAnimationDropdown = (props: NoAnimationDropdownProps) => {
  const { children, onBlur, onKeyDown, ...rest } = props;
  const childrenWithProps = cloneElement(children as ReactElement, {
    onBlur,
    onKeyDown,
  });

  return (
    <Dropdown overlayStyle={props.overlayStyle} {...rest}>
      {childrenWithProps}
    </Dropdown>
  );
};
