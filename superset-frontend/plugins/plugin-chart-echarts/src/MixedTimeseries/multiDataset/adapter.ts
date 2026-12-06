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
import { GenericDataType } from '@apache-superset/core/common';
import {
  ChartDataResponseResult,
  ensureIsArray,
  getMetricLabel,
  getXAxisLabel,
  QueryFormData,
  QueryFormMetric,
} from '@superset-ui/core';
import {
  evaluateFormula,
  FormulaNode,
  FormulaSyntaxError,
  parseFormula,
} from './formula';
import { MultiDatasetResponseError } from './types';

type LooseFormData = Record<string, unknown>;

/** Returns the finite number held in a cell, or `null` for any other value. */
function toFiniteNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

/** Returns a positive row limit from form data, or `null` when none is set. */
function parseRowLimit(value: unknown): number | null {
  const limit = Number(value);
  return Number.isFinite(limit) && limit > 0 ? limit : null;
}

/**
 * Merges the two single-query chart-data responses of a multi-dataset Mixed
 * Timeseries chart into the `[resultA, resultB]` structure that
 * `MixedTimeseries/transformProps` already consumes.
 */
export class MixedTimeseriesResponseAdapter {
  private readonly formData: QueryFormData;

  constructor(formData: QueryFormData) {
    this.formData = formData;
  }

  /**
   * Checks that each request returned exactly one result and that it
   * carries data and no error.
   *
   * @throws MultiDatasetResponseError describing the first problem found
   */
  validateResponses(
    responseA: ChartDataResponseResult[],
    responseB: ChartDataResponseResult[],
  ): void {
    [
      ['A', responseA],
      ['B', responseB],
    ].forEach(([name, response]) => {
      const results = response as ChartDataResponseResult[];
      if (!Array.isArray(results) || results.length !== 1) {
        throw new MultiDatasetResponseError(
          t(
            'Query %s returned an unexpected number of results.',
            name as string,
          ),
        );
      }
      const [result] = results;
      if (result.error) {
        throw new MultiDatasetResponseError(
          t('Query %s failed: %s', name as string, result.error),
        );
      }
      if (!Array.isArray(result.data) || !Array.isArray(result.colnames)) {
        throw new MultiDatasetResponseError(
          t('Query %s returned no data.', name as string),
        );
      }
    });
  }

  /**
   * Returns `[resultA, resultB]`, with Dataset B's X-axis renamed to Dataset
   * A's label. The chart reads both series under A's X-axis label, so B's
   * rows must carry that key even when `x_axis_b` is named differently.
   *
   * @throws MultiDatasetResponseError when a response is invalid, or the
   *   rename would overwrite another column of Dataset B
   */
  combineResponses(
    responseA: ChartDataResponseResult[],
    responseB: ChartDataResponseResult[],
  ): ChartDataResponseResult[] {
    this.validateResponses(responseA, responseB);
    const [resultA] = responseA;
    const [resultB] = responseB;
    return [resultA, this.rekeyXAxis(resultB)];
  }

  /**
   * Adds the formula series to Query A's rows when the formula is enabled.
   *
   * For each bucket of Query A, the value of Query B at the same X value is
   * looked up and the formula is evaluated with `A` and `B` bound to the
   * single metric of each query. A bucket without a Query B row, or with a
   * null or non-finite input, gets `null` (a gap). The new column is named
   * `formula_label`, falling back to the formula text. Query B's rows are not
   * changed.
   *
   * Expects the `[resultA, resultB]` pair returned by `combineResponses`.
   * Returns the input unchanged when the formula is disabled.
   *
   * @throws MultiDatasetResponseError when the formula does not parse, a
   *   metric is missing, the label clashes with a column of Query A, or the
   *   X-axis values repeat within one query
   */
  applyFormula(results: ChartDataResponseResult[]): ChartDataResponseResult[] {
    const data = this.formData as LooseFormData;
    if (!data.formula_enabled) {
      return results;
    }
    const [resultA, resultB] = results;
    const formulaText = typeof data.formula === 'string' ? data.formula : '';
    const label =
      typeof data.formula_label === 'string' && data.formula_label
        ? data.formula_label
        : formulaText;

    let ast: FormulaNode;
    try {
      ast = parseFormula(formulaText);
    } catch (error) {
      if (error instanceof FormulaSyntaxError) {
        throw new MultiDatasetResponseError(
          t('Formula is invalid: %s', error.message),
        );
      }
      throw error;
    }

    const metricA = this.getSingleMetricLabel(data.metrics, 'A');
    const metricB = this.getSingleMetricLabel(data.metrics_b, 'B');
    const xLabel = getXAxisLabel(this.formData);
    if (!xLabel) {
      throw new MultiDatasetResponseError(t('Select an X-axis for Query A'));
    }
    if (resultA.colnames.includes(label)) {
      throw new MultiDatasetResponseError(
        t(
          'The formula label "%s" is already used by a column of Query A.',
          label,
        ),
      );
    }

    const bByX = new Map<unknown, unknown>();
    resultB.data.forEach(row => {
      const key = row[xLabel];
      if (bByX.has(key)) {
        throw new MultiDatasetResponseError(
          t('Query B returned more than one row for the same X-axis value.'),
        );
      }
      bByX.set(key, row[metricB]);
    });

    const seenA = new Set<unknown>();
    let sharedBuckets = 0;
    const rows = resultA.data.map(row => {
      const key = row[xLabel];
      if (seenA.has(key)) {
        throw new MultiDatasetResponseError(
          t('Query A returned more than one row for the same X-axis value.'),
        );
      }
      seenA.add(key);
      const hasB = bByX.has(key);
      if (hasB) sharedBuckets += 1;
      const valueA = toFiniteNumber(row[metricA]);
      const valueB = hasB ? toFiniteNumber(bByX.get(key)) : null;
      return {
        ...row,
        [label]: evaluateFormula(ast, { A: valueA, B: valueB }),
      };
    });

    const warnings = this.collectFormulaWarnings(
      resultA,
      resultB,
      sharedBuckets,
    );
    const warning = [resultA.warning, ...warnings]
      .filter((text): text is string => Boolean(text))
      .join(' ');

    return [
      {
        ...resultA,
        colnames: [...resultA.colnames, label],
        coltypes: [...resultA.coltypes, GenericDataType.Numeric],
        data: rows,
        warning: warning || resultA.warning,
      },
      resultB,
    ];
  }

  /**
   * Returns the warnings to show with the formula, without the existing
   * Query A warning (the caller keeps that one). Shown through the toast
   * channel in `exploreJSON` (formula_plan.md section 3.5).
   *
   * - No shared buckets: only when both queries returned rows, so an empty
   *   result is not reported as a misalignment. The message gives week start
   *   and time zone as likely causes (F-D4 b).
   * - Row limit hit on a side: the formula may be missing buckets. Uses
   *   `row_limit` for Query A and `row_limit_b` for Query B.
   */
  private collectFormulaWarnings(
    resultA: ChartDataResponseResult,
    resultB: ChartDataResponseResult,
    sharedBuckets: number,
  ): string[] {
    const data = this.formData as LooseFormData;
    const warnings: string[] = [];
    if (
      resultA.data.length > 0 &&
      resultB.data.length > 0 &&
      sharedBuckets === 0
    ) {
      warnings.push(
        t(
          'Query A and Query B share no time buckets, so the formula has no values. Buckets may start on different days (for example week start) or use different time zones.',
        ),
      );
    }
    const limitA = parseRowLimit(data.row_limit);
    if (limitA !== null && resultA.rowcount >= limitA) {
      warnings.push(
        t(
          'Query A reached its row limit, so the formula may be missing buckets. Raise the row limit of Query A.',
        ),
      );
    }
    const limitB = parseRowLimit(data.row_limit_b);
    if (limitB !== null && resultB.rowcount >= limitB) {
      warnings.push(
        t(
          'Query B reached its row limit, so the formula may be missing buckets. Raise the row limit of Query B.',
        ),
      );
    }
    return warnings;
  }

  private getSingleMetricLabel(metrics: unknown, name: 'A' | 'B'): string {
    const list = ensureIsArray(metrics as QueryFormMetric[] | QueryFormMetric);
    if (list.length !== 1) {
      throw new MultiDatasetResponseError(
        t('Query %s must have exactly one metric to use a formula.', name),
      );
    }
    return getMetricLabel(list[0]);
  }

  private rekeyXAxis(result: ChartDataResponseResult): ChartDataResponseResult {
    const data = this.formData as Record<string, unknown>;
    const labelA = getXAxisLabel(this.formData);
    const labelB = getXAxisLabel({
      ...this.formData,
      x_axis: data.x_axis_b,
    } as QueryFormData);

    if (!labelA || !labelB || labelA === labelB) {
      return result;
    }
    if (result.colnames.includes(labelA)) {
      throw new MultiDatasetResponseError(
        t(
          'Dataset B already has a column named "%s", which is the X-axis label of Query A. Rename the column or pick a different X-axis.',
          labelA,
        ),
      );
    }

    return {
      ...result,
      colnames: result.colnames.map(name => (name === labelB ? labelA : name)),
      data: result.data.map(row => {
        if (!(labelB in row)) return row;
        const { [labelB]: xValue, ...rest } = row;
        return { ...rest, [labelA]: xValue };
      }),
    };
  }
}
