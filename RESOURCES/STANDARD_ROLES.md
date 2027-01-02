<!--
Licensed to the Apache Software Foundation (ASF) under one
or more contributor license agreements.  See the NOTICE file
distributed with this work for additional information
regarding copyright ownership.  The ASF licenses this file
to you under the Apache License, Version 2.0 (the
"License"); you may not use this file except in compliance
with the License.  You may obtain a copy of the License at

  http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing,
software distributed under the License is distributed on an
"AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
KIND, either express or implied.  See the License for the
specific language governing permissions and limitations
under the License.
-->

|                                                  |Admin|Alpha|Gamma|Public|SQL_LAB|
|--------------------------------------------------|---|---|---|---|---|
| Permission/role description                      |Admins have all possible rights, including granting or revoking rights from other users and altering other people's slices and dashboards.|Alpha users have access to all data sources, but they cannot grant or revoke access from other users. They are also limited to altering the objects that they own. Alpha users can add and alter data sources.|Gamma users have limited access. They can only consume data coming from data sources they have been given access to through another complementary role. They only have access to view the slices and dashboards made from data sources that they have access to. Currently Gamma users are not able to alter or add data sources. We assume that they are mostly content consumers, though they can create slices and dashboards.|Public is the most restrictive built-in role, designed for anonymous/unauthenticated users viewing public dashboards. It provides minimal read-only access for dashboard viewing with interactive filters. Use `PUBLIC_ROLE_LIKE = "Public"` to apply these permissions to anonymous users.|The sql_lab role grants access to SQL Lab. Note that while Admin and Alpha users have access to all databases by default, Gamma users need to be given access on a per database basis.||
| can read on SavedQuery                           |:heavy_check_mark:|O|O|O|:heavy_check_mark:|
| can write on SavedQuery                          |:heavy_check_mark:|O|O|O|:heavy_check_mark:|
| can read on CssTemplate                          |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|
| can write on CssTemplate                         |:heavy_check_mark:|:heavy_check_mark:|O|O|O|
| can export on CssTemplate                        |:heavy_check_mark:|:heavy_check_mark:|O|O|O|
| can read on ReportSchedule                       |:heavy_check_mark:|:heavy_check_mark:|O|O|O|
| can write on ReportSchedule                      |:heavy_check_mark:|:heavy_check_mark:|O|O|O|
| can execute on ReportSchedule                    |:heavy_check_mark:|:heavy_check_mark:|O|O|O|
| can subscribe on ReportSchedule                  |:heavy_check_mark:|:heavy_check_mark:|O|O|O|
| can read on Chart                                |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|
| can write on Chart                               |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can read on Annotation                           |:heavy_check_mark:|:heavy_check_mark:|O|:heavy_check_mark:|O|
| can write on Annotation                          |:heavy_check_mark:|:heavy_check_mark:|O|O|O|
| can read on Dataset                              |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can write on Dataset                             |:heavy_check_mark:|:heavy_check_mark:|O|O|O|
| can read on Log                                  |:heavy_check_mark:|O|O|O|O|
| can write on Log                                 |:heavy_check_mark:|O|O|O|O|
| can read on Dashboard                            |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|
| can write on Dashboard                           |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can read on Database                             |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|:heavy_check_mark:|
| can write on Database                            |:heavy_check_mark:|O|O|O|O|
| can read on Query                                |:heavy_check_mark:|O|O|O|:heavy_check_mark:|
| can this form get on UserInfoEditView            |:heavy_check_mark:|O|O|O|O|
| can this form post on UserInfoEditView           |:heavy_check_mark:|O|O|O|O|
| can show on UserDBModelView                      |:heavy_check_mark:|O|O|O|O|
| can edit on UserDBModelView                      |:heavy_check_mark:|O|O|O|O|
| can delete on UserDBModelView                    |:heavy_check_mark:|O|O|O|O|
| can add on UserDBModelView                       |:heavy_check_mark:|O|O|O|O|
| can list on UserDBModelView                      |:heavy_check_mark:|O|O|O|O|
| can userinfo on UserDBModelView                  |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| userinfoedit on UserDBModelView                  |:heavy_check_mark:|O|O|O|O|
| can download on UserDBModelView                  |:heavy_check_mark:|O|O|O|O|
| can show on RoleModelView                        |:heavy_check_mark:|O|O|O|O|
| can edit on RoleModelView                        |:heavy_check_mark:|O|O|O|O|
| can delete on RoleModelView                      |:heavy_check_mark:|O|O|O|O|
| can add on RoleModelView                         |:heavy_check_mark:|O|O|O|O|
| can list on RoleModelView                        |:heavy_check_mark:|O|O|O|O|
| copyrole on RoleModelView                        |:heavy_check_mark:|O|O|O|O|
| can download on RoleModelView                    |:heavy_check_mark:|O|O|O|O|
| can get on OpenApi                               |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can show on SwaggerView                          |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can get on MenuApi                               |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can invalidate on CacheRestApi                   |:heavy_check_mark:|O|O|O|O|
| can query form data on Api                       |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|
| can query on Api                                 |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|
| can time range on Api                            |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|
| can external metadata on Datasource              |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|
| can save on Datasource                           |:heavy_check_mark:|:heavy_check_mark:|O|O|O|
| can get on Datasource                            |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|
| can log on Superset                              |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can sqllab history on Superset                   |:heavy_check_mark:|O|O|O|:heavy_check_mark:|
| can csv on Superset                              |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|:heavy_check_mark:|
| can slice on Superset                            |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|
| can explore on Superset                          |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can fetch datasource metadata on Superset        |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can sqllab on Superset                           |:heavy_check_mark:|O|O|O|:heavy_check_mark:|
| can warm up cache on Superset                    |:heavy_check_mark:|O|O|O|O|
| can dashboard on Superset                        |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|
| can post on TableSchemaView                      |:heavy_check_mark:|O|O|O|:heavy_check_mark:|
| can expanded on TableSchemaView                  |:heavy_check_mark:|O|O|O|:heavy_check_mark:|
| can delete on TableSchemaView                    |:heavy_check_mark:|O|O|O|:heavy_check_mark:|
| can get on TabStateView                          |:heavy_check_mark:|O|O|O|:heavy_check_mark:|
| can post on TabStateView                         |:heavy_check_mark:|O|O|O|:heavy_check_mark:|
| can delete query on TabStateView                 |:heavy_check_mark:|O|O|O|:heavy_check_mark:|
| can migrate query on TabStateView                |:heavy_check_mark:|O|O|O|:heavy_check_mark:|
| can activate on TabStateView                     |:heavy_check_mark:|O|O|O|:heavy_check_mark:|
| can delete on TabStateView                       |:heavy_check_mark:|O|O|O|:heavy_check_mark:|
| can put on TabStateView                          |:heavy_check_mark:|O|O|O|:heavy_check_mark:|
| can read on SecurityRestApi                      |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| menu access on Security                          |:heavy_check_mark:|O|O|O|O|
| menu access on List Users                        |:heavy_check_mark:|O|O|O|O|
| menu access on List Roles                        |:heavy_check_mark:|O|O|O|O|
| menu access on Action Log                        |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| menu access on Manage                            |:heavy_check_mark:|:heavy_check_mark:|O|O|O|
| menu access on Annotation Layers                 |:heavy_check_mark:|:heavy_check_mark:|O|O|O|
| menu access on CSS Templates                     |:heavy_check_mark:|:heavy_check_mark:|O|O|O|
| menu access on Data                              |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| menu access on Databases                         |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| menu access on Datasets                          |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| menu access on Charts                            |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| menu access on Dashboards                        |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| menu access on SQL Lab                           |:heavy_check_mark:|O|O|O|:heavy_check_mark:|
| menu access on SQL Editor                        |:heavy_check_mark:|O|O|O|:heavy_check_mark:|
| menu access on Saved Queries                     |:heavy_check_mark:|O|O|O|:heavy_check_mark:|
| menu access on Query Search                      |:heavy_check_mark:|O|O|O|:heavy_check_mark:|
| all datasource access on all_datasource_access   |:heavy_check_mark:|:heavy_check_mark:|O|O|O|
| all database access on all_database_access       |:heavy_check_mark:|:heavy_check_mark:|O|O|O|
| all query access on all_query_access             |:heavy_check_mark:|O|O|O|O|
| can write on DynamicPlugin                       |:heavy_check_mark:|O|O|O|O|
| can edit on DynamicPlugin                        |:heavy_check_mark:|O|O|O|O|
| can list on DynamicPlugin                        |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can show on DynamicPlugin                        |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can download on DynamicPlugin                    |:heavy_check_mark:|O|O|O|O|
| can add on DynamicPlugin                         |:heavy_check_mark:|O|O|O|O|
| can external metadata by name on Datasource      |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| menu access on Row Level Security                |:heavy_check_mark:|O|O|O|O|
| menu access on Home                              |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| menu access on Plugins                           |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| menu access on Alerts & Report                   |:heavy_check_mark:|:heavy_check_mark:|O|O|O|
| menu access on Canvases                          |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| menu access on Extensions                        |:heavy_check_mark:|O|O|O|O|
| menu access on List Groups                       |:heavy_check_mark:|O|O|O|O|
| menu access on Recently Archived                 |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| menu access on Tags                              |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| menu access on Tasks                             |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| menu access on Themes                            |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| menu access on User Registrations                |:heavy_check_mark:|O|O|O|O|
| can share dashboard on Superset                  |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can share chart on Superset                      |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can copy chart permalink on Superset             |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can share chart email on Superset                |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can embed chart on Superset                      |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can export on Chart                              |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can tag on Chart                                 |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can warm up cache on Chart                       |:heavy_check_mark:|O|O|O|O|
| can write on DashboardFilterStateRestApi         |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|
| can read on DashboardFilterStateRestApi          |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|
| can write on DashboardPermalinkRestApi           |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can read on DashboardPermalinkRestApi            |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|
| can delete embedded on Dashboard                 |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can set embedded on Dashboard                    |:heavy_check_mark:|O|O|O|O|
| can export on Dashboard                          |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can get embedded on Dashboard                    |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can cache dashboard screenshot on Dashboard      |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can drill on Dashboard                           |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can export as example on Dashboard               |:heavy_check_mark:|O|O|O|O|
| can put chart customizations on Dashboard        |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can tag on Dashboard                             |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can view chart as table on Dashboard             |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can view query on Dashboard                      |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can export on Database                           |:heavy_check_mark:|O|O|O|O|
| can manage oauth2 tokens on Database             |:heavy_check_mark:|O|O|O|O|
| can upload on Database                           |:heavy_check_mark:|:heavy_check_mark:|O|O|O|
| can export on Dataset                            |:heavy_check_mark:|:heavy_check_mark:|O|O|O|
| can write on ExploreFormDataRestApi              |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can read on ExploreFormDataRestApi               |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can write on ExplorePermalinkRestApi             |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can read on ExplorePermalinkRestApi              |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|
| can export on ImportExportRestApi                |:heavy_check_mark:|:heavy_check_mark:|O|O|O|
| can import on ImportExportRestApi                |:heavy_check_mark:|:heavy_check_mark:|O|O|O|
| can export on SavedQuery                         |:heavy_check_mark:|O|O|O|:heavy_check_mark:|
| can list on SavedQuery                           |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can dashboard permalink on Superset              |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|
| can copy clipboard on Superset                   |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|:heavy_check_mark:|
| can export data on Superset                      |:heavy_check_mark:|:heavy_check_mark:|O|O|:heavy_check_mark:|
| can export image on Superset                     |:heavy_check_mark:|:heavy_check_mark:|O|O|O|
| can file handler on Superset                     |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can grant guest token on SecurityRestApi         |:heavy_check_mark:|O|O|O|O|
| can read on AdvancedDataType                     |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can read on EmbeddedDashboard                    |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|
| can duplicate on Dataset                         |:heavy_check_mark:|:heavy_check_mark:|O|O|O|
| can read on Explore                              |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can samples on Datasource                        |:heavy_check_mark:|:heavy_check_mark:|O|O|O|
| can read on AvailableDomains                     |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can get or create dataset on Dataset             |:heavy_check_mark:|:heavy_check_mark:|O|O|O|
| can get drill info on Dataset                    |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can warm up cache on Dataset                     |:heavy_check_mark:|O|O|O|O|
| can get column values on Datasource              |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can compatible on Datasource                     |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can query on Datasource                          |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can read on Datasource                           |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can validate expression on Datasource            |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can export csv on SQLLab                         |:heavy_check_mark:|O|O|O|:heavy_check_mark:|
| can get results on SQLLab                        |:heavy_check_mark:|O|O|O|:heavy_check_mark:|
| can execute sql query on SQLLab                  |:heavy_check_mark:|O|O|O|:heavy_check_mark:|
| can estimate query cost on SQLLab                |:heavy_check_mark:|O|O|O|:heavy_check_mark:|
| can export streaming csv on SQLLab               |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can format sql on SQLLab                         |:heavy_check_mark:|O|O|O|:heavy_check_mark:|
| can read on SQLLab                               |:heavy_check_mark:|O|O|O|:heavy_check_mark:|
| can recent activity on Log                       |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can read on Canvas                               |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can write on Canvas                              |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can read on CurrentUserRestApi                   |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|
| can write on CurrentUserRestApi                  |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can read on Extensions                           |:heavy_check_mark:|O|O|O|O|
| can delete on Group                              |:heavy_check_mark:|O|O|O|O|
| can get on Group                                 |:heavy_check_mark:|O|O|O|O|
| can info on Group                                |:heavy_check_mark:|O|O|O|O|
| can post on Group                                |:heavy_check_mark:|O|O|O|O|
| can put on Group                                 |:heavy_check_mark:|O|O|O|O|
| can get on Permission                            |:heavy_check_mark:|O|O|O|O|
| can info on Permission                           |:heavy_check_mark:|O|O|O|O|
| can delete on PermissionViewMenu                 |:heavy_check_mark:|O|O|O|O|
| can get on PermissionViewMenu                    |:heavy_check_mark:|O|O|O|O|
| can info on PermissionViewMenu                   |:heavy_check_mark:|O|O|O|O|
| can post on PermissionViewMenu                   |:heavy_check_mark:|O|O|O|O|
| can put on PermissionViewMenu                    |:heavy_check_mark:|O|O|O|O|
| can read on Realtime                             |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can add role permissions on Role                 |:heavy_check_mark:|O|O|O|O|
| can delete on Role                               |:heavy_check_mark:|O|O|O|O|
| can get on Role                                  |:heavy_check_mark:|O|O|O|O|
| can info on Role                                 |:heavy_check_mark:|O|O|O|O|
| can list role permissions on Role                |:heavy_check_mark:|O|O|O|O|
| can post on Role                                 |:heavy_check_mark:|O|O|O|O|
| can put on Role                                  |:heavy_check_mark:|O|O|O|O|
| can update role groups on Role                   |:heavy_check_mark:|O|O|O|O|
| can update role users on Role                    |:heavy_check_mark:|O|O|O|O|
| can list roles on RoleRestAPI                    |:heavy_check_mark:|O|O|O|O|
| can read on Row Level Security                   |:heavy_check_mark:|O|O|O|O|
| can write on Row Level Security                  |:heavy_check_mark:|O|O|O|O|
| can read on Security                             |:heavy_check_mark:|O|O|O|O|
| can read on SemanticLayer                        |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can write on SemanticLayer                       |:heavy_check_mark:|O|O|O|O|
| can read on SemanticView                         |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can write on SemanticView                        |:heavy_check_mark:|:heavy_check_mark:|O|O|O|
| can read on SqlLabPermalinkRestApi               |:heavy_check_mark:|O|O|O|:heavy_check_mark:|
| can write on SqlLabPermalinkRestApi              |:heavy_check_mark:|O|O|O|:heavy_check_mark:|
| can read on Subject                              |:heavy_check_mark:|O|O|O|O|
| can bulk create on Tag                           |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can read on Tag                                  |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can write on Tag                                 |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can tags on TagView                              |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can list on Tags                                 |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can read on Task                                 |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can export on Theme                              |:heavy_check_mark:|:heavy_check_mark:|O|O|O|
| can read on Theme                                |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|
| can write on Theme                               |:heavy_check_mark:|:heavy_check_mark:|O|O|O|
| can delete on User                               |:heavy_check_mark:|O|O|O|O|
| can get on User                                  |:heavy_check_mark:|O|O|O|O|
| can info on User                                 |:heavy_check_mark:|O|O|O|O|
| can post on User                                 |:heavy_check_mark:|O|O|O|O|
| can put on User                                  |:heavy_check_mark:|O|O|O|O|
| can add on UserGroupModelView                    |:heavy_check_mark:|O|O|O|O|
| can delete on UserGroupModelView                 |:heavy_check_mark:|O|O|O|O|
| can download on UserGroupModelView               |:heavy_check_mark:|O|O|O|O|
| can edit on UserGroupModelView                   |:heavy_check_mark:|O|O|O|O|
| can list on UserGroupModelView                   |:heavy_check_mark:|O|O|O|O|
| can show on UserGroupModelView                   |:heavy_check_mark:|O|O|O|O|
| can delete on UserRegistrationsRestAPI           |:heavy_check_mark:|O|O|O|O|
| can list on UserRegistrationsRestAPI             |:heavy_check_mark:|O|O|O|O|
| can show on UserRegistrationsRestAPI             |:heavy_check_mark:|O|O|O|O|
| can avatar on UserRestApi                        |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can delete on ViewMenu                           |:heavy_check_mark:|O|O|O|O|
| can get on ViewMenu                              |:heavy_check_mark:|O|O|O|O|
| can info on ViewMenu                             |:heavy_check_mark:|O|O|O|O|
| can post on ViewMenu                             |:heavy_check_mark:|O|O|O|O|
| can put on ViewMenu                              |:heavy_check_mark:|O|O|O|O|
| can read on Widget                               |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can write on Widget                              |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|
| can read on user                                 |:heavy_check_mark:|:heavy_check_mark:|:heavy_check_mark:|O|O|

### Notes

- The table lists the permissions that `superset init` grants to the built-in roles with the default
  configuration. Feature flags and `FAB_*` settings can add more; the main ones are below.
  `resetmypassword` and `resetpasswords` on `UserDBModelView` are created but given to no built-in role.
- The Public column applies when `PUBLIC_ROLE_LIKE = "Public"`. If it names another role, `superset init`
  copies that role's permissions into Public; if it's unset, Public is left as it is (empty on a new install).
- Alpha and Gamma don't include SQL Lab. Users who need SQL Lab also need the sql_lab role.
- `can get on OpenApi` and `can show on SwaggerView` only exist when the Swagger UI is enabled
  (`FAB_API_SWAGGER_UI`, or the `SUPERSET_ENABLE_SWAGGER_UI` environment variable).
- With the `ENABLE_EXTENSIONS` feature flag, Admin, Alpha and Gamma also get the `ExtensionsRestApi` and
  `ExtensionStorageRestApi` permissions. With `GLOBAL_TASK_FRAMEWORK`, they also get `can write on Task`
  and `can related subscribers on Task`.
- `can export streaming csv on SQLLab` and `can format sql on SQLLab` are granted but not checked:
  the streaming CSV export checks `can export csv on SQLLab`, and SQL formatting checks `can read on SQLLab`.
