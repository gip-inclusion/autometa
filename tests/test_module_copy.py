"""La copie d'un module de la bibliothèque standard donnée au seul module testé."""

import asyncio

from tests.module_copy import module_copy
from web import slack_ask


def test_what_a_test_replaces_in_the_copy_of_a_module_is_unseen_by_the_rest_of_the_process(mocker):
    real = asyncio.sleep

    copy = module_copy(mocker, slack_ask, "asyncio", sleep=mocker.AsyncMock())
    mocker.patch.object(slack_ask.asyncio, "gather")

    assert slack_ask.asyncio is copy and copy.sleep is not real
    assert (asyncio.sleep, copy.to_thread) == (real, asyncio.to_thread)
    assert asyncio.gather is not copy.gather
