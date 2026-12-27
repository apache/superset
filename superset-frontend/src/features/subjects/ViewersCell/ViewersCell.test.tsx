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
import { render, screen } from 'spec/helpers/testing-library';
import { SubjectType } from 'src/types/Subject';
import { ViewersCell } from '.';

test('shows an "All users" label when there are no viewers', () => {
  render(<ViewersCell viewers={[]} />);
  expect(screen.getByText('All users')).toBeInTheDocument();
});

test('shows an "All users" label when viewers is undefined', () => {
  render(<ViewersCell />);
  expect(screen.getByText('All users')).toBeInTheDocument();
});

test('renders the subject pile instead of the label when viewers exist', () => {
  render(
    <ViewersCell
      viewers={[{ id: 1, label: 'Alice Smith', type: SubjectType.User }]}
    />,
  );
  expect(screen.getByText('AS')).toBeInTheDocument();
  expect(screen.queryByText('All users')).not.toBeInTheDocument();
});

test('shows nothing for an unpublished row without viewers', () => {
  render(<ViewersCell viewers={[]} published={false} />);
  expect(screen.queryByText('All users')).not.toBeInTheDocument();
});
