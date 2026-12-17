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

/**
 * @fileoverview The serializable contract between snapshot capture, print
 * layout derivation, and whoever renders or ships the result (the print
 * view and the PDF endpoint).
 *
 * Everything here is plain JSON-compatible data. A `PrintLayout` refers to
 * widgets by node id only; the widget's type, props and style are read from
 * the `CanvasSnapshot` that always travels alongside it, so configuration
 * exists in exactly one place and cannot drift between the two.
 */

import { useEffect, useState } from 'react';
import { useParams } from 'react-router-dom';
import { Typography } from '@superset-ui/core/components';
import CanvasPrintView from './CanvasPrintView';
import { getCanvasPrintSnapshot } from './printApi';
import { transformPrintLayout } from './transformPrintLayout';
import type { PrintDocument } from './types';

/** An isolated, owner-authorized print route; it never mounts the live editor. */
export default function CanvasPrintPage() {
  const { key } = useParams<{ key: string }>();
  const [state, setState] = useState<{
    key: string;
    document?: PrintDocument;
    failed?: boolean;
  }>({ key });
  useEffect(() => {
    let active = true;
    const controller = new AbortController();
    getCanvasPrintSnapshot(key, controller.signal).then(
      document => {
        if (active) setState({ key, document });
      },
      () => {
        if (active) setState({ key, failed: true });
      },
    );
    return () => {
      active = false;
      controller.abort();
    };
  }, [key]);
  if (state.key !== key || (!state.document && !state.failed))
    return (
      <main className="canvas-print-document" data-print-status="loading" />
    );
  if (state.failed || !state.document)
    return (
      <main className="canvas-print-document" data-print-status="failed">
        <Typography.Text role="alert">
          Print snapshot is unavailable.
        </Typography.Text>
      </main>
    );
  try {
    const { snapshot, settings } = state.document;
    return (
      <CanvasPrintView
        snapshot={snapshot}
        layout={transformPrintLayout(snapshot, settings)}
      />
    );
  } catch {
    return (
      <main className="canvas-print-document" data-print-status="failed">
        <Typography.Text role="alert">
          Print layout could not be created.
        </Typography.Text>
      </main>
    );
  }
}
