import enum
from datetime import datetime
from typing import TYPE_CHECKING, Literal, Optional, Self

from pydantic import model_validator
from sqlmodel import JSON, Field, Relationship, SQLModel, UniqueConstraint
from typing_extensions import TypedDict

from app.core.timezone import get_timezone_aware_now
from app.models import CandidateTest
from app.models.organization import Organization
from app.models.utils import DEFAULT_LOCALE, LocaleEnum, MarkingScheme, QuestionType

TestStatus = Literal["In Progress", "Completed", "Scheduled", None]


class MarksLevelEnum(enum.StrEnum):
    QUESTION = "question"
    TEST = "test"


class OMRMode(enum.StrEnum):
    NEVER = "NEVER"
    ALWAYS = "ALWAYS"
    OPTIONAL = "OPTIONAL"


if TYPE_CHECKING:
    from app.models import (
        Candidate,
        QuestionRevision,
        Tag,
        TagPublic,
        User,
    )
    from app.models.certificate import Certificate
    from app.models.form import Form, FormPublic
    from app.models.location import District, State


class TagRandomCreate(TypedDict):
    tag_id: int
    count: int


class TagRandomPublic(SQLModel):
    tag: "TagPublic"
    count: int


class QuestionSetBase(SQLModel):
    title: str = Field(nullable=False, description="Title of the question set")
    description: str | None = Field(
        default=None,
        nullable=True,
        description="Optional description for the question set",
    )
    max_questions_allowed_to_attempt: int = Field(
        ge=1,
        nullable=False,
        description="Maximum number of questions a candidate can attempt in this set",
    )
    display_order: int = Field(
        ge=1,
        nullable=False,
        description="Order in which the question set should be shown",
    )
    marking_scheme: MarkingScheme | None = Field(
        default=None,
        sa_type=JSON,
        description="Scoring rules for this question set",
    )


class QuestionSet(QuestionSetBase, table=True):
    __tablename__ = "question_set"
    __test__ = False
    __table_args__ = (UniqueConstraint("test_id", "display_order"),)

    id: int | None = Field(default=None, primary_key=True)
    created_date: datetime | None = Field(default_factory=get_timezone_aware_now)
    modified_date: datetime | None = Field(
        default_factory=get_timezone_aware_now,
        sa_column_kwargs={"onupdate": get_timezone_aware_now},
    )
    test_id: int = Field(foreign_key="test.id", ondelete="CASCADE")

    test: "Test" = Relationship(back_populates="question_sets")
    test_questions: list["TestQuestion"] = Relationship(
        back_populates="question_set", passive_deletes=True
    )


class TestTag(SQLModel, table=True):
    __tablename__ = "test_tag"
    __test__ = False
    id: int | None = Field(default=None, primary_key=True)
    __table_args__ = (UniqueConstraint("test_id", "tag_id"),)
    created_date: datetime | None = Field(default_factory=get_timezone_aware_now)
    test_id: int = Field(foreign_key="test.id", ondelete="CASCADE")
    tag_id: int = Field(foreign_key="tag.id", ondelete="CASCADE")


class TestQuestion(SQLModel, table=True):
    __tablename__ = "test_question"
    __test__ = False
    id: int | None = Field(default=None, primary_key=True)
    __table_args__ = (UniqueConstraint("test_id", "question_revision_id"),)
    created_date: datetime | None = Field(default_factory=get_timezone_aware_now)
    test_id: int = Field(foreign_key="test.id", ondelete="CASCADE")
    question_set_id: int | None = Field(
        default=None, foreign_key="question_set.id", ondelete="CASCADE"
    )
    question_revision_id: int = Field(
        foreign_key="question_revision.id", ondelete="CASCADE"
    )
    question_revision: "QuestionRevision" = Relationship(
        back_populates="test_questions",
        sa_relationship_kwargs={"overlaps": "question_revisions,tests"},
    )
    question_set: Optional["QuestionSet"] = Relationship(
        back_populates="test_questions"
    )


class TestState(SQLModel, table=True):
    __tablename__ = "test_state"
    __test__ = False
    id: int | None = Field(default=None, primary_key=True)
    __table_args__ = (UniqueConstraint("test_id", "state_id"),)
    created_date: datetime | None = Field(default_factory=get_timezone_aware_now)
    test_id: int = Field(foreign_key="test.id", ondelete="CASCADE")
    state_id: int = Field(foreign_key="state.id", ondelete="CASCADE")


class TestDistrict(SQLModel, table=True):
    __tablename__ = "test_district"
    __test__ = False
    id: int | None = Field(default=None, primary_key=True)
    __table_args__ = (UniqueConstraint("test_id", "district_id"),)
    created_date: datetime | None = Field(default_factory=get_timezone_aware_now)
    test_id: int = Field(foreign_key="test.id", ondelete="CASCADE")
    district_id: int = Field(foreign_key="district.id", ondelete="CASCADE")


class TestLink(SQLModel, table=True):
    __tablename__ = "test_link"
    __test__ = False
    __table_args__ = (UniqueConstraint("test_id", "created_by_id"),)

    id: int | None = Field(default=None, primary_key=True)
    created_date: datetime | None = Field(default_factory=get_timezone_aware_now)
    uuid: str = Field(
        nullable=False,
        index=True,
        unique=True,
        description="UUID used in the shareable URL for this (test, admin) pair.",
    )
    test_id: int = Field(foreign_key="test.id", ondelete="CASCADE")
    created_by_id: int = Field(foreign_key="user.id", ondelete="CASCADE")

    test: "Test" = Relationship(back_populates="test_links")
    created_by_user: "User" = Relationship(back_populates="test_links")


class TestLinkPublic(SQLModel):
    uuid: str


class TestBase(SQLModel):
    name: str = Field(
        index=True,
        title="Test Name",
        description="Name of the test. The same will be shown to the candidate.",
    )
    description: str | None = Field(
        default=None,
        title="Test Description",
        description="Description of the test. The same will be shown to the candidate.",
    )
    start_time: datetime | None = Field(
        default=None,
        title="Start Time of the Test",
        description="The time when the test will be started and can be attempted by the candidate.",
    )
    end_time: datetime | None = Field(
        default=None,
        title="End Time of the Test",
        description="The time when the test will be ended and can not be any more attempted by the candidate.",
    )
    time_limit: int | None = Field(
        default=None,
        title="Time Limit in  Minutes",
        ge=1,
        description="The maximum time allowed for the test in minutes.",
    )
    pause_timer_when_inactive: bool = Field(
        default=False,
        sa_column_kwargs={"server_default": "false"},
        description="Whether the timer should pause when the candidate is inactive.",
    )
    marks_level: MarksLevelEnum | None = Field(
        default=MarksLevelEnum.QUESTION,
        title="Marks Level as Question or Test",
        description="Field to set the marks level as question or test. If set to question, then the marks will be calculated as per the question level. If set to test, then the marks will be calculated as per the test level.",
    )
    marks: int | None = Field(
        default=None,
        title="Total Marks of the Test",
        description="Total marks of the test when marks level is set to test.",
    )
    completion_message: str | None = Field(
        default=None,
        title="Completion Message",
        description="Message to be shown to the candidate after the test is completed.",
    )
    start_instructions: str | None = Field(
        default=None,
        title="Start Instructions",
        description="Instructions to be shown to the candidate before starting the test.",
    )
    no_of_attempts: int | None = Field(
        nullable=False,
        default=1,
        title="No of Attempts of a Test",
        description="No of attempts allowed for the test. If set to 'None', then unlimited attempts are allowed.",
    )
    shuffle: bool = Field(
        default=False,
        title="Shuffle Selected Questions",
        description="Field to set the shuffle of the selected questions. If set to true, then the set questions will be shuffled and displayed to the candidate.",
    )
    random_questions: bool = Field(
        default=False,
        title="Random Questions",
        description="Field to set the random questions. If set to true, then the random questions will be selected from the question bank and displayed to the candidate.",
    )
    no_of_random_questions: int | None = Field(
        default=None,
        title="No of Random Questions",
        description="No of random questions to be selected from the question bank. This field is only applicable when random_questions is set to true.",
    )
    question_pagination: int = Field(
        default=1,
        ge=0,
        title="Question Pagination",
        description="Field to set the question pagination. If set to 1 or more, then the questions will be paginated and displayed to the candidate. If set to 0, then all the questions will be displayed at once.",
    )
    is_template: bool = Field(
        default=False,
        title="Save Test as Template",
        description="Field to set the test as template. If set to true, then the test will be treated as a template and can be used to create other tests.",
    )
    template_id: int | None = Field(
        default=None,
        foreign_key="test.id",
        title="Template ID",
        description="ID of the template from which the test is created.",
    )
    show_result: bool = Field(
        default=True,
        sa_column_kwargs={"server_default": "true"},
        description="Whether result should be visible after test submission",
    )
    is_active: bool = Field(default=True)
    marking_scheme: MarkingScheme | None = Field(
        default=None,
        sa_type=JSON,
        description="Scoring rules for this test",
    )
    candidate_profile: bool = Field(
        default=False,
        title="Candidate Profile",
        description="Field to set whether candidate profile is to be filled before the test or not.",
        sa_column_kwargs={"server_default": "false"},
    )
    locale: str = Field(
        title="Set Language of Test",
        description="Add a BCP-47 locale tag for language",
        sa_column_kwargs={
            "server_default": DEFAULT_LOCALE,
        },
    )
    omr: OMRMode = Field(
        default=OMRMode.NEVER,
        title="OMR Mode",
        description="Defines OMR behavior for the test",
        sa_column_kwargs={"server_default": OMRMode.NEVER},
    )
    show_question_palette: bool = Field(
        default=False,
        sa_column_kwargs={"server_default": "false"},
        description="Whether question palette should be visible for test taker.",
    )
    certificate_id: int | None = Field(
        default=None,
        foreign_key="certificate.id",
        nullable=True,
        description="Certificate linked to this test",
    )
    show_feedback_on_completion: bool = Field(
        default=False,
        title="Show Feedback on Completion",
        description="If enabled, candidates can review their answers, correct answers, explanations after submitting the test.",
        sa_column_kwargs={"server_default": "false"},
    )
    show_feedback_immediately: bool = Field(
        default=False,
        title="Show Instant Feedback",
        description="Show feedback to candidate immediately after each question",
        sa_column_kwargs={"server_default": "false"},
    )
    bookmark: bool = Field(
        default=True,
        title="Bookmark",
        description="Whether the 'Bookmark' option is enabled for all questions in this test.",
        sa_column_kwargs={"server_default": "true"},
    )
    form_id: int | None = Field(
        default=None,
        foreign_key="form.id",
        nullable=True,
        description="Form to be filled when candidate_profile is enabled",
    )
    show_marks: bool = Field(
        default=True,
        title="Show Marks",
        description="Whether marks should be visible to the candidate during the test.",
        sa_column_kwargs={"server_default": "true"},
    )


class Test(TestBase, table=True):
    __test__ = False
    id: int | None = Field(default=None, primary_key=True)
    created_date: datetime | None = Field(default_factory=get_timezone_aware_now)
    modified_date: datetime | None = Field(
        default_factory=get_timezone_aware_now,
        sa_column_kwargs={"onupdate": get_timezone_aware_now},
    )

    random_tag_count: list[TagRandomCreate] | None = Field(
        sa_type=JSON,
        default=None,
        title="Tag-based Randomization Configuration",
        description="Specifies how many random questions to select for each tag. Each item includes a tag ID and the count of random questions to select from that tag.",
    )

    created_by_id: int = Field(
        foreign_key="user.id",
        title="User ID",
        description="ID of the user who created the test.",
    )

    organization_id: int | None = Field(
        foreign_key="organization.id",
        title="Organization ID",
        description="ID of the organization to which the test belongs.",
    )

    certificate: Optional["Certificate"] = Relationship(back_populates="tests")
    form: Optional["Form"] = Relationship(back_populates="tests")

    template: Optional["Test"] = Relationship(
        back_populates="tests", sa_relationship_kwargs={"remote_side": "Test.id"}
    )
    tests: list["Test"] | None = Relationship(back_populates="template")
    tags: list["Tag"] | None = Relationship(back_populates="tests", link_model=TestTag)
    question_revisions: list["QuestionRevision"] | None = Relationship(
        back_populates="tests",
        link_model=TestQuestion,
        passive_deletes=True,
        sa_relationship_kwargs={"overlaps": "question_revision,test_questions"},
    )
    question_sets: list["QuestionSet"] | None = Relationship(
        back_populates="test", cascade_delete=True
    )
    states: list["State"] | None = Relationship(
        back_populates="tests", link_model=TestState
    )
    districts: list["District"] | None = Relationship(
        back_populates="tests", link_model=TestDistrict
    )
    created_by: Optional["User"] = Relationship(back_populates="tests")
    candidates: list["Candidate"] | None = Relationship(
        back_populates="tests", link_model=CandidateTest
    )

    organization: Optional["Organization"] = Relationship(back_populates="tests")
    test_links: list["TestLink"] | None = Relationship(
        back_populates="test", cascade_delete=True
    )


class TestCreate(TestBase):
    tag_ids: list[int] = []
    question_revision_ids: list[int] = []
    question_sets: list["QuestionSetCreate"] | None = None
    state_ids: list[int] = []
    district_ids: list[int] = []
    random_tag_count: list[TagRandomCreate] | None = None
    locale: LocaleEnum = DEFAULT_LOCALE

    @model_validator(mode="after")
    def check_question_set_validity(self) -> Self:
        if self.question_sets and self.question_revision_ids:
            raise ValueError(
                "Use either question_revision_ids or question_sets, not both."
            )
        return self


class QuestionSetCreate(QuestionSetBase):
    question_revision_ids: list[int] = []


class QuestionSetUpdate(QuestionSetBase):
    id: int | None = None
    question_revision_ids: list[int] = []


class QuestionSetPublic(QuestionSetBase):
    id: int
    created_date: datetime
    modified_date: datetime
    test_id: int
    question_revisions: list["QuestionRevision"] = Field(default_factory=list)


class QuestionSetSummaryPublic(QuestionSetBase):
    id: int
    question_count: int = 0
    question_type: QuestionType | None = None


class TestPublic(TestBase):
    id: int
    created_date: datetime
    modified_date: datetime
    tags: list["TagPublic"]
    question_revisions: list["QuestionRevision"]
    question_sets: list["QuestionSetPublic"] | None = None
    states: list["State"]
    districts: list["District"]
    total_questions: int | None = None
    random_tag_counts: list[TagRandomPublic] | None = None
    created_by_id: int = Field(
        title="User ID",
        description="ID of the user who created the test.",
    )
    organization_id: int | None = Field(
        title="ID of the organization",
        description="ID of the organization to which the test belongs.",
    )
    status: TestStatus = Field(
        title="Status",
        description="Current status of the test.",
    )


class TestListPublic(TestBase):
    """Lightweight test representation for listing endpoints (no question payloads)."""

    id: int
    created_date: datetime
    modified_date: datetime
    tags: list["TagPublic"]
    created_by_id: int = Field(
        title="User ID",
        description="ID of the user who created the test.",
    )
    organization_id: int | None = Field(
        title="ID of the organization",
        description="ID of the organization to which the test belongs.",
    )
    status: TestStatus = Field(
        title="Status",
        description="Current status of the test.",
    )


class TestUpdate(TestBase):
    name: str | None = Field(default=None)  # type: ignore
    tag_ids: list[int] = []
    question_revision_ids: list[int] = []
    question_sets: list["QuestionSetUpdate"] | None = None
    state_ids: list[int] = []
    district_ids: list[int] = []
    random_tag_count: list[TagRandomCreate] | None = None
    locale: LocaleEnum | None = Field(default=None)  # type: ignore

    @model_validator(mode="after")
    def check_question_membership_shape(self) -> Self:
        if self.question_sets and self.question_revision_ids:
            raise ValueError(
                "Use either question_revision_ids or question_sets, not both."
            )
        return self


class DeleteTest(SQLModel):
    delete_success_count: int
    delete_failure_list: list[TestListPublic] | None = None


class TestPublicLimited(TestBase):
    """Limited public information for test landing page"""

    id: int
    link: str
    total_questions: int
    question_sets: list["QuestionSetSummaryPublic"] | None = None
    form: "FormPublic | None" = None
    nomenclature: dict[str, str] = Field(default_factory=dict)
    theme: dict[str, str] = Field(default_factory=dict)
    blocks_anonymous_start: bool = False  # True when the org requires candidates to arrive from their student portal,
