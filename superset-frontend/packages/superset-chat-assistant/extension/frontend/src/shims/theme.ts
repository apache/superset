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

/**

/**
 * The host shares `@apache-superset/core` with extensions but not its
 * `/theme` subpath, so an import of it would bundle a second copy of the
 * package and of emotion, with no ThemeContext behind it. The host's
 * `theme` namespace carries the same helpers; take them from there.
 */
import { theme } from '@apache-superset/core';

export const { css, useTheme } = theme;
