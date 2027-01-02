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
from marshmallow import EXCLUDE, fields, Schema, validate

CHART_RANGES_MAX_CHARTS = 50
TIME_RANGE_CHECK_MAX_RANGES = 100


class TimeRangeLimitsRuleSchema(Schema):
    quantity = fields.Integer(metadata={"description": "How many time grains."})
    time_grain = fields.String(
        metadata={"description": "The ISO 8601 time grain, e.g. P1W."}
    )


class TimeRangeLimitsPolicySchema(Schema):
    max_span = fields.Nested(TimeRangeLimitsRuleSchema, allow_none=True)
    max_look_back = fields.Nested(TimeRangeLimitsRuleSchema, allow_none=True)
    max_look_forward = fields.Nested(TimeRangeLimitsRuleSchema, allow_none=True)


class TimeRangeLimitsTimeGrainSchema(Schema):
    value = fields.String()
    label = fields.String()


class TimeRangeLimitsDisplayLabelsSchema(Schema):
    max_span = fields.String(
        allow_none=True, metadata={"description": "e.g. 12 weeks; null when unset."}
    )
    max_look_back = fields.String(
        allow_none=True, metadata={"description": "e.g. 12 weeks; null when unset."}
    )
    max_look_forward = fields.String(
        allow_none=True, metadata={"description": "e.g. 12 weeks; null when unset."}
    )


class TimeRangeLimitsResponseSchema(Schema):
    schema_version = fields.Integer()
    revision = fields.Integer(
        metadata={"description": "Always 0: the global policy comes from config."}
    )
    policy = fields.Nested(TimeRangeLimitsPolicySchema)
    display_labels = fields.Nested(TimeRangeLimitsDisplayLabelsSchema)
    value_labels = fields.Nested(
        TimeRangeLimitsDisplayLabelsSchema,
        metadata={
            "description": "Each rule in the editors' words, e.g. 2 years ago; "
            "null when unset."
        },
    )
    eligible_time_grains = fields.List(
        fields.Nested(TimeRangeLimitsTimeGrainSchema),
        metadata={"description": "The time grains a rule may use."},
    )


class TimeRangeLimitsConstraintSchema(TimeRangeLimitsRuleSchema):
    source = fields.String(metadata={"description": "global, dataset or dashboard"})


class TimeRangeLimitsEffectiveRuleSchema(Schema):
    constraints = fields.List(fields.Nested(TimeRangeLimitsConstraintSchema))
    display_label = fields.String()


class TimeRangeLimitsEffectiveSchema(Schema):
    active = fields.Boolean()
    max_span = fields.Nested(TimeRangeLimitsEffectiveRuleSchema)
    max_look_back = fields.Nested(TimeRangeLimitsEffectiveRuleSchema)
    max_look_forward = fields.Nested(TimeRangeLimitsEffectiveRuleSchema)


class TimeRangeLimitsNeedsReviewSchema(Schema):
    rule = fields.String()
    reason = fields.String(
        metadata={"description": "LOOSER_THAN_GLOBAL or UNIT_MISMATCH"}
    )
    note = fields.String(metadata={"description": "Which limit applies, in words."})


class TimeRangeLimitsDatasetErrorSchema(Schema):
    message = fields.String()
    error_type = fields.String()
    extra = fields.Dict(
        metadata={
            "description": (
                "POLICY_UNAVAILABLE details; stored value is included only "
                "for dataset editors on GET and is omitted on PUT."
            )
        }
    )


class TimeRangeLimitsDatasetSchema(Schema):
    id = fields.Integer()
    name = fields.String()
    policy = fields.Nested(TimeRangeLimitsPolicySchema, allow_none=True)
    error = fields.Nested(
        TimeRangeLimitsDatasetErrorSchema,
        metadata={
            "description": (
                "Present when this dataset's policy cannot be loaded; policy is null. "
                "Only this dataset's charts must remain held."
            )
        },
    )


class TimeRangeLimitsEditorNoticeSchema(Schema):
    kind = fields.String(
        validate=validate.OneOf(["turned_on", "tightened"]),
        metadata={"description": "turned_on or tightened"},
    )
    limits_text = fields.String(
        metadata={"description": "The global limits in words, e.g. up to 90 days."}
    )


class TimeRangeLimitsAllowedTimeGrainsSchema(Schema):
    max_span = fields.List(fields.Nested(TimeRangeLimitsTimeGrainSchema))
    max_look_back = fields.List(fields.Nested(TimeRangeLimitsTimeGrainSchema))
    max_look_forward = fields.List(fields.Nested(TimeRangeLimitsTimeGrainSchema))


class TimeRangeLimitsDashboardSchema(Schema):
    schema_version = fields.Integer()
    global_revision = fields.Integer(metadata={"description": "Always 0."})
    global_ = fields.Nested(TimeRangeLimitsPolicySchema, data_key="global")
    global_value_labels = fields.Nested(
        TimeRangeLimitsDisplayLabelsSchema,
        metadata={
            "description": "Each global rule in the editors' words, e.g. 2 years "
            "ago; null when unset."
        },
    )
    dashboard = fields.Nested(TimeRangeLimitsPolicySchema)
    effective = fields.Nested(TimeRangeLimitsEffectiveSchema)
    needs_review = fields.List(fields.Nested(TimeRangeLimitsNeedsReviewSchema))
    datasets = fields.List(
        fields.Nested(TimeRangeLimitsDatasetSchema),
        metadata={
            "description": (
                "The dashboard's chart datasets with a policy "
                "that the caller can read, "
                "including authorized embedded member datasets. Datasets the caller "
                "cannot read are omitted; their charts are not held client-side "
                "because of that omission and retain server access "
                "and limit checks."
            )
        },
    )
    timezone = fields.String(
        metadata={
            "description": (
                "The server's time zone, to show: an IANA name when TZ is set, "
                "else an abbreviation such as CEST."
            )
        }
    )
    eligible_time_grains = fields.List(
        fields.Nested(TimeRangeLimitsTimeGrainSchema),
        metadata={"description": "The time grains a rule may use."},
    )
    allowed_time_grains = fields.Nested(
        TimeRangeLimitsAllowedTimeGrainsSchema,
        metadata={
            "description": "The time grains each rule may use in an editor: only "
            "units under a day when the global rule is in one."
        },
    )
    time_grain_labels = fields.Dict(
        keys=fields.String(),
        values=fields.String(),
        metadata={
            "description": (
                "The label of every time grain the registry knows, eligible or "
                "not, by value."
            )
        },
    )
    editor_notice = fields.Nested(
        TimeRangeLimitsEditorNoticeSchema,
        allow_none=True,
        metadata={
            "description": (
                "The notice the current user gets as a dashboard editor when the "
                "global time range limits turned on or got stricter since they "
                "acknowledged them; null for everyone else."
            )
        },
    )


class TimeRangeLimitsDatasetLimitsSchema(Schema):
    schema_version = fields.Integer()
    global_revision = fields.Integer(metadata={"description": "Always 0."})
    global_ = fields.Nested(TimeRangeLimitsPolicySchema, data_key="global")
    global_value_labels = fields.Nested(
        TimeRangeLimitsDisplayLabelsSchema,
        metadata={
            "description": "Each global rule in the editors' words, e.g. 2 years "
            "ago; null when unset."
        },
    )
    dataset = fields.Nested(TimeRangeLimitsPolicySchema)
    needs_review = fields.List(fields.Nested(TimeRangeLimitsNeedsReviewSchema))
    eligible_time_grains = fields.List(
        fields.Nested(TimeRangeLimitsTimeGrainSchema),
        metadata={"description": "The time grains a rule may use."},
    )
    allowed_time_grains = fields.Nested(
        TimeRangeLimitsAllowedTimeGrainsSchema,
        metadata={
            "description": "The time grains each rule may use in an editor: only "
            "units under a day when the global rule is in one."
        },
    )
    time_grain_labels = fields.Dict(
        keys=fields.String(),
        values=fields.String(),
        metadata={
            "description": (
                "The label of every time grain the registry knows, eligible or "
                "not, by value."
            )
        },
    )


# ``policy`` takes any value, so a bad policy gets the policy errors, not FAB's 400.
get_time_range_limits_charts_schema = {
    "type": "object",
    "properties": {"policy": {}},
}


class TimeRangeLimitsChartLinkSchema(Schema):
    id = fields.Integer()
    slice_name = fields.String()
    url = fields.String(metadata={"description": "The chart's Explore URL."})


class TimeRangeLimitsRefusedChartSchema(TimeRangeLimitsChartLinkSchema):
    range = fields.String(
        allow_none=True,
        metadata={"description": "The chart's saved time range; null: No filter."},
    )
    time_offset = fields.String(
        allow_none=True,
        metadata={"description": "The time comparison that fails, else null."},
    )
    reason_code = fields.String()
    rule = fields.String(allow_none=True)
    source = fields.String(allow_none=True)
    message = fields.String()


class TimeRangeLimitsRefusedFilterSchema(Schema):
    id = fields.String()
    name = fields.String()
    range = fields.String(
        allow_none=True, metadata={"description": "The filter's default value."}
    )
    no_default = fields.Boolean(
        metadata={"description": "The filter has no default, or No filter."}
    )
    reason_code = fields.String(allow_none=True)
    rule = fields.String(allow_none=True)
    source = fields.String(allow_none=True)
    message = fields.String(allow_none=True)


class TimeRangeLimitsEditorEffectiveRuleSchema(Schema):
    label = fields.String(metadata={"description": "In the editors' words."})
    constraints = fields.List(fields.Nested(TimeRangeLimitsConstraintSchema))


class TimeRangeLimitsChartsSchema(Schema):
    charts = fields.List(
        fields.Nested(TimeRangeLimitsRefusedChartSchema),
        metadata={"description": "The saved charts the policy would refuse."},
    )
    filters = fields.List(
        fields.Nested(TimeRangeLimitsRefusedFilterSchema),
        metadata={"description": "The time range filter defaults it would refuse."},
    )
    unlimited = fields.List(
        fields.Nested(TimeRangeLimitsChartLinkSchema),
        metadata={"description": "Charts on a dataset with no temporal column."},
    )
    unchecked = fields.List(
        fields.Nested(TimeRangeLimitsChartLinkSchema),
        metadata={"description": "Charts whose query can't be built."},
    )
    truncated = fields.Boolean(
        metadata={
            "description": "The dashboard or dataset has more readable charts than "
            "the first 50 checked."
        }
    )
    field_errors = fields.Dict(
        keys=fields.String(),
        values=fields.String(),
        metadata={
            "description": "The policy's field errors in the editors' words, by "
            "<rule>.<field>; no chart is checked when there are any."
        },
    )
    effective = fields.Dict(
        keys=fields.String(),
        values=fields.Nested(TimeRangeLimitsEditorEffectiveRuleSchema),
        metadata={
            "description": "By rule: what the policy enforces with the global one."
        },
    )
    stricter_datasets = fields.List(
        fields.String(),
        metadata={
            "description": "Dashboard check only: the dashboard's datasets with "
            "rules stricter than, or applying with, the policy, in words."
        },
    )


class TimeRangeCheckLevelSchema(Schema):
    source = fields.String(
        required=True,
        validate=validate.OneOf(["global", "dataset", "dashboard"]),
        metadata={"description": "global, dataset or dashboard."},
    )
    policy = fields.Raw(
        allow_none=True,
        load_default=None,
        metadata={
            "description": "The level's rules, as the limits payloads give them; "
            "null when it sets none. A policy that can't be used makes the limits "
            "unavailable."
        },
    )


class TimeRangeCheckRangeSchema(Schema):
    key = fields.String(
        required=True, metadata={"description": "The caller's name for the range."}
    )
    time_range = fields.String(
        required=True,
        metadata={"description": "A time range, as /api/v1/time_range/ takes it."},
    )


class TimeRangeCheckDatasourceSchema(Schema):
    id = fields.Raw(
        required=True,
        metadata={"description": "The dataset id or UUID."},
    )
    type = fields.String(
        required=True,
        metadata={"description": "The datasource type, e.g. table."},
    )


class TimeRangeCheckRequestSchema(Schema):
    class Meta:  # pylint: disable=too-few-public-methods
        unknown = EXCLUDE

    levels = fields.List(
        fields.Nested(TimeRangeCheckLevelSchema),
        required=True,
        metadata={
            "description": "The policy levels to check against, in level order "
            "(global, dataset, dashboard)."
        },
    )
    ranges = fields.List(
        fields.Nested(TimeRangeCheckRangeSchema),
        required=True,
        validate=validate.Length(min=1, max=TIME_RANGE_CHECK_MAX_RANGES),
        metadata={"description": "The time ranges to check, 1 to 100."},
    )
    on_dashboard = fields.Boolean(
        load_default=False,
        metadata={"description": "Word the limit line for a dashboard."},
    )
    # No load_default: a null default beside the generated ``allOf`` reference
    # makes the published OpenAPI spec invalid.
    datasource = fields.Nested(
        TimeRangeCheckDatasourceSchema,
        allow_none=True,
        metadata={
            "description": "The dataset whose timezone clock resolves and judges "
            "the ranges. Omitted, the server clock is used."
        },
    )


class TimeRangeCheckLimitSchema(TimeRangeLimitsRuleSchema):
    source = fields.String(metadata={"description": "global, dataset or dashboard"})
    sub_day = fields.Boolean(metadata={"description": "The unit is under a day."})
    text = fields.String(metadata={"description": "The length in words."})


class TimeRangeCheckBoundSchema(Schema):
    value = fields.String(
        metadata={
            "description": "Naive ISO. The latest end is exclusive: a day-or-longer "
            "rule ends at the midnight after the last allowed day."
        }
    )
    sub_day = fields.Boolean()
    zero = fields.Boolean(metadata={"description": "The rule's quantity is 0."})
    text = fields.String(metadata={"description": "The bound in words."})
    day_reason = fields.String(
        metadata={"description": "Why a calendar day past the bound can't be picked."}
    )


class TimeRangeCheckUseLastSchema(Schema):
    value = fields.String(
        metadata={"description": "A time range of the binding span ending today."}
    )
    label = fields.String(metadata={"description": "Its length in words."})


class TimeRangeCheckLimitsSchema(Schema):
    status = fields.String(
        metadata={
            "description": "ok; none when no level sets a rule; unavailable when "
            "a level can't be used."
        }
    )
    earliest_start = fields.Nested(TimeRangeCheckBoundSchema, allow_none=True)
    latest_end = fields.Nested(TimeRangeCheckBoundSchema, allow_none=True)
    today_span = fields.Nested(
        TimeRangeCheckLimitSchema,
        allow_none=True,
        metadata={"description": "The span limit that binds a range ending today."},
    )
    use_last = fields.Nested(TimeRangeCheckUseLastSchema, allow_none=True)
    line_parts = fields.String(
        metadata={"description": "The limits in words; empty when none is set."}
    )
    line = fields.String(
        metadata={
            "description": "The limits in one line, with the span that binds a "
            "range ending today; empty when none is set."
        }
    )


class TimeRangeCheckFailureSchema(Schema):
    reason = fields.String(
        metadata={
            "description": "NO_VALID_RANGE, UNBOUNDED_RANGE, MAX_SPAN_EXCEEDED, "
            "MAX_LOOK_BACK_EXCEEDED or MAX_LOOK_FORWARD_EXCEEDED."
        }
    )
    rule = fields.String(allow_none=True)
    field = fields.String(metadata={"description": "range, start or end."})
    limit = fields.Nested(TimeRangeCheckLimitSchema, allow_none=True)
    bound = fields.String(
        allow_none=True,
        metadata={
            "description": "The earliest start the span or look-back allows, or the "
            "exclusive latest end the look-forward allows; naive ISO."
        },
    )
    length_text = fields.String(
        allow_none=True,
        metadata={"description": "A span failure's range length in words."},
    )
    message = fields.String()


class TimeRangeCheckRangeResultSchema(Schema):
    key = fields.String()
    status = fields.String(metadata={"description": "ok or error."})
    reason = fields.String(
        metadata={
            "description": "On error: UNEXPECTED_TIME_RANGE, or START_AFTER_END "
            "when the range can't be checked."
        }
    )
    message = fields.String(metadata={"description": "On error: why."})
    since = fields.String(allow_none=True, metadata={"description": "Naive ISO."})
    until = fields.String(allow_none=True, metadata={"description": "Naive ISO."})
    since_offset = fields.String(
        metadata={
            "description": "The UTC offset of since, e.g. -05:00. Only given when "
            "the dataset's clock shows that time twice, as it goes back an hour."
        }
    )
    until_offset = fields.String(
        metadata={"description": "The UTC offset of until, given as since_offset is."}
    )
    line = fields.String(
        metadata={
            "description": "The limits in one line, with the span that binds this "
            "range; empty when none is set."
        }
    )
    failures = fields.List(
        fields.Nested(TimeRangeCheckFailureSchema),
        metadata={"description": "Every rule the range breaks, in check order."},
    )


class TimeRangeCheckResponseSchema(Schema):
    now = fields.String(metadata={"description": "The server clock, naive ISO."})
    today = fields.String(metadata={"description": "Midnight of now, naive ISO."})
    timezone = fields.String()
    limits = fields.Nested(TimeRangeCheckLimitsSchema)
    ranges = fields.List(fields.Nested(TimeRangeCheckRangeResultSchema))


class ChartRangesEntrySchema(Schema):
    key = fields.String(metadata={"description": "The caller's name for the chart."})
    query_context = fields.Dict(
        metadata={"description": "The body the chart sends to /api/v1/chart/data."}
    )


class ChartRangesDatasetLevelSchema(Schema):
    class Meta:  # pylint: disable=too-few-public-methods
        unknown = EXCLUDE

    id = fields.Integer(required=True)
    policy = fields.Raw(allow_none=True, load_default=None)
    error = fields.Raw(
        allow_none=True,
        load_default=None,
        metadata={"description": "Set when the dataset's policy can't be loaded."},
    )


class ChartRangesLevelsSchema(Schema):
    class Meta:  # pylint: disable=too-few-public-methods
        unknown = EXCLUDE

    global_ = fields.Raw(data_key="global", allow_none=True, load_default=None)
    dashboard = fields.Raw(allow_none=True, load_default=None)
    datasets = fields.List(
        fields.Nested(ChartRangesDatasetLevelSchema), load_default=list
    )


class ChartRangesRequestSchema(Schema):
    class Meta:  # pylint: disable=too-few-public-methods
        unknown = EXCLUDE

    charts = fields.List(
        fields.Raw(),
        required=True,
        validate=validate.Length(max=CHART_RANGES_MAX_CHARTS),
        metadata={
            "description": "One entry per chart, at most 50: a key with its "
            "`query_context`. `open_time_filter: true` adds an open range, for "
            "a chart in the scope of a Time Range filter with no value. "
            '`wording: "explore"` words an open range as Explore does.'
        },
    )
    levels = fields.Nested(
        ChartRangesLevelsSchema,
        allow_none=True,
        metadata={
            "description": "The policies the caller holds: global, dashboard and "
            "each dataset's. With them, each chart gets a judgement: the global "
            "policy, its dataset's, and the dashboard's when `dashboard_id` is set."
        },
    )


class ChartRangeSourceSchema(Schema):
    kind = fields.String(
        metadata={
            "description": "time_range, adhoc_filter, granularity, time_comparison "
            "or time_shift."
        }
    )
    query_index = fields.Integer(metadata={"description": "The query it is in."})
    index = fields.Integer(
        allow_none=True,
        metadata={
            "description": "The filter's index in the query's filters, or the time "
            "comparison's index; null otherwise."
        },
    )


class ChartRangeSchema(Schema):
    since = fields.String(allow_none=True, metadata={"description": "Naive ISO."})
    until = fields.String(allow_none=True, metadata={"description": "Naive ISO."})
    since_offset = fields.String(
        metadata={
            "description": "The UTC offset of since, e.g. -05:00. Only given when "
            "the dataset's clock shows that time twice, as it goes back an hour."
        }
    )
    until_offset = fields.String(
        metadata={"description": "The UTC offset of until, given as since_offset is."}
    )
    time_offset = fields.String(
        allow_none=True, metadata={"description": "The time comparison, if any."}
    )
    source = fields.List(
        fields.Nested(ChartRangeSourceSchema),
        allow_none=True,
        metadata={"description": "Where the range comes from; null when unknown."},
    )


class ChartRangesErrorSchema(Schema):
    status = fields.Integer(metadata={"description": "The chart route's status."})
    body = fields.Dict(metadata={"description": "The chart route's JSON body."})


class ChartRangeFailureSchema(TimeRangeCheckFailureSchema):
    range = fields.Nested(
        ChartRangeSchema, metadata={"description": "The range that fails."}
    )


class ChartRangesJudgementSchema(Schema):
    status = fields.String(
        metadata={
            "description": "valid, invalid, unbounded (a range open at both ends "
            "fails first) or unavailable."
        }
    )
    failures = fields.List(
        fields.Nested(ChartRangeFailureSchema),
        metadata={"description": "Every failure of every range, in order."},
    )


class ChartRangesLimitsSchema(Schema):
    earliest_start = fields.Nested(TimeRangeCheckBoundSchema, allow_none=True)


class ChartRangesChartSchema(Schema):
    key = fields.String()
    status = fields.String(metadata={"description": "ok or error."})
    ranges = fields.List(fields.Nested(ChartRangeSchema))
    non_temporal = fields.Boolean(
        metadata={"description": "True only for a verified non-temporal request."}
    )
    dataset_id = fields.Integer(allow_none=True)
    dashboard_id = fields.Integer(
        allow_none=True,
        metadata={"description": "The dashboard whose limits apply, if any."},
    )
    error = fields.Nested(ChartRangesErrorSchema)
    judgement = fields.Nested(
        ChartRangesJudgementSchema,
        metadata={"description": "With `levels` in the request, on ok only."},
    )
    limits = fields.Nested(
        ChartRangesLimitsSchema,
        metadata={
            "description": "With `levels` in the request, on ok only: the limits "
            "the chart is judged with."
        },
    )


class ChartRangesResponseSchema(Schema):
    now = fields.String(
        metadata={
            "description": "The server clock, naive ISO. A chart on a dataset "
            "with a timezone is judged on that zone's clock instead."
        }
    )
    today = fields.String(metadata={"description": "Midnight of now, naive ISO."})
    timezone = fields.String()
    charts = fields.List(fields.Nested(ChartRangesChartSchema))
