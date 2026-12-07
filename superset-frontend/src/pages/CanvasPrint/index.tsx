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

import { useEffect, useState } from 'react';
import { useParams } from 'react-router-dom';
import { FeatureFlag, isFeatureEnabled } from '@superset-ui/core';
import { t } from '@apache-superset/core/translation';
import { ErrorBoundary } from 'src/components/ErrorBoundary';
import CanvasPrintView from 'src/core/dashboard/printing/CanvasPrintView';
import {
  canvasPrintError,
  getCanvasPrintSnapshot,
} from 'src/core/dashboard/printing/printApi';
import type { CanvasPdfRequest } from 'src/core/dashboard/printing/types';

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** Failures must be observable by the backend, including failures before mount. */
function FailedDocument({ message }: { message: string }) {
  return (
    <main className="canvas-print-document" data-print-status="failed">
      <div className="canvas-print-error" role="alert">
        {message}
      </div>
    </main>
  );
}

function SnapshotDocument({ snapshotKey }: { snapshotKey: string }) {
  const [payload, setPayload] = useState<CanvasPdfRequest>();
  const [error, setError] = useState<string>();

  useEffect(() => {
    const controller = new AbortController();
    void getCanvasPrintSnapshot(snapshotKey, controller.signal).then(
      value => {
        if (!controller.signal.aborted) setPayload(value);
      },
      failure => {
        if (!controller.signal.aborted)
          setError(canvasPrintError(failure).message);
      },
    );
    return () => controller.abort();
  }, [snapshotKey]);

  if (error) return <FailedDocument message={error} />;
  if (!payload) {
    return (
      <main className="canvas-print-document" data-print-status="loading" />
    );
  }
  return (
    <ErrorBoundary
      showMessage={false}
      onError={() => setError(t('The print document could not be rendered.'))}
    >
      <CanvasPrintView snapshot={payload.snapshot} layout={payload.layout} />
    </ErrorBoundary>
  );
}

/** Internal HTML page visited by authenticated Chromium, not the PDF preview. */
export default function CanvasPrint() {
  const { key } = useParams<{ key: string }>();
  if (!isFeatureEnabled(FeatureFlag.CanvasPdfExport)) {
    return <FailedDocument message={t('Canvas PDF export is disabled.')} />;
  }
  if (!UUID.test(key)) {
    return <FailedDocument message={t('The print snapshot key is invalid.')} />;
  }
  return <SnapshotDocument key={key} snapshotKey={key} />;
}
