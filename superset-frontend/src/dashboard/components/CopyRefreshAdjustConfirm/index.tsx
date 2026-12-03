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
import { useCallback } from 'react';
import { useDispatch, useSelector } from 'react-redux';
import { t } from '@apache-superset/core/translation';
import type { JsonObject } from '@superset-ui/core';
import { Modal } from '@superset-ui/core/components';
import {
  saveDashboardRequest,
  setCopyRefreshAdjust,
} from 'src/dashboard/actions/dashboardState';
import {
  DashboardState,
  RefreshPolicyAdjustment,
  RootState,
} from 'src/dashboard/types';
import { SAVE_TYPE_NEWDASHBOARD_ADJUSTED } from 'src/dashboard/util/constants';
import { formatBound } from '../RefreshFrequency';

const fieldLabel = (field: string): string => {
  if (field.endsWith('.minimum_refresh_interval')) {
    return t('Shortest interval');
  }
  if (field.endsWith('.maximum_refresh_interval')) {
    return t('Longest interval');
  }
  return t('Default refresh frequency');
};

const describe = ({ field, old, new: next }: RefreshPolicyAdjustment) =>
  `${fieldLabel(field)}: ${formatBound(old)} → ${formatBound(next)}`;

const CopyRefreshAdjustConfirm = () => {
  const dispatch = useDispatch();
  const metadata = useSelector<
    RootState,
    DashboardState['copyRefreshAdjustMetadata']
  >(({ dashboardState }) => dashboardState.copyRefreshAdjustMetadata);

  const onHide = useCallback(
    () => dispatch(setCopyRefreshAdjust(undefined)),
    [dispatch],
  );
  const onConfirm = useCallback(() => {
    if (metadata) {
      dispatch(setCopyRefreshAdjust(undefined));
      dispatch(
        saveDashboardRequest(
          {
            ...metadata.data,
            metadata: {
              ...(metadata.data.metadata as JsonObject),
              ...metadata.settings,
            },
          },
          metadata.dashboardId,
          SAVE_TYPE_NEWDASHBOARD_ADJUSTED,
        ),
      );
    }
  }, [dispatch, metadata]);

  if (!metadata) {
    return null;
  }

  return (
    <Modal
      show
      name="copy-refresh-adjust-confirm"
      title={t('Adjust refresh settings?')}
      onHide={onHide}
      onHandledPrimaryAction={onConfirm}
      primaryButtonName={t('Adjust and copy')}
    >
      {metadata.changed && (
        <p>
          {t(
            'The changes needed changed since you reviewed them. Review the new list.',
          )}
        </p>
      )}
      <p>
        {t(
          "The copy's refresh settings don't fit the admin's current refresh limits. Saving the copy makes these changes:",
        )}
      </p>
      <ul>
        {metadata.adjustments.map(adjustment => (
          <li key={adjustment.field}>{describe(adjustment)}</li>
        ))}
      </ul>
      <p>
        {t(
          'The original dashboard is not changed. Adjust and copy to save the copy with these changes, or cancel to copy nothing.',
        )}
      </p>
    </Modal>
  );
};

export default CopyRefreshAdjustConfirm;
