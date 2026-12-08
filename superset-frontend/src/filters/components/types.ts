import { SetDataMaskHook } from '@superset-ui/core';
import { FilterBarOrientation } from 'src/dashboard/types';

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
export interface PluginFilterStylesProps {
  height: number;
  width: number;
  orientation?: FilterBarOrientation;
  overflow?: boolean;
}

export interface PluginFilterHooks {
  setDataMask: SetDataMaskHook;
  setFocusedFilter: () => void;
  unsetFocusedFilter: () => void;
  setHoveredFilter: () => void;
  unsetHoveredFilter: () => void;
  setFilterActive: (isActive: boolean) => void;
  // A parent filter's value changed, so this filter's selection no longer
  // belongs to the scope it was made in and a re-initialization is waiting on
  // it. While this is set the data on hand may still be the previous scope's,
  // so a plugin must not initialize itself from it.
  cascadeReinitPending?: boolean;
  // ...and the data that re-initialization needs has arrived: resolve whatever
  // default this filter has against the options or domain it now holds, which
  // it can take at face value, and report back once a value has settled.
  cascadeReinitTrigger?: boolean;
  onCascadeReinitComplete?: (filterId: string) => void;
}
