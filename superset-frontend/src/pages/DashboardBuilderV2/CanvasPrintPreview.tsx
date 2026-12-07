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

import { useState } from 'react';
import { isEqual } from 'lodash-es';
import { t } from '@apache-superset/core/translation';
import { Button, Flex, Modal } from '@superset-ui/core/components';
import { Alert } from '@apache-superset/core/components';
import { widgetLabel } from 'src/core/dashboard/widgetLabel';
import { downloadBlob } from 'src/utils/export';
import type { PrintSettings } from 'src/core/dashboard/printing/types';
import CanvasPrintSettings from './CanvasPrintSettings';
import CanvasPdfViewer from './CanvasPdfViewer';
import useCanvasPrintPreview, {
  defaultPrintSettings,
  type CanvasPrintSession,
} from './useCanvasPrintPreview';

/** A preview session owns settings and a PDF without changing the source Canvas. */
export default function CanvasPrintPreview({
  session,
  onClose,
}: {
  session: CanvasPrintSession;
  onClose: () => void;
}) {
  const [initialSettings] = useState(() =>
    defaultPrintSettings(session.sourceRowUnitPx),
  );
  const [settings, setSettings] = useState<PrintSettings | undefined>(
    initialSettings,
  );
  const { result, generating, error, failure, generate } =
    useCanvasPrintPreview(session);
  const outdated = !!error || !settings || !isEqual(settings, result?.settings);
  const [downloadError, setDownloadError] = useState(false);

  return (
    <Modal
      show
      title={t('Print / Export PDF')}
      onHide={onClose}
      width="90%"
      maskClosable={false}
      hideFooter
      styles={{ body: { maxHeight: '75vh', overflowY: 'auto' } }}
    >
      <Flex vertical gap="middle">
        <CanvasPrintSettings
          initialSettings={initialSettings}
          disabled={generating}
          onChange={setSettings}
        />
        <Flex gap="small" justify="flex-end">
          <Button onClick={onClose}>{t('Close')}</Button>
          <Button
            disabled={!settings || generating}
            onClick={() => {
              if (settings) generate(settings);
            }}
          >
            {error ? t('Retry') : t('Apply settings')}
          </Button>
          <Button
            buttonStyle="primary"
            disabled={!result || generating || outdated}
            onClick={() => {
              if (result && !generating && !outdated) {
                try {
                  downloadBlob(result.blob, result.filename);
                  setDownloadError(false);
                } catch {
                  setDownloadError(true);
                }
              }
            }}
          >
            {t('Download PDF')}
          </Button>
        </Flex>
        <p>
          {t(
            'Canvas content and filters are captured when this preview opens.',
          )}
          <br />
          {t('Applying PDF setting changes reruns data queries.')}
          <br />
          {t(
            'Note: this generated preview is not saved, download the PDF to keep it.',
          )}
        </p>
        {!settings && (
          <p role="alert">
            {t('Enter nonnegative margins that leave a printable area.')}
          </p>
        )}
        <output aria-live="polite">
          {generating
            ? t('Generating PDF preview…')
            : result && outdated
              ? t('Preview is outdated. Apply settings before downloading.')
              : ''}
        </output>
        {error && <p role="alert">{error}</p>}
        {error && failure && (
          <div>
            {failure.blocks.length ? (
              <ul>
                {failure.blocks.map(block => {
                  const node = session.snapshot.nodes[block.nodeId];
                  return (
                    <li key={block.nodeId}>
                      {t(
                        'Block: %s',
                        node
                          ? widgetLabel(node.type, node.props) || node.type
                          : block.nodeId,
                      )}{' '}
                      ({block.nodeId}) —{' '}
                      {block.reason === 'not_ready'
                        ? t(
                            'Data or rendering did not finish before the deadline.',
                          )
                        : t(
                            'Data loading or rendering failed. Check this block’s configuration and data access.',
                          )}
                    </li>
                  );
                })}
              </ul>
            ) : (
              <p>
                {t(
                  'No individual failing block could be identified. The request or print document may have failed before block diagnostics were available.',
                )}
              </p>
            )}
            <p>{t('Reference ID: %s', failure.referenceId ?? '')}</p>
          </div>
        )}
        {downloadError && (
          <p role="alert">
            {t('Unable to download the PDF. Please try again.')}
          </p>
        )}
        {result && (!settings || !isEqual(settings, result.settings)) && (
          <Alert
            type="warning"
            showIcon
            closable={false}
            message={
              <strong>
                {t(
                  'This preview does not reflect setting changes yet! Downloading now would capture this old version; click apply settings to view and download the modified version.',
                )}
              </strong>
            }
          />
        )}
        {result && (
          <CanvasPdfViewer
            key={result.objectUrl}
            objectUrl={result.objectUrl}
          />
        )}
      </Flex>
    </Modal>
  );
}
