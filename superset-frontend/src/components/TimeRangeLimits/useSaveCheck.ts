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
import { useEffect, useRef, useState } from 'react';
import rison from 'rison';
import { SupersetClient } from '@superset-ui/core';
import {
  LIMIT_REQUEST_OPTIONS,
  Policy,
  SaveCheckResult,
} from 'src/utils/timeRangeLimits';

export type SaveCheckState = 'idle' | 'checking' | 'done' | 'failed';

export type SaveCheck = {
  state: SaveCheckState;
  /** The last answer, kept while a new check runs and after one fails. */
  result: SaveCheckResult | null;
  /** The policy of the last check that finished, answered or failed. */
  checkedPolicy: Policy | null;
};

export const SAVE_CHECK_DELAY = 500;

/** Whether the save check warns: no field errors, and charts, filters or unchecked charts to list. */
export function saveCheckWarns(
  saveCheck: SaveCheck | undefined,
  errors: Record<string, string>,
): boolean {
  const result =
    saveCheck &&
    (saveCheck.state === 'done' || saveCheck.state === 'checking') &&
    !Object.keys(errors).length
      ? saveCheck.result
      : null;
  return (
    !!result &&
    (result.charts.length > 0 ||
      result.filters.length > 0 ||
      result.unchecked.length > 0)
  );
}

/** Whether the save check has not answered `policy` yet: it waits or runs. */
export function saveCheckPending(
  saveCheck: SaveCheck,
  policy: Policy | null,
): boolean {
  return (
    saveCheck.state === 'idle' ||
    saveCheck.state === 'checking' ||
    JSON.stringify(saveCheck.checkedPolicy) !== JSON.stringify(policy)
  );
}

const IDLE: SaveCheck = { state: 'idle', result: null, checkedPolicy: null };

/**
 * Checks the edited limits on the server, one request per pause in editing
 * (the first one at once): the field errors and effective rules the editor
 * shows, and the charts and Time Range filter defaults the limits would
 * refuse. Each change of `attempt` sends the check again at once.
 */
export default function useSaveCheck({
  endpoint,
  policy,
  enabled,
  attempt = 0,
}: {
  endpoint: string | null;
  policy: Policy | null;
  enabled: boolean;
  attempt?: number;
}): SaveCheck {
  const [check, setCheck] = useState<SaveCheck>(IDLE);
  const policyKey = JSON.stringify(policy);
  const lastAttempt = useRef(attempt);
  const sent = useRef(false);

  useEffect(() => {
    if (!enabled || !endpoint) {
      sent.current = false;
      setCheck(IDLE);
      return undefined;
    }
    const retried = lastAttempt.current !== attempt;
    lastAttempt.current = attempt;
    const checkedPolicy: Policy | null = JSON.parse(policyKey);
    const controller = new AbortController();
    const timer = setTimeout(
      () => {
        sent.current = true;
        setCheck(previous => ({ ...previous, state: 'checking' }));
        SupersetClient.get({
          endpoint: `${endpoint}?q=${rison.encode({ policy: checkedPolicy })}`,
          ...LIMIT_REQUEST_OPTIONS,
          signal: controller.signal,
        })
          .then(({ json }) => {
            if (!controller.signal.aborted) {
              setCheck({
                state: 'done',
                result: (json as { result: SaveCheckResult }).result,
                checkedPolicy,
              });
            }
          })
          .catch(() => {
            if (!controller.signal.aborted) {
              setCheck(previous => ({
                state: 'failed',
                result: previous.result,
                checkedPolicy,
              }));
            }
          });
      },
      retried || !sent.current ? 0 : SAVE_CHECK_DELAY,
    );
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [enabled, endpoint, policyKey, attempt]);

  return check;
}
