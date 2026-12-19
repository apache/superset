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

const bigIntReplacer = (_key: string, value: unknown) =>
  typeof value === 'bigint' ? value.toString() : value;

/**
 * `JSON.stringify` that tolerates BigInt values.
 *
 * Integers outside the safe range are parsed as native BigInt values
 * (json-bigint in SupersetClient) and can reach filter values, cross-filter
 * data masks, chart state and row data. Plain `JSON.stringify` throws
 * "Do not know how to serialize a BigInt" on them; this writes them as
 * decimal strings, keeping their full precision.
 *
 * `space` is passed through to `JSON.stringify` for indented output.
 */
export default function stringifyWithBigInt(
  value: unknown,
  space?: string | number,
): string {
  return JSON.stringify(value, bigIntReplacer, space);
}
