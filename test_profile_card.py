import io
import sqlite3
import unittest
from dataclasses import dataclass
from types import SimpleNamespace as N
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image, ImageColor, ImageOps
from activity_stats import ActivitySummary
from bot import bot
from profile_card import ASSETS, SIZE, ProfileStore, background, render_card, target_for, COLORS


@dataclass(order=True)
class Role:
    position: int
    id: int


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.store = ProfileStore(self.db)

    def tearDown(self):
        self.db.close()

    def test_optional_user_defaults_to_caller(self):
        caller, other = N(id=1), N(id=2)
        interaction = N(user=caller)
        self.assertIs(target_for(interaction,None),caller)
        self.assertIs(target_for(interaction,other),other)

    def test_actual_role_order_not_category_order(self):
        self.store.assign(1,'서버장',10)
        self.store.assign(1,'총관리자',20)
        self.assertEqual(self.store.category(1,[Role(1,10),Role(9,20)]),'총관리자')
        self.assertEqual(self.store.category(1,[Role(10,10),Role(9,20)]),'서버장')
        self.assertEqual(self.store.category(2,[Role(1,10)]),'서버원')
        self.assertEqual(self.store.category(1,[]),'서버원')

    def test_reassign_and_permit_isolation(self):
        self.store.assign(1,'서버장',10)
        self.store.assign(1,'총관리자',10)
        self.assertEqual(self.store.category(1,[Role(1,10)]),'총관리자')
        self.assertFalse(self.store.permit(1,5))
        self.store.set_permit(1,5,True)
        self.assertTrue(self.store.permit(1,5))
        self.assertFalse(self.store.permit(2,5))
        self.assertFalse(self.store.permit(1,6))
        self.store.set_permit(1,5,False)
        self.assertFalse(self.store.permit(1,5))

    def test_every_color_renders_at_correct_ratio(self):
        avatar = io.BytesIO()
        Image.new('RGB',(100,200),'#ff00ff').save(avatar,'PNG')
        for category in COLORS:
            card = render_card(avatar.getvalue(),'아주 긴 이름'*12,'서버 이름'*12,
                               category,ActivitySummary(0,0,(0,0,0),(0,0,0)),0,
                               created_at=None,joined_at=None)
            with Image.open(io.BytesIO(card)) as image:
                self.assertEqual(image.size,(1000,710))
                self.assertEqual(image.getpixel((67,45)),(255,0,255))
                self.assertEqual(image.getpixel((114,140)),(255,0,255))
                self.assertNotEqual(image.getpixel((66,45)),(255,0,255))
                base = background(category)
                if category not in ('서버장', '서버원'):
                    palette = {color for _, color in base.getcolors(maxcolors=1024)}
                    self.assertIn(ImageColor.getrgb(COLORS[category]), palette)

    def test_owner_and_member_render_with_their_assigned_background_assets(self):
        for category, filename in (
            ('서버장', 'profile_background.jpg'),
            ('서버원', 'profile_member_silver.jpg'),
        ):
            with self.subTest(category=category), Image.open(ASSETS / filename) as source:
                expected = ImageOps.fit(source.convert('RGB'), SIZE, method=Image.Resampling.LANCZOS)
                self.assertEqual(background(category).tobytes(), expected.tobytes())

    def test_public_card_draws_activity_without_permit_labels(self):
        avatar = io.BytesIO()
        Image.new('RGB', (96,96)).save(avatar, 'PNG')
        summary = ActivitySummary(1248,336000,(12,68,143),(4320,20400,47700))
        with patch('profile_card.draw_fit') as draw:
            render_card(avatar.getvalue(),'유저','도 화','서버장',summary,9000,
                        created_at=None,joined_at=None)
            drawn = [args.args[1] for args in draw.call_args_list]
            self.assertNotIn('외활권 여부', drawn)
            self.assertIn('1,248회', drawn)
            self.assertIn('93시간 20분', drawn)
            self.assertIn('1시간 12분', drawn)


class ProfileCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_members_and_admins_both_send_public_cards_without_permit_data(self):
        member = N(id=42, display_name='테스트', roles=[], created_at=None, joined_at=None)
        avatar = N()
        avatar.with_static_format = lambda _: avatar
        avatar.with_size = lambda _: avatar
        avatar.read = AsyncMock(return_value=b'avatar')
        member.display_avatar = avatar
        guild = N(name='도 화', fetch_member=AsyncMock(return_value=member))
        command = bot.tree.get_command('정보')
        tracker = N(reconcile=Mock(), stats=N(summary=Mock()))
        profile_store = N(category=Mock(return_value='서버원'), permit=Mock(return_value=True))
        away = N(store=N(balance=Mock(return_value=N(available_seconds=9000))))
        with (
            patch.object(bot, 'owner_id', 1),
            patch.object(bot, 'activity_tracker', tracker),
            patch.object(bot, 'profile_store', profile_store),
            patch.object(bot, 'away', away),
            patch('profile_card.render_card', return_value=b'image') as render,
        ):
            for user_id, privileged in ((2,False), (1,False), (3,True)):
                interaction = N(
                    guild=guild, guild_id=10, user=N(id=user_id),
                    response=N(defer=AsyncMock()), followup=N(send=AsyncMock()),
                )
                with patch.object(bot, 'has_role_category', return_value=privileged):
                    await command.callback(interaction, 유저=member)
                self.assertNotIn('permit', render.call_args.kwargs)
                self.assertFalse(interaction.response.defer.await_args.kwargs.get('ephemeral', False))
                self.assertFalse(interaction.followup.send.await_args.kwargs.get('ephemeral', False))
            profile_store.permit.assert_not_called()


if __name__ == '__main__':
    unittest.main()
