from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.deps import SessionDep
from app.core.config import settings
from app.models.organization_settings import (
    DEFAULT_ORGANIZATION_SETTINGS,
    OrganizationSettings,
    OrganizationSettingsPayload,
    ThemeSetting,
    ThemeValue,
    default_organization_settings,
)
from app.tests.utils.user import get_current_user_data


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
