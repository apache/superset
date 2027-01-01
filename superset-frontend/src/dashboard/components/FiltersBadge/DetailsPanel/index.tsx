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
import { NoAnimationDropdown, Tooltip } from '@superset-ui/core/components';
import { Icons } from '@superset-ui/core/components/Icons';
import { styled } from '@apache-superset/core/theme';
import HiddenFiltersInfoButton from 'src/dashboard/components/nativeFilters/FilterBar/HiddenFilters/HiddenFiltersInfoButton';
import {
  getHiddenFiltersNoteText,
  getHiddenFiltersTooltip,
} from 'src/dashboard/components/nativeFilters/hiddenFilterUtils';
import { Indicator } from 'src/dashboard/components/nativeFilters/selectors';
import FilterIndicator from 'src/dashboard/components/FiltersBadge/FilterIndicator';
import { RootState } from 'src/dashboard/types';

export interface DetailsPanelProps {
  appliedCrossFilterIndicators: Indicator[];
  appliedIndicators: Indicator[];
  incompatibleIndicators?: Indicator[];
  /** Hidden filters narrowing this chart; viewers only get the count. */
  hiddenFiltersCount?: number;
  onHighlightFilterSource: (path: string[]) => void;
  children: JSX.Element;
  popoverVisible: boolean;
  popoverPinned?: boolean;
  popoverTriggerRef: RefObject<HTMLButtonElement>;
  setPopoverVisible: (visible: boolean) => void;
  setPopoverPinned?: (pinned: boolean) => void;
}

const MutedLine = styled.div`
  ${({ theme }) => `
    display: flex;
    align-items: center;
    gap: ${theme.sizeUnit}px;
    color: ${theme.colorTextSecondary};
    font-size: ${theme.fontSizeSM}px;
    cursor: default;
  `}
`;

const HiddenFiltersLine = ({ count }: { count: number }) => (
  <Tooltip
    title={getHiddenFiltersTooltip()}
    placement="left"
    trigger={['hover', 'focus']}
  >
    <MutedLine data-test="chart-hidden-filters-note">
      <Icons.EyeInvisibleOutlined iconSize="s" aria-hidden />
      <span>{getHiddenFiltersNoteText(count)}</span>
      <HiddenFiltersInfoButton
        tooltip={getHiddenFiltersTooltip()}
        ownTooltip={false}
        data-test="chart-hidden-filters-info"
      />
    </MutedLine>
  </Tooltip>
);

const DetailsPanelPopover = ({
  appliedCrossFilterIndicators = [],
  appliedIndicators = [],
  incompatibleIndicators = [],
  hiddenFiltersCount = 0,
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
      // Matches the badge, which also counts hidden filters.
      label: t(
        'Applied filters (%d)',
        appliedIndicators.length + hiddenFiltersCount,
      ),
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

  if (hiddenFiltersCount > 0) {
    if (menuItems.length > 0) {
      menuItems.push({ type: 'divider' });
    }
    menuItems.push({
      key: 'hidden-filters-note',
      label: <HiddenFiltersLine count={hiddenFiltersCount} />,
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
      )}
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
