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
import { NativeFilterType } from '@superset-ui/core';
import { render, screen } from 'spec/helpers/testing-library';
import { DependenciesRow } from './DependenciesRow';

const parent = (hidden: boolean) => ({
  id: 'NATIVE_FILTER-parent',
  name: 'Parent region',
  type: NativeFilterType.NativeFilter as const,
  filterType: 'filter_select',
  hidden,
  cascadeParentIds: [],
  targets: [],
  scope: { rootPath: ['ROOT_ID'], excluded: [] },
  controlValues: {},
  defaultDataMask: {},
  description: '',
});

const child = { ...parent(false), id: 'NATIVE_FILTER-child', name: 'Child' };

const setup = ({ canEdit, hidden }: { canEdit: boolean; hidden: boolean }) => {
  window.featureFlags = { HIDDEN_NATIVE_FILTERS: true };
  return render(
    <DependenciesRow
      filter={{ ...child, cascadeParentIds: ['NATIVE_FILTER-parent'] }}
    />,
    {
      useRedux: true,
      initialState: {
        dashboardInfo: {
          dash_edit_perm: canEdit,
          metadata: { native_filter_configuration: [parent(hidden), child] },
        },
        dashboardState: {},
        nativeFilters: {
          filters: { 'NATIVE_FILTER-parent': parent(hidden) },
        },
      },
    },
  );
};

afterEach(() => {
  window.featureFlags = {};
});

test('viewers are not told about a hidden parent filter', () => {
  setup({ canEdit: false, hidden: true });
  expect(screen.queryByText('Parent region')).not.toBeInTheDocument();
  expect(screen.queryByText('Dependent on')).not.toBeInTheDocument();
});

test('editors still see a hidden parent filter', () => {
  setup({ canEdit: true, hidden: true });
  expect(screen.getByText('Parent region')).toBeInTheDocument();
});

test('a visible parent is shown to viewers', () => {
  setup({ canEdit: false, hidden: false });
  expect(screen.getByText('Parent region')).toBeInTheDocument();
});
