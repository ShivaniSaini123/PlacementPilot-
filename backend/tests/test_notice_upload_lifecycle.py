"""Batch 3 regression tests for bounded notice uploads, dedup-before-write,
atomic storage cleanup, tenant isolation, concurrent duplicates, and review sync.
"""

import asyncio
import copy
import threading
from pathlib import Path
from typing import Dict
from uuid import uuid4

import fitz  # PyMuPDF
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.api.deps import AuthContext
from app.api.routes.notices import (
    _cleanup_uploaded_file,
    _create_notice_from_extracted,
    _read_upload_bounded,
)
from app.core.security import create_access_token, hash_password
from app.database.auth_models import (
    InstitutionMembershipRecord,
    InstitutionRecord,
    InstitutionRole,
    InstitutionStatus,
    MembershipStatus,
    UserRecord,
)
from app.database.base import Base
from app.database.notice_models import (
    NoticeDocumentRecord,
    NoticeEligibilityEvaluationRecord,
    NoticeVersionRecord,
    PlacementNoticeRecord,
)
from app.database.placement_models import StudentProfileRecord
from app.main import app
from app.services.notice_extractor import extract_pdf_document


def _make_pdf_bytes(text: str) -> bytes:
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((50, 60), text, fontsize=11)
    data = doc.tobytes()
    doc.close()
    return data


def _make_encrypted_pdf_bytes(text: str) -> bytes:
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((50, 60), text, fontsize=11)
    data = doc.tobytes(
        encryption=fitz.PDF_ENCRYPT_AES_256,
        owner_pw="locked",
        user_pw="locked",
    )
    doc.close()
    return data


def _seed_institution(db: Session, name: str, code: str) -> InstitutionRecord:
    inst = InstitutionRecord(
        institution_id=str(uuid4()),
        institution_name=name,
        institution_code=code,
        email_domain=f"{code.lower()}.edu",
        status=InstitutionStatus.ACTIVE.value,
        is_legacy=False,
    )
    db.add(inst)
    db.flush()
    return inst


def _seed_user(
    db: Session,
    *,
    inst: InstitutionRecord,
    email: str,
    name: str,
    role: str,
    branch: str = "Electrical Engineering",
    cgpa: float = 8.2,
    grad_year: int = 2027,
) -> Dict[str, object]:
    user = UserRecord(
        user_id=str(uuid4()),
        email=email,
        full_name=name,
        password_hash=hash_password("StrongPass123!"),
        is_active=True,
        is_email_verified=True,
    )
    db.add(user)
    db.flush()
    membership = InstitutionMembershipRecord(
        user_id=user.id,
        institution_id=inst.id,
        role=role,
        membership_status=MembershipStatus.ACTIVE.value,
    )
    db.add(membership)
    db.flush()
    if role == InstitutionRole.STUDENT.value:
        db.add(
            StudentProfileRecord(
                profile_key=f"user:{user.user_id}",
                user_id=user.id,
                institution_id=inst.id,
                full_name=name,
                degree="B.Tech",
                branch=branch,
                graduation_year=grad_year,
                cgpa=cgpa,
                active_backlogs=0,
                is_completed=True,
            )
        )
    db.commit()
    token, _ = create_access_token(
        user_uuid=user.user_id,
        user_pk=user.id,
        institution_pk=inst.id,
        institution_uuid=inst.institution_id,
        role=role,
    )
    return {
        "user": user,
        "institution": inst,
        "membership": membership,
        "headers": {"Authorization": f"Bearer {token}"},
    }


class _FakeUploadFile:
    """Async UploadFile double tracking exact chunk reads and close calls."""

    def __init__(self, chunks, *, fail_after: int = -1, filename: str = "notice.txt"):
        self._chunks = list(chunks)
        self._idx = 0
        self._fail_after = fail_after
        self.filename = filename
        self.read_calls = 0
        self.closed = False

    async def read(self, size: int = -1) -> bytes:
        self.read_calls += 1
        if self._fail_after >= 0 and self.read_calls > self._fail_after:
            raise OSError("Simulated interrupted upload stream")
        if self._idx >= len(self._chunks):
            return b""
        chunk = self._chunks[self._idx]
        self._idx += 1
        return chunk

    async def close(self) -> None:
        self.closed = True


# ---------------------------------------------------------------------------
# 1. Bounded Upload Size, Empty & Interrupted Read Tests
# ---------------------------------------------------------------------------


def test_bounded_upload_reader_stops_early_on_oversized_stream() -> None:
    fake = _FakeUploadFile([b"a" * (64 * 1024)] * 100)  # 6.4 MB total
    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(_read_upload_bounded(fake, max_bytes=256 * 1024, chunk_size=64 * 1024))
    assert exc_info.value.status_code == 413
    assert exc_info.value.detail["error_code"] == "FILE_TOO_LARGE"
    assert fake.read_calls <= 5  # Never buffered all 100 chunks!
    assert fake.closed is True


def test_bounded_upload_reader_empty_and_interrupted_stream() -> None:
    empty = _FakeUploadFile([])
    with pytest.raises(HTTPException) as exc_empty:
        asyncio.run(_read_upload_bounded(empty, max_bytes=1024, chunk_size=256))
    assert exc_empty.value.status_code == 400
    assert exc_empty.value.detail["error_code"] == "EMPTY_FILE"
    assert empty.closed is True

    broken = _FakeUploadFile([b"hello", b"world"], fail_after=1)
    with pytest.raises(HTTPException) as exc_broken:
        asyncio.run(_read_upload_bounded(broken, max_bytes=1024, chunk_size=256))
    assert exc_broken.value.status_code == 400
    assert exc_broken.value.detail["error_code"] == "UPLOAD_READ_ERROR"
    assert broken.closed is True


def test_upload_exact_max_size_and_over_limit_http(
    monkeypatch: pytest.MonkeyPatch,
    isolated_test_db: Session,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr("app.services.notice_extractor.UPLOADS_DIR", tmp_path)
    monkeypatch.setattr("app.services.notice_extractor.MAX_UPLOAD_BYTES", 4096)

    client = TestClient(app)
    prefix = b"Company: ExactLimitCorp\nRole: Backend Intern\n"
    exact_payload = prefix + (b"x" * (4096 - len(prefix)))
    assert len(exact_payload) == 4096

    res_ok = client.post(
        "/api/notices/upload",
        files={"file": ("exact.txt", exact_payload, "text/plain")},
    )
    assert res_ok.status_code == 200
    assert len(list(tmp_path.iterdir())) == 1

    over_payload = exact_payload + b"!"
    res_413 = client.post(
        "/api/notices/upload",
        files={"file": ("over.txt", over_payload, "text/plain")},
    )
    assert res_413.status_code == 413
    assert res_413.json()["detail"]["error_code"] == "FILE_TOO_LARGE"
    assert len(list(tmp_path.iterdir())) == 1  # No extra file created

    # Corrupted & encrypted PDFs leave zero new files on disk
    res_corrupt = client.post(
        "/api/notices/upload",
        files={"file": ("corrupt.pdf", b"not-a-pdf", "application/pdf")},
    )
    assert res_corrupt.status_code == 400
    assert len(list(tmp_path.iterdir())) == 1

    res_enc = client.post(
        "/api/notices/upload",
        files={"file": ("enc.pdf", _make_encrypted_pdf_bytes("Secret notice"), "application/pdf")},
    )
    assert res_enc.status_code == 400
    assert len(list(tmp_path.iterdir())) == 1


# ---------------------------------------------------------------------------
# 2. Duplicate Detection Before Disk Write & Rollback Cleanup
# ---------------------------------------------------------------------------


def test_duplicate_upload_writes_no_extra_file_and_db_failure_cleans_only_new_file(
    monkeypatch: pytest.MonkeyPatch,
    isolated_test_db: Session,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr("app.services.notice_extractor.UPLOADS_DIR", tmp_path)
    client = TestClient(app)

    pdf_a = _make_pdf_bytes("Company: AlphaCore\nRole: SDE Intern\nMinimum CGPA: 7.5")
    up1 = client.post(
        "/api/notices/upload",
        files={"file": ("alpha.pdf", pdf_a, "application/pdf")},
    )
    assert up1.status_code == 200
    assert up1.json()["duplicate"] is False
    notice_a_id = up1.json()["notice"]["notice_id"]
    files_after_first = sorted(p.name for p in tmp_path.iterdir())
    assert len(files_after_first) == 1

    # Re-uploading identical bytes must NOT create a second file
    up_dup = client.post(
        "/api/notices/upload",
        files={"file": ("alpha_duplicate.pdf", pdf_a, "application/pdf")},
    )
    assert up_dup.status_code == 200
    assert up_dup.json()["duplicate"] is True
    assert up_dup.json()["notice"]["notice_id"] == notice_a_id
    assert sorted(p.name for p in tmp_path.iterdir()) == files_after_first

    # Simulate DB commit failure on a NEW notice -> newly written file MUST be deleted, Notice A preserved!
    pdf_b = _make_pdf_bytes("Company: BetaCore\nRole: ML Intern\nMinimum CGPA: 8.0")
    orig_commit = Session.commit

    def failing_commit(self):
        raise OperationalError("INSERT", {}, Exception("simulated disk-commit DB failure"))

    monkeypatch.setattr(Session, "commit", failing_commit)
    try:
        up_fail = client.post(
            "/api/notices/upload",
            files={"file": ("beta.pdf", pdf_b, "application/pdf")},
        )
    finally:
        monkeypatch.setattr(Session, "commit", orig_commit)

    assert up_fail.status_code == 503
    assert sorted(p.name for p in tmp_path.iterdir()) == files_after_first
    assert isolated_test_db.query(PlacementNoticeRecord).filter_by(company_name="BetaCore").count() == 0
    assert isolated_test_db.query(PlacementNoticeRecord).filter_by(notice_id=notice_a_id).count() == 1


def test_cleanup_refuses_traversal_and_db_referenced_files(
    monkeypatch: pytest.MonkeyPatch,
    isolated_test_db: Session,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr("app.services.notice_extractor.UPLOADS_DIR", tmp_path)
    # Traversal key refused
    assert _cleanup_uploaded_file(isolated_test_db, "../outside.pdf") is False
    assert _cleanup_uploaded_file(isolated_test_db, "sub/file.pdf") is False

    client = TestClient(app)
    pdf = _make_pdf_bytes("Company: GuardCorp\nRole: SWE Intern")
    res = client.post("/api/notices/upload", files={"file": ("guard.pdf", pdf, "application/pdf")})
    assert res.status_code == 200
    doc_row = isolated_test_db.query(NoticeDocumentRecord).first()
    assert doc_row is not None and doc_row.storage_key

    # Must refuse to delete a file still referenced in DB
    target = tmp_path / doc_row.storage_key
    assert target.exists()
    assert _cleanup_uploaded_file(isolated_test_db, doc_row.storage_key) is False
    assert target.exists()


# ---------------------------------------------------------------------------
# 3. Tenant / Visibility Isolation & Concurrent Duplicate Serialization
# ---------------------------------------------------------------------------


@pytest.mark.real_auth
def test_duplicate_detection_respects_institution_and_role_visibility(
    monkeypatch: pytest.MonkeyPatch,
    isolated_test_db: Session,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr("app.services.notice_extractor.UPLOADS_DIR", tmp_path)
    inst_a = _seed_institution(isolated_test_db, "Inst A", "IN-A")
    inst_b = _seed_institution(isolated_test_db, "Inst B", "IN-B")
    stu_a1 = _seed_user(isolated_test_db, inst=inst_a, email="s1@in-a.edu", name="S1", role=InstitutionRole.STUDENT.value)
    stu_a2 = _seed_user(isolated_test_db, inst=inst_a, email="s2@in-a.edu", name="S2", role=InstitutionRole.STUDENT.value)
    off_a = _seed_user(isolated_test_db, inst=inst_a, email="o@in-a.edu", name="OA", role=InstitutionRole.PLACEMENT_OFFICER.value)
    stu_b1 = _seed_user(isolated_test_db, inst=inst_b, email="s1@in-b.edu", name="SB", role=InstitutionRole.STUDENT.value)

    client = TestClient(app)
    pdf = _make_pdf_bytes("Company: SharedNoticeCorp\nRole: Analyst\nOn-Campus Placement Drive")

    r_s1 = client.post("/api/notices/upload", headers=stu_a1["headers"], files={"file": ("n.pdf", pdf, "application/pdf")})
    r_s2 = client.post("/api/notices/upload", headers=stu_a2["headers"], files={"file": ("n.pdf", pdf, "application/pdf")})
    r_oa = client.post("/api/notices/upload", headers=off_a["headers"], files={"file": ("n.pdf", pdf, "application/pdf")})
    r_sb = client.post("/api/notices/upload", headers=stu_b1["headers"], files={"file": ("n.pdf", pdf, "application/pdf")})

    for r in (r_s1, r_s2, r_oa, r_sb):
        assert r.status_code == 200
        assert r.json()["duplicate"] is False

    ids = {r.json()["notice"]["notice_id"] for r in (r_s1, r_s2, r_oa, r_sb)}
    assert len(ids) == 4
    assert r_oa.json()["notice"]["visibility"] == "officer_draft"

    # Re-upload by officer deduplicates against officer's own draft
    r_oa_dup = client.post("/api/notices/upload", headers=off_a["headers"], files={"file": ("n2.pdf", pdf, "application/pdf")})
    assert r_oa_dup.status_code == 200
    assert r_oa_dup.json()["duplicate"] is True
    assert r_oa_dup.json()["notice"]["notice_id"] == r_oa.json()["notice"]["notice_id"]


def test_concurrent_duplicate_uploads_create_single_notice_and_file(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    uploads_dir = tmp_path / "uploads"
    uploads_dir.mkdir()
    monkeypatch.setattr("app.services.notice_extractor.UPLOADS_DIR", uploads_dir)

    db_path = tmp_path / "concurrent.db"
    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    setup_db = SessionLocal()
    inst = _seed_institution(setup_db, "Concurrent Univ", "CU-1")
    seeded = _seed_user(setup_db, inst=inst, email="off@cu-1.edu", name="Officer", role=InstitutionRole.PLACEMENT_OFFICER.value)
    user_id = seeded["user"].id
    inst_id = inst.id
    membership_id = seeded["membership"].id
    setup_db.close()

    pdf = _make_pdf_bytes("Company: RaceTestCorp\nRole: Software Engineer\nMinimum CGPA: 7.0")
    extracted = extract_pdf_document(pdf, filename="race.pdf", mime_type="application/pdf")

    barrier = threading.Barrier(2)
    results = []
    errors = []

    def worker():
        db = SessionLocal()
        try:
            u = db.get(UserRecord, user_id)
            m = db.get(InstitutionMembershipRecord, membership_id)
            i = db.get(InstitutionRecord, inst_id)
            auth_ctx = AuthContext(
                user=u,
                institution=i,
                membership=m,
                role=InstitutionRole.PLACEMENT_OFFICER.value,
                session_id="race-sess",
            )
            barrier.wait()
            res = _create_notice_from_extracted(
                db,
                auth=auth_ctx,
                extracted_doc=extracted,
                original_filename="race.pdf",
                mime_type="application/pdf",
                raw_bytes_to_store=pdf,
                file_extension=".pdf",
            )
            results.append(res)
        except Exception as exc:
            errors.append(exc)
        finally:
            db.close()

    t1 = threading.Thread(target=worker)
    t2 = threading.Thread(target=worker)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert errors == []
    assert len(results) == 2
    assert sorted(r["duplicate"] for r in results) == [False, True]
    assert results[0]["notice"]["notice_id"] == results[1]["notice"]["notice_id"]

    check_db = SessionLocal()
    assert check_db.query(NoticeDocumentRecord).count() == 1
    assert check_db.query(PlacementNoticeRecord).count() == 1
    check_db.close()
    assert len(list(uploads_dir.iterdir())) == 1


# ---------------------------------------------------------------------------
# 4. Manual Review Bidirectional Sync, Conflicts & Transaction Rollback
# ---------------------------------------------------------------------------


def test_manual_review_syncs_columns_and_json_bidirectionally_and_preserves_evidence(
    monkeypatch: pytest.MonkeyPatch,
    isolated_test_db: Session,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr("app.services.notice_extractor.UPLOADS_DIR", tmp_path)
    client = TestClient(app)

    assert client.put(
        "/api/profile",
        json={
            "full_name": "Shivani",
            "degree": "B.Tech",
            "branch": "Electrical Engineering",
            "graduation_year": 2027,
            "cgpa": 8.2,
            "active_backlogs": 0,
        },
    ).status_code == 200

    up = client.post(
        "/api/notices/text",
        json={
            "title": "OldCo Drive",
            "text": (
                "Company: OldCo\n"
                "Role: Junior Developer\n"
                "Eligible Branches: CSE, EE\n"
                "Batch: 2027\n"
                "Minimum CGPA: 7.0\n"
                "No active backlogs\n"
                "Application Deadline: 2027-01-10\n"
            ),
        },
    )
    assert up.status_code == 200
    notice = up.json()["notice"]
    nid = notice["notice_id"]
    orig_company_source = notice["structured_data"]["company"]["company_name"]["source_text"]

    # 1. Edit ONLY inside structured_data -> SQL columns MUST update in sync
    sd_edit = copy.deepcopy(notice["structured_data"])
    sd_edit["company"]["company_name"]["value"] = "NewCo Systems"
    sd_edit["opportunity"]["role_title"]["value"] = "Platform Engineer"
    sd_edit["opportunity"]["opportunity_type"] = {
        "value": "POOL_CAMPUS",
        "source_text": "Edited inside structured JSON",
        "page": 1,
        "paragraph": 1,
        "confidence": 1.0,
        "status": "Unverified",
    }
    sd_edit["recruitment"]["deadline_iso"] = "2027-02-20"
    r1 = client.put(
        f"/api/notices/{nid}/review",
        json={"structured_data": sd_edit, "change_summary": "Updated JSON only"},
    )
    assert r1.status_code == 200
    n1 = r1.json()["notice"]
    assert n1["company_name"] == "NewCo Systems"
    assert n1["role_title"] == "Platform Engineer"
    assert n1["opportunity_type"] == "POOL_CAMPUS"
    assert n1["deadline_iso"] == "2027-02-20"
    assert n1["current_version"] == 2
    assert n1["structured_data"]["company"]["company_name"]["source_text"] == orig_company_source

    # 2. Edit ONLY top-level fields + approve -> structured_data & action plan stay in sync
    r2 = client.put(
        f"/api/notices/{nid}/review",
        json={
            "company_name": "FinalCo Labs",
            "role_title": "SDE Intern",
            "opportunity_type": "ON_CAMPUS",
            "deadline_iso": "2027-03-15",
            "approve": True,
            "change_summary": "Confirmed top-level fields",
        },
    )
    assert r2.status_code == 200
    n2 = r2.json()["notice"]
    assert n2["company_name"] == "FinalCo Labs"
    assert n2["structured_data"]["company"]["company_name"]["value"] == "FinalCo Labs"
    assert n2["structured_data"]["company"]["company_name"]["status"] == "Confirmed"
    assert n2["structured_data"]["opportunity"]["role_title"]["value"] == "SDE Intern"
    assert n2["structured_data"]["opportunity"]["opportunity_type"]["value"] == "ON_CAMPUS"
    assert n2["structured_data"]["recruitment"]["deadline_iso"] == "2027-03-15"
    assert n2["current_version"] == 3
    assert n2["latest_evaluation"]["verdict"] == "eligible"

    # 3. Conflict resolution simulating NoticeIntelligenceHub.jsx payload
    up_conf = client.post(
        "/api/notices/text",
        json={
            "title": "ConflictCo Drive",
            "text": (
                "Company: ConflictCo\nRole: Backend Engineer\n"
                "Eligible Branches: CSE, EE\nBatch: 2027\nNo active backlogs\n\n"
                "Minimum CGPA: 7.0\n\nUpdated Minimum CGPA: 9.0\n"
            ),
        },
    )
    cn = up_conf.json()["notice"]
    assert len(cn["conflicts"]) >= 1
    sd_resolved = copy.deepcopy(cn["structured_data"])
    sd_resolved["eligibility"]["cgpa_cutoff"]["value"] = 7.5
    r_res = client.put(
        f"/api/notices/{cn['notice_id']}/review",
        json={
            "title": cn["title"],
            "company_name": "ConflictCo",
            "role_title": "Backend Engineer",
            "opportunity_type": "ON_CAMPUS",
            "deadline_iso": "2027-04-01",
            "structured_data": sd_resolved,
            "conflicts": [],
            "approve": True,
            "change_summary": "Human verified & approved notice",
        },
    )
    assert r_res.status_code == 200
    n_res = r_res.json()["notice"]
    assert n_res["conflicts"] == []
    assert n_res["structured_data"]["eligibility"]["cgpa_cutoff"]["status"] == "Confirmed"
    assert n_res["latest_evaluation"]["verdict"] == "eligible"


def test_failed_review_rolls_back_without_bumping_version_or_corrupting_notice(
    monkeypatch: pytest.MonkeyPatch,
    isolated_test_db: Session,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr("app.services.notice_extractor.UPLOADS_DIR", tmp_path)
    client = TestClient(app)

    up = client.post(
        "/api/notices/text",
        json={
            "title": "StableCo",
            "text": "Company: StableCo\nRole: SDE\nEligible Branches: EE\nBatch: 2027\nMinimum CGPA: 7.0\n",
        },
    )
    nid = up.json()["notice"]["notice_id"]

    # Invalid opportunity_type -> 422, version untouched
    r_bad = client.put(
        f"/api/notices/{nid}/review",
        json={"opportunity_type": "INVALID_TYPE", "company_name": "ShouldNotPersist"},
    )
    assert r_bad.status_code == 422
    after_bad = client.get(f"/api/notices/{nid}").json()
    assert after_bad["current_version"] == 1
    assert after_bad["company_name"] == "StableCo"
    assert after_bad["status"] == "draft_review"

    # Simulated DB commit error during approval -> 503, full rollback (no v2, no orphan eval!)
    eval_count_before = isolated_test_db.query(NoticeEligibilityEvaluationRecord).count()
    ver_count_before = isolated_test_db.query(NoticeVersionRecord).count()

    orig_commit = Session.commit

    def fail_commit(self):
        raise OperationalError("UPDATE", {}, Exception("simulated review commit failure"))

    monkeypatch.setattr(Session, "commit", fail_commit)
    try:
        r_fail = client.put(
            f"/api/notices/{nid}/review",
            json={"company_name": "CorruptedCo", "approve": True},
        )
    finally:
        monkeypatch.setattr(Session, "commit", orig_commit)

    assert r_fail.status_code == 503
    after_fail = client.get(f"/api/notices/{nid}").json()
    assert after_fail["current_version"] == 1
    assert after_fail["company_name"] == "StableCo"
    assert after_fail["status"] == "draft_review"
    assert isolated_test_db.query(NoticeEligibilityEvaluationRecord).count() == eval_count_before
    assert isolated_test_db.query(NoticeVersionRecord).count() == ver_count_before


def test_archived_reupload_and_cross_notice_conflict_isolation(
    monkeypatch: pytest.MonkeyPatch,
    isolated_test_db: Session,
    tmp_path: Path,
) -> None:
    """Verify:
    1. Archiving a notice and re-uploading the same PDF creates a fresh extraction (not duplicate).
    2. Unapproved draft_review notices do not inject cross-notice conflicts into new uploads.
    3. Approved notices for a different role or batch do not inject conflicts.
    4. Approved notices with equivalent date formats do not inject conflicts.
    """
    monkeypatch.setattr("app.services.notice_extractor.UPLOADS_DIR", tmp_path)
    inst = _seed_institution(isolated_test_db, "Iso Fix Campus", "INST-ISO-FIX")
    officer = _seed_user(
        isolated_test_db,
        inst=inst,
        email="officer@iso-fix.edu",
        name="Officer Iso Fix",
        role=InstitutionRole.PLACEMENT_OFFICER.value,
    )
    client = TestClient(app)

    # 1. Upload, archive, and re-upload exact same PDF -> fresh notice (duplicate=False)
    pdf_bytes = _make_pdf_bytes(
        "Company: ArchiveCheckCo\nRole: GET\nBatch: 2027\nRegistration Deadline: 23rd Oct 2026\n"
    )
    up1 = client.post(
        "/api/notices/upload",
        headers=officer["headers"],
        files={"file": ("archive_check.pdf", pdf_bytes, "application/pdf")},
    )
    assert up1.status_code == 200
    assert up1.json()["duplicate"] is False
    first_id = up1.json()["notice"]["notice_id"]

    # Archive first notice directly via DB (or officer endpoint)
    rec1 = isolated_test_db.query(PlacementNoticeRecord).filter_by(notice_id=first_id).first()
    assert rec1 is not None
    rec1.status = "archived"
    isolated_test_db.commit()

    up2 = client.post(
        "/api/notices/upload",
        headers=officer["headers"],
        files={"file": ("archive_check_reupload.pdf", pdf_bytes, "application/pdf")},
    )
    assert up2.status_code == 200
    assert up2.json()["duplicate"] is False
    second_id = up2.json()["notice"]["notice_id"]
    assert second_id != first_id

    # 2. Uploading a second notice while the first is still draft_review -> NO cross-notice conflict
    up_draft_2 = client.post(
        "/api/notices/text",
        headers=officer["headers"],
        json={
            "title": "ArchiveCheckCo Second Draft",
            "text": (
                "Company: ArchiveCheckCo\n"
                "Role: GET\n"
                "Batch: 2027\n"
                "Minimum CGPA: 8.5\n"
                "Registration Deadline: 28 Oct 2026\n"
            ),
        },
    )
    assert up_draft_2.status_code == 200
    assert up_draft_2.json()["notice"]["conflicts"] == []

    # Approve the second notice (GET, 2027, CGPA 8.5, 2026-10-28)
    r_app = client.put(
        f"/api/notices/{up_draft_2.json()['notice']['notice_id']}/review",
        headers=officer["headers"],
        json={"approve": True},
    )
    assert r_app.status_code == 200

    # 3. Different role against approved notice -> NO conflict
    up_diff_role = client.post(
        "/api/notices/text",
        headers=officer["headers"],
        json={
            "title": "ArchiveCheckCo Analyst",
            "text": (
                "Company: ArchiveCheckCo\n"
                "Role: Business Analyst\n"
                "Batch: 2027\n"
                "Minimum CGPA: 6.0\n"
                "Registration Deadline: 30 Oct 2026\n"
            ),
        },
    )
    assert up_diff_role.status_code == 200
    assert up_diff_role.json()["notice"]["conflicts"] == []

    # 4. Same company + role + batch with equivalent date format -> NO conflict
    up_equiv_date = client.post(
        "/api/notices/text",
        headers=officer["headers"],
        json={
            "title": "ArchiveCheckCo Equiv Date",
            "text": (
                "Company: ArchiveCheckCo\n"
                "Role: GET\n"
                "Batch: 2027\n"
                "Minimum CGPA: 8.5\n"
                "Registration Deadline: 28/10/2026\n"
            ),
        },
    )
    assert up_equiv_date.status_code == 200
    assert up_equiv_date.json()["notice"]["conflicts"] == []
