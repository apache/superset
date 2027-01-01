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
import { useEffect, useMemo, useState } from 'react';
import { t } from '@apache-superset/core/translation';
import {
  isFeatureEnabled,
  FeatureFlag,
  getExtensionsRegistry,
  JsonObject,
} from '@superset-ui/core';
import { styled } from '@apache-superset/core/theme';
import rison from 'rison';
import { Collapse, ListViewCard } from '@superset-ui/core/components';
import { UserWithPermissionsAndRoles } from 'src/types/bootstrapTypes';
import { useIsMobile } from 'src/hooks/useIsMobile';
import { reject } from 'lodash-es';
import {
  dangerouslyGetItemDoNotUse,
  dangerouslySetItemDoNotUse,
  getItem,
  LocalStorageKeys,
  setItem,
} from 'src/utils/localStorageHelpers';
import withToasts from 'src/components/MessageToasts/withToasts';
import { resolveView, useViews } from 'src/core/views';
import { ViewLocations } from 'src/core/viewLocations';
import {
  CardContainer,
  createErrorHandler,
  getRecentActivityObjs,
  getUserEditableObjects,
  loadingCardCount,
  mq,
} from 'src/views/CRUD/utils';
import { Switch } from '@superset-ui/core/components/Switch';
import getBootstrapData from 'src/utils/getBootstrapData';
import { redirect } from 'src/utils/navigationUtils';
import { RoutePaths } from 'src/views/routePaths';
import { TableTab } from 'src/views/CRUD/types';
import SubMenu, { SubMenuProps } from 'src/features/home/SubMenu';
import { VisuallyHidden } from 'src/components/Accessibility';
import { userHasPermission } from 'src/dashboard/util/permissionUtils';
import { findPermission } from 'src/utils/findPermission';
import { WelcomePageLastTab } from 'src/features/home/types';
import ActivityTable from 'src/features/home/ActivityTable';
import ChartTable from 'src/features/home/ChartTable';
import ToastedSavedQueries from 'src/features/home/SavedQueries';
import DashboardTable from 'src/features/home/DashboardTable';

const extensionsRegistry = getExtensionsRegistry();

interface WelcomeProps {
  user: UserWithPermissionsAndRoles;
  addDangerToast: (arg0: string) => void;
}

export interface ActivityData {
  [TableTab.Created]?: JsonObject[];
  [TableTab.Edited]?: JsonObject[];
  [TableTab.Viewed]?: JsonObject[];
  [TableTab.Other]?: JsonObject[];
}

interface LoadingProps {
  cover?: boolean;
}

const DEFAULT_TAB_ARR = ['dashboards', 'charts'];

const WelcomeContainer = styled.div`
  background: ${({ theme }) => theme.colorBgLayout};
  .ant-row.menu {
    margin-top: -15px;

    &:after {
      content: '';
      display: block;
      margin: 0px ${({ theme }) => theme.sizeUnit * 6}px;
      position: relative;
      width: 100%;

      ${mq[1]} {
        margin-top: 5px;
        margin: 0px 2px;
      }
    }

    button {
      padding: 3px 21px;
    }
  }

  .ant-card-meta-description {
    margin-top: ${({ theme }) => theme.sizeUnit}px;
  }

  .ant-card.ant-card-bordered {
    border: 1px solid ${({ theme }) => theme.colorBorder};
  }

  .loading-cards {
    margin-top: ${({ theme }) => theme.sizeUnit * 8}px;

    .ant-card-cover > div {
      height: 168px;
    }
  }
`;

const WelcomeNav = styled.div`
  ${({ theme }) => `
    .switch {
      display: flex;
      flex-direction: row;
      margin: ${theme.sizeUnit * 4}px;
      span {
        display: block;
        margin: ${theme.sizeUnit}px;
        line-height: ${theme.sizeUnit * 3.5}px;
      }
    }
  `}
`;

const bootstrapData = getBootstrapData();

export const LoadingCards = ({ cover }: LoadingProps) => (
  <CardContainer showThumbnails={cover} className="loading-cards">
    {Array.from({ length: loadingCardCount }, (_, index) => (
      <ListViewCard
        key={index}
        cover={cover ? false : <></>}
        description=""
        loading
      />
    ))}
  </CardContainer>
);

function Welcome({ user, addDangerToast }: WelcomeProps) {
  const isNotMobile = !useIsMobile();
  const canReadSavedQueries = userHasPermission(user, 'SavedQuery', 'can_read');
  const canSqlLab = findPermission('can_sqllab', 'Superset', user.roles);
  const userid = user.userId;
  const id = userid!.toString(); // confident that user is not a guest user
  const params = rison.encode({ page_size: 24, distinct: false });
  const recent = `/api/v1/log/recent_activity/?q=${params}`;
  const [activeChild, setActiveChild] = useState('Loading');
  const userKey = dangerouslyGetItemDoNotUse(id, null);
  let defaultChecked = false;
  const isThumbnailsEnabled = isFeatureEnabled(FeatureFlag.Thumbnails);
  if (isThumbnailsEnabled) {
    defaultChecked =
      userKey?.thumbnails === undefined ? true : userKey?.thumbnails;
  }
  const [checked, setChecked] = useState(defaultChecked);
  const [activityData, setActivityData] = useState<ActivityData | null>(null);
  const [chartData, setChartData] = useState<Array<object> | null>(null);
  const [queryData, setQueryData] = useState<Array<object> | null>(null);
  const [dashboardData, setDashboardData] = useState<Array<object> | null>(
    null,
  );
  const [isFetchingActivityData, setIsFetchingActivityData] = useState(true);
  const [refreshKey, setRefreshKey] = useState(0);

  const collapseState = getItem(LocalStorageKeys.HomepageCollapseState, []);
  const [activeState, setActiveState] = useState<Array<string>>(collapseState);

  const handleCollapse = (state: Array<string>) => {
    setActiveState(state);
    setItem(LocalStorageKeys.HomepageCollapseState, state);
  };

  const handleRefreshActivity = () => {
    setRefreshKey(prev => prev + 1);
  };

  const SubmenuExtension = extensionsRegistry.get('home.submenu');
  const WelcomeMessageExtension = extensionsRegistry.get('welcome.message');
  const WelcomeTopExtension = extensionsRegistry.get('welcome.banner');
  const WelcomeMainExtension = extensionsRegistry.get(
    'welcome.main.replacement',
  );

  // Subscribed, not read once: extensions are fetched after this page has
  // rendered, so a one-shot read never sees them.
  const primarySections = useViews(ViewLocations.home.sectionPrimary);
  const contributedSections = useViews(ViewLocations.home.section);

  const [otherTabTitle, otherTabFilters] = useMemo(() => {
    const lastTab = bootstrapData.common?.conf
      .WELCOME_PAGE_LAST_TAB as WelcomePageLastTab;
    const [customTitle, customFilter] = Array.isArray(lastTab)
      ? lastTab
      : [undefined, undefined];
    if (customTitle && customFilter) {
      return [t(customTitle), customFilter];
    }
    if (lastTab === 'all') {
      return [t('All'), []];
    }
    return [
      t('Examples'),
      [
        {
          col: 'created_by',
          opr: 'rel_o_m',
          value: 0,
        },
      ],
    ];
  }, []);

  useEffect(() => {
    if (!otherTabFilters || WelcomeMainExtension) {
      return undefined;
    }
    // Guards against out-of-order responses: if `refreshKey` changes again
    // (e.g. a rapid follow-up delete) before this run's requests resolve,
    // its results are discarded instead of overwriting newer state.
    let isStale = false;
    const activeTab = getItem(LocalStorageKeys.HomepageActivityFilter, null);
    // Collapse state and the initial tab are only restored on first load, so
    // later refreshes update the data without overriding user choices.
    const isInitialLoad = refreshKey === 0;
    if (isInitialLoad) {
      setActiveState(
        collapseState.length > 0 ? collapseState : DEFAULT_TAB_ARR,
      );
    }
    getRecentActivityObjs(user.userId!, recent, addDangerToast, otherTabFilters)
      .then(res => {
        if (isStale) return;
        const data: ActivityData | null = {};
        data[TableTab.Other] = res.other;
        if (res.viewed) {
          const filtered = reject(res.viewed, ['item_url', null]).map(r => r);
          data[TableTab.Viewed] = filtered;
        }
        if (isInitialLoad) {
          if (res.viewed) {
            if (!activeTab) setActiveChild(TableTab.Viewed);
            else setActiveChild(activeTab);
          } else if (!activeTab) setActiveChild(TableTab.Created);
          else setActiveChild(activeTab);
        }
        setActivityData(activityData => ({ ...activityData, ...data }));
      })
      .catch(
        createErrorHandler((errMsg: unknown) => {
          if (isStale) return;
          setActivityData(activityData => ({
            ...activityData,
            [TableTab.Viewed]: [],
          }));
          addDangerToast(
            t('There was an issue fetching your recent activity: %s', errMsg),
          );
        }),
      );

    // Sets other activity data in parallel with recents api call
    const ownSavedQueryFilters = [
      {
        col: 'created_by',
        opr: 'rel_o_m',
        value: `${id}`,
      },
    ];
    Promise.all([
      getUserEditableObjects(id, 'dashboard')
        .then(r => {
          if (!isStale) setDashboardData(r);
          return Promise.resolve();
        })
        .catch(
          createErrorHandler((errMsg: unknown) => {
            if (isStale) return;
            setDashboardData([]);
            addDangerToast(
              t('There was an issue fetching your dashboards: %s', errMsg),
            );
          }),
        ),
      getUserEditableObjects(id, 'chart')
        .then(r => {
          if (!isStale) setChartData(r);
          return Promise.resolve();
        })
        .catch(
          createErrorHandler((errMsg: unknown) => {
            if (isStale) return;
            setChartData([]);
            addDangerToast(
              t('There was an issue fetching your chart: %s', errMsg),
            );
          }),
        ),
      canReadSavedQueries
        ? getUserEditableObjects(id, 'saved_query', ownSavedQueryFilters)
            .then(r => {
              if (!isStale) setQueryData(r);
              return Promise.resolve();
            })
            .catch(
              createErrorHandler((errMsg: unknown) => {
                if (isStale) return;
                setQueryData([]);
                addDangerToast(
                  t(
                    'There was an issue fetching your saved queries: %s',
                    errMsg,
                  ),
                );
              }),
            )
        : Promise.resolve(),
    ]).then(() => {
      if (!isStale) setIsFetchingActivityData(false);
    });

    return () => {
      isStale = true;
    };
  }, [otherTabFilters, refreshKey]);

  const handleToggle = () => {
    setChecked(!checked);
    dangerouslySetItemDoNotUse(id, { thumbnails: !checked });
  };

  useEffect(() => {
    if (!collapseState && queryData?.length) {
      setActiveState(activeState => [...activeState, '4']);
    }
    setActivityData(activityData => ({
      ...activityData,
      Created: [
        ...(chartData?.slice(0, 3) || []),
        ...(dashboardData?.slice(0, 3) || []),
        ...(queryData?.slice(0, 3) || []),
      ],
    }));
  }, [chartData, queryData, dashboardData]);

  useEffect(() => {
    if (!collapseState && activityData?.[TableTab.Viewed]?.length) {
      setActiveState(activeState => ['1', ...activeState]);
    }
  }, [activityData]);

  const isRecentActivityLoading =
    !activityData?.[TableTab.Other] && !activityData?.[TableTab.Viewed];

  const menuData: SubMenuProps = {
    activeChild: 'Home',
    name: t('Home'),
  };

  if (isThumbnailsEnabled) {
    menuData.buttons = [
      {
        name: t('Thumbnails'),
        buttonStyle: 'link',
        component: (
          <WelcomeNav>
            <div className="switch">
              <Switch
                checked={checked}
                onClick={handleToggle}
                aria-label={t('Thumbnails')}
              />
              <span>{t('Thumbnails')}</span>
            </div>
          </WelcomeNav>
        ),
      },
    ];
  }

  return (
    <>
      {SubmenuExtension ? (
        <SubmenuExtension {...menuData} />
      ) : (
        <SubMenu {...menuData} />
      )}
      <WelcomeContainer>
        <VisuallyHidden as="h1">{t('Home')}</VisuallyHidden>
        {WelcomeMessageExtension && <WelcomeMessageExtension />}
        {WelcomeTopExtension && <WelcomeTopExtension />}
        {WelcomeMainExtension && <WelcomeMainExtension />}
        {(!WelcomeTopExtension || !WelcomeMainExtension) && (
          <>
            <Collapse
              activeKey={activeState}
              onChange={handleCollapse}
              ghost
              items={[
                // Ahead of the host's own sections, which is the only thing
                // separating these from `home.section` below.
                ...(primarySections ?? []).map(view => ({
                  key: view.id,
                  label: view.name,
                  children: resolveView(view.id),
                })),
                {
                  key: 'recents',
                  label: t('Recents'),
                  children:
                    activityData &&
                    (activityData[TableTab.Viewed] ||
                      activityData[TableTab.Other] ||
                      activityData[TableTab.Created]) &&
                    activeChild !== 'Loading' ? (
                      <ActivityTable
                        user={{ userId: user.userId! }} // user is definitely not a guest user on this page
                        canSqlLab={canSqlLab}
                        activeChild={activeChild}
                        setActiveChild={setActiveChild}
                        activityData={activityData}
                        isFetchingActivityData={isFetchingActivityData}
                        refreshKey={refreshKey}
                      />
                    ) : (
                      <LoadingCards />
                    ),
                },
                {
                  key: 'dashboards',
                  label: t('Dashboards'),
                  children:
                    !dashboardData || isRecentActivityLoading ? (
                      <LoadingCards cover={checked} />
                    ) : (
                      <DashboardTable
                        user={user}
                        mine={dashboardData}
                        showThumbnails={checked}
                        otherTabData={activityData?.[TableTab.Other]}
                        otherTabFilters={otherTabFilters}
                        otherTabTitle={otherTabTitle}
                        onActivityRefresh={handleRefreshActivity}
                      />
                    ),
                },
                // Hide Charts and Saved queries on mobile - consumption-only mode
                ...(isNotMobile
                  ? [
                      {
                        key: 'charts',
                        label: t('Charts'),
                        children:
                          !chartData || isRecentActivityLoading ? (
                            <LoadingCards cover={checked} />
                          ) : (
                            <ChartTable
                              showThumbnails={checked}
                              user={user}
                              mine={chartData}
                              otherTabData={activityData?.[TableTab.Other]}
                              otherTabFilters={otherTabFilters}
                              otherTabTitle={otherTabTitle}
                              onActivityRefresh={handleRefreshActivity}
                            />
                          ),
                      },
                    ]
                  : []),
                ...(isNotMobile && canReadSavedQueries
                  ? [
                      {
                        key: 'saved-queries',
                        label: t('Saved queries'),
                        children: !queryData ? (
                          <LoadingCards cover={checked} />
                        ) : (
                          <ToastedSavedQueries
                            showThumbnails={checked}
                            user={user}
                            canSqlLab={canSqlLab}
                            mine={queryData}
                            featureFlag={isThumbnailsEnabled}
                          />
                        ),
                      },
                    ]
                  : []),
                // After the host's own, so an extension cannot push the
                // page's primary content below the fold. Collapsed at first,
                // so the component fetches nothing until a reader opens it.
                ...(contributedSections ?? []).map(view => ({
                  key: view.id,
                  label: view.name,
                  children: resolveView(view.id),
                })),
              ]}
            />
          </>
        )}
      </WelcomeContainer>
    </>
  );
}

function WelcomePage({
  user,
  ...props
}: Omit<WelcomeProps, 'user'> & { user?: UserWithPermissionsAndRoles }) {
  const hasUserId = user?.userId != null;

  useEffect(() => {
    if (!hasUserId) {
      // SPA navigation can bypass the welcome view's server-side login check.
      redirect(RoutePaths.HOME);
    }
  }, [hasUserId]);

  return hasUserId ? <Welcome {...props} user={user} /> : null;
}

export default withToasts(WelcomePage);
