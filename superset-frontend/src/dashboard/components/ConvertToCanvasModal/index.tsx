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
import { useHistory } from 'react-router-dom';
import { t } from '@apache-superset/core/translation';
import { styled } from '@apache-superset/core/theme';
import { Alert } from '@apache-superset/core/components';
import { getClientErrorObject, SupersetClient } from '@superset-ui/core';
import { Form, Input, List, Typography } from '@superset-ui/core/components';
import { StandardModal } from 'src/components/Modal';

/** One thing the conversion left out, as the API reports it. */
export interface ConversionIssue {
  code: string;
  message: string;
  source?: string;
}

export interface ConvertedCanvas {
  id: number;
  uuid: string;
  report: ConversionIssue[];
  /** Worth knowing, but nothing was left out for it: a name in use, say. */
  notices?: ConversionIssue[];
}

export async function convertDashboardToCanvas(
  dashboardId: number,
  title: string,
): Promise<ConvertedCanvas> {
  const { json } = await SupersetClient.post({
    endpoint: `/api/v1/canvas/from_dashboard/${dashboardId}`,
    jsonPayload: title ? { title } : {},
  });
  return json as ConvertedCanvas;
}

const ModalContent = styled.div`
  padding: ${({ theme }) => theme.sizeUnit * 4}px;
`;

interface Props {
  dashboardId: number;
  dashboardTitle: string;
  show: boolean;
  onHide: () => void;
}

/**
 * Copies the dashboard into a new canvas. The dashboard is left as it is;
 * the canvas shows the same saved charts. Whatever the canvas does not model
 * is listed before the person opens it, so nothing is lost quietly.
 */
export default function ConvertToCanvasModal({
  dashboardId,
  dashboardTitle,
  show,
  onHide,
}: Props) {
  const history = useHistory();
  const [title, setTitle] = useState(dashboardTitle);
  const [converting, setConverting] = useState(false);
  const [error, setError] = useState<string>();
  const [created, setCreated] = useState<ConvertedCanvas>();

  const convert = async () => {
    setConverting(true);
    setError(undefined);
    try {
      setCreated(await convertDashboardToCanvas(dashboardId, title.trim()));
    } catch (response) {
      const { error: message } = await getClientErrorObject(
        response as Parameters<typeof getClientErrorObject>[0],
      );
      setError(message || t('The canvas could not be created.'));
    } finally {
      setConverting(false);
    }
  };

  const open = () => {
    if (created) history.push(`/canvas/${created.id}/`);
  };

  return (
    <StandardModal
      show={show}
      onHide={onHide}
      onSave={created ? open : convert}
      saveText={created ? t('Open canvas') : t('Create canvas')}
      saveDisabled={!created && !title.trim()}
      saveLoading={converting}
      title={t('Create canvas from dashboard')}
    >
      <ModalContent>
        {created ? (
          <div data-test="convert-to-canvas-result">
            <Typography.Paragraph>
              {created.report.length
                ? t(
                    'The canvas is ready. These parts of the dashboard have no canvas equivalent and were left out:',
                  )
                : t(
                    'The canvas is ready. Everything on the dashboard was carried over.',
                  )}
            </Typography.Paragraph>
            {created.report.length > 0 && (
              <List
                size="small"
                dataSource={created.report}
                renderItem={(issue: ConversionIssue) => (
                  <List.Item>
                    <Typography.Text>{issue.message}</Typography.Text>
                  </List.Item>
                )}
              />
            )}
            {(created.notices ?? []).map(notice => (
              <Alert
                key={notice.code}
                type="info"
                closable={false}
                message={notice.message}
              />
            ))}
          </div>
        ) : (
          <Form layout="vertical">
            <Typography.Paragraph>
              {t(
                'A new canvas is created with the same charts, filters and layout. This dashboard is not changed.',
              )}
            </Typography.Paragraph>
            <Form.Item label={t('Canvas title')} required>
              <Input
                aria-label={t('Canvas title')}
                value={title}
                maxLength={500}
                onChange={event => setTitle(event.target.value)}
                data-test="convert-to-canvas-title"
              />
            </Form.Item>
            {error && <Alert type="error" closable={false} message={error} />}
          </Form>
        )}
      </ModalContent>
    </StandardModal>
  );
}
