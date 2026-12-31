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
import { KeyboardEvent, RefObject, useEffect } from 'react';
import { useSelector } from 'react-redux';
import { t } from '@apache-superset/core/translation';
import { Menu, MenuProps } from '@superset-ui/core/components/Menu';
import { NoAnimationDropdown } from '@superset-ui/core/components';
import { Indicator } from 'src/dashboard/components/nativeFilters/selectors';
import FilterIndicator from 'src/dashboard/components/FiltersBadge/FilterIndicator';
import { RootState } from 'src/dashboard/types';

export interface DetailsPanelProps {
  appliedCrossFilterIndicators: Indicator[];
  appliedIndicators: Indicator[];
  incompatibleIndicators?: Indicator[];
  onHighlightFilterSource: (path: string[]) => void;
  children: JSX.Element;
  popoverVisible: boolean;
  popoverPinned?: boolean;
  popoverTriggerRef: RefObject<HTMLButtonElement>;
  setPopoverVisible: (visible: boolean) => void;
  setPopoverPinned?: (pinned: boolean) => void;
}

const DetailsPanelPopover = ({
  appliedCrossFilterIndicators = [],
  appliedIndicators = [],
  incompatibleIndicators = [],
  onHighlightFilterSource,
  children,
  popoverVisible,
  popoverPinned = false,
  popoverTriggerRef,
  setPopoverVisible,
  setPopoverPinned,
}: DetailsPanelProps) => {
  const activeTabs = useSelector<RootState>(
    state => state.dashboardState?.activeTabs,
  );

  useEffect(() => {
    setPopoverPinned?.(false);
    setPopoverVisible(false);
  }, [activeTabs, setPopoverPinned, setPopoverVisible]);

  const indicatorKey = (indicator: Indicator): string =>
    `${indicator.column} - ${indicator.name} - ${indicator.path?.join('>') ?? ''}`;

  const indicatorsByItemKey = new Map<string, Indicator>();
  const toMenuItem = (prefix: string, indicator: Indicator) => {
    const key = `${prefix}-${indicatorKey(indicator)}`;
    indicatorsByItemKey.set(key, indicator);
    return {
      key,
      label: (
        <FilterIndicator
          indicator={indicator}
          onClick={onHighlightFilterSource}
        />
      ),
    };
  };

  const closeAndFocusTrigger = () => {
    setPopoverPinned?.(false);
    popoverTriggerRef?.current?.focus();
    setPopoverVisible(false);
  };

  const menuItems: MenuProps['items'] = [];

  if (appliedCrossFilterIndicators.length > 0) {
    menuItems.push({
      key: 'grp-cross',
      type: 'group',
      label: t(
        'Applied cross-filters (%d)',
        appliedCrossFilterIndicators.length,
      ),
      children: appliedCrossFilterIndicators.map(indicator =>
        toMenuItem('cross', indicator),
      ),
    });
  }

  if (appliedIndicators.length > 0) {
    if (appliedCrossFilterIndicators.length > 0) {
      menuItems.push({ type: 'divider' });
    }
    menuItems.push({
      key: 'grp-applied',
      type: 'group',
      label: t('Applied filters (%d)', appliedIndicators.length),
      children: appliedIndicators.map(indicator =>
        toMenuItem('applied', indicator),
      ),
    });
  }

  if (incompatibleIndicators.length > 0) {
    if (
      appliedCrossFilterIndicators.length > 0 ||
      appliedIndicators.length > 0
    ) {
      menuItems.push({ type: 'divider' });
    }
    menuItems.push({
      key: 'grp-incompatible',
      type: 'group',
      label: t('Incompatible filters (%d)', incompatibleIndicators.length),
      children: incompatibleIndicators.map(indicator =>
        toMenuItem('incompatible', indicator),
      ),
    });
  }

  // Hoisted out of `popupRender` for the nested-component lint rule
  // (see #45312). It must stay a bare `Menu` element -- antd clones the
  // popup element with a ref it calls `focus()` on for autoFocus, and a
  // wrapper component without `forwardRef` would drop that ref.
  const menu = (
    <Menu
      selectable={false}
      items={menuItems}
      onClick={({ key, domEvent }) => {
        // Mouse clicks are handled by the FilterIndicator button itself;
        // keyboard activation lands on the menu item instead.
        const indicator = indicatorsByItemKey.get(key);
        if (indicator && 'key' in domEvent) {
          domEvent.preventDefault();
          onHighlightFilterSource([
            ...(indicator.path ?? []),
            `LABEL-${indicator.column}`,
          ]);
        }
        closeAndFocusTrigger();
      }}
      onKeyDown={(event: KeyboardEvent<HTMLElement>) => {
        if (event.key === 'Escape') {
          closeAndFocusTrigger();
        }
      }}
    />
  );

  return (
    <NoAnimationDropdown
      popupRender={() => menu}
      overlayStyle={{
        zIndex: 1001,
        animationDuration: '0s',
        minWidth: 200,
        maxWidth: 300,
      }}
      trigger={popoverVisible && popoverPinned ? ['click'] : ['hover']}
      open={popoverVisible}
      onOpenChange={visible => {
        setPopoverPinned?.(false);
        setPopoverVisible(visible);
      }}
      placement="bottomRight"
    >
      <span>{children}</span>
    </NoAnimationDropdown>
  );
};

export default DetailsPanelPopover;
