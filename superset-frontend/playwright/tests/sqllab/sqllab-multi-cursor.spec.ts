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
 * Multi-cursor typing in the SQL Lab editor (#44371).
 *
 * With several cursors, Ace applies each keystroke once per cursor and emits
 * a change event for every intermediate document. If one of those values
 * reaches the controlled `value` prop, react-ace calls editor.setValue()
 * mid-keystroke and the extra cursors collapse, so the next key lands in one
 * place only. It shows wherever React renders between those change events
 * (the legacy React 17 root in Superset 6.x did); jsdom batches them away, so
 * the check runs in a real browser.
 */

import { Page } from '@playwright/test';
import { test, expect } from '../../helpers/fixtures/testAssets';
import { SqlLabPage } from '../../pages/SqlLabPage';
import { TIMEOUT } from '../../utils/constants';

interface CursorPosition {
  row: number;
  column: number;
}

/**
 * Places a cursor at each of the given positions the way a user does: a
 * click for the first, then Ctrl/Cmd+click (Ace's add-cursor gesture) for
 * the rest.
 */
async function placeCursors(
  page: Page,
  sqlLabPage: SqlLabPage,
  positions: CursorPosition[],
): Promise<void> {
  const elementHandle = await sqlLabPage.editor.element.elementHandle();
  if (!elementHandle) {
    throw new Error('Could not get element handle for ace editor');
  }
  const points = await page.evaluate(
    ({ element, cursors }) => {
      const { ace } = window as unknown as {
        ace: {
          edit(el: Element): {
            renderer: {
              textToScreenCoordinates(
                row: number,
                column: number,
              ): { pageX: number; pageY: number };
              lineHeight: number;
            };
          };
        };
      };
      const { renderer } = ace.edit(element);
      return cursors.map(({ row, column }) => {
        const { pageX, pageY } = renderer.textToScreenCoordinates(row, column);
        return { x: pageX + 1, y: pageY + renderer.lineHeight / 2 };
      });
    },
    { element: elementHandle, cursors: positions },
  );
  const [first, ...rest] = points;
  await page.mouse.click(first.x, first.y);
  for (const { x, y } of rest) {
    await page.keyboard.down('ControlOrMeta');
    await page.mouse.click(x, y);
    await page.keyboard.up('ControlOrMeta');
  }
}

/** Returns the cursor position of every selection range, in document order. */
async function getCursors(
  page: Page,
  sqlLabPage: SqlLabPage,
): Promise<CursorPosition[]> {
  const elementHandle = await sqlLabPage.editor.element.elementHandle();
  if (!elementHandle) {
    throw new Error('Could not get element handle for ace editor');
  }
  return page.evaluate(element => {
    const { ace } = window as unknown as {
      ace: {
        edit(el: Element): {
          selection: {
            getAllRanges(): { end: CursorPosition }[];
          };
        };
      };
    };
    return ace
      .edit(element)
      .selection.getAllRanges()
      .map(({ end }) => ({ row: end.row, column: end.column }))
      .sort((a, b) => a.row - b.row || a.column - b.column);
  }, elementHandle);
}

test('typing with two cursors inserts at both of them', async ({ page }) => {
  test.setTimeout(TIMEOUT.SLOW_TEST);
  const sqlLabPage = new SqlLabPage(page);
  await sqlLabPage.gotoAndReady();

  await sqlLabPage.setQuery('abc\ndef\nghi');
  expect(await sqlLabPage.getQuery()).toBe('abc\ndef\nghi');

  await placeCursors(page, sqlLabPage, [
    { row: 0, column: 3 },
    { row: 1, column: 3 },
  ]);
  await expect
    .poll(() => getCursors(page, sqlLabPage))
    .toEqual([
      { row: 0, column: 3 },
      { row: 1, column: 3 },
    ]);

  // Separate keystrokes: the bug collapsed the cursors after the first key,
  // so the second one landed at one cursor only.
  await page.keyboard.press('X');
  await page.keyboard.press('Y');

  await expect
    .poll(() => sqlLabPage.getQuery(), { timeout: TIMEOUT.UI_TRANSITION })
    .toBe('abcXY\ndefXY\nghi');
  expect(await getCursors(page, sqlLabPage)).toEqual([
    { row: 0, column: 5 },
    { row: 1, column: 5 },
  ]);
});
