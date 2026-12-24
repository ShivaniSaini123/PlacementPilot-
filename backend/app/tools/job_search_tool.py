"""Provider-agnostic live job search abstraction and Jooble REST API integration."""

import concurrent.futures
import html
import logging
import re
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from app.agents.exceptions import ToolExecutionError
from app.tools.base import BaseTool, ToolInput, ToolResult
from app.tools.job_enrichment import (
    deduplicate_jobs,
    enrich_job_dict,
    is_graduate_or_intern_query,
    is_unrelated_non_software_role,
    score_job_relevance,
)

logger = logging.getLogger(__name__)

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")
_PLACEHOLDER_KEYS = frozenset(
    {"your_jooble_api_key_here", "changeme", "replace_me"}
)
MAX_RAW_PROVIDER_JOBS = 100
DEFAULT_MAX_CONCURRENT_PROVIDERS = 4


def _build_http_timeout(timeout_seconds: float) -> httpx.Timeout:
    """Build bounded granular connect/read/write/pool timeouts for external job APIs."""
    read_timeout = max(0.5, float(timeout_seconds))
    connect_timeout = min(5.0, read_timeout)
    return httpx.Timeout(
        connect=connect_timeout,
        read=read_timeout,
        write=connect_timeout,
        pool=connect_timeout,
    )


def _clean_text(value: object, *, max_length: Optional[int] = None) -> Optional[str]:
    """Strip HTML tags and normalize whitespace from external provider text."""
    if value is None:
        return None
    text = str(value)
    text = html.unescape(_HTML_TAG_RE.sub(" ", text))
    text = _WHITESPACE_RE.sub(" ", text).strip()
    if not text:
        return None
    if max_length is not None and len(text) > max_length:
        return text[: max_length - 1].rstrip() + "…"
    return text


class NormalizedJob(BaseModel):
    """Consistent provider-independent job representation."""

    model_config = ConfigDict(extra="forbid")

    job_id: Optional[str] = None
    title: str
    company: Optional[str] = None
    location: Optional[str] = None
    description: Optional[str] = None
    salary: Optional[str] = None
    employment_type: Optional[str] = None
    role_type: str = "Not specified"
    work_mode: str = "Not specified"
    experience_level: str = "unknown"
    min_experience_years: Optional[int] = None
    experience_requirement: str = "Experience not specified"
    compensation_type: str = "unknown"
    compensation_period: str = "unknown"
    monthly_inr_min: Optional[float] = None
    monthly_inr_max: Optional[float] = None
    annual_inr_min: Optional[float] = None
    annual_inr_max: Optional[float] = None
    compensation_display: str = "Not disclosed"
    technologies: List[str] = Field(default_factory=list)
    graduation_year_eligibility: str = "Not specified"
    branch_cgpa_eligibility: str = "Not specified (Unverified)"
    link_status: str = "valid"
    link_warning: Optional[str] = None
    relevance_score: Optional[float] = None
    discovery_status: str = "new"
    source: Optional[str] = None
    provider: Optional[str] = None
    url: Optional[str] = None
    updated_at: Optional[str] = None
    is_live_result: bool = True
    eligibility_verified: bool = False


class JobSearchPayload(BaseModel):
    """Structured live job search payload returned by job search providers."""

    model_config = ConfigDict(extra="forbid")

    is_live_result: bool = True
    source_provider: str
    providers_queried: List[str] = Field(default_factory=list)
    provider_errors: Dict[str, str] = Field(default_factory=dict)
    checked_at: str
    keywords: str
    location: str
    page: int
    total_count: int
    returned_count: int
    duplicates_removed: int = 0
    filtered_out_experienced_count: int = 0
    filtered_out_non_software_count: int = 0
    jobs: List[NormalizedJob] = Field(default_factory=list)


class JoobleSearchInput(ToolInput):
    """Validated arguments for a live job search."""

    keywords: str = Field(
        ...,
        min_length=2,
        max_length=200,
        description="Job title, company, or skills to search (e.g. 'SDE intern', 'React Node.js intern').",
    )
    location: str = Field(
        default="India",
        min_length=2,
        max_length=100,
        description="Target city, region, or country (e.g. 'India', 'Bangalore').",
    )
    page: int = Field(
        default=1,
        ge=1,
        le=10,
        description="1-based pagination index for results.",
    )
    salary: Optional[int] = Field(
        default=None,
        ge=0,
        description="Optional minimum salary filter supported by Jooble.",
    )
    result_on_page: int = Field(
        default=10,
        ge=1,
        le=30,
        description="Maximum number of jobs to return per page (1-30).",
    )
    exclude_experienced: Optional[bool] = Field(
        default=None,
        description=(
            "When true, exclude senior/experienced roles requiring 2+ years of experience. "
            "Defaults to true automatically for internship, graduate, and 2027-batch searches."
        ),
    )
    work_mode: Optional[str] = Field(
        default=None,
        max_length=30,
        description="Optional work mode preference: 'Remote', 'Hybrid', or 'Onsite'.",
    )
    skills: Optional[List[str]] = Field(
        default=None,
        description="Optional required skills/technologies (e.g. ['React', 'Node.js', 'MongoDB']).",
    )
    company: Optional[str] = Field(
        default=None,
        max_length=120,
        description="Optional company name filter.",
    )
    min_stipend_inr: Optional[int] = Field(
        default=None,
        ge=0,
        description="Optional minimum monthly stipend in INR.",
    )
    min_annual_salary_inr: Optional[int] = Field(
        default=None,
        ge=0,
        description="Optional minimum annual salary in INR.",
    )
    max_annual_salary_inr: Optional[int] = Field(
        default=None,
        ge=0,
        description="Optional maximum annual salary in INR.",
    )


class BaseJobProvider(ABC):
    """Provider-agnostic interface for pluggable legitimate job search APIs."""

    provider_name: str = "unknown"

    @abstractmethod
    def fetch_jobs(
        self,
        *,
        keywords: str,
        location: str,
        page: int = 1,
        result_on_page: int = 10,
        salary: Optional[int] = None,
    ) -> Tuple[List[Dict[str, Any]], int]:
        """Query the provider and return (enriched_job_dicts, total_count)."""


class RemotiveJobProvider(BaseJobProvider):
    """Optional legitimate provider using Remotive's public remote software jobs JSON API."""

    provider_name = "Remotive"

    def __init__(
        self,
        *,
        base_url: str = "https://remotive.com/api/remote-jobs",
        timeout_seconds: float = 10.0,
        transport: Optional[httpx.BaseTransport] = None,
    ) -> None:
        self._base_url = base_url.strip().rstrip("/")
        self._timeout_seconds = timeout_seconds
        self._transport = transport

    def fetch_jobs(
        self,
        *,
        keywords: str,
        location: str,
        page: int = 1,
        result_on_page: int = 10,
        salary: Optional[int] = None,
    ) -> Tuple[List[Dict[str, Any]], int]:
        safe_page = max(int(page), 1)
        safe_limit = min(max(int(result_on_page), 1), 30)
        fetch_limit = min(safe_page * safe_limit, MAX_RAW_PROVIDER_JOBS)
        params = {"search": keywords, "limit": fetch_limit}
        try:
            with httpx.Client(
                timeout=_build_http_timeout(self._timeout_seconds),
                transport=self._transport,
            ) as client:
                response = client.get(self._base_url, params=params)
            if response.status_code == 429:
                raise ToolExecutionError("Remotive API rate limit reached.") from None
            if response.status_code != 200:
                raise ToolExecutionError(f"Remotive API returned HTTP {response.status_code}.") from None
            payload = response.json()
        except ToolExecutionError:
            raise
        except httpx.TimeoutException:
            raise ToolExecutionError("Remotive job search request timed out.") from None
        except httpx.RequestError:
            raise ToolExecutionError("Could not connect to Remotive job search API.") from None
        except ValueError:
            raise ToolExecutionError("Remotive returned an invalid JSON response.") from None

        if not isinstance(payload, dict):
            raise ToolExecutionError("Remotive returned an unexpected response structure.")
        if "jobs" not in payload or not isinstance(payload.get("jobs"), list):
            raise ToolExecutionError("Remotive returned a malformed jobs list.")

        raw_jobs = payload["jobs"]
        offset = (safe_page - 1) * safe_limit
        page_slice = raw_jobs[offset : offset + safe_limit]

        enriched: List[Dict[str, Any]] = []
        for item in page_slice:
            if not isinstance(item, dict):
                continue
            title = _clean_text(item.get("title"), max_length=200)
            if not title:
                continue
            raw_url = _clean_text(item.get("url"))
            if raw_url and not raw_url.startswith(("http://", "https://")):
                raw_url = None
            loc = _clean_text(item.get("candidate_required_location"), max_length=160) or "Remote"
            if "remote" not in loc.lower():
                loc = f"Remote ({loc})"
            base_dict = {
                "job_id": str(item.get("id")) if item.get("id") is not None else None,
                "title": title,
                "company": _clean_text(item.get("company_name"), max_length=160),
                "location": loc,
                "description": _clean_text(item.get("description"), max_length=450),
                "salary": _clean_text(item.get("salary"), max_length=120),
                "employment_type": _clean_text(item.get("job_type"), max_length=80),
                "source": "Remotive",
                "provider": self.provider_name,
                "url": raw_url,
                "updated_at": _clean_text(item.get("publication_date"), max_length=64),
                "is_live_result": True,
                "eligibility_verified": False,
            }
            enriched.append(enrich_job_dict(base_dict))

        raw_total = payload.get("job-count", len(enriched))
        try:
            total_count = int(raw_total)
        except (TypeError, ValueError):
            total_count = len(enriched)
        return enriched, max(total_count, len(enriched))


class JoobleJobProvider(BaseJobProvider):
    """Provider client for the official Jooble REST API with strict secret isolation."""

    provider_name = "Jooble"

    def __init__(
        self,
        api_key: Union[str, SecretStr],
        *,
        base_url: str = "https://in.jooble.org/api",
        timeout_seconds: float = 12.0,
        transport: Optional[httpx.BaseTransport] = None,
    ) -> None:
        raw_key = (
            api_key.get_secret_value()
            if isinstance(api_key, SecretStr)
            else str(api_key or "")
        ).strip()
        if not raw_key or raw_key.lower() in _PLACEHOLDER_KEYS:
            raise ValueError("A valid Jooble API key is required.")

        cleaned_base = (base_url or "").strip().rstrip("/")
        if not cleaned_base.startswith("https://"):
            raise ValueError("Jooble base_url must use https://.")

        self._api_key = SecretStr(raw_key)
        self._base_url = cleaned_base
        self._timeout_seconds = timeout_seconds
        self._transport = transport

    def __repr__(self) -> str:
        return (
            f"JoobleJobProvider(provider={self.provider_name!r}, "
            f"base_url={self._base_url!r})"
        )

    def fetch_jobs(
        self,
        *,
        keywords: str,
        location: str,
        page: int = 1,
        result_on_page: int = 10,
        salary: Optional[int] = None,
    ) -> Tuple[List[Dict[str, Any]], int]:
        safe_page = max(int(page), 1)
        safe_limit = min(max(int(result_on_page), 1), 30)
        request_payload: Dict[str, Any] = {
            "keywords": keywords,
            "location": location,
            "page": safe_page,
            "ResultOnPage": safe_limit,
        }
        if salary is not None:
            request_payload["salary"] = salary

        # Extract the secret only at request time and never include the URL in errors.
        endpoint_url = f"{self._base_url}/{self._api_key.get_secret_value()}"

        try:
            with httpx.Client(
                timeout=_build_http_timeout(self._timeout_seconds),
                transport=self._transport,
            ) as client:
                response = client.post(
                    endpoint_url,
                    json=request_payload,
                    headers={"Content-Type": "application/json"},
                )

            if response.status_code in (401, 403):
                raise ToolExecutionError(
                    "Jooble rejected the API credentials. Verify the configured key and region."
                ) from None

            if response.status_code == 429:
                raise ToolExecutionError(
                    "Jooble API rate limit reached. Please retry later."
                ) from None

            if response.status_code != 200:
                raise ToolExecutionError(
                    f"Jooble job search failed with HTTP {response.status_code}."
                ) from None

            result = response.json()
        except ToolExecutionError:
            raise
        except httpx.TimeoutException:
            raise ToolExecutionError("Jooble job search request timed out.") from None
        except httpx.RequestError:
            raise ToolExecutionError("Could not connect to Jooble job search API.") from None
        except ValueError:
            raise ToolExecutionError("Jooble returned an invalid JSON response.") from None

        if not isinstance(result, dict):
            raise ToolExecutionError("Jooble returned an unexpected response structure.")

        raw_jobs = result.get("jobs")
        if raw_jobs is None:
            raw_jobs = []
        if not isinstance(raw_jobs, list):
            raise ToolExecutionError("Jooble returned a malformed jobs list.")

        enriched: List[Dict[str, Any]] = []
        for raw_job in raw_jobs[:MAX_RAW_PROVIDER_JOBS]:
            if not isinstance(raw_job, dict):
                continue
            title = _clean_text(raw_job.get("title"), max_length=200)
            if not title:
                continue
            raw_url = _clean_text(raw_job.get("link"))
            if raw_url and not raw_url.startswith(("http://", "https://")):
                raw_url = None
            raw_id = raw_job.get("id")
            base_dict = {
                "job_id": str(raw_id) if raw_id is not None else None,
                "title": title,
                "company": _clean_text(raw_job.get("company"), max_length=160),
                "location": _clean_text(raw_job.get("location"), max_length=160),
                "description": _clean_text(raw_job.get("snippet"), max_length=450),
                "salary": _clean_text(raw_job.get("salary"), max_length=120),
                "employment_type": _clean_text(raw_job.get("type"), max_length=80),
                "source": _clean_text(raw_job.get("source"), max_length=120) or self.provider_name,
                "provider": self.provider_name,
                "url": raw_url,
                "updated_at": _clean_text(raw_job.get("updated"), max_length=64),
                "is_live_result": True,
                "eligibility_verified": False,
            }
            enriched.append(enrich_job_dict(base_dict))

        raw_total = result.get("totalCount", len(enriched))
        try:
            total_count = int(raw_total)
        except (TypeError, ValueError):
            total_count = len(enriched)
        return enriched, max(total_count, len(enriched))


class MultiProviderJobSearchService:
    """Aggregates, normalizes, deduplicates, and ranks results concurrently across pluggable providers."""

    def __init__(
        self,
        providers: Sequence[BaseJobProvider],
        *,
        per_provider_timeout_seconds: float = 15.0,
        max_workers: int = DEFAULT_MAX_CONCURRENT_PROVIDERS,
    ) -> None:
        self._providers = list(providers)
        self._per_provider_timeout_seconds = max(0.05, float(per_provider_timeout_seconds))
        self._max_workers = max(1, int(max_workers))

    def search(
        self,
        *,
        keywords: str,
        location: str = "India",
        page: int = 1,
        result_on_page: int = 10,
        salary: Optional[int] = None,
        exclude_experienced: Optional[bool] = None,
        work_mode: Optional[str] = None,
        skills: Optional[Sequence[str]] = None,
        company: Optional[str] = None,
        min_stipend_inr: Optional[int] = None,
        min_annual_salary_inr: Optional[int] = None,
        max_annual_salary_inr: Optional[int] = None,
    ) -> JobSearchPayload:
        all_jobs: List[Dict[str, Any]] = []
        providers_queried: List[str] = [p.provider_name for p in self._providers]
        provider_errors: Dict[str, str] = {}
        total_count = 0

        if len(self._providers) == 1:
            provider = self._providers[0]
            try:
                p_jobs, p_total = provider.fetch_jobs(
                    keywords=keywords,
                    location=location,
                    page=page,
                    result_on_page=result_on_page,
                    salary=salary,
                )
                all_jobs.extend(p_jobs)
                try:
                    total_count += max(int(p_total), 0)
                except (TypeError, ValueError):
                    total_count += len(p_jobs)
            except ToolExecutionError as exc:
                provider_errors[provider.provider_name] = str(exc)
            except Exception:
                logger.warning("Unexpected error from job provider %s", provider.provider_name)
                provider_errors[provider.provider_name] = f"{provider.provider_name} job search failed unexpectedly."
        elif len(self._providers) > 1:
            worker_count = min(len(self._providers), self._max_workers)
            executor = concurrent.futures.ThreadPoolExecutor(max_workers=worker_count)
            futures: List[Tuple[BaseJobProvider, concurrent.futures.Future]] = []
            try:
                for provider in self._providers:
                    fut = executor.submit(
                        provider.fetch_jobs,
                        keywords=keywords,
                        location=location,
                        page=page,
                        result_on_page=result_on_page,
                        salary=salary,
                    )
                    futures.append((provider, fut))
                _, not_done = concurrent.futures.wait(
                    [f for _, f in futures],
                    timeout=self._per_provider_timeout_seconds,
                )
                for provider, fut in futures:
                    if fut in not_done:
                        fut.cancel()
                        provider_errors[provider.provider_name] = (
                            f"{provider.provider_name} job search request timed out."
                        )
                        continue
                    try:
                        p_jobs, p_total = fut.result(timeout=0)
                        if isinstance(p_jobs, list):
                            all_jobs.extend(p_jobs)
                            try:
                                total_count += max(int(p_total), 0)
                            except (TypeError, ValueError):
                                total_count += len(p_jobs)
                        else:
                            provider_errors[provider.provider_name] = (
                                f"{provider.provider_name} returned a malformed jobs list."
                            )
                    except ToolExecutionError as exc:
                        provider_errors[provider.provider_name] = str(exc)
                    except Exception:
                        logger.warning("Unexpected error from job provider %s", provider.provider_name)
                        provider_errors[provider.provider_name] = (
                            f"{provider.provider_name} job search failed unexpectedly."
                        )
            finally:
                executor.shutdown(wait=False, cancel_futures=True)

        if self._providers and len(provider_errors) == len(self._providers):
            first_err = next(iter(provider_errors.values()))
            raise ToolExecutionError(first_err)

        return _finalize_search_payload(
            raw_dicts=all_jobs,
            source_provider=", ".join(providers_queried) or "unknown",
            providers_queried=providers_queried,
            provider_errors=provider_errors,
            keywords=keywords,
            location=location,
            page=page,
            result_on_page=result_on_page,
            raw_total=total_count,
            exclude_experienced=exclude_experienced,
            work_mode=work_mode,
            skills=skills,
            company=company,
            min_stipend_inr=min_stipend_inr,
            min_annual_salary_inr=min_annual_salary_inr,
            max_annual_salary_inr=max_annual_salary_inr,
        )


_NORMALIZED_JOB_FIELDS = frozenset(NormalizedJob.model_fields.keys())


def _build_normalized_job(item: Any) -> Optional[NormalizedJob]:
    """Safely validate and coerce one raw job dict without crashing on malformed provider fields."""
    if not isinstance(item, dict):
        return None
    title = _clean_text(item.get("title"), max_length=200)
    if not title:
        return None
    cleaned = {k: v for k, v in item.items() if k in _NORMALIZED_JOB_FIELDS}
    cleaned["title"] = title
    raw_url = cleaned.get("url")
    if raw_url is not None:
        url_str = _clean_text(raw_url)
        cleaned["url"] = url_str if (url_str and url_str.startswith(("http://", "https://"))) else None
    try:
        return NormalizedJob(**cleaned)
    except (ValidationError, TypeError, ValueError):
        logger.warning("Skipping malformed job listing during normalization.")
        return None


def _finalize_search_payload(
    *,
    raw_dicts: List[Dict[str, Any]],
    source_provider: str,
    providers_queried: List[str],
    provider_errors: Dict[str, str],
    keywords: str,
    location: str,
    page: int,
    result_on_page: int,
    raw_total: Any,
    exclude_experienced: Optional[bool] = None,
    work_mode: Optional[str] = None,
    skills: Optional[Sequence[str]] = None,
    company: Optional[str] = None,
    min_stipend_inr: Optional[int] = None,
    min_annual_salary_inr: Optional[int] = None,
    max_annual_salary_inr: Optional[int] = None,
) -> JobSearchPayload:
    """Deduplicate, filter, rank, and package normalized live search results."""
    deduped_dicts, duplicates_removed = deduplicate_jobs(raw_dicts)

    company_q = company.strip().lower() if company and company.strip() else None
    work_mode_q = work_mode.strip().lower() if work_mode and work_mode.strip() else None
    skill_tokens = [s.strip().lower() for s in (skills or []) if str(s).strip()]

    filtered: List[Dict[str, Any]] = []
    filtered_out_experienced = 0
    filtered_out_non_software = 0
    should_exclude_experienced = (
        exclude_experienced
        if exclude_experienced is not None
        else is_graduate_or_intern_query(keywords)
    )

    for item in deduped_dicts:
        if should_exclude_experienced and item.get("experience_level") == "experienced":
            filtered_out_experienced += 1
            continue
        if is_unrelated_non_software_role(str(item.get("title") or ""), item.get("description")):
            # Exclude clearly unrelated sales/BPO/HR postings on software searches
            if any(
                kw in keywords.lower()
                for kw in ("sde", "software", "developer", "engineer", "backend", "frontend", "full", "web", "intern")
            ):
                filtered_out_non_software += 1
                continue
        if company_q:
            comp_val = str(item.get("company") or "").lower()
            if company_q not in comp_val:
                continue
        if work_mode_q:
            wm = str(item.get("work_mode") or "").lower()
            loc_str = str(item.get("location") or "").lower()
            if work_mode_q != wm and work_mode_q not in loc_str:
                continue
        if skill_tokens:
            haystack = " ".join(
                [
                    str(item.get("title") or "").lower(),
                    str(item.get("description") or "").lower(),
                    " ".join(str(t).lower() for t in (item.get("technologies") or [])),
                ]
            )
            if not all(tok in haystack for tok in skill_tokens):
                continue
        if min_stipend_inr is not None:
            comp_type = item.get("compensation_type")
            monthly_max = item.get("monthly_inr_max")
            if comp_type not in ("stipend", "monthly_salary") or monthly_max is None or float(monthly_max) < min_stipend_inr:
                continue
        if min_annual_salary_inr is not None or max_annual_salary_inr is not None:
            annual_max = item.get("annual_inr_max")
            if annual_max is None:
                continue
            if min_annual_salary_inr is not None and float(annual_max) < min_annual_salary_inr:
                continue
            if max_annual_salary_inr is not None and float(annual_max) > max_annual_salary_inr:
                continue

        item["relevance_score"] = score_job_relevance(
            item,
            keywords,
            preferred_location=location,
            preferred_work_mode=work_mode,
            required_skills=skill_tokens,
            min_stipend_inr=min_stipend_inr,
        )
        filtered.append(item)

    if should_exclude_experienced:
        filtered.sort(
            key=lambda item: (
                0 if item.get("experience_level") == "entry_or_internship" else 1,
                -(item.get("relevance_score") or 0.0),
            )
        )
    else:
        filtered.sort(key=lambda item: -(item.get("relevance_score") or 0.0))

    safe_limit = min(max(int(result_on_page), 1), 30)
    normalized_jobs: List[NormalizedJob] = []
    for item in filtered:
        if len(normalized_jobs) >= safe_limit:
            break
        norm = _build_normalized_job(item)
        if norm is not None:
            normalized_jobs.append(norm)

    try:
        total_count = max(int(raw_total), len(normalized_jobs))
    except (TypeError, ValueError):
        total_count = len(normalized_jobs)

    return JobSearchPayload(
        is_live_result=True,
        source_provider=source_provider,
        providers_queried=providers_queried,
        provider_errors=provider_errors,
        checked_at=datetime.now(timezone.utc).isoformat(),
        keywords=keywords,
        location=location,
        page=page,
        total_count=total_count,
        returned_count=len(normalized_jobs),
        duplicates_removed=duplicates_removed,
        filtered_out_experienced_count=filtered_out_experienced,
        filtered_out_non_software_count=filtered_out_non_software,
        jobs=normalized_jobs,
    )


class BaseJobSearchTool(BaseTool, ABC):
    """Base abstraction for pluggable live job search providers."""

    provider_name: str = "unknown"


class JoobleJobSearchTool(BaseJobSearchTool):
    """Search live job and internship openings via the official Jooble REST API."""

    name = "search_live_jobs"
    provider_name = "Jooble"
    description = (
        "Search live job and internship openings via Jooble. Use this when the user "
        "asks to find jobs, internships, company hiring openings, locations, salaries/stipends, "
        "or job posting links. Returns live listings (not verified campus eligibility cutoffs)."
    )
    input_schema = JoobleSearchInput

    def __init__(
        self,
        api_key: Union[str, SecretStr],
        *,
        base_url: str = "https://in.jooble.org/api",
        timeout_seconds: float = 12.0,
        transport: Optional[httpx.BaseTransport] = None,
    ) -> None:
        self._provider = JoobleJobProvider(
            api_key=api_key,
            base_url=base_url,
            timeout_seconds=timeout_seconds,
            transport=transport,
        )
        self._api_key = self._provider._api_key
        self._base_url = self._provider._base_url
        self._timeout_seconds = self._provider._timeout_seconds
        self._transport = self._provider._transport

    def __repr__(self) -> str:
        return (
            f"JoobleJobSearchTool(provider={self.provider_name!r}, "
            f"base_url={self._base_url!r})"
        )

    def execute(self, arguments: BaseModel) -> ToolResult:
        assert isinstance(arguments, JoobleSearchInput)

        keywords = arguments.keywords.strip()
        location = arguments.location.strip()
        if len(keywords) < 2:
            raise ToolExecutionError("Search keywords must contain at least 2 characters.")
        if len(location) < 2:
            raise ToolExecutionError("Search location must contain at least 2 characters.")

        raw_dicts, raw_total = self._provider.fetch_jobs(
            keywords=keywords,
            location=location,
            page=arguments.page,
            result_on_page=arguments.result_on_page,
            salary=arguments.salary,
        )

        payload = _finalize_search_payload(
            raw_dicts=raw_dicts,
            source_provider=self.provider_name,
            providers_queried=[self.provider_name],
            provider_errors={},
            keywords=keywords,
            location=location,
            page=arguments.page,
            result_on_page=arguments.result_on_page,
            raw_total=raw_total,
            exclude_experienced=arguments.exclude_experienced,
            work_mode=arguments.work_mode,
            skills=arguments.skills,
            company=arguments.company,
            min_stipend_inr=arguments.min_stipend_inr,
            min_annual_salary_inr=arguments.min_annual_salary_inr,
            max_annual_salary_inr=arguments.max_annual_salary_inr,
        )

        return ToolResult(
            tool_name=self.name,
            success=True,
            data=payload.model_dump(mode="json"),
        )
