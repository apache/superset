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
import { getExtensionsRegistry, HandlebarsHelper } from '@superset-ui/core';

/**
 * The helpers a deployment registered for Handlebars chart templates under the
 * `chart.handlebars.helpers` key of the UI override registry.
 *
 * They are read for every render and handed to that render only, so they are
 * never written into the shared Handlebars environment: a helper registered
 * under the name of a built-in one replaces it in templates, and the built-in
 * one is back as soon as the registration is gone.
 */
export const getDeploymentHelpers = (): Record<string, HandlebarsHelper> => {
  const registered = getExtensionsRegistry().get('chart.handlebars.helpers');
  if (!registered || typeof registered !== 'object') {
    return {};
  }
  // Handlebars calls whatever it finds under a helper's name, so anything
  // that is not a function would fail inside the template with a message that
  // does not point at the registration.
  return Object.fromEntries(
    Object.entries(registered).filter(
      ([, helper]) => typeof helper === 'function',
    ),
  );
};
