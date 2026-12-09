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
import { useCallback, useEffect, useMemo, useState } from 'react';
import { t } from '@apache-superset/core/translation';
import { styled } from '@apache-superset/core/theme';
import { SupersetClient, getClientErrorObject } from '@superset-ui/core';
import {
  Card,
  Label,
  type LabelType,
  Loading,
  Typography,
} from '@superset-ui/core/components';
import SubMenu from 'src/features/home/SubMenu';
import { useToasts } from 'src/components/MessageToasts/withToasts';

export type DoctorResult = {
  status: 'ok' | 'info' | 'warn' | 'fail';
  message: string;
  fix: string;
  details: string[];
  check: string;
  area: string;
};

const STATUS_LABEL: Record<DoctorResult['status'], LabelType> = {
  ok: 'success',
  info: 'info',
  warn: 'warning',
  fail: 'error',
};

const STATUS_TEXT: Record<DoctorResult['status'], () => string> = {
  ok: () => t('ok'),
  info: () => t('info'),
  warn: () => t('warn'),
  fail: () => t('fail'),
};

const Content = styled.div`
  ${({ theme }) => `
    padding: 0 ${theme.sizeUnit * 4}px ${theme.sizeUnit * 4}px;
    .ant-card {
      margin-bottom: ${theme.sizeUnit * 4}px;
    }
    .doctor-row {
      display: flex;
      gap: ${theme.sizeUnit * 2}px;
      align-items: baseline;
    }
    .doctor-check {
      white-space: nowrap;
      flex-shrink: 0;
    }
    .doctor-fix {
      margin: ${theme.sizeUnit}px 0 ${theme.sizeUnit * 3}px;
    }
  `}
`;

function Doctor() {
  const { addDangerToast } = useToasts();
  const exportReport = useCallback(() => {
    SupersetClient.get({
      endpoint: '/api/v1/doctor/export/',
      parseMethod: 'text',
    })
      .then(({ text }) => {
        const url = URL.createObjectURL(
          new Blob([text], { type: 'text/markdown' }),
        );
        const link = document.createElement('a');
        link.href = url;
        link.download = 'superset-doctor.md';
        link.click();
        // Some browsers start the download after click() returns.
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      })
      .catch(async response => {
        const { error } = await getClientErrorObject(response);
        addDangerToast(t('Could not export the report: %s', String(error)));
      });
  }, [addDangerToast]);
  const [results, setResults] = useState<DoctorResult[] | null>(null);
  const [generatedAt, setGeneratedAt] = useState('');

  const load = useCallback(() => {
    setResults(null);
    SupersetClient.get({ endpoint: '/api/v1/doctor/' })
      .then(({ json }) => {
        setResults(json.results);
        setGeneratedAt(json.generated_at);
      })
      .catch(async response => {
        const { error } = await getClientErrorObject(response);
        addDangerToast(t('Could not run the checks: %s', String(error)));
        setResults([]);
      });
  }, [addDangerToast]);

  useEffect(load, [load]);

  const areas = useMemo(() => {
    const grouped = new Map<string, DoctorResult[]>();
    (results ?? []).forEach(result =>
      grouped.set(result.area, [...(grouped.get(result.area) ?? []), result]),
    );
    return [...grouped.entries()];
  }, [results]);

  return (
    <>
      <SubMenu
        name={t('Doctor')}
        buttons={[
          { name: t('Refresh'), buttonStyle: 'secondary', onClick: load },
          {
            name: t('Export for review'),
            buttonStyle: 'primary',
            onClick: exportReport,
          },
        ]}
      />
      <Content>
        {results === null ? (
          <Loading position="inline-centered" />
        ) : (
          <>
            {generatedAt && (
              <Typography.Paragraph type="secondary">
                {t(
                  'Checked at %s. Some checks read the metadata database.',
                  generatedAt,
                )}
              </Typography.Paragraph>
            )}
            {areas.map(([area, areaResults]) => (
              <Card key={area} title={area}>
                {areaResults.map((result, index) => (
                  <div key={`${result.check}-${index}`}>
                    <div className="doctor-row">
                      <Label type={STATUS_LABEL[result.status]}>
                        {STATUS_TEXT[result.status]()}
                      </Label>
                      <Typography.Text code className="doctor-check">
                        {result.check}
                      </Typography.Text>
                      <Typography.Text>{result.message}</Typography.Text>
                    </div>
                    {result.fix && (
                      <Typography.Paragraph
                        className="doctor-fix"
                        type="secondary"
                      >
                        {t('Fix: %s', result.fix)}
                      </Typography.Paragraph>
                    )}
                    {result.details?.length > 0 && (
                      <details className="doctor-fix">
                        <summary>
                          {t('Details (%s)', result.details.length)}
                        </summary>
                        <ul>
                          {result.details.map(detail => (
                            <li key={detail}>{detail}</li>
                          ))}
                        </ul>
                      </details>
                    )}
                  </div>
                ))}
              </Card>
            ))}
          </>
        )}
      </Content>
    </>
  );
}

export default Doctor;
