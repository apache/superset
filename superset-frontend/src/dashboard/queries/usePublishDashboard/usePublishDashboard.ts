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
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { SupersetClient } from '@superset-ui/core';
import { t } from '@apache-superset/core/translation';
import { useToasts } from 'src/components/MessageToasts/withToasts';
import { announceIfDeferred } from 'src/core/deferredWrites';
import { useDashboardStateStore } from 'src/dashboard/stores';
import { rebaselinePublishedInSnapshot } from 'src/dashboard/util/rebaselineHydrationDashboardInfo';
import { getClientErrorFromUnknown } from '../getClientError';
import { dashboardKeys } from '../keys';
import { isCurrentDashboard } from '../updateDashboardApi';

/** Publishes / unpublishes a dashboard. */
export function usePublishDashboard(id: number) {
  const { addSuccessToast, addDangerToast } = useToasts();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (isPublished: boolean) =>
      SupersetClient.put({
        endpoint: `/api/v1/dashboard/${id}`,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ published: isPublished }),
      }).then(response => ({ response, isPublished })),
    onSuccess: ({ response, isPublished }) => {
      // Ignore a response that resolved after the user navigated away.
      if (!isCurrentDashboard(id)) return;
      // Held, so the dashboard is still as published as it was; moving the
      // toggle would show a state the server did not accept.
      if (announceIfDeferred(response, addSuccessToast)) return;
      addSuccessToast(
        isPublished
          ? t('This dashboard is now published')
          : t('This dashboard is now hidden'),
      );
      useDashboardStateStore.getState().setIsPublished(isPublished);
      queryClient.invalidateQueries({ queryKey: dashboardKeys.detail(id) });
      // Patch only `isPublished` in the discard snapshot so the publish state
      // survives a later in-place discard without baking unsaved edits into it.
      rebaselinePublishedInSnapshot(id, isPublished);
    },
    onError: async (response: unknown) => {
      if (!isCurrentDashboard(id)) return;
      // Prefer the server's own message; fall back to the generic permission
      // text when it carries nothing useful.
      const { error } = await getClientErrorFromUnknown(response);
      addDangerToast(
        error && error !== 'Forbidden'
          ? error
          : t('You do not have permissions to edit this dashboard.'),
      );
    },
  });
}
