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

/**
 * @fileoverview A widget's picture, drawn the way "Download as image" draws
 * a chart. Loaded only when a picture is asked for.
 */

const isTransparent = (color: string) =>
  !color || color === 'transparent' || /rgba\(.*,\s*0\)$/.test(color);

/** The color showing behind the element: its own, or the nearest parent's. */
function backgroundOf(element: Element): string | undefined {
  for (
    let current: Element | null = element;
    current;
    current = current.parentElement
  ) {
    const color = window.getComputedStyle(current).backgroundColor;
    if (!isTransparent(color)) return color;
  }
  return undefined;
}

/** The element as a PNG data URL. */
export async function takePicture(element: Element): Promise<string> {
  const { elementToDataUrl } = await import('src/utils/downloadAsImage');
  return elementToDataUrl(element, {
    format: 'png',
    bgcolor: backgroundOf(element),
  });
}
