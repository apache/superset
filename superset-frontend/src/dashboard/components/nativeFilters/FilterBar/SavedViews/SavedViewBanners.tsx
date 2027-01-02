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
import { Fragment } from 'react';
import { t } from '@apache-superset/core/translation';
import { css, useTheme } from '@apache-superset/core/theme';
import { Alert } from '@apache-superset/core/components';
import { Button } from '@superset-ui/core/components';
import { addDangerToast } from 'src/components/MessageToasts/actions';
import {
  applyDashboardDefault,
  dismissDefaultViewBanner,
  dismissPartialApply,
  updateSavedViewFilters,
} from 'src/dashboard/actions/savedViews';
import type { SkippedFilter } from './types';
import { useSavedViews } from './useSavedViews';
import { formatSkippedValues } from './utils';

const describeSkipped = (skipped: SkippedFilter, viewName: string) =>
  skipped.reason === 'filter_removed'
    ? t('was removed from this dashboard after you saved “%s”.', viewName)
    : skipped.values.length === 1
      ? t('%s no longer exists.', formatSkippedValues(skipped.values))
      : t('%s no longer exist.', formatSkippedValues(skipped.values));

/**
 * Notices shown above the dashboard about the applied saved view: which of its
 * selections could not be applied, or that the dashboard opened with the
 * user's default view.
 */
export default function SavedViewBanners() {
  const theme = useTheme();
  const {
    available,
    dashboardId,
    activeView,
    openedWithDefault,
    partialApply,
    dispatch,
  } = useSavedViews();
  if (!available) return null;

  const linkButtonCss = css`
    padding: 0;
    height: auto;
    vertical-align: baseline;
    font-weight: ${theme.fontWeightStrong};
    text-decoration: underline;
  `;
  const bannerCss = css`
    margin: ${theme.sizeUnit * 2}px ${theme.sizeUnit * 4}px 0;
  `;

  if (partialApply) {
    return (
      <Alert
        type="warning"
        showIcon
        closable
        css={bannerCss}
        data-test="saved-view-partial-apply"
        onClose={() => dispatch(dismissPartialApply())}
        action={
          <Button
            buttonStyle="link"
            css={linkButtonCss}
            onClick={() =>
              dispatch(
                updateSavedViewFilters(dashboardId, partialApply.viewId),
              ).catch(() =>
                dispatch(addDangerToast(t('The view could not be updated.'))),
              )
            }
          >
            {t('Update view')}
          </Button>
        }
      >
        {partialApply.skipped.map(skipped => (
          <Fragment key={skipped.filter_id}>
            <strong>{skipped.filter_name}</strong>{' '}
            {describeSkipped(skipped, partialApply.viewName)}{' '}
          </Fragment>
        ))}
        {t('The rest of the view was applied.')}
      </Alert>
    );
  }

  if (openedWithDefault && activeView?.is_default) {
    return (
      <Alert
        type="info"
        showIcon={false}
        closable
        css={bannerCss}
        data-test="saved-view-default-banner"
        onClose={() => dispatch(dismissDefaultViewBanner())}
      >
        {t('Showing your default view')} <strong>{activeView.name}</strong>
        {' · '}
        <Button
          buttonStyle="link"
          css={linkButtonCss}
          onClick={() => dispatch(applyDashboardDefault(dashboardId))}
        >
          {t('Show dashboard default')}
        </Button>
      </Alert>
    );
  }
  return null;
}
