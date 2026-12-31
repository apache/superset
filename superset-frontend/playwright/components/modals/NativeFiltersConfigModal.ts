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

import { Locator, Page, expect } from '@playwright/test';
import { TIMEOUT } from '../../utils/constants';
import { Modal } from '../core';

/**
 * Native filters and Display Controls configuration modal.
 */
export class NativeFiltersConfigModal extends Modal {
  private static readonly TEST_IDS = {
    SAVE_BUTTON: 'native-filter-modal-save-button',
    NEW_ITEM_BUTTON: 'new-item-dropdown-button',
    TIME_RANGE_TRIGGER: 'time-range-trigger',
    PARTITIONED_TIME_RANGE_DEFAULT: 'partitioned-dataset-time-range-default',
  } as const;

  private static readonly LABELS = {
    DIALOG: 'Add or edit filters and controls',
  } as const;

  private readonly specificLocator: Locator;

  constructor(page: Page) {
    super(page);
    this.specificLocator = page.getByRole('dialog', {
      name: NativeFiltersConfigModal.LABELS.DIALOG,
      exact: true,
    });
  }

  override get element(): Locator {
    return this.specificLocator;
  }

  /**
   * Adds a new filter through the "New" menu. The new filter is selected,
   * and its dataset defaults to the dashboard's first dataset.
   *
   * The menu opens on hover. Hovered while the modal is still animating in,
   * it opens under a moving trigger and closes again once the pointer leaves,
   * so the hover and click are retried together until the click lands.
   */
  async addFilter(): Promise<void> {
    const trigger = this.element.getByTestId(
      NativeFiltersConfigModal.TEST_IDS.NEW_ITEM_BUTTON,
    );
    const addFilterItem = this.page.getByRole('menuitem', {
      name: 'Add filter',
    });
    await expect(async () => {
      await trigger.hover();
      await addFilterItem.click({ timeout: TIMEOUT.UI_TRANSITION / 2 });
    }).toPass({ timeout: TIMEOUT.FORM_LOAD * 3 });
  }

  /**
   * The selected filter's "Pre-filter available values" checkbox.
   */
  get preFilterCheckbox(): Locator {
    return this.element.getByRole('checkbox', {
      name: /^Pre-filter available values/,
    });
  }

  /**
   * The selected filter's pre-filter time range control. Only rendered while
   * "Pre-filter available values" is checked.
   */
  get preFilterTimeRange(): Locator {
    return this.element.getByTestId(
      NativeFiltersConfigModal.TEST_IDS.TIME_RANGE_TRIGGER,
    );
  }

  /**
   * The notice that a partitioned dataset's new filter starts with a time
   * range.
   */
  get partitionedTimeRangeDefaultNotice(): Locator {
    return this.element.getByTestId(
      NativeFiltersConfigModal.TEST_IDS.PARTITIONED_TIME_RANGE_DEFAULT,
    );
  }

  /**
   * Gets a Display Control row by name.
   * @param name - The Display Control name
   */
  private getDisplayControlRow(name: string): Locator {
    return this.element.getByRole('tab').filter({
      has: this.page.getByText(name, { exact: true }),
    });
  }

  /**
   * Marks a Display Control for removal.
   * @param name - The Display Control name
   */
  async removeDisplayControl(name: string): Promise<void> {
    const controlRow = this.getDisplayControlRow(name);
    await controlRow.hover();
    await controlRow
      .getByRole('button', { name: 'Remove customization' })
      .click();
  }

  /**
   * Gets the marker shown when a Display Control has been removed.
   */
  getRemovedMarker(): Locator {
    return this.element.getByText('(Removed)', { exact: true }).first();
  }

  /**
   * Saves the native filters and Display Controls configuration.
   */
  async clickSave(): Promise<void> {
    await this.element
      .getByTestId(NativeFiltersConfigModal.TEST_IDS.SAVE_BUTTON)
      .click();
  }
}
