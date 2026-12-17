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

import { useEffect, useRef, useState } from 'react';
import { SupersetClient, getClientErrorObject } from '@superset-ui/core';
import { t, tn } from '@apache-superset/core/translation';
import { css, useTheme } from '@apache-superset/core/theme';
import {
  Button,
  Flex,
  Icons,
  Input,
  Tooltip,
} from '@superset-ui/core/components';
import FieldLabelWithTooltip from '../FieldLabelWithTooltip';
import StatusText, { ErrorText, errorTextColor } from './StatusText';
import type {
  PartitionDataValidationResult,
  PartitionMappingPreview,
} from './types';

interface Props {
  datasetId?: number;
  mappedColumn: string;
  partitionColumn: string;
  valueTransform: string;
  isMonotonic: boolean;
  sampleValues: string[];
  operator: string;
  /** Why the mapping cannot be validated yet, if it cannot. */
  disabledReason?: string;
}

// Spelled out: the build lowers `**` to `Math.pow`, which throws on a BigInt
// as the module loads.
const INT64_MIN = BigInt('-9223372036854775808');
const INT64_MAX = BigInt('9223372036854775807');

/** A 64-bit integer written as plain digits, as the API accepts it. */
function isPartitionKey(key: string): boolean {
  return (
    /^-?[0-9]{1,19}$/.test(key) &&
    BigInt(key) >= INT64_MIN &&
    BigInt(key) <= INT64_MAX
  );
}

/** The one-line answer for a finished check. */
function resultLine(result: PartitionDataValidationResult): string {
  if (result.status === 'matched') {
    return tn(
      'Matched %(rows)s sampled rows across %(partitions)s partition',
      'Matched %(rows)s sampled rows across %(partitions)s partitions',
      result.partitions_checked ?? 0,
      {
        rows: result.checked_rows ?? 0,
        partitions: result.partitions_checked ?? 0,
      },
    );
  }
  const example = result.examples?.[0];
  if (result.status === 'mismatch' && example) {
    return t(
      'Mismatch: %(source)s gives %(actual)s, but is stored under %(stored)s.',
      {
        source: example.source_value,
        actual: example.transformed_value ?? 'NULL',
        stored: example.stored_key,
      },
    );
  }
  const headline =
    result.status === 'mismatch'
      ? t('Mismatch found.')
      : result.status === 'refused'
        ? t("This conversion isn't used, so filters aren't sped up.")
        : t('Check inconclusive.');
  return result.message ? `${headline} ${result.message}` : headline;
}

/**
 * "Check against data": compare the conversion with stored rows on request.
 *
 * Explicit, never on typing -- it reads rows from up to three partitions. A
 * link until asked for, so the card shows nothing about it by default.
 */
export default function PartitionDataValidation(props: Props) {
  const theme = useTheme();
  const [open, setOpen] = useState(false);
  const [keys, setKeys] = useState('');
  const [result, setResult] = useState<PartitionDataValidationResult>();
  const [loading, setLoading] = useState(false);
  const requestId = useRef(0);
  const identity = JSON.stringify([props, keys]);
  const identityRef = useRef(identity);
  identityRef.current = identity;
  const [resultIdentity, setResultIdentity] = useState('');
  useEffect(() => {
    requestId.current += 1;
    setLoading(false);
    setResult(undefined);
    return () => {
      requestId.current += 1;
    };
  }, [identity]);
  const values = keys.split(',').map(key => key.trim());
  const keysValid = values.length <= 3 && values.every(isPartitionKey);
  const disabledReason =
    props.disabledReason ??
    (!props.datasetId
      ? t('Save the dataset before checking against data.')
      : !keys.trim()
        ? t('Enter one to three existing partition keys.')
        : !keysValid
          ? t('Enter up to three whole-number partition keys.')
          : undefined);

  const validate = async () => {
    requestId.current += 1;
    const currentRequest = requestId.current;
    const submittedIdentity = identity;
    setLoading(true);
    setResult(undefined);
    const current = () =>
      currentRequest === requestId.current &&
      submittedIdentity === identityRef.current;
    try {
      const { json } = await SupersetClient.post({
        endpoint: `/api/v1/dataset/${props.datasetId}/partition_mapping/preview/`,
        jsonPayload: {
          mapped_column: props.mappedColumn,
          partition_column: props.partitionColumn,
          value_transform: props.valueTransform,
          is_monotonic: props.isMonotonic,
          sample_values: props.sampleValues,
          operator: props.operator,
          validation_partition_values: values,
        },
      });
      if (current()) {
        setResult((json.result as PartitionMappingPreview).data_validation);
        setResultIdentity(submittedIdentity);
      }
    } catch (error) {
      const clientError = await getClientErrorObject(error);
      if (current()) {
        setResult({
          status: 'inconclusive',
          message: clientError.error || t('The check failed.'),
        });
        setResultIdentity(submittedIdentity);
      }
    } finally {
      if (current()) setLoading(false);
    }
  };
  const visible = resultIdentity === identity ? result : undefined;
  if (!open) {
    return (
      // A row of its own, as tall as the link: an inline box would add its
      // line's slack around it.
      <Flex>
        <Button
          buttonStyle="link"
          buttonSize="small"
          onClick={() => setOpen(true)}
          data-test="partition-check-against-data"
          // Flush with the card's content edge, as the card's other links.
          css={css`
            padding: 0;
            height: auto;
          `}
        >
          {t('Check against data')}
        </Button>
      </Flex>
    );
  }
  return (
    <Flex vertical gap={theme.sizeUnit}>
      {/* Labelled like every other field in the editor. */}
      <FieldLabelWithTooltip>
        {t('Existing partition keys')}
      </FieldLabelWithTooltip>
      <Flex gap={theme.sizeUnit * 2} align="center">
        <Input
          aria-label={t('Existing partition keys')}
          value={keys}
          onChange={event => setKeys(event.target.value)}
          onPressEnter={() => !disabledReason && validate()}
          placeholder={t('Up to 3 stored partition keys, e.g. 1768435200')}
        />
        <Tooltip title={disabledReason}>
          <span>
            {/* Control height, beside the input; secondary, as an optional
              check next to the modal's Save. */}
            <Button
              buttonStyle="secondary"
              onClick={validate}
              loading={loading}
              disabled={Boolean(disabledReason)}
            >
              {t('Check against data')}
            </Button>
          </span>
        </Tooltip>
      </Flex>
      {disabledReason && keys.trim() && (
        <ErrorText data-test="partition-validation-disabled">
          {disabledReason}
        </ErrorText>
      )}
      {/* A mismatch is an error, in the error shade. Otherwise the icon
        carries the verdict's colour: no success or warning text colour reads
        at 4.5:1 on a light background, as for "Works on". */}
      {visible?.status === 'mismatch' && (
        <ErrorText aria-live="polite" data-test="partition-validation-result">
          <Icons.WarningOutlined
            iconSize="s"
            iconColor={errorTextColor(theme)}
            aria-hidden
          />{' '}
          {resultLine(visible)}
        </ErrorText>
      )}
      {visible && visible.status !== 'mismatch' && (
        <StatusText aria-live="polite" data-test="partition-validation-result">
          {visible.status === 'matched' ? (
            <Icons.CheckOutlined
              iconSize="s"
              iconColor={theme.colorSuccessTextActive}
              aria-hidden
            />
          ) : (
            <Icons.WarningOutlined
              iconSize="s"
              iconColor={theme.colorWarningTextActive}
              aria-hidden
            />
          )}{' '}
          {resultLine(visible)}
        </StatusText>
      )}
    </Flex>
  );
}
