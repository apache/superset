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
import { ComponentProps, RefObject } from 'react';
import copyTextToClipboard from 'src/utils/copy';
import { logging } from '@apache-superset/core/utils';
import { t } from '@apache-superset/core/translation';
import {
  FeatureFlag,
  isFeatureEnabled,
  LatestQueryFormData,
} from '@superset-ui/core';
import { Menu, MenuItem } from '@superset-ui/core/components/Menu';
import { getDashboardPermalink } from 'src/utils/urlUtils';
import EmbedCodeContent from 'src/explore/components/EmbedCodeContent';
import { ModalTrigger } from '@superset-ui/core/components';
import { MenuKeys, RootState } from 'src/dashboard/types';
import { useSelector } from 'react-redux';
import { shallowEqual } from 'src/utils/shallowEqual';
import { hasStatefulCharts } from 'src/dashboard/util/chartStateConverter';
import { isFilterKeyPublishHeld } from 'src/dashboard/util/sharedFilterStateHold';
import { isEmbedded } from 'src/dashboard/util/isEmbedded';
import { getShareableUrl } from 'src/utils/navigationUtils';
import { URL_PARAMS } from 'src/constants';
import {
  buildActiveTabsParam,
  getActiveLeafTabs,
  setReadableSearchParam,
} from 'src/dashboard/util/tabUrlNames';

export interface ShareMenuItemProps extends ComponentProps<
  typeof Menu.SubMenu
> {
  url?: string;
  copyMenuItemTitle: string;
  /** Title of the item copying a readable link to the active tab, if any */
  tabLinkMenuItemTitle?: string;
  emailMenuItemTitle: string;
  emailSubject: string;
  emailBody: string;
  addDangerToast: (message: string) => void;
  addSuccessToast: (message: string) => void;
  dashboardId: string | number;
  dashboardComponentId?: string;
  latestQueryFormData?: LatestQueryFormData;
  maxWidth?: string;
  copyMenuItemRef?: RefObject<HTMLElement>;
  shareByEmailMenuItemRef?: RefObject<HTMLElement>;
  selectedKeys?: string[];
  setOpenKeys?: (keys: string[] | undefined) => void;
  title: string;
  disabled?: boolean;
  /** Offer "copy permalink". Defaults to true. */
  canCopyLink?: boolean;
  /** Offer "share by email". Defaults to true. */
  canShareByEmail?: boolean;
  /** Offer "embed code" (still subject to EmbeddableCharts). Defaults to true. */
  canEmbedCode?: boolean;
  [key: string]: unknown;
}

/**
 * Builds the Share submenu. Returns null when the user may use none of its
 * items, so callers do not render an empty submenu.
 */
export const useShareMenuItems = (
  props: ShareMenuItemProps,
): MenuItem | null => {
  const {
    copyMenuItemTitle,
    tabLinkMenuItemTitle,
    emailMenuItemTitle,
    emailSubject,
    emailBody,
    addDangerToast,
    addSuccessToast,
    dashboardId,
    dashboardComponentId,
    latestQueryFormData,
    maxWidth,
    title,
    disabled,
    canCopyLink = true,
    canShareByEmail = true,
    canEmbedCode = true,
    ...rest
  } = props;
  const sliceExists = !!(
    latestQueryFormData && Object.keys(latestQueryFormData).length > 0
  );
  const isEmbedCodeEnabled = isFeatureEnabled(FeatureFlag.EmbeddableCharts);

  const {
    dataMask,
    activeTabs,
    chartStates,
    sliceEntities,
    layout,
    dashboardSlug,
  } = useSelector(
    (state: RootState) => ({
      dataMask: state.dataMask,
      activeTabs: state.dashboardState.activeTabs,
      chartStates: state.dashboardState.chartStates,
      sliceEntities: state.sliceEntities?.slices,
      layout: state.dashboardLayout?.present,
      dashboardSlug: state.dashboardInfo?.slug,
    }),
    shallowEqual,
  );
  const activeLeafTabs =
    tabLinkMenuItemTitle && layout && !isEmbedded()
      ? getActiveLeafTabs(layout, activeTabs)
      : [];

  // After a shared link's filters failed to load, the dashboard shows the
  // defaults. A permalink made now would share those defaults as if they were
  // the shared view, so say so rather than share a silently different view.
  function warnIfSharingDefaults() {
    if (isFilterKeyPublishHeld()) {
      addDangerToast(
        t(
          'The filters from the link you opened could not be loaded, so this link shares the default view.',
        ),
      );
    }
  }

  async function generateUrl() {
    // Only include chart state for AG Grid tables
    const includeChartState =
      hasStatefulCharts(sliceEntities) &&
      chartStates &&
      Object.keys(chartStates).length > 0;

    const result = await getDashboardPermalink({
      dashboardId,
      dataMask,
      activeTabs,
      anchor: dashboardComponentId,
      chartStates: includeChartState ? chartStates : undefined,
      includeChartState,
    });
    if (!result?.url) {
      throw new Error('Failed to generate permalink URL');
    }
    return result.url;
  }

  async function onCopyLink() {
    try {
      await copyTextToClipboard(generateUrl);
      addSuccessToast(t('Copied to clipboard!'));
      warnIfSharingDefaults();
    } catch (error) {
      logging.error(error);
      addDangerToast(t('Sorry, something went wrong. Try again later.'));
    }
  }

  async function onCopyTabLink() {
    if (!layout) {
      return;
    }
    const search = setReadableSearchParam(
      '',
      URL_PARAMS.activeTabs.name,
      buildActiveTabsParam(layout, activeTabs),
    );
    const tabMeta = layout[activeLeafTabs[activeLeafTabs.length - 1]]?.meta;
    const tabTitle = tabMeta?.text || tabMeta?.defaultText || '';
    try {
      await copyTextToClipboard(async () =>
        getShareableUrl(
          `/dashboard/${dashboardSlug || dashboardId}/?${search}`,
        ),
      );
      addSuccessToast(t('Copied link to the "%s" tab', tabTitle));
    } catch (error) {
      logging.error(error);
      addDangerToast(t('Sorry, something went wrong. Try again later.'));
    }
  }

  async function onShareByEmail() {
    try {
      const encodedBody = encodeURIComponent(
        `${emailBody}${await generateUrl()}`,
      );
      warnIfSharingDefaults();
      const encodedSubject = encodeURIComponent(emailSubject);
      window.location.href = `mailto:?Subject=${encodedSubject}%20&Body=${encodedBody}`;
    } catch (error) {
      logging.error(error);
      addDangerToast(t('Sorry, something went wrong. Try again later.'));
    }
  }

  const children: MenuItem[] = [];

  // Only the dashboard header offers a tab link; the chart share permissions
  // below do not apply to it.
  if (activeLeafTabs.length) {
    children.push({
      key: MenuKeys.CopyTabLink,
      label: tabLinkMenuItemTitle,
      onClick: onCopyTabLink,
    });
  }

  if (canCopyLink) {
    children.push({
      key: MenuKeys.CopyLink,
      label: copyMenuItemTitle,
      onClick: onCopyLink,
    });
  }

  if (canShareByEmail) {
    children.push({
      key: MenuKeys.ShareByEmail,
      label: emailMenuItemTitle,
      onClick: onShareByEmail,
    });
  }

  // Add embed code option if feature is enabled and chart data exists
  if (canEmbedCode && isEmbedCodeEnabled && sliceExists) {
    children.push({
      key: MenuKeys.EmbedCode,
      label: (
        <ModalTrigger
          triggerNode={
            <span data-test="embed-code-button">{t('Embed code')}</span>
          }
          modalTitle={t('Embed code')}
          modalBody={
            <EmbedCodeContent
              formData={latestQueryFormData}
              addDangerToast={addDangerToast}
            />
          }
          maxWidth={maxWidth}
          responsive
        />
      ),
    });
  }

  if (children.length === 0) {
    return null;
  }

  return {
    ...rest,
    type: 'submenu',
    label: title,
    key: MenuKeys.Share,
    disabled,
    children,
  };
};
