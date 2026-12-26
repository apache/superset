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
import { useCallback, useEffect, useRef, useState } from 'react';
import { SupersetClient } from '@superset-ui/core';
import { Resource, ResourceStatus } from 'src/hooks/apiResources/apiResources';
import { CanvasMetadata } from './types';
import { subscribeCanvasChanged } from './subscribeCanvasChanged';

/**
 * Reads a canvas' properties — its title, description, theme and CSS — and
 * keeps them current.
 *
 * These live outside the definition, so a change to them carries no operation
 * the definition's refetch would pick up; this refetches on the canvas'
 * `entity.changed` nudge instead. Whoever made the change is immaterial: a
 * rename through the API, from another tab, or by an agent all reach an open
 * canvas the same way.
 *
 * A refetch keeps the properties already on screen, so the page does not fall
 * back to loading over a change the reader never asked for.
 */
export function useCanvasMetadata(canvasId: number): Resource<CanvasMetadata> {
  const [resource, setResource] = useState<Resource<CanvasMetadata>>({
    status: ResourceStatus.Loading,
    result: null,
    error: null,
  });
  // Requests in the order they were sent, and the newest one answered, so a
  // slower earlier answer cannot overwrite a newer one.
  const sent = useRef(0);
  const answered = useRef(0);

  const load = useCallback(async () => {
    sent.current += 1;
    const request = sent.current;
    try {
      const { json } = await SupersetClient.get({
        endpoint: `/api/v1/canvas/${canvasId}`,
      });
      if (request <= answered.current) return;
      answered.current = request;
      setResource({
        status: ResourceStatus.Complete,
        result: (json as { result: CanvasMetadata }).result,
        error: null,
      });
    } catch (error) {
      if (request <= answered.current) return;
      answered.current = request;
      setResource(previous =>
        // A failed refresh leaves what is on screen; only a failed first read
        // has nothing to show.
        previous.status === ResourceStatus.Complete
          ? previous
          : {
              status: ResourceStatus.Error,
              result: null,
              error: error as Error,
            },
      );
    }
  }, [canvasId]);

  useEffect(() => {
    setResource({
      status: ResourceStatus.Loading,
      result: null,
      error: null,
    });
    load();
  }, [load]);

  useEffect(() => subscribeCanvasChanged(canvasId, load), [canvasId, load]);

  return resource;
}
