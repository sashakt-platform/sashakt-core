import csv
import json
import re
import uuid
from collections import defaultdict
from collections.abc import Callable, Generator, Sequence
from datetime import datetime
from io import StringIO
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from fastapi_pagination import Page
from fastapi_pagination.ext.sqlmodel import paginate
from sqlalchemy.orm import selectinload
from sqlmodel import col, exists, func, not_, or_, select, true

from app.api.deps import (
    CurrentUser,
    Pagination,
    SessionDep,
    get_user_permissions,
    permission_dependency,
)
from app.api.routes.candidate import (
    compute_result,
    get_or_create_certificate_download_url,
)
from app.api.routes.utils import get_current_time
from app.core.candidate import get_time_taken_seconds
from app.core.question_sets import is_sectioned_test
from app.core.roles import is_location_scoped_role
from app.core.sorting import (
    CandidateReportSortConfig,
    SortingParams,
    SortOrder,
    TestSortConfig,
    create_sorting_dependency,
)
from app.crud import organization_settings as crud_settings
from app.models import (
    Message,
    QuestionRevision,
    QuestionSet,
    QuestionType,
    State,
    Test,
    TestCreate,
    TestListPublic,
    TestPublic,
    TestPublicLimited,
    TestQuestion,
    TestState,
    TestTag,
    TestUpdate,
)
from app.models.candidate import (
    Candidate,
    CandidateReport,
    CandidateReportStatus,
    CandidateTest,
    CandidateTestAnswer,
    Result,
)
from app.models.form import Form, FormFieldPublic, FormPublic, FormResponse
from app.models.location import District
from app.models.role import Role
from app.models.tag import Tag, TagPublic
from app.models.test import (
    DeleteTest,
    MarksLevelEnum,
    QuestionSetCreate,
    QuestionSetPublic,
    QuestionSetSummaryPublic,
    QuestionSetUpdate,
    TagRandomCreate,
    TagRandomPublic,
    TestDistrict,
    TestLink,
    TestLinkPublic,
    TestStatus,
)
from app.models.user import User
from app.models.utils import TimeLeft
from app.services.certificate_tokens import resolve_form_response_values
from app.services.organization_nomenclature import resolve_nomenclature_for_test
from app.services.organization_settings_mapper import (
    fixed_overrides_for_test,
    get_effective_test_flags,
)
from app.services.organization_theme import resolve_theme_for_org

router = APIRouter(prefix="/test", tags=["Test"])


def transform_to_report(
    candidate_tests: list[CandidateTest] | Any,
    session: SessionDep,
    test: Test,
    question_sets_by_id: dict[int, QuestionSet],
    sectioned: bool,
) -> list[CandidateReport]:
    candidate_test_list: list[CandidateTest] = (
        list(candidate_tests)
        if not isinstance(candidate_tests, list)
        else candidate_tests
    )
    candidate_ids = {
        candidate_test.candidate_id for candidate_test in candidate_test_list
    }
    candidates_by_id = {
        candidate.id: candidate
        for candidate in session.exec(
            select(Candidate).where(col(Candidate.id).in_(candidate_ids))
        ).all()
        if candidate.id is not None
    }

    candidate_test_ids = [
        candidate_test.id
        for candidate_test in candidate_test_list
        if candidate_test.id is not None
    ]
    raw_form_responses_by_candidate_test: dict[int, dict[str, Any]] = {}
    if test.form_id and candidate_test_ids:
        form_response_rows = session.exec(
            select(FormResponse).where(
                col(FormResponse.candidate_test_id).in_(candidate_test_ids),
                FormResponse.form_id == test.form_id,
            )
        ).all()
        raw_form_responses_by_candidate_test = {
            form_response.candidate_test_id: form_response.responses
            for form_response in form_response_rows
            if form_response.responses
        }

    report_entries: list[CandidateReport] = []
    certificate_data_changed = False
    for candidate_test in candidate_test_list:
        candidate = candidates_by_id.get(candidate_test.candidate_id)
        if candidate and candidate.identity:
            if candidate_test.start_time and candidate_test.end_time:
                status = CandidateReportStatus.submitted
            else:
                status = CandidateReportStatus.not_submitted

            form_response: dict[str, Any] | None = None
            raw_responses = (
                raw_form_responses_by_candidate_test.get(candidate_test.id)
                if candidate_test.id is not None
                else None
            )
            if test.form_id and raw_responses:
                form_response = resolve_form_response_values(
                    form_id=test.form_id,
                    responses=raw_responses,
                    session=session,
                )

            result: Result | None = None
            if candidate_test.start_time and candidate_test.end_time:
                result = compute_result(
                    session,
                    candidate_test,
                    test,
                    question_sets_by_id,
                    sectioned,
                    include_sections=False,
                )
                had_token = bool(
                    candidate_test.certificate_data
                    and candidate_test.certificate_data.get("token")
                )
                result.certificate_download_url = (
                    get_or_create_certificate_download_url(
                        session,
                        candidate_test,
                        test,
                        result,
                        resolved_form_response=form_response,
                    )
                )
                if not had_token and result.certificate_download_url:
                    certificate_data_changed = True

            report_entries.append(
                CandidateReport(
                    candidate_id=candidate_test.candidate_id,
                    candidate_test_id=candidate_test.id,
                    candidate_uuid=candidate.identity,
                    status=status,
                    start_time=candidate_test.start_time,
                    end_time=candidate_test.end_time,
                    time_taken_seconds=get_time_taken_seconds(candidate_test),
                    result=result,
                    form_response=form_response,
                )
            )

    if certificate_data_changed:
        session.commit()
    return report_entries


CANDIDATE_REPORT_CSV_HEADERS = [
    "Candidate UUID",
    "Status",
    "Marks Obtained",
    "Marks Maximum",
    "Correct Answers",
    "Partially Correct Answers",
    "Incorrect Answers",
    "Mandatory Not Attempted",
    "Optional Not Attempted",
    "Total Questions",
    "Start Time",
    "End Time",
    "Time Taken (seconds)",
    "Form Response",
]


def format_form_response_for_csv(form_response: dict[str, Any] | None) -> str:
    if not form_response:
        return ""
    filtered = {
        key: value for key, value in form_response.items() if value not in (None, "N/A")
    }
    return json.dumps(filtered) if filtered else ""


def result_to_csv_fields(result: Result | None) -> list[Any]:
    if result is None:
        return [""] * 8
    return [
        result.marks_obtained,
        result.marks_maximum,
        result.correct_answer,
        result.partially_correct,
        result.incorrect_answer,
        result.mandatory_not_attempted,
        result.optional_not_attempted,
        result.total_questions,
    ]


def candidate_report_to_csv_row(entry: CandidateReport) -> list[Any]:
    return [
        str(entry.candidate_uuid),
        entry.status.value,
        *result_to_csv_fields(entry.result),
        entry.start_time.isoformat() if entry.start_time else "",
        entry.end_time.isoformat() if entry.end_time else "",
        entry.time_taken_seconds if entry.time_taken_seconds is not None else "",
        format_form_response_for_csv(entry.form_response),
    ]


def generate_candidate_report_csv_rows(
    session: SessionDep,
    query: Any,
    test: Test,
    question_sets_by_id: dict[int, QuestionSet],
    sectioned: bool,
) -> Generator[str]:
    buf = StringIO()
    writer = csv.writer(buf)
    writer.writerow(CANDIDATE_REPORT_CSV_HEADERS)
    yield buf.getvalue()

    candidate_tests = session.exec(query).all()
    for entry in transform_to_report(
        candidate_tests, session, test, question_sets_by_id, sectioned
    ):
        buf.seek(0)
        buf.truncate(0)
        writer.writerow(candidate_report_to_csv_row(entry))
        yield buf.getvalue()


# create sorting dependency
TestSorting = create_sorting_dependency(TestSortConfig)
TestSortingDep = Annotated[SortingParams, Depends(TestSorting)]

CandidateReportSorting = create_sorting_dependency(CandidateReportSortConfig)
CandidateReportSortingDep = Annotated[SortingParams, Depends(CandidateReportSorting)]


def check_test_type_permission(
    *, permissions: list[str], action: str, is_template: bool
) -> None:
    """Templates require '<action>_test_template'; regular tests require
    '<action>_test'. Exactly one of the two is checked, never both."""
    required = f"{action}_test_template" if is_template else f"{action}_test"
    if required not in permissions:
        raise HTTPException(
            status_code=403,
            detail=f"Not permitted to {action} this "
            f"{'test template' if is_template else 'test'}.",
        )


def require_test_type_permission(
    action: str, not_found_detail: str = "Test is not available"
) -> Callable[[int, SessionDep, list[str]], Test]:
    """Route dependency: fetch the test by the `test_id` path param and
    enforce the matching create/read/update/delete permission for its type
    (template vs regular) before the handler body runs. Returns the fetched
    test so handlers can reuse it instead of fetching it again."""

    def dependency(
        test_id: int,
        session: SessionDep,
        permissions: Annotated[list[str], Depends(get_user_permissions)],
    ) -> Test:
        test = session.get(Test, test_id)
        if not test:
            raise HTTPException(status_code=404, detail=not_found_detail)
        check_test_type_permission(
            permissions=permissions, action=action, is_template=test.is_template
        )
        return test

    return dependency


def require_create_test_permission(
    test_create: TestCreate,
    permissions: Annotated[list[str], Depends(get_user_permissions)],
) -> None:
    check_test_type_permission(
        permissions=permissions, action="create", is_template=test_create.is_template
    )


def require_list_test_permission(
    permissions: Annotated[list[str], Depends(get_user_permissions)],
    is_template: bool | None = None,
) -> None:
    check_test_type_permission(
        permissions=permissions, action="read", is_template=bool(is_template)
    )


def check_test_ownership(
    session: SessionDep,
    current_user: CurrentUser,
    test: Test,
    action: str = "update",
    role: Role | None = None,
) -> Role | None:
    if role is None:
        role = session.get(Role, current_user.role_id)
    if "access_all_tests" not in get_user_permissions(current_user):
        if test.created_by_id != current_user.id:
            raise HTTPException(
                status_code=403,
                detail=f"You can only {action} tests created by you.",
            )
    return role


def add_test_to_failure_list(test: Test, failure_list: list[TestListPublic]) -> None:
    failure_list.append(build_test_list_public_response(test))


def check_linked_question(session: SessionDep, test_id: int) -> bool:
    query = select(
        exists().where(
            col(CandidateTestAnswer.candidate_test_id).in_(
                select(CandidateTest.id).where(CandidateTest.test_id == test_id)
            )
        )
    )
    result = session.scalar(query)
    return bool(result)


def test_has_candidate_tests(session: SessionDep, test_id: int) -> bool:
    query = select(exists().where(col(CandidateTest.test_id) == test_id))
    result = session.scalar(query)
    return bool(result)


TEST_FIELDS_UPDATABLE_AFTER_CANDIDATE_ATTEMPT = {
    "name",
    "description",
    "state_ids",
    "district_ids",
    "tag_ids",
    "is_active",
}


def get_persisted_test_id(test: Test) -> int:
    if test.id is None:
        raise HTTPException(status_code=500, detail="Test is missing a database id.")
    return test.id


def build_random_tag_public(
    session: SessionDep,
    tag_count_mapping: list[TagRandomCreate],
) -> list[TagRandomPublic]:
    out: list[TagRandomPublic] = []
    for tag_count in tag_count_mapping or []:
        tag = session.get(Tag, tag_count.get("tag_id"))
        if not tag:
            continue
        count = max(int(tag_count.get("count") or 0), 0)
        out.append(TagRandomPublic(tag=TagPublic.model_validate(tag), count=count))
    return out


def get_test_question_links(session: SessionDep, test_id: int) -> list[TestQuestion]:
    return list(
        session.exec(
            select(TestQuestion)
            # Loaded here so the section summary can report question types
            # without a query per link.
            .options(selectinload(TestQuestion.question_revision))  # type: ignore[arg-type]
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


def build_question_set_publics(
    *,
    test_id: int,
    test_questions: list[TestQuestion],
    question_revisions_map: dict[int, QuestionRevision],
    question_sets: list[QuestionSet],
) -> list[QuestionSetPublic] | None:
    if not question_sets:
        return None

    grouped_question_links: dict[int, list[TestQuestion]] = defaultdict(list)
    for test_question in test_questions:
        if test_question.question_set_id is not None:
            grouped_question_links[test_question.question_set_id].append(test_question)

    return [
        QuestionSetPublic(
            id=question_set.id,
            created_date=question_set.created_date,
            modified_date=question_set.modified_date,
            test_id=test_id,
            title=question_set.title,
            description=question_set.description,
            max_questions_allowed_to_attempt=question_set.max_questions_allowed_to_attempt,
            display_order=question_set.display_order,
            marking_scheme=question_set.marking_scheme,
            question_revisions=[
                question_revisions_map[test_question.question_revision_id]
                for test_question in grouped_question_links.get(
                    question_set.id or -1, []
                )
                if test_question.question_revision_id in question_revisions_map
            ],
        )
        for question_set in question_sets
    ]


def _question_set_question_type(
    links: list[TestQuestion],
) -> QuestionType | None:
    """The type shared by a set's questions, or None if the set mixes types.

    Lets the candidate landing page say what a section asks for without sending
    every question.
    """
    types = {
        link.question_revision.question_type
        for link in links
        if link.question_revision is not None
    }
    if len(types) == 1:
        return types.pop()
    return None


def build_question_set_summary_publics(
    *,
    test_questions: list[TestQuestion],
    question_sets: list[QuestionSet],
) -> list[QuestionSetSummaryPublic] | None:
    if not question_sets:
        return None

    grouped_question_links: dict[int, list[TestQuestion]] = defaultdict(list)
    for test_question in test_questions:
        if test_question.question_set_id is not None:
            grouped_question_links[test_question.question_set_id].append(test_question)

    return [
        QuestionSetSummaryPublic(
            id=question_set.id,
            title=question_set.title,
            description=question_set.description,
            max_questions_allowed_to_attempt=question_set.max_questions_allowed_to_attempt,
            display_order=question_set.display_order,
            marking_scheme=question_set.marking_scheme,
            question_count=len(grouped_question_links.get(question_set.id or -1, [])),
            question_type=_question_set_question_type(
                grouped_question_links.get(question_set.id or -1, [])
            ),
        )
        for question_set in question_sets
    ]


def get_total_questions(test: Test, explicit_question_count: int) -> int:
    total_questions = (
        test.no_of_random_questions
        if test.random_questions and test.no_of_random_questions
        else explicit_question_count
    )
    if test.random_tag_count:
        total_questions += sum(
            tag_rule.get("count", 0) for tag_rule in test.random_tag_count
        )
    return total_questions


def _get_test_status(
    test: Test,
) -> TestStatus:
    if test.is_template:
        return None
    now = get_current_time()
    if test.start_time is not None and now < test.start_time:
        return "Scheduled"
    if test.end_time is not None and now > test.end_time:
        return "Completed"
    return "In Progress"


def build_test_public_response(session: SessionDep, test: Test) -> TestPublic:
    test_id = get_persisted_test_id(test)
    tags = session.exec(
        select(Tag).join(TestTag).where(TestTag.test_id == test_id)
    ).all()
    states = session.exec(
        select(State).join(TestState).where(TestState.test_id == test_id)
    ).all()
    districts = session.exec(
        select(District).join(TestDistrict).where(TestDistrict.test_id == test_id)
    ).all()

    test_questions = get_test_question_links(session, test_id)
    question_revision_ids = [
        test_question.question_revision_id for test_question in test_questions
    ]
    question_revisions_map = get_question_revisions_map(session, question_revision_ids)
    question_revisions = [
        question_revisions_map[question_revision_id]
        for question_revision_id in question_revision_ids
        if question_revision_id in question_revisions_map
    ]
    question_sets = get_test_question_sets(session, test_id)

    if question_sets:
        try:
            is_sectioned_test(
                test_questions,
                {
                    question_set.id: question_set
                    for question_set in question_sets
                    if question_set.id is not None
                },
                test_id=test_id,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    random_tag_public = (
        build_random_tag_public(session, test.random_tag_count)
        if test.random_tag_count
        else None
    )

    return TestPublic(
        **test.model_dump(),
        tags=tags,
        question_revisions=question_revisions,
        question_sets=build_question_set_publics(
            test_id=test_id,
            test_questions=test_questions,
            question_revisions_map=question_revisions_map,
            question_sets=question_sets,
        ),
        states=states,
        districts=districts,
        total_questions=get_total_questions(test, len(question_revisions)),
        random_tag_counts=random_tag_public,
        status=_get_test_status(test),
    )


def validate_question_set_payload(
    question_sets: Sequence[QuestionSetCreate | QuestionSetUpdate] | None,
) -> list[QuestionSetCreate | QuestionSetUpdate]:
    if not question_sets:
        return []

    seen_question_revision_ids: set[int] = set()
    seen_display_orders: set[int] = set()

    for question_set in question_sets:
        question_revision_ids = question_set.question_revision_ids or []
        if not question_revision_ids:
            raise HTTPException(
                status_code=400,
                detail="Each question set must include at least one question revision.",
            )
        if len(question_revision_ids) != len(set(question_revision_ids)):
            raise HTTPException(
                status_code=400,
                detail="Question revisions cannot be duplicated within a question set.",
            )
        if question_set.display_order in seen_display_orders:
            raise HTTPException(
                status_code=400,
                detail="Question set display_order values must be unique within a test.",
            )
        if question_set.max_questions_allowed_to_attempt > len(question_revision_ids):
            raise HTTPException(
                status_code=400,
                detail=(
                    "Question set max_questions_allowed_to_attempt cannot exceed "
                    "the number of questions in that set."
                ),
            )
        duplicate_question_ids = seen_question_revision_ids.intersection(
            question_revision_ids
        )
        if duplicate_question_ids:
            raise HTTPException(
                status_code=400,
                detail="Question revisions cannot be duplicated across question sets.",
            )
        seen_display_orders.add(question_set.display_order)
        seen_question_revision_ids.update(question_revision_ids)

    return list(question_sets)


def validate_test_membership_payload(
    session: SessionDep,
    *,
    question_revision_ids: list[int],
    question_sets: Sequence[QuestionSetCreate | QuestionSetUpdate] | None,
    random_tag_count: list[TagRandomCreate] | None,
) -> tuple[list[int], list[QuestionSetCreate | QuestionSetUpdate]]:
    validated_question_sets = validate_question_set_payload(question_sets)

    if validated_question_sets and random_tag_count:
        raise HTTPException(
            status_code=400,
            detail="Question-set tests do not support tag-based random question selection in this pass.",
        )

    if question_revision_ids and len(question_revision_ids) != len(
        set(question_revision_ids)
    ):
        raise HTTPException(
            status_code=400,
            detail="Question revisions cannot be duplicated within a test.",
        )

    expected_revision_ids = (
        question_revision_ids
        if not validated_question_sets
        else [
            question_revision_id
            for question_set in validated_question_sets
            for question_revision_id in question_set.question_revision_ids
        ]
    )

    if expected_revision_ids:
        # Only id + is_mandatory are needed; avoid loading full revision rows.
        is_mandatory_by_id: dict[int, bool] = {
            question_revision_id: is_mandatory
            for question_revision_id, is_mandatory in session.exec(
                select(QuestionRevision.id, QuestionRevision.is_mandatory).where(
                    col(QuestionRevision.id).in_(expected_revision_ids)
                )
            ).all()
            if question_revision_id is not None
        }
        missing_revision_ids = set(expected_revision_ids) - set(is_mandatory_by_id)
        if missing_revision_ids:
            raise HTTPException(
                status_code=404,
                detail="One or more question revisions were not found.",
            )
        for question_set in validated_question_sets:
            mandatory_question_count = sum(
                1
                for question_revision_id in question_set.question_revision_ids
                if is_mandatory_by_id[question_revision_id]
            )
            if mandatory_question_count > question_set.max_questions_allowed_to_attempt:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Question set '{question_set.title}' has "
                        f"{mandatory_question_count} mandatory question(s), but only "
                        f"{question_set.max_questions_allowed_to_attempt} question(s) "
                        "can be attempted."
                    ),
                )

    return question_revision_ids, validated_question_sets


def validate_random_question_config(
    *,
    random_questions: bool,
    no_of_random_questions: int | None,
    question_revision_ids: Sequence[int],
    question_sets_present: bool,
) -> None:
    if not random_questions:
        return

    if question_sets_present:
        raise HTTPException(
            status_code=400,
            detail=(
                "Question-set tests do not support random question selection in "
                "this pass."
            ),
        )

    if no_of_random_questions is None or no_of_random_questions < 1:
        raise HTTPException(
            status_code=400,
            detail=(
                "No. of random questions must be provided if random questions "
                "are enabled."
            ),
        )

    total_questions = len(question_revision_ids)
    if no_of_random_questions > total_questions:
        raise HTTPException(
            status_code=400,
            detail=(
                f"No. of random questions ({no_of_random_questions}) "
                f"cannot be greater than total questions added ({total_questions})"
            ),
        )


def replace_test_question_membership(
    session: SessionDep,
    *,
    test: Test,
    question_revision_ids: list[int],
    question_sets: list[QuestionSetCreate | QuestionSetUpdate],
) -> None:
    """Delete all question links/sets of a test and recreate them from the payload.

    Callers are responsible for ensuring no candidate has attempted the test.
    """
    test_id = get_persisted_test_id(test)
    for test_question in session.exec(
        select(TestQuestion).where(TestQuestion.test_id == test_id)
    ).all():
        session.delete(test_question)

    for question_set in get_test_question_sets(session, test_id):
        session.delete(question_set)

    session.flush()

    if question_sets:
        for question_set_payload in sorted(
            question_sets, key=lambda question_set: question_set.display_order
        ):
            question_set = QuestionSet(
                test_id=test_id,
                title=question_set_payload.title,
                description=question_set_payload.description,
                max_questions_allowed_to_attempt=question_set_payload.max_questions_allowed_to_attempt,
                display_order=question_set_payload.display_order,
                marking_scheme=question_set_payload.marking_scheme,
            )
            session.add(question_set)
            session.flush()
            for question_revision_id in question_set_payload.question_revision_ids:
                session.add(
                    TestQuestion(
                        test_id=test_id,
                        question_revision_id=question_revision_id,
                        question_set_id=question_set.id,
                    )
                )
        session.flush()
        return

    for question_revision_id in question_revision_ids:
        session.add(
            TestQuestion(
                test_id=test_id,
                question_revision_id=question_revision_id,
            )
        )
    session.flush()


def update_test_question_membership(
    session: SessionDep,
    *,
    test: Test,
    question_revision_ids: list[int],
    question_sets: list[QuestionSetCreate | QuestionSetUpdate],
) -> None:
    """Apply a question membership update, writing only what changed when possible.

    Question order is the insertion order of TestQuestion rows, so for flat
    (non-sectioned) tests:
    - unchanged order and membership -> no-op;
    - only removals and/or new questions appended at the end -> delete/insert those links;
    - anything else (reordering, sections involved) -> full replace.

    Callers are responsible for ensuring no candidate has attempted the test.
    """
    test_id = get_persisted_test_id(test)
    has_existing_question_sets = bool(
        session.scalar(select(exists().where(col(QuestionSet.test_id) == test_id)))
    )
    if question_sets or has_existing_question_sets:
        replace_test_question_membership(
            session,
            test=test,
            question_revision_ids=question_revision_ids,
            question_sets=question_sets,
        )
        return

    existing_links = list(
        session.exec(
            select(TestQuestion)
            .where(TestQuestion.test_id == test_id)
            .order_by(col(TestQuestion.id))
        ).all()
    )
    existing_ids = [link.question_revision_id for link in existing_links]
    if existing_ids == question_revision_ids:
        return

    requested_ids = set(question_revision_ids)
    existing_id_set = set(existing_ids)
    kept_ids = [
        question_revision_id
        for question_revision_id in existing_ids
        if question_revision_id in requested_ids
    ]
    added_ids = [
        question_revision_id
        for question_revision_id in question_revision_ids
        if question_revision_id not in existing_id_set
    ]
    if kept_ids + added_ids != question_revision_ids:
        # Reordered: TestQuestion ids define order, so rebuild the links.
        replace_test_question_membership(
            session,
            test=test,
            question_revision_ids=question_revision_ids,
            question_sets=[],
        )
        return

    for link in existing_links:
        if link.question_revision_id not in requested_ids:
            session.delete(link)
    session.flush()
    for question_revision_id in added_ids:
        session.add(
            TestQuestion(test_id=test_id, question_revision_id=question_revision_id)
        )
    session.flush()


def build_test_list_public_response(test: Test) -> TestListPublic:
    """Build the lightweight listing representation of a test (no question payloads)."""
    return TestListPublic(
        **test.model_dump(),
        tags=test.tags or [],
        status=_get_test_status(test),
    )


def transform_tests_to_list_public(tests: list[Test] | Any) -> list[TestListPublic]:
    """Transform a page of Test objects to lightweight TestListPublic objects."""
    return [build_test_list_public_response(test) for test in tests]


def validate_test_time_config(
    start_time: datetime | None, end_time: datetime | None, time_limit: int | None
) -> None:
    if start_time and end_time:
        if end_time <= start_time:
            raise HTTPException(
                status_code=400,
                detail="End time cannot be earlier than start time.",
            )
        if time_limit is not None:
            total_seconds = (end_time - start_time).total_seconds()
            if time_limit * 60 > total_seconds:
                raise HTTPException(
                    status_code=400,
                    detail="Time limit cannot be more than the duration between start and end time.",
                )


def resolve_test_by_uuid(session: SessionDep, test_uuid: str) -> Test | None:
    """
    Look up a Test by a UUID that may be either a TestLink.uuid or the
    legacy Test.link value. TestLink takes precedence.
    """
    test_link = session.exec(select(TestLink).where(TestLink.uuid == test_uuid)).first()
    if test_link:
        return session.get(Test, test_link.test_id)
    return None


# Public endpoint to get basic test information (for landing page)
@router.get("/public/{test_uuid}", response_model=TestPublicLimited)
def get_public_test_info(test_uuid: str, session: SessionDep) -> TestPublicLimited:
    """
    Get public information for a test using its UUID link.
    This endpoint is for the test landing page before starting the test.
    No authentication required.
    """
    test = resolve_test_by_uuid(session, test_uuid)
    if not test or test.is_active is False:
        raise HTTPException(status_code=404, detail="Test not found or not active")
    current_time = get_current_time()
    if test.end_time is not None and test.end_time < current_time:
        raise HTTPException(status_code=400, detail="Test has already ended")

    test_id = get_persisted_test_id(test)
    test_questions = get_test_question_links(session, test_id)
    question_sets = get_test_question_sets(session, test_id)
    total_questions = get_total_questions(test, len(test_questions))

    # Include form structure if form_id is set
    form_public: FormPublic | None = None
    if test.form_id:
        form = session.exec(
            select(Form)
            .options(selectinload(Form.fields))  # type: ignore[arg-type]
            .where(Form.id == test.form_id)
        ).first()
        if form:
            fields_public = [
                FormFieldPublic(**field.model_dump())
                for field in sorted(form.fields or [], key=lambda f: f.order)
            ]
            form_public = FormPublic(
                **form.model_dump(exclude={"fields"}),
                fields=fields_public,
            )

    # Apply org-settings runtime overrides so a feature the admin has since
    # disabled (e.g. mark_for_review) is reflected in the landing payload even
    # when the test row was created before the admin's change.
    test_data = get_effective_test_flags(session, test)
    nomenclature = resolve_nomenclature_for_test(session, test)

    return TestPublicLimited(
        **test_data,
        total_questions=total_questions,
        question_sets=build_question_set_summary_publics(
            test_questions=test_questions,
            question_sets=question_sets,
        ),
        form=form_public,
        nomenclature=nomenclature,
        theme=resolve_theme_for_org(session, test.organization_id),
        link=test_uuid,
        blocks_anonymous_start=crud_settings.blocks_anonymous_starts(
            session=session, organization_id=test.organization_id
        ),
    )


# Create a Test
@router.post(
    "",
    response_model=TestListPublic,
    dependencies=[Depends(require_create_test_permission)],
)
def create_test(
    test_create: TestCreate,
    session: SessionDep,
    current_user: CurrentUser,
) -> TestListPublic:
    """Create a new test. Returns a lightweight representation; use GET /test/{id} for full details."""
    question_revision_ids, question_sets = validate_test_membership_payload(
        session,
        question_revision_ids=test_create.question_revision_ids or [],
        question_sets=test_create.question_sets,
        random_tag_count=test_create.random_tag_count,
    )
    test_data = test_create.model_dump(
        exclude={
            "tag_ids",
            "question_revision_ids",
            "question_sets",
            "state_ids",
            "district_ids",
        }
    )
    test_data["created_by_id"] = current_user.id
    test_data["organization_id"] = current_user.organization_id

    if current_user.organization_id is not None:
        settings_payload = crud_settings.get_payload(
            session=session, organization_id=current_user.organization_id
        )
        if settings_payload is not None:
            test_data.update(fixed_overrides_for_test(settings_payload))

    validate_test_time_config(
        test_data.get("start_time"),
        test_data.get("end_time"),
        test_data.get("time_limit"),
    )
    test = Test.model_validate(test_data)
    effective_question_revision_ids = (
        question_revision_ids
        if not question_sets
        else [
            question_revision_id
            for question_set in question_sets
            for question_revision_id in question_set.question_revision_ids
        ]
    )
    validate_random_question_config(
        random_questions=test.random_questions,
        no_of_random_questions=test.no_of_random_questions,
        question_revision_ids=effective_question_revision_ids,
        question_sets_present=bool(question_sets),
    )

    session.add(test)
    session.flush()

    if test_create.tag_ids:
        tag_ids = test_create.tag_ids
        tag_links = [TestTag(test_id=test.id, tag_id=tag_id) for tag_id in tag_ids]
        session.add_all(tag_links)

    replace_test_question_membership(
        session,
        test=test,
        question_revision_ids=question_revision_ids,
        question_sets=question_sets,
    )

    if test_create.state_ids:
        state_ids = test_create.state_ids
        state_links = [
            TestState(test_id=test.id, state_id=state_id) for state_id in state_ids
        ]
        session.add_all(state_links)
    if test_create.district_ids:
        district_ids = test_create.district_ids
        district_links = [
            TestDistrict(test_id=test.id, district_id=district_id)
            for district_id in district_ids
        ]
        session.add_all(district_links)

    session.commit()
    session.refresh(test)

    return build_test_list_public_response(test)


# Get All Tests
@router.get(
    "",
    response_model=Page[TestListPublic],
    dependencies=[Depends(require_list_test_permission)],
)
def get_test(
    session: SessionDep,
    current_user: CurrentUser,
    sorting: TestSortingDep,
    params: Pagination = Depends(),
    marks_level: MarksLevelEnum | None = None,
    name: str | None = None,
    description: str | None = None,
    start_time_gte: datetime | None = None,
    start_time_lte: datetime | None = None,
    end_time_gte: datetime | None = None,
    end_time_lte: datetime | None = None,
    time_limit_gte: int | None = None,
    time_limit_lte: int | None = None,
    completion_message: str | None = None,
    start_instructions: str | None = None,
    no_of_attempts: int | None = None,
    no_of_attempts_gte: int | None = None,
    no_of_attempts_lte: int | None = None,
    shuffle: bool | None = None,
    random_questions: bool | None = None,
    no_of_random_questions: int | None = None,
    no_of_random_questions_gte: int | None = Query(None),
    no_of_random_questions_lte: int | None = None,
    question_pagination: int | None = None,
    is_template: bool | None = None,
    created_by: list[int] | None = Query(None),
    tag_ids: list[int] | None = Query(None),
    tag_type_ids: list[int] | None = Query(None),
    state_ids: list[int] | None = Query(None),
    district_ids: list[int] | None = Query(None),
    is_active: bool | None = None,
    my_tests: bool | None = None,
    permissions: list[str] = Depends(get_user_permissions),
) -> Page[TestListPublic]:
    """List tests (lightweight: no question payloads)."""
    query = (
        select(Test)
        .options(selectinload(Test.tags))  # type: ignore[arg-type]
        .where(Test.organization_id == current_user.organization_id)
    )

    if is_location_scoped_role(current_user.role):
        current_user_district_ids = (
            [district.id for district in current_user.districts]
            if current_user.districts
            else []
        )
        if current_user_district_ids:
            # tests assigned to current users district
            district_subquery = (
                select(TestDistrict.test_id)
                .where(col(TestDistrict.district_id).in_(current_user_district_ids))
                .distinct()
            )

            # tests assigned to the state(s) the user's districts belong to
            current_user_state_ids_from_districts = [
                district.state_id
                for district in (current_user.districts or [])
                if district.state_id is not None
            ]
            state_subquery = (
                select(TestState.test_id)
                .where(
                    col(TestState.state_id).in_(current_user_state_ids_from_districts)
                )
                .where(
                    ~exists(
                        select(TestDistrict.test_id).where(
                            TestDistrict.test_id == TestState.test_id
                        )
                    )
                )
                .distinct()
            )

            # show only tests matching users district OR tests matching users state
            # OR tests created by the user (regardless of location)
            # general (unmapped) tests are intentionally excluded for district-scoped users
            query = query.where(
                or_(
                    col(Test.id).in_(district_subquery),
                    col(Test.id).in_(state_subquery),
                    Test.created_by_id == current_user.id,
                )
            )
        else:
            current_user_state_ids = (
                [state.id for state in current_user.states]
                if current_user.states
                else []
            )
            if current_user_state_ids:
                # tests assigned to current users state but NOT also assigned to any district
                state_subquery = (
                    select(TestState.test_id)
                    .where(col(TestState.state_id).in_(current_user_state_ids))
                    .where(
                        ~exists(
                            select(TestDistrict.test_id).where(
                                TestDistrict.test_id == TestState.test_id
                            )
                        )
                    )
                    .distinct()
                )

                # only show tests explicitly mapped to the user's state
                # OR tests created by the user (regardless of location)
                query = query.where(
                    or_(
                        col(Test.id).in_(state_subquery),
                        Test.created_by_id == current_user.id,
                    )
                )

        # if no district or state assigned, show all tests (no filter applied)

    # apply default sorting if no sorting was specified
    sorting_with_default = sorting.apply_default_if_none(
        "modified_date", SortOrder.DESC
    )
    query = sorting_with_default.apply_to_query(query, TestSortConfig)

    # apply filters only if they're provided
    if is_active is not None:
        query = query.where(Test.is_active == is_active)

    if name is not None:
        query = query.where(
            func.lower(Test.name).contains(name.strip().lower(), autoescape=True)
        )

    if description is not None:
        query = query.where(
            func.lower(Test.description).contains(
                description.strip().lower(), autoescape=True
            )
        )

    if completion_message is not None:
        query = query.where(col(Test.completion_message).contains(completion_message))

    if start_instructions is not None:
        query = query.where(col(Test.start_instructions).contains(start_instructions))

    if start_time_gte is not None and Test.start_time is not None:
        query = query.where(Test.start_time >= start_time_gte)
    if start_time_lte is not None and Test.start_time is not None:
        query = query.where(Test.start_time <= start_time_lte)

    if end_time_gte is not None and Test.end_time is not None:
        query = query.where(Test.end_time >= end_time_gte)
    if end_time_lte is not None and Test.end_time is not None:
        query = query.where(Test.end_time <= end_time_lte)

    if time_limit_gte is not None and Test.time_limit is not None:
        query = query.where(Test.time_limit >= time_limit_gte)
    if time_limit_lte is not None and Test.time_limit is not None:
        query = query.where(Test.time_limit <= time_limit_lte)

    if marks_level is not None and Test.marks_level is not None:
        query = query.where(Test.marks_level == marks_level)

    if no_of_attempts is not None and Test.no_of_attempts is not None:
        query = query.where(Test.no_of_attempts == no_of_attempts)

    if no_of_attempts_gte is not None and Test.no_of_attempts is not None:
        query = query.where(Test.no_of_attempts >= no_of_attempts_gte)
    if no_of_attempts_lte is not None and Test.no_of_attempts is not None:
        query = query.where(Test.no_of_attempts <= no_of_attempts_lte)

    if shuffle is not None:
        query = query.where(Test.shuffle == shuffle)

    if random_questions is not None:
        query = query.where(Test.random_questions == random_questions)

    if no_of_random_questions is not None:
        query = query.where(Test.no_of_random_questions == no_of_random_questions)
    if (
        no_of_random_questions_gte is not None
        and Test.no_of_random_questions is not None
    ):
        query = query.where(Test.no_of_random_questions >= no_of_random_questions_gte)
    if (
        no_of_random_questions_lte is not None
        and Test.no_of_random_questions is not None
    ):
        query = query.where(Test.no_of_random_questions <= no_of_random_questions_lte)

    if question_pagination is not None:
        query = query.where(Test.question_pagination == question_pagination)

    if is_template is not None:
        query = query.where(Test.is_template == is_template)
    elif "read_test_template" not in permissions:
        query = query.where(not_(Test.is_template))

    if created_by is not None:
        query = query.where(col(Test.created_by_id).in_(created_by))

    if tag_ids:
        tag_subquery = (
            select(TestTag.test_id).where(col(TestTag.tag_id).in_(tag_ids)).distinct()
        )
        query = query.where(col(Test.id).in_(tag_subquery))

    if tag_type_ids:
        tag_subquery = (
            select(TestTag.test_id)
            .join(Tag)
            .where(col(Tag.tag_type_id).in_(tag_type_ids))
            .distinct()
        )
        query = query.where(col(Test.id).in_(tag_subquery))

    if state_ids:
        state_subquery = (
            select(TestState.test_id)
            .where(col(TestState.state_id).in_(state_ids))
            .distinct()
        )
        query = query.where(col(Test.id).in_(state_subquery))

    if district_ids:
        district_subquery = (
            select(TestDistrict.test_id)
            .where(col(TestDistrict.district_id).in_(district_ids))
            .distinct()
        )
        query = query.where(col(Test.id).in_(district_subquery))

    if my_tests is not None:
        if my_tests:
            query = query.where(Test.created_by_id == current_user.id)
        else:
            query = query.where(Test.created_by_id != current_user.id)

    tests: Page[TestListPublic] = paginate(
        session,
        query,
        params,
        transformer=transform_tests_to_list_public,
    )

    return tests


@router.get(
    "/{test_id}/link",
    response_model=TestLinkPublic,
    dependencies=[Depends(permission_dependency("read_test"))],
)
def get_or_create_test_link(
    test_id: int,
    session: SessionDep,
    current_user: CurrentUser,
) -> TestLinkPublic:
    """
    Return the unique shareable link UUID for the current admin and this test.
    If none exists yet, one is generated and persisted. Idempotent.
    """
    test = session.get(Test, test_id)
    if not test:
        raise HTTPException(status_code=404, detail="Test not found")
    if test.is_template:
        raise HTTPException(
            status_code=400, detail="Templates do not have shareable links."
        )
    assert current_user.id is not None
    existing = session.exec(
        select(TestLink).where(
            TestLink.test_id == test_id, TestLink.created_by_id == current_user.id
        )
    ).first()
    if existing:
        return TestLinkPublic.model_validate(existing)
    new_link = TestLink(
        uuid=str(uuid.uuid4()), test_id=test_id, created_by_id=current_user.id
    )
    session.add(new_link)
    session.commit()
    session.refresh(new_link)
    assert new_link.id is not None
    return TestLinkPublic.model_validate(new_link)


@router.get(
    "/{test_id}",
    response_model=TestPublic,
)
def get_test_by_id(
    session: SessionDep,
    current_user: CurrentUser,
    test: Test = Depends(require_test_type_permission("read")),
) -> TestPublic:
    """Retrieve a test by ID."""
    if test.organization_id != current_user.organization_id:
        raise HTTPException(
            status_code=403, detail="Not authorized to access this test"
        )

    return build_test_public_response(session, test)


@router.get(
    "/{test_id}/has-candidate-tests",
    response_model=bool,
    dependencies=[Depends(permission_dependency("read_test"))],
)
def get_test_has_candidate_tests(
    test_id: int,
    session: SessionDep,
    current_user: CurrentUser,
) -> bool:
    """Check whether any candidate has taken (or started) this test."""
    test = session.get(Test, test_id)
    if not test or test.organization_id != current_user.organization_id:
        raise HTTPException(status_code=404, detail="Test is not available")

    return test_has_candidate_tests(session, test_id)


@router.get(
    "/{test_id}/candidate-report",
    response_model=Page[CandidateReport],
    dependencies=[Depends(permission_dependency("read_test"))],
)
def get_candidate_report(
    test_id: int,
    session: SessionDep,
    current_user: CurrentUser,
    sorting: CandidateReportSortingDep,
    params: Pagination = Depends(),
    search: str | None = None,
) -> Page[CandidateReport]:
    """Get per-candidate scores, status and time-taken for a test."""

    test = session.get(Test, test_id)
    if not test:
        raise HTTPException(status_code=404, detail="Test not found")
    if test.organization_id != current_user.organization_id:
        raise HTTPException(
            status_code=403, detail="Not authorized to access this test"
        )

    query = (
        select(CandidateTest)
        .join(Candidate, col(Candidate.id) == CandidateTest.candidate_id)
        .where(
            CandidateTest.test_id == test_id,
            col(Candidate.identity).is_not(None),
            Candidate.organization_id == current_user.organization_id,
        )
    )

    if search:
        search_term = search.strip()
        response_kv = (
            func.json_each_text(FormResponse.responses)
            .table_valued("key", "value")
            .lateral()
        )
        response_value_matches = (
            select(1)
            .select_from(FormResponse)
            .join(response_kv, true())
            .where(
                FormResponse.candidate_test_id == CandidateTest.id,
                FormResponse.form_id == test.form_id,
                response_kv.c.value.icontains(search_term, autoescape=True),
            )
            .exists()
        )
        query = query.where(response_value_matches)

    if sorting.is_sorting_requested():
        query = sorting.apply_to_query(query, CandidateReportSortConfig)
    else:
        query = query.order_by(col(CandidateTest.id))

    test_questions = get_test_question_links(session, test_id)
    question_sets = get_test_question_sets(session, test_id)
    question_sets_by_id = {qs.id: qs for qs in question_sets if qs.id is not None}
    try:
        sectioned = is_sectioned_test(
            test_questions, question_sets_by_id, test_id=test_id
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    result: Page[CandidateReport] = paginate(
        session,
        query,
        params,
        transformer=lambda items: transform_to_report(
            items, session, test, question_sets_by_id, sectioned
        ),
    )
    return result


def sync_test_link_ids(
    session: SessionDep,
    *,
    test_id: int,
    link_model: type[TestTag] | type[TestState] | type[TestDistrict],
    related_id_field: str,
    current_ids: set[int],
    requested_ids: list[int] | None,
) -> None:
    """Reconcile a test's linked rows (tags/states/districts) with the requested ids."""
    requested_ids_set = set(requested_ids or [])
    remove_ids = current_ids - requested_ids_set
    add_ids = requested_ids_set - current_ids

    if not remove_ids and not add_ids:
        return

    if remove_ids:
        link_rows_to_remove = session.exec(
            select(link_model).where(
                link_model.test_id == test_id,
                col(getattr(link_model, related_id_field)).in_(remove_ids),
            )
        ).all()
        for link_row in link_rows_to_remove:
            session.delete(link_row)

    if add_ids:
        session.add_all(
            link_model(test_id=test_id, **{related_id_field: related_id})
            for related_id in add_ids
        )

    session.flush()


@router.get(
    "/{test_id}/candidate-report/export",
    dependencies=[Depends(permission_dependency("read_test"))],
)
def export_candidate_report(
    test_id: int,
    session: SessionDep,
    current_user: CurrentUser,
    sorting: CandidateReportSortingDep,
) -> StreamingResponse:
    """Export all candidate responses for a test as a downloadable CSV."""

    test = session.get(Test, test_id)
    if not test:
        raise HTTPException(status_code=404, detail="Test not found")
    if test.organization_id != current_user.organization_id:
        raise HTTPException(
            status_code=403, detail="Not authorized to access this test"
        )

    query = (
        select(CandidateTest)
        .join(Candidate, col(Candidate.id) == CandidateTest.candidate_id)
        .where(
            CandidateTest.test_id == test_id,
            col(Candidate.identity).is_not(None),
            Candidate.organization_id == current_user.organization_id,
        )
    )

    if sorting.is_sorting_requested():
        query = sorting.apply_to_query(query, CandidateReportSortConfig)
    else:
        query = query.order_by(col(CandidateTest.id))

    test_questions = get_test_question_links(session, test_id)
    question_sets = get_test_question_sets(session, test_id)
    question_sets_by_id = {qs.id: qs for qs in question_sets if qs.id is not None}
    try:
        sectioned = is_sectioned_test(
            test_questions, question_sets_by_id, test_id=test_id
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    safe_test_name = re.sub(r'[\\/:"\r\n]+', "_", test.name).strip() or str(test_id)
    filename = f"{safe_test_name}-responses.csv"

    return StreamingResponse(
        generate_candidate_report_csv_rows(
            session, query, test, question_sets_by_id, sectioned
        ),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.put(
    "/{test_id}",
    response_model=TestListPublic,
)
def update_test(
    test_id: int,
    test_update: TestUpdate,
    session: SessionDep,
    current_user: CurrentUser,
    test: Test = Depends(require_test_type_permission("update")),
) -> TestListPublic:
    """Update a test. Only fields sent in the request are changed.

    Returns a lightweight representation; use GET /test/{id} for full details.
    """
    check_test_ownership(session, current_user, test)

    disallowed_fields_requested = test_update.model_fields_set - (
        TEST_FIELDS_UPDATABLE_AFTER_CANDIDATE_ATTEMPT
    )
    if disallowed_fields_requested and test_has_candidate_tests(session, test_id):
        raise HTTPException(
            status_code=409,
            detail="This test cannot be updated because candidates have already attempted it.",
        )

    membership_fields = {"question_revision_ids", "question_sets"}
    membership_update_requested = bool(
        membership_fields.intersection(test_update.model_fields_set)
    )
    if membership_update_requested:
        question_revision_ids, question_sets = validate_test_membership_payload(
            session,
            question_revision_ids=test_update.question_revision_ids or [],
            question_sets=test_update.question_sets,
            random_tag_count=test_update.random_tag_count,
        )
    else:
        question_revision_ids = []
        question_sets = []

    if (
        test_update.start_time is not None
        or test_update.end_time is not None
        or test_update.time_limit is not None
    ):
        start_time = (
            test_update.start_time
            if test_update.start_time is not None
            else test.start_time
        )
        end_time = (
            test_update.end_time if test_update.end_time is not None else test.end_time
        )
        time_limit = (
            test_update.time_limit
            if test_update.time_limit is not None
            else test.time_limit
        )
        validate_test_time_config(start_time, end_time, time_limit)

    effective_random_questions = (
        test_update.random_questions
        if "random_questions" in test_update.model_fields_set
        else test.random_questions
    )
    # Random-question validation is a no-op when random questions are off, so only
    # load the stored membership when it is actually needed.
    if effective_random_questions:
        if membership_update_requested:
            effective_question_revision_ids = (
                question_revision_ids
                if not question_sets
                else [
                    question_revision_id
                    for question_set in question_sets
                    for question_revision_id in question_set.question_revision_ids
                ]
            )
            question_sets_present = bool(question_sets)
        else:
            effective_question_revision_ids = list(
                session.exec(
                    select(TestQuestion.question_revision_id).where(
                        TestQuestion.test_id == test_id
                    )
                ).all()
            )
            question_sets_present = bool(
                session.scalar(
                    select(exists().where(col(QuestionSet.test_id) == test_id))
                )
            )
        validate_random_question_config(
            random_questions=effective_random_questions,
            no_of_random_questions=(
                test_update.no_of_random_questions
                if "no_of_random_questions" in test_update.model_fields_set
                else test.no_of_random_questions
            ),
            question_revision_ids=effective_question_revision_ids,
            question_sets_present=question_sets_present,
        )

    # Updating Tags
    if "tag_ids" in test_update.model_fields_set:
        sync_test_link_ids(
            session,
            test_id=test_id,
            link_model=TestTag,
            related_id_field="tag_id",
            current_ids={tag.id for tag in (test.tags or []) if tag.id is not None},
            requested_ids=test_update.tag_ids,
        )

    if membership_update_requested:
        # Membership fields are not in TEST_FIELDS_UPDATABLE_AFTER_CANDIDATE_ATTEMPT,
        # so the candidate-attempt check above has already run.
        update_test_question_membership(
            session,
            test=test,
            question_revision_ids=question_revision_ids,
            question_sets=question_sets,
        )

    # Updating States
    if "state_ids" in test_update.model_fields_set:
        sync_test_link_ids(
            session,
            test_id=test_id,
            link_model=TestState,
            related_id_field="state_id",
            current_ids={
                state.id for state in (test.states or []) if state.id is not None
            },
            requested_ids=test_update.state_ids,
        )

    # Updating Districts
    if "district_ids" in test_update.model_fields_set:
        sync_test_link_ids(
            session,
            test_id=test_id,
            link_model=TestDistrict,
            related_id_field="district_id",
            current_ids={
                district.id
                for district in (test.districts or [])
                if district.id is not None
            },
            requested_ids=test_update.district_ids,
        )
    test_data = test_update.model_dump(
        exclude_unset=True,
        exclude={
            "tag_ids",
            "question_revision_ids",
            "question_sets",
            "state_ids",
            "district_ids",
        },
    )
    if test.organization_id is not None:
        settings_payload = crud_settings.get_payload(
            session=session, organization_id=test.organization_id
        )
        if settings_payload is not None:
            test_data.update(fixed_overrides_for_test(settings_payload))
    test.sqlmodel_update(test_data)
    session.add(test)
    session.commit()
    session.refresh(test)

    return build_test_list_public_response(test)


@router.patch(
    "/{test_id}",
    response_model=TestPublic,
)
def visibility_test(
    session: SessionDep,
    current_user: CurrentUser,
    is_active: bool = Query(False, description="Set visibility of Test"),
    test: Test = Depends(require_test_type_permission("update")),
) -> TestPublic:
    """Set test visibility."""
    check_test_ownership(session, current_user, test)

    test.is_active = is_active
    session.add(test)
    session.commit()
    session.refresh(test)

    return build_test_public_response(session, test)


@router.delete(
    "/{test_id}",
)
def delete_test(
    test_id: int,
    session: SessionDep,
    current_user: CurrentUser,
    test: Test = Depends(require_test_type_permission("delete")),
) -> Message:
    """Delete a test."""
    check_test_ownership(session, current_user, test, action="delete")

    if check_linked_question(session, test_id):
        raise HTTPException(
            status_code=422,
            detail="Cannot delete test. One or more answers have already been submitted for its questions.",
        )

    session.delete(test)
    session.commit()

    return Message(message="Test deleted successfully")


@router.delete(
    "",
    response_model=DeleteTest,
)
def bulk_delete_question(
    session: SessionDep,
    current_user: CurrentUser,
    test_ids: list[int] = Body(...),
    permissions: list[str] = Depends(get_user_permissions),
) -> DeleteTest:
    """bulk delete test"""
    success_count = 0
    failure_list: list[TestListPublic] = []

    current_user_org_id = current_user.organization_id

    db_test = session.exec(
        select(Test)
        .join(User)
        .where(Test.created_by_id == User.id)
        .where(col(Test.id).in_(test_ids), User.organization_id == current_user_org_id)
    ).all()

    found_ids = {q.id for q in db_test}
    missing_ids = set(test_ids) - found_ids
    if missing_ids:
        raise HTTPException(
            status_code=404, detail="Invalid Tests selected for deletion"
        )

    role = session.get(Role, current_user.role_id)
    for test in db_test:
        try:
            check_test_type_permission(
                permissions=permissions, action="delete", is_template=test.is_template
            )
            check_test_ownership(
                session, current_user, test, action="delete", role=role
            )

            if test.id is not None and check_linked_question(session, test.id):
                add_test_to_failure_list(test, failure_list)
            else:
                session.delete(test)
                success_count += 1

        except HTTPException:
            add_test_to_failure_list(test, failure_list)

    session.commit()
    return DeleteTest(
        delete_success_count=success_count, delete_failure_list=failure_list or None
    )


@router.get("/public/time_left/{test_uuid}", response_model=TimeLeft)
def get_time_before_test_start_public(test_uuid: str, session: SessionDep) -> TimeLeft:
    """Get time before the test starts."""
    test = resolve_test_by_uuid(session, test_uuid)
    if not test or test.is_active is False:
        raise HTTPException(status_code=404, detail="Test not found or not active")
    if test.start_time is None:
        return TimeLeft(time_left=0)
    current_time = get_current_time()
    start_time = test.start_time
    if current_time >= start_time:
        return TimeLeft(time_left=0)
    seconds_left = (start_time - current_time).total_seconds()
    return TimeLeft(time_left=int(seconds_left))


@router.post(
    "/{test_id}/clone",
    response_model=TestPublic,
)
def clone_test(
    session: SessionDep,
    current_user: CurrentUser,
    original: Test = Depends(
        require_test_type_permission("create", not_found_detail="Test not found")
    ),
) -> TestPublic:
    """Duplicate an existing test, creating an independent copy owned by the current user."""
    original_id = get_persisted_test_id(original)

    test_data = original.model_dump(exclude={"id", "created_date", "modified_date"})
    test_data["name"] = f"Copy of {original.name}"
    test_data["created_by_id"] = current_user.id
    test_data["organization_id"] = current_user.organization_id

    new_test = Test.model_validate(test_data)
    session.add(new_test)
    session.flush()

    tag_links = session.exec(
        select(TestTag).where(TestTag.test_id == original_id)
    ).all()
    for tag_link in tag_links:
        session.add(TestTag(test_id=new_test.id, tag_id=tag_link.tag_id))

    original_question_sets = get_test_question_sets(session, original_id)
    question_set_id_map: dict[int, int] = {}
    for original_question_set in original_question_sets:
        new_question_set = QuestionSet(
            test_id=new_test.id,
            title=original_question_set.title,
            description=original_question_set.description,
            max_questions_allowed_to_attempt=original_question_set.max_questions_allowed_to_attempt,
            display_order=original_question_set.display_order,
            marking_scheme=original_question_set.marking_scheme,
        )
        session.add(new_question_set)
        session.flush()
        if original_question_set.id is not None and new_question_set.id is not None:
            question_set_id_map[original_question_set.id] = new_question_set.id

    question_links = session.exec(
        select(TestQuestion)
        .where(TestQuestion.test_id == original_id)
        .order_by(col(TestQuestion.id))
    ).all()
    for ql in question_links:
        session.add(
            TestQuestion(
                test_id=new_test.id,
                question_revision_id=ql.question_revision_id,
                question_set_id=(
                    question_set_id_map.get(ql.question_set_id)
                    if ql.question_set_id is not None
                    else None
                ),
            )
        )
    state_links = session.exec(
        select(TestState).where(TestState.test_id == original.id)
    ).all()
    for sl in state_links:
        session.add(TestState(test_id=new_test.id, state_id=sl.state_id))
    district_links = session.exec(
        select(TestDistrict).where(TestDistrict.test_id == original.id)
    ).all()
    for dl in district_links:
        session.add(TestDistrict(test_id=new_test.id, district_id=dl.district_id))
    session.commit()
    session.refresh(new_test)

    return build_test_public_response(session, new_test)
