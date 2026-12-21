"""Unit coverage for normalized request validation."""

import pytest
from pydantic import ValidationError

from app.schemas import CreateProviderConnectionRequest, RegisterRequest


def test_registration_normalizes_email_and_required_text() -> None:
    request = RegisterRequest(
        email="  USER@Example.test ",
        display_name="  Finance Analyst ",
        password="correct-horse-battery-staple",
        workspace_name="  Finance Team ",
    )

    assert request.email == "user@example.test"
    assert request.display_name == "Finance Analyst"
    assert request.workspace_name == "Finance Team"


@pytest.mark.parametrize("email", ["plain-address", "user@", " user @example.test"])
def test_registration_rejects_malformed_email(email: str) -> None:
    with pytest.raises(ValidationError):
        RegisterRequest(
            email=email,
            display_name="Analyst",
            password="correct-horse-battery-staple",
            workspace_name="Finance",
        )


def test_provider_fields_are_trimmed_and_credentials_are_optional() -> None:
    request = CreateProviderConnectionRequest(name=" Demo Bank ", provider_type=" mock_bank ")

    assert request.name == "Demo Bank"
    assert request.provider_type == "mock_bank"
    assert request.configuration == {}
    assert request.credentials is None

