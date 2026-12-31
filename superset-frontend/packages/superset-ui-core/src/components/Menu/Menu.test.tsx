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
import { render, screen } from '@superset-ui/core/spec';
import { MainNav, Menu } from '.';

test('Menu renders items given as compound children', () => {
  render(
    <Menu>
      <Menu.Item key="one">One</Menu.Item>
      <Menu.SubMenu key="more" title="More">
        <Menu.Item key="two">Two</Menu.Item>
      </Menu.SubMenu>
    </Menu>,
  );

  expect(screen.getByRole('menuitem', { name: 'One' })).toBeInTheDocument();
  expect(screen.getByText('More')).toBeInTheDocument();
});

test('MainNav renders items given as compound children', () => {
  render(
    <MainNav mode="horizontal">
      <MainNav.Item key="one">One</MainNav.Item>
    </MainNav>,
  );

  expect(screen.getByRole('menuitem', { name: 'One' })).toBeInTheDocument();
});
