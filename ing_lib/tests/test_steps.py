from copy import deepcopy
from datetime import datetime, timedelta, timezone
from functools import partial
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from ing_lib import steps


START = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
TIMEOUT = 10
ARITIES = [
    ("RECORD", 0),
    ("NOT_PRESENT", 0),
    ("GREATER_THAN", 1),
    ("GREATER_THAN_OR_EQUAL", 1),
    ("LESS_THAN", 1),
    ("LESS_THAN_OR_EQUAL", 1),
    ("EQUAL", 1),
    ("NOT_EQUAL", 1),
    ("CONTAINS", 1),
    ("INCLUSIVE_RANGE", 2),
    ("EXCLUSIVE_RANGE", 2),
]


@pytest.fixture(autouse=True)
def fast_telemetry_polling(monkeypatch):
    """Drop the verify_wait_telemetry poll-interval delay for tests."""
    monkeypatch.setattr(steps, 'TELEMETRY_POLL_INTERVAL', 0)


def prediction(uuid="A", condition="EQUAL", values=(1,), **overrides):
    result = {
        "telem_uuid": uuid,
        "verify_wait": "VERIFY",
        "dn_eu": "DN",
        "verification_condition": condition,
        "verification_values": list(values),
    }
    result.update(overrides)
    return result


def sample(raw=1, eng=101):
    return {"raw_value": raw, "eng_value": eng}


def assert_prediction(result, predict, status, value=None, details=None):
    assert result == {
        "telem_uuid": predict["telem_uuid"],
        "predict": predict,
        "actual_value": value,
        "verification_status": status,
        "data_present": details is not None,
        "telem_details": details,
    }


def final_telemetry_result(*args, **kwargs):
    return list(steps.verify_wait_telemetry(*args, **kwargs))[-1]


def assert_calls(provider, count, channels, lookback=0):
    assert provider.calls == [
        (channels, TIMEOUT, lookback, START, steps.ReturnOn.ANY)
        for _ in range(count)
    ]


@pytest.fixture
def clock():
    state = SimpleNamespace(current=START)

    def now(tz):
        assert tz is timezone.utc
        return state.current

    with patch.object(steps, "datetime") as patched_datetime:
        patched_datetime.now.side_effect = now
        yield state


@pytest.fixture
def scripted_callback(clock):
    def make(*polls):
        calls = []

        def callback(channels, timeout, lookback, start_time, return_on):
            index = len(calls)
            if index >= len(polls):
                pytest.fail("Telemetry callback called after its script was exhausted")
            calls.append(deepcopy((channels, timeout, lookback, start_time, return_on)))
            elapsed, histories = polls[index]
            clock.current = START + timedelta(seconds=elapsed)
            return histories

        return SimpleNamespace(callback=callback, calls=calls)

    return make


@pytest.mark.parametrize(
    "value, expected",
    [(0, True), (-2, True), (1.5, True), ("0", True), ("-2.5", True),
     ("1e3", True), (" 4 ", True), ("0x10", False), ("", False),
     ("text", False), (None, False), ([], False)],
)
def test_confirm_numeric(value, expected):
    assert steps.confirm_numeric(value) is expected


@pytest.mark.parametrize(
    "verification_conditions, expected",
    [
        ("RECORD,,,", {
            "verification_condition": "RECORD",
            "verification_values": [],
        }),
        ("GREATER_THAN,5,,", {
            "verification_condition": "GREATER_THAN",
            "verification_values": ["5"],
        }),
        ("EQUAL,ON,,", {
            "verification_condition": "EQUAL",
            "verification_values": ["ON"],
        }),
        ("CONTAINS,READY,,", {
            "verification_condition": "CONTAINS",
            "verification_values": ["READY"],
        }),
        ("INCLUSIVE_RANGE,,3,7", {
            "verification_condition": "INCLUSIVE_RANGE",
            "verification_values": ["3", "7"],
        }),
        ("EXCLUSIVE_RANGE,,3,7", {
            "verification_condition": "EXCLUSIVE_RANGE",
            "verification_values": ["3", "7"],
        }),
    ],
)
def test_translate_verification_conditions(verification_conditions, expected):
    assert steps.translate_verification_conditions(verification_conditions) == expected


@pytest.mark.parametrize(
    "verification_conditions",
    ["", "EQUAL,,,", "INCLUSIVE_RANGE,,3,"],
)
def test_translate_verification_conditions_rejects_invalid_values(verification_conditions):
    with pytest.raises(steps.InputError):
        steps.translate_verification_conditions(verification_conditions)


@pytest.mark.parametrize(
    "mask, and_value, or_value",
    [("0b0011", 2, 11), ("0B0011", 2, 11), ("0x03", 2, 11),
     ("0X03", 2, 11), ("3", 2, 11), (3, 2, 11), ("0", 0, 10), (0, 0, 10)],
)
@pytest.mark.parametrize("operation", ["AND", "OR"])
def test_apply_bit_mask(mask, and_value, or_value, operation):
    result = steps.apply_bit_mask("10", mask, operation)
    assert result == (and_value if operation == "AND" else or_value)
    assert isinstance(result, int)


@pytest.mark.parametrize(
    "value, mask, operation",
    [("text", "3", "AND"), (10, "0b102", "AND"),
     (10, "0xGG", "OR"), (10, "invalid", "AND"),
     (10, "1.5", "OR"), (10, "3", "XOR")],
)
def test_apply_bit_mask_rejects_invalid_input(value, mask, operation):
    with pytest.raises(steps.BitMaskError):
        steps.apply_bit_mask(value, mask, operation)


@pytest.mark.parametrize("condition, arity", ARITIES)
def test_query_validation_accepts_operator_arities(condition, arity):
    query = [prediction(condition=condition, values=range(arity))]
    original = deepcopy(query)
    assert steps.check_telemetry_query(query) is None
    assert query == original


@pytest.mark.parametrize(
    "condition, count",
    [(condition, count) for condition, arity in ARITIES
     for count in (arity - 1, arity + 1) if count >= 0],
)
def test_query_validation_rejects_wrong_operator_arities(condition, count):
    with pytest.raises(steps.InputError):
        steps.check_telemetry_query([prediction(condition=condition, values=range(count))])


@pytest.mark.parametrize(
    "overrides",
    [{"dn_eu": "RAW"}, {"verify_wait": "RETRY"},
     {"verification_condition": "UNKNOWN"},
     {"bit_op": "XOR", "bit_mask": "3"}, {"bit_op": "AND"},
     {"bit_op": "OR", "bit_mask": None}, {"bit_op": "AND", "bit_mask": "None"},
     {"bit_mask": "3"}, {"bit_mask": 0}, {"bit_mask": "3", "bit_op": None},
     {"bit_mask": "3", "bit_op": "AND", "verification_values": ["text"]},
     {"prior_value": "text"}, {"prior_value": 0, "verification_values": ["text"]}],
)
def test_query_validation_rejects_invalid_configuration(overrides):
    with pytest.raises(steps.InputError):
        steps.check_telemetry_query([prediction(**overrides)])


@pytest.mark.parametrize(
    "overrides",
    [{}, {"bit_mask": None, "bit_op": None}, {"bit_mask": "None", "bit_op": None},
     {"prior_value": 0}, {"prior_value": "2.5", "verification_values": ["3"]},
     {"bit_mask": 0, "bit_op": "AND"},
     {"dn_eu": "EU", "verify_wait": "WAIT", "bit_mask": "0X03", "bit_op": "OR"}],
)
def test_query_validation_accepts_optional_configuration(overrides):
    steps.check_telemetry_query([prediction(**overrides)])


def test_invalid_later_duplicate_is_validated_before_callback(clock):
    query = [prediction(), prediction("B"), prediction(dn_eu="INVALID")]
    original = deepcopy(query)
    provider = Mock(side_effect=AssertionError("Invalid query must not reach the provider"))
    with pytest.raises(steps.InputError):
        list(steps.verify_wait_telemetry(query, provider, start_time=START))
    provider.assert_not_called()
    assert query == original


@pytest.mark.parametrize(
    "condition, values, actual, status",
    [("GREATER_THAN", [5], 4, "FAIL"), ("GREATER_THAN", [5], 5, "FAIL"),
     ("GREATER_THAN", [5], 6, "PASS"),
     ("GREATER_THAN_OR_EQUAL", [5], 4, "FAIL"),
     ("GREATER_THAN_OR_EQUAL", [5], 5, "PASS"),
     ("GREATER_THAN_OR_EQUAL", [5], 6, "PASS"),
     ("LESS_THAN", [5], 4, "PASS"), ("LESS_THAN", [5], 5, "FAIL"),
     ("LESS_THAN", [5], 6, "FAIL"),
     ("LESS_THAN_OR_EQUAL", [5], 4, "PASS"),
     ("LESS_THAN_OR_EQUAL", [5], 5, "PASS"),
     ("LESS_THAN_OR_EQUAL", [5], 6, "FAIL"),
     ("INCLUSIVE_RANGE", [3, 7], 2, "FAIL"),
     ("INCLUSIVE_RANGE", [3, 7], 3, "PASS"),
     ("INCLUSIVE_RANGE", [3, 7], 5, "PASS"),
     ("INCLUSIVE_RANGE", [3, 7], 7, "PASS"),
     ("INCLUSIVE_RANGE", [3, 7], 8, "FAIL"),
     ("EXCLUSIVE_RANGE", [3, 7], 2, "FAIL"),
     ("EXCLUSIVE_RANGE", [3, 7], 3, "FAIL"),
     ("EXCLUSIVE_RANGE", [3, 7], 5, "PASS"),
     ("EXCLUSIVE_RANGE", [3, 7], 7, "FAIL"),
     ("EXCLUSIVE_RANGE", [3, 7], 8, "FAIL"),
     ("EQUAL", ["5.0"], 5, "PASS"), ("EQUAL", [5], "6", "FAIL"),
     ("NOT_EQUAL", [5], "5.0", "FAIL"), ("NOT_EQUAL", ["5"], 6, "PASS"),
     ("EQUAL", ["ON"], "ON", "PASS"), ("EQUAL", ["ON"], "OFF", "FAIL"),
     ("NOT_EQUAL", ["ON"], "ON", "FAIL"), ("NOT_EQUAL", ["ON"], "OFF", "PASS"),
     ("CONTAINS", ["READY"], "SYSTEM_READY", "PASS"),
     ("CONTAINS", ["ERROR"], "SYSTEM_READY", "FAIL"),
     ("CONTAINS", ["1"], 1, "FAIL")],
)
def test_evaluate_comparison_operators(condition, values, actual, status):
    predict = prediction(condition=condition, values=values)
    telemetry = [sample(actual)]
    result = steps.evaluate_verify_condition(telemetry, predict, False)
    assert_prediction(result, predict, status, actual, telemetry[-1])


@pytest.mark.parametrize("dn_eu, expected", [("DN", 10), ("EU", 110)])
@pytest.mark.parametrize("optional", [{}, {"bit_mask": None, "bit_op": None}])
def test_evaluate_latest_sample_without_optional_mask(dn_eu, expected, optional):
    predict = prediction(values=[expected], dn_eu=dn_eu, **optional)
    telemetry = [sample(0, 100), sample(10, 110)]
    original = deepcopy((predict, telemetry))
    with patch.object(steps, "apply_bit_mask", wraps=steps.apply_bit_mask) as mask:
        result = steps.evaluate_verify_condition(telemetry, predict, False)
    mask.assert_not_called()
    assert_prediction(result, predict, "PASS", expected, telemetry[-1])
    assert (predict, telemetry) == original


@pytest.mark.parametrize(
    "overrides, expected",
    [({}, 29), ({"dn_eu": "EU"}, 129), ({"prior_value": 0}, 29),
     ({"prior_value": "2.5"}, 26.5),
     ({"bit_mask": 0, "bit_op": "AND"}, 0),
     ({"bit_mask": "0x0F", "bit_op": "AND", "prior_value": 0}, 13),
     ({"dn_eu": "EU", "bit_mask": "0x0F", "bit_op": "AND", "prior_value": "3"}, 10),
     ({"dn_eu": "EU", "bit_mask": "0B0010", "bit_op": "OR", "prior_value": "1"}, 30)],
)
def test_evaluate_record_selects_and_transforms_without_mutation(overrides, expected):
    predict = prediction(condition="RECORD", values=[], **overrides)
    raw = "29" if overrides == {"prior_value": 0} else 29
    telemetry = [sample(raw, 129)]
    original = deepcopy((predict, telemetry))
    result = steps.evaluate_verify_condition(telemetry, predict, False)
    assert_prediction(result, predict, "PASS", expected, telemetry[-1])
    assert (predict, telemetry) == original
    sibling = prediction(values=[29])
    assert_prediction(
        steps.evaluate_verify_condition(telemetry, sibling, False),
        sibling, "PASS", raw, telemetry[-1],
    )
    assert (predict, telemetry) == original


@pytest.mark.parametrize("verify_wait", ["VERIFY", "WAIT"])
@pytest.mark.parametrize("telemetry", [None, []])
@pytest.mark.parametrize(
    "condition, values, timed_out, status",
    [("EQUAL", [1], False, "PENDING"), ("EQUAL", [1], True, "FAIL"),
     ("RECORD", [], False, "PENDING"), ("RECORD", [], True, "FAIL"),
     ("NOT_PRESENT", [], False, "PENDING"), ("NOT_PRESENT", [], True, "PASS")],
)
def test_evaluate_no_data_states(verify_wait, telemetry, condition, values, timed_out, status):
    predict = prediction(condition=condition, values=values, verify_wait=verify_wait)
    assert_prediction(
        steps.evaluate_verify_condition(telemetry, predict, timed_out), predict, status,
    )


@pytest.mark.parametrize("timed_out", [False, True])
@pytest.mark.parametrize("dn_eu", ["DN", "EU"])
@pytest.mark.parametrize("value", [0, "", None, "ON"])
def test_evaluate_record_passes_when_sample_is_present(timed_out, dn_eu, value):
    predict = prediction(condition="RECORD", values=[], dn_eu=dn_eu)
    latest = sample(raw=value) if dn_eu == "DN" else sample(eng=value)
    telemetry = [sample(), latest]
    assert_prediction(
        steps.evaluate_verify_condition(telemetry, predict, timed_out),
        predict, "PASS", value, latest,
    )


@pytest.mark.parametrize("timed_out", [False, True])
def test_evaluate_not_present_with_data_fails(timed_out):
    predict = prediction(condition="NOT_PRESENT", values=[])
    telemetry = [sample()]
    assert_prediction(
        steps.evaluate_verify_condition(telemetry, predict, timed_out),
        predict, "FAIL", 1, telemetry[-1],
    )


@pytest.mark.parametrize("raw, mask", [(1, "0xGG"), ("text", "3")])
def test_evaluate_bit_mask_error_becomes_input_error(raw, mask):
    predict = prediction(bit_mask=mask, bit_op="AND")
    with pytest.raises(steps.InputError):
        steps.evaluate_verify_condition([sample(raw)], predict, False)


@pytest.mark.parametrize("variant", ["identical", "transformed"])
def test_interleaved_duplicate_predictions_and_callback_contract(scripted_callback, variant):
    first = prediction(values=[13])
    query = [first, prediction("B", values=[42], dn_eu="EU")]
    if variant == "identical":
        query.extend([deepcopy(first), deepcopy(first)])
        expected = [13, 42, 13, 13]
    else:
        query.extend([
            prediction(values=[4], dn_eu="EU", bit_mask="0b0111", bit_op="AND", prior_value="1"),
            prediction(values=[29], dn_eu="EU", bit_mask="0x10", bit_op="OR", prior_value=0),
        ])
        expected = [13, 42, 4, 29]
    histories = {"A": [sample(0, 0), sample(13, 130)], "B": [sample(4, 0), sample(5, 42)]}
    original = deepcopy((query, histories))
    scripted = scripted_callback((1, histories))
    contexts = []
    context = object()

    def provider(channels, timeout, lookback, start_time, return_on, *, session=None):
        contexts.append(session)
        return scripted.callback(channels, timeout, lookback, start_time, return_on)

    callback = provider if variant == "identical" else partial(provider, session=context)
    result = final_telemetry_result(query, callback, START, TIMEOUT, 7)
    assert_calls(scripted, 1, ["A", "B"], lookback=7)
    assert contexts == ([None] if variant == "identical" else [context])
    assert result["query_matches_predict"] is True
    assert result["telemetry"] == histories
    assert len(result["predict_results"]) == len(query)
    assert len({id(item) for item in result["predict_results"]}) == len(query)
    for item, predict, value in zip(result["predict_results"], query, expected):
        assert_prediction(item, predict, "PASS", value, histories[predict["telem_uuid"]][-1])
    assert (query, histories) == original


def test_complex_multi_channel_query_mixes_wait_verify_conditions_and_outcomes(scripted_callback):
    query = [
        prediction("A", values=[1]),
        prediction("B", condition="GREATER_THAN", values=[5]),
        prediction("C", values=[7], verify_wait="WAIT"),
        prediction("D", condition="LESS_THAN", values=[5], verify_wait="WAIT"),
        prediction("E", condition="NOT_PRESENT", values=[]),
        prediction("F", condition="NOT_PRESENT", values=[], verify_wait="WAIT"),
        prediction("G", condition="RECORD", values=[], dn_eu="EU", verify_wait="WAIT"),
        prediction("H", values=[2], bit_mask="3", bit_op="AND"),
    ]
    poll_one = {
        "A": [sample(raw=1)],
        "B": [sample(raw=2)],
        "C": [],
        "D": [],
        "E": [],
        "F": [],
        "G": [],
        "H": [sample(raw=10)],
    }
    poll_two = {
        "A": poll_one["A"],
        "B": poll_one["B"],
        "C": [sample(raw=7)],
        "D": [sample(raw=8)],
        "E": [],
        "F": [sample(raw=1)],
        "G": [sample(raw=0, eng="READY")],
        "H": poll_one["H"],
    }
    poll_three = {**poll_two, "E": []}
    provider = scripted_callback((1, poll_one), (5, poll_two), (15, poll_three))

    result = final_telemetry_result(query, provider.callback, START, TIMEOUT)

    assert_calls(provider, 3, list("ABCDEFGH"))
    assert result["query_complete"] is True
    assert result["query_timeout"] is True
    assert result["query_matches_predict"] is False
    assert result["predict_complete"] == [True] * len(query)
    assert [item["verification_status"] for item in result["predict_results"]] == [
        "PASS", "FAIL", "PASS", "FAIL", "PASS", "FAIL", "PASS", "PASS",
    ]
    assert result["telemetry"] == poll_three
    assert result["predict_results"][0]["actual_value"] == 1
    assert result["predict_results"][1]["actual_value"] == 2
    assert result["predict_results"][2]["actual_value"] == 7
    assert result["predict_results"][3]["actual_value"] == 8
    assert result["predict_results"][4]["data_present"] is False
    assert result["predict_results"][5]["actual_value"] == 1
    assert result["predict_results"][6]["actual_value"] == "READY"
    assert result["predict_results"][7]["actual_value"] == 2


@pytest.mark.parametrize("verify_wait", ["VERIFY", "WAIT"])
@pytest.mark.parametrize("condition, values", [("EQUAL", [1]), ("RECORD", [])])
@pytest.mark.parametrize("initial", [{}, {"A": []}])
def test_no_data_keeps_polling_until_available(scripted_callback, verify_wait, condition, values, initial):
    query = [prediction(condition=condition, values=values, verify_wait=verify_wait)]
    histories = {"A": [sample()]}
    provider = scripted_callback((1, initial), (2, histories))
    result = final_telemetry_result(query, provider.callback, START, TIMEOUT)
    assert_calls(provider, 2, ["A"])
    assert result["query_matches_predict"] is True
    assert result["telemetry"] == histories
    assert_prediction(result["predict_results"][0], query[0], "PASS", 1, histories["A"][-1])


@pytest.mark.parametrize("verify_value, verify_status", [(2, "PASS"), (8, "FAIL")])
def test_terminal_results_are_retained_by_query_index(scripted_callback, verify_value, verify_status):
    query = [
        prediction(condition="LESS_THAN", values=[5], verify_wait="WAIT"),
        prediction("B", verify_wait="WAIT"),
        prediction(condition="GREATER_THAN", values=[5], verify_wait="WAIT"),
        prediction(values=[verify_value]),
    ]
    early, middle, late, b_sample = sample(2), sample(8), sample(6), sample(1)
    polls = [
        {"A": [early], "B": []},
        {"A": [early, middle]},
        {"A": [early, middle, late], "B": [b_sample]},
    ]
    original = deepcopy((query, polls))
    provider = scripted_callback(*enumerate(polls, start=1))
    result = final_telemetry_result(query, provider.callback, START, TIMEOUT)
    assert_calls(provider, 3, ["A", "B"])
    assert result["query_matches_predict"] is (verify_status == "PASS")
    assert result["telemetry"] == polls[-1]
    assert len(result["predict_results"]) == 4
    expected = [("PASS", 2, early), ("PASS", 1, b_sample), ("PASS", 8, middle),
                (verify_status, 2, early)]
    for item, predict, (status, value, details) in zip(result["predict_results"], query, expected):
        assert_prediction(item, predict, status, value, details)
    assert (query, polls) == original


@pytest.mark.parametrize("verify_wait", ["VERIFY", "WAIT"])
def test_partial_channels_at_deadline_default_missing_histories_to_empty(scripted_callback, verify_wait):
    query = [prediction(), prediction("B", verify_wait=verify_wait),
             prediction("C", condition="NOT_PRESENT", values=[], verify_wait=verify_wait)]
    histories = {"A": [sample()]}
    provider = scripted_callback((1, histories), (15, histories))
    result = final_telemetry_result(query, provider.callback, START, TIMEOUT)
    assert_calls(provider, 2, ["A", "B", "C"])
    assert result["query_matches_predict"] is False
    assert result["telemetry"] == {"A": histories["A"], "B": [], "C": []}
    assert len(result["predict_results"]) == 3
    assert_prediction(result["predict_results"][0], query[0], "PASS", 1, histories["A"][-1])
    assert_prediction(result["predict_results"][1], query[1], "FAIL")
    assert_prediction(result["predict_results"][2], query[2], "PASS")


@pytest.mark.parametrize("verify_wait", ["VERIFY", "WAIT"])
def test_not_present_with_data_is_immediately_terminal(scripted_callback, verify_wait):
    query = [prediction(condition="NOT_PRESENT", values=[], verify_wait=verify_wait)]
    histories = {"A": [sample()]}
    provider = scripted_callback((1, histories))
    result = final_telemetry_result(query, provider.callback, START, TIMEOUT)
    assert_calls(provider, 1, ["A"])
    assert result["query_matches_predict"] is False
    assert_prediction(result["predict_results"][0], query[0], "FAIL", 1, histories["A"][-1])


@pytest.mark.parametrize("verify_wait", ["VERIFY", "WAIT"])
def test_not_present_absence_passes_only_at_deadline(scripted_callback, verify_wait):
    query = [prediction(condition="NOT_PRESENT", values=[], verify_wait=verify_wait)]
    provider = scripted_callback((1, {}), (14.999999, {"A": []}), (15, {}))
    result = final_telemetry_result(query, provider.callback, START, TIMEOUT)
    assert_calls(provider, 3, ["A"])
    assert result["query_matches_predict"] is True
    assert result["telemetry"] == {"A": []}
    assert_prediction(result["predict_results"][0], query[0], "PASS")


def test_not_present_failure_is_retained_while_histories_refresh(scripted_callback):
    query = [prediction(condition="NOT_PRESENT", values=[], verify_wait="WAIT"),
             prediction("B", verify_wait="WAIT")]
    first = sample()
    final = {"B": [sample()]}
    provider = scripted_callback((1, {"A": [first]}), (2, final))
    result = final_telemetry_result(query, provider.callback, START, TIMEOUT)
    assert_calls(provider, 2, ["A", "B"])
    assert result["query_matches_predict"] is False
    assert result["telemetry"] == {"A": [], "B": final["B"]}
    assert len(result["predict_results"]) == 2
    assert_prediction(result["predict_results"][0], query[0], "FAIL", 1, first)
    assert_prediction(result["predict_results"][1], query[1], "PASS", 1, final["B"][-1])


@pytest.mark.parametrize(
    "verify_wait, stale_status, values, expected_status",
    [("WAIT", "PASS", [0, 1], "PASS"), ("VERIFY", "FAIL", [1], "PASS"),
     ("VERIFY", "PASS", [0], "FAIL")],
)
def test_input_verification_status_does_not_control_completion(
    scripted_callback, verify_wait, stale_status, values, expected_status,
):
    query = [prediction(verify_wait=verify_wait, verification_status=stale_status)]
    original = deepcopy(query)
    polls = [(index, {"A": [sample(value) for value in values[:index]]})
             for index in range(1, len(values) + 1)]
    provider = scripted_callback(*polls)
    result = final_telemetry_result(query, provider.callback, START, TIMEOUT)
    assert_calls(provider, len(polls), ["A"])
    assert result["query_matches_predict"] is (expected_status == "PASS")
    assert_prediction(result["predict_results"][0], query[0], expected_status,
                      values[-1], polls[-1][1]["A"][-1])
    assert query == original


@pytest.mark.parametrize("verify_wait", ["VERIFY", "WAIT"])
@pytest.mark.parametrize("condition, values", [("EQUAL", [1]), ("RECORD", [])])
@pytest.mark.parametrize("elapsed, count", [(14.999999, 2), (15, 1), (15.000001, 1)])
def test_timeout_boundary_is_checked_after_callback(
    scripted_callback, verify_wait, condition, values, elapsed, count,
):
    assert steps._TELEMETRY_QUERY_MARGIN == 5
    query = [prediction(condition=condition, values=values, verify_wait=verify_wait)]
    polls = [(elapsed, {})]
    if count == 2:
        polls.append((15, {}))
    provider = scripted_callback(*polls)
    result = final_telemetry_result(query, provider.callback, START, TIMEOUT, 200)
    assert_calls(provider, count, ["A"], lookback=200)
    assert result["query_matches_predict"] is False
    assert result["telemetry"] == {"A": []}
    assert_prediction(result["predict_results"][0], query[0], "FAIL")


def test_wait_failed_comparisons_retry_until_deadline(scripted_callback):
    query = [prediction(verify_wait="WAIT")]
    polls = [(1, {"A": [sample(0)]}), (14.999999, {"A": [sample(0), sample(2)]}),
             (15, {"A": [sample(0), sample(2), sample(3)]})]
    provider = scripted_callback(*polls)
    result = final_telemetry_result(query, provider.callback, START, TIMEOUT)
    assert_calls(provider, 3, ["A"])
    assert result["query_matches_predict"] is False
    assert result["telemetry"] == polls[-1][1]
    assert_prediction(result["predict_results"][0], query[0], "FAIL", 3, polls[-1][1]["A"][-1])


def test_wait_can_pass_on_callback_that_crosses_deadline(scripted_callback, clock):
    query = [prediction(verify_wait="WAIT")]
    clock.current = START + timedelta(seconds=14)
    histories = {"A": [sample()]}
    provider = scripted_callback((16, histories))
    result = final_telemetry_result(query, provider.callback, START, TIMEOUT)
    assert_calls(provider, 1, ["A"])
    assert result["query_matches_predict"] is True
    assert_prediction(result["predict_results"][0], query[0], "PASS", 1, histories["A"][-1])


@pytest.mark.parametrize("verify_wait", ["VERIFY", "WAIT"])
@pytest.mark.parametrize("raw, status", [(None, "FAIL"), (1, "PASS"), (0, "FAIL")])
def test_historical_nonempty_query_fetches_once(scripted_callback, clock, verify_wait, raw, status):
    clock.current = START + timedelta(seconds=16)
    query = [prediction(verify_wait=verify_wait)]
    history = [] if raw is None else [sample(raw)]
    provider = scripted_callback((16, {"A": history}))
    result = final_telemetry_result(query, provider.callback, START, TIMEOUT)
    assert_calls(provider, 1, ["A"])
    assert result["query_matches_predict"] is (status == "PASS")
    assert result["telemetry"] == {"A": history}
    assert_prediction(result["predict_results"][0], query[0], status, raw,
                      history[-1] if history else None)


def test_default_start_time_is_one_captured_utc_origin(scripted_callback):
    query = [prediction("B"), prediction("A", verify_wait="WAIT"), prediction("B")]
    provider = scripted_callback((1, {"B": [sample()]}),
                                 (2, {"B": [sample()], "A": [sample()]}))
    result = final_telemetry_result(query, provider.callback, timeout=TIMEOUT, lookback=9)
    assert_calls(provider, 2, ["B", "A"], lookback=9)
    assert all(call[3].tzinfo is timezone.utc for call in provider.calls)
    assert result["query_matches_predict"] is True


def test_empty_query_succeeds_without_callback(clock):
    provider = Mock(side_effect=AssertionError("Empty query must not reach the provider"))
    assert final_telemetry_result([], provider, START, TIMEOUT) == {
        "query_matches_predict": True, "predict_results": [], "telemetry": {},
        "query_complete": True, "query_timeout": False, "predict_complete": [],
    }
    provider.assert_not_called()


@pytest.mark.parametrize("verify_wait", ["VERIFY", "WAIT"])
@pytest.mark.parametrize("condition, values", [("EQUAL", [1]), ("NOT_PRESENT", [])])
def test_evaluator_error_is_terminal_and_unsuccessful(scripted_callback, verify_wait, condition, values):
    query = [prediction(condition=condition, values=values, verify_wait=verify_wait)]
    error_result = {"telem_uuid": "A", "predict": query[0], "actual_value": None,
                    "verification_status": "ERROR", "data_present": False, "telem_details": None}
    provider = scripted_callback((1, {"A": []}))
    with patch.object(steps, "evaluate_verify_condition", return_value=error_result) as evaluate:
        result = final_telemetry_result(query, provider.callback, START, TIMEOUT)
    assert_calls(provider, 1, ["A"])
    evaluate.assert_called_once_with([], query[0], False)
    assert result["query_matches_predict"] is False
    assert result["predict_results"] == [error_result]
    assert result["telemetry"] == {"A": []}
    assert_completion(result, True, False, [True])


def test_callback_exception_propagates_without_retry(clock):
    error = RuntimeError("provider unavailable")
    provider = Mock(side_effect=error)
    with pytest.raises(RuntimeError) as raised:
        list(steps.verify_wait_telemetry([prediction()], provider, START, TIMEOUT))
    assert raised.value is error
    provider.assert_called_once_with(["A"], TIMEOUT, 0, START, steps.ReturnOn.ANY)


@pytest.mark.parametrize(
    "overrides, raw, error_type",
    [({"verification_condition": "GREATER_THAN"}, "text", ValueError),
     ({"bit_mask": "0xGG", "bit_op": "AND"}, 1, steps.InputError)],
)
def test_real_evaluator_exceptions_propagate_without_retry(scripted_callback, overrides, raw, error_type):
    provider = scripted_callback((1, {"A": [sample(raw)]}))
    with pytest.raises(error_type):
        list(steps.verify_wait_telemetry([prediction(**overrides)], provider.callback, START, TIMEOUT))
    assert_calls(provider, 1, ["A"])


def assert_completion(result, complete, timed_out, predictions):
    assert result["query_complete"] is complete
    assert result["query_timeout"] is timed_out
    assert result["predict_complete"] == predictions


@pytest.mark.parametrize("final_value, elapsed, status", [(1, 3, "PASS"), (2, 15, "FAIL")])
def test_stream_yields_each_poll_and_stops(scripted_callback, final_value, elapsed, status):
    query = [prediction(verify_wait="WAIT")]
    provider = scripted_callback((1, {}), (2, {"A": [sample(0)]}),
                                 (elapsed, {"A": [sample(final_value)]}))
    stream = steps.verify_wait_telemetry(query, provider.callback, START, TIMEOUT)
    assert provider.calls == []
    for index, expected_status in enumerate(("PENDING", "FAIL", status), start=1):
        result = next(stream)
        assert_calls(provider, index, ["A"])
        assert result["predict_results"][0]["verification_status"] == expected_status
        assert result["query_matches_predict"] is (expected_status == "PASS")
        assert_completion(result, index == 3, index == 3 and elapsed == 15, [index == 3])
    with pytest.raises(StopIteration) as stopped:
        next(stream)
    assert stopped.value.value is None
    assert_calls(provider, 3, ["A"])


def test_stream_empty_query_yields_once(clock):
    provider = Mock()
    assert list(steps.verify_wait_telemetry([], provider, START, TIMEOUT)) == [{
        "query_matches_predict": True, "predict_results": [], "telemetry": {},
        "query_complete": True, "query_timeout": False, "predict_complete": [],
    }]
    provider.assert_not_called()


def test_stream_single_terminal_poll(scripted_callback):
    provider = scripted_callback((1, {"A": [sample()]}))
    updates = list(steps.verify_wait_telemetry([prediction()], provider.callback, START, TIMEOUT))
    assert len(updates) == 1
    assert_completion(updates[0], True, False, [True])
    assert_calls(provider, 1, ["A"])


def test_stream_validation_is_lazy_and_precedes_polling(clock):
    provider = Mock()
    stream = steps.verify_wait_telemetry([prediction(dn_eu="INVALID")], provider, START, TIMEOUT)
    provider.assert_not_called()
    with pytest.raises(steps.InputError):
        next(stream)
    provider.assert_not_called()


def test_stream_captures_default_origin_on_first_iteration(clock):
    provider = Mock(return_value={"A": [sample()]})
    stream = steps.verify_wait_telemetry([prediction()], provider, timeout=TIMEOUT)
    clock.current = START + timedelta(seconds=20)
    result = next(stream)
    provider.assert_called_once_with(["A"], TIMEOUT, 0, clock.current, steps.ReturnOn.ANY)
    assert_completion(result, True, False, [True])


def test_stream_duplicate_predictions_retain_terminal_values(scripted_callback):
    query = [prediction(values=[2]), prediction("B", verify_wait="WAIT"),
             prediction(values=[8], verify_wait="WAIT"), prediction(values=[9])]
    early, late = sample(2), sample(8)
    provider = scripted_callback((1, {"A": [early]}),
                                 (2, {"A": [early, late], "B": [sample()]}))
    first, final = list(steps.verify_wait_telemetry(query, provider.callback, START, TIMEOUT))
    assert_completion(first, False, False, [True, False, False, True])
    assert_completion(final, True, False, [True, True, True, True])
    assert [item["verification_status"] for item in first["predict_results"]] == [
        "PASS", "PENDING", "FAIL", "FAIL",
    ]
    assert [item["actual_value"] for item in final["predict_results"]] == [2, 1, 8, 2]
    assert final["query_matches_predict"] is False
    assert first["telemetry"]["A"] == [early]
    assert final["telemetry"]["A"] == [early, late]


def test_stream_identical_polls_and_missing_channels_at_timeout(scripted_callback):
    query = [prediction("A", condition="NOT_PRESENT", values=[]),
             prediction("B", verify_wait="WAIT")]
    provider = scripted_callback((1, {}), (2, {}), (15, {}))
    updates = list(steps.verify_wait_telemetry(query, provider.callback, START, TIMEOUT))
    assert len(updates) == 3
    assert updates[0] == updates[1]
    for result in updates[:2]:
        assert_completion(result, False, False, [False, False])
        assert [item["verification_status"] for item in result["predict_results"]] == ["PENDING", "PENDING"]
    assert_completion(updates[-1], True, True, [True, True])
    assert [item["verification_status"] for item in updates[-1]["predict_results"]] == ["PASS", "FAIL"]
    assert updates[-1]["query_matches_predict"] is False


def test_stream_not_present_failure_remains_terminal(scripted_callback):
    query = [prediction(condition="NOT_PRESENT", values=[], verify_wait="WAIT"),
             prediction("B", verify_wait="WAIT")]
    provider = scripted_callback((1, {"A": [sample()]}), (2, {"B": [sample()]}))
    first, final = list(steps.verify_wait_telemetry(query, provider.callback, START, TIMEOUT))
    assert_completion(first, False, False, [True, False])
    assert_completion(final, True, False, [True, True])
    assert first["predict_results"][0] == final["predict_results"][0]
    assert final["telemetry"]["A"] == []


def test_stream_snapshots_are_isolated_from_provider_mutation(clock):
    query = [prediction(verify_wait="WAIT")]
    histories = {"A": [sample(0)]}
    stream = steps.verify_wait_telemetry(query, lambda *args: histories, START, TIMEOUT)
    first = next(stream)
    saved = deepcopy(first)
    histories["A"][0]["raw_value"] = 2
    histories["A"].append(sample())
    final = next(stream)
    assert first == saved
    assert final["telemetry"] == histories
    assert_completion(final, True, False, [True])
    with pytest.raises(StopIteration):
        next(stream)


def test_stream_consumer_mutations_do_not_affect_live_state(scripted_callback):
    query = [prediction(verify_wait="WAIT")]
    histories = {"A": [sample(0)]}
    final_histories = {"A": [sample()]}
    original = deepcopy((query, histories, final_histories))
    provider = scripted_callback((1, histories), (2, final_histories))
    stream = steps.verify_wait_telemetry(query, provider.callback, START, TIMEOUT)
    first = next(stream)
    first["predict_results"][0]["predict"]["verification_values"][0] = 99
    first["predict_results"][0]["telem_details"]["raw_value"] = 99
    first["telemetry"]["A"].append(sample(99))
    first["predict_complete"][0] = True
    first["predict_results"].clear()
    final = next(stream)
    assert (query, histories, final_histories) == original
    assert_prediction(final["predict_results"][0], query[0], "PASS", 1, final_histories["A"][-1])
    assert_completion(final, True, False, [True])
    assert final["telemetry"] == final_histories
    with pytest.raises(StopIteration):
        next(stream)
    assert_calls(provider, 2, ["A"])


@pytest.mark.parametrize("failure", ["provider", "evaluator"])
def test_stream_exception_after_update_propagates_without_final_event(clock, failure):
    error = RuntimeError("provider unavailable")
    provider = Mock(side_effect=[{}, error if failure == "provider" else {"A": [sample("text")]}])
    query = [prediction(condition="GREATER_THAN", verify_wait="WAIT")]
    stream = steps.verify_wait_telemetry(query, provider, START, TIMEOUT)
    first = next(stream)
    saved = deepcopy(first)
    with pytest.raises(RuntimeError if failure == "provider" else ValueError) as raised:
        next(stream)
    if failure == "provider":
        assert raised.value is error
    assert first == saved
    with pytest.raises(StopIteration):
        next(stream)
    assert provider.call_count == 2


def test_stream_close_prevents_more_polls(scripted_callback):
    provider = scripted_callback((1, {}))
    stream = steps.verify_wait_telemetry([prediction()], provider.callback, START, TIMEOUT)
    assert_completion(next(stream), False, False, [False])
    stream.close()
    with pytest.raises(StopIteration):
        next(stream)
    assert_calls(provider, 1, ["A"])


PRIOR_VALUE_INPUT = {
    "username": "test_user",
    "states": {
        "variables": {},
        "channel_variables": {"CHANNEL_NAME": 7},
        "manual_input_variables": {},
        "mil_1553_variables": {},
    },
    "inputs": {"start_time": "2026-272T18:49:45", "timeout": 60, "lookback": 30},
    "entries": [{"entry_inputs": {"telem_name": ",CHANNEL_NAME"}}],
}


def test_prior_value_read_from_states_channel_variables():
    assert steps.get_telem_prior_value(PRIOR_VALUE_INPUT, "CHANNEL_NAME") == 7


@pytest.mark.parametrize("telem_name", [
    ",CHANNEL_NAME",
    "CHANNEL_NAME,",
    "OTHER_CHANNEL_NAME",
])
def test_prior_value_requires_exact_key_match(telem_name):
    assert steps.get_telem_prior_value(PRIOR_VALUE_INPUT, telem_name) is None


@pytest.mark.parametrize("input_dict", [
    {},
    {"states": {}},
    {"states": {"channel_variables": None}},
    {"states": {"variables": {"channel_variables": {"A": 1}}}},
])
def test_prior_value_missing_state_returns_none(input_dict):
    assert steps.get_telem_prior_value(input_dict, "A") is None


def test_prior_value_preserves_falsey_values():
    input_dict = {"states": {"channel_variables": {"A": 0, "B": False, "C": None}}}
    assert steps.get_telem_prior_value(input_dict, "A") == 0
    assert steps.get_telem_prior_value(input_dict, "B") is False
    assert steps.get_telem_prior_value(input_dict, "C") is None


@pytest.mark.parametrize("input_value, field, expected", [
    ("CMD-1234,CHANNEL_A", "id", "CMD-1234"),
    ("CMD-1234,CHANNEL_A", "name", "CHANNEL_A"),
    (",CHANNEL_NAME", "name", "CHANNEL_NAME"),
    (" CMD-1234 , CHANNEL_A ", "id", "CMD-1234"),
    (" CMD-1234 , CHANNEL_A ", "name", "CHANNEL_A"),
])
def test_parse_telem_input_returns_requested_field(input_value, field, expected):
    assert steps.parse_telem_input(input_value, field) == expected


@pytest.mark.parametrize("input_value, field", [
    (",CHANNEL_NAME", "id"),
    ("CMD-1234,", "name"),
    (",", "id"),
    (",", "name"),
    ("NO_COMMA", "id"),
    ("a,b,c", "id"),
    ("a,b,c", "name"),
    ("", "id"),
    (None, "id"),
    (123, "name"),
    ("CMD-1234,CHANNEL_A", "uuid"),
    ("CMD-1234,CHANNEL_A", ""),
])
def test_parse_telem_input_rejects_missing_or_invalid(input_value, field):
    with pytest.raises(steps.InputError):
        steps.parse_telem_input(input_value, field)


DOY_START = "2026-272T18:49:45"
DOY_END = "2026-272T19:04:45"
UTC_START = datetime(2026, 9, 29, 18, 49, 45, tzinfo=timezone.utc)
UTC_END = datetime(2026, 9, 29, 19, 4, 45, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    "start_time, end_time, timeout, expected",
    [
        (DOY_START, DOY_END, None, (UTC_START, UTC_END)),
        (DOY_START, None, 900, (UTC_START, UTC_END)),
        (None, DOY_END, 900, (UTC_START, UTC_END)),
        ("2026-272T18:49:45.500", None, 1, (
            datetime(2026, 9, 29, 18, 49, 45, 500000, tzinfo=timezone.utc),
            datetime(2026, 9, 29, 18, 49, 46, 500000, tzinfo=timezone.utc),
        )),
        ("", DOY_END, 900, (UTC_START, UTC_END)),
        (DOY_START, "", 900, (UTC_START, UTC_END)),
    ],
)
def test_resolve_time_window(start_time, end_time, timeout, expected):
    query_start, query_end = steps.resolve_time_window(start_time, end_time, timeout)
    assert (query_start, query_end) == expected
    assert query_start.tzinfo is timezone.utc
    assert query_end.tzinfo is timezone.utc


@pytest.mark.parametrize(
    "start_time, end_time, timeout",
    [
        (None, None, None),
        (DOY_START, None, None),
        (None, DOY_END, None),
        (None, None, 60),
        ("", DOY_END, None),
        (DOY_START, DOY_END, 60),
        (DOY_END, DOY_START, None),
        (DOY_START, DOY_START, None),
        (DOY_START, None, 0),
        (DOY_START, None, -5),
        (None, DOY_END, -5),
        ("not a time", DOY_END, None),
        ("2026-09-29T18:49:45Z", DOY_END, None),
        ("2026-272 18:49:45", None, 60),
        (DOY_START, None, "abc"),
        (DOY_START, None, ""),
    ],
)
def test_resolve_time_window_rejects_invalid_inputs(start_time, end_time, timeout):
    with pytest.raises(steps.InputError):
        steps.resolve_time_window(start_time, end_time, timeout)


@pytest.mark.parametrize("value, expected", [
    ("12.5", 12.5),
    ("-3", -3.0),
    (7, 7.0),
    (2.5, 2.5),
    ("abc", "abc"),
    ("", ""),
    (None, None),
    ("12.5.1", "12.5.1"),
])
def test_coerce_numeric(value, expected):
    assert steps.coerce_numeric(value) == expected


def _make_input_dict(entries=None, **extra):
    input_dict = {
        'states': {'channel_variables': {'CMD-1234': 42}},
        'inputs': {},
        'entries': entries if entries is not None else [],
    }
    input_dict.update(extra)
    return input_dict


def test_init_output_dict_marks_entries_pending():
    input_dict = _make_input_dict([{'entry_inputs': {}}, {'entry_inputs': {}}])

    output_dict = steps.init_output_dict(input_dict)

    assert output_dict['custom_script_status'] == 'PENDING'
    assert [e['verification_status'] for e in output_dict['entries']] == ['PENDING'] * 2
    assert [e['entry_outputs'] for e in output_dict['entries']] == [{}, {}]


def test_init_output_dict_states_base_structure_ignores_input_content():
    input_dict = _make_input_dict()

    output_dict = steps.init_output_dict(input_dict)

    assert output_dict['states'] == {
        'variables': {},
        'channel_variables': {},
        'manual_input_variables': {},
        'mil_1553_variables': {},
    }
    # Input state content is not carried into the output skeleton
    assert output_dict['states']['channel_variables'] == {}


def test_init_output_dict_copies_entry_outputs_per_entry():
    input_dict = _make_input_dict([{'entry_inputs': {}}, {'entry_inputs': {}}])

    output_dict = steps.init_output_dict(
        input_dict, entry_outputs={'count': 0})

    first, second = output_dict['entries']
    assert first['entry_outputs'] == {'count': 0}
    first['entry_outputs']['count'] = 99
    assert second['entry_outputs'] == {'count': 0}


def test_init_output_dict_includes_outputs_when_given():
    output_dict = steps.init_output_dict(
        _make_input_dict(), outputs={'query_start': ''})

    assert output_dict['outputs'] == {'query_start': ''}
    assert 'outputs' not in steps.init_output_dict(_make_input_dict())


def test_init_output_dict_missing_entries_defaults_to_empty():
    output_dict = steps.init_output_dict({'inputs': {}})

    assert output_dict['entries'] == []


@pytest.mark.parametrize("statuses, expected", [
    (['PASS', 'PASS'], 'PASS'),
    (['PASS', 'FAIL'], 'FAIL'),
    (['FAIL', 'ERROR'], 'ERROR'),
    (['PASS', 'ERROR'], 'ERROR'),
    (['PENDING'], 'PASS'),
    ([], 'PASS'),
])
def test_aggregate_verification_status_precedence(statuses, expected):
    entries = [{'verification_status': s} for s in statuses]
    assert steps.aggregate_verification_status(entries) == expected


def test_abort_script_writes_error_output_and_exits():
    output_dict = {'custom_script_status': 'PENDING', 'entries': []}

    with patch.object(steps, 'write_output_file') as write_mock, \
            pytest.raises(SystemExit) as excinfo:
        steps.abort_script(output_dict, '/tmp/out.json', 'boom')

    assert excinfo.value.code == -1
    assert output_dict['custom_script_status'] == 'ERROR'
    assert output_dict['output_summary'] == 'boom'
    write_mock.assert_called_once_with(output_dict, '/tmp/out.json')


def _telem_req(telem_id='E-0001', dn_eu='EU', datapath='dp1'):
    return {'datapath': datapath, 'telem_id': telem_id, 'dn_eu': dn_eu}


def _telem_row(channel_id='E-0001', ert='2026-229T22:00:10.000', dn='1.0',
               eu='10.0', **extra):
    row = {'channel_id': channel_id, 'dn': dn, 'eu': eu,
           'ert': ert, 'scet': ert, 'sclk': '900.5'}
    row.update(extra)
    return row


def _event_req(key, event_name='EVT_A', datapath='dp1'):
    return {'datapath': datapath, 'event_name': event_name, 'key': key}


def _event_row(name='EVT_A', ert='2026-229T22:05:00.000', message='msg'):
    return {'name': name, 'message': message,
            'ert': ert, 'scet': ert, 'sclk': '900.5'}


def test_build_telem_series_horizontal_channel_series():
    rows = [_telem_row(ert='2026-229T22:00:10.000', eu='28.1'),
            _telem_row(ert='2026-229T22:00:20.000', eu='28.4')]

    series = steps.build_telem_series(
        [_telem_req()], {'dp1': rows}, [], {}, 'ERT')

    telem = series['telem_series']
    assert telem['timetype'] == 'ERT'
    assert telem['series'] == [{
        'name': 'E-0001', 'series_type': 'HORIZONTAL',
        'data': [('2026-229T22:00:10.000', 28.1),
                 ('2026-229T22:00:20.000', 28.4)],
        'color': steps.SERIES_COLOR_PALETTE[0],
    }]


def test_build_telem_series_dn_eu_disambiguation():
    rows = [_telem_row(dn='7', eu='28.0')]
    requests = [_telem_req(dn_eu='DN'), _telem_req(dn_eu='EU')]

    series = steps.build_telem_series(requests, {'dp1': rows}, [], {}, 'ERT')

    names = {s['name'] for s in series['telem_series']['series']}
    assert names == {'E-0001 (DN)', 'E-0001 (EU)'}


def test_build_telem_series_vertical_event_series():
    key = ('dp1', None, 'PWR_WARN', None, None)
    events = [_event_row(name='PWR_WARN', message='undervolt')]

    series = steps.build_telem_series(
        [], {}, [_event_req(key, event_name='PWR_WARN')],
        {key: events}, 'ERT')

    ev = series['telem_series']['series'][0]
    assert ev['series_type'] == 'VERTICAL'
    assert ev['name'] == 'PWR_WARN'
    assert ev['data'] == [('2026-229T22:05:00.000', 'undervolt')]


def test_build_telem_series_numeric_time_and_sorting():
    rows = [_telem_row(sclk='910.0'), _telem_row(sclk='900.5')]

    series = steps.build_telem_series([_telem_req()], {'dp1': rows}, [], {}, 'SCLK')

    data = series['telem_series']['series'][0]['data']
    assert [x for x, _ in data] == [900.5, 910.0]


def test_build_telem_series_skips_rows_without_time():
    rows = [_telem_row(ert=None), _telem_row(ert=''),
            _telem_row(ert='2026-229T22:00:10.000')]

    series = steps.build_telem_series([_telem_req()], {'dp1': rows}, [], {}, 'ERT')

    data = series['telem_series']['series'][0]['data']
    assert len(data) == 1


def test_build_telem_series_assigns_palette_colors():
    requests = [_telem_req(telem_id=f'C-{i:04d}') for i in range(12)]

    series = steps.build_telem_series(requests, {'dp1': []}, [], {}, 'ERT')

    colors = [s['color'] for s in series['telem_series']['series']]
    assert colors[:10] == steps.SERIES_COLOR_PALETTE
    assert colors[10] == steps.SERIES_COLOR_PALETTE[0]
    assert colors[11] == steps.SERIES_COLOR_PALETTE[1]


#################################################### EVR verification ####################################################

def evr_prediction(condition='EXISTS', **overrides):
    result = {
        'verification_condition': condition,
        'data_path': 'ops/flight/datapath1',
    }
    result.update(overrides)
    return result


def evr_record(name='EVT_1'):
    return {'name': name, 'level': 'ACTIVITY_LO',
            'ert': '2026-002T03:05:00.000'}


def final_evr_result(*args, **kwargs):
    return list(steps.verify_wait_evr(*args, **kwargs))[-1]


@pytest.mark.parametrize('condition', ['EXISTS', 'DOES_NOT_EXIST'])
def test_evr_predict_validation_accepts_conditions(condition):
    steps.check_evr_predict(evr_prediction(condition=condition))


def test_evr_predict_validation_accepts_condition_only():
    # Only verification_condition is required; every other field is an
    # optional provider-specific filter criterion
    steps.check_evr_predict({'verification_condition': 'EXISTS'})


@pytest.mark.parametrize('overrides', [
    {'verification_condition': 'RECORD'},
    {'verification_condition': None},
    {'verification_condition': 'exists'},
])
def test_evr_predict_validation_rejects_invalid(overrides):
    with pytest.raises(steps.InputError):
        steps.check_evr_predict(evr_prediction(**overrides))


def test_evaluate_evr_exists_with_matches_passes():
    predict = evr_prediction()
    records = [evr_record('A'), evr_record('B')]

    result = steps.evaluate_evr_condition(records, predict, False)

    assert result == {
        'predict': predict,
        'verification_status': 'PASS',
        'data_present': True,
        'match_count': 2,
        'evr_details': records[0],
    }


def test_evaluate_evr_does_not_exist_with_matches_fails():
    predict = evr_prediction(condition='DOES_NOT_EXIST')

    result = steps.evaluate_evr_condition([evr_record()], predict, False)

    assert result['verification_status'] == 'FAIL'
    assert result['data_present'] is True
    assert result['match_count'] == 1


@pytest.mark.parametrize('condition,expected', [
    ('EXISTS', 'FAIL'), ('DOES_NOT_EXIST', 'PASS')])
def test_evaluate_evr_no_matches_at_timeout(condition, expected):
    result = steps.evaluate_evr_condition(
        [], evr_prediction(condition=condition), True)

    assert result['verification_status'] == expected
    assert result['data_present'] is False
    assert result['match_count'] == 0
    assert result['evr_details'] is None


@pytest.mark.parametrize('condition', ['EXISTS', 'DOES_NOT_EXIST'])
def test_evaluate_evr_no_matches_mid_window_pending(condition):
    result = steps.evaluate_evr_condition(
        [], evr_prediction(condition=condition), False)

    assert result['verification_status'] == 'PENDING'


def test_evr_stream_validation_is_lazy_and_precedes_polling(clock):
    iterator = steps.verify_wait_evr(
        evr_prediction(verification_condition='BAD'), None)
    with pytest.raises(steps.InputError):
        next(iterator)


def test_evr_stream_callback_receives_predict(scripted_callback):
    provider = scripted_callback((0, [evr_record()]))
    predict = evr_prediction()

    list(steps.verify_wait_evr(predict, provider.callback,
                               start_time=START, timeout=TIMEOUT))

    spec, timeout, lookback, start_time, return_on = provider.calls[0]
    assert spec == predict
    assert timeout == TIMEOUT
    assert lookback == 0
    assert start_time == START
    assert return_on == steps.ReturnOn.ANY


def test_evr_stream_exists_passes_on_match(scripted_callback):
    provider = scripted_callback(
        (0, []),
        (1, [evr_record()]),
    )
    predict = evr_prediction()

    results = list(steps.verify_wait_evr(
        predict, provider.callback, start_time=START, timeout=TIMEOUT))

    assert [r['predict_result']['verification_status']
            for r in results] == ['PENDING', 'PASS']
    assert results[-1]['complete'] is True
    predict_result = results[-1]['predict_result']
    assert predict_result['evr_details']['name'] == 'EVT_1'
    assert predict_result['match_count'] == 1


def test_evr_stream_exists_fails_at_deadline(scripted_callback):
    provider = scripted_callback((0, []), (20, []))
    predict = evr_prediction()

    results = list(steps.verify_wait_evr(
        predict, provider.callback, start_time=START, timeout=TIMEOUT))

    assert [r['predict_result']['verification_status']
            for r in results] == ['PENDING', 'FAIL']
    assert results[-1]['query_timeout'] is True
    assert results[-1]['complete'] is True


def test_evr_stream_does_not_exist_fails_on_match(scripted_callback):
    provider = scripted_callback((0, [evr_record()]))
    predict = evr_prediction(condition='DOES_NOT_EXIST')

    results = list(steps.verify_wait_evr(
        predict, provider.callback, start_time=START, timeout=TIMEOUT))

    assert len(results) == 1
    assert results[0]['predict_result']['verification_status'] == 'FAIL'
    assert results[0]['complete'] is True


def test_evr_stream_does_not_exist_passes_at_deadline(scripted_callback):
    provider = scripted_callback((0, []), (1, []), (20, []))
    predict = evr_prediction(condition='DOES_NOT_EXIST')

    results = list(steps.verify_wait_evr(
        predict, provider.callback, start_time=START, timeout=TIMEOUT))

    assert [r['predict_result']['verification_status']
            for r in results] == ['PENDING', 'PENDING', 'PASS']
    assert results[-1]['query_timeout'] is True
    assert results[-1]['complete'] is True


def test_evr_stream_snapshots_are_isolated_from_provider_mutation(clock):
    shared_result = [evr_record()]

    def provider(spec, timeout, lookback, start_time, return_on):
        return shared_result

    results = list(steps.verify_wait_evr(
        evr_prediction(), provider, start_time=START, timeout=TIMEOUT))

    shared_result.clear()
    assert results[0]['evrs'] == [evr_record()]
    assert results[0]['predict_result']['evr_details'] == evr_record()


def test_evr_stream_callback_exception_propagates(clock):
    def provider(spec, timeout, lookback, start_time, return_on):
        raise RuntimeError('provider down')

    with pytest.raises(RuntimeError):
        list(steps.verify_wait_evr(
            evr_prediction(), provider, start_time=START, timeout=TIMEOUT))
