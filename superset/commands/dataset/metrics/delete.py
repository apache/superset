# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.
import logging
from functools import partial

from superset import security_manager
from superset.commands.base import BaseCommand
from superset.commands.dataset.metrics.exceptions import (
    DatasetMetricDeleteFailedError,
    DatasetMetricForbiddenError,
    DatasetMetricNotFoundError,
)
from superset.commands.utils import raise_if_managed_externally
from superset.connectors.sqla.models import SqlMetric
from superset.daos.dataset import DatasetDAO, DatasetMetricDAO
from superset.exceptions import SupersetSecurityException
from superset.utils.decorators import on_error, transaction

logger = logging.getLogger(__name__)


class DeleteDatasetMetricCommand(BaseCommand):
    def __init__(self, dataset_id: int, model_id: int):
        self._dataset_id = dataset_id
        self._model_id = model_id

    @transaction(on_error=partial(on_error, reraise=DatasetMetricDeleteFailedError))
    def run(self) -> None:
        model = self._load_model()
        self._validate_model(model)
        DatasetMetricDAO.delete([model])

    def validate(self) -> None:
        self._validate_model(self._load_model())

    def _load_model(self) -> SqlMetric:
        model = DatasetDAO.find_dataset_metric(self._dataset_id, self._model_id)
        if not model:
            raise DatasetMetricNotFoundError()
        return model

    def _validate_model(self, model: SqlMetric) -> None:
        # Check editorship
        try:
            security_manager.raise_for_editorship(model.table)
        except SupersetSecurityException as ex:
            raise DatasetMetricForbiddenError() from ex
        raise_if_managed_externally(self._model.table, DatasetMetricForbiddenError)
