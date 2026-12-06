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

// Node preload (NODE_OPTIONS=--import=<this file>) for `supersetbot docker`.
// Every invocation, --dry-run included, pages the repo's full tag list through
// the GitHub API to find the latest release, all against the GITHUB_TOKEN
// installation quota shared by every workflow in the repo. This serves repeat
// reads of the same /tags page from SUPERSETBOT_TAGS_CACHE_DIR, so a job that
// runs supersetbot many times pays for the list once. Only 200 responses are
// cached: 403/429/5xx still reach octokit's throttling and the caller's retry.
// Each /tags request appends `hit` or `miss` to requests.log in that directory.
import { appendFileSync, mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { join } from 'node:path';

const dir = process.env.SUPERSETBOT_TAGS_CACHE_DIR;
const upstreamFetch = globalThis.fetch;
const TAGS_PATH = /^\/repos\/[^/]+\/[^/]+\/tags$/;
// The cached body is stored decoded, so its original encoding/length no longer apply.
const DROPPED_HEADERS = new Set(['content-encoding', 'content-length', 'transfer-encoding']);

if (dir && typeof upstreamFetch === 'function') {
  mkdirSync(dir, { recursive: true });
  globalThis.fetch = async (input, init = {}) => {
    const request = input instanceof Request ? input : null;
    const url = new URL(request ? request.url : String(input));
    const method = (init.method || request?.method || 'GET').toUpperCase();
    if (method !== 'GET' || url.origin !== 'https://api.github.com' || !TAGS_PATH.test(url.pathname)) {
      return upstreamFetch(input, init);
    }
    const file = join(dir, `${createHash('sha256').update(url.href).digest('hex')}.json`);
    let cached = null;
    try {
      cached = JSON.parse(readFileSync(file, 'utf8'));
    } catch {
      // Not cached yet (or unreadable): fetch it.
    }
    appendFileSync(join(dir, 'requests.log'), `${cached ? 'hit' : 'miss'} ${url.pathname}${url.search}\n`);
    if (cached) {
      return new Response(cached.body, { status: 200, headers: cached.headers });
    }
    const response = await upstreamFetch(input, init);
    if (response.status !== 200) {
      return response;
    }
    const body = await response.text();
    const headers = Object.fromEntries([...response.headers].filter(([name]) => !DROPPED_HEADERS.has(name)));
    const tmp = `${file}.${process.pid}.tmp`;
    writeFileSync(tmp, JSON.stringify({ headers, body }));
    renameSync(tmp, file);
    return new Response(body, { status: 200, statusText: response.statusText, headers });
  };
}
