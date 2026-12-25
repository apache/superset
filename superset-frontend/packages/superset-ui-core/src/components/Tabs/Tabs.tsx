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
import type { FC } from 'react';
import { Tabs as AntdTabs } from 'antd';
import { styled } from '@apache-superset/core/theme';
import { Tabs as CoreTabs } from '@apache-superset/core/components';
import type { TabsProps } from '@apache-superset/core/components';
import { Icons } from '@superset-ui/core/components/Icons';

export type { TabsProps };

const StyledTabPane = styled(AntdTabs.TabPane)``;

// Core's Tabs takes `items` only. Some host tabs are still built from
// `Tabs.TabPane` children, so these Tabs wrap core's and carry the static;
// core's own component stays without it.
const Tabs = Object.assign((props: TabsProps) => <CoreTabs {...props} />, {
  TabPane: StyledTabPane,
});

const StyledEditableTabs = styled(Tabs)`
  ${({ theme, contentStyle }) => `
    .ant-tabs-body-holder {
      background: ${theme.colorBgContainer};
      ${contentStyle}
    }

    & > .ant-tabs-nav {
      margin-bottom: 0;
    }

    .ant-tabs-tab-remove {
      padding-top: 0;
      padding-bottom: 0;
      height: ${theme.sizeUnit * 6}px;
    }
  `}
`;

const StyledCloseOutlined = styled(Icons.CloseOutlined)`
  color: ${({ theme }) => theme.colorIcon};
`;
export const EditableTabs = Object.assign(StyledEditableTabs, {
  TabPane: StyledTabPane,
});

EditableTabs.defaultProps = {
  type: 'editable-card',
  animated: { inkBar: true, tabPane: false },
};

EditableTabs.TabPane.defaultProps = {
  // rc-tabs already wraps closeIcon in its own <button role="tab"
  // aria-label="remove">; this is just decorative content inside it.
  closeIcon: <StyledCloseOutlined iconSize="s" />,
};

export const StyledLineEditableTabs = styled(EditableTabs)`
  &.ant-tabs-card > .ant-tabs-nav .ant-tabs-tab {
    margin: 0 ${({ theme }) => theme.sizeUnit * 4}px;
    padding: ${({ theme }) => `${theme.sizeUnit * 3}px ${theme.sizeUnit}px`};
    background: transparent;
    border: none;
  }

  &.ant-tabs-card > .ant-tabs-nav .ant-tabs-ink-bar {
    visibility: visible;
  }

  .ant-tabs-tab-btn {
    font-size: ${({ theme }) => theme.fontSize}px;

    .editable-title textarea,
    .editable-title input[type='text'] {
      font-size: inherit;
    }
  }

  .ant-tabs-tab-remove {
    margin-left: 0;
    padding-right: 0;
  }

  .ant-tabs-nav-add {
    min-width: unset !important;
    background: transparent !important;
    border: none !important;
  }
`;

export const LineEditableTabs: FC<TabsProps> & {
  TabPane: typeof StyledTabPane;
} = Object.assign(StyledLineEditableTabs, {
  TabPane: StyledTabPane,
});

export default Tabs;
