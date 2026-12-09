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
  object_type: 'chart';
  object_id: number;
  field: string;
  value: number | null;
  // The chart's own value the check saw, null when it has none and inherits
  // one. Sent as expected, so an edit since the check is refused.
  current?: number | null;
  // The value in effect when the check ran, shown when current is null.
  effective?: number | null;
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
  // Set when the change was saved but needs a look.
  warning?: string;
  // The newest event log id at apply time, which measure reads from.
  log_id?: number;
  // The value in effect when the change was applied.
  effective?: number | null;
  // Set when the chart changed after the change was applied.
  stale?: boolean;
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
  change?: {
    // Hit rates, the difference in points and its 95% interval.
    hit_rate: {
      before: number;
      after: number;
      points: number;
      points_ci95: [number, number];
      evidence: boolean;
    };
  };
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

// A chart with no value of its own shows the one it inherits.
const showFrom = (current: number | null, effective?: number | null) =>
  current === null && effective != null
    ? t('inherited %s s', effective)
    : showValue(current);

const percent = (rate: number) => `${(rate * 100).toFixed(1)}%`;
const signed = (points: number) => `${points > 0 ? '+' : ''}${points}`;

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

function ApplyAction({
  action,
  onRecord,
}: {
  action: DoctorAction;
  onRecord: (key: string, record?: AppliedChange) => void;
}) {
  const { addDangerToast } = useToasts();
  const [pending, setPending] = useState<Suggestion | null>(null);

  // The suggestion carries the chart's own value read at click time, so the
  // server refuses the change if the chart is edited before it is confirmed.
  // The own value the check saw is sent as expected (null allowed), so an edit
  // between the check and the click is refused too. The chart API returns
  // cache_timeout as a string.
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
      .catch(async response => {
        const { error } = await getClientErrorObject(response);
        addDangerToast(
          t('Could not read the current value: %s', String(error)),
        );
      });

  const apply = () => {
    const suggestion = pending;
    setPending(null);
    SupersetClient.post({
      endpoint: '/api/v1/doctor/actions/apply',
      // null and 0 are values, so only a missing current is left out.
      jsonPayload: {
        ...suggestion,
        ...(action.current === undefined ? {} : { expected: action.current }),
        ...(action.effective === undefined
          ? {}
          : { effective: action.effective }),
      },
    })
      .then(({ json }) => onRecord(actionKey(action), json.result))
      .catch(async response => {
        const { error } = await getClientErrorObject(response);
        addDangerToast(t('Could not apply the change: %s', String(error)));
      });
  };

  return (
    <>
      <div className="doctor-action">
        <Button buttonSize="small" buttonStyle="primary" onClick={confirm}>
          {t('Apply')}
        </Button>
      </div>
      <Modal
        show={pending !== null}
        title={t('Apply this change?')}
        onHide={() => setPending(null)}
        onHandledPrimaryAction={apply}
        primaryButtonName={t('Apply')}
      >
        {pending && (
          <>
            {t(
              'Change %s of %s %s from %s to %s. You can undo it from this page.',
              pending.field,
              pending.object_type,
              pending.object_id,
              showFrom(pending.current, action.effective),
              showValue(pending.proposed),
            )}
            {pending.proposed !== null &&
              pending.proposed > (pending.current ?? action.effective ?? 0) && (
                <div>
                  {t(
                    'Data served from the cache will then be up to %s seconds old.',
                    pending.proposed,
                  )}
                </div>
              )}
          </>
        )}
      </Modal>
    </>
  );
}

function AppliedAction({
  record,
  onRecord,
}: {
  record: AppliedChange;
  onRecord: (key: string, record?: AppliedChange) => void;
}) {
  const { addDangerToast, addSuccessToast, addWarningToast } = useToasts();
  const [measurement, setMeasurement] = useState<Measurement | null>(null);
  const { suggestion } = record;
  const fail =
    (describe: (error: string) => string) => async (response: Response) => {
      const { error } = await getClientErrorObject(response);
      addDangerToast(describe(String(error)));
    };

  const undo = () =>
    SupersetClient.post({
      endpoint: '/api/v1/doctor/actions/undo',
      jsonPayload: record,
    })
      .then(({ json }) => {
        addSuccessToast(
          t(
            'Restored %s to %s',
            suggestion.field,
            showValue(json.result.value),
          ),
        );
        if (json.result.warning) addWarningToast(json.result.warning);
        onRecord(actionKey(suggestion));
      })
      .catch(fail(error => t('Could not undo the change: %s', error)));

  const measure = () => {
    // applied_at is naive UTC; send it as is so no local offset is added.
    const params = new URLSearchParams({
      object_type: suggestion.object_type,
      object_id: String(suggestion.object_id),
      since: record.applied_at,
      log_id: String(record.log_id ?? 0),
    });
    SupersetClient.get({
      endpoint: `/api/v1/doctor/actions/measure?${params}`,
    })
      .then(({ json }) => setMeasurement(json.result))
      .catch(fail(error => t('Could not measure the change: %s', error)));
  };

  const hitRate = measurement?.change?.hit_rate;
  return (
    <>
      <div className="doctor-action">
        <Typography.Text>
          {t(
            'Applied: %s %s %s from %s to %s at %s UTC.',
            suggestion.object_type,
            suggestion.object_id,
            suggestion.field,
            showFrom(suggestion.current, record.effective),
            showValue(suggestion.proposed),
            record.applied_at,
          )}
        </Typography.Text>
        {record.applied_version_uuid && !record.stale && (
          <Button buttonSize="small" buttonStyle="secondary" onClick={undo}>
            {t('Undo')}
          </Button>
        )}
        <Button buttonSize="small" buttonStyle="secondary" onClick={measure}>
          {t('Measure')}
        </Button>
      </div>
      {record.stale && (
        <Typography.Paragraph className="doctor-fix" type="secondary">
          {t(
            'This chart changed after the change was applied, so Undo is not offered.',
          )}
        </Typography.Paragraph>
      )}
      {record.warning && (
        <Typography.Paragraph className="doctor-fix" type="warning">
          {record.warning}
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
            </Typography.Paragraph>
          )}
          {measurement.before && (
            <Typography.Paragraph type="secondary">
              {t(
                'Before and after are adjacent windows of the same length, so a difference in time of day or day of week between them can show as a change.',
              )}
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
          {hitRate && (
            <Typography.Paragraph>
              {t(
                'Hit rate %s before, %s after: %s points, with a 95 percent interval of %s to %s points.',
                percent(hitRate.before),
                percent(hitRate.after),
                signed(hitRate.points),
                signed(hitRate.points_ci95[0]),
                signed(hitRate.points_ci95[1]),
              )}{' '}
              {hitRate.evidence
                ? t('The interval leaves out 0, so the hit rate changed.')
                : t(
                    'Not enough evidence of a change: the interval includes 0.',
                  )}
            </Typography.Paragraph>
          )}
          {measurement.status === 'not_enough_data' && (
            <Typography.Paragraph type="secondary">
              {t('Not enough data: %s', measurement.reason ?? '')}
            </Typography.Paragraph>
          )}
        </div>
      )}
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
  const [capped, setCapped] = useState(false);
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
        setCapped(Boolean(json.result.capped));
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
            {capped && (
              <Typography.Paragraph type="secondary">
                {t(
                  'Older doctor changes may be missing: the log scan is capped.',
                )}
              </Typography.Paragraph>
            )}
            {Object.keys(records).length > 0 && (
              <Card title={t('Applied changes')}>
                {Object.entries(records).map(([key, record]) => (
                  <AppliedAction
                    key={`${key}-${record.applied_at}`}
                    record={record}
                    onRecord={setRecord}
                  />
                ))}
              </Card>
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
                    {result.action &&
                      // Applied changes are listed in their own block, so a
                      // suggestion already applied offers no second Apply.
                      records[actionKey(result.action)]?.suggestion.proposed !==
                        result.action.value && (
                        <ApplyAction
                          action={result.action}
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
          </>
        )}
      </Content>
    </>
  );
}

export default Doctor;
