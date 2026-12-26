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

/** The subset of a dataset column this feature reads. */
export interface PartitionMappingColumn {
  column_name: string;
  type?: string | null;
  is_dttm?: boolean;
  python_date_format?: string | null;
  filterable?: boolean;
  groupby?: boolean;
  partition_value_transform?: string | null;
  partition_transform_is_monotonic?: boolean;
}

/**
 * A named value transform the engine offers, from
 * `BaseEngineSpec.partition_value_transform_presets`.
 */
export interface PartitionValueTransformPreset {
  key: string;
  label: string;
  /** Engine SQL around `:value`. */
  expression: string;
  /** The order preservation choosing this preset declares. */
  monotonic: boolean;
  /** Only meaningful for a date or timestamp source column. */
  temporal_only: boolean;
}

/** The dataset-level half of the mapping. */
export interface PartitionMappingDatasource {
  id?: number;
  main_dttm_col?: string | null;
  partition_column?: string | null;
  partition_mapped_column?: string | null;
  partition_value_transform_presets?: PartitionValueTransformPreset[];
  /** The engine's display name, for the example's "Works on ..." line. */
  engine_name?: string | null;
  /** The dataset's Extra JSON, read for its `timezone`. */
  extra?: string | null;
  /**
   * The dataset's columns *as saved*. `DatasourceEditor` never writes
   * `columns` back onto its `datasource` state -- the props-sync effect
   * re-seeds the two column collections instead -- so this stays the set the
   * modal opened with, which is what the preview endpoint resolves against.
   */
  columns?: { column_name?: string; type?: string | null }[];
  /**
   * The backend's own read of the stored mapping. Only `evaluable` is read
   * here, and only to stop the banner claiming a mirror the last probe of the
   * stored transform refused -- the rest of the summary is Explore's.
   */
  partition_filter_mapping?: {
    evaluable?: boolean | null;
    /** The transform `evaluable` is a verdict about. */
    evaluated_transform?: string | null;
    /** The columns the stored mapping resolved to when it was read. */
    mapped_column?: string | null;
    partition_column?: string | null;
    safety_refusal?: {
      reason: 'unbucketed_epoch';
      mapped_column: string;
      partition_column: string;
      value_transform: string;
      message: string;
    } | null;
  } | null;
  supports_partition_filter_mapping?: boolean;
}

/** Response shape of `POST /api/v1/dataset/<pk>/partition_mapping/preview/`. */
export interface PartitionMappingPreview {
  /** Expression/predicate evaluation succeeded; not proof of partition correctness. */
  valid: boolean;
  data_validation?: PartitionDataValidationResult;
  sample_input?: string;
  emitted_predicate?: string;
  error?: string;
  /** Why it is invalid, so the panel can headline it correctly. */
  reason?:
    | 'unbucketed_epoch'
    | 'parse'
    | 'validation'
    | 'operator'
    | 'resolution'
    | 'offset'
    | 'escaping'
    | 'transform_escaping'
    | 'unsaved'
    | 'null_result'
    | 'shape'
    | 'engine'
    | 'type'
    | 'unconfigured';
}

/**
 * The part a column plays in the partition filter, which decides its tag in
 * the Columns table and the line in its row expand.
 */
export type PartitionRowState = 'mapped' | 'unmapped' | 'partition' | 'none';

/**
 * Everything the partition filter consists of, taken before it is removed so
 * Undo can put back exactly what was there.
 */
export interface PartitionFilterSnapshot {
  partition_column: string | null;
  partition_mapped_column: string | null;
  /** The column charts filtered on when the snapshot was taken. */
  mapped_column: string | null;
  /** The filter's conversion, which Undo puts on the column mapped then. */
  conversion: { transform: string | null; isMonotonic: boolean };
}

/**
 * One problem with the mapping that stops the save.
 *
 * The client half of `MappingValidationIssue` in
 * `superset/connectors/sqla/partition_mapping.py`, without its `blocking` flag:
 * the backend reports two tiers because a half-written transform is allowed to
 * save and sit inactive, and only the blocking tier is worth stopping the owner
 * in the editor for. `field` names the input at fault, so `PartitionFilterFields`
 * can show each message under the control it is about rather than leaving an
 * owner to guess which one the Save button's tooltip means.
 */
export interface PartitionMappingIssue {
  field:
    | 'partition_column'
    | 'partition_mapped_column'
    | 'partition_value_transform';
  message: string;
  /**
   * Whether this issue stops the save. Absent means it does -- every issue did
   * before one of them needed not to, and defaulting the other way would have
   * silently un-blocked the rest. Mirrors `validate_partition_mapping`'s two
   * tiers; see the self-mapping branch in `partitionMappingErrors`.
   */
  blocking?: boolean;
}

export interface PartitionDataValidationResult {
  status:
    | 'not_checked'
    | 'matched'
    | 'mismatch'
    | 'no_data'
    | 'inconclusive'
    | 'refused';
  checked_rows?: number;
  skipped_rows?: number;
  mismatch_count?: number;
  partitions_checked?: number;
  partitions_requested?: number;
  message?: string;
  /** The keys with no checkable rows, or whose query or transform failed. */
  inconclusive_keys?: string[];
  examples?: {
    source_value: string;
    stored_key: string;
    transformed_value: string | null;
  }[];
}
