"""La règle d'accès : qui est admin."""

import pytest

from web import access


@pytest.mark.parametrize(
    "email, admin",
    [("boss@example.org", True), ("other@example.org", False), (None, False)],
)
def test_admin_is_whoever_the_configured_list_names(mocker, email, admin):
    mocker.patch("web.config.ADMIN_USERS", ["boss@example.org"])
    assert access.is_admin(email) is admin
