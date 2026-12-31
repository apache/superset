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
import { ChangeEvent, useState, useEffect, FC } from 'react';

import rison from 'rison';
import {
  AsyncSelect,
  Button,
  Divider,
  Flex,
  FormLabel,
  Input,
  Modal,
} from '@superset-ui/core/components';
import { t } from '@apache-superset/core/translation';
import { SupersetClient } from '@superset-ui/core';
import { styled, useTheme } from '@apache-superset/core/theme';
import { Tag } from 'src/views/CRUD/types';
import { fetchObjectsByTagIds } from 'src/features/tags/tags';
import { ModalTitleWithIcon } from 'src/components/ModalTitleWithIcon';

const StyledModalBody = styled.div`
  .ant-select-dropdown {
    max-height: ${({ theme }) => theme.sizeUnit * 40}px;
  }
  .tag-input {
    margin-bottom: ${({ theme }) => theme.sizeUnit * 3}px;
  }
`;

export interface TaggableResourceOption {
  label: string;
  value: number;
  key: number;
}

export enum TaggableResources {
  Chart = 'chart',
  Dashboard = 'dashboard',
  SavedQuery = 'query',
}

interface TagModalProps {
  onHide: () => void;
  refreshData: () => void;
  addSuccessToast: (msg: string) => void;
  addDangerToast: (msg: string) => void;
  show: boolean;
  clearOnHide?: boolean;
  editTag?: Tag | null;
}

const TagModal: FC<TagModalProps> = ({
  show,
  onHide,
  editTag,
  refreshData,
  addSuccessToast,
  addDangerToast,
  clearOnHide = false,
}) => {
  const [dashboardsToTag, setDashboardsToTag] = useState<
    TaggableResourceOption[]
  >([]);
  const [chartsToTag, setChartsToTag] = useState<TaggableResourceOption[]>([]);
  const [savedQueriesToTag, setSavedQueriesToTag] = useState<
    TaggableResourceOption[]
  >([]);

  const [tagName, setTagName] = useState<string>('');
  const [description, setDescription] = useState<string>('');
  const [isLoadingObjects, setIsLoadingObjects] = useState<boolean>(false);
  const theme = useTheme();

  const isEditMode = !!editTag;
  // Saving replaces the tagged objects, so wait until they have loaded.
  const disableSave = tagName.trim().length === 0 || isLoadingObjects;

  const clearResources = () => {
    setDashboardsToTag([]);
    setChartsToTag([]);
    setSavedQueriesToTag([]);
  };

  const clearTagForm = () => {
    setTagName('');
    setDescription('');
    setDashboardsToTag([]);
    setChartsToTag([]);
    setSavedQueriesToTag([]);
  };

  const handleHide = () => {
    if (clearOnHide) clearTagForm();
    onHide();
  };

  useEffect(() => {
    // The modal stays mounted while closed: reload on every open, so that
    // cancelled edits are dropped.
    if (!show) return undefined;
    // Set once the form is closed or switches to another tag.
    let isStale = false;
    const resourceMap: { [key: string]: TaggableResourceOption[] } = {
      [TaggableResources.Dashboard]: [],
      [TaggableResources.Chart]: [],
      [TaggableResources.SavedQuery]: [],
    };

    const updateResourceOptions = ({ id, name, type }: Tag) => {
      const resourceOptions = resourceMap[type];
      if (resourceOptions) {
        resourceOptions.push({
          value: id,
          label: name,
          key: id,
        });
      }
    };
    clearResources();
    setIsLoadingObjects(isEditMode);
    if (isEditMode) {
      fetchObjectsByTagIds(
        { tagIds: [editTag.id], types: null },
        (data: Tag[]) => {
          if (isStale) return;
          data.forEach(updateResourceOptions);
          setDashboardsToTag(resourceMap[TaggableResources.Dashboard]);
          setChartsToTag(resourceMap[TaggableResources.Chart]);
          setSavedQueriesToTag(resourceMap[TaggableResources.SavedQuery]);
          setIsLoadingObjects(false);
        },
        (_error: Response) => {
          if (isStale) return;
          addDangerToast(t('Error Fetching Tagged Objects'));
        },
      );
      setTagName(editTag.name);
      setDescription(editTag.description);
    }
    return () => {
      isStale = true;
    };
  }, [show, editTag]);

  const loadData = async (
    search: string,
    page: number,
    pageSize: number,
    columns: string[],
    filterColumn: string,
    orderColumn: string,
    endpoint: string,
  ) => {
    const queryParams = rison.encode_uri({
      columns,
      filters: [
        {
          col: filterColumn,
          opr: 'ct',
          value: search,
        },
      ],
      page,
      page_size: pageSize,
      order_column: orderColumn,
    });

    const { json } = await SupersetClient.get({
      endpoint: `/api/v1/${endpoint}/?q=${queryParams}`,
    });
    const { result, count } = json;

    return {
      data: result.map((item: Record<string, any> & { id: number }) => ({
        value: item.id,
        label: item[filterColumn],
      })),
      totalCount: count,
    };
  };

  const loadCharts = async (search: string, page: number, pageSize: number) =>
    loadData(
      search,
      page,
      pageSize,
      ['id', 'slice_name'],
      'slice_name',
      'slice_name',
      'chart',
    );

  const loadDashboards = async (
    search: string,
    page: number,
    pageSize: number,
  ) =>
    loadData(
      search,
      page,
      pageSize,
      ['id', 'dashboard_title'],
      'dashboard_title',
      'dashboard_title',
      'dashboard',
    );

  const loadQueries = async (search: string, page: number, pageSize: number) =>
    loadData(
      search,
      page,
      pageSize,
      ['id', 'label'],
      'label',
      'label',
      'saved_query',
    );

  const handleOptionChange = (resource: TaggableResources, data: any) => {
    if (resource === TaggableResources.Dashboard) setDashboardsToTag(data);
    else if (resource === TaggableResources.Chart) setChartsToTag(data);
    else if (resource === TaggableResources.SavedQuery)
      setSavedQueriesToTag(data);
  };

  const handleTagNameChange = (ev: ChangeEvent<HTMLInputElement>) =>
    setTagName(ev.target.value);
  const handleDescriptionChange = (ev: ChangeEvent<HTMLInputElement>) =>
    setDescription(ev.target.value);

  const onSave = () => {
    if (disableSave) return;

    const dashboards = dashboardsToTag.map(dash => ['dashboard', dash.value]);
    const charts = chartsToTag.map(chart => ['chart', chart.value]);
    const savedQueries = savedQueriesToTag.map(q => ['query', q.value]);

    if (isEditMode) {
      SupersetClient.put({
        endpoint: `/api/v1/tag/${editTag.id}`,
        jsonPayload: {
          description,
          name: tagName,
          objects_to_tag: [...dashboards, ...charts, ...savedQueries],
        },
      })
        .then(() => {
          refreshData();
          clearTagForm();
          addSuccessToast(t('Tag updated'));
          onHide();
        })
        .catch(err => {
          addDangerToast(err.message || 'Error Updating Tag');
        });
    } else {
      SupersetClient.post({
        endpoint: `/api/v1/tag/`,
        jsonPayload: {
          description,
          name: tagName,
          objects_to_tag: [...dashboards, ...charts, ...savedQueries],
        },
      })
        .then(() => {
          refreshData();
          clearTagForm();
          addSuccessToast(t('Tag created'));
          onHide();
        })
        .catch(err => addDangerToast(err.message || 'Error Creating Tag'));
    }
  };

  return (
    <Modal
      name={isEditMode ? t('Edit Tag') : t('Create Tag')}
      title={
        <ModalTitleWithIcon
          isEditMode={isEditMode}
          title={isEditMode ? t('Edit Tag') : t('Create Tag')}
        />
      }
      onHide={handleHide}
      show={show}
      footer={
        <div>
          <Button
            data-test="modal-save-dashboard-button"
            buttonStyle="secondary"
            onClick={handleHide}
          >
            {t('Cancel')}
          </Button>
          <Button
            data-test="modal-save-dashboard-button"
            buttonStyle="primary"
            disabled={disableSave}
            onClick={onSave}
          >
            {t('Save')}
          </Button>
        </div>
      }
    >
      <StyledModalBody>
        <Flex vertical gap={theme.sizeUnit}>
          <FormLabel htmlFor="tag-name" required>
            {t('Tag name')}
          </FormLabel>
          <Input
            id="tag-name"
            className="tag-input"
            onChange={handleTagNameChange}
            placeholder={t('Name of your tag')}
            required
            value={tagName}
          />
        </Flex>

        <Flex vertical gap={theme.sizeUnit}>
          <FormLabel htmlFor="tag-description">
            {t('Tag description')}
          </FormLabel>
          <Input
            id="tag-description"
            className="tag-input"
            onChange={handleDescriptionChange}
            placeholder={t('Add description of your tag')}
            value={description}
          />
        </Flex>
        <Divider />
        <AsyncSelect
          className="tag-input"
          ariaLabel={t('Select dashboards')}
          mode="multiple"
          name="dashboards"
          // @ts-expect-error
          value={dashboardsToTag}
          options={loadDashboards}
          onChange={value =>
            handleOptionChange(TaggableResources.Dashboard, value)
          }
          getPopupContainer={() => document.body}
          header={<FormLabel>{t('Dashboards')}</FormLabel>}
          allowClear
        />
        <AsyncSelect
          className="tag-input"
          ariaLabel={t('Select charts')}
          mode="multiple"
          name="charts"
          // @ts-expect-error
          value={chartsToTag}
          options={loadCharts}
          onChange={value => handleOptionChange(TaggableResources.Chart, value)}
          getPopupContainer={() => document.body}
          header={<FormLabel>{t('Charts')}</FormLabel>}
          allowClear
        />
        <AsyncSelect
          className="tag-input"
          ariaLabel={t('Select saved queries')}
          mode="multiple"
          name="savedQueries"
          // @ts-expect-error
          value={savedQueriesToTag}
          options={loadQueries}
          onChange={value =>
            handleOptionChange(TaggableResources.SavedQuery, value)
          }
          getPopupContainer={() => document.body}
          header={<FormLabel>{t('Saved queries')}</FormLabel>}
          allowClear
        />
      </StyledModalBody>
    </Modal>
  );
};

export default TagModal;
