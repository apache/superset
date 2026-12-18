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

import { type ReactNode, useEffect, useRef, useState } from 'react';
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
import StatusText, {
  ErrorText,
  errorTextColor,
  focusRing,
  inlineLink,
} from './StatusText';
import type {
  PartitionDataValidationResult,
  PartitionMappingPreview,
} from './types';

/** The mapping a check is about; a change to any of it clears the verdict. */
interface Props {
  datasetId: number;
  mappedColumn: string;
  partitionColumn: string;
  valueTransform: string;
  isMonotonic: boolean;
  /** The example's value; with no keys given, the partitions around it are read. */
  sampleValues: string[];
  operator: string;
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

/**
 * One check against data, kept to the mapping it was run on: its result
 * disappears as soon as the mapping changes, and a check still running then
 * is dropped when it answers.
 */
function useDataCheck(props: Props) {
  const identity = JSON.stringify(props);
  const latest = useRef(identity);
  latest.current = identity;
  const runs = useRef(0);
  const [state, setState] = useState<{
    identity: string;
    loading?: boolean;
    result?: PartitionDataValidationResult;
  }>({ identity });
  useEffect(() => {
    setState(previous =>
      previous.identity === identity ? previous : { identity },
    );
  }, [identity]);

  /** Checks `keys`, or without them the partitions around the example. */
  const run = async (keys?: string[]) => {
    runs.current += 1;
    const thisRun = runs.current;
    const asked = identity;
    // The last verdict stays, dimmed, until the new one replaces it.
    setState(previous => ({
      identity: asked,
      loading: true,
      result: previous.identity === asked ? previous.result : undefined,
    }));
    let result: PartitionDataValidationResult;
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
          ...(keys
            ? { validation_partition_values: keys }
            : { validation_auto_keys: true }),
        },
      });
      result = (json.result as PartitionMappingPreview).data_validation ?? {
        status: 'inconclusive',
      };
    } catch (error) {
      result = {
        status: 'inconclusive',
        message: (await getClientErrorObject(error)).error,
      };
    }
    if (thisRun === runs.current && asked === latest.current) {
      setState({ identity: asked, result });
    }
  };

  const current = state.identity === identity;
  return {
    loading: current && Boolean(state.loading),
    result: current ? state.result : undefined,
    run,
  };
}

/** A mismatched row, as the verdict line and its tooltip name it. */
function mismatchText(
  example: NonNullable<PartitionDataValidationResult['examples']>[number],
) {
  return {
    source: example.source_value,
    actual: example.transformed_value ?? 'NULL',
    stored: example.stored_key,
  };
}

/**
 * A finished check, on one line: the verdict, with what is behind it in a
 * tooltip. Every line in the card's status style with the icon carrying the
 * colour -- no success or warning text colour reads at 4.5:1 on a light
 * background -- except a mismatch, in the readable error shade, to stand out.
 * It never blocks the save: the sample is evidence, not proof either way.
 */
function CheckResult({
  result,
  loading,
  children,
}: {
  result: PartitionDataValidationResult;
  loading: boolean;
  /** An action after the text, such as "Check other keys…". */
  children?: ReactNode;
}) {
  const theme = useTheme();
  const examples = result.examples ?? [];
  let line: { icon?: ReactNode; text: string; tooltip?: ReactNode };
  if (result.status === 'matched') {
    const partitions = result.partitions_checked ?? 0;
    line = {
      icon: (
        <Icons.CheckOutlined
          iconSize="s"
          iconColor={theme.colorSuccessTextActive}
          aria-hidden
        />
      ),
      text: tn(
        'Matched %(rows)s sampled rows in %(partitions)s partition.',
        'Matched %(rows)s sampled rows in %(partitions)s partitions.',
        partitions,
        { rows: result.checked_rows ?? 0, partitions },
      ),
    };
  } else if (result.status === 'mismatch') {
    line = {
      icon: (
        <Icons.CloseOutlined
          iconSize="s"
          iconColor={errorTextColor(theme)}
          aria-hidden
        />
      ),
      text: examples[0]
        ? t(
            'Mismatch: %(source)s gives %(actual)s, but is stored under %(stored)s.',
            mismatchText(examples[0]),
          )
        : t('Mismatch.'),
      tooltip: examples.length > 1 && (
        <>
          {t('%(count)s of %(rows)s sampled rows differ, including:', {
            count: result.mismatch_count ?? examples.length,
            rows: result.checked_rows ?? examples.length,
          })}
          {examples.map(example => (
            <div key={`${example.source_value} ${example.stored_key}`}>
              {t(
                '%(source)s gives %(actual)s, but is stored under %(stored)s.',
                mismatchText(example),
              )}
            </div>
          ))}
        </>
      ),
    };
  } else if (result.status === 'no_data') {
    line = { text: t('No data in these partitions.'), tooltip: result.message };
  } else {
    line = {
      icon: (
        <Icons.WarningOutlined
          iconSize="s"
          iconColor={theme.colorWarningTextActive}
          aria-hidden
        />
      ),
      text: t('The check failed.'),
      tooltip: result.message,
    };
  }
  const Text = result.status === 'mismatch' ? ErrorText : StatusText;
  return (
    <Flex
      wrap
      align="center"
      // Room for the link's focus ring.
      gap={theme.sizeUnit * 2}
      data-test="partition-validation-result"
      css={css`
        opacity: ${loading ? 0.5 : 1};
        transition: opacity ${theme.motionDurationMid};
      `}
    >
      <Tooltip
        title={line.tooltip || undefined}
        // Wide enough for a mismatched row, or three keys, on one line.
        overlayStyle={{ maxWidth: theme.sizeUnit * 140 }}
      >
        <Text
          // Focusable only with a tooltip, which then opens on focus too.
          // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
          tabIndex={line.tooltip ? 0 : undefined}
          css={focusRing(theme)}
        >
          {line.icon && <>{line.icon} </>}
          {line.text}
        </Text>
      </Tooltip>
      {children}
    </Flex>
  );
}

/**
 * "Check against data": compare the conversion with stored rows, in one click.
 *
 * Reads at most 50 rows from each of up to three partitions, so only on
 * request, never on typing. The partitions are the ones around the example's
 * key, picked by the server; where they hold no rows, the owner can name
 * other keys instead.
 */
export default function PartitionDataValidation(props: Props) {
  const theme = useTheme();
  const auto = useDataCheck(props);
  const manual = useDataCheck(props);
  // Other keys are asked for only once the example's partitions had nothing
  // to say, and the mapping they were asked about is the one shown.
  const [otherKeys, setOtherKeys] = useState(false);
  const identity = JSON.stringify(props);
  useEffect(() => {
    setOtherKeys(false);
  }, [identity]);
  const [keys, setKeys] = useState('');
  const values = keys.split(',').map(key => key.trim());
  const keysError = !keys.trim()
    ? t('Enter one to three existing partition keys.')
    : values.length > 3 || !values.every(isPartitionKey)
      ? t('Enter up to three whole-number partition keys.')
      : undefined;
  const checkKeys = () => !keysError && manual.run(values);
  // Not after a refusal, which is about the conversion, whatever the keys.
  const tryOtherKeys =
    !otherKeys &&
    (auto.result?.status === 'no_data' ||
      auto.result?.status === 'inconclusive');

  return (
    <>
      <Flex vertical gap={theme.sizeUnit}>
        {/* A row of its own, as tall as the link: an inline box would add its
          line's slack around it. */}
        <Flex>
          <Button
            buttonStyle="link"
            buttonSize="small"
            loading={auto.loading}
            onClick={() => auto.run()}
            data-test="partition-check-against-data"
            // Flush with the card's content edge, as the card's other links.
            css={inlineLink}
          >
            {t('Check against data')}
          </Button>
        </Flex>
        {/* Always there, so a screen reader hears the verdict arrive. */}
        <output
          css={css`
            display: contents;
          `}
        >
          {auto.result && (
            <CheckResult result={auto.result} loading={auto.loading}>
              {tryOtherKeys && (
                <Button
                  buttonStyle="link"
                  onClick={() => setOtherKeys(true)}
                  data-test="partition-check-other-keys"
                  css={inlineLink}
                >
                  {t('Check other keys…')}
                </Button>
              )}
            </CheckResult>
          )}
        </output>
      </Flex>
      {otherKeys && (
        <Flex vertical gap={theme.sizeUnit}>
          {/* Labelled like every other field in the editor. */}
          <FieldLabelWithTooltip>
            {t('Existing partition keys')}
          </FieldLabelWithTooltip>
          <Flex gap={theme.sizeUnit * 2} align="center">
            <Input
              aria-label={t('Existing partition keys')}
              // Revealed by a click on a link that goes with it.
              // eslint-disable-next-line jsx-a11y/no-autofocus
              autoFocus
              value={keys}
              onChange={event => setKeys(event.target.value)}
              onPressEnter={checkKeys}
              placeholder={t('Up to 3 stored partition keys, e.g. 1768435200')}
            />
            <Tooltip title={keysError}>
              <span>
                {/* Control height, beside the input; secondary, as an
                  optional check next to the modal's Save. */}
                <Button
                  buttonStyle="secondary"
                  onClick={checkKeys}
                  loading={manual.loading}
                  disabled={Boolean(keysError)}
                  data-test="partition-check-keys"
                >
                  {t('Check')}
                </Button>
              </span>
            </Tooltip>
          </Flex>
          {keysError && keys.trim() && (
            <ErrorText data-test="partition-validation-disabled">
              {keysError}
            </ErrorText>
          )}
          <output
            css={css`
              display: contents;
            `}
          >
            {manual.result && (
              <CheckResult result={manual.result} loading={manual.loading} />
            )}
          </output>
        </Flex>
      )}
    </>
  );
}
