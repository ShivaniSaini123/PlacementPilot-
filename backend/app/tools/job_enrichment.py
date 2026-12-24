"""Deterministic job enrichment, experience classification, compensation parsing, and deduplication.

All rules in this module are deterministic Python functions — never LLM guesses.
"""

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

# ---------------------------------------------------------------------------
# Experience classification patterns
# ---------------------------------------------------------------------------

_SENIOR_TITLE_RE = re.compile(
    r"\b("
    r"senior|sr\.?|staff|principal|lead|tech\s+lead|team\s+lead|architect|"
    r"manager|engineering\s+manager|director|vp|vice\s+president|head\s+of|"
    r"sde\s*(?:ii|iii|iv|2|3|4)|software\s+engineer\s*(?:ii|iii|iv|2|3|4)|"
    r"l4|l5|l6|mid[- ]senior|experienced|specialist\s*(?:ii|iii)"
    r")\b",
    re.IGNORECASE,
)

_ENTRY_INTERN_RE = re.compile(
    r"\b("
    r"intern|internship|trainee|apprentice|fresher|freshers|new\s+grad|"
    r"graduate\s+(?:engineer|developer|software|sde|trainee|program|role|intern)|"
    r"entry[- ]level|campus\s+hire|student|university\s+grad|"
    r"sde\s*(?:1|i)\b|software\s+engineer\s*(?:1|i)\b|junior|jr\.?|"
    r"2026\s*(?:batch|grad|graduate)|2027\s*(?:batch|grad|graduate)|"
    r"2028\s*(?:batch|grad|graduate)|class\s+of\s+202[6-8]"
    r")\b",
    re.IGNORECASE,
)

_INTERNSHIP_RE = re.compile(r"\b(intern|internship|summer\s+intern|winter\s+intern)\b", re.IGNORECASE)
_CONTRACT_RE = re.compile(r"\b(contract|freelance|temporary|part[- ]time)\b", re.IGNORECASE)
_FULLTIME_RE = re.compile(r"\b(full[- ]time|permanent|regular)\b", re.IGNORECASE)
_REMOTE_MODE_RE = re.compile(r"\b(remote|work\s+from\s+home|wfh|anywhere)\b", re.IGNORECASE)
_HYBRID_MODE_RE = re.compile(r"\b(hybrid)\b", re.IGNORECASE)
_ONSITE_MODE_RE = re.compile(r"\b(on[- ]?site|in[- ]?office|work\s+from\s+office|wfo)\b", re.IGNORECASE)

_SOFTWARE_ROLE_RE = re.compile(
    r"\b("
    r"sde|software|developer|engineer|backend|back[- ]end|frontend|front[- ]end|"
    r"full[- ]?stack|web\s+dev|application\s+dev|devops|cloud|data\s+engineer|"
    r"ml\s+engineer|machine\s+learning|ai\s+engineer|qa|sdet|mobile|android|ios|"
    r"python|java|javascript|typescript|react|node\.?js|golang|rust|c\+\+|fastapi|django|spring"
    r")\b",
    re.IGNORECASE,
)
_NON_SOFTWARE_ROLE_RE = re.compile(
    r"\b("
    r"telecaller|bpo|voice\s+process|call\s+center|delivery\s+boy|driver|"
    r"sales\s+executive|field\s+sales|business\s+development\s+executive|bde|"
    r"recruiter|talent\s+acquisition|hr\s+intern|human\s+resources|"
    r"digital\s+marketing|seo\s+executive|social\s+media\s+manager|content\s+writer|"
    r"graphic\s+designer|video\s+editor|accountant|chartered\s+accountant|nurse|pharmacist|teacher|tutor"
    r")\b",
    re.IGNORECASE,
)

# Company-age patterns to ignore when scanning for candidate experience years
_COMPANY_AGE_RE = re.compile(
    r"\b(?:for\s+(?:over\s+)?|over\s+|more\s+than\s+|nearly\s+|almost\s+|since\s+|founded\s+|established\s+)"
    r"\d{1,2}\+?\s*(?:years?|yrs?)\s*(?:of\s+(?:excellence|innovation|leadership|history|business|operation)|in\s+(?:business|the\s+industry|operation))?",
    re.IGNORECASE,
)

# Candidate experience requirement patterns (captures minimum required years)
_EXP_YEAR_PATTERNS = (
    re.compile(
        r"\b(?:minimum|min\.?|at\s+least|requires?|requiring|need|with|having)\s+"
        r"(\d{1,2})\s*(?:\+|to|-|–)?\s*(?:\d{1,2})?\s*(?:years?|yrs?)\s*(?:of\s+)?(?:experience|exp\.?|hands[- ]on|relevant|professional|industry|software)?",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(\d{1,2})\s*(?:\+|to|-|–)\s*(?:(\d{1,2})\s*)?(?:years?|yrs?)\s*"
        r"(?:of\s+)?(?:experience|exp\.?|hands[- ]on|relevant|professional|work|industry|in\s+software|in\s+backend|in\s+full[- ]?stack|developing|building)",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bexperience\s*[:\-]?\s*(\d{1,2})\s*(?:\+|to|-|–)?\s*(?:\d{1,2})?\s*(?:years?|yrs?)",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(\d{1,2})\+\s*(?:years?|yrs?)\b",
        re.IGNORECASE,
    ),
)

_GRADUATE_QUERY_RE = re.compile(
    r"\b(intern|internship|interns|2026|2027|2028|fresher|freshers|graduate|new\s+grad|entry[- ]level|campus|student)\b",
    re.IGNORECASE,
)

# ---------------------------------------------------------------------------
# Compensation parsing patterns
# ---------------------------------------------------------------------------

_YEARLY_UNIT_RE = re.compile(
    r"\b(lpa|lac|lacs|lakh|lakhs|per\s+year|per\s+annum|annum|yearly|annual|p\.?\s*a\.?|ctc)\b|/year\b|/yr\b",
    re.IGNORECASE,
)
_MONTHLY_UNIT_RE = re.compile(
    r"\b(per\s+month|monthly|p\.?\s*m\.?|stipend)\b|/month\b|/mo\b",
    re.IGNORECASE,
)
_HOURLY_UNIT_RE = re.compile(
    r"\b(per\s+hour|hourly|p\.?\s*h\.?)\b|/hour\b|/hr\b",
    re.IGNORECASE,
)
_USD_RE = re.compile(r"(\$|usd\b)", re.IGNORECASE)
_INR_RE = re.compile(r"(₹|rs\.?|inr\b|lpa\b|lakh|lakhs|lac\b)", re.IGNORECASE)

_NUMBER_WITH_UNIT_RE = re.compile(
    r"(\d[\d,]*(?:\.\d+)?)\s*(k|lpa|lac|lacs|lakh|lakhs)?\b",
    re.IGNORECASE,
)

# Explicit compensation snippets inside descriptions (strictly currency/unit anchored so years like 2027 never match)
_DESC_COMP_SNIPPET_RE = re.compile(
    r"(?:"
    r"(?:₹|rs\.?\s*|inr\s*)\d[\d,]*(?:\.\d+)?\s*(?:k|lpa|lakh|lakhs|lac)?(?:\s*[-–to]+\s*(?:₹|rs\.?\s*|inr\s*)?\d[\d,]*(?:\.\d+)?\s*(?:k|lpa|lakh|lakhs|lac)?)?(?:\s*(?:/\s*(?:month|mo|year|yr|hour|hr)|per\s+(?:month|year|annum|hour)|monthly|yearly|p\.?m\.?|p\.?a\.?))?"
    r"|"
    r"stipend(?:\s+of|\s*[:\-])?\s*(?:up\s+to\s+)?(?:₹|rs\.?\s*|inr\s*)?\d[\d,]*(?:\.\d+)?\s*k?(?:\s*[-–to]+\s*(?:₹|rs\.?\s*|inr\s*)?\d[\d,]*(?:\.\d+)?\s*k?)?(?:\s*(?:/\s*(?:month|mo)|per\s+month|monthly))?"
    r"|"
    r"\d+(?:\.\d+)?(?:\s*[-–to]+\s*\d+(?:\.\d+)?)?\s*(?:lpa|lakhs?\s*(?:per\s+annum|p\.?a\.?)?)"
    r")",
    re.IGNORECASE,
)

# ---------------------------------------------------------------------------
# Technology extraction dictionary
# ---------------------------------------------------------------------------

_TECH_PATTERNS: Tuple[Tuple[str, re.Pattern], ...] = (
    ("Python", re.compile(r"\bpython\b", re.IGNORECASE)),
    ("Java", re.compile(r"\bjava\b(?!script)", re.IGNORECASE)),
    ("C++", re.compile(r"(?:^|[\s,/(])c\+\+(?:$|[\s,/.)])", re.IGNORECASE)),
    ("C#", re.compile(r"(?:^|[\s,/(])c#(?:$|[\s,/.)])", re.IGNORECASE)),
    ("JavaScript", re.compile(r"\b(?:javascript|js)\b", re.IGNORECASE)),
    ("TypeScript", re.compile(r"\b(?:typescript|ts)\b", re.IGNORECASE)),
    ("Go", re.compile(r"\b(?:golang|go\s+developer|go\s+backend)\b", re.IGNORECASE)),
    ("Rust", re.compile(r"\brust\b", re.IGNORECASE)),
    ("React", re.compile(r"\breact(?:\.?js)?\b", re.IGNORECASE)),
    ("Next.js", re.compile(r"\bnext\.?js\b", re.IGNORECASE)),
    ("Angular", re.compile(r"\bangular\b", re.IGNORECASE)),
    ("Vue.js", re.compile(r"\bvue(?:\.?js)?\b", re.IGNORECASE)),
    ("Node.js", re.compile(r"\bnode(?:\.?js)?\b", re.IGNORECASE)),
    ("Express", re.compile(r"\bexpress(?:\.?js)?\b", re.IGNORECASE)),
    ("FastAPI", re.compile(r"\bfastapi\b", re.IGNORECASE)),
    ("Django", re.compile(r"\bdjango\b", re.IGNORECASE)),
    ("Flask", re.compile(r"\bflask\b", re.IGNORECASE)),
    ("Spring Boot", re.compile(r"\bspring\s*boot\b", re.IGNORECASE)),
    ("SQL", re.compile(r"\bsql\b", re.IGNORECASE)),
    ("PostgreSQL", re.compile(r"\b(?:postgresql|postgres)\b", re.IGNORECASE)),
    ("MySQL", re.compile(r"\bmysql\b", re.IGNORECASE)),
    ("MongoDB", re.compile(r"\bmongodb\b", re.IGNORECASE)),
    ("Redis", re.compile(r"\bredis\b", re.IGNORECASE)),
    ("Docker", re.compile(r"\bdocker\b", re.IGNORECASE)),
    ("Kubernetes", re.compile(r"\b(?:kubernetes|k8s)\b", re.IGNORECASE)),
    ("AWS", re.compile(r"\baws\b", re.IGNORECASE)),
    ("Azure", re.compile(r"\bazure\b", re.IGNORECASE)),
    ("GCP", re.compile(r"\b(?:gcp|google\s+cloud)\b", re.IGNORECASE)),
    ("REST API", re.compile(r"\brest(?:ful)?\s*apis?\b", re.IGNORECASE)),
    ("GraphQL", re.compile(r"\bgraphql\b", re.IGNORECASE)),
    ("Git", re.compile(r"\bgit\b", re.IGNORECASE)),
    ("Linux", re.compile(r"\blinux\b", re.IGNORECASE)),
    ("Tailwind CSS", re.compile(r"\btailwind\b", re.IGNORECASE)),
    ("HTML/CSS", re.compile(r"\b(?:html5?|css3?)\b", re.IGNORECASE)),
    ("PyTorch", re.compile(r"\bpytorch\b", re.IGNORECASE)),
    ("TensorFlow", re.compile(r"\btensorflow\b", re.IGNORECASE)),
)

# ---------------------------------------------------------------------------
# Eligibility hint patterns (strictly informational — NEVER treated as verified)
# ---------------------------------------------------------------------------

_GRAD_YEAR_RE = re.compile(
    r"\b(?:batch\s+(?:of\s+)?|class\s+(?:of\s+)?|graduating\s+(?:in\s+)?|graduates?\s+(?:of\s+)?)?(202[5-9])\s*(?:batch|grad|grads|graduate|graduates|passout|pass-out)?\b",
    re.IGNORECASE,
)
_CGPA_HINT_RE = re.compile(r"\b(?:cgpa|gpa)\s*(?:>=|>|of|at\s+least|:)?\s*(\d(?:\.\d{1,2})?)\b", re.IGNORECASE)
_BRANCH_HINT_RE = re.compile(
    r"\b(computer\s+science|cse|it|information\s+technology|ece|electronics|electrical\s+engineering|ee|circuit\s+branches|all\s+branches|b\.?\s*tech|b\.?\s*e\.?)\b",
    re.IGNORECASE,
)

_TRACKING_QUERY_PARAMS = frozenset(
    {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "fbclid", "gclid", "ref"}
)
_EXPIRED_LISTING_RE = re.compile(
    r"\b(no\s+longer\s+accepting|position\s+(?:has\s+been\s+)?filled|applications?\s+(?:are\s+)?closed|"
    r"job\s+(?:has\s+)?expired|listing\s+expired|expired\s+job)\b",
    re.IGNORECASE,
)
_QUERY_STOPWORDS = frozenset(
    {"in", "for", "and", "or", "the", "a", "an", "of", "to", "with", "jobs", "job", "role", "roles", "openings", "india"}
)


def assess_job_link_and_freshness(
    url: Optional[str],
    *,
    title: Optional[str] = None,
    description: Optional[str] = None,
    updated_at: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Optional[str]]:
    """Deterministically assess whether a job URL is valid, unavailable, or likely expired."""
    combined_text = f"{title or ''} {description or ''}"
    if _EXPIRED_LISTING_RE.search(combined_text):
        return {
            "link_status": "expired",
            "link_warning": "Listing text indicates this opening may be closed or expired.",
        }

    if not url or not isinstance(url, str) or not url.strip():
        return {
            "link_status": "unavailable",
            "link_warning": "Original application link was not provided by the job source.",
        }

    cleaned = url.strip()
    try:
        parsed = urlparse(cleaned)
        if parsed.scheme not in ("http", "https") or not parsed.netloc or "." not in parsed.netloc:
            return {
                "link_status": "broken",
                "link_warning": "Application URL appears malformed or incomplete.",
            }
    except Exception:
        return {
            "link_status": "broken",
            "link_warning": "Application URL could not be parsed.",
        }

    if updated_at and isinstance(updated_at, str):
        raw_ts = updated_at.strip().replace("Z", "+00:00")
        try:
            parsed_dt = datetime.fromisoformat(raw_ts)
            if parsed_dt.tzinfo is None:
                parsed_dt = parsed_dt.replace(tzinfo=timezone.utc)
            ref_now = now or datetime.now(timezone.utc)
            if ref_now - parsed_dt > timedelta(days=120):
                return {
                    "link_status": "possibly_expired",
                    "link_warning": "Listing was last updated more than 120 days ago; verify it is still open.",
                }
        except ValueError:
            pass

    return {"link_status": "valid", "link_warning": None}


def score_job_relevance(
    job: Dict[str, Any],
    query_keywords: str,
    *,
    preferred_location: Optional[str] = None,
    preferred_work_mode: Optional[str] = None,
    required_skills: Optional[Sequence[str]] = None,
    min_stipend_inr: Optional[int] = None,
) -> float:
    """Compute a deterministic relevance score for ranking job discovery results."""
    query_lower = (query_keywords or "").lower()
    tokens = [
        tok
        for tok in re.findall(r"[a-z0-9\+\#]+", query_lower)
        if len(tok) >= 2 and tok not in _QUERY_STOPWORDS
    ]

    title_lower = str(job.get("title") or "").lower()
    desc_lower = str(job.get("description") or "").lower()
    loc_lower = str(job.get("location") or "").lower()
    techs_lower = " ".join(str(t).lower() for t in (job.get("technologies") or []))
    role_type = str(job.get("role_type") or "")
    work_mode = str(job.get("work_mode") or "")
    exp_level = str(job.get("experience_level") or "unknown")
    comp_type = str(job.get("compensation_type") or "unknown")
    link_status = str(job.get("link_status") or "valid")

    score = 0.0
    for tok in tokens:
        if tok in title_lower:
            score += 4.0
        elif tok in techs_lower or tok in desc_lower:
            score += 1.5

    # Strongly deprioritize unrelated non-software roles on software queries
    if _SOFTWARE_ROLE_RE.search(query_lower) and is_unrelated_non_software_role(
        str(job.get("title") or ""),
        job.get("description"),
    ):
        score -= 12.0

    wants_intern = bool(_INTERNSHIP_RE.search(query_lower))
    wants_grad = is_graduate_or_intern_query(query_lower)

    if wants_intern and role_type == "Internship":
        score += 6.0
    if wants_grad:
        if exp_level == "entry_or_internship":
            score += 4.5
        elif exp_level == "unknown":
            score += 1.0
        elif exp_level == "experienced":
            score -= 10.0

    # Reward matching graduation year mention when explicitly queried
    for yr in ("2026", "2027", "2028"):
        if yr in query_lower and (yr in title_lower or yr in desc_lower):
            score += 2.5

    # Location & work mode match bonuses
    if preferred_location and preferred_location.strip().lower() not in ("india", "anywhere"):
        if preferred_location.strip().lower() in loc_lower:
            score += 3.0
    if preferred_work_mode and preferred_work_mode.strip().lower() == work_mode.lower():
        score += 3.0

    # Skill match bonuses
    for skill in (required_skills or []):
        sk = str(skill).strip().lower()
        if sk and (sk in techs_lower or sk in title_lower or sk in desc_lower):
            score += 2.5

    # Compensation preferences & verified eligibility bonuses
    monthly_max = job.get("monthly_inr_max")
    if min_stipend_inr is not None and monthly_max is not None:
        if comp_type in ("stipend", "monthly_salary") and float(monthly_max) >= min_stipend_inr:
            score += 3.5
    if job.get("eligibility_verified"):
        score += 2.0

    # Reward complete, actionable job cards without discarding sparse listings
    if comp_type not in ("unknown", ""):
        score += 1.5
    if job.get("company"):
        score += 0.5
    if link_status == "valid":
        score += 1.0
    elif link_status in ("expired", "broken"):
        score -= 4.0
    elif link_status == "possibly_expired":
        score -= 1.5

    return round(score, 2)


def is_graduate_or_intern_query(text: str) -> bool:
    """Return True when query text targets internships, 2026-2028 graduates, or entry-level roles."""
    return bool(_GRADUATE_QUERY_RE.search(text or ""))


def normalize_job_url(url: Optional[str]) -> Optional[str]:
    """Canonicalize a job URL by stripping tracking query parameters and trailing slashes."""
    if not url or not isinstance(url, str):
        return None
    cleaned = url.strip()
    if not cleaned:
        return None
    try:
        parsed = urlparse(cleaned)
        if not parsed.scheme or not parsed.netloc:
            return cleaned.lower().rstrip("/")
        filtered_query = [
            (k, v)
            for k, v in parse_qsl(parsed.query, keep_blank_values=False)
            if k.lower() not in _TRACKING_QUERY_PARAMS
        ]
        normalized = urlunparse(
            (
                parsed.scheme.lower(),
                parsed.netloc.lower(),
                parsed.path.rstrip("/"),
                "",
                urlencode(sorted(filtered_query)),
                "",
            )
        )
        return normalized
    except Exception:
        return cleaned.lower().rstrip("/")


def _normalize_key_text(value: Optional[str]) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (value or "").lower()).strip()


def _job_richness_score(job: Dict[str, Any]) -> int:
    score = 0
    if job.get("salary"):
        score += 3
    if job.get("company"):
        score += 2
    if job.get("url"):
        score += 2
    if job.get("location"):
        score += 1
    if job.get("employment_type"):
        score += 1
    desc = job.get("description") or ""
    score += min(len(str(desc)) // 80, 4)
    return score


def extract_work_mode(
    title: str,
    location: Optional[str] = None,
    description: Optional[str] = None,
) -> str:
    """Deterministically detect Remote, Hybrid, Onsite, or Not specified."""
    combined = f"{title or ''} {location or ''} {description or ''}"
    if _HYBRID_MODE_RE.search(combined):
        return "Hybrid"
    if _REMOTE_MODE_RE.search(combined):
        return "Remote"
    if _ONSITE_MODE_RE.search(combined):
        return "Onsite"
    return "Not specified"


def is_unrelated_non_software_role(title: str, description: Optional[str] = None) -> bool:
    """Return True if a listing is clearly a non-software role (e.g. sales/BPO/HR)."""
    title_str = title or ""
    if _SOFTWARE_ROLE_RE.search(title_str):
        return False
    if _NON_SOFTWARE_ROLE_RE.search(title_str):
        return True
    if not _SOFTWARE_ROLE_RE.search(description or "") and _NON_SOFTWARE_ROLE_RE.search(description or ""):
        return True
    return False


_GENERIC_LOCATION_KEYS = frozenset(
    {"", "india", "remote", "anywhere", "worldwide", "not specified", "global"}
)
_EMPTY_PLACEHOLDER_VALUES = frozenset({"", "not specified", "not disclosed", "unknown"})


def _merge_duplicate_job_metadata(
    winner: Dict[str, Any],
    loser: Dict[str, Any],
) -> Dict[str, Any]:
    """Preserve winner attribution while backfilling missing metadata from duplicate listings."""
    merged = dict(winner)
    for key in ("salary", "location", "description", "employment_type", "updated_at", "url", "job_id", "company"):
        cur = merged.get(key)
        other = loser.get(key)
        cur_empty = cur is None or str(cur).strip().lower() in _EMPTY_PLACEHOLDER_VALUES
        other_present = other is not None and str(other).strip().lower() not in _EMPTY_PLACEHOLDER_VALUES
        if cur_empty and other_present:
            merged[key] = other

    # Backfill parsed compensation fields only when winner lacks compensation info
    if str(merged.get("compensation_type") or "unknown") == "unknown" and str(loser.get("compensation_type") or "unknown") != "unknown":
        for ck in (
            "compensation_type",
            "compensation_period",
            "monthly_inr_min",
            "monthly_inr_max",
            "annual_inr_min",
            "annual_inr_max",
            "compensation_display",
        ):
            if loser.get(ck) is not None:
                merged[ck] = loser.get(ck)

    # Merge technologies preserving order without duplicates (cap at 10)
    win_techs = [t for t in (merged.get("technologies") or []) if t]
    lose_techs = [t for t in (loser.get("technologies") or []) if t]
    if lose_techs:
        seen_t = {str(t).lower() for t in win_techs}
        for t in lose_techs:
            tl = str(t).lower()
            if tl not in seen_t:
                win_techs.append(t)
                seen_t.add(tl)
        merged["technologies"] = win_techs[:10]

    return merged


def deduplicate_jobs(jobs: Sequence[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], int]:
    """Deduplicate repeated listings across aggregators while keeping distinct city openings separate.

    Matching rules:
    1. Exact canonical URL match (after stripping tracking query parameters).
    2. Exact (company, title, non-empty location) match.
    3. Exact (company, title) match ONLY when at least one listing has a missing/generic location.
    """
    deduped: List[Dict[str, Any]] = []
    url_to_idx: Dict[str, int] = {}
    company_title_loc_to_idx: Dict[Tuple[str, str, str], int] = {}
    company_title_indices: Dict[Tuple[str, str], List[int]] = {}
    removed = 0

    for job in jobs:
        if not isinstance(job, dict):
            continue
        title_str = str(job.get("title") or "").strip()
        if not title_str:
            continue
        norm_url = normalize_job_url(job.get("url"))
        norm_company = _normalize_key_text(job.get("company"))
        norm_title = _normalize_key_text(title_str)
        norm_loc = _normalize_key_text(job.get("location"))

        existing_idx: Optional[int] = None
        if norm_url and norm_url in url_to_idx:
            existing_idx = url_to_idx[norm_url]
        elif (
            norm_company
            and norm_title
            and norm_loc
            and (norm_company, norm_title, norm_loc) in company_title_loc_to_idx
        ):
            existing_idx = company_title_loc_to_idx[(norm_company, norm_title, norm_loc)]
        elif norm_company and norm_title and (norm_company, norm_title) in company_title_indices:
            for cand_idx in company_title_indices[(norm_company, norm_title)]:
                prior_loc = _normalize_key_text(deduped[cand_idx].get("location"))
                if norm_loc in _GENERIC_LOCATION_KEYS or prior_loc in _GENERIC_LOCATION_KEYS or norm_loc == prior_loc:
                    existing_idx = cand_idx
                    break

        if existing_idx is not None:
            removed += 1
            prior_job = deduped[existing_idx]
            if _job_richness_score(job) > _job_richness_score(prior_job):
                merged = _merge_duplicate_job_metadata(job, prior_job)
            else:
                merged = _merge_duplicate_job_metadata(prior_job, job)
            deduped[existing_idx] = merged
            if norm_url:
                url_to_idx[norm_url] = existing_idx
            merged_loc = _normalize_key_text(merged.get("location"))
            if norm_company and norm_title and merged_loc:
                company_title_loc_to_idx[(norm_company, norm_title, merged_loc)] = existing_idx
            continue

        new_idx = len(deduped)
        deduped.append(dict(job))
        if norm_url:
            url_to_idx[norm_url] = new_idx
        if norm_company and norm_title:
            company_title_indices.setdefault((norm_company, norm_title), []).append(new_idx)
            if norm_loc:
                company_title_loc_to_idx[(norm_company, norm_title, norm_loc)] = new_idx

    return deduped, removed


def extract_experience_info(
    title: str,
    description: Optional[str] = None,
    employment_type: Optional[str] = None,
) -> Dict[str, Any]:
    """Deterministically extract experience requirements, level, and role type."""
    title_str = (title or "").strip()
    desc_str = (description or "").strip()
    emp_str = (employment_type or "").strip()
    combined = f"{title_str} {desc_str} {emp_str}"

    # Determine role type (Internship / Full-Time / Contract / Not specified)
    if _INTERNSHIP_RE.search(title_str) or _INTERNSHIP_RE.search(emp_str):
        role_type = "Internship"
    elif _CONTRACT_RE.search(emp_str) or _CONTRACT_RE.search(title_str):
        role_type = "Contract"
    elif _FULLTIME_RE.search(emp_str) or _FULLTIME_RE.search(title_str):
        role_type = "Full-Time"
    elif _INTERNSHIP_RE.search(desc_str):
        role_type = "Internship"
    else:
        role_type = "Not specified"

    # Strip company-age phrases before scanning for required candidate years
    sanitized_for_years = _COMPANY_AGE_RE.sub(" ", f"{title_str}. {desc_str}")
    extracted_years: List[int] = []
    for pattern in _EXP_YEAR_PATTERNS:
        for match in pattern.finditer(sanitized_for_years):
            try:
                yrs = int(match.group(1))
            except (TypeError, ValueError):
                continue
            if 0 <= yrs <= 25:
                extracted_years.append(yrs)

    min_years: Optional[int] = min(extracted_years) if extracted_years else None
    max_stated_min_years: Optional[int] = max(extracted_years) if extracted_years else None

    title_is_intern = bool(_INTERNSHIP_RE.search(title_str))
    title_is_senior = bool(_SENIOR_TITLE_RE.search(title_str)) and not title_is_intern
    has_entry_signal = bool(_ENTRY_INTERN_RE.search(combined))

    # Classification logic:
    # 1. Explicit senior title OR explicit requirement of >= 2 years -> experienced
    if title_is_senior or (max_stated_min_years is not None and max_stated_min_years >= 2 and not title_is_intern):
        exp_level = "experienced"
        if max_stated_min_years is not None and max_stated_min_years >= 2:
            exp_req = f"{max_stated_min_years}+ years required"
            min_years = max_stated_min_years
        else:
            exp_req = "Senior / Experienced role"
    # 2. Internship, graduate, entry-level, or 0-1 years -> entry_or_internship
    elif role_type == "Internship" or has_entry_signal or (min_years is not None and min_years <= 1):
        exp_level = "entry_or_internship"
        if role_type == "Internship":
            exp_req = "Internship / Entry-Level"
        elif min_years is not None:
            exp_req = f"0-{max(min_years, 1)} years / Entry-Level"
        else:
            exp_req = "Graduate / Entry-Level"
    # 3. Unknown / experience not specified (kept and clearly labeled)
    else:
        exp_level = "unknown"
        exp_req = "Experience not specified"

    return {
        "role_type": role_type,
        "experience_level": exp_level,
        "min_experience_years": min_years,
        "experience_requirement": exp_req,
    }


def _format_inr(amount: float) -> str:
    return f"₹{int(round(amount)):,}"


def _parse_compensation_text(
    raw_text: str,
    *,
    is_internship: bool,
) -> Optional[Dict[str, Any]]:
    text = raw_text.strip()
    if not text:
        return None

    # Do not falsely parse USD / non-INR figures as INR stipends
    if _USD_RE.search(text) and not _INR_RE.search(text):
        period = "unknown"
        comp_type = "unknown"
        if _HOURLY_UNIT_RE.search(text):
            period = "hourly"
            comp_type = "hourly"
        elif _MONTHLY_UNIT_RE.search(text):
            period = "monthly"
            comp_type = "stipend" if is_internship else "monthly_salary"
        elif _YEARLY_UNIT_RE.search(text):
            period = "yearly"
            comp_type = "annual_salary"
        return {
            "compensation_type": comp_type,
            "compensation_period": period,
            "monthly_inr_min": None,
            "monthly_inr_max": None,
            "annual_inr_min": None,
            "annual_inr_max": None,
            "compensation_display": f"{text} (Non-INR)",
        }

    is_hourly = bool(_HOURLY_UNIT_RE.search(text))
    is_yearly = bool(_YEARLY_UNIT_RE.search(text))
    is_monthly = bool(_MONTHLY_UNIT_RE.search(text))

    matches = _NUMBER_WITH_UNIT_RE.findall(text)
    if not matches:
        return None

    raw_values: List[Tuple[float, str]] = []
    for raw_num, unit in matches:
        try:
            num = float(raw_num.replace(",", ""))
        except ValueError:
            continue
        if num <= 0:
            continue
        unit_lower = (unit or "").lower()
        # Ignore 4-digit year numbers like 2026/2027 if somehow captured without unit
        if not unit_lower and 2020 <= num <= 2035 and not is_yearly:
            continue
        raw_values.append((num, unit_lower))

    if not raw_values:
        return None

    has_lakh_unit = any(u in ("lpa", "lac", "lacs", "lakh", "lakhs") for _, u in raw_values)
    if has_lakh_unit:
        is_yearly = True

    if is_hourly:
        return {
            "compensation_type": "hourly",
            "compensation_period": "hourly",
            "monthly_inr_min": None,
            "monthly_inr_max": None,
            "annual_inr_min": None,
            "annual_inr_max": None,
            "compensation_display": f"{text} (Hourly)",
        }

    scaled_values: List[float] = []
    for num, unit_lower in raw_values:
        if unit_lower == "k":
            scaled_values.append(num * 1_000.0)
        elif unit_lower in ("lpa", "lac", "lacs", "lakh", "lakhs"):
            scaled_values.append(num * 100_000.0)
        elif has_lakh_unit and num < 200:
            # Handle range like "8 - 12 LPA" where unit is attached only to second number
            scaled_values.append(num * 100_000.0)
        else:
            scaled_values.append(num)

    val_min = min(scaled_values)
    val_max = max(scaled_values)

    # Disambiguate bare numbers without explicit monthly/yearly unit
    if not is_yearly and not is_monthly:
        if val_max >= 200_000:
            is_yearly = True
        elif val_max >= 1_000:
            is_monthly = True
        else:
            return None

    if is_yearly and not is_monthly:
        annual_min = val_min
        annual_max = val_max
        monthly_min = round(annual_min / 12.0, 2)
        monthly_max = round(annual_max / 12.0, 2)
        if annual_min == annual_max:
            lpa_str = f"₹{annual_max / 100_000:.2g} LPA" if annual_max >= 100_000 else _format_inr(annual_max)
            display = f"{lpa_str} / year (~{_format_inr(monthly_max)}/mo equiv., Annual Salary)"
        else:
            display = (
                f"{_format_inr(annual_min)}–{_format_inr(annual_max)} / year "
                f"(~{_format_inr(monthly_min)}–{_format_inr(monthly_max)}/mo equiv., Annual Salary)"
            )
        return {
            "compensation_type": "annual_salary",
            "compensation_period": "yearly",
            "monthly_inr_min": monthly_min,
            "monthly_inr_max": monthly_max,
            "annual_inr_min": annual_min,
            "annual_inr_max": annual_max,
            "compensation_display": display,
        }

    # Monthly compensation: distinguish internship stipend vs. monthly salary
    comp_type = "stipend" if (is_internship or "stipend" in text.lower()) else "monthly_salary"
    label = "Stipend" if comp_type == "stipend" else "Monthly Salary"
    if val_min == val_max:
        display = f"{_format_inr(val_max)} / month ({label})"
    else:
        display = f"{_format_inr(val_min)}–{_format_inr(val_max)} / month ({label})"

    return {
        "compensation_type": comp_type,
        "compensation_period": "monthly",
        "monthly_inr_min": round(val_min, 2),
        "monthly_inr_max": round(val_max, 2),
        "annual_inr_min": round(val_min * 12.0, 2),
        "annual_inr_max": round(val_max * 12.0, 2),
        "compensation_display": display,
    }


def parse_compensation(
    salary_text: Optional[str],
    description: Optional[str] = None,
    *,
    is_internship: bool = False,
) -> Dict[str, Any]:
    """Normalize job compensation into structured monthly/yearly INR fields.

    Clearly distinguishes monthly stipends from annual salaries and marks
    missing/unparseable compensation as 'unknown'.
    """
    if salary_text and salary_text.strip():
        parsed = _parse_compensation_text(salary_text, is_internship=is_internship)
        if parsed is not None:
            return parsed

    if description and description.strip():
        snippet_match = _DESC_COMP_SNIPPET_RE.search(description)
        if snippet_match:
            parsed = _parse_compensation_text(
                snippet_match.group(0),
                is_internship=is_internship,
            )
            if parsed is not None:
                return parsed

    return {
        "compensation_type": "unknown",
        "compensation_period": "unknown",
        "monthly_inr_min": None,
        "monthly_inr_max": None,
        "annual_inr_min": None,
        "annual_inr_max": None,
        "compensation_display": "Not disclosed",
    }


def extract_technologies(title: str, description: Optional[str] = None) -> List[str]:
    """Extract normalized technology requirements mentioned in title/description."""
    combined = f"{title or ''} {description or ''}"
    found: List[str] = []
    for tech_name, pattern in _TECH_PATTERNS:
        if pattern.search(combined):
            found.append(tech_name)
    return found[:10]


def extract_eligibility_hints(title: str, description: Optional[str] = None) -> Dict[str, str]:
    """Extract informational graduation-year and branch/CGPA hints without claiming verification."""
    combined = f"{title or ''} {description or ''}"

    years = sorted(set(_GRAD_YEAR_RE.findall(combined)))
    grad_year_text = (
        f"Mentions {', '.join(years)} batch (Unverified)"
        if years
        else "Not specified"
    )

    hints: List[str] = []
    cgpa_match = _CGPA_HINT_RE.search(combined)
    if cgpa_match:
        hints.append(f"CGPA mention: {cgpa_match.group(1)}")
    branches = sorted({m.group(1).strip() for m in _BRANCH_HINT_RE.finditer(combined)})
    if branches:
        hints.append(f"Mentions {', '.join(branches[:4])}")

    branch_cgpa_text = (
        f"{'; '.join(hints)} (Unverified)"
        if hints
        else "Not specified (Unverified)"
    )

    return {
        "graduation_year_eligibility": grad_year_text,
        "branch_cgpa_eligibility": branch_cgpa_text,
    }


def enrich_job_dict(job: Dict[str, Any]) -> Dict[str, Any]:
    """Attach deterministic enrichment fields to a normalized job dictionary."""
    title = str(job.get("title") or "")
    description = job.get("description")
    employment_type = job.get("employment_type")
    salary = job.get("salary")

    exp_info = extract_experience_info(title, description, employment_type)
    is_internship = exp_info["role_type"] == "Internship"
    comp_info = parse_compensation(salary, description, is_internship=is_internship)
    techs = extract_technologies(title, description)
    elig_hints = extract_eligibility_hints(title, description)
    work_mode = extract_work_mode(title, job.get("location"), description)
    link_info = assess_job_link_and_freshness(
        job.get("url"),
        title=title,
        description=description,
        updated_at=job.get("updated_at"),
    )

    enriched = dict(job)
    enriched.update(exp_info)
    enriched.update(comp_info)
    enriched["work_mode"] = work_mode
    enriched["technologies"] = techs
    enriched.update(elig_hints)
    enriched.update(link_info)
    return enriched
