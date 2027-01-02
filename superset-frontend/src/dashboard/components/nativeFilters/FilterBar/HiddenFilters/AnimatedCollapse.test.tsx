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
import { render, screen, waitFor } from 'spec/helpers/testing-library';
import AnimatedCollapse from './AnimatedCollapse';

test('content present at mount is open without animating', () => {
  render(
    <AnimatedCollapse show>
      <span>content</span>
    </AnimatedCollapse>,
  );
  expect(screen.getByText('content')).toBeVisible();
});

test('content that starts hidden is never rendered', () => {
  render(
    <AnimatedCollapse show={false}>
      <span>content</span>
    </AnimatedCollapse>,
  );
  expect(screen.queryByText('content')).not.toBeInTheDocument();
});

test('hiding collapses the content and then removes it from the page', async () => {
  const { rerender } = render(
    <AnimatedCollapse show>
      <span>content</span>
    </AnimatedCollapse>,
  );
  rerender(
    <AnimatedCollapse show={false}>
      <span>content</span>
    </AnimatedCollapse>,
  );
  await waitFor(() =>
    expect(screen.queryByText('content')).not.toBeInTheDocument(),
  );
});

test('content that animates in on mount becomes visible', async () => {
  render(
    <AnimatedCollapse show animateOnMount>
      <span>content</span>
    </AnimatedCollapse>,
  );
  await waitFor(() => expect(screen.getByText('content')).toBeVisible());
});
