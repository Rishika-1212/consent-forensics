"""Runtime configuration (12-factor, environment driven)."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

MB = 1024 * 1024


_BACKEND_ENV = Path(__file__).resolve().parents[1] / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(_BACKEND_ENV, ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: Literal["development", "production", "test"] = "development"
    log_level: str = "INFO"
    public_base_url: str = Field(
        default="",
        validation_alias=AliasChoices("PUBLIC_API_BASE_URL", "PUBLIC_BASE_URL"),
        description="Absolute origin of this API (e.g. https://api.example.com). "
        "Used to build frame and dossier URLs; falls back to the request origin.",
    )

    cors_allow_origins: Annotated[list[str], NoDecode] = Field(
        default=[
            "https://consent-forensics.vercel.app",
            "http://localhost:3000",
            "http://127.0.0.1:3000",
            "http://localhost:5173",
            "http://127.0.0.1:5173",
        ],
        validation_alias=AliasChoices("ALLOWED_ORIGINS", "CORS_ALLOW_ORIGINS"),
    )
    cors_allow_origin_regex: str = r"https://([a-z0-9-]+\.)*vercel\.app"

    # Supabase (PostgreSQL + Storage). Unset => in-memory store.
    supabase_url: str | None = None
    supabase_secret_key: SecretStr | None = None
    supabase_service_role_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("SUPABASE_SERVICE_ROLE_KEY", "SUPABASE_SECRET_KEY"),
    )
    supabase_publishable_key: str | None = None
    supabase_bucket: str = Field(
        default="forensic-evidence",
        validation_alias=AliasChoices("SUPABASE_STORAGE_BUCKET", "SUPABASE_BUCKET"),
    )
    supabase_timeout_seconds: int = 30

    # Vision-language extraction (Gemini).
    gemini_api_key: SecretStr | None = None
    gemini_model: str = "gemini-2.5-flash"
    gemini_timeout_seconds: float = 90.0
    vlm_max_concurrency: int = 4
    vlm_repair_attempts: int = Field(default=2, ge=0, le=2)
    vlm_transport_retries: int = Field(default=2, ge=0, le=5)

    # Adaption / structured LLM inference.
    adaption_base_url: str = "https://api.prod.adaptionlabs.ai/api/v1"
    adaption_api_key: SecretStr | None = None
    adaption_model_id: str = ""
    adaption_chat_path: str = ""
    adaption_structured_output: Literal["json_schema", "json_object", "none"] = "json_object"
    base_llm_model_id: str = ""
    base_llm_base_url: str = ""
    base_llm_api_key: SecretStr | None = None

    # Held-out benchmark data directory (defaults to <repo>/data).
    heldout_data_dir: str = ""

    # Upload limits.
    min_images: int = 2
    max_images: int = 6
    max_image_bytes: int = 10 * MB
    max_video_bytes: int = 30 * MB
    max_video_seconds: float = 45.0
    video_sample_fps: float = 2.0
    ssim_dedupe_threshold: float = 0.92
    video_max_keyframes: int = 8
    frame_max_edge_px: int = 2400
    max_concurrent_analyses: int = 2
    analyze_rate_limit_per_minute: int = Field(default=12, ge=1, le=600)

    seed_presets_on_startup: bool = True

    @field_validator("cors_allow_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [item.strip().rstrip("/") for item in value.split(",") if item.strip()]
        return value

    @field_validator("public_base_url", "adaption_base_url", "adaption_model_id", "base_llm_model_id", "base_llm_base_url", "heldout_data_dir")
    @classmethod
    def _strip_str(cls, value: str) -> str:
        return value.strip().rstrip("/")

    @property
    def resolved_supabase_key(self) -> str | None:
        for secret in (self.supabase_secret_key, self.supabase_service_role_key):
            if secret is not None:
                val = secret.get_secret_value().strip()
                if val:
                    return val
        return None

    @property
    def supabase_enabled(self) -> bool:
        return bool(self.supabase_url and self.supabase_url.strip() and self.resolved_supabase_key)

    @property
    def gemini_enabled(self) -> bool:
        return bool(self.gemini_api_key and self.gemini_api_key.get_secret_value().strip())

    @property
    def adaption_enabled(self) -> bool:
        return bool(
            self.adaption_model_id
            and self.adaption_base_url
            and self.adaption_api_key
            and self.adaption_api_key.get_secret_value().strip()
        )

    @property
    def llm_inference_enabled(self) -> bool:
        has_base = bool(
            self.base_llm_model_id
            and (self.base_llm_base_url or self.adaption_base_url)
            and (
                (self.base_llm_api_key and self.base_llm_api_key.get_secret_value().strip())
                or (self.adaption_api_key and self.adaption_api_key.get_secret_value().strip())
            )
        )
        return self.adaption_enabled or has_base or self.gemini_enabled

    def adaption_env(self) -> dict[str, str]:
        """Build an env mapping for ``ai_pipeline.adaption_client``."""
        env: dict[str, str] = {
            "ADAPTION_STRUCTURED_OUTPUT": self.adaption_structured_output,
        }
        if self.adaption_chat_path.strip():
            env["ADAPTION_CHAT_PATH"] = self.adaption_chat_path.strip()
        if self.adaption_base_url:
            env["ADAPTION_BASE_URL"] = self.adaption_base_url
        if self.adaption_api_key and self.adaption_api_key.get_secret_value().strip():
            env["ADAPTION_API_KEY"] = self.adaption_api_key.get_secret_value().strip()
        if self.adaption_model_id:
            env["ADAPTION_MODEL_ID"] = self.adaption_model_id
        if self.base_llm_model_id:
            env["BASE_LLM_MODEL_ID"] = self.base_llm_model_id
        if self.base_llm_base_url:
            env["BASE_LLM_BASE_URL"] = self.base_llm_base_url
        if self.base_llm_api_key and self.base_llm_api_key.get_secret_value().strip():
            env["BASE_LLM_API_KEY"] = self.base_llm_api_key.get_secret_value().strip()
        if self.gemini_enabled:
            env["GEMINI_API_KEY"] = self.gemini_api_key.get_secret_value().strip()  # type: ignore[union-attr]
            env["GEMINI_INFERENCE_MODEL"] = self.gemini_model
        return env

    def startup_warnings(self) -> list[str]:
        """Human-readable configuration warnings emitted during startup."""
        warnings: list[str] = []
        if not self.supabase_enabled:
            warnings.append(
                "SUPABASE_URL or SUPABASE_SECRET_KEY/SUPABASE_SERVICE_ROLE_KEY is unset; using ephemeral in-memory evidence store."
            )
        if not self.gemini_enabled:
            warnings.append(
                "GEMINI_API_KEY is unset; live upload VLM extraction (POST /api/v1/audits/analyze) will return 503."
            )
        if not self.adaption_enabled:
            if self.llm_inference_enabled:
                warnings.append(
                    "ADAPTION_MODEL_ID/ADAPTION_API_KEY is unset; Adaption classifier routes to structured base/Gemini LLM inference."
                )
            else:
                warnings.append(
                    "ADAPTION_MODEL_ID, BASE_LLM_MODEL_ID, and GEMINI_API_KEY are all unset; live LLM classification is disabled."
                )
        if self.app_env == "production" and not self.public_base_url:
            warnings.append("PUBLIC_API_BASE_URL is unset in production; absolute asset URLs fall back to request origin.")
        if self.app_env == "production" and not self.cors_allow_origins:
            warnings.append("ALLOWED_ORIGINS is empty in production; only cors_allow_origin_regex origins will be allowed.")
        return warnings


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


# --------------------------------------------------------------------------- fonts

_FONT_SEARCH_DIRS = (
    Path("/usr/share/fonts"),
    Path("/usr/local/share/fonts"),
    Path.home() / ".fonts",
    Path("C:/Windows/Fonts"),
)

_FONT_CANDIDATES: dict[str, tuple[str, ...]] = {
    "sans": ("NotoSans-Regular.ttf", "DejaVuSans.ttf", "FreeSans.ttf", "arial.ttf", "segoeui.ttf"),
    "sans_bold": ("NotoSans-Bold.ttf", "DejaVuSans-Bold.ttf", "FreeSansBold.ttf", "arialbd.ttf", "segoeuib.ttf"),
    "mono": ("DejaVuSansMono.ttf", "NotoSansMono-Regular.ttf", "FreeMono.ttf", "consola.ttf", "cour.ttf"),
    "devanagari": ("NotoSansDevanagari-Regular.ttf", "NotoSansDevanagari-Medium.ttf", "FreeSans.ttf", "Nirmala.ttc", "DejaVuSans.ttf"),
    "devanagari_bold": ("NotoSansDevanagari-Bold.ttf", "NotoSansDevanagari-Regular.ttf", "FreeSansBold.ttf", "Nirmala.ttc", "DejaVuSans-Bold.ttf"),
}


@dataclass(frozen=True)
class FontSet:
    sans: Path
    sans_bold: Path
    mono: Path
    devanagari: Path
    devanagari_bold: Path


def _find_font(names: tuple[str, ...]) -> Path | None:
    for name in names:
        for root in _FONT_SEARCH_DIRS:
            if not root.is_dir():
                continue
            hit = next(root.rglob(name), None)
            if hit is not None:
                return hit
    return None


@lru_cache(maxsize=1)
def resolve_fonts() -> FontSet:
    """Locate TTF/TTC fonts covering Latin, the Rupee sign (U+20B9) and Devanagari."""
    found: dict[str, Path] = {}
    missing: list[str] = []
    for role, names in _FONT_CANDIDATES.items():
        path = _find_font(names)
        if path is None:
            missing.append(f"{role} ({', '.join(names)})")
        else:
            found[role] = path
    if missing:
        raise RuntimeError(
            "Required fonts not found: "
            + "; ".join(missing)
            + ". Install fonts-dejavu-core and fonts-noto-core (or fonts-freefont-ttf)."
        )
    return FontSet(**found)
