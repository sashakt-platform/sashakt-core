from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.deps import SessionDep
from app.core.config import settings
from app.models.organization import Organization
from app.models.organization_settings import (
    DEFAULT_ORGANIZATION_SETTINGS,
    OrganizationSettings,
    OrganizationSettingsPayload,
    ThemeSetting,
    ThemeValue,
    default_organization_settings,
)
from app.models.test import Test
from app.services.organization_theme import (
    Hsl,
    build_theme_preview,
    contrast_ratio,
    resolve_theme,
    resolve_theme_for_org,
)
from app.tests.utils.test import get_test_link
from app.tests.utils.user import get_current_user_data
from app.tests.utils.utils import random_lower_string


def _get_org_id(client: TestClient, headers: dict[str, str]) -> int:
    data = get_current_user_data(client, headers)
    org_id = data.get("organization_id")
    assert isinstance(org_id, int)
    return org_id


def _put_settings(
    client: TestClient, headers: dict[str, str], org_id: int, body: dict[str, Any]
) -> Any:
    return client.put(
        f"{settings.API_V1_STR}/organization/{org_id}/settings",
        headers=headers,
        json={"settings": body},
    )


def test_default_settings_theme_is_default_mode() -> None:
    payload = OrganizationSettingsPayload.model_validate(DEFAULT_ORGANIZATION_SETTINGS)
    assert payload.theme.mode == "default"
    assert payload.theme.value == ThemeValue()


def test_theme_value_normalizes_hex_to_upper_case() -> None:
    value = ThemeValue(primary=" #4f46e5 ", accent="#abcdef")
    assert value.primary == "#4F46E5"
    assert value.accent == "#ABCDEF"


def test_theme_value_blank_override_becomes_none() -> None:
    assert ThemeValue(primary="#4F46E5", secondary="").secondary is None


@pytest.mark.parametrize(
    "bad", ["4F46E5", "#4F46E", "#4F46E5FF", "#GGGGGG", "red", "rgb(1,2,3)"]
)
def test_theme_value_rejects_invalid_hex(bad: str) -> None:
    with pytest.raises(ValidationError):
        ThemeValue(primary=bad)


def test_theme_custom_requires_primary() -> None:
    with pytest.raises(ValidationError):
        ThemeSetting(mode="custom", value=ThemeValue(secondary="#EEEEFF"))


def test_theme_default_mode_allows_empty_value() -> None:
    assert ThemeSetting(mode="default").value.primary is None


def test_put_settings_theme_round_trip(
    client: TestClient,
    get_user_systemadmin_token: dict[str, str],
) -> None:
    org_id = _get_org_id(client, get_user_systemadmin_token)
    payload = default_organization_settings()
    payload.theme = ThemeSetting(
        mode="custom", value=ThemeValue(primary="#0f766e", dark="#134E4A")
    )

    put_resp = _put_settings(
        client, get_user_systemadmin_token, org_id, payload.model_dump(mode="json")
    )
    assert put_resp.status_code == 200, put_resp.text

    get_resp = client.get(
        f"{settings.API_V1_STR}/organization/{org_id}/settings",
        headers=get_user_systemadmin_token,
    )
    assert get_resp.status_code == 200
    assert get_resp.json()["settings"]["theme"] == {
        "mode": "custom",
        "value": {
            "primary": "#0F766E",
            "secondary": None,
            "accent": None,
            "dark": "#134E4A",
        },
    }


def test_put_settings_theme_invalid_hex_returns_422(
    client: TestClient,
    get_user_systemadmin_token: dict[str, str],
) -> None:
    org_id = _get_org_id(client, get_user_systemadmin_token)
    body = default_organization_settings().model_dump(mode="json")
    body["theme"] = {"mode": "custom", "value": {"primary": "teal"}}

    response = _put_settings(client, get_user_systemadmin_token, org_id, body)
    assert response.status_code == 422


def test_put_settings_theme_custom_without_primary_returns_422(
    client: TestClient,
    get_user_systemadmin_token: dict[str, str],
) -> None:
    org_id = _get_org_id(client, get_user_systemadmin_token)
    body = default_organization_settings().model_dump(mode="json")
    body["theme"] = {"mode": "custom", "value": {"accent": "#F0FDFA"}}

    response = _put_settings(client, get_user_systemadmin_token, org_id, body)
    assert response.status_code == 422


def test_put_settings_theme_unknown_field_returns_422(
    client: TestClient,
    get_user_systemadmin_token: dict[str, str],
) -> None:
    org_id = _get_org_id(client, get_user_systemadmin_token)
    body = default_organization_settings().model_dump(mode="json")
    body["theme"] = {
        "mode": "custom",
        "value": {"primary": "#0F766E", "background": "#FFFFFF"},
    }

    response = _put_settings(client, get_user_systemadmin_token, org_id, body)
    assert response.status_code == 422


def test_put_settings_preserves_theme_when_omitted(
    client: TestClient,
    db: SessionDep,
    get_user_systemadmin_token: dict[str, str],
) -> None:
    org_id = _get_org_id(client, get_user_systemadmin_token)
    current = default_organization_settings()
    current.theme = ThemeSetting(mode="custom", value=ThemeValue(primary="#0F766E"))
    db.add(
        OrganizationSettings(
            organization_id=org_id,
            settings=current.model_dump(mode="json"),
        )
    )
    db.commit()

    body = default_organization_settings().model_dump(mode="json")
    body["questions_per_page"]["value"]["question_pagination"] = 3
    del body["theme"]

    response = _put_settings(client, get_user_systemadmin_token, org_id, body)
    assert response.status_code == 200, response.text
    returned = response.json()["settings"]
    assert returned["questions_per_page"]["value"]["question_pagination"] == 3
    assert returned["theme"]["mode"] == "custom"
    assert returned["theme"]["value"]["primary"] == "#0F766E"


def test_put_settings_theme_reset_to_default_when_sent(
    client: TestClient,
    db: SessionDep,
    get_user_systemadmin_token: dict[str, str],
) -> None:
    org_id = _get_org_id(client, get_user_systemadmin_token)
    current = default_organization_settings()
    current.theme = ThemeSetting(mode="custom", value=ThemeValue(primary="#0F766E"))
    db.add(
        OrganizationSettings(
            organization_id=org_id,
            settings=current.model_dump(mode="json"),
        )
    )
    db.commit()

    body = default_organization_settings().model_dump(mode="json")
    response = _put_settings(client, get_user_systemadmin_token, org_id, body)
    assert response.status_code == 200, response.text
    assert response.json()["settings"]["theme"]["mode"] == "default"


SASHAKT_PRIMARY_HEX = Hsl(243, 75, 59).to_hex()
EXPECTED_TOKEN_KEYS = {
    "--primary",
    "--primary-foreground",
    "--ring",
    "--secondary",
    "--secondary-foreground",
    "--accent",
    "--accent-foreground",
    "--brand-primary",
    "--brand-dark",
    "--brand-light",
    "--brand-subtle",
    "--sidebar-background",
    "--sidebar-foreground",
    "--sidebar-primary",
    "--sidebar-primary-foreground",
    "--sidebar-accent",
    "--sidebar-accent-foreground",
    "--sidebar-border",
    "--sidebar-ring",
}
WHITE_CSS = "0 0% 100%"


def _custom_theme(**overrides: str) -> ThemeSetting:
    return ThemeSetting(mode="custom", value=ThemeValue(**overrides))


def _save_theme(
    client: TestClient, headers: dict[str, str], org_id: int, theme: ThemeSetting
) -> None:
    payload = default_organization_settings()
    payload.theme = theme
    response = _put_settings(client, headers, org_id, payload.model_dump(mode="json"))
    assert response.status_code == 200, response.text


def test_hsl_hex_round_trip() -> None:
    for hex_color in ["#000000", "#FFFFFF", "#0F766E", "#E11D48", "#5048E5"]:
        assert Hsl.from_hex(hex_color).to_hex() == hex_color


def test_contrast_ratio_black_on_white_is_21() -> None:
    assert round(contrast_ratio(Hsl(0, 0, 0), Hsl(0, 0, 100)), 1) == 21.0


def test_sashakt_primary_reproduces_current_palette() -> None:
    tokens = build_theme_preview(ThemeValue(primary=SASHAKT_PRIMARY_HEX)).tokens
    assert set(tokens) == EXPECTED_TOKEN_KEYS
    assert tokens["--primary"] == "243 75% 59%"
    assert tokens["--primary-foreground"] == WHITE_CSS
    assert tokens["--secondary"] == "243 67% 90%"
    assert tokens["--accent"] == "243 52% 96%"
    assert tokens["--brand-dark"] == "243 49% 21%"
    assert tokens["--secondary-foreground"] == "243 49% 21%"
    assert tokens["--accent-foreground"] == "243 49% 21%"
    assert tokens["--sidebar-background"] == "243 49% 21%"
    assert tokens["--sidebar-foreground"] == WHITE_CSS
    assert tokens["--sidebar-border"] == "243 40% 30%"
    assert tokens["--brand-light"] == tokens["--secondary"]
    assert tokens["--brand-subtle"] == tokens["--accent"]
    assert tokens["--ring"] == tokens["--primary"]


def test_sashakt_primary_has_no_warnings() -> None:
    assert build_theme_preview(ThemeValue(primary=SASHAKT_PRIMARY_HEX)).warnings == []


def test_generated_shades_returned_as_hex() -> None:
    preview = build_theme_preview(ThemeValue(primary="#0F766E"))
    for shade in (
        preview.generated.secondary,
        preview.generated.accent,
        preview.generated.dark,
    ):
        assert shade.startswith("#") and len(shade) == 7
    from_hex = Hsl.from_hex(preview.generated.secondary)
    hue, sat, light = (
        float(part.rstrip("%")) for part in preview.tokens["--secondary"].split()
    )
    assert abs(from_hex.hue - hue) <= 2
    assert abs(from_hex.saturation - sat) <= 2
    assert abs(from_hex.lightness - light) <= 2


def test_light_primary_gets_dark_foreground_and_warning() -> None:
    preview = build_theme_preview(ThemeValue(primary="#FACC15"))
    assert preview.tokens["--primary-foreground"] == preview.tokens["--brand-dark"]
    assert [w.code for w in preview.warnings] == ["primary_low_contrast_on_white"]


def test_grey_primary_stays_grey() -> None:
    tokens = build_theme_preview(ThemeValue(primary="#808080")).tokens
    for key in ("--secondary", "--accent", "--brand-dark"):
        assert tokens[key].split(" ")[1] == "0%"


def test_secondary_override_replaces_only_its_tokens() -> None:
    base = build_theme_preview(ThemeValue(primary="#0F766E")).tokens
    tokens = build_theme_preview(
        ThemeValue(primary="#0F766E", secondary="#FDE68A")
    ).tokens
    expected = Hsl.from_hex("#FDE68A").css()
    assert tokens["--secondary"] == expected
    assert tokens["--brand-light"] == expected
    changed = {k for k in tokens if tokens[k] != base[k]}
    assert changed <= {"--secondary", "--brand-light", "--secondary-foreground"}


def test_dark_override_drives_sidebar_and_foregrounds() -> None:
    tokens = build_theme_preview(ThemeValue(primary="#0F766E", dark="#1F2937")).tokens
    dark = Hsl.from_hex("#1F2937")
    assert tokens["--brand-dark"] == dark.css()
    assert tokens["--sidebar-background"] == dark.css()
    assert tokens["--secondary-foreground"] == dark.css()
    assert (
        tokens["--sidebar-border"]
        == Hsl(dark.hue, min(dark.saturation, 40), dark.lightness + 9).css()
    )


def test_mid_tone_secondary_override_warns() -> None:
    preview = build_theme_preview(ThemeValue(primary="#0F766E", secondary="#808080"))
    assert "secondary_low_contrast" in [w.code for w in preview.warnings]


def test_build_theme_preview_requires_primary() -> None:
    with pytest.raises(ValueError):
        build_theme_preview(ThemeValue())


def test_resolve_theme_default_mode_is_empty() -> None:
    payload = default_organization_settings()
    payload.theme = ThemeSetting(mode="default", value=ThemeValue(primary="#0F766E"))
    assert resolve_theme(payload) == {}


def test_resolve_theme_custom_mode_returns_tokens() -> None:
    payload = default_organization_settings()
    payload.theme = _custom_theme(primary="#0F766E")
    assert set(resolve_theme(payload)) == EXPECTED_TOKEN_KEYS


def test_resolve_theme_for_org_without_org_or_row(db: SessionDep) -> None:
    assert resolve_theme_for_org(db, None) == {}
    org = Organization(name=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    assert resolve_theme_for_org(db, org.id) == {}


# ---------- Preview endpoint ----------


def test_preview_theme_returns_tokens_generated_and_warnings(
    client: TestClient,
    get_user_systemadmin_token: dict[str, str],
) -> None:
    org_id = _get_org_id(client, get_user_systemadmin_token)
    response = client.post(
        f"{settings.API_V1_STR}/organization/{org_id}/theme/preview",
        headers=get_user_systemadmin_token,
        json={"primary": "#facc15"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body["tokens"]) == EXPECTED_TOKEN_KEYS
    assert set(body["generated"]) == {"secondary", "accent", "dark"}
    assert body["warnings"][0]["code"] == "primary_low_contrast_on_white"


def test_preview_theme_does_not_save(
    client: TestClient,
    get_user_systemadmin_token: dict[str, str],
) -> None:
    org_id = _get_org_id(client, get_user_systemadmin_token)
    client.post(
        f"{settings.API_V1_STR}/organization/{org_id}/theme/preview",
        headers=get_user_systemadmin_token,
        json={"primary": "#0F766E"},
    )
    response = client.get(
        f"{settings.API_V1_STR}/organization/{org_id}/settings",
        headers=get_user_systemadmin_token,
    )
    assert response.json()["settings"]["theme"]["mode"] == "default"
    assert response.json()["resolved_theme"] == {}


@pytest.mark.parametrize(
    "body", [{}, {"primary": "teal"}, {"primary": "#0F766E", "x": 1}]
)
def test_preview_theme_invalid_body_returns_422(
    client: TestClient,
    get_user_systemadmin_token: dict[str, str],
    body: dict[str, Any],
) -> None:
    org_id = _get_org_id(client, get_user_systemadmin_token)
    response = client.post(
        f"{settings.API_V1_STR}/organization/{org_id}/theme/preview",
        headers=get_user_systemadmin_token,
        json=body,
    )
    assert response.status_code == 422


def test_preview_theme_other_org_forbidden(
    client: TestClient,
    db: SessionDep,
    get_user_systemadmin_token: dict[str, str],
) -> None:
    other = Organization(name=random_lower_string())
    db.add(other)
    db.commit()
    db.refresh(other)
    response = client.post(
        f"{settings.API_V1_STR}/organization/{other.id}/theme/preview",
        headers=get_user_systemadmin_token,
        json={"primary": "#0F766E"},
    )
    assert response.status_code == 403


def test_preview_theme_requires_auth(client: TestClient) -> None:
    response = client.post(
        f"{settings.API_V1_STR}/organization/1/theme/preview",
        json={"primary": "#0F766E"},
    )
    assert response.status_code == 401


# ---------- Resolved theme on public payloads ----------


def test_settings_response_includes_resolved_theme(
    client: TestClient,
    get_user_systemadmin_token: dict[str, str],
) -> None:
    org_id = _get_org_id(client, get_user_systemadmin_token)
    _save_theme(
        client, get_user_systemadmin_token, org_id, _custom_theme(primary="#0F766E")
    )
    response = client.get(
        f"{settings.API_V1_STR}/organization/{org_id}/settings",
        headers=get_user_systemadmin_token,
    )
    resolved = response.json()["resolved_theme"]
    assert set(resolved) == EXPECTED_TOKEN_KEYS
    assert resolved["--primary"] == Hsl.from_hex("#0F766E").css()


def test_public_organization_includes_theme(
    client: TestClient,
    db: SessionDep,
) -> None:
    org = Organization(name=random_lower_string(), shortcode=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)
    themed = default_organization_settings()
    themed.theme = _custom_theme(primary="#0F766E")
    db.add(
        OrganizationSettings(
            organization_id=org.id, settings=themed.model_dump(mode="json")
        )
    )
    db.commit()

    response = client.get(f"{settings.API_V1_STR}/organization/public/{org.shortcode}")
    assert response.status_code == 200
    assert response.json()["theme"]["--primary"] == Hsl.from_hex("#0F766E").css()


def test_public_organization_default_theme_is_empty(
    client: TestClient,
    db: SessionDep,
) -> None:
    org = Organization(name=random_lower_string(), shortcode=random_lower_string())
    db.add(org)
    db.commit()
    db.refresh(org)

    response = client.get(f"{settings.API_V1_STR}/organization/public/{org.shortcode}")
    assert response.status_code == 200
    assert response.json()["theme"] == {}


def test_public_test_landing_includes_theme(
    client: TestClient,
    db: SessionDep,
    get_user_systemadmin_token: dict[str, str],
) -> None:
    user = get_current_user_data(client, get_user_systemadmin_token)
    org_id = user["organization_id"]
    _save_theme(
        client, get_user_systemadmin_token, org_id, _custom_theme(primary="#0F766E")
    )
    test = Test(
        name=random_lower_string(),
        link=random_lower_string(),
        created_by_id=user["id"],
        organization_id=org_id,
        is_active=True,
    )
    db.add(test)
    db.commit()
    db.refresh(test)
    test_link = get_test_link(db, test.id, test.created_by_id)

    response = client.get(f"{settings.API_V1_STR}/test/public/{test_link.uuid}")
    assert response.status_code == 200, response.text
    assert response.json()["theme"]["--primary"] == Hsl.from_hex("#0F766E").css()
