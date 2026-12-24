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
import { useCallback, type ReactNode, type ReactElement } from 'react';
import { t } from '@apache-superset/core/translation';
import {
  Popover,
  FormLabel,
  InfoTooltip,
  Label,
} from '@superset-ui/core/components';
import { decimalToSexagesimal } from 'geolib';

import TextControl from './TextControl';
import ControlHeader from '../ControlHeader';

export interface Viewport {
  longitude: number;
  latitude: number;
  zoom: number;
  bearing: number;
  pitch: number;
}

export const DEFAULT_VIEWPORT: Viewport = {
  longitude: 6.85236157047845,
  latitude: 31.222656842808707,
  zoom: 1,
  bearing: 0,
  pitch: 0,
};

const PARAMS: (keyof Viewport)[] = [
  'longitude',
  'latitude',
  'zoom',
  'bearing',
  'pitch',
];

// WGS 84 bounds, in decimal degrees.
const COORDINATE_BOUNDS: Partial<Record<keyof Viewport, number>> = {
  latitude: 90,
  longitude: 180,
};

const coordinateTooltip = (ctrl: keyof Viewport): string =>
  ctrl === 'latitude'
    ? t(
        'Enter decimal degrees (for example 40.7128), not degrees, minutes and seconds. Latitude ranges from -90 to 90.',
      )
    : t(
        'Enter decimal degrees (for example 40.7128), not degrees, minutes and seconds. Longitude ranges from -180 to 180.',
      );

function clampCoordinate(
  ctrl: keyof Viewport,
  ctrlValue: number | string,
): number | string {
  const bound = COORDINATE_BOUNDS[ctrl];
  const numeric = Number(ctrlValue);
  if (bound === undefined || ctrlValue === '' || !Number.isFinite(numeric)) {
    return ctrlValue;
  }
  if (numeric > bound) return bound;
  if (numeric < -bound) return -bound;
  return ctrlValue;
}

interface ViewportControlProps {
  onChange?: (value: Viewport) => void;
  value?: Viewport;
  default?: Record<string, unknown>;
  name: string;
}

export default function ViewportControl({
  onChange = () => {},
  value = DEFAULT_VIEWPORT,
  name,
  ...restProps
}: ViewportControlProps): ReactElement {
  const handleChange = useCallback(
    (ctrl: keyof Viewport, ctrlValue: number | string): void => {
      onChange({
        ...value,
        [ctrl]: clampCoordinate(ctrl, ctrlValue),
      });
    },
    [onChange, value],
  );

  const renderTextControl = (ctrl: keyof Viewport): ReactNode => {
    const bound = COORDINATE_BOUNDS[ctrl];
    return (
      <div key={ctrl}>
        <FormLabel>
          {ctrl}
          {bound !== undefined && (
            <>
              {' '}
              <InfoTooltip label={ctrl} tooltip={coordinateTooltip(ctrl)} />
            </>
          )}
        </FormLabel>
        <TextControl
          value={value?.[ctrl]}
          onChange={(ctrlValue: number | string) =>
            handleChange(ctrl, ctrlValue)
          }
          isFloat
          ariaLabel={ctrl}
          placeholder={
            bound === undefined
              ? undefined
              : t('Decimal degrees, %s to %s', -bound, bound)
          }
        />
      </div>
    );
  };

  const renderPopover = (): ReactNode => (
    <div id={`filter-popover-${name}`}>
      {PARAMS.map(ctrl => renderTextControl(ctrl))}
    </div>
  );

  const renderLabel = (): string => {
    if (value?.longitude && value?.latitude) {
      return `${decimalToSexagesimal(value.longitude)} | ${decimalToSexagesimal(value.latitude)}`;
    }
    return 'N/A';
  };

  return (
    <div>
      <ControlHeader {...restProps} name={name} />
      <Popover
        trigger="click"
        placement="right"
        content={renderPopover()}
        title={t('Viewport')}
      >
        <Label className="pointer">{renderLabel()}</Label>
      </Popover>
    </div>
  );
}
