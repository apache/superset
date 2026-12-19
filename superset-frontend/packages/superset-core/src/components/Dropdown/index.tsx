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
import { ReactElement, cloneElement, forwardRef } from 'react';
import { EllipsisOutlined } from '@ant-design/icons';
import { Dropdown as AntdDropdown, DropdownProps } from 'antd';
import { getFontSize, styled, useTheme } from '../../theme';
import { t } from '../../translation';
import {
  IconOrientation,
  type NoAnimationDropdownProps,
  type MenuDotsDropdownProps,
} from './types';

const MenuDots = styled.div`
  width: ${({ theme }) => theme.sizeUnit * 0.75}px;
  height: ${({ theme }) => theme.sizeUnit * 0.75}px;
  border-radius: 50%;
  background-color: ${({ theme }) => theme.colorFill};

  font-weight: ${({ theme }) => theme.fontWeightNormal};
  display: inline-flex;
  position: relative;

  &:hover {
    background-color: ${({ theme }) => theme.colorPrimary};

    &::before,
    &::after {
      background-color: ${({ theme }) => theme.colorPrimary};
    }
  }

  &::before,
  &::after {
    position: absolute;
    content: ' ';
    width: ${({ theme }) => theme.sizeUnit * 0.75}px;
    height: ${({ theme }) => theme.sizeUnit * 0.75}px;
    border-radius: 50%;
    background-color: ${({ theme }) => theme.colorFill};
  }

  &::before {
    top: ${({ theme }) => theme.sizeUnit}px;
  }

  &::after {
    bottom: ${({ theme }) => theme.sizeUnit}px;
  }
`;

const MenuDotsWrapper = styled.button`
  display: flex;
  align-items: center;
  padding: ${({ theme }) => theme.sizeUnit * 2}px;
  padding-left: ${({ theme }) => theme.sizeUnit}px;
  border: none;
  background: transparent;
  cursor: pointer;
`;

const HorizontalDots = () => {
  const theme = useTheme();
  return (
    <EllipsisOutlined
      style={{ fontSize: `${getFontSize(theme, 'xl')}px` }}
      data-test="ellipsis"
    />
  );
};

const RenderIcon = (
  iconOrientation: IconOrientation = IconOrientation.Vertical,
) =>
  iconOrientation === IconOrientation.Horizontal ? (
    <HorizontalDots />
  ) : (
    <MenuDots />
  );

export const MenuDotsDropdown = forwardRef<
  HTMLButtonElement,
  MenuDotsDropdownProps
>(({ overlay, iconOrientation = IconOrientation.Vertical, ...rest }, ref) => (
  <AntdDropdown popupRender={() => overlay} {...rest}>
    <MenuDotsWrapper
      ref={ref}
      type="button"
      aria-label={t('Actions')}
      data-test="dropdown-trigger"
    >
      {RenderIcon(iconOrientation)}
    </MenuDotsWrapper>
  </AntdDropdown>
));

MenuDotsDropdown.displayName = 'MenuDotsDropdown';

export const NoAnimationDropdown = (props: NoAnimationDropdownProps) => {
  const { children, onBlur, onKeyDown, ...rest } = props;
  const childrenWithProps = cloneElement(children as ReactElement, {
    onBlur,
    onKeyDown,
  });

  return (
    <AntdDropdown autoFocus overlayStyle={props.overlayStyle} {...rest}>
      {childrenWithProps}
    </AntdDropdown>
  );
};

export const Dropdown = (props: DropdownProps) => (
  <AntdDropdown autoFocus {...props} />
);

export { IconOrientation };
export type { DropdownProps, NoAnimationDropdownProps, MenuDotsDropdownProps };
