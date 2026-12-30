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
import type { FC } from 'react';
import { Modal as CoreModal } from '@apache-superset/core/components';
import type { ModalProps } from './types';

export { StyledModal } from '@apache-superset/core/components';

/**
 * Core's Modal, whose implementation lives in `@apache-superset/core` so that
 * extensions get the real one, plus the deprecated `bodyStyle`, which core
 * does not publish.
 */
const HostModal = ({ bodyStyle, styles, ...props }: ModalProps) => (
  <CoreModal
    {...props}
    styles={bodyStyle ? { ...styles, body: bodyStyle } : styles}
  />
);
HostModal.displayName = 'Modal';

export const Modal: FC<ModalProps> &
  Pick<typeof CoreModal, 'error' | 'warning' | 'confirm' | 'useModal'> =
  Object.assign(HostModal, {
    error: CoreModal.error,
    warning: CoreModal.warning,
    confirm: CoreModal.confirm,
    useModal: CoreModal.useModal,
  });
