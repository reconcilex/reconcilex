"""Unit coverage for encrypted provider credential storage."""

import pytest

from app.provider_credentials import (
    CredentialConfigurationError,
    decrypt_credentials,
    encrypt_credentials,
)


def test_credentials_encrypt_and_decrypt_without_plaintext_storage() -> None:
    credentials = {"api_key": "private-value", "account": "1234"}

    encrypted = encrypt_credentials(credentials)

    assert "private-value" not in encrypted
    assert decrypt_credentials(encrypted) == credentials


def test_credentials_use_fresh_ciphertext_for_same_value() -> None:
    credentials = {"api_key": "private-value"}

    assert encrypt_credentials(credentials) != encrypt_credentials(credentials)


def test_invalid_ciphertext_is_reported_as_configuration_error() -> None:
    with pytest.raises(CredentialConfigurationError, match="cannot be decrypted"):
        decrypt_credentials("not-valid-ciphertext")

