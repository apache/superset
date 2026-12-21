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
import { t } from '@apache-superset/core/translation';
import { getClientErrorObject } from '@superset-ui/core';
import {
  completeRule,
  DashboardLimitsPayload,
  DraftPolicy,
  DraftRule,
  FieldErrors,
  Policy,
  Rule,
  RULE_NAMES,
  RuleName,
  ruleShapeErrors,
  Source,
  TimeGrain,
} from 'src/utils/timeRangeLimits';

export type TimeRangeLimitsState = 'loading' | 'ready' | 'failed' | 'noUnits';

/**
 * What the dashboard GET's error adds for an editor when only the dashboard
 * policy fails on a unit that is no longer available, so its rules can still
 * be shown and fixed.
 */
export type UnitRepair = Pick<
  DashboardLimitsPayload,
  | 'global'
  | 'global_value_labels'
  | 'dashboard'
  | 'eligible_time_grains'
  | 'allowed_time_grains'
  | 'time_grain_labels'
>;

export type TimeRangeLimitsFailure = {
  attempt: number;
  unitValue?: string;
  source?: Source;
  repair?: UnitRepair;
};

/** What the dashboard save puts in `json_metadata.time_range_limits`. */
export type MetadataKey = { remove: true } | { remove: false; value: unknown };

export const NO_POLICY: Policy = {
  max_span: null,
  max_look_back: null,
  max_look_forward: null,
};

export function loadFailureText(): string {
  return t(
    'Time range limits could not be loaded. Queries are paused to protect the database.',
  );
}

export function unitGoneText(value: string): string {
  return t(
    'Configured time grain %(value)s is no longer available. Select a supported unit.',
    { value },
  );
}

export function unitGoneFieldText(): string {
  return t('This unit is no longer available.');
}

export function toDraft(policy: Policy | null): DraftPolicy {
  const draft = (rule: Rule): DraftRule => ({
    quantity: rule?.quantity ?? null,
    time_grain: rule?.time_grain ?? null,
  });
  return {
    max_span: draft(policy?.max_span ?? null),
    max_look_back: draft(policy?.max_look_back ?? null),
    max_look_forward: draft(policy?.max_look_forward ?? null),
  };
}

/** The draft's complete rules; a half-filled rule counts as blank. */
export function draftToPolicy(draft: DraftPolicy): Policy {
  return {
    max_span: completeRule(draft.max_span),
    max_look_back: completeRule(draft.max_look_back),
    max_look_forward: completeRule(draft.max_look_forward),
  };
}

export function ruleChanged(draft: DraftRule, stored: Rule): boolean {
  return (
    draft.quantity !== (stored?.quantity ?? null) ||
    (draft.time_grain || null) !== (stored?.time_grain ?? null)
  );
}

/** Whether the rule a save would send differs from the stored one. */
export function ruleSaveChanged(draft: DraftRule, stored: Rule): boolean {
  const complete = completeRule(draft);
  return (
    (complete?.quantity ?? null) !== (stored?.quantity ?? null) ||
    (complete?.time_grain ?? null) !== (stored?.time_grain ?? null)
  );
}

export const sameDraft = (a: DraftRule, b: DraftRule) =>
  a.quantity === b.quantity &&
  (a.time_grain || null) === (b.time_grain || null);

export const isBlank = (policy: Policy) =>
  RULE_NAMES.every(rule => !policy[rule]);

export type PolicyPayload = Policy & { schema_version: 1 };

/** The `policy` a save or the save check sends: `null` when every rule is blank. */
export function policyPayload(draft: DraftPolicy): PolicyPayload | null {
  const policy = draftToPolicy(draft);
  return isBlank(policy) ? null : { schema_version: 1, ...policy };
}

/**
 * The shape errors of an edited policy, by `<rule>.<field>`: a whole number in
 * range and a unit. Only changed rules are checked, so an untouched stale
 * value never blocks a save. A rule looser than the global one or a zero
 * window comes from the save check.
 */
export function validateTimeRangeLimits({
  value,
  stored,
}: {
  value: DraftPolicy;
  stored: Policy | null;
}): FieldErrors {
  const errors: FieldErrors = {};
  RULE_NAMES.filter(rule =>
    ruleChanged(value[rule], stored?.[rule] ?? null),
  ).forEach(rule => {
    Object.entries(ruleShapeErrors(rule, value[rule])).forEach(
      ([field, message]) => {
        errors[`${rule}.${field}`] = message;
      },
    );
  });
  return errors;
}

/**
 * The `policy` the save check sends: the draft without the rules that have a
 * client error, which the server can't read as typed.
 */
export function checkPolicyPayload(
  draft: DraftPolicy,
  errors: FieldErrors,
): PolicyPayload | null {
  const withError = (rule: RuleName) =>
    Object.keys(errors).some(field => field.startsWith(`${rule}.`));
  return policyPayload(
    Object.fromEntries(
      RULE_NAMES.map(rule => [
        rule,
        withError(rule) ? { quantity: null, time_grain: null } : draft[rule],
      ]),
    ) as DraftPolicy,
  );
}

export async function failureOf(
  response: unknown,
): Promise<Omit<TimeRangeLimitsFailure, 'attempt'>> {
  const { errors } = await getClientErrorObject(
    response as Parameters<typeof getClientErrorObject>[0],
  );
  const extra = errors?.[0]?.extra;
  return {
    unitValue:
      typeof extra?.field === 'string' &&
      extra.field.endsWith('.time_grain') &&
      extra.value !== undefined
        ? String(extra.value)
        : undefined,
    source:
      typeof extra?.source === 'string' ? (extra.source as Source) : undefined,
    repair:
      extra?.dashboard &&
      typeof extra.dashboard === 'object' &&
      Array.isArray(extra.eligible_time_grains)
        ? {
            global: (extra.global as Policy | undefined) ?? null,
            global_value_labels: extra.global_value_labels as
              | UnitRepair['global_value_labels']
              | undefined,
            dashboard: extra.dashboard as Policy,
            eligible_time_grains: extra.eligible_time_grains,
            allowed_time_grains: extra.allowed_time_grains as
              | UnitRepair['allowed_time_grains']
              | undefined,
            time_grain_labels: extra.time_grain_labels as
              | Record<string, string>
              | undefined,
          }
        : undefined,
  };
}

/** The rules whose unit isn't an eligible time grain, with that unit. */
export function goneUnits(
  value: DraftPolicy,
  eligible: TimeGrain[],
): Partial<Record<RuleName, string>> {
  return Object.fromEntries(
    RULE_NAMES.flatMap(rule => {
      const grain = value[rule].time_grain;
      return grain && !eligible.some(item => item.value === grain)
        ? [[rule, grain]]
        : [];
    }),
  );
}

/** Field messages keyed `<prefix><rule>.<field>`, with the prefix stripped. */
export function fieldErrorsOf(message: unknown, prefix: string): FieldErrors {
  const errors: FieldErrors = {};
  if (message && typeof message === 'object') {
    Object.entries(message).forEach(([key, messages]) => {
      const field = key.startsWith(prefix) ? key.slice(prefix.length) : '';
      const [rule] = field.split('.');
      if (RULE_NAMES.includes(rule as RuleName)) {
        errors[field] = String(
          Array.isArray(messages) ? messages[0] : messages,
        );
      }
    });
  }
  return errors;
}

/** Whether the dashboard save check runs: whenever its rules are editable. */
export function dashboardSaveCheckEnabled({
  flag,
  state,
}: {
  flag: boolean;
  state: TimeRangeLimitsState;
}): boolean {
  return flag && state === 'ready';
}

/**
 * Whether the dataset save check runs: whenever its rules are loaded, also
 * with no time column, so the stored rules still get their effective labels.
 */
export function datasetSaveCheckEnabled({
  flag,
  isSqla,
  state,
}: {
  flag: boolean;
  isSqla: boolean;
  state: TimeRangeLimitsState;
}): boolean {
  return flag && isSqla && state === 'ready';
}

export const EXTRA_KEY = 'time_range_limits';

export const typedKeyText = () =>
  t(
    'Remove the time_range_limits key. Set the limits in the Time range limits section.',
  );

type JsonObject = Record<string, unknown>;

export const parseObject = (text: string): JsonObject | undefined => {
  try {
    const parsed = JSON.parse(text);
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed)
      ? parsed
      : undefined;
  } catch {
    return undefined;
  }
};

/**
 * The "Extra" text the editor shows, without `time_range_limits`, and the
 * key as the opener read it (`undefined` when absent). Text that isn't a JSON
 * object, or has no key, is returned unchanged.
 */
export function splitExtra(extra: string | undefined): {
  extra: string | undefined;
  keyAsRead: unknown;
} {
  const parsed = extra ? parseObject(extra) : undefined;
  if (!parsed || !(EXTRA_KEY in parsed)) {
    return { extra, keyAsRead: undefined };
  }
  const { [EXTRA_KEY]: keyAsRead, ...rest } = parsed;
  return { extra: JSON.stringify(rest), keyAsRead };
}

export type ExtraForResult =
  | { ok: true; extra: string | undefined }
  | { ok: false; error: string | null };
