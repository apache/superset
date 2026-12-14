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
import { useEffect, useMemo, useState } from 'react';
import { isEqual } from 'lodash-es';
import type { ErrorObject } from 'ajv';
import { t } from '@apache-superset/core/translation';
import { css, type SupersetTheme } from '@apache-superset/core/theme';
import {
  AutoComplete,
  Collapse,
  FormItem,
  Input,
  Select,
} from '@superset-ui/core/components';
import { InputNumber } from '@superset-ui/core/components/Input';
import { Icons } from '@superset-ui/core/components/Icons';
import { Spin } from '@superset-ui/core/components/Spin';
import {
  JsonFormsDispatch,
  useJsonForms,
  withJsonFormsControlProps,
  withJsonFormsLayoutProps,
} from '@jsonforms/react';
import type {
  JsonSchema,
  UISchemaElement,
  ControlProps,
  ControlElement,
  Layout,
  LayoutProps,
  OwnPropsOfJsonFormsRenderer,
} from '@jsonforms/core';
import {
  Actions,
  rankWith,
  and,
  isIntegerControl,
  isNumberControl,
  isStringControl,
  isControl,
  or,
  schemaMatches,
  uiTypeIs,
} from '@jsonforms/core';
import {
  rendererRegistryEntries,
  TextControl,
} from '@great-expectations/jsonforms-antd-renderers';

export const SCHEMA_REFRESH_DEBOUNCE_MS = 500;

/** Mark schema-driven defaults separately from user edits of dependencies. */
export const SCHEMA_BACKFILL = Object.freeze({ schemaBackfill: true });

/** Check the envelope only; cryptographic validation belongs to the provider. */
export function hasPemBoundaries(value: unknown): value is string {
  return (
    typeof value === 'string' &&
    /^\s*-----BEGIN ((?:ENCRYPTED |RSA |EC )?PRIVATE KEY)-----[\s\S]+-----END \1-----\s*$/.test(
      value,
    )
  );
}

/**
 * Layout hints a provider may put on a configuration field's JSON Schema.
 * All are optional; a schema without them renders as a plain vertical form.
 * See the semantic layer extension docs for what each one does.
 */
type FieldSchema = JsonSchema & {
  examples?: unknown[];
  'x-advanced'?: boolean;
  'x-dependsOn'?: string[];
  'x-help-visible'?: boolean;
  'x-hidden'?: boolean;
  'x-input-type'?: string;
  'x-row'?: string;
  'x-unit'?: string;
  /** False when the description only repeats the label. */
  'x-tooltip'?: boolean;
  /** Placeholder per missing dependency, e.g. `{token: 'Enter a token first'}`. */
  'x-pending'?: Record<string, string>;
};

/** Descriptions go into the label tooltip unless the field can't be filled without them. */
function showsHelp(schema: JsonSchema): boolean {
  const field = schema as FieldSchema;
  return field['x-help-visible'] === true || field['x-input-type'] === 'pem';
}

/** The first `examples` entry, shown as "e.g. …" (a PEM example is shown as is). */
function exampleOf(schema: JsonSchema): string {
  const field = schema as FieldSchema;
  const { examples } = field;
  if (!Array.isArray(examples) || examples.length === 0) return '';
  const example = String(examples[0]);
  return field['x-input-type'] === 'pem'
    ? example
    : t('e.g. %(example)s', { example });
}

function tooltipOf(schema: JsonSchema): string | undefined {
  return (schema as FieldSchema)['x-tooltip'] === false
    ? undefined
    : schema.description;
}

/** Label tooltip with the info icon the database form uses. */
function labelTooltip(title: unknown) {
  return typeof title === 'string' && title
    ? {
        title,
        // Focusable so keyboard users can open the tooltip too.
        trigger: ['hover', 'focus'] as ('hover' | 'focus')[],
        icon: <Icons.InfoCircleOutlined iconSize="s" tabIndex={0} />,
      }
    : undefined;
}

function helpProps(schema: JsonSchema) {
  return showsHelp(schema)
    ? { extra: schema.description }
    : { tooltip: labelTooltip(tooltipOf(schema)) };
}

/** Only collapse a nullable password, not a genuine choice of auth methods. */
function nullablePasswordSchema(schema: JsonSchema): JsonSchema | undefined {
  return schema.anyOf?.length === 2 &&
    schema.anyOf.some(branch => branch.type === 'null')
    ? schema.anyOf.find(
        branch => branch.type === 'string' && branch.format === 'password',
      )
    : undefined;
}

/** Render schema help, nullable passwords and explicitly marked PEM text areas. */
function SchemaTextControl(props: ControlProps) {
  const nullablePassword = nullablePasswordSchema(props.schema);
  const schema = {
    ...props.schema,
    ...nullablePassword,
  } as JsonSchema & {
    'x-input-type'?: string;
    examples?: string[];
  };
  const pem = schema['x-input-type'] === 'pem';
  // A saved-secret sentinel is not a newly entered, incomplete PEM value.
  const missingBoundaries =
    pem &&
    typeof props.data === 'string' &&
    props.data !== '' &&
    props.data !== 'XXXXXXXXXX' &&
    !hasPemBoundaries(props.data);
  const uischema = {
    ...props.uischema,
    formItemProps: {
      ...(
        props.uischema as UISchemaElement & {
          formItemProps?: Record<string, unknown>;
        }
      ).formItemProps,
      ...helpProps(schema),
      ...(missingBoundaries
        ? {
            help: t('Include matching BEGIN and END private key lines.'),
            validateStatus: 'error',
          }
        : {}),
    },
    options: {
      // An empty placeholder stops the renderer from echoing the label.
      placeholderText: exampleOf(schema),
      ...props.uischema.options,
      // The tooltip goes through formItemProps so it can carry the info icon.
      tooltip: undefined,
      type: pem
        ? 'multiline'
        : schema.format === 'password'
          ? 'password'
          : props.uischema.options?.type,
      inputProps: {
        ...((props.uischema.options?.inputProps as Record<string, unknown>) ??
          {}),
        // Prevent browsers from autofilling stored login passwords into
        // service-token fields. 'new-password' is respected even when
        // 'off' is ignored (Chrome ≥ 34).
        autoComplete: schema.format === 'password' ? 'new-password' : 'off',
        ...(pem ? { rows: 4, spellCheck: false } : {}),
      },
    },
  };
  return (
    <TextControl
      {...props}
      data={nullablePassword ? (props.data ?? '') : props.data}
      schema={schema}
      uischema={uischema}
    />
  );
}
const SchemaTextRenderer = withJsonFormsControlProps(SchemaTextControl);
const textEntry = {
  tester: rankWith(3, isStringControl),
  renderer: SchemaTextRenderer,
};
const nullablePasswordEntry = {
  tester: rankWith(
    6,
    schemaMatches(schema => !!nullablePasswordSchema(schema)),
  ),
  renderer: SchemaTextRenderer,
};

/**
 * Value equality for default/const backfill guards. Reference equality is
 * not enough: an object or array default (e.g. ``default: []``) gets a new
 * identity from JSON Forms on every change cycle, so a reference comparison
 * would call ``handleChange`` forever ("Maximum update depth exceeded").
 * Deep equality (rather than serialized comparison) keeps the guard
 * insensitive to object key order.
 */
function valuesEqual(a: unknown, b: unknown): boolean {
  return a === b || isEqual(a, b);
}

/**
 * Renderer for `const` properties (e.g. Pydantic discriminator fields).
 * Renders nothing visually but ensures the const value is set in form data,
 * so discriminated unions resolve correctly on the backend.
 */
function ConstControl({ data, path, schema }: ControlProps) {
  const { dispatch } = useJsonForms();
  const constValue = (schema as Record<string, unknown>).const;
  useEffect(() => {
    if (constValue !== undefined && !valuesEqual(data, constValue)) {
      dispatch?.(Actions.update(path, () => constValue, SCHEMA_BACKFILL));
    }
  }, [constValue, data, dispatch, path]);
  return null;
}
const ConstRenderer = withJsonFormsControlProps(ConstControl);
const constEntry = {
  tester: rankWith(
    10,
    schemaMatches(
      s =>
        s !== undefined &&
        'const' in s &&
        !(s as Record<string, unknown>).readOnly,
    ),
  ),
  renderer: ConstRenderer,
};

/**
 * Renderer for read-only fields (e.g. a fixed database that the admin locked).
 * Renders a disabled input showing the current value. Also ensures the default
 * value is injected into form data (like ConstControl does for hidden fields).
 */
function ReadOnlyControl({
  data,
  handleChange,
  path,
  schema,
  ...rest
}: ControlProps) {
  const { dispatch } = useJsonForms();
  const defaultValue =
    (schema as Record<string, unknown>).const ??
    (schema as Record<string, unknown>).default;
  useEffect(() => {
    if (defaultValue !== undefined && !valuesEqual(data, defaultValue)) {
      dispatch?.(Actions.update(path, () => defaultValue, SCHEMA_BACKFILL));
    }
  }, [defaultValue, data, dispatch, path]);

  return TextControl({
    ...rest,
    data,
    handleChange,
    path,
    schema,
    enabled: false,
  });
}
const ReadOnlyRenderer = withJsonFormsControlProps(ReadOnlyControl);
const readOnlyEntry = {
  tester: rankWith(
    11,
    schemaMatches(
      s => s !== undefined && (s as Record<string, unknown>).readOnly === true,
    ),
  ),
  renderer: ReadOnlyRenderer,
};

/**
 * Checks whether all dependency values are filled (non-empty).
 * Handles nested objects (like auth) by checking they have at least one key.
 *
 * Fields that have a `default` in the schema are considered satisfied even
 * when the user has not explicitly touched them yet — JsonForms does not
 * write default values into `data` until a field is interacted with, so
 * without this fallback a field like `admin_host` (which ships with a
 * sensible default) would permanently block the refresh.
 */
export function areDependenciesSatisfied(
  dependencies: string[],
  data: Record<string, unknown>,
  schema?: JsonSchema,
): boolean {
  return dependencies.every(dep => {
    const value = data[dep];
    if (value !== null && value !== undefined && value !== '') {
      if (typeof value === 'object' && Object.keys(value).length === 0)
        return false;
      return true;
    }
    // Fall back to the schema default when the field hasn't been touched yet.
    const defaultValue = schema?.properties?.[dep]?.default;
    return (
      defaultValue !== null && defaultValue !== undefined && defaultValue !== ''
    );
  });
}

/** The metadata applies to top-level dynamic strings with manual entry. */
function anyOption(
  schema: JsonSchema,
): { label: string; description?: string } | undefined {
  const metadata = schema as Record<string, unknown>;
  const option = metadata['x-anyOption'];
  if (
    schema.type !== 'string' ||
    metadata['x-dynamic'] !== true ||
    metadata['x-allowCustomValue'] !== true ||
    !option ||
    typeof option !== 'object' ||
    !('label' in option) ||
    typeof option.label !== 'string'
  )
    return undefined;
  return {
    label: option.label,
    description:
      'description' in option && typeof option.description === 'string'
        ? option.description
        : undefined,
  };
}

/** Only a declared sibling boolean can be controlled/hidden by a string field. */
function pairedFlag(schema: JsonSchema, root: JsonSchema): string | undefined {
  const flag = (schema as Record<string, unknown>)['x-pairedFlag'];
  return typeof flag === 'string' &&
    Object.hasOwn(root.properties ?? {}, flag) &&
    root.properties?.[flag]?.type === 'boolean'
    ? flag
    : undefined;
}

/** Initialize new forms only; existing saved pairs must not be normalized. */
export function initializeAnyOptions(
  schema: JsonSchema,
  data: Record<string, unknown>,
): Record<string, unknown> {
  let result = data;
  for (const [field, prop] of Object.entries(schema.properties ?? {})) {
    if (!anyOption(prop) || data[field] !== undefined) continue;
    const flag = pairedFlag(prop, schema);
    result = { ...result, [field]: '', ...(flag ? { [flag]: true } : {}) };
  }
  return result;
}

function firstMissingDependency(
  dependencies: string[],
  data: Record<string, unknown>,
  schema?: JsonSchema,
): string | undefined {
  return dependencies.find(
    dep => !areDependenciesSatisfied([dep], data, schema),
  );
}

/** A dynamic list that can't be discovered yet; any stored value stays visible. */
function PendingSelect(props: ControlProps & { placeholder: string }) {
  return (
    <FormItem
      label={props.label}
      required={props.required}
      {...helpProps(props.schema)}
    >
      <Select
        ariaLabel={props.label || undefined}
        value={(props.data as string | number | undefined) ?? undefined}
        options={[]}
        disabled
        placeholder={props.placeholder}
      />
    </FormItem>
  );
}

/**
 * Renderer for fields marked `x-dynamic` in the JSON Schema.
 * Shows a loading spinner inside the input while the schema is being
 * refreshed with dynamic values from the backend.
 *
 * Enum-typed fields (e.g. the Snowflake ``schema`` dropdown) get an explicit
 * wrapped Select so the ``loading``/``disabled`` props work natively — wrapping
 * TextControl with ``inputProps.suffix`` doesn't reach the underlying Select.
 */
export function DynamicFieldControl(props: ControlProps) {
  const {
    refreshingSchema,
    staleSchemaOptions,
    formData: cfgData,
  } = props.config ?? {};
  const schema = props.schema as Record<string, unknown>;
  const deps = schema?.['x-dependsOn'];
  const refreshing =
    !!refreshingSchema &&
    Array.isArray(deps) &&
    areDependenciesSatisfied(
      deps as string[],
      (cfgData as Record<string, unknown>) ?? {},
      props.rootSchema,
    );
  // A field is never stale because of its own value: a self-dependent field
  // (e.g. MetricFlow's mode picker) must stay selectable to satisfy itself.
  const fieldName: string = props.path.split('.').pop() ?? props.path;
  const stale =
    !!staleSchemaOptions &&
    Array.isArray(deps) &&
    (deps as string[]).some(dep => dep !== fieldName);

  const enumValues = Array.isArray(schema.enum)
    ? (schema.enum as unknown[])
    : undefined;
  // Honour ``x-enumNames`` when present so labels can differ from values
  // (e.g. MetricFlow's mode picker maps "full" / "cube" to human strings).
  const enumNames = Array.isArray(schema['x-enumNames'])
    ? (schema['x-enumNames'] as unknown[])
    : undefined;
  // Memoized so a re-render without an enum change (every host-form
  // keystroke passes a fresh ``config`` to all controls) does not rebuild
  // the full option list. No manual sort: the wrapped Select alphabetises
  // options by label itself, so the backend's undefined set order is fine.
  const options = useMemo(
    () =>
      (enumValues ?? []).map((value, index) => ({
        value: value as string | number,
        label:
          enumNames?.[index] !== undefined
            ? String(enumNames[index])
            : String(value),
      })),
    [enumValues, enumNames],
  );

  // ``x-pending``: until its inputs are filled, a discovered list shows as
  // a disabled select that says which input it is waiting for. Once the
  // inputs are filled the field behaves as before, so manual entry still
  // works while discovery runs.
  const pending = (props.schema as FieldSchema)['x-pending'];
  const missingDep =
    pending && Array.isArray(deps) && !enumValues?.length
      ? firstMissingDependency(
          (deps as string[]).filter(dep => dep !== fieldName),
          (cfgData as Record<string, unknown>) ?? {},
          props.rootSchema,
        )
      : undefined;
  if (pending && missingDep) {
    return (
      <PendingSelect
        {...props}
        placeholder={pending[missingDep] ?? t('Not available yet')}
      />
    );
  }

  if (enumValues && enumValues.length > 0) {
    const placeholder = (props.uischema?.options as Record<string, unknown>)
      ?.placeholderText as string | undefined;
    return (
      <FormItem
        label={props.label}
        required={props.required}
        {...helpProps(props.schema)}
      >
        <Select
          ariaLabel={props.label || undefined}
          value={(props.data as string | number | undefined) ?? undefined}
          onChange={value => props.handleChange(props.path, value)}
          options={options}
          // Disabling closes the menu without discarding a still-valid value.
          disabled={!props.enabled || stale}
          loading={refreshing}
          allowClear
          placeholder={refreshing ? t('Loading...') : placeholder}
        />
      </FormItem>
    );
  }

  if (!refreshing) {
    // Keep a suffix mounted: toggling it remounts the input and drops focus.
    const options = {
      ...props.uischema.options,
      inputProps: { suffix: <span /> },
    };
    return (
      <SchemaTextControl {...props} uischema={{ ...props.uischema, options }} />
    );
  }

  const uischema = {
    ...props.uischema,
    options: {
      ...props.uischema.options,
      placeholderText: t('Loading...'),
      inputProps: { suffix: <Spin size="small" /> },
    },
  };
  return <SchemaTextControl {...props} uischema={uischema} />;
}
const DynamicFieldRenderer = withJsonFormsControlProps(DynamicFieldControl);
const dynamicFieldEntry = {
  // Rank 6 so we beat ``@great-expectations`` ``EnumControl`` (rank 4) — when
  // a field is both ``x-dynamic`` and has an ``enum`` (e.g. the Snowflake
  // ``schema`` dropdown), the plain EnumControl would otherwise win and
  // bypass our loading / dependency-clearing behavior entirely.
  tester: rankWith(
    6,
    and(
      isStringControl,
      schemaMatches(
        s => (s as Record<string, unknown>)?.['x-dynamic'] === true,
      ),
    ),
  ),
  renderer: DynamicFieldRenderer,
};

/** Free-entry suggestions preserve provider order, with the empty choice first. */
function AnyOptionControl(props: ControlProps) {
  const { dispatch } = useJsonForms();
  // Generated nested UI schemas may use a relative scope; the resolved data
  // path is authoritative before issuing a root-level paired update.
  if (props.path.includes('.')) return <DynamicFieldControl {...props} />;
  const option = anyOption(props.schema);
  const metadata = props.schema as Record<string, unknown>;
  const deps = metadata['x-dependsOn'];
  const refreshing =
    !!props.config?.refreshingSchema &&
    Array.isArray(deps) &&
    areDependenciesSatisfied(
      deps as string[],
      props.config?.formData ?? {},
      props.rootSchema,
    );
  const suggestions = metadata['x-suggestions'];
  const values = Array.isArray(suggestions) ? suggestions : [];
  const names = Array.isArray(metadata['x-enumNames'])
    ? metadata['x-enumNames']
    : [];
  const options = [
    { value: '', label: option?.label ?? '' },
    ...values.flatMap((value, index) =>
      typeof value === 'string' && value !== ''
        ? [
            {
              value,
              label: typeof names[index] === 'string' ? names[index] : value,
            },
          ]
        : [],
    ),
  ];
  const select = (value: string) => {
    const flag = pairedFlag(props.schema, props.rootSchema);
    // One reducer action updates both fields, including explicit re-selection.
    dispatch?.(
      Actions.update('', (data: Record<string, unknown>) => ({
        ...data,
        [props.path]: value,
        ...(flag ? { [flag]: value === '' } : {}),
      })),
    );
  };
  return (
    <FormItem
      label={props.label}
      extra={props.schema.description || option?.description}
      required={props.required}
    >
      <AutoComplete
        aria-label={props.label}
        value={typeof props.data === 'string' ? props.data : ''}
        placeholder={refreshing ? t('Loading...') : option?.label}
        options={options}
        virtual={false}
        filterOption={(input, candidate) =>
          candidate?.value === '' ||
          String(candidate?.label ?? '')
            .toLocaleLowerCase()
            .includes(input.toLocaleLowerCase())
        }
        disabled={!props.enabled}
        onChange={select}
        onSelect={select}
        allowClear
      >
        <Input suffix={refreshing ? <Spin size="small" /> : <span />} />
      </AutoComplete>
    </FormItem>
  );
}
const anyOptionEntry = {
  tester: rankWith(
    7,
    and(
      isStringControl,
      schemaMatches(schema => !!anyOption(schema)),
      uischema =>
        isControl(uischema) && /^#\/properties\/[^/.]+$/.test(uischema.scope),
    ),
  ),
  renderer: withJsonFormsControlProps(AnyOptionControl),
};

/**
 * Renderer for fields that carry an ``x-enumNames`` array alongside their
 * ``enum`` values.  Renders as a wrapped Select showing human-readable labels
 * (from ``x-enumNames``) while storing the underlying enum values in form
 * data.  Used for MetricFlow's integer-ID fields (account, project,
 * environment) where the backend provides both IDs and display names.
 */
function EnumNamesControl(props: ControlProps) {
  const { refreshingSchema } = props.config ?? {};
  const schema = props.schema as Record<string, unknown>;
  // ``?? undefined`` (not a fresh fallback array) keeps the memo deps
  // stable across renders; fallbacks live inside the memo.
  const enumValues = (schema.enum as unknown[] | undefined) ?? undefined;
  const enumNames =
    (schema['x-enumNames'] as string[] | undefined) ?? undefined;

  const options = useMemo(
    () =>
      (enumValues ?? []).map((value, index) => ({
        value: value as string | number,
        label: enumNames?.[index] ?? String(value),
      })),
    [enumValues, enumNames],
  );

  return (
    <FormItem label={props.label} {...helpProps(props.schema)}>
      <Select
        ariaLabel={props.label || undefined}
        value={props.data ?? undefined}
        onChange={value => props.handleChange(props.path, value)}
        options={options}
        disabled={!props.enabled}
        allowClear
        loading={!!refreshingSchema}
        placeholder={
          (props.uischema?.options as Record<string, unknown>)
            ?.placeholderText as string | undefined
        }
      />
    </FormItem>
  );
}
const EnumNamesRenderer = withJsonFormsControlProps(EnumNamesControl);
export const enumNamesEntry = {
  // Rank 5: higher than the default string renderer (2–3) so this fires
  // whenever x-enumNames is present, regardless of the underlying type.
  // Array-of-enum schemas are handled by ``multiEnumEntry`` below — this
  // renderer only targets scalar string/number controls.
  tester: rankWith(
    5,
    and(
      schemaMatches(s => {
        const names = (s as Record<string, unknown>)['x-enumNames'];
        return Array.isArray(names) && (names as unknown[]).length > 0;
      }),
      schemaMatches(s => (s as Record<string, unknown>)?.type !== 'array'),
    ),
  ),
  renderer: EnumNamesRenderer,
};

/**
 * Renderer for ``{type: 'array', items: {enum: [...]}}`` schemas.  Renders
 * a single wrapped Select with ``mode="multiple"`` (tag-style multi-select),
 * matching the natural expectation of a "pick several from a list" control.
 *
 * Without this, the default ``PrimitiveArrayControl`` from the upstream
 * library renders an "Add …" button that creates one single-select per
 * element — visually wrong for an enum multi-select and unable to display
 * ``items.x-enumNames`` labels.
 *
 * The renderer is dynamic-aware: when the host form is refreshing the
 * schema (e.g. compatible options narrowing as the user picks), the Select
 * shows a loading indicator without becoming disabled, so the user can
 * continue editing while options refresh.
 */
export function MultiEnumControl(props: ControlProps) {
  const { refreshingSchema } = props.config ?? {};
  const arraySchema = props.schema as Record<string, unknown>;
  const itemsSchema =
    (arraySchema.items as Record<string, unknown>) ??
    ({} as Record<string, unknown>);

  // No fallback allocations out here: a fresh ``[]`` per render would give
  // the memo new deps every time. Fallbacks live inside the memo.
  const enumValues = Array.isArray(itemsSchema.enum)
    ? (itemsSchema.enum as unknown[])
    : undefined;
  const enumNames = Array.isArray(itemsSchema['x-enumNames'])
    ? (itemsSchema['x-enumNames'] as string[])
    : undefined;

  // Memoized: the host form passes a fresh ``config`` to every control on
  // each change, so without the memo a catalog of N options is rebuilt on
  // every one of the user's M selections (O(N·M)).
  const options = useMemo(
    () =>
      (enumValues ?? []).map((value, index) => ({
        value: value as string | number,
        label: enumNames?.[index] ?? String(value),
      })),
    [enumValues, enumNames],
  );

  const value = Array.isArray(props.data) ? (props.data as unknown[]) : [];

  return (
    <FormItem label={props.label} {...helpProps(props.schema)}>
      <Select
        ariaLabel={props.label || undefined}
        mode="multiple"
        value={value as (string | number)[]}
        onChange={next => props.handleChange(props.path, next)}
        options={options}
        disabled={!props.enabled}
        loading={!!refreshingSchema}
        allowClear
        // Stability fix only: the wrapped Select's bulk select-all/clear
        // affordance is out of scope for this control (sc-107832).
        allowSelectAll={false}
        optionFilterProps={['label']}
        placeholder={
          (props.uischema?.options as Record<string, unknown>)
            ?.placeholderText as string | undefined
        }
      />
    </FormItem>
  );
}
const MultiEnumRenderer = withJsonFormsControlProps(MultiEnumControl);
export const multiEnumEntry = {
  // Rank 35: must beat upstream ``PrimitiveArrayRenderer`` (rank 30) so an
  // ``array``/``items.enum`` schema renders as one Antd multi-select tag
  // box instead of the "Add" repeater pattern that PrimitiveArray uses.
  tester: rankWith(
    35,
    schemaMatches(s => {
      const schema = s as Record<string, unknown>;
      if (schema?.type !== 'array') return false;
      const items = schema.items as Record<string, unknown> | undefined;
      return (
        !!items &&
        Array.isArray(items.enum) &&
        (items.enum as unknown[]).length > 0
      );
    }),
  ),
  renderer: MultiEnumRenderer,
};

const unitLabel = (unit: string) =>
  ({
    seconds: t('seconds'),
    minutes: t('minutes'),
    hours: t('hours'),
    days: t('days'),
    rows: t('rows'),
    pages: t('pages'),
  })[unit] ?? unit;

/** A cleared nullable number stores null; any other cleared number is removed. */
function clearedNumber(schema: JsonSchema): null | undefined {
  return Array.isArray(schema.type) && schema.type.includes('null')
    ? null
    : undefined;
}

/** Numbers render as a full-width input with an optional unit, never as a slider. */
export function NumberControl(props: ControlProps) {
  const schema = props.schema as FieldSchema;
  const unit = schema['x-unit'];
  // Show the default only until the user edits the field: once cleared, a
  // controlled default would refill the input mid-edit (30 -> "3" -> "30").
  const [edited, setEdited] = useState(false);
  if (!props.visible) return null;
  return (
    <FormItem
      label={props.label}
      required={props.required}
      validateStatus={props.errors ? 'error' : undefined}
      help={props.errors || undefined}
      {...helpProps(schema)}
    >
      <InputNumber
        aria-label={props.label || undefined}
        css={{ width: '100%' }}
        // JSON Forms doesn't write defaults into the data; show them anyway.
        value={
          typeof props.data === 'number'
            ? props.data
            : !edited &&
                props.data === undefined &&
                typeof schema.default === 'number'
              ? schema.default
              : null
        }
        min={schema.minimum}
        max={schema.maximum}
        precision={
          ([] as unknown[]).concat(schema.type).includes('integer')
            ? 0
            : undefined
        }
        placeholder={exampleOf(schema) || undefined}
        suffix={unit ? unitLabel(unit) : undefined}
        disabled={!props.enabled}
        onChange={value => {
          setEdited(true);
          props.handleChange(
            props.path,
            typeof value === 'number' ? value : clearedNumber(schema),
          );
        }}
      />
    </FormItem>
  );
}
const NumberRenderer = withJsonFormsControlProps(NumberControl);
const numberEntry = {
  // Rank 4 beats the vendor slider (3) for bounded numbers.
  tester: rankWith(
    4,
    and(
      or(isNumberControl, isIntegerControl),
      schemaMatches(s => !Array.isArray(s?.enum)),
    ),
  ),
  renderer: NumberRenderer,
};

function scopeField(element: UISchemaElement): string | undefined {
  const { scope } = element as ControlElement;
  return typeof scope === 'string' ? scope.split('/').pop() : undefined;
}

/** The top-level property an AJV error belongs to. */
function topLevelFieldOf(error: ErrorObject): string {
  return (
    error.instancePath.split('/')[1] ||
    ((error.params as { missingProperty?: string })?.missingProperty ?? '')
  );
}

function fieldsOf(elements: UISchemaElement[]): string[] {
  return elements.flatMap(element =>
    'elements' in element
      ? fieldsOf((element as Layout).elements)
      : (scopeField(element) ?? []),
  );
}

// Lines the section up with the fields above it. The doubled class outranks
// antd's own collapse padding and that of modals that pad every collapse;
// child combinators keep it off any collapse nested inside the section.
const advancedStyles = (theme: SupersetTheme) => css`
  && > .ant-collapse-item > .ant-collapse-header {
    padding-inline: 0;
    color: ${theme.colorTextSecondary};
  }
  && > .ant-collapse-item > .ant-collapse-panel > .ant-collapse-body {
    padding-inline: 0;
  }
`;

/** ``x-advanced`` fields: closed by default, opened when one shows an error. */
export function AdvancedLayout({
  uischema,
  schema,
  path,
  enabled,
  renderers: layoutRenderers,
  cells,
}: LayoutProps) {
  const { core } = useJsonForms();
  const { elements } = uischema as Layout;
  const fields = useMemo(() => fieldsOf(elements), [elements]);
  // Any validation mode: the host may disable saving while errors exist,
  // so waiting for errors to be shown would leave the cause hidden.
  const hasError = (core?.errors ?? []).some(error =>
    fields.includes(topLevelFieldOf(error)),
  );
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (hasError) setOpen(true);
  }, [hasError]);
  return (
    <Collapse
      ghost
      className="advanced-settings"
      css={advancedStyles}
      activeKey={open ? ['advanced'] : []}
      onChange={keys => setOpen(([] as string[]).concat(keys).length > 0)}
      items={[
        {
          key: 'advanced',
          // Mounted while closed so hidden fields still backfill defaults.
          forceRender: true,
          label: t('Advanced settings'),
          children: elements.map((element, index) => (
            <JsonFormsDispatch
              key={index}
              uischema={element}
              schema={schema}
              path={path}
              enabled={enabled}
              renderers={layoutRenderers}
              cells={cells}
            />
          )),
        },
      ]}
    />
  );
}
const advancedEntry = {
  // Rank 10 beats the vendor Group layout (2).
  tester: rankWith(
    10,
    and(uiTypeIs('Group'), (ui: UISchemaElement) => !!ui.options?.advanced),
  ),
  renderer: withJsonFormsLayoutProps(AdvancedLayout),
};

export const renderers = [
  ...rendererRegistryEntries.map(({ renderer: Renderer, ...entry }) => ({
    ...entry,
    renderer: function VendorHelpRenderer(props: OwnPropsOfJsonFormsRenderer) {
      const uischema = props.uischema as UISchemaElement & {
        formItemProps?: Record<string, unknown>;
      };
      const formItemProps = uischema?.formItemProps;
      // Keep the generated UI schema plain data; add the focusable icon only
      // at the vendor rendering boundary, including plain enums and choices.
      const withHelp =
        typeof formItemProps?.tooltip === 'string'
          ? {
              ...uischema,
              formItemProps: {
                ...formItemProps,
                tooltip: labelTooltip(formItemProps.tooltip),
              },
            }
          : uischema;
      return <Renderer {...props} uischema={withHelp} />;
    },
  })),
  textEntry,
  nullablePasswordEntry,
  constEntry,
  readOnlyEntry,
  enumNamesEntry,
  multiEnumEntry,
  dynamicFieldEntry,
  anyOptionEntry,
  numberEntry,
  advancedEntry,
];

/**
 * Serializes a value with object keys sorted, so two structurally equal
 * schemas compare equal regardless of the backend's JSON property order.
 * Array order is deliberately significant: ``x-propertyOrder`` and enum
 * ordering can be meaningful, so only key order is canonicalized.
 */
export function stableSerialize(value: unknown): string {
  return (
    JSON.stringify(value, (_key, val) =>
      val && typeof val === 'object' && !Array.isArray(val)
        ? Object.keys(val as Record<string, unknown>)
            .sort()
            // Null-prototype accumulator: a plain object would treat a
            // ``__proto__`` key as a prototype assignment and silently drop
            // it from the output, hiding a genuine schema difference.
            .reduce(
              (acc: Record<string, unknown>, k) => {
                acc[k] = (val as Record<string, unknown>)[k];
                return acc;
              },
              Object.create(null) as Record<string, unknown>,
            )
        : val,
    ) ?? ''
  );
}

/**
 * Removes empty `enum` arrays from schema properties. The JSON Schema spec
 * requires `enum` to have at least one item, and AJV rejects empty arrays.
 * Fields with empty enums are rendered as plain text inputs instead.
 */
export function sanitizeSchema(schema: JsonSchema): JsonSchema {
  if (!schema.properties) return schema;
  const properties: Record<string, JsonSchema> = {};
  for (const [key, prop] of Object.entries(schema.properties)) {
    if (anyOption(prop)) {
      // Discovery values are suggestions, not an AJV restriction on manual names.
      const { enum: suggestions, ...rest } = prop;
      properties[key] = {
        ...rest,
        'x-suggestions': suggestions ?? [],
      } as JsonSchema;
    } else if (
      typeof prop === 'object' &&
      prop !== null &&
      'enum' in prop &&
      Array.isArray(prop.enum) &&
      prop.enum.length === 0
    ) {
      const { enum: _empty, ...rest } = prop;
      properties[key] = rest;
    } else {
      properties[key] = prop as JsonSchema;
    }
  }
  return { ...schema, properties } as JsonSchema;
}

function controlFor(key: string, prop: FieldSchema): UISchemaElement {
  const options: Record<string, unknown> = {};
  const placeholder = exampleOf(prop);
  if (placeholder) options.placeholderText = placeholder;
  // Our renderers add help themselves; this plain-data copy is for the
  // vendor ones (booleans, plain enums, auth choices).
  const tooltip = tooltipOf(prop);
  const formItemProps = showsHelp(prop)
    ? { extra: prop.description }
    : tooltip
      ? { tooltip }
      : undefined;
  return {
    type: 'Control',
    scope: `#/properties/${key}`,
    ...(Object.keys(options).length > 0 ? { options } : {}),
    ...(formItemProps ? { formItemProps } : {}),
  } as UISchemaElement;
}

/** Fields sharing an `x-row` value sit side by side at the first one's position. */
function withRows(
  keys: string[],
  properties: Record<string, FieldSchema>,
): UISchemaElement[] {
  const rows = new Map<string, UISchemaElement[]>();
  const elements: UISchemaElement[] = [];
  for (const key of keys) {
    const control = controlFor(key, properties[key]);
    const row = properties[key]['x-row'];
    if (!row) elements.push(control);
    else if (rows.has(row)) rows.get(row)!.push(control);
    else {
      const rowElements = [control];
      rows.set(row, rowElements);
      elements.push({
        type: 'HorizontalLayout',
        elements: rowElements,
      } as UISchemaElement);
    }
  }
  for (const row of rows.values()) {
    if (row.length < 2) continue;
    // Share the row evenly; the vendor layout defaults to half width each.
    const columns = Math.floor(24 / row.length);
    row.forEach(control =>
      Object.assign(control, { layoutProps: { columns } }),
    );
  }
  return elements.map(element =>
    'elements' in element && (element as Layout).elements.length === 1
      ? (element as Layout).elements[0]
      : element,
  );
}

/**
 * Builds a JSON Forms UI schema from a provider's JSON Schema, in
 * `x-propertyOrder` (or property) order. Provider layout hints:
 * `x-row` places fields side by side, `x-advanced` moves fields into a
 * collapsed "Advanced settings" section at the end, and `x-hidden` fields are
 * not rendered (their stored values stay in the form data). The first
 * `examples` entry becomes the placeholder.
 */
export function buildUiSchema(schema: JsonSchema): UISchemaElement | undefined {
  if (!schema.properties) return undefined;
  const properties = schema.properties as Record<string, FieldSchema>;
  const propertyOrder: string[] =
    ((schema as Record<string, unknown>)['x-propertyOrder'] as string[]) ??
    Object.keys(properties);
  const hiddenFlags = new Set(
    Object.values(schema.properties)
      .filter(prop => !!anyOption(prop))
      .map(prop => pairedFlag(prop, schema)),
  );
  const keys = propertyOrder.filter(
    key =>
      !hiddenFlags.has(key) &&
      typeof properties[key] === 'object' &&
      properties[key] !== null &&
      // A hidden const still has to mount to write its value.
      (!properties[key]['x-hidden'] || 'const' in properties[key]),
  );
  const main = keys.filter(key => !properties[key]['x-advanced']);
  const advanced = keys.filter(key => properties[key]['x-advanced']);

  const elements = withRows(main, properties);
  if (advanced.length > 0) {
    elements.push({
      type: 'Group',
      options: { advanced: true },
      elements: withRows(advanced, properties),
    } as UISchemaElement);
  }
  return { type: 'VerticalLayout', elements } as UISchemaElement;
}

/**
 * Extracts dynamic field dependency mappings from the schema.
 * Returns a map of field name -> list of dependency field names.
 */
export function getDynamicDependencies(
  schema: JsonSchema,
): Record<string, string[]> {
  const deps: Record<string, string[]> = {};
  if (!schema.properties) return deps;
  for (const [key, prop] of Object.entries(schema.properties)) {
    if (
      typeof prop === 'object' &&
      prop !== null &&
      'x-dynamic' in prop &&
      'x-dependsOn' in prop &&
      Array.isArray((prop as Record<string, unknown>)['x-dependsOn'])
    ) {
      deps[key] = (prop as Record<string, unknown>)['x-dependsOn'] as string[];
    }
  }
  return deps;
}

/**
 * Serializes the dependency values for a set of fields into a stable string
 * for comparison, so we only re-fetch when dependency values actually change.
 */
export function serializeDependencyValues(
  dynamicDeps: Record<string, string[]>,
  data: Record<string, unknown>,
): string {
  const allDepKeys = new Set<string>();
  for (const deps of Object.values(dynamicDeps)) {
    for (const dep of deps) {
      allDepKeys.add(dep);
    }
  }
  const snapshot: Record<string, unknown> = {};
  for (const key of [...allDepKeys].sort()) {
    snapshot[key] = data[key];
  }
  return JSON.stringify(snapshot);
}
