import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord

from nickname_reset import ResetConfirmation, reset_members


def member(member_id, nick, role, *, bot=False):
    return SimpleNamespace(id=member_id, nick=nick, top_role=role, bot=bot, edit=AsyncMock())


class NicknameResetTests(unittest.IsolatedAsyncioTestCase):
    async def test_reset_enumerates_all_members_and_respects_role_hierarchy(self):
        owner = member(1, 'owner', 0)
        eligible = member(2, 'custom', 1)
        unchanged = member(3, None, 1)
        higher_role = member(4, 'moderator', 4)
        bot = member(5, 'bot', 1, bot=True)
        forbidden = member(6, 'restricted', 1)
        forbidden.edit.side_effect = discord.Forbidden(SimpleNamespace(status=403, reason='Forbidden'), '')

        async def fetch_members(*, limit):
            self.assertIsNone(limit)
            for user in (owner, eligible, unchanged, higher_role, bot, forbidden):
                yield user

        guild = SimpleNamespace(id=10, owner_id=1, fetch_members=fetch_members)
        result = await reset_members(guild, SimpleNamespace(top_role=4), requester_id=1)

        self.assertEqual(result, {'reset': 1, 'unchanged': 1, 'restricted': 3, 'failed': 0})
        eligible.edit.assert_awaited_once_with(nick=None, reason='도화 서버 닉네임 초기화 요청자 1')
        for user in (owner, unchanged, higher_role, bot):
            user.edit.assert_not_awaited()

    async def test_confirmation_is_limited_to_the_currently_authorized_requester(self):
        bot = SimpleNamespace(owner_id=1, has_role_category=lambda interaction, category: False)
        view = ResetConfirmation(bot, requester_id=1)
        response = SimpleNamespace(send_message=AsyncMock(), edit_message=AsyncMock())
        other = SimpleNamespace(user=SimpleNamespace(id=2), response=response)
        self.assertFalse(await view.interaction_check(other))
        response.send_message.assert_awaited_once()

        requester = SimpleNamespace(user=SimpleNamespace(id=1), response=response)
        self.assertTrue(await view.interaction_check(requester))
        await view.answer(requester, True)
        await view.answer(requester, False)
        self.assertTrue(view.confirmed)
        self.assertFalse(await view.wait())
        response.edit_message.assert_awaited_once()
