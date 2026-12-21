import re
from datetime import datetime, time
from typing import TYPE_CHECKING, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, field_validator, model_validator
from pydantic import Field as PydanticField
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, Relationship, SQLModel

from app.core.timezone import get_timezone_aware_now
from app.models.utils import MarkingScheme

if TYPE_CHECKING:
    from app.models.organization import Organization


ORGANIZATION_SETTINGS_SCHEMA_VERSION = 7


NOMENCLATURE_DEFAULTS: dict[str, str] = {
    "dashboard": "Dashboard",
    "question_bank": "Question Bank",
    "test_templates": "Test Templates",
    "test_template": "Test Template",
    "tests": "Tests",
    "test": "Test",
    "tag_management": "Tag Management",
    "tags": "Tags",
    "tag": "Tag",
    "tag_types": "Tag Types",
    "tag_type": "Tag Type",
    "forms": "Forms",
    "form": "Form",
    "certificates": "Certificates",
    "certificate": "Certificate",
    "entities": "Entities",
    "entity": "Entity",
    "users": "Users",
    "user": "User",
}

MAX_NOMENCLATURE_LABEL_LEN = 50

HEX_COLOR_PATTERN = re.compile(r"^#[0-9A-Fa-f]{6}$")


AnswerReviewOption = Literal[
    "off",
    "after_each_question",
    "end_of_test",
    "after_question_and_after_test",
]


class AnswerReviewValue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    default: AnswerReviewOption = "off"


class TestTimingsValue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    time_limit: int | None = PydanticField(default=None, ge=1)
    start_time: time | None = None
    end_time: time | None = None

    @model_validator(mode="after")
    def _check_window_order(self) -> Self:
        if (
            self.start_time is not None
            and self.end_time is not None
            and self.start_time >= self.end_time
        ):
            raise ValueError("start_time must be earlier than end_time")
        return self


class TestTimingsSetting(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["fixed", "flexible"]
    value: TestTimingsValue = PydanticField(default_factory=TestTimingsValue)


class QuestionsPerPageValue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question_pagination: int = PydanticField(default=1, ge=0)


class QuestionsPerPageSetting(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["fixed", "flexible"]
    value: QuestionsPerPageValue = PydanticField(default_factory=QuestionsPerPageValue)


class MarkingSchemeSetting(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["fixed", "flexible"]
    value: MarkingScheme = PydanticField(
        default_factory=lambda: MarkingScheme(correct=1, wrong=0, skipped=0)
    )


class AnswerReviewSetting(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["fixed", "flexible"]
    value: AnswerReviewValue = PydanticField(default_factory=AnswerReviewValue)


class QuestionPaletteValue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    default: bool = True


class QuestionPaletteSetting(BaseModel):
    """
    - fixed + value.default=True: palette always on, hidden from test config
    - fixed + value.default=False: palette disabled
    - flexible + value.default: shown in test config with this default
    """

    model_config = ConfigDict(extra="forbid")

    mode: Literal["fixed", "flexible"]
    value: QuestionPaletteValue = PydanticField(default_factory=QuestionPaletteValue)


class MarkForReviewValue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    default: bool = True


class MarkForReviewSetting(BaseModel):
    """
    - fixed + value.default=True: mark-for-review always on, hidden from test config
    - fixed + value.default=False: mark-for-review disabled
    - flexible + value.default: shown in test config with this default
    """

    model_config = ConfigDict(extra="forbid")

    mode: Literal["fixed", "flexible"]
    value: MarkForReviewValue = PydanticField(default_factory=MarkForReviewValue)


class OMRModeValue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    default: bool = False


class OMRModeSetting(BaseModel):
    """
    - fixed + value.default=True: omr=ALWAYS on every test
    - fixed + value.default=False: omr=NEVER (feature disabled)
    - flexible + value.default: omr=OPTIONAL, default toggle in test form matches `default`
    """

    model_config = ConfigDict(extra="forbid")

    mode: Literal["fixed", "flexible"]
    value: OMRModeValue = PydanticField(default_factory=OMRModeValue)


class PauseTestValue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    default: bool = False


class PauseTestSetting(BaseModel):
    """
    - fixed + value.default=True: pause timer always on for all tests
    - fixed + value.default=False: pause timer disabled for all tests
    - flexible + value.default: test admin can toggle; org default pre-fills the toggle
    """

    model_config = ConfigDict(extra="forbid")

    mode: Literal["fixed", "flexible"]
    value: PauseTestValue = PydanticField(default_factory=PauseTestValue)


class ExternalLoginValue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    block_anonymous_starts: bool = False


class ExternalLoginSetting(BaseModel):
    """Organization-level external launch control.

    Kept org-scoped so Sashakt Portal does not need a visible per-test option
    for partner-only login flows.
    """

    model_config = ConfigDict(extra="forbid")

    mode: Literal["fixed"] = "fixed"
    value: ExternalLoginValue = PydanticField(default_factory=ExternalLoginValue)


class PlatformNomenclatureValue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dashboard: str = ""
    question_bank: str = ""
    test_templates: str = ""
    test_template: str = ""
    tests: str = ""
    test: str = ""
    tag_management: str = ""
    tags: str = ""
    tag: str = ""
    tag_types: str = ""
    tag_type: str = ""
    forms: str = ""
    form: str = ""
    certificates: str = ""
    certificate: str = ""
    entities: str = ""
    entity: str = ""
    users: str = ""
    user: str = ""

    @field_validator("*")
    @classmethod
    def _strip_and_limit(cls, v: str) -> str:
        v = v.strip()
        if len(v) > MAX_NOMENCLATURE_LABEL_LEN:
            raise ValueError(
                f"Label must be {MAX_NOMENCLATURE_LABEL_LEN} characters or fewer"
            )
        return v


class PlatformNomenclatureSetting(BaseModel):
    """
    - mode="default": built-in labels are used everywhere; value is ignored for rendering.
    - mode="custom": per-term value is used; empty string falls back to the built-in default.
    """

    model_config = ConfigDict(extra="forbid")

    mode: Literal["default", "custom"]
    value: PlatformNomenclatureValue = PydanticField(
        default_factory=PlatformNomenclatureValue
    )


class PlatformGuideValue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file_path: str | None = None


class PlatformGuideSetting(BaseModel):
    """Uploaded PDF guide exposed as a sidebar link. `file_path` is an internal
    relative path; the API layer resolves it to an absolute URL before returning
    and the file itself is managed through dedicated upload/delete endpoints."""

    model_config = ConfigDict(extra="forbid")

    value: PlatformGuideValue = PydanticField(default_factory=PlatformGuideValue)


class AnalyticsLinkValue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str | None = None

    @field_validator("url")
    @classmethod
    def _validate_url(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()
        if v == "":
            return None
        if not v.startswith(("http://", "https://")):
            raise ValueError("analytics_link.url must start with http:// or https://")
        return v


class AnalyticsLinkSetting(BaseModel):
    """External analytics dashboard URL exposed as a sidebar link."""

    model_config = ConfigDict(extra="forbid")

    value: AnalyticsLinkValue = PydanticField(default_factory=AnalyticsLinkValue)


class PreTestInstructionsValue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str | None = None


class PreTestInstructionsSetting(BaseModel):
    """Default pre-test instructions pre-populated on the test config page.
    Test admins can always edit or clear this value."""

    model_config = ConfigDict(extra="forbid")

    value: PreTestInstructionsValue = PydanticField(
        default_factory=PreTestInstructionsValue
    )


class CompletionMessageValue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str | None = None


class CompletionMessageSetting(BaseModel):
    """Default completion message pre-populated on the test config page.
    Test admins can always edit or clear this value."""

    model_config = ConfigDict(extra="forbid")

    value: CompletionMessageValue = PydanticField(
        default_factory=CompletionMessageValue
    )


class ThemeValue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    primary: str | None = None
    secondary: str | None = None
    accent: str | None = None
    dark: str | None = None

    @field_validator("*")
    @classmethod
    def _validate_hex(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()
        if v == "":
            return None
        if not HEX_COLOR_PATTERN.match(v):
            raise ValueError("Color must be a hex value like #4F46E5")
        return v.upper()


class ThemeSetting(BaseModel):
    """
    - mode="default": Sashakt colors; value is ignored for rendering.
    - mode="custom": primary is required; secondary/accent/dark are optional
      overrides of the shades generated from primary.
    """

    model_config = ConfigDict(extra="forbid")

    mode: Literal["default", "custom"] = "default"
    value: ThemeValue = PydanticField(default_factory=ThemeValue)

    @model_validator(mode="after")
    def _primary_required_when_custom(self) -> Self:
        if self.mode == "custom" and self.value.primary is None:
            raise ValueError("theme.value.primary is required when mode is custom")
        return self


ThemeWarningCode = Literal[
    "primary_low_contrast_on_white",
    "primary_low_contrast",
    "secondary_low_contrast",
    "accent_low_contrast",
    "dark_low_contrast",
]


class ThemeWarning(BaseModel):
    code: ThemeWarningCode
    message: str


class ThemeGeneratedShades(BaseModel):
    secondary: str
    accent: str
    dark: str


class ThemePreview(BaseModel):
    tokens: dict[str, str]
    generated: ThemeGeneratedShades
    warnings: list[ThemeWarning]


class OrganizationSettingsPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = ORGANIZATION_SETTINGS_SCHEMA_VERSION
    test_timings: TestTimingsSetting
    questions_per_page: QuestionsPerPageSetting
    marking_scheme: MarkingSchemeSetting
    answer_review: AnswerReviewSetting
    question_palette: QuestionPaletteSetting
    mark_for_review: MarkForReviewSetting
    omr_mode: OMRModeSetting
    pause_test: PauseTestSetting = PydanticField(
        default_factory=lambda: PauseTestSetting(
            mode="fixed", value=PauseTestValue(default=False)
        )
    )
    external_login: ExternalLoginSetting = PydanticField(
        default_factory=ExternalLoginSetting
    )
    platform_nomenclature: PlatformNomenclatureSetting
    platform_guide: PlatformGuideSetting = PydanticField(
        default_factory=PlatformGuideSetting
    )
    analytics_link: AnalyticsLinkSetting = PydanticField(
        default_factory=AnalyticsLinkSetting
    )
    pre_test_instructions: PreTestInstructionsSetting = PydanticField(
        default_factory=PreTestInstructionsSetting
    )
    completion_message: CompletionMessageSetting = PydanticField(
        default_factory=CompletionMessageSetting
    )
    theme: ThemeSetting = PydanticField(default_factory=ThemeSetting)

    @field_validator("version")
    @classmethod
    def _version_matches(cls, v: int) -> int:
        if v != ORGANIZATION_SETTINGS_SCHEMA_VERSION:
            raise ValueError(
                f"Unsupported settings version {v}; "
                f"expected {ORGANIZATION_SETTINGS_SCHEMA_VERSION}"
            )
        return v


def default_organization_settings() -> OrganizationSettingsPayload:
    return OrganizationSettingsPayload(
        test_timings=TestTimingsSetting(
            mode="fixed",
            value=TestTimingsValue(
                time_limit=60,
                start_time=time(9, 0),
                end_time=time(17, 0),
            ),
        ),
        questions_per_page=QuestionsPerPageSetting(mode="fixed"),
        marking_scheme=MarkingSchemeSetting(mode="fixed"),
        answer_review=AnswerReviewSetting(
            mode="fixed",
            value=AnswerReviewValue(default="off"),
        ),
        question_palette=QuestionPaletteSetting(
            mode="fixed",
            value=QuestionPaletteValue(default=True),
        ),
        mark_for_review=MarkForReviewSetting(
            mode="fixed",
            value=MarkForReviewValue(default=True),
        ),
        omr_mode=OMRModeSetting(
            mode="fixed",
            value=OMRModeValue(default=False),
        ),
        pause_test=PauseTestSetting(
            mode="fixed",
            value=PauseTestValue(default=False),
        ),
        external_login=ExternalLoginSetting(),
        platform_nomenclature=PlatformNomenclatureSetting(mode="default"),
        platform_guide=PlatformGuideSetting(),
        analytics_link=AnalyticsLinkSetting(),
        pre_test_instructions=PreTestInstructionsSetting(),
        completion_message=CompletionMessageSetting(),
        theme=ThemeSetting(),
    )


DEFAULT_ORGANIZATION_SETTINGS: dict[str, Any] = (
    default_organization_settings().model_dump(mode="json")
)


class OrganizationSettingsBase(SQLModel):
    organization_id: int = Field(
        foreign_key="organization.id",
        unique=True,
        index=True,
        description="Organization this settings row belongs to",
    )
    settings: dict[str, Any] = Field(
        sa_type=JSONB,
        description="Validated organization settings payload (see OrganizationSettingsPayload)",
    )


class OrganizationSettings(OrganizationSettingsBase, table=True):
    __tablename__ = "organization_settings"

    id: int | None = Field(default=None, primary_key=True)
    created_date: datetime | None = Field(default_factory=get_timezone_aware_now)
    modified_date: datetime | None = Field(
        default_factory=get_timezone_aware_now,
        sa_column_kwargs={"onupdate": get_timezone_aware_now},
    )

    organization: "Organization" = Relationship(back_populates="settings")


class OrganizationSettingsPublic(SQLModel):
    id: int | None
    organization_id: int
    settings: OrganizationSettingsPayload
    resolved_theme: dict[str, str] = Field(default_factory=dict)
    created_date: datetime | None
    modified_date: datetime | None


class OrganizationSettingsUpdate(SQLModel):
    settings: OrganizationSettingsPayload
