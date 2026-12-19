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
import { css, styled } from '@apache-superset/core/theme';
import { ReactElement } from 'react';
import { Menu as AntdMenu } from 'antd';
import { Menu } from '@apache-superset/core/components';

export { Menu } from '@apache-superset/core/components';
export type {
  ItemType,
  MenuItem,
  MenuItemType,
  MenuMode,
  MenuProps,
} from '@apache-superset/core/components';

export enum MenuItemKeyEnum {
  MenuItem = 'menu-item',
  SubMenu = 'submenu',
  SubMenuItem = 'submenu-item',
}

export type AntdMenuTypeRef = {
  current: { props: { parentMenu: typeof AntdMenu } };
};

export type AntdMenuItemType = ReactElement & {
  ref: AntdMenuTypeRef;
  type: { displayName: string; isSubMenu: number };
};

export type MenuItemChildType = AntdMenuItemType;

const StyledNav = styled(AntdMenu)`
  ${({ theme }) => css`
    border-bottom: 0;
    line-height: ${theme.lineHeight};

    &.ant-menu-horizontal {
      display: flex;
      align-items: center;
      height: auto;
      gap: 0;

      > .ant-menu-item {
        height: 100%;
        display: flex;
        align-items: center;
        margin: 0;
        padding: ${theme.sizeUnit * 2}px ${theme.sizeUnit * 4}px;
        ::after {
          content: '';
          position: absolute;
          width: 98%;
          height: 2px;
          background-color: ${theme.colorPrimaryBorderHover};
          bottom: ${theme.sizeUnit / 4}px;
          left: 0;
          transform: scale(0);
          transition: 0.2s all ease-out;
        }
        :hover::after {
          transform: scale(1);
        }
      }

      > .ant-menu-item-selected::after {
        transform: scale(1);
      }
    }

    &.ant-menu-vertical {
      border-inline-end: none;
      width: 100%;
    }
  `}
`;

// The navbar's menu, on the same items as the menu extensions get.
export const MainNav = Object.assign(StyledNav, {
  Item: Menu.Item,
  SubMenu: Menu.SubMenu,
  Divider: AntdMenu.Divider,
  ItemGroup: AntdMenu.ItemGroup,
});
