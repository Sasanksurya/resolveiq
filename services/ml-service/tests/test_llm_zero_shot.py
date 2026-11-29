import httpx
import pytest
from groq import NotFoundError, RateLimitError

from ml_service.llm_zero_shot import INVALID, GroqZeroShot, parse_answer


def _status_error(cls, code: int):
    request = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    return cls("err", response=httpx.Response(code, request=request), body=None)


def _model(ask) -> GroqZeroShot:
    z = GroqZeroShot("gsk_test", model="test-model", pause_s=0)
    z._ask = ask  # type: ignore[method-assign]
    return z


def test_config_errors_stop_the_run() -> None:
    def ask(_: str) -> str:
        raise _status_error(NotFoundError, 404)

    with pytest.raises(RuntimeError, match="GROQ_MODEL"):
        _model(ask).predict(["text"])


def test_rate_limit_counts_as_invalid_and_continues() -> None:
    answers = iter([_status_error(RateLimitError, 429), '{"product": "Mortgage"}'])

    def ask(_: str) -> str:
        a = next(answers)
        if isinstance(a, Exception):
            raise a
        return a

    assert _model(ask).predict(["a", "b"]) == [INVALID, "Mortgage"]


def test_valid_answer_is_accepted() -> None:
    assert parse_answer('{"product": "Mortgage"}') == "Mortgage"


def test_label_outside_allowed_list_is_invalid() -> None:
    assert parse_answer('{"product": "Bank account or service"}') == INVALID


def test_non_json_and_wrong_shape_are_invalid() -> None:
    assert parse_answer("Mortgage") == INVALID
    assert parse_answer('["Mortgage"]') == INVALID
    assert parse_answer("{}") == INVALID
