"""Unit coverage for password hashing and access-token helpers."""

from uuid import uuid4

import pytest

from app.security import InvalidTokenError, create_access_token, decode_access_token, hash_password, verify_password


def test_password_hash_verifies_only_the_original_password() -> None:
    password = "correct-horse-battery-staple"
    password_hash = hash_password(password)

    assert password_hash != password
    assert verify_password(password, password_hash)
    assert not verify_password("incorrect-password", password_hash)


def test_access_token_round_trips_user_id() -> None:
    user_id = uuid4()

    token = create_access_token(user_id)

    assert decode_access_token(token) == user_id


@pytest.mark.parametrize("token", ["", "not-a-jwt", "e30.e30.invalid-signature"])
def test_invalid_access_token_is_rejected(token: str) -> None:
    with pytest.raises(InvalidTokenError):
        decode_access_token(token)

