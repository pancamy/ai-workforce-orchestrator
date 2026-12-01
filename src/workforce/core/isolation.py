"""Fail-closed gate for the configured digest-pinned sandbox backend."""

import re

_DIGEST_IMAGE = re.compile(
    r"(?:sha256:[0-9a-f]{64}|"
    r"(?:[a-z0-9]+(?:[._-][a-z0-9]+)*(?::[0-9]{1,5})?/)*"
    r"[a-z0-9]+(?:[._-][a-z0-9]+)*@sha256:[0-9a-f]{64})\Z",
    re.ASCII,
)


def require_isolated_execution(image: str | None) -> str:
    """Require an explicit immutable image reference; environment overrides are ignored."""
    if not isinstance(image, str) or len(image) > 255 or not _DIGEST_IMAGE.fullmatch(image):
        raise PermissionError(
            "Sandbox execution requires sandbox_image configured as a digest-pinned image"
        )
    return image