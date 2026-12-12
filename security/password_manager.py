"""Master-password handling: prompting and strength policy.

Passwords are requested only through ``getpass`` (non-echoing on the
console), are never logged, printed, or written anywhere by this
module, and empty/weak passwords are rejected before any key
derivation happens.
"""

from __future__ import annotations

import getpass

from security.exceptions import PasswordPolicyError

__all__ = [
    "MIN_PASSWORD_LENGTH",
    "check_password_strength",
    "prompt_new_password",
    "prompt_password",
    "validate_password",
]

MIN_PASSWORD_LENGTH = 12


def validate_password(password: str) -> None:
    """Enforce the minimum master-password policy.

    Args:
        password: Candidate password (kept only in the caller's
            memory; never logged here).

    Raises:
        PasswordPolicyError: If the password is empty or too short.
    """
    if not password:
        raise PasswordPolicyError("Password must not be empty")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise PasswordPolicyError(
            f"Password must be at least {MIN_PASSWORD_LENGTH} "
            f"characters long (got {len(password)})"
        )


def check_password_strength(password: str) -> float:
    """Return a coarse 0.0–1.0 strength score for display only.

    Purely advisory (length + character diversity); the hard policy
    gate is :func:`validate_password`.  The password itself is never
    included in any output.

    Args:
        password: Candidate password.

    Returns:
        float: Score in ``[0.0, 1.0]``.
    """
    if not password:
        return 0.0
    score = min(len(password) / 32.0, 0.6)
    classes = sum(
        [
            any(c.islower() for c in password),
            any(c.isupper() for c in password),
            any(c.isdigit() for c in password),
            any(not c.isalnum() for c in password),
        ]
    )
    score += 0.1 * classes
    return min(score, 1.0)


def prompt_password(prompt: str = "Master password: ") -> str:
    """Prompt for a password with echo disabled.

    Args:
        prompt: Prompt text shown to the user.

    Returns:
        str: The entered password (caller owns clearing it).
    """
    return getpass.getpass(prompt)


def prompt_new_password(
    prompt: str = "New master password: ",
    confirm_prompt: str = "Confirm master password: ",
) -> str:
    """Prompt for a new password twice and require they match.

    Args:
        prompt: First prompt text.
        confirm_prompt: Confirmation prompt text.

    Returns:
        str: The confirmed password meeting the policy.

    Raises:
        PasswordPolicyError: If the entries differ or fail policy.
    """
    first = prompt_password(prompt)
    second = prompt_password(confirm_prompt)
    if first != second:
        raise PasswordPolicyError("Passwords do not match")
    validate_password(first)
    return first
