from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status

from app.api.deps import (
    CurrentUser,
    SessionDep,
    get_user_permissions,
)
from app.core.files import (
    delete_platform_guide_file,
    get_absolute_platform_guide_url,
    save_platform_guide_file,
    validate_platform_guide_upload,
)
from app.crud import organization_settings as crud_settings
from app.models.organization import Organization
from app.models.organization_settings import (
    OrganizationSettings,
    OrganizationSettingsPayload,
    OrganizationSettingsPublic,
    OrganizationSettingsUpdate,
    ThemePreview,
    ThemeValue,
)
from app.services.organization_theme import build_theme_preview, resolve_theme

router = APIRouter(prefix="/organization", tags=["Organization Settings"])


def _get_active_organization(
    *, session: SessionDep, organization_id: int
) -> Organization:
    organization = session.get(Organization, organization_id)
    if not organization or organization.is_deleted:
        raise HTTPException(status_code=404, detail="Organization not found")
    return organization


def _ensure_update_permission_and_scope(
    *,
    current_user: CurrentUser,
    permissions: list[str],
    organization_id: int,
) -> None:
    """Settings updates are scoped to one's own organization only - require
    update_my_organization AND target to be the caller's org, even for super_admin."""
    if (
        "update_my_organization" in permissions
        and current_user.organization_id == organization_id
    ):
        return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Not permitted to update settings for this organization",
    )


def _ensure_read_scope(
    *,
    current_user: CurrentUser,
    permissions: list[str],
    organization_id: int,
) -> None:
    """Settings reads are scoped to one's own organization only - any member with
    read_organization can read them (needed for nomenclature and org-level test
    defaults), while writes still require update_my_organization."""
    if (
        "read_organization" in permissions
        and current_user.organization_id == organization_id
    ):
        return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Not permitted to read settings for this organization",
    )


def _to_public(row: OrganizationSettings) -> OrganizationSettingsPublic:
    """Validate the row's JSON, resolve platform_guide.file_path to an absolute URL,
    and return a response object."""
    payload = OrganizationSettingsPayload.model_validate(row.settings)
    payload.platform_guide.value.file_path = get_absolute_platform_guide_url(
        payload.platform_guide.value.file_path
    )
    return OrganizationSettingsPublic(
        id=row.id,
        organization_id=row.organization_id,
        settings=payload,
        resolved_theme=resolve_theme(payload),
        created_date=row.created_date,
        modified_date=row.modified_date,
    )


@router.get(
    "/{organization_id}/settings",
    response_model=OrganizationSettingsPublic,
)
def get_organization_settings(
    organization_id: int,
    session: SessionDep,
    current_user: CurrentUser,
    permissions: list[str] = Depends(get_user_permissions),
) -> OrganizationSettingsPublic:
    """Retrieve the settings for an organization."""
    _get_active_organization(session=session, organization_id=organization_id)

    _ensure_read_scope(
        current_user=current_user,
        permissions=permissions,
        organization_id=organization_id,
    )
    row = crud_settings.get_or_create(session=session, organization_id=organization_id)
    public = _to_public(row)
    # The analytics URL may point at an unauthenticated dashboard - only expose it
    # to roles allowed to view analytics, or to those who manage the setting.
    if (
        "view_analytics" not in permissions
        and "update_my_organization" not in permissions
    ):
        public.settings.analytics_link.value.url = None
    return public


@router.post(
    "/{organization_id}/theme/preview",
    response_model=ThemePreview,
)
def preview_organization_theme(
    organization_id: int,
    value: ThemeValue,
    session: SessionDep,
    current_user: CurrentUser,
    permissions: list[str] = Depends(get_user_permissions),
) -> ThemePreview:
    """Resolve theme colors for the given brand color without saving them."""
    _get_active_organization(session=session, organization_id=organization_id)
    _ensure_read_scope(
        current_user=current_user,
        permissions=permissions,
        organization_id=organization_id,
    )
    if value.primary is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="primary is required",
        )
    return build_theme_preview(value)


@router.put(
    "/{organization_id}/settings",
    response_model=OrganizationSettingsPublic,
)
def update_organization_settings(
    organization_id: int,
    payload: OrganizationSettingsUpdate,
    session: SessionDep,
    current_user: CurrentUser,
    permissions: list[str] = Depends(get_user_permissions),
) -> OrganizationSettingsPublic:
    """Update organization settings."""
    _get_active_organization(session=session, organization_id=organization_id)
    _ensure_update_permission_and_scope(
        current_user=current_user,
        permissions=permissions,
        organization_id=organization_id,
    )

    # File lifecycle for platform_guide runs through dedicated endpoints. Preserve
    # whatever file_path the server currently has so clients can't accidentally
    # orphan or swap files by editing the generic settings payload.
    current_row = crud_settings.get_or_create(
        session=session, organization_id=organization_id
    )
    current_payload = OrganizationSettingsPayload.model_validate(current_row.settings)
    payload.settings.platform_guide.value.file_path = (
        current_payload.platform_guide.value.file_path
    )
    # Only apply external_login when the client explicitly sends it. If omitted,
    # preserve the DB value so older Portal clients do not accidentally reset it
    # (the field's default would otherwise disable it) while saving other settings.
    if "external_login" not in payload.settings.model_fields_set:
        payload.settings.external_login = current_payload.external_login
    if "theme" not in payload.settings.model_fields_set:
        payload.settings.theme = current_payload.theme

    row = crud_settings.upsert(
        session=session,
        organization_id=organization_id,
        payload=payload.settings,
    )
    return _to_public(row)


@router.post(
    "/{organization_id}/platform_guide",
    response_model=OrganizationSettingsPublic,
)
async def upload_platform_guide(
    organization_id: int,
    session: SessionDep,
    current_user: CurrentUser,
    permissions: list[str] = Depends(get_user_permissions),
    file: UploadFile = File(
        ..., description="Platform guide PDF (max 10 MB, application/pdf)"
    ),
) -> OrganizationSettingsPublic:
    """Upload the platform guide."""
    _get_active_organization(session=session, organization_id=organization_id)
    _ensure_update_permission_and_scope(
        current_user=current_user,
        permissions=permissions,
        organization_id=organization_id,
    )

    file_content, file_ext = await validate_platform_guide_upload(file)
    new_path = save_platform_guide_file(organization_id, file_content, file_ext)

    row = crud_settings.get_or_create(session=session, organization_id=organization_id)
    current_payload = OrganizationSettingsPayload.model_validate(row.settings)
    old_path = current_payload.platform_guide.value.file_path

    current_payload.platform_guide.value.file_path = new_path
    try:
        row = crud_settings.upsert(
            session=session,
            organization_id=organization_id,
            payload=current_payload,
        )
    except Exception:
        session.rollback()
        delete_platform_guide_file(new_path)
        raise

    if old_path and old_path != new_path:
        delete_platform_guide_file(old_path)

    return _to_public(row)


@router.delete(
    "/{organization_id}/platform_guide",
    response_model=OrganizationSettingsPublic,
)
def delete_platform_guide(
    organization_id: int,
    session: SessionDep,
    current_user: CurrentUser,
    permissions: list[str] = Depends(get_user_permissions),
) -> OrganizationSettingsPublic:
    """Delete the platform guide."""
    _get_active_organization(session=session, organization_id=organization_id)
    _ensure_update_permission_and_scope(
        current_user=current_user,
        permissions=permissions,
        organization_id=organization_id,
    )

    row = crud_settings.get_or_create(session=session, organization_id=organization_id)
    current_payload = OrganizationSettingsPayload.model_validate(row.settings)
    old_path = current_payload.platform_guide.value.file_path

    if not old_path:
        raise HTTPException(
            status_code=404,
            detail="Organization has no platform guide to delete",
        )

    current_payload.platform_guide.value.file_path = None
    row = crud_settings.upsert(
        session=session,
        organization_id=organization_id,
        payload=current_payload,
    )

    delete_platform_guide_file(old_path)
    return _to_public(row)
