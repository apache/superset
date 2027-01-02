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

import { expect, test } from '@playwright/test';

// A fresh load at phone width, with no resize afterwards, so no media-query
// change event fires. The logo strip must still drop to 2 slides per view.
test.use({ viewport: { width: 390, height: 844 } });

test('homepage logo strip shows 2 readable logos on a phone-width load', async ({
  page,
}) => {
  await page.goto('/');

  const strip = page.locator('section').filter({
    has: page.getByRole('heading', { name: 'Trusted by teams everywhere' }),
  });
  await strip.scrollIntoViewIfNeeded();

  const activeSlides = strip.locator('.slick-slide.slick-active');
  await expect(activeSlides).toHaveCount(2);

  // Each visible slide gets half the strip, not a sixth of it.
  const { width } = (await activeSlides.first().boundingBox())!;
  expect(width).toBeGreaterThan(150);
});
