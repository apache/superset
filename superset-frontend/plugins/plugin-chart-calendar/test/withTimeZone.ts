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
import vm from 'vm';

const setTimeZone = (timeZone: string | undefined) => {
  vm.runInThisContext(
    timeZone === undefined
      ? 'delete process.env.TZ'
      : `process.env.TZ = ${JSON.stringify(timeZone)}`,
  );
};

/**
 * Runs the synchronous `fn` with the process time zone switched to
 * `timeZone`, then restores the previous value. `fn` must not be async: the
 * zone is restored as soon as it returns, before any awaited work would run.
 *
 * jest.config.js pins TZ at load, and the `process.env` jest hands to test
 * code is a copy, so assigning to it never reaches the runtime. Evaluating in
 * the outer context reaches the real `process.env`; Node re-reads TZ on
 * assignment and the change applies to every `Date` in the test sandbox.
 *
 * Use canonical IANA names: an unknown zone silently falls back to UTC, so the
 * zone the runtime resolved is compared with the requested one and a mismatch
 * throws instead of letting a guard pass vacuously.
 */
export default function withTimeZone<T>(timeZone: string, fn: () => T): T {
  const original: string | undefined = vm.runInThisContext('process.env.TZ');
  try {
    setTimeZone(timeZone);
    const resolved = new Intl.DateTimeFormat().resolvedOptions().timeZone;
    if (resolved !== timeZone) {
      throw new Error(
        `Time zone "${timeZone}" did not take effect (runtime resolved "${resolved}")`,
      );
    }
    return fn();
  } finally {
    setTimeZone(original);
  }
}
