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
import { FetchRetryOptions } from '@superset-ui/core';
import { getFetchRetryOptions } from './setupClient';

const delayAt = (options: FetchRetryOptions, attempt: number): number => {
  const { retryDelay } = options;
  if (typeof retryDelay !== 'function') {
    throw new Error('retryDelay should be a function');
  }
  return retryDelay(attempt, null, null);
};

afterEach(() => {
  jest.restoreAllMocks();
});

test('uses the defaults when the retry config is missing', () => {
  jest.spyOn(Math, 'random').mockReturnValue(0);
  const options = getFetchRetryOptions({});

  expect(options.retries).toBe(3);
  expect(options.retryOn).toEqual([502, 503, 504]);
  expect(delayAt(options, 0)).toBe(1000);
  expect(delayAt(options, 1)).toBe(2000);
  expect(delayAt(options, 2)).toBe(4000);
  expect(delayAt(options, 4)).toBe(10000);
});

test('uses the defaults when the retry config values are null', () => {
  jest.spyOn(Math, 'random').mockReturnValue(0);
  const options = getFetchRetryOptions({
    SUPERSET_CLIENT_RETRY_ATTEMPTS: null,
    SUPERSET_CLIENT_RETRY_DELAY: null,
    SUPERSET_CLIENT_RETRY_BACKOFF_MULTIPLIER: null,
    SUPERSET_CLIENT_RETRY_MAX_DELAY: null,
    SUPERSET_CLIENT_RETRY_STATUS_CODES: null,
  });

  expect(options.retries).toBe(3);
  expect(options.retryOn).toEqual([502, 503, 504]);
  expect(delayAt(options, 1)).toBe(2000);
});

test('honours SUPERSET_CLIENT_RETRY_ATTEMPTS set to 0', () => {
  const options = getFetchRetryOptions({ SUPERSET_CLIENT_RETRY_ATTEMPTS: 0 });

  expect(options.retries).toBe(0);
});

test('honours SUPERSET_CLIENT_RETRY_DELAY set to 0', () => {
  jest.spyOn(Math, 'random').mockReturnValue(0.5);
  const options = getFetchRetryOptions({ SUPERSET_CLIENT_RETRY_DELAY: 0 });

  expect(delayAt(options, 0)).toBe(0);
  expect(delayAt(options, 3)).toBe(0);
});

test('honours SUPERSET_CLIENT_RETRY_BACKOFF_MULTIPLIER and MAX_DELAY set to 0', () => {
  jest.spyOn(Math, 'random').mockReturnValue(0);

  const noBackoff = getFetchRetryOptions({
    SUPERSET_CLIENT_RETRY_BACKOFF_MULTIPLIER: 0,
  });
  expect(delayAt(noBackoff, 1)).toBe(0);

  const noMaxDelay = getFetchRetryOptions({
    SUPERSET_CLIENT_RETRY_MAX_DELAY: 0,
  });
  expect(delayAt(noMaxDelay, 0)).toBe(0);
});

test('passes configured retry values through', () => {
  jest.spyOn(Math, 'random').mockReturnValue(0);
  const options = getFetchRetryOptions({
    SUPERSET_CLIENT_RETRY_ATTEMPTS: 5,
    SUPERSET_CLIENT_RETRY_DELAY: 200,
    SUPERSET_CLIENT_RETRY_BACKOFF_MULTIPLIER: 3,
    SUPERSET_CLIENT_RETRY_MAX_DELAY: 1000,
    SUPERSET_CLIENT_RETRY_STATUS_CODES: [500],
  });

  expect(options.retries).toBe(5);
  expect(options.retryOn).toEqual([500]);
  expect(delayAt(options, 1)).toBe(600);
  expect(delayAt(options, 2)).toBe(1000);
});
