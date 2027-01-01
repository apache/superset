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

test('keeps working after another chart replaces the global d3', () => {
  // In the browser every copy of d3 v3 sets window.d3 when it loads, so the
  // charts that import 'd3' replace the one this plugin imports as 'd3v3'.
  const globals = window as unknown as { d3?: unknown };
  globals.d3 = jest.requireActual('d3v3');
  const { default: parcoords } = jest.requireActual(
    '../src/vendor/parcoords/d3.parcoords',
  );
  globals.d3 = jest.requireActual('d3');

  try {
    expect(() => parcoords()).not.toThrow();
  } finally {
    delete globals.d3;
  }
});
