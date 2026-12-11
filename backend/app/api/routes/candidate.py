import json
import math
import random
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from sqlalchemy.orm.attributes import flag_modified
from sqlmodel import and_, col, not_, select

from app.api.deps import CurrentUser, SessionDep, permission_dependency
from app.api.routes.question import (
    enrich_media_with_signed_urls,
    enrich_options_with_signed_urls,
    get_gcs_service_for_org,
)
from app.api.routes.utils import get_current_time
from app.core.candidate import get_time_taken_seconds
from app.core.certificate_token import generate_certificate_token
from app.core.config import TOLERANCE
from app.core.question_sets import (
    build_assigned_question_membership,
    build_question_set_id_map,
    get_effective_marking_scheme,
    group_question_ids_by_set,
    is_attempted_response,
    is_sectioned_test,
    normalize_question_set_ids,
)
from app.core.roles import is_location_scoped_role
from app.crud import organization_settings as crud_settings
from app.models import (
    BatchAnswerSubmitRequest,
    Candidate,
    CandidateAnswerSubmitRequest,
    CandidateCreate,
    CandidatePublic,
    CandidateTest,
    CandidateTestAnswer,
    CandidateTestAnswerCreate,
    CandidateTestAnswerPublic,
    CandidateTestAnswerUpdate,
    CandidateTestCreate,
    CandidateTestPublic,
    CandidateTestUpdate,
    CandidateUpdate,
    Message,
    QuestionCandidatePublic,
    QuestionRevision,
    QuestionSet,
    QuestionSetCandidatePublic,
    Test,
    TestCandidatePublic,
    TestQuestion,
)
from app.models.candidate import (
    CandidatePositionUpdateRequest,
    CandidateReviewResponse,
    CandidateReviewTag,
    CandidateSavedAnswer,
    CandidateTimerEventType,
    CandidateTimerSyncRequest,
    DeleteCandidate,
    ExternalProvisionRequest,
    ExternalProvisionResponse,
    OverallTestAnalyticsResponse,
    Result,
    SectionResult,
    StartTestRequest,
    StartTestResponse,
    TestStatusSummary,
)
from app.models.form import FormResponse
from app.models.question import (
    Question,
    QuestionTag,
    QuestionType,
)
from app.models.tag import Tag, TagType
from app.models.test import OMRMode, TestDistrict, TestLink, TestState, TestTag
from app.models.user import User
from app.models.utils import CorrectAnswerType, MarkingScheme, TimeLeft
from app.services.certificate_tokens import resolve_form_response_values
from app.services.organization_nomenclature import resolve_nomenclature_for_test
from app.services.organization_settings_mapper import (
    check_org_time_window,
    get_effective_test_flags,
)
from app.services.storage.gcs import GCSStorageService

router = APIRouter(prefix="/candidate", tags=["Candidate"])
router_candidate_test = APIRouter(prefix="/candidate_test", tags=["Candidate Test"])
router_candidate_test_answer = APIRouter(
    prefix="/candidate_test_answer", tags=["Candidate-Test Answer"]
)

HEARTBEAT_STALE_THRESHOLD = timedelta(seconds=20)


def validate_subjective_answer_limit(
    answer_limit: int,
    response: str | None,
) -> None:
    """
    Validates the response length for a subjective question.
    Assumes answer_limit is provided (not None).
    """
    if response and len(response) > answer_limit:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Answer exceeds character limit of "
                f"{answer_limit}. "
                f"Current length: {len(response)}"
            ),
        )


def is_candidate_test_expired(
    candidate_test: CandidateTest,
    *,
    test: Test,
    time_now: datetime | None = None,
) -> bool:
    if not candidate_test or not candidate_test.start_time:
        return False

    time_now = time_now or get_current_time()

    if test.end_time and time_now > test.end_time:
        return True

    if test.time_limit and get_candidate_test_elapsed_time(
        candidate_test, test, time_now
    ) >= timedelta(minutes=test.time_limit):
        return True

    return False


def is_candidate_test_timer_stale(
    candidate_test: CandidateTest, time_now: datetime
) -> bool:
    if candidate_test.last_heartbeat_at is None:
        return True
    return (time_now - candidate_test.last_heartbeat_at) > HEARTBEAT_STALE_THRESHOLD


def get_candidate_test_elapsed_time(
    candidate_test: CandidateTest, test: Test, time_now: datetime
) -> timedelta:
    if not candidate_test.start_time:
        return timedelta()

    if not test.pause_timer_when_inactive:
        return max(time_now - candidate_test.start_time, timedelta())

    elapsed_seconds = max(candidate_test.active_time_spent_seconds or 0, 0)
    if not candidate_test.last_timer_started_at:
        return timedelta(seconds=elapsed_seconds)

    if candidate_test.last_heartbeat_at is None:
        return timedelta(seconds=elapsed_seconds)

    active_until = candidate_test.last_heartbeat_at
    if active_until <= candidate_test.last_timer_started_at:
        return timedelta(seconds=elapsed_seconds)

    elapsed_seconds += int(
        (active_until - candidate_test.last_timer_started_at).total_seconds()
    )
    return timedelta(seconds=elapsed_seconds)


def settle_candidate_test_timer(
    candidate_test: CandidateTest, test: Test, time_now: datetime
) -> None:
    if not test.pause_timer_when_inactive:
        return

    elapsed_time = get_candidate_test_elapsed_time(candidate_test, test, time_now)
    candidate_test.active_time_spent_seconds = int(elapsed_time.total_seconds())
    candidate_test.last_timer_started_at = None


def start_candidate_test_timer(
    candidate_test: CandidateTest, time_now: datetime
) -> None:
    if candidate_test.active_time_spent_seconds is None:
        candidate_test.active_time_spent_seconds = 0
    candidate_test.last_timer_started_at = time_now
    candidate_test.last_heartbeat_at = time_now


def update_candidate_test_heartbeat(
    candidate_test: CandidateTest, time_now: datetime
) -> None:
    candidate_test.last_heartbeat_at = time_now


def build_candidate_test_time_left(
    candidate_test: CandidateTest,
    test: Test,
    *,
    time_now: datetime,
) -> TimeLeft:
    remaining_times = []
    elapsed_time = get_candidate_test_elapsed_time(candidate_test, test, time_now)

    if test.time_limit is not None:
        remaining_by_limit = timedelta(minutes=float(test.time_limit)) - elapsed_time
        remaining_times.append(remaining_by_limit)

    if test.end_time is not None:
        remaining_by_endtime = test.end_time - time_now
        remaining_times.append(remaining_by_endtime)

    if not remaining_times:
        return TimeLeft(time_left=None)

    final_time_left = min(remaining_times)
    if final_time_left.total_seconds() <= 0:
        return TimeLeft(time_left=0)

    return TimeLeft(time_left=int(final_time_left.total_seconds()))


def validate_question_response_format(
    response: Any, question_type: QuestionType
) -> Any:
    if response is None:
        return None

    if question_type not in (QuestionType.single_choice, QuestionType.multi_choice):
        return response

    parsed = json.loads(response)
    if question_type == QuestionType.single_choice:
        if (
            not isinstance(parsed, list)
            or len(parsed) != 1
            or not all(isinstance(x, int) for x in parsed)
        ):
            raise HTTPException(
                status_code=400,
                detail="Invalid Response Format. Kindly submit _Single-choice question_ as list of length 1 (e.g., [1])",
            )

        return json.dumps(parsed)
    elif question_type == QuestionType.multi_choice:
        if (
            not isinstance(parsed, list)
            or not all(isinstance(x, int) for x in parsed)
            or len(parsed) < 1
        ):
            raise HTTPException(
                status_code=400,
                detail="Invalid Response Format. Kindly submit _Multi-choice question_ as a list (e.g., [1, 2])",
            )

        return json.dumps(parsed)


def get_test_question_links(session: SessionDep, test_id: int) -> list[TestQuestion]:
    return list(
        session.exec(
            select(TestQuestion)
            .where(TestQuestion.test_id == test_id)
            .order_by(col(TestQuestion.id))
        ).all()
    )


def get_test_question_sets(session: SessionDep, test_id: int) -> list[QuestionSet]:
    return list(
        session.exec(
            select(QuestionSet)
            .where(QuestionSet.test_id == test_id)
            .order_by(col(QuestionSet.display_order), col(QuestionSet.id))
        ).all()
    )


def get_question_revisions_map(
    session: SessionDep, question_revision_ids: list[int]
) -> dict[int, QuestionRevision]:
    if not question_revision_ids:
        return {}
    question_revisions = session.exec(
        select(QuestionRevision).where(
            col(QuestionRevision.id).in_(question_revision_ids)
        )
    ).all()
    return {
        question_revision.id: question_revision
        for question_revision in question_revisions
        if question_revision.id is not None
    }


def get_persisted_test_id(test: Test) -> int:
    if test.id is None:
        raise HTTPException(status_code=500, detail="Test is missing a database id.")
    return test.id


def build_candidate_safe_question(
    question_revision: QuestionRevision,
    *,
    hide_question_text: bool,
    marking_scheme: MarkingScheme | None,
    gcs_service: GCSStorageService | None = None,
) -> QuestionCandidatePublic:
    safe_options = question_revision.options
    if hide_question_text and isinstance(question_revision.options, list):
        safe_options = []
        for option in question_revision.options:
            if isinstance(option, dict):
                option_id = option.get("id")
                option_key = option.get("key")
            else:
                option_id = getattr(option, "id", None)
                option_key = getattr(option, "key", None)

            if option_id is None and option_key is None:
                continue

            safe_options.append(
                {
                    "id": option_id,
                    "key": option_key,
                }
            )
    else:
        safe_options = enrich_options_with_signed_urls(safe_options, gcs_service)

    return QuestionCandidatePublic(
        id=question_revision.id,
        question_text=None if hide_question_text else question_revision.question_text,
        instructions=question_revision.instructions,
        question_type=question_revision.question_type,
        options=safe_options,
        subjective_answer_limit=question_revision.subjective_answer_limit,
        is_mandatory=question_revision.is_mandatory,
        media=enrich_media_with_signed_urls(question_revision.media, gcs_service),
        marking_scheme=marking_scheme,
    )


def build_candidate_question_payload(
    *,
    test: Test,
    candidate_test: CandidateTest,
    question_revisions_map: dict[int, QuestionRevision],
    question_sets_by_id: dict[int, QuestionSet],
    hide_question_text: bool,
    sectioned: bool,
    gcs_service: GCSStorageService | None = None,
) -> tuple[list[QuestionCandidatePublic], list[QuestionSetCandidatePublic] | None]:
    ordered_question_ids = candidate_test.question_revision_ids
    normalized_question_set_ids = normalize_question_set_ids(
        ordered_question_ids, candidate_test.question_set_ids
    )
    question_set_id_by_revision = build_question_set_id_map(
        ordered_question_ids, normalized_question_set_ids
    )

    candidate_questions: list[QuestionCandidatePublic] = []
    candidate_questions_by_id: dict[int, QuestionCandidatePublic] = {}

    for question_revision_id in ordered_question_ids:
        question_revision = question_revisions_map.get(question_revision_id)
        if not question_revision:
            continue
        section_id = question_set_id_by_revision.get(question_revision_id)
        question_set = (
            question_sets_by_id.get(section_id) if section_id is not None else None
        )
        effective_marking_scheme = (
            get_effective_marking_scheme(
                test,
                question_revision,
                question_set=question_set,
                sectioned=sectioned,
            )
            if test.show_marks
            else None
        )
        safe_question = build_candidate_safe_question(
            question_revision,
            hide_question_text=hide_question_text,
            marking_scheme=effective_marking_scheme,
            gcs_service=gcs_service,
        )
        candidate_questions.append(safe_question)
        candidate_questions_by_id[question_revision_id] = safe_question

    if not sectioned:
        return candidate_questions, None

    grouped_question_ids = group_question_ids_by_set(
        ordered_question_ids, normalized_question_set_ids
    )
    candidate_question_sets: list[QuestionSetCandidatePublic] = []
    fallback_display_order = max(
        [question_set.display_order for question_set in question_sets_by_id.values()],
        default=0,
    )

    for question_set in sorted(
        question_sets_by_id.values(),
        key=lambda item: (item.display_order, item.id or 0),
    ):
        question_ids = grouped_question_ids.pop(question_set.id, [])
        if not question_ids:
            continue
        candidate_question_sets.append(
            QuestionSetCandidatePublic(
                id=question_set.id,
                title=question_set.title,
                description=question_set.description,
                display_order=question_set.display_order,
                max_questions_allowed_to_attempt=question_set.max_questions_allowed_to_attempt,
                marking_scheme=question_set.marking_scheme if test.show_marks else None,
                question_revisions=[
                    candidate_questions_by_id[question_id]
                    for question_id in question_ids
                    if question_id in candidate_questions_by_id
                ],
            )
        )

    for orphan_index, (question_set_id, question_ids) in enumerate(
        grouped_question_ids.items(), start=1
    ):
        if question_set_id is None or not question_ids:
            continue
        candidate_question_sets.append(
            QuestionSetCandidatePublic(
                id=question_set_id,
                title=f"Section {question_set_id}",
                description=None,
                display_order=fallback_display_order + orphan_index,
                max_questions_allowed_to_attempt=len(question_ids),
                marking_scheme=test.marking_scheme if test.show_marks else None,
                question_revisions=[
                    candidate_questions_by_id[question_id]
                    for question_id in question_ids
                    if question_id in candidate_questions_by_id
                ],
            )
        )

    return candidate_questions, candidate_question_sets or None


def enforce_question_set_attempt_limit(
    session: SessionDep,
    *,
    candidate_test: CandidateTest,
    question_revision_id: int,
    response: str | None,
    existing_answer: CandidateTestAnswer | None,
) -> None:
    question_set_id_by_revision = build_question_set_id_map(
        candidate_test.question_revision_ids,
        candidate_test.question_set_ids,
    )
    question_set_id = question_set_id_by_revision.get(question_revision_id)
    if question_set_id is None:
        return

    question_set = session.get(QuestionSet, question_set_id)
    if not question_set:
        return

    if not is_attempted_response(response):
        return

    if existing_answer and is_attempted_response(existing_answer.response):
        return

    answers = session.exec(
        select(CandidateTestAnswer).where(
            CandidateTestAnswer.candidate_test_id == candidate_test.id
        )
    ).all()
    attempted_count = 0
    for answer in answers:
        if answer.question_revision_id == question_revision_id:
            continue
        if not is_attempted_response(answer.response):
            continue
        if (
            question_set_id_by_revision.get(answer.question_revision_id)
            == question_set_id
        ):
            attempted_count += 1

    if attempted_count >= question_set.max_questions_allowed_to_attempt:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Maximum attempt limit reached for section '{question_set.title}'."
            ),
        )


def get_score_and_time(
    session: SessionDep, candidate_test: CandidateTest
) -> tuple[float, float, float]:
    """
    Returns total_score_obtained, total_max_score, total_time_minutes
    """
    test = session.get(Test, candidate_test.test_id)
    if not test:
        return 0.0, 0.0, 0.0
    test_id = get_persisted_test_id(test)

    answers_map = {
        ans.question_revision_id: ans
        for ans in session.exec(
            select(CandidateTestAnswer).where(
                CandidateTestAnswer.candidate_test_id == candidate_test.id
            )
        ).all()
    }
    test_questions = get_test_question_links(session, test_id)
    question_sets = get_test_question_sets(session, test_id)
    question_sets_by_id = {
        question_set.id: question_set
        for question_set in question_sets
        if question_set.id is not None
    }
    try:
        sectioned = is_sectioned_test(
            test_questions,
            question_sets_by_id,
            test_id=test_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    total_score_obtained = 0.0
    total_max_score = 0.0
    question_revisions = session.exec(
        select(QuestionRevision).where(
            col(QuestionRevision.id).in_(candidate_test.question_revision_ids)
        )
    ).all()
    question_rev_map = {q.id: q for q in question_revisions}
    question_set_id_by_revision = build_question_set_id_map(
        candidate_test.question_revision_ids,
        candidate_test.question_set_ids,
    )

    for q_id in candidate_test.question_revision_ids:
        question_rev = question_rev_map.get(q_id)
        if not question_rev:
            continue

        marking_scheme = get_effective_marking_scheme(
            test,
            question_rev,
            question_set=question_sets_by_id.get(
                question_set_id_by_revision.get(q_id) or -1
            ),
            sectioned=sectioned,
        )
        if not marking_scheme:
            continue

        total_max_score += marking_scheme.get("correct", 0.0)
        answer = answers_map.get(q_id)

        if answer is None or not is_attempted_response(answer.response):
            total_score_obtained += marking_scheme.get("skipped", 0.0)
        else:
            correct_answer = question_rev.correct_answer
            response_list = convert_to_list(answer.response)
            correct_list = convert_to_list(correct_answer)
            if set(response_list) == set(correct_list):
                total_score_obtained += marking_scheme.get("correct", 0.0)
            else:
                total_score_obtained += marking_scheme.get("wrong", 0.0)

    time_seconds = get_time_taken_seconds(candidate_test)
    total_time_minutes = time_seconds / 60.0 if time_seconds is not None else 0.0

    return total_score_obtained, total_max_score, total_time_minutes


@router.get(
    "/overall-analytics",
    response_model=OverallTestAnalyticsResponse,
    dependencies=[Depends(permission_dependency("read_candidate"))],
)
def get_overall_tests_analytics(
    session: SessionDep,
    current_user: CurrentUser,
    tag_type_ids: list[int] | None = Query(None),
    state_ids: list[int] | None = Query(None),
    district_ids: list[int] | None = Query(None),
) -> OverallTestAnalyticsResponse:
    """
    Calculate overall average score and average test duration across all tests.
    """

    query = (
        select(CandidateTest)
        .join(Test)
        .where(
            Test.organization_id == current_user.organization_id,
            col(CandidateTest.end_time).is_not(None),
        )
    )

    current_user_state_ids: list[int] = []
    if is_location_scoped_role(current_user.role):
        current_user_state_ids = (
            [state.id for state in current_user.states if state.id is not None]
            if current_user.states
            else []
        )

    if current_user_state_ids:
        query = query.join(TestState).where(
            CandidateTest.test_id == TestState.test_id,
            col(TestState.state_id).in_(current_user_state_ids),
        )

    if tag_type_ids:
        query = query.join(TestTag).where(
            CandidateTest.test_id == TestTag.test_id,
            col(Tag.tag_type_id).in_(tag_type_ids),
        )

    if state_ids:
        query = query.join(TestState).where(
            CandidateTest.test_id == TestState.test_id,
            col(TestState.state_id).in_(state_ids),
        )

    if district_ids:
        query = query.join(TestDistrict).where(
            CandidateTest.test_id == TestDistrict.test_id,
            col(TestDistrict.district_id).in_(district_ids),
        )

    candidate_tests = session.exec(query).all()

    total_scores = 0.0
    total_possible_scores = 0.0
    total_time = 0.0
    unique_candidates = set()

    for ct in candidate_tests:
        score_obtained, max_score, time_min = get_score_and_time(session, ct)
        total_scores += score_obtained
        total_possible_scores += max_score
        total_time += time_min
        unique_candidates.add(ct.candidate_id)

    overall_score_percent = (
        (total_scores / total_possible_scores) * 100
        if total_possible_scores > 0
        else 0.0
    )

    overall_avg_time = total_time / len(candidate_tests) if candidate_tests else 0.0
    overall_avg_time = round(overall_avg_time, 2)

    return OverallTestAnalyticsResponse(
        total_candidates=len(unique_candidates),
        overall_score_percent=round(overall_score_percent, 2),
        overall_avg_time_minutes=overall_avg_time,
    )


def _resolve_active_test_link(
    session: SessionDep, test_link_uuid: str
) -> tuple[Test, int]:
    test_link = session.exec(
        select(TestLink).where(TestLink.uuid == test_link_uuid)
    ).first()
    if not test_link:
        raise HTTPException(status_code=404, detail="Test Link Not Found")

    test = session.get(Test, test_link.test_id)
    if not test or (test.is_active is False):
        raise HTTPException(status_code=404, detail="Test not found or not active")
    return test, test_link.created_by_id


def _validate_test_start_window(session: SessionDep, test: Test) -> None:
    current_time = get_current_time()
    if test.start_time and test.start_time > current_time:
        raise HTTPException(
            status_code=400,
            detail="Test has not started yet. Please wait until the scheduled start time.",
        )

    if test.organization_id is None:
        return

    settings_payload = crud_settings.get_payload(
        session=session, organization_id=test.organization_id
    )
    if settings_payload is None:
        return

    outside_window = check_org_time_window(settings_payload, current_time)
    if outside_window is not None:
        window_start, window_end = outside_window
        raise HTTPException(
            status_code=400,
            detail=(
                "Tests can only be started between "
                f"{window_start.strftime('%H:%M')} and "
                f"{window_end.strftime('%H:%M')}."
            ),
        )


def _build_assigned_question_ids(
    session: SessionDep, test: Test
) -> tuple[list[int], list[int | None]]:
    test_id = get_persisted_test_id(test)
    test_questions = get_test_question_links(session, test_id)
    question_sets = get_test_question_sets(session, test_id)
    question_sets_by_id = {
        question_set.id: question_set
        for question_set in question_sets
        if question_set.id is not None
    }
    try:
        sectioned = is_sectioned_test(
            test_questions,
            question_sets_by_id,
            test_id=test_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    selected_test_questions = list(test_questions)
    if test.random_questions and test.no_of_random_questions:
        selected_test_questions = random.sample(
            selected_test_questions,
            min(test.no_of_random_questions, len(selected_test_questions)),
        )

    question_revision_ids, question_set_ids = build_assigned_question_membership(
        selected_test_questions,
        question_sets_by_id if sectioned else None,
        shuffle_questions=test.shuffle,
    )

    if test.random_tag_count:
        extra_question_ids: set[int] = set()

        for tag_rule in test.random_tag_count:
            tag_id = tag_rule["tag_id"]
            count = tag_rule["count"]

            question_ids_for_tag = session.exec(
                select(Question.last_revision_id)
                .join(
                    QuestionTag,
                    and_(
                        Question.id == QuestionTag.question_id,
                        Question.is_active,
                    ),
                )
                .where(QuestionTag.tag_id == tag_id)
                .where(
                    not_(
                        col(Question.last_revision_id).in_(
                            extra_question_ids | set(question_revision_ids)
                        )
                    )
                )
            ).all()

            question_revision_ids_for_tag = [
                rev_id for rev_id in question_ids_for_tag if rev_id is not None
            ]

            chosen_question_revision_ids = random.sample(
                question_revision_ids_for_tag,
                min(len(question_revision_ids_for_tag), count),
            )
            extra_question_ids.update(chosen_question_revision_ids)

        existing_question_ids = set(question_revision_ids)
        ordered_extra_question_ids = [
            question_revision_id
            for question_revision_id in extra_question_ids
            if question_revision_id not in existing_question_ids
        ]
        question_revision_ids.extend(ordered_extra_question_ids)
        question_set_ids.extend([None] * len(ordered_extra_question_ids))

    if not sectioned and (test.shuffle or test.random_questions):
        combined = list(zip(question_revision_ids, question_set_ids, strict=False))
        random.shuffle(combined)
        question_revision_ids = [
            question_revision_id for question_revision_id, _ in combined
        ]
        question_set_ids = [question_set_id for _, question_set_id in combined]

    return question_revision_ids, question_set_ids


def _create_candidate_test(
    session: SessionDep,
    *,
    test: Test,
    candidate: Candidate,
    admin_id: int,
    start_test_request: StartTestRequest,
) -> CandidateTest:
    question_revision_ids, question_set_ids = _build_assigned_question_ids(
        session, test
    )
    start_time = get_current_time()
    candidate_test = CandidateTest(
        test_id=test.id,
        candidate_id=candidate.id,
        device=start_test_request.device_info or "unknown",
        consent=True,
        start_time=start_time,
        end_time=None,
        is_submitted=False,
        question_revision_ids=question_revision_ids,
        question_set_ids=question_set_ids,
        admin_id=admin_id,
        active_time_spent_seconds=0 if test.pause_timer_when_inactive else None,
        last_timer_started_at=start_time if test.pause_timer_when_inactive else None,
        last_heartbeat_at=start_time if test.pause_timer_when_inactive else None,
    )
    session.add(candidate_test)
    session.flush()  # assigns candidate_test.id without committing

    if start_test_request.form_responses and test.form_id:
        form_response = FormResponse(
            candidate_test_id=candidate_test.id,
            form_id=test.form_id,
            responses=start_test_request.form_responses,
        )
        session.add(form_response)

    session.commit()  # single commit for candidate, candidate_test, and form_response

    return candidate_test


def _create_anonymous_candidate(session: SessionDep, test: Test) -> Candidate:
    candidate = Candidate(
        identity=uuid.uuid4(),
        organization_id=test.organization_id,
    )
    session.add(candidate)
    session.flush()  # assigns candidate.id without committing; committed with the test
    return candidate


def _get_or_create_external_candidate(
    session: SessionDep,
    test: Test,
    external_identifier: str,
    external_attributes: dict[str, Any] | None = None,
) -> Candidate:
    """Reuse a single candidate per (organization, external_identifier).

    Unlike anonymous QR candidates (a fresh row per start), an external user is a
    recurring student: the same candidate is returned across all their tests.

    Attributes are display-only and are refreshed on every launch that sends
    them, so a renamed or re-batched student is picked up on their next test.
    Omitting them leaves whatever was stored before untouched.
    """
    candidate = session.exec(
        select(Candidate)
        .where(Candidate.organization_id == test.organization_id)
        .where(Candidate.external_identifier == external_identifier)
    ).first()
    if candidate is not None:
        if external_attributes is not None:
            candidate.external_attributes = external_attributes
            # JSON compares with ==, so {"x": True} -> {"x": 1} would look
            # unchanged and never be written. Flag it so every refresh persists.
            flag_modified(candidate, "external_attributes")
            session.add(candidate)
        return candidate

    candidate = Candidate(
        identity=uuid.uuid4(),
        organization_id=test.organization_id,
        external_identifier=external_identifier,
        external_attributes=external_attributes,
    )
    session.add(candidate)
    session.flush()  # assigns candidate.id; the caller commits
    return candidate


def _find_candidate_test(
    session: SessionDep, *, test: Test, candidate: Candidate
) -> CandidateTest | None:
    """The candidate's existing attempt for this test, if any.

    A reused candidate may already have a CandidateTest for this test (the
    UNIQUE(test_id, candidate_id) constraint enforces one attempt per pair), so
    starting again must resolve that attempt rather than raise a unique violation.
    """
    return session.exec(
        select(CandidateTest)
        .where(CandidateTest.test_id == test.id)
        .where(CandidateTest.candidate_id == candidate.id)
    ).first()


def _get_external_login_value(session: SessionDep, test: Test) -> Any | None:
    if test.organization_id is None:
        return None
    settings_payload = crud_settings.get_payload(
        session=session, organization_id=test.organization_id
    )
    if settings_payload is None:
        return None
    return settings_payload.external_login.value


def _should_block_anonymous_start(session: SessionDep, test: Test) -> bool:
    return crud_settings.blocks_anonymous_starts(
        session=session, organization_id=test.organization_id
    )


def _require_external_login_enabled(session: SessionDep, test: Test) -> None:
    external_login = _get_external_login_value(session, test)
    if external_login is None or not external_login.enabled:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="External login is not enabled for this organization",
        )


def _get_provisioned_candidate(
    session: SessionDep, test: Test, candidate_uuid: uuid.UUID
) -> Candidate:
    """Look up the externally provisioned candidate behind this identity.

    The unguessable identity, scoped to the test's organization, is sufficient
    authorization here.
    """
    candidate = session.exec(
        select(Candidate)
        .where(Candidate.identity == candidate_uuid)
        .where(Candidate.organization_id == test.organization_id)
    ).first()
    if not candidate:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Candidate not found or invalid UUID",
        )
    return candidate


@router.post("/start_test", response_model=StartTestResponse)
def start_test_for_candidate(
    session: SessionDep,
    start_test_request: StartTestRequest = Body(...),
    candidate_uuid: uuid.UUID | None = Query(
        default=None,
        description="Resume a previously provisioned externally-mapped attempt",
    ),
) -> StartTestResponse:
    """
    Creates a candidate when they start a test, links them to the test.
    Returns the candidate UUID for verification.

    If candidate_uuid is provided, starts (or resumes) the test for that
    externally provisioned candidate (see /external/provision) instead of
    creating a new anonymous one.
    """
    test, admin_id = _resolve_active_test_link(
        session, start_test_request.test_link_uuid
    )

    if candidate_uuid is not None:
        _require_external_login_enabled(session, test)
        _validate_test_start_window(session, test)
        candidate = _get_provisioned_candidate(session, test, candidate_uuid)
        # The attempt is created on the first start, so finding one here means the
        # candidate already started this test — on this device or another.
        candidate_test = _find_candidate_test(session, test=test, candidate=candidate)
        is_resumed = candidate_test is not None
        if candidate_test is None:
            candidate_test = _create_candidate_test(
                session,
                test=test,
                candidate=candidate,
                admin_id=admin_id,
                start_test_request=start_test_request,
            )
        return StartTestResponse(
            candidate_uuid=candidate_uuid,
            candidate_test_id=candidate_test.id,
            is_submitted=candidate_test.is_submitted,
            is_resumed=is_resumed,
        )

    if _should_block_anonymous_start(session, test):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Please open this test from your student portal.",
        )
    _validate_test_start_window(session, test)
    candidate = _create_anonymous_candidate(session, test)
    candidate_test = _create_candidate_test(
        session,
        test=test,
        candidate=candidate,
        admin_id=admin_id,
        start_test_request=start_test_request,
    )

    return StartTestResponse(
        candidate_uuid=candidate.identity,
        candidate_test_id=candidate_test.id,
    )


@router.post("/external/provision", response_model=ExternalProvisionResponse)
def provision_external_candidate_test(
    session: SessionDep,
    current_user: CurrentUser,
    provision_request: ExternalProvisionRequest = Body(...),
) -> ExternalProvisionResponse:
    """Resolve the Sashakt candidate an organization's external identifier maps to.

    Only the candidate is provisioned. The attempt is created when the candidate
    starts the test, so an existing attempt always means they have started it.
    """
    test, _admin_id = _resolve_active_test_link(
        session, provision_request.test_link_uuid
    )
    if test.organization_id != current_user.organization_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Test link not found for this organization",
        )
    _require_external_login_enabled(session, test)
    _validate_test_start_window(session, test)

    candidate = _get_or_create_external_candidate(
        session,
        test,
        provision_request.external_identifier,
        provision_request.external_attributes,
    )
    session.commit()
    return ExternalProvisionResponse(candidate_uuid=candidate.identity)


def verify_candidate_uuid_access(
    session: SessionDep, candidate_test_id: int, candidate_uuid: uuid.UUID
) -> CandidateTest:
    """Helper function to verify UUID-based access to candidate test."""
    candidate_test_statement = (
        select(CandidateTest)
        .join(Candidate)
        .where(CandidateTest.id == candidate_test_id)
        .where(Candidate.identity == candidate_uuid)
    )
    candidate_test = session.exec(candidate_test_statement).first()

    if not candidate_test:
        raise HTTPException(
            status_code=404, detail="Candidate test not found or invalid UUID"
        )
    return candidate_test


@router.post(
    "/submit_answer/{candidate_test_id}", response_model=CandidateTestAnswerPublic
)
def submit_answer_for_qr_candidate(
    candidate_test_id: int,
    session: SessionDep,
    answer_request: CandidateAnswerSubmitRequest = Body(...),
    candidate_uuid: uuid.UUID = Query(
        ..., description="Candidate UUID for verification"
    ),
) -> CandidateTestAnswerPublic:
    """
    Submit answer for QR code candidates using UUID authentication.
    Creates new answer or updates existing one.
    Returns the answer along with correct answer from question revision.
    """
    # Verify UUID access
    candidate_test = verify_candidate_uuid_access(
        session, candidate_test_id, candidate_uuid
    )
    if candidate_test.is_submitted:
        raise HTTPException(status_code=400, detail="Test already submitted")

    question_revision = session.get(
        QuestionRevision, answer_request.question_revision_id
    )
    if not question_revision:
        raise HTTPException(status_code=404, detail="Question revision not found")
    if answer_request.question_revision_id not in candidate_test.question_revision_ids:
        raise HTTPException(
            status_code=403,
            detail="Question revision is not assigned to this candidate test.",
        )

    if (
        question_revision.question_type == QuestionType.subjective
        and question_revision.subjective_answer_limit is not None
    ):
        validate_subjective_answer_limit(
            answer_limit=question_revision.subjective_answer_limit,
            response=answer_request.response,
        )

    validated_response = validate_question_response_format(
        answer_request.response, question_revision.question_type
    )
    # Check if answer already exists for this question
    existing_answer = session.exec(
        select(CandidateTestAnswer)
        .where(CandidateTestAnswer.candidate_test_id == candidate_test_id)
        .where(
            CandidateTestAnswer.question_revision_id
            == answer_request.question_revision_id
        )
    ).first()

    enforce_question_set_attempt_limit(
        session,
        candidate_test=candidate_test,
        question_revision_id=answer_request.question_revision_id,
        response=validated_response,
        existing_answer=existing_answer,
    )

    if existing_answer:
        if existing_answer.is_reviewed:
            raise HTTPException(
                status_code=403,
                detail="Cannot modify answer after it has been reviewed",
            )
        # Update existing answer
        if "response" in answer_request.model_fields_set:
            existing_answer.response = validated_response
        if "visited" in answer_request.model_fields_set:
            existing_answer.visited = answer_request.visited
        if "time_spent" in answer_request.model_fields_set:
            existing_answer.time_spent = answer_request.time_spent
        if "bookmarked" in answer_request.model_fields_set:
            existing_answer.bookmarked = answer_request.bookmarked
        session.add(existing_answer)
        session.commit()
        session.refresh(existing_answer)
        saved_answer = existing_answer
    else:
        # Create new answer
        candidate_test_answer = CandidateTestAnswer(
            candidate_test_id=candidate_test_id,
            question_revision_id=answer_request.question_revision_id,
            response=validated_response,
            visited=answer_request.visited,
            time_spent=answer_request.time_spent,
            bookmarked=answer_request.bookmarked,
        )
        session.add(candidate_test_answer)
        session.commit()
        session.refresh(candidate_test_answer)
        saved_answer = candidate_test_answer

    return CandidateTestAnswerPublic(
        id=saved_answer.id,
        candidate_test_id=saved_answer.candidate_test_id,
        question_revision_id=saved_answer.question_revision_id,
        response=saved_answer.response,
        visited=saved_answer.visited,
        time_spent=saved_answer.time_spent,
        bookmarked=saved_answer.bookmarked,
        created_date=saved_answer.created_date,
        modified_date=saved_answer.modified_date,
    )


@router.post(
    "/submit_answers/{candidate_test_id}",
    response_model=list[CandidateTestAnswerPublic],
)
def submit_batch_answers_for_qr_candidate(
    candidate_test_id: int,
    session: SessionDep,
    batch_request: BatchAnswerSubmitRequest = Body(...),
    candidate_uuid: uuid.UUID = Query(
        ..., description="Candidate UUID for verification"
    ),
) -> list[CandidateTestAnswerPublic]:
    """
    Submit multiple answers for QR code candidates using UUID authentication.
    Creates new answers or updates existing ones in a single transaction.
    Returns answers along with correct answers from question revisions.
    """
    # Verify UUID access
    candidate_test = verify_candidate_uuid_access(
        session, candidate_test_id, candidate_uuid
    )

    question_revision_ids = [
        answer.question_revision_id for answer in batch_request.answers
    ]
    invalid_question_ids = [
        question_revision_id
        for question_revision_id in question_revision_ids
        if question_revision_id not in candidate_test.question_revision_ids
    ]
    if invalid_question_ids:
        raise HTTPException(
            status_code=403,
            detail="One or more question revisions are not assigned to this candidate test.",
        )
    question_revisions = session.exec(
        select(QuestionRevision).where(
            col(QuestionRevision.id).in_(question_revision_ids)
        )
    ).all()
    question_revision_map = {qr.id: qr for qr in question_revisions}

    results = []
    for answer in batch_request.answers:
        question_revision = question_revision_map.get(answer.question_revision_id)
        if question_revision:
            answer.response = validate_question_response_format(
                answer.response, question_revision.question_type
            )
        if not question_revision:
            raise HTTPException(
                status_code=404,
                detail=f"Question revision {answer.question_revision_id} not found",
            )

        if (
            question_revision.question_type == QuestionType.subjective
            and question_revision.subjective_answer_limit is not None
        ):
            validate_subjective_answer_limit(
                answer_limit=question_revision.subjective_answer_limit,
                response=answer.response,
            )

        # Check if answer already exists for this question
        existing_answer = session.exec(
            select(CandidateTestAnswer)
            .where(CandidateTestAnswer.candidate_test_id == candidate_test_id)
            .where(
                CandidateTestAnswer.question_revision_id == answer.question_revision_id
            )
        ).first()

        enforce_question_set_attempt_limit(
            session,
            candidate_test=candidate_test,
            question_revision_id=answer.question_revision_id,
            response=answer.response,
            existing_answer=existing_answer,
        )

        if existing_answer:
            if existing_answer.is_reviewed:
                raise HTTPException(
                    status_code=403,
                    detail=f"Cannot modify answer for question {answer.question_revision_id} after it has been reviewed",
                )
            # Update existing answer
            existing_answer.response = answer.response
            existing_answer.visited = answer.visited
            if "time_spent" in answer.model_fields_set:
                existing_answer.time_spent = answer.time_spent
            existing_answer.bookmarked = answer.bookmarked
            session.add(existing_answer)
            results.append(existing_answer)
        else:
            # Create new answer
            new_answer = CandidateTestAnswer(
                candidate_test_id=candidate_test_id,
                question_revision_id=answer.question_revision_id,
                response=answer.response,
                visited=answer.visited,
                time_spent=answer.time_spent,
                bookmarked=answer.bookmarked,
            )
            session.add(new_answer)
            results.append(new_answer)

    # Commit all changes in a single transaction
    session.commit()

    # Refresh all results
    for result in results:
        session.refresh(result)

    response = []
    for result in results:
        response.append(
            CandidateTestAnswerPublic(
                id=result.id,
                candidate_test_id=result.candidate_test_id,
                question_revision_id=result.question_revision_id,
                response=result.response,
                visited=result.visited,
                time_spent=result.time_spent,
                bookmarked=result.bookmarked,
                created_date=result.created_date,
                modified_date=result.modified_date,
            )
        )

    return response


@router.post("/submit_test/{candidate_test_id}", response_model=CandidateTestPublic)
def submit_test_for_qr_candidate(
    candidate_test_id: int,
    session: SessionDep,
    candidate_uuid: uuid.UUID = Query(
        ..., description="Candidate UUID for verification"
    ),
) -> CandidateTest:
    """
    Submit/finish test for QR code candidates using UUID authentication.
    """
    # Verify UUID access
    candidate_test = verify_candidate_uuid_access(
        session, candidate_test_id, candidate_uuid
    )

    if candidate_test.is_submitted:
        raise HTTPException(status_code=400, detail="Test already submitted")

    test = session.get(Test, candidate_test.test_id)
    if not test:
        raise HTTPException(status_code=404, detail="Associated test not found")

    time_now = get_current_time()
    settle_candidate_test_timer(candidate_test, test, time_now)
    test_expired = is_candidate_test_expired(
        candidate_test,
        test=test,
        time_now=time_now,
    )

    if not test_expired:
        # Validate mandatory questions are answered
        assigned_question_ids = candidate_test.question_revision_ids
        if not assigned_question_ids and test:
            assigned_question_ids = [
                test_question.question_revision_id
                for test_question in get_test_question_links(
                    session, get_persisted_test_id(test)
                )
            ]
        if assigned_question_ids:
            # Get all mandatory question revisions for this test
            mandatory_questions_query = select(QuestionRevision).where(
                col(QuestionRevision.id).in_(assigned_question_ids),
                col(QuestionRevision.is_mandatory),
            )
            mandatory_questions = session.exec(mandatory_questions_query).all()

            if mandatory_questions:
                mandatory_question_ids = {q.id for q in mandatory_questions}

                # Get answered mandatory questions (with non-empty response)
                answered_query = select(CandidateTestAnswer.question_revision_id).where(
                    CandidateTestAnswer.candidate_test_id == candidate_test_id,
                    col(CandidateTestAnswer.question_revision_id).in_(
                        mandatory_question_ids
                    ),
                    col(CandidateTestAnswer.response).is_not(None),
                    col(CandidateTestAnswer.response) != "",
                )
                answered_ids = set(session.exec(answered_query).all())

                # Find unanswered mandatory questions
                unanswered_mandatory = mandatory_question_ids - answered_ids

                if unanswered_mandatory:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Cannot submit test. {len(unanswered_mandatory)} mandatory question(s) not answered.",
                    )

    # Mark test as submitted and set end time
    candidate_test.is_submitted = True
    candidate_test.end_time = time_now

    session.add(candidate_test)
    session.commit()
    session.refresh(candidate_test)

    return candidate_test


# Get test questions after verification
@router.get("/test_questions/{candidate_test_id}", response_model=TestCandidatePublic)
def get_test_questions(
    candidate_test_id: int,
    session: SessionDep,
    candidate_uuid: uuid.UUID = Query(
        ..., description="Candidate UUID for verification"
    ),
    use_omr: bool = Query(
        False, description="Applicable only when test OMR mode is OPTIONAL"
    ),
) -> TestCandidatePublic:
    """
    Get test questions for a candidate test, verified by candidate UUID.
    """
    # Verify candidate_test belongs to the candidate with given UUID
    candidate_test_statement = (
        select(CandidateTest)
        .join(Candidate)
        .where(CandidateTest.id == candidate_test_id)
        .where(Candidate.identity == candidate_uuid)
    )
    candidate_test = session.exec(candidate_test_statement).first()

    if not candidate_test:
        raise HTTPException(
            status_code=404, detail="Candidate test not found or invalid UUID"
        )

    # Get the full test with all relationships
    test = session.get(Test, candidate_test.test_id)
    if not test:
        raise HTTPException(status_code=404, detail="Test not found")
    test_id = get_persisted_test_id(test)

    from app.models.location import State
    from app.models.tag import Tag
    from app.models.test import TestState, TestTag

    tags_query = select(Tag).join(TestTag).where(TestTag.test_id == test_id)
    tags = session.exec(tags_query).all()

    state_query = select(State).join(TestState).where(TestState.test_id == test_id)
    states = session.exec(state_query).all()
    assigned_ids = candidate_test.question_revision_ids
    if not assigned_ids:
        raise HTTPException(status_code=404, detail="No questions assigned")
    question_revisions_map = get_question_revisions_map(session, assigned_ids)
    test_questions = get_test_question_links(session, test_id)
    question_sets = get_test_question_sets(session, test_id)
    question_sets_by_id = {
        question_set.id: question_set
        for question_set in question_sets
        if question_set.id is not None
    }
    try:
        sectioned = is_sectioned_test(
            test_questions,
            question_sets_by_id,
            test_id=test_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    test_data = get_effective_test_flags(session, test)
    nomenclature = resolve_nomenclature_for_test(session, test)
    omr_mode = OMRMode(test_data.get("omr", OMRMode.NEVER))

    if omr_mode == OMRMode.NEVER:
        hide_question_text = False

    elif omr_mode == OMRMode.ALWAYS:
        hide_question_text = True

    elif omr_mode == OMRMode.OPTIONAL:
        hide_question_text = bool(use_omr)

    # Get GCS service for signed URL generation
    gcs_service = (
        get_gcs_service_for_org(session, test.organization_id)
        if test.organization_id is not None
        else None
    )
    candidate_questions, candidate_question_sets = build_candidate_question_payload(
        test=test,
        candidate_test=candidate_test,
        question_revisions_map=question_revisions_map,
        question_sets_by_id=question_sets_by_id,
        hide_question_text=hide_question_text,
        sectioned=sectioned,
        gcs_service=gcs_service,
    )

    test_link = session.exec(
        select(TestLink).where(
            TestLink.test_id == test_id,
            TestLink.created_by_id == candidate_test.admin_id,
        )
    ).first()

    # The candidate's own saved answers, so the attempt resumes with answers
    # intact on another device. Excludes correct answers.
    saved_answers = []
    for answer in session.exec(
        select(CandidateTestAnswer).where(
            CandidateTestAnswer.candidate_test_id == candidate_test_id
        )
    ).all():
        revision = question_revisions_map.get(answer.question_revision_id)
        # Only reviewed answers carry the correct answer (already seen). Stringify
        # matrix-match answers like the feedback path does, since the client
        # parser expects a JSON string for them.
        correct_answer: CorrectAnswerType = None
        if answer.is_reviewed and revision is not None:
            if revision.question_type == QuestionType.matrix_match and isinstance(
                revision.correct_answer, dict
            ):
                correct_answer = json.dumps(revision.correct_answer)
            else:
                correct_answer = revision.correct_answer
        saved_answers.append(
            CandidateSavedAnswer(
                question_revision_id=answer.question_revision_id,
                response=answer.response,
                visited=answer.visited,
                time_spent=answer.time_spent,
                bookmarked=answer.bookmarked,
                is_reviewed=answer.is_reviewed,
                correct_answer=correct_answer,
            )
        )

    return TestCandidatePublic(
        **test_data,
        question_revisions=candidate_questions,
        question_sets=candidate_question_sets,
        tags=tags,
        states=states,
        total_questions=len(candidate_questions),
        candidate_test=candidate_test,
        saved_answers=saved_answers,
        nomenclature=nomenclature,
        link=test_link.uuid if test_link else None,
    )


# Create a Candidate
@router.post(
    "",
    response_model=CandidatePublic,
    dependencies=[Depends(permission_dependency("create_candidate"))],
)
def create_candidate(
    candidate_create: CandidateCreate, session: SessionDep, current_user: CurrentUser
) -> Candidate:
    """Create a new candidate."""
    candidate_dump = candidate_create.model_dump()
    candidate_dump["organization_id"] = current_user.organization_id
    candidate = Candidate.model_validate(candidate_dump)
    session.add(candidate)
    session.commit()
    session.refresh(candidate)
    return candidate


# Get all Candidates
@router.get(
    "",
    response_model=list[CandidatePublic],
    dependencies=[Depends(permission_dependency("read_candidate"))],
)
def get_candidate(session: SessionDep) -> Sequence[Candidate]:
    """List all candidates."""
    candidate = session.exec(select(Candidate)).all()
    return candidate


@router.get(
    "/summary",
    response_model=TestStatusSummary,
    dependencies=[Depends(permission_dependency("read_candidate"))],
)
def get_test_summary(
    session: SessionDep,
    current_user: CurrentUser,
    start_date: datetime | None = Query(
        None, description="Start date in YYYY-MM-DD format"
    ),
    end_date: datetime | None = Query(
        None, description="End date in YYYY-MM-DD format"
    ),
    test_id: int | None = Query(None, description="Filter summary to a specific test"),
) -> TestStatusSummary:
    """
    Get Summary of Tests: total submitted, not submitted (active/inactive)
    """
    current_user_district_ids: list[int] = []
    if is_location_scoped_role(current_user.role):
        current_user_district_ids = (
            [
                district.id
                for district in current_user.districts
                if district.id is not None
            ]
            if current_user.districts
            else []
        )

    query = (
        select(CandidateTest, Test)
        .join(Test)
        .where(CandidateTest.test_id == Test.id)
        .join(User)
        .where(Test.created_by_id == User.id)
        .where(User.organization_id == current_user.organization_id)
    )

    if current_user_district_ids:
        district_test_ids = select(TestDistrict.test_id).where(
            col(TestDistrict.district_id).in_(current_user_district_ids)
        )
        query = query.where(col(Test.id).in_(district_test_ids))

    else:
        current_user_state_ids: list[int] = []
        current_user_state_ids = (
            [state.id for state in current_user.states if state.id is not None]
            if current_user.states
            else []
        )

        if current_user_state_ids:
            state_test_ids = select(TestState.test_id).where(
                col(TestState.state_id).in_(current_user_state_ids)
            )
            query = query.where(col(Test.id).in_(state_test_ids))

    if test_id is not None:
        query = query.where(CandidateTest.test_id == test_id)

    if start_date and Test.start_time is not None:
        query = query.where(Test.start_time >= start_date)

    if end_date and Test.end_time is not None:
        query = query.where(Test.end_time <= end_date)
    if start_date and end_date and end_date < start_date:
        raise HTTPException(status_code=400, detail="End date must be after start date")
    results = session.exec(query).all()
    submitted = 0
    not_submitted = 0
    not_submitted_active = 0
    not_submitted_inactive = 0
    now = get_current_time()
    for candidate_test, test in results:
        c_start = candidate_test.start_time
        c_end = candidate_test.end_time

        t_end = test.end_time
        time_limit = getattr(test, "time_limit", None)
        if candidate_test.is_submitted or c_end:
            submitted += 1
            continue
        not_submitted += 1

        potential_time_spent = (now - c_start).total_seconds() / 60 if c_start else None

        if not t_end:
            if (
                not time_limit
                or potential_time_spent is None
                or potential_time_spent < time_limit
            ):
                not_submitted_active += 1
            else:
                not_submitted_inactive += 1
        elif t_end and now < t_end:
            if time_limit:
                if potential_time_spent is None or potential_time_spent < time_limit:
                    not_submitted_active += 1
                else:
                    not_submitted_inactive += 1
            else:
                not_submitted_active += 1
        else:
            not_submitted_inactive += 1

    return TestStatusSummary(
        total_test_submitted=submitted,
        total_test_not_submitted=not_submitted,
        not_submitted_active=not_submitted_active,
        not_submitted_inactive=not_submitted_inactive,
    )


# Get Candidate by ID
@router.get(
    "/{candidate_id}",
    response_model=CandidatePublic,
    dependencies=[Depends(permission_dependency("read_candidate"))],
)
def get_candidate_by_id(candidate_id: int, session: SessionDep) -> Candidate:
    """Retrieve a candidate by ID."""
    candidate = session.get(Candidate, candidate_id)
    if not candidate:
        raise HTTPException(status_code=404, detail="Candidate not found")
    return candidate


# Update a Candidate
@router.put(
    "/{candidate_id}",
    response_model=CandidatePublic,
    dependencies=[Depends(permission_dependency("update_candidate"))],
)
def update_candidate(
    candidate_id: int,
    updated_data: CandidateUpdate,
    session: SessionDep,
) -> Candidate:
    """Update a candidate's details."""
    candidate = session.get(Candidate, candidate_id)
    if not candidate:
        raise HTTPException(status_code=404, detail="Candidate not found")
    candidate_data = updated_data.model_dump(exclude_unset=True)
    candidate.sqlmodel_update(candidate_data)
    session.add(candidate)
    session.commit()
    session.refresh(candidate)
    return candidate


# Set Visibility of Candidate
@router.patch(
    "/{candidate_id}",
    response_model=CandidatePublic,
    dependencies=[Depends(permission_dependency("update_candidate"))],
)
def visibility_candidate(
    candidate_id: int,
    session: SessionDep,
    is_active: bool = Query(False, description="Set visibility of candidate"),
) -> Candidate:
    """Set candidate visibility."""
    candidate = session.get(Candidate, candidate_id)
    if not candidate:
        raise HTTPException(status_code=404, detail="Candidate not found")
    candidate.is_active = is_active
    session.add(candidate)
    session.commit()
    session.refresh(candidate)
    return candidate


# Delete a Candidate
@router.delete(
    "/{candidate_id}",
    dependencies=[Depends(permission_dependency("delete_candidate"))],
)
def delete_candidate(
    candidate_id: int, session: SessionDep, current_user: CurrentUser
) -> Message:
    """Delete a candidate."""
    candidate = session.get(Candidate, candidate_id)
    if not candidate or candidate.organization_id != current_user.organization_id:
        raise HTTPException(status_code=404, detail="Candidate not found")
    session.delete(candidate)
    session.commit()
    return Message(message="Candidate deleted successfully")


@router.delete(
    "",
    response_model=DeleteCandidate,
    dependencies=[Depends(permission_dependency("delete_candidate"))],
)
def bulk_delete_candidate(
    session: SessionDep,
    current_user: CurrentUser,
    candidate_ids: list[int] = Body(...),
) -> DeleteCandidate:
    """Delete multiple candidates."""
    candidates = session.exec(
        select(Candidate).where(
            col(Candidate.id).in_(candidate_ids),
            Candidate.organization_id == current_user.organization_id,
        )
    ).all()

    found_ids = {candidate.id for candidate in candidates}
    missing_ids = set(candidate_ids) - found_ids
    if missing_ids:
        raise HTTPException(
            status_code=404, detail="Invalid Candidates selected for deletion"
        )

    success_count = 0
    failure_ids: list[int] = []

    for candidate in candidates:
        try:
            session.delete(candidate)
            session.commit()
            success_count += 1
        except Exception:
            session.rollback()
            if candidate.id is not None:
                failure_ids.append(candidate.id)

    return DeleteCandidate(
        delete_success_count=success_count,
        delete_failure_ids=failure_ids or None,
    )


# Create Link between Candidate and Test


# Create a Candidate-Test Link
@router_candidate_test.post(
    "",
    response_model=CandidateTestPublic,
    dependencies=[Depends(permission_dependency("create_candidate"))],
)
def create_candidate_test(
    candidate_test_create: CandidateTestCreate, session: SessionDep
) -> CandidateTest:
    """Create a candidate-test link."""
    candidate_test = CandidateTest.model_validate(candidate_test_create)
    session.add(candidate_test)
    session.commit()
    session.refresh(candidate_test)
    return candidate_test


# Get all Candidate-Test Link
@router_candidate_test.get(
    "",
    response_model=list[CandidateTestPublic],
    dependencies=[Depends(permission_dependency("read_candidate"))],
)
def get_candidate_test(session: SessionDep) -> Sequence[CandidateTest]:
    """List all candidate-test links."""
    candidate_test = session.exec(select(CandidateTest)).all()
    return candidate_test


# Get Candidate-Test Link by ID
@router_candidate_test.get(
    "/{candidate_test_id}",
    response_model=CandidateTestPublic,
    dependencies=[Depends(permission_dependency("read_candidate"))],
)
def get_candidate_test_by_id(
    candidate_test_id: int, session: SessionDep
) -> CandidateTest:
    """Retrieve a candidate-test link by ID."""
    candidate_test = session.get(CandidateTest, candidate_test_id)
    if not candidate_test:
        raise HTTPException(
            status_code=404, detail="No combination of candidate and test found"
        )
    return candidate_test


# Update Candidate-Test Link
@router_candidate_test.put(
    "/{candidate_test_id}",
    response_model=CandidateTestPublic,
    dependencies=[Depends(permission_dependency("update_candidate"))],
)
def update_candidate_test(
    candidate_test_id: int,
    updated_data: CandidateTestUpdate,
    session: SessionDep,
) -> CandidateTest:
    """Update a candidate-test link record."""
    candidate_test = session.get(CandidateTest, candidate_test_id)
    if not candidate_test:
        raise HTTPException(
            status_code=404, detail="No combination of candidate and test found"
        )

    candidate_test_data = updated_data.model_dump(exclude_unset=True)
    candidate_test.sqlmodel_update(candidate_test_data)
    session.add(candidate_test)
    session.commit()
    session.refresh(candidate_test)
    return candidate_test


# Route for Answering a Question for a test by a candidate


# Create a Candidate-Test & Answers Link
@router_candidate_test_answer.post(
    "",
    response_model=CandidateTestAnswerPublic,
    dependencies=[Depends(permission_dependency("create_candidate"))],
)
def create_candidate_test_answer(
    candidate_test_answer_create: CandidateTestAnswerCreate, session: SessionDep
) -> CandidateTestAnswer:
    """Submit an answer for a test question."""
    candidate_test_answer = CandidateTestAnswer.model_validate(
        candidate_test_answer_create
    )
    session.add(candidate_test_answer)
    session.commit()
    session.refresh(candidate_test_answer)
    return candidate_test_answer


# Get all Candidate-Test  & Answer Link
@router_candidate_test_answer.get(
    "",
    response_model=list[CandidateTestAnswerPublic],
    dependencies=[Depends(permission_dependency("read_candidate"))],
)
def get_candidate_test_answer(session: SessionDep) -> Sequence[CandidateTestAnswer]:
    """List all candidate test answers."""
    candidate_test_answer = session.exec(select(CandidateTestAnswer)).all()
    return candidate_test_answer


# Get Candidate-Test  & Answer Link by ID
@router_candidate_test_answer.get(
    "/{candidate_test_answer_id}",
    response_model=CandidateTestAnswerPublic,
    dependencies=[Depends(permission_dependency("read_candidate"))],
)
def get_candidate_test_answer_by_id(
    candidate_test_answer_id: int, session: SessionDep
) -> CandidateTestAnswer:
    """Retrieve a candidate test answer by ID."""
    candidate_test_answer = session.get(CandidateTestAnswer, candidate_test_answer_id)
    if not candidate_test_answer:
        raise HTTPException(
            status_code=404,
            detail="No Answer found",
        )
    return candidate_test_answer


# Update Candidate-Test & Answer Link
@router_candidate_test_answer.put(
    "/{candidate_test_answer_id}",
    response_model=CandidateTestAnswerPublic,
    dependencies=[Depends(permission_dependency("update_candidate"))],
)
def update_candidate_answer_test(
    candidate_test_answer_id: int,
    updated_data: CandidateTestAnswerUpdate,
    session: SessionDep,
) -> CandidateTestAnswer:
    """Update a candidate test answer."""
    candidate_test_answer = session.get(CandidateTestAnswer, candidate_test_answer_id)
    if not candidate_test_answer:
        raise HTTPException(status_code=404, detail="No Answer found")

    # Block update if answer has been reviewed
    if candidate_test_answer.is_reviewed:
        raise HTTPException(
            status_code=403,
            detail="Cannot modify answer after it has been reviewed",
        )

    candidate_test_answer_data = updated_data.model_dump(exclude_unset=True)
    candidate_test_answer.sqlmodel_update(candidate_test_answer_data)
    session.add(candidate_test_answer)
    session.commit()
    session.refresh(candidate_test_answer)
    return candidate_test_answer


def convert_to_list(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(v).strip() for v in value]
    if isinstance(value, str):
        if value.startswith("{") and value.endswith("}"):
            return value[1:-1].split(",")
        if value.startswith("[") and value.endswith("]"):
            value = value[1:-1]
            return [v.strip() for v in value.split(",")]

        return [value.strip()]

    return [str(value)]


def get_or_create_certificate_download_url(
    session: SessionDep,
    candidate_test: CandidateTest,
    test: Test,
    result: Result,
    resolved_form_response: dict[str, Any] | None = None,
) -> str | None:
    """Get the certificate download URL for a candidate test.

    Reuses the token in `candidate_test.certificate_data` if one was already
    generated; otherwise generates a new token and persists a certificate
    data snapshot (candidate_test is added to the session but not committed
    here - the caller is responsible for committing). Returns None if the
    test has no certificate configured.
    """
    if not test.certificate_id:
        return None

    if candidate_test.certificate_data and candidate_test.certificate_data.get("token"):
        token = candidate_test.certificate_data["token"]
        return f"/api/v1/certificate/download/{token}"

    token = generate_certificate_token()

    raw_marks_obtained = result.marks_obtained or 0.0
    raw_marks_maximum = result.marks_maximum or 0.0
    if raw_marks_maximum > 0:
        score_percentage = raw_marks_obtained / raw_marks_maximum * 100
        score_str = f"{raw_marks_obtained:.1f}/{raw_marks_maximum:.1f} ({score_percentage:.1f}%)"
    else:
        score_str = "N/A"

    completion_date = (
        candidate_test.end_time.strftime("%B %d, %Y")
        if candidate_test.end_time
        else "N/A"
    )

    form_response_data: dict[str, Any] = {}
    if resolved_form_response is not None:
        form_response_data = resolved_form_response
    elif test.form_id:
        raw_responses: dict[str, Any] = {}
        form_response = session.exec(
            select(FormResponse).where(
                FormResponse.candidate_test_id == candidate_test.id,
                FormResponse.form_id == test.form_id,
            )
        ).first()
        if form_response and form_response.responses:
            raw_responses = form_response.responses

        form_response_data = resolve_form_response_values(
            form_id=test.form_id,
            responses=raw_responses,
            session=session,
        )

    candidate_test.certificate_data = {
        **form_response_data,
        "token": token,
        "test_name": test.name,
        "score": score_str,
        "completion_date": completion_date,
    }
    session.add(candidate_test)

    return f"/api/v1/certificate/download/{token}"


class _Outcome(StrEnum):
    CORRECT = "correct"
    PARTIAL = "partial"
    INCORRECT = "incorrect"
    MANDATORY_SKIPPED = "mandatory_skipped"
    OPTIONAL_SKIPPED = "optional_skipped"


@dataclass
class _ResultTally:
    """Running counters for the test as a whole or for one section."""

    total: int = 0
    correct: int = 0
    partially_correct: int = 0
    incorrect: int = 0
    mandatory_not_attempted: int = 0
    optional_not_attempted: int = 0
    marks_obtained: float = 0.0
    marks_maximum: float = 0.0
    has_marking_scheme: bool = False

    @property
    def attempted(self) -> int:
        return self.correct + self.partially_correct + self.incorrect

    def record(
        self,
        outcome: _Outcome | None,
        marks: float,
        correct_mark: float,
        has_marking_scheme: bool,
    ) -> None:
        self.has_marking_scheme = self.has_marking_scheme or has_marking_scheme
        self.marks_maximum += correct_mark
        self.marks_obtained += marks
        if outcome is _Outcome.CORRECT:
            self.correct += 1
        elif outcome is _Outcome.PARTIAL:
            self.partially_correct += 1
        elif outcome is _Outcome.INCORRECT:
            self.incorrect += 1
        elif outcome is _Outcome.MANDATORY_SKIPPED:
            self.mandatory_not_attempted += 1
        elif outcome is _Outcome.OPTIONAL_SKIPPED:
            self.optional_not_attempted += 1


def _percentage(numerator: float, denominator: int) -> float:
    """Whole-number percentage (half rounds up); 0.0 when the denominator is 0."""
    if not denominator:
        return 0.0
    return float(math.floor(numerator / denominator * 100 + 0.5))


def compute_result(
    session: SessionDep,
    candidate_test: CandidateTest,
    test: Test,
    question_sets_by_id: dict[int, QuestionSet],
    sectioned: bool,
    include_sections: bool = True,
) -> Result:
    """Compute the scored result for a candidate test (no certificate or auth checks)."""

    question_revisions_map = get_question_revisions_map(
        session, candidate_test.question_revision_ids
    )
    answers = session.exec(
        select(CandidateTestAnswer).where(
            CandidateTestAnswer.candidate_test_id == candidate_test.id
        )
    ).all()
    answers_by_question_id = {answer.question_revision_id: answer for answer in answers}
    question_set_id_by_revision = build_question_set_id_map(
        candidate_test.question_revision_ids,
        candidate_test.question_set_ids,
    )

    overall = _ResultTally()
    section_tallies: dict[int, _ResultTally] = {}
    for section_id in question_set_id_by_revision.values():
        if section_id is not None:
            section_tallies.setdefault(section_id, _ResultTally()).total += 1

    for question_revision_id in candidate_test.question_revision_ids:
        revision = question_revisions_map.get(question_revision_id)
        if not revision:
            continue

        # Outcome and marks for this question; recorded on the test and on its
        # section once evaluated. `None` leaves the question uncounted.
        outcome: _Outcome | None = None
        marks = 0.0

        answer = answers_by_question_id.get(question_revision_id)
        section_id = question_set_id_by_revision.get(question_revision_id)
        question_set = (
            question_sets_by_id.get(section_id) if section_id is not None else None
        )
        marking_scheme = get_effective_marking_scheme(
            test,
            revision,
            question_set=question_set,
            sectioned=sectioned,
        )
        has_marking_scheme = bool(marking_scheme)
        correct_mark = marking_scheme["correct"] if marking_scheme else 0
        wrong_mark = marking_scheme["wrong"] if marking_scheme else 0
        skipped_mark = marking_scheme["skipped"] if marking_scheme else 0

        if answer is None or not is_attempted_response(answer.response):
            marks = skipped_mark
            outcome = (
                _Outcome.MANDATORY_SKIPPED
                if revision.is_mandatory
                else _Outcome.OPTIONAL_SKIPPED
            )
        else:
            if (
                revision.question_type == QuestionType.subjective
                or revision.question_type == QuestionType.matrix_rating
                or revision.question_type == QuestionType.matrix_input
            ):
                is_attempted = bool(answer.response)
                if is_attempted:
                    outcome = _Outcome.CORRECT
                    marks = correct_mark
                else:
                    outcome = _Outcome.INCORRECT
                    marks = wrong_mark

            elif revision.question_type is QuestionType.single_choice:
                response_set = set(convert_to_list(answer.response))
                correct_set = set(convert_to_list(revision.correct_answer))
                if response_set == correct_set:
                    marks = correct_mark
                    outcome = _Outcome.CORRECT
                else:
                    marks = wrong_mark
                    outcome = _Outcome.INCORRECT

            elif revision.question_type.value == "multi-choice":
                response_set = set(convert_to_list(answer.response))
                correct_set = set(convert_to_list(revision.correct_answer))
                selected_correct = len(response_set & correct_set)
                selected_wrong = len(response_set - correct_set)

                whole_correct = (
                    selected_correct == len(correct_set) and selected_wrong == 0
                )
                if whole_correct:
                    marks = correct_mark
                    outcome = _Outcome.CORRECT
                else:
                    if marking_scheme and marking_scheme.get("partial"):
                        partial_rule = marking_scheme["partial"]

                        if selected_wrong == 0 and selected_correct > 0:
                            partial = 0.0

                            for condition in partial_rule["correct_answers"]:
                                if (
                                    condition["num_correct_selected"]
                                    == selected_correct
                                ):
                                    partial = condition["marks"]
                                    break

                            marks = partial
                            outcome = _Outcome.PARTIAL
                        else:
                            marks = wrong_mark
                            outcome = _Outcome.INCORRECT
                    else:
                        marks = wrong_mark
                        outcome = _Outcome.INCORRECT

            elif revision.question_type.value in [
                "numerical-integer",
                "numerical-decimal",
            ]:
                try:
                    response_value = answer.response
                    if response_value is None:
                        raise TypeError
                    user_value = float(response_value)
                except (TypeError, ValueError):
                    outcome = _Outcome.INCORRECT
                    marks = wrong_mark
                else:
                    # A non-numeric correct answer leaves the question uncounted.
                    if isinstance(revision.correct_answer, int | float):
                        correct_value = float(revision.correct_answer)
                        if revision.question_type.value == "numerical-integer":
                            is_correct = user_value.is_integer() and int(
                                user_value
                            ) == int(correct_value)
                        else:
                            is_correct = abs(user_value - correct_value) <= TOLERANCE

                        if is_correct:
                            outcome = _Outcome.CORRECT
                            marks = correct_mark
                        else:
                            outcome = _Outcome.INCORRECT
                            marks = wrong_mark

            elif revision.question_type.value == "matrix-match":
                try:
                    matrix_response = answer.response
                    if matrix_response is None:
                        raise TypeError
                    candidate_matrix_response = json.loads(matrix_response)
                except (TypeError, ValueError, json.JSONDecodeError):
                    candidate_matrix_response = None

                expected_matrix_answer = revision.correct_answer

                if isinstance(candidate_matrix_response, dict) and isinstance(
                    expected_matrix_answer, dict
                ):
                    expected_row_to_columns = {
                        str(row_id): {int(col_id) for col_id in column_ids}
                        for row_id, column_ids in expected_matrix_answer.items()
                        if isinstance(column_ids, list)
                    }

                    # Only expected rows are evaluated; extra candidate rows are ignored.
                    correctly_matched_rows = 0
                    for row_id, expected_cols in expected_row_to_columns.items():
                        candidate_cols = candidate_matrix_response.get(row_id)
                        if isinstance(candidate_cols, list):
                            candidate_col_set = {
                                int(col_id) for col_id in candidate_cols
                            }
                        else:
                            candidate_col_set = set()
                        if candidate_col_set == expected_cols:
                            correctly_matched_rows += 1

                    if correctly_matched_rows == len(expected_row_to_columns):
                        marks = correct_mark
                        outcome = _Outcome.CORRECT
                    elif (
                        marking_scheme
                        and marking_scheme.get("partial")
                        and correctly_matched_rows > 0
                    ):
                        partial_marks = next(
                            (
                                cond["marks"]
                                for cond in marking_scheme["partial"]["correct_answers"]
                                if cond["num_correct_selected"]
                                == correctly_matched_rows
                            ),
                            0.0,
                        )
                        marks = partial_marks
                        outcome = _Outcome.PARTIAL
                    else:
                        marks = wrong_mark
                        outcome = _Outcome.INCORRECT
                else:
                    marks = wrong_mark
                    outcome = _Outcome.INCORRECT

        overall.record(outcome, marks, correct_mark, has_marking_scheme)
        section_tally = (
            section_tallies.get(section_id) if section_id is not None else None
        )
        if section_tally:
            section_tally.record(outcome, marks, correct_mark, has_marking_scheme)

    candidate = session.get(Candidate, candidate_test.candidate_id)

    sections: list[SectionResult] | None = None
    if sectioned and include_sections:
        sections = []
        for question_set in sorted(
            question_sets_by_id.values(), key=lambda qs: qs.display_order
        ):
            tally = section_tallies.get(question_set.id) if question_set.id else None
            if tally is None or tally.total == 0:
                continue
            sections.append(
                SectionResult(
                    question_set_id=question_set.id,
                    title=question_set.title,
                    display_order=question_set.display_order,
                    marks_obtained=tally.marks_obtained
                    if tally.has_marking_scheme
                    else None,
                    marks_maximum=tally.marks_maximum
                    if tally.has_marking_scheme
                    else None,
                    total_questions=tally.total,
                    attempted=tally.attempted,
                    correct_answer=tally.correct,
                    partially_correct=tally.partially_correct,
                    incorrect_answer=tally.incorrect,
                    attempt_rate=min(
                        _percentage(
                            tally.attempted,
                            min(
                                tally.total,
                                question_set.max_questions_allowed_to_attempt,
                            ),
                        ),
                        100.0,
                    ),
                    accuracy=_percentage(
                        tally.correct + 0.5 * tally.partially_correct, tally.attempted
                    ),
                )
            )

    total_questions = len(candidate_test.question_revision_ids)

    return Result(
        correct_answer=overall.correct,
        partially_correct=overall.partially_correct,
        incorrect_answer=overall.incorrect,
        mandatory_not_attempted=overall.mandatory_not_attempted,
        optional_not_attempted=overall.optional_not_attempted,
        total_questions=total_questions,
        marks_obtained=overall.marks_obtained if overall.has_marking_scheme else None,
        marks_maximum=overall.marks_maximum if overall.has_marking_scheme else None,
        sections=sections,
        external_identifier=candidate.external_identifier if candidate else None,
        external_attributes=candidate.external_attributes if candidate else None,
    )


@router.get("/result/{candidate_test_id}", response_model=Result)
def get_test_result(
    candidate_test_id: int,
    session: SessionDep,
    candidate_uuid: uuid.UUID = Query(
        ..., description="Candidate UUID for verification"
    ),
) -> Result:
    """Get the scored result for a candidate test."""
    candidate_test = session.get(CandidateTest, candidate_test_id)

    if not candidate_test:
        raise HTTPException(status_code=404, detail="Candidate test not found")
    test = session.get(Test, candidate_test.test_id)
    if test is None:
        raise HTTPException(status_code=404, detail="Test not found")
    if not test.show_result:
        raise HTTPException(
            status_code=403, detail="Results are not visible for this test"
        )
    test_id = get_persisted_test_id(test)

    verify_candidate_uuid_access(session, candidate_test_id, candidate_uuid)
    test_questions = get_test_question_links(session, test_id)
    question_sets = get_test_question_sets(session, test_id)
    question_sets_by_id = {
        question_set.id: question_set
        for question_set in question_sets
        if question_set.id is not None
    }
    try:
        sectioned = is_sectioned_test(
            test_questions,
            question_sets_by_id,
            test_id=test_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    result = compute_result(
        session, candidate_test, test, question_sets_by_id, sectioned
    )
    result.certificate_download_url = get_or_create_certificate_download_url(
        session, candidate_test, test, result
    )
    session.commit()
    return result


@router.get("/time_left/{candidate_test_id}", response_model=TimeLeft)
def get_time_left(
    candidate_test_id: int,
    session: SessionDep,
    candidate_uuid: uuid.UUID = Query(
        ..., description="Candidate UUID for verification"
    ),
) -> TimeLeft:
    """Get remaining time for a candidate's test."""
    verify_candidate_uuid_access(session, candidate_test_id, candidate_uuid)
    candidate_test = session.exec(
        select(CandidateTest).where(CandidateTest.id == candidate_test_id)
    ).first()
    if not candidate_test:
        raise HTTPException(status_code=404, detail="Candidate test not found")
    test = session.exec(select(Test).where(Test.id == candidate_test.test_id)).first()

    if not test:
        raise HTTPException(status_code=404, detail="Associated test not found")
    current_time = get_current_time()
    return build_candidate_test_time_left(
        candidate_test,
        test,
        time_now=current_time,
    )


@router.post("/timer_sync/{candidate_test_id}", response_model=TimeLeft)
def sync_timer(
    candidate_test_id: int,
    timer_sync_request: CandidateTimerSyncRequest,
    session: SessionDep,
    candidate_uuid: uuid.UUID = Query(
        ..., description="Candidate UUID for verification"
    ),
) -> TimeLeft:
    """Sync the candidate test timer."""
    candidate_test = verify_candidate_uuid_access(
        session, candidate_test_id, candidate_uuid
    )
    if candidate_test.is_submitted:
        raise HTTPException(status_code=400, detail="Test already submitted")

    test = session.get(Test, candidate_test.test_id)
    if not test:
        raise HTTPException(status_code=404, detail="Associated test not found")

    time_now = get_current_time()
    if test.pause_timer_when_inactive:
        if timer_sync_request.event is CandidateTimerEventType.resume:
            settle_candidate_test_timer(candidate_test, test, time_now)
            if not is_candidate_test_expired(
                candidate_test,
                test=test,
                time_now=time_now,
            ):
                start_candidate_test_timer(candidate_test, time_now)
        elif candidate_test.last_timer_started_at is None:
            if not is_candidate_test_expired(
                candidate_test,
                test=test,
                time_now=time_now,
            ):
                start_candidate_test_timer(candidate_test, time_now)
        elif is_candidate_test_timer_stale(candidate_test, time_now):
            settle_candidate_test_timer(candidate_test, test, time_now)
            if not is_candidate_test_expired(
                candidate_test,
                test=test,
                time_now=time_now,
            ):
                start_candidate_test_timer(candidate_test, time_now)
        else:
            update_candidate_test_heartbeat(candidate_test, time_now)

        session.add(candidate_test)
        session.commit()
        session.refresh(candidate_test)

    return build_candidate_test_time_left(
        candidate_test,
        test,
        time_now=time_now,
    )


@router.patch(
    "/current_position/{candidate_test_id}",
    response_model=CandidateTestPublic,
)
def update_candidate_current_position(
    candidate_test_id: int,
    position_request: CandidatePositionUpdateRequest,
    session: SessionDep,
    candidate_uuid: uuid.UUID = Query(
        ..., description="Candidate UUID for verification"
    ),
) -> CandidateTest:
    """Persist the candidate's current question so the attempt can resume elsewhere."""
    candidate_test = verify_candidate_uuid_access(
        session, candidate_test_id, candidate_uuid
    )
    if candidate_test.is_submitted:
        raise HTTPException(status_code=400, detail="Test already submitted")
    if (
        position_request.current_question_revision_id
        not in candidate_test.question_revision_ids
    ):
        raise HTTPException(
            status_code=403,
            detail="Question revision is not assigned to this candidate test.",
        )

    candidate_test.current_question_revision_id = (
        position_request.current_question_revision_id
    )
    session.add(candidate_test)
    session.commit()
    session.refresh(candidate_test)
    return candidate_test


@router.get(
    "/{candidate_test_id}/review-feedback",
    response_model=list[CandidateReviewResponse],
)
def get_review_feedback(
    candidate_test_id: int,
    session: SessionDep,
    candidate_uuid: uuid.UUID = Query(
        ..., description="Candidate UUID for verification"
    ),
    question_revision_ids: list[int] | None = Query(
        None, description="Optional list of question revision IDs for feedback"
    ),
) -> list[CandidateReviewResponse]:
    """Return correct answers and feedback for a candidate's completed test attempt."""
    candidate_test = verify_candidate_uuid_access(
        session, candidate_test_id, candidate_uuid
    )

    test = session.get(Test, candidate_test.test_id)
    if not test:
        raise HTTPException(status_code=404, detail="Test not found")

    effective = get_effective_test_flags(session, test)
    show_instant_feedback = bool(effective["show_feedback_immediately"])
    show_feedback_on_completion = bool(effective["show_feedback_on_completion"])

    if candidate_test.end_time is None and not show_instant_feedback:
        raise HTTPException(
            status_code=403,
            detail="Feedback is not enabled for this test during attempt",
        )

    if candidate_test.end_time is not None and not show_feedback_on_completion:
        raise HTTPException(
            status_code=403,
            detail="Post-submission feedback is not enabled for this test",
        )

    assigned_ids = set(candidate_test.question_revision_ids)
    if question_revision_ids:
        question_ids_to_fetch = [
            question_revision_id
            for question_revision_id in question_revision_ids
            if question_revision_id in assigned_ids
        ]
    else:
        question_ids_to_fetch = candidate_test.question_revision_ids

    submitted_answers = session.exec(
        select(CandidateTestAnswer).where(
            CandidateTestAnswer.candidate_test_id == candidate_test_id,
            col(CandidateTestAnswer.question_revision_id).in_(question_ids_to_fetch),
        )
    ).all()

    answers_by_question_id = {
        ans.question_revision_id: ans for ans in submitted_answers
    }

    question_revisions = session.exec(
        select(QuestionRevision).where(
            col(QuestionRevision.id).in_(question_ids_to_fetch)
        )
    ).all()

    revisions_by_id = {rev.id: rev for rev in question_revisions}

    question_ids = {
        rev.question_id for rev in question_revisions if rev.question_id is not None
    }
    tags_by_question_id: dict[int, dict[str, list[str]]] = {}
    if question_ids:
        tag_rows = session.exec(
            select(QuestionTag.question_id, TagType.name, Tag.name)
            .join(Tag, col(Tag.id) == col(QuestionTag.tag_id))
            .join(TagType, col(TagType.id) == col(Tag.tag_type_id))
            .where(
                col(QuestionTag.question_id).in_(question_ids),
                TagType.is_active,
                TagType.show_to_candidate,
                Tag.is_active,
            )
        ).all()
        for question_id_, tag_type_name, tag_name in tag_rows:
            tags_by_question_id.setdefault(question_id_, {}).setdefault(
                tag_type_name, []
            ).append(tag_name)

    feedback_list: list[CandidateReviewResponse] = []

    for question_id in question_ids_to_fetch:
        if question_revision := revisions_by_id.get(question_id):
            candidate_answer = answers_by_question_id.get(question_id)

            if candidate_answer and not candidate_answer.is_reviewed:
                candidate_answer.is_reviewed = True
                session.add(candidate_answer)

            correct_answer = question_revision.correct_answer
            if (
                question_revision.question_type == QuestionType.matrix_match
                and isinstance(correct_answer, dict)
            ):
                correct_answer = json.dumps(correct_answer)

            question_tags = (
                tags_by_question_id.get(question_revision.question_id, {})
                if question_revision.question_id is not None
                else {}
            )
            tags = [
                CandidateReviewTag(tag_type=tag_type_name, tag=tag_names)
                for tag_type_name, tag_names in question_tags.items()
            ]

            feedback_list.append(
                CandidateReviewResponse(
                    question_revision_id=question_id,
                    submitted_answer=(
                        candidate_answer.response if candidate_answer else None
                    ),
                    correct_answer=correct_answer,
                    solution=question_revision.solution,
                    tags=tags,
                )
            )

    session.commit()

    return feedback_list
