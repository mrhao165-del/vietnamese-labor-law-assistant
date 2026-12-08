from pydantic import SecretStr

from vietnamese_labor_law_assistant.common.settings import Settings


def test_settings_defaults_and_secret_redaction() -> None:
    settings = Settings(openai_api_key=SecretStr("secret"), llm_model=None)
    assert settings.embedding_device == "auto"
    assert settings.dense_top_k == 5
    assert not settings.llm_configured
    assert "secret" not in repr(settings)


def test_settings_infers_gemini_provider_from_compatible_base_url() -> None:
    settings = Settings(
        openai_base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
    )
    assert settings.llm_provider == "gemini_openai_compatible"


def test_week15_public_auth_and_upload_validation() -> None:
    import pytest
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="PUBLIC_JWT_SIGNING_KEY"):
        Settings(public_jwt_signing_key=SecretStr("too-short"))

    with pytest.raises(ValidationError, match="PUBLIC_UPLOAD_REQUIRES_AUTH_AND_RATE_LIMIT"):
        Settings(deployment_profile="public", document_public_upload_enabled=True)

    with pytest.raises(ValidationError, match="PUBLIC_UPLOAD_REQUIRES_AUTH_AND_RATE_LIMIT"):
        Settings(
            deployment_profile="public",
            document_public_upload_enabled=True,
            public_jwt_signing_key=SecretStr("week15-valid-public-signing-key-0123456789"),
            public_rate_limit_enabled=False,
        )

    valid_pub = Settings(
        deployment_profile="public",
        document_public_upload_enabled=True,
        public_jwt_signing_key=SecretStr("week15-valid-public-signing-key-0123456789"),
        public_rate_limit_enabled=True,
    )
    assert valid_pub.document_public_upload_enabled is True
    assert "0123456789" not in repr(valid_pub)
