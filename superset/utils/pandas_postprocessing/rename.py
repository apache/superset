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
from typing import Optional, Union

import pandas as pd
from flask_babel import gettext as _
from pandas._typing import Level

from superset.exceptions import InvalidPostProcessingError


def rename(
    df: pd.DataFrame,
    columns: dict[str, Union[str, None]],
    inplace: bool = False,
    level: Optional[Level] = None,
) -> pd.DataFrame:
    """
    Alter column name of DataFrame

    :param df: DataFrame to rename.
    :param columns: The offset string representing target conversion.
    :param inplace: Whether to return a new DataFrame.
    :param level: In case of a MultiIndex, only rename labels in the specified level.
    :return: DataFrame after rename
    :raises InvalidPostProcessingError: If the request is unexpected
    """
    if not columns:
        return df

    if isinstance(df.columns, pd.MultiIndex):
        try:
            target_labels = df.columns.get_level_values(
                level if level is not None else 0
            )
        except (IndexError, KeyError) as err:
            raise InvalidPostProcessingError(
                _(
                    "The `%(operation)s` post-processing operation "
                    "references a column or level that is not in the query "
                    "result: %(name)s",
                    operation="rename",
                    name=level,
                )
            ) from err
    else:
        target_labels = df.columns

    if not set(columns.keys()).issubset(set(target_labels)):
        raise InvalidPostProcessingError(
            _("Referenced columns not available in DataFrame.")
        )

    # Apply the mapping to an empty slice to learn the resulting labels without
    # touching the data. What makes a mapping invalid is introducing a duplicate
    # label, which is not the same as a target label merely being present: in
    # {"a": "b", "b": "d"} the label "b" is vacated by the same mapping, so the
    # result is unique. Comparing counts rather than asking whether the result
    # holds any duplicate leaves a frame that arrives with duplicate labels
    # renameable, as long as the rename does not add to them.
    try:
        renamed_columns = df.iloc[:0].rename(columns=columns, level=level).columns
    except (IndexError, KeyError) as err:
        raise InvalidPostProcessingError(
            _(
                "The `%(operation)s` post-processing operation "
                "references a column or level that is not in the query "
                "result: %(name)s",
                operation="rename",
                name=level,
            )
        ) from err

    if renamed_columns.duplicated().sum() > df.columns.duplicated().sum():
        raise InvalidPostProcessingError(_("Label already exists"))

    if inplace:
        df.rename(columns=columns, inplace=inplace, level=level)
        return df
    return df.rename(columns=columns, inplace=inplace, level=level)
