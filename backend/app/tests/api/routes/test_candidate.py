import json
import uuid
from datetime import datetime, time, timedelta
from typing import Any
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlmodel import select

from app.api.deps import SessionDep
from app.core.config import settings
from app.models import (
    Candidate,
    CandidateTest,
    CandidateTestAnswer,
    Organization,
    Question,
    QuestionRevision,
    Test,
    TestCandidatePublic,
)
from app.models.certificate import Certificate
from app.models.form import Form, FormField, FormFieldType, FormResponse
from app.models.location import Country, District, State
from app.models.organization_settings import (
    OrganizationSettings,
    OrganizationSettingsPayload,
    default_organization_settings,
)
from app.models.question import QuestionTag, QuestionType
from app.models.tag import Tag, TagType
from app.models.test import (
    MarksLevelEnum,
    OMRMode,
    QuestionSet,
    TestDistrict,
    TestQuestion,
    TestState,
    TestTag,
)
from app.tests.utils.candidate import (
    create_test_candidate,
    create_test_candidate_test,
    create_test_record,
)
from app.tests.utils.organization import create_random_organization
from app.tests.utils.question_revisions import create_random_question_revision
from app.tests.utils.role import get_org_role
from app.tests.utils.test import get_test_link
from app.tests.utils.user import (
    authentication_token_from_email,
    create_random_user,
    get_current_user_data,
)

from ...utils.matrix_match import (
    MATRIX_MATCH_CORRECT_ANSWER,
    MATRIX_MATCH_OPTIONS,
    create_matrix_match_test_setup,
)
from ...utils.utils import random_email, random_lower_string


def create_single_choice_question_revision(
    db: SessionDep,
    *,
    user_id: int,
    organization_id: int,
    question_text: str,
    correct_answer: int,
    marking_scheme: dict[str, float] | None = None,
) -> QuestionRevision:
    question = Question(organization_id=organization_id)
    db.add(question)
    db.flush()
    assert question.id is not None

    revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user_id,
        question_text=question_text,
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
        ],
        correct_answer=[correct_answer],
        marking_scheme=marking_scheme,
    )
    db.add(revision)
    db.flush()
    assert revision.id is not None

    question.last_revision_id = revision.id
    db.add(question)
    db.commit()
    db.refresh(revision)
    return revision


def enable_external_org_login(
    db: SessionDep, *, organization_id: int
) -> OrganizationSettings:
    payload = default_organization_settings()
    payload.external_login.value.enabled = True
    payload.external_login.value.block_anonymous_starts = True
    payload.test_timings.value.start_time = time(0, 1)
    payload.test_timings.value.end_time = time(23, 59)

    row = db.exec(
        select(OrganizationSettings).where(
            OrganizationSettings.organization_id == organization_id
        )
    ).first()
    if row is None:
        row = OrganizationSettings(
            organization_id=organization_id,
            settings=payload.model_dump(mode="json"),
        )
    else:
        row.settings = payload.model_dump(mode="json")
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def test_create_candidate(
    client: TestClient,
    db: SessionDep,
    get_user_candidate_token: dict[str, str],
) -> None:
    user = create_random_user(db)

    response = client.post(
        f"{settings.API_V1_STR}/candidate",
        json={"user_id": user.id},
        headers=get_user_candidate_token,
    )
    data = response.json()
    assert response.status_code == 200
    assert "id" in data
    assert data["is_active"] is True
    assert data["user_id"] == user.id

    response = client.post(
        f"{settings.API_V1_STR}/candidate",
        headers=get_user_candidate_token,
        json={},
    )
    data = response.json()
    assert response.status_code == 200
    assert "id" in data


def test_read_candidate(
    client: TestClient,
    db: SessionDep,
    get_user_testadmin_token: dict[str, str],
) -> None:
    user = create_random_user(db)
    candidate = Candidate(user_id=user.id)
    db.add(candidate)
    db.commit()

    response = client.get(
        f"{settings.API_V1_STR}/candidate",
        headers=get_user_testadmin_token,
    )
    data = response.json()
    assert response.status_code == 200
    current_index = len(data) - 1
    data[current_index]["user_id"] = user.id

    candidate = Candidate()
    db.add(candidate)
    db.commit()

    response = client.get(
        f"{settings.API_V1_STR}/candidate/{candidate.id}",
        headers=get_user_testadmin_token,
    )
    data = response.json()
    current_index = len(data) - 1
    assert response.status_code == 200
    assert data["user_id"] is None


def test_read_candidate_by_id(
    client: TestClient,
    db: SessionDep,
    get_user_stateadmin_token: dict[str, str],
) -> None:
    user_a = create_random_user(db)
    user_b = create_random_user(db)

    candidate_a = Candidate(user_id=user_a.id)
    candidate_aa = Candidate(user_id=user_a.id)
    candidate_b = Candidate(user_id=user_b.id)
    candidate_c = Candidate()

    db.add_all([candidate_a, candidate_aa, candidate_b, candidate_c])
    db.commit()

    response = client.get(
        f"{settings.API_V1_STR}/candidate/{candidate_aa.id}",
        headers=get_user_stateadmin_token,
    )
    data = response.json()

    assert response.status_code == 200
    assert data["user_id"] == user_a.id
    assert data["id"] == candidate_aa.id
    assert data["created_date"] == (
        candidate_aa.created_date.isoformat() if candidate_aa.created_date else None
    )
    assert data["modified_date"] == (
        candidate_aa.modified_date.isoformat() if candidate_aa.modified_date else None
    )
    assert data["is_active"] is True
    assert "is_deleted" not in data

    response = client.get(
        f"{settings.API_V1_STR}/candidate/{candidate_b.id}",
        headers=get_user_stateadmin_token,
    )
    data = response.json()

    assert response.status_code == 200
    assert data["user_id"] == user_b.id
    assert data["id"] == candidate_b.id
    assert data["created_date"] == (
        candidate_b.created_date.isoformat() if candidate_b.created_date else None
    )
    assert data["modified_date"] == (
        candidate_b.modified_date.isoformat() if candidate_b.modified_date else None
    )
    assert data["is_active"] is True
    assert "is_deleted" not in data

    response = client.get(
        f"{settings.API_V1_STR}/candidate/{candidate_c.id}",
        headers=get_user_stateadmin_token,
    )
    data = response.json()

    assert response.status_code == 200
    assert data["user_id"] is None
    assert data["id"] == candidate_c.id
    assert data["created_date"] == (
        candidate_c.created_date.isoformat() if candidate_c.created_date else None
    )
    assert data["modified_date"] == (
        candidate_c.modified_date.isoformat() if candidate_c.modified_date else None
    )
    assert data["is_active"] is True
    assert "is_deleted" not in data


def test_update_candidate(
    client: TestClient, db: SessionDep, get_user_candidate_token: dict[str, str]
) -> None:
    user_a = create_random_user(db)
    user_b = create_random_user(db)

    candidate_a = Candidate(user_id=user_a.id)
    candidate_aa = Candidate(user_id=user_a.id)
    candidate_b = Candidate(user_id=user_b.id)
    candidate_c = Candidate()

    db.add_all([candidate_a, candidate_aa, candidate_b, candidate_c])
    db.commit()

    response = client.put(
        f"{settings.API_V1_STR}/candidate/{candidate_aa.id}",
        json={"user_id": user_b.id},
        headers=get_user_candidate_token,
    )
    data = response.json()
    assert response.status_code == 200
    assert data["id"] == candidate_aa.id
    assert data["user_id"] == user_b.id

    response = client.put(
        f"{settings.API_V1_STR}/candidate/{candidate_aa.id}",
        json={"user_id": None},
        headers=get_user_candidate_token,
    )
    data = response.json()
    assert response.status_code == 200
    assert data["id"] == candidate_aa.id
    assert data["user_id"] is None

    response = client.put(
        f"{settings.API_V1_STR}/candidate/{candidate_c.id}",
        json={"user_id": user_a.id},
        headers=get_user_candidate_token,
    )
    data = response.json()
    assert response.status_code == 200
    assert data["id"] == candidate_c.id
    assert data["user_id"] == user_a.id


def test_visibility_candidate(
    client: TestClient, db: SessionDep, get_user_candidate_token: dict[str, str]
) -> None:
    user_a = create_random_user(db)
    user_b = create_random_user(db)

    candidate_aa = Candidate(user_id=user_a.id)
    candidate_b = Candidate(user_id=user_b.id)
    candidate_c = Candidate()

    db.add_all([candidate_aa, candidate_b, candidate_c])
    db.commit()

    response = client.patch(
        f"{settings.API_V1_STR}/candidate/{candidate_aa.id}",
        params={"is_active": True},
        headers=get_user_candidate_token,
    )
    data = response.json()
    assert response.status_code == 200
    assert data["id"] == candidate_aa.id
    assert data["is_active"] is True
    assert data["is_active"] is not False and not None

    response = client.patch(
        f"{settings.API_V1_STR}/candidate/{candidate_aa.id}",
        params={"is_active": False},
        headers=get_user_candidate_token,
    )
    data = response.json()
    assert response.status_code == 200
    assert data["id"] == candidate_aa.id
    assert data["is_active"] is False
    assert data["is_active"] is not True and not None

    response = client.patch(
        f"{settings.API_V1_STR}/candidate/{candidate_c.id}",
        params={"is_active": False},
        headers=get_user_candidate_token,
    )
    data = response.json()
    assert response.status_code == 200
    assert data["id"] == candidate_c.id
    assert data["is_active"] is False
    assert data["is_active"] is not True and not None


def test_delete_candidate(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    organization_id = get_current_user_data(client, get_user_superadmin_token)[
        "organization_id"
    ]
    user_a = create_random_user(db, organization_id=organization_id)
    user_b = create_random_user(db, organization_id=organization_id)

    candidate_aa = Candidate(user_id=user_a.id, organization_id=organization_id)
    candidate_b = Candidate(user_id=user_b.id, organization_id=organization_id)
    candidate_c = Candidate(organization_id=organization_id)

    db.add_all([candidate_aa, candidate_b, candidate_c])
    db.commit()

    response = client.delete(
        f"{settings.API_V1_STR}/candidate/{candidate_aa.id}",
        headers=get_user_superadmin_token,
    )
    data = response.json()
    assert response.status_code == 200

    assert "delete" in data["message"]

    response = client.get(
        f"{settings.API_V1_STR}/candidate/{candidate_aa.id}",
        headers=get_user_superadmin_token,
    )
    data = response.json()

    assert response.status_code == 404
    assert "id" not in data


def test_system_admin_can_delete_candidate(
    client: TestClient, db: SessionDep, get_user_systemadmin_token: dict[str, str]
) -> None:
    organization_id = get_current_user_data(client, get_user_systemadmin_token)[
        "organization_id"
    ]
    user = create_random_user(db, organization_id=organization_id)
    candidate = create_test_candidate(
        db, user_id=user.id, organization_id=organization_id
    )

    response = client.delete(
        f"{settings.API_V1_STR}/candidate/{candidate.id}",
        headers=get_user_systemadmin_token,
    )

    assert response.status_code == 200
    assert response.json()["message"] == "Candidate deleted successfully"

    deleted_candidate = db.get(Candidate, candidate.id)
    assert deleted_candidate is None


def test_delete_candidate_cascades_to_candidate_test(
    client: TestClient, db: SessionDep, get_user_systemadmin_token: dict[str, str]
) -> None:
    organization_id = get_current_user_data(client, get_user_systemadmin_token)[
        "organization_id"
    ]
    user = create_random_user(db, organization_id=organization_id)

    revision = create_random_question_revision(
        db, user_id=user.id, org_id=user.organization_id
    )
    db.refresh(revision)

    test = create_test_record(db, user_id=user.id, organization_id=user.organization_id)
    db.add(TestQuestion(test_id=test.id, question_revision_id=revision.id))
    db.commit()

    candidate = create_test_candidate(
        db, user_id=user.id, organization_id=user.organization_id
    )
    candidate_test = create_test_candidate_test(
        db,
        admin_id=user.id,
        test_id=test.id,
        candidate_id=candidate.id,
        question_revision_ids=[revision.id],
    )

    candidate_test_id = candidate_test.id
    assert candidate_test_id is not None
    assert db.get(CandidateTest, candidate_test_id) is not None

    response = client.delete(
        f"{settings.API_V1_STR}/candidate/{candidate.id}",
        headers=get_user_systemadmin_token,
    )

    assert response.status_code == 200
    assert response.json()["message"] == "Candidate deleted successfully"

    assert db.get(Candidate, candidate.id) is None
    assert db.get(CandidateTest, candidate_test_id) is None


def test_delete_candidate_cascades_to_candidate_test_answer(
    client: TestClient, db: SessionDep, get_user_systemadmin_token: dict[str, str]
) -> None:
    organization_id = get_current_user_data(client, get_user_systemadmin_token)[
        "organization_id"
    ]
    user = create_random_user(db, organization_id=organization_id)

    revision = create_random_question_revision(
        db, user_id=user.id, org_id=user.organization_id
    )
    revision.marking_scheme = {"correct": 10, "wrong": 0, "skipped": 0}
    db.add(revision)
    db.commit()
    db.refresh(revision)

    test = create_test_record(
        db,
        user_id=user.id,
        organization_id=user.organization_id,
        marks_level="question",
    )
    db.add(TestQuestion(test_id=test.id, question_revision_id=revision.id))
    db.commit()

    candidate = create_test_candidate(
        db, user_id=user.id, organization_id=user.organization_id
    )
    candidate_test = create_test_candidate_test(
        db,
        admin_id=user.id,
        test_id=test.id,
        candidate_id=candidate.id,
        question_revision_ids=[revision.id],
        is_submitted=True,
        end_time="2026-06-10T10:30:00",
    )

    answer = CandidateTestAnswer(
        candidate_test_id=candidate_test.id,
        question_revision_id=revision.id,
        response="[1]",
        visited=True,
    )
    db.add(answer)
    db.commit()
    db.refresh(answer)

    answer_id = answer.id
    candidate_test_id = candidate_test.id
    assert answer_id is not None
    assert db.get(CandidateTestAnswer, answer_id) is not None

    response = client.delete(
        f"{settings.API_V1_STR}/candidate/{candidate.id}",
        headers=get_user_systemadmin_token,
    )

    assert response.status_code == 200
    assert response.json()["message"] == "Candidate deleted successfully"

    assert db.get(Candidate, candidate.id) is None
    assert db.get(CandidateTest, candidate_test_id) is None
    assert db.get(CandidateTestAnswer, answer_id) is None


def test_delete_candidate_cascades_to_form_response(
    client: TestClient, db: SessionDep, get_user_systemadmin_token: dict[str, str]
) -> None:
    organization_id = get_current_user_data(client, get_user_systemadmin_token)[
        "organization_id"
    ]
    user = create_random_user(db, organization_id=organization_id)

    form = Form(
        name=random_lower_string(),
        organization_id=user.organization_id,
        created_by_id=user.id,
    )
    db.add(form)
    db.commit()
    db.refresh(form)

    test = create_test_record(
        db,
        user_id=user.id,
        organization_id=user.organization_id,
        form_id=form.id,
    )

    candidate = create_test_candidate(
        db, user_id=user.id, organization_id=user.organization_id
    )
    candidate_test = create_test_candidate_test(
        db,
        admin_id=user.id,
        test_id=test.id,
        candidate_id=candidate.id,
    )

    form_response = FormResponse(
        candidate_test_id=candidate_test.id,
        form_id=form.id,
        responses={"full_name": "Test User"},
    )
    db.add(form_response)
    db.commit()
    db.refresh(form_response)

    form_response_id = form_response.id
    candidate_test_id = candidate_test.id
    assert form_response_id is not None
    assert db.get(FormResponse, form_response_id) is not None

    response = client.delete(
        f"{settings.API_V1_STR}/candidate/{candidate.id}",
        headers=get_user_systemadmin_token,
    )

    assert response.status_code == 200
    assert response.json()["message"] == "Candidate deleted successfully"

    assert db.get(Candidate, candidate.id) is None
    assert db.get(CandidateTest, candidate_test_id) is None
    assert db.get(FormResponse, form_response_id) is None


def test_bulk_delete_candidates(
    client: TestClient, db: SessionDep, get_user_systemadmin_token: dict[str, str]
) -> None:
    organization_id = get_current_user_data(client, get_user_systemadmin_token)[
        "organization_id"
    ]

    candidate_one = create_test_candidate(db, organization_id=organization_id)
    candidate_two = create_test_candidate(db, organization_id=organization_id)
    candidate_three = create_test_candidate(db, organization_id=organization_id)

    response = client.request(
        "DELETE",
        f"{settings.API_V1_STR}/candidate",
        headers=get_user_systemadmin_token,
        json=[candidate_one.id, candidate_two.id, candidate_three.id],
    )

    assert response.status_code == 200
    data = response.json()
    assert data["delete_success_count"] == 3
    assert data["delete_failure_ids"] is None

    assert db.get(Candidate, candidate_one.id) is None
    assert db.get(Candidate, candidate_two.id) is None
    assert db.get(Candidate, candidate_three.id) is None


def test_bulk_delete_candidates_invalid_ids(
    client: TestClient, db: SessionDep, get_user_systemadmin_token: dict[str, str]
) -> None:
    _ = db
    response = client.request(
        "DELETE",
        f"{settings.API_V1_STR}/candidate",
        headers=get_user_systemadmin_token,
        json=[-999, -888],
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "Invalid Candidates selected for deletion"


def test_bulk_delete_candidates_different_organization(
    client: TestClient, db: SessionDep, get_user_systemadmin_token: dict[str, str]
) -> None:
    other_user = create_random_user(db)
    candidate = create_test_candidate(db, organization_id=other_user.organization_id)

    response = client.request(
        "DELETE",
        f"{settings.API_V1_STR}/candidate",
        headers=get_user_systemadmin_token,
        json=[candidate.id],
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "Invalid Candidates selected for deletion"

    assert db.get(Candidate, candidate.id) is not None


def test_bulk_delete_candidates_cascades_related_records(
    client: TestClient, db: SessionDep, get_user_systemadmin_token: dict[str, str]
) -> None:
    organization_id = get_current_user_data(client, get_user_systemadmin_token)[
        "organization_id"
    ]
    user = create_random_user(db, organization_id=organization_id)

    revision = create_random_question_revision(
        db, user_id=user.id, org_id=user.organization_id
    )
    revision.marking_scheme = {"correct": 10, "wrong": 0, "skipped": 0}
    db.add(revision)
    db.commit()
    db.refresh(revision)

    test = create_test_record(
        db,
        user_id=user.id,
        organization_id=user.organization_id,
        marks_level="question",
    )
    db.add(TestQuestion(test_id=test.id, question_revision_id=revision.id))
    db.commit()

    candidate_one = create_test_candidate(db, organization_id=organization_id)
    candidate_two = create_test_candidate(db, organization_id=organization_id)

    candidate_test_one = create_test_candidate_test(
        db,
        admin_id=user.id,
        test_id=test.id,
        candidate_id=candidate_one.id,
        question_revision_ids=[revision.id],
        is_submitted=True,
        end_time="2026-06-10T10:30:00",
    )
    candidate_test_two = create_test_candidate_test(
        db,
        admin_id=user.id,
        test_id=test.id,
        candidate_id=candidate_two.id,
        question_revision_ids=[revision.id],
    )

    answer = CandidateTestAnswer(
        candidate_test_id=candidate_test_one.id,
        question_revision_id=revision.id,
        response="[1]",
        visited=True,
    )
    db.add(answer)
    db.commit()
    db.refresh(answer)

    answer_id = answer.id
    candidate_test_one_id = candidate_test_one.id
    candidate_test_two_id = candidate_test_two.id

    response = client.request(
        "DELETE",
        f"{settings.API_V1_STR}/candidate",
        headers=get_user_systemadmin_token,
        json=[candidate_one.id, candidate_two.id],
    )

    assert response.status_code == 200
    data = response.json()
    assert data["delete_success_count"] == 2
    assert data["delete_failure_ids"] is None

    assert db.get(Candidate, candidate_one.id) is None
    assert db.get(Candidate, candidate_two.id) is None
    assert db.get(CandidateTest, candidate_test_one_id) is None
    assert db.get(CandidateTest, candidate_test_two_id) is None
    assert db.get(CandidateTestAnswer, answer_id) is None


def test_bulk_delete_candidates_superadmin(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    organization_id = get_current_user_data(client, get_user_superadmin_token)[
        "organization_id"
    ]

    candidate_one = create_test_candidate(db, organization_id=organization_id)
    candidate_two = create_test_candidate(db, organization_id=organization_id)

    response = client.request(
        "DELETE",
        f"{settings.API_V1_STR}/candidate",
        json=[candidate_one.id, candidate_two.id],
        headers=get_user_superadmin_token,
    )

    data = response.json()
    assert response.status_code == 200
    assert data["delete_success_count"] == 2
    assert data["delete_failure_ids"] is None

    assert db.get(Candidate, candidate_one.id) is None
    assert db.get(Candidate, candidate_two.id) is None


def test_bulk_delete_candidates_mixed_valid_and_invalid_ids(
    client: TestClient, db: SessionDep, get_user_systemadmin_token: dict[str, str]
) -> None:
    organization_id = get_current_user_data(client, get_user_systemadmin_token)[
        "organization_id"
    ]

    candidate = create_test_candidate(db, organization_id=organization_id)

    response = client.request(
        "DELETE",
        f"{settings.API_V1_STR}/candidate",
        headers=get_user_systemadmin_token,
        json=[candidate.id, -999999],
    )

    assert response.status_code == 404
    assert "invalid" in response.json()["detail"].lower()

    assert db.get(Candidate, candidate.id) is not None


def test_bulk_delete_candidates_state_admin_not_permitted(
    client: TestClient, db: SessionDep, get_user_stateadmin_token: dict[str, str]
) -> None:
    organization_id = get_current_user_data(client, get_user_stateadmin_token)[
        "organization_id"
    ]

    candidate = create_test_candidate(db, organization_id=organization_id)

    response = client.request(
        "DELETE",
        f"{settings.API_V1_STR}/candidate",
        headers=get_user_stateadmin_token,
        json=[candidate.id],
    )

    assert response.status_code == 401
    assert response.json()["detail"] == "User Not Permitted"

    assert db.get(Candidate, candidate.id) is not None


def test_bulk_delete_candidates_test_admin_not_permitted(
    client: TestClient, db: SessionDep, get_user_testadmin_token: dict[str, str]
) -> None:
    organization_id = get_current_user_data(client, get_user_testadmin_token)[
        "organization_id"
    ]

    candidate = create_test_candidate(db, organization_id=organization_id)

    response = client.request(
        "DELETE",
        f"{settings.API_V1_STR}/candidate",
        headers=get_user_testadmin_token,
        json=[candidate.id],
    )

    assert response.status_code == 401
    assert response.json()["detail"] == "User Not Permitted"

    assert db.get(Candidate, candidate.id) is not None


def test_bulk_delete_candidates_unauthenticated(
    client: TestClient, db: SessionDep
) -> None:
    _ = db
    response = client.request(
        "DELETE",
        f"{settings.API_V1_STR}/candidate",
        json=[1, 2, 3],
    )

    assert response.status_code == 401


# Test cases for Candidate and Tests


def test_create_candidate_test(
    client: TestClient, db: SessionDep, get_user_candidate_token: dict[str, str]
) -> None:
    user = create_random_user(db)

    candidate = Candidate(user_id=user.id)

    db.add(candidate)
    db.commit()

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=5,
        marks=10,
        completion_message=random_lower_string(),
        start_instructions=random_lower_string(),
        marks_level=None,
        link=random_lower_string(),
        no_of_attempts=1,
        shuffle=False,
        random_questions=False,
        no_of_random_questions=2,
        question_pagination=1,
        is_template=True,
        created_by_id=user.id,
    )
    db.add(test)
    db.commit()

    device = random_lower_string()
    start_time = "2025-03-19T10:00:00Z"
    end_time = "2025-03-19T12:00:00Z"

    response = client.post(
        f"{settings.API_V1_STR}/candidate_test",
        json={
            "test_id": test.id,
            "candidate_id": candidate.id,
            "device": device,
            "consent": True,
            "start_time": start_time,
            "end_time": end_time,
            "is_submitted": False,
            "admin_id": user.id,
        },
        headers=get_user_candidate_token,
    )
    data = response.json()
    assert response.status_code == 200
    assert "id" in data
    assert data["test_id"] == test.id
    assert data["candidate_id"] == candidate.id
    assert data["device"] == device
    assert data["is_submitted"] is False
    assert data["start_time"] == start_time.rstrip("Z")
    assert data["end_time"] == end_time.rstrip("Z")
    assert data["is_submitted"] is False


def test_read_candidate_test(
    client: TestClient, db: SessionDep, get_user_stateadmin_token: dict[str, str]
) -> None:
    user = create_random_user(db)

    candidate = Candidate(user_id=user.id)

    db.add(candidate)
    db.commit()

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=5,
        marks=10,
        completion_message=random_lower_string(),
        start_instructions=random_lower_string(),
        marks_level=None,
        link=random_lower_string(),
        no_of_attempts=1,
        shuffle=False,
        random_questions=False,
        no_of_random_questions=2,
        question_pagination=1,
        is_template=True,
        created_by_id=user.id,
    )
    db.add(test)
    db.commit()

    device = random_lower_string()
    start_time = "2025-03-19T10:00:00Z"
    end_time = "2025-03-19T12:00:00Z"

    candidate_test = CandidateTest(
        test_id=test.id,
        candidate_id=candidate.id,
        device=device,
        consent=True,
        start_time=start_time,
        end_time=end_time,
        is_submitted=False,
        admin_id=user.id,
    )

    db.add(candidate_test)
    db.commit()
    response = client.get(
        f"{settings.API_V1_STR}/candidate_test",
        headers=get_user_stateadmin_token,
    )
    data = response.json()
    assert response.status_code == 200
    assert "id" in data[0]
    assert any(item["test_id"] == test.id for item in data)
    assert any(item["candidate_id"] == candidate.id for item in data)
    assert any(item["device"] == device for item in data)
    assert any(item["is_submitted"] is False for item in data)
    assert any(item["start_time"] == start_time.rstrip("Z") for item in data)
    assert any(item["end_time"] == end_time.rstrip("Z") for item in data)


def test_read_candidate_test_by_id(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user = create_random_user(db)

    candidate_a = Candidate(user_id=user.id)
    candidate_b = Candidate()

    db.add_all([candidate_a, candidate_b])
    db.commit()

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=5,
        marks=10,
        completion_message=random_lower_string(),
        start_instructions=random_lower_string(),
        marks_level=None,
        link=random_lower_string(),
        no_of_attempts=1,
        shuffle=False,
        random_questions=False,
        no_of_random_questions=2,
        question_pagination=1,
        is_template=True,
        created_by_id=user.id,
    )
    db.add(test)
    db.commit()

    device_a = random_lower_string()
    start_time_a = "2025-02-19T10:00:00Z"
    end_time_a = "2025-03-16T12:00:00Z"

    candidate_a_test = CandidateTest(
        admin_id=user.id,
        test_id=test.id,
        candidate_id=candidate_a.id,
        device=device_a,
        consent=True,
        start_time=start_time_a,
        end_time=end_time_a,
        is_submitted=False,
    )

    db.add(candidate_a_test)
    db.commit()

    device_b = random_lower_string()
    start_time_b = "2025-02-10T10:00:00Z"
    end_time_b = "2025-03-14T12:00:00Z"

    candidate_b_test = CandidateTest(
        test_id=test.id,
        candidate_id=candidate_b.id,
        device=device_b,
        consent=True,
        start_time=start_time_b,
        end_time=end_time_b,
        is_submitted=False,
        admin_id=user.id,
    )

    db.add(candidate_b_test)
    db.commit()

    response = client.get(
        f"{settings.API_V1_STR}/candidate_test/{candidate_a_test.id}",
        headers=get_user_superadmin_token,
    )
    data = response.json()
    assert response.status_code == 200
    assert "id" in data
    assert data["test_id"] == test.id
    assert data["candidate_id"] == candidate_a.id
    assert data["device"] == device_a
    assert data["is_submitted"] is False
    assert data["start_time"] == start_time_a.rstrip("Z")
    assert data["end_time"] == end_time_a.rstrip("Z")
    assert data["is_submitted"] is False


def test_update_candidate_test_by_id(
    client: TestClient, db: SessionDep, get_user_candidate_token: dict[str, str]
) -> None:
    user = create_random_user(db)

    candidate_a = Candidate(user_id=user.id)
    candidate_b = Candidate()

    db.add_all([candidate_a, candidate_b])
    db.commit()

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=5,
        marks=10,
        completion_message=random_lower_string(),
        start_instructions=random_lower_string(),
        marks_level=None,
        link=random_lower_string(),
        no_of_attempts=1,
        shuffle=False,
        random_questions=False,
        no_of_random_questions=2,
        question_pagination=1,
        is_template=True,
        created_by_id=user.id,
    )
    db.add(test)
    db.commit()

    device_a = random_lower_string()
    start_time_a = "2025-02-19T10:00:00Z"
    end_time_a = "2025-03-16T12:00:00Z"
    consent = False
    is_submitted = False

    candidate_a_test = CandidateTest(
        test_id=test.id,
        candidate_id=candidate_a.id,
        device=device_a,
        consent=consent,
        start_time=start_time_a,
        end_time=end_time_a,
        is_submitted=is_submitted,
        admin_id=user.id,
    )

    db.add(candidate_a_test)
    db.commit()

    device_b = random_lower_string()
    start_time_b = "2025-02-10T10:00:00Z"
    end_time_b = "2025-03-14T12:00:00Z"

    candidate_b_test = CandidateTest(
        test_id=test.id,
        candidate_id=candidate_b.id,
        device=device_b,
        consent=True,
        start_time=start_time_b,
        end_time=end_time_b,
        is_submitted=False,
        admin_id=user.id,
    )

    db.add(candidate_b_test)
    db.commit()

    # Changing Device
    response = client.put(
        f"{settings.API_V1_STR}/candidate_test/{candidate_a_test.id}",
        json={
            "device": device_b,
            "consent": consent,
            "end_time": end_time_a,
            "is_submitted": is_submitted,
        },
        headers=get_user_candidate_token,
    )
    data = response.json()
    assert response.status_code == 200

    assert data["device"] == device_b
    assert data["device"] != device_a
    assert data["consent"] == consent
    assert data["end_time"] == end_time_a.rstrip("Z")
    assert data["is_submitted"] == is_submitted

    # Changing Consent
    response = client.put(
        f"{settings.API_V1_STR}/candidate_test/{candidate_a_test.id}",
        json={
            "device": device_b,
            "consent": True,
            "end_time": end_time_a,
            "is_submitted": is_submitted,
        },
        headers=get_user_candidate_token,
    )
    data = response.json()
    assert response.status_code == 200

    assert data["device"] == device_b
    assert data["device"] != device_a
    assert data["consent"] is True
    assert data["consent"] != consent
    assert data["end_time"] == end_time_a.rstrip("Z")
    assert data["is_submitted"] == is_submitted

    # Changing End Time
    response = client.put(
        f"{settings.API_V1_STR}/candidate_test/{candidate_a_test.id}",
        json={
            "device": device_b,
            "consent": True,
            "end_time": end_time_b,
            "is_submitted": is_submitted,
        },
        headers=get_user_candidate_token,
    )
    data = response.json()
    assert response.status_code == 200

    assert data["device"] == device_b
    assert data["device"] != device_a
    assert data["consent"] is True
    assert data["consent"] != consent
    assert data["end_time"] == end_time_b.rstrip("Z")
    assert data["end_time"] != end_time_a.rstrip("Z")
    assert data["is_submitted"] == is_submitted

    # Changing is_submitted
    response = client.put(
        f"{settings.API_V1_STR}/candidate_test/{candidate_a_test.id}",
        json={
            "device": device_b,
            "consent": True,
            "end_time": end_time_b,
            "is_submitted": True,
        },
        headers=get_user_candidate_token,
    )
    data = response.json()
    assert response.status_code == 200

    assert data["device"] == device_b
    assert data["device"] != device_a
    assert data["consent"] is True
    assert data["consent"] != consent
    assert data["end_time"] == end_time_b.rstrip("Z")
    assert data["end_time"] != end_time_a.rstrip("Z")
    assert data["is_submitted"] is True
    assert data["is_submitted"] != is_submitted


# Test cases for Candidate-Tests & Answers


def test_create_candidate_test_answers(
    client: TestClient, db: SessionDep, get_user_candidate_token: dict[str, str]
) -> None:
    user = create_random_user(db)

    candidate = Candidate(user_id=user.id)

    db.add(candidate)
    db.commit()

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=5,
        marks=10,
        completion_message=random_lower_string(),
        start_instructions=random_lower_string(),
        marks_level=None,
        link=random_lower_string(),
        no_of_attempts=1,
        shuffle=False,
        random_questions=False,
        no_of_random_questions=2,
        question_pagination=1,
        is_template=True,
        created_by_id=user.id,
    )
    db.add(test)
    db.commit()

    device = random_lower_string()
    start_time = "2025-02-10T10:00:00Z"
    end_time = "2025-03-14T12:00:00Z"
    consent = True
    is_submitted = False

    candidate_test = CandidateTest(
        test_id=test.id,
        candidate_id=candidate.id,
        device=device,
        consent=consent,
        start_time=start_time,
        end_time=end_time,
        is_submitted=is_submitted,
        admin_id=user.id,
    )

    db.add(candidate_test)
    db.commit()

    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)

    # Create question first
    question_a = Question(organization_id=org.id)
    db.add(question_a)
    db.flush()

    # Create question revision linked to the question
    question_revision_a = QuestionRevision(
        question_id=question_a.id,
        created_by_id=user.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
        ],
        correct_answer=[1],
    )
    db.add(question_revision_a)
    db.flush()

    # Set the last_revision_id on the question
    question_a.last_revision_id = question_revision_a.id
    db.commit()
    db.refresh(question_a)
    db.refresh(question_revision_a)

    response = client.post(
        f"{settings.API_V1_STR}/candidate_test_answer",
        json={
            "candidate_test_id": candidate_test.id,
            "question_revision_id": question_revision_a.id,  # Use the revision ID
            "response": random_lower_string(),
            "visited": False,
            "time_spent": 4,
        },
        headers=get_user_candidate_token,
    )

    data = response.json()
    assert response.status_code == 200
    assert data["candidate_test_id"] == candidate_test.id
    assert data["question_revision_id"] == question_revision_a.id
    assert data["response"] is not None
    assert data["visited"] is False
    assert data["time_spent"] == 4


def test_read_candidate_test_answer(
    client: TestClient, db: SessionDep, get_user_systemadmin_token: dict[str, str]
) -> None:
    user = create_random_user(db)

    candidate = Candidate(user_id=user.id)

    db.add(candidate)
    db.commit()

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=5,
        marks=10,
        completion_message=random_lower_string(),
        start_instructions=random_lower_string(),
        marks_level=None,
        link=random_lower_string(),
        no_of_attempts=1,
        shuffle=False,
        random_questions=False,
        no_of_random_questions=2,
        question_pagination=1,
        is_template=True,
        created_by_id=user.id,
    )
    db.add(test)
    db.commit()

    device = random_lower_string()
    start_time = "2025-02-10T10:00:00Z"
    end_time = "2025-03-14T12:00:00Z"
    consent = True
    is_submitted = False

    candidate_test = CandidateTest(
        test_id=test.id,
        candidate_id=candidate.id,
        device=device,
        consent=consent,
        start_time=start_time,
        end_time=end_time,
        is_submitted=is_submitted,
        admin_id=user.id,
    )

    db.add(candidate_test)
    db.commit()

    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)

    # Create questions first
    question_a = Question(organization_id=org.id)
    question_b = Question(organization_id=org.id)
    db.add_all([question_a, question_b])
    db.flush()

    # Create question revisions
    question_revision_a = QuestionRevision(
        question_id=question_a.id,
        created_by_id=user.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
        ],
        correct_answer=[1],
    )

    question_revision_b = QuestionRevision(
        question_id=question_b.id,
        created_by_id=user.id,
        question_text=random_lower_string(),
        question_type=QuestionType.multi_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
            {"id": 3, "key": "C", "value": "Option 3"},
        ],
        correct_answer=[1, 2],
    )

    db.add_all([question_revision_a, question_revision_b])
    db.flush()

    # Set the last_revision_id on the questions
    question_a.last_revision_id = question_revision_a.id
    question_b.last_revision_id = question_revision_b.id
    db.commit()
    db.refresh(question_a)
    db.refresh(question_b)
    db.refresh(question_revision_a)
    db.refresh(question_revision_b)

    response_a = random_lower_string()
    response_b = random_lower_string()

    candidate_test_answer_a = CandidateTestAnswer(
        candidate_test_id=candidate_test.id,
        question_revision_id=question_revision_a.id,
        response=response_a,
        visited=False,
        time_spent=4,
    )

    candidate_test_answer_b = CandidateTestAnswer(
        candidate_test_id=candidate_test.id,
        question_revision_id=question_revision_b.id,
        response=response_b,
        visited=True,
        time_spent=56,
    )

    db.add_all([candidate_test_answer_a, candidate_test_answer_b])
    db.commit()

    response = client.get(
        f"{settings.API_V1_STR}/candidate_test_answer",
        headers=get_user_systemadmin_token,
    )
    data = response.json()
    assert response.status_code == 200
    assert any(
        item["candidate_test_id"] == candidate_test_answer_a.candidate_test_id
        for item in data
    )
    assert any(item["question_revision_id"] == question_revision_a.id for item in data)
    assert any(item["response"] == candidate_test_answer_a.response for item in data)
    assert any(item["visited"] is False for item in data)
    assert any(item["time_spent"] == 4 for item in data)
    assert any(
        item["candidate_test_id"] == candidate_test_answer_b.candidate_test_id
        for item in data
    )
    assert any(item["question_revision_id"] == question_revision_b.id for item in data)
    assert any(item["response"] == response_b for item in data)
    assert any(item["visited"] is True for item in data)
    assert any(item["time_spent"] == 56 for item in data)


def test_read_candidate_test_answer_by_id(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user = create_random_user(db)

    candidate = Candidate(user_id=user.id)

    db.add(candidate)
    db.commit()

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=5,
        marks=10,
        completion_message=random_lower_string(),
        start_instructions=random_lower_string(),
        marks_level=None,
        link=random_lower_string(),
        no_of_attempts=1,
        shuffle=False,
        random_questions=False,
        no_of_random_questions=2,
        question_pagination=1,
        is_template=True,
        created_by_id=user.id,
    )
    db.add(test)
    db.commit()

    device = random_lower_string()
    start_time = "2025-02-10T10:00:00Z"
    end_time = "2025-03-14T12:00:00Z"
    consent = True
    is_submitted = False

    candidate_test = CandidateTest(
        admin_id=user.id,
        test_id=test.id,
        candidate_id=candidate.id,
        device=device,
        consent=consent,
        start_time=start_time,
        end_time=end_time,
        is_submitted=is_submitted,
    )

    db.add(candidate_test)
    db.commit()

    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)

    # Create questions first
    question_a = Question(organization_id=org.id)
    question_b = Question(organization_id=org.id)
    db.add_all([question_a, question_b])
    db.flush()

    # Create question revisions
    question_revision_a = QuestionRevision(
        question_id=question_a.id,
        created_by_id=user.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
        ],
        correct_answer=[1],
    )

    question_revision_b = QuestionRevision(
        question_id=question_b.id,
        created_by_id=user.id,
        question_text=random_lower_string(),
        question_type=QuestionType.multi_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option A"},
            {"id": 2, "key": "B", "value": "Option B"},
            {"id": 3, "key": "C", "value": "Option C"},
        ],
        correct_answer=[2, 3],
    )

    db.add_all([question_revision_a, question_revision_b])
    db.flush()

    # Set the last_revision_id on the questions
    question_a.last_revision_id = question_revision_a.id
    question_b.last_revision_id = question_revision_b.id
    db.commit()
    db.refresh(question_a)
    db.refresh(question_b)
    db.refresh(question_revision_a)
    db.refresh(question_revision_b)

    response_a = random_lower_string()
    response_b = random_lower_string()

    candidate_test_answer_a = CandidateTestAnswer(
        candidate_test_id=candidate_test.id,
        question_revision_id=question_revision_a.id,
        response=response_a,
        visited=False,
        time_spent=4,
    )

    candidate_test_answer_b = CandidateTestAnswer(
        candidate_test_id=candidate_test.id,
        question_revision_id=question_revision_b.id,
        response=response_b,
        visited=True,
        time_spent=56,
    )

    db.add_all([candidate_test_answer_a, candidate_test_answer_b])
    db.commit()

    response = client.get(
        f"{settings.API_V1_STR}/candidate_test_answer/{candidate_test_answer_a.id}",
        headers=get_user_superadmin_token,
    )
    data = response.json()
    assert response.status_code == 200
    assert data["id"] == candidate_test_answer_a.id
    assert data["candidate_test_id"] == candidate_test.id
    assert data["question_revision_id"] == question_revision_a.id
    assert data["response"] == response_a
    assert data["visited"] is False
    assert data["time_spent"] == 4


def test_update_candidate_test_answer(
    client: TestClient, db: SessionDep, get_user_candidate_token: dict[str, str]
) -> None:
    user = create_random_user(db)

    candidate = Candidate()

    db.add(candidate)
    db.commit()

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=5,
        marks=10,
        completion_message=random_lower_string(),
        start_instructions=random_lower_string(),
        marks_level=None,
        link=random_lower_string(),
        no_of_attempts=1,
        shuffle=False,
        random_questions=False,
        no_of_random_questions=2,
        question_pagination=1,
        is_template=True,
        created_by_id=user.id,
    )
    db.add(test)
    db.commit()

    device = random_lower_string()
    start_time = "2025-02-10T10:00:00Z"
    end_time = "2025-03-14T12:00:00Z"
    consent = True
    is_submitted = False

    candidate_test = CandidateTest(
        admin_id=user.id,
        test_id=test.id,
        candidate_id=candidate.id,
        device=device,
        consent=consent,
        start_time=start_time,
        end_time=end_time,
        is_submitted=is_submitted,
    )

    db.add(candidate_test)
    db.commit()

    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)

    # Create questions first
    question_a = Question(organization_id=org.id)
    question_b = Question(organization_id=org.id)
    db.add_all([question_a, question_b])
    db.flush()

    # Create question revisions
    question_revision_a = QuestionRevision(
        question_id=question_a.id,
        created_by_id=user.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
        ],
        correct_answer=[1],
    )

    question_revision_b = QuestionRevision(
        question_id=question_b.id,
        created_by_id=user.id,
        question_text=random_lower_string(),
        question_type=QuestionType.multi_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option A"},
            {"id": 2, "key": "B", "value": "Option B"},
            {"id": 3, "key": "C", "value": "Option C"},
        ],
        correct_answer=[1, 2],
    )

    db.add_all([question_revision_a, question_revision_b])
    db.flush()

    # Set the last_revision_id on the questions
    question_a.last_revision_id = question_revision_a.id
    question_b.last_revision_id = question_revision_b.id
    db.commit()
    db.refresh(question_a)
    db.refresh(question_b)
    db.refresh(question_revision_a)
    db.refresh(question_revision_b)

    response_a = random_lower_string()
    response_b = random_lower_string()

    candidate_test_answer_a = CandidateTestAnswer(
        candidate_test_id=candidate_test.id,
        question_revision_id=question_revision_a.id,
        response=response_a,
        visited=False,
        time_spent=4,
    )

    candidate_test_answer_b = CandidateTestAnswer(
        candidate_test_id=candidate_test.id,
        question_revision_id=question_revision_b.id,
        response=response_b,
        visited=True,
        time_spent=56,
    )

    db.add_all([candidate_test_answer_a, candidate_test_answer_b])
    db.commit()

    response = client.put(
        f"{settings.API_V1_STR}/candidate_test_answer/{candidate_test_answer_a.id}",
        json={
            "response": response_b,
            "visited": True,
            "time_spent": 56,
        },
        headers=get_user_candidate_token,
    )
    data = response.json()
    assert response.status_code == 200
    assert data["response"] == response_b
    assert data["visited"] is True
    assert data["time_spent"] == 56


def test_start_test_for_candidate(
    client: TestClient,
    db: SessionDep,
) -> None:
    """Test the start_test endpoint that creates anonymous candidates."""
    user = create_random_user(db)

    # Create a test
    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        start_instructions="Test instructions",
        link=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    test_link = get_test_link(db, test_id=test.id, admin_id=user.id)

    # Test start_test endpoint - no authentication required
    payload = {
        "test_link_uuid": test_link.uuid,
        "device_info": "Chrome Browser on MacOS",
    }

    response = client.post(f"{settings.API_V1_STR}/candidate/start_test", json=payload)
    data = response.json()
    assert response.status_code == 200
    assert "candidate_uuid" in data
    assert "candidate_test_id" in data

    # Verify candidate was created in database
    candidate_test_id = data["candidate_test_id"]
    candidate_test = db.get(CandidateTest, candidate_test_id)
    assert candidate_test is not None
    assert candidate_test.test_id == test.id
    assert candidate_test.device == "Chrome Browser on MacOS"
    assert candidate_test.consent is True

    # Verify candidate has UUID
    candidate = db.get(Candidate, candidate_test.candidate_id)
    assert candidate is not None
    assert candidate.identity is not None
    assert candidate.user_id is None  # Anonymous candidate

    # Verify end_time is None initially (will be set when test is submitted)
    assert candidate_test.end_time is None
    assert candidate_test.is_submitted is False


def test_start_test_inactive_test(client: TestClient, db: SessionDep) -> None:
    """Test that start_test fails for inactive tests."""
    user = create_random_user(db)

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=False,  # Inactive test
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": "Chrome"}
    response = client.post(f"{settings.API_V1_STR}/candidate/start_test", json=payload)

    assert response.status_code == 404
    assert "Test not found or not active" in response.json()["detail"]


def test_get_test_questions(client: TestClient, db: SessionDep) -> None:
    """Test the test_questions endpoint with candidate UUID verification."""
    user = create_random_user(db)

    # Create organization and question setup
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    # Create question with revision
    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text="What is 2+2?",
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "3"},
            {"id": 2, "key": "B", "value": "4"},
            {"id": 3, "key": "C", "value": "5"},
        ],
        correct_answer=[1],
    )
    db.add(question_revision)
    db.flush()

    question.last_revision_id = question_revision.id
    db.commit()
    db.refresh(question_revision)

    # Create test
    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        organization_id=org.id,
    )
    db.add(test)
    db.commit()

    # Link question to test
    test_question = TestQuestion(
        test_id=test.id, question_revision_id=question_revision.id
    )
    db.add(test_question)
    db.commit()

    # Create candidate and candidate_test using start_test endpoint
    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": "Test Device"}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()

    identity = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    # Test get_test_questions endpoint
    response = client.get(
        f"{settings.API_V1_STR}/candidate/test_questions/{candidate_test_id}",
        params={"candidate_uuid": identity},
    )
    data = response.json()

    assert response.status_code == 200
    assert "id" in data  # Test ID
    assert "name" in data  # Test name
    assert "question_revisions" in data  # Questions (safe, no answers)
    assert "candidate_test" in data
    assert data["id"] == test.id
    assert isinstance(data["question_revisions"], list)
    assert data["candidate_test"]["id"] == candidate_test_id

    # Verify questions don't contain answers (security check)
    if data["question_revisions"]:
        question_data = data["question_revisions"][0]
        assert "question_text" in question_data
        assert "options" in question_data
        assert "correct_answer" not in question_data  # Should not expose answers
        assert "solution" not in question_data  # Should not expose solutions

    # Verify the response can be validated against TestCandidatePublic model
    test_candidate_response = TestCandidatePublic.model_validate(data)
    assert test_candidate_response.id == test.id
    assert test_candidate_response.candidate_test.id == candidate_test_id


def test_get_test_questions_returns_question_sets_for_sectioned_test(
    client: TestClient, db: SessionDep
) -> None:
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    assert user.id is not None
    assert org.id is not None

    revision_one = create_single_choice_question_revision(
        db,
        user_id=user.id,
        organization_id=org.id,
        question_text="Physics question",
        correct_answer=1,
        marking_scheme=None,
    )
    revision_two = create_single_choice_question_revision(
        db,
        user_id=user.id,
        organization_id=org.id,
        question_text="Chemistry question",
        correct_answer=2,
        marking_scheme=None,
    )

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    physics = QuestionSet(
        test_id=test.id,
        title="Physics",
        description="Section A",
        display_order=1,
        max_questions_allowed_to_attempt=1,
        marking_scheme={"correct": 4, "wrong": -1, "skipped": 0},
    )
    chemistry = QuestionSet(
        test_id=test.id,
        title="Chemistry",
        description="Section B",
        display_order=2,
        max_questions_allowed_to_attempt=1,
        marking_scheme={"correct": 3, "wrong": -1, "skipped": 0},
    )
    db.add(physics)
    db.add(chemistry)
    db.commit()
    db.refresh(physics)
    db.refresh(chemistry)

    db.add(
        TestQuestion(
            test_id=test.id,
            question_revision_id=revision_one.id,
            question_set_id=physics.id,
        )
    )
    db.add(
        TestQuestion(
            test_id=test.id,
            question_revision_id=revision_two.id,
            question_set_id=chemistry.id,
        )
    )
    db.commit()
    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Test Device"},
    )
    start_data = start_response.json()
    assert start_response.status_code == 200

    candidate_test = db.get(CandidateTest, start_data["candidate_test_id"])
    assert candidate_test is not None
    assert candidate_test.question_revision_ids == [revision_one.id, revision_two.id]
    assert candidate_test.question_set_ids == [physics.id, chemistry.id]

    response = client.get(
        f"{settings.API_V1_STR}/candidate/test_questions/{candidate_test.id}",
        params={"candidate_uuid": start_data["candidate_uuid"]},
    )
    data = response.json()

    assert response.status_code == 200
    assert data["question_sets"] is not None
    assert [question_set["title"] for question_set in data["question_sets"]] == [
        "Physics",
        "Chemistry",
    ]
    assert data["question_sets"][0]["question_revisions"][0]["id"] == revision_one.id
    assert data["question_sets"][1]["question_revisions"][0]["id"] == revision_two.id
    assert [question["id"] for question in data["question_revisions"]] == [
        revision_one.id,
        revision_two.id,
    ]


def test_get_test_questions_omr_optional_yes(
    client: TestClient, db: SessionDep
) -> None:
    user = create_random_user(db)

    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "3"},
            {"id": 2, "key": "B", "value": "4"},
        ],
        correct_answer=[2],
    )
    db.add(question_revision)
    db.flush()

    question.last_revision_id = question_revision.id
    db.commit()

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
        omr=OMRMode.OPTIONAL,
        organization_id=org.id,
    )
    db.add(test)
    db.commit()

    db.add(TestQuestion(test_id=test.id, question_revision_id=question_revision.id))
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {
        "test_link_uuid": test_link.uuid,
        "device_info": "Test Device",
    }
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )

    start_data = start_response.json()
    candidate_test_id = start_data["candidate_test_id"]

    response = client.get(
        f"{settings.API_V1_STR}/candidate/test_questions/{candidate_test_id}",
        params={
            "candidate_uuid": start_data["candidate_uuid"],
            "use_omr": True,
        },
    )
    assert response.status_code == 200
    data = response.json()
    question_data = data["question_revisions"][0]
    assert question_data["question_text"] is None
    for option in question_data["options"]:
        assert "value" not in option


def test_get_test_questions_omr_mode(client: TestClient, db: SessionDep) -> None:
    """Test that OMR mode excludes question_text and option.value from response."""
    user = create_random_user(db)

    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "3"},
            {"id": 2, "key": "B", "value": "4"},
            {"id": 3, "key": "C", "value": "5"},
        ],
        correct_answer=[2],
    )
    db.add(question_revision)
    db.flush()

    question.last_revision_id = question_revision.id
    db.commit()
    db.refresh(question_revision)

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
        omr=OMRMode.ALWAYS,
        organization_id=org.id,
    )
    db.add(test)
    db.commit()

    test_question = TestQuestion(
        test_id=test.id, question_revision_id=question_revision.id
    )
    db.add(test_question)
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": "Test Device"}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()

    identity = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    response = client.get(
        f"{settings.API_V1_STR}/candidate/test_questions/{candidate_test_id}",
        params={"candidate_uuid": identity},
    )
    data = response.json()

    assert response.status_code == 200
    assert "question_revisions" in data
    assert isinstance(data["question_revisions"], list)
    assert len(data["question_revisions"]) > 0

    question_data = data["question_revisions"][0]
    assert question_data["question_text"] is None

    assert "options" in question_data
    assert question_data["options"] is not None
    for option in question_data["options"]:
        assert "id" in option
        assert "key" in option

    assert "id" in question_data
    assert "question_type" in question_data
    assert "is_mandatory" in question_data


def test_get_test_questions_normal_mode(client: TestClient, db: SessionDep) -> None:
    """Test that normal mode (omr=false) includes question_text and option.value."""
    user = create_random_user(db)

    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text="What is 2+2?",
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "3"},
            {"id": 2, "key": "B", "value": "4"},
            {"id": 3, "key": "C", "value": "5"},
        ],
        correct_answer=[2],
    )
    db.add(question_revision)
    db.flush()

    question.last_revision_id = question_revision.id
    db.commit()
    db.refresh(question_revision)

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
        omr=OMRMode.NEVER,
        organization_id=org.id,
    )
    db.add(test)
    db.commit()

    test_question = TestQuestion(
        test_id=test.id, question_revision_id=question_revision.id
    )
    db.add(test_question)
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": "Test Device"}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()

    identity = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    response = client.get(
        f"{settings.API_V1_STR}/candidate/test_questions/{candidate_test_id}",
        params={"candidate_uuid": identity},
    )
    data = response.json()

    assert response.status_code == 200
    assert "question_revisions" in data
    assert isinstance(data["question_revisions"], list)
    assert len(data["question_revisions"]) > 0

    question_data = data["question_revisions"][0]
    assert question_data["question_text"] == "What is 2+2?"

    assert "options" in question_data
    assert question_data["options"] is not None
    for option in question_data["options"]:
        assert "id" in option
        assert "key" in option
        assert "value" in option

        if option["key"] == "A":
            assert option["value"] == "3"
        elif option["key"] == "B":
            assert option["value"] == "4"
        elif option["key"] == "C":
            assert option["value"] == "5"


def test_get_test_questions_invalid_uuid(client: TestClient, db: SessionDep) -> None:
    """Test that test_questions endpoint fails with invalid candidate UUID."""
    user = create_random_user(db)

    # Create test and candidate_test normally
    test = Test(
        name=random_lower_string(), created_by_id=user.id, link=random_lower_string()
    )
    db.add(test)
    db.commit()

    # Start test to create candidate_test
    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    candidate_test_id = start_response.json()["candidate_test_id"]

    # Try with fake UUID
    import uuid

    fake_uuid = str(uuid.uuid4())

    response = client.get(
        f"{settings.API_V1_STR}/candidate/test_questions/{candidate_test_id}",
        params={"candidate_uuid": fake_uuid},
    )

    assert response.status_code == 404
    assert "Candidate test not found or invalid UUID" in response.json()["detail"]


def test_submit_answer_for_qr_candidate(client: TestClient, db: SessionDep) -> None:
    """Test QR code candidate can submit answers using UUID authentication."""
    user = create_random_user(db)

    # Create organization and question setup
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    # Create question with revision
    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text="What is 3+3?",
        question_type=QuestionType.multi_choice,
        options=[
            {"id": 1, "key": "A", "value": "5"},
            {"id": 2, "key": "B", "value": "6"},
            {"id": 3, "key": "C", "value": "7"},
        ],
        correct_answer=[1, 2],
    )
    db.add(question_revision)
    db.flush()

    question.last_revision_id = question_revision.id
    db.commit()
    db.refresh(question_revision)

    # Create test
    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()

    # Link question to test
    test_question = TestQuestion(
        test_id=test.id, question_revision_id=question_revision.id
    )
    db.add(test_question)
    db.commit()

    # Start test (creates candidate with UUID)
    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": "QR Test Device"}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    # Submit answer using new endpoint (no authentication required, just UUID)
    answer_payload = {
        "question_revision_id": question_revision.id,
        "response": "[1,2]",  # Answer choice
        "visited": True,
        "time_spent": 30,
    }

    response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json=answer_payload,
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["candidate_test_id"] == candidate_test_id
    assert data["question_revision_id"] == question_revision.id
    assert data["response"] == "[1, 2]"
    assert data["visited"] is True
    assert data["time_spent"] == 30

    # Verify answer was saved in database
    answer = db.exec(
        select(CandidateTestAnswer)
        .where(CandidateTestAnswer.candidate_test_id == candidate_test_id)
        .where(CandidateTestAnswer.question_revision_id == question_revision.id)
    ).first()
    assert answer is not None
    assert answer.response == "[1, 2]"

    candidate_test = db.get(CandidateTest, candidate_test_id)
    assert candidate_test is not None
    candidate_test.is_submitted = True
    db.add(candidate_test)
    db.commit()

    response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json={**answer_payload, "response": "[2]"},
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "Test already submitted"


def _start_test_with_two_questions(
    client: TestClient, db: SessionDep
) -> tuple[str, int, int, int]:
    """Helper: set up a test with two questions and start it as a QR candidate.

    Returns (candidate_uuid, candidate_test_id, revision_one_id, revision_two_id).
    """
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    revisions = []
    for text, answer in (("Q1", [1]), ("Q2", [2])):
        question = Question(organization_id=org.id)
        db.add(question)
        db.flush()
        revision = QuestionRevision(
            question_id=question.id,
            created_by_id=user.id,
            question_text=text,
            question_type=QuestionType.single_choice,
            options=[
                {"id": 1, "key": "A", "value": "1"},
                {"id": 2, "key": "B", "value": "2"},
            ],
            correct_answer=answer,
        )
        db.add(revision)
        db.flush()
        question.last_revision_id = revision.id
        revisions.append(revision)
    db.commit()
    for revision in revisions:
        db.refresh(revision)

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()

    from app.models.test import TestQuestion

    for revision in revisions:
        db.add(TestQuestion(test_id=test.id, question_revision_id=revision.id))
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Web"},
    )
    start_data = start_response.json()
    revision_one_id = revisions[0].id
    revision_two_id = revisions[1].id
    assert revision_one_id is not None
    assert revision_two_id is not None
    return (
        start_data["candidate_uuid"],
        start_data["candidate_test_id"],
        revision_one_id,
        revision_two_id,
    )


def test_update_current_position_for_qr_candidate(
    client: TestClient, db: SessionDep
) -> None:
    """Candidate's current question is persisted, overwritable, and surfaced on resume."""
    candidate_uuid, candidate_test_id, revision_one_id, revision_two_id = (
        _start_test_with_two_questions(client, db)
    )

    # Persist the current question
    response = client.patch(
        f"{settings.API_V1_STR}/candidate/current_position/{candidate_test_id}",
        json={"current_question_revision_id": revision_one_id},
        params={"candidate_uuid": candidate_uuid},
    )
    assert response.status_code == 200
    assert response.json()["current_question_revision_id"] == revision_one_id

    # Overwrite with another assigned question (idempotent single-column update)
    response = client.patch(
        f"{settings.API_V1_STR}/candidate/current_position/{candidate_test_id}",
        json={"current_question_revision_id": revision_two_id},
        params={"candidate_uuid": candidate_uuid},
    )
    assert response.status_code == 200
    assert response.json()["current_question_revision_id"] == revision_two_id

    # Persisted in the database
    candidate_test = db.get(CandidateTest, candidate_test_id)
    assert candidate_test is not None
    assert candidate_test.current_question_revision_id == revision_two_id

    # Surfaced on resume via test_questions (so another device lands on it)
    resume = client.get(
        f"{settings.API_V1_STR}/candidate/test_questions/{candidate_test_id}",
        params={"candidate_uuid": candidate_uuid},
    )
    assert resume.status_code == 200
    assert (
        resume.json()["candidate_test"]["current_question_revision_id"]
        == revision_two_id
    )


def test_update_current_position_rejects_invalid_requests(
    client: TestClient, db: SessionDep
) -> None:
    """Position updates reject unassigned questions, submitted tests, and bad UUIDs."""
    candidate_uuid, candidate_test_id, revision_one_id, _ = (
        _start_test_with_two_questions(client, db)
    )

    # A question not assigned to this candidate test → 403
    response = client.patch(
        f"{settings.API_V1_STR}/candidate/current_position/{candidate_test_id}",
        json={"current_question_revision_id": 999999},
        params={"candidate_uuid": candidate_uuid},
    )
    assert response.status_code == 403
    assert (
        response.json()["detail"]
        == "Question revision is not assigned to this candidate test."
    )

    # An invalid candidate UUID → 404
    response = client.patch(
        f"{settings.API_V1_STR}/candidate/current_position/{candidate_test_id}",
        json={"current_question_revision_id": revision_one_id},
        params={"candidate_uuid": str(uuid.uuid4())},
    )
    assert response.status_code == 404

    # Already-submitted test → 400
    candidate_test = db.get(CandidateTest, candidate_test_id)
    assert candidate_test is not None
    candidate_test.is_submitted = True
    db.add(candidate_test)
    db.commit()

    response = client.patch(
        f"{settings.API_V1_STR}/candidate/current_position/{candidate_test_id}",
        json={"current_question_revision_id": revision_one_id},
        params={"candidate_uuid": candidate_uuid},
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "Test already submitted"


def test_test_questions_returns_saved_answers_for_resume(
    client: TestClient, db: SessionDep
) -> None:
    """test_questions returns saved answers; the correct answer only for reviewed ones."""
    candidate_uuid, candidate_test_id, revision_one_id, revision_two_id = (
        _start_test_with_two_questions(client, db)
    )

    for revision_id, answer_response in (
        (revision_one_id, "[1]"),
        (revision_two_id, "[2]"),
    ):
        submit = client.post(
            f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
            json={
                "question_revision_id": revision_id,
                "response": answer_response,
                "visited": True,
                "time_spent": 42,
                "bookmarked": True,
            },
            params={"candidate_uuid": candidate_uuid},
        )
        assert submit.status_code == 200

    # The candidate has reviewed only the first question (already saw its answer).
    reviewed = db.exec(
        select(CandidateTestAnswer)
        .where(CandidateTestAnswer.candidate_test_id == candidate_test_id)
        .where(CandidateTestAnswer.question_revision_id == revision_one_id)
    ).first()
    assert reviewed is not None
    reviewed.is_reviewed = True
    db.add(reviewed)
    db.commit()

    resume = client.get(
        f"{settings.API_V1_STR}/candidate/test_questions/{candidate_test_id}",
        params={"candidate_uuid": candidate_uuid},
    )
    assert resume.status_code == 200
    saved = {a["question_revision_id"]: a for a in resume.json()["saved_answers"]}

    first = saved[revision_one_id]
    assert first["response"] == "[1]"
    assert first["visited"] is True
    assert first["time_spent"] == 42
    assert first["bookmarked"] is True
    # Reviewed → the already-seen correct answer is allowed.
    assert first["is_reviewed"] is True
    assert first["correct_answer"] == [1]

    second = saved[revision_two_id]
    # Not reviewed → the correct answer must never be exposed.
    assert second["is_reviewed"] is False
    assert second["correct_answer"] is None


def test_submit_answer_enforces_question_set_attempt_limit(
    client: TestClient, db: SessionDep
) -> None:
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    assert user.id is not None
    assert org.id is not None

    revision_one = create_single_choice_question_revision(
        db,
        user_id=user.id,
        organization_id=org.id,
        question_text="Question 1",
        correct_answer=1,
        marking_scheme=None,
    )
    revision_two = create_single_choice_question_revision(
        db,
        user_id=user.id,
        organization_id=org.id,
        question_text="Question 2",
        correct_answer=2,
        marking_scheme=None,
    )
    revision_three = create_single_choice_question_revision(
        db,
        user_id=user.id,
        organization_id=org.id,
        question_text="Question 3",
        correct_answer=1,
        marking_scheme=None,
    )

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    section = QuestionSet(
        test_id=test.id,
        title="Physics",
        description="Section A",
        display_order=1,
        max_questions_allowed_to_attempt=1,
        marking_scheme={"correct": 4, "wrong": -1, "skipped": 0},
    )
    section_two = QuestionSet(
        test_id=test.id,
        title="Chemistry",
        description="Section B",
        display_order=2,
        max_questions_allowed_to_attempt=1,
        marking_scheme={"correct": 4, "wrong": -1, "skipped": 0},
    )
    db.add(section)
    db.add(section_two)
    db.commit()
    db.refresh(section)
    db.refresh(section_two)

    db.add(
        TestQuestion(
            test_id=test.id,
            question_revision_id=revision_one.id,
            question_set_id=section.id,
        )
    )
    db.add(
        TestQuestion(
            test_id=test.id,
            question_revision_id=revision_two.id,
            question_set_id=section_two.id,
        )
    )
    db.add(
        TestQuestion(
            test_id=test.id,
            question_revision_id=revision_three.id,
            question_set_id=section.id,
        )
    )
    db.commit()
    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "QR Test Device"},
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    first_response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json={
            "question_revision_id": revision_one.id,
            "response": "[1]",
            "visited": True,
            "time_spent": 20,
        },
        params={"candidate_uuid": candidate_uuid},
    )
    assert first_response.status_code == 200

    second_response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json={
            "question_revision_id": revision_two.id,
            "response": "[2]",
            "visited": True,
            "time_spent": 20,
        },
        params={"candidate_uuid": candidate_uuid},
    )
    assert second_response.status_code == 200

    third_response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json={
            "question_revision_id": revision_three.id,
            "response": "[1]",
            "visited": True,
            "time_spent": 20,
        },
        params={"candidate_uuid": candidate_uuid},
    )
    assert third_response.status_code == 400
    assert (
        "Maximum attempt limit reached for section" in third_response.json()["detail"]
    )


def test_submit_answer_allows_updating_existing_attempt_in_full_section(
    client: TestClient, db: SessionDep
) -> None:
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    assert user.id is not None
    assert org.id is not None

    revision_one = create_single_choice_question_revision(
        db,
        user_id=user.id,
        organization_id=org.id,
        question_text="Question 1",
        correct_answer=1,
        marking_scheme=None,
    )
    revision_two = create_single_choice_question_revision(
        db,
        user_id=user.id,
        organization_id=org.id,
        question_text="Question 2",
        correct_answer=2,
        marking_scheme=None,
    )

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    section = QuestionSet(
        test_id=test.id,
        title="Physics",
        description="Section A",
        display_order=1,
        max_questions_allowed_to_attempt=1,
        marking_scheme={"correct": 4, "wrong": -1, "skipped": 0},
    )
    db.add(section)
    db.commit()
    db.refresh(section)

    db.add(
        TestQuestion(
            test_id=test.id,
            question_revision_id=revision_one.id,
            question_set_id=section.id,
        )
    )
    db.add(
        TestQuestion(
            test_id=test.id,
            question_revision_id=revision_two.id,
            question_set_id=section.id,
        )
    )
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "QR Test Device"},
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    first_response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json={
            "question_revision_id": revision_one.id,
            "response": "[1]",
            "visited": True,
            "time_spent": 20,
        },
        params={"candidate_uuid": candidate_uuid},
    )
    assert first_response.status_code == 200

    update_response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json={
            "question_revision_id": revision_one.id,
            "response": "[2]",
            "visited": True,
            "time_spent": 25,
        },
        params={"candidate_uuid": candidate_uuid},
    )

    assert update_response.status_code == 200
    assert update_response.json()["response"] == "[2]"


def test_submit_answer_for_unassigned_question_revision_returns_403(
    client: TestClient, db: SessionDep
) -> None:
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    assert user.id is not None
    assert org.id is not None

    assigned_revision = create_single_choice_question_revision(
        db,
        user_id=user.id,
        organization_id=org.id,
        question_text="Assigned question",
        correct_answer=1,
    )
    unassigned_revision = create_single_choice_question_revision(
        db,
        user_id=user.id,
        organization_id=org.id,
        question_text="Unassigned question",
        correct_answer=2,
    )

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    db.add(TestQuestion(test_id=test.id, question_revision_id=assigned_revision.id))
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "QR Test Device"},
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json={
            "question_revision_id": unassigned_revision.id,
            "response": "[2]",
            "visited": True,
            "time_spent": 20,
        },
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 403
    assert (
        response.json()["detail"]
        == "Question revision is not assigned to this candidate test."
    )

    answers = db.exec(
        select(CandidateTestAnswer).where(
            CandidateTestAnswer.candidate_test_id == candidate_test_id
        )
    ).all()
    assert answers == []


def test_start_test_rejects_mixed_question_set_membership(
    client: TestClient, db: SessionDep
) -> None:
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    assert user.id is not None
    assert org.id is not None

    revision_one = create_single_choice_question_revision(
        db,
        user_id=user.id,
        organization_id=org.id,
        question_text="Question 1",
        correct_answer=1,
    )
    revision_two = create_single_choice_question_revision(
        db,
        user_id=user.id,
        organization_id=org.id,
        question_text="Question 2",
        correct_answer=2,
    )

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    section = QuestionSet(
        test_id=test.id,
        title="Physics",
        description="Section A",
        display_order=1,
        max_questions_allowed_to_attempt=1,
    )
    db.add(section)
    db.commit()
    db.refresh(section)

    db.add(
        TestQuestion(
            test_id=test.id,
            question_revision_id=revision_one.id,
            question_set_id=section.id,
        )
    )
    db.add(TestQuestion(test_id=test.id, question_revision_id=revision_two.id))
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "QR Test Device"},
    )

    assert response.status_code == 422
    assert (
        response.json()["detail"]
        == "Mixed question-set membership is not allowed for a test."
    )


def test_submit_answer_for_subjective_qr_candidate(
    client: TestClient, db: SessionDep
) -> None:
    user = create_random_user(db)

    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text="Explain polymorphism",
        question_type=QuestionType.subjective,
        options=None,
        correct_answer=None,
    )
    db.add(question_revision)
    db.flush()

    question.last_revision_id = question_revision.id
    db.commit()
    db.refresh(question_revision)

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()

    test_question = TestQuestion(
        test_id=test.id, question_revision_id=question_revision.id
    )
    db.add(test_question)
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": "QR Test Device"}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    answer_payload = {
        "question_revision_id": question_revision.id,
        "response": "Polymorphism allows objects to take many forms in OOP.",
        "visited": True,
        "time_spent": 45,
    }

    response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json=answer_payload,
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["candidate_test_id"] == candidate_test_id
    assert data["question_revision_id"] == question_revision.id
    assert data["response"] == answer_payload["response"]
    assert data["visited"] is True
    assert data["time_spent"] == 45

    answer = db.exec(
        select(CandidateTestAnswer)
        .where(CandidateTestAnswer.candidate_test_id == candidate_test_id)
        .where(CandidateTestAnswer.question_revision_id == question_revision.id)
    ).first()
    assert answer is not None
    assert answer.response == answer_payload["response"]


def test_submit_answer_invalid_uuid(client: TestClient, db: SessionDep) -> None:
    """Test that answer submission fails with invalid candidate UUID."""
    user = create_random_user(db)

    # Create basic test setup
    test = Test(
        name=random_lower_string(), created_by_id=user.id, link=random_lower_string()
    )
    db.add(test)
    db.commit()

    # Start test to get candidate_test_id
    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    candidate_test_id = start_response.json()["candidate_test_id"]

    # Try to submit answer with fake UUID
    import uuid

    fake_uuid = str(uuid.uuid4())
    answer_payload = {
        "question_revision_id": 1,
        "response": "test answer",
        "visited": True,
        "time_spent": 10,
    }

    response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json=answer_payload,
        params={"candidate_uuid": fake_uuid},
    )

    assert response.status_code == 404
    assert "Candidate test not found or invalid UUID" in response.json()["detail"]


def test_update_answer_for_qr_candidate(client: TestClient, db: SessionDep) -> None:
    """Test QR code candidate can update existing answers using submit_answer endpoint."""
    user = create_random_user(db)

    # Setup similar to submit_answer test
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text="What is 4+4?",
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "7"},
            {"id": 2, "key": "B", "value": "8"},
            {"id": 3, "key": "C", "value": "9"},
        ],
        correct_answer=[1],
    )
    db.add(question_revision)
    db.flush()

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()

    test_question = TestQuestion(
        test_id=test.id, question_revision_id=question_revision.id
    )
    db.add(test_question)
    db.commit()

    # Start test
    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": "Update Test Device"}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    # First, submit an initial answer
    initial_answer = {
        "question_revision_id": question_revision.id,
        "response": "[7]",  # Initial wrong answer
        "visited": True,
        "time_spent": 15,
    }

    response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json=initial_answer,
        params={"candidate_uuid": candidate_uuid},
    )

    # Now update the answer using the same submit_answer endpoint (it will update existing)
    update_payload = {
        "question_revision_id": question_revision.id,
        "response": "[8]",  # Correct answer
        "visited": True,
        "time_spent": 45,  # More time spent
    }

    response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json=update_payload,
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["response"] == "[8]"
    assert data["time_spent"] == 45
    assert data["visited"] is True

    # Verify update in database
    answer = db.exec(
        select(CandidateTestAnswer)
        .where(CandidateTestAnswer.candidate_test_id == candidate_test_id)
        .where(CandidateTestAnswer.question_revision_id == question_revision.id)
    ).first()
    assert answer is not None
    assert answer.response == "[8]"
    assert answer.time_spent == 45


def test_submit_test_for_qr_candidate(client: TestClient, db: SessionDep) -> None:
    """Test QR code candidate can submit/finish the test."""
    user = create_random_user(db)

    # Create test
    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()

    # Start test
    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": "Submit Test Device"}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    # Verify test is not submitted initially
    candidate_test = db.get(CandidateTest, candidate_test_id)
    assert candidate_test is not None
    assert candidate_test.is_submitted is False
    assert candidate_test.end_time is None

    # Submit the test
    response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_test/{candidate_test_id}",
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["is_submitted"] is True
    assert data["end_time"] is not None

    # Verify in database
    db.refresh(candidate_test)
    assert candidate_test is not None
    assert candidate_test.is_submitted is True
    assert candidate_test.end_time is not None

    # Try to submit again (should fail)
    response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_test/{candidate_test_id}",
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 400
    assert "Test already submitted" in response.json()["detail"]


def test_submit_test_for_paused_timer_uses_confirmed_heartbeat_time(
    client: TestClient, db: SessionDep
) -> None:
    fake_current_time = datetime(2024, 5, 24, 11, 0, 0)
    with (
        patch(
            "app.api.routes.candidate.get_current_time", return_value=fake_current_time
        ),
        patch(
            "app.api.routes.candidate.get_effective_test_flags",
            return_value={"show_feedback_on_completion": False},
        ),
    ):
        user = create_random_user(db)
        candidate = Candidate(identity=uuid.uuid4())
        db.add(candidate)
        db.commit()
        db.refresh(candidate)

        test = Test(
            name="Paused Submit Timer Test",
            time_limit=30,
            pause_timer_when_inactive=True,
            show_feedback_on_completion=False,
            is_active=True,
            created_by_id=user.id,
            link=random_lower_string(),
        )
        db.add(test)
        db.commit()
        db.refresh(test)

        candidate_test = CandidateTest(
            admin_id=user.id,
            test_id=test.id,
            candidate_id=candidate.id,
            device="Laptop",
            consent=True,
            start_time=fake_current_time - timedelta(minutes=20),
            is_submitted=False,
            active_time_spent_seconds=300,
            last_timer_started_at=fake_current_time - timedelta(minutes=5),
            last_heartbeat_at=fake_current_time - timedelta(minutes=4, seconds=50),
        )
        db.add(candidate_test)
        db.commit()
        db.refresh(candidate_test)

        response = client.post(
            f"{settings.API_V1_STR}/candidate/submit_test/{candidate_test.id}",
            params={"candidate_uuid": str(candidate.identity)},
        )

        assert response.status_code == 200

        db.refresh(candidate_test)
        assert candidate_test.is_submitted is True
        assert candidate_test.active_time_spent_seconds == 310
        assert candidate_test.last_timer_started_at is None
        assert candidate_test.last_heartbeat_at == (
            fake_current_time - timedelta(minutes=4, seconds=50)
        )


def test_submit_test_fails_with_unanswered_mandatory_question(
    client: TestClient, db: SessionDep
) -> None:
    """Test that test submission fails when mandatory questions are not answered."""
    user = create_random_user(db)

    # Setup test with a mandatory question
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text="Mandatory Question",
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
        ],
        correct_answer=[1],
        is_mandatory=True,
    )
    db.add(question_revision)
    db.flush()

    question.last_revision_id = question_revision.id
    db.commit()
    db.refresh(question_revision)

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()

    test_question = TestQuestion(
        test_id=test.id, question_revision_id=question_revision.id
    )
    db.add(test_question)
    db.commit()

    # Start test
    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": "Test Device"}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    # Try to submit without answering mandatory question
    response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_test/{candidate_test_id}",
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 400
    assert "mandatory question(s) not answered" in response.json()["detail"]


def test_submit_test_fails_with_bookmarked_but_unanswered_mandatory_question(
    client: TestClient, db: SessionDep
) -> None:
    """Test that submission fails when mandatory question is bookmarked but not answered."""
    user = create_random_user(db)

    # Setup test with a mandatory question
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text="Mandatory Question",
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
        ],
        correct_answer=[1],
        is_mandatory=True,
    )
    db.add(question_revision)
    db.flush()

    question.last_revision_id = question_revision.id
    db.commit()
    db.refresh(question_revision)

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()

    test_question = TestQuestion(
        test_id=test.id, question_revision_id=question_revision.id
    )
    db.add(test_question)
    db.commit()

    # Start test
    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": "Test Device"}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    # Bookmark the question but don't answer it
    bookmark_answer = {
        "question_revision_id": question_revision.id,
        "response": None,
        "visited": True,
        "time_spent": 10,
        "bookmarked": True,
    }
    client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json=bookmark_answer,
        params={"candidate_uuid": candidate_uuid},
    )

    # Try to submit - should fail because mandatory question is not answered
    response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_test/{candidate_test_id}",
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 400
    assert "mandatory question(s) not answered" in response.json()["detail"]


def test_submit_test_succeeds_with_answered_mandatory_question(
    client: TestClient, db: SessionDep
) -> None:
    """Test that submission succeeds when all mandatory questions are answered."""
    user = create_random_user(db)

    # Setup test with a mandatory question
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text="Mandatory Question",
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
        ],
        correct_answer=[1],
        is_mandatory=True,
    )
    db.add(question_revision)
    db.flush()

    question.last_revision_id = question_revision.id
    db.commit()
    db.refresh(question_revision)

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
        show_feedback_on_completion=True,
    )
    db.add(test)
    db.commit()

    test_question = TestQuestion(
        test_id=test.id, question_revision_id=question_revision.id
    )
    db.add(test_question)
    db.commit()

    # Start test
    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": "Test Device"}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    # Answer the mandatory question
    answer = {
        "question_revision_id": question_revision.id,
        "response": "[1]",
        "visited": True,
        "time_spent": 30,
    }
    client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json=answer,
        params={"candidate_uuid": candidate_uuid},
    )

    # Submit test - should succeed
    response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_test/{candidate_test_id}",
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["is_submitted"] is True


def test_submit_answer_updates_existing(client: TestClient, db: SessionDep) -> None:
    """Test that submitting answer to same question updates existing answer."""
    user = create_random_user(db)

    # Setup test and question
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text="What is 5+5?",
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
            {"id": 3, "key": "C", "value": "Option 3"},
        ],
        correct_answer=[1],
    )
    db.add(question_revision)
    db.flush()

    question.last_revision_id = question_revision.id
    db.commit()
    db.refresh(question_revision)

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()

    test_question = TestQuestion(
        test_id=test.id, question_revision_id=question_revision.id
    )
    db.add(test_question)
    db.commit()

    # Start test
    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    # Submit first answer
    first_answer = {
        "question_revision_id": question_revision.id,
        "response": "[9]",
        "visited": True,
        "time_spent": 20,
    }

    response1 = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json=first_answer,
        params={"candidate_uuid": candidate_uuid},
    )

    assert response1.status_code == 200
    first_answer_id = response1.json()["id"]

    # Submit second answer for same question (should update, not create new)
    second_answer = {
        "question_revision_id": question_revision.id,
        "response": "[10]",
        "visited": True,
        "time_spent": 40,
    }

    response2 = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json=second_answer,
        params={"candidate_uuid": candidate_uuid},
    )

    assert response2.status_code == 200
    assert response2.json()["id"] == first_answer_id  # Same answer ID
    assert response2.json()["response"] == "[10]"  # Updated response
    assert response2.json()["time_spent"] == 40  # Updated time

    # Updating the answer without time_spent should not clear the tracked time.
    third_answer = {
        "question_revision_id": question_revision.id,
        "response": "[1]",
        "visited": True,
    }

    response3 = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json=third_answer,
        params={"candidate_uuid": candidate_uuid},
    )

    assert response3.status_code == 200
    assert response3.json()["id"] == first_answer_id
    assert response3.json()["response"] == "[1]"
    assert response3.json()["time_spent"] == 40

    # Verify only one answer exists in database
    answers = db.exec(
        select(CandidateTestAnswer)
        .where(CandidateTestAnswer.candidate_test_id == candidate_test_id)
        .where(CandidateTestAnswer.question_revision_id == question_revision.id)
    ).all()
    assert len(answers) == 1
    assert answers[0].response == "[1]"
    assert answers[0].time_spent == 40


def test_get_test_result(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        start_instructions=random_lower_string(),
        link=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    questions = [
        create_random_question_revision(db),
        create_random_question_revision(db),
    ]

    db.add_all(questions)
    db.commit()

    # Create a Question first
    question = Question(organization_id=org.id)
    db.add(question)
    db.commit()
    db.refresh(question)
    new_revision_data = {
        "created_by_id": user.id,
        "question_id": question.id,
        "question_text": random_lower_string(),
        "question_type": QuestionType.single_choice,
        "options": [
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
            {"id": 3, "key": "C", "value": "Option 3"},
        ],
        "correct_answer": [2],
        "is_mandatory": True,
        "is_active": True,
    }
    revision = QuestionRevision(**new_revision_data)
    db.add(revision)
    db.commit()
    db.refresh(revision)
    new_revision_data = {
        "created_by_id": user.id,
        "question_id": question.id,
        "question_text": random_lower_string(),
        "question_type": QuestionType.single_choice,
        "options": [
            {"id": 1, "key": "A", "value": "apppe"},
            {"id": 2, "key": "B", "value": "banana"},
            {"id": 3, "key": "C", "value": "mango"},
        ],
        "correct_answer": [3],
        "is_mandatory": False,
        "is_active": True,
    }
    revision2 = QuestionRevision(**new_revision_data)
    db.add(revision2)
    db.commit()
    db.refresh(revision2)
    for q in questions:
        test_question = TestQuestion(test_id=test.id, question_revision_id=q.id)
        db.add(test_question)
    test_question1 = TestQuestion(test_id=test.id, question_revision_id=revision.id)
    test_question2 = TestQuestion(test_id=test.id, question_revision_id=revision2.id)
    db.add(test_question1)
    db.add(test_question2)
    db.commit()
    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": "Test Device"}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    candidate_test_id = start_data["candidate_test_id"]
    candidate_uuid = start_data["candidate_uuid"]

    candidate_test_answer = CandidateTestAnswer(
        candidate_test_id=candidate_test_id,
        question_revision_id=questions[0].id,
        response=2,
        visited=True,
        time_spent=30,
    )
    db.add(candidate_test_answer)
    db.commit()
    db.refresh(candidate_test_answer)
    candidate_test_answer = CandidateTestAnswer(
        candidate_test_id=candidate_test_id,
        question_revision_id=questions[1].id,
        response=2,
        visited=True,
        time_spent=30,
    )

    db.add(candidate_test_answer)
    db.commit()
    db.refresh(candidate_test_answer)
    candidate_test_answer = CandidateTestAnswer(
        candidate_test_id=candidate_test_id,
        question_revision_id=revision.id,
        response="2",
        visited=True,
        time_spent=30,
    )
    db.add(candidate_test_answer)
    db.commit()
    db.refresh(candidate_test_answer)
    candidate_test_answer = CandidateTestAnswer(
        candidate_test_id=candidate_test_id,
        question_revision_id=revision2.id,
        response=3,
        visited=True,
        time_spent=30,
    )
    db.add(candidate_test_answer)
    db.commit()
    db.refresh(candidate_test_answer)
    # Call the endpoint
    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        headers=get_user_superadmin_token,
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 200
    data = response.json()

    # assert data["test_id"] == test.id
    assert data["correct_answer"] == 2
    assert data["incorrect_answer"] == 2
    assert data["mandatory_not_attempted"] == 0
    assert data["optional_not_attempted"] == 0
    assert data["total_questions"] == 4
    assert data["marks_obtained"] == 2
    assert data["marks_maximum"] == 4


def test_get_test_result_uses_section_marking_precedence(
    client: TestClient, db: SessionDep
) -> None:
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    assert user.id is not None
    assert org.id is not None

    revision_one = create_single_choice_question_revision(
        db,
        user_id=user.id,
        organization_id=org.id,
        question_text="Physics question",
        correct_answer=1,
        marking_scheme=None,
    )
    revision_two = create_single_choice_question_revision(
        db,
        user_id=user.id,
        organization_id=org.id,
        question_text="Chemistry question",
        correct_answer=2,
        marking_scheme=None,
    )

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
        marks_level=MarksLevelEnum.TEST,
        marking_scheme={"correct": 10, "wrong": -10, "skipped": 0},
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    physics = QuestionSet(
        test_id=test.id,
        title="Physics",
        description="Section A",
        display_order=1,
        max_questions_allowed_to_attempt=1,
        marking_scheme={"correct": 4, "wrong": -1, "skipped": 0},
    )
    chemistry = QuestionSet(
        test_id=test.id,
        title="Chemistry",
        description="Section B",
        display_order=2,
        max_questions_allowed_to_attempt=1,
        marking_scheme={"correct": 5, "wrong": -2, "skipped": 0},
    )
    db.add(physics)
    db.add(chemistry)
    db.commit()
    db.refresh(physics)
    db.refresh(chemistry)

    db.add(
        TestQuestion(
            test_id=test.id,
            question_revision_id=revision_one.id,
            question_set_id=physics.id,
        )
    )
    db.add(
        TestQuestion(
            test_id=test.id,
            question_revision_id=revision_two.id,
            question_set_id=chemistry.id,
        )
    )
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Result Test Device"},
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    response_one = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json={
            "question_revision_id": revision_one.id,
            "response": "[2]",
            "visited": True,
            "time_spent": 10,
        },
        params={"candidate_uuid": candidate_uuid},
    )
    assert response_one.status_code == 200

    response_two = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json={
            "question_revision_id": revision_two.id,
            "response": "[2]",
            "visited": True,
            "time_spent": 10,
        },
        params={"candidate_uuid": candidate_uuid},
    )
    assert response_two.status_code == 200

    result_response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        params={"candidate_uuid": candidate_uuid},
    )
    assert result_response.status_code == 200
    data = result_response.json()
    assert data["correct_answer"] == 1
    assert data["incorrect_answer"] == 1
    assert data["marks_obtained"] == 4.0
    assert data["marks_maximum"] == 9.0


def test_get_test_result_returns_section_summaries(
    client: TestClient, db: SessionDep
) -> None:
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    assert user.id is not None
    assert org.id is not None

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    # Created out of display order on purpose: the API must sort by display_order.
    algebra = QuestionSet(
        test_id=test.id,
        title="Algebra",
        description="Section B",
        display_order=2,
        max_questions_allowed_to_attempt=2,
        marking_scheme={"correct": 2, "wrong": -1, "skipped": 0},
    )
    physics = QuestionSet(
        test_id=test.id,
        title="Physics",
        description="Section A",
        display_order=1,
        max_questions_allowed_to_attempt=4,
        marking_scheme={
            "correct": 4,
            "wrong": -1,
            "skipped": 0,
            "partial": {"correct_answers": [{"num_correct_selected": 1, "marks": 1}]},
        },
    )
    db.add(algebra)
    db.add(physics)
    db.commit()
    db.refresh(algebra)
    db.refresh(physics)

    multi_question = Question(organization_id=org.id)
    db.add(multi_question)
    db.commit()
    db.refresh(multi_question)
    physics_multi = QuestionRevision(
        created_by_id=user.id,
        question_id=multi_question.id,
        question_text=random_lower_string(),
        question_type=QuestionType.multi_choice,
        options=[
            {"id": 1, "key": "A", "value": "A"},
            {"id": 2, "key": "B", "value": "B"},
        ],
        correct_answer=[1, 2],
        is_mandatory=True,
        is_active=True,
        marking_scheme=None,
    )
    db.add(physics_multi)
    db.commit()
    db.refresh(physics_multi)

    physics_single = create_single_choice_question_revision(
        db,
        user_id=user.id,
        organization_id=org.id,
        question_text="Physics single",
        correct_answer=1,
        marking_scheme=None,
    )
    algebra_wrong = create_single_choice_question_revision(
        db,
        user_id=user.id,
        organization_id=org.id,
        question_text="Algebra answered wrong",
        correct_answer=1,
        marking_scheme=None,
    )
    algebra_skipped = create_single_choice_question_revision(
        db,
        user_id=user.id,
        organization_id=org.id,
        question_text="Algebra skipped",
        correct_answer=1,
        marking_scheme=None,
    )

    for revision, section in [
        (algebra_wrong, algebra),
        (algebra_skipped, algebra),
        (physics_multi, physics),
        (physics_single, physics),
    ]:
        db.add(
            TestQuestion(
                test_id=test.id,
                question_revision_id=revision.id,
                question_set_id=section.id,
            )
        )
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_data = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Result Test Device"},
    ).json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    # Physics: partial multi-choice (1 of 2 correct) + fully correct single choice.
    # Algebra: one wrong answer, one skipped.
    for revision, response in [
        (physics_multi, "[1]"),
        (physics_single, "[1]"),
        (algebra_wrong, "[2]"),
    ]:
        answer_response = client.post(
            f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
            json={
                "question_revision_id": revision.id,
                "response": response,
                "visited": True,
                "time_spent": 10,
            },
            params={"candidate_uuid": candidate_uuid},
        )
        assert answer_response.status_code == 200

    result_response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        params={"candidate_uuid": candidate_uuid},
    )
    assert result_response.status_code == 200
    data = result_response.json()

    assert data["total_questions"] == 4
    assert data["correct_answer"] == 1
    assert data["partially_correct"] == 1
    assert data["incorrect_answer"] == 1
    assert data["marks_obtained"] == 4.0
    assert data["marks_maximum"] == 12.0

    sections = data["sections"]
    assert [section["title"] for section in sections] == ["Physics", "Algebra"]
    assert [section["display_order"] for section in sections] == [1, 2]

    physics_result, algebra_result = sections
    assert physics_result["question_set_id"] == physics.id
    assert physics_result["total_questions"] == 2
    assert physics_result["attempted"] == 2
    assert physics_result["correct_answer"] == 1
    assert physics_result["partially_correct"] == 1
    assert physics_result["incorrect_answer"] == 0
    assert physics_result["marks_obtained"] == 5.0
    assert physics_result["marks_maximum"] == 8.0
    # attempt_rate is relative to the lesser of the section limit (4) and its
    # question count (2)
    assert physics_result["attempt_rate"] == 100.0
    assert physics_result["accuracy"] == 75.0

    assert algebra_result["question_set_id"] == algebra.id
    assert algebra_result["total_questions"] == 2
    assert algebra_result["attempted"] == 1
    assert algebra_result["correct_answer"] == 0
    assert algebra_result["partially_correct"] == 0
    assert algebra_result["incorrect_answer"] == 1
    assert algebra_result["marks_obtained"] == -1.0
    assert algebra_result["marks_maximum"] == 4.0
    assert algebra_result["attempt_rate"] == 50.0
    assert algebra_result["accuracy"] == 0.0


def test_get_test_result_without_sections_returns_no_section_summaries(
    client: TestClient, db: SessionDep
) -> None:
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    assert user.id is not None
    assert org.id is not None

    revision = create_single_choice_question_revision(
        db,
        user_id=user.id,
        organization_id=org.id,
        question_text="Unsectioned question",
        correct_answer=1,
    )
    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()
    db.refresh(test)
    db.add(TestQuestion(test_id=test.id, question_revision_id=revision.id))
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_data = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Result Test Device"},
    ).json()

    result_response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{start_data['candidate_test_id']}",
        params={"candidate_uuid": start_data["candidate_uuid"]},
    )
    assert result_response.status_code == 200
    data = result_response.json()
    assert data["sections"] is None
    assert data["partially_correct"] == 0


def test_get_test_questions_rejects_mixed_question_set_membership(
    client: TestClient, db: SessionDep
) -> None:
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    assert user.id is not None
    assert org.id is not None

    revision_one = create_single_choice_question_revision(
        db,
        user_id=user.id,
        organization_id=org.id,
        question_text="Question 1",
        correct_answer=1,
    )
    revision_two = create_single_choice_question_revision(
        db,
        user_id=user.id,
        organization_id=org.id,
        question_text="Question 2",
        correct_answer=2,
    )

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    section = QuestionSet(
        test_id=test.id,
        title="Physics",
        description="Section A",
        display_order=1,
        max_questions_allowed_to_attempt=1,
    )
    db.add(section)
    db.commit()
    db.refresh(section)

    db.add(
        TestQuestion(
            test_id=test.id,
            question_revision_id=revision_one.id,
            question_set_id=section.id,
        )
    )
    db.add(TestQuestion(test_id=test.id, question_revision_id=revision_two.id))
    db.commit()

    candidate = Candidate(identity=uuid.uuid4())
    db.add(candidate)
    db.commit()
    db.refresh(candidate)

    candidate_test = CandidateTest(
        admin_id=user.id,
        test_id=test.id,
        candidate_id=candidate.id,
        device="QR Test Device",
        consent=True,
        start_time="2025-02-10T10:00:00Z",
        question_revision_ids=[revision_one.id, revision_two.id],
        question_set_ids=[section.id, None],
    )
    db.add(candidate_test)
    db.commit()
    db.refresh(candidate_test)

    response = client.get(
        f"{settings.API_V1_STR}/candidate/test_questions/{candidate_test.id}",
        params={"candidate_uuid": str(candidate.identity)},
    )

    assert response.status_code == 422
    assert (
        response.json()["detail"]
        == "Mixed question-set membership is not allowed for a test."
    )


def test_get_test_result_rejects_mixed_question_set_membership(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    assert user.id is not None
    assert org.id is not None

    revision_one = create_single_choice_question_revision(
        db,
        user_id=user.id,
        organization_id=org.id,
        question_text="Question 1",
        correct_answer=1,
    )
    revision_two = create_single_choice_question_revision(
        db,
        user_id=user.id,
        organization_id=org.id,
        question_text="Question 2",
        correct_answer=2,
    )

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    section = QuestionSet(
        test_id=test.id,
        title="Physics",
        description="Section A",
        display_order=1,
        max_questions_allowed_to_attempt=1,
    )
    db.add(section)
    db.commit()
    db.refresh(section)

    db.add(
        TestQuestion(
            test_id=test.id,
            question_revision_id=revision_one.id,
            question_set_id=section.id,
        )
    )
    db.add(TestQuestion(test_id=test.id, question_revision_id=revision_two.id))
    db.commit()

    candidate = Candidate(identity=uuid.uuid4())
    db.add(candidate)
    db.commit()
    db.refresh(candidate)

    candidate_test = CandidateTest(
        admin_id=user.id,
        test_id=test.id,
        candidate_id=candidate.id,
        device="QR Test Device",
        consent=True,
        start_time="2025-02-10T10:00:00Z",
        question_revision_ids=[revision_one.id, revision_two.id],
        question_set_ids=[section.id, None],
    )
    db.add(candidate_test)
    db.commit()
    db.refresh(candidate_test)

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test.id}",
        headers=get_user_superadmin_token,
        params={"candidate_uuid": str(candidate.identity)},
    )

    assert response.status_code == 422
    assert (
        response.json()["detail"]
        == "Mixed question-set membership is not allowed for a test."
    )


def test_get_score_and_time_test_not_found(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user_data = get_current_user_data(client, get_user_superadmin_token)
    user_id = user_data["id"]
    org_id = user_data["organization_id"]
    tag_type = TagType(
        name=random_lower_string(),
        description=random_lower_string(),
        organization_id=org_id,
        created_by_id=user_id,
    )
    db.add(tag_type)
    db.commit()
    db.refresh(tag_type)
    tag = Tag(
        name=random_lower_string(),
        description=random_lower_string(),
        tag_type_id=tag_type.id,
        created_by_id=user_id,
        organization_id=org_id,
    )
    db.add(tag)
    db.commit()
    db.refresh(tag)

    country = Country(name=random_lower_string(), is_active=True)
    db.add(country)
    db.commit()
    db.refresh(country)
    state = State(name=random_lower_string(), is_active=True, country_id=country.id)
    db.add(state)
    db.commit()
    db.refresh(state)
    district = District(name=random_lower_string(), state_id=state.id)
    db.add(district)
    db.commit()
    db.refresh(district)

    resp = client.get(
        f"{settings.API_V1_STR}/candidate/overall-analytics?district_ids={district.id}",
        headers=get_user_superadmin_token,
    )
    assert resp.status_code == 200
    data = resp.json()

    assert data["overall_avg_time_minutes"] == 0.0
    assert data["overall_score_percent"] == 0.0
    resp = client.get(
        f"{settings.API_V1_STR}/candidate/overall-analytics?state_ids={state.id}",
        headers=get_user_superadmin_token,
    )
    assert resp.status_code == 200
    data = resp.json()

    assert data["overall_avg_time_minutes"] == 0.0
    assert data["overall_score_percent"] == 0.0
    response = client.get(
        f"{settings.API_V1_STR}/candidate/overall-analytics?tag_type_ids={tag_type.id}",
        headers=get_user_superadmin_token,
    )
    assert response.status_code == 200
    data = response.json()

    assert data["overall_avg_time_minutes"] == 0.0
    assert data["overall_score_percent"] == 0.0


def test_overall_avg_score_two_tests(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user_data = get_current_user_data(client, get_user_superadmin_token)
    user_id = user_data["id"]
    org_id = user_data["organization_id"]
    country = Country(name=random_lower_string(), is_active=True)
    db.add(country)
    db.commit()
    db.refresh(country)
    state = State(name=random_lower_string(), is_active=True, country_id=country.id)
    db.add(state)
    db.commit()
    db.refresh(state)
    district = District(name=random_lower_string(), state_id=state.id)
    db.add(district)
    db.commit()
    db.refresh(district)
    tag_type = TagType(
        name=random_lower_string(),
        description=random_lower_string(),
        organization_id=org_id,
        created_by_id=user_id,
    )
    db.add(tag_type)
    db.commit()
    db.refresh(tag_type)
    tag = Tag(
        name=random_lower_string(),
        description=random_lower_string(),
        tag_type_id=tag_type.id,
        created_by_id=user_id,
        organization_id=org_id,
    )
    db.add(tag)
    db.commit()
    db.refresh(tag)

    # --- Test 1 ---
    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        start_instructions=random_lower_string(),
        link=random_lower_string(),
        created_by_id=user_id,
        is_active=True,
        marks_level="question",
        tag_ids=[tag.id],
        state_ids=[state.id],
        district_ids=[district.id],
        organization_id=org_id,
    )
    db.add(test)
    db.commit()
    db.refresh(test)
    test_tag_link = TestTag(test_id=test.id, tag_id=tag.id)
    db.add(test_tag_link)
    db.commit()
    test_state_link = TestState(test_id=test.id, state_id=state.id)
    db.add(test_state_link)
    db.commit()
    test_district_link = TestDistrict(test_id=test.id, district_id=district.id)
    db.add(test_district_link)
    db.commit()

    revisions = []
    for i in range(5):
        question = Question(organization_id=org_id)
        db.add(question)
        db.commit()
        db.refresh(question)

        revision_data = {
            "created_by_id": user_id,
            "question_id": question.id,
            "question_text": f"Question {i + 1}",
            "question_type": QuestionType.single_choice,
            "options": [
                {"id": 1, "key": "A", "value": "Option A"},
                {"id": 2, "key": "B", "value": "Option B"},
                {"id": 3, "key": "C", "value": "Option C"},
            ],
            "correct_answer": [2],
            "is_mandatory": True,
            "is_active": True,
            "marking_scheme": {"correct": 2, "wrong": -1, "skipped": 0},
        }
        revision = QuestionRevision(**revision_data)
        db.add(revision)
        db.commit()
        db.refresh(revision)
        revisions.append(revision)

    for rev in revisions:
        db.add(TestQuestion(test_id=test.id, question_revision_id=rev.id))
    db.commit()

    candidate_answers = {
        "cand1": {
            1: [2],
            2: [2],
        },
        "cand2": {
            1: [2],
            2: [2],
            3: [2],
        },
        "cand3": {
            1: [2],
            2: [2],
            3: [2],
            4: [2],
            5: [1],
        },
        "cand4": {
            1: [2],
            2: [2],
            3: [2],
            4: [2],
        },
    }

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    for cand_label, answers in candidate_answers.items():
        payload = {
            "test_link_uuid": test_link.uuid,
            "device_info": f"{cand_label}-device",
        }
        start_response = client.post(
            f"{settings.API_V1_STR}/candidate/start_test", json=payload
        )
        start_data = start_response.json()
        candidate_test_id = start_data["candidate_test_id"]
        candidate_uuid = start_data["candidate_uuid"]

        for question_index, resp in answers.items():
            db.add(
                CandidateTestAnswer(
                    candidate_test_id=candidate_test_id,
                    question_revision_id=revisions[question_index - 1].id,
                    response=resp,
                    visited=True,
                    time_spent=10,
                )
            )
            db.commit()

        candidate_test = db.get(CandidateTest, candidate_test_id)
        assert candidate_test is not None
        candidate_test.end_time = datetime.now()
        db.add(candidate_test)
        db.commit()

        response = client.get(
            f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
            params={"candidate_uuid": candidate_uuid},
            headers=get_user_superadmin_token,
        )
        data = response.json()
        assert response.status_code == 200

    response = client.get(
        f"{settings.API_V1_STR}/candidate/overall-analytics?tag_type_ids={tag_type.id}",
        headers=get_user_superadmin_token,
    )
    assert response.status_code == 200
    data = response.json()
    assert data["overall_score_percent"] == 62.5
    response1 = client.get(
        f"{settings.API_V1_STR}/candidate/overall-analytics?state_ids={state.id}",
        headers=get_user_superadmin_token,
    )
    assert response1.status_code == 200
    data1 = response1.json()
    assert data1["overall_score_percent"] == 62.5
    response1 = client.get(
        f"{settings.API_V1_STR}/candidate/overall-analytics?state_ids={state.id}&district_ids={district.id}",
        headers=get_user_superadmin_token,
    )
    assert response1.status_code == 200
    data1 = response1.json()
    assert data1["overall_score_percent"] == 62.5
    # --- Test 2 ---
    test2 = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        start_instructions=random_lower_string(),
        link=random_lower_string(),
        created_by_id=user_id,
        is_active=True,
        marks_level="test",
        marking_scheme={"correct": 4, "wrong": -2, "skipped": 0},
        tag_ids=[tag.id],
        district_ids=[district.id],
        organization_id=org_id,
    )
    db.add(test2)
    db.commit()
    db.refresh(test2)
    test_tag_link = TestTag(test_id=test2.id, tag_id=tag.id)
    db.add(test_tag_link)
    db.commit()
    test_district_link = TestDistrict(test_id=test2.id, district_id=district.id)
    db.add(test_district_link)
    db.commit()

    revisions2 = []
    for i in range(5):
        question = Question(organization_id=org_id)
        db.add(question)
        db.commit()
        db.refresh(question)

        revision = QuestionRevision(
            created_by_id=user_id,
            question_id=question.id,
            question_text=f"Test2 Question {i + 1}",
            question_type=QuestionType.single_choice,
            options=[
                {"id": 1, "key": "A", "value": "Option A"},
                {"id": 2, "key": "B", "value": "Option B"},
                {"id": 3, "key": "C", "value": "Option C"},
            ],
            correct_answer=[2],
            is_mandatory=True,
            is_active=True,
        )
        db.add(revision)
        db.commit()
        db.refresh(revision)
        revisions2.append(revision)

    for rev in revisions2:
        db.add(TestQuestion(test_id=test2.id, question_revision_id=rev.id))
    db.commit()

    candidate_answers2 = {
        "cand1": {1: [2], 2: [2], 3: [2]},
        "cand2": {1: [2], 2: [2], 3: [2], 4: [2], 5: [1]},
        "cand3": {1: [2], 2: [2], 3: [2], 4: [2]},
        "cand4": {
            1: [2],
            2: [2],
            3: [2],
            4: [2],
            5: [2],
        },
    }
    test2_link = get_test_link(db, test_id=test2.id, admin_id=test2.created_by_id)
    for cand_label, answers in candidate_answers2.items():
        payload = {
            "test_link_uuid": test2_link.uuid,
            "device_info": f"{cand_label}-device",
        }
        start_response = client.post(
            f"{settings.API_V1_STR}/candidate/start_test", json=payload
        )
        start_data = start_response.json()
        candidate_test_id = start_data["candidate_test_id"]
        candidate_uuid = start_data["candidate_uuid"]

        for q_idx, resp in answers.items():
            db.add(
                CandidateTestAnswer(
                    candidate_test_id=candidate_test_id,
                    question_revision_id=revisions2[q_idx - 1].id,
                    response=resp,
                    visited=True,
                    time_spent=10,
                )
            )
        db.commit()
        candidate_test = db.get(CandidateTest, candidate_test_id)
        assert candidate_test is not None
        candidate_test.end_time = datetime.now()
        db.add(candidate_test)
        db.commit()

        response = client.get(
            f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
            params={"candidate_uuid": candidate_uuid},
            headers=get_user_superadmin_token,
        )
        assert response.status_code == 200

    response = client.get(
        f"{settings.API_V1_STR}/candidate/overall-analytics?tag_type_ids={tag_type.id}",
        headers=get_user_superadmin_token,
    )
    assert response.status_code == 200
    data = response.json()
    assert data["overall_score_percent"] == 72.5
    response = client.get(
        f"{settings.API_V1_STR}/candidate/overall-analytics?district_ids={district.id}",
        headers=get_user_superadmin_token,
    )
    assert response.status_code == 200
    data = response.json()
    assert data["overall_score_percent"] == 72.5

    # --- Test 3 (New) ---
    test3 = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        start_instructions=random_lower_string(),
        link=random_lower_string(),
        created_by_id=user_id,
        is_active=True,
        marks_level="test",
        marking_scheme={"correct": 3, "wrong": -1, "skipped": 0},
        state_ids=[state.id],
        district_ids=[district.id],
        organization_id=org_id,
    )
    db.add(test3)
    db.commit()
    db.refresh(test3)
    db.add(TestTag(test_id=test3.id, tag_id=tag.id))
    db.add(TestState(test_id=test3.id, state_id=state.id))
    db.add(TestDistrict(test_id=test3.id, district_id=district.id))
    db.commit()

    revisions3 = []
    for i in range(5):
        question = Question(organization_id=org_id)
        db.add(question)
        db.commit()
        db.refresh(question)
        revision = QuestionRevision(
            created_by_id=user_id,
            question_id=question.id,
            question_text=f"Test3 Question {i + 1}",
            question_type=QuestionType.single_choice,
            options=[
                {"id": 1, "key": "A", "value": "Option A"},
                {"id": 2, "key": "B", "value": "Option B"},
                {"id": 3, "key": "C", "value": "Option C"},
            ],
            correct_answer=[2],
            is_mandatory=True,
            is_active=True,
        )
        db.add(revision)
        db.commit()
        db.refresh(revision)
        revisions3.append(revision)
        db.add(TestQuestion(test_id=test3.id, question_revision_id=revision.id))
    db.commit()

    candidate_answers3 = {
        "cand1": {1: [2], 2: [2], 3: [1], 4: [2]},
        "cand2": {1: [2], 2: [2], 3: [2], 4: [2], 5: [2]},
        "cand3": {1: [2], 2: [2], 3: [2]},
        "cand4": {1: [2], 2: [2], 3: [2], 4: [2]},
    }

    test3_link = get_test_link(db, test_id=test3.id, admin_id=test3.created_by_id)
    for cand_label, answers in candidate_answers3.items():
        payload = {
            "test_link_uuid": test3_link.uuid,
            "device_info": f"{cand_label}-device",
        }
        start_response = client.post(
            f"{settings.API_V1_STR}/candidate/start_test", json=payload
        )
        start_data = start_response.json()
        candidate_test_id = start_data["candidate_test_id"]
        candidate_uuid = start_data["candidate_uuid"]

        for q_idx, resp in answers.items():
            db.add(
                CandidateTestAnswer(
                    candidate_test_id=candidate_test_id,
                    question_revision_id=revisions3[q_idx - 1].id,
                    response=resp,
                    visited=True,
                    time_spent=10,
                )
            )
        db.commit()
        candidate_test = db.get(CandidateTest, candidate_test_id)
        assert candidate_test is not None
        candidate_test.end_time = datetime.now()
        db.add(candidate_test)
        db.commit()

        response = client.get(
            f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
            params={"candidate_uuid": candidate_uuid},
            headers=get_user_superadmin_token,
        )
        assert response.status_code == 200
    response = client.get(
        f"{settings.API_V1_STR}/candidate/overall-analytics",
        headers=get_user_superadmin_token,
    )
    assert response.status_code == 200
    data = response.json()
    assert data["overall_score_percent"] == 72.78

    response1 = client.get(
        f"{settings.API_V1_STR}/candidate/overall-analytics?state_ids={state.id}",
        headers=get_user_superadmin_token,
    )
    assert response1.status_code == 200
    data1 = response1.json()
    assert data1["overall_score_percent"] == 69

    response = client.get(
        f"{settings.API_V1_STR}/candidate/overall-analytics?district_ids={district.id}",
        headers=get_user_superadmin_token,
    )
    assert response.status_code == 200
    data = response.json()
    assert data["overall_score_percent"] == 72.78

    # ---- Test 4 ----
    test4 = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        start_instructions=random_lower_string(),
        link=random_lower_string(),
        created_by_id=user_id,
        is_active=True,
        marks_level="test",
        marking_scheme={"correct": 2, "wrong": 0, "skipped": 0},
        organization_id=org_id,
    )
    db.add(test4)
    db.commit()
    db.refresh(test4)
    revisions4 = []
    for i in range(5):
        question = Question(organization_id=org_id)
        db.add(question)
        db.commit()
        db.refresh(question)
        revision = QuestionRevision(
            created_by_id=user_id,
            question_id=question.id,
            question_text=f"Test4 Question {i + 1}",
            question_type=QuestionType.single_choice,
            options=[
                {"id": 1, "key": "A", "value": "Option A"},
                {"id": 2, "key": "B", "value": "Option B"},
                {"id": 3, "key": "C", "value": "Option C"},
            ],
            correct_answer=[2],
            is_mandatory=True,
            is_active=True,
        )
        db.add(revision)
        db.commit()
        db.refresh(revision)
        revisions4.append(revision)
        db.add(TestQuestion(test_id=test4.id, question_revision_id=revision.id))
    db.commit()
    candidate_answers4 = {
        "cand1": {1: [2], 2: [2], 3: [2]},
        "cand2": {1: [2], 2: [2], 3: [2]},
        "cand3": {1: [2], 2: [2]},
        "cand4": {1: [2], 2: [2], 3: [2], 4: [2]},
    }
    test4_link = get_test_link(db, test_id=test4.id, admin_id=test4.created_by_id)
    for cand_label, answers in candidate_answers4.items():
        payload = {
            "test_link_uuid": test4_link.uuid,
            "device_info": f"{cand_label}-device",
        }
        start_response = client.post(
            f"{settings.API_V1_STR}/candidate/start_test", json=payload
        )
        start_data = start_response.json()
        candidate_test_id = start_data["candidate_test_id"]
        candidate_uuid = start_data["candidate_uuid"]
        for q_idx, resp in answers.items():
            db.add(
                CandidateTestAnswer(
                    candidate_test_id=candidate_test_id,
                    question_revision_id=revisions4[q_idx - 1].id,
                    response=resp,
                    visited=True,
                    time_spent=10,
                )
            )
        db.commit()
        candidate_test = db.get(CandidateTest, candidate_test_id)
        assert candidate_test is not None
        candidate_test.end_time = datetime.now()
        db.add(candidate_test)
        db.commit()
    response = client.get(
        f"{settings.API_V1_STR}/candidate/overall-analytics",
        headers=get_user_superadmin_token,
    )
    assert response.status_code == 200
    data = response.json()
    assert data["overall_score_percent"] == 70.45
    response = client.get(
        f"{settings.API_V1_STR}/candidate/overall-analytics?district_ids={district.id}",
        headers=get_user_superadmin_token,
    )
    assert response.status_code == 200
    data = response.json()
    assert data["overall_score_percent"] == 72.78


def test_overall_avg_time_two_tests(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user_data = get_current_user_data(client, get_user_superadmin_token)
    user_id = user_data["id"]
    country = Country(name=random_lower_string(), is_active=True)
    db.add(country)
    db.commit()
    db.refresh(country)
    state = State(name=random_lower_string(), is_active=True, country_id=country.id)
    db.add(state)
    db.commit()
    db.refresh(state)
    district = District(name=random_lower_string(), state_id=state.id)
    db.add(district)
    db.commit()
    db.refresh(district)

    test1 = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        start_instructions=random_lower_string(),
        link=random_lower_string(),
        created_by_id=user_id,
        is_active=True,
        state_ids=[state.id],
        district_ids=[district.id],
        organization_id=user_data["organization_id"],
    )
    db.add(test1)
    db.commit()
    db.refresh(test1)

    test_state_link = TestState(test_id=test1.id, state_id=state.id)
    db.add(test_state_link)
    db.commit()
    test_district_link = TestDistrict(test_id=test1.id, district_id=district.id)
    db.add(test_district_link)
    db.commit()

    test2 = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        start_instructions=random_lower_string(),
        link=random_lower_string(),
        created_by_id=user_id,
        is_active=True,
        state_ids=[state.id],
        organization_id=user_data["organization_id"],
    )
    db.add(test2)
    db.commit()
    db.refresh(test2)
    test_state_link = TestState(test_id=test2.id, state_id=state.id)
    db.add(test_state_link)
    db.commit()

    t1_durations = [10, 12, 14, 25]
    t2_durations = [32, 20, 41, 45]

    test1_link = get_test_link(db, test_id=test1.id, admin_id=test1.created_by_id)
    for idx, mins in enumerate(t1_durations, start=1):
        resp = client.post(
            f"{settings.API_V1_STR}/candidate/start_test",
            json={"test_link_uuid": test1_link.uuid, "device_info": f"T1-cand{idx}"},
        )
        assert resp.status_code == 200
        cand_data = resp.json()
        cand_test_id = cand_data["candidate_test_id"]

        start_time = datetime.now()
        end_time = start_time + timedelta(minutes=mins)

        ct = db.get(CandidateTest, cand_test_id)
        assert ct is not None
        ct.start_time = start_time
        ct.end_time = end_time
        db.add(ct)
        db.commit()

    test2_link = get_test_link(db, test_id=test2.id, admin_id=test2.created_by_id)
    for idx, mins in enumerate(t2_durations, start=1):
        resp = client.post(
            f"{settings.API_V1_STR}/candidate/start_test",
            json={"test_link_uuid": test2_link.uuid, "device_info": f"T2-cand{idx}"},
        )
        assert resp.status_code == 200
        cand_data = resp.json()
        cand_test_id = cand_data["candidate_test_id"]

        start_time = datetime.now()
        end_time = start_time + timedelta(minutes=mins)

        ct = db.get(CandidateTest, cand_test_id)
        assert ct is not None
        ct.start_time = start_time
        ct.end_time = end_time
        db.add(ct)
        db.commit()

    resp = client.get(
        f"{settings.API_V1_STR}/candidate/overall-analytics?state_ids={state.id}",
        headers=get_user_superadmin_token,
    )
    assert resp.status_code == 200
    data = resp.json()

    expected_avg_time = round(
        (sum(t1_durations) + sum(t2_durations))
        / (len(t1_durations) + len(t2_durations)),
        2,
    )

    assert data["overall_avg_time_minutes"] == expected_avg_time

    resp = client.get(
        f"{settings.API_V1_STR}/candidate/overall-analytics?district_ids={district.id}",
        headers=get_user_superadmin_token,
    )
    assert resp.status_code == 200
    data = resp.json()

    expected_avg_time = round((sum(t1_durations)) / (len(t1_durations)), 2)

    assert data["overall_avg_time_minutes"] == expected_avg_time


def test_overall_avg_score_state_admin_location_restricted(
    client: TestClient,
    db: SessionDep,
    get_user_systemadmin_token: dict[str, str],
) -> None:
    user_data = get_current_user_data(client, get_user_systemadmin_token)
    user_id = user_data["id"]
    org_id = user_data["organization_id"]

    state_admin_role = get_org_role(db, org_id, "state_admin")

    country = Country(name=random_lower_string(), is_active=True)
    db.add(country)
    db.commit()
    db.refresh(country)

    state_x = State(name=random_lower_string(), is_active=True, country_id=country.id)
    state_y = State(name=random_lower_string(), is_active=True, country_id=country.id)
    db.add_all([state_x, state_y])
    db.commit()
    db.refresh(state_x)
    db.refresh(state_y)

    email = random_email()
    state_admin_payload = {
        "email": email,
        "password": random_lower_string(),
        "phone": random_lower_string(),
        "full_name": random_lower_string(),
        "role_id": state_admin_role.id,
        "organization_id": org_id,
        "state_ids": [state_x.id],
    }
    client.post(
        f"{settings.API_V1_STR}/users",
        json=state_admin_payload,
        headers=get_user_systemadmin_token,
    )
    token_headers = authentication_token_from_email(client=client, email=email, db=db)

    test1 = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        created_by_id=user_id,
        is_active=True,
        marks_level="test",
        marking_scheme={"correct": 4, "wrong": -1, "skipped": 0},
        state_ids=[state_x.id],
        organization_id=org_id,
    )
    db.add(test1)
    db.commit()
    db.refresh(test1)
    db.add(TestState(test_id=test1.id, state_id=state_x.id))
    db.commit()

    test2 = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        created_by_id=user_id,
        is_active=True,
        marks_level="test",
        marking_scheme={"correct": 4, "wrong": -1, "skipped": 0},
        state_ids=[state_y.id],
        organization_id=org_id,
    )
    db.add(test2)
    db.commit()
    db.refresh(test2)
    db.add(TestState(test_id=test2.id, state_id=state_y.id))
    db.commit()

    revisions = []
    for i in range(3):
        q = Question(organization_id=org_id)
        db.add(q)
        db.commit()
        db.refresh(q)
        rev = QuestionRevision(
            created_by_id=user_id,
            question_id=q.id,
            question_text=f"Q{i + 1}",
            question_type=QuestionType.single_choice,
            options=[
                {"id": 1, "key": "A", "value": "A"},
                {"id": 2, "key": "B", "value": "B"},
            ],
            correct_answer=[2],
            is_mandatory=True,
            is_active=True,
        )
        db.add(rev)
        db.commit()
        db.refresh(rev)
        revisions.append(rev)
        db.add(TestQuestion(test_id=test1.id, question_revision_id=rev.id))
        db.add(TestQuestion(test_id=test2.id, question_revision_id=rev.id))
    db.commit()

    answers_test1 = {
        "cand1": {1: [2], 2: [2]},
        "cand2": {1: [2], 2: [1]},
        "cand3": {1: [1], 2: [1]},
    }

    test1_link = get_test_link(db, test_id=test1.id, admin_id=test1.created_by_id)
    for cand_label, answers in answers_test1.items():
        payload = {
            "test_link_uuid": test1_link.uuid,
            "device_info": f"{cand_label}-device",
        }
        start_data = client.post(
            f"{settings.API_V1_STR}/candidate/start_test", json=payload
        ).json()
        cand_test_id = start_data["candidate_test_id"]
        cand_uuid = start_data["candidate_uuid"]

        for idx, resp in answers.items():
            db.add(
                CandidateTestAnswer(
                    candidate_test_id=cand_test_id,
                    question_revision_id=revisions[idx - 1].id,
                    response=resp,
                    visited=True,
                    time_spent=5,
                )
            )
        db.commit()
        ct = db.get(CandidateTest, cand_test_id)
        assert ct is not None
        ct.end_time = datetime.now()
        db.add(ct)
        db.commit()
        client.get(
            f"{settings.API_V1_STR}/candidate/result/{cand_test_id}",
            params={"candidate_uuid": cand_uuid},
            headers=get_user_systemadmin_token,
        )

    test2_link = get_test_link(db, test_id=test2.id, admin_id=test2.created_by_id)
    payload = {"test_link_uuid": test2_link.uuid, "device_info": "cand-outside"}
    start_data = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    ).json()
    cand_test_id = start_data["candidate_test_id"]
    cand_uuid = start_data["candidate_uuid"]
    db.add(
        CandidateTestAnswer(
            candidate_test_id=cand_test_id,
            question_revision_id=revisions[0].id,
            response=[2],
            visited=True,
            time_spent=5,
        )
    )
    db.commit()
    ct = db.get(CandidateTest, cand_test_id)
    assert ct is not None
    ct.end_time = datetime.now()
    db.add(ct)
    db.commit()
    client.get(
        f"{settings.API_V1_STR}/candidate/result/{cand_test_id}",
        params={"candidate_uuid": cand_uuid},
        headers=get_user_systemadmin_token,
    )
    response = client.get(
        f"{settings.API_V1_STR}/candidate/overall-analytics", headers=token_headers
    )
    data = response.json()
    assert round(data["overall_score_percent"], 2) == 25.0


def test_overall_avg_time_state_admin_location_restricted(
    client: TestClient,
    db: SessionDep,
    get_user_systemadmin_token: dict[str, str],
) -> None:
    user_data = get_current_user_data(client, get_user_systemadmin_token)
    user_id = user_data["id"]
    org_id = user_data["organization_id"]
    state_admin_role = get_org_role(db, org_id, "state_admin")
    country = Country(name=random_lower_string(), is_active=True)
    db.add(country)
    db.commit()
    db.refresh(country)

    state_x = State(name=random_lower_string(), is_active=True, country_id=country.id)
    db.add(state_x)
    db.commit()
    db.refresh(state_x)

    state_y = State(name=random_lower_string(), is_active=True, country_id=country.id)
    db.add(state_y)
    db.commit()
    db.refresh(state_y)

    email = random_email()
    state_admin_payload = {
        "email": email,
        "password": random_lower_string(),
        "phone": random_lower_string(),
        "full_name": random_lower_string(),
        "role_id": state_admin_role.id,
        "organization_id": org_id,
        "state_ids": [state_x.id],
    }
    client.post(
        f"{settings.API_V1_STR}/users",
        json=state_admin_payload,
        headers=get_user_systemadmin_token,
    )
    token_headers = authentication_token_from_email(client=client, email=email, db=db)

    test1 = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        start_instructions=random_lower_string(),
        link=random_lower_string(),
        created_by_id=user_id,
        is_active=True,
        state_ids=[state_x.id],
        organization_id=org_id,
    )
    db.add(test1)
    db.commit()
    db.refresh(test1)

    db.add(TestState(test_id=test1.id, state_id=state_x.id))
    db.commit()

    test2 = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        start_instructions=random_lower_string(),
        link=random_lower_string(),
        created_by_id=user_id,
        is_active=True,
        state_ids=[state_y.id],
        organization_id=org_id,
    )
    db.add(test2)
    db.commit()
    db.refresh(test2)

    db.add(TestState(test_id=test2.id, state_id=state_y.id))
    db.commit()

    t1_durations = [10, 15, 20]
    t2_durations = [30, 40, 50]

    test1_link = get_test_link(db, test_id=test1.id, admin_id=test1.created_by_id)
    for idx, mins in enumerate(t1_durations, start=1):
        resp = client.post(
            f"{settings.API_V1_STR}/candidate/start_test",
            json={"test_link_uuid": test1_link.uuid, "device_info": f"T1-cand{idx}"},
        )
        cand_data = resp.json()
        cand_test_id = cand_data["candidate_test_id"]
        start_time = datetime.now()
        end_time = start_time + timedelta(minutes=mins)
        ct = db.get(CandidateTest, cand_test_id)
        assert ct is not None
        ct.start_time = start_time
        ct.end_time = end_time
        db.add(ct)
        db.commit()

    test2_link = get_test_link(db, test_id=test2.id, admin_id=test2.created_by_id)
    for idx, mins in enumerate(t2_durations, start=1):
        resp = client.post(
            f"{settings.API_V1_STR}/candidate/start_test",
            json={"test_link_uuid": test2_link.uuid, "device_info": f"T2-cand{idx}"},
        )
        cand_data = resp.json()
        cand_test_id = cand_data["candidate_test_id"]
        start_time = datetime.now()
        end_time = start_time + timedelta(minutes=mins)
        ct = db.get(CandidateTest, cand_test_id)
        assert ct is not None
        ct.start_time = start_time
        ct.end_time = end_time
        db.add(ct)
        db.commit()

    resp = client.get(
        f"{settings.API_V1_STR}/candidate/overall-analytics",
        headers=token_headers,
    )
    data = resp.json()
    expected_avg_time = sum(t1_durations) / len(t1_durations)
    assert data["overall_avg_time_minutes"] == expected_avg_time


def test_result_with_no_answers(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        start_instructions="Test instructions",
        link=random_lower_string(),
        created_by_id=user.id,  # Assuming user ID 1 exists
        is_active=True,
    )
    db.add(test)
    db.commit()
    db.refresh(test)
    # Create a candidate
    candidate = Candidate(identity=uuid.uuid4())
    db.add(candidate)
    db.commit()
    db.refresh(candidate)
    # Create a candidate test

    question = Question(organization_id=org.id)
    db.add(question)
    db.commit()
    db.refresh(question)
    new_revision_data = {
        "created_by_id": user.id,
        "question_id": question.id,
        "question_text": random_lower_string(),
        "question_type": QuestionType.single_choice,
        "options": [
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
        ],
        "correct_answer": [3],
        "is_mandatory": True,
        "is_active": True,
    }
    revision = QuestionRevision(**new_revision_data)
    db.add(revision)
    db.commit()
    db.refresh(revision)

    question2 = Question(organization_id=org.id)
    db.add(question2)
    db.commit()
    db.refresh(question2)

    new_revision_data = {
        "created_by_id": user.id,
        "question_id": question2.id,
        "question_text": random_lower_string(),
        "question_type": QuestionType.single_choice,
        "options": [
            {"id": 1, "key": "A", "value": "values 1"},
            {"id": 2, "key": "B", "value": "values 2"},
            {"id": 3, "key": "C", "value": " values 3"},
        ],
        "correct_answer": [2, 3],
        "is_mandatory": True,
        "is_active": True,
    }
    revision2 = QuestionRevision(**new_revision_data)
    db.add(revision2)
    db.commit()
    db.refresh(revision2)
    candidate_test = CandidateTest(
        admin_id=user.id,
        test_id=test.id,
        candidate_id=candidate.id,
        device="Test Device",
        consent=True,
        start_time="2025-02-10T10:00:00Z",
        end_time=None,
        is_submitted=True,
        question_revision_ids=[revision.id, revision2.id],
    )
    db.add(candidate_test)
    db.commit()
    db.refresh(candidate_test)

    candidate_test_answer2 = CandidateTestAnswer(
        candidate_test_id=candidate_test.id,
        question_revision_id=revision2.id,
        response=[3, 2],
        visited=True,
        time_spent=30,
    )
    db.add(candidate_test_answer2)
    db.commit()
    db.refresh(candidate_test_answer2)

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test.id}",
        params={"candidate_uuid": str(candidate.identity)},
        headers=get_user_superadmin_token,
    )
    assert response.status_code == 200
    data = response.json()

    assert data["correct_answer"] == 1
    assert data["incorrect_answer"] == 0
    assert data["mandatory_not_attempted"] == 1
    assert data["optional_not_attempted"] == 0
    assert data["total_questions"] == 2
    assert data["marks_obtained"] == 1
    assert data["marks_maximum"] == 2


def test_result_with_subjective_attempted(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        start_instructions=random_lower_string(),
        link=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    candidate = Candidate(identity=uuid.uuid4())
    db.add(candidate)
    db.commit()
    db.refresh(candidate)

    question_1 = Question(organization_id=org.id)
    db.add(question_1)
    db.commit()
    db.refresh(question_1)

    revision_1 = QuestionRevision(
        created_by_id=user.id,
        question_id=question_1.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
        ],
        correct_answer=[1],
        is_mandatory=True,
        is_active=True,
    )
    db.add(revision_1)
    db.commit()
    db.refresh(revision_1)

    question_2 = Question(organization_id=org.id)
    db.add(question_2)
    db.commit()
    db.refresh(question_2)

    revision_2 = QuestionRevision(
        created_by_id=user.id,
        question_id=question_2.id,
        question_text=random_lower_string(),
        question_type=QuestionType.subjective,
        is_mandatory=True,
        is_active=True,
    )
    db.add(revision_2)
    db.commit()
    db.refresh(revision_2)

    candidate_test = CandidateTest(
        admin_id=user.id,
        test_id=test.id,
        candidate_id=candidate.id,
        device="Test Device",
        consent=True,
        start_time="2025-02-10T10:00:00Z",
        end_time=None,
        is_submitted=True,
        question_revision_ids=[revision_1.id, revision_2.id],
    )
    db.add(candidate_test)
    db.commit()
    db.refresh(candidate_test)

    mcq_answer = CandidateTestAnswer(
        candidate_test_id=candidate_test.id,
        question_revision_id=revision_1.id,
        response="1",
        visited=True,
        time_spent=20,
    )
    db.add(mcq_answer)

    subjective_answer = CandidateTestAnswer(
        candidate_test_id=candidate_test.id,
        question_revision_id=revision_2.id,
        response="Encapsulation bundles data and methods",
        visited=True,
        time_spent=30,
    )
    db.add(subjective_answer)

    db.commit()

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test.id}",
        params={"candidate_uuid": str(candidate.identity)},
        headers=get_user_superadmin_token,
    )

    assert response.status_code == 200
    data = response.json()

    assert data["correct_answer"] == 2
    assert data["incorrect_answer"] == 0
    assert data["mandatory_not_attempted"] == 0
    assert data["optional_not_attempted"] == 0
    assert data["total_questions"] == 2
    assert data["marks_obtained"] == 2
    assert data["marks_maximum"] == 2


def test_result_with_subjective_attempted_but_empty_response(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user = create_random_user(db)

    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        start_instructions=random_lower_string(),
        link=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        marks_level="test",
        marking_scheme={
            "correct": 5,
            "wrong": -2,
            "skipped": 0,
        },
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    candidate = Candidate(identity=uuid.uuid4())
    db.add(candidate)
    db.commit()
    db.refresh(candidate)

    question = Question(organization_id=org.id)
    db.add(question)
    db.commit()
    db.refresh(question)

    revision = QuestionRevision(
        created_by_id=user.id,
        question_id=question.id,
        question_text=random_lower_string(),
        question_type=QuestionType.subjective,
        is_mandatory=True,
        is_active=True,
    )
    db.add(revision)
    db.commit()
    db.refresh(revision)

    candidate_test = CandidateTest(
        admin_id=user.id,
        test_id=test.id,
        candidate_id=candidate.id,
        device="Test Device",
        consent=True,
        start_time="2025-02-10T10:00:00Z",
        end_time=None,
        is_submitted=True,
        question_revision_ids=[revision.id],
    )
    db.add(candidate_test)
    db.commit()
    db.refresh(candidate_test)

    answer = CandidateTestAnswer(
        candidate_test_id=candidate_test.id,
        question_revision_id=revision.id,
        response=None,
        visited=True,
        time_spent=20,
    )
    db.add(answer)
    db.commit()

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test.id}",
        params={"candidate_uuid": str(candidate.identity)},
        headers=get_user_superadmin_token,
    )

    assert response.status_code == 200
    data = response.json()

    assert data["correct_answer"] == 0
    assert data["incorrect_answer"] == 0
    assert data["mandatory_not_attempted"] == 1
    assert data["optional_not_attempted"] == 0
    assert data["total_questions"] == 1
    assert data["marks_obtained"] == 0
    assert data["marks_maximum"] == 5


def test_result_with_subjective_not_attempted(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user = create_random_user(db)

    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        start_instructions=random_lower_string(),
        link=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    candidate = Candidate(identity=uuid.uuid4())
    db.add(candidate)
    db.commit()
    db.refresh(candidate)

    question = Question(organization_id=org.id)
    db.add(question)
    db.commit()
    db.refresh(question)

    revision = QuestionRevision(
        created_by_id=user.id,
        question_id=question.id,
        question_text=random_lower_string(),
        question_type=QuestionType.subjective,
        is_mandatory=True,
        is_active=True,
    )
    db.add(revision)
    db.commit()
    db.refresh(revision)

    candidate_test = CandidateTest(
        admin_id=user.id,
        test_id=test.id,
        candidate_id=candidate.id,
        device="Test Device",
        consent=True,
        start_time="2025-02-10T10:00:00Z",
        end_time=None,
        is_submitted=True,
        question_revision_ids=[revision.id],
    )
    db.add(candidate_test)
    db.commit()
    db.refresh(candidate_test)

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test.id}",
        params={"candidate_uuid": str(candidate.identity)},
        headers=get_user_superadmin_token,
    )

    assert response.status_code == 200
    data = response.json()

    assert data["correct_answer"] == 0
    assert data["incorrect_answer"] == 0
    assert data["mandatory_not_attempted"] == 1
    assert data["optional_not_attempted"] == 0
    assert data["total_questions"] == 1
    assert data["marks_obtained"] == 0
    assert data["marks_maximum"] == 1


def test_result_with_mixed_answers_test_level_marking(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        start_instructions=random_lower_string(),
        link=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        marks_level="test",
        marking_scheme={
            "correct": 5,
            "wrong": -2,
            "skipped": 0,
        },
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    revisions = []
    for i in range(3):
        question = Question(organization_id=org.id)
        db.add(question)
        db.commit()
        db.refresh(question)

        revision_data = {
            "created_by_id": user.id,
            "question_id": question.id,
            "question_text": f"Question {i + 1}",
            "question_type": QuestionType.single_choice,
            "options": [
                {"id": 1, "key": "A", "value": "Option A"},
                {"id": 2, "key": "B", "value": "Option B"},
                {"id": 3, "key": "C", "value": "Option C"},
            ],
            "correct_answer": [2],
            "is_mandatory": True,
            "is_active": True,
        }
        revision = QuestionRevision(**revision_data)
        db.add(revision)
        db.commit()
        db.refresh(revision)
        revisions.append(revision)
    for rev in revisions:
        test_question = TestQuestion(test_id=test.id, question_revision_id=rev.id)
        db.add(test_question)
        db.commit()
    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": "Test Device"}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    candidate_test_id = start_data["candidate_test_id"]
    candidate_uuid = start_data["candidate_uuid"]

    # Q2: Correct
    db.add(
        CandidateTestAnswer(
            candidate_test_id=candidate_test_id,
            question_revision_id=revisions[1].id,
            response=[2],
            visited=True,
            time_spent=10,
        )
    )

    # Q3: Wrong
    db.add(
        CandidateTestAnswer(
            candidate_test_id=candidate_test_id,
            question_revision_id=revisions[2].id,
            response=[1],
            visited=True,
            time_spent=10,
        )
    )

    db.commit()

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        params={"candidate_uuid": candidate_uuid},
        headers=get_user_superadmin_token,
    )

    assert response.status_code == 200
    data = response.json()

    # 1 correct = +5, 1 wrong = -2, 1 skipped = 0
    assert data["correct_answer"] == 1
    assert data["incorrect_answer"] == 1
    assert data["mandatory_not_attempted"] == 1
    assert data["optional_not_attempted"] == 0
    assert data["total_questions"] == 3
    assert data["marks_obtained"] == 3  # 5 - 2 + 0
    assert data["marks_maximum"] == 15  # 3 questions × 5 each


def test_result_partial_correct_only(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        created_by_id=user.id,
        is_active=True,
        marks_level="test",
        marking_scheme={
            "correct": 6,
            "wrong": -2,
            "skipped": 0,
            "partial": {
                "correct_answers": [
                    {"num_correct_selected": 1, "marks": 1},
                    {"num_correct_selected": 2, "marks": 3},
                    {"num_correct_selected": 3, "marks": 4},
                    {"num_correct_selected": 4, "marks": 6},
                ]
            },
        },
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    question = Question(organization_id=org.id)
    db.add(question)
    db.commit()
    db.refresh(question)

    revision = QuestionRevision(
        created_by_id=user.id,
        question_id=question.id,
        question_text=random_lower_string(),
        question_type=QuestionType.multi_choice,
        options=[
            {"id": 1, "key": "A", "value": "A"},
            {"id": 2, "key": "B", "value": "B"},
            {"id": 3, "key": "C", "value": "C"},
            {"id": 4, "key": "D", "value": "D"},
        ],
        correct_answer=[1, 2, 3, 4],
        is_mandatory=True,
        is_active=True,
    )
    db.add(revision)
    db.commit()
    db.refresh(revision)

    db.add(TestQuestion(test_id=test.id, question_revision_id=revision.id))
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_res = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": random_lower_string()},
    )
    candidate_test_id = start_res.json()["candidate_test_id"]
    candidate_uuid = start_res.json()["candidate_uuid"]

    db.add(
        CandidateTestAnswer(
            candidate_test_id=candidate_test_id,
            question_revision_id=revision.id,
            response=[1, 2],
        )
    )
    db.commit()

    res = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        params={"candidate_uuid": candidate_uuid},
        headers=get_user_superadmin_token,
    )
    data = res.json()

    assert data["correct_answer"] == 0
    assert data["partially_correct"] == 1
    assert data["incorrect_answer"] == 0
    assert data["mandatory_not_attempted"] == 0
    assert data["marks_obtained"] == 3
    assert data["marks_maximum"] == 6


def test_result_partial_marks_with_none_scheme(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        created_by_id=user.id,
        is_active=True,
        marks_level="test",
        marking_scheme=None,
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    question = Question(organization_id=org.id)
    db.add(question)
    db.commit()
    db.refresh(question)

    revision = QuestionRevision(
        created_by_id=user.id,
        question_id=question.id,
        question_text=random_lower_string(),
        question_type=QuestionType.multi_choice,
        options=[
            {"id": 1, "key": "A", "value": "A"},
            {"id": 2, "key": "B", "value": "B"},
        ],
        correct_answer=[1, 2],
        is_mandatory=True,
        is_active=True,
    )
    db.add(revision)
    db.commit()
    db.refresh(revision)

    db.add(TestQuestion(test_id=test.id, question_revision_id=revision.id))
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_res = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "device"},
    )
    candidate_test_id = start_res.json()["candidate_test_id"]
    candidate_uuid = start_res.json()["candidate_uuid"]

    db.add(
        CandidateTestAnswer(
            candidate_test_id=candidate_test_id,
            question_revision_id=revision.id,
            response=[1],
        )
    )
    db.commit()

    res = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        params={"candidate_uuid": candidate_uuid},
        headers=get_user_superadmin_token,
    )
    data = res.json()

    assert data["marks_obtained"] is None
    assert data["marks_maximum"] is None


def test_result_skipped_question(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        created_by_id=user.id,
        is_active=True,
        marks_level="test",
        marking_scheme={"correct": 5, "wrong": -2, "skipped": 0},
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    question = Question(organization_id=org.id)
    db.add(question)
    db.commit()
    db.refresh(question)

    revision = QuestionRevision(
        created_by_id=user.id,
        question_id=question.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "A"},
            {"id": 2, "key": "B", "value": "B"},
        ],
        correct_answer=[2],
        is_mandatory=True,
        is_active=True,
    )
    db.add(revision)
    db.commit()
    db.refresh(revision)

    db.add(TestQuestion(test_id=test.id, question_revision_id=revision.id))
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_res = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": random_lower_string()},
    )
    candidate_test_id = start_res.json()["candidate_test_id"]
    candidate_uuid = start_res.json()["candidate_uuid"]

    res = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        params={"candidate_uuid": candidate_uuid},
        headers=get_user_superadmin_token,
    )
    data = res.json()

    assert data["correct_answer"] == 0
    assert data["incorrect_answer"] == 0
    assert data["mandatory_not_attempted"] == 1
    assert data["marks_obtained"] == 0
    assert data["marks_maximum"] == 5


def test_result_all_wrong(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        created_by_id=user.id,
        is_active=True,
        marks_level="test",
        marking_scheme={"correct": 4, "wrong": -1, "skipped": 0},
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    question = Question(organization_id=org.id)
    db.add(question)
    db.commit()
    db.refresh(question)

    revision = QuestionRevision(
        created_by_id=user.id,
        question_id=question.id,
        question_text=random_lower_string(),
        question_type=QuestionType.multi_choice,
        options=[
            {"id": 1, "key": "A", "value": "A"},
            {"id": 2, "key": "B", "value": "B"},
            {"id": 3, "key": "C", "value": "C"},
        ],
        correct_answer=[1, 2],
        is_mandatory=True,
        is_active=True,
    )
    db.add(revision)
    db.commit()
    db.refresh(revision)

    db.add(TestQuestion(test_id=test.id, question_revision_id=revision.id))
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_res = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": random_lower_string()},
    )
    candidate_test_id = start_res.json()["candidate_test_id"]
    candidate_uuid = start_res.json()["candidate_uuid"]

    db.add(
        CandidateTestAnswer(
            candidate_test_id=candidate_test_id,
            question_revision_id=revision.id,
            response=[3],
        )
    )
    db.commit()

    res = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        params={"candidate_uuid": candidate_uuid},
        headers=get_user_superadmin_token,
    )
    data = res.json()

    assert data["correct_answer"] == 0
    assert data["incorrect_answer"] == 1
    assert data["marks_obtained"] == -1.0
    assert data["marks_maximum"] == 4


def test_result_full_correct(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        created_by_id=user.id,
        is_active=True,
        marks_level="test",
        marking_scheme={
            "correct": 5,
            "wrong": -2,
            "skipped": 0,
            "partial": {
                "correct_answers": [
                    {"num_correct_selected": 1, "marks": 3},
                    {"num_correct_selected": 2, "marks": 5},
                ]
            },
        },
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    question1 = Question(organization_id=org.id)
    db.add(question1)
    db.commit()
    db.refresh(question1)

    revision1 = QuestionRevision(
        created_by_id=user.id,
        question_id=question1.id,
        question_text=random_lower_string(),
        question_type=QuestionType.multi_choice,
        options=[
            {"id": 1, "key": "A", "value": "A"},
            {"id": 2, "key": "B", "value": "B"},
        ],
        correct_answer=[1, 2],
        is_mandatory=True,
        is_active=True,
    )
    db.add(revision1)
    db.commit()
    db.refresh(revision1)
    db.add(TestQuestion(test_id=test.id, question_revision_id=revision1.id))
    db.commit()

    # Second question
    question2 = Question(organization_id=org.id)
    db.add(question2)
    db.commit()
    db.refresh(question2)

    revision2 = QuestionRevision(
        created_by_id=user.id,
        question_id=question2.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "A"},
            {"id": 2, "key": "B", "value": "B"},
        ],
        correct_answer=[2],
        is_mandatory=True,
        is_active=True,
    )
    db.add(revision2)
    db.commit()
    db.refresh(revision2)
    db.add(TestQuestion(test_id=test.id, question_revision_id=revision2.id))
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_res = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": random_lower_string()},
    )
    candidate_test_id = start_res.json()["candidate_test_id"]
    candidate_uuid = start_res.json()["candidate_uuid"]

    db.add(
        CandidateTestAnswer(
            candidate_test_id=candidate_test_id,
            question_revision_id=revision1.id,
            response=[2],
        )
    )
    db.add(
        CandidateTestAnswer(
            candidate_test_id=candidate_test_id,
            question_revision_id=revision2.id,
            response=[2],
        )
    )
    db.commit()

    res = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        params={"candidate_uuid": candidate_uuid},
        headers=get_user_superadmin_token,
    )
    data = res.json()

    assert data["correct_answer"] == 1
    assert data["partially_correct"] == 1
    assert data["incorrect_answer"] == 0
    assert data["mandatory_not_attempted"] == 0
    assert data["marks_obtained"] == 8
    assert data["marks_maximum"] == 10


def test_result_partial_correct_with_test_level_marking(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        created_by_id=user.id,
        is_active=True,
        marks_level="test",
        marking_scheme={
            "correct": 4,
            "wrong": -1,
            "skipped": 0,
            "partial": {
                "correct_answers": [
                    {"num_correct_selected": 1, "marks": 3},
                    {"num_correct_selected": 2, "marks": 5},
                ]
            },
        },
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    question = Question(organization_id=org.id)
    db.add(question)
    db.commit()
    db.refresh(question)

    revision = QuestionRevision(
        created_by_id=user.id,
        question_id=question.id,
        question_text=random_lower_string(),
        question_type=QuestionType.multi_choice,
        options=[
            {"id": 1, "key": "A", "value": "A"},
            {"id": 2, "key": "B", "value": "B"},
            {"id": 3, "key": "C", "value": "C"},
        ],
        correct_answer=[1, 2],
        is_mandatory=True,
        is_active=True,
    )
    db.add(revision)
    db.commit()
    db.refresh(revision)

    db.add(TestQuestion(test_id=test.id, question_revision_id=revision.id))
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_res = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "dev"},
    )
    candidate_test_id = start_res.json()["candidate_test_id"]
    candidate_uuid = start_res.json()["candidate_uuid"]

    db.add(
        CandidateTestAnswer(
            candidate_test_id=candidate_test_id,
            question_revision_id=revision.id,
            response=[1, 4],
        )
    )
    db.commit()

    res = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        params={"candidate_uuid": candidate_uuid},
        headers=get_user_superadmin_token,
    )

    assert res.status_code == 200
    data = res.json()

    assert data["correct_answer"] == 0
    assert data["incorrect_answer"] == 1
    assert data["mandatory_not_attempted"] == 0
    assert data["marks_obtained"] == -1.0
    assert data["marks_maximum"] == 4


def test_result_with_mixed_answers_question_level_marking(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        start_instructions=random_lower_string(),
        link=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        marks_level="question",
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    # Create candidate
    candidate = Candidate(identity=uuid.uuid4())
    db.add(candidate)
    db.commit()
    db.refresh(candidate)

    revisions = []

    marking_schemes = [
        {"correct": 2, "wrong": -1, "skipped": 0},  # Q1
        {"correct": 5, "wrong": -2, "skipped": 0},  # Q2
        {"correct": 3, "wrong": -1, "skipped": 0},  # Q3
    ]

    for i in range(3):
        question = Question(organization_id=org.id)
        db.add(question)
        db.commit()
        db.refresh(question)

        revision_data = {
            "created_by_id": user.id,
            "question_id": question.id,
            "question_text": f"Q{i + 1}",
            "question_type": QuestionType.single_choice,
            "options": [
                {"id": 1, "key": "A", "value": "Option A"},
                {"id": 2, "key": "B", "value": "Option B"},
                {"id": 3, "key": "C", "value": "Option C"},
            ],
            "correct_answer": [2],
            "is_mandatory": True,
            "is_active": True,
            "marking_scheme": marking_schemes[i],
        }
        revision = QuestionRevision(**revision_data)
        db.add(revision)
        db.commit()
        db.refresh(revision)
        revisions.append(revision)
    for rev in revisions:
        test_question = TestQuestion(test_id=test.id, question_revision_id=rev.id)
        db.add(test_question)
        db.commit()
    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": "Test Device"}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    candidate_test_id = start_data["candidate_test_id"]
    candidate_uuid = start_data["candidate_uuid"]

    # Candidate answers:
    db.add_all(
        [
            # Q2: Correct
            CandidateTestAnswer(
                candidate_test_id=candidate_test_id,
                question_revision_id=revisions[1].id,
                response=[2],
                visited=True,
                time_spent=5,
            ),
            # Q3: Wrong
            CandidateTestAnswer(
                candidate_test_id=candidate_test_id,
                question_revision_id=revisions[2].id,
                response=[1],
                visited=True,
                time_spent=5,
            ),
        ]
    )
    db.commit()

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        params={"candidate_uuid": candidate_uuid},
        headers=get_user_superadmin_token,
    )

    assert response.status_code == 200
    data = response.json()

    assert data["correct_answer"] == 1
    assert data["incorrect_answer"] == 1
    assert data["mandatory_not_attempted"] == 1
    assert data["optional_not_attempted"] == 0
    assert data["marks_obtained"] == 4  # 0+5-1
    assert data["marks_maximum"] == 10  # 2 + 5 + 3


def test_result_with_default_question_level_when_test_marks_level_not_set(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        start_instructions=random_lower_string(),
        link=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    # Create candidate
    candidate = Candidate(identity=uuid.uuid4())
    db.add(candidate)
    db.commit()
    db.refresh(candidate)

    revisions = []

    for i in range(3):
        question = Question(organization_id=org.id)
        db.add(question)
        db.commit()
        db.refresh(question)

        revision_data = {
            "created_by_id": user.id,
            "question_id": question.id,
            "question_text": f"Q{i + 1}",
            "question_type": QuestionType.single_choice,
            "options": [
                {"id": 1, "key": "A", "value": "Option A"},
                {"id": 2, "key": "B", "value": "Option B"},
                {"id": 3, "key": "C", "value": "Option C"},
            ],
            "correct_answer": [2],
            "is_mandatory": True,
            "is_active": True,
        }

        revision = QuestionRevision(**revision_data)
        db.add(revision)
        db.commit()
        db.refresh(revision)
        revisions.append(revision)
    candidate_test = CandidateTest(
        admin_id=user.id,
        test_id=test.id,
        candidate_id=candidate.id,
        device="Device",
        consent=True,
        start_time="2025-02-10T10:00:00Z",
        end_time=None,
        is_submitted=True,
        question_revision_ids=[rev.id for rev in revisions],
    )
    db.add(candidate_test)
    db.commit()
    db.refresh(candidate_test)
    # Candidate answers:
    db.add_all(
        [
            # Q1:Correct ( +10)
            CandidateTestAnswer(
                candidate_test_id=candidate_test.id,
                question_revision_id=revisions[0].id,
                response=[2],
                visited=True,
                time_spent=5,
            ),
            CandidateTestAnswer(
                candidate_test_id=candidate_test.id,
                question_revision_id=revisions[1].id,
                response="",
                visited=True,
                time_spent=5,
            ),
            # Q3: Wrong (default: 0)
            CandidateTestAnswer(
                candidate_test_id=candidate_test.id,
                question_revision_id=revisions[2].id,
                response=[1],
                visited=True,
                time_spent=5,
            ),
        ]
    )
    db.commit()

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test.id}",
        params={"candidate_uuid": str(candidate.identity)},
        headers=get_user_superadmin_token,
    )

    assert response.status_code == 200
    data = response.json()

    assert data["correct_answer"] == 1
    assert data["incorrect_answer"] == 1
    assert data["mandatory_not_attempted"] == 1
    assert data["optional_not_attempted"] == 0
    assert data["marks_obtained"] == 1
    assert data["marks_maximum"] == 3


def test_result_with_Marks_level_None(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        start_instructions=random_lower_string(),
        link=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        marks_level=None,
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    candidate = Candidate(identity=uuid.uuid4())
    db.add(candidate)
    db.commit()
    db.refresh(candidate)

    revisions = []

    for i in range(3):
        question = Question(organization_id=org.id)
        db.add(question)
        db.commit()
        db.refresh(question)

        revision_data = {
            "created_by_id": user.id,
            "question_id": question.id,
            "question_text": f"Q{i + 1}",
            "question_type": QuestionType.single_choice,
            "options": [
                {"id": 1, "key": "A", "value": "Option A"},
                {"id": 2, "key": "B", "value": "Option B"},
                {"id": 3, "key": "C", "value": "Option C"},
            ],
            "correct_answer": [2],
            "is_mandatory": True,
            "is_active": True,
            "marking_scheme": None,
        }

        revision = QuestionRevision(**revision_data)
        db.add(revision)
        db.commit()
        db.refresh(revision)
        revisions.append(revision)
    candidate_test = CandidateTest(
        admin_id=user.id,
        test_id=test.id,
        candidate_id=candidate.id,
        device="Device",
        consent=True,
        start_time="2025-02-10T10:00:00Z",
        end_time=None,
        is_submitted=True,
        question_revision_ids=[rev.id for rev in revisions],
    )
    db.add(candidate_test)
    db.commit()
    db.refresh(candidate_test)

    db.add_all(
        [
            CandidateTestAnswer(
                candidate_test_id=candidate_test.id,
                question_revision_id=revisions[0].id,
                response=[2],
                visited=True,
                time_spent=5,
            ),
            CandidateTestAnswer(
                candidate_test_id=candidate_test.id,
                question_revision_id=revisions[1].id,
                response="",
                visited=True,
                time_spent=5,
            ),
            CandidateTestAnswer(
                candidate_test_id=candidate_test.id,
                question_revision_id=revisions[2].id,
                response=[1],
                visited=True,
                time_spent=5,
            ),
        ]
    )
    db.commit()

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test.id}",
        params={"candidate_uuid": str(candidate.identity)},
        headers=get_user_superadmin_token,
    )

    assert response.status_code == 200
    data = response.json()

    assert data["correct_answer"] == 1
    assert data["incorrect_answer"] == 1
    assert data["mandatory_not_attempted"] == 1
    assert data["optional_not_attempted"] == 0
    assert data["marks_obtained"] is None
    assert data["marks_maximum"] is None


def test_result_with_some_questions_marks_scheme_None(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        start_instructions=random_lower_string(),
        link=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        marks_level="question",
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    candidate = Candidate(identity=uuid.uuid4())
    db.add(candidate)
    db.commit()
    db.refresh(candidate)

    revisions = []

    for i in range(3):
        question = Question(organization_id=org.id)
        db.add(question)
        db.commit()
        db.refresh(question)

        revision_data = {
            "created_by_id": user.id,
            "question_id": question.id,
            "question_text": f"Q{i + 1}",
            "question_type": QuestionType.single_choice,
            "options": [
                {"id": 1, "key": "A", "value": "Option A"},
                {"id": 2, "key": "B", "value": "Option B"},
                {"id": 3, "key": "C", "value": "Option C"},
            ],
            "correct_answer": [2],
            "is_mandatory": True,
            "is_active": True,
            "marking_scheme": (
                None if i < 1 else {"correct": 2, "wrong": 0, "skipped": 0}
            ),
        }
        revision = QuestionRevision(**revision_data)
        db.add(revision)
        db.commit()
        db.refresh(revision)
        revisions.append(revision)
    candidate_test = CandidateTest(
        admin_id=user.id,
        test_id=test.id,
        candidate_id=candidate.id,
        device="Device",
        consent=True,
        start_time="2025-02-10T10:00:00Z",
        end_time=None,
        is_submitted=True,
        question_revision_ids=[rev.id for rev in revisions],
    )
    db.add(candidate_test)
    db.commit()
    db.refresh(candidate_test)

    db.add_all(
        [
            CandidateTestAnswer(
                candidate_test_id=candidate_test.id,
                question_revision_id=revisions[0].id,
                response=[2],
                visited=True,
                time_spent=5,
            ),
            CandidateTestAnswer(
                candidate_test_id=candidate_test.id,
                question_revision_id=revisions[1].id,
                response=[2],
                visited=True,
                time_spent=5,
            ),
            CandidateTestAnswer(
                candidate_test_id=candidate_test.id,
                question_revision_id=revisions[2].id,
                response=[2],
                visited=True,
                time_spent=5,
            ),
        ]
    )
    db.commit()

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test.id}",
        params={"candidate_uuid": str(candidate.identity)},
        headers=get_user_superadmin_token,
    )

    assert response.status_code == 200
    data = response.json()

    assert data["correct_answer"] == 3
    assert data["incorrect_answer"] == 0
    assert data["mandatory_not_attempted"] == 0
    assert data["optional_not_attempted"] == 0
    assert data["marks_obtained"] == 4
    assert data["marks_maximum"] == 4


def test_get_test_result_not_found(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    candidate = Candidate(identity=uuid.uuid4())
    db.add(candidate)
    db.commit()
    db.refresh(candidate)
    candidate_test_id = -100
    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        params={"candidate_uuid": str(candidate.identity)},
        headers=get_user_superadmin_token,
    )
    assert response.status_code == 404
    detail = response.json()["detail"]
    assert "Candidate test not found" in detail or "invalid UUID" in detail


def test_randomized_question_selection_and_result_calculation_with_mixed_answers(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)

    revisions = []

    marking_scheme = {"correct": 2, "wrong": -1, "skipped": 0}
    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        start_instructions=random_lower_string(),
        link=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        marks_level="question",
        random_questions=True,
        no_of_random_questions=6,
    )
    db.add(test)
    db.commit()
    db.refresh(test)
    for i in range(10):
        question = Question(organization_id=org.id)
        db.add(question)
        db.commit()
        db.refresh(question)

        revision_data = {
            "created_by_id": user.id,
            "question_id": question.id,
            "question_text": f"Q{i + 1}",
            "question_type": QuestionType.single_choice,
            "options": [
                {"id": 1, "key": "A", "value": "Option A"},
                {"id": 2, "key": "B", "value": "Option B"},
                {"id": 3, "key": "C", "value": "Option C"},
            ],
            "correct_answer": [2],
            "is_mandatory": True,
            "is_active": True,
            "marking_scheme": marking_scheme,
        }
        revision = QuestionRevision(**revision_data)
        db.add(revision)
        db.commit()
        db.refresh(revision)
        revisions.append(revision)

        test_question = TestQuestion(test_id=test.id, question_revision_id=revision.id)
        db.add(test_question)
        db.commit()
    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": "Test Device"}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    candidate_test_id = start_data["candidate_test_id"]
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test = db.exec(
        select(CandidateTest).where(CandidateTest.id == candidate_test_id)
    ).first()
    assert candidate_test is not None
    assigned_revision_ids = candidate_test.question_revision_ids

    responses_map = {
        assigned_revision_ids[0]: [2],
        assigned_revision_ids[1]: [1],
        assigned_revision_ids[2]: [2],
        assigned_revision_ids[3]: [3],
    }

    candidate_answers = [
        CandidateTestAnswer(
            candidate_test_id=candidate_test_id,
            question_revision_id=rev_id,
            response=responses_map.get(rev_id, []),
            visited=rev_id in responses_map,
            time_spent=5,
        )
        for rev_id in assigned_revision_ids
        if rev_id in responses_map
    ]
    db.add_all(candidate_answers)
    db.commit()

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        params={"candidate_uuid": candidate_uuid},
        headers=get_user_superadmin_token,
    )

    assert response.status_code == 200
    data = response.json()

    assert data["marks_maximum"] == 12
    assert data["correct_answer"] == 2
    assert data["incorrect_answer"] == 2
    assert data["mandatory_not_attempted"] == 2
    assert data["optional_not_attempted"] == 0
    assert data["marks_obtained"] == 2


def test_convert_to_list_with_int_response(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        start_instructions="Test is of mcq",
        link=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    candidate = Candidate(identity=uuid.uuid4())
    db.add(candidate)
    db.commit()
    db.refresh(candidate)

    question = Question(organization_id=org.id)
    db.add(question)
    db.commit()
    db.refresh(question)
    revision = QuestionRevision(
        created_by_id=user.id,
        question_id=question.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
            {"id": 3, "key": "C", "value": "Option 3"},
        ],
        correct_answer=[1, 2],
        is_mandatory=True,
        is_active=True,
    )
    db.add(revision)
    db.commit()
    db.refresh(revision)
    revision2 = QuestionRevision(
        created_by_id=user.id,
        question_id=question.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
        ],
        correct_answer=[2],
        is_mandatory=False,
        is_active=True,
    )
    db.add(revision2)
    db.commit()
    db.refresh(revision2)
    candidate_test = CandidateTest(
        admin_id=user.id,
        test_id=test.id,
        candidate_id=candidate.id,
        device="Test Device",
        consent=True,
        start_time="2025-02-10T10:00:00Z",
        end_time=None,
        is_submitted=True,
        question_revision_ids=[revision.id, revision2.id],
    )
    db.add(candidate_test)
    db.commit()
    db.refresh(candidate_test)
    candidate_test_answer = CandidateTestAnswer(
        candidate_test_id=candidate_test.id,
        question_revision_id=revision.id,
        response=[2, 3],  # Integer response
        visited=True,
        time_spent=30,
    )
    db.add(candidate_test_answer)
    db.commit()
    db.refresh(candidate_test_answer)
    candidate_test_answer = CandidateTestAnswer(
        candidate_test_id=candidate_test.id,
        question_revision_id=revision2.id,
        response="",  # Integer response
        visited=True,
        time_spent=30,
    )
    db.add(candidate_test_answer)
    db.commit()
    db.refresh(candidate_test_answer)
    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test.id}",
        params={"candidate_uuid": str(candidate.identity)},
        headers=get_user_superadmin_token,
    )
    assert response.status_code == 200
    data = response.json()

    assert data["correct_answer"] == 0  # Assuming correct answer is option B (2)
    assert data["incorrect_answer"] == 1
    assert data["mandatory_not_attempted"] == 0
    assert data["optional_not_attempted"] == 1
    assert data["marks_obtained"] == 0
    assert data["marks_maximum"] == 2


def test_submit_batch_answers_for_qr_candidate(
    client: TestClient, db: SessionDep
) -> None:
    """Test submitting multiple answers at once"""
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    # Create question with revision
    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text="What is 2+2?",
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "3"},
            {"id": 2, "key": "B", "value": "4"},
        ],
        correct_answer=[2],
    )
    db.add(question_revision)
    db.flush()
    question.last_revision_id = question_revision.id
    db.commit()
    db.refresh(question_revision)

    # Create a second question revision for testing
    second_question = Question(organization_id=org.id)
    db.add(second_question)
    db.flush()
    second_question_revision = QuestionRevision(
        question_id=second_question.id,
        created_by_id=user.id,
        question_text="Second test question",
        question_type=QuestionType.single_choice,
        options=[{"id": 1, "key": "A", "value": "1"}],
        correct_answer=[1],
    )
    db.add(second_question_revision)
    db.flush()
    second_question.last_revision_id = second_question_revision.id
    db.commit()
    db.refresh(second_question_revision)

    # Create test
    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()

    # Link questions to test
    db.add(TestQuestion(test_id=test.id, question_revision_id=question_revision.id))
    db.add(
        TestQuestion(test_id=test.id, question_revision_id=second_question_revision.id)
    )
    db.commit()

    # Start test to create candidate and candidate_test
    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": "Test Device"}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    # Prepare batch request
    batch_request = {
        "answers": [
            {
                "question_revision_id": question_revision.id,
                "response": "[4]",
                "visited": True,
                "time_spent": 30,
            },
            {
                "question_revision_id": second_question_revision.id,
                "response": "[1]",
                "visited": True,
                "time_spent": 45,
            },
        ]
    }

    # Submit batch answers
    response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answers/{candidate_test_id}",
        json=batch_request,
        params={"candidate_uuid": candidate_uuid},
    )
    assert response.status_code == 200
    data = response.json()
    assert len(data) == 2

    # Sort by question revision ID to have a deterministic order for verification
    data.sort(key=lambda x: x["question_revision_id"])

    # Verify first answer
    assert data[0]["question_revision_id"] == question_revision.id
    assert data[0]["response"] == "[4]"
    assert data[0]["visited"] is True
    assert data[0]["time_spent"] == 30

    # Verify second answer
    assert data[1]["question_revision_id"] == second_question_revision.id
    assert data[1]["response"] == "[1]"
    assert data[1]["visited"] is True
    assert data[1]["time_spent"] == 45

    # Verify answers in database
    answers = db.exec(
        select(CandidateTestAnswer)
        .where(CandidateTestAnswer.candidate_test_id == candidate_test_id)
        .order_by("question_revision_id")
    ).all()
    assert len(answers) == 2
    assert answers[0].response == "[4]"
    assert answers[1].response == "[1]"


def test_submit_batch_answers_for_unassigned_question_revision_returns_403(
    client: TestClient, db: SessionDep
) -> None:
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    assert user.id is not None
    assert org.id is not None

    assigned_revision = create_single_choice_question_revision(
        db,
        user_id=user.id,
        organization_id=org.id,
        question_text="Assigned question",
        correct_answer=1,
    )
    unassigned_revision = create_single_choice_question_revision(
        db,
        user_id=user.id,
        organization_id=org.id,
        question_text="Unassigned question",
        correct_answer=2,
    )

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    db.add(TestQuestion(test_id=test.id, question_revision_id=assigned_revision.id))
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "QR Test Device"},
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answers/{candidate_test_id}",
        json={
            "answers": [
                {
                    "question_revision_id": assigned_revision.id,
                    "response": "[1]",
                    "visited": True,
                    "time_spent": 20,
                },
                {
                    "question_revision_id": unassigned_revision.id,
                    "response": "[2]",
                    "visited": True,
                    "time_spent": 20,
                },
            ]
        },
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 403
    assert (
        response.json()["detail"]
        == "One or more question revisions are not assigned to this candidate test."
    )

    answers = db.exec(
        select(CandidateTestAnswer).where(
            CandidateTestAnswer.candidate_test_id == candidate_test_id
        )
    ).all()
    assert answers == []


def test_submit_batch_answers_enforces_question_set_attempt_limit(
    client: TestClient, db: SessionDep
) -> None:
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    assert user.id is not None
    assert org.id is not None

    revision_one = create_single_choice_question_revision(
        db,
        user_id=user.id,
        organization_id=org.id,
        question_text="Question 1",
        correct_answer=1,
    )
    revision_two = create_single_choice_question_revision(
        db,
        user_id=user.id,
        organization_id=org.id,
        question_text="Question 2",
        correct_answer=2,
    )
    revision_three = create_single_choice_question_revision(
        db,
        user_id=user.id,
        organization_id=org.id,
        question_text="Question 3",
        correct_answer=1,
    )

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    physics = QuestionSet(
        test_id=test.id,
        title="Physics",
        description="Section A",
        display_order=1,
        max_questions_allowed_to_attempt=1,
        marking_scheme={"correct": 4, "wrong": -1, "skipped": 0},
    )
    chemistry = QuestionSet(
        test_id=test.id,
        title="Chemistry",
        description="Section B",
        display_order=2,
        max_questions_allowed_to_attempt=1,
        marking_scheme={"correct": 4, "wrong": -1, "skipped": 0},
    )
    db.add(physics)
    db.add(chemistry)
    db.commit()
    db.refresh(physics)
    db.refresh(chemistry)

    db.add(
        TestQuestion(
            test_id=test.id,
            question_revision_id=revision_one.id,
            question_set_id=physics.id,
        )
    )
    db.add(
        TestQuestion(
            test_id=test.id,
            question_revision_id=revision_two.id,
            question_set_id=chemistry.id,
        )
    )
    db.add(
        TestQuestion(
            test_id=test.id,
            question_revision_id=revision_three.id,
            question_set_id=physics.id,
        )
    )
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "QR Test Device"},
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    first_response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answers/{candidate_test_id}",
        json={
            "answers": [
                {
                    "question_revision_id": revision_one.id,
                    "response": "[1]",
                    "visited": True,
                    "time_spent": 20,
                },
                {
                    "question_revision_id": revision_two.id,
                    "response": "[2]",
                    "visited": True,
                    "time_spent": 20,
                },
            ]
        },
        params={"candidate_uuid": candidate_uuid},
    )
    assert first_response.status_code == 200

    second_response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answers/{candidate_test_id}",
        json={
            "answers": [
                {
                    "question_revision_id": revision_three.id,
                    "response": "[1]",
                    "visited": True,
                    "time_spent": 20,
                }
            ]
        },
        params={"candidate_uuid": candidate_uuid},
    )

    assert second_response.status_code == 400
    assert (
        "Maximum attempt limit reached for section" in second_response.json()["detail"]
    )


def test_submit_batch_answers_for_qr_candidate_with_subjective(
    client: TestClient, db: SessionDep
) -> None:
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    question_1 = Question(organization_id=org.id)
    db.add(question_1)
    db.flush()

    qr_1 = QuestionRevision(
        question_id=question_1.id,
        created_by_id=user.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "3"},
            {"id": 2, "key": "B", "value": "4"},
        ],
        correct_answer=[2],
    )
    db.add(qr_1)
    db.flush()
    question_1.last_revision_id = qr_1.id

    question_2 = Question(organization_id=org.id)
    db.add(question_2)
    db.flush()

    qr_2 = QuestionRevision(
        question_id=question_2.id,
        created_by_id=user.id,
        question_text=random_lower_string(),
        question_type=QuestionType.subjective,
        subjective_answer_limit=50,
    )
    db.add(qr_2)
    db.flush()
    question_2.last_revision_id = qr_2.id

    db.commit()

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()

    db.add(TestQuestion(test_id=test.id, question_revision_id=qr_1.id))
    db.add(TestQuestion(test_id=test.id, question_revision_id=qr_2.id))
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Test Device"},
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    subjective_response = "Encapsulation binds data and methods"

    batch_request = {
        "answers": [
            {
                "question_revision_id": qr_1.id,
                "response": "[4]",
                "visited": True,
                "time_spent": 30,
            },
            {
                "question_revision_id": qr_2.id,
                "response": subjective_response,
                "visited": True,
                "time_spent": 45,
            },
        ]
    }

    response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answers/{candidate_test_id}",
        json=batch_request,
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 200
    data = response.json()
    assert len(data) == 2

    data.sort(key=lambda x: x["question_revision_id"])

    assert data[0]["question_revision_id"] == qr_1.id
    assert data[0]["response"] == "[4]"
    assert data[0]["visited"] is True
    assert data[0]["time_spent"] == 30

    assert data[1]["question_revision_id"] == qr_2.id
    assert data[1]["response"] == subjective_response
    assert len(data[1]["response"]) <= 50
    assert data[1]["visited"] is True
    assert data[1]["time_spent"] == 45


def test_submit_batch_answers_for_qr_candidate_subjective_exceeds_limit(
    client: TestClient, db: SessionDep
) -> None:
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    question_1 = Question(organization_id=org.id)
    db.add(question_1)
    db.flush()

    qr_1 = QuestionRevision(
        question_id=question_1.id,
        created_by_id=user.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "3"},
            {"id": 2, "key": "B", "value": "4"},
        ],
        correct_answer=[2],
    )
    db.add(qr_1)
    db.flush()
    question_1.last_revision_id = qr_1.id

    question_2 = Question(organization_id=org.id)
    db.add(question_2)
    db.flush()

    qr_2 = QuestionRevision(
        question_id=question_2.id,
        created_by_id=user.id,
        question_text=random_lower_string(),
        question_type=QuestionType.subjective,
        subjective_answer_limit=20,
    )
    db.add(qr_2)
    db.flush()
    question_2.last_revision_id = qr_2.id

    db.commit()

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()

    db.add(TestQuestion(test_id=test.id, question_revision_id=qr_1.id))
    db.add(TestQuestion(test_id=test.id, question_revision_id=qr_2.id))
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Test Device"},
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    long_subjective_response = "Encapsulation is a core OOP principle"

    batch_request = {
        "answers": [
            {
                "question_revision_id": qr_1.id,
                "response": "[2]",
                "visited": True,
                "time_spent": 30,
            },
            {
                "question_revision_id": qr_2.id,
                "response": long_subjective_response,
                "visited": True,
                "time_spent": 45,
            },
        ]
    }

    response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answers/{candidate_test_id}",
        json=batch_request,
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 400
    data = response.json()
    assert "exceeds character limit" in data["detail"]
    assert str(qr_2.subjective_answer_limit) in data["detail"]


def test_submit_batch_answers_invalid_uuid(client: TestClient, db: SessionDep) -> None:
    """Test submitting batch answers with invalid UUID"""
    user = create_random_user(db)
    test = Test(
        name=random_lower_string(), created_by_id=user.id, link=random_lower_string()
    )
    db.add(test)
    db.commit()

    # Start test to create candidate_test
    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    candidate_test_id = start_response.json()["candidate_test_id"]

    batch_request: dict[str, list[dict[str, Any]]] = {
        "answers": [
            {
                "question_revision_id": 1,
                "response": "[1]",
                "visited": True,
                "time_spent": 30,
            }
        ]
    }

    response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answers/{candidate_test_id}",
        json=batch_request,
        params={"candidate_uuid": str(uuid.uuid4())},  # Random UUID
    )
    assert response.status_code == 404
    assert response.json()["detail"] == "Candidate test not found or invalid UUID"


def test_submit_batch_answers_empty_list(client: TestClient, db: SessionDep) -> None:
    """Test submitting empty batch answers list"""
    user = create_random_user(db)
    test = Test(
        name=random_lower_string(), created_by_id=user.id, link=random_lower_string()
    )
    db.add(test)
    db.commit()

    # Start test to create candidate_test
    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    batch_request: dict[str, list[Any]] = {"answers": []}

    response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answers/{candidate_test_id}",
        json=batch_request,
        params={"candidate_uuid": candidate_uuid},
    )
    assert response.status_code == 200
    data = response.json()
    assert len(data) == 0


def test_submit_batch_answers_update_existing(
    client: TestClient, db: SessionDep
) -> None:
    """Test updating existing answers in batch"""
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text="What is 2+2?",
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "3"},
            {"id": 2, "key": "B", "value": "4"},
        ],
        correct_answer=[2],
    )
    db.add(question_revision)
    db.flush()
    question.last_revision_id = question_revision.id
    db.commit()
    db.refresh(question_revision)

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()
    db.add(TestQuestion(test_id=test.id, question_revision_id=question_revision.id))
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": "Test Device"}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    # Create initial answer
    initial_answer = CandidateTestAnswer(
        candidate_test_id=candidate_test_id,
        question_revision_id=question_revision.id,
        response="[3]",
        visited=True,
        time_spent=20,
    )
    db.add(initial_answer)
    db.commit()
    db.refresh(initial_answer)

    # Prepare batch request to update the answer
    batch_request: dict[str, list[dict[str, Any]]] = {
        "answers": [
            {
                "question_revision_id": question_revision.id,
                "response": "[4]",
                "visited": True,
                "time_spent": 30,
            }
        ]
    }

    # Submit batch answers
    response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answers/{candidate_test_id}",
        json=batch_request,
        params={"candidate_uuid": candidate_uuid},
    )
    assert response.status_code == 200
    data = response.json()
    assert len(data) == 1
    assert data[0]["response"] == "[4]"
    assert data[0]["time_spent"] == 30

    # Verify answer was updated in database
    db.refresh(initial_answer)
    assert initial_answer.response == "[4]"
    assert initial_answer.time_spent == 30


def test_candidate_timer_with_specific_dates(
    client: TestClient, db: SessionDep
) -> None:
    fake_current_time = datetime(2024, 5, 24, 11, 0, 0)  # Fixed time for testing
    with patch(
        "app.api.routes.candidate.get_current_time", return_value=fake_current_time
    ):
        candidate = Candidate(identity=uuid.uuid4())
        db.add(candidate)
        db.commit()
        db.refresh(candidate)
        user = create_random_user(db)
        org = Organization(name=random_lower_string())

        db.add(user)
        db.commit()
        db.refresh(user)
        db.add(org)
        db.commit()
        db.refresh(org)

        test = Test(
            name="Date Based Test",
            start_time=fake_current_time - timedelta(minutes=30),
            end_time=fake_current_time + timedelta(minutes=40),
            time_limit=60,  # 60 minutes time limit
            is_active=True,
            created_by_id=user.id,
        )
        db.add(test)
        db.commit()
        db.refresh(test)

        candidate_test = CandidateTest(
            admin_id=user.id,
            test_id=test.id,
            candidate_id=candidate.id,
            device="Laptop",
            consent=True,
            start_time=fake_current_time - timedelta(minutes=30),
            is_submitted=False,
        )
        db.add(candidate_test)
        db.commit()
        db.refresh(candidate_test)

        response = client.get(
            f"{settings.API_V1_STR}/candidate/time_left/{candidate_test.id}",
            params={"candidate_uuid": str(candidate.identity)},
        )

        assert response.status_code == 200
        data = response.json()
        assert "time_left" in data
        time_left = data["time_left"]
        assert isinstance(time_left, int)
        assert time_left == 1800


def test_candidate_timer_candidate_test_not_found(
    client: TestClient, db: SessionDep
) -> None:
    candidate = Candidate(identity=uuid.uuid4())
    db.add(candidate)
    db.commit()
    db.refresh(candidate)
    # Try accessing a non-existing candidate test ID (e.g., 99999)
    response = client.get(
        f"{settings.API_V1_STR}/candidate/time_left/99999",
        params={"candidate_uuid": str(candidate.identity)},
    )

    # Assert 404 response
    assert response.status_code == 404
    assert response.json()["detail"] == "Candidate test not found or invalid UUID"


def test_candidate_timer_end_time_takes_priority(
    client: TestClient, db: SessionDep
) -> None:
    fake_current_time = datetime(2024, 5, 24, 11, 0, 0)  # Fixed time for testing
    with patch(
        "app.api.routes.candidate.get_current_time", return_value=fake_current_time
    ):
        user = create_random_user(db)
        candidate = Candidate(identity=uuid.uuid4())
        db.add(candidate)
        db.commit()
        db.refresh(candidate)
        now = fake_current_time
        test = Test(
            name="End Time Priority Test",
            start_time=now - timedelta(minutes=2),
            end_time=now + timedelta(minutes=5),
            time_limit=60,
            is_active=True,
            created_by_id=user.id,
        )
        db.add(test)
        db.commit()
        db.refresh(test)
        candidate_test = CandidateTest(
            admin_id=user.id,
            test_id=test.id,
            candidate_id=candidate.id,
            created_by_id=user.id,
            start_time=now - timedelta(minutes=2),
            is_submitted=False,
            device="Laptop",
            consent=True,
        )
        db.add(candidate_test)
        db.commit()
        db.refresh(candidate_test)
        response = client.get(
            f"{settings.API_V1_STR}/candidate/time_left/{candidate_test.id}",
            params={"candidate_uuid": str(candidate.identity)},
        )
        assert response.status_code == 200
        data = response.json()
        assert "time_left" in data

        time_left = int(data["time_left"])
        assert time_left == 300


def test_candidate_timer_timelimit_and_end_time_not_set(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    fake_current_time = datetime(2024, 5, 24, 11, 0, 0)  # Fixed time for testing
    with patch(
        "app.api.routes.candidate.get_current_time", return_value=fake_current_time
    ):
        user = create_random_user(db)

        test = Test(
            name="Time Limit Test",
            description="Test without time limit",
            start_instructions="Instructions",
            link=random_lower_string(),
            created_by_id=user.id,
            is_active=True,
            time_limit=None,
        )
        db.add(test)
        db.commit()
        db.refresh(test)

        candidate = Candidate(identity=uuid.uuid4())
        db.add(candidate)
        db.commit()
        db.refresh(candidate)

        candidate_test = CandidateTest(
            admin_id=user.id,
            test_id=test.id,
            candidate_id=candidate.id,
            device="Laptop",
            consent=True,
            start_time=fake_current_time,
            end_time=None,
            is_submitted=False,
        )
        db.add(candidate_test)
        db.commit()
        db.refresh(candidate_test)

        response = client.get(
            f"{settings.API_V1_STR}/candidate/time_left/{candidate_test.id}",
            params={"candidate_uuid": str(candidate.identity)},
            headers=get_user_superadmin_token,
        )

        assert response.status_code == 200
        data = response.json()
        assert "time_left" in data

        assert data["time_left"] is None


def test_candidate_timer_with_only_time_limit(
    client: TestClient, db: SessionDep
) -> None:
    fake_current_time = datetime(2024, 5, 24, 11, 0, 0)  # Fixed time for testing
    with patch(
        "app.api.routes.candidate.get_current_time", return_value=fake_current_time
    ):
        # Create a candidate with random UUID
        candidate = Candidate(identity=uuid.uuid4())
        db.add(candidate)
        db.commit()
        db.refresh(candidate)

        # Create a user
        user = create_random_user(db)
        test = Test(
            name="Only Time Limit Test",
            time_limit=30,  # 30 minutes
            end_time=None,
            start_time=fake_current_time
            - timedelta(minutes=5),  # test started 5 minutes ago
            is_active=True,
            created_by_id=user.id,
        )
        db.add(test)
        db.commit()
        db.refresh(test)
        candidate_test = CandidateTest(
            admin_id=user.id,
            test_id=test.id,
            created_by_id=user.id,
            candidate_id=candidate.id,
            device="Laptop",
            consent=True,
            start_time=fake_current_time - timedelta(minutes=5),
            is_submitted=False,
        )
        db.add(candidate_test)
        db.commit()
        db.refresh(candidate_test)
        response = client.get(
            f"{settings.API_V1_STR}/candidate/time_left/{candidate_test.id}",
            params={"candidate_uuid": str(candidate.identity)},
        )
        assert response.status_code == 200
        data = response.json()
        assert "time_left" in data
        assert isinstance(data["time_left"], int)
        assert data["time_left"] == 1500  # 30 minutes in seconds


def test_candidate_timer_only_end_time(client: TestClient, db: SessionDep) -> None:
    fake_current_time = datetime(2024, 5, 24, 11, 0, 0)  # Fixed time for testing
    with patch(
        "app.api.routes.candidate.get_current_time", return_value=fake_current_time
    ):
        user = create_random_user(db)
        candidate = Candidate(identity=uuid.uuid4())
        db.add(candidate)
        db.commit()
        db.refresh(candidate)
        now = fake_current_time
        test = Test(
            name="End Time Priority Test",
            start_time=now - timedelta(minutes=2),
            end_time=now + timedelta(minutes=5),
            is_active=True,
            created_by_id=user.id,
        )
        db.add(test)
        db.commit()
        db.refresh(test)
        candidate_test = CandidateTest(
            admin_id=user.id,
            test_id=test.id,
            candidate_id=candidate.id,
            created_by_id=user.id,
            start_time=now - timedelta(minutes=2),
            is_submitted=False,
            device="Laptop",
            consent=True,
        )
        db.add(candidate_test)
        db.commit()
        db.refresh(candidate_test)
        response = client.get(
            f"{settings.API_V1_STR}/candidate/time_left/{candidate_test.id}",
            params={"candidate_uuid": str(candidate.identity)},
        )
        assert response.status_code == 200
        data = response.json()
        assert "time_left" in data

        time_left = int(data["time_left"])
        assert time_left == 300


def test_candidate_timer_no_start_time(client: TestClient, db: SessionDep) -> None:
    fake_current_time = datetime(2024, 5, 24, 11, 0, 0)  # Fixed time for testing
    with patch(
        "app.api.routes.candidate.get_current_time", return_value=fake_current_time
    ):
        user = create_random_user(db)
        candidate = Candidate(identity=uuid.uuid4())
        db.add(candidate)
        db.commit()
        db.refresh(candidate)
        now = fake_current_time
        test = Test(
            name="End Time Priority Test",
            end_time=now + timedelta(minutes=5),
            time_limit=3,
            is_active=True,
            created_by_id=user.id,
        )
        db.add(test)
        db.commit()
        db.refresh(test)
        candidate_test = CandidateTest(
            admin_id=user.id,
            test_id=test.id,
            candidate_id=candidate.id,
            created_by_id=user.id,
            start_time=now - timedelta(minutes=2),
            is_submitted=False,
            device="Laptop",
            consent=True,
        )
        db.add(candidate_test)
        db.commit()
        db.refresh(candidate_test)
        response = client.get(
            f"{settings.API_V1_STR}/candidate/time_left/{candidate_test.id}",
            params={"candidate_uuid": str(candidate.identity)},
        )
        assert response.status_code == 200
        data = response.json()
        assert "time_left" in data

        time_left = int(data["time_left"])
        assert time_left == 60


def test_candidate_timer_no_start_time_only_end_time(
    client: TestClient, db: SessionDep
) -> None:
    fake_current_time = datetime(2024, 5, 24, 11, 0, 0)  # Fixed time for testing
    with patch(
        "app.api.routes.candidate.get_current_time", return_value=fake_current_time
    ):
        user = create_random_user(db)
        candidate = Candidate(identity=uuid.uuid4())
        db.add(candidate)
        db.commit()
        db.refresh(candidate)
        now = fake_current_time
        test = Test(
            name="End Time Priority Test",
            end_time=now + timedelta(minutes=5),
            is_active=True,
            created_by_id=user.id,
        )
        db.add(test)
        db.commit()
        db.refresh(test)
        candidate_test = CandidateTest(
            admin_id=user.id,
            test_id=test.id,
            candidate_id=candidate.id,
            created_by_id=user.id,
            start_time=now - timedelta(minutes=2),
            is_submitted=False,
            device="Laptop",
            consent=True,
        )
        db.add(candidate_test)
        db.commit()
        db.refresh(candidate_test)
        response = client.get(
            f"{settings.API_V1_STR}/candidate/time_left/{candidate_test.id}",
            params={"candidate_uuid": str(candidate.identity)},
        )
        assert response.status_code == 200
        data = response.json()
        assert "time_left" in data

        time_left = int(data["time_left"])
        assert time_left == 300


def test_candidate_timer_pause_when_inactive_uses_active_time_spent(
    client: TestClient, db: SessionDep
) -> None:
    fake_current_time = datetime(2024, 5, 24, 11, 0, 0)
    with patch(
        "app.api.routes.candidate.get_current_time", return_value=fake_current_time
    ):
        user = create_random_user(db)
        candidate = Candidate(identity=uuid.uuid4())
        db.add(candidate)
        db.commit()
        db.refresh(candidate)

        test = Test(
            name="Paused Timer Test",
            time_limit=30,
            pause_timer_when_inactive=True,
            is_active=True,
            created_by_id=user.id,
        )
        db.add(test)
        db.commit()
        db.refresh(test)

        candidate_test = CandidateTest(
            admin_id=user.id,
            test_id=test.id,
            candidate_id=candidate.id,
            device="Laptop",
            consent=True,
            start_time=fake_current_time - timedelta(hours=2),
            is_submitted=False,
            active_time_spent_seconds=120,
            last_timer_started_at=fake_current_time - timedelta(minutes=5),
            last_heartbeat_at=fake_current_time - timedelta(minutes=5),
        )
        db.add(candidate_test)
        db.commit()
        db.refresh(candidate_test)

        response = client.get(
            f"{settings.API_V1_STR}/candidate/time_left/{candidate_test.id}",
            params={"candidate_uuid": str(candidate.identity)},
        )

        assert response.status_code == 200
        assert response.json()["time_left"] == 1680


def test_sync_timer_resume_restarts_active_window_for_pause_enabled_test(
    client: TestClient, db: SessionDep
) -> None:
    fake_current_time = datetime(2024, 5, 24, 11, 0, 0)
    with patch(
        "app.api.routes.candidate.get_current_time", return_value=fake_current_time
    ):
        user = create_random_user(db)
        candidate = Candidate(identity=uuid.uuid4())
        db.add(candidate)
        db.commit()
        db.refresh(candidate)

        test = Test(
            name="Resume Timer Test",
            time_limit=30,
            pause_timer_when_inactive=True,
            is_active=True,
            created_by_id=user.id,
        )
        db.add(test)
        db.commit()
        db.refresh(test)

        candidate_test = CandidateTest(
            admin_id=user.id,
            test_id=test.id,
            candidate_id=candidate.id,
            device="Laptop",
            consent=True,
            start_time=fake_current_time - timedelta(hours=1),
            is_submitted=False,
            active_time_spent_seconds=120,
            last_timer_started_at=fake_current_time - timedelta(minutes=5),
            last_heartbeat_at=fake_current_time - timedelta(minutes=5),
        )
        db.add(candidate_test)
        db.commit()
        db.refresh(candidate_test)

        response = client.post(
            f"{settings.API_V1_STR}/candidate/timer_sync/{candidate_test.id}",
            params={"candidate_uuid": str(candidate.identity)},
            json={"event": "resume"},
        )

        assert response.status_code == 200
        assert response.json()["time_left"] == 1680

        db.refresh(candidate_test)
        assert candidate_test.active_time_spent_seconds == 120
        assert candidate_test.last_timer_started_at == fake_current_time
        assert candidate_test.last_heartbeat_at == fake_current_time


def test_sync_timer_heartbeat_updates_active_window_for_pause_enabled_test(
    client: TestClient, db: SessionDep
) -> None:
    fake_current_time = datetime(2024, 5, 24, 11, 0, 0)
    with patch(
        "app.api.routes.candidate.get_current_time", return_value=fake_current_time
    ):
        user = create_random_user(db)
        candidate = Candidate(identity=uuid.uuid4())
        db.add(candidate)
        db.commit()
        db.refresh(candidate)

        test = Test(
            name="Heartbeat Timer Test",
            time_limit=30,
            pause_timer_when_inactive=True,
            is_active=True,
            created_by_id=user.id,
        )
        db.add(test)
        db.commit()
        db.refresh(test)

        candidate_test = CandidateTest(
            admin_id=user.id,
            test_id=test.id,
            candidate_id=candidate.id,
            device="Laptop",
            consent=True,
            start_time=fake_current_time - timedelta(minutes=20),
            is_submitted=False,
            active_time_spent_seconds=300,
            last_timer_started_at=fake_current_time - timedelta(seconds=15),
            last_heartbeat_at=fake_current_time - timedelta(seconds=15),
        )
        db.add(candidate_test)
        db.commit()
        db.refresh(candidate_test)

        response = client.post(
            f"{settings.API_V1_STR}/candidate/timer_sync/{candidate_test.id}",
            params={"candidate_uuid": str(candidate.identity)},
            json={"event": "heartbeat"},
        )

        assert response.status_code == 200
        assert response.json()["time_left"] == 1485

        db.refresh(candidate_test)
        assert candidate_test.active_time_spent_seconds == 300
        assert candidate_test.last_timer_started_at == (
            fake_current_time - timedelta(seconds=15)
        )
        assert candidate_test.last_heartbeat_at == fake_current_time


def test_sync_timer_heartbeat_starts_active_window_for_pause_enabled_test(
    client: TestClient, db: SessionDep
) -> None:
    fake_current_time = datetime(2024, 5, 24, 11, 0, 0)
    with patch(
        "app.api.routes.candidate.get_current_time", return_value=fake_current_time
    ):
        user = create_random_user(db)
        candidate = Candidate(identity=uuid.uuid4())
        db.add(candidate)
        db.commit()
        db.refresh(candidate)

        test = Test(
            name="Initial Heartbeat Timer Test",
            time_limit=30,
            pause_timer_when_inactive=True,
            is_active=True,
            created_by_id=user.id,
        )
        db.add(test)
        db.commit()
        db.refresh(test)

        candidate_test = CandidateTest(
            admin_id=user.id,
            test_id=test.id,
            candidate_id=candidate.id,
            device="Laptop",
            consent=True,
            start_time=fake_current_time - timedelta(minutes=20),
            is_submitted=False,
            active_time_spent_seconds=300,
            last_timer_started_at=None,
            last_heartbeat_at=None,
        )
        db.add(candidate_test)
        db.commit()
        db.refresh(candidate_test)

        response = client.post(
            f"{settings.API_V1_STR}/candidate/timer_sync/{candidate_test.id}",
            params={"candidate_uuid": str(candidate.identity)},
            json={"event": "heartbeat"},
        )

        assert response.status_code == 200
        assert response.json()["time_left"] == 1500

        db.refresh(candidate_test)
        assert candidate_test.active_time_spent_seconds == 300
        assert candidate_test.last_timer_started_at == fake_current_time
        assert candidate_test.last_heartbeat_at == fake_current_time


def test_sync_timer_heartbeat_with_small_delay_does_not_restart_active_window(
    client: TestClient, db: SessionDep
) -> None:
    fake_current_time = datetime(2024, 5, 24, 11, 0, 0)
    with patch(
        "app.api.routes.candidate.get_current_time", return_value=fake_current_time
    ):
        user = create_random_user(db)
        candidate = Candidate(identity=uuid.uuid4())
        db.add(candidate)
        db.commit()
        db.refresh(candidate)

        test = Test(
            name="Heartbeat Delay Timer Test",
            time_limit=30,
            pause_timer_when_inactive=True,
            is_active=True,
            created_by_id=user.id,
        )
        db.add(test)
        db.commit()
        db.refresh(test)

        candidate_test = CandidateTest(
            admin_id=user.id,
            test_id=test.id,
            candidate_id=candidate.id,
            device="Laptop",
            consent=True,
            start_time=fake_current_time - timedelta(minutes=20),
            is_submitted=False,
            active_time_spent_seconds=300,
            last_timer_started_at=fake_current_time - timedelta(seconds=16),
            last_heartbeat_at=fake_current_time - timedelta(seconds=16),
        )
        db.add(candidate_test)
        db.commit()
        db.refresh(candidate_test)

        response = client.post(
            f"{settings.API_V1_STR}/candidate/timer_sync/{candidate_test.id}",
            params={"candidate_uuid": str(candidate.identity)},
            json={"event": "heartbeat"},
        )

        assert response.status_code == 200
        assert response.json()["time_left"] == 1484

        db.refresh(candidate_test)
        assert candidate_test.active_time_spent_seconds == 300
        assert candidate_test.last_timer_started_at == (
            fake_current_time - timedelta(seconds=16)
        )
        assert candidate_test.last_heartbeat_at == fake_current_time


def test_candidate_timer_stops_at_last_heartbeat_when_stream_goes_stale(
    client: TestClient, db: SessionDep
) -> None:
    fake_current_time = datetime(2024, 5, 24, 11, 0, 0)
    with patch(
        "app.api.routes.candidate.get_current_time", return_value=fake_current_time
    ):
        user = create_random_user(db)
        candidate = Candidate(identity=uuid.uuid4())
        db.add(candidate)
        db.commit()
        db.refresh(candidate)

        test = Test(
            name="Stale Heartbeat Timer Test",
            time_limit=30,
            pause_timer_when_inactive=True,
            is_active=True,
            created_by_id=user.id,
        )
        db.add(test)
        db.commit()
        db.refresh(test)

        candidate_test = CandidateTest(
            admin_id=user.id,
            test_id=test.id,
            candidate_id=candidate.id,
            device="Laptop",
            consent=True,
            start_time=fake_current_time - timedelta(minutes=20),
            is_submitted=False,
            active_time_spent_seconds=300,
            last_timer_started_at=fake_current_time - timedelta(minutes=5),
            last_heartbeat_at=fake_current_time - timedelta(minutes=4, seconds=50),
        )
        db.add(candidate_test)
        db.commit()
        db.refresh(candidate_test)

        response = client.get(
            f"{settings.API_V1_STR}/candidate/time_left/{candidate_test.id}",
            params={"candidate_uuid": str(candidate.identity)},
        )

        assert response.status_code == 200
        assert response.json()["time_left"] == 1490


def test_sync_timer_heartbeat_restarts_after_stale_gap(
    client: TestClient, db: SessionDep
) -> None:
    fake_current_time = datetime(2024, 5, 24, 11, 0, 0)
    with patch(
        "app.api.routes.candidate.get_current_time", return_value=fake_current_time
    ):
        user = create_random_user(db)
        candidate = Candidate(identity=uuid.uuid4())
        db.add(candidate)
        db.commit()
        db.refresh(candidate)

        test = Test(
            name="Stale Heartbeat Sync Test",
            time_limit=30,
            pause_timer_when_inactive=True,
            is_active=True,
            created_by_id=user.id,
        )
        db.add(test)
        db.commit()
        db.refresh(test)

        candidate_test = CandidateTest(
            admin_id=user.id,
            test_id=test.id,
            candidate_id=candidate.id,
            device="Laptop",
            consent=True,
            start_time=fake_current_time - timedelta(minutes=20),
            is_submitted=False,
            active_time_spent_seconds=300,
            last_timer_started_at=fake_current_time - timedelta(minutes=5),
            last_heartbeat_at=fake_current_time - timedelta(minutes=4, seconds=50),
        )
        db.add(candidate_test)
        db.commit()
        db.refresh(candidate_test)

        response = client.post(
            f"{settings.API_V1_STR}/candidate/timer_sync/{candidate_test.id}",
            params={"candidate_uuid": str(candidate.identity)},
            json={"event": "heartbeat"},
        )

        assert response.status_code == 200
        assert response.json()["time_left"] == 1490

        db.refresh(candidate_test)
        assert candidate_test.active_time_spent_seconds == 310
        assert candidate_test.last_timer_started_at == fake_current_time
        assert candidate_test.last_heartbeat_at == fake_current_time


def create_timer_test_attempt(
    db: SessionDep,
    *,
    start_time: datetime,
    time_limit: int | None = 30,
    pause_timer_when_inactive: bool = True,
    is_submitted: bool = False,
    active_time_spent_seconds: int | None = None,
    last_timer_started_at: datetime | None = None,
    last_heartbeat_at: datetime | None = None,
) -> tuple[Candidate, CandidateTest]:
    user = create_random_user(db)
    candidate = Candidate(identity=uuid.uuid4())
    db.add(candidate)
    db.commit()
    db.refresh(candidate)

    test = Test(
        name="Timer Sync Test",
        time_limit=time_limit,
        pause_timer_when_inactive=pause_timer_when_inactive,
        is_active=True,
        created_by_id=user.id,
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    candidate_test = CandidateTest(
        admin_id=user.id,
        test_id=test.id,
        candidate_id=candidate.id,
        device="Laptop",
        consent=True,
        start_time=start_time,
        is_submitted=is_submitted,
        active_time_spent_seconds=active_time_spent_seconds,
        last_timer_started_at=last_timer_started_at,
        last_heartbeat_at=last_heartbeat_at,
    )
    db.add(candidate_test)
    db.commit()
    db.refresh(candidate_test)
    return candidate, candidate_test


def test_sync_timer_rejects_submitted_candidate_test(
    client: TestClient, db: SessionDep
) -> None:
    candidate, candidate_test = create_timer_test_attempt(
        db,
        start_time=datetime(2024, 5, 24, 10, 55, 0),
        is_submitted=True,
    )

    response = client.post(
        f"{settings.API_V1_STR}/candidate/timer_sync/{candidate_test.id}",
        params={"candidate_uuid": str(candidate.identity)},
        json={"event": "heartbeat"},
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "Test already submitted"


def test_sync_timer_for_pause_disabled_test_keeps_existing_timer_behavior(
    client: TestClient, db: SessionDep
) -> None:
    fake_current_time = datetime(2024, 5, 24, 11, 0, 0)
    with patch(
        "app.api.routes.candidate.get_current_time", return_value=fake_current_time
    ):
        candidate, candidate_test = create_timer_test_attempt(
            db,
            start_time=fake_current_time - timedelta(minutes=5),
            pause_timer_when_inactive=False,
        )

        response = client.post(
            f"{settings.API_V1_STR}/candidate/timer_sync/{candidate_test.id}",
            params={"candidate_uuid": str(candidate.identity)},
            json={"event": "heartbeat"},
        )

        assert response.status_code == 200
        assert response.json()["time_left"] == 1500

        db.refresh(candidate_test)
        assert candidate_test.active_time_spent_seconds is None
        assert candidate_test.last_timer_started_at is None
        assert candidate_test.last_heartbeat_at is None


def test_candidate_timer_pause_when_inactive_without_limits_has_no_time_left(
    client: TestClient, db: SessionDep
) -> None:
    fake_current_time = datetime(2024, 5, 24, 11, 0, 0)
    with patch(
        "app.api.routes.candidate.get_current_time", return_value=fake_current_time
    ):
        candidate, candidate_test = create_timer_test_attempt(
            db,
            start_time=fake_current_time - timedelta(minutes=5),
            time_limit=None,
            active_time_spent_seconds=120,
        )

        response = client.get(
            f"{settings.API_V1_STR}/candidate/time_left/{candidate_test.id}",
            params={"candidate_uuid": str(candidate.identity)},
        )

        assert response.status_code == 200
        assert response.json()["time_left"] is None


def test_sync_timer_does_not_restart_expired_pause_enabled_test(
    client: TestClient, db: SessionDep
) -> None:
    fake_current_time = datetime(2024, 5, 24, 11, 0, 0)
    with patch(
        "app.api.routes.candidate.get_current_time", return_value=fake_current_time
    ):
        candidate, candidate_test = create_timer_test_attempt(
            db,
            start_time=fake_current_time - timedelta(minutes=20),
            time_limit=5,
            active_time_spent_seconds=300,
        )

        response = client.post(
            f"{settings.API_V1_STR}/candidate/timer_sync/{candidate_test.id}",
            params={"candidate_uuid": str(candidate.identity)},
            json={"event": "resume"},
        )

        assert response.status_code == 200
        assert response.json()["time_left"] == 0

        db.refresh(candidate_test)
        assert candidate_test.active_time_spent_seconds == 300
        assert candidate_test.last_timer_started_at is None
        assert candidate_test.last_heartbeat_at is None


def test_result_not_visible(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    test = Test(
        name="Hidden Result Test",
        description=random_lower_string(),
        time_limit=50,
        marks=90,
        start_instructions="Test instructions",
        link=random_lower_string(),
        created_by_id=user.id,  # Assuming user ID 1 exists
        is_active=True,
        show_result=False,  # Result not visible
    )
    db.add(test)
    db.commit()
    db.refresh(test)
    # Create a candidate
    candidate = Candidate(identity=uuid.uuid4())
    db.add(candidate)
    db.commit()
    db.refresh(candidate)
    # Create a candidate test
    candidate_test = CandidateTest(
        admin_id=user.id,
        test_id=test.id,
        candidate_id=candidate.id,
        device="Test phone",
        consent=True,
        start_time="2025-02-10T10:00:00Z",
        end_time=None,
        is_submitted=True,
    )
    db.add(candidate_test)
    db.commit()
    db.refresh(candidate_test)

    # Create a Question first
    question = Question(organization_id=org.id)
    db.add(question)
    db.commit()
    db.refresh(question)
    new_revision_data = {
        "created_by_id": user.id,
        "question_id": question.id,
        "question_text": random_lower_string(),
        "question_type": QuestionType.single_choice,
        "options": [
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
            {"id": 3, "key": "C", "value": "Option 3"},
        ],
        "correct_answer": [2],
        "is_mandatory": True,
        "is_active": True,
    }
    revision = QuestionRevision(**new_revision_data)
    db.add(revision)
    db.commit()
    db.refresh(revision)
    new_revision_data = {
        "created_by_id": user.id,
        "question_id": question.id,
        "question_text": random_lower_string(),
        "question_type": QuestionType.single_choice,
        "options": [
            {"id": 1, "key": "A", "value": "apppe"},
            {"id": 2, "key": "B", "value": "banana"},
            {"id": 3, "key": "C", "value": "mango"},
        ],
        "correct_answer": [3],
        "is_mandatory": False,
        "is_active": True,
    }
    revision2 = QuestionRevision(**new_revision_data)
    db.add(revision2)
    db.commit()
    db.refresh(revision2)

    candidate_test_answer = CandidateTestAnswer(
        candidate_test_id=candidate_test.id,
        question_revision_id=revision.id,
        response="2",
        visited=True,
    )
    db.add(candidate_test_answer)
    db.commit()
    db.refresh(candidate_test_answer)
    candidate_test_answer = CandidateTestAnswer(
        candidate_test_id=candidate_test.id,
        question_revision_id=revision2.id,
        response=3,
        visited=True,
    )
    db.add(candidate_test_answer)
    db.commit()
    db.refresh(candidate_test_answer)
    # Call the endpoint
    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test.id}",
        headers=get_user_superadmin_token,
        params={"candidate_uuid": str(candidate.identity)},
    )
    assert response.status_code == 403
    data = response.json()
    assert data["detail"] == "Results are not visible for this test"


def test_candidate_inactive_not_listed(
    client: TestClient,
    db: SessionDep,
    get_user_candidate_token: dict[str, str],
) -> None:
    user = create_random_user(db)

    response = client.post(
        f"{settings.API_V1_STR}/candidate",
        json={"user_id": user.id, "is_active": False},
        headers=get_user_candidate_token,
    )
    data = response.json()
    assert response.status_code == 200
    assert data["is_active"] is False
    assert data["user_id"] == user.id


def test_start_test_before_start_time(client: TestClient, db: SessionDep) -> None:
    user = create_random_user(db)

    # Create a test
    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        start_time="2025-07-06T12:30:00Z",
        time_limit=60,
        marks=100,
        start_instructions="Test instructions",
        link=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {
        "test_link_uuid": test_link.uuid,
        "device_info": "Browser on MacOS Chrome",
    }
    fake_now = datetime(2025, 7, 5, 12, 0, 0)
    with patch("app.api.routes.candidate.get_current_time", return_value=fake_now):
        response = client.post(
            f"{settings.API_V1_STR}/candidate/start_test", json=payload
        )
        assert response.status_code == 400
        assert "Test has not started yet" in response.json()["detail"]


def test_candidate_test_question_ids_are_shuffled(
    client: TestClient, db: SessionDep
) -> None:
    """Test the start_test endpoint that creates anonymous candidates."""
    user = create_random_user(db)

    # Create a test
    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=70,
        marks=200,
        start_instructions="Test instructions",
        link=random_lower_string(),
        created_by_id=user.id,
        shuffle=True,
        is_active=True,
        organization_id=user.organization_id,
    )
    db.add(test)
    db.commit()
    db.refresh(test)
    question_ids = []
    for i in range(10):
        question = Question(
            created_by_id=user.id,
            organization_id=user.organization_id,
            is_active=True,
        )
        db.add(question)
        db.commit()
        db.refresh(question)
        q = QuestionRevision(
            question_text=f"Q{i}",
            created_by_id=user.id,
            question_id=question.id,
            question_type="single_choice",
            options=[{"id": 1, "key": "A", "value": "Option"}],
            correct_answer=[1],
        )
        db.add(q)
        db.commit()
        db.refresh(q)
        question_ids.append(q.id)
        tq = TestQuestion(test_id=test.id, question_revision_id=q.id)
        db.add(tq)
        db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {
        "test_link_uuid": test_link.uuid,
        "device_info": "Chrome Browser on ubuntu",
    }

    response = client.post(f"{settings.API_V1_STR}/candidate/start_test", json=payload)
    data = response.json()
    assert response.status_code == 200
    assert "candidate_uuid" in data
    assert "candidate_test_id" in data
    candidate_test = db.exec(
        select(CandidateTest).where(CandidateTest.id == data["candidate_test_id"])
    ).first()
    assert candidate_test is not None
    stored_ids = [int(qid) for qid in candidate_test.question_revision_ids if qid]

    assert len(stored_ids) == len(question_ids)
    assert set(stored_ids) == set(question_ids)
    assert stored_ids != question_ids
    get_response = client.get(
        f"{settings.API_V1_STR}/candidate/test_questions/{candidate_test.id}",
        params={"candidate_uuid": data["candidate_uuid"]},
    )
    assert get_response.status_code == 200
    test_data = get_response.json()
    returned_questions = test_data["question_revisions"]
    returned_ids = [q["id"] for q in returned_questions]

    assert returned_ids == stored_ids
    response2 = client.post(f"{settings.API_V1_STR}/candidate/start_test", json=payload)
    data2 = response2.json()
    assert response2.status_code == 200
    candidate_test_2 = db.exec(
        select(CandidateTest).where(CandidateTest.id == data2["candidate_test_id"])
    ).first()
    assert candidate_test_2 is not None
    stored_ids_2 = [int(qid) for qid in candidate_test_2.question_revision_ids if qid]
    assert len(stored_ids_2) == len(question_ids)
    assert set(stored_ids_2) == set(question_ids)
    assert stored_ids_2 != question_ids
    get_response2 = client.get(
        f"{settings.API_V1_STR}/candidate/test_questions/{candidate_test_2.id}",
        params={"candidate_uuid": data2["candidate_uuid"]},
    )
    assert get_response2.status_code == 200
    test_data2 = get_response2.json()
    returned_questions2 = test_data2["question_revisions"]
    returned_ids2 = [q["id"] for q in returned_questions2]
    assert returned_ids2 == stored_ids_2
    assert stored_ids != stored_ids_2
    assert len(stored_ids) == len(stored_ids_2)
    assert sorted(stored_ids) == sorted(stored_ids_2)


def test_candidate_test_question_ids_are_random(
    client: TestClient, db: SessionDep
) -> None:
    user = create_random_user(db)
    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=70,
        marks=150,
        start_instructions="Test instructions",
        link=random_lower_string(),
        created_by_id=user.id,
        shuffle=True,
        random_questions=True,
        no_of_random_questions=3,
        is_active=True,
        organization_id=user.organization_id,
    )
    db.add(test)
    db.commit()
    db.refresh(test)
    all_question_ids = []
    for i in range(10):
        question = Question(
            created_by_id=user.id,
            organization_id=user.organization_id,
            is_active=True,
        )
        db.add(question)
        db.commit()
        db.refresh(question)
        q = QuestionRevision(
            question_text=f"Q{i}",
            created_by_id=user.id,
            question_id=question.id,
            question_type="single_choice",
            options=[{"id": 1, "key": "A", "value": "Option"}],
            correct_answer=[1],
        )
        db.add(q)
        db.commit()
        db.refresh(q)
        all_question_ids.append(q.id)
        tq = TestQuestion(test_id=test.id, question_revision_id=q.id)
        db.add(tq)
        db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {
        "test_link_uuid": test_link.uuid,
        "device_info": "Chrome Browser on Ubuntu",
    }
    response = client.post(f"{settings.API_V1_STR}/candidate/start_test", json=payload)
    assert response.status_code == 200
    data = response.json()

    assert "candidate_uuid" in data
    assert "candidate_test_id" in data
    candidate_test = db.exec(
        select(CandidateTest).where(CandidateTest.id == data["candidate_test_id"])
    ).first()
    assert candidate_test is not None
    stored_ids = candidate_test.question_revision_ids

    assert len(stored_ids) == 3
    assert set(stored_ids).issubset(set(all_question_ids))
    get_response = client.get(
        f"{settings.API_V1_STR}/candidate/test_questions/{candidate_test.id}",
        params={"candidate_uuid": data["candidate_uuid"]},
    )
    assert get_response.status_code == 200
    test_data = get_response.json()
    returned_questions = test_data["question_revisions"]
    returned_ids = [q["id"] for q in returned_questions]

    assert returned_ids == stored_ids
    response2 = client.post(f"{settings.API_V1_STR}/candidate/start_test", json=payload)
    assert response2.status_code == 200
    data2 = response2.json()
    assert "candidate_uuid" in data2
    assert "candidate_test_id" in data2
    candidate_test_2 = db.exec(
        select(CandidateTest).where(CandidateTest.id == data2["candidate_test_id"])
    ).first()
    assert candidate_test_2 is not None
    stored_ids_2 = candidate_test_2.question_revision_ids
    assert len(stored_ids_2) == 3
    assert set(stored_ids_2).issubset(set(all_question_ids))
    get_response2 = client.get(
        f"{settings.API_V1_STR}/candidate/test_questions/{candidate_test_2.id}",
        params={"candidate_uuid": data2["candidate_uuid"]},
    )
    assert get_response2.status_code == 200
    returned_ids_2 = [q["id"] for q in get_response2.json()["question_revisions"]]
    assert returned_ids_2 == stored_ids_2
    assert stored_ids != stored_ids_2
    assert len(stored_ids) == len(stored_ids_2)


def test_candidate_test_question_ids_tag_randomize(
    client: TestClient, db: SessionDep
) -> None:
    user = create_random_user(db)
    organization = create_random_organization(db)
    tag1 = Tag(
        name=random_lower_string(),
        description=random_lower_string(),
        created_by_id=user.id,
        organization_id=organization.id,
    )
    db.add(tag1)
    db.commit()
    db.refresh(tag1)
    tag2 = Tag(
        name=random_lower_string(),
        description=random_lower_string(),
        created_by_id=user.id,
        organization_id=organization.id,
    )
    db.add(tag2)
    db.commit()
    db.refresh(tag2)

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        start_instructions="Test instructions",
        link=random_lower_string(),
        created_by_id=user.id,
        shuffle=True,
        random_tag_count=[
            {"tag_id": tag1.id, "count": 2},
            {"tag_id": tag2.id, "count": 2},
        ],
        is_active=True,
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    all_question_ids = []
    questions_tags = [(tag1.id, 2), (tag2.id, 2)]
    for tag_id, count in questions_tags:
        for i in range(count):
            question = Question(
                created_by_id=user.id,
                organization_id=user.organization_id,
                is_active=True,
            )
            db.add(question)
            db.commit()
            db.refresh(question)

            qrev = QuestionRevision(
                question_text=f"Q_{tag_id}_{i}",
                created_by_id=user.id,
                question_id=question.id,
                question_type="single_choice",
                options=[{"id": 1, "key": "A", "value": "Option"}],
                correct_answer=[1],
            )
            db.add(qrev)
            db.commit()
            db.refresh(qrev)
            all_question_ids.append(qrev.id)

            tq = TestQuestion(test_id=test.id, question_revision_id=qrev.id)
            db.add(tq)

            qt = QuestionTag(question_id=question.id, tag_id=tag_id)
            db.add(qt)

    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": "Chrome"}
    response = client.post(f"{settings.API_V1_STR}/candidate/start_test", json=payload)
    assert response.status_code == 200
    data = response.json()

    candidate_test = db.exec(
        select(CandidateTest).where(CandidateTest.id == data["candidate_test_id"])
    ).first()
    assert candidate_test is not None
    stored_ids = candidate_test.question_revision_ids
    assert len(stored_ids) == 4
    assert set(stored_ids).issubset(set(all_question_ids))


def test_start_test_skips_inactive_questions(
    client: TestClient, db: SessionDep
) -> None:
    user = create_random_user(db)
    organization = create_random_organization(db)

    tag = Tag(
        name=random_lower_string(),
        description=random_lower_string(),
        created_by_id=user.id,
        organization_id=organization.id,
    )
    db.add(tag)
    db.commit()
    db.refresh(tag)

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        link=random_lower_string(),
        created_by_id=user.id,
        shuffle=True,
        random_tag_count=[{"tag_id": tag.id, "count": 2}],
        is_active=True,
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    for i in range(2):
        question = Question(
            created_by_id=user.id,
            organization_id=user.organization_id,
            is_active=False,
        )
        db.add(question)
        db.commit()
        db.refresh(question)

        qrev = QuestionRevision(
            question_text=f"Inactive Q_{i}",
            created_by_id=user.id,
            question_id=question.id,
            question_type="single_choice",
            options=[{"id": 1, "key": "A", "value": "Option"}],
            correct_answer=[1],
        )
        db.add(qrev)
        db.commit()
        db.refresh(qrev)
        question.last_revision_id = qrev.id
        db.commit()
        db.refresh(question)

        qt = QuestionTag(question_id=question.id, tag_id=tag.id)
        db.add(qt)

    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": "Chrome"}
    response = client.post(f"{settings.API_V1_STR}/candidate/start_test", json=payload)
    assert response.status_code == 200
    data = response.json()

    candidate_test = db.exec(
        select(CandidateTest).where(CandidateTest.id == data["candidate_test_id"])
    ).first()
    assert candidate_test is not None
    stored_ids = candidate_test.question_revision_ids
    assert stored_ids == [] or len(stored_ids) == 0


def test_candidate_test_question_ids_tag_randomize_max_count_two_candidates(
    client: TestClient, db: SessionDep
) -> None:
    user = create_random_user(db)
    organization = create_random_organization(db)
    tag_a = Tag(
        name=random_lower_string(),
        description=random_lower_string(),
        created_by_id=user.id,
        organization_id=organization.id,
    )
    tag_b = Tag(
        name=random_lower_string(),
        description=random_lower_string(),
        created_by_id=user.id,
        organization_id=organization.id,
    )
    db.add_all([tag_a, tag_b])
    db.commit()
    db.refresh(tag_a)
    db.refresh(tag_b)
    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        start_instructions="Test instructions",
        link=random_lower_string(),
        created_by_id=user.id,
        shuffle=True,
        random_tag_count=[
            {"tag_id": tag_a.id, "count": 6},
            {"tag_id": tag_b.id, "count": 3},
        ],
        is_active=True,
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    all_qr_ids = []
    for i in range(5):
        question = Question(
            created_by_id=user.id,
            organization_id=organization.id,
            is_active=True,
        )
        db.add(question)
        db.commit()
        db.refresh(question)
        qrev = QuestionRevision(
            question_text=f"Q_tagA_{i}",
            created_by_id=user.id,
            question_id=question.id,
            question_type="single_choice",
            options=[{"id": 1, "key": "A", "value": "Option"}],
            correct_answer=[1],
        )
        db.add(qrev)
        db.commit()
        db.refresh(qrev)
        all_qr_ids.append(qrev.id)
        question.last_revision_id = qrev.id
        db.commit()

        db.add(QuestionTag(question_id=question.id, tag_id=tag_a.id))

    for i in range(10):
        question = Question(
            created_by_id=user.id,
            organization_id=organization.id,
            is_active=True,
        )
        db.add(question)
        db.commit()
        db.refresh(question)

        qrev = QuestionRevision(
            question_text=f"Q_tagB_{i}",
            created_by_id=user.id,
            question_id=question.id,
            question_type="single_choice",
            options=[{"id": 1, "key": "A", "value": "Option"}],
            correct_answer=[1],
        )
        db.add(qrev)
        db.commit()
        db.refresh(qrev)
        all_qr_ids.append(qrev.id)
        question.last_revision_id = qrev.id
        db.commit()

        db.add(QuestionTag(question_id=question.id, tag_id=tag_b.id))

    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": "Chrome"}
    response_1 = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    assert response_1.status_code == 200
    data_1 = response_1.json()
    candidate_test_1 = db.exec(
        select(CandidateTest).where(CandidateTest.id == data_1["candidate_test_id"])
    ).first()
    assert candidate_test_1 is not None
    stored_ids_1 = candidate_test_1.question_revision_ids
    response_2 = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    assert response_2.status_code == 200
    data_2 = response_2.json()
    candidate_test_2 = db.exec(
        select(CandidateTest).where(CandidateTest.id == data_2["candidate_test_id"])
    ).first()
    assert candidate_test_2 is not None
    stored_ids_2 = candidate_test_2.question_revision_ids
    assert set(stored_ids_1).issubset(set(all_qr_ids))
    assert set(stored_ids_2).issubset(set(all_qr_ids))
    assert len(stored_ids_1) == 8
    assert len(stored_ids_2) == 8
    assert len(stored_ids_1) == len(set(stored_ids_1))
    assert len(stored_ids_2) == len(set(stored_ids_2))
    assert stored_ids_1 != stored_ids_2


def test_candidate_tag_random_count_update(
    client: TestClient,
    db: SessionDep,
    get_user_superadmin_token: dict[str, str],
) -> None:
    user = create_random_user(db)
    organization = create_random_organization(db)

    tag = Tag(
        name=random_lower_string(),
        description=random_lower_string(),
        created_by_id=user.id,
        organization_id=organization.id,
    )
    db.add(tag)
    db.commit()
    db.refresh(tag)

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        link=random_lower_string(),
        created_by_id=user.id,
        shuffle=True,
        random_tag_count=[{"tag_id": tag.id, "count": 2}],
        is_active=True,
        locale="en-US",
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    all_qr_ids = []
    for i in range(10):
        question = Question(
            created_by_id=user.id,
            organization_id=organization.id,
            is_active=True,
        )
        db.add(question)
        db.commit()
        db.refresh(question)

        qrev = QuestionRevision(
            question_text=f"Q_{i}",
            created_by_id=user.id,
            question_id=question.id,
            question_type="single_choice",
            options=[{"id": 1, "key": "A", "value": "Option"}],
            correct_answer=[1],
        )
        db.add(qrev)
        db.commit()
        db.refresh(qrev)
        all_qr_ids.append(qrev.id)

        question.last_revision_id = qrev.id
        db.commit()

        db.add(QuestionTag(question_id=question.id, tag_id=tag.id))

    db.commit()

    payload = {
        "name": random_lower_string(),
        "description": random_lower_string(),
        "time_limit": 120,
        "marks": 100,
        "shuffle": True,
        "random_tag_count": [{"tag_id": tag.id, "count": 4}],
        "locale": "en-US",
    }

    response = client.put(
        f"{settings.API_V1_STR}/test/{test.id}",
        json=payload,
        headers=get_user_superadmin_token,
    )

    data = response.json()
    assert response.status_code == 200

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": "Chrome"}
    response = client.post(f"{settings.API_V1_STR}/candidate/start_test", json=payload)
    assert response.status_code == 200
    data = response.json()

    candidate_test = db.exec(
        select(CandidateTest).where(CandidateTest.id == data["candidate_test_id"])
    ).first()
    assert candidate_test is not None

    stored_ids = candidate_test.question_revision_ids
    assert set(stored_ids).issubset(set(all_qr_ids))
    assert len(stored_ids) == 4
    assert len(stored_ids) == len(set(stored_ids))


def test_candidate_question_ids_random_and_tag_combined_two_candidates(
    client: TestClient, db: SessionDep
) -> None:
    user = create_random_user(db)
    organization = create_random_organization(db)

    tag_a = Tag(
        name=random_lower_string(),
        description=random_lower_string(),
        created_by_id=user.id,
        organization_id=organization.id,
    )
    tag_b = Tag(
        name=random_lower_string(),
        description=random_lower_string(),
        created_by_id=user.id,
        organization_id=organization.id,
    )
    db.add_all([tag_a, tag_b])
    db.commit()
    db.refresh(tag_a)
    db.refresh(tag_b)

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        link=random_lower_string(),
        created_by_id=user.id,
        shuffle=True,
        random_tag_count=[
            {"tag_id": tag_a.id, "count": 6},
            {"tag_id": tag_b.id, "count": 3},
        ],
        no_of_random_questions=2,
        random_questions=True,
        is_active=True,
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    all_qr_ids = []

    for i in range(5):
        question = Question(
            created_by_id=user.id,
            organization_id=organization.id,
            is_active=True,
        )
        db.add(question)
        db.commit()
        db.refresh(question)

        qrev = QuestionRevision(
            question_text=f"Q_tagA_{i}",
            created_by_id=user.id,
            question_id=question.id,
            question_type="single_choice",
            options=[{"id": 1, "key": "A", "value": "Option"}],
            correct_answer=[1],
        )
        db.add(qrev)
        db.commit()
        db.refresh(qrev)
        all_qr_ids.append(qrev.id)
        question.last_revision_id = qrev.id
        db.commit()

        db.add(QuestionTag(question_id=question.id, tag_id=tag_a.id))

    for i in range(10):
        question = Question(
            created_by_id=user.id,
            organization_id=organization.id,
            is_active=True,
        )
        db.add(question)
        db.commit()
        db.refresh(question)

        qrev = QuestionRevision(
            question_text=f"Q_tagB_{i}",
            created_by_id=user.id,
            question_id=question.id,
            question_type="single_choice",
            options=[{"id": 1, "key": "A", "value": "Option"}],
            correct_answer=[1],
        )
        db.add(qrev)
        db.commit()
        db.refresh(qrev)
        all_qr_ids.append(qrev.id)
        question.last_revision_id = qrev.id
        db.commit()

        db.add(QuestionTag(question_id=question.id, tag_id=tag_b.id))

    for i in range(4):
        question = Question(
            created_by_id=user.id,
            organization_id=organization.id,
            is_active=True,
        )
        db.add(question)
        db.commit()
        db.refresh(question)

        qrev = QuestionRevision(
            question_text=f"Q_extra_{i}",
            created_by_id=user.id,
            question_id=question.id,
            question_type="single_choice",
            options=[{"id": 1, "key": "A", "value": "Option"}],
            correct_answer=[1],
        )
        db.add(qrev)
        db.commit()
        db.refresh(qrev)
        all_qr_ids.append(qrev.id)

        db.add(TestQuestion(test_id=test.id, question_revision_id=qrev.id))

    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": "Chrome"}

    # Candidate 1
    response_1 = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    assert response_1.status_code == 200
    data_1 = response_1.json()
    candidate_test_1 = db.exec(
        select(CandidateTest).where(CandidateTest.id == data_1["candidate_test_id"])
    ).first()
    assert candidate_test_1 is not None
    stored_ids_1 = candidate_test_1.question_revision_ids

    # Candidate 2
    response_2 = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    assert response_2.status_code == 200
    data_2 = response_2.json()
    candidate_test_2 = db.exec(
        select(CandidateTest).where(CandidateTest.id == data_2["candidate_test_id"])
    ).first()
    assert candidate_test_2 is not None
    stored_ids_2 = candidate_test_2.question_revision_ids

    assert set(stored_ids_1).issubset(set(all_qr_ids))
    assert set(stored_ids_2).issubset(set(all_qr_ids))
    assert len(stored_ids_1) == 10
    assert len(stored_ids_2) == 10
    assert len(stored_ids_1) == len(set(stored_ids_1))
    assert len(stored_ids_2) == len(set(stored_ids_2))
    assert stored_ids_1 != stored_ids_2


def test_candidate_question_ids_random_tag_with_all_test_questions(
    client: TestClient, db: SessionDep
) -> None:
    user = create_random_user(db)
    organization = create_random_organization(db)

    tag_a = Tag(
        name=random_lower_string(),
        description=random_lower_string(),
        created_by_id=user.id,
        organization_id=organization.id,
    )
    tag_b = Tag(
        name=random_lower_string(),
        description=random_lower_string(),
        created_by_id=user.id,
        organization_id=organization.id,
    )
    db.add_all([tag_a, tag_b])
    db.commit()
    db.refresh(tag_a)
    db.refresh(tag_b)

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        link=random_lower_string(),
        created_by_id=user.id,
        shuffle=True,
        random_tag_count=[
            {"tag_id": tag_b.id, "count": 3},
        ],
        is_active=True,
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    all_qr_ids = []

    for i in range(5):
        question = Question(
            created_by_id=user.id,
            organization_id=organization.id,
            is_active=True,
        )
        db.add(question)
        db.commit()
        db.refresh(question)

        qrev = QuestionRevision(
            question_text=f"Q_tagA_{i}",
            created_by_id=user.id,
            question_id=question.id,
            question_type="single_choice",
            options=[{"id": 1, "key": "A", "value": "Option"}],
            correct_answer=[1],
        )
        db.add(qrev)
        db.commit()
        db.refresh(qrev)
        all_qr_ids.append(qrev.id)
        question.last_revision_id = qrev.id
        db.commit()

        db.add(QuestionTag(question_id=question.id, tag_id=tag_a.id))

    for i in range(10):
        question = Question(
            created_by_id=user.id,
            organization_id=organization.id,
            is_active=True,
        )
        db.add(question)
        db.commit()
        db.refresh(question)

        qrev = QuestionRevision(
            question_text=f"Q_tagB_{i}",
            created_by_id=user.id,
            question_id=question.id,
            question_type="single_choice",
            options=[{"id": 1, "key": "A", "value": "Option"}],
            correct_answer=[1],
        )
        db.add(qrev)
        db.commit()
        db.refresh(qrev)
        all_qr_ids.append(qrev.id)
        question.last_revision_id = qrev.id
        db.commit()

        db.add(QuestionTag(question_id=question.id, tag_id=tag_b.id))

    for i in range(4):
        question = Question(
            created_by_id=user.id,
            organization_id=organization.id,
            is_active=True,
        )
        db.add(question)
        db.commit()
        db.refresh(question)

        qrev = QuestionRevision(
            question_text=f"Q_extra_{i}",
            created_by_id=user.id,
            question_id=question.id,
            question_type="single_choice",
            options=[{"id": 1, "key": "A", "value": "Option"}],
            correct_answer=[1],
        )
        db.add(qrev)
        db.commit()
        db.refresh(qrev)
        all_qr_ids.append(qrev.id)

        db.add(TestQuestion(test_id=test.id, question_revision_id=qrev.id))

    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": "Chrome"}

    # Candidate 1
    response_1 = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    assert response_1.status_code == 200
    data_1 = response_1.json()
    candidate_test_1 = db.exec(
        select(CandidateTest).where(CandidateTest.id == data_1["candidate_test_id"])
    ).first()
    assert candidate_test_1 is not None
    stored_ids_1 = candidate_test_1.question_revision_ids

    # Candidate 2
    response_2 = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    assert response_2.status_code == 200
    data_2 = response_2.json()
    candidate_test_2 = db.exec(
        select(CandidateTest).where(CandidateTest.id == data_2["candidate_test_id"])
    ).first()
    assert candidate_test_2 is not None
    stored_ids_2 = candidate_test_2.question_revision_ids

    assert set(stored_ids_1).issubset(set(all_qr_ids))
    assert set(stored_ids_2).issubset(set(all_qr_ids))
    assert len(stored_ids_1) == 7
    assert len(stored_ids_2) == 7
    assert len(stored_ids_1) == len(set(stored_ids_1))
    assert len(stored_ids_2) == len(set(stored_ids_2))
    assert stored_ids_1 != stored_ids_2


def test_candidate_test_question_ids_tag_randomize_with_dual_tag(
    client: TestClient, db: SessionDep
) -> None:
    user = create_random_user(db)
    organization = create_random_organization(db)

    tag1 = Tag(
        name=random_lower_string(),
        description=random_lower_string(),
        created_by_id=user.id,
        organization_id=organization.id,
    )
    tag2 = Tag(
        name=random_lower_string(),
        description=random_lower_string(),
        created_by_id=user.id,
        organization_id=organization.id,
    )
    db.add_all([tag1, tag2])
    db.commit()
    db.refresh(tag1)
    db.refresh(tag2)

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        link=random_lower_string(),
        created_by_id=user.id,
        shuffle=True,
        random_tag_count=[
            {"tag_id": tag1.id, "count": 2},
            {"tag_id": tag2.id, "count": 2},
        ],
        is_active=True,
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    all_qr_ids = []

    question_a = Question(
        created_by_id=user.id,
        organization_id=organization.id,
        is_active=True,
    )
    db.add(question_a)
    db.commit()
    db.refresh(question_a)

    qrev_a = QuestionRevision(
        question_text=random_lower_string(),
        created_by_id=user.id,
        question_id=question_a.id,
        question_type="single_choice",
        options=[{"id": 1, "key": "A", "value": "Option"}],
        correct_answer=[1],
    )
    db.add(qrev_a)
    db.commit()
    db.refresh(qrev_a)
    all_qr_ids.append(qrev_a.id)

    db.add(TestQuestion(test_id=test.id, question_revision_id=qrev_a.id))
    db.add(QuestionTag(question_id=question_a.id, tag_id=tag1.id))

    question_dual = Question(
        created_by_id=user.id,
        organization_id=organization.id,
        is_active=True,
    )
    db.add(question_dual)
    db.commit()
    db.refresh(question_dual)

    qrev_dual = QuestionRevision(
        question_text=random_lower_string(),
        created_by_id=user.id,
        question_id=question_dual.id,
        question_type="single_choice",
        options=[{"id": 1, "key": "A", "value": "Option"}],
        correct_answer=[1],
    )
    db.add(qrev_dual)
    db.commit()
    db.refresh(qrev_dual)
    all_qr_ids.append(qrev_dual.id)

    db.add(TestQuestion(test_id=test.id, question_revision_id=qrev_dual.id))
    db.add_all(
        [
            QuestionTag(question_id=question_dual.id, tag_id=tag1.id),
            QuestionTag(question_id=question_dual.id, tag_id=tag2.id),
        ]
    )

    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": "Chrome"}
    response = client.post(f"{settings.API_V1_STR}/candidate/start_test", json=payload)
    assert response.status_code == 200
    data = response.json()

    candidate_test = db.exec(
        select(CandidateTest).where(CandidateTest.id == data["candidate_test_id"])
    ).first()
    assert candidate_test is not None

    stored_ids = candidate_test.question_revision_ids
    assert set(stored_ids).issubset(set(all_qr_ids))
    assert len(stored_ids) == 2
    assert len(stored_ids) == len(set(stored_ids))


def test_random_questions_by_tag_skipping_selected_questions(
    client: TestClient, db: SessionDep
) -> None:
    user = create_random_user(db)
    organization = create_random_organization(db)

    tag1 = Tag(
        name=random_lower_string(),
        description=random_lower_string(),
        created_by_id=user.id,
        organization_id=organization.id,
    )
    tag2 = Tag(
        name=random_lower_string(),
        description=random_lower_string(),
        created_by_id=user.id,
        organization_id=organization.id,
    )
    db.add_all([tag1, tag2])
    db.commit()
    db.refresh(tag1)
    db.refresh(tag2)

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        link=random_lower_string(),
        created_by_id=user.id,
        random_tag_count=[
            {"tag_id": tag1.id, "count": 3},
            {"tag_id": tag2.id, "count": 3},
        ],
        is_active=True,
        organization_id=organization.id,
    )

    db.add(test)
    db.commit()
    db.refresh(test)

    for i in range(3):
        question = Question(
            created_by_id=user.id,
            organization_id=organization.id,
            is_active=True,
        )
        db.add(question)
        db.commit()
        db.refresh(question)

        qrev = QuestionRevision(
            question_text=f"Q_tag1_tag2_index_{i}",
            created_by_id=user.id,
            question_id=question.id,
            question_type="single_choice",
            options=[{"id": 1, "key": "A", "value": "Option"}],
            correct_answer=[1],
        )
        db.add(qrev)
        db.commit()
        db.refresh(qrev)

        db.add(QuestionTag(question_id=question.id, tag_id=tag1.id))
        db.add(QuestionTag(question_id=question.id, tag_id=tag2.id))
        question.last_revision_id = qrev.id
        db.commit()
        db.refresh(question)

    db.commit()

    question_revision_tag2_only = []
    for i in range(3):
        question = Question(
            created_by_id=user.id,
            organization_id=organization.id,
            is_active=True,
        )
        db.add(question)
        db.commit()
        db.refresh(question)

        qrev = QuestionRevision(
            question_text=f"Q_tag2_only_index_{i}",
            created_by_id=user.id,
            question_id=question.id,
            question_type="single_choice",
            options=[{"id": 1, "key": "A", "value": "Option"}],
            correct_answer=[1],
        )
        db.add(qrev)
        db.commit()
        db.refresh(qrev)
        question.last_revision_id = qrev.id
        question_revision_tag2_only.append(qrev.id)
        db.add(QuestionTag(question_id=question.id, tag_id=tag2.id))
        db.commit()
        db.refresh(question)

    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": "Chrome"}
    response = client.post(f"{settings.API_V1_STR}/candidate/start_test", json=payload)
    assert response.status_code == 200
    data = response.json()

    candidate_test_id = data["candidate_test_id"]
    candidate_uuid = data["candidate_uuid"]

    get_response = client.get(
        f"{settings.API_V1_STR}/candidate/test_questions/{candidate_test_id}",
        params={"candidate_uuid": candidate_uuid},
    )
    assert get_response.status_code == 200
    returned_data = get_response.json()
    assert len(returned_data["question_revisions"]) == 6

    # Extract the question revisions returned from the API
    question_revisions = returned_data["question_revisions"]
    question_revision_ids = [qr["id"] for qr in question_revisions]

    # Verify that all question_revision_tag2_only IDs are in the returned data
    for qr_id in question_revision_tag2_only:
        assert qr_id in question_revision_ids, (
            f"Question revision {qr_id} not found in returned data"
        )


def test_candidate_test_question_ids_in_order(
    client: TestClient, db: SessionDep, get_user_stateadmin_token: dict[str, str]
) -> None:
    user = get_current_user_data(client, get_user_stateadmin_token)

    inserted_question_ids = []
    for i in range(5):
        question = Question(
            created_by_id=user["id"],
            organization_id=user["organization_id"],
            is_active=True,
        )
        db.add(question)
        db.commit()
        db.refresh(question)

        revision = QuestionRevision(
            question_text=f"Q{i}",
            created_by_id=user["id"],
            question_id=question.id,
            question_type="single_choice",
            options=[{"id": 1, "key": "A", "value": "Option A"}],
            correct_answer=[1],
        )
        db.add(revision)
        db.commit()
        db.refresh(revision)

        inserted_question_ids.append(revision.id)

    test_payload = {
        "name": random_lower_string(),
        "description": "Should return questions in the same order",
        "time_limit": 60,
        "marks": 100,
        "start_instructions": random_lower_string(),
        "link": random_lower_string(),
        "shuffle": False,
        "random_questions": False,
        "is_active": True,
        "question_revision_ids": inserted_question_ids,
    }

    test_response = client.post(
        f"{settings.API_V1_STR}/test",
        json=test_payload,
        headers=get_user_stateadmin_token,
    )
    assert test_response.status_code == 200
    test_data = test_response.json()
    assert test_data["id"] is not None
    test_data_link = get_test_link(
        db, test_id=test_data["id"], admin_id=test_data["created_by_id"]
    )
    payload = {"test_link_uuid": test_data_link.uuid, "device_info": "Test Device"}
    response = client.post(f"{settings.API_V1_STR}/candidate/start_test", json=payload)
    assert response.status_code == 200
    data = response.json()

    candidate_test_id = data["candidate_test_id"]
    candidate_uuid = data["candidate_uuid"]

    get_response = client.get(
        f"{settings.API_V1_STR}/candidate/test_questions/{candidate_test_id}",
        params={"candidate_uuid": candidate_uuid},
    )
    assert get_response.status_code == 200
    returned_data = get_response.json()
    returned_questions = returned_data["question_revisions"]
    returned_ids = [q["id"] for q in returned_questions]
    assert returned_ids == inserted_question_ids
    response2 = client.post(f"{settings.API_V1_STR}/candidate/start_test", json=payload)
    assert response2.status_code == 200
    data2 = response2.json()
    candidate_test_id_2 = data2["candidate_test_id"]
    candidate_uuid_2 = data2["candidate_uuid"]

    get_response_2 = client.get(
        f"{settings.API_V1_STR}/candidate/test_questions/{candidate_test_id_2}",
        params={"candidate_uuid": candidate_uuid_2},
    )
    assert get_response_2.status_code == 200
    returned_ids_2 = [q["id"] for q in get_response_2.json()["question_revisions"]]
    assert returned_ids_2 == inserted_question_ids
    assert returned_ids == returned_ids_2


def test_get_test_result_with_random_question_true(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        random_questions=True,
        show_result=True,
        no_of_random_questions=6,
        start_instructions="Test instructions",
        link=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        organization_id=org.id,
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    candidate = Candidate(identity=uuid.uuid4())
    db.add(candidate)
    db.commit()
    db.refresh(candidate)

    all_question_ids = []
    for i in range(10):
        question = Question(
            created_by_id=user.id,
            organization_id=user.organization_id,
            is_active=True,
        )
        db.add(question)
        db.commit()
        db.refresh(question)
        q = QuestionRevision(
            question_text=f"Q{i}",
            created_by_id=user.id,
            question_id=question.id,
            question_type="single_choice",
            options=[{"id": 1, "key": "A", "value": "Option"}],
            correct_answer=[1],
        )
        db.add(q)
        db.commit()
        db.refresh(q)
        all_question_ids.append(q.id)
        tq = TestQuestion(test_id=test.id, question_revision_id=q.id)
        db.add(tq)
        db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {
        "test_link_uuid": test_link.uuid,
        "device_info": "Chrome Browser on Ubuntu",
    }
    response = client.post(f"{settings.API_V1_STR}/candidate/start_test", json=payload)
    assert response.status_code == 200
    data = response.json()

    assert "candidate_uuid" in data
    assert "candidate_test_id" in data

    candidate_test_id = data["candidate_test_id"]
    candidate_uuid = data["candidate_uuid"]

    candidate_test = db.get(CandidateTest, candidate_test_id)
    assert candidate_test is not None
    candidate_test.is_submitted = True
    db.add(candidate_test)
    db.commit()
    selected_ids = candidate_test.question_revision_ids
    assert len(selected_ids) == 6
    for i, qid in enumerate(selected_ids):
        if i == 2:
            answer = CandidateTestAnswer(
                candidate_test_id=candidate_test_id,
                question_revision_id=qid,
                response="",
                visited=True,
                time_spent=10,
            )
        else:
            answer_value = [1] if i % 2 == 0 else [2]
            answer = CandidateTestAnswer(
                candidate_test_id=candidate_test_id,
                question_revision_id=qid,
                response=answer_value,
                visited=True,
                time_spent=30,
            )
        db.add(answer)
    db.commit()
    result_response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        headers=get_user_superadmin_token,
        params={"candidate_uuid": candidate_uuid},
    )
    assert result_response.status_code == 200
    data = result_response.json()
    assert data["correct_answer"] == 2
    assert data["incorrect_answer"] == 3
    assert data["mandatory_not_attempted"] == 1
    assert data["optional_not_attempted"] == 0


def test_submit_answer_for_single_choice_with_multiple_options_should_fail(
    client: TestClient, db: SessionDep
) -> None:
    user = create_random_user(db)

    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "5"},
            {"id": 2, "key": "B", "value": "6"},
            {"id": 3, "key": "C", "value": "7"},
        ],
        correct_answer=[1],
    )
    db.add(question_revision)
    db.flush()

    question.last_revision_id = question_revision.id
    db.commit()
    db.refresh(question_revision)

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()

    test_question = TestQuestion(
        test_id=test.id, question_revision_id=question_revision.id
    )
    db.add(test_question)
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": "QR Test Device"}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    answer_payload = {
        "question_revision_id": question_revision.id,
        "response": "[1,2]",
        "visited": True,
        "time_spent": 30,
    }

    response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json=answer_payload,
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 400
    data = response.json()
    assert "detail" in data
    assert (
        data["detail"]
        == "Invalid Response Format. Kindly submit _Single-choice question_ as list of length 1 (e.g., [1])"
    )


def test_submit_answer_for_multi_choice_with_valid_response_should_pass(
    client: TestClient, db: SessionDep
) -> None:
    user = create_random_user(db)

    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text=random_lower_string(),
        question_type=QuestionType.multi_choice,
        options=[
            {"id": 1, "key": "A", "value": "5"},
            {"id": 2, "key": "B", "value": "6"},
            {"id": 3, "key": "C", "value": "7"},
        ],
        correct_answer=[1, 2],
    )
    db.add(question_revision)
    db.flush()

    question.last_revision_id = question_revision.id
    db.commit()
    db.refresh(question_revision)
    assert question_revision.question_type == QuestionType.multi_choice

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()

    test_question = TestQuestion(
        test_id=test.id, question_revision_id=question_revision.id
    )
    db.add(test_question)
    db.commit()
    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": "QR Test Device"}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]
    answer_payload = {
        "question_revision_id": question_revision.id,
        "response": "[1]",
        "visited": True,
        "time_spent": 30,
    }

    response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json=answer_payload,
        params={"candidate_uuid": candidate_uuid},
    )
    assert response.status_code == 200


def test_submit_answer_for_multi_choice_with_invalid_response_should_fail(
    client: TestClient, db: SessionDep
) -> None:
    user = create_random_user(db)

    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text=random_lower_string(),
        question_type=QuestionType.multi_choice,
        options=[
            {"id": 1, "key": "A", "value": "5"},
            {"id": 2, "key": "B", "value": "6"},
            {"id": 3, "key": "C", "value": "7"},
        ],
        correct_answer=[1, 2],
    )
    db.add(question_revision)
    db.flush()

    question.last_revision_id = question_revision.id
    db.commit()
    db.refresh(question_revision)

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()

    test_question = TestQuestion(
        test_id=test.id, question_revision_id=question_revision.id
    )
    db.add(test_question)
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": "QR Test Device"}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    answer_payload = {
        "question_revision_id": question_revision.id,
        "response": "[]",
        "visited": True,
        "time_spent": 30,
    }

    response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json=answer_payload,
        params={"candidate_uuid": candidate_uuid},
    )
    assert response.status_code == 400
    data = response.json()
    assert "detail" in data
    assert (
        data["detail"]
        == "Invalid Response Format. Kindly submit _Multi-choice question_ as a list (e.g., [1, 2])"
    )


def test_submit_answer_for_multi_choice_with_none_revision(
    client: TestClient, db: SessionDep
) -> None:
    user = create_random_user(db)

    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": "QR Test Device"}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    answer_payload = {
        "question_revision_id": None,
        "response": "[1]",
        "visited": True,
        "time_spent": 30,
    }
    response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json=answer_payload,
        params={"candidate_uuid": candidate_uuid},
    )
    assert response.status_code == 422


def test_test_level_marking_scheme_applied_on_questions(
    client: TestClient, db: SessionDep
) -> None:
    """Test the test_questions endpoint with candidate UUID verification."""
    user = create_random_user(db)
    org = create_random_organization(db)

    # Create question with revision
    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text="what is functions in cpp",
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "3"},
            {"id": 2, "key": "B", "value": "4"},
            {"id": 3, "key": "C", "value": "5"},
        ],
        marking_scheme={"correct": 10, "wrong": -5, "skipped": 0},
        correct_answer=[1],
    )
    db.add(question_revision)
    db.flush()

    question.last_revision_id = question_revision.id
    db.commit()
    db.refresh(question_revision)

    # Create test
    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
        marks_level="test",
        marking_scheme={"correct": 5, "wrong": -1, "skipped": 1},
        organization_id=org.id,
    )
    db.add(test)
    db.commit()

    # Link question to test
    test_question = TestQuestion(
        test_id=test.id, question_revision_id=question_revision.id
    )
    db.add(test_question)
    db.commit()

    # Create candidate and candidate_test using start_test endpoint
    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {
        "test_link_uuid": test_link.uuid,
        "device_info": " Test Marks level Device",
    }
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    identity = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    # Test get_test_questions endpoint
    response = client.get(
        f"{settings.API_V1_STR}/candidate/test_questions/{candidate_test_id}",
        params={"candidate_uuid": identity},
    )
    data = response.json()
    assert response.status_code == 200
    assert "id" in data
    assert "name" in data
    assert "question_revisions" in data
    assert "candidate_test" in data
    assert data["id"] == test.id
    assert isinstance(data["question_revisions"], list)
    assert data["candidate_test"]["id"] == candidate_test_id
    for question_data in data["question_revisions"]:
        assert question_data["marking_scheme"] == test.marking_scheme


def test_question_level_marking_scheme_applied_on_questions(
    client: TestClient, db: SessionDep
) -> None:
    """Test that question-level marking scheme is applied when marks_level is 'question'."""
    user = create_random_user(db)
    org = create_random_organization(db)

    # Create question with custom marking scheme
    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_level_scheme = {"correct": 3, "wrong": -2, "skipped": 0}

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text="Define polymorphism in C++",
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "Runtime"},
            {"id": 2, "key": "B", "value": "Compile-time"},
            {"id": 3, "key": "C", "value": "Both"},
        ],
        marking_scheme=question_level_scheme,
        correct_answer=[3],
    )
    db.add(question_revision)
    db.flush()

    question.last_revision_id = question_revision.id
    db.commit()
    db.refresh(question_revision)

    # Create test with marks_level = 'question'
    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
        marks_level="question",
        marking_scheme={"correct": 5, "wrong": -1, "skipped": 1},  # should not be used
        organization_id=org.id,
    )
    db.add(test)
    db.commit()

    # Link the question to the test

    test_question = TestQuestion(
        test_id=test.id, question_revision_id=question_revision.id
    )
    db.add(test_question)
    db.commit()

    # Start test
    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {
        "test_link_uuid": test_link.uuid,
        "device_info": "Question Marks level Device",
    }
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    identity = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    response = client.get(
        f"{settings.API_V1_STR}/candidate/test_questions/{candidate_test_id}",
        params={"candidate_uuid": identity},
    )
    data = response.json()

    assert response.status_code == 200
    assert data["id"] == test.id
    assert isinstance(data["question_revisions"], list)
    assert data["candidate_test"]["id"] == candidate_test_id

    for question_data in data["question_revisions"]:
        assert question_data["marking_scheme"] == question_level_scheme


def test_show_marks_false_hides_marking_scheme_from_candidate(
    client: TestClient, db: SessionDep
) -> None:
    """When show_marks=False, marking_scheme must be None in the candidate question payload."""
    user = create_random_user(db)
    org = create_random_organization(db)

    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
        ],
        marking_scheme={"correct": 4, "wrong": -1, "skipped": 0},
        correct_answer=[1],
    )
    db.add(question_revision)
    db.flush()

    question.last_revision_id = question_revision.id
    db.commit()
    db.refresh(question_revision)

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
        marks_level="question",
        marking_scheme={"correct": 4, "wrong": -1, "skipped": 0},
        show_marks=False,
        organization_id=org.id,
    )
    db.add(test)
    db.commit()

    test_question = TestQuestion(
        test_id=test.id, question_revision_id=question_revision.id
    )
    db.add(test_question)
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {
        "test_link_uuid": test_link.uuid,
        "device_info": "show_marks false device",
    }
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    assert start_response.status_code == 200
    start_data = start_response.json()
    identity = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    response = client.get(
        f"{settings.API_V1_STR}/candidate/test_questions/{candidate_test_id}",
        params={"candidate_uuid": identity},
    )
    assert response.status_code == 200
    data = response.json()

    assert isinstance(data["question_revisions"], list)
    assert len(data["question_revisions"]) > 0
    for question_data in data["question_revisions"]:
        assert question_data["marking_scheme"] is None


def test_show_marks_true_exposes_marking_scheme_to_candidate(
    client: TestClient, db: SessionDep
) -> None:
    """When show_marks=True, marking_scheme must be present in the candidate question payload."""
    user = create_random_user(db)
    org = create_random_organization(db)

    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    expected_scheme = {"correct": 5, "wrong": -2, "skipped": 0}

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
        ],
        marking_scheme=expected_scheme,
        correct_answer=[2],
    )
    db.add(question_revision)
    db.flush()

    question.last_revision_id = question_revision.id
    db.commit()
    db.refresh(question_revision)

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
        marks_level="question",
        show_marks=True,
        organization_id=org.id,
    )
    db.add(test)
    db.commit()

    test_question = TestQuestion(
        test_id=test.id, question_revision_id=question_revision.id
    )
    db.add(test_question)
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {
        "test_link_uuid": test_link.uuid,
        "device_info": "show_marks true device",
    }
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    assert start_response.status_code == 200
    start_data = start_response.json()
    identity = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    response = client.get(
        f"{settings.API_V1_STR}/candidate/test_questions/{candidate_test_id}",
        params={"candidate_uuid": identity},
    )
    assert response.status_code == 200
    data = response.json()

    assert isinstance(data["question_revisions"], list)
    assert len(data["question_revisions"]) > 0
    for question_data in data["question_revisions"]:
        assert question_data["marking_scheme"] == expected_scheme


def test_submitted_candidate_with_end_time(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user_data = get_current_user_data(client, get_user_superadmin_token)
    user_id = user_data["id"]
    resp_before = client.get(
        f"{settings.API_V1_STR}/candidate/summary", headers=get_user_superadmin_token
    )
    assert resp_before.status_code == 200
    before = resp_before.json()

    fake_now = datetime(2025, 8, 8, 12, 0, 0)
    with patch("app.api.routes.candidate.get_current_time", return_value=fake_now):
        active_test = Test(
            name=random_lower_string(),
            description=random_lower_string(),
            time_limit=30,
            marks=100,
            start_time="2025-07-01T12:00:00Z",
            end_time="2025-08-10T12:00:00Z",
            is_template=False,
            created_by_id=user_id,
            link=random_lower_string(),
        )
        db.add(active_test)
        db.commit()

        candidate = Candidate(user_id=user_id)
        db.add(candidate)
        db.commit()

        db.add(
            CandidateTest(
                admin_id=user_id,
                test_id=active_test.id,
                candidate_id=candidate.id,
                is_submitted=True,
                start_time=datetime(2025, 8, 8, 10, 0),
                end_time=datetime(2025, 8, 8, 11, 0),
                device="laptop",
                consent=True,
            )
        )
        db.commit()
        resp_after = client.get(
            f"{settings.API_V1_STR}/candidate/summary",
            headers=get_user_superadmin_token,
        )
        assert resp_after.status_code == 200
        after = resp_after.json()

        assert after["total_test_submitted"] - before["total_test_submitted"] == 1
        assert (
            after["total_test_not_submitted"] - before["total_test_not_submitted"] == 0
        )
        assert after["not_submitted_active"] - before["not_submitted_active"] == 0
        assert after["not_submitted_inactive"] - before["not_submitted_inactive"] == 0


def test_candidate_active_before_end_time(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user_data = get_current_user_data(client, get_user_superadmin_token)
    user_id = user_data["id"]
    resp_before = client.get(
        f"{settings.API_V1_STR}/candidate/summary", headers=get_user_superadmin_token
    )
    assert resp_before.status_code == 200
    before = resp_before.json()

    fake_now = datetime(2025, 8, 8, 10, 45)
    with patch("app.api.routes.candidate.get_current_time", return_value=fake_now):
        active_test = Test(
            name=random_lower_string(),
            description=random_lower_string(),
            time_limit=None,
            marks=100,
            start_time=datetime(2025, 8, 8, 10, 0),
            end_time=datetime(2025, 8, 8, 12, 0),
            is_template=False,
            created_by_id=user_id,
            link=random_lower_string(),
        )
        db.add(active_test)
        db.commit()

        candidate = Candidate(user_id=user_id)
        db.add(candidate)
        db.commit()

        db.add(
            CandidateTest(
                admin_id=user_id,
                test_id=active_test.id,
                candidate_id=candidate.id,
                is_submitted=False,
                start_time=datetime(2025, 8, 8, 10, 15),
                end_time=None,
                device="laptop",
                consent=True,
            )
        )
        db.commit()

        resp_after = client.get(
            f"{settings.API_V1_STR}/candidate/summary",
            headers=get_user_superadmin_token,
        )
        assert resp_after.status_code == 200
        after = resp_after.json()

        assert after["total_test_submitted"] - before["total_test_submitted"] == 0
        assert (
            after["total_test_not_submitted"] - before["total_test_not_submitted"] == 1
        )
        assert after["not_submitted_active"] - before["not_submitted_active"] == 1
        assert after["not_submitted_inactive"] - before["not_submitted_inactive"] == 0


def test_candidate_active_inside_time_limit(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user_data = get_current_user_data(client, get_user_superadmin_token)
    user_id = user_data["id"]

    fake_now = datetime(2025, 8, 8, 11, 15)
    with patch("app.api.routes.candidate.get_current_time", return_value=fake_now):
        resp_before = client.get(
            f"{settings.API_V1_STR}/candidate/summary",
            headers=get_user_superadmin_token,
        )
        assert resp_before.status_code == 200
        before = resp_before.json()
        active_test = Test(
            name=random_lower_string(),
            description=random_lower_string(),
            time_limit=90,
            marks=100,
            start_time=datetime(2025, 8, 8, 10, 0),
            end_time=datetime(2025, 8, 8, 12, 0),
            is_template=False,
            created_by_id=user_id,
            link=random_lower_string(),
        )
        db.add(active_test)
        db.commit()

        candidate = Candidate(user_id=user_id)
        db.add(candidate)
        db.commit()

        db.add(
            CandidateTest(
                admin_id=user_id,
                test_id=active_test.id,
                candidate_id=candidate.id,
                is_submitted=False,
                start_time=datetime(2025, 8, 8, 10, 30),
                end_time=None,
                device="laptop",
                consent=True,
            )
        )
        db.commit()

        resp_after = client.get(
            f"{settings.API_V1_STR}/candidate/summary",
            headers=get_user_superadmin_token,
        )
        assert resp_after.status_code == 200
        after = resp_after.json()

        assert after["total_test_submitted"] - before["total_test_submitted"] == 0
        assert (
            after["total_test_not_submitted"] - before["total_test_not_submitted"] == 1
        )
        assert after["not_submitted_active"] - before["not_submitted_active"] == 1
        assert after["not_submitted_inactive"] - before["not_submitted_inactive"] == 0


def test_summary_filtered_by_state(
    client: TestClient, db: SessionDep, get_user_systemadmin_token: dict[str, str]
) -> None:
    user_data = get_current_user_data(client, get_user_systemadmin_token)
    user_id = user_data["id"]
    org_id = user_data["organization_id"]
    state_admin_role = get_org_role(db, org_id, "state_admin")

    email = random_email()

    country = Country(name=random_lower_string(), is_active=True)
    db.add(country)
    db.commit()
    db.refresh(country)

    state_x = State(name=random_lower_string(), is_active=True, country_id=country.id)
    state_y = State(name=random_lower_string(), is_active=True, country_id=country.id)
    db.add_all([state_x, state_y])
    db.commit()
    db.refresh(state_x)
    db.refresh(state_y)

    state_admin_payload = {
        "email": email,
        "password": random_lower_string(),
        "phone": random_lower_string(),
        "full_name": random_lower_string(),
        "role_id": state_admin_role.id,
        "organization_id": org_id,
        "state_ids": [state_x.id],
    }
    client.post(
        f"{settings.API_V1_STR}/users",
        json=state_admin_payload,
        headers=get_user_systemadmin_token,
    )
    token_headers = authentication_token_from_email(client=client, email=email, db=db)
    user_resp = client.get(f"{settings.API_V1_STR}/users/me", headers=token_headers)
    user_id = user_resp.json()["id"]

    fake_now = datetime(2025, 9, 29, 12, 0, 0)
    with patch("app.api.routes.candidate.get_current_time", return_value=fake_now):
        test_x = Test(
            name=random_lower_string(),
            description=random_lower_string(),
            start_time=datetime(2025, 9, 28, 10, 0),
            end_time=datetime(2025, 9, 30, 12, 0),
            created_by_id=user_id,
            is_template=False,
        )
        test_y = Test(
            name=random_lower_string(),
            description=random_lower_string(),
            start_time=datetime(2025, 9, 28, 10, 0),
            end_time=datetime(2025, 9, 30, 12, 0),
            created_by_id=user_id,
            is_template=False,
        )
        db.add_all([test_x, test_y])
        db.commit()
        db.refresh(test_x)
        db.refresh(test_y)

        candidate_x = Candidate(user_id=user_id)
        candidate_y = Candidate(user_id=user_id)
        db.add_all([candidate_x, candidate_y])
        db.commit()
        db.refresh(candidate_x)
        db.refresh(candidate_y)

        db.add_all(
            [
                CandidateTest(
                    admin_id=user_id,
                    test_id=test_x.id,
                    candidate_id=candidate_x.id,
                    is_submitted=False,
                    start_time=datetime(2025, 9, 29, 11, 0),
                    end_time=None,
                    device="laptop",
                    consent=True,
                ),
                CandidateTest(
                    admin_id=user_id,
                    test_id=test_y.id,
                    candidate_id=candidate_y.id,
                    is_submitted=False,
                    start_time=datetime(2025, 9, 29, 11, 0),
                    end_time=None,
                    device="laptop",
                    consent=True,
                ),
            ]
        )
        db.commit()

        db.add_all(
            [
                TestState(test_id=test_x.id, state_id=state_x.id),
                TestState(test_id=test_y.id, state_id=state_y.id),
            ]
        )
        db.commit()

        resp = client.get(
            f"{settings.API_V1_STR}/candidate/summary", headers=token_headers
        )
        assert resp.status_code == 200
        summary = resp.json()
        assert summary["total_test_not_submitted"] == 1
        assert summary["not_submitted_active"] == 1
        assert summary["not_submitted_inactive"] == 0


def test_summary_filtered_by_district(
    client: TestClient, db: SessionDep, get_user_systemadmin_token: dict[str, str]
) -> None:
    user_data = get_current_user_data(client, get_user_systemadmin_token)
    user_id = user_data["id"]
    org_id = user_data["organization_id"]
    state_admin_role = get_org_role(db, org_id, "state_admin")

    email = random_email()

    country = Country(name=random_lower_string(), is_active=True)
    db.add(country)
    db.commit()
    db.refresh(country)

    state_x = State(name=random_lower_string(), is_active=True, country_id=country.id)
    db.add_all([state_x])
    db.commit()
    db.refresh(state_x)

    district_x1 = District(
        name=random_lower_string(), is_active=True, state_id=state_x.id
    )
    district_x2 = District(
        name=random_lower_string(), is_active=True, state_id=state_x.id
    )
    district_x3 = District(
        name=random_lower_string(), is_active=True, state_id=state_x.id
    )
    db.add_all([district_x1, district_x2, district_x3])
    db.commit()
    db.refresh(district_x1)
    db.refresh(district_x2)
    db.refresh(district_x3)

    state_admin_payload = {
        "email": email,
        "password": random_lower_string(),
        "phone": random_lower_string(),
        "full_name": random_lower_string(),
        "role_id": state_admin_role.id,
        "organization_id": org_id,
        "state_ids": [state_x.id],
        "district_ids": [district_x1.id, district_x2.id],
    }
    client.post(
        f"{settings.API_V1_STR}/users",
        json=state_admin_payload,
        headers=get_user_systemadmin_token,
    )
    token_headers = authentication_token_from_email(client=client, email=email, db=db)
    user_resp = client.get(f"{settings.API_V1_STR}/users/me", headers=token_headers)
    user_id = user_resp.json()["id"]

    fake_now = datetime(2025, 9, 29, 12, 0, 0)
    with patch("app.api.routes.candidate.get_current_time", return_value=fake_now):
        test_x1_x2 = Test(
            name=random_lower_string(),
            description=random_lower_string(),
            start_time=datetime(2025, 9, 28, 10, 0),
            end_time=datetime(2025, 9, 30, 12, 0),
            created_by_id=user_id,
            is_template=False,
        )
        test_x3 = Test(
            name=random_lower_string(),
            description=random_lower_string(),
            start_time=datetime(2025, 9, 28, 10, 0),
            end_time=datetime(2025, 9, 30, 12, 0),
            created_by_id=user_id,
            is_template=False,
        )
        db.add_all([test_x1_x2, test_x3])
        db.commit()
        db.refresh(test_x1_x2)
        db.refresh(test_x3)

        candidate_x1_x2 = Candidate(user_id=user_id)
        candidate_x3 = Candidate(user_id=user_id)
        db.add_all([candidate_x1_x2, candidate_x3])
        db.commit()
        db.refresh(candidate_x1_x2)
        db.refresh(candidate_x3)

        db.add_all(
            [
                CandidateTest(
                    admin_id=user_id,
                    test_id=test_x1_x2.id,
                    candidate_id=candidate_x1_x2.id,
                    is_submitted=False,
                    start_time=datetime(2025, 9, 29, 11, 0),
                    end_time=None,
                    device="laptop",
                    consent=True,
                ),
                CandidateTest(
                    admin_id=user_id,
                    test_id=test_x3.id,
                    candidate_id=candidate_x3.id,
                    is_submitted=False,
                    start_time=datetime(2025, 9, 29, 11, 0),
                    end_time=None,
                    device="laptop",
                    consent=True,
                ),
            ]
        )
        db.commit()

        db.add_all(
            [
                TestState(test_id=test_x1_x2.id, state_id=state_x.id),
                TestDistrict(test_id=test_x1_x2.id, district_id=district_x1.id),
                TestDistrict(test_id=test_x1_x2.id, district_id=district_x2.id),
                TestState(test_id=test_x3.id, state_id=state_x.id),
                TestDistrict(test_id=test_x3.id, district_id=district_x3.id),
            ]
        )
        db.commit()

        resp = client.get(
            f"{settings.API_V1_STR}/candidate/summary", headers=token_headers
        )
        assert resp.status_code == 200
        summary = resp.json()
        assert summary["total_test_not_submitted"] == 1
        assert summary["not_submitted_active"] == 1
        assert summary["not_submitted_inactive"] == 0


def test_summary_active_submitted_by_state(
    client: TestClient, db: SessionDep, get_user_systemadmin_token: dict[str, str]
) -> None:
    user_data = get_current_user_data(client, get_user_systemadmin_token)
    user_id = user_data["id"]
    org_id = user_data["organization_id"]
    state_admin_role = get_org_role(db, org_id, "state_admin")

    email = random_email()

    country = Country(name=random_lower_string(), is_active=True)
    db.add(country)
    db.commit()
    db.refresh(country)

    state_x = State(name=random_lower_string(), is_active=True, country_id=country.id)
    state_y = State(name=random_lower_string(), is_active=True, country_id=country.id)
    db.add_all([state_x, state_y])
    db.commit()
    db.refresh(state_x)
    db.refresh(state_y)

    state_admin_payload = {
        "email": email,
        "password": random_lower_string(),
        "phone": random_lower_string(),
        "full_name": random_lower_string(),
        "role_id": state_admin_role.id,
        "organization_id": org_id,
        "state_ids": [state_x.id],
    }
    client.post(
        f"{settings.API_V1_STR}/users",
        json=state_admin_payload,
        headers=get_user_systemadmin_token,
    )
    token_headers = authentication_token_from_email(client=client, email=email, db=db)
    user_resp = client.get(f"{settings.API_V1_STR}/users/me", headers=token_headers)
    user_id = user_resp.json()["id"]

    fake_now = datetime(2025, 9, 29, 12, 0, 0)
    with patch("app.api.routes.candidate.get_current_time", return_value=fake_now):
        test_x = Test(
            name=random_lower_string(),
            description=random_lower_string(),
            start_time=datetime(2025, 9, 28, 10, 0),
            end_time=datetime(2025, 9, 30, 12, 0),
            created_by_id=user_id,
            is_template=False,
        )
        test_y = Test(
            name=random_lower_string(),
            description=random_lower_string(),
            start_time=datetime(2025, 9, 28, 10, 0),
            end_time=datetime(2025, 9, 30, 12, 0),
            created_by_id=user_id,
            is_template=False,
        )
        db.add_all([test_x, test_y])
        db.commit()
        db.refresh(test_x)
        db.refresh(test_y)

        candidate_x = Candidate(user_id=user_id)
        candidate_y = Candidate(user_id=user_id)
        db.add_all([candidate_x, candidate_y])
        db.commit()
        db.refresh(candidate_x)
        db.refresh(candidate_y)

        db.add_all(
            [
                CandidateTest(
                    admin_id=user_id,
                    test_id=test_x.id,
                    candidate_id=candidate_x.id,
                    is_submitted=True,
                    start_time=datetime(2025, 9, 29, 11, 0),
                    end_time=datetime(2025, 9, 29, 11, 30),
                    device="laptop",
                    consent=True,
                ),
                CandidateTest(
                    admin_id=user_id,
                    test_id=test_y.id,
                    candidate_id=candidate_y.id,
                    is_submitted=True,
                    start_time=datetime(2025, 9, 29, 11, 0),
                    end_time=datetime(2025, 9, 29, 11, 30),
                    device="laptop",
                    consent=True,
                ),
            ]
        )
        db.commit()

        db.add_all(
            [
                TestState(test_id=test_x.id, state_id=state_x.id),
                TestState(test_id=test_y.id, state_id=state_y.id),
            ]
        )
        db.commit()

        resp = client.get(
            f"{settings.API_V1_STR}/candidate/summary", headers=token_headers
        )
        assert resp.status_code == 200
        summary = resp.json()
        assert summary["total_test_submitted"] == 1
        assert summary["total_test_not_submitted"] == 0
        assert summary["not_submitted_active"] == 0
        assert summary["not_submitted_inactive"] == 0


def test_summary_active_submitted_by_district(
    client: TestClient, db: SessionDep, get_user_systemadmin_token: dict[str, str]
) -> None:
    user_data = get_current_user_data(client, get_user_systemadmin_token)
    user_id = user_data["id"]
    org_id = user_data["organization_id"]
    state_admin_role = get_org_role(db, org_id, "state_admin")

    email = random_email()

    country = Country(name=random_lower_string(), is_active=True)
    db.add(country)
    db.commit()
    db.refresh(country)

    state_x = State(name=random_lower_string(), is_active=True, country_id=country.id)
    db.add(state_x)
    db.commit()
    db.refresh(state_x)

    district_x1 = District(
        name=random_lower_string(), is_active=True, state_id=state_x.id
    )
    district_x2 = District(
        name=random_lower_string(), is_active=True, state_id=state_x.id
    )
    db.add_all([district_x1, district_x2])
    db.commit()
    db.refresh(district_x1)
    db.refresh(district_x2)

    state_admin_payload = {
        "email": email,
        "password": random_lower_string(),
        "phone": random_lower_string(),
        "full_name": random_lower_string(),
        "role_id": state_admin_role.id,
        "organization_id": org_id,
        "state_ids": [state_x.id],
        "district_ids": [district_x1.id],
    }
    client.post(
        f"{settings.API_V1_STR}/users",
        json=state_admin_payload,
        headers=get_user_systemadmin_token,
    )
    token_headers = authentication_token_from_email(client=client, email=email, db=db)
    user_resp = client.get(f"{settings.API_V1_STR}/users/me", headers=token_headers)
    user_id = user_resp.json()["id"]

    fake_now = datetime(2025, 9, 29, 12, 0, 0)
    with patch("app.api.routes.candidate.get_current_time", return_value=fake_now):
        test_x1 = Test(
            name=random_lower_string(),
            description=random_lower_string(),
            start_time=datetime(2025, 9, 28, 10, 0),
            end_time=datetime(2025, 9, 30, 12, 0),
            created_by_id=user_id,
            is_template=False,
        )
        test_x2 = Test(
            name=random_lower_string(),
            description=random_lower_string(),
            start_time=datetime(2025, 9, 28, 10, 0),
            end_time=datetime(2025, 9, 30, 12, 0),
            created_by_id=user_id,
            is_template=False,
        )
        db.add_all([test_x1, test_x2])
        db.commit()
        db.refresh(test_x1)
        db.refresh(test_x2)

        candidate_x = Candidate(user_id=user_id)
        candidate_y = Candidate(user_id=user_id)
        db.add_all([candidate_x, candidate_y])
        db.commit()
        db.refresh(candidate_x)
        db.refresh(candidate_y)

        db.add_all(
            [
                CandidateTest(
                    admin_id=user_id,
                    test_id=test_x1.id,
                    candidate_id=candidate_x.id,
                    is_submitted=True,
                    start_time=datetime(2025, 9, 29, 11, 0),
                    end_time=datetime(2025, 9, 29, 11, 30),
                    device="laptop",
                    consent=True,
                ),
                CandidateTest(
                    admin_id=user_id,
                    test_id=test_x2.id,
                    candidate_id=candidate_y.id,
                    is_submitted=True,
                    start_time=datetime(2025, 9, 29, 11, 0),
                    end_time=datetime(2025, 9, 29, 11, 30),
                    device="laptop",
                    consent=True,
                ),
            ]
        )
        db.commit()

        db.add_all(
            [
                TestState(test_id=test_x1.id, state_id=state_x.id),
                TestState(test_id=test_x2.id, state_id=state_x.id),
                TestDistrict(test_id=test_x1.id, district_id=district_x1.id),
                TestDistrict(test_id=test_x2.id, district_id=district_x2.id),
            ]
        )
        db.commit()

        resp = client.get(
            f"{settings.API_V1_STR}/candidate/summary", headers=token_headers
        )
        assert resp.status_code == 200
        summary = resp.json()
        assert summary["total_test_submitted"] == 1
        assert summary["total_test_not_submitted"] == 0
        assert summary["not_submitted_active"] == 0
        assert summary["not_submitted_inactive"] == 0


def test_candidate_active_no_start_end(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user_data = get_current_user_data(client, get_user_superadmin_token)
    user_id = user_data["id"]

    fake_now = datetime(2025, 8, 8, 10, 15)
    with patch("app.api.routes.candidate.get_current_time", return_value=fake_now):
        resp_before = client.get(
            f"{settings.API_V1_STR}/candidate/summary",
            headers=get_user_superadmin_token,
        )
        assert resp_before.status_code == 200
        before = resp_before.json()

        active_test = Test(
            name=random_lower_string(),
            description=random_lower_string(),
            time_limit=None,
            marks=100,
            start_time=None,
            end_time=None,
            is_template=False,
            created_by_id=user_id,
            link=random_lower_string(),
        )
        db.add(active_test)
        db.commit()

        candidate = Candidate(user_id=user_id)
        db.add(candidate)
        db.commit()

        db.add(
            CandidateTest(
                admin_id=user_id,
                test_id=active_test.id,
                candidate_id=candidate.id,
                is_submitted=False,
                start_time=datetime(2025, 8, 8, 9, 45),
                end_time=None,
                device="laptop",
                consent=True,
            )
        )
        db.commit()

        resp_after = client.get(
            f"{settings.API_V1_STR}/candidate/summary",
            headers=get_user_superadmin_token,
        )
        assert resp_after.status_code == 200
        after = resp_after.json()

        assert after["total_test_submitted"] - before["total_test_submitted"] == 0
        assert (
            after["total_test_not_submitted"] - before["total_test_not_submitted"] == 1
        )
        assert after["not_submitted_active"] - before["not_submitted_active"] == 1
        assert after["not_submitted_inactive"] - before["not_submitted_inactive"] == 0


def test_candidate_active_inside_60_min_before_end(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user_data = get_current_user_data(client, get_user_superadmin_token)
    user_id = user_data["id"]

    fake_now = datetime(2025, 8, 8, 3, 15)
    with patch("app.api.routes.candidate.get_current_time", return_value=fake_now):
        resp_before = client.get(
            f"{settings.API_V1_STR}/candidate/summary",
            headers=get_user_superadmin_token,
        )
        assert resp_before.status_code == 200
        before = resp_before.json()

        active_test = Test(
            name=random_lower_string(),
            description=random_lower_string(),
            time_limit=60,
            marks=100,
            start_time=datetime(2025, 8, 8, 2, 0),
            end_time=datetime(2025, 8, 8, 4, 0),
            is_template=False,
            created_by_id=user_id,
            link=random_lower_string(),
        )
        db.add(active_test)
        db.commit()

        candidate = Candidate(user_id=user_id)
        db.add(candidate)
        db.commit()

        db.add(
            CandidateTest(
                admin_id=user_id,
                test_id=active_test.id,
                candidate_id=candidate.id,
                is_submitted=False,
                start_time=datetime(2025, 8, 8, 2, 30),
                end_time=None,
                device="laptop",
                consent=True,
            )
        )
        db.commit()

        resp_after = client.get(
            f"{settings.API_V1_STR}/candidate/summary",
            headers=get_user_superadmin_token,
        )
        assert resp_after.status_code == 200
        after = resp_after.json()

        assert after["total_test_submitted"] - before["total_test_submitted"] == 0
        assert (
            after["total_test_not_submitted"] - before["total_test_not_submitted"] == 1
        )
        assert after["not_submitted_active"] - before["not_submitted_active"] == 1
        assert after["not_submitted_inactive"] - before["not_submitted_inactive"] == 0


def test_candidate_inactive_past_end_time(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user_data = get_current_user_data(client, get_user_superadmin_token)
    user_id = user_data["id"]

    fake_now = datetime(2025, 8, 8, 12, 5)
    with patch("app.api.routes.candidate.get_current_time", return_value=fake_now):
        resp_before = client.get(
            f"{settings.API_V1_STR}/candidate/summary",
            headers=get_user_superadmin_token,
        )
        assert resp_before.status_code == 200
        before = resp_before.json()

        active_test = Test(
            name=random_lower_string(),
            description=random_lower_string(),
            time_limit=None,
            marks=100,
            start_time=datetime(2025, 8, 8, 10, 0),
            end_time=datetime(2025, 8, 8, 12, 0),
            is_template=False,
            created_by_id=user_id,
            link=random_lower_string(),
        )
        db.add(active_test)
        db.commit()

        candidate = Candidate(user_id=user_id)
        db.add(candidate)
        db.commit()

        db.add(
            CandidateTest(
                admin_id=user_id,
                test_id=active_test.id,
                candidate_id=candidate.id,
                is_submitted=False,
                start_time=datetime(2025, 8, 8, 10, 30),
                end_time=None,
                device="laptop",
                consent=True,
            )
        )
        db.commit()

        resp_after = client.get(
            f"{settings.API_V1_STR}/candidate/summary",
            headers=get_user_superadmin_token,
        )
        assert resp_after.status_code == 200
        after = resp_after.json()

        assert after["total_test_submitted"] - before["total_test_submitted"] == 0
        assert (
            after["total_test_not_submitted"] - before["total_test_not_submitted"] == 1
        )
        assert after["not_submitted_active"] - before["not_submitted_active"] == 0
        assert after["not_submitted_inactive"] - before["not_submitted_inactive"] == 1


def test_candidate_inactive_time_limit_exceeded(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user_data = get_current_user_data(client, get_user_superadmin_token)
    user_id = user_data["id"]

    fake_now = datetime(2025, 8, 8, 11, 15)
    with patch("app.api.routes.candidate.get_current_time", return_value=fake_now):
        resp_before = client.get(
            f"{settings.API_V1_STR}/candidate/summary",
            headers=get_user_superadmin_token,
        )
        assert resp_before.status_code == 200
        before = resp_before.json()

        active_test = Test(
            name=random_lower_string(),
            description=random_lower_string(),
            time_limit=60,
            marks=100,
            start_time=datetime(2025, 8, 8, 10, 0),
            end_time=datetime(2025, 8, 8, 12, 0),
            is_template=False,
            created_by_id=user_id,
            link=random_lower_string(),
        )
        db.add(active_test)
        db.commit()

        candidate = Candidate(user_id=user_id)
        db.add(candidate)
        db.commit()

        db.add(
            CandidateTest(
                admin_id=user_id,
                test_id=active_test.id,
                candidate_id=candidate.id,
                is_submitted=False,
                start_time=datetime(2025, 8, 8, 10, 0),
                end_time=None,
                device="laptop",
                consent=True,
            )
        )
        db.commit()

        resp_after = client.get(
            f"{settings.API_V1_STR}/candidate/summary",
            headers=get_user_superadmin_token,
        )
        assert resp_after.status_code == 200
        after = resp_after.json()

        assert after["total_test_submitted"] - before["total_test_submitted"] == 0
        assert (
            after["total_test_not_submitted"] - before["total_test_not_submitted"] == 1
        )
        assert after["not_submitted_active"] - before["not_submitted_active"] == 0
        assert after["not_submitted_inactive"] - before["not_submitted_inactive"] == 1


def test_candidate_inactive_time_limit_exceeded_no_test_end(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user_data = get_current_user_data(client, get_user_superadmin_token)
    user_id = user_data["id"]

    fake_now = datetime(2025, 8, 8, 10, 45)
    with patch("app.api.routes.candidate.get_current_time", return_value=fake_now):
        resp_before = client.get(
            f"{settings.API_V1_STR}/candidate/summary",
            headers=get_user_superadmin_token,
        )
        assert resp_before.status_code == 200
        before = resp_before.json()

        active_test = Test(
            name=random_lower_string(),
            description=random_lower_string(),
            time_limit=90,
            marks=100,
            start_time=None,
            end_time=None,
            is_template=False,
            created_by_id=user_id,
            link=random_lower_string(),
        )
        db.add(active_test)
        db.commit()

        candidate = Candidate(user_id=user_id)
        db.add(candidate)
        db.commit()

        db.add(
            CandidateTest(
                admin_id=user_id,
                test_id=active_test.id,
                candidate_id=candidate.id,
                is_submitted=False,
                start_time=datetime(2025, 8, 8, 9, 0),
                end_time=None,
                device="laptop",
                consent=True,
            )
        )
        db.commit()

        resp_after = client.get(
            f"{settings.API_V1_STR}/candidate/summary",
            headers=get_user_superadmin_token,
        )
        assert resp_after.status_code == 200
        after = resp_after.json()

        assert after["total_test_submitted"] - before["total_test_submitted"] == 0
        assert (
            after["total_test_not_submitted"] - before["total_test_not_submitted"] == 1
        )
        assert after["not_submitted_active"] - before["not_submitted_active"] == 0
        assert after["not_submitted_inactive"] - before["not_submitted_inactive"] == 1


def test_candidate_inactive_past_end_time_no_time_limit(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user_data = get_current_user_data(client, get_user_superadmin_token)
    user_id = user_data["id"]

    fake_now = datetime(2025, 8, 8, 15, 10)
    with patch("app.api.routes.candidate.get_current_time", return_value=fake_now):
        resp_before = client.get(
            f"{settings.API_V1_STR}/candidate/summary",
            headers=get_user_superadmin_token,
        )
        assert resp_before.status_code == 200
        before = resp_before.json()

        active_test = Test(
            name=random_lower_string(),
            description=random_lower_string(),
            time_limit=None,
            marks=100,
            start_time=datetime(2025, 8, 8, 14, 0),
            end_time=datetime(2025, 8, 8, 15, 0),
            is_template=False,
            created_by_id=user_id,
            link=random_lower_string(),
        )
        db.add(active_test)
        db.commit()

        candidate = Candidate(user_id=user_id)
        db.add(candidate)
        db.commit()

        db.add(
            CandidateTest(
                admin_id=user_id,
                test_id=active_test.id,
                candidate_id=candidate.id,
                is_submitted=False,
                start_time=datetime(2025, 8, 8, 14, 15),
                end_time=None,
                device="laptop",
                consent=True,
            )
        )
        db.commit()

        resp_after = client.get(
            f"{settings.API_V1_STR}/candidate/summary",
            headers=get_user_superadmin_token,
        )
        assert resp_after.status_code == 200
        after = resp_after.json()

        assert after["total_test_submitted"] - before["total_test_submitted"] == 0
        assert (
            after["total_test_not_submitted"] - before["total_test_not_submitted"] == 1
        )
        assert after["not_submitted_active"] - before["not_submitted_active"] == 0
        assert after["not_submitted_inactive"] - before["not_submitted_inactive"] == 1


def test_candidate_with_end_time_counted_as_submitted(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user_data = get_current_user_data(client, get_user_superadmin_token)
    user_id = user_data["id"]

    fake_now = datetime(2025, 8, 8, 15, 10)
    with patch("app.api.routes.candidate.get_current_time", return_value=fake_now):
        resp_before = client.get(
            f"{settings.API_V1_STR}/candidate/summary",
            headers=get_user_superadmin_token,
        )
        assert resp_before.status_code == 200
        before = resp_before.json()

        active_test = Test(
            name=random_lower_string(),
            description=random_lower_string(),
            time_limit=None,
            marks=100,
            start_time=datetime(2025, 8, 8, 14, 0),
            end_time=datetime(2025, 8, 8, 15, 0),
            is_template=False,
            created_by_id=user_id,
            link=random_lower_string(),
        )
        db.add(active_test)
        db.commit()

        candidate = Candidate(user_id=user_id)
        db.add(candidate)
        db.commit()

        db.add(
            CandidateTest(
                admin_id=user_id,
                test_id=active_test.id,
                candidate_id=candidate.id,
                is_submitted=False,
                start_time=datetime(2025, 8, 8, 14, 15),
                end_time=datetime(2025, 8, 8, 14, 45),
                device="laptop",
                consent=True,
            )
        )
        db.commit()

        resp_after = client.get(
            f"{settings.API_V1_STR}/candidate/summary",
            headers=get_user_superadmin_token,
        )
        assert resp_after.status_code == 200
        after = resp_after.json()

        assert after["total_test_submitted"] - before["total_test_submitted"] == 1
        assert (
            after["total_test_not_submitted"] - before["total_test_not_submitted"] == 0
        )
        assert after["not_submitted_active"] - before["not_submitted_active"] == 0
        assert after["not_submitted_inactive"] - before["not_submitted_inactive"] == 0


def test_candidate_inactive_due_to_time_limit_exceeded(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user_data = get_current_user_data(client, get_user_superadmin_token)
    user_id = user_data["id"]

    fake_now = datetime(2025, 8, 8, 11, 15)
    with patch("app.api.routes.candidate.get_current_time", return_value=fake_now):
        resp_before = client.get(
            f"{settings.API_V1_STR}/candidate/summary",
            headers=get_user_superadmin_token,
        )
        assert resp_before.status_code == 200
        before = resp_before.json()

        active_test = Test(
            name=random_lower_string(),
            description=random_lower_string(),
            time_limit=60,
            marks=100,
            start_time=datetime(2025, 8, 8, 10, 0),
            end_time=datetime(2025, 8, 8, 12, 0),
            is_template=False,
            created_by_id=user_id,
            link=random_lower_string(),
        )
        db.add(active_test)
        db.commit()

        candidate = Candidate(user_id=user_id)
        db.add(candidate)
        db.commit()

        db.add(
            CandidateTest(
                admin_id=user_id,
                test_id=active_test.id,
                candidate_id=candidate.id,
                is_submitted=False,
                start_time=datetime(2025, 8, 8, 10, 0),
                end_time=None,
                device="laptop",
                consent=True,
            )
        )
        db.commit()

        resp_after = client.get(
            f"{settings.API_V1_STR}/candidate/summary",
            headers=get_user_superadmin_token,
        )
        assert resp_after.status_code == 200
        after = resp_after.json()

        assert after["total_test_submitted"] - before["total_test_submitted"] == 0
        assert (
            after["total_test_not_submitted"] - before["total_test_not_submitted"] == 1
        )
        assert after["not_submitted_active"] - before["not_submitted_active"] == 0
        assert after["not_submitted_inactive"] - before["not_submitted_inactive"] == 1


def test_candidate_summary_invalid_date_range(
    client: TestClient, get_user_superadmin_token: dict[str, str]
) -> None:
    start_date = "2025-08-10T10:00:00"
    end_date = "2025-08-09T10:00:00"
    response = client.get(
        f"{settings.API_V1_STR}/candidate/summary",
        headers=get_user_superadmin_token,
        params={"start_date": start_date, "end_date": end_date},
    )

    assert response.status_code == 400
    data = response.json()
    assert data["detail"] == "End date must be after start date"


def test_summary_filtered_by_test_id(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    """Summary with test_id filter returns counts only for that test."""
    user_data = get_current_user_data(client, get_user_superadmin_token)
    user_id = user_data["id"]

    fake_now = datetime(2025, 9, 29, 12, 0, 0)
    with patch("app.api.routes.candidate.get_current_time", return_value=fake_now):
        # Two tests belonging to the same org/user
        test_a = Test(
            name=random_lower_string(),
            created_by_id=user_id,
            start_time=datetime(2025, 9, 28, 10, 0),
            end_time=datetime(2025, 9, 30, 12, 0),
        )
        test_b = Test(
            name=random_lower_string(),
            created_by_id=user_id,
            start_time=datetime(2025, 9, 28, 10, 0),
            end_time=datetime(2025, 9, 30, 12, 0),
        )
        db.add_all([test_a, test_b])
        db.commit()
        db.refresh(test_a)
        db.refresh(test_b)
        assert test_a.id is not None
        assert test_b.id is not None

        candidate_a = Candidate(user_id=user_id)
        candidate_b = Candidate(user_id=user_id)
        db.add_all([candidate_a, candidate_b])
        db.commit()
        db.refresh(candidate_a)
        db.refresh(candidate_b)

        # One not-submitted attempt on test_a, one submitted attempt on test_b
        db.add_all(
            [
                CandidateTest(
                    admin_id=user_id,
                    test_id=test_a.id,
                    candidate_id=candidate_a.id,
                    is_submitted=False,
                    start_time=datetime(2025, 9, 29, 11, 0),
                    end_time=None,
                    device="laptop",
                    consent=True,
                ),
                CandidateTest(
                    admin_id=user_id,
                    test_id=test_b.id,
                    candidate_id=candidate_b.id,
                    is_submitted=True,
                    start_time=datetime(2025, 9, 29, 11, 0),
                    end_time=datetime(2025, 9, 29, 11, 30),
                    device="laptop",
                    consent=True,
                ),
            ]
        )
        db.commit()

        # Without filter — both tests contribute (use >= since other test data may exist)
        resp_all = client.get(
            f"{settings.API_V1_STR}/candidate/summary",
            headers=get_user_superadmin_token,
        )
        assert resp_all.status_code == 200
        summary_all = resp_all.json()
        assert summary_all["total_test_submitted"] >= 1
        assert summary_all["total_test_not_submitted"] >= 1
        assert summary_all["not_submitted_active"] >= 1
        assert summary_all["not_submitted_inactive"] >= 0

        # With test_id=test_a.id — not-submitted, within end_time window, no time_limit
        # → active=1, inactive=0
        resp_a = client.get(
            f"{settings.API_V1_STR}/candidate/summary",
            headers=get_user_superadmin_token,
            params={"test_id": test_a.id},
        )
        assert resp_a.status_code == 200
        summary_a = resp_a.json()
        assert summary_a["total_test_submitted"] == 0
        assert summary_a["total_test_not_submitted"] == 1
        assert summary_a["not_submitted_active"] == 1
        assert summary_a["not_submitted_inactive"] == 0

        # With test_id=test_b.id — submitted → all not_submitted counts are 0
        resp_b = client.get(
            f"{settings.API_V1_STR}/candidate/summary",
            headers=get_user_superadmin_token,
            params={"test_id": test_b.id},
        )
        assert resp_b.status_code == 200
        summary_b = resp_b.json()
        assert summary_b["total_test_submitted"] == 1
        assert summary_b["total_test_not_submitted"] == 0
        assert summary_b["not_submitted_active"] == 0
        assert summary_b["not_submitted_inactive"] == 0


def test_create_candidate_with_organization(
    client: TestClient,
    get_user_candidate_token: dict[str, str],
) -> None:
    response = client.post(
        f"{settings.API_V1_STR}/candidate",
        headers=get_user_candidate_token,
        json={},
    )
    data = response.json()
    assert response.status_code == 200
    assert "id" in data
    assert "organization_id" in data
    assert data["organization_id"] is not None


def test_start_test_candidate_with_organization(
    client: TestClient,
    db: SessionDep,
    get_user_testadmin_token: dict[str, str],
) -> None:
    test_response = client.post(
        f"{settings.API_V1_STR}/test",
        headers=get_user_testadmin_token,
        json={
            "name": "Org Test",
            "is_active": True,
        },
    )
    assert test_response.status_code == 200
    test_data = test_response.json()
    assert "id" in test_data
    assert "name" in test_data
    assert "is_active" in test_data
    assert "organization_id" in test_data
    assert test_data["organization_id"] is not None

    test_data_link = get_test_link(
        db, test_id=test_data["id"], admin_id=test_data["created_by_id"]
    )
    candidate_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={
            "test_link_uuid": test_data_link.uuid,
            "device_info": "Test Device Info",
        },
    )

    assert candidate_response.status_code == 200
    data = candidate_response.json()
    assert "candidate_uuid" in data
    assert "candidate_test_id" in data
    candidate_test_id = data["candidate_test_id"]
    candidate_test = db.get(CandidateTest, candidate_test_id)
    assert candidate_test is not None
    assert candidate_test.candidate_id is not None
    candidate = db.get(Candidate, candidate_test.candidate_id)
    assert candidate is not None
    assert candidate.organization_id is not None
    assert candidate.organization_id == test_data["organization_id"]


def test_submit_answer_with_bookmark(client: TestClient, db: SessionDep) -> None:
    """Test that QR code candidate can submit an answer with bookmark flag."""
    user = create_random_user(db)

    # Create organization and question setup
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    # Create question with revision
    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text="What is 2+2?",
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "3"},
            {"id": 2, "key": "B", "value": "4"},
            {"id": 3, "key": "C", "value": "5"},
        ],
        correct_answer=[2],
    )
    db.add(question_revision)
    db.flush()

    question.last_revision_id = question_revision.id
    db.commit()
    db.refresh(question_revision)

    # Create test
    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()

    # Link question to test
    test_question = TestQuestion(
        test_id=test.id, question_revision_id=question_revision.id
    )
    db.add(test_question)
    db.commit()

    # Start test (creates candidate with UUID)
    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": "Bookmark Test Device"}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    # Submit answer with bookmarked=True
    answer_payload = {
        "question_revision_id": question_revision.id,
        "response": "[4]",
        "visited": True,
        "time_spent": 25,
        "bookmarked": True,
    }

    response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json=answer_payload,
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["candidate_test_id"] == candidate_test_id
    assert data["question_revision_id"] == question_revision.id
    assert data["response"] == "[4]"
    assert data["visited"] is True
    assert data["time_spent"] == 25
    assert data["bookmarked"] is True


def test_submit_answer_bookmark_default_false(
    client: TestClient, db: SessionDep
) -> None:
    """Test that bookmark defaults to False when not specified."""
    user = create_random_user(db)

    # Create organization and question setup
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    # Create question with revision
    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text="What is 3+3?",
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "5"},
            {"id": 2, "key": "B", "value": "6"},
            {"id": 3, "key": "C", "value": "7"},
        ],
        correct_answer=[2],
    )
    db.add(question_revision)
    db.flush()

    question.last_revision_id = question_revision.id
    db.commit()
    db.refresh(question_revision)

    # Create test
    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()

    # Link question to test
    test_question = TestQuestion(
        test_id=test.id, question_revision_id=question_revision.id
    )
    db.add(test_question)
    db.commit()

    # Start test
    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    # Submit answer without bookmark field
    answer_payload = {
        "question_revision_id": question_revision.id,
        "response": "[2]",
        "visited": True,
    }

    response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json=answer_payload,
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["bookmarked"] is False
    assert data["time_spent"] is None


def test_update_answer_bookmark_status(client: TestClient, db: SessionDep) -> None:
    """Test that updating an answer updates the bookmark status."""
    user = create_random_user(db)

    # Create organization and question setup
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    # Create question with revision
    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text="What is 4+4?",
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "7"},
            {"id": 2, "key": "B", "value": "8"},
            {"id": 3, "key": "C", "value": "9"},
        ],
        correct_answer=[2],
    )
    db.add(question_revision)
    db.flush()

    question.last_revision_id = question_revision.id
    db.commit()
    db.refresh(question_revision)

    # Create test
    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()

    # Link question to test
    test_question = TestQuestion(
        test_id=test.id, question_revision_id=question_revision.id
    )
    db.add(test_question)
    db.commit()

    # Start test
    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    # Submit first answer without bookmark
    first_answer = {
        "question_revision_id": question_revision.id,
        "response": "[1]",
        "visited": True,
        "time_spent": 10,
        "bookmarked": False,
    }

    response1 = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json=first_answer,
        params={"candidate_uuid": candidate_uuid},
    )
    assert response1.status_code == 200
    assert response1.json()["bookmarked"] is False
    answer_id = response1.json()["id"]

    # Update answer with bookmark set to True
    second_answer = {
        "question_revision_id": question_revision.id,
        "response": "[2]",
        "visited": True,
        "time_spent": 20,
        "bookmarked": True,
    }

    response2 = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json=second_answer,
        params={"candidate_uuid": candidate_uuid},
    )

    assert response2.status_code == 200
    assert response2.json()["id"] == answer_id  # Same answer ID (updated)
    assert response2.json()["bookmarked"] is True
    assert response2.json()["response"] == "[2]"


def test_batch_submit_answers_with_bookmark(client: TestClient, db: SessionDep) -> None:
    """Test batch answer submission with bookmark field."""
    user = create_random_user(db)

    # Create organization
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    # Create two questions with revisions
    question1 = Question(organization_id=org.id)
    question2 = Question(organization_id=org.id)
    db.add_all([question1, question2])
    db.flush()

    question_revision1 = QuestionRevision(
        question_id=question1.id,
        created_by_id=user.id,
        question_text="Question 1?",
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "A"},
            {"id": 2, "key": "B", "value": "B"},
        ],
        correct_answer=[1],
    )
    question_revision2 = QuestionRevision(
        question_id=question2.id,
        created_by_id=user.id,
        question_text="Question 2?",
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "X"},
            {"id": 2, "key": "B", "value": "Y"},
        ],
        correct_answer=[2],
    )
    db.add_all([question_revision1, question_revision2])
    db.flush()

    question1.last_revision_id = question_revision1.id
    question2.last_revision_id = question_revision2.id
    db.commit()
    db.refresh(question_revision1)
    db.refresh(question_revision2)

    # Create test
    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()

    # Link questions to test
    test_question1 = TestQuestion(
        test_id=test.id, question_revision_id=question_revision1.id
    )
    test_question2 = TestQuestion(
        test_id=test.id, question_revision_id=question_revision2.id
    )
    db.add_all([test_question1, test_question2])
    db.commit()

    # Start test
    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    # Batch submit answers with different bookmark states
    batch_payload = {
        "answers": [
            {
                "question_revision_id": question_revision1.id,
                "response": "[1]",
                "visited": True,
                "time_spent": 10,
                "bookmarked": True,
            },
            {
                "question_revision_id": question_revision2.id,
                "response": "[2]",
                "visited": True,
                "time_spent": 15,
                "bookmarked": False,
            },
        ]
    }

    response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answers/{candidate_test_id}",
        json=batch_payload,
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 200
    data = response.json()
    assert len(data) == 2

    # Find answers by question_revision_id
    answer1 = next(
        a for a in data if a["question_revision_id"] == question_revision1.id
    )
    answer2 = next(
        a for a in data if a["question_revision_id"] == question_revision2.id
    )

    assert answer1["bookmarked"] is True
    assert answer2["bookmarked"] is False


def test_update_candidate_test_answer_with_bookmark(
    client: TestClient, db: SessionDep, get_user_candidate_token: dict[str, str]
) -> None:
    """Test updating candidate test answer with bookmark field via PUT endpoint."""
    user = create_random_user(db)

    candidate = Candidate()
    db.add(candidate)
    db.commit()

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=5,
        marks=10,
        completion_message=random_lower_string(),
        start_instructions=random_lower_string(),
        link=random_lower_string(),
        no_of_attempts=1,
        shuffle=False,
        random_questions=False,
        no_of_random_questions=2,
        question_pagination=1,
        is_template=True,
        created_by_id=user.id,
    )
    db.add(test)
    db.commit()

    candidate_test = CandidateTest(
        admin_id=user.id,
        test_id=test.id,
        candidate_id=candidate.id,
        device="Test Device",
        consent=True,
        start_time="2025-02-10T10:00:00Z",
        end_time="2025-03-14T12:00:00Z",
        is_submitted=False,
    )
    db.add(candidate_test)
    db.commit()

    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
        ],
        correct_answer=[1],
    )
    db.add(question_revision)
    db.flush()

    question.last_revision_id = question_revision.id
    db.commit()

    candidate_test_answer = CandidateTestAnswer(
        candidate_test_id=candidate_test.id,
        question_revision_id=question_revision.id,
        response="Option 1",
        visited=False,
        time_spent=10,
        bookmarked=False,
    )
    db.add(candidate_test_answer)
    db.commit()

    # Update answer with bookmark=True
    response = client.put(
        f"{settings.API_V1_STR}/candidate_test_answer/{candidate_test_answer.id}",
        json={
            "response": "Option 2",
            "visited": True,
            "time_spent": 20,
            "bookmarked": True,
        },
        headers=get_user_candidate_token,
    )

    assert response.status_code == 200
    data = response.json()
    assert data["response"] == "Option 2"
    assert data["visited"] is True
    assert data["time_spent"] == 20
    assert data["bookmarked"] is True


def test_update_answer_retains_bookmark_when_not_passed(
    client: TestClient, db: SessionDep, get_user_candidate_token: dict[str, str]
) -> None:
    """Test that updating answer without bookmark field retains existing bookmark value."""
    user = create_random_user(db)

    candidate = Candidate()
    db.add(candidate)
    db.commit()

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=5,
        marks=10,
        completion_message=random_lower_string(),
        start_instructions=random_lower_string(),
        link=random_lower_string(),
        no_of_attempts=1,
        shuffle=False,
        random_questions=False,
        no_of_random_questions=2,
        question_pagination=1,
        is_template=True,
        created_by_id=user.id,
    )
    db.add(test)
    db.commit()

    candidate_test = CandidateTest(
        admin_id=user.id,
        test_id=test.id,
        candidate_id=candidate.id,
        device="Test Device",
        consent=True,
        start_time="2025-02-10T10:00:00Z",
        end_time="2025-03-14T12:00:00Z",
        is_submitted=False,
    )
    db.add(candidate_test)
    db.commit()

    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
        ],
        correct_answer=[1],
    )
    db.add(question_revision)
    db.flush()

    question.last_revision_id = question_revision.id
    db.commit()

    # Step 1: Create answer with bookmark=True but no response (null)
    candidate_test_answer = CandidateTestAnswer(
        candidate_test_id=candidate_test.id,
        question_revision_id=question_revision.id,
        response=None,
        visited=True,
        time_spent=10,
        bookmarked=True,
    )
    db.add(candidate_test_answer)
    db.commit()

    # Verify initial state - bookmarked with no answer
    assert candidate_test_answer.bookmarked is True
    assert candidate_test_answer.response is None

    # Step 2: Update with answer but WITHOUT passing bookmark field
    response = client.put(
        f"{settings.API_V1_STR}/candidate_test_answer/{candidate_test_answer.id}",
        json={
            "response": "[1]",
            "visited": True,
            "time_spent": 20,
        },
        headers=get_user_candidate_token,
    )

    assert response.status_code == 200
    data = response.json()
    assert data["response"] == "[1]"
    assert data["visited"] is True
    assert data["time_spent"] == 20
    # Bookmark should be retained as True since we didn't pass it
    assert data["bookmarked"] is True


def test_bookmark_question_without_answering(
    client: TestClient, db: SessionDep
) -> None:
    """Test bookmarking a question without providing an answer (response=null)."""
    user = create_random_user(db)

    # Create organization and question setup
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    # Create question with revision
    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text="What is 5+5?",
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "9"},
            {"id": 2, "key": "B", "value": "10"},
            {"id": 3, "key": "C", "value": "11"},
        ],
        correct_answer=[2],
    )
    db.add(question_revision)
    db.flush()

    question.last_revision_id = question_revision.id
    db.commit()
    db.refresh(question_revision)

    # Create test
    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()

    # Link question to test
    test_question = TestQuestion(
        test_id=test.id, question_revision_id=question_revision.id
    )
    db.add(test_question)
    db.commit()

    # Start test (creates candidate with UUID)
    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {
        "test_link_uuid": test_link.uuid,
        "device_info": "Bookmark Without Answer Device",
    }
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    # Submit bookmark with response=None (no answer, just bookmark)
    answer_payload = {
        "question_revision_id": question_revision.id,
        "response": None,
        "visited": True,
        "time_spent": 10,
        "bookmarked": True,
    }

    response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json=answer_payload,
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["candidate_test_id"] == candidate_test_id
    assert data["question_revision_id"] == question_revision.id
    assert data["response"] is None
    assert data["visited"] is True
    assert data["time_spent"] == 10
    assert data["bookmarked"] is True

    # Submit bookmark with response=None (no answer, remove bookmark)
    answer_payload = {
        "question_revision_id": question_revision.id,
        "response": None,
        "visited": True,
        "time_spent": 10,
        "bookmarked": False,
    }

    response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json=answer_payload,
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["candidate_test_id"] == candidate_test_id
    assert data["question_revision_id"] == question_revision.id
    assert data["response"] is None
    assert data["visited"] is True
    assert data["time_spent"] == 10
    assert data["bookmarked"] is False


def test_get_test_result_with_only_numerical_decimal_questions(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user = create_random_user(db)

    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        start_instructions=random_lower_string(),
        link=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        marks_level="question",
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    question = Question(organization_id=org.id)
    db.add(question)
    db.commit()
    db.refresh(question)

    decimal_q1 = QuestionRevision(
        created_by_id=user.id,
        question_id=question.id,
        question_text=random_lower_string(),
        question_type=QuestionType.numerical_decimal,
        correct_answer=3.14,
        is_mandatory=True,
        is_active=True,
        marking_scheme={"correct": 1, "wrong": 0, "skipped": 0},
    )

    decimal_q2 = QuestionRevision(
        created_by_id=user.id,
        question_id=question.id,
        question_text=random_lower_string(),
        question_type=QuestionType.numerical_decimal,
        correct_answer=5.0,
        is_mandatory=False,
        is_active=True,
        marking_scheme={"correct": 1, "wrong": 0, "skipped": 0},
    )

    db.add_all([decimal_q1, decimal_q2])
    db.commit()
    db.refresh(decimal_q1)
    db.refresh(decimal_q2)

    db.add_all(
        [
            TestQuestion(test_id=test.id, question_revision_id=decimal_q1.id),
            TestQuestion(test_id=test.id, question_revision_id=decimal_q2.id),
        ]
    )
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Test Device"},
    )
    start_data = start_response.json()
    candidate_test_id = start_data["candidate_test_id"]
    candidate_uuid = start_data["candidate_uuid"]

    answers = [
        CandidateTestAnswer(
            candidate_test_id=candidate_test_id,
            question_revision_id=decimal_q1.id,
            response=3.14,
            visited=True,
            time_spent=20,
        ),
        CandidateTestAnswer(
            candidate_test_id=candidate_test_id,
            question_revision_id=decimal_q2.id,
            response=5.0,
            visited=True,
            time_spent=20,
        ),
    ]

    db.add_all(answers)
    db.commit()

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        headers=get_user_superadmin_token,
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 200
    data = response.json()

    assert data["correct_answer"] == 2
    assert data["incorrect_answer"] == 0
    assert data["mandatory_not_attempted"] == 0
    assert data["optional_not_attempted"] == 0
    assert data["total_questions"] == 2
    assert data["marks_obtained"] == 2
    assert data["marks_maximum"] == 2


def test_submit_test_after_expiry(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    fake_current_time = datetime(2024, 5, 24, 11, 0, 0)

    with patch("app.api.routes.candidate.get_current_time") as mocked_now:
        mocked_now.return_value = fake_current_time

        user = create_random_user(db)
        test = Test(
            name=random_lower_string(),
            description=random_lower_string(),
            start_instructions=random_lower_string(),
            link=random_lower_string(),
            created_by_id=user.id,
            is_active=True,
            is_deleted=False,
            time_limit=60,
        )
        db.add(test)
        db.commit()
        db.refresh(test)

        test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
        payload = {
            "test_link_uuid": test_link.uuid,
            "device_info": random_lower_string(),
        }
        start_response = client.post(
            f"{settings.API_V1_STR}/candidate/start_test", json=payload
        )
        start_data = start_response.json()
        candidate_uuid = start_data["candidate_uuid"]
        candidate_test_id = start_data["candidate_test_id"]

        mocked_now.return_value = fake_current_time + timedelta(hours=2)

        response = client.post(
            f"{settings.API_V1_STR}/candidate/submit_test/{candidate_test_id}",
            params={"candidate_uuid": candidate_uuid},
            headers=get_user_superadmin_token,
        )

        assert response.status_code == 200


def test_submit_test_with_unanswered_mandatory_questions(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    fake_current_time = datetime(2024, 5, 24, 11, 0, 0)

    with patch("app.api.routes.candidate.get_current_time") as mocked_now:
        mocked_now.return_value = fake_current_time

        user = create_random_user(db)
        org = Organization(name=random_lower_string())
        db.add(org)
        db.commit()
        db.refresh(org)

        test = Test(
            name=random_lower_string(),
            description=random_lower_string(),
            time_limit=60,
            marks=100,
            start_instructions=random_lower_string(),
            link=random_lower_string(),
            created_by_id=user.id,
            is_active=True,
            is_deleted=False,
        )
        db.add(test)
        db.commit()
        db.refresh(test)

        revisions = []
        for i in range(3):
            question = Question(organization_id=org.id)
            db.add(question)
            db.commit()
            db.refresh(question)

            revision_data = {
                "created_by_id": user.id,
                "question_id": question.id,
                "question_text": f"Question {i + 1}",
                "question_type": QuestionType.single_choice,
                "options": [
                    {"id": 1, "key": "A", "value": "Option A"},
                    {"id": 2, "key": "B", "value": "Option B"},
                    {"id": 3, "key": "C", "value": "Option C"},
                ],
                "correct_answer": [2],
                "is_mandatory": True,
                "is_active": True,
                "is_deleted": False,
            }
            revision = QuestionRevision(**revision_data)
            db.add(revision)
            db.commit()
            db.refresh(revision)
            revisions.append(revision)

        for rev in revisions:
            test_question = TestQuestion(test_id=test.id, question_revision_id=rev.id)
            db.add(test_question)
            db.commit()

        test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
        payload = {
            "test_link_uuid": test_link.uuid,
            "device_info": random_lower_string(),
        }
        start_response = client.post(
            f"{settings.API_V1_STR}/candidate/start_test", json=payload
        )
        start_data = start_response.json()

        candidate_uuid = start_data["candidate_uuid"]
        candidate_test_id = start_data["candidate_test_id"]

        response = client.post(
            f"{settings.API_V1_STR}/candidate/submit_test/{candidate_test_id}",
            params={"candidate_uuid": candidate_uuid},
            headers=get_user_superadmin_token,
        )

        assert response.status_code == 400, response.text
        data = response.json()
        assert (
            "Cannot submit test. 3 mandatory question(s) not answered."
            in data["detail"]
        )


def test_submit_answer_blocks_update_when_reviewed(
    client: TestClient, db: SessionDep
) -> None:
    """Test that submitting an answer fails when the answer has been reviewed."""
    user = create_random_user(db)

    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
        ],
        correct_answer=[1],
    )
    db.add(question_revision)
    db.flush()

    question.last_revision_id = question_revision.id
    db.commit()
    db.refresh(question_revision)

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()

    test_question = TestQuestion(
        test_id=test.id, question_revision_id=question_revision.id
    )
    db.add(test_question)
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": random_lower_string()}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    answer_payload = {
        "question_revision_id": question_revision.id,
        "response": "[1]",
        "visited": True,
        "time_spent": 30,
    }

    response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json=answer_payload,
        params={"candidate_uuid": candidate_uuid},
    )
    assert response.status_code == 200

    answer = db.exec(
        select(CandidateTestAnswer)
        .where(CandidateTestAnswer.candidate_test_id == candidate_test_id)
        .where(CandidateTestAnswer.question_revision_id == question_revision.id)
    ).first()
    assert answer is not None
    answer.is_reviewed = True
    db.add(answer)
    db.commit()

    updated_answer_payload = {
        "question_revision_id": question_revision.id,
        "response": "[2]",
        "visited": True,
        "time_spent": 45,
    }

    response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json=updated_answer_payload,
        params={"candidate_uuid": candidate_uuid},
    )
    assert response.status_code == 403
    data = response.json()
    assert "Cannot modify answer after it has been reviewed" in data["detail"]


def test_get_test_result_with_numerical_decimal_tolerance(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    user = create_random_user(db)

    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        start_instructions=random_lower_string(),
        link=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        marks_level="question",
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    question = Question(organization_id=org.id)
    db.add(question)
    db.commit()
    db.refresh(question)

    decimal_q1 = QuestionRevision(
        created_by_id=user.id,
        question_id=question.id,
        question_text=random_lower_string(),
        question_type=QuestionType.numerical_decimal,
        correct_answer=1.5,
        is_mandatory=True,
        is_active=True,
        marking_scheme={"correct": 2, "wrong": -1, "skipped": 0},
    )

    decimal_q2 = QuestionRevision(
        created_by_id=user.id,
        question_id=question.id,
        question_text=random_lower_string(),
        question_type=QuestionType.numerical_decimal,
        correct_answer=2.0,
        is_mandatory=False,
        is_active=True,
        marking_scheme={"correct": 2, "wrong": -1, "skipped": 0},
    )

    db.add_all([decimal_q1, decimal_q2])
    db.commit()
    db.refresh(decimal_q1)
    db.refresh(decimal_q2)

    db.add_all(
        [
            TestQuestion(test_id=test.id, question_revision_id=decimal_q1.id),
            TestQuestion(test_id=test.id, question_revision_id=decimal_q2.id),
        ]
    )
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Test Device"},
    )
    start_data = start_response.json()
    candidate_test_id = start_data["candidate_test_id"]
    candidate_uuid = start_data["candidate_uuid"]

    answers = [
        CandidateTestAnswer(
            candidate_test_id=candidate_test_id,
            question_revision_id=decimal_q1.id,
            response=1.54,
            visited=True,
            time_spent=20,
        ),
        CandidateTestAnswer(
            candidate_test_id=candidate_test_id,
            question_revision_id=decimal_q2.id,
            response=2.06,
            visited=True,
            time_spent=20,
        ),
    ]

    db.add_all(answers)
    db.commit()

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        headers=get_user_superadmin_token,
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 200
    data = response.json()

    assert data["correct_answer"] == 1
    assert data["incorrect_answer"] == 1
    assert data["mandatory_not_attempted"] == 0
    assert data["optional_not_attempted"] == 0
    assert data["total_questions"] == 2
    assert data["marks_obtained"] == 1
    assert data["marks_maximum"] == 4


def test_submit_answer_saves_is_reviewed_field(
    client: TestClient, db: SessionDep
) -> None:
    """Test that is_reviewed cannot be set via the submit answer API; it always defaults to False."""
    user = create_random_user(db)

    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
        ],
        correct_answer=[1],
    )
    db.add(question_revision)
    db.flush()

    question.last_revision_id = question_revision.id
    db.commit()
    db.refresh(question_revision)

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()

    test_question = TestQuestion(
        test_id=test.id, question_revision_id=question_revision.id
    )
    db.add(test_question)
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": random_lower_string()}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    answer_payload = {
        "question_revision_id": question_revision.id,
        "response": "[1]",
        "visited": True,
        "time_spent": 30,
    }

    response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json=answer_payload,
        params={"candidate_uuid": candidate_uuid},
    )
    assert response.status_code == 200

    answer = db.exec(
        select(CandidateTestAnswer)
        .where(CandidateTestAnswer.candidate_test_id == candidate_test_id)
        .where(CandidateTestAnswer.question_revision_id == question_revision.id)
    ).first()
    assert answer is not None
    assert answer.is_reviewed is False


def test_submit_answer_is_reviewed_defaults_to_false(
    client: TestClient, db: SessionDep
) -> None:
    """Test that is_reviewed defaults to False when not provided."""
    user = create_random_user(db)

    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
        ],
        correct_answer=[1],
    )
    db.add(question_revision)
    db.flush()

    question.last_revision_id = question_revision.id
    db.commit()
    db.refresh(question_revision)

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()

    test_question = TestQuestion(
        test_id=test.id, question_revision_id=question_revision.id
    )
    db.add(test_question)
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": random_lower_string()}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    answer_payload = {
        "question_revision_id": question_revision.id,
        "response": "[2]",
        "visited": True,
        "time_spent": 30,
    }

    response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json=answer_payload,
        params={"candidate_uuid": candidate_uuid},
    )
    assert response.status_code == 200

    answer = db.exec(
        select(CandidateTestAnswer)
        .where(CandidateTestAnswer.candidate_test_id == candidate_test_id)
        .where(CandidateTestAnswer.question_revision_id == question_revision.id)
    ).first()
    assert answer is not None
    assert answer.is_reviewed is False


def test_batch_submit_blocks_update_when_reviewed(
    client: TestClient, db: SessionDep
) -> None:
    """Test that batch submit fails when any answer has been reviewed."""
    user = create_random_user(db)

    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
        ],
        correct_answer=[1],
    )
    db.add(question_revision)
    db.flush()

    question.last_revision_id = question_revision.id
    db.commit()
    db.refresh(question_revision)

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()

    test_question = TestQuestion(
        test_id=test.id, question_revision_id=question_revision.id
    )
    db.add(test_question)
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": random_lower_string()}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    batch_request = {
        "answers": [
            {
                "question_revision_id": question_revision.id,
                "response": "[2]",
                "visited": True,
                "time_spent": 30,
            }
        ]
    }

    response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answers/{candidate_test_id}",
        json=batch_request,
        params={"candidate_uuid": candidate_uuid},
    )
    assert response.status_code == 200

    answer = db.exec(
        select(CandidateTestAnswer)
        .where(CandidateTestAnswer.candidate_test_id == candidate_test_id)
        .where(CandidateTestAnswer.question_revision_id == question_revision.id)
    ).first()
    assert answer is not None
    answer.is_reviewed = True
    db.add(answer)
    db.commit()

    updated_batch_request = {
        "answers": [
            {
                "question_revision_id": question_revision.id,
                "response": "[2]",
                "visited": True,
                "time_spent": 45,
            }
        ]
    }

    response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answers/{candidate_test_id}",
        json=updated_batch_request,
        params={"candidate_uuid": candidate_uuid},
    )
    assert response.status_code == 403
    data = response.json()
    assert f"Cannot modify answer for question {question_revision.id}" in data["detail"]
    assert "after it has been reviewed" in data["detail"]


def test_get_review_feedback_during_test_with_immediate_feedback(
    client: TestClient, db: SessionDep
) -> None:
    """Test review feedback during test when show_feedback_immediately=True."""
    user = create_random_user(db)

    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
        ],
        correct_answer=[1],
        solution=random_lower_string(),
    )
    db.add(question_revision)
    db.flush()

    question.last_revision_id = question_revision.id
    db.commit()
    db.refresh(question_revision)

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
        show_feedback_immediately=True,
    )
    db.add(test)
    db.commit()

    test_question = TestQuestion(
        test_id=test.id, question_revision_id=question_revision.id
    )
    db.add(test_question)
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": random_lower_string()}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    answer_payload = {
        "question_revision_id": question_revision.id,
        "response": "[2]",
        "visited": True,
        "time_spent": 30,
    }

    client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json=answer_payload,
        params={"candidate_uuid": candidate_uuid},
    )

    response = client.get(
        f"{settings.API_V1_STR}/candidate/{candidate_test_id}/review-feedback",
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 200
    data = response.json()
    assert len(data) == 1
    assert data[0]["question_revision_id"] == question_revision.id
    assert data[0]["submitted_answer"] == "[2]"
    assert data[0]["correct_answer"] == [1]
    assert data[0]["solution"] == question_revision.solution


def test_get_review_feedback_during_test_fails_without_immediate_feedback(
    client: TestClient, db: SessionDep
) -> None:
    """Test review feedback fails during test when show_feedback_immediately=False."""
    user = create_random_user(db)

    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
        ],
        correct_answer=[1],
    )
    db.add(question_revision)
    db.flush()

    question.last_revision_id = question_revision.id
    db.commit()
    db.refresh(question_revision)

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
        show_feedback_immediately=False,
    )
    db.add(test)
    db.commit()

    test_question = TestQuestion(
        test_id=test.id, question_revision_id=question_revision.id
    )
    db.add(test_question)
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": random_lower_string()}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    response = client.get(
        f"{settings.API_V1_STR}/candidate/{candidate_test_id}/review-feedback",
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 403
    data = response.json()
    assert "Feedback is not enabled for this test during attempt" in data["detail"]


def test_get_review_feedback_after_completion_with_feedback_enabled(
    client: TestClient, db: SessionDep
) -> None:
    """Test review feedback after completion when show_feedback_on_completion=True."""
    user = create_random_user(db)

    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
        ],
        correct_answer=[1],
    )
    db.add(question_revision)
    db.flush()

    question.last_revision_id = question_revision.id
    db.commit()
    db.refresh(question_revision)

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
        show_feedback_on_completion=True,
    )
    db.add(test)
    db.commit()

    test_question = TestQuestion(
        test_id=test.id, question_revision_id=question_revision.id
    )
    db.add(test_question)
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": random_lower_string()}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    answer_payload = {
        "question_revision_id": question_revision.id,
        "response": "[2]",
        "visited": True,
        "time_spent": 30,
    }

    client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json=answer_payload,
        params={"candidate_uuid": candidate_uuid},
    )

    candidate_test = db.exec(
        select(CandidateTest).where(CandidateTest.id == candidate_test_id)
    ).first()
    assert candidate_test is not None
    candidate_test.end_time = datetime.now()
    db.add(candidate_test)
    db.commit()

    response = client.get(
        f"{settings.API_V1_STR}/candidate/{candidate_test_id}/review-feedback",
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 200
    data = response.json()
    assert len(data) == 1
    assert data[0]["question_revision_id"] == question_revision.id
    assert data[0]["submitted_answer"] == "[2]"
    assert data[0]["correct_answer"] == [1]


def test_get_review_feedback_includes_only_public_tag_types(
    client: TestClient, db: SessionDep
) -> None:
    """review-feedback exposes tags only for tag types with show_to_candidate=True."""
    user = create_random_user(db)

    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
        ],
        correct_answer=[1],
    )
    db.add(question_revision)
    db.flush()

    question.last_revision_id = question_revision.id
    db.commit()
    db.refresh(question_revision)

    public_tag_type = TagType(
        name="Difficulty",
        show_to_candidate=True,
        created_by_id=user.id,
        organization_id=org.id,
    )
    private_tag_type = TagType(
        name="Internal",
        show_to_candidate=False,
        created_by_id=user.id,
        organization_id=org.id,
    )
    db.add(public_tag_type)
    db.add(private_tag_type)
    db.commit()

    public_tag = Tag(
        name="Easy",
        tag_type_id=public_tag_type.id,
        created_by_id=user.id,
        organization_id=org.id,
    )
    private_tag = Tag(
        name="Secret",
        tag_type_id=private_tag_type.id,
        created_by_id=user.id,
        organization_id=org.id,
    )
    db.add(public_tag)
    db.add(private_tag)
    db.commit()

    db.add(QuestionTag(question_id=question.id, tag_id=public_tag.id))
    db.add(QuestionTag(question_id=question.id, tag_id=private_tag.id))
    db.commit()

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
        show_feedback_on_completion=True,
    )
    db.add(test)
    db.commit()

    test_question = TestQuestion(
        test_id=test.id, question_revision_id=question_revision.id
    )
    db.add(test_question)
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": random_lower_string()}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    answer_payload = {
        "question_revision_id": question_revision.id,
        "response": "[2]",
        "visited": True,
        "time_spent": 30,
    }

    client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json=answer_payload,
        params={"candidate_uuid": candidate_uuid},
    )

    candidate_test = db.exec(
        select(CandidateTest).where(CandidateTest.id == candidate_test_id)
    ).first()
    assert candidate_test is not None
    candidate_test.end_time = datetime.now()
    db.add(candidate_test)
    db.commit()

    response = client.get(
        f"{settings.API_V1_STR}/candidate/{candidate_test_id}/review-feedback",
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 200
    data = response.json()
    assert len(data) == 1
    assert data[0]["tags"] == [{"tag_type": "Difficulty", "tag": ["Easy"]}]


def test_get_review_feedback_after_completion_fails_without_feedback_enabled(
    client: TestClient, db: SessionDep
) -> None:
    """Test review feedback fails after completion if feedback disabled."""
    user = create_random_user(db)

    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
        ],
        correct_answer=[1],
    )
    db.add(question_revision)
    db.flush()

    question.last_revision_id = question_revision.id
    db.commit()
    db.refresh(question_revision)

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
        show_feedback_on_completion=False,
    )
    db.add(test)
    db.commit()

    test_question = TestQuestion(
        test_id=test.id, question_revision_id=question_revision.id
    )
    db.add(test_question)
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": random_lower_string()}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    candidate_test = db.exec(
        select(CandidateTest).where(CandidateTest.id == candidate_test_id)
    ).first()
    assert candidate_test is not None
    candidate_test.end_time = datetime.now()
    db.add(candidate_test)
    db.commit()

    response = client.get(
        f"{settings.API_V1_STR}/candidate/{candidate_test_id}/review-feedback",
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 403
    data = response.json()
    assert "Post-submission feedback is not enabled for this test" in data["detail"]


def test_get_review_feedback_marks_answers_as_reviewed(
    client: TestClient, db: SessionDep
) -> None:
    """Test that fetching review feedback marks answers as reviewed."""
    user = create_random_user(db)

    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
        ],
        correct_answer=[1],
    )
    db.add(question_revision)
    db.flush()

    question.last_revision_id = question_revision.id
    db.commit()
    db.refresh(question_revision)

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
        show_feedback_immediately=True,
    )
    db.add(test)
    db.commit()

    test_question = TestQuestion(
        test_id=test.id, question_revision_id=question_revision.id
    )
    db.add(test_question)
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": random_lower_string()}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    answer_payload = {
        "question_revision_id": question_revision.id,
        "response": "[2]",
        "visited": True,
        "time_spent": 30,
    }

    client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json=answer_payload,
        params={"candidate_uuid": candidate_uuid},
    )

    answer = db.exec(
        select(CandidateTestAnswer)
        .where(CandidateTestAnswer.candidate_test_id == candidate_test_id)
        .where(CandidateTestAnswer.question_revision_id == question_revision.id)
    ).first()
    assert answer is not None
    assert answer.is_reviewed is False

    response = client.get(
        f"{settings.API_V1_STR}/candidate/{candidate_test_id}/review-feedback",
        params={"candidate_uuid": candidate_uuid},
    )
    assert response.status_code == 200

    db.refresh(answer)
    assert answer.is_reviewed is True


def test_get_review_feedback_with_specific_question_ids(
    client: TestClient, db: SessionDep
) -> None:
    """Test getting review feedback for specific question revision IDs only."""
    user = create_random_user(db)

    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    question1 = Question(organization_id=org.id)
    question2 = Question(organization_id=org.id)
    db.add_all([question1, question2])
    db.flush()

    question_revision1 = QuestionRevision(
        question_id=question1.id,
        created_by_id=user.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[{"id": 1, "key": "A", "value": "Option 1"}],
        correct_answer=[1],
    )
    question_revision2 = QuestionRevision(
        question_id=question2.id,
        created_by_id=user.id,
        question_text="Question 2?",
        question_type=QuestionType.single_choice,
        options=[{"id": 1, "key": "A", "value": "Option A"}],
        correct_answer=[1],
    )
    db.add_all([question_revision1, question_revision2])
    db.flush()

    question1.last_revision_id = question_revision1.id
    question2.last_revision_id = question_revision2.id
    db.commit()
    db.refresh(question_revision1)
    db.refresh(question_revision2)

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
        show_feedback_immediately=True,
    )
    db.add(test)
    db.commit()

    db.add(TestQuestion(test_id=test.id, question_revision_id=question_revision1.id))
    db.add(TestQuestion(test_id=test.id, question_revision_id=question_revision2.id))
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": random_lower_string()}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    for qr in [question_revision1, question_revision2]:
        client.post(
            f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
            json={
                "question_revision_id": qr.id,
                "response": "[2]",
                "visited": True,
                "time_spent": 10,
            },
            params={"candidate_uuid": candidate_uuid},
        )

    response = client.get(
        f"{settings.API_V1_STR}/candidate/{candidate_test_id}/review-feedback",
        params={
            "candidate_uuid": candidate_uuid,
            "question_revision_ids": [question_revision1.id],
        },
    )

    assert response.status_code == 200
    data = response.json()
    assert len(data) == 1
    assert data[0]["question_revision_id"] == question_revision1.id

    answer1 = db.exec(
        select(CandidateTestAnswer)
        .where(CandidateTestAnswer.candidate_test_id == candidate_test_id)
        .where(CandidateTestAnswer.question_revision_id == question_revision1.id)
    ).first()
    answer2 = db.exec(
        select(CandidateTestAnswer)
        .where(CandidateTestAnswer.candidate_test_id == candidate_test_id)
        .where(CandidateTestAnswer.question_revision_id == question_revision2.id)
    ).first()

    assert answer1 is not None
    assert answer1.is_reviewed is True
    assert answer2 is not None
    assert answer2.is_reviewed is False


def test_get_review_feedback_invalid_uuid(client: TestClient, db: SessionDep) -> None:
    """Test that review feedback fails with invalid candidate UUID."""
    user = create_random_user(db)

    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[{"id": 1, "key": "A", "value": "Option 1"}],
        correct_answer=[1],
    )
    db.add(question_revision)
    db.flush()

    question.last_revision_id = question_revision.id
    db.commit()
    db.refresh(question_revision)

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
        show_feedback_immediately=True,
    )
    db.add(test)
    db.commit()

    db.add(TestQuestion(test_id=test.id, question_revision_id=question_revision.id))
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": random_lower_string()}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    candidate_test_id = start_data["candidate_test_id"]

    fake_uuid = str(uuid.uuid4())
    response = client.get(
        f"{settings.API_V1_STR}/candidate/{candidate_test_id}/review-feedback",
        params={"candidate_uuid": fake_uuid},
    )

    assert response.status_code == 404


def test_get_review_feedback_nonexistent_test(
    client: TestClient,
) -> None:
    """Test that review feedback fails when test doesn't exist."""
    fake_uuid = str(uuid.uuid4())

    response = client.get(
        f"{settings.API_V1_STR}/candidate/-99999/review-feedback",
        params={"candidate_uuid": fake_uuid},
    )

    assert response.status_code in [403, 404]


def test_get_review_feedback_unanswered_questions(
    client: TestClient, db: SessionDep
) -> None:
    """Test review feedback for questions that haven't been answered yet."""
    user = create_random_user(db)

    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[{"id": 1, "key": "A", "value": "Option 1"}],
        correct_answer=[1],
    )
    db.add(question_revision)
    db.flush()

    question.last_revision_id = question_revision.id
    db.commit()
    db.refresh(question_revision)

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
        show_feedback_immediately=True,
    )
    db.add(test)
    db.commit()

    db.add(TestQuestion(test_id=test.id, question_revision_id=question_revision.id))
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": random_lower_string()}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    response = client.get(
        f"{settings.API_V1_STR}/candidate/{candidate_test_id}/review-feedback",
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 200
    data = response.json()
    assert len(data) == 1
    assert data[0]["question_revision_id"] == question_revision.id
    assert data[0]["submitted_answer"] is None
    assert data[0]["correct_answer"] == [1]


def test_answer_cannot_be_modified_after_review_feedback(
    client: TestClient, db: SessionDep
) -> None:
    """Test that after getting review feedback, the answer cannot be modified."""
    user = create_random_user(db)

    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
        ],
        correct_answer=[1],
    )
    db.add(question_revision)
    db.flush()

    question.last_revision_id = question_revision.id
    db.commit()
    db.refresh(question_revision)

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
        show_feedback_immediately=True,
    )
    db.add(test)
    db.commit()

    db.add(TestQuestion(test_id=test.id, question_revision_id=question_revision.id))
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    payload = {"test_link_uuid": test_link.uuid, "device_info": random_lower_string()}
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test", json=payload
    )
    start_data = start_response.json()
    candidate_uuid = start_data["candidate_uuid"]
    candidate_test_id = start_data["candidate_test_id"]

    # Submit an answer
    answer_payload = {
        "question_revision_id": question_revision.id,
        "response": "[1]",
        "visited": True,
        "time_spent": 30,
    }

    client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json=answer_payload,
        params={"candidate_uuid": candidate_uuid},
    )

    response = client.get(
        f"{settings.API_V1_STR}/candidate/{candidate_test_id}/review-feedback",
        params={"candidate_uuid": candidate_uuid},
    )
    assert response.status_code == 200

    updated_answer_payload = {
        "question_revision_id": question_revision.id,
        "response": "[2]",
        "visited": True,
        "time_spent": 45,
    }

    response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
        json=updated_answer_payload,
        params={"candidate_uuid": candidate_uuid},
    )
    assert response.status_code == 403
    data = response.json()
    assert "Cannot modify answer after it has been reviewed" in data["detail"]


def test_get_review_feedback_matrix_match_correct_answer_as_json_string(
    client: TestClient, db: SessionDep
) -> None:
    """review-feedback returns correct_answer as a JSON string for matrix-match questions."""
    test, revision = create_matrix_match_test_setup(db)
    test.show_feedback_immediately = True
    db.add(test)
    db.commit()

    assert test.id is not None
    assert test.created_by_id is not None
    assert revision.id is not None
    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Test Device"},
    )
    start_data = start_response.json()
    candidate_test_id = start_data["candidate_test_id"]
    candidate_uuid = start_data["candidate_uuid"]

    candidate_response = json.dumps({"1": [10], "2": [20], "3": [30]})
    db.add(
        CandidateTestAnswer(
            candidate_test_id=candidate_test_id,
            question_revision_id=revision.id,
            response=candidate_response,
            visited=True,
            time_spent=30,
        )
    )
    db.commit()

    response = client.get(
        f"{settings.API_V1_STR}/candidate/{candidate_test_id}/review-feedback",
        params={"candidate_uuid": candidate_uuid},
    )
    data = response.json()
    assert response.status_code == 200

    assert len(data) == 1
    item = data[0]
    assert item["question_revision_id"] == revision.id
    assert item["submitted_answer"] == candidate_response
    assert isinstance(item["correct_answer"], str)
    assert json.loads(item["correct_answer"]) == MATRIX_MATCH_CORRECT_ANSWER


def test_result_includes_certificate_download_url(
    client: TestClient,
    db: SessionDep,
    get_user_superadmin_token: dict[str, str],
) -> None:
    """Result includes certificate_download_url when test has a certificate assigned."""
    user_data = get_current_user_data(client, get_user_superadmin_token)
    user_id = user_data["id"]
    organization_id = user_data["organization_id"]

    certificate = Certificate(
        name=random_lower_string(),
        description=random_lower_string(),
        organization_id=organization_id,
        created_by_id=user_id,
        url=random_lower_string(),
    )
    db.add(certificate)
    db.commit()
    db.refresh(certificate)

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        start_instructions=random_lower_string(),
        link=random_lower_string(),
        created_by_id=user_id,
        organization_id=organization_id,
        is_active=True,
        show_result=True,
        certificate_id=certificate.id,
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    question = Question(organization_id=organization_id)
    db.add(question)
    db.commit()
    db.refresh(question)

    revision = QuestionRevision(
        created_by_id=user_id,
        question_id=question.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
        ],
        correct_answer=[1],
        is_mandatory=True,
        is_active=True,
    )
    db.add(revision)
    db.commit()
    db.refresh(revision)

    db.add(TestQuestion(test_id=test.id, question_revision_id=revision.id))
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Test Device"},
    )
    assert start_response.status_code == 200
    start_data = start_response.json()
    candidate_test_id = start_data["candidate_test_id"]
    candidate_uuid = start_data["candidate_uuid"]

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        headers=get_user_superadmin_token,
        params={"candidate_uuid": candidate_uuid},
    )
    assert response.status_code == 200
    data = response.json()

    assert data["certificate_download_url"] is not None
    assert data["certificate_download_url"].startswith("/api/v1/certificate/download/")


def test_result_no_certificate_download_url_when_test_has_no_certificate(
    client: TestClient,
    db: SessionDep,
    get_user_superadmin_token: dict[str, str],
) -> None:
    """Result has certificate_download_url=None when test has no certificate assigned."""
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        start_instructions=random_lower_string(),
        link=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        show_result=True,
        certificate_id=None,
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    question = Question(organization_id=org.id)
    db.add(question)
    db.commit()
    db.refresh(question)

    revision = QuestionRevision(
        created_by_id=user.id,
        question_id=question.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
        ],
        correct_answer=[1],
        is_mandatory=True,
        is_active=True,
    )
    db.add(revision)
    db.commit()
    db.refresh(revision)

    db.add(TestQuestion(test_id=test.id, question_revision_id=revision.id))
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Test Device"},
    )
    assert start_response.status_code == 200
    start_data = start_response.json()
    candidate_test_id = start_data["candidate_test_id"]
    candidate_uuid = start_data["candidate_uuid"]

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        headers=get_user_superadmin_token,
        params={"candidate_uuid": candidate_uuid},
    )
    assert response.status_code == 200
    data = response.json()

    assert data["certificate_download_url"] is None


def test_result_certificate_token_reused_on_repeated_calls(
    client: TestClient,
    db: SessionDep,
    get_user_superadmin_token: dict[str, str],
) -> None:
    """Certificate token is identical on repeated result calls for the same candidate_test."""
    user_data = get_current_user_data(client, get_user_superadmin_token)
    user_id = user_data["id"]
    organization_id = user_data["organization_id"]

    certificate = Certificate(
        name=random_lower_string(),
        description=random_lower_string(),
        organization_id=organization_id,
        created_by_id=user_id,
        url=random_lower_string(),
    )
    db.add(certificate)
    db.commit()
    db.refresh(certificate)

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        start_instructions=random_lower_string(),
        link=random_lower_string(),
        created_by_id=user_id,
        organization_id=organization_id,
        is_active=True,
        show_result=True,
        certificate_id=certificate.id,
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    question = Question(organization_id=organization_id)
    db.add(question)
    db.commit()
    db.refresh(question)

    revision = QuestionRevision(
        created_by_id=user_id,
        question_id=question.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
        ],
        correct_answer=[1],
        is_mandatory=True,
        is_active=True,
    )
    db.add(revision)
    db.commit()
    db.refresh(revision)

    db.add(TestQuestion(test_id=test.id, question_revision_id=revision.id))
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Test Device"},
    )
    assert start_response.status_code == 200
    start_data = start_response.json()
    candidate_test_id = start_data["candidate_test_id"]
    candidate_uuid = start_data["candidate_uuid"]

    response1 = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        headers=get_user_superadmin_token,
        params={"candidate_uuid": candidate_uuid},
    )
    assert response1.status_code == 200
    url1 = response1.json()["certificate_download_url"]

    response2 = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        headers=get_user_superadmin_token,
        params={"candidate_uuid": candidate_uuid},
    )
    assert response2.status_code == 200
    url2 = response2.json()["certificate_download_url"]

    assert url1 is not None
    assert url1 == url2


def test_result_certificate_data_snapshot_persisted(
    client: TestClient,
    db: SessionDep,
    get_user_superadmin_token: dict[str, str],
) -> None:
    """Certificate data snapshot is saved to candidate_test after first result call."""
    user_data = get_current_user_data(client, get_user_superadmin_token)
    user_id = user_data["id"]
    organization_id = user_data["organization_id"]

    certificate = Certificate(
        name=random_lower_string(),
        description=random_lower_string(),
        organization_id=organization_id,
        created_by_id=user_id,
        url=random_lower_string(),
    )
    db.add(certificate)
    db.commit()
    db.refresh(certificate)

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        start_instructions=random_lower_string(),
        link=random_lower_string(),
        created_by_id=user_id,
        organization_id=organization_id,
        is_active=True,
        show_result=True,
        certificate_id=certificate.id,
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    question = Question(organization_id=organization_id)
    db.add(question)
    db.commit()
    db.refresh(question)

    revision = QuestionRevision(
        created_by_id=user_id,
        question_id=question.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
        ],
        correct_answer=[1],
        is_mandatory=True,
        is_active=True,
    )
    db.add(revision)
    db.commit()
    db.refresh(revision)

    db.add(TestQuestion(test_id=test.id, question_revision_id=revision.id))
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Test Device"},
    )
    assert start_response.status_code == 200
    start_data = start_response.json()
    candidate_test_id = start_data["candidate_test_id"]
    candidate_uuid = start_data["candidate_uuid"]

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        headers=get_user_superadmin_token,
        params={"candidate_uuid": candidate_uuid},
    )
    assert response.status_code == 200

    candidate_test = db.get(CandidateTest, candidate_test_id)
    assert candidate_test is not None
    assert candidate_test.certificate_data is not None
    assert "token" in candidate_test.certificate_data
    assert candidate_test.certificate_data["test_name"] == test.name
    assert "score" in candidate_test.certificate_data
    assert "completion_date" in candidate_test.certificate_data


def test_result_certificate_score_formatted_with_marks(
    client: TestClient,
    db: SessionDep,
    get_user_superadmin_token: dict[str, str],
) -> None:
    """Score in certificate_data is formatted as 'X.X/Y.Y (Z.Z%)' when marking scheme exists."""
    user_data = get_current_user_data(client, get_user_superadmin_token)
    user_id = user_data["id"]
    organization_id = user_data["organization_id"]

    certificate = Certificate(
        name=random_lower_string(),
        description=random_lower_string(),
        organization_id=organization_id,
        created_by_id=user_id,
        url=random_lower_string(),
    )
    db.add(certificate)
    db.commit()
    db.refresh(certificate)

    marking_scheme = {"correct": 4, "wrong": -1, "skipped": 0}
    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        start_instructions=random_lower_string(),
        link=random_lower_string(),
        created_by_id=user_id,
        organization_id=organization_id,
        is_active=True,
        show_result=True,
        certificate_id=certificate.id,
        marks_level="test",
        marking_scheme=marking_scheme,
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    question = Question(organization_id=organization_id)
    db.add(question)
    db.commit()
    db.refresh(question)

    revision = QuestionRevision(
        created_by_id=user_id,
        question_id=question.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
        ],
        correct_answer=[1],
        is_mandatory=True,
        is_active=True,
    )
    db.add(revision)
    db.commit()
    db.refresh(revision)

    db.add(TestQuestion(test_id=test.id, question_revision_id=revision.id))
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Test Device"},
    )
    assert start_response.status_code == 200
    start_data = start_response.json()
    candidate_test_id = start_data["candidate_test_id"]
    candidate_uuid = start_data["candidate_uuid"]

    client.post(
        f"{settings.API_V1_STR}/candidate/answer/{candidate_test_id}/{revision.id}",
        json={"response": "[1]"},
        params={"candidate_uuid": candidate_uuid},
    )

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        headers=get_user_superadmin_token,
        params={"candidate_uuid": candidate_uuid},
    )
    assert response.status_code == 200

    candidate_test = db.get(CandidateTest, candidate_test_id)
    assert candidate_test is not None
    assert candidate_test.certificate_data is not None
    score = candidate_test.certificate_data["score"]

    assert "/" in score
    assert "%" in score
    assert "(" in score


def test_result_certificate_score_na_when_no_questions(
    client: TestClient,
    db: SessionDep,
    get_user_superadmin_token: dict[str, str],
) -> None:
    """Score in certificate_data is 'N/A' when test has no questions (marks_maximum stays 0)."""
    user_data = get_current_user_data(client, get_user_superadmin_token)
    user_id = user_data["id"]
    organization_id = user_data["organization_id"]

    certificate = Certificate(
        name=random_lower_string(),
        description=random_lower_string(),
        organization_id=organization_id,
        created_by_id=user_id,
        url=random_lower_string(),
    )
    db.add(certificate)
    db.commit()
    db.refresh(certificate)

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        start_instructions=random_lower_string(),
        link=random_lower_string(),
        created_by_id=user_id,
        organization_id=organization_id,
        is_active=True,
        show_result=True,
        certificate_id=certificate.id,
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Test Device"},
    )
    assert start_response.status_code == 200
    start_data = start_response.json()
    candidate_test_id = start_data["candidate_test_id"]
    candidate_uuid = start_data["candidate_uuid"]

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        headers=get_user_superadmin_token,
        params={"candidate_uuid": candidate_uuid},
    )
    assert response.status_code == 200

    candidate_test = db.get(CandidateTest, candidate_test_id)
    assert candidate_test is not None
    assert candidate_test.certificate_data is not None
    assert candidate_test.certificate_data["score"] == "N/A"


def test_result_certificate_completion_date_formatted(
    client: TestClient,
    db: SessionDep,
    get_user_superadmin_token: dict[str, str],
) -> None:
    """Completion date in certificate_data is formatted as 'Month DD, YYYY' when end_time is set."""
    user_data = get_current_user_data(client, get_user_superadmin_token)
    user_id = user_data["id"]
    organization_id = user_data["organization_id"]

    certificate = Certificate(
        name=random_lower_string(),
        description=random_lower_string(),
        organization_id=organization_id,
        created_by_id=user_id,
        url=random_lower_string(),
    )
    db.add(certificate)
    db.commit()
    db.refresh(certificate)

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        start_instructions=random_lower_string(),
        link=random_lower_string(),
        created_by_id=user_id,
        organization_id=organization_id,
        is_active=True,
        show_result=True,
        certificate_id=certificate.id,
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    question = Question(organization_id=organization_id)
    db.add(question)
    db.commit()
    db.refresh(question)

    revision = QuestionRevision(
        created_by_id=user_id,
        question_id=question.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
        ],
        correct_answer=[1],
        is_mandatory=True,
        is_active=True,
    )
    db.add(revision)
    db.commit()
    db.refresh(revision)

    db.add(TestQuestion(test_id=test.id, question_revision_id=revision.id))
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Test Device"},
    )
    assert start_response.status_code == 200
    start_data = start_response.json()
    candidate_test_id = start_data["candidate_test_id"]
    candidate_uuid = start_data["candidate_uuid"]

    end_time = datetime(2025, 6, 15, 10, 30, 0)
    candidate_test = db.get(CandidateTest, candidate_test_id)
    assert candidate_test is not None
    candidate_test.end_time = end_time
    db.add(candidate_test)
    db.commit()

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        headers=get_user_superadmin_token,
        params={"candidate_uuid": candidate_uuid},
    )
    assert response.status_code == 200

    candidate_test = db.get(CandidateTest, candidate_test_id)
    assert candidate_test is not None
    assert candidate_test.certificate_data is not None
    assert candidate_test.certificate_data["completion_date"] == "June 15, 2025"


def test_result_certificate_data_includes_form_response_fields(
    client: TestClient,
    db: SessionDep,
    get_user_superadmin_token: dict[str, str],
) -> None:
    """Form response fields are resolved and included in certificate_data when test has a form."""
    user_data = get_current_user_data(client, get_user_superadmin_token)
    user_id = user_data["id"]
    organization_id = user_data["organization_id"]

    certificate = Certificate(
        name=random_lower_string(),
        description=random_lower_string(),
        organization_id=organization_id,
        created_by_id=user_id,
        url=random_lower_string(),
    )
    db.add(certificate)
    db.commit()
    db.refresh(certificate)

    form = Form(
        name=random_lower_string(),
        organization_id=organization_id,
        created_by_id=user_id,
    )
    db.add(form)
    db.commit()
    db.refresh(form)

    field = FormField(
        form_id=form.id,
        field_type=FormFieldType.TEXT,
        label="Full Name",
        name="full_name",
        order=0,
    )
    db.add(field)
    db.commit()
    db.refresh(field)

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        start_instructions=random_lower_string(),
        link=random_lower_string(),
        created_by_id=user_id,
        organization_id=organization_id,
        is_active=True,
        show_result=True,
        certificate_id=certificate.id,
        form_id=form.id,
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    question = Question(organization_id=organization_id)
    db.add(question)
    db.commit()
    db.refresh(question)

    revision = QuestionRevision(
        created_by_id=user_id,
        question_id=question.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
        ],
        correct_answer=[1],
        is_mandatory=True,
        is_active=True,
    )
    db.add(revision)
    db.commit()
    db.refresh(revision)

    db.add(TestQuestion(test_id=test.id, question_revision_id=revision.id))
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Test Device"},
    )
    assert start_response.status_code == 200
    start_data = start_response.json()
    candidate_test_id = start_data["candidate_test_id"]
    candidate_uuid = start_data["candidate_uuid"]

    form_response = FormResponse(
        candidate_test_id=candidate_test_id,
        form_id=form.id,
        responses={"full_name": "Jane Doe"},
    )
    db.add(form_response)
    db.commit()

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        headers=get_user_superadmin_token,
        params={"candidate_uuid": candidate_uuid},
    )
    assert response.status_code == 200
    candidate_test = db.get(CandidateTest, candidate_test_id)
    assert candidate_test is not None
    assert candidate_test.certificate_data is not None
    assert "full_name" in candidate_test.certificate_data
    assert candidate_test.certificate_data["full_name"] == "Jane Doe"


def test_result_certificate_data_form_fields_default_na_when_no_form_response(
    client: TestClient,
    db: SessionDep,
    get_user_superadmin_token: dict[str, str],
) -> None:
    """Form fields default to 'N/A' in certificate_data when no form response exists."""
    user_data = get_current_user_data(client, get_user_superadmin_token)
    user_id = user_data["id"]
    organization_id = user_data["organization_id"]

    certificate = Certificate(
        name=random_lower_string(),
        description=random_lower_string(),
        organization_id=organization_id,
        created_by_id=user_id,
        url=random_lower_string(),
    )
    db.add(certificate)
    db.commit()
    db.refresh(certificate)

    form = Form(
        name=random_lower_string(),
        organization_id=organization_id,
        created_by_id=user_id,
    )
    db.add(form)
    db.commit()
    db.refresh(form)

    field = FormField(
        form_id=form.id,
        field_type=FormFieldType.TEXT,
        label="City",
        name="city",
        order=0,
    )
    db.add(field)
    db.commit()
    db.refresh(field)

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        start_instructions=random_lower_string(),
        link=random_lower_string(),
        created_by_id=user_id,
        organization_id=organization_id,
        is_active=True,
        show_result=True,
        certificate_id=certificate.id,
        form_id=form.id,
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    question = Question(organization_id=organization_id)
    db.add(question)
    db.commit()
    db.refresh(question)

    revision = QuestionRevision(
        created_by_id=user_id,
        question_id=question.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
        ],
        correct_answer=[1],
        is_mandatory=True,
        is_active=True,
    )
    db.add(revision)
    db.commit()
    db.refresh(revision)

    db.add(TestQuestion(test_id=test.id, question_revision_id=revision.id))
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Test Device"},
    )
    assert start_response.status_code == 200
    start_data = start_response.json()
    candidate_test_id = start_data["candidate_test_id"]
    candidate_uuid = start_data["candidate_uuid"]

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        headers=get_user_superadmin_token,
        params={"candidate_uuid": candidate_uuid},
    )
    assert response.status_code == 200

    candidate_test = db.get(CandidateTest, candidate_test_id)
    assert candidate_test is not None
    assert candidate_test.certificate_data is not None
    assert "city" in candidate_test.certificate_data
    assert candidate_test.certificate_data["city"] == "N/A"


def test_result_certificate_data_not_set_when_no_certificate(
    client: TestClient,
    db: SessionDep,
    get_user_superadmin_token: dict[str, str],
) -> None:
    """certificate_data remains None when test has no certificate assigned."""
    user_data = get_current_user_data(client, get_user_superadmin_token)
    user_id = user_data["id"]
    organization_id = user_data["organization_id"]

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        start_instructions=random_lower_string(),
        link=random_lower_string(),
        created_by_id=user_id,
        organization_id=organization_id,
        is_active=True,
        show_result=True,
        certificate_id=None,
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    question = Question(organization_id=organization_id)
    db.add(question)
    db.commit()
    db.refresh(question)

    revision = QuestionRevision(
        created_by_id=user_id,
        question_id=question.id,
        question_text=random_lower_string(),
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "Option 1"},
            {"id": 2, "key": "B", "value": "Option 2"},
        ],
        correct_answer=[1],
        is_mandatory=True,
        is_active=True,
    )
    db.add(revision)
    db.commit()
    db.refresh(revision)

    db.add(TestQuestion(test_id=test.id, question_revision_id=revision.id))
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Test Device"},
    )
    assert start_response.status_code == 200
    start_data = start_response.json()
    candidate_test_id = start_data["candidate_test_id"]
    candidate_uuid = start_data["candidate_uuid"]

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        headers=get_user_superadmin_token,
        params={"candidate_uuid": candidate_uuid},
    )
    assert response.status_code == 200

    candidate_test = db.get(CandidateTest, candidate_test_id)
    assert candidate_test is not None
    assert candidate_test.certificate_data is None


def test_get_test_result_matrix_match_all_rows_correct(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    """Candidate matches all rows correctly → counted as correct, full marks awarded."""
    test, revision = create_matrix_match_test_setup(db)

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Test Device"},
    )
    start_data = start_response.json()
    candidate_test_id = start_data["candidate_test_id"]
    candidate_uuid = start_data["candidate_uuid"]

    db.add(
        CandidateTestAnswer(
            candidate_test_id=candidate_test_id,
            question_revision_id=revision.id,
            response=json.dumps(MATRIX_MATCH_CORRECT_ANSWER),
            visited=True,
            time_spent=30,
        )
    )
    db.commit()

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        headers=get_user_superadmin_token,
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["correct_answer"] == 1
    assert data["incorrect_answer"] == 0
    assert data["mandatory_not_attempted"] == 0
    assert data["total_questions"] == 1
    assert data["marks_obtained"] == 4
    assert data["marks_maximum"] == 4


def test_get_test_result_matrix_match_all_rows_incorrect(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    """Candidate selects wrong columns for all rows → counted as incorrect, wrong marks applied."""
    test, revision = create_matrix_match_test_setup(db)

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Test Device"},
    )
    start_data = start_response.json()
    candidate_test_id = start_data["candidate_test_id"]
    candidate_uuid = start_data["candidate_uuid"]

    wrong_response = {"1": [30], "2": [10], "3": [20]}
    db.add(
        CandidateTestAnswer(
            candidate_test_id=candidate_test_id,
            question_revision_id=revision.id,
            response=json.dumps(wrong_response),
            visited=True,
            time_spent=30,
        )
    )
    db.commit()

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        headers=get_user_superadmin_token,
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["correct_answer"] == 0
    assert data["incorrect_answer"] == 1
    assert data["total_questions"] == 1
    assert data["marks_obtained"] == -1
    assert data["marks_maximum"] == 4


def test_get_test_result_matrix_match_not_attempted(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    """Candidate does not answer the matrix-match question → counted as mandatory not attempted."""
    test, revision = create_matrix_match_test_setup(db)

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Test Device"},
    )
    start_data = start_response.json()
    candidate_test_id = start_data["candidate_test_id"]
    candidate_uuid = start_data["candidate_uuid"]

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        headers=get_user_superadmin_token,
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["correct_answer"] == 0
    assert data["incorrect_answer"] == 0
    assert data["mandatory_not_attempted"] == 1
    assert data["total_questions"] == 1
    assert data["marks_obtained"] == 0
    assert data["marks_maximum"] == 4


def test_get_test_result_matrix_match_partial_marks(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    """Candidate matches only some rows correctly → partial marks awarded when partial scheme is set."""
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        start_instructions=random_lower_string(),
        link=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        marks_level="question",
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    question = Question(organization_id=org.id)
    db.add(question)
    db.commit()
    db.refresh(question)

    partial_marking_scheme = {
        "correct": 4,
        "wrong": -1,
        "skipped": 0,
        "partial": {
            "correct_answers": [
                {"num_correct_selected": 1, "marks": 1},
                {"num_correct_selected": 2, "marks": 2},
            ]
        },
    }

    revision = QuestionRevision(
        created_by_id=user.id,
        question_id=question.id,
        question_text=random_lower_string(),
        question_type=QuestionType.matrix_match,
        options=MATRIX_MATCH_OPTIONS,
        correct_answer=MATRIX_MATCH_CORRECT_ANSWER,
        is_mandatory=True,
        is_active=True,
        marking_scheme=partial_marking_scheme,
    )
    db.add(revision)
    db.commit()
    db.refresh(revision)

    db.add(TestQuestion(test_id=test.id, question_revision_id=revision.id))
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Test Device"},
    )
    start_data = start_response.json()
    candidate_test_id = start_data["candidate_test_id"]
    candidate_uuid = start_data["candidate_uuid"]

    partial_response = {"1": [10, 20], "2": [30], "3": [30]}
    db.add(
        CandidateTestAnswer(
            candidate_test_id=candidate_test_id,
            question_revision_id=revision.id,
            response=json.dumps(partial_response),
            visited=True,
            time_spent=30,
        )
    )
    db.commit()

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        headers=get_user_superadmin_token,
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["correct_answer"] == 0
    assert data["partially_correct"] == 1
    assert data["incorrect_answer"] == 0
    assert data["total_questions"] == 1
    assert data["marks_obtained"] == 2
    assert data["marks_maximum"] == 4


def test_get_test_result_matrix_match_invalid_response(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    """Candidate submits a non-JSON / non-dict response → counted as incorrect."""
    test, revision = create_matrix_match_test_setup(db)

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Test Device"},
    )
    start_data = start_response.json()
    candidate_test_id = start_data["candidate_test_id"]
    candidate_uuid = start_data["candidate_uuid"]

    db.add(
        CandidateTestAnswer(
            candidate_test_id=candidate_test_id,
            question_revision_id=revision.id,
            response="not-valid-json",
            visited=True,
            time_spent=10,
        )
    )
    db.commit()

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        headers=get_user_superadmin_token,
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["correct_answer"] == 0
    assert data["incorrect_answer"] == 1
    assert data["total_questions"] == 1
    assert data["marks_obtained"] == -1
    assert data["marks_maximum"] == 4


def test_get_test_result_matrix_match_mixed_correct_and_incorrect(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    """Two matrix-match questions: one answered correctly, one incorrectly."""
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        start_instructions=random_lower_string(),
        link=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        marks_level="question",
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    question = Question(organization_id=org.id)
    db.add(question)
    db.commit()
    db.refresh(question)

    marking_scheme = {"correct": 4, "wrong": -1, "skipped": 0}

    revision_1 = QuestionRevision(
        created_by_id=user.id,
        question_id=question.id,
        question_text=random_lower_string(),
        question_type=QuestionType.matrix_match,
        options=MATRIX_MATCH_OPTIONS,
        correct_answer=MATRIX_MATCH_CORRECT_ANSWER,
        is_mandatory=True,
        is_active=True,
        marking_scheme=marking_scheme,
    )
    revision_2 = QuestionRevision(
        created_by_id=user.id,
        question_id=question.id,
        question_text=random_lower_string(),
        question_type=QuestionType.matrix_match,
        options=MATRIX_MATCH_OPTIONS,
        correct_answer=MATRIX_MATCH_CORRECT_ANSWER,
        is_mandatory=True,
        is_active=True,
        marking_scheme=marking_scheme,
    )
    db.add_all([revision_1, revision_2])
    db.commit()
    db.refresh(revision_1)
    db.refresh(revision_2)

    db.add_all(
        [
            TestQuestion(test_id=test.id, question_revision_id=revision_1.id),
            TestQuestion(test_id=test.id, question_revision_id=revision_2.id),
        ]
    )
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Test Device"},
    )
    start_data = start_response.json()
    candidate_test_id = start_data["candidate_test_id"]
    candidate_uuid = start_data["candidate_uuid"]

    db.add_all(
        [
            CandidateTestAnswer(
                candidate_test_id=candidate_test_id,
                question_revision_id=revision_1.id,
                response=json.dumps(MATRIX_MATCH_CORRECT_ANSWER),
                visited=True,
                time_spent=30,
            ),
            CandidateTestAnswer(
                candidate_test_id=candidate_test_id,
                question_revision_id=revision_2.id,
                response=json.dumps({"1": [30], "2": [10], "3": [20]}),
                visited=True,
                time_spent=30,
            ),
        ]
    )
    db.commit()

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        headers=get_user_superadmin_token,
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["correct_answer"] == 1
    assert data["incorrect_answer"] == 1
    assert data["mandatory_not_attempted"] == 0
    assert data["total_questions"] == 2
    assert data["marks_obtained"] == 3
    assert data["marks_maximum"] == 8


def test_get_test_result_matrix_match_without_json_dumps(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    test, revision = create_matrix_match_test_setup(db)

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Test Device"},
    )
    start_data = start_response.json()
    candidate_test_id = start_data["candidate_test_id"]
    candidate_uuid = start_data["candidate_uuid"]

    db.add(
        CandidateTestAnswer(
            candidate_test_id=candidate_test_id,
            question_revision_id=revision.id,
            response=str(MATRIX_MATCH_CORRECT_ANSWER),
            visited=True,
            time_spent=30,
        )
    )
    db.commit()

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        headers=get_user_superadmin_token,
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["correct_answer"] == 0
    assert data["incorrect_answer"] == 1
    assert data["marks_obtained"] == -1


def test_get_test_result_matrix_match_partial_one_correct_one_wrong_column(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    test, revision = create_matrix_match_test_setup(db, correct_answer={"1": [20, 30]})

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Test Device"},
    )
    start_data = start_response.json()
    candidate_test_id = start_data["candidate_test_id"]
    candidate_uuid = start_data["candidate_uuid"]

    db.add(
        CandidateTestAnswer(
            candidate_test_id=candidate_test_id,
            question_revision_id=revision.id,
            response=json.dumps({"1": [30, 10]}),
            visited=True,
            time_spent=30,
        )
    )
    db.commit()

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        headers=get_user_superadmin_token,
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["correct_answer"] == 0
    assert data["incorrect_answer"] == 1
    assert data["total_questions"] == 1
    assert data["marks_obtained"] == -1
    assert data["marks_maximum"] == 4


def test_get_test_result_matrix_match_partial_only_one_column_of_two_submitted(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    test, revision = create_matrix_match_test_setup(db, correct_answer={"1": [20, 30]})

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Test Device"},
    )
    start_data = start_response.json()
    candidate_test_id = start_data["candidate_test_id"]
    candidate_uuid = start_data["candidate_uuid"]

    db.add(
        CandidateTestAnswer(
            candidate_test_id=candidate_test_id,
            question_revision_id=revision.id,
            response=json.dumps({"1": [10]}),
            visited=True,
            time_spent=30,
        )
    )
    db.commit()

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        headers=get_user_superadmin_token,
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["correct_answer"] == 0
    assert data["incorrect_answer"] == 1
    assert data["total_questions"] == 1
    assert data["marks_obtained"] == -1
    assert data["marks_maximum"] == 4


def test_get_test_result_matrix_match_partial_scheme_with_wrong_column_in_row(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    partial_marking_scheme = {
        "correct": 4,
        "wrong": -1,
        "skipped": 0,
        "partial": {
            "correct_answers": [
                {"num_correct_selected": 1, "marks": 1},
                {"num_correct_selected": 2, "marks": 2},
            ]
        },
    }
    correct_answer = {"1": [20, 30], "2": [20], "3": [30]}
    test, revision = create_matrix_match_test_setup(
        db, marking_scheme=partial_marking_scheme, correct_answer=correct_answer
    )

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Test Device"},
    )
    start_data = start_response.json()
    candidate_test_id = start_data["candidate_test_id"]
    candidate_uuid = start_data["candidate_uuid"]

    db.add(
        CandidateTestAnswer(
            candidate_test_id=candidate_test_id,
            question_revision_id=revision.id,
            response=json.dumps({"1": [30, 10], "2": [20], "3": [30]}),
            visited=True,
            time_spent=30,
        )
    )
    db.commit()

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        headers=get_user_superadmin_token,
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["correct_answer"] == 0
    assert data["partially_correct"] == 1
    assert data["incorrect_answer"] == 0
    assert data["total_questions"] == 1
    assert data["marks_obtained"] == 2
    assert data["marks_maximum"] == 4


MATRIX_RATING_OPTIONS = {
    "rows": {
        "label": "Subjects",
        "items": [
            {"id": 1, "key": "math", "value": "Math"},
            {"id": 2, "key": "physics", "value": "Physics"},
            {"id": 3, "key": "chemistry", "value": "Chemistry"},
        ],
    },
    "columns": {
        "label": "Difficulty Rating",
        "items": [
            {"id": 1, "key": "1", "value": "Very difficult"},
            {"id": 2, "key": "2", "value": "Manageable"},
            {"id": 3, "key": "3", "value": "Very easy"},
        ],
    },
}

# A valid response: each row ID mapped to a selected column ID
MATRIX_RATING_RESPONSE = {"1": 2, "2": 3, "3": 1}


def create_matrix_rating_test_setup(
    session: SessionDep,
    marking_scheme: dict[str, Any] | None = None,
) -> tuple[Test, QuestionRevision]:
    if marking_scheme is None:
        marking_scheme = {"correct": 4, "wrong": -1, "skipped": 0}

    user = create_random_user(session)

    org = Organization(name=random_lower_string())
    session.add(org)
    session.commit()
    session.refresh(org)

    test = Test(
        name=random_lower_string(),
        description=random_lower_string(),
        time_limit=60,
        marks=100,
        start_instructions=random_lower_string(),
        link=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        marks_level="question",
    )
    session.add(test)
    session.commit()
    session.refresh(test)

    question = Question(organization_id=org.id)
    session.add(question)
    session.commit()
    session.refresh(question)

    revision = QuestionRevision(
        created_by_id=user.id,
        question_id=question.id,
        question_text=random_lower_string(),
        question_type=QuestionType.matrix_rating,
        options=MATRIX_RATING_OPTIONS,
        correct_answer=None,
        is_mandatory=True,
        is_active=True,
        marking_scheme=marking_scheme,
    )
    session.add(revision)
    session.commit()
    session.refresh(revision)

    session.add(TestQuestion(test_id=test.id, question_revision_id=revision.id))
    session.commit()

    return test, revision


def test_get_test_result_matrix_rating_attempted(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    """Candidate submits any response for matrix-rating → counted as correct, full marks awarded."""
    test, revision = create_matrix_rating_test_setup(db)

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Test Device"},
    )
    start_data = start_response.json()
    candidate_test_id = start_data["candidate_test_id"]
    candidate_uuid = start_data["candidate_uuid"]

    db.add(
        CandidateTestAnswer(
            candidate_test_id=candidate_test_id,
            question_revision_id=revision.id,
            response=json.dumps(MATRIX_RATING_RESPONSE),
            visited=True,
            time_spent=30,
        )
    )
    db.commit()

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        headers=get_user_superadmin_token,
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["correct_answer"] == 1
    assert data["incorrect_answer"] == 0
    assert data["mandatory_not_attempted"] == 0
    assert data["total_questions"] == 1
    assert data["marks_obtained"] == 4
    assert data["marks_maximum"] == 4


def test_get_test_result_matrix_rating_not_attempted(
    client: TestClient, db: SessionDep, get_user_superadmin_token: dict[str, str]
) -> None:
    """Candidate does not answer the matrix-rating question → counted as mandatory not attempted."""
    test, revision = create_matrix_rating_test_setup(db)

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Test Device"},
    )
    start_data = start_response.json()
    candidate_test_id = start_data["candidate_test_id"]
    candidate_uuid = start_data["candidate_uuid"]

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        headers=get_user_superadmin_token,
        params={"candidate_uuid": candidate_uuid},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["correct_answer"] == 0
    assert data["incorrect_answer"] == 0
    assert data["mandatory_not_attempted"] == 1
    assert data["total_questions"] == 1
    assert data["marks_obtained"] == 0
    assert data["marks_maximum"] == 4


# ---------------------------------------------------------------------------
# POST /candidate/start_test — test_link_uuid payload
# ---------------------------------------------------------------------------


def test_start_test_invalid_uuid(client: TestClient) -> None:
    """start_test returns 404 when the test_link_uuid does not exist."""
    payload = {"test_link_uuid": str(uuid.uuid4()), "device_info": "Chrome"}
    response = client.post(f"{settings.API_V1_STR}/candidate/start_test", json=payload)
    assert response.status_code == 404
    assert response.json()["detail"] == "Test Link Not Found"


def test_start_test_stores_admin_id(client: TestClient, db: SessionDep) -> None:
    """admin_id on the CandidateTest matches the admin from the TestLink used."""
    user = create_random_user(db)
    assert user.id is not None

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    test_link = get_test_link(db, test_id=test.id, admin_id=user.id)

    response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Test Device"},
    )
    assert response.status_code == 200
    data = response.json()

    candidate_test = db.get(CandidateTest, data["candidate_test_id"])
    assert candidate_test is not None
    assert candidate_test.admin_id == user.id


def test_start_test_rejects_anonymous_for_external_login_org(
    client: TestClient, db: SessionDep
) -> None:
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    assert org.id is not None
    enable_external_org_login(db, organization_id=org.id)

    user = create_random_user(db, organization_id=org.id)
    assert user.id is not None
    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        organization_id=org.id,
    )
    db.add(test)
    db.commit()
    db.refresh(test)
    test_link = get_test_link(db, test_id=test.id, admin_id=user.id)

    response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Browser"},
    )

    assert response.status_code == 403
    assert (
        response.json()["detail"] == "Please open this test from your student portal."
    )


def test_public_test_info_flags_orgs_that_block_anonymous_starts(
    client: TestClient, db: SessionDep
) -> None:
    """The landing payload says so up front, so the client need not offer a start.

    Without this the candidate only learns they came the wrong way after
    filling in the pre-test form.
    """
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    assert org.id is not None

    user = create_random_user(db, organization_id=org.id)
    assert user.id is not None
    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        organization_id=org.id,
    )
    db.add(test)
    db.commit()
    db.refresh(test)
    test_link = get_test_link(db, test_id=test.id, admin_id=user.id)

    # Default settings: anonymous starts are allowed.
    before = client.get(f"{settings.API_V1_STR}/test/public/{test_link.uuid}")
    assert before.status_code == 200
    assert before.json()["blocks_anonymous_start"] is False

    enable_external_org_login(db, organization_id=org.id)

    after = client.get(f"{settings.API_V1_STR}/test/public/{test_link.uuid}")
    assert after.status_code == 200
    assert after.json()["blocks_anonymous_start"] is True


def test_anonymous_start_test_leaves_external_identifier_null(
    client: TestClient, db: SessionDep
) -> None:
    """The QR/anonymous flow must be untouched: no external_identifier is stored."""
    user = create_random_user(db)
    assert user.id is not None
    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
    )
    db.add(test)
    db.commit()
    db.refresh(test)
    test_link = get_test_link(db, test_id=test.id, admin_id=user.id)

    response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Browser"},
    )

    assert response.status_code == 200
    candidate_test = db.get(CandidateTest, response.json()["candidate_test_id"])
    assert candidate_test is not None
    candidate = db.get(Candidate, candidate_test.candidate_id)
    assert candidate is not None
    assert candidate.external_identifier is None


def test_external_provision_requires_sashakt_auth(
    client: TestClient, db: SessionDep
) -> None:
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    assert org.id is not None
    enable_external_org_login(db, organization_id=org.id)

    user = create_random_user(db, organization_id=org.id)
    assert user.id is not None
    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        organization_id=org.id,
    )
    db.add(test)
    db.commit()
    db.refresh(test)
    test_link = get_test_link(db, test_id=test.id, admin_id=user.id)

    response = client.post(
        f"{settings.API_V1_STR}/candidate/external/provision",
        json={
            "test_link_uuid": test_link.uuid,
            "external_identifier": "375220",
        },
    )

    assert response.status_code == 401
    assert response.json()["detail"] == "Not authenticated"

    response = client.post(
        f"{settings.API_V1_STR}/candidate/external/provision",
        json={
            "test_link_uuid": test_link.uuid,
            "external_identifier": "375220",
        },
        headers={"Authorization": "Bearer wrong-token"},
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "Could not validate credentials"


def test_external_provision_requires_external_login_enabled(
    client: TestClient, db: SessionDep
) -> None:
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    assert org.id is not None

    user = create_random_user(db, organization_id=org.id)
    assert user.id is not None
    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        organization_id=org.id,
    )
    db.add(test)
    db.commit()
    db.refresh(test)
    test_link = get_test_link(db, test_id=test.id, admin_id=user.id)
    token_headers = authentication_token_from_email(
        client=client, email=user.email, db=db
    )

    response = client.post(
        f"{settings.API_V1_STR}/candidate/external/provision",
        json={
            "test_link_uuid": test_link.uuid,
            "external_identifier": "375220",
        },
        headers=token_headers,
    )

    assert response.status_code == 403
    assert response.json()["detail"] == (
        "External login is not enabled for this organization"
    )


def test_external_provision_and_start_resume_same_attempt(
    client: TestClient, db: SessionDep
) -> None:
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    assert org.id is not None
    enable_external_org_login(db, organization_id=org.id)

    user = create_random_user(db, organization_id=org.id)
    assert user.id is not None
    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        organization_id=org.id,
    )
    db.add(test)
    db.commit()
    db.refresh(test)
    test_link = get_test_link(db, test_id=test.id, admin_id=user.id)
    token_headers = authentication_token_from_email(
        client=client, email=user.email, db=db
    )

    provision_response = client.post(
        f"{settings.API_V1_STR}/candidate/external/provision",
        json={
            "test_link_uuid": test_link.uuid,
            "external_identifier": "375220",
        },
        headers=token_headers,
    )
    assert provision_response.status_code == 200
    candidate_uuid = provision_response.json()["candidate_uuid"]

    # Provisioning only resolves the candidate; no attempt exists yet.
    assert (
        db.exec(
            select(CandidateTest)
            .join(Candidate)
            .where(CandidateTest.test_id == test.id)
            .where(Candidate.identity == uuid.UUID(candidate_uuid))
        ).first()
        is None
    )

    def start() -> dict[str, Any]:
        response = client.post(
            f"{settings.API_V1_STR}/candidate/start_test",
            params={"candidate_uuid": candidate_uuid},
            json={"test_link_uuid": test_link.uuid, "device_info": "Mobile"},
        )
        assert response.status_code == 200
        data: dict[str, Any] = response.json()
        return data

    # The first start creates the attempt; starting again resolves the same one.
    first = start()
    candidate_test = db.get(CandidateTest, first["candidate_test_id"])
    assert candidate_test is not None
    assert candidate_test.test_id == test.id
    assert first["is_resumed"] is False
    # Launching again finds the existing attempt, which is exactly a resume.
    assert start() == {**first, "is_resumed": True}


def test_external_provision_resumes_position_and_answers_cross_device(
    client: TestClient, db: SessionDep
) -> None:
    """The genuine cross-device story: an external user starts a test on one
    device (answers a question, navigates), then logs in from another device.
    Re-provisioning the same external_identifier returns the *same* candidate and
    in-progress attempt, and the resume payload carries the saved position and
    answers — so external login + maintain-candidate-state compose end to end.
    """
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    assert org.id is not None
    enable_external_org_login(db, organization_id=org.id)

    user = create_random_user(db, organization_id=org.id)
    assert user.id is not None

    revision_one = create_single_choice_question_revision(
        db,
        user_id=user.id,
        organization_id=org.id,
        question_text="Q1",
        correct_answer=1,
    )
    revision_two = create_single_choice_question_revision(
        db,
        user_id=user.id,
        organization_id=org.id,
        question_text="Q2",
        correct_answer=2,
    )
    assert revision_one.id is not None and revision_two.id is not None

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        organization_id=org.id,
    )
    db.add(test)
    db.commit()
    db.refresh(test)
    for revision in (revision_one, revision_two):
        db.add(TestQuestion(test_id=test.id, question_revision_id=revision.id))
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=user.id)
    token_headers = authentication_token_from_email(
        client=client, email=user.email, db=db
    )
    external_identifier = "375220"

    def portal_launch() -> dict[str, Any]:
        """Provision the candidate, then start the test as the webapp does."""
        provision = client.post(
            f"{settings.API_V1_STR}/candidate/external/provision",
            json={
                "test_link_uuid": test_link.uuid,
                "external_identifier": external_identifier,
            },
            headers=token_headers,
        )
        assert provision.status_code == 200
        started = client.post(
            f"{settings.API_V1_STR}/candidate/start_test",
            params={"candidate_uuid": provision.json()["candidate_uuid"]},
            json={"test_link_uuid": test_link.uuid},
        )
        assert started.status_code == 200
        data: dict[str, Any] = started.json()
        return data

    # --- device A: portal launch starts the attempt ---
    launch = portal_launch()
    candidate_test_id = launch["candidate_test_id"]
    candidate_uuid = launch["candidate_uuid"]

    # device A: answer Q1 and navigate to Q2
    assert (
        client.post(
            f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
            json={
                "question_revision_id": revision_one.id,
                "response": "[1]",
                "visited": True,
                "time_spent": 30,
                "bookmarked": True,
            },
            params={"candidate_uuid": candidate_uuid},
        ).status_code
        == 200
    )
    assert (
        client.patch(
            f"{settings.API_V1_STR}/candidate/current_position/{candidate_test_id}",
            json={"current_question_revision_id": revision_two.id},
            params={"candidate_uuid": candidate_uuid},
        ).status_code
        == 200
    )

    # --- device B: same external user logs in again -> same candidate + attempt ---
    # Same candidate + attempt reused, and reported as a resume this time.
    assert portal_launch() == {**launch, "is_resumed": True}

    # device B: resume payload carries the saved position and answers
    resume = client.get(
        f"{settings.API_V1_STR}/candidate/test_questions/{candidate_test_id}",
        params={"candidate_uuid": candidate_uuid},
    )
    assert resume.status_code == 200
    body = resume.json()
    assert body["candidate_test"]["current_question_revision_id"] == revision_two.id

    saved = {a["question_revision_id"]: a for a in body["saved_answers"]}
    assert saved[revision_one.id]["response"] == "[1]"
    assert saved[revision_one.id]["visited"] is True
    assert saved[revision_one.id]["time_spent"] == 30
    assert saved[revision_one.id]["bookmarked"] is True
    # Not reviewed -> the correct answer is never leaked on resume.
    assert saved[revision_one.id]["is_reviewed"] is False
    assert saved[revision_one.id]["correct_answer"] is None


def test_external_start_reports_submitted_attempt(
    client: TestClient, db: SessionDep
) -> None:
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    assert org.id is not None
    enable_external_org_login(db, organization_id=org.id)

    user = create_random_user(db, organization_id=org.id)
    assert user.id is not None
    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        organization_id=org.id,
    )
    db.add(test)
    db.commit()
    db.refresh(test)
    test_link = get_test_link(db, test_id=test.id, admin_id=user.id)
    token_headers = authentication_token_from_email(
        client=client, email=user.email, db=db
    )

    provision_response = client.post(
        f"{settings.API_V1_STR}/candidate/external/provision",
        json={
            "test_link_uuid": test_link.uuid,
            "external_identifier": "375220",
        },
        headers=token_headers,
    )
    assert provision_response.status_code == 200
    candidate_uuid = provision_response.json()["candidate_uuid"]

    started = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        params={"candidate_uuid": candidate_uuid},
        json={"test_link_uuid": test_link.uuid, "device_info": "Portal"},
    )
    assert started.status_code == 200
    assert started.json()["is_submitted"] is False

    candidate_test = db.get(CandidateTest, started.json()["candidate_test_id"])
    assert candidate_test is not None
    candidate_test.is_submitted = True
    db.add(candidate_test)
    db.commit()

    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        params={"candidate_uuid": candidate_uuid},
        json={
            "test_link_uuid": test_link.uuid,
            "device_info": "Mobile",
        },
    )

    assert start_response.status_code == 200
    assert start_response.json()["is_submitted"] is True


def test_external_provision_reuses_same_candidate_across_tests(
    client: TestClient, db: SessionDep
) -> None:
    """Same external user taking two different tests reuses one candidate."""
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    assert org.id is not None
    enable_external_org_login(db, organization_id=org.id)

    user = create_random_user(db, organization_id=org.id)
    assert user.id is not None
    test_a = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        organization_id=org.id,
    )
    test_b = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        organization_id=org.id,
    )
    db.add(test_a)
    db.add(test_b)
    db.commit()
    db.refresh(test_a)
    db.refresh(test_b)
    test_a_link = get_test_link(db, test_id=test_a.id, admin_id=user.id)
    test_b_link = get_test_link(db, test_id=test_b.id, admin_id=user.id)
    token_headers = authentication_token_from_email(
        client=client, email=user.email, db=db
    )

    external_identifier = "375220"

    def portal_launch(link_uuid: str) -> dict[str, Any]:
        provision = client.post(
            f"{settings.API_V1_STR}/candidate/external/provision",
            json={
                "test_link_uuid": link_uuid,
                "external_identifier": external_identifier,
            },
            headers=token_headers,
        )
        assert provision.status_code == 200
        started = client.post(
            f"{settings.API_V1_STR}/candidate/start_test",
            params={"candidate_uuid": provision.json()["candidate_uuid"]},
            json={"test_link_uuid": link_uuid, "device_info": "Portal"},
        )
        assert started.status_code == 200
        data: dict[str, Any] = started.json()
        return data

    first_data = portal_launch(test_a_link.uuid)
    second_data = portal_launch(test_b_link.uuid)

    # Same recurring user -> same candidate, but a distinct attempt per test.
    assert second_data["candidate_uuid"] == first_data["candidate_uuid"]
    assert second_data["candidate_test_id"] != first_data["candidate_test_id"]

    second_candidate_test = db.get(CandidateTest, second_data["candidate_test_id"])
    first_candidate_test = db.get(CandidateTest, first_data["candidate_test_id"])
    assert second_candidate_test is not None
    assert first_candidate_test is not None
    assert second_candidate_test.candidate_id == first_candidate_test.candidate_id
    assert second_candidate_test.test_id == test_b.id


def test_external_provision_is_idempotent_for_same_user_and_test(
    client: TestClient, db: SessionDep
) -> None:
    """Re-provisioning the same (external user, test) returns the same attempt."""
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    assert org.id is not None
    enable_external_org_login(db, organization_id=org.id)

    user = create_random_user(db, organization_id=org.id)
    assert user.id is not None
    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        organization_id=org.id,
    )
    db.add(test)
    db.commit()
    db.refresh(test)
    test_link = get_test_link(db, test_id=test.id, admin_id=user.id)
    token_headers = authentication_token_from_email(
        client=client, email=user.email, db=db
    )

    def portal_launch() -> dict[str, Any]:
        provision = client.post(
            f"{settings.API_V1_STR}/candidate/external/provision",
            json={
                "test_link_uuid": test_link.uuid,
                "external_identifier": "375220",
            },
            headers=token_headers,
        )
        assert provision.status_code == 200
        started = client.post(
            f"{settings.API_V1_STR}/candidate/start_test",
            params={"candidate_uuid": provision.json()["candidate_uuid"]},
            json={"test_link_uuid": test_link.uuid, "device_info": "Portal"},
        )
        assert started.status_code == 200
        data: dict[str, Any] = started.json()
        return data

    first_data = portal_launch()
    second_data = portal_launch()

    assert second_data["candidate_uuid"] == first_data["candidate_uuid"]
    assert second_data["candidate_test_id"] == first_data["candidate_test_id"]


def test_external_provision_distinct_users_get_distinct_candidates(
    client: TestClient, db: SessionDep
) -> None:
    """Two different external users on the same test get different candidates."""
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    assert org.id is not None
    enable_external_org_login(db, organization_id=org.id)

    user = create_random_user(db, organization_id=org.id)
    assert user.id is not None
    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        organization_id=org.id,
    )
    db.add(test)
    db.commit()
    db.refresh(test)
    test_link = get_test_link(db, test_id=test.id, admin_id=user.id)
    token_headers = authentication_token_from_email(
        client=client, email=user.email, db=db
    )

    first_data = client.post(
        f"{settings.API_V1_STR}/candidate/external/provision",
        json={"test_link_uuid": test_link.uuid, "external_identifier": "111"},
        headers=token_headers,
    ).json()
    second_data = client.post(
        f"{settings.API_V1_STR}/candidate/external/provision",
        json={"test_link_uuid": test_link.uuid, "external_identifier": "222"},
        headers=token_headers,
    ).json()

    assert first_data["candidate_uuid"] != second_data["candidate_uuid"]


def test_external_provision_stores_and_refreshes_attributes(
    client: TestClient, db: SessionDep
) -> None:
    """Attributes are stored on first launch and refreshed on later ones.

    They are display-only, so a renamed student is picked up next time, while a
    launch that sends none leaves what was already stored untouched.
    """
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    assert org.id is not None
    enable_external_org_login(db, organization_id=org.id)

    user = create_random_user(db, organization_id=org.id)
    assert user.id is not None
    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        organization_id=org.id,
    )
    db.add(test)
    db.commit()
    db.refresh(test)
    test_link = get_test_link(db, test_id=test.id, admin_id=user.id)
    token_headers = authentication_token_from_email(
        client=client, email=user.email, db=db
    )

    def provision(attributes: dict[str, Any] | None) -> str:
        payload: dict[str, Any] = {
            "test_link_uuid": test_link.uuid,
            "external_identifier": "375220",
        }
        if attributes is not None:
            payload["external_attributes"] = attributes
        response = client.post(
            f"{settings.API_V1_STR}/candidate/external/provision",
            json=payload,
            headers=token_headers,
        )
        assert response.status_code == 200
        candidate_uuid: str = response.json()["candidate_uuid"]
        return candidate_uuid

    def stored(candidate_uuid: str) -> dict[str, Any] | None:
        candidate = db.exec(
            select(Candidate).where(Candidate.identity == uuid.UUID(candidate_uuid))
        ).one()
        db.refresh(candidate)
        attributes: dict[str, Any] | None = candidate.external_attributes
        return attributes

    first_uuid = provision({"name": "Asha", "display_id": "STU-1"})
    assert stored(first_uuid) == {"name": "Asha", "display_id": "STU-1"}

    # Same external user, renamed upstream: the attributes are replaced, and the
    # candidate is still the same one.
    second_uuid = provision({"name": "Asha Kumari", "display_id": "STU-1"})
    assert second_uuid == first_uuid
    assert stored(second_uuid) == {"name": "Asha Kumari", "display_id": "STU-1"}

    # A launch that sends no attributes must not wipe the stored ones.
    third_uuid = provision(None)
    assert third_uuid == first_uuid
    assert stored(third_uuid) == {"name": "Asha Kumari", "display_id": "STU-1"}


def test_external_provision_persists_attribute_type_change(
    client: TestClient, db: SessionDep
) -> None:
    """A refresh that only changes a value's JSON type is still written.

    {"enrolled": True} == {"enrolled": 1} in Python, so without flagging the
    column as modified the second launch would be silently skipped.
    """
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    assert org.id is not None
    enable_external_org_login(db, organization_id=org.id)

    user = create_random_user(db, organization_id=org.id)
    assert user.id is not None
    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        organization_id=org.id,
    )
    db.add(test)
    db.commit()
    db.refresh(test)
    test_link = get_test_link(db, test_id=test.id, admin_id=user.id)
    token_headers = authentication_token_from_email(
        client=client, email=user.email, db=db
    )

    def provision(attributes: dict[str, Any]) -> str:
        response = client.post(
            f"{settings.API_V1_STR}/candidate/external/provision",
            json={
                "test_link_uuid": test_link.uuid,
                "external_identifier": "375225",
                "external_attributes": attributes,
            },
            headers=token_headers,
        )
        assert response.status_code == 200
        candidate_uuid: str = response.json()["candidate_uuid"]
        return candidate_uuid

    provision({"enrolled": True})
    candidate_uuid = provision({"enrolled": 1})

    candidate = db.exec(
        select(Candidate).where(Candidate.identity == uuid.UUID(candidate_uuid))
    ).one()
    db.refresh(candidate)
    assert candidate.external_attributes is not None
    value = candidate.external_attributes["enrolled"]
    assert value == 1
    assert type(value) is int


def test_external_provision_without_attributes_stores_none(
    client: TestClient, db: SessionDep
) -> None:
    """The field is optional: omitting it leaves the candidate's attributes unset."""
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    assert org.id is not None
    enable_external_org_login(db, organization_id=org.id)

    user = create_random_user(db, organization_id=org.id)
    assert user.id is not None
    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        organization_id=org.id,
    )
    db.add(test)
    db.commit()
    db.refresh(test)
    test_link = get_test_link(db, test_id=test.id, admin_id=user.id)
    token_headers = authentication_token_from_email(
        client=client, email=user.email, db=db
    )

    response = client.post(
        f"{settings.API_V1_STR}/candidate/external/provision",
        json={"test_link_uuid": test_link.uuid, "external_identifier": "375221"},
        headers=token_headers,
    )

    assert response.status_code == 200
    candidate = db.exec(
        select(Candidate).where(
            Candidate.identity == uuid.UUID(response.json()["candidate_uuid"])
        )
    ).one()
    assert candidate.external_attributes is None


def _setup_external_result_test(
    client: TestClient, db: SessionDep, *, external_login: bool = True
) -> tuple[str, dict[str, str]]:
    """Create an org with a one-question test, external login on by default.

    Returns the test link UUID and the token headers to provision with.
    """
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    assert org.id is not None
    if external_login:
        enable_external_org_login(db, organization_id=org.id)

    user = create_random_user(db, organization_id=org.id)
    assert user.id is not None
    revision = create_single_choice_question_revision(
        db,
        user_id=user.id,
        organization_id=org.id,
        question_text="External result question",
        correct_answer=1,
    )
    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        organization_id=org.id,
    )
    db.add(test)
    db.commit()
    db.refresh(test)
    db.add(TestQuestion(test_id=test.id, question_revision_id=revision.id))
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=user.id)
    token_headers = authentication_token_from_email(
        client=client, email=user.email, db=db
    )
    return test_link.uuid, token_headers


def _provision_start_and_get_result(
    client: TestClient,
    test_link_uuid: str,
    token_headers: dict[str, str],
    external_identifier: str,
    external_attributes: dict[str, Any] | None,
) -> dict[str, Any]:
    """Provision an external candidate, start the test, and fetch its result."""
    payload: dict[str, Any] = {
        "test_link_uuid": test_link_uuid,
        "external_identifier": external_identifier,
    }
    if external_attributes is not None:
        payload["external_attributes"] = external_attributes
    provision_response = client.post(
        f"{settings.API_V1_STR}/candidate/external/provision",
        json=payload,
        headers=token_headers,
    )
    assert provision_response.status_code == 200
    candidate_uuid = provision_response.json()["candidate_uuid"]

    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        params={"candidate_uuid": candidate_uuid},
        json={"test_link_uuid": test_link_uuid, "device_info": "Mobile"},
    )
    assert start_response.status_code == 200
    candidate_test_id = start_response.json()["candidate_test_id"]

    result_response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        params={"candidate_uuid": candidate_uuid},
    )
    assert result_response.status_code == 200
    data: dict[str, Any] = result_response.json()
    return data


def test_result_includes_external_attributes(
    client: TestClient, db: SessionDep
) -> None:
    """The result page gets the attributes sent at provision time, as given."""
    test_link_uuid, token_headers = _setup_external_result_test(client, db)
    attributes = {
        "name": "Asha",
        "display_id": "STU-1",
        "school": {"name": "GHS Pune", "batch": 2026},
    }

    data = _provision_start_and_get_result(
        client, test_link_uuid, token_headers, "375230", attributes
    )

    assert data["external_identifier"] == "375230"
    assert data["external_attributes"] == attributes


def test_result_reflects_refreshed_external_attributes(
    client: TestClient, db: SessionDep
) -> None:
    """A later launch with new attributes updates what the result returns, and a
    launch without attributes keeps showing the last ones sent."""
    test_link_uuid, token_headers = _setup_external_result_test(client, db)

    first = _provision_start_and_get_result(
        client,
        test_link_uuid,
        token_headers,
        "375231",
        {"name": "Asha", "display_id": "STU-1"},
    )
    assert first["external_attributes"] == {"name": "Asha", "display_id": "STU-1"}

    renamed = _provision_start_and_get_result(
        client,
        test_link_uuid,
        token_headers,
        "375231",
        {"name": "Asha Kumari", "display_id": "STU-1"},
    )
    assert renamed["external_attributes"] == {
        "name": "Asha Kumari",
        "display_id": "STU-1",
    }

    omitted = _provision_start_and_get_result(
        client, test_link_uuid, token_headers, "375231", None
    )
    assert omitted["external_attributes"] == {
        "name": "Asha Kumari",
        "display_id": "STU-1",
    }


def test_result_external_attributes_null_when_not_sent(
    client: TestClient, db: SessionDep
) -> None:
    """An external candidate provisioned without attributes gets null, not {}."""
    test_link_uuid, token_headers = _setup_external_result_test(client, db)

    data = _provision_start_and_get_result(
        client, test_link_uuid, token_headers, "375232", None
    )

    assert data["external_identifier"] == "375232"
    assert data["external_attributes"] is None


def test_result_external_attributes_null_for_anonymous_candidate(
    client: TestClient, db: SessionDep
) -> None:
    """Anonymous (QR) candidates have no external attributes on their result."""
    test_link_uuid, _ = _setup_external_result_test(client, db, external_login=False)

    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link_uuid, "device_info": "Browser"},
    )
    assert start_response.status_code == 200
    start_data = start_response.json()

    result_response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{start_data['candidate_test_id']}",
        params={"candidate_uuid": start_data["candidate_uuid"]},
    )

    assert result_response.status_code == 200
    data = result_response.json()
    assert data["external_identifier"] is None
    assert data["external_attributes"] is None


def test_external_start_gives_a_separate_attempt_per_test(
    client: TestClient, db: SessionDep
) -> None:
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    assert org.id is not None
    enable_external_org_login(db, organization_id=org.id)

    user = create_random_user(db, organization_id=org.id)
    assert user.id is not None
    test_a = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        organization_id=org.id,
    )
    test_b = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        organization_id=org.id,
    )
    db.add(test_a)
    db.add(test_b)
    db.commit()
    db.refresh(test_a)
    db.refresh(test_b)
    test_a_link = get_test_link(db, test_id=test_a.id, admin_id=user.id)
    test_b_link = get_test_link(db, test_id=test_b.id, admin_id=user.id)
    token_headers = authentication_token_from_email(
        client=client, email=user.email, db=db
    )

    provision_response = client.post(
        f"{settings.API_V1_STR}/candidate/external/provision",
        json={
            "test_link_uuid": test_a_link.uuid,
            "external_identifier": "375220",
        },
        headers=token_headers,
    )
    assert provision_response.status_code == 200
    candidate_uuid = provision_response.json()["candidate_uuid"]

    def start(link_uuid: str) -> dict[str, Any]:
        response = client.post(
            f"{settings.API_V1_STR}/candidate/start_test",
            params={"candidate_uuid": candidate_uuid},
            json={"test_link_uuid": link_uuid, "device_info": "Mobile"},
        )
        assert response.status_code == 200
        data: dict[str, Any] = response.json()
        return data

    # The candidate belongs to the organization, not to one test, so they may
    # start another of its tests — each with its own attempt.
    attempt_a = start(test_a_link.uuid)
    attempt_b = start(test_b_link.uuid)
    assert attempt_a["candidate_test_id"] != attempt_b["candidate_test_id"]

    candidate_test_b = db.get(CandidateTest, attempt_b["candidate_test_id"])
    assert candidate_test_b is not None
    assert candidate_test_b.test_id == test_b.id


def test_start_test_resume_requires_external_login_enabled(
    client: TestClient, db: SessionDep
) -> None:
    """candidate_uuid resume is rejected when the org has external login disabled."""
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    assert org.id is not None

    user = create_random_user(db, organization_id=org.id)
    assert user.id is not None
    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        organization_id=org.id,
    )
    db.add(test)
    db.commit()
    db.refresh(test)
    test_link = get_test_link(db, test_id=test.id, admin_id=user.id)

    candidate = Candidate(identity=uuid.uuid4(), organization_id=org.id)
    db.add(candidate)
    db.commit()
    db.refresh(candidate)
    create_test_candidate_test(
        db, admin_id=user.id, test_id=test.id, candidate_id=candidate.id
    )

    response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        params={"candidate_uuid": str(candidate.identity)},
        json={"test_link_uuid": test_link.uuid, "device_info": "Mobile"},
    )

    assert response.status_code == 403
    assert (
        response.json()["detail"]
        == "External login is not enabled for this organization"
    )


def test_start_test_resume_unknown_candidate_uuid(
    client: TestClient, db: SessionDep
) -> None:
    """A candidate_uuid that was never provisioned resumes to a 404."""
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    assert org.id is not None
    enable_external_org_login(db, organization_id=org.id)

    user = create_random_user(db, organization_id=org.id)
    assert user.id is not None
    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        organization_id=org.id,
    )
    db.add(test)
    db.commit()
    db.refresh(test)
    test_link = get_test_link(db, test_id=test.id, admin_id=user.id)

    response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        params={"candidate_uuid": str(uuid.uuid4())},
        json={"test_link_uuid": test_link.uuid, "device_info": "Mobile"},
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "Candidate not found or invalid UUID"


def test_start_test_anonymous_allowed_when_anonymous_starts_not_blocked(
    client: TestClient, db: SessionDep
) -> None:
    """Anonymous starts (no candidate_uuid) still work when external login is
    enabled but block_anonymous_starts is off."""
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    assert org.id is not None
    enable_external_org_login(db, organization_id=org.id)

    settings_row = db.exec(
        select(OrganizationSettings).where(
            OrganizationSettings.organization_id == org.id
        )
    ).first()
    assert settings_row is not None
    payload = OrganizationSettingsPayload.model_validate(settings_row.settings)
    payload.external_login.value.block_anonymous_starts = False
    settings_row.settings = payload.model_dump(mode="json")
    db.add(settings_row)
    db.commit()

    user = create_random_user(db, organization_id=org.id)
    assert user.id is not None
    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        organization_id=org.id,
    )
    db.add(test)
    db.commit()
    db.refresh(test)
    test_link = get_test_link(db, test_id=test.id, admin_id=user.id)

    response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Browser"},
    )

    assert response.status_code == 200
    candidate_test = db.get(CandidateTest, response.json()["candidate_test_id"])
    assert candidate_test is not None
    candidate = db.get(Candidate, candidate_test.candidate_id)
    assert candidate is not None
    assert candidate.external_identifier is None


def test_start_test_resume_respects_start_window(
    client: TestClient, db: SessionDep
) -> None:
    """Resuming via candidate_uuid still enforces the test's start_time window."""
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    assert org.id is not None
    enable_external_org_login(db, organization_id=org.id)

    user = create_random_user(db, organization_id=org.id)
    assert user.id is not None
    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        organization_id=org.id,
        start_time=datetime(2025, 7, 6, 12, 30, 0),
    )
    db.add(test)
    db.commit()
    db.refresh(test)
    test_link = get_test_link(db, test_id=test.id, admin_id=user.id)

    candidate = Candidate(
        identity=uuid.uuid4(), organization_id=org.id, external_identifier="375220"
    )
    db.add(candidate)
    db.commit()
    db.refresh(candidate)
    create_test_candidate_test(
        db, admin_id=user.id, test_id=test.id, candidate_id=candidate.id
    )

    fake_now = datetime(2025, 7, 5, 12, 0, 0)
    with patch("app.api.routes.candidate.get_current_time", return_value=fake_now):
        response = client.post(
            f"{settings.API_V1_STR}/candidate/start_test",
            params={"candidate_uuid": str(candidate.identity)},
            json={"test_link_uuid": test_link.uuid, "device_info": "Mobile"},
        )

    assert response.status_code == 400
    assert "Test has not started yet" in response.json()["detail"]


# ---------------------------------------------------------------------------
# GET /candidate/test_questions — link field
# ---------------------------------------------------------------------------


def test_get_test_questions_returns_link(client: TestClient, db: SessionDep) -> None:
    """test_questions response includes the link UUID of the TestLink used to start."""
    user = create_random_user(db)
    assert user.id is not None

    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text="What is 1+1?",
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "1"},
            {"id": 2, "key": "B", "value": "2"},
        ],
        correct_answer=[2],
    )
    db.add(question_revision)
    db.flush()
    question.last_revision_id = question_revision.id
    db.commit()
    db.refresh(question_revision)

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        organization_id=org.id,
    )
    db.add(test)
    db.commit()

    db.add(TestQuestion(test_id=test.id, question_revision_id=question_revision.id))
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=user.id)
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Test Device"},
    )
    assert start_response.status_code == 200
    start_data = start_response.json()

    response = client.get(
        f"{settings.API_V1_STR}/candidate/test_questions/{start_data['candidate_test_id']}",
        params={"candidate_uuid": start_data["candidate_uuid"]},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["link"] == test_link.uuid


# ---------------------------------------------------------------------------
# POST /candidate/submit_test — admin_id in response
# ---------------------------------------------------------------------------


def test_submit_test_returns_admin_id(client: TestClient, db: SessionDep) -> None:
    """submit_test response includes the admin_id from the TestLink used to start."""
    user = create_random_user(db)
    assert user.id is not None

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    test_link = get_test_link(db, test_id=test.id, admin_id=user.id)
    start_response = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Test Device"},
    )
    assert start_response.status_code == 200
    start_data = start_response.json()
    candidate_test_id = start_data["candidate_test_id"]
    candidate_uuid = start_data["candidate_uuid"]

    response = client.post(
        f"{settings.API_V1_STR}/candidate/submit_test/{candidate_test_id}",
        params={"candidate_uuid": candidate_uuid},
    )
    assert response.status_code == 200
    assert response.json()["admin_id"] == user.id


# ---------------------------------------------------------------------------
# Helpers shared by the partial-update test cases below
# ---------------------------------------------------------------------------


def _setup_candidate_test_with_single_choice_question(
    client: TestClient, db: SessionDep
) -> tuple[int, str, int]:
    """
    Creates a test with one single-choice question, starts the test, and
    returns (candidate_test_id, candidate_uuid, question_revision_id).
    """
    user = create_random_user(db)

    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()

    question = Question(organization_id=org.id)
    db.add(question)
    db.flush()

    question_revision = QuestionRevision(
        question_id=question.id,
        created_by_id=user.id,
        question_text="What is 2+2?",
        question_type=QuestionType.single_choice,
        options=[
            {"id": 1, "key": "A", "value": "4"},
            {"id": 2, "key": "B", "value": "5"},
        ],
        correct_answer=[1],
    )
    db.add(question_revision)
    db.flush()

    question.last_revision_id = question_revision.id
    db.commit()
    db.refresh(question_revision)

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()

    db.add(TestQuestion(test_id=test.id, question_revision_id=question_revision.id))
    db.commit()

    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid},
    )
    assert start.status_code == 200
    data = start.json()
    assert question_revision.id is not None
    return (
        int(data["candidate_test_id"]),
        str(data["candidate_uuid"]),
        question_revision.id,
    )


def test_submit_answer_time_only_preserves_response(
    client: TestClient, db: SessionDep
) -> None:
    """Sending only time_spent (no response key) must not overwrite the saved response."""
    candidate_test_id, candidate_uuid, qr_id = (
        _setup_candidate_test_with_single_choice_question(client, db)
    )
    url = f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}"
    params = {"candidate_uuid": candidate_uuid}

    r = client.post(
        url,
        json={"question_revision_id": qr_id, "response": "[1]", "time_spent": 10},
        params=params,
    )
    assert r.status_code == 200

    r = client.post(
        url, json={"question_revision_id": qr_id, "time_spent": 99}, params=params
    )
    assert r.status_code == 200
    assert r.json()["response"] == "[1]"
    assert r.json()["time_spent"] == 99
    assert r.json()["visited"] is True


def test_submit_answer_bookmarked_only_preserves_response(
    client: TestClient, db: SessionDep
) -> None:
    """Sending only bookmarked (no response key) must not overwrite the saved response."""
    candidate_test_id, candidate_uuid, qr_id = (
        _setup_candidate_test_with_single_choice_question(client, db)
    )
    url = f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}"
    params = {"candidate_uuid": candidate_uuid}

    r = client.post(
        url, json={"question_revision_id": qr_id, "response": "[1]"}, params=params
    )
    assert r.status_code == 200

    r = client.post(
        url, json={"question_revision_id": qr_id, "bookmarked": True}, params=params
    )
    assert r.status_code == 200
    assert r.json()["response"] == "[1]"
    assert r.json()["bookmarked"] is True
    assert r.json()["visited"] is True


def test_submit_answer_explicit_null_response_clears_it(
    client: TestClient, db: SessionDep
) -> None:
    """Sending response=null explicitly must clear the saved response."""
    candidate_test_id, candidate_uuid, qr_id = (
        _setup_candidate_test_with_single_choice_question(client, db)
    )
    url = f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}"
    params = {"candidate_uuid": candidate_uuid}

    r = client.post(
        url, json={"question_revision_id": qr_id, "response": "[1]"}, params=params
    )
    assert r.status_code == 200

    r = client.post(
        url, json={"question_revision_id": qr_id, "response": None}, params=params
    )
    assert r.status_code == 200
    assert r.json()["response"] is None
    assert r.json()["visited"] is True


def test_submit_answer_visited_defaults_to_true(
    client: TestClient, db: SessionDep
) -> None:
    """visited defaults to True — omitting it on create and update still yields True."""
    candidate_test_id, candidate_uuid, qr_id = (
        _setup_candidate_test_with_single_choice_question(client, db)
    )
    url = f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}"
    params = {"candidate_uuid": candidate_uuid}

    # Create without visited
    r = client.post(url, json={"question_revision_id": qr_id}, params=params)
    assert r.status_code == 200
    assert r.json()["visited"] is True

    # Update without visited — preserved as True
    r = client.post(
        url, json={"question_revision_id": qr_id, "time_spent": 5}, params=params
    )
    assert r.status_code == 200
    assert r.json()["visited"] is True


def _start_candidate_test(
    client: TestClient, db: SessionDep, test: Test
) -> tuple[int, str]:
    assert test.id is not None
    test_link = get_test_link(db, test_id=test.id, admin_id=test.created_by_id)
    start_data = client.post(
        f"{settings.API_V1_STR}/candidate/start_test",
        json={"test_link_uuid": test_link.uuid, "device_info": "Test Device"},
    ).json()
    return start_data["candidate_test_id"], start_data["candidate_uuid"]


def test_result_multi_choice_fully_correct_is_correct_not_partial(
    client: TestClient, db: SessionDep
) -> None:
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    assert user.id is not None

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
        marks_level="question",
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    question = Question(organization_id=org.id)
    db.add(question)
    db.commit()
    db.refresh(question)
    revision = QuestionRevision(
        created_by_id=user.id,
        question_id=question.id,
        question_text=random_lower_string(),
        question_type=QuestionType.multi_choice,
        options=[
            {"id": 1, "key": "A", "value": "A"},
            {"id": 2, "key": "B", "value": "B"},
            {"id": 3, "key": "C", "value": "C"},
        ],
        correct_answer=[1, 2],
        is_mandatory=True,
        is_active=True,
        marking_scheme={
            "correct": 4,
            "wrong": -1,
            "skipped": 0,
            "partial": {"correct_answers": [{"num_correct_selected": 1, "marks": 1}]},
        },
    )
    db.add(revision)
    db.commit()
    db.refresh(revision)
    db.add(TestQuestion(test_id=test.id, question_revision_id=revision.id))
    db.commit()

    candidate_test_id, candidate_uuid = _start_candidate_test(client, db, test)
    db.add(
        CandidateTestAnswer(
            candidate_test_id=candidate_test_id,
            question_revision_id=revision.id,
            response=[1, 2],
        )
    )
    db.commit()

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        params={"candidate_uuid": candidate_uuid},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["correct_answer"] == 1
    assert data["partially_correct"] == 0
    assert data["incorrect_answer"] == 0
    assert data["marks_obtained"] == 4
    assert data["sections"] is None


def test_result_numerical_invalid_and_wrong_responses_are_incorrect(
    client: TestClient, db: SessionDep
) -> None:
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    assert user.id is not None

    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
        marks_level="question",
    )
    db.add(test)
    db.commit()
    db.refresh(test)

    revisions = []
    for question_type, correct_answer in [
        (QuestionType.numerical_integer, 4),
        (QuestionType.numerical_integer, 4),
        (QuestionType.numerical_integer, 4),
        (QuestionType.numerical_decimal, 3.14),
    ]:
        question = Question(organization_id=org.id)
        db.add(question)
        db.commit()
        db.refresh(question)
        revision = QuestionRevision(
            created_by_id=user.id,
            question_id=question.id,
            question_text=random_lower_string(),
            question_type=question_type,
            correct_answer=correct_answer,
            is_mandatory=True,
            is_active=True,
            marking_scheme={"correct": 2, "wrong": -1, "skipped": 0},
        )
        db.add(revision)
        db.commit()
        db.refresh(revision)
        db.add(TestQuestion(test_id=test.id, question_revision_id=revision.id))
        db.commit()
        revisions.append(revision)

    candidate_test_id, candidate_uuid = _start_candidate_test(client, db, test)
    # Non-numeric text, a non-integer for an integer question, a correct integer,
    # and a decimal outside the tolerance.
    for revision, response in zip(revisions, ["abc", 4.5, 4, 9.99], strict=True):
        db.add(
            CandidateTestAnswer(
                candidate_test_id=candidate_test_id,
                question_revision_id=revision.id,
                response=response,
            )
        )
    db.commit()

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        params={"candidate_uuid": candidate_uuid},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["correct_answer"] == 1
    assert data["incorrect_answer"] == 3
    assert data["partially_correct"] == 0
    assert data["marks_obtained"] == -1  # 2 - 1 - 1 - 1
    assert data["marks_maximum"] == 8


def test_result_matrix_match_response_missing_expected_row_is_incorrect(
    client: TestClient, db: SessionDep
) -> None:
    test, revision = create_matrix_match_test_setup(db)
    candidate_test_id, candidate_uuid = _start_candidate_test(client, db, test)

    # Row 1 is right, rows 2 and 3 are absent from the response.
    db.add(
        CandidateTestAnswer(
            candidate_test_id=candidate_test_id,
            question_revision_id=revision.id,
            response=json.dumps({"1": [10, 20]}),
        )
    )
    db.commit()

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        params={"candidate_uuid": candidate_uuid},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["correct_answer"] == 0
    assert data["partially_correct"] == 0
    assert data["incorrect_answer"] == 1
    assert data["marks_obtained"] == -1


def test_result_section_with_nothing_attempted_has_zero_rates(
    client: TestClient, db: SessionDep
) -> None:
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    assert user.id is not None
    assert org.id is not None

    revision = create_single_choice_question_revision(
        db,
        user_id=user.id,
        organization_id=org.id,
        question_text="Never answered",
        correct_answer=1,
        marking_scheme=None,
    )
    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()
    db.refresh(test)
    section = QuestionSet(
        test_id=test.id,
        title="Untouched",
        display_order=1,
        max_questions_allowed_to_attempt=1,
        marking_scheme={"correct": 2, "wrong": -1, "skipped": 0},
    )
    db.add(section)
    db.commit()
    db.refresh(section)
    db.add(
        TestQuestion(
            test_id=test.id,
            question_revision_id=revision.id,
            question_set_id=section.id,
        )
    )
    db.commit()

    candidate_test_id, candidate_uuid = _start_candidate_test(client, db, test)
    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        params={"candidate_uuid": candidate_uuid},
    )
    assert response.status_code == 200
    [section_result] = response.json()["sections"]
    assert section_result["total_questions"] == 1
    assert section_result["attempted"] == 0
    assert section_result["attempt_rate"] == 0.0
    assert section_result["accuracy"] == 0.0
    assert section_result["marks_obtained"] == 0.0
    assert section_result["marks_maximum"] == 2.0


def test_result_section_attempt_rate_uses_limit_and_is_capped(
    client: TestClient, db: SessionDep
) -> None:
    user = create_random_user(db)
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    assert user.id is not None
    assert org.id is not None

    revisions = [
        create_single_choice_question_revision(
            db,
            user_id=user.id,
            organization_id=org.id,
            question_text=f"Question {index}",
            correct_answer=1,
            marking_scheme=None,
        )
        for index in range(3)
    ]
    test = Test(
        name=random_lower_string(),
        created_by_id=user.id,
        is_active=True,
        link=random_lower_string(),
    )
    db.add(test)
    db.commit()
    db.refresh(test)
    section = QuestionSet(
        test_id=test.id,
        title="Choose two",
        display_order=1,
        max_questions_allowed_to_attempt=2,
        marking_scheme={"correct": 1, "wrong": 0, "skipped": 0},
    )
    db.add(section)
    db.commit()
    db.refresh(section)
    for revision in revisions:
        db.add(
            TestQuestion(
                test_id=test.id,
                question_revision_id=revision.id,
                question_set_id=section.id,
            )
        )
    db.commit()

    candidate_test_id, candidate_uuid = _start_candidate_test(client, db, test)
    for revision in revisions[:2]:
        answer_response = client.post(
            f"{settings.API_V1_STR}/candidate/submit_answer/{candidate_test_id}",
            json={
                "question_revision_id": revision.id,
                "response": "[1]",
                "visited": True,
                "time_spent": 10,
            },
            params={"candidate_uuid": candidate_uuid},
        )
        assert answer_response.status_code == 200

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        params={"candidate_uuid": candidate_uuid},
    )
    assert response.status_code == 200
    [section_result] = response.json()["sections"]
    assert section_result["total_questions"] == 3
    assert section_result["attempted"] == 2
    assert section_result["attempt_rate"] == 100.0

    section.max_questions_allowed_to_attempt = 1
    db.add(section)
    db.commit()

    response = client.get(
        f"{settings.API_V1_STR}/candidate/result/{candidate_test_id}",
        params={"candidate_uuid": candidate_uuid},
    )
    assert response.status_code == 200
    [section_result] = response.json()["sections"]
    assert section_result["attempt_rate"] == 100.0
