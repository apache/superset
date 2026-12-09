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
  Button,
  Card,
  Label,
  Modal,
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
  // A change the page can apply for this finding.
  action?: DoctorAction | null;
};

export type DoctorAction = {
  object_type: 'chart' | 'dataset';
  object_id: number;
  field: string;
  value: number | null;
  // The value the check saw when it ran, when the check reports it.
  current?: number | null;
};

type Suggestion = {
  object_type: DoctorAction['object_type'];
  object_id: number;
  field: string;
  current: number | null;
  proposed: number | null;
};

// What apply returns; undo takes it back unchanged.
type AppliedChange = {
  suggestion: Suggestion;
  object_uuid: string;
  applied_version_uuid: string;
  restore_version_uuid: string;
  applied_at: string;
  // Set when another edit was saved while the change was applied.
  concurrent_edit?: boolean;
  message?: string;
};

type MeasureWindow = {
  hits: number;
  misses: number;
  miss_query_ms_p50: number | null;
};

type Measurement = {
  status: 'ok' | 'not_enough_data';
  reason?: string;
  cache_timeout?: number | null;
  // The most seconds old cached data can be, given the cache_timeout; null
  // when the cache_timeout sets no bound of its own.
  max_age_s?: number | null;
  before?: MeasureWindow;
  after?: MeasureWindow;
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
    .doctor-action {
      display: flex;
      gap: ${theme.sizeUnit * 2}px;
      align-items: center;
      margin-bottom: ${theme.sizeUnit * 3}px;
    }
  `}
`;

const showValue = (value: number | null) =>
  value === null ? t('not set') : String(value);

const actionKey = ({
  object_type,
  object_id,
  field,
}: Pick<DoctorAction, 'object_type' | 'object_id' | 'field'>) =>
  `${object_type}-${object_id}-${field}`;

const describeWindow = (label: string, window: MeasureWindow) =>
  t(
    '%s: %s hits, %s misses, median miss time %s',
    label,
    window.hits,
    window.misses,
    window.miss_query_ms_p50 === null
      ? t('unknown')
      : t('%s ms', window.miss_query_ms_p50),
  );

function ResultAction({
  action,
  record,
  onRecord,
}: {
  action: DoctorAction;
  record?: AppliedChange;
  onRecord: (key: string, record?: AppliedChange) => void;
}) {
  const { addDangerToast, addSuccessToast } = useToasts();
  const [pending, setPending] = useState<Suggestion | null>(null);
  const [measurement, setMeasurement] = useState<Measurement | null>(null);
  const fail =
    (describe: (error: string) => string) => async (response: Response) => {
      const { error } = await getClientErrorObject(response);
      addDangerToast(describe(String(error)));
    };

  // The suggestion carries the value shown in the confirmation, read here at
  // click time, so the server refuses the change if the object is edited
  // before it is confirmed. The value the check saw is sent as expected (see
  // apply), so an edit between the check and the click is refused too. The
  // chart API returns cache_timeout as a string, the dataset API as a number.
  const confirm = () =>
    SupersetClient.get({
      endpoint: `/api/v1/${action.object_type}/${action.object_id}`,
    })
      .then(({ json }) =>
        setPending({
          object_type: action.object_type,
          object_id: action.object_id,
          field: action.field,
          current:
            json.result[action.field] == null
              ? null
              : Number(json.result[action.field]),
          proposed: action.value,
        }),
      )
      .catch(fail(error => t('Could not read the current value: %s', error)));

  const apply = () => {
    const suggestion = pending;
    setPending(null);
    SupersetClient.post({
      endpoint: '/api/v1/doctor/actions/apply',
      // null and 0 are values, so only a missing current is left out.
      jsonPayload:
        action.current === undefined
          ? suggestion
          : { ...suggestion, expected: action.current },
    })
      .then(({ json }) => {
        setMeasurement(null);
        onRecord(actionKey(action), json.result);
      })
      .catch(fail(error => t('Could not apply the change: %s', error)));
  };

  const undo = () =>
    SupersetClient.post({
      endpoint: '/api/v1/doctor/actions/undo',
      jsonPayload: record,
    })
      .then(({ json }) => {
        addSuccessToast(
          t('Restored %s to %s', action.field, showValue(json.result.value)),
        );
        setMeasurement(null);
        onRecord(actionKey(action));
      })
      .catch(fail(error => t('Could not undo the change: %s', error)));

  const measure = () => {
    if (!record) return;
    // applied_at is naive UTC; send it as is so no local offset is added.
    const params = new URLSearchParams({
      object_type: action.object_type,
      object_id: String(action.object_id),
      since: record.applied_at,
    });
    SupersetClient.get({
      endpoint: `/api/v1/doctor/actions/measure?${params}`,
    })
      .then(({ json }) => setMeasurement(json.result))
      .catch(fail(error => t('Could not measure the change: %s', error)));
  };

  return (
    <>
      <div className="doctor-action">
        {record ? (
          <>
            <Typography.Text>
              {t(
                'Applied: %s %s %s from %s to %s at %s UTC.',
                action.object_type,
                action.object_id,
                action.field,
                showValue(record.suggestion.current),
                showValue(record.suggestion.proposed),
                record.applied_at,
              )}
            </Typography.Text>
            <Button buttonSize="small" buttonStyle="secondary" onClick={undo}>
              {t('Undo')}
            </Button>
            <Button
              buttonSize="small"
              buttonStyle="secondary"
              onClick={measure}
            >
              {t('Measure')}
            </Button>
          </>
        ) : (
          <Button buttonSize="small" buttonStyle="primary" onClick={confirm}>
            {t('Apply')}
          </Button>
        )}
      </div>
      {record?.concurrent_edit && (
        <Typography.Paragraph className="doctor-fix" type="warning">
          {record.message}
        </Typography.Paragraph>
      )}
      {measurement && (
        <div className="doctor-fix">
          {measurement.cache_timeout !== undefined && (
            <Typography.Paragraph type="secondary">
              {measurement.max_age_s
                ? t(
                    'Data served from the cache is at most %s seconds old, by construction of cache_timeout %s.',
                    measurement.max_age_s,
                    measurement.cache_timeout,
                  )
                : t(
                    'cache_timeout is %s, so it sets no bound of its own on the age of data served from the cache.',
                    showValue(measurement.cache_timeout),
                  )}
              {action.object_type === 'dataset' &&
                ` ${t('Charts with their own cache_timeout use theirs.')}`}
            </Typography.Paragraph>
          )}
          {measurement.before && (
            <Typography.Paragraph type="secondary">
              {describeWindow(t('Before'), measurement.before)}
            </Typography.Paragraph>
          )}
          {measurement.after && (
            <Typography.Paragraph type="secondary">
              {describeWindow(t('After'), measurement.after)}
            </Typography.Paragraph>
          )}
          {measurement.status === 'not_enough_data' && (
            <Typography.Paragraph type="secondary">
              {t('Not enough data: %s', measurement.reason ?? '')}
            </Typography.Paragraph>
          )}
        </div>
      )}
      <Modal
        show={pending !== null}
        title={t('Apply this change?')}
        onHide={() => setPending(null)}
        onHandledPrimaryAction={apply}
        primaryButtonName={t('Apply')}
      >
        {pending &&
          t(
            'Change %s of %s %s from %s to %s. You can undo it from this page.',
            pending.field,
            pending.object_type,
            pending.object_id,
            showValue(pending.current),
            showValue(pending.proposed),
          )}
      </Modal>
    </>
  );
}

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
  // Applied changes by object and field, kept here so Refresh does not drop
  // them, and loaded from the server on mount so a reload keeps them too.
  const [records, setRecords] = useState<Record<string, AppliedChange>>({});
  const setRecord = useCallback((key: string, record?: AppliedChange) => {
    setRecords(current => {
      const next = { ...current };
      if (record) {
        next[key] = record;
      } else {
        delete next[key];
      }
      return next;
    });
  }, []);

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

  useEffect(() => {
    SupersetClient.get({ endpoint: '/api/v1/doctor/actions/recent' })
      .then(({ json }) => {
        const changes: AppliedChange[] = json.result.changes;
        // A change applied on this page before the response arrives wins.
        setRecords(current => ({
          ...Object.fromEntries(
            changes.map(change => [actionKey(change.suggestion), change]),
          ),
          ...current,
        }));
      })
      .catch(async response => {
        const { error } = await getClientErrorObject(response);
        addDangerToast(
          t('Could not load the recently applied changes: %s', String(error)),
        );
      });
  }, [addDangerToast]);

  // Applied changes whose finding is not in the results, for example because
  // the change fixed it, are listed on their own so they keep Undo and Measure.
  const otherRecords = useMemo(() => {
    const shown = new Set(
      (results ?? []).flatMap(result =>
        result.action ? [actionKey(result.action)] : [],
      ),
    );
    return Object.entries(records).filter(([key]) => !shown.has(key));
  }, [results, records]);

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
                    {result.action && (
                      <ResultAction
                        action={result.action}
                        record={records[actionKey(result.action)]}
                        onRecord={setRecord}
                      />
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
            {otherRecords.length > 0 && (
              <Card title={t('Applied changes')}>
                {otherRecords.map(([key, record]) => (
                  <ResultAction
                    key={key}
                    action={{
                      object_type: record.suggestion.object_type,
                      object_id: record.suggestion.object_id,
                      field: record.suggestion.field,
                      value: record.suggestion.proposed,
                    }}
                    record={record}
                    onRecord={setRecord}
                  />
                ))}
              </Card>
            )}
          </>
        )}
      </Content>
    </>
  );
}

export default Doctor;
