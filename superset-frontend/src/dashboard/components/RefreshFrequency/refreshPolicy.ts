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
import { isEqual } from 'lodash-es';
import type { RefreshSettingsBaseline } from 'src/dashboard/types';
import { t, tn } from '@apache-superset/core/translation';
import {
  CUSTOM_REFRESH_FREQUENCY,
  getAllowedRefreshOptions,
  getBoundSeconds,
  getRefreshFrequencyOptions,
  isMalformedRefreshPolicy,
  normalizeRefreshLimitSeconds,
} from './RefreshFrequencySelect';

export type RefreshPolicyError = { code: string; message: string };

export const POLICY_KEY = 'auto_refresh_policy';
export const MINIMUM_KEY = 'minimum_refresh_interval';
export const MAXIMUM_KEY = 'maximum_refresh_interval';
export const ALLOWED_KEY = 'auto_refresh_allowed';
export type RefreshBoundKey = typeof MINIMUM_KEY | typeof MAXIMUM_KEY;

const SWITCH_KEYS = [ALLOWED_KEY];
const BOUND_KEYS: RefreshBoundKey[] = [MINIMUM_KEY, MAXIMUM_KEY];

/** Check whether a metadata value can hold named policy fields. */
export const isPlainObject = (
  value: unknown,
): value is Record<string, unknown> =>
  value !== null && typeof value === 'object' && !Array.isArray(value);

/**
 * Fill the bounds a written policy leaves out from the stored policy, as the
 * server does; only a bound set to null clears it.
 */
export const mergeStoredPolicy = (
  policy: unknown,
  storedPolicy: unknown,
): unknown => {
  if (!isPlainObject(policy) || !isPlainObject(storedPolicy)) {
    return policy;
  }
  const missing = BOUND_KEYS.filter(
    key => Object.hasOwn(storedPolicy, key) && !Object.hasOwn(policy, key),
  );
  if (!missing.length) {
    return policy;
  }
  return {
    ...policy,
    ...Object.fromEntries(missing.map(key => [key, storedPolicy[key]])),
  };
};

/** Format seconds in the largest exact unit for policy messages. */
export const formatBound = (seconds: number): string => {
  if (seconds % 3600 === 0) {
    const hours = seconds / 3600;
    return tn('%s hour', '%s hours', hours, hours);
  }
  if (seconds % 60 === 0) {
    const minutes = seconds / 60;
    return tn('%s minute', '%s minutes', minutes, minutes);
  }
  return tn('%s second', '%s seconds', seconds, seconds);
};

/**
 * Read positive whole intervals with the frontend's lenient config reader.
 * The server is authoritative and accepts only numeric config entries.
 */
export const getStandardSeconds = (adminList?: unknown): number[] =>
  getRefreshFrequencyOptions(adminList)
    .map(({ value }) => value)
    .filter(value => value > 0 && Number.isInteger(value));

const getProhibitedError = (): RefreshPolicyError => ({
  code: 'auto_refresh_prohibited',
  message: t(
    'Auto-refresh isn\'t allowed on this dashboard. Set refresh frequency to "Don\'t refresh".',
  ),
});

const getAdminMinimumMessage = (refreshLimit: number): string =>
  t(
    "The interval must be at least the administrator's minimum of %(interval)s.",
    { interval: formatBound(Math.ceil(refreshLimit)) },
  );

/** Only unchanged values of an already active policy can be omitted. */
export const getInheritedLowIntervals = (
  policy: unknown,
  frequency: unknown,
  readPolicy: unknown,
  readFrequency: unknown,
  refreshLimit?: number,
): Record<string, number> => {
  const minimum = normalizeRefreshLimitSeconds(refreshLimit);
  if (
    !minimum ||
    !isPlainObject(readPolicy) ||
    isMalformedRefreshPolicy(readPolicy) ||
    readPolicy[ALLOWED_KEY] === false ||
    !isPlainObject(policy) ||
    isMalformedRefreshPolicy(policy) ||
    policy[ALLOWED_KEY] === false
  ) {
    return {};
  }
  const inherited: Record<string, number> = {};
  BOUND_KEYS.forEach(key => {
    const seconds = getBoundSeconds(policy[key]);
    if (seconds !== null && seconds < minimum && seconds === readPolicy[key]) {
      inherited[`${POLICY_KEY}.${key}`] = seconds;
    }
  });
  if (
    typeof frequency === 'number' &&
    frequency > 0 &&
    frequency < minimum &&
    frequency === readFrequency
  ) {
    inherited.refresh_frequency = frequency;
  }
  return inherited;
};

/** Validate policy fields and their effective default frequency. */
export const getRefreshPolicyErrors = (
  metadata: Record<string, unknown>,
  readPolicy: unknown,
  adminList?: unknown,
  readFrequency?: unknown,
  refreshLimit?: number,
): Record<string, RefreshPolicyError> => {
  const policy = metadata[POLICY_KEY];
  const adminMinimum = normalizeRefreshLimitSeconds(refreshLimit);
  const frequency = Object.hasOwn(metadata, 'refresh_frequency')
    ? metadata.refresh_frequency
    : 0;
  if (readFrequency !== undefined && isEqual(policy, readPolicy)) {
    if (frequency === 0) return {};
    if (isEqual(frequency, readFrequency)) {
      const refused =
        isMalformedRefreshPolicy(policy) ||
        (isPlainObject(policy) && policy[ALLOWED_KEY] === false);
      return refused ? { refresh_frequency: getProhibitedError() } : {};
    }
  }
  if (policy === undefined || policy === null) {
    return {};
  }
  if (!isPlainObject(policy)) {
    return {
      [POLICY_KEY]: {
        code: 'invalid_policy',
        message: t(
          'Auto-refresh policy must be an object with auto_refresh_allowed, ' +
            'minimum_refresh_interval and ' +
            'maximum_refresh_interval.',
        ),
      },
    };
  }

  const errors: Record<string, RefreshPolicyError> = {};
  const add = (field: string, code: string, message: string) => {
    if (!Object.hasOwn(errors, field)) {
      errors[field] = { code, message };
    }
  };

  Object.keys(policy).forEach(key => {
    if (![...SWITCH_KEYS, ...BOUND_KEYS].includes(key)) {
      add(`${POLICY_KEY}.${key}`, 'invalid_policy', t('Unknown field.'));
    }
  });
  SWITCH_KEYS.forEach(key => {
    if (Object.hasOwn(policy, key) && typeof policy[key] !== 'boolean') {
      add(
        `${POLICY_KEY}.${key}`,
        'invalid_policy',
        t('Must be true or false.'),
      );
    }
  });
  const policyShapeOk = Object.keys(errors).length === 0;
  const allowed = policy[ALLOWED_KEY] !== false;
  const standard = getStandardSeconds(adminList);
  const checkList = allowed && !isEqual(readPolicy, policy);

  const inherited = getInheritedLowIntervals(
    policy,
    frequency,
    readPolicy,
    readFrequency,
    refreshLimit,
  );
  const valid: Partial<Record<RefreshBoundKey, number>> = {};
  const setBounds = BOUND_KEYS.filter(
    key => policy[key] !== undefined && policy[key] !== null,
  );
  setBounds.forEach(key => {
    const field = `${POLICY_KEY}.${key}`;
    const seconds = getBoundSeconds(policy[key]);
    if (seconds === null) {
      add(field, 'invalid_boundary', t('Use a whole number of seconds.'));
    } else if (
      allowed &&
      adminMinimum !== undefined &&
      seconds < adminMinimum &&
      !inherited[field]
    ) {
      add(field, 'invalid_boundary', getAdminMinimumMessage(adminMinimum));
    } else if (checkList && !standard.includes(seconds)) {
      add(
        field,
        'invalid_boundary',
        t("%(interval)s isn't a standard interval. Select one from the list.", {
          interval: formatBound(seconds),
        }),
      );
    } else {
      valid[key] = seconds;
    }
  });

  const minimum = valid[MINIMUM_KEY];
  const maximum = valid[MAXIMUM_KEY];
  if (minimum !== undefined && maximum !== undefined && minimum > maximum) {
    BOUND_KEYS.forEach(key =>
      add(
        `${POLICY_KEY}.${key}`,
        'minimum_greater_than_maximum',
        t(
          'Shortest interval must be shorter than or equal to the longest interval.',
        ),
      ),
    );
  } else if (
    allowed &&
    Object.keys(valid).length === setBounds.length &&
    !standard.some(
      value =>
        (minimum === undefined || value >= minimum) &&
        (maximum === undefined || value <= maximum),
    )
  ) {
    const fields = setBounds.length
      ? setBounds.map(key => `${POLICY_KEY}.${key}`)
      : [POLICY_KEY];
    fields.forEach(field =>
      add(
        field,
        'no_standard_interval',
        t(
          'No standard interval fits between the shortest and longest interval. Widen the range.',
        ),
      ),
    );
  }

  if (!policyShapeOk) {
    return errors;
  }

  const field = 'refresh_frequency';
  if (
    typeof frequency !== 'number' ||
    !Number.isInteger(frequency) ||
    frequency < 0
  ) {
    add(
      field,
      'invalid_refresh_frequency',
      t('Refresh frequency must be 0 or a whole number of seconds.'),
    );
  } else if (!allowed) {
    if (frequency !== 0) {
      const { code, message } = getProhibitedError();
      add(field, code, message);
    }
  } else if (frequency > 0) {
    if (!standard.includes(frequency)) {
      add(
        field,
        'custom_not_allowed',
        t('Refresh frequency must be one of the standard intervals.'),
      );
    } else if (
      adminMinimum !== undefined &&
      frequency < adminMinimum &&
      !inherited[field]
    ) {
      add(field, 'below_minimum', getAdminMinimumMessage(adminMinimum));
    } else if (minimum !== undefined && frequency < minimum) {
      add(
        field,
        'below_minimum',
        t('Refresh frequency must be %(minimum)s or greater.', {
          minimum: formatBound(minimum),
        }),
      );
    } else if (maximum !== undefined && frequency > maximum) {
      add(
        field,
        'above_maximum',
        t('Refresh frequency must be %(maximum)s or less.', {
          maximum: formatBound(maximum),
        }),
      );
    }
  }
  return errors;
};

/**
 * The refresh settings an edit session started from: the stored policy and
 * default frequency the next save compares against.
 */
export const getRefreshSettingsBaseline = (
  metadata?: Record<string, unknown> | null,
): RefreshSettingsBaseline => ({
  auto_refresh_policy: metadata?.[POLICY_KEY],
  refresh_frequency:
    metadata?.refresh_frequency === undefined ? 0 : metadata.refresh_frequency,
});

/** A merge must not write stale session values over another owner's changes. */
export const omitUnchangedRefreshSettings = (
  metadata: Record<string, unknown>,
  baseline: RefreshSettingsBaseline,
  persistFrequency = false,
  refreshLimit?: number,
) => {
  const update = { ...metadata };
  const policy = update[POLICY_KEY];
  if (isEqual(policy, baseline.auto_refresh_policy)) {
    delete update[POLICY_KEY];
  } else if (refreshLimit && isPlainObject(policy)) {
    const inherited = getInheritedLowIntervals(
      policy,
      update.refresh_frequency,
      baseline.auto_refresh_policy,
      baseline.refresh_frequency,
      refreshLimit,
    );
    const submitted = { ...policy };
    BOUND_KEYS.forEach(key => {
      if (inherited[`${POLICY_KEY}.${key}`]) delete submitted[key];
    });
    update[POLICY_KEY] = submitted;
  }
  if (
    !persistFrequency &&
    isEqual(update.refresh_frequency, baseline.refresh_frequency)
  ) {
    delete update.refresh_frequency;
  }
  return update;
};

/** Compare two policies, treating a missing policy as no policy. */
export const isSameRefreshPolicy = (left: unknown, right: unknown): boolean =>
  isEqual(left ?? null, right ?? null);

/**
 * Whether the outgoing policy allows a refresh interval the stored one
 * doesn't: it allows refresh where the stored one prohibits it, allows custom
 * intervals, adds a standard interval, or widens a bound.
 */
export const isLooserRefreshPolicy = (
  outgoing: unknown,
  stored: unknown,
  adminList?: unknown,
  refreshLimit?: number,
): boolean => {
  const outgoingOptions = getAllowedRefreshOptions(
    outgoing,
    adminList,
    refreshLimit,
  );
  const storedOptions = getAllowedRefreshOptions(
    stored,
    adminList,
    refreshLimit,
  );
  const allowsRefresh = (options: { value: number }[]) =>
    options.some(
      ({ value }) => value > 0 || value === CUSTOM_REFRESH_FREQUENCY,
    );
  const allowsCustom = (options: { value: number }[]) =>
    options.some(({ value }) => value === CUSTOM_REFRESH_FREQUENCY);
  if (!allowsRefresh(outgoingOptions)) {
    return false;
  }
  if (!allowsRefresh(storedOptions)) {
    return true;
  }
  if (allowsCustom(storedOptions)) {
    return false;
  }
  if (allowsCustom(outgoingOptions)) {
    return true;
  }
  const storedValues = new Set(storedOptions.map(({ value }) => value));
  if (outgoingOptions.some(({ value }) => !storedValues.has(value))) {
    return true;
  }
  if (!isPlainObject(outgoing) || !isPlainObject(stored)) {
    return false;
  }
  const storedMinimum = getBoundSeconds(stored[MINIMUM_KEY]);
  const outgoingMinimum = getBoundSeconds(outgoing[MINIMUM_KEY]);
  const storedMaximum = getBoundSeconds(stored[MAXIMUM_KEY]);
  const outgoingMaximum = getBoundSeconds(outgoing[MAXIMUM_KEY]);
  return (
    (storedMinimum !== null &&
      (outgoingMinimum === null || outgoingMinimum < storedMinimum)) ||
    (storedMaximum !== null &&
      (outgoingMaximum === null || outgoingMaximum > storedMaximum))
  );
};

export const getStaleRefreshPolicyMessage = (): string =>
  t(
    'Auto-refresh policy was changed by another owner. Reload to see the current setting.',
  );

/**
 * Refuse a policy save when another owner changed the stored policy after
 * `baseline` was read and the outgoing policy, completed from the stored one
 * as the server does, is looser than the stored policy.
 */
export const isStaleLooserRefreshPolicy = (
  outgoing: unknown,
  stored: unknown,
  baseline: unknown,
  adminList?: unknown,
  refreshLimit?: number,
): boolean =>
  !isSameRefreshPolicy(stored, baseline) &&
  isLooserRefreshPolicy(
    mergeStoredPolicy(outgoing, stored),
    stored,
    adminList,
    refreshLimit,
  );
