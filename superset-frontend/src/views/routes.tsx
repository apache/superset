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

import { FeatureFlag, isFeatureEnabled } from '@superset-ui/core';
import { ComponentType, ComponentProps, LazyExoticComponent } from 'react';
import { lazyWithRetry } from 'src/utils/lazyWithRetry';
import { isUserAdmin } from 'src/dashboard/util/permissionUtils';
import getBootstrapData from 'src/utils/getBootstrapData';
import { stripAppRoot } from 'src/utils/navigationUtils';
import { RoutePaths } from './routePaths';

// not lazy loaded since this is the home page.
import Home from 'src/pages/Home';

const ChartCreation = lazyWithRetry(
  () =>
    import(/* webpackChunkName: "ChartCreation" */ 'src/pages/ChartCreation'),
);

const AnnotationLayerList = lazyWithRetry(
  () =>
    import(
      /* webpackChunkName: "AnnotationLayerList" */ 'src/pages/AnnotationLayerList'
    ),
);

const AlertReportList = lazyWithRetry(
  () =>
    import(
      /* webpackChunkName: "AlertReportList" */ 'src/pages/AlertReportList'
    ),
);

const AnnotationList = lazyWithRetry(
  () =>
    import(/* webpackChunkName: "AnnotationList" */ 'src/pages/AnnotationList'),
);

const ChartList = lazyWithRetry(
  () => import(/* webpackChunkName: "ChartList" */ 'src/pages/ChartList'),
);

const ArchivedList = lazyWithRetry(
  () => import(/* webpackChunkName: "ArchivedList" */ 'src/pages/ArchivedList'),
);

const CssTemplateList = lazyWithRetry(
  () =>
    import(
      /* webpackChunkName: "CssTemplateList" */ 'src/pages/CssTemplateList'
    ),
);

const ThemeList = lazyWithRetry(
  () => import(/* webpackChunkName: "ThemeList" */ 'src/pages/ThemeList'),
);

const DashboardList = lazyWithRetry(
  () =>
    import(/* webpackChunkName: "DashboardList" */ 'src/pages/DashboardList'),
);

const Dashboard = lazyWithRetry(
  () => import(/* webpackChunkName: "Dashboard" */ 'src/pages/Dashboard'),
);

const DatabaseList = lazyWithRetry(
  () => import(/* webpackChunkName: "DatabaseList" */ 'src/pages/DatabaseList'),
);

const DatasetList = lazyWithRetry(
  () => import(/* webpackChunkName: "DatasetList" */ 'src/pages/DatasetList'),
);

const DatasetCreation = lazyWithRetry(
  () =>
    import(
      /* webpackChunkName: "DatasetCreation" */ 'src/pages/DatasetCreation'
    ),
);

const ExecutionLogList = lazyWithRetry(
  () =>
    import(
      /* webpackChunkName: "ExecutionLogList" */ 'src/pages/ExecutionLogList'
    ),
);

const ExecutionLogHistory = lazyWithRetry(
  () =>
    import(
      /* webpackChunkName: "ExecutionLogHistory" */ 'src/pages/ExecutionLogList/ExecutionLogHistory'
    ),
);

const Chart = lazyWithRetry(
  () => import(/* webpackChunkName: "Chart" */ 'src/pages/Chart'),
);

const QueryHistoryList = lazyWithRetry(
  () =>
    import(
      /* webpackChunkName: "QueryHistoryList" */ 'src/pages/QueryHistoryList'
    ),
);

const SavedQueryList = lazyWithRetry(
  () =>
    import(/* webpackChunkName: "SavedQueryList" */ 'src/pages/SavedQueryList'),
);

const SqlLab = lazyWithRetry(
  () => import(/* webpackChunkName: "SqlLab" */ 'src/pages/SqlLab'),
);

const AllEntities = lazyWithRetry(
  () => import(/* webpackChunkName: "AllEntities" */ 'src/pages/AllEntities'),
);

const Tags = lazyWithRetry(
  () => import(/* webpackChunkName: "Tags" */ 'src/pages/Tags'),
);

const ExtensionPage = lazyWithRetry(
  () =>
    import(/* webpackChunkName: "ExtensionPage" */ 'src/pages/ExtensionPage'),
);

const Extensions = lazyWithRetry(
  () =>
    import(
      /* webpackChunkName: "Extensions" */ 'src/extensions/ExtensionsList'
    ),
);

const TimeRangeLimits = lazyWithRetry(
  () =>
    import(
      /* webpackChunkName: "TimeRangeLimits" */ 'src/pages/TimeRangeLimits'
    ),
);

const RowLevelSecurityList = lazyWithRetry(
  () =>
    import(
      /* webpackChunkName: "RowLevelSecurityList" */ 'src/pages/RowLevelSecurityList'
    ),
);

const TaskList = lazyWithRetry(
  () => import(/* webpackChunkName: "TaskList" */ 'src/pages/TaskList'),
);

const CanvasList = lazyWithRetry(
  () => import(/* webpackChunkName: "CanvasList" */ 'src/pages/CanvasList'),
);

const CanvasPage = lazyWithRetry(
  () => import(/* webpackChunkName: "Canvas" */ 'src/pages/Canvas'),
);

const RolesList = lazyWithRetry(
  () => import(/* webpackChunkName: "RolesList" */ 'src/pages/RolesList'),
);

const UsersList: LazyExoticComponent<any> = lazyWithRetry(
  () => import(/* webpackChunkName: "UsersList" */ 'src/pages/UsersList'),
);

const UserInfo = lazyWithRetry(
  () => import(/* webpackChunkName: "UserInfo" */ 'src/pages/UserInfo'),
);
const ActionLogList: LazyExoticComponent<any> = lazyWithRetry(
  () => import(/* webpackChunkName: "ActionLogList" */ 'src/pages/ActionLog'),
);

const Login = lazyWithRetry(
  () => import(/* webpackChunkName: "Login" */ 'src/pages/Login'),
);

const Register = lazyWithRetry(
  () => import(/* webpackChunkName: "Register" */ 'src/pages/Register'),
);

const ForgotPassword = lazyWithRetry(
  () =>
    import(/* webpackChunkName: "ForgotPassword" */ 'src/pages/ForgotPassword'),
);

const SecondFactor = lazyWithRetry(
  () => import(/* webpackChunkName: "SecondFactor" */ 'src/pages/SecondFactor'),
);

const ResetPassword = lazyWithRetry(
  () =>
    import(/* webpackChunkName: "ResetPassword" */ 'src/pages/ResetPassword'),
);

const GroupsList: LazyExoticComponent<any> = lazyWithRetry(
  () => import(/* webpackChunkName: "GroupsList" */ 'src/pages/GroupsList'),
);
const UserRegistrations = lazyWithRetry(
  () =>
    import(
      /* webpackChunkName: "UserRegistrations" */ 'src/pages/UserRegistrations'
    ),
);

const FileHandler = lazyWithRetry(
  () => import(/* webpackChunkName: "FileHandler" */ 'src/pages/FileHandler'),
);

const RedirectWarning = lazyWithRetry(
  () =>
    import(
      /* webpackChunkName: "RedirectWarning" */ 'src/pages/RedirectWarning'
    ),
);

type Routes = {
  path: string;
  Component: ComponentType;
  Fallback?: ComponentType;
  props?: ComponentProps<any>;
  /**
   * Marks a route as usable in the mobile consumption-only experience.
   * Routes without this flag show the MobileUnsupported screen on small
   * screens when MOBILE_CONSUMPTION_MODE is enabled.
   */
  mobileSupported?: boolean;
}[];

export const routes: Routes = [
  {
    path: RoutePaths.REDIRECT,
    Component: RedirectWarning,
    mobileSupported: true,
  },
  // The route switch matches by prefix, so these must precede LOGIN.
  {
    path: RoutePaths.FORGOT_PASSWORD,
    Component: ForgotPassword,
    mobileSupported: true,
  },
  {
    path: RoutePaths.RESET_PASSWORD,
    Component: ResetPassword,
    mobileSupported: true,
  },
  {
    path: RoutePaths.SECOND_FACTOR,
    Component: SecondFactor,
    mobileSupported: true,
  },
  { path: RoutePaths.LOGIN, Component: Login, mobileSupported: true },
  {
    path: RoutePaths.REGISTER_ACTIVATION,
    Component: Register,
    mobileSupported: true,
  },
  { path: RoutePaths.REGISTER, Component: Register, mobileSupported: true },
  { path: RoutePaths.LOGOUT, Component: Login, mobileSupported: true },
  { path: RoutePaths.HOME, Component: Home, mobileSupported: true },
  { path: RoutePaths.FILE_HANDLER, Component: FileHandler },
  {
    path: RoutePaths.DASHBOARD_LIST,
    Component: DashboardList,
    mobileSupported: true,
  },
  { path: RoutePaths.DASHBOARD, Component: Dashboard, mobileSupported: true },
  { path: RoutePaths.CHART_ADD, Component: ChartCreation },
  { path: RoutePaths.CHART_LIST, Component: ChartList },
  { path: RoutePaths.DATASET_LIST, Component: DatasetList },
  { path: RoutePaths.DATABASE_LIST, Component: DatabaseList },
  { path: RoutePaths.SAVED_QUERIES, Component: SavedQueryList },
  { path: RoutePaths.CSS_TEMPLATES, Component: CssTemplateList },
  { path: RoutePaths.THEMES, Component: ThemeList },
  { path: RoutePaths.ANNOTATION_LAYERS, Component: AnnotationLayerList },
  { path: RoutePaths.ANNOTATION_LIST, Component: AnnotationList },
  { path: RoutePaths.QUERY_HISTORY, Component: QueryHistoryList },
  { path: RoutePaths.ALERTS, Component: AlertReportList },
  {
    path: RoutePaths.REPORTS,
    Component: AlertReportList,
    props: { isReportEnabled: true },
  },
  { path: RoutePaths.ALERT_LOG_HISTORY, Component: ExecutionLogHistory },
  { path: RoutePaths.ALERT_LOG, Component: ExecutionLogList },
  {
    path: RoutePaths.REPORT_LOG,
    Component: ExecutionLogList,
    props: { isReportEnabled: true },
  },
  { path: RoutePaths.EXPLORE, Component: Chart },
  { path: RoutePaths.EXPLORE_PERMALINK, Component: Chart },
  { path: RoutePaths.DATASET_ADD, Component: DatasetCreation },
  { path: RoutePaths.DATASET, Component: DatasetCreation },
  { path: RoutePaths.ROW_LEVEL_SECURITY, Component: RowLevelSecurityList },
  { path: RoutePaths.TASKS, Component: TaskList },
  { path: RoutePaths.SQLLAB, Component: SqlLab },
  { path: RoutePaths.USER_INFO, Component: UserInfo, mobileSupported: true },
  { path: RoutePaths.ACTION_LOG, Component: ActionLogList },
];

if (isFeatureEnabled(FeatureFlag.TaggingSystem)) {
  routes.push({ path: RoutePaths.ALL_ENTITIES, Component: AllEntities });
  routes.push({ path: RoutePaths.TAGS, Component: Tags });
}

if (isFeatureEnabled(FeatureFlag.Canvas)) {
  routes.push(
    { path: RoutePaths.CANVAS_LIST, Component: CanvasList },
    { path: RoutePaths.CANVAS, Component: CanvasPage },
  );
}

// Recently-Archived view — gated by the soft-delete feature (T007).
if (isFeatureEnabled(FeatureFlag.SoftDelete)) {
  routes.push({
    path: '/archived/',
    Component: ArchivedList,
  });
}

const user = getBootstrapData()?.user;
const authRegistrationEnabled =
  getBootstrapData()?.common.conf.AUTH_USER_REGISTRATION;
const isAdmin = isUserAdmin(user);

if (isAdmin) {
  routes.push(
    { path: RoutePaths.ROLES, Component: RolesList },
    { path: RoutePaths.USERS, Component: UsersList },
    { path: RoutePaths.GROUPS, Component: GroupsList },
  );

  if (isFeatureEnabled(FeatureFlag.EnableExtensions)) {
    routes.push({ path: RoutePaths.EXTENSIONS, Component: Extensions });
  }

  if (isFeatureEnabled(FeatureFlag.TimeRangeLimits)) {
    routes.push({
      path: RoutePaths.TIME_RANGE_LIMITS,
      Component: TimeRangeLimits,
    });
  }
}

if (authRegistrationEnabled) {
  routes.push({ path: RoutePaths.REGISTRATIONS, Component: UserRegistrations });
}

if (isFeatureEnabled(FeatureFlag.EnableExtensions)) {
  // One host-owned route serves every contributed page, at an address the
  // host forms from the page's id under a prefix it owns. An extension names
  // the page, never the path.
  routes.push({
    path: RoutePaths.EXTENSION_PAGE,
    Component: ExtensionPage,
  });
}

const frontEndRoutes: Record<string, boolean> = routes
  .map(r => r.path)
  .reduce(
    (acc, curr) => ({
      ...acc,
      [curr]: true,
    }),
    {},
  );

export const isFrontendRoute = (path?: string): boolean => {
  if (path) {
    // Strip query / hash, then strip the application-root segment so menu URLs
    // emitted by the backend (`url_for(...)` → `/<appRoot>/<route>`) match
    // against the route table, which is keyed by post-basename paths.
    //
    // Note: this is a literal dictionary lookup, not a path-pattern match —
    // parameterised routes such as `/dashboard/:idOrSlug/` are NOT matched
    // by a concrete `/dashboard/123/` URL. Callers relying on that behaviour
    // (e.g., the brand-link SPA-route check in `Menu.tsx`) accept a
    // full-page-reload fallback for those URLs.
    const basePath = stripAppRoot(path.split(/[?#]/)[0]);
    if (frontEndRoutes[basePath]) {
      return true;
    }
    // A contributed page's URL is concrete, so it never matches the route
    // table's parameterised entry. The prefix is the host's own, so this
    // needs no registry lookup and stays right for a page that registers
    // after this module was evaluated.
    return basePath.startsWith('/extensions/pages/');
  }
  return false;
};
