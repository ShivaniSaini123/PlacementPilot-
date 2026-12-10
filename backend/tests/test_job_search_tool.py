"""Comprehensive offline unit tests for JoobleJobSearchTool."""

import json
import traceback

import httpx
import pytest
from pydantic import SecretStr

from app.agents.exceptions import ToolExecutionError, ToolValidationError
from app.tools.job_search_tool import JoobleJobSearchTool


def _mock_transport(handler) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


def test_jooble_valid_search_normalizes_jobs_and_strips_html() -> None:
    """Valid Jooble 200 response returns normalized live jobs with metadata."""
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["method"] = request.method
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "totalCount": 42,
                "jobs": [
                    {
                        "id": 991,
                        "title": "<b>SDE Intern</b> — 2027 Batch",
                        "company": "Acme Tech",
                        "location": "Bengaluru, India",
                        "snippet": "Build <b>Python</b> &amp; backend services.&nbsp;Great team.",
                        "salary": "₹45,000 / month",
                        "type": "Internship",
                        "source": "jooble",
                        "link": "https://example.com/jobs/991",
                        "updated": "2026-12-08T10:00:00Z",
                    }
                ],
            },
        )

    tool = JoobleJobSearchTool(
        api_key=SecretStr("jooble_fake_secret_key"),
        transport=_mock_transport(handler),
    )
    result = tool.run(
        {"keywords": "SDE intern", "location": "India", "page": 2, "result_on_page": 5}
    )

    assert captured["method"] == "POST"
    assert captured["body"] == {
        "keywords": "SDE intern",
        "location": "India",
        "page": 2,
        "ResultOnPage": 5,
    }
    assert result.success is True
    data = result.data
    assert data["is_live_result"] is True
    assert data["source_provider"] == "Jooble"
    assert data["checked_at"]
    assert data["total_count"] == 42
    assert data["returned_count"] == 1
    job = data["jobs"][0]
    assert job["title"] == "SDE Intern — 2027 Batch"
    assert job["company"] == "Acme Tech"
    assert job["description"] == "Build Python & backend services. Great team."
    assert job["salary"] == "₹45,000 / month"
    assert job["url"] == "https://example.com/jobs/991"
    assert job["eligibility_verified"] is False


def test_jooble_empty_result_set_returns_zero_jobs_without_fabricating() -> None:
    """Empty Jooble response must return returned_count=0 and jobs=[]."""
    tool = JoobleJobSearchTool(
        api_key="jooble_fake_key",
        transport=_mock_transport(
            lambda req: httpx.Response(200, json={"totalCount": 0, "jobs": []})
        ),
    )

    result = tool.run({"keywords": "rare niche role", "location": "India"})
    assert result.success is True
    assert result.data["returned_count"] == 0
    assert result.data["total_count"] == 0
    assert result.data["jobs"] == []


@pytest.mark.parametrize(
    ("status_code", "expected_fragment"),
    [
        (403, "rejected the API credentials"),
        (401, "rejected the API credentials"),
        (429, "rate limit"),
        (500, "HTTP 500"),
        (502, "HTTP 502"),
    ],
)
def test_jooble_http_error_statuses_raise_sanitized_errors(
    status_code: int,
    expected_fragment: str,
) -> None:
    """HTTP 401/403/429/5xx errors must raise ToolExecutionError without exposing API key."""
    secret = "jooble_super_secret_do_not_leak"
    tool = JoobleJobSearchTool(
        api_key=secret,
        transport=_mock_transport(lambda req: httpx.Response(status_code, text="error")),
    )

    caught = None
    tb_text = ""
    try:
        tool.run({"keywords": "SDE intern", "location": "India"})
    except ToolExecutionError as exc:
        caught = exc
        tb_text = traceback.format_exc()

    assert caught is not None
    assert expected_fragment in str(caught)
    assert secret not in str(caught)
    assert secret not in tb_text


def test_jooble_timeout_and_connection_errors_hide_api_key() -> None:
    """Timeouts and network errors must not leak endpoint URLs or API keys."""
    secret = "jooble_secret_network_check"

    def raise_timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout(f"Timed out calling {request.url}", request=request)

    def raise_connect(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"DNS failure for {request.url}", request=request)

    tool_timeout = JoobleJobSearchTool(
        api_key=secret,
        transport=_mock_transport(raise_timeout),
    )
    with pytest.raises(ToolExecutionError, match="timed out") as timeout_exc:
        tool_timeout.run({"keywords": "SDE intern", "location": "India"})
    assert secret not in str(timeout_exc.value)
    assert timeout_exc.value.__cause__ is None

    tool_conn = JoobleJobSearchTool(
        api_key=secret,
        transport=_mock_transport(raise_connect),
    )
    with pytest.raises(ToolExecutionError, match="Could not connect") as conn_exc:
        tool_conn.run({"keywords": "SDE intern", "location": "India"})
    assert secret not in str(conn_exc.value)
    assert conn_exc.value.__cause__ is None


@pytest.mark.parametrize(
    ("raw_response", "expected_match"),
    [
        (httpx.Response(200, content=b"{invalid json"), "invalid JSON"),
        (httpx.Response(200, json=["not", "a", "dict"]), "unexpected response"),
        (httpx.Response(200, json={"totalCount": 1, "jobs": "not-a-list"}), "malformed jobs"),
    ],
)
def test_jooble_invalid_json_and_malformed_payloads(
    raw_response: httpx.Response,
    expected_match: str,
) -> None:
    """Invalid JSON or malformed jobs field must raise ToolExecutionError."""
    tool = JoobleJobSearchTool(
        api_key="jooble_fake_key",
        transport=_mock_transport(lambda req: raw_response),
    )
    with pytest.raises(ToolExecutionError, match=expected_match):
        tool.run({"keywords": "SDE intern", "location": "India"})


def test_jooble_rejects_invalid_arguments_and_hides_key_in_repr() -> None:
    """Invalid search args raise ToolValidationError and repr() never exposes the API key."""
    secret = "jooble_repr_secret_key"
    tool = JoobleJobSearchTool(
        api_key=secret,
        transport=_mock_transport(lambda req: httpx.Response(200, json={"jobs": []})),
    )
    assert secret not in repr(tool)

    with pytest.raises(ToolValidationError):
        tool.run({"keywords": "a", "location": "India"})

    with pytest.raises(ToolValidationError):
        tool.run({"keywords": "SDE intern", "page": 99})

    with pytest.raises(ToolValidationError):
        tool.run({"keywords": "SDE intern", "extra_field": "forbidden"})

    with pytest.raises(ValueError):
        JoobleJobSearchTool(api_key="your_jooble_api_key_here")
