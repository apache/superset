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

import { test, expect } from '@playwright/test';
import { AuthPage } from '../../pages/AuthPage';
import { URL } from '../../utils/urls';
import { TIMEOUT } from '../../utils/constants';

const adminUsername = process.env.PLAYWRIGHT_ADMIN_USERNAME || 'admin';
const adminPassword = process.env.PLAYWRIGHT_ADMIN_PASSWORD || 'general';

// Login tests start without the global authenticated session.
let authPage: AuthPage;

test.beforeEach(async ({ page }) => {
  authPage = new AuthPage(page);
  await authPage.goto();
  await authPage.waitForLoginForm();
});

test('should redirect to login with incorrect username and password', async ({
  page,
}) => {
  // The form submission is async (SupersetClient.postForm uses ensureAuth)
  // so listen for the page reload before triggering the login
  await Promise.all([
    page.waitForEvent('load', { timeout: TIMEOUT.PAGE_LOAD }),
    authPage.loginWithCredentials('wronguser', 'wrongpassword'),
  ]);

  // After the reload, wait for the React login form to render
  await authPage.waitForLoginForm();

  expect(page.url()).toContain(URL.LOGIN);

  const hasError = await authPage.hasLoginError();
  expect(hasError).toBe(true);
});

test('should login with correct username and password', async ({ page }) => {
  await authPage.loginWithCredentials(adminUsername, adminPassword);

  // Use waitForLoginSuccess (proven in global-setup) — guards against race
  // conditions with cookie check before falling back to response interception
  await authPage.waitForLoginSuccess({ timeout: TIMEOUT.PAGE_LOAD });

  // Wait for successful redirect to welcome page
  await page.waitForURL(url => url.pathname.endsWith(URL.WELCOME), {
    timeout: TIMEOUT.PAGE_LOAD,
  });

  const sessionCookie = await authPage.getSessionCookie();
  expect(sessionCookie).not.toBeNull();
  expect(sessionCookie?.value).toBeTruthy();
});
