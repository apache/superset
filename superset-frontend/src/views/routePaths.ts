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

export const RoutePaths = {
  REDIRECT: '/redirect/',
  FORGOT_PASSWORD: '/login/forgot_password/',
  RESET_PASSWORD: '/login/reset_password/',
  SECOND_FACTOR: '/login/second-factor/',
  LOGIN: '/login/',
  REGISTER_ACTIVATION: '/register/activation/:activationHash',
  REGISTER: '/register/',
  LOGOUT: '/logout/',
  HOME: '/welcome/',
  FILE_HANDLER: '/file-handler',
  DASHBOARD: '/dashboard/:idOrSlug/',
  DASHBOARD_LIST: '/dashboard/list/',
  CHART_ADD: '/chart/add',
  CHART_LIST: '/chart/list/',
  DATASET_LIST: '/tablemodelview/list/',
  DATABASE_LIST: '/databaseview/list/',
  SAVED_QUERIES: '/savedqueryview/list/',
  CSS_TEMPLATES: '/csstemplatemodelview/list/',
  THEMES: '/theme/list/',
  CANVAS_LIST: '/canvas/list/',
  CANVAS: '/canvas/:idOrSlug/',
  ANNOTATION_LAYERS: '/annotationlayer/list/',
  ANNOTATION_LIST: '/annotationlayer/:annotationLayerId/annotation/',
  QUERY_HISTORY: '/sqllab/history/',
  ALERTS: '/alert/list/',
  REPORTS: '/report/list/',
  ALERT_LOG_HISTORY: '/alert/:alertId/log/history/',
  ALERT_LOG: '/alert/:alertId/log/',
  REPORT_LOG: '/report/:alertId/log/',
  EXPLORE: '/explore/',
  EXPLORE_PERMALINK: '/explore/p',
  DATASET_ADD: '/dataset/add/',
  DATASET: '/dataset/:datasetId',
  ROW_LEVEL_SECURITY: '/rowlevelsecurity/list',
  TASKS: '/tasks/list/',
  SQLLAB: '/sqllab/',
  USER_INFO: '/user_info/',
  ACTION_LOG: '/actionlog/list',
  REGISTRATIONS: '/registrations/',
  ALL_ENTITIES: '/all_entities/',
  TAGS: '/tags/',
  ROLES: '/roles/',
  USERS: '/users/',
  GROUPS: '/list_groups/',
  EXTENSIONS: '/extensions/list/',
  EXTENSION_PAGE: '/extensions/pages/:pageId',
  TIME_RANGE_LIMITS: '/timerangelimits/list/',
} as const;
