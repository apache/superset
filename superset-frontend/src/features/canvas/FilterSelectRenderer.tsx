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
import { useContext, useEffect, useMemo, useState } from 'react';
import type { CanvasRendererProps } from 'src/core/canvas/types';
import { t } from '@apache-superset/core/translation';
import { getClientErrorObject, SupersetClient } from '@superset-ui/core';
import { Select, Typography } from '@superset-ui/core/components';
import {
  datasourceOf,
  type DataSource,
  type SelectFilterValue,
} from './echarts/chartData';
import { LOG_ACTIONS_CANVAS_ERROR } from 'src/logger/LogUtils';
import { CanvasDraftContext, CanvasVersionContext } from './useWidgetRows';
import { useCanvasLogger } from './useCanvasLogger';
import FilterField, { filterLabel } from './FilterField';
import { useFilterPublisher } from './filterBar';

const strings = (value: unknown): string[] =>
  Array.isArray(value) ? value.map(String) : [];

/** The column values endpoint for `column` of `source`, if it has one. */
function valuesEndpoint(
  source: DataSource,
  column: string,
): string | undefined {
  const datasource = datasourceOf(source);
  if (!datasource || !column) return undefined;
  const [id, type] = datasource.split('__');
  const version = source.semanticSelectionVersion;
  const query = version
    ? `?semantic_selection_version=${encodeURIComponent(version)}`
    : '';
  return `/api/v1/datasource/${type}/${id}/column/${encodeURIComponent(column)}/values/${query}`;
}

function FilterSelect({
  source,
  column,
  props,
  refreshKey,
  setFilterValue,
  canvasId,
  nodeId,
  title,
}: CanvasRendererProps & { source: DataSource; column: string }) {
  const draftToken = useContext(CanvasDraftContext);
  const versionUuid = useContext(CanvasVersionContext);
  const log = useCanvasLogger(canvasId, {
    isDraft: Boolean(draftToken),
    versionUuid,
  });
  const staticOptions = strings(props?.options);
  const optionsKey = JSON.stringify([
    staticOptions,
    draftToken ?? null,
    versionUuid ?? null,
  ]);
  const [fetched, setFetched] = useState<{
    key: string;
    values: string[];
    // A versioned semantic view answers an outdated selection version with
    // no options rather than an error.
    unavailable?: boolean;
  }>({
    key: optionsKey,
    values: [],
  });
  const [selected, setSelected] = useState(() =>
    strings(props?.defaultSelection),
  );

  useEffect(() => {
    setFetched(previous =>
      previous.key === optionsKey ? previous : { key: optionsKey, values: [] },
    );
    const endpoint = valuesEndpoint(source, column);
    if (staticOptions.length || !endpoint) return undefined;
    let cancelled = false;
    SupersetClient.get({ endpoint })
      .then(({ json }) => {
        if (!cancelled) {
          setFetched({
            key: optionsKey,
            values: strings(json?.result).filter(value => value !== 'null'),
            unavailable:
              json?.suggestions_status === 'unavailable_versioned_view',
          });
        }
      })
      .catch(async response => {
        if (cancelled) return;
        setFetched({ key: optionsKey, values: [] });
        // Worth reporting even though nothing is thrown: the filter renders
        // as an empty dropdown, so the failure is invisible to the user as
        // well as to us, and shows up later as "the data looks wrong".
        const error = await getClientErrorObject(response);
        log(LOG_ACTIONS_CANVAS_ERROR, {
          scope: 'filter_values',
          placement_id: nodeId,
          status: error.status,
          error_type: error.errors?.[0]?.error_type,
          has_err: true,
        });
      });
    return () => {
      cancelled = true;
    };
    // Keep options during a refresh, but cancel any older pending request.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [optionsKey, refreshKey]);

  const publishValue = useFilterPublisher(nodeId, setFilterValue, () =>
    setSelected([]),
  );
  const publish = (values: string[]) => {
    const value: SelectFilterValue | null = values.length
      ? {
          ...(source.datasetId
            ? { datasetId: source.datasetId }
            : { semanticViewId: source.semanticViewId }),
          column,
          values,
        }
      : null;
    publishValue(value);
  };

  const unavailable =
    fetched.key === optionsKey && Boolean(fetched.unavailable);

  // The keyed component owns one binding's selection. Always publish its
  // initial value, including an empty default that clears a parent's old value.
  // Draft transitions and refreshes preserve this component and its selection.
  // Values picked under an outdated selection version would fail every query
  // in scope, so none are applied until the filter is rebound.
  useEffect(() => {
    publish(unavailable ? [] : selected);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selected, unavailable]);

  const options = useMemo(
    () =>
      (staticOptions.length
        ? staticOptions
        : fetched.key === optionsKey
          ? fetched.values
          : []
      ).map(value => ({
        label: value,
        value,
      })),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [fetched, optionsKey],
  );

  const label = filterLabel(title, column);
  return (
    <FilterField label={label}>
      <Select
        ariaLabel={label}
        mode="multiple"
        // Collapsed like the horizontal filter bar, so the control's height
        // is independent of the selection and the title stays in view.
        oneLine
        allowClear
        disabled={unavailable}
        placeholder={t('All')}
        options={options}
        value={unavailable ? [] : selected}
        onChange={value => {
          const values = strings(value);
          setSelected(values);
        }}
      />
      {unavailable && (
        <Typography.Text type="warning">
          {t('Options unavailable: the semantic view has changed')}
        </Typography.Text>
      )}
    </FilterField>
  );
}

/** The filter's source, with only the id it queries. */
function sourceOf(props: Record<string, unknown> | undefined): DataSource {
  const datasetId = Number(props?.datasetId);
  if (datasetId > 0) return { datasetId };
  const semanticViewId = Number(props?.semanticViewId);
  const version = props?.semanticSelectionVersion;
  return {
    semanticViewId,
    ...(typeof version === 'string'
      ? { semanticSelectionVersion: version }
      : {}),
  };
}

/**
 * A multi-select over one dataset column or semantic view dimension. Its
 * value reaches the widgets in its scope as `{datasetId, column, values}`
 * (`semanticViewId` for a semantic view), or clears when nothing is selected.
 */
export default function FilterSelectRenderer(widget: CanvasRendererProps) {
  const source = sourceOf(widget.props);
  const column =
    typeof widget.props?.column === 'string' ? widget.props.column : '';
  const sourceKey = JSON.stringify([
    widget.canvasId,
    widget.nodeId,
    source,
    column,
  ]);
  return (
    <FilterSelect key={sourceKey} {...widget} source={source} column={column} />
  );
}
