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
import {
  ClientErrorObject,
  getClientErrorObject,
  JsonObject,
} from '@superset-ui/core';
import { RefreshPolicyAdjustment } from 'src/dashboard/types';

export type CopyRefreshAdjustment = {
  adjustments: RefreshPolicyAdjustment[];
  settings: JsonObject;
};

export type CopyRefusal = {
  parsed: ClientErrorObject;
  adjustment?: CopyRefreshAdjustment;
};

/**
 * Parses a failed dashboard copy. `adjustment` is set when the copy was
 * refused only for breaking the admin's refresh limits, with the changes
 * and settings that would let it through.
 */
export default async function getCopyRefreshAdjustment(
  error: Parameters<typeof getClientErrorObject>[0],
): Promise<CopyRefusal> {
  const parsed = (await getClientErrorObject(error)) as ClientErrorObject & {
    refresh_policy_adjustments?: RefreshPolicyAdjustment[];
    adjusted_refresh_settings?: JsonObject;
  };
  const {
    refresh_policy_adjustments: adjustments,
    adjusted_refresh_settings: settings,
  } = parsed;
  if (!Array.isArray(adjustments) || !adjustments.length || !settings) {
    return { parsed };
  }
  return { parsed, adjustment: { adjustments, settings } };
}
