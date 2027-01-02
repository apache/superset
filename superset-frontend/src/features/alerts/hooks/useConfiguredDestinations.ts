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
import { useEffect, useState } from 'react';
import { t } from '@apache-superset/core/translation';
import { SupersetClient } from '@superset-ui/core';

interface ConfiguredDestination {
  key: string;
  label: string;
}

export function useConfiguredDestinations<T extends ConfiguredDestination>(
  endpoint: string,
  value: string,
  getLabel: (destination: T) => string = ({ label }) => label,
) {
  const [destinations, setDestinations] = useState<T[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadFailed, setLoadFailed] = useState(false);

  useEffect(() => {
    let cancelled = false;
    SupersetClient.get({ endpoint })
      .then(({ json }) => {
        if (!cancelled) setDestinations(json.result);
      })
      .catch(() => {
        if (!cancelled) setLoadFailed(true);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [endpoint]);

  const selected = destinations.find(({ key }) => key === value);
  const unavailable = Boolean(value) && !loading && !loadFailed && !selected;
  const options = destinations.map(destination => ({
    value: destination.key,
    label: getLabel(destination),
    disabled: false,
  }));
  if (value && !selected) {
    options.push({
      value,
      label: unavailable ? t('%s (Unavailable)', value) : value,
      disabled: unavailable,
    });
  }

  return { destinations, selected, options, loading, loadFailed, unavailable };
}
