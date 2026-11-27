import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from bot import bot
from server_compare import ComparisonView


class ServerCompareTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.command = bot.tree.get_command('서버비교')
        self.current = self.guild(1, '도화', [10, 20, 40])
        self.target = self.guild(2, '비교 서버', [20, 30, 40])
        self.interaction = NS(
            guild=self.current, guild_id=1, user=NS(id=51),
            response=NS(defer=AsyncMock(), send_message=AsyncMock(), edit_message=AsyncMock()),
            edit_original_response=AsyncMock(),
        )

    def guild(self, guild_id, name, ids):
        async def fetch_members(*, limit):
            self.assertIsNone(limit)
            for user_id in ids:
                yield NS(id=user_id, bot=user_id == 40)

        return NS(
            id=guild_id, name=name, unavailable=False, fetch_members=fetch_members,
            fetch_member=AsyncMock(return_value=NS(roles=[])),
        )

    async def test_exclusive_results_and_copy_are_private(self):
        with patch.object(bot, 'owner_id', 51), patch.object(bot, 'get_guild', return_value=self.target):
            await self.command.callback(self.interaction, 서버='2')
        self.interaction.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
        rendered = self.interaction.edit_original_response.await_args.kwargs
        self.assertIn('<@10> `10`', rendered['content'])
        self.assertNotIn('<@20>', rendered['content'])
        self.assertEqual(rendered['view'].pages, [('도화', [10]), ('비교 서버', [30])])
        view = rendered['view']
        await view.move(self.interaction, 1)
        self.assertIn('<@30> `30`', self.interaction.response.edit_message.await_args.kwargs['content'])
        await view.copy.callback(self.interaction)
        response = self.interaction.response.send_message.await_args
        self.assertEqual(response.args[0], '```\n<@30> 30\n```')
        self.assertTrue(response.kwargs['ephemeral'])
        someone_else = NS(user=NS(id=71), response=NS(send_message=AsyncMock()))
        self.assertFalse(await view.interaction_check(someone_else))

    async def test_target_members_are_not_listed_without_target_server_role(self):
        self.target.fetch_members = AsyncMock()
        store = NS(has_role_category=lambda guild_id, roles, categories: False)
        with (
            patch.object(bot, 'owner_id', 99),
            patch.object(bot, 'get_guild', return_value=self.target),
            patch.object(bot, 'profile_store', store),
        ):
            await self.command.callback(self.interaction, 서버='2')
        self.target.fetch_members.assert_not_called()
        self.assertNotIn('view', self.interaction.edit_original_response.await_args.kwargs)

    async def test_search_lists_target_name_and_not_current_guild(self):
        another = self.guild(3, '일반 서버', [])
        autocomplete = self.command._params['서버'].autocomplete
        with patch.object(bot, 'owner_id', 51), patch.object(type(bot), 'guilds', new=[self.current, self.target, another]):
            choices = await autocomplete(self.interaction, '비교')
            all_choices = await autocomplete(self.interaction, '')
        self.assertEqual([(choice.name, choice.value) for choice in choices], [('비교 서버 (2)', '2')])
        self.assertEqual({choice.value for choice in all_choices}, {'2', '3'})

    async def test_copy_text_for_page_stays_within_message_limit(self):
        ids = list(range(10**19, 10**19 + 20))
        view = ComparisonView(51, [('서버', ids)])
        await view.copy.callback(self.interaction)
        content = self.interaction.response.send_message.await_args.args[0]
        self.assertLess(len(content), 2000)
        self.assertEqual(content.splitlines()[1:-1], [f'<@{user_id}> {user_id}' for user_id in ids])
