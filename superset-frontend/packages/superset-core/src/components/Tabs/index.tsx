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
import { Tabs as AntdTabs, TabsProps as AntdTabsProps } from 'antd';
import type { SerializedStyles } from '@emotion/react';
import { css } from '../../theme';

export interface TabsProps extends AntdTabsProps {
  allowOverflow?: boolean;
  contentHeight?: string | number;
  fullHeight?: boolean;
  contentStyle?: SerializedStyles;
  contentPadding?: SerializedStyles;
}

const StyledTabs = ({
  animated = false,
  allowOverflow = true,
  contentHeight = '100%',
  fullHeight = false,
  tabBarStyle,
  contentStyle,
  contentPadding,
  ...props
}: TabsProps) => (
  <AntdTabs
    animated={animated}
    {...props}
    tabBarStyle={tabBarStyle}
    css={theme => css`
      overflow: ${allowOverflow ? 'visible' : 'hidden'};
      ${fullHeight && 'height: 100%;'}

      .ant-tabs-body-holder {
        overflow: ${allowOverflow ? 'visible' : 'auto'};
        ${fullHeight && 'height: 100%;'}
        ${
          contentHeight &&
          `height: ${typeof contentHeight === 'number' ? `${contentHeight}px` : contentHeight};`
        }
        ${contentPadding}
      }
      .ant-tabs-body {
        ${fullHeight && 'height: 100%;'}
      }
      .ant-tabs-content {
        ${fullHeight && 'height: 100%;'}
        ${contentStyle}
      }
      .ant-tabs-nav {
        margin: 0;
      }
      .ant-tabs-nav-wrap {
        ${
          !(tabBarStyle && 'paddingLeft' in tabBarStyle)
            ? `padding: 0 ${theme.sizeUnit * 4}px;`
            : ''
        }
      }
      .ant-tabs-tab {
        flex: 1 1 auto;

        .short-link-trigger.btn {
          padding: 0 ${theme.sizeUnit}px;
          & > .fa.fa-link {
            top: 0;
          }
        }
      }
      .ant-tabs-tab-btn {
        display: flex;
        flex: 1 1 auto;
        align-items: center;
        justify-content: center;
        font-size: ${theme.fontSizeSM}px;
        text-align: center;
        user-select: none;
        .required {
          margin-left: ${theme.sizeUnit / 2}px;
          color: ${theme.colorError};
        }
        &:focus-visible {
          box-shadow: none;
        }
      }
    `}
  />
);

/**
 * Superset's tabs, given their panes as `items`. Antd's `Tabs.TabPane`
 * children are deprecated in favor of `items`, so it is not part of them.
 */
const Tabs = StyledTabs;

export { Tabs };
export default Tabs;
