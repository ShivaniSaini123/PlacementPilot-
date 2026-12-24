"""Batch 5 offline regression tests for job-search reliability, concurrency,
timeouts, malformed payloads, deduplication precision, and pagination.
"""

import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import httpx
import pytest

from app.agents.exceptions import ToolExecutionError
from app.tools.job_enrichment import deduplicate_jobs, enrich_job_dict
from app.tools.job_search_tool import (
    BaseJobProvider,
    JoobleJobProvider,
    JoobleJobSearchTool,
    MultiProviderJobSearchService,
    RemotiveJobProvider,
    _finalize_search_payload,
)


def _jooble_resp(jobs: List[Dict[str, Any]], total: Optional[int] = None) -> httpx.MockTransport:
    return httpx.MockTransport(
        lambda req: httpx.Response(
            200,
            json={"totalCount": total if total is not None else len(jobs), "jobs": jobs},
        )
    )


def _remotive_resp(jobs: List[Dict[str, Any]], count: Optional[int] = None) -> httpx.MockTransport:
    return httpx.MockTransport(
        lambda req: httpx.Response(
            200,
            json={"job-count": count if count is not None else len(jobs), "jobs": jobs},
        )
    )


class _BarrierProvider(BaseJobProvider):
    def __init__(self, name: str, barrier: threading.Barrier, jobs: List[Dict[str, Any]]) -> None:
        self.provider_name = name
        self._barrier = barrier
        self._jobs = jobs

    def fetch_jobs(
        self,
        *,
        keywords: str,
        location: str,
        page: int = 1,
        result_on_page: int = 10,
        salary: Optional[int] = None,
    ) -> Tuple[List[Dict[str, Any]], int]:
        # Only succeeds if BOTH providers run concurrently!
        self._barrier.wait(timeout=2.0)
        return [enrich_job_dict(j) for j in self._jobs], len(self._jobs)


class _SlowProvider(BaseJobProvider):
    def __init__(self, name: str, delay_seconds: float) -> None:
        self.provider_name = name
        self._delay = delay_seconds

    def fetch_jobs(
        self,
        *,
        keywords: str,
        location: str,
        page: int = 1,
        result_on_page: int = 10,
        salary: Optional[int] = None,
    ) -> Tuple[List[Dict[str, Any]], int]:
        time.sleep(self._delay)
        return [], 0


class _CrashProvider(BaseJobProvider):
    provider_name = "CrashingProvider"

    def fetch_jobs(
        self,
        *,
        keywords: str,
        location: str,
        page: int = 1,
        result_on_page: int = 10,
        salary: Optional[int] = None,
    ) -> Tuple[List[Dict[str, Any]], int]:
        raise RuntimeError("Unexpected bug inside provider SDK")


# ---------------------------------------------------------------------------
# 1. Partial & Total Provider Failure Handling
# ---------------------------------------------------------------------------


def test_jooble_succeeds_while_remotive_fails() -> None:
    jooble = JoobleJobProvider(
        api_key="fake_jooble_key_1",
        transport=_jooble_resp(
            [
                {
                    "id": 1,
                    "title": "SDE Intern",
                    "company": "AlphaGrid",
                    "location": "Bengaluru, India",
                    "snippet": "Python FastAPI intern",
                    "salary": "₹35,000 / month",
                    "link": "https://alphagrid.example/jobs/1",
                }
            ]
        ),
    )
    remotive = RemotiveJobProvider(
        transport=httpx.MockTransport(lambda req: httpx.Response(503, text="Service Unavailable"))
    )

    payload = MultiProviderJobSearchService([jooble, remotive]).search(
        keywords="SDE intern", location="India"
    )
    assert payload.providers_queried == ["Jooble", "Remotive"]
    assert "Remotive" in payload.provider_errors
    assert "Jooble" not in payload.provider_errors
    assert payload.returned_count == 1
    assert payload.jobs[0].company == "AlphaGrid"
    assert payload.jobs[0].provider == "Jooble"


def test_remotive_succeeds_while_jooble_fails_without_leaking_key() -> None:
    secret = "super_secret_jooble_key_999"
    jooble = JoobleJobProvider(
        api_key=secret,
        transport=httpx.MockTransport(lambda req: httpx.Response(429, text="Rate limited")),
    )
    remotive = RemotiveJobProvider(
        transport=_remotive_resp(
            [
                {
                    "id": 22,
                    "title": "Backend Intern",
                    "company_name": "RemoteCloud",
                    "candidate_required_location": "Worldwide",
                    "description": "Build APIs in Python",
                    "salary": "",
                    "job_type": "internship",
                    "url": "https://remotive.example/22",
                }
            ]
        )
    )

    payload = MultiProviderJobSearchService([jooble, remotive]).search(
        keywords="backend intern", location="Remote"
    )
    assert payload.providers_queried == ["Jooble", "Remotive"]
    assert "Jooble" in payload.provider_errors
    assert secret not in payload.provider_errors["Jooble"]
    assert "Remotive" not in payload.provider_errors
    assert payload.returned_count == 1
    assert payload.jobs[0].company == "RemoteCloud"
    assert payload.jobs[0].compensation_display == "Not disclosed"


def test_both_providers_fail_raises_instead_of_empty_success() -> None:
    jooble = JoobleJobProvider(
        api_key="fake_jooble_key_2",
        transport=httpx.MockTransport(
            lambda req: (_ for _ in ()).throw(httpx.ReadTimeout("timeout", request=req))
        ),
    )
    remotive = RemotiveJobProvider(
        transport=httpx.MockTransport(lambda req: httpx.Response(500, text="Internal error"))
    )

    with pytest.raises(ToolExecutionError, match="timed out|HTTP 500"):
        MultiProviderJobSearchService([jooble, remotive]).search(
            keywords="SDE intern", location="India"
        )


def test_empty_success_distinguished_from_provider_failure() -> None:
    jooble_empty = JoobleJobProvider(api_key="fake_jooble_key_3", transport=_jooble_resp([]))
    remotive_empty = RemotiveJobProvider(transport=_remotive_resp([]))

    clean = MultiProviderJobSearchService([jooble_empty, remotive_empty]).search(
        keywords="extremely niche role", location="India"
    )
    assert clean.returned_count == 0
    assert clean.jobs == []
    assert clean.provider_errors == {}

    remotive_fail = RemotiveJobProvider(
        transport=httpx.MockTransport(lambda req: httpx.Response(502, text="Bad gateway"))
    )
    partial = MultiProviderJobSearchService([jooble_empty, remotive_fail]).search(
        keywords="extremely niche role", location="India"
    )
    assert partial.returned_count == 0
    assert partial.jobs == []
    assert "Remotive" in partial.provider_errors


# ---------------------------------------------------------------------------
# 2. Concurrency & Bounded Timeout Verification
# ---------------------------------------------------------------------------


def test_providers_execute_concurrently_and_slow_provider_times_out() -> None:
    barrier = threading.Barrier(2)
    p1 = _BarrierProvider(
        "ProviderA",
        barrier,
        [{"title": "SDE Intern", "company": "CoA", "url": "https://a.example/1", "provider": "ProviderA"}],
    )
    p2 = _BarrierProvider(
        "ProviderB",
        barrier,
        [{"title": "Backend Intern", "company": "CoB", "url": "https://b.example/2", "provider": "ProviderB"}],
    )

    res = MultiProviderJobSearchService([p1, p2], per_provider_timeout_seconds=3.0).search(
        keywords="intern", location="India"
    )
    assert res.returned_count == 2
    assert {j.company for j in res.jobs} == {"CoA", "CoB"}
    assert res.provider_errors == {}

    # Slow provider times out without blocking fast provider results
    fast = JoobleJobProvider(
        api_key="fake_fast_key",
        transport=_jooble_resp(
            [{"id": 1, "title": "Fast Intern", "company": "FastCo", "link": "https://fast.example/1"}]
        ),
    )
    slow = _SlowProvider("SlowSource", delay_seconds=1.0)
    t0 = time.monotonic()
    res_timeout = MultiProviderJobSearchService(
        [fast, slow], per_provider_timeout_seconds=0.15
    ).search(keywords="intern", location="India")
    elapsed = time.monotonic() - t0
    assert elapsed < 0.85
    assert res_timeout.returned_count == 1
    assert res_timeout.jobs[0].company == "FastCo"
    assert "timed out" in res_timeout.provider_errors["SlowSource"].lower()


def test_unexpected_provider_exception_is_isolated() -> None:
    fast = RemotiveJobProvider(
        transport=_remotive_resp(
            [{"id": 5, "title": "Python Intern", "company_name": "SafeCo", "url": "https://safe.example/5"}]
        )
    )
    res = MultiProviderJobSearchService([fast, _CrashProvider()]).search(
        keywords="python intern", location="Remote"
    )
    assert res.returned_count == 1
    assert res.jobs[0].company == "SafeCo"
    assert "CrashingProvider" in res.provider_errors


# ---------------------------------------------------------------------------
# 3. Malformed Provider Responses & Missing Fields
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, json=["not", "a", "dict"]),
        httpx.Response(200, json={"job-count": 0}),
        httpx.Response(200, json={"job-count": 1, "jobs": "not-a-list"}),
        httpx.Response(200, content=b"{invalid json"),
    ],
)
def test_remotive_malformed_responses_raise_tool_error(response: httpx.Response) -> None:
    provider = RemotiveJobProvider(transport=httpx.MockTransport(lambda req: response))
    with pytest.raises(ToolExecutionError):
        provider.fetch_jobs(keywords="backend", location="Remote")


def test_remotive_timeout_and_invalid_job_count_handled_safely() -> None:
    timeout_provider = RemotiveJobProvider(
        transport=httpx.MockTransport(
            lambda req: (_ for _ in ()).throw(httpx.ReadTimeout("timeout", request=req))
        )
    )
    with pytest.raises(ToolExecutionError, match="timed out"):
        timeout_provider.fetch_jobs(keywords="backend", location="Remote")

    bad_count_provider = RemotiveJobProvider(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                json={
                    "job-count": "not-an-int",
                    "jobs": [
                        "not-a-dict",
                        {"id": 1, "title": "   ", "company_name": "BlankTitle"},
                        {
                            "id": 2,
                            "title": "Software Engineer Intern",
                            "url": "javascript:alert(1)",
                            "company_name": None,
                            "candidate_required_location": "",
                            "description": "",
                        },
                    ],
                },
            )
        )
    )
    jobs, total = bad_count_provider.fetch_jobs(keywords="software", location="Remote")
    assert len(jobs) == 1
    assert total == 1
    assert jobs[0]["title"] == "Software Engineer Intern"
    assert jobs[0]["url"] is None
    assert jobs[0]["company"] is None
    assert jobs[0]["compensation_display"] == "Not disclosed"


def test_finalize_skips_malformed_items_and_extra_unknown_keys() -> None:
    payload = _finalize_search_payload(
        raw_dicts=[
            "not-a-dict",
            {"title": "   ", "company": "NoTitle"},
            {
                "title": "Backend Intern",
                "company": "CleanCo",
                "url": "ftp://unsupported.example/job",
                "unknown_extra_field": "should-be-dropped",
            },
        ],
        source_provider="Mixed",
        providers_queried=["Mixed"],
        provider_errors={},
        keywords="backend intern",
        location="India",
        page=1,
        result_on_page=10,
        raw_total=3,
    )
    assert payload.returned_count == 1
    assert payload.jobs[0].company == "CleanCo"
    assert payload.jobs[0].url is None


# ---------------------------------------------------------------------------
# 4. Cross-Provider Deduplication & Distinct Role Preservation
# ---------------------------------------------------------------------------


def test_cross_provider_dedup_merges_metadata_without_merging_distinct_cities_or_roles() -> None:
    j_jooble = enrich_job_dict(
        {
            "title": "Software Engineer Intern",
            "company": "Vertex Labs",
            "location": "Bengaluru, India",
            "salary": "₹45,000 / month",
            "description": "Build Python services.",
            "provider": "Jooble",
            "source": "Jooble",
            "url": "https://vertex.example/jobs/101?utm_source=jooble",
            "updated_at": None,
        }
    )
    j_remotive = enrich_job_dict(
        {
            "title": "Software Engineer Intern",
            "company": "Vertex Labs",
            "location": "Bengaluru, India",
            "salary": None,
            "description": "Build Python and Docker APIs.",
            "provider": "Remotive",
            "source": "Remotive",
            "url": "https://remotive.example/mirror/101",
            "updated_at": "2026-12-20T10:00:00Z",
        }
    )
    j_hyderabad = enrich_job_dict(
        {
            "title": "Software Engineer Intern",
            "company": "Vertex Labs",
            "location": "Hyderabad, India",
            "description": "Same title, genuinely different city opening.",
            "provider": "Jooble",
            "source": "Jooble",
            "url": "https://vertex.example/jobs/202",
        }
    )
    j_frontend = enrich_job_dict(
        {
            "title": "Frontend Engineer Intern",
            "company": "Vertex Labs",
            "location": "Bengaluru, India",
            "description": "Different role at same company & city.",
            "provider": "Jooble",
            "source": "Jooble",
            "url": "https://vertex.example/jobs/303",
        }
    )

    deduped, removed = deduplicate_jobs([j_jooble, j_remotive, j_hyderabad, j_frontend])
    assert removed == 1
    assert len(deduped) == 3

    bengaluru_swe = next(
        j for j in deduped if j["title"] == "Software Engineer Intern" and "Bengaluru" in j["location"]
    )
    # Winner keeps Jooble attribution AND backfills Remotive's updated_at + Docker tech!
    assert bengaluru_swe["provider"] == "Jooble"
    assert bengaluru_swe["salary"] == "₹45,000 / month"
    assert bengaluru_swe["updated_at"] == "2026-12-20T10:00:00Z"
    assert "Python" in bengaluru_swe["technologies"]
    assert "Docker" in bengaluru_swe["technologies"]

    assert any("Hyderabad" in j["location"] for j in deduped)
    assert any(j["title"] == "Frontend Engineer Intern" for j in deduped)


# ---------------------------------------------------------------------------
# 5. Pagination & Result Caps
# ---------------------------------------------------------------------------


def test_remotive_pagination_and_jooble_raw_cap() -> None:
    remotive_items = [
        {"id": i, "title": f"Python Intern #{i}", "company_name": f"Co{i}", "url": f"https://r.example/{i}"}
        for i in range(1, 7)
    ]
    captured_limits: List[str] = []

    def remotive_handler(req: httpx.Request) -> httpx.Response:
        captured_limits.append(req.url.params.get("limit", ""))
        return httpx.Response(200, json={"job-count": 6, "jobs": remotive_items})

    remotive = RemotiveJobProvider(transport=httpx.MockTransport(remotive_handler))
    p1_jobs, _ = remotive.fetch_jobs(keywords="python", location="Remote", page=1, result_on_page=2)
    p2_jobs, _ = remotive.fetch_jobs(keywords="python", location="Remote", page=2, result_on_page=2)
    assert [j["job_id"] for j in p1_jobs] == ["1", "2"]
    assert [j["job_id"] for j in p2_jobs] == ["3", "4"]
    assert captured_limits == ["2", "4"]

    jooble_items = [
        {"id": i, "title": f"SDE Intern #{i}", "company": f"JCo{i}", "link": f"https://j.example/{i}"}
        for i in range(1, 151)
    ]
    tool = JoobleJobSearchTool(api_key="fake_cap_key", transport=_jooble_resp(jooble_items, total=150))
    res = tool.run({"keywords": "SDE intern", "location": "India", "result_on_page": 5})
    assert res.success is True
    assert res.data["returned_count"] == 5
    assert res.data["total_count"] == 150
