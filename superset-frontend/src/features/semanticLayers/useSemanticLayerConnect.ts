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
  useState,
  useEffect,
  useLayoutEffect,
  useCallback,
  useRef,
} from 'react';
import isEqual from 'lodash/isEqual';
import { t } from '@apache-superset/core/translation';
import { SupersetClient, getClientErrorObject } from '@superset-ui/core';
import {
  Actions,
  UPDATE_CORE,
  UPDATE_DATA,
  type JsonSchema,
  type Middleware,
  type UISchemaElement,
} from '@jsonforms/core';
import type { ErrorObject } from 'ajv';
import useOAuth2Completion from 'src/hooks/useOAuth2Completion';
import { navigateOpenedTab, openBlankTab } from 'src/utils/navigationUtils';
import {
  sanitizeSchema,
  buildUiSchema,
  getDynamicDependencies,
  areDependenciesSatisfied,
  serializeDependencyValues,
  SCHEMA_REFRESH_DEBOUNCE_MS,
  SCHEMA_BACKFILL,
} from './jsonFormsHelpers';

import { isRecord } from '../semanticViews/creationResult';
import { providerLabel, type SemanticLayerType } from './providerDisplay';

export type { SemanticLayerType } from './providerDisplay';

/** Picking a provider, entering its details, then the finish step. */
export type SemanticLayerStep = 'type' | 'config' | 'connected';
export type SemanticLayerTypeStatus = 'loading' | 'success' | 'error';
type ValidationMode = 'ValidateAndHide' | 'ValidateAndShow';

/**
 * What the flow shows, whether or not a request is loading: the provider
 * picker, a new layer's form, an existing layer's edit form, or the finish
 * step. Going back from the finish step re-opens the new layer's form.
 */
export type SemanticLayerView = 'picker' | 'create' | 'edit' | 'connected';

export function semanticLayerView(
  step: SemanticLayerStep,
  isEditMode: boolean,
): SemanticLayerView {
  if (step === 'connected') return 'connected';
  if (isEditMode) return 'edit';
  return step === 'config' ? 'create' : 'picker';
}

/** The message a failed save shows in the form. */
export function describeSaveError(
  reason: string | undefined,
  provider: SemanticLayerType | undefined,
  isUpdate: boolean,
): string {
  if (!reason)
    return isUpdate
      ? t('An error occurred while updating the semantic layer')
      : t('An error occurred while creating the semantic layer');
  if (!provider) return reason;
  return t("Couldn't connect to %(name)s: %(reason)s", {
    name: providerLabel(provider),
    reason,
  });
}

const configurationErrorMessage = () =>
  t(
    'Could not refresh metadata. Check the connection details and your permissions.',
  );

interface SemanticLayerAction {
  id: string;
  label: string;
  status: 'required' | 'connected' | 'expired' | 'error';
  required: boolean;
  message?: string | null;
}

export interface SemanticLayerConnectOptions {
  show: boolean;
  /** False skips every request, e.g. while the host connects a database. */
  enabled?: boolean;
  onHide: () => void;
  onCreated?: () => void;
  onUpdated?: () => void;
  addDangerToast: (msg: string) => void;
  addSuccessToast: (msg: string) => void;
  semanticLayerUuid?: string;
  /** Opens directly on this provider's form once the types load. */
  initialType?: string;
}

/**
 * State, requests and handlers of the semantic layer connect flow: picking a
 * type, loading and refreshing its configuration schema, creating, updating
 * or clearing the cache of a layer, and the finish step after a create.
 * Rendering is left to the caller.
 *
 * Callers must render `<JsonForms>` only while `configSchema` is set, passing
 * `formMiddleware`, `handleFormChange`, `validationMode`, `uiSchema` and
 * `formData` to that one instance. Back, the finish step and close clear
 * `configSchema`, and the unmount is what discards notifications queued by
 * the dismissed form.
 *
 * The hook calls `onHide` itself after a successful update of an existing
 * layer or cache clear (a create moves to the finish step instead). `onHide`
 * must set `show` to false or unmount the caller, because the flow's state is
 * reset only on that transition.
 */
export default function useSemanticLayerConnect({
  show,
  enabled = true,
  onHide,
  onCreated,
  onUpdated,
  addDangerToast,
  addSuccessToast,
  semanticLayerUuid,
  initialType,
}: SemanticLayerConnectOptions) {
  const isEditMode = !!semanticLayerUuid;
  // Back from the finish step edits the layer that was just created.
  const [created, setCreated] = useState<{ uuid: string; name: string } | null>(
    null,
  );
  // Back from the finish step re-opens the new layer's form; saving it then
  // updates that layer instead of creating another.
  const isEditingCreated = !isEditMode && !!created;
  const layerUuid = semanticLayerUuid ?? created?.uuid;
  const [step, setStep] = useState<SemanticLayerStep>('type');
  const view = semanticLayerView(step, isEditMode);
  const [name, setName] = useState('');
  const [selectedType, setSelectedType] = useState<string | null>(null);
  const [types, setTypes] = useState<SemanticLayerType[]>([]);
  const [typeStatus, setTypeStatus] =
    useState<SemanticLayerTypeStatus>('loading');
  // A failed save is shown in the form, next to the values that caused it.
  const [saveError, setSaveError] = useState<string | null>(null);
  const lastFormDataRef = useRef<Record<string, unknown> | null>(null);
  const initialTypeHandledRef = useRef(false);
  const typeRequestRef = useRef(0);
  const saveRequestRef = useRef(0);
  const baseGenerationRef = useRef<string | null>(null);
  const onCreatedRef = useRef(onCreated);
  const onUpdatedRef = useRef(onUpdated);
  const addDangerToastRef = useRef(addDangerToast);
  useLayoutEffect(() => {
    onCreatedRef.current = onCreated;
    onUpdatedRef.current = onUpdated;
    addDangerToastRef.current = addDangerToast;
  }, [onCreated, onUpdated, addDangerToast]);
  const [loading, setLoading] = useState(false);
  const [configSchema, setConfigSchema] = useState<JsonSchema | null>(null);
  const [configurationActions, setConfigurationActions] = useState<
    SemanticLayerAction[]
  >([]);
  const [runningActionId, setRunningActionId] = useState<string | null>(null);
  const [uiSchema, setUiSchema] = useState<UISchemaElement | undefined>(
    undefined,
  );
  const [formData, setFormData] = useState<Record<string, unknown>>({});
  const [saving, setSaving] = useState(false);
  const [clearing, setClearing] = useState(false);
  const [savedForm, setSavedForm] = useState<{
    name: string;
    configuration: Record<string, unknown>;
  } | null>(null);
  const clearRequestRef = useRef(0);
  const savedConfiguration = { ...savedForm?.configuration };
  for (const [field, property] of Object.entries(
    configSchema?.properties ?? {},
  )) {
    if (typeof property !== 'object' || property === null) continue;
    const backfilledValue =
      property.const ?? (property.readOnly ? property.default : undefined);
    if (backfilledValue !== undefined)
      savedConfiguration[field] = backfilledValue;
  }
  const configurationDirty =
    !savedForm || !isEqual(formData, savedConfiguration);
  const dirty = !savedForm || name !== savedForm.name || configurationDirty;
  const [hasErrors, setHasErrors] = useState(true);
  const [refreshingSchema, setRefreshingSchema] = useState(false);
  const [validationMode, setValidationMode] =
    useState<ValidationMode>('ValidateAndHide');
  const errorsRef = useRef<ErrorObject[]>([]);
  const debounceTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [oauthTabId, setOauthTabId] = useState<string>();
  const oauthPopupRef = useRef<Window | null>(null);
  const lastDepSnapshotRef = useRef<string>('');
  const dynamicDepsRef = useRef<Record<string, string[]>>({});
  const [formSnapshots] = useState(() => new WeakSet<object>());
  const formSessionRef = useRef(0);
  // Back and close must unmount JsonForms so queued notifications retain
  // the old session's callback and are rejected after the reset.
  const formSession = formSessionRef.current;
  const schemaRequestRef = useRef(0);
  // Tracks the most recent value we auto-populated into the Name field so we
  // can overwrite it when the user switches type — but leave alone anything
  // the user has hand-edited.
  const autoFilledNameRef = useRef<string>('');

  const fetchTypes = useCallback(async () => {
    typeRequestRef.current += 1;
    const request = typeRequestRef.current;
    setTypeStatus('loading');
    try {
      const { json } = await SupersetClient.get({
        endpoint: '/api/v1/semantic_layer/types',
      });
      if (request !== typeRequestRef.current) return;
      const result: unknown = json.result;
      if (
        !Array.isArray(result) ||
        !result.every(
          (type): type is SemanticLayerType =>
            isRecord(type) &&
            typeof type.id === 'string' &&
            typeof type.name === 'string' &&
            (type.short_name == null || typeof type.short_name === 'string') &&
            (type.logo_url == null || typeof type.logo_url === 'string'),
        )
      )
        throw new Error('Invalid semantic layer types');
      setTypes(result);
      setTypeStatus('success');
    } catch {
      if (request !== typeRequestRef.current) return;
      setTypeStatus('error');
      addDangerToastRef.current(
        t('An error occurred while fetching semantic layer types'),
      );
    }
  }, []);

  const applySchema = useCallback((rawSchema: JsonSchema) => {
    const schema = sanitizeSchema(rawSchema);
    setConfigSchema(schema);
    setUiSchema(buildUiSchema(schema));
    dynamicDepsRef.current = getDynamicDependencies(rawSchema);
  }, []);

  const draftRef = useRef<string>();
  const draftQueueRef = useRef<Promise<unknown>>(Promise.resolve());

  const discardDraft = useCallback(() => {
    const identifier = draftRef.current;
    draftRef.current = undefined;
    if (identifier) {
      SupersetClient.delete({
        endpoint: `/api/v1/semantic_layer/drafts/${identifier}`,
      }).catch(() => undefined);
    }
  }, []);

  useEffect(
    () => () => {
      formSessionRef.current += 1;
      discardDraft();
    },
    [discardDraft, semanticLayerUuid],
  );

  const ensureDraft = useCallback(
    (type: string, configuration: Record<string, unknown>): Promise<string> => {
      const session = formSessionRef.current;
      const pending = draftQueueRef.current
        .catch(() => undefined)
        .then(async () => {
          if (session !== formSessionRef.current)
            throw new Error('Dialog closed');
          const identifier = draftRef.current;
          const request = {
            endpoint: identifier
              ? `/api/v1/semantic_layer/drafts/${identifier}`
              : '/api/v1/semantic_layer/drafts',
            jsonPayload: {
              type,
              configuration,
              ...(layerUuid
                ? {
                    semantic_layer_uuid: layerUuid,
                    base_generation: baseGenerationRef.current,
                  }
                : {}),
            },
          };
          const { json } = identifier
            ? await SupersetClient.put(request)
            : await SupersetClient.post(request);
          const draft: unknown = json.result?.uuid;
          if (typeof draft !== 'string')
            throw new Error('Invalid configuration draft');
          if (session !== formSessionRef.current) {
            SupersetClient.delete({
              endpoint: `/api/v1/semantic_layer/drafts/${draft}`,
            }).catch(() => undefined);
            throw new Error('Dialog closed');
          }
          if (layerUuid && !identifier) {
            const baseline: unknown = json.result?.base_generation;
            if (typeof baseline === 'string')
              baseGenerationRef.current = baseline;
          }
          draftRef.current = draft;
          return draft;
        });
      draftQueueRef.current = pending;
      return pending;
    },
    [layerUuid],
  );

  const fetchConfigSchema = useCallback(
    async (type: string, configuration?: Record<string, unknown>) => {
      schemaRequestRef.current += 1;
      const request = schemaRequestRef.current;
      const isInitialFetch = !configuration;
      if (isInitialFetch) setLoading(true);
      else setRefreshingSchema(true);
      try {
        const draft =
          configuration && draftRef.current
            ? await ensureDraft(type, configuration)
            : undefined;
        const { json } = await SupersetClient.post({
          endpoint: '/api/v1/semantic_layer/schema/configuration',
          jsonPayload: {
            type,
            configuration,
            ...(draft
              ? {
                  draft_uuid: draft,
                  base_generation: baseGenerationRef.current,
                }
              : {}),
            ...(layerUuid ? { semantic_layer_uuid: layerUuid } : {}),
          },
        });
        if (request !== schemaRequestRef.current) return;
        applySchema(json.result);
        setConfigurationActions(json.actions ?? []);
        if (json.warning) {
          addDangerToastRef.current(configurationErrorMessage());
        }
        if (isInitialFetch) setStep('config');
      } catch {
        if (request !== schemaRequestRef.current) return;
        addDangerToastRef.current(
          isInitialFetch
            ? t('An error occurred while fetching the configuration schema')
            : configurationErrorMessage(),
        );
      } finally {
        if (request === schemaRequestRef.current) {
          if (isInitialFetch) setLoading(false);
          else setRefreshingSchema(false);
        }
      }
    },
    [applySchema, ensureDraft, layerUuid],
  );

  const fetchExistingLayer = useCallback(
    async (uuid: string) => {
      schemaRequestRef.current += 1;
      const request = schemaRequestRef.current;
      setLoading(true);
      try {
        const { json } = await SupersetClient.get({
          endpoint: `/api/v1/semantic_layer/${uuid}`,
        });
        if (request !== schemaRequestRef.current) return;
        const layer = json.result;
        baseGenerationRef.current = layer.credential_generation ?? null;
        setName(layer.name ?? '');
        setSelectedType(layer.type);
        setFormData(layer.configuration ?? {});
        setSavedForm({
          name: layer.name ?? '',
          configuration: layer.configuration ?? {},
        });
        setHasErrors(false);
        // Providers decide whether the saved configuration can enrich the schema.
        const { json: schemaJson } = await SupersetClient.post({
          endpoint: '/api/v1/semantic_layer/schema/configuration',
          jsonPayload: {
            type: layer.type,
            configuration: layer.configuration,
            semantic_layer_uuid: uuid,
          },
        });
        if (request !== schemaRequestRef.current) return;
        applySchema(schemaJson.result);
        if (schemaJson.warning)
          addDangerToastRef.current(configurationErrorMessage());

        setConfigurationActions(schemaJson.actions ?? []);
        setStep('config');
      } catch {
        if (request !== schemaRequestRef.current) return;
        addDangerToastRef.current(
          t('An error occurred while fetching the semantic layer'),
        );
      } finally {
        if (request === schemaRequestRef.current) setLoading(false);
      }
    },
    [applySchema],
  );

  useEffect(() => {
    if (show && enabled) {
      if (isEditMode && semanticLayerUuid) {
        fetchTypes();
        fetchExistingLayer(semanticLayerUuid);
      } else {
        fetchTypes();
      }
    } else {
      discardDraft();
      formSessionRef.current += 1;
      typeRequestRef.current += 1;
      schemaRequestRef.current += 1;
      setOauthTabId(undefined);
      oauthPopupRef.current = null;
      setCreated(null);
      setSaveError(null);
      lastFormDataRef.current = null;
      // A deep-linked provider opens once per opening of the modal.
      if (!show) initialTypeHandledRef.current = false;
      setStep('type');
      setName('');
      setSelectedType(null);
      setTypes([]);
      setTypeStatus('loading');
      setLoading(false);
      setSaving(false);
      setConfigSchema(null);
      setConfigurationActions([]);
      setRunningActionId(null);
      setUiSchema(undefined);
      setFormData({});
      setSavedForm(null);
      setClearing(false);
      setHasErrors(true);
      setRefreshingSchema(false);
      setValidationMode('ValidateAndHide');
      errorsRef.current = [];
      lastDepSnapshotRef.current = '';
      dynamicDepsRef.current = {};
      autoFilledNameRef.current = '';
      if (debounceTimerRef.current) clearTimeout(debounceTimerRef.current);
    }
  }, [
    show,
    enabled,
    fetchTypes,
    isEditMode,
    semanticLayerUuid,
    fetchExistingLayer,
    discardDraft,
  ]);

  useEffect(
    () => () => {
      typeRequestRef.current += 1;
      saveRequestRef.current += 1;
      clearRequestRef.current += 1;
      schemaRequestRef.current += 1;
      if (debounceTimerRef.current) clearTimeout(debounceTimerRef.current);
    },
    [show, enabled, semanticLayerUuid],
  );

  const handleReloadMetadata = async () => {
    if (!semanticLayerUuid || dirty || saving || clearing || refreshingSchema)
      return;
    clearRequestRef.current += 1;
    const request = clearRequestRef.current;
    setClearing(true);
    try {
      await SupersetClient.post({
        endpoint: `/api/v1/semantic_layer/${semanticLayerUuid}/clear_cache`,
        jsonPayload: {},
      });
      if (request !== clearRequestRef.current) return;
      addSuccessToast(t('Cache cleared; reload to fetch metadata'));
      onHide();
    } catch (error) {
      const clientError = await getClientErrorObject(error);
      if (request === clearRequestRef.current) {
        addDangerToastRef.current(
          clientError.error || t('Unable to clear metadata cache'),
        );
      }
    } finally {
      if (request === clearRequestRef.current) setClearing(false);
    }
  };

  useOAuth2Completion(oauthTabId, () => {
    setOauthTabId(undefined);
    setRunningActionId(null);
    oauthPopupRef.current = null;
    if (selectedType) fetchConfigSchema(selectedType, formData);
  });

  useEffect(() => {
    if (!oauthTabId) return undefined;
    const timer = window.setInterval(() => {
      if (oauthPopupRef.current?.closed) {
        setOauthTabId(undefined);
        setRunningActionId(null);
        oauthPopupRef.current = null;
      }
    }, 500);
    return () => window.clearInterval(timer);
  }, [oauthTabId]);

  const selectType = (typeId: string) => {
    setSelectedType(typeId);
    setSaveError(null);
    // Pre-fill the Name with the provider's name so a user who just wants
    // the defaults doesn't have to invent one. Skip the overwrite once the
    // user has typed something the auto-fill didn't put there.
    const type = types.find(candidate => candidate.id === typeId);
    if (type && (name === '' || name === autoFilledNameRef.current)) {
      const label = providerLabel(type);
      setName(label);
      autoFilledNameRef.current = label;
    }
    fetchConfigSchema(typeId);
  };

  // Once per opening, and only while enabled: a host may disable the hook
  // while another flow is on screen.
  useEffect(() => {
    if (
      !show ||
      !enabled ||
      !initialType ||
      isEditMode ||
      typeStatus !== 'success' ||
      initialTypeHandledRef.current
    )
      return;
    initialTypeHandledRef.current = true;
    if (types.some(type => type.id === initialType)) selectType(initialType);
  });

  /** Unmounts the form so its queued notifications are rejected. */
  const leaveForm = (next: SemanticLayerStep) => {
    discardDraft();
    setOauthTabId(undefined);
    oauthPopupRef.current = null;
    setRunningActionId(null);
    formSessionRef.current += 1;
    // Cancels any pending schema or layer fetch, which can no longer clear
    // its own loading state.
    schemaRequestRef.current += 1;
    setLoading(false);
    setRefreshingSchema(false);
    setStep(next);
    setConfigSchema(null);
    setConfigurationActions([]);
    setUiSchema(undefined);
    setFormData({});
    setValidationMode('ValidateAndHide');
    setSaveError(null);
    errorsRef.current = [];
    lastFormDataRef.current = null;
    lastDepSnapshotRef.current = '';
    dynamicDepsRef.current = {};
    if (debounceTimerRef.current) clearTimeout(debounceTimerRef.current);
  };

  /** Back from the form: to the finish step after a create, else the picker. */
  const handleBack = () => leaveForm(created ? 'connected' : 'type');

  /** Back from the finish step: edit the layer that was just created. */
  const editCreated = () => {
    if (created) fetchExistingLayer(created.uuid);
  };

  /** POSTs a new layer, then shows the finish step. */
  const createLayer = async (request: number, draft?: string) => {
    const { json } = await SupersetClient.post({
      endpoint: '/api/v1/semantic_layer/',
      jsonPayload: {
        name,
        type: selectedType,
        configuration: formData,
        ...(draft ? { draft_uuid: draft } : {}),
      },
    });
    if (draftRef.current === draft) draftRef.current = undefined;
    // The server created the layer even if this dialog was closed. Only
    // the parent may refresh the picker; stale dialog UI remains ignored.
    onCreatedRef.current?.();
    if (request !== saveRequestRef.current) return;
    addSuccessToast(t('Semantic layer created'));
    const uuid =
      isRecord(json) && isRecord(json.result) ? json.result.uuid : undefined;
    if (typeof uuid !== 'string') {
      // Without the new layer's id there is nothing to finish with.
      onHide();
      return;
    }
    setCreated({ uuid, name });
    leaveForm('connected');
  };

  /**
   * PUTs an existing layer. Edit mode closes; re-editing a layer this
   * dialog created returns to its finish step.
   */
  const updateLayer = async (uuid: string, request: number, draft?: string) => {
    await SupersetClient.put({
      endpoint: `/api/v1/semantic_layer/${uuid}`,
      jsonPayload: {
        name,
        ...(configurationDirty
          ? {
              configuration: formData,
              base_generation: baseGenerationRef.current,
            }
          : {}),
        ...(draft
          ? { draft_uuid: draft, base_generation: baseGenerationRef.current }
          : {}),
      },
    });
    if (draftRef.current === draft) draftRef.current = undefined;
    // The parent refreshes even if this dialog was closed meanwhile.
    onUpdatedRef.current?.();
    if (request !== saveRequestRef.current) return;
    if (isEditingCreated) {
      setCreated({ uuid, name });
      leaveForm('connected');
      return;
    }
    addSuccessToast(t('Semantic layer updated'));
    onHide();
  };

  const saveLayer = async () => {
    saveRequestRef.current += 1;
    const request = saveRequestRef.current;
    setSaving(true);
    setSaveError(null);
    try {
      const draft =
        draftRef.current && selectedType
          ? await ensureDraft(selectedType, formData)
          : undefined;
      if (layerUuid) await updateLayer(layerUuid, request, draft);
      else await createLayer(request, draft);
    } catch (error) {
      if (request !== saveRequestRef.current) return;
      const clientError = await getClientErrorObject(error);
      if (request !== saveRequestRef.current) return;
      setSaveError(
        describeSaveError(
          clientError.error,
          types.find(type => type.id === selectedType),
          !!layerUuid,
        ),
      );
    } finally {
      if (request === saveRequestRef.current) setSaving(false);
    }
  };

  const handleConfigurationAction = async (action: SemanticLayerAction) => {
    if (!selectedType) return;
    const popup = openBlankTab();
    if (!popup) {
      addDangerToastRef.current(
        t('Allow popups to connect this semantic layer'),
      );
      return;
    }

    setRunningActionId(action.id);
    try {
      const draft = await ensureDraft(selectedType, formData);
      const { json } = await SupersetClient.post({
        endpoint: `/api/v1/semantic_layer/drafts/${draft}/actions/${encodeURIComponent(action.id)}`,
        jsonPayload: {},
      });
      const redirectUrl = json.result?.redirect_url;
      if (typeof redirectUrl !== 'string') {
        throw new Error(t('The connection action did not return a URL'));
      }
      const tabId = json.result?.tab_id;
      if (typeof tabId !== 'string') {
        throw new Error(t('The connection action did not return a tab ID'));
      }
      oauthPopupRef.current = popup;
      setOauthTabId(tabId);
      navigateOpenedTab(popup, redirectUrl);
    } catch (error) {
      popup.close();
      const clientError = await getClientErrorObject(error);
      addDangerToastRef.current(
        clientError.error ||
          (error instanceof Error
            ? error.message
            : t('An error occurred while starting the connection')),
      );
      setRunningActionId(null);
    }
  };

  const handleSave = () => {
    if (loading || saving || clearing || refreshingSchema) return;
    setValidationMode('ValidateAndShow');
    if ((layerUuid && !configurationDirty) || errorsRef.current.length === 0) {
      saveLayer();
    }
  };

  const changeName = (value: string) => {
    setName(value);
    setSaveError(null);
  };

  const maybeRefreshSchema = useCallback(
    (data: Record<string, unknown>) => {
      if (!selectedType) return;

      const dynamicDeps = dynamicDepsRef.current;
      if (Object.keys(dynamicDeps).length === 0) return;

      // Check if any dynamic field has all dependencies satisfied
      const hasSatisfiedDeps = Object.values(dynamicDeps).some(deps =>
        areDependenciesSatisfied(deps, data, configSchema ?? undefined),
      );
      if (!hasSatisfiedDeps) {
        schemaRequestRef.current += 1;
        if (debounceTimerRef.current) {
          clearTimeout(debounceTimerRef.current);
          debounceTimerRef.current = null;
        }
        setRefreshingSchema(false);
        lastDepSnapshotRef.current = '';
        return;
      }

      // Only re-fetch if dependency values actually changed
      const snapshot = serializeDependencyValues(dynamicDeps, data);
      if (snapshot === lastDepSnapshotRef.current) return;
      lastDepSnapshotRef.current = snapshot;
      // Invalidate in-flight results before the next debounced request starts.
      schemaRequestRef.current += 1;

      // Indicate pending discovery through the debounce window without
      // preventing manual entry while suggestions are unavailable.
      setRefreshingSchema(true);

      if (debounceTimerRef.current) clearTimeout(debounceTimerRef.current);
      debounceTimerRef.current = setTimeout(() => {
        fetchConfigSchema(selectedType, data);
      }, SCHEMA_REFRESH_DEBOUNCE_MS);
    },
    [selectedType, fetchConfigSchema, configSchema],
  );

  const formMiddleware = useCallback<Middleware>(
    (state, action, reduce) => {
      // JSON Forms debounces notifications. An already-seen data object is
      // feedback, not an instruction to replace edits made since it was emitted.
      const update =
        action.type === UPDATE_CORE && formSnapshots.has(action.data)
          ? { ...action, data: state.data }
          : action;
      let next = reduce(state, update);
      // Schema backfills are not user edits and must preserve saved dependents.
      if (action.type === UPDATE_DATA && action.context !== SCHEMA_BACKFILL) {
        // Clear dependencies in the same reduction as the edit, before
        // validation/notification; a delayed host snapshot can be older.
        const cleared: Record<string, unknown> = {};
        for (const [field, deps] of Object.entries(dynamicDepsRef.current)) {
          // Self-deps don't count — a field shouldn't wipe its own value
          // every time the user picks something in it.
          const externalDeps = deps.filter(dep => dep !== field);
          if (externalDeps.length === 0) continue;
          const depsChanged = externalDeps.some(
            dep =>
              JSON.stringify(state.data?.[dep]) !==
              JSON.stringify(next.data?.[dep]),
          );
          if (
            depsChanged &&
            next.data?.[field] !== undefined &&
            next.data[field] !== ''
          ) {
            cleared[field] = undefined;
          }
        }
        if (Object.keys(cleared).length > 0) {
          const data = { ...next.data, ...cleared };
          next = reduce(
            next,
            Actions.update('', () => data),
          );
        }
      }
      if (isRecord(next.data)) formSnapshots.add(next.data);
      return next;
    },
    [formSnapshots],
  );

  const handleFormChange = useCallback(
    ({
      data,
      errors,
    }: {
      data: Record<string, unknown>;
      errors?: ErrorObject[];
    }) => {
      // A notification queued by a dismissed form must not undo its reset.
      if (formSession !== formSessionRef.current) return;
      // A save error describes the values as they were; editing clears it.
      if (lastFormDataRef.current && !isEqual(lastFormDataRef.current, data))
        setSaveError(null);
      lastFormDataRef.current = data;
      setFormData(data);
      errorsRef.current = errors ?? [];
      setHasErrors(errorsRef.current.length > 0);
      maybeRefreshSchema(data);
    },
    [maybeRefreshSchema, formSession],
  );

  return {
    configurationDirty,
    configurationActions,
    runningActionId,
    handleConfigurationAction,
    view,
    created,
    name,
    setName: changeName,
    selectedType,
    selectType,
    types,
    typeStatus,
    fetchTypes,
    saveError,
    editCreated,
    loading,
    saving,
    clearing,
    dirty,
    hasErrors,
    refreshingSchema,
    configSchema,
    uiSchema,
    formData,
    validationMode,
    formMiddleware,
    handleFormChange,
    handleReloadMetadata,
    handleBack,
    handleSave,
  };
}
