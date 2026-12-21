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
import { t } from '@apache-superset/core/translation';
import { getExtensionsRegistry, JsonObject } from '@superset-ui/core';
import { Alert } from '@apache-superset/core/components';
import { styled, SupersetTheme } from '@apache-superset/core/theme';

import {
  FunctionComponent,
  useEffect,
  useRef,
  useState,
  useReducer,
  Reducer,
  useCallback,
  ChangeEvent,
} from 'react';
import { CheckboxChangeEvent } from '@superset-ui/core/components/Checkbox/types';

import { useHistory } from 'react-router-dom';
import { useSelector } from 'react-redux';
import { findPermission } from 'src/utils/findPermission';
import type { UserRoles } from 'src/types/bootstrapTypes';
import { setItem, LocalStorageKeys } from 'src/utils/localStorageHelpers';
import Tabs from '@superset-ui/core/components/Tabs';
import {
  Button,
  Flex,
  Icons,
  LabeledErrorBoundInput as ValidatedInput,
  Modal,
  Select,
  IconButton,
  InfoTooltip,
  Loading,
  Upload,
  type UploadChangeParam,
  type UploadFile,
} from '@superset-ui/core/components';
import withToasts from 'src/components/MessageToasts/withToasts';
import isPrivateKeyField from 'src/components/ImportModal/isPrivateKeyField';
import {
  ImportUnknownFields,
  useImportWarningsToast,
} from 'src/components/ImportModal/ImportUnknownFields';
import {
  testDatabaseConnection,
  useSingleViewResource,
  useAvailableDatabases,
  useDatabaseValidation,
  getDatabaseImages,
  getConnectionAlert,
  useImportResource,
} from 'src/views/CRUD/hooks';
import { FileEncryptedExtraFields } from 'src/views/CRUD/types';
import { useCommonConf } from 'src/features/databases/state';
import { isEmpty, isEqual, pick } from 'lodash-es';
import { OnlyKeyWithType } from 'src/utils/types';
import { ModalTitleWithIcon } from 'src/components/ModalTitleWithIcon';
import {
  DatabaseObject,
  DatabaseForm,
  ConfigurationMethod,
  CatalogObject,
  Engines,
  ExtraJson,
  CustomTextType,
  DatabaseParameters,
} from '../types';
import ExtraOptions from './ExtraOptions';
import {
  getQueryCostWarning,
  getQueryCostWarningError,
} from '../queryCostWarning';
import StoredSecretExpiryAlert from './StoredSecretExpiryAlert';
import { ReplacedTokens, replacedTokens } from './expiry';
import SqlAlchemyForm from './SqlAlchemyForm';
import DatabaseConnectionForm from './DatabaseConnectionForm';
import {
  antDAlertStyles,
  antdWarningAlertStyles,
  StyledAlertMargin,
  antDModalNoPaddingStyles,
  antDModalStyles,
  antDTabsStyles,
  buttonLinkStyles,
  importDbButtonLinkStyles,
  alchemyButtonLinkStyles,
  TabHeader,
  formHelperStyles,
  formStyles,
  StyledAlignment,
  SelectDatabaseStyles,
  infoTooltip,
  StyledFooterButton,
  StyledStickyHeader,
  formScrollableStyles,
  StyledUploadWrapper,
} from './styles';
import ModalHeader, { DOCUMENTATION_LINK } from './ModalHeader';
import SSHTunnelForm from './SSHTunnelForm';
import SSHTunnelSwitch from './SSHTunnelSwitch';
import NetworkAccessNote from './NetworkAccessNote';
import {
  driverMessage,
  normalizeMetadataCacheTimeouts,
  parseDatabaseExtra,
} from './utils';
import useSemanticLayerConnect from '../../semanticLayers/useSemanticLayerConnect';
import semanticLayerSteps from '../../semanticLayers/SemanticLayerSteps';
import SemanticLayerPicker from '../../semanticLayers/SemanticLayerPicker';

const extensionsRegistry = getExtensionsRegistry();

const DEFAULT_EXTRA = JSON.stringify({ allows_virtual_table_explore: true });

const TABS_KEYS = {
  BASIC: 'basic',
  ADVANCED: 'advanced',
};

const TabsStyled = styled(Tabs)`
  .ant-tabs-body {
    width: 100%;
    overflow: inherit;

    & > .ant-tabs-content {
      position: relative;
    }
  }
`;

const ErrorAlertContainer = styled.div`
  ${({ theme }) => `
    margin: ${theme.sizeUnit * 4}px;
  `};
`;

const SSHTunnelContainer = styled.div`
  ${({ theme }) => `
    padding: 0px ${theme.sizeUnit * 4}px;
  `};
`;

interface ConnectionModalProps {
  addDangerToast: (msg: string) => void;
  addSuccessToast: (msg: string) => void;
  onHide: () => void;
  show: boolean;
}

/** Connects a new database, or edits one. */
export interface DatabaseConnectionProps extends ConnectionModalProps {
  kind?: 'database';
  onDatabaseAdd?: (database?: DatabaseObject) => void;
  databaseId: number | undefined; // If included, will go into edit mode
  dbEngine: string | undefined; // if included goto step 2 with engine already set
  initialType?: never;
  semanticLayerUuid?: never;
  onSemanticLayerChange?: never;
  onSemanticLayerConnected?: never;
}

/** Connects a new semantic layer, or edits one. */
export interface SemanticLayerConnectionProps extends ConnectionModalProps {
  kind: 'semantic_layer';
  /** Opens directly on this provider's form. */
  initialType?: string;
  /** Edits this semantic layer instead of connecting a new one. */
  semanticLayerUuid?: string;
  /** A semantic layer was created or updated, even after the modal closed. */
  onSemanticLayerChange?: () => void;
  /**
   * The semantic layer finish step's Finish and "Add semantic views" actions.
   * Without it, Finish closes and "Add semantic views" opens the datasets
   * list with the new semantic view dialog.
   */
  onSemanticLayerConnected?: (layerUuid: string) => void;
  onDatabaseAdd?: never;
  databaseId?: never;
  dbEngine?: never;
}

/**
 * Connects a new database or semantic layer, chosen on one picker. The host
 * says which of the two the user may connect; with only one, the modal
 * behaves like that kind's own modal.
 */
export interface DataConnectionProps extends ConnectionModalProps {
  kind: 'connection';
  canConnectDatabase: boolean;
  canConnectSemanticLayer: boolean;
  onDatabaseAdd?: (database?: DatabaseObject) => void;
  /** Opens directly on this database engine's form. */
  dbEngine?: string;
  /** Opens directly on this semantic layer provider's form. */
  initialType?: string;
  onSemanticLayerChange?: () => void;
  onSemanticLayerConnected?: (layerUuid: string) => void;
  databaseId?: never;
  semanticLayerUuid?: never;
}

export type DatabaseModalProps =
  | DatabaseConnectionProps
  | SemanticLayerConnectionProps
  | DataConnectionProps;

export type ConnectionKind = NonNullable<DatabaseModalProps['kind']>;

export enum ActionType {
  AddTableCatalogSheet,
  ConfigMethodChange,
  DbSelected,
  EditorChange,
  ExtraEditorChange,
  ExtraInputChange,
  EncryptedExtraInputChange,
  ClearEncryptedExtraKey,
  Fetched,
  InputChange,
  ParametersChange,
  QueryChange,
  RemoveTableCatalogSheet,
  Reset,
  TextChange,
  ParametersSSHTunnelChange,
  SetSSHTunnelLoginMethod,
  RemoveSSHTunnelConfig,
}

export enum AuthType {
  Password,
  PrivateKey,
}

interface DBReducerPayloadType {
  target?: string;
  name: string;
  json?: string;
  type?: string;
  checked?: boolean;
  value?: string;
}

export type DBReducerActionType =
  | {
      type:
        | ActionType.ExtraEditorChange
        | ActionType.ExtraInputChange
        | ActionType.ClearEncryptedExtraKey
        | ActionType.TextChange
        | ActionType.QueryChange
        | ActionType.InputChange
        | ActionType.EditorChange
        | ActionType.ParametersChange
        | ActionType.ParametersSSHTunnelChange;
      payload: DBReducerPayloadType;
    }
  | {
      // Nested Secure Extra blocks (e.g. `embedded_credentials`) carry an
      // object rather than a string.
      type: ActionType.EncryptedExtraInputChange;
      payload: Omit<DBReducerPayloadType, 'value'> & {
        value?: string | Record<string, string>;
      };
    }
  | {
      type: ActionType.Fetched;
      isEditMode?: boolean;
      payload: Partial<DatabaseObject>;
    }
  | {
      type: ActionType.DbSelected;
      payload: {
        database_name?: string;
        engine?: string;
        configuration_method: ConfigurationMethod;
        engine_information?: {};
        driver?: string;
        sqlalchemy_uri_placeholder?: string;
      };
    }
  | {
      type:
        | ActionType.Reset
        | ActionType.RemoveSSHTunnelConfig
        | ActionType.AddTableCatalogSheet;
    }
  | {
      type: ActionType.RemoveTableCatalogSheet;
      payload: {
        indexToDelete: number;
      };
    }
  | {
      type: ActionType.ConfigMethodChange;
      payload: {
        database_name?: string;
        engine?: string;
        driver?: string;
        sqlalchemy_uri_placeholder?: string;
        configuration_method: ConfigurationMethod;
      };
    }
  | {
      type: ActionType.SetSSHTunnelLoginMethod;
      payload: {
        login_method: AuthType;
      };
    };

const StyledBtns = styled.div`
  display: flex;
  gap: ${({ theme }) => theme.sizeUnit * 2}px;
  padding: ${({ theme }) => theme.sizeUnit * 4}px;
`;

export function dbReducer(
  state: Partial<DatabaseObject> | null,
  action: DBReducerActionType,
): Partial<DatabaseObject> | null {
  const trimmedState = {
    ...state,
  };
  let query = {};
  // eslint-disable-next-line camelcase
  let query_input = '';
  let parametersCatalog;
  let actionPayloadJson;
  const extraJson: ExtraJson = JSON.parse(trimmedState.extra || '{}');

  switch (action.type) {
    case ActionType.ExtraEditorChange:
      // "extra" payload in state is a string
      try {
        // we don't want to stringify encoded strings twice
        actionPayloadJson = JSON.parse(action.payload.json || '{}');
      } catch {
        actionPayloadJson = action.payload.json;
      }
      return {
        ...trimmedState,
        extra: JSON.stringify({
          ...extraJson,
          [action.payload.name]: actionPayloadJson,
        }),
      };
    case ActionType.EncryptedExtraInputChange: {
      // `masked_encrypted_extra` can arrive as the literal string "null" or
      // malformed JSON from older payloads — defend the parse so a single
      // bad value can't crash the reducer.
      let parsedUnknown: unknown;
      try {
        parsedUnknown = JSON.parse(trimmedState.masked_encrypted_extra || '{}');
      } catch (e) {
        if (!(e instanceof SyntaxError)) throw e;
        parsedUnknown = {};
      }
      const parsed: Record<string, unknown> =
        parsedUnknown &&
        typeof parsedUnknown === 'object' &&
        !Array.isArray(parsedUnknown)
          ? (parsedUnknown as Record<string, unknown>)
          : {};
      // Generic input change: store the value as-is (including empty string).
      // Use `ClearEncryptedExtraKey` if the intent is to remove the key.
      return {
        ...trimmedState,
        masked_encrypted_extra: JSON.stringify({
          ...parsed,
          [action.payload.name]: action.payload.value,
        }),
      };
    }
    case ActionType.ClearEncryptedExtraKey: {
      // Same defensive parse as EncryptedExtraInputChange — see comment above.
      let parsedUnknown: unknown;
      try {
        parsedUnknown = JSON.parse(trimmedState.masked_encrypted_extra || '{}');
      } catch (e) {
        if (!(e instanceof SyntaxError)) throw e;
        parsedUnknown = {};
      }
      const parsed: Record<string, unknown> =
        parsedUnknown &&
        typeof parsedUnknown === 'object' &&
        !Array.isArray(parsedUnknown)
          ? (parsedUnknown as Record<string, unknown>)
          : {};
      // Explicit key removal — used by the gsheets public/private toggle to
      // drop previously stored service_account_info / oauth2_client_info so
      // the save-time merge in this modal doesn't carry them forward.
      delete parsed[action.payload.name as string];
      return {
        ...trimmedState,
        masked_encrypted_extra: JSON.stringify(parsed),
      };
    }
    case ActionType.ExtraInputChange:
      if (
        action.payload.name === 'schema_cache_timeout' ||
        action.payload.name === 'table_cache_timeout'
      ) {
        const timeoutValue =
          action.payload.value === ''
            ? undefined
            : Math.max(0, Number(action.payload.value) || 0);
        return {
          ...trimmedState,
          extra: JSON.stringify({
            ...extraJson,
            metadata_cache_timeout: {
              ...extraJson?.metadata_cache_timeout,
              [action.payload.name]: timeoutValue,
            },
          }),
        };
      }
      if (action.payload.name === 'schemas_allowed_for_file_upload') {
        const value = action.payload.value || '';
        const filteredSchemas = value
          .split(',')
          .map(s => s.trim())
          .filter(s => s.length > 0);

        return {
          ...trimmedState,
          extra: JSON.stringify({
            ...extraJson,
            schemas_allowed_for_file_upload: filteredSchemas,
          }),
        };
      }

      if (action.payload.name === 'http_path') {
        return {
          ...trimmedState,
          extra: JSON.stringify({
            ...extraJson,
            engine_params: {
              connect_args: {
                [action.payload.name]: action.payload.value?.trim(),
              },
            },
          }),
        };
      }
      if (action.payload.name === 'expand_rows') {
        return {
          ...trimmedState,
          extra: JSON.stringify({
            ...extraJson,
            schema_options: {
              ...extraJson?.schema_options,
              [action.payload.name]:
                'checked' in action.payload
                  ? !!action.payload.checked
                  : !!action.payload.value,
            },
          }),
        };
      }
      return {
        ...trimmedState,
        extra: JSON.stringify({
          ...extraJson,
          [action.payload.name]:
            action.payload.type === 'checkbox'
              ? action.payload.checked
              : action.payload.value,
        }),
      };
    case ActionType.InputChange:
      if (action.payload.type === 'checkbox') {
        return {
          ...trimmedState,
          [action.payload.name]: action.payload.checked,
        };
      }
      if (action.payload.name === 'cache_timeout') {
        const val =
          action.payload.value === '' ? NaN : Number(action.payload.value);
        return {
          ...trimmedState,
          cache_timeout: Number.isNaN(val)
            ? undefined
            : String(Math.max(-1, val)),
        };
      }
      return {
        ...trimmedState,
        [action.payload.name]: action.payload.value,
      };
    case ActionType.ParametersChange:
      // catalog params will always have a catalog state for
      // dbs that use a catalog, i.e., gsheets, even if the
      // fields are empty strings
      if (
        action.payload.type?.startsWith('catalog') &&
        trimmedState.catalog !== undefined
      ) {
        // Formatting wrapping google sheets table catalog
        const catalogCopy: CatalogObject[] = [...trimmedState.catalog];
        const idx = action.payload.type?.split('-')[1];
        const catalogToUpdate: CatalogObject =
          catalogCopy[parseInt(idx, 10)] || {};
        if (action.payload.value !== undefined) {
          catalogToUpdate[action.payload.name as keyof CatalogObject] =
            action.payload.value;
        }

        // insert updated catalog to existing state
        catalogCopy.splice(parseInt(idx, 10), 1, catalogToUpdate);

        // format catalog for state
        // eslint-disable-next-line array-callback-return
        parametersCatalog = catalogCopy.reduce<Record<string, string>>(
          (obj, item: CatalogObject) => {
            const catalog = { ...obj };
            catalog[item.name as keyof CatalogObject] = item.value;
            return catalog;
          },
          {},
        );

        return {
          ...trimmedState,
          catalog: catalogCopy,
          parameters: {
            ...trimmedState.parameters,
            catalog: parametersCatalog,
          },
        };
      }
      return {
        ...trimmedState,
        parameters: {
          ...trimmedState.parameters,
          [action.payload.name]: action.payload.value,
        },
      };

    case ActionType.ParametersSSHTunnelChange:
      return {
        ...trimmedState,
        ssh_tunnel: {
          ...trimmedState.ssh_tunnel,
          [action.payload.name]: action.payload.value,
        },
      };
    case ActionType.SetSSHTunnelLoginMethod: {
      // eslint-disable-next-line camelcase
      let ssh_tunnel = {};
      if (trimmedState?.ssh_tunnel) {
        // remove any attributes that are considered sensitive
        // eslint-disable-next-line camelcase
        ssh_tunnel = pick(trimmedState.ssh_tunnel, [
          'id',
          'server_address',
          'server_port',
          'username',
        ]);
      }
      if (action.payload.login_method === AuthType.PrivateKey) {
        return {
          ...trimmedState,
          // eslint-disable-next-line camelcase
          ssh_tunnel: {
            private_key: trimmedState?.ssh_tunnel?.private_key,
            private_key_password:
              trimmedState?.ssh_tunnel?.private_key_password,
            // eslint-disable-next-line camelcase
            ...ssh_tunnel,
          },
        };
      }
      if (action.payload.login_method === AuthType.Password) {
        return {
          ...trimmedState,
          // eslint-disable-next-line camelcase
          ssh_tunnel: {
            password: trimmedState?.ssh_tunnel?.password,
            // eslint-disable-next-line camelcase
            ...ssh_tunnel,
          },
        };
      }
      return {
        ...trimmedState,
      };
    }
    case ActionType.RemoveSSHTunnelConfig:
      return {
        ...trimmedState,
        ssh_tunnel: undefined,
      };
    case ActionType.AddTableCatalogSheet:
      if (trimmedState.catalog !== undefined) {
        return {
          ...trimmedState,
          catalog: [...trimmedState.catalog, { name: '', value: '' }],
        };
      }
      return {
        ...trimmedState,
        catalog: [{ name: '', value: '' }],
      };
    case ActionType.RemoveTableCatalogSheet:
      trimmedState.catalog?.splice(action.payload.indexToDelete, 1);
      return {
        ...trimmedState,
      };
    case ActionType.EditorChange: {
      const edited = {
        ...trimmedState,
        [action.payload.name]: action.payload.json,
      };
      if (
        action.payload.name === 'masked_encrypted_extra' &&
        edited.parameters
      ) {
        // `onSave` copies these typed blocks over Secure Extra, which would undo
        // this later edit of them.
        const {
          embedded_credentials: _typedCredentials,
          oauth2_client_info: _typedClientInfo,
          ...parameters
        } = edited.parameters;
        return { ...edited, parameters };
      }
      return edited;
    }
    case ActionType.QueryChange:
      return {
        ...trimmedState,
        parameters: {
          ...trimmedState.parameters,
          query: Object.fromEntries(new URLSearchParams(action.payload.value)),
        },
        // eslint-disable-next-line camelcase
        query_input: action.payload.value,
      };
    case ActionType.TextChange:
      return {
        ...trimmedState,
        [action.payload.name]: action.payload.value,
      };
    case ActionType.Fetched: {
      const configurationMethod =
        action.isEditMode &&
        action.payload.configuration_method ===
          ConfigurationMethod.DynamicForm &&
        !Object.keys(action.payload.parameters_schema?.properties || {}).length
          ? ConfigurationMethod.SqlalchemyUri
          : action.payload.configuration_method;
      // convert query to a string and store in query_input
      query = action.payload?.parameters?.query || {};
      // eslint-disable-next-line camelcase
      query_input = Object.entries(query)
        .map(([key, value]) => `${key}=${value}`)
        .join('&');

      if (
        action.payload.masked_encrypted_extra &&
        action.payload.configuration_method === ConfigurationMethod.DynamicForm
      ) {
        // "extra" payload from the api is a string
        const extraJsonPayload: ExtraJson = {
          ...JSON.parse((action.payload.extra as string) || '{}'),
        };

        const payloadCatalog = extraJsonPayload.engine_params?.catalog;

        const engineRootCatalog = Object.entries(payloadCatalog || {}).map(
          ([name, value]: string[]) => ({ name, value }),
        );

        return {
          ...action.payload,
          extra: normalizeMetadataCacheTimeouts(action.payload.extra),
          engine: action.payload.backend || trimmedState.engine,
          configuration_method: configurationMethod,
          catalog: engineRootCatalog,
          parameters: {
            ...(action.payload.parameters || trimmedState.parameters),
            catalog: payloadCatalog,
          },
          // eslint-disable-next-line camelcase
          engine_information:
            action.payload.engine_information ||
            trimmedState.engine_information,
          // eslint-disable-next-line camelcase
          query_input,
        };
      }
      return {
        ...action.payload,
        extra: normalizeMetadataCacheTimeouts(action.payload.extra),
        masked_encrypted_extra: action.payload.masked_encrypted_extra || '',
        engine: action.payload.backend || trimmedState.engine,
        configuration_method: configurationMethod,
        parameters: action.payload.parameters || trimmedState.parameters,
        ssh_tunnel: action.payload.ssh_tunnel || trimmedState.ssh_tunnel,
        // eslint-disable-next-line camelcase
        engine_information:
          action.payload.engine_information || trimmedState.engine_information,
        // eslint-disable-next-line camelcase
        query_input,
      };
    }
    case ActionType.DbSelected:
      // set initial state for blank form
      return {
        ...action.payload,
        extra: DEFAULT_EXTRA,
        expose_in_sqllab: true,
      };
    case ActionType.ConfigMethodChange: {
      // Switching connection mode keeps everything already entered so that
      // toggling back and forth does not discard the user's input.
      const nextState = {
        ...trimmedState,
        ...action.payload,
        database_name:
          action.payload.database_name ?? trimmedState.database_name,
        engine: action.payload.engine ?? trimmedState.engine,
      };
      // The dynamic form has no "Secure extra" editor, so a value that is not
      // a JSON object could no longer be corrected there while still being
      // sent for validation, which would reject the connection.
      if (
        action.payload.configuration_method ===
          ConfigurationMethod.DynamicForm &&
        nextState.masked_encrypted_extra
      ) {
        try {
          const parsed = JSON.parse(nextState.masked_encrypted_extra);
          if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
            nextState.masked_encrypted_extra = '';
          }
        } catch (e) {
          if (!(e instanceof SyntaxError)) throw e;
          nextState.masked_encrypted_extra = '';
        }
      }
      return nextState;
    }

    case ActionType.Reset:
    default:
      return null;
  }
}

const DEFAULT_TAB_KEY = TABS_KEYS.BASIC;

// ``error_type``, ``description`` and ``credential_required`` describe a
// failure of the connection as a whole (shown in the form's alert); retrying
// it needs no field change. ``connection_failed`` marks a response with only
// connection failures (no missing or malformed values): its field messages
// (e.g. a wrong password) say what to check, not what blocks a retry, and
// editing any value retires all of them.
const CONNECTION_ERROR_KEYS = [
  'error_type',
  'description',
  'credential_required',
  'connection_failed',
];
const hasBlockingValidationErrors = (errors: JsonObject | null) =>
  !errors?.connection_failed &&
  Object.keys(errors || {}).some(key => !CONNECTION_ERROR_KEYS.includes(key));
const withoutConnectionError = (errors: JsonObject | null) => {
  if (errors?.connection_failed) return null;
  return errors?.error_type
    ? Object.fromEntries(
        Object.entries(errors).filter(
          ([key]) => !CONNECTION_ERROR_KEYS.includes(key),
        ),
      )
    : errors;
};

const DatabaseModal: FunctionComponent<DatabaseModalProps> = props => {
  const {
    addDangerToast,
    addSuccessToast,
    onDatabaseAdd,
    onHide,
    show,
    databaseId,
    dbEngine,
    kind = 'database',
    initialType,
    semanticLayerUuid,
    onSemanticLayerChange,
    onSemanticLayerConnected,
  } = props;
  const offersDatabases =
    props.kind === 'connection' ? props.canConnectDatabase : true;
  const offersSemanticLayers =
    props.kind === 'connection' ? props.canConnectSemanticLayer : false;
  // An untyped host may pass only the layer to edit.
  const isSemanticLayer =
    kind === 'semantic_layer' ||
    !!semanticLayerUuid ||
    (offersSemanticLayers && !offersDatabases);
  // One picker lists both databases and semantic layers.
  const isSharedPicker =
    kind === 'connection' && offersDatabases && offersSemanticLayers;
  const connectsSemanticLayers = isSemanticLayer || isSharedPicker;
  // A database engine opened directly skips the picker until Back. Derived
  // during render, so the first render of an opening already knows it.
  const [leftEngineShortcut, setLeftEngineShortcut] = useState(false);
  useEffect(() => {
    if (!show) setLeftEngineShortcut(false);
  }, [show]);
  const engineShortcut = !!dbEngine && !leftEngineShortcut;
  const [db, setDB] = useReducer<
    Reducer<Partial<DatabaseObject> | null, DBReducerActionType>
  >(dbReducer, null);
  // Database fetch logic
  const {
    state: { resource: dbFetched, error: dbErrors },
    fetchResource,
    createResource,
    updateResource,
    clearError,
  } = useSingleViewResource<DatabaseObject>(
    'database',
    t('database'),
    addDangerToast,
    'connection',
  );

  const databaseRequestGeneration = useRef(0);
  const dbFetchedGeneration = useRef(0);

  /** Bind resource publication and save continuations to the requesting session. */
  const getResponseGuard = () => {
    const generation = databaseRequestGeneration.current;
    return () => {
      const active = show && generation === databaseRequestGeneration.current;
      if (active) dbFetchedGeneration.current = generation;
      return active;
    };
  };

  const [tabKey, setTabKey] = useState<string>(DEFAULT_TAB_KEY);
  const extra = parseDatabaseExtra(db?.extra || '{}');
  const queryCostWarningHasError =
    !extra ||
    !!getQueryCostWarningError(
      getQueryCostWarning(extra),
      db?.engine_information?.query_cost_warning_metric,
      db?.engine_information?.query_warning_supported,
    );
  // Bumped after each successful update, so revealed secret endings reset.
  const [secretsGeneration, setSecretsGeneration] = useState(0);
  // Bumped to ask the Advanced tab to open and scroll to Secure extra. Never
  // reset, so a pane that stays mounted across close and reopen sees each new
  // request; the pending flag keeps a handled or abandoned one from replaying.
  const [secureExtraFocusRequest, setSecureExtraFocusRequest] = useState(0);
  const [secureExtraFocusPending, setSecureExtraFocusPending] = useState(false);
  const onSecureExtraFocused = useCallback(
    () => setSecureExtraFocusPending(false),
    [],
  );
  // Stored tokens the Secure extra editor replaces, for the alert and the note
  // to agree. Invalid JSON mid-paste keeps the database's last reading.
  const editedTokens = replacedTokens(
    dbFetched?.id === db?.id ? dbFetched?.masked_encrypted_extra : undefined,
    db?.masked_encrypted_extra,
    Object.keys(db?.engine_information?.encrypted_extra_expirations ?? {}),
  );
  const [lastEditedTokens, setLastEditedTokens] = useState<{
    id?: number;
    tokens: ReplacedTokens;
  }>({ tokens: {} });
  if (
    editedTokens &&
    (lastEditedTokens.id !== db?.id ||
      !isEqual(editedTokens, lastEditedTokens.tokens))
  ) {
    setLastEditedTokens({ id: db?.id, tokens: editedTokens });
  }
  const replacedSecrets =
    editedTokens ??
    (lastEditedTokens.id === db?.id ? lastEditedTokens.tokens : {});
  const [availableDbs, getAvailableDbs, availableDbsFailed] =
    useAvailableDatabases();
  const [
    validationErrors,
    getValidation,
    setValidationErrors,
    isValidating,
    hasValidated,
    setHasValidated,
  ] = useDatabaseValidation();
  const lastValidatedDbSnapshotRef = useRef<string | null>(null);
  const [hasConnectedDb, setHasConnectedDb] = useState<boolean>(false);
  const [showCTAbtns, setShowCTAbtns] = useState(false);
  const [dbName, setDbName] = useState('');
  const [editNewDb, setEditNewDb] = useState<boolean>(false);
  const [isLoading, setLoading] = useState<boolean>(false);
  const [testInProgress, setTestInProgress] = useState<boolean>(false);
  const [passwords, setPasswords] = useState<Record<string, string>>({});
  const [sshTunnelPasswords, setSSHTunnelPasswords] = useState<
    Record<string, string>
  >({});
  const [sshTunnelPrivateKeys, setSSHTunnelPrivateKeys] = useState<
    Record<string, string>
  >({});
  const [sshTunnelPrivateKeyPasswords, setSSHTunnelPrivateKeyPasswords] =
    useState<Record<string, string>>({});
  const [confirmedOverwrite, setConfirmedOverwrite] = useState<boolean>(false);
  const [ignoreUnknownFields, setIgnoreUnknownFields] =
    useState<boolean>(false);
  const [fileList, setFileList] = useState<UploadFile[]>([]);
  const [importingModal, setImportingModal] = useState<boolean>(false);
  const [importingErrorMessage, setImportingErrorMessage] = useState<string>();
  const [passwordFields, setPasswordFields] = useState<string[]>([]);
  const [sshTunnelPasswordFields, setSSHTunnelPasswordFields] = useState<
    string[]
  >([]);
  const [sshTunnelPrivateKeyFields, setSSHTunnelPrivateKeyFields] = useState<
    string[]
  >([]);
  const [
    sshTunnelPrivateKeyPasswordFields,
    setSSHTunnelPrivateKeyPasswordFields,
  ] = useState<string[]>([]);
  const [encryptedExtraFields, setEncryptedExtraFields] = useState<
    FileEncryptedExtraFields[]
  >([]);
  const [encryptedExtraSecrets, setEncryptedExtraSecrets] = useState<
    Record<string, Record<string, string>>
  >({});
  const [extraExtensionComponentState, setExtraExtensionComponentState] =
    useState<object>({});

  const SSHTunnelSwitchComponent =
    extensionsRegistry.get('ssh_tunnel.form.switch') ?? SSHTunnelSwitch;

  const [useSSHTunneling, setUseSSHTunneling] = useState<boolean | undefined>(
    undefined,
  );

  let dbConfigExtraExtension = extensionsRegistry.get(
    'databaseconnection.extraOption',
  );

  if (dbConfigExtraExtension) {
    // add method for db modal to store data
    dbConfigExtraExtension = {
      ...dbConfigExtraExtension,
      onEdit: componentState => {
        setExtraExtensionComponentState({
          ...extraExtensionComponentState,
          ...componentState,
        });
      },
    };
  }

  const conf = useCommonConf();
  const dbImages = getDatabaseImages();
  const connectionAlert = getConnectionAlert();
  const isEditMode = !!databaseId;
  // Network requirements don't apply to Google Sheets.
  const hasAlert = !!connectionAlert?.DEFAULT && db?.engine !== Engines.GSheet;
  const useSqlAlchemyForm =
    db?.configuration_method === ConfigurationMethod.SqlalchemyUri;
  const useTabLayout = isEditMode || useSqlAlchemyForm;
  const isDynamic = (engine: string | undefined) => {
    // several entries can share an engine (e.g. SQL Server and Azure Synapse
    // are both ``mssql``), so prefer the one matching the selected driver
    const candidates = availableDbs?.databases?.filter(
      (DB: DatabaseObject) => DB.backend === engine || DB.engine === engine,
    );
    const match =
      candidates?.find(
        (DB: DatabaseForm) => DB.default_driver === db?.driver,
      ) || candidates?.[0];
    return match?.parameters !== undefined;
  };
  const showDBError = validationErrors || dbErrors;
  const history = useHistory();
  const userRoles = useSelector<
    { user?: { roles?: UserRoles } },
    UserRoles | undefined
  >(state => state.user?.roles);

  const availableDbModel: DatabaseForm =
    // TODO: we need a centralized engine in one place

    // first try to match both engine and driver
    availableDbs?.databases?.find(
      (available: {
        engine: string | undefined;
        default_driver: string | undefined;
      }) =>
        available.engine === (isEditMode ? db?.backend : db?.engine) &&
        available.default_driver === db?.driver,
    ) ||
    // alternatively try to match only engine
    availableDbs?.databases?.find(
      (available: { engine: string | undefined }) =>
        available.engine === (isEditMode ? db?.backend : db?.engine),
    ) ||
    {};

  // A saved driver's schema can remain usable even when that driver is no longer
  // installed. Do not replace it with another driver's form for the same engine.
  const dbModel: DatabaseForm =
    isEditMode && db?.parameters_schema?.properties
      ? {
          ...availableDbModel,
          parameters: db.parameters_schema as DatabaseForm['parameters'],
        }
      : availableDbModel;

  // Bumped whenever the form's result is reset, so a Test connection response
  // that arrives after an edit or close is ignored.
  const testConnectionRequestRef = useRef(0);
  const handleClearValidationErrors = useCallback(() => {
    testConnectionRequestRef.current += 1;
    setValidationErrors(null);
    setHasValidated(false);
    lastValidatedDbSnapshotRef.current = null;
    clearError();
  }, [setValidationErrors, setHasValidated, clearError]);

  // Test Connection logic
  const testConnection = () => {
    handleClearValidationErrors();
    if (!db?.sqlalchemy_uri) {
      addDangerToast(t('Please enter a SQLAlchemy URI to test'));
      return;
    }

    const connection = {
      sqlalchemy_uri: db?.sqlalchemy_uri || '',
      database_name: db?.database_name?.trim() || undefined,
      impersonate_user: db?.impersonate_user || undefined,
      extra: db?.extra,
      masked_encrypted_extra: db?.masked_encrypted_extra || '',
      server_cert: db?.server_cert || undefined,
      ssh_tunnel:
        !isEmpty(db?.ssh_tunnel) && useSSHTunneling
          ? {
              ...db.ssh_tunnel,
              server_port: Number(db.ssh_tunnel!.server_port),
            }
          : undefined,
    };
    setTestInProgress(true);
    const requestId = testConnectionRequestRef.current;
    const isCurrent = () => requestId === testConnectionRequestRef.current;
    testDatabaseConnection(
      connection,
      (errorMsg: string) => {
        setTestInProgress(false);
        if (!isCurrent()) return;
        // Shown in the form, like a failed Connect, rather than as a toast.
        setValidationErrors({
          error_type: 'GENERIC_DB_ENGINE_ERROR',
          description: errorMsg,
        });
        setHasValidated(false);
      },
      (errorMsg: string) => {
        setTestInProgress(false);
        if (!isCurrent()) return;
        addSuccessToast(errorMsg);
        setHasValidated(true);
      },
    );
  };

  const getPlaceholder = (field: string) => {
    if (field === 'database') {
      return t('e.g. world_population');
    }
    return undefined;
  };

  const removeFile = (removedFile: UploadFile) => {
    setFileList(fileList.filter(file => file.uid !== removedFile.uid));
    return false;
  };

  const onChange = useCallback(
    (
      type: DBReducerActionType['type'],
      payload: CustomTextType | DBReducerPayloadType,
    ) => {
      setDB({ type, payload } as DBReducerActionType);
      // A connection error describes the values as they were; editing clears it.
      clearError();
      testConnectionRequestRef.current += 1;
      setValidationErrors(errors => withoutConnectionError(errors));
    },
    [clearError, setValidationErrors],
  );

  const handleParametersChange = useCallback(
    ({ target }: { target: HTMLInputElement }) => {
      onChange(ActionType.ParametersChange, {
        type: target.type,
        name: target.name,
        checked: target.checked,
        value: target.value,
      });
    },
    [onChange],
  );

  const handleTextChange = useCallback(
    ({ target }: { target: HTMLInputElement }) => {
      onChange(ActionType.TextChange, {
        name: target.name,
        value: target.value,
      });
    },
    [onChange],
  );

  const handleChangeWithValidation = useCallback(
    (
      actionType: ActionType,
      payload: CustomTextType | DBReducerPayloadType,
    ) => {
      onChange(actionType, payload);
      handleClearValidationErrors();
    },
    [onChange, handleClearValidationErrors],
  );

  const getBlurValidation = useCallback(async () => {
    const currentDbSnapshot = JSON.stringify(db);
    if (currentDbSnapshot === lastValidatedDbSnapshotRef.current) {
      return [];
    }
    const result = await getValidation(db);
    // Only cache after a request that produced a usable response. ``null``
    // signals an unexpected/network failure, in which case we leave the
    // snapshot untouched so the next blur retries.
    if (result !== null) {
      lastValidatedDbSnapshotRef.current = currentDbSnapshot;
    }
    return result;
  }, [db, getValidation]);

  const onClose = () => {
    databaseRequestGeneration.current += 1;
    setDB({ type: ActionType.Reset });
    setHasConnectedDb(false);
    handleClearValidationErrors(); // reset validation errors on close
    clearError();
    setEditNewDb(false);
    setFileList([]);
    setImportingModal(false);
    setImportingErrorMessage('');
    setPasswordFields([]);
    setSSHTunnelPasswordFields([]);
    setSSHTunnelPrivateKeyFields([]);
    setSSHTunnelPrivateKeyPasswordFields([]);
    setPasswords({});
    setSSHTunnelPasswords({});
    setSSHTunnelPrivateKeys({});
    setSSHTunnelPrivateKeyPasswords({});
    setEncryptedExtraFields([]);
    setEncryptedExtraSecrets({});
    setConfirmedOverwrite(false);
    setIgnoreUnknownFields(false);
    setUseSSHTunneling(undefined);
    // A request to open Secure extra belongs to this session only.
    setSecureExtraFocusPending(false);
    onHide();
  };

  const semanticLayer = useSemanticLayerConnect({
    show,
    // On the shared picker, semantic layer types load only while it shows.
    enabled: isSemanticLayer || (isSharedPicker && !db && !engineShortcut),
    onHide: onClose,
    onCreated: onSemanticLayerChange,
    onUpdated: onSemanticLayerChange,
    addDangerToast,
    addSuccessToast,
    semanticLayerUuid,
    initialType,
  });
  // Without a host callback, the Datasets list opens the semantic view
  // dialog only for people who can create datasets.
  const canAddViews =
    !!onSemanticLayerConnected ||
    findPermission('can_write', 'Dataset', userRoles);
  const semanticSteps = semanticLayerSteps(semanticLayer, {
    onHide: onClose,
    onAddViews: canAddViews
      ? layerUuid => {
          if (onSemanticLayerConnected) {
            onSemanticLayerConnected(layerUuid);
            return;
          }
          onClose();
          history.push(
            `/tablemodelview/list/?create=semantic_view&semantic_layer=${encodeURIComponent(
              layerUuid,
            )}`,
          );
        }
      : undefined,
    onFinish: onSemanticLayerConnected,
  });
  // A deep link to one provider holds the shared picker until types load,
  // so a database picked meanwhile is not replaced by that provider's form.
  const awaitingInitialType =
    isSharedPicker &&
    !!initialType &&
    !db &&
    !engineShortcut &&
    semanticLayer.typeStatus === 'loading';
  const semanticLayerPicker = (
    <SemanticLayerPicker
      types={semanticLayer.types}
      status={semanticLayer.typeStatus}
      onSelect={semanticLayer.selectType}
      onRetry={semanticLayer.fetchTypes}
    />
  );
  // A failed save is shown on the form, so bring the form into view.
  useEffect(() => {
    if (semanticLayer.saveError) setTabKey(TABS_KEYS.BASIC);
  }, [semanticLayer.saveError]);

  const redirectURL = (url: string) => {
    history.push(url);
  };

  // Database import logic
  const {
    state: {
      alreadyExists,
      passwordsNeeded,
      sshPasswordNeeded,
      sshPrivateKeyNeeded,
      sshPrivateKeyPasswordNeeded,
      encryptedExtraFieldsNeeded,
      unknownFields,
      importWarnings,
      loading: importLoading,
      failed: importErrored,
    },
    importResource,
  } = useImportResource('database', t('database'), msg => {
    setImportingErrorMessage(msg);
  });

  const onSave = async () => {
    const shouldApplyResponse = getResponseGuard();
    let dbConfigExtraExtensionOnSaveError;
    setLoading(true);
    setHasValidated(false);
    // An earlier failed attempt's alert must not stand in for this one's.
    clearError();
    dbConfigExtraExtension
      ?.onSave(extraExtensionComponentState, db)
      .then(({ error }: { error: any }) => {
        if (error) {
          dbConfigExtraExtensionOnSaveError = error;
          addDangerToast(error);
        }
      });

    if (dbConfigExtraExtensionOnSaveError) {
      setLoading(false);
      return;
    }
    // Clone DB object
    const dbToUpdate = { ...db };
    if (dbToUpdate.configuration_method === ConfigurationMethod.DynamicForm) {
      // Validate DB before saving
      if (dbToUpdate?.parameters?.catalog) {
        // need to stringify gsheets catalog to allow it to be serialized
        dbToUpdate.extra = JSON.stringify({
          ...JSON.parse(dbToUpdate.extra || '{}'),
          engine_params: {
            catalog: dbToUpdate.parameters.catalog,
          },
        });
      }

      const errors = await getValidation(dbToUpdate, true);
      if (!shouldApplyResponse()) return;
      // ``getValidation`` returns ``[]`` on success, a field-keyed object
      // for blocking errors (e.g. the duplicate ``database_name`` check),
      // and ``null`` for stale or unexpected responses. During save we
      // cannot proceed without a usable result, so treat ``null`` as
      // blocking too — only ``[]`` is a clean pass. The decision relies on
      // this fresh result alone: the ``validationErrors`` state in this
      // closure may still hold errors from before the user fixed the form.
      const hasReturnedErrors =
        errors === null ||
        (Array.isArray(errors) ? errors.length > 0 : !isEmpty(errors));
      if (hasReturnedErrors) {
        // ``extra`` errors (e.g. an invalid cache timeout) are not rendered
        // anywhere in the form, so surface the server's explanation here.
        const extraError = isEmpty(errors)
          ? undefined
          : (errors as JsonObject).extra;
        // A connection-wide failure shows its reason in the form's alert
        // (on the Basic tab when tabbed). The step-3 finish screen has no
        // alert, so it keeps the toast.
        const alertIsShown = useTabLayout || !hasConnectedDb;
        if ((errors as JsonObject | null)?.error_type && alertIsShown) {
          setTabKey(TABS_KEYS.BASIC);
        } else {
          const reason = (errors as JsonObject | null)?.error_type
            ? (errors as JsonObject).description
            : extraError;
          addDangerToast(
            typeof reason === 'string' && reason
              ? reason
              : t('Connection failed, please check your connection settings.'),
          );
        }
        setLoading(false);
        return;
      }

      // eslint-disable-next-line camelcase
      const parameters_schema = isEditMode
        ? dbToUpdate.parameters_schema?.properties
        : dbModel?.parameters.properties;
      const additionalEncryptedExtra = JSON.parse(
        dbToUpdate.masked_encrypted_extra || '{}',
      );
      // eslint-disable-next-line camelcase
      const paramConfigArray = Object.keys(parameters_schema || {});

      paramConfigArray.forEach(paramConfig => {
        /*
         * Parameters that are annotated with the `x-encrypted-extra` properties should be
         * moved to `masked_encrypted_extra`, so that they are stored encrypted in the
         * backend when the database is created or edited.
         */
        if (
          // eslint-disable-next-line camelcase
          parameters_schema[paramConfig]['x-encrypted-extra'] &&
          dbToUpdate.parameters?.[paramConfig as keyof DatabaseParameters]
        ) {
          if (
            typeof dbToUpdate.parameters?.[
              paramConfig as keyof DatabaseParameters
            ] === 'object'
          ) {
            // add new encrypted extra to masked_encrypted_extra object
            additionalEncryptedExtra[paramConfig] =
              dbToUpdate.parameters?.[paramConfig as keyof DatabaseParameters];
            // The backend expects `masked_encrypted_extra` as a string for historical
            // reasons.
            dbToUpdate.parameters[
              paramConfig as OnlyKeyWithType<DatabaseParameters, string>
            ] = JSON.stringify(
              dbToUpdate.parameters[paramConfig as keyof DatabaseParameters],
            );
          } else {
            additionalEncryptedExtra[paramConfig] = JSON.parse(
              dbToUpdate.parameters?.[
                paramConfig as OnlyKeyWithType<DatabaseParameters, string>
              ] || '{}',
            );
          }
        }
      });
      // cast the new encrypted extra object into a string
      dbToUpdate.masked_encrypted_extra = JSON.stringify(
        additionalEncryptedExtra,
      );
      // this needs to be added by default to gsheets
      if (dbToUpdate.engine === Engines.GSheet) {
        dbToUpdate.impersonate_user = true;
      }
    }

    if (dbToUpdate?.parameters?.catalog) {
      // need to stringify gsheets catalog to allow it to be serialized
      dbToUpdate.extra = JSON.stringify({
        ...JSON.parse(dbToUpdate.extra || '{}'),
        engine_params: {
          catalog: dbToUpdate.parameters.catalog,
        },
      });
    }

    // strictly checking for false as an indication that the toggle got unchecked
    if (useSSHTunneling === false) {
      // remove ssh tunnel
      dbToUpdate.ssh_tunnel = null;
    }

    if (db?.id) {
      const result = await updateResource(
        db.id as number,
        dbToUpdate as DatabaseObject,
        dbToUpdate.configuration_method === ConfigurationMethod.DynamicForm, // onShow toast on SQLA Forms
        true,
        shouldApplyResponse,
      );
      // A completed server write must refresh the parent even after this session ends.
      if (result) onDatabaseAdd?.();
      if (!shouldApplyResponse()) return;
      if (result) {
        setSecretsGeneration(generation => generation + 1);
        dbConfigExtraExtension
          ?.onSave(extraExtensionComponentState, db)
          .then(({ error }: { error: any }) => {
            if (error) {
              dbConfigExtraExtensionOnSaveError = error;
              addDangerToast(error);
            }
          });
        if (dbConfigExtraExtensionOnSaveError) {
          setLoading(false);
          // The modal stays open on what the server now holds, stored
          // secret fields included, as the create flow does on Back.
          fetchResource(db.id as number, getResponseGuard());
          return;
        }
        if (!editNewDb) {
          onClose();
          addSuccessToast(t('Database settings updated'));
        } else {
          fetchResource(db.id as number, getResponseGuard());
        }
      }
    } else if (db) {
      // Create
      const dbId = await createResource(
        dbToUpdate as DatabaseObject,
        dbToUpdate.configuration_method === ConfigurationMethod.DynamicForm, // onShow toast on SQLA Forms
        shouldApplyResponse,
      );
      if (dbId) onDatabaseAdd?.();
      if (!shouldApplyResponse()) return;
      if (dbId) {
        setHasConnectedDb(true);
        dbConfigExtraExtension
          ?.onSave(extraExtensionComponentState, db)
          .then(({ error }: { error: any }) => {
            if (error) {
              dbConfigExtraExtensionOnSaveError = error;
              addDangerToast(error);
            }
          });
        if (dbConfigExtraExtensionOnSaveError) {
          setLoading(false);
          return;
        }

        if (useTabLayout) {
          // tab layout only has one step
          // so it should close immediately on save
          onClose();
          addSuccessToast(t('Database connected'));
        }
      }
    } else {
      // Import - doesn't use db state
      setImportingModal(true);

      if (!(fileList[0].originFileObj instanceof File)) {
        return;
      }

      const dbId = await importResource(
        fileList[0].originFileObj,
        passwords,
        sshTunnelPasswords,
        sshTunnelPrivateKeys,
        sshTunnelPrivateKeyPasswords,
        encryptedExtraSecrets,
        confirmedOverwrite,
        false,
        ignoreUnknownFields,
      );
      if (dbId) {
        if (onDatabaseAdd) onDatabaseAdd();
        onClose();
        addSuccessToast(t('Database connected'));
      }
    }

    setShowCTAbtns(true);
    setEditNewDb(false);
    setLoading(false);
  };

  /** Fetch only into the modal session that requested the database. */
  const fetchDatabase = (id: number) => fetchResource(id, getResponseGuard());

  // Initialize
  const fetchDB = () => {
    if (isEditMode && databaseId) {
      fetchDatabase(databaseId).catch(e =>
        addDangerToast(
          t(
            'Sorry there was an error fetching database information: %s',
            e.message,
          ),
        ),
      );
    }
  };

  // eslint-disable-next-line camelcase
  const setDatabaseModel = (database_name: string) => {
    // eslint-disable-next-line camelcase
    if (database_name === 'Other') {
      // Allow users to connect to DB via legacy SQLA form
      setDB({
        type: ActionType.DbSelected,
        payload: {
          // eslint-disable-next-line camelcase
          database_name,
          configuration_method: ConfigurationMethod.SqlalchemyUri,
          engine: undefined,
          // eslint-disable-next-line camelcase
          engine_information: {
            supports_file_upload: true,
          },
        },
      });
    } else {
      const selectedDbModel = availableDbs?.databases.filter(
        // eslint-disable-next-line camelcase
        (db: DatabaseObject) => db.name === database_name,
      )[0];
      if (!selectedDbModel) return false;
      const {
        engine,
        parameters,
        // eslint-disable-next-line camelcase
        engine_information,
        // eslint-disable-next-line camelcase
        default_driver,
        // eslint-disable-next-line camelcase
        sqlalchemy_uri_placeholder,
      } = selectedDbModel;
      const isDynamic = parameters !== undefined;
      setDB({
        type: ActionType.DbSelected,
        payload: {
          // eslint-disable-next-line camelcase
          database_name,
          engine,
          configuration_method: isDynamic
            ? ConfigurationMethod.DynamicForm
            : ConfigurationMethod.SqlalchemyUri,
          // eslint-disable-next-line camelcase
          engine_information,
          // eslint-disable-next-line camelcase
          driver: default_driver,
          // eslint-disable-next-line camelcase
          sqlalchemy_uri_placeholder,
        },
      });

      if (engine === Engines.GSheet) {
        // only create a catalog if the DB is Google Sheets
        setDB({ type: ActionType.AddTableCatalogSheet });
      }
    }
    return true;
  };

  const renderAddDatabaseAlert = () => {
    const addDatabase = connectionAlert?.ADD_DATABASE;
    return (
      <Alert
        showIcon
        closable={false}
        css={(theme: SupersetTheme) => antDAlertStyles(theme)}
        type="info"
        message={
          addDatabase ? (
            <>
              {addDatabase.message}{' '}
              <a
                href={addDatabase.contact_link}
                target="_blank"
                rel="noopener noreferrer"
              >
                {addDatabase.contact_description_link}
              </a>{' '}
              {addDatabase.description}
            </>
          ) : (
            <>
              {t('Any database with a SQLAlchemy URI can be added.')}{' '}
              <a
                href={DOCUMENTATION_LINK}
                target="_blank"
                rel="noopener noreferrer"
              >
                {t('Learn how to connect a database driver')}
              </a>
            </>
          )
        }
      />
    );
  };

  const databaseOptions = () => [
    ...(availableDbs?.databases || []).map(
      (database: DatabaseForm, index: number) => ({
        value: database.name,
        label: database.name,
        // lets a search for the backend name (e.g. "mssql") find it
        engine: database.engine,
        key: `database-${index}`,
      }),
    ),
    { value: 'Other', label: t('Other'), key: 'Other' },
  ];

  const renderAvailableSelector = () => (
    <div className="available">
      <h4 className="available-label">{t('Or choose from all databases')}</h4>
      <Select
        className="available-select"
        ariaLabel={t('Choose a database')}
        onChange={setDatabaseModel}
        placeholder={t('Choose a database...')}
        options={databaseOptions()}
        optionFilterProps={['label', 'value', 'engine']}
        showSearch
        sortComparator={(a, b) => {
          // Always put "Other" at the end
          if (a.value === 'Other') return 1;
          if (b.value === 'Other') return -1;
          // For all other options, sort alphabetically
          return String(a.label).localeCompare(String(b.label));
        }}
        getPopupContainer={() => document.body}
        dropdownStyle={{ maxHeight: 400, overflow: 'auto' }}
      />
      {renderAddDatabaseAlert()}
    </div>
  );

  const renderPreferredSelector = () => (
    <div className="preferred">
      {availableDbs?.databases
        ?.filter((db: DatabaseForm) => db.preferred)
        .map((database: DatabaseForm) => (
          <IconButton
            className="preferred-item"
            onClick={() => setDatabaseModel(database.name)}
            buttonText={database.name}
            icon={dbImages?.[database.engine] || ''}
            key={`${database.name}`}
          />
        ))}
    </div>
  );

  const handleBackButtonOnFinish = () => {
    if (dbFetched) {
      fetchDatabase(dbFetched.id as number);
    }
    setShowCTAbtns(false);
    setEditNewDb(true);
  };

  const handleBackButtonOnConnect = () => {
    databaseRequestGeneration.current += 1;
    // An abandoned save cannot reach its own loading-state reset.
    setLoading(false);
    handleClearValidationErrors();
    if (editNewDb) setHasConnectedDb(false);
    if (importingModal) setImportingModal(false);
    if (importErrored) {
      setImportingModal(false);
      setImportingErrorMessage('');
      setPasswordFields([]);
      setSSHTunnelPasswordFields([]);
      setSSHTunnelPrivateKeyFields([]);
      setSSHTunnelPrivateKeyPasswordFields([]);
      setEncryptedExtraFields([]);
      setPasswords({});
      setSSHTunnelPasswords({});
      setSSHTunnelPrivateKeys({});
      setSSHTunnelPrivateKeyPasswords({});
      setEncryptedExtraSecrets({});
    }
    setDB({ type: ActionType.Reset });
    setFileList([]);
    setLeftEngineShortcut(true);
  };

  const handleDisableOnImport = () => {
    // Check if any encrypted extra field is missing a secret
    const hasEmptyEncryptedExtraSecrets = encryptedExtraFields.some(
      ({ fileName, fields }) =>
        fields.some(field => !encryptedExtraSecrets[fileName]?.[field.path]),
    );

    if (
      importLoading ||
      (alreadyExists.length && !confirmedOverwrite) ||
      (unknownFields.length && !ignoreUnknownFields) ||
      (passwordsNeeded.length && JSON.stringify(passwords) === '{}') ||
      (sshPasswordNeeded.length &&
        JSON.stringify(sshTunnelPasswords) === '{}') ||
      (sshPrivateKeyNeeded.length &&
        JSON.stringify(sshTunnelPrivateKeys) === '{}') ||
      (sshPrivateKeyPasswordNeeded.length &&
        JSON.stringify(sshTunnelPrivateKeyPasswords) === '{}') ||
      (encryptedExtraFields.length && hasEmptyEncryptedExtraSecrets)
    )
      return true;
    return false;
  };

  const renderModalFooter = () => {
    if (db) {
      // if db show back + connect
      if (!hasConnectedDb || editNewDb) {
        return (
          <>
            <StyledFooterButton
              key="back"
              onClick={handleBackButtonOnConnect}
              buttonStyle="secondary"
            >
              {t('Back')}
            </StyledFooterButton>
            <StyledFooterButton
              data-test="btn-submit-connection"
              key="submit"
              buttonStyle="primary"
              onClick={onSave}
              loading={isLoading}
              disabled={
                !!(
                  !hasValidated ||
                  isValidating ||
                  queryCostWarningHasError ||
                  hasBlockingValidationErrors(validationErrors)
                )
              }
            >
              {t('Connect')}
            </StyledFooterButton>
          </>
        );
      }

      return (
        <>
          <StyledFooterButton
            key="back"
            onClick={handleBackButtonOnFinish}
            buttonStyle="secondary"
          >
            {t('Back')}
          </StyledFooterButton>
          <StyledFooterButton
            key="submit"
            buttonStyle="primary"
            onClick={onSave}
            data-test="modal-confirm-button"
            disabled={queryCostWarningHasError}
            loading={isLoading}
          >
            {t('Finish')}
          </StyledFooterButton>
        </>
      );
    }

    // Import doesn't use db state, so footer will not render in the if statement above
    if (importingModal) {
      return (
        <>
          <StyledFooterButton
            key="back"
            onClick={handleBackButtonOnConnect}
            buttonStyle="secondary"
          >
            {t('Back')}
          </StyledFooterButton>
          <StyledFooterButton
            key="submit"
            buttonStyle="primary"
            onClick={onSave}
            disabled={handleDisableOnImport()}
            loading={isLoading}
          >
            {t('Connect')}
          </StyledFooterButton>
        </>
      );
    }

    return (
      <StyledFooterButton
        key="cancel"
        onClick={onClose}
        buttonStyle="secondary"
      >
        {t('Cancel')}
      </StyledFooterButton>
    );
  };

  const renderEditModalFooter = (db: Partial<DatabaseObject> | null) => (
    <>
      <StyledFooterButton key="close" onClick={onClose} buttonStyle="secondary">
        {t('Close')}
      </StyledFooterButton>
      <StyledFooterButton
        key="submit"
        buttonStyle="primary"
        onClick={onSave}
        disabled={db?.is_managed_externally || queryCostWarningHasError}
        loading={isLoading}
        tooltip={
          db?.is_managed_externally
            ? t(
                "This database is managed externally, and can't be edited in Superset",
              )
            : queryCostWarningHasError
              ? t('Fix the query cost warning settings in Advanced.')
              : ''
        }
      >
        {t('Save')}
      </StyledFooterButton>
    </>
  );

  const firstUpdate = useRef(true); // Captures first render
  // Only runs when importing files don't need user input
  useEffect(() => {
    // Will not run on first render
    if (firstUpdate.current) {
      firstUpdate.current = false;
      return;
    }

    if (
      !importLoading &&
      !alreadyExists.length &&
      !unknownFields.length &&
      !passwordsNeeded.length &&
      !sshPasswordNeeded.length &&
      !sshPrivateKeyNeeded.length &&
      !sshPrivateKeyPasswordNeeded.length &&
      !encryptedExtraFieldsNeeded.length &&
      !isLoading && // This prevents a double toast for non-related imports
      !importErrored // This prevents a success toast on error
    ) {
      onClose();
      addSuccessToast(t('Database connected'));
    }
  }, [
    alreadyExists,
    unknownFields,
    passwordsNeeded,
    importLoading,
    importErrored,
    sshPasswordNeeded,
    sshPrivateKeyNeeded,
    sshPrivateKeyPasswordNeeded,
    encryptedExtraFieldsNeeded,
  ]);

  useEffect(() => {
    if (show) {
      setTabKey(DEFAULT_TAB_KEY);
    }
    // Connecting a semantic layer never lists database engines.
    if (show && !isSemanticLayer) {
      setLoading(true);
      getAvailableDbs();
    }
    if (databaseId && show) {
      fetchDB();
    }
    return () => {
      // Closing or switching targets invalidates outstanding connection requests.
      databaseRequestGeneration.current += 1;
    };
  }, [show, databaseId, isSemanticLayer]);

  useEffect(() => {
    if (
      show &&
      dbFetched &&
      dbFetchedGeneration.current === databaseRequestGeneration.current &&
      (!databaseId || dbFetched.id === databaseId)
    ) {
      // Never replace unreadable saved settings with an empty object on save.
      if (dbFetched.extra && !parseDatabaseExtra(dbFetched.extra)) {
        addDangerToast(t('Invalid JSON configuration'));
        onClose();
        return;
      }
      setDB({
        type: ActionType.Fetched,
        isEditMode,
        payload: dbFetched,
      });
      // keep a copy of the name separate for display purposes
      // because it shouldn't change when the form is updated
      setDbName(dbFetched.database_name);
    }
    // Apply resource changes only while open, including multi-step creates.
    // Opening the modal must not reapply a cached record after onClose resets it.
  }, [dbFetched]);

  useEffect(() => {
    if (isLoading) {
      setLoading(false);
    }

    // Set the model passed in props; an engine that isn't available leaves
    // the shortcut so the picker loads normally.
    if (availableDbs && engineShortcut && !setDatabaseModel(dbEngine)) {
      setLeftEngineShortcut(true);
    }
  }, [availableDbs]);

  // Bring the connection alert into view each time a failure is reported,
  // once its tab is showing: saving from Advanced switches to Basic, where the
  // alert may already be rendered, or sit below the visible part of a long
  // form. The next frame lets the tab pane finish showing (it animates in).
  // Switching tabs by hand later leaves the scroll position alone.
  const errorAlertRef = useRef<HTMLDivElement>(null);
  const revealRequested = useRef(false);
  useEffect(() => {
    revealRequested.current = true;
  }, [validationErrors, dbErrors]);
  useEffect(() => {
    if (!revealRequested.current) return undefined;
    if (useTabLayout && tabKey !== TABS_KEYS.BASIC) return undefined;
    const frame = requestAnimationFrame(() => {
      revealRequested.current = false;
      errorAlertRef.current?.scrollIntoView?.({ block: 'nearest' });
    });
    return () => cancelAnimationFrame(frame);
  }, [validationErrors, dbErrors, tabKey, useTabLayout]);

  // This forces the modal to scroll until the importing filename is in view
  useEffect(() => {
    if (importingModal) {
      document
        ?.getElementsByClassName('ant-upload-list-item-name')[0]
        ?.scrollIntoView();
    }
  }, [importingModal]);

  useEffect(() => {
    setPasswordFields([...passwordsNeeded]);
  }, [passwordsNeeded]);

  useEffect(() => {
    setSSHTunnelPasswordFields([...sshPasswordNeeded]);
  }, [sshPasswordNeeded]);

  useEffect(() => {
    setSSHTunnelPrivateKeyFields([...sshPrivateKeyNeeded]);
  }, [sshPrivateKeyNeeded]);

  useEffect(() => {
    setSSHTunnelPrivateKeyPasswordFields([...sshPrivateKeyPasswordNeeded]);
  }, [sshPrivateKeyPasswordNeeded]);

  useEffect(() => {
    setEncryptedExtraFields([...encryptedExtraFieldsNeeded]);
  }, [encryptedExtraFieldsNeeded]);

  useImportWarningsToast(importWarnings);

  useEffect(() => {
    if (db?.parameters?.ssh !== undefined) {
      setUseSSHTunneling(db.parameters.ssh);
    }
  }, [db?.parameters?.ssh]);

  const onDbImport = async (info: UploadChangeParam) => {
    setImportingErrorMessage('');
    setPasswordFields([]);
    setSSHTunnelPasswordFields([]);
    setSSHTunnelPrivateKeyFields([]);
    setSSHTunnelPrivateKeyPasswordFields([]);
    setEncryptedExtraFields([]);
    setPasswords({});
    setSSHTunnelPasswords({});
    setSSHTunnelPrivateKeys({});
    setSSHTunnelPrivateKeyPasswords({});
    setEncryptedExtraSecrets({});
    setIgnoreUnknownFields(false);
    setImportingModal(true);
    setFileList([
      {
        ...info.file,
        status: 'done',
      },
    ]);

    if (!(info.file.originFileObj instanceof File)) return;
    const dbId = await importResource(
      info.file.originFileObj,
      passwords,
      sshTunnelPasswords,
      sshTunnelPrivateKeys,
      sshTunnelPrivateKeyPasswords,
      encryptedExtraSecrets,
      confirmedOverwrite,
    );
    if (dbId) onDatabaseAdd?.();
  };

  const passwordNeededField = () => {
    if (
      !passwordFields.length &&
      !sshTunnelPasswordFields.length &&
      !sshTunnelPrivateKeyFields.length &&
      !sshTunnelPrivateKeyPasswordFields.length
    )
      return null;

    const files = [
      ...new Set([
        ...passwordFields,
        ...sshTunnelPasswordFields,
        ...sshTunnelPrivateKeyFields,
        ...sshTunnelPrivateKeyPasswordFields,
      ]),
    ];

    return files.map(database => (
      <>
        <StyledAlertMargin>
          <Alert
            closable={false}
            css={(theme: SupersetTheme) => antDAlertStyles(theme)}
            type="info"
            showIcon
            message={t('Enter the database passwords to import them.')}
          />
        </StyledAlertMargin>
        {passwordFields?.indexOf(database) >= 0 && (
          <ValidatedInput
            id="password_needed"
            name="password_needed"
            required
            value={passwords[database]}
            onChange={(event: ChangeEvent<HTMLInputElement>) =>
              setPasswords({ ...passwords, [database]: event.target.value })
            }
            isValidating={isValidating}
            validationMethods={{ onBlur: () => {} }}
            errorMessage={validationErrors?.password_needed}
            label={t('%s PASSWORD', database.slice(10))}
            css={formScrollableStyles}
          />
        )}
        {sshTunnelPasswordFields?.indexOf(database) >= 0 && (
          <ValidatedInput
            isValidating={isValidating}
            id="ssh_tunnel_password_needed"
            name="ssh_tunnel_password_needed"
            required
            value={sshTunnelPasswords[database]}
            onChange={(event: ChangeEvent<HTMLInputElement>) =>
              setSSHTunnelPasswords({
                ...sshTunnelPasswords,
                [database]: event.target.value,
              })
            }
            validationMethods={{ onBlur: () => {} }}
            errorMessage={validationErrors?.ssh_tunnel_password_needed}
            label={t('%s SSH TUNNEL PASSWORD', database.slice(10))}
            css={formScrollableStyles}
          />
        )}
        {sshTunnelPrivateKeyFields?.indexOf(database) >= 0 && (
          <ValidatedInput
            id="ssh_tunnel_private_key_needed"
            name="ssh_tunnel_private_key_needed"
            isValidating={isValidating}
            required
            value={sshTunnelPrivateKeys[database]}
            onChange={(event: ChangeEvent<HTMLInputElement>) =>
              setSSHTunnelPrivateKeys({
                ...sshTunnelPrivateKeys,
                [database]: event.target.value,
              })
            }
            validationMethods={{ onBlur: () => {} }}
            errorMessage={validationErrors?.ssh_tunnel_private_key_needed}
            label={t('%s SSH TUNNEL PRIVATE KEY', database.slice(10))}
            css={formScrollableStyles}
          />
        )}
        {sshTunnelPrivateKeyPasswordFields?.indexOf(database) >= 0 && (
          <ValidatedInput
            id="ssh_tunnel_private_key_password_needed"
            name="ssh_tunnel_private_key_password_needed"
            isValidating={isValidating}
            required
            value={sshTunnelPrivateKeyPasswords[database]}
            onChange={(event: ChangeEvent<HTMLInputElement>) =>
              setSSHTunnelPrivateKeyPasswords({
                ...sshTunnelPrivateKeyPasswords,
                [database]: event.target.value,
              })
            }
            validationMethods={{ onBlur: () => {} }}
            errorMessage={
              validationErrors?.ssh_tunnel_private_key_password_needed
            }
            label={t('%s SSH TUNNEL PRIVATE KEY PASSWORD', database.slice(10))}
            css={formScrollableStyles}
          />
        )}
      </>
    ));
  };

  const encryptedExtraNeededField = () => {
    if (!encryptedExtraFields.length) return null;

    return encryptedExtraFields.map(({ fileName, fields }) => (
      <div key={fileName}>
        <StyledAlertMargin>
          <Alert
            closable={false}
            css={(theme: SupersetTheme) => antDAlertStyles(theme)}
            type="info"
            showIcon
            message={t(
              'Enter the values that were masked on export to import this database.',
            )}
          />
        </StyledAlertMargin>
        {fields.map(field => (
          <ValidatedInput
            key={`${fileName}-${field.path}`}
            id={`encrypted_extra_${field.path}`}
            name={`encrypted_extra_${field.path}`}
            required
            visibilityToggle={!isPrivateKeyField(field.path)}
            renderAsTextArea={isPrivateKeyField(field.path)}
            value={encryptedExtraSecrets[fileName]?.[field.path] || ''}
            onChange={(event: ChangeEvent<HTMLInputElement>) =>
              setEncryptedExtraSecrets({
                ...encryptedExtraSecrets,
                [fileName]: {
                  ...encryptedExtraSecrets[fileName],
                  [field.path]: event.target.value,
                },
              })
            }
            isValidating={isValidating}
            validationMethods={{ onBlur: () => {} }}
            label={t('%s %s', fileName.slice(10), field.label)}
            css={formScrollableStyles}
          />
        ))}
      </div>
    ));
  };

  const importingErrorAlert = () => {
    if (!importingErrorMessage) return null;

    return (
      <StyledAlertMargin>
        <Alert
          type="error"
          role="alert"
          showIcon
          closable={false}
          message={importingErrorMessage}
        />
      </StyledAlertMargin>
    );
  };

  const confirmOverwrite = (event: ChangeEvent<HTMLInputElement>) => {
    const targetValue = (event.currentTarget?.value as string) ?? '';
    setConfirmedOverwrite(targetValue.toUpperCase() === t('OVERWRITE'));
  };

  const unknownFieldsField = () => {
    if (!unknownFields.length) return null;

    return (
      <StyledAlertMargin>
        <ImportUnknownFields
          unknownFields={unknownFields}
          ignoreUnknownFields={ignoreUnknownFields}
          onIgnoreUnknownFieldsChange={setIgnoreUnknownFields}
        />
      </StyledAlertMargin>
    );
  };

  const confirmOverwriteField = () => {
    if (!alreadyExists.length) return null;

    return (
      <>
        <StyledAlertMargin>
          <Alert
            closable={false}
            css={(theme: SupersetTheme) => antdWarningAlertStyles(theme)}
            type="warning"
            showIcon
            message={t(
              'These databases already exist. Overwriting them may lose some of your work.',
            )}
          />
        </StyledAlertMargin>
        <ValidatedInput
          id="confirm_overwrite"
          name="confirm_overwrite"
          isValidating={isValidating}
          required
          validationMethods={{ onBlur: () => {} }}
          errorMessage={validationErrors?.confirm_overwrite}
          label={t('Type "%s" to confirm', t('OVERWRITE'))}
          onChange={confirmOverwrite}
          css={formScrollableStyles}
        />
      </>
    );
  };

  const tabChange = (key: string) => setTabKey(key);

  const goToSecureExtra = () => {
    setTabKey(TABS_KEYS.ADVANCED);
    setSecureExtraFocusRequest(request => request + 1);
    setSecureExtraFocusPending(true);
  };

  // eslint-disable-next-line consistent-return
  const errorAlert = () => {
    let alertErrors: string[] = [];
    if (!isEmpty(dbErrors)) {
      alertErrors =
        typeof dbErrors === 'object'
          ? Object.values(dbErrors)
          : typeof dbErrors === 'string'
            ? [dbErrors]
            : [];
    } else if (validationErrors?.error_type) {
      alertErrors = [
        validationErrors?.description || validationErrors?.message,
      ];
    }
    if (alertErrors.length) {
      const name = dbModel.name || db?.database_name;
      const rawReason = alertErrors[0] || validationErrors?.description || '';
      const reason =
        typeof rawReason === 'string' ? driverMessage(rawReason) : rawReason;
      // The server refused to reuse a stored credential, so nothing was tried.
      const credential = isEmpty(dbErrors)
        ? validationErrors?.credential_required
        : undefined;
      if (credential) {
        return (
          <ErrorAlertContainer ref={errorAlertRef}>
            <Alert
              type="error"
              role="alert"
              showIcon
              closable={false}
              message={
                credential === 'access_token'
                  ? t('Re-enter the access token to test this connection')
                  : t('Re-enter the password to test this connection')
              }
              description={reason}
            />
          </ErrorAlertContainer>
        );
      }
      return (
        <ErrorAlertContainer ref={errorAlertRef}>
          <Alert
            type="error"
            role="alert"
            showIcon
            closable={false}
            message={
              // Two whole sentences, so no translated fragment is nested.
              name
                ? t("Couldn't connect to %(name)s: %(reason)s", {
                    name,
                    reason,
                  })
                : t("Couldn't connect to the database: %(reason)s", {
                    reason,
                  })
            }
          />
        </ErrorAlertContainer>
      );
    }
    return <></>;
  };

  const fetchAndSetDB = () => {
    setLoading(true);
    fetchDatabase(dbFetched?.id as number).then(r => {
      setItem(LocalStorageKeys.Database, r);
    });
  };

  const renderSSHTunnelForm = () => (
    <SSHTunnelForm
      db={db as DatabaseObject}
      onSSHTunnelParametersChange={({ target }) => {
        onChange(ActionType.ParametersSSHTunnelChange, {
          type: target.type,
          name: target.name,
          value: target.value,
        });
      }}
      setSSHTunnelLoginMethod={(method: AuthType) =>
        setDB({
          type: ActionType.SetSSHTunnelLoginMethod,
          payload: { login_method: method },
        })
      }
      isValidating={isValidating}
      validationErrors={validationErrors}
      // ``validate_parameters`` only understands dynamic-form payloads; in
      // SQLAlchemy-URI mode SSH fields are exercised via "Test connection"
      // instead, so blur validation is skipped there.
      getValidation={useSqlAlchemyForm ? () => {} : getBlurValidation}
    />
  );

  const renderCTABtns = () => (
    <StyledBtns>
      <Button
        buttonStyle="secondary"
        onClick={() => {
          setLoading(true);
          fetchAndSetDB();
          redirectURL('/dataset/add/');
        }}
      >
        {t('Create dataset')}
      </Button>
      <Button
        buttonStyle="secondary"
        onClick={() => {
          setLoading(true);
          fetchAndSetDB();
          // redirectURL() delegates to history.push; React Router's basename
          // already prefixes the application root, so pass a relative path.
          redirectURL('/sqllab?db=true');
        }}
      >
        {t('Query data in SQL Lab')}
      </Button>
    </StyledBtns>
  );

  const renderDatabaseConnectionForm = () => (
    <>
      <DatabaseConnectionForm
        isValidating={isValidating}
        isEditMode={isEditMode}
        db={db as DatabaseObject}
        sslForced={false}
        dbModel={dbModel}
        onAddTableCatalog={() => {
          setDB({ type: ActionType.AddTableCatalogSheet });
        }}
        onQueryChange={({ target }: { target: HTMLInputElement }) =>
          handleChangeWithValidation(ActionType.QueryChange, {
            name: target.name,
            value: target.value,
          })
        }
        onExtraInputChange={({ target }: { target: HTMLInputElement }) =>
          handleChangeWithValidation(ActionType.ExtraInputChange, {
            name: target.name,
            value: target.value,
          })
        }
        onEncryptedExtraInputChange={({
          target,
        }: {
          target: HTMLInputElement;
        }) =>
          handleChangeWithValidation(ActionType.EncryptedExtraInputChange, {
            name: target.name,
            value: target.value,
          })
        }
        onClearEncryptedExtraKey={(name: string) =>
          handleChangeWithValidation(ActionType.ClearEncryptedExtraKey, {
            name,
          })
        }
        onRemoveTableCatalog={(idx: number) => {
          setDB({
            type: ActionType.RemoveTableCatalogSheet,
            payload: { indexToDelete: idx },
          });
        }}
        onParametersChange={handleParametersChange}
        onChange={handleTextChange}
        getValidation={getBlurValidation}
        validationErrors={validationErrors}
        getPlaceholder={getPlaceholder}
        clearValidationErrors={handleClearValidationErrors}
      />
      {useSSHTunneling && (
        <SSHTunnelContainer>{renderSSHTunnelForm()}</SSHTunnelContainer>
      )}
    </>
  );

  const renderFinishState = () => {
    if (!editNewDb) {
      return (
        <ExtraOptions
          extraExtension={dbConfigExtraExtension}
          db={db as DatabaseObject}
          onInputChange={(
            e: CheckboxChangeEvent | React.ChangeEvent<HTMLInputElement>,
          ) => {
            const { target } = e;
            handleChangeWithValidation(ActionType.InputChange, {
              type: target.type,
              name: target.name,
              checked: 'checked' in target ? target.checked : false,
              value: target.value,
            });
          }}
          onTextChange={({ target }: { target: HTMLTextAreaElement }) =>
            handleChangeWithValidation(ActionType.TextChange, {
              name: target.name,
              value: target.value,
            })
          }
          onEditorChange={(payload: { name: string; json: any }) =>
            handleChangeWithValidation(ActionType.EditorChange, payload)
          }
          onExtraInputChange={(
            e: CheckboxChangeEvent | React.ChangeEvent<HTMLInputElement>,
          ) => {
            const { target } = e;
            handleChangeWithValidation(ActionType.ExtraInputChange, {
              type: target.type,
              name: target.name,
              checked: 'checked' in target ? target.checked : false,
              value: target.value,
            });
          }}
          onExtraEditorChange={(payload: { name: string; json: any }) =>
            handleChangeWithValidation(ActionType.ExtraEditorChange, payload)
          }
        />
      );
    }
    return renderDatabaseConnectionForm();
  };

  if (connectsSemanticLayers && semanticSteps.active) {
    const editing = !!semanticLayerUuid;
    return (
      <Modal
        css={(theme: SupersetTheme) => [
          ...(semanticSteps.advanced ? [antDTabsStyles] : []),
          antDModalNoPaddingStyles,
          antDModalStyles(theme),
          formHelperStyles(theme),
          formStyles(theme),
        ]}
        name="database"
        data-test="database-modal"
        onHide={onClose}
        width="500px"
        centered
        show={show}
        title={
          <ModalTitleWithIcon
            isEditMode={editing}
            title={semanticSteps.title}
            icon={
              editing ? (
                <Icons.EditOutlined iconSize="l" />
              ) : (
                <Icons.InsertRowAboveOutlined iconSize="l" />
              )
            }
          />
        }
        footer={semanticSteps.footer}
        maskClosable={false}
      >
        {semanticSteps.advanced ? (
          <>
            <StyledStickyHeader>
              <TabHeader>{semanticSteps.header}</TabHeader>
            </StyledStickyHeader>
            <TabsStyled
              activeKey={tabKey}
              onTabClick={tabChange}
              animated={{ inkBar: true, tabPane: true }}
              items={[
                {
                  key: TABS_KEYS.BASIC,
                  label: <span>{t('Basic')}</span>,
                  children: semanticSteps.body,
                },
                {
                  key: TABS_KEYS.ADVANCED,
                  label: <span>{t('Advanced')}</span>,
                  children: semanticSteps.advanced,
                },
              ]}
            />
          </>
        ) : (
          <>
            {semanticSteps.header}
            {semanticSteps.body}
          </>
        )}
      </Modal>
    );
  }

  if (
    fileList.length > 0 &&
    (alreadyExists.length ||
      unknownFields.length ||
      passwordFields.length ||
      sshTunnelPasswordFields.length ||
      sshTunnelPrivateKeyFields.length ||
      sshTunnelPrivateKeyPasswordFields.length ||
      encryptedExtraFields.length)
  ) {
    return (
      <Modal
        centered
        css={(theme: SupersetTheme) => [
          antDModalNoPaddingStyles,
          antDModalStyles(theme),
          formHelperStyles(theme),
          formStyles(theme),
        ]}
        footer={renderModalFooter()}
        maskClosable={false}
        name="database"
        onHide={onClose}
        onHandledPrimaryAction={onSave}
        primaryButtonName={t('Connect')}
        show={show}
        title={
          <ModalTitleWithIcon
            title={t('Connect a database')}
            icon={<Icons.InsertRowAboveOutlined />}
          />
        }
        width="500px"
      >
        <ModalHeader
          db={db}
          dbName={dbName}
          dbModel={dbModel}
          fileList={fileList}
          hasConnectedDb={hasConnectedDb}
          isEditMode={isEditMode}
          isLoading={isLoading}
          useSqlAlchemyForm={useSqlAlchemyForm}
        />
        {unknownFieldsField()}
        {confirmOverwriteField()}
        {importingErrorAlert()}
        {passwordNeededField()}
        {encryptedExtraNeededField()}
      </Modal>
    );
  }
  const modalFooter = isEditMode
    ? renderEditModalFooter(db)
    : renderModalFooter();
  return useTabLayout ? (
    <Modal
      css={(theme: SupersetTheme) => [
        antDTabsStyles,
        antDModalNoPaddingStyles,
        antDModalStyles(theme),
        formHelperStyles(theme),
        formStyles(theme),
      ]}
      name="database"
      data-test="database-modal"
      onHandledPrimaryAction={onSave}
      onHide={onClose}
      primaryButtonName={isEditMode ? t('Save') : t('Connect')}
      width="500px"
      centered
      show={show}
      title={
        <ModalTitleWithIcon
          isEditMode={isEditMode}
          title={isEditMode ? t('Edit database') : t('Connect a database')}
          icon={
            isEditMode ? (
              <Icons.EditOutlined iconSize="l" />
            ) : (
              <Icons.InsertRowAboveOutlined iconSize="l" />
            )
          }
        />
      }
      footer={modalFooter}
      maskClosable={false}
    >
      <StyledStickyHeader>
        <TabHeader>
          <ModalHeader
            isLoading={isLoading}
            isEditMode={isEditMode}
            useSqlAlchemyForm={useSqlAlchemyForm}
            hasConnectedDb={hasConnectedDb}
            db={db}
            dbName={dbName}
            dbModel={dbModel}
          />
        </TabHeader>
      </StyledStickyHeader>
      <StoredSecretExpiryAlert
        isEditMode={isEditMode}
        sensitiveFields={
          db?.engine_information?.encrypted_extra_sensitive_fields
        }
        expirations={db?.engine_information?.encrypted_extra_expirations}
        replacedSecrets={replacedSecrets}
        onGoToSecureExtra={goToSecureExtra}
      />
      <TabsStyled
        defaultActiveKey={DEFAULT_TAB_KEY}
        activeKey={tabKey}
        onTabClick={tabChange}
        animated={{ inkBar: true, tabPane: true }}
        items={[
          {
            key: TABS_KEYS.BASIC,
            label: <span>{t('Basic')}</span>,
            children: (
              <>
                {useSqlAlchemyForm ? (
                  <StyledAlignment>
                    <SqlAlchemyForm
                      db={db as DatabaseObject}
                      onInputChange={({
                        target,
                      }: {
                        target: HTMLInputElement;
                      }) => {
                        // also drops a failed Test connection's reason
                        handleClearValidationErrors();
                        onChange(ActionType.InputChange, {
                          type: target.type,
                          name: target.name,
                          checked: target.checked,
                          value: target.value,
                        });
                      }}
                      conf={conf}
                      testConnection={testConnection}
                      testInProgress={testInProgress}
                    >
                      <SSHTunnelSwitchComponent
                        dbModel={dbModel}
                        db={db as DatabaseObject}
                        changeMethods={{
                          onParametersChange: handleParametersChange,
                        }}
                        clearValidationErrors={handleClearValidationErrors}
                      />
                      {useSSHTunneling && renderSSHTunnelForm()}
                    </SqlAlchemyForm>
                    {isDynamic(db?.backend || db?.engine) && !isEditMode && (
                      <div css={(theme: SupersetTheme) => infoTooltip(theme)}>
                        <Button
                          buttonStyle="link"
                          onClick={() => {
                            handleClearValidationErrors();
                            setDB({
                              type: ActionType.ConfigMethodChange,
                              payload: {
                                database_name: db?.database_name,
                                configuration_method:
                                  ConfigurationMethod.DynamicForm,
                                engine: db?.engine,
                                driver: db?.driver,
                                sqlalchemy_uri_placeholder:
                                  db?.sqlalchemy_uri_placeholder,
                              },
                            });
                          }}
                          css={theme => alchemyButtonLinkStyles(theme)}
                        >
                          {t(
                            'Connect this database using the dynamic form instead',
                          )}
                        </Button>
                        <InfoTooltip
                          tooltip={t(
                            'Click this link to switch to an alternate form that exposes only the required fields needed to connect this database.',
                          )}
                        />
                      </div>
                    )}
                  </StyledAlignment>
                ) : (
                  renderDatabaseConnectionForm()
                )}
                {showDBError && errorAlert()}
              </>
            ),
          },
          {
            key: TABS_KEYS.ADVANCED,
            label: <span>{t('Advanced')}</span>,
            children: (
              <ExtraOptions
                extraExtension={dbConfigExtraExtension}
                db={db as DatabaseObject}
                secretsGeneration={secretsGeneration}
                replacedSecrets={replacedSecrets}
                focusSecureExtra={
                  secureExtraFocusPending ? secureExtraFocusRequest : 0
                }
                onSecureExtraFocused={onSecureExtraFocused}
                onInputChange={(e: CheckboxChangeEvent) => {
                  const { target } = e;
                  handleChangeWithValidation(ActionType.InputChange, {
                    type: target.type,
                    name: target.name,
                    checked: target.checked,
                    value: target.value,
                  });
                }}
                onTextChange={({ target }: { target: HTMLTextAreaElement }) =>
                  handleChangeWithValidation(ActionType.TextChange, {
                    name: target.name,
                    value: target.value,
                  })
                }
                onEditorChange={(payload: { name: string; json: any }) =>
                  handleChangeWithValidation(ActionType.EditorChange, payload)
                }
                onExtraInputChange={(
                  e: React.ChangeEvent<HTMLInputElement> | CheckboxChangeEvent,
                ) => {
                  const { target } = e;
                  handleChangeWithValidation(ActionType.ExtraInputChange, {
                    type: target.type,
                    name: target.name,
                    checked: target.checked,
                    value: target.value,
                  });
                }}
                onExtraEditorChange={(payload: { name: string; json: any }) =>
                  handleChangeWithValidation(
                    ActionType.ExtraEditorChange,
                    payload,
                  )
                }
              />
            ),
          },
        ]}
      />
    </Modal>
  ) : (
    <Modal
      css={(theme: SupersetTheme) => [
        antDModalNoPaddingStyles,
        antDModalStyles(theme),
        formHelperStyles(theme),
        formStyles(theme),
      ]}
      name="database"
      onHandledPrimaryAction={onSave}
      onHide={onClose}
      primaryButtonName={hasConnectedDb ? t('Finish') : t('Connect')}
      width="500px"
      centered
      show={show}
      title={
        <ModalTitleWithIcon
          title={
            isSharedPicker && !db
              ? t('Connect data')
              : isSemanticLayer
                ? semanticSteps.title
                : t('Connect a database')
          }
          icon={<Icons.InsertRowAboveOutlined />}
        />
      }
      footer={renderModalFooter()}
      maskClosable={false}
    >
      {!isLoading && hasConnectedDb ? (
        <>
          <ModalHeader
            isLoading={isLoading}
            isEditMode={isEditMode}
            useSqlAlchemyForm={useSqlAlchemyForm}
            hasConnectedDb={hasConnectedDb}
            db={db}
            dbName={dbName}
            dbModel={dbModel}
            editNewDb={editNewDb}
          />
          {showCTAbtns && renderCTABtns()}
          {renderFinishState()}
        </>
      ) : (
        <>
          {/* Keep step 2 mounted while saving so field mount effects do not
              clear entered credentials or a failed connection's error. */}
          {(!isLoading || (db && !hasConnectedDb)) &&
            !awaitingInitialType &&
            (!db ? (
              <SelectDatabaseStyles
                className={isSharedPicker ? 'shared-picker' : undefined}
              >
                <ModalHeader
                  isLoading={isLoading}
                  isEditMode={isEditMode}
                  useSqlAlchemyForm={useSqlAlchemyForm}
                  hasConnectedDb={hasConnectedDb}
                  db={db}
                  dbName={dbName}
                  dbModel={dbModel}
                  pickerTitle={
                    isSharedPicker
                      ? t('Select a database or semantic layer to connect')
                      : isSemanticLayer
                        ? t('Select a semantic layer to connect')
                        : undefined
                  }
                />
                {isSemanticLayer ? (
                  semanticLayerPicker
                ) : (
                  <>
                    {isSharedPicker && (
                      <h4 className="connection-section">{t('Databases')}</h4>
                    )}
                    {availableDbsFailed ? (
                      <Flex
                        className="available"
                        vertical
                        gap="small"
                        align="flex-start"
                      >
                        <Alert
                          type="error"
                          role="alert"
                          showIcon
                          closable={false}
                          message={t(
                            'Unable to load databases. Try again or ask your administrator for help.',
                          )}
                        />
                        <Button
                          buttonStyle="secondary"
                          onClick={() => {
                            setLoading(true);
                            getAvailableDbs();
                          }}
                        >
                          {t('Try again')}
                        </Button>
                      </Flex>
                    ) : (
                      renderPreferredSelector()
                    )}
                    {/* Featured choices of both kinds come before the full
                        database list, so semantic layers show without scrolling. */}
                    {isSharedPicker && (
                      <>
                        <h4 className="connection-section">
                          {t('Semantic layers')}
                        </h4>
                        {semanticLayerPicker}
                      </>
                    )}
                    {!availableDbsFailed && renderAvailableSelector()}
                    <StyledUploadWrapper>
                      <Upload
                        name="databaseFile"
                        id="databaseFile"
                        data-test="database-file-input"
                        accept=".yaml,.json,.yml,.zip"
                        fileList={fileList}
                        customRequest={() => {}}
                        onChange={onDbImport}
                        onRemove={removeFile}
                      >
                        <Button
                          data-test="import-database-btn"
                          buttonStyle="link"
                          css={importDbButtonLinkStyles}
                        >
                          {t('Import database from file')}
                        </Button>
                      </Upload>
                    </StyledUploadWrapper>
                  </>
                )}
                {importingErrorAlert()}
              </SelectDatabaseStyles>
            ) : (
              <>
                <ModalHeader
                  isLoading={false}
                  isEditMode={isEditMode}
                  useSqlAlchemyForm={useSqlAlchemyForm}
                  hasConnectedDb={hasConnectedDb}
                  db={db}
                  dbName={dbName}
                  dbModel={dbModel}
                />
                {hasAlert && <NetworkAccessNote />}
                {renderDatabaseConnectionForm()}
                <div css={(theme: SupersetTheme) => infoTooltip(theme)}>
                  {dbModel.engine !== Engines.GSheet && (
                    <>
                      <Button
                        data-test="sqla-connect-btn"
                        buttonStyle="link"
                        onClick={() => {
                          handleClearValidationErrors();
                          setDB({
                            type: ActionType.ConfigMethodChange,
                            payload: {
                              engine: db.engine,
                              driver: db.driver,
                              sqlalchemy_uri_placeholder:
                                db.sqlalchemy_uri_placeholder,
                              configuration_method:
                                ConfigurationMethod.SqlalchemyUri,
                              database_name: db.database_name,
                            },
                          });
                        }}
                        css={buttonLinkStyles}
                      >
                        {t(
                          'Connect this database with a SQLAlchemy URI string instead',
                        )}
                      </Button>
                      <InfoTooltip
                        tooltip={t(
                          'Click this link to switch to an alternate form that allows you to input the SQLAlchemy URL for this database manually.',
                        )}
                      />
                    </>
                  )}
                </div>
                {/* Step 2 */}
                {showDBError && errorAlert()}
              </>
            ))}
        </>
      )}
      {(isLoading || awaitingInitialType) && <Loading />}
    </Modal>
  );
};

export default withToasts(DatabaseModal);
