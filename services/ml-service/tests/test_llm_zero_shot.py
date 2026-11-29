import httpx
import pytest
from groq import NotFoundError, RateLimitError

from ml_service.llm_zero_shot import INVALID, AnswerCache, GroqZeroShot, is_daily_limit, parse_answer

DAILY = "Rate limit reached for model `m` on tokens per day (TPD): Limit 200000, Used 199891"
MINUTE = "Rate limit reached for model `m` on tokens per minute (TPM): Limit 6000"


def _status_error(cls, code: int, message: str = "err"):
    request = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    return cls(message, response=httpx.Response(code, request=request), body=None)


def _model(replies) -> GroqZeroShot:
    """GroqZeroShot whose _ask returns (or raises) the given replies in order."""
    z = GroqZeroShot("gsk_test", model="test/model", pause_s=0)
    it = iter(replies)

    def ask(_: str) -> str:
        r = next(it)
        if isinstance(r, Exception):
            raise r
        return r

    z._ask = ask  # type: ignore[method-assign]
    return z


# ---------------------------------------------------------------- parsing


def test_valid_answer_is_accepted() -> None:
    assert parse_answer('{"product": "Mortgage"}') == "Mortgage"


def test_label_outside_allowed_list_is_invalid() -> None:
    assert parse_answer('{"product": "Bank account or service"}') == INVALID


def test_non_json_and_wrong_shape_are_invalid() -> None:
    assert parse_answer("Mortgage") == INVALID
    assert parse_answer('["Mortgage"]') == INVALID
    assert parse_answer("{}") == INVALID


# ---------------------------------------------------------------- cache and resume


def test_cache_round_trips_and_names_file_per_model(tmp_path) -> None:
    cache = AnswerCache.for_model("qwen/qwen3.8-27b", tmp_path)
    cache.add(7, "Mortgage")
    assert cache.path.name == "qwen__qwen3.8-27b.jsonl"
    reloaded = AnswerCache(cache.path)
    assert 7 in reloaded and reloaded.answers == {7: "Mortgage"}


def test_cache_keeps_token_counts_and_reads_old_rows_without_them(tmp_path) -> None:
    cache = AnswerCache(tmp_path / "c.jsonl")
    cache.path.write_text('{"complaint_id": 1, "product": "Mortgage"}\n')  # row from before tokens were kept
    cache = AnswerCache(cache.path)
    cache.add(2, "Credit card", tokens=410)
    reloaded = AnswerCache(cache.path)
    assert reloaded.answers == {1: "Mortgage", 2: "Credit card"}
    assert reloaded.tokens == {2: 410}


def test_answer_all_stores_the_tokens_of_each_reply(tmp_path) -> None:
    z = _model(['{"product": "Mortgage"}'])
    original = z._ask

    def ask(text: str) -> str:
        z.last_tokens = 377
        return original(text)

    z._ask = ask  # type: ignore[method-assign]
    cache = AnswerCache(tmp_path / "c.jsonl")
    assert z.answer_all([5], ["text"], cache)
    assert AnswerCache(cache.path).tokens == {5: 377}


def test_answers_are_cached_and_not_asked_again(tmp_path) -> None:
    cache = AnswerCache(tmp_path / "c.jsonl")
    cache.add(1, "Mortgage")
    z = _model(['{"product": "Student loan"}', "not json"])
    assert z.answer_all([1, 2, 3], ["a", "b", "c"], cache) is True
    assert cache.answers == {1: "Mortgage", 2: "Student loan", 3: INVALID}


def test_daily_limit_stops_and_keeps_progress(tmp_path) -> None:
    cache = AnswerCache(tmp_path / "c.jsonl")
    z = _model(['{"product": "Mortgage"}', _status_error(RateLimitError, 429, DAILY)])
    assert z.answer_all([1, 2, 3], ["a", "b", "c"], cache) is False
    assert AnswerCache(cache.path).answers == {1: "Mortgage"}  # complaint 3 was never asked


def test_failed_call_is_retried_next_run_not_scored(tmp_path) -> None:
    cache = AnswerCache(tmp_path / "c.jsonl")
    first = _model([_status_error(RateLimitError, 429, MINUTE), '{"product": "Mortgage"}'])
    assert first.answer_all([1, 2], ["a", "b"], cache) is False
    assert 1 not in cache
    second = _model(['{"product": "Credit card"}'])
    assert second.answer_all([1, 2], ["a", "b"], cache) is True
    assert cache.answers == {1: "Credit card", 2: "Mortgage"}


def test_config_errors_stop_the_run(tmp_path) -> None:
    z = _model([_status_error(NotFoundError, 404)])
    with pytest.raises(RuntimeError, match="GROQ_MODEL"):
        z.answer_all([1], ["a"], AnswerCache(tmp_path / "c.jsonl"))


def test_is_daily_limit() -> None:
    assert is_daily_limit(_status_error(RateLimitError, 429, DAILY))
    assert not is_daily_limit(_status_error(RateLimitError, 429, MINUTE))
    assert not is_daily_limit(ValueError("per day"))
