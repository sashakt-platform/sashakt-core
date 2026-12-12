import colorsys
from dataclasses import dataclass

from sqlmodel import Session

from app.crud import organization_settings as crud_settings
from app.models.organization_settings import (
    OrganizationSettingsPayload,
    ThemeGeneratedShades,
    ThemePreview,
    ThemeValue,
    ThemeWarning,
    ThemeWarningCode,
)

MIN_TEXT_CONTRAST = 4.5
MIN_PRIMARY_ON_WHITE_CONTRAST = 3.0

SECONDARY_MAX_SATURATION = 67.0
SECONDARY_LIGHTNESS = 90.0
ACCENT_MAX_SATURATION = 52.0
ACCENT_LIGHTNESS = 96.0
DARK_MAX_SATURATION = 49.0
DARK_LIGHTNESS = 21.0
SIDEBAR_BORDER_MAX_SATURATION = 40.0
SIDEBAR_BORDER_LIGHTNESS_OFFSET = 9.0


@dataclass(frozen=True)
class Hsl:
    hue: float
    saturation: float
    lightness: float

    @classmethod
    def from_hex(cls, hex_color: str) -> "Hsl":
        r, g, b = (int(hex_color[i : i + 2], 16) / 255 for i in (1, 3, 5))
        hue, lightness, saturation = colorsys.rgb_to_hls(r, g, b)
        return cls(hue * 360, saturation * 100, lightness * 100)

    def rgb(self) -> tuple[float, float, float]:
        return colorsys.hls_to_rgb(
            self.hue / 360, self.lightness / 100, self.saturation / 100
        )

    def to_hex(self) -> str:
        return "#" + "".join(f"{round(c * 255):02X}" for c in self.rgb())

    def css(self) -> str:
        """Space-separated triplet as consumed by `hsl(var(--token) / <alpha>)`."""
        return f"{round(self.hue) % 360} {round(self.saturation)}% {round(self.lightness)}%"

    def relative_luminance(self) -> float:
        def channel(c: float) -> float:
            return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

        r, g, b = (channel(c) for c in self.rgb())
        return 0.2126 * r + 0.7152 * g + 0.0722 * b


WHITE = Hsl(0, 0, 100)


def contrast_ratio(a: Hsl, b: Hsl) -> float:
    la, lb = a.relative_luminance(), b.relative_luminance()
    lighter, darker = max(la, lb), min(la, lb)
    return (lighter + 0.05) / (darker + 0.05)


def _shade(base: Hsl, max_saturation: float, lightness: float) -> Hsl:
    return Hsl(base.hue, min(base.saturation, max_saturation), lightness)


def generated_shades(primary: Hsl) -> tuple[Hsl, Hsl, Hsl]:
    return (
        _shade(primary, SECONDARY_MAX_SATURATION, SECONDARY_LIGHTNESS),
        _shade(primary, ACCENT_MAX_SATURATION, ACCENT_LIGHTNESS),
        _shade(primary, DARK_MAX_SATURATION, DARK_LIGHTNESS),
    )


def _pick_foreground(background: Hsl, dark: Hsl) -> Hsl:
    if contrast_ratio(background, WHITE) >= contrast_ratio(background, dark):
        return WHITE
    return dark


def build_theme_preview(value: ThemeValue) -> ThemePreview:
    if value.primary is None:
        raise ValueError("primary is required to build a theme")

    primary = Hsl.from_hex(value.primary)
    gen_secondary, gen_accent, gen_dark = generated_shades(primary)
    secondary = Hsl.from_hex(value.secondary) if value.secondary else gen_secondary
    accent = Hsl.from_hex(value.accent) if value.accent else gen_accent
    dark = Hsl.from_hex(value.dark) if value.dark else gen_dark
    sidebar_border = Hsl(
        dark.hue,
        min(dark.saturation, SIDEBAR_BORDER_MAX_SATURATION),
        min(dark.lightness + SIDEBAR_BORDER_LIGHTNESS_OFFSET, 100),
    )

    primary_fg = _pick_foreground(primary, dark)
    secondary_fg = _pick_foreground(secondary, dark)
    accent_fg = _pick_foreground(accent, dark)
    dark_fg = WHITE

    tokens = {
        "--primary": primary.css(),
        "--primary-foreground": primary_fg.css(),
        "--ring": primary.css(),
        "--secondary": secondary.css(),
        "--secondary-foreground": secondary_fg.css(),
        "--accent": accent.css(),
        "--accent-foreground": accent_fg.css(),
        "--brand-primary": primary.css(),
        "--brand-dark": dark.css(),
        "--brand-light": secondary.css(),
        "--brand-subtle": accent.css(),
        "--sidebar-background": dark.css(),
        "--sidebar-foreground": dark_fg.css(),
        "--sidebar-primary": primary.css(),
        "--sidebar-primary-foreground": primary_fg.css(),
        "--sidebar-accent": primary.css(),
        "--sidebar-accent-foreground": primary_fg.css(),
        "--sidebar-border": sidebar_border.css(),
        "--sidebar-ring": primary.css(),
    }

    warnings: list[ThemeWarning] = []
    if contrast_ratio(primary, WHITE) < MIN_PRIMARY_ON_WHITE_CONTRAST:
        warnings.append(
            ThemeWarning(
                code="primary_low_contrast_on_white",
                message="Links and headings in the primary color may be hard to read on white.",
            )
        )
    pairs: tuple[tuple[ThemeWarningCode, str, Hsl, Hsl], ...] = (
        ("primary_low_contrast", "Button text", primary, primary_fg),
        (
            "secondary_low_contrast",
            "Text on the secondary color",
            secondary,
            secondary_fg,
        ),
        ("accent_low_contrast", "Text on the accent color", accent, accent_fg),
        ("dark_low_contrast", "Sidebar text", dark, dark_fg),
    )
    for code, label, background, foreground in pairs:
        if contrast_ratio(background, foreground) < MIN_TEXT_CONTRAST:
            warnings.append(
                ThemeWarning(code=code, message=f"{label} may be hard to read.")
            )

    return ThemePreview(
        tokens=tokens,
        generated=ThemeGeneratedShades(
            secondary=gen_secondary.to_hex(),
            accent=gen_accent.to_hex(),
            dark=gen_dark.to_hex(),
        ),
        warnings=warnings,
    )


def resolve_theme(settings: OrganizationSettingsPayload) -> dict[str, str]:
    theme = settings.theme
    if theme.mode != "custom":
        return {}
    return build_theme_preview(theme.value).tokens


def resolve_theme_for_org(
    session: Session, organization_id: int | None
) -> dict[str, str]:
    if organization_id is None:
        return {}
    payload = crud_settings.get_payload(
        session=session, organization_id=organization_id
    )
    if payload is None:
        return {}
    return resolve_theme(payload)
