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

import { useCallback, useState, ReactElement } from 'react';
import { useDispatch } from 'react-redux';
import type { AppDispatch } from 'src/views/store';
import { setFilterConfiguration } from 'src/dashboard/actions/nativeFilters';
import { saveChartCustomization } from 'src/dashboard/actions/chartCustomizationActions';
import { SaveChangesType } from 'src/dashboard/components/nativeFilters/FiltersConfigModal/types';
import FiltersConfigModal from 'src/dashboard/components/nativeFilters/FiltersConfigModal/FiltersConfigModal';

interface UseFilterConfigModalProps {
  createNewOnOpen?: boolean;
  dashboardId: number;
  initialFilterId?: string;
}

interface UseFilterConfigModalReturn {
  isFilterConfigModalOpen: boolean;
  openFilterConfigModal: () => void;
  closeFilterConfigModal: () => void;
  handleSave: (changes: SaveChangesType) => Promise<void>;
  FilterConfigModalComponent: ReactElement | null;
}

export const useFilterConfigModal = ({
  createNewOnOpen = false,
  dashboardId,
  initialFilterId,
}: UseFilterConfigModalProps): UseFilterConfigModalReturn => {
  const dispatch = useDispatch<AppDispatch>();
  const [isFilterConfigModalOpen, setIsFilterConfigModalOpen] = useState(false);

  const openFilterConfigModal = useCallback(() => {
    setIsFilterConfigModalOpen(true);
  }, []);

  const closeFilterConfigModal = useCallback(() => {
    setIsFilterConfigModalOpen(false);
  }, []);

  const handleSave = useCallback(
    async (changes: SaveChangesType) => {
      if (changes.filterChanges) {
        // Both saves rewrite the same dashboard json_metadata, each from the
        // copy it read when its request started, so they have to run one
        // after the other: overlapping them drops one of the two changes.
        await dispatch(setFilterConfiguration(changes.filterChanges));
      }
      if (changes.customizationChanges) {
        // Await so the delete commits before the modal closes, otherwise a
        // quick "Apply filters" can re-persist the still-present control.
        await dispatch(
          saveChartCustomization(
            changes.customizationChanges.modified,
            changes.customizationChanges.deleted,
            changes.customizationChanges.reordered,
            true,
          ),
        );
      }
      closeFilterConfigModal();
      // A failure propagates to the caller, which keeps the modal open and
      // the unsaved items on screen. Both actions report the error themselves.
    },
    [dispatch, closeFilterConfigModal],
  );

  const FilterConfigModalComponent = isFilterConfigModalOpen ? (
    <FiltersConfigModal
      isOpen={isFilterConfigModalOpen}
      onSave={handleSave}
      onCancel={closeFilterConfigModal}
      key={`filters-for-${dashboardId}`}
      createNewOnOpen={createNewOnOpen}
      initialFilterId={initialFilterId}
    />
  ) : null;

  return {
    isFilterConfigModalOpen,
    openFilterConfigModal,
    closeFilterConfigModal,
    handleSave,
    FilterConfigModalComponent,
  };
};
