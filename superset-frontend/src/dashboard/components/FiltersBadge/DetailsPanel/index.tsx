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
import { KeyboardEvent, RefObject, useEffect, useRef, useState } from 'react';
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
  popoverTriggerRef: RefObject<HTMLButtonElement>;
  setPopoverVisible: (visible: boolean) => void;
}

const DetailsPanelPopover = ({
  appliedCrossFilterIndicators = [],
  appliedIndicators = [],
  incompatibleIndicators = [],
  onHighlightFilterSource,
  children,
  popoverVisible,
  popoverTriggerRef,
  setPopoverVisible,
}: DetailsPanelProps) => {
  const activeTabs = useSelector<RootState>(
    state => state.dashboardState?.activeTabs,
  );
  const [isPinned, setIsPinned] = useState(false);
  const isHoveringRef = useRef(false);
  const openedByHoverRef = useRef(false);
  const clickedSinceEnterRef = useRef(false);
  const suppressNextCloseRef = useRef(false);

  const resetInteractionState = () => {
    openedByHoverRef.current = false;
    clickedSinceEnterRef.current = false;
    suppressNextCloseRef.current = false;
    setIsPinned(false);
  };

  useEffect(() => {
    openedByHoverRef.current = false;
    clickedSinceEnterRef.current = false;
    suppressNextCloseRef.current = false;
    setIsPinned(false);
    setPopoverVisible(false);
  }, [activeTabs, setPopoverVisible]);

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
    resetInteractionState();
    popoverTriggerRef?.current?.focus();
    setPopoverVisible(false);
  };

  const handleMouseEnter = () => {
    isHoveringRef.current = true;
  };

  const handleMouseLeave = () => {
    isHoveringRef.current = false;
    clickedSinceEnterRef.current = false;
  };

  const handleTriggerClickCapture = () => {
    if (!popoverVisible) {
      openedByHoverRef.current = false;
      clickedSinceEnterRef.current = true;
      suppressNextCloseRef.current = false;
      setIsPinned(true);
    } else if (openedByHoverRef.current) {
      // Pin a hover-opened popover instead of immediately closing on first click.
      openedByHoverRef.current = false;
      suppressNextCloseRef.current = true;
      setIsPinned(true);
    } else {
      resetInteractionState();
    }
  };

  const handleOpenChange = (visible: boolean) => {
    if (!visible && suppressNextCloseRef.current) {
      suppressNextCloseRef.current = false;
      return;
    }
    if (visible && !popoverVisible) {
      openedByHoverRef.current =
        !clickedSinceEnterRef.current && isHoveringRef.current;
      clickedSinceEnterRef.current = false;
    } else if (!visible) {
      resetInteractionState();
    }
    setPopoverVisible(visible);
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

  return (
    <NoAnimationDropdown
      popupRender={() => (
        <Menu
          selectable={false}
          items={menuItems}
          onClick={({ key, domEvent }) => {
            // Mouse clicks are handled by the FilterIndicator button itself;
            // keyboard activation lands on the menu item instead.
            const indicator = indicatorsByItemKey.get(key);
            if (indicator && 'key' in domEvent) {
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
      )}
      overlayStyle={{
        zIndex: 1001,
        animationDuration: '0s',
        minWidth: 200,
        maxWidth: 300,
      }}
      trigger={isPinned ? ['click'] : ['hover', 'click']}
      open={popoverVisible}
      onOpenChange={handleOpenChange}
      placement="bottomRight"
    >
      {/* eslint-disable-next-line jsx-a11y/no-static-element-interactions, jsx-a11y/mouse-events-have-key-events */}
      <span
        onMouseEnter={handleMouseEnter}
        onMouseLeave={handleMouseLeave}
        onClickCapture={handleTriggerClickCapture}
      >
        {children}
      </span>
    </NoAnimationDropdown>
  );
};

export default DetailsPanelPopover;
