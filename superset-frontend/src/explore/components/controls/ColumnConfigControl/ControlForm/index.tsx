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
import {
  Children,
  cloneElement,
  FunctionComponentElement,
  MutableRefObject,
  useMemo,
  useEffect,
  useRef,
} from 'react';
import { JsonObject, JsonValue } from '@superset-ui/core';
import { useTheme } from '@apache-superset/core/theme';
import { Constants } from '@superset-ui/core/components';
import { debounce, DebouncedFunc, omit } from 'lodash-es';
import { ControlFormItemNode } from './ControlFormItem';

export * from './ControlFormItem';

export type ControlFormRowProps = {
  children: ControlFormItemNode | ControlFormItemNode[];
};

export function ControlFormRow({ children }: ControlFormRowProps) {
  const { sizeUnit } = useTheme();
  return (
    <div
      css={{
        display: 'flex',
        flexWrap: 'nowrap',
        marginBottom: sizeUnit,
        maxWidth: '100%',
      }}
    >
      {children}
    </div>
  );
}

type ControlFormRowNode = FunctionComponentElement<ControlFormRowProps>;

/**
 * The pending (not yet written) form values and the debounced writers that
 * flush them. Forms that edit the same value, such as the tabs of a column
 * config popover, must share one store: otherwise a write from one form
 * carries its own stale snapshot of the value and drops the other form's
 * pending edits.
 */
export type ControlFormStore = {
  latestValue: MutableRefObject<JsonObject>;
  latestOnChange: MutableRefObject<(value: JsonObject) => void>;
  /**
   * One debounced writer per field, so a single field's pending write can be
   * cancelled without dropping the timers of the other fields.
   */
  debouncedWrites: Map<string, DebouncedFunc<() => void>>;
};

export function useControlFormStore(
  value: JsonObject | undefined,
  onChange: (value: JsonObject) => void,
): ControlFormStore {
  const latestValue = useRef<JsonObject>(value ?? {});
  const latestOnChange = useRef(onChange);
  const debouncedWrites = useMemo(
    () => new Map<string, DebouncedFunc<() => void>>(),
    [],
  );

  useEffect(() => {
    latestOnChange.current = onChange;
  }, [onChange]);

  useEffect(() => {
    latestValue.current = value ?? {};
    debouncedWrites.forEach(callback => callback.cancel());
  }, [value, debouncedWrites]);

  useEffect(
    () => () => {
      debouncedWrites.forEach(callback => callback.cancel());
    },
    [debouncedWrites],
  );

  return useMemo(
    () => ({ latestValue, latestOnChange, debouncedWrites }),
    [debouncedWrites],
  );
}

export type ControlFormProps = {
  /**
   * Form field values dict.
   */
  value?: JsonObject;
  onChange: (value: JsonObject) => void;
  /**
   * Pending-value store shared with other forms editing the same value
   * (see `useControlFormStore`). The form keeps its own when omitted.
   */
  store?: ControlFormStore;
  children: ControlFormRowNode | ControlFormRowNode[];
};

/**
 * Light weight form for control panel.
 */
export default function ControlForm({
  onChange,
  value,
  store: sharedStore,
  children,
}: ControlFormProps) {
  const theme = useTheme();
  const ownStore = useControlFormStore(value, onChange);
  const { latestValue, latestOnChange, debouncedWrites } =
    sharedStore ?? ownStore;
  const cancelPendingWrites = () =>
    debouncedWrites.forEach(callback => callback.cancel());

  const updatedChildren = Children.map(children, row => {
    if ('children' in row.props) {
      const defaultWidth = Array.isArray(row.props.children)
        ? `${100 / row.props.children.length}%`
        : undefined;
      return cloneElement(row, {
        children: Children.map(row.props.children, item => {
          const {
            name,
            width,
            debounceDelay = Constants.FAST_DEBOUNCE,
            onChange: onItemValueChange,
            onReset: onItemReset,
          } = item.props;
          return cloneElement(item, {
            width: width || defaultWidth,
            value: value?.[name],
            // remove `debounceDelay` from rendered control item props
            // so React DevTools don't throw a `invalid prop` warning.
            debounceDelay: undefined,
            onChange(fieldValue: JsonValue) {
              // call `onChange` on each FormItem
              if (onItemValueChange) {
                onItemValueChange(fieldValue);
              }
              // Merge into pending edits before any debounce timer can fire.
              latestValue.current = {
                ...latestValue.current,
                [name]: fieldValue,
              };
              if (debounceDelay === 0) {
                cancelPendingWrites();
                latestOnChange.current(latestValue.current);
                return;
              }
              let debounced = debouncedWrites.get(name);
              if (!debounced) {
                debounced = debounce(
                  () => latestOnChange.current(latestValue.current),
                  debounceDelay,
                );
                debouncedWrites.set(name, debounced);
              }
              debounced();
            },
            onReset() {
              // Drop this field's pending write so it can't put the key back
              // after the reset, then remove the key from the latest values,
              // which still carry other fields' pending edits. Those edits
              // are written out here too, so their timers are redundant.
              debouncedWrites.get(name)?.cancel();
              latestValue.current = omit(latestValue.current, name);
              cancelPendingWrites();
              latestOnChange.current(latestValue.current);
              if (onItemReset) {
                onItemReset();
              }
            },
          });
        }),
      });
    }
    return row;
  });
  return (
    <div
      css={{
        label: {
          color: theme.colorTextLabel,
          fontSize: theme.fontSizeSM,
        },
      }}
    >
      {updatedChildren}
    </div>
  );
}
