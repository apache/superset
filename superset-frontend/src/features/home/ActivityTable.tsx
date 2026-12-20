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
import { useEffect, useState } from 'react';
import { extendedDayjs } from '@superset-ui/core/utils/dates';
import { t } from '@apache-superset/core/translation';
import { styled } from '@apache-superset/core/theme';
import { setItem, LocalStorageKeys } from 'src/utils/localStorageHelpers';
import { Link } from 'react-router-dom';
import { ListViewCard } from '@superset-ui/core/components';
import { Dashboard, SavedQueryObject, TableTab } from 'src/views/CRUD/types';
import { ActivityData, LoadingCards } from 'src/pages/Home';
import {
  CardContainer,
  CardStyles,
  getEditedObjects,
} from 'src/views/CRUD/utils';
import { Chart } from 'src/types/Chart';
import { Icons } from '@superset-ui/core/components/Icons';
import { useIsMobile } from 'src/hooks/useIsMobile';
import SubMenu from './SubMenu';
import EmptyState from './EmptyState';
import { WelcomeTable, RecentActivity } from './types';

interface RecentSlice extends RecentActivity {
  item_type: 'slice';
}

interface RecentDashboard extends RecentActivity {
  item_type: 'dashboard';
}

/**
 * Recent activity objects fetched by `getRecentActivityObjs`.
 */
type ActivityObject =
  | RecentSlice
  | RecentDashboard
  | Chart
  | Dashboard
  | SavedQueryObject;

interface ActivityProps {
  canSqlLab: boolean;
  user: {
    userId: string | number;
  };
  activeChild: string;
  setActiveChild: (arg0: string) => void;
  activityData: ActivityData;
  isFetchingActivityData: boolean;
  /** Bumped by the parent after a delete, so the Edited tab refetches too. */
  refreshKey?: number;
}

const Styles = styled.div`
  .recentCards {
    max-height: none;
    grid-gap: ${({ theme }) => `${theme.sizeUnit * 4}px`};
  }
`;

const UNTITLED = t('[Untitled]');
const UNKNOWN_TIME = t('Unknown');

// Dashboards are the only activity entities viewable in the mobile
// consumption experience; charts and saved queries link to unsupported views
const isDashboardEntity = (entity: ActivityObject) =>
  'dashboard_title' in entity ||
  ('item_type' in entity && entity.item_type === 'dashboard');

const getEntityTitle = (entity: ActivityObject) => {
  // Entities from the chart/dashboard APIs carry a locale-resolved name
  // alongside the canonical one; entities from the activity log arrive with
  // item_title already resolved.
  if ('dashboard_title' in entity) {
    const localized =
      'localized_title' in entity ? entity.localized_title : undefined;
    return localized || entity.dashboard_title || UNTITLED;
  }
  if ('slice_name' in entity) {
    const localized =
      'localized_name' in entity ? entity.localized_name : undefined;
    return localized || entity.slice_name || UNTITLED;
  }
  if ('label' in entity) return entity.label || UNTITLED;
  return entity.item_title || UNTITLED;
};

const getEntityIcon = (entity: ActivityObject) => {
  if ('sql' in entity) return <Icons.ConsoleSqlOutlined />;
  const url = 'item_url' in entity ? entity.item_url : entity.url;
  if (url?.includes('dashboard')) {
    return <Icons.DashboardOutlined />;
  }
  if (url?.includes('explore')) {
    return <Icons.BarChartOutlined />;
  }
  return null;
};

const getEntityUrl = (entity: ActivityObject) => {
  if ('sql' in entity) return `/sqllab?savedQueryId=${entity.id}`;
  if ('url' in entity) return entity.url;
  return entity.item_url;
};

const getEntityLastActionOn = (entity: ActivityObject) => {
  if ('time' in entity) {
    return t('Viewed %s', (extendedDayjs(entity.time) as any).fromNow());
  }

  let time: number | string | undefined | null;
  if (entity.changed_on_delta_humanized != null) {
    return t('Modified %s', entity.changed_on_delta_humanized);
  }
  if ('changed_on' in entity) time = entity.changed_on;
  if ('changed_on_utc' in entity) time = entity.changed_on_utc;
  return t(
    'Modified %s',
    time == null ? UNKNOWN_TIME : (extendedDayjs(time) as any).fromNow(),
  );
};

export default function ActivityTable({
  activeChild,
  setActiveChild,
  activityData,
  user,
  canSqlLab,
  isFetchingActivityData,
  refreshKey,
}: ActivityProps) {
  const [editedCards, setEditedCards] = useState<ActivityData[]>();
  const [isFetchingEditedCards, setIsFetchingEditedCards] = useState(false);
  const isMobile = useIsMobile();

  useEffect(() => {
    let isMounted = true;

    if (activeChild === TableTab.Edited) {
      setIsFetchingEditedCards(true);
      getEditedObjects(user.userId).then(r => {
        if (!isMounted) return;
        // `getEditedObjects` swallows errors via `.catch(err => err)` and
        // returns the raw error object, which has no `editedChart` /
        // `editedDash` arrays. Guard against that so spreading can't throw.
        const editedChart = Array.isArray(r?.editedChart) ? r.editedChart : [];
        const editedDash = Array.isArray(r?.editedDash) ? r.editedDash : [];
        setEditedCards([...editedChart, ...editedDash]);
        setIsFetchingEditedCards(false);
      });
    }

    return () => {
      isMounted = false;
      setIsFetchingEditedCards(false);
    };
  }, [activeChild, user.userId, refreshKey]);

  const tabs = [
    {
      name: TableTab.Edited,
      label: t('Edited'),
      onClick: () => {
        setActiveChild(TableTab.Edited);
        setItem(LocalStorageKeys.HomepageActivityFilter, TableTab.Edited);
      },
    },
    {
      name: TableTab.Created,
      label: t('Created'),
      onClick: () => {
        setActiveChild(TableTab.Created);
        setItem(LocalStorageKeys.HomepageActivityFilter, TableTab.Created);
      },
    },
  ];

  if (activityData?.[TableTab.Viewed]) {
    tabs.unshift({
      name: TableTab.Viewed,
      label: t('Viewed'),
      onClick: () => {
        setActiveChild(TableTab.Viewed);
        setItem(LocalStorageKeys.HomepageActivityFilter, TableTab.Viewed);
      },
    });
  }
  const rawActivities =
    (activeChild === TableTab.Edited
      ? editedCards
      : activityData[activeChild as keyof ActivityData]) ?? [];
  const activities = isMobile
    ? rawActivities.filter(isDashboardEntity)
    : rawActivities;

  const renderActivity = () =>
    activities.map((entity: ActivityObject) => {
      const url = getEntityUrl(entity);
      const lastActionOn = getEntityLastActionOn(entity);
      const card = (
        <ListViewCard
          cover={<></>}
          url={url}
          title={getEntityTitle(entity)}
          description={lastActionOn}
          avatar={getEntityIcon(entity)}
          actions={null}
        />
      );
      // Saved queries open in SQL Lab, which this user can't reach.
      const linkable = canSqlLab || !('sql' in entity);
      return (
        <CardStyles key={url}>
          {linkable ? <Link to={url}>{card}</Link> : card}
        </CardStyles>
      );
    });

  if ((isFetchingEditedCards && !editedCards) || isFetchingActivityData) {
    return <LoadingCards />;
  }
  return (
    <Styles>
      <SubMenu
        activeChild={activeChild}
        tabs={tabs}
        backgroundColor="transparent"
      />
      {activities.length > 0 ? (
        <CardContainer className="recentCards">
          {renderActivity()}
        </CardContainer>
      ) : (
        <EmptyState
          tableName={WelcomeTable.Recents}
          tab={activeChild}
          canSqlLab={canSqlLab}
        />
      )}
    </Styles>
  );
}
