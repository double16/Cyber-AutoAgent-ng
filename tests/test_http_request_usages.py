"""Sensitive parameter-name detection masks secrets without over-masking."""

import pytest

from modules.tools.http_request_usages import (
    is_sensitive_parameter_name,
    literal,
    mask_sensitive_body_text,
    mask_sensitive_json,
    mask_sensitive_parameters,
    mask_sensitive_post_params,
    symbolic,
)


@pytest.mark.parametrize(
    "name",
    [
        "password",
        "sessionid",
        "session_id",
        "SessionId",
        "sessionkey",
        "sessiontoken",
        "userSessionId",
        "otp",
        "OTP",
        "pin",
        "user_pin",
        "mfa_code",
        "mfa",
        "credit_card",
        "creditcard",
        "creditCard",
        "ssn",
        "social_security_number",
        "socialsecuritynumber",
        "access_token",
        "api_key",
        "client_secret",
        "cvv",
    ],
)
def test_sensitive_parameter_names(name):
    assert is_sensitive_parameter_name(name) is True


@pytest.mark.parametrize(
    "name",
    [
        "",
        "position",
        "spins",
        "spin",
        "companion",
        "caption",
        "pinball",
        "api",
        "user",
        "filename",
        "q",
        "note",
        "tokenizer",
        "card",
    ],
)
def test_benign_parameter_names_are_not_sensitive(name):
    assert is_sensitive_parameter_name(name) is False


def test_non_string_names_are_not_sensitive():
    assert is_sensitive_parameter_name(None) is False
    assert is_sensitive_parameter_name(123) is False


def test_mask_sensitive_parameters_preserves_benign_and_symbolic_values():
    parameters = [
        {"name": "sessionid", "location": "query", "value": literal("LEAK-SID")},
        {"name": "otp", "location": "query", "value": literal("LEAK-OTP")},
        {"name": "position", "location": "query", "value": literal("home")},
        {"name": "spins", "location": "query", "value": literal("3")},
        {"name": "pin", "location": "query", "value": symbolic("user_input")},
    ]
    mask_sensitive_parameters(parameters)
    masked = {"state": "symbolic", "expression": "masked_sensitive"}
    assert parameters[0]["value"] == masked
    assert parameters[1]["value"] == masked
    assert parameters[2]["value"] == {"state": "literal", "value": "home"}
    assert parameters[3]["value"] == {"state": "literal", "value": "3"}
    assert parameters[4]["value"] == {"state": "symbolic", "expression": "user_input"}


def test_mask_sensitive_json_masks_nested_new_sensitive_keys():
    masked = mask_sensitive_json(
        {"password": "LEAK1", "user": "bob", "nested": [{"ssn": "LEAK2", "credit_card": "LEAK3", "note": "kept"}]}
    )
    assert masked == {
        "password": "[masked]",
        "user": "bob",
        "nested": [{"ssn": "[masked]", "credit_card": "[masked]", "note": "kept"}],
    }


def test_mask_sensitive_body_text_and_post_params_use_new_names():
    assert mask_sensitive_body_text("sessionid=LEAK1&position=home") == "sessionid=%5Bmasked%5D&position=home"
    assert mask_sensitive_body_text('{"otp": "LEAK2", "user": "bob"}') == '{"otp": "[masked]", "user": "bob"}'
    masked = mask_sensitive_post_params(
        [{"name": "mfa_code", "value": "LEAK3"}, {"name": "spins", "value": "3"}]
    )
    assert masked == [{"name": "mfa_code", "value": "[masked]"}, {"name": "spins", "value": "3"}]
