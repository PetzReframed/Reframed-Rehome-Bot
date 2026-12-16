"""Drawn pictures and their buttons. The renderer's folder is made here as the renderer writes one, beside the rehoming
folder of test_bot.py, and the stand-in for Discord also takes the answers to button presses. The pictures are only
headers and filler: the bot checks a picture's signature, dimensions and size, and never decodes it."""
import json
import os
from pathlib import Path
import shutil
import struct
import unittest

from rehome_bot.buttons import ANSWER_WITHIN, BACKLOG, DEFER, GONE, UNAVAILABLE, Buttons, components, note
from rehome_bot.config import load_config
from rehome_bot.discord import DiscordError, answer_interaction, edit_message, edit_original, gateway_bot, post_message
from rehome_bot.drawn import MAX_BYTES, DrawnError, alive, failed, load_set, read
from rehome_bot.picture import dib_to_png
from rehome_bot.tracker import message_text
from tests.test_bot import ENV, FIRST, OFFERED, SECOND, THIRD, Answer, FakeDiscord, Folder, dib

SAVED = [('pet.png', dib_to_png(dib()))]


def png(width=324, height=240, size=100):
    head = b'\x89PNG\r\n\x1a\n' + struct.pack('>I', 13) + b'IHDR' + struct.pack('>II', width, height)
    return head + bytes(size - len(head))


def gif(width=324, height=240, size=100, mark=1):
    head = b'GIF89a' + struct.pack('<HH', width, height)
    return head + bytes([mark]) * (size - len(head))


def label(rows):
    return rows[0]['components'][1]['label']


class Discord(FakeDiscord):
    """The stand-in for Discord, with buttons, and the two calls that serve a press."""
    def __init__(self):
        super().__init__()
        self.answers, self.tokens = [], {}

    def post(self, token, channel, content, files, nonce, components=None):
        message = super().post(token, channel, content, files, nonce)
        self.messages[message].setdefault('components', components or [])
        return message

    def edit(self, token, channel, message, content, components=None, files=None):
        super().edit(token, channel, message, content)
        self.change(message, components, files)

    def change(self, message, components, files):
        if components is not None:
            self.messages[message]['components'] = components
        if files is not None:
            self.messages[message]['files'] = files

    def answer(self, interaction, token, reply):
        self.calls.append('answer')
        if self.failures:
            raise self.failures.pop(0)
        self.answers.append(reply)

    def edit_original(self, application, token, files, components):
        self.calls.append('edit_original')
        if self.failures:
            raise self.failures.pop(0)
        self.change(self.tokens[token], components, files)


class Drawing(Folder):
    def setUp(self):
        super().setUp()
        self.pictures = self.rehoming.parent / 'pictures'
        self.pictures.mkdir()
        self.discord = Discord()

    def config(self, **extra):
        return super().config(**{'PICTURES_DIR': str(self.pictures), **extra})

    def beat(self, age=0):
        """The renderer's heartbeat, touched age seconds ago."""
        path = self.pictures / '.heartbeat'
        path.write_bytes(b'')
        os.utime(path, (self.now - age, self.now - age))

    def draw(self, pet, count=2, **changes):
        """A whole set as the renderer writes one, with count animations: the pictures, then set.json, with changes
        made to it."""
        folder = self.pictures / pet
        folder.mkdir(exist_ok=True)
        (folder / 'still.png').write_bytes(png())
        described = {'version': 1, 'still': {'file': 'still.png', 'width': 324, 'height': 240, 'bytes': 100},
                     'animations': []}
        for n in range(1, count + 1):
            (folder / f'anim-{n:02}.gif').write_bytes(gif(mark=n))
            described['animations'].append({'file': f'anim-{n:02}.gif', 'clip': 90 + n, 'frames': 44,
                                            'durationMs': 2200, 'width': 324, 'height': 240, 'bytes': 100})
        (folder / 'set.json').write_text(json.dumps({**described, **changes}), encoding='utf-8')
        return folder

    def shown(self, message='1000'):
        return self.discord.messages[message]['files'], self.discord.messages[message]['components']


class DrawnSetTests(Drawing):
    def test_a_whole_set_is_the_still_and_then_the_animations(self):
        self.assertIsNone(load_set(self.pictures, FIRST))
        folder = self.draw(FIRST)
        pictures = load_set(self.pictures, FIRST)
        self.assertEqual([(picture.path.name, picture.gif) for picture in pictures],
                         [('still.png', False), ('anim-01.gif', True), ('anim-02.gif', True)])
        self.assertEqual((read(pictures[0]), read(pictures[2])), (png(), gif(mark=2)))
        # A file that changed after the set was read is not uploaded.
        (folder / 'anim-02.gif').write_bytes(gif(mark=2, size=101))
        self.assertIsNone(read(pictures[2]))
        # Without set.json, the renderer has not finished the folder.
        (folder / 'set.json').unlink()
        self.assertIsNone(load_set(self.pictures, FIRST))

    def test_a_set_that_fails_a_check_is_refused(self):
        folder = self.pictures / FIRST
        still = {'file': 'still.png', 'width': 324, 'height': 240, 'bytes': 100}

        def first_animation():
            return json.loads((folder / 'set.json').read_text(encoding='utf-8'))['animations'][0]
        for label_, change in (
                ('ten animations', lambda: self.draw(FIRST, count=10)),
                ('a missing file', lambda: (folder / 'anim-02.gif').unlink()),
                ('a file larger than set.json says', lambda: (folder / 'anim-01.gif').write_bytes(gif(size=101))),
                ('a GIF where the still should be', lambda: (folder / 'still.png').write_bytes(gif())),
                ('a PNG where an animation should be', lambda: (folder / 'anim-01.gif').write_bytes(png())),
                ('other dimensions than set.json says', lambda: (folder / 'still.png').write_bytes(png(width=323))),
                ('a file over 4 MiB', lambda: self.draw(FIRST, still={**still, 'bytes': MAX_BYTES + 1})),
                ('a real file over 4 MiB', lambda: (
                    (folder / 'still.png').write_bytes(png(size=MAX_BYTES + 1)),
                    self.draw(FIRST, still={**still, 'bytes': MAX_BYTES}))),
                ('more than 1024 pixels', lambda: self.draw(FIRST, still={**still, 'width': 1025})),
                ('a width that is not a number', lambda: self.draw(FIRST, still={**still, 'width': '324'})),
                ('a size that is true', lambda: self.draw(FIRST, still={**still, 'bytes': True})),
                ('a path for a name', lambda: self.draw(FIRST, still={**still, 'file': '../still.png'})),
                ('another name', lambda: self.draw(FIRST, still={**still, 'file': 'still.PNG'})),
                ('no still', lambda: self.draw(FIRST, still=None)),
                ('animations that are not a list', lambda: self.draw(FIRST, animations={})),
                ('the same animation twice', lambda: self.draw(FIRST, animations=[first_animation()] * 2)),
                ('an animation without its frame count', lambda: self.draw(FIRST, animations=[
                    {key: value for key, value in first_animation().items() if key != 'frames'}])),
                ('another version', lambda: self.draw(FIRST, version=2)),
                ('a version that is true', lambda: self.draw(FIRST, version=True)),
                ('not JSON', lambda: (folder / 'set.json').write_text('{"version": 1,')),
                ('not an object', lambda: (folder / 'set.json').write_text('[1]')),
                ('a set.json over 64 KiB', lambda: self.draw(FIRST, padding='x' * 70000))):
            with self.subTest(label_):
                self.draw(FIRST)
                change()
                with self.assertRaises(DrawnError):
                    load_set(self.pictures, FIRST)

    def test_links_are_not_followed(self):
        folder = self.draw(FIRST)
        pictures = load_set(self.pictures, FIRST)
        elsewhere = self.rehoming.parent / 'elsewhere.gif'
        elsewhere.write_bytes(gif(mark=1))
        (folder / 'anim-01.gif').unlink()
        try:
            os.symlink(elsewhere, folder / 'anim-01.gif')
        except (OSError, NotImplementedError):
            self.skipTest('This system does not let the tests make symbolic links')
        # The same bytes behind a link: neither a set read now nor one read before uses them.
        self.assertIsNone(read(pictures[1]))
        with self.assertRaises(DrawnError):
            load_set(self.pictures, FIRST)
        # Nor is a pet's folder read through a link.
        os.symlink(folder, self.pictures / SECOND, target_is_directory=True)
        with self.assertRaises(DrawnError):
            load_set(self.pictures, SECOND)

    def test_the_heartbeat_tells_whether_the_renderer_runs_and_a_mark_that_it_gave_up(self):
        self.assertFalse(alive(self.pictures, self.now))
        self.beat(age=120)
        self.assertTrue(alive(self.pictures, self.now))
        self.beat(age=121)
        self.assertFalse(alive(self.pictures, self.now))
        self.assertFalse(failed(self.pictures, FIRST))
        (self.pictures / (FIRST + '.failed')).write_bytes(b'')
        self.assertTrue(failed(self.pictures, FIRST))


class PostTests(Drawing):
    def posted(self, **extra):
        """A pet offered a moment ago and the bot's next look; the message the bot posted then."""
        tracker = self.tracker(**extra)
        tracker.run_once()
        self.offer(FIRST, offered=self.now - 5)
        tracker.run_once()
        return tracker

    def test_a_pet_with_a_drawn_set_is_posted_with_its_still_and_the_buttons(self):
        self.beat()
        self.draw(FIRST)
        self.posted()
        files, rows = self.shown()
        self.assertEqual(files, [('pet.png', png())])
        buttons = rows[0]['components']
        self.assertEqual([button['custom_id'] for button in buttons],
                         [f'rehome:prev:{FIRST}:2', f'rehome:at:{FIRST}:0', f'rehome:next:{FIRST}:1'])
        self.assertEqual([button.get('emoji') for button in buttons],
                         [{'name': chr(0x2b05) + chr(0xfe0f)}, None, {'name': chr(0x27a1) + chr(0xfe0f)}])
        self.assertEqual((label(rows), buttons[1].get('disabled')), ('1 / 3', True))
        # The text is the one a message without drawn pictures has.
        self.assertEqual(self.discord.contents(), [message_text(self.stored_state()[FIRST])])
        self.assertEqual(self.stored_state()[FIRST]['pictures'], 3)

    def test_a_set_without_animations_and_a_set_with_the_buttons_off_show_the_still_alone(self):
        self.beat()
        self.draw(FIRST, count=0)
        self.posted()
        self.assertEqual(self.shown(), ([('pet.png', png())], []))
        self.assertEqual(self.stored_state()[FIRST]['pictures'], 1)
        self.draw(SECOND)
        self.offer(SECOND, offered=self.now - 5)
        self.tracker(PICTURE_BUTTONS='false').run_once()
        self.assertEqual((self.shown('1001'), self.stored_state()[SECOND]['pictures']), (([('pet.png', png())], []), 1))

    def test_a_new_pet_waits_for_its_drawing_while_the_renderer_works_and_keeps_its_place(self):
        tracker = self.tracker()
        tracker.run_once()
        self.beat()
        self.offer(FIRST, offered=self.now - 10)
        self.offer(SECOND, offered=self.now - 5)
        self.draw(SECOND)
        tracker.run_once()
        self.assertEqual(self.discord.calls, [])
        self.draw(FIRST)
        tracker.run_once()
        self.assertEqual([self.stored_state()[pet]['message'] for pet in (FIRST, SECOND)], ['1000', '1001'])
        self.assertEqual([label(self.shown(message)[1]) for message in ('1000', '1001')], ['1 / 3', '1 / 3'])

    def test_the_saved_picture_is_posted_when_the_wait_has_run_out(self):
        tracker = self.tracker()
        tracker.run_once()
        self.beat()
        self.offer(FIRST, offered=self.now - 10)
        tracker.run_once()
        self.now += 49
        tracker.run_once()
        self.assertEqual(self.discord.calls, [])
        self.now += 1
        tracker.run_once()
        self.assertEqual((self.shown(), self.stored_state()[FIRST]['pictures']), ((SAVED, []), 0))

    def test_there_is_no_wait_when_the_renderer_is_absent_has_stopped_or_gave_up(self):
        tracker = self.tracker()
        tracker.run_once()
        for pet, renderer in ((FIRST, lambda: None), (SECOND, lambda: self.beat(age=121)),
                              (THIRD, lambda: (self.beat(), (self.pictures / (THIRD + '.failed')).write_bytes(b'')))):
            with self.subTest(pet=pet):
                renderer()
                self.offer(pet, offered=self.now - 5)
                with self.assertLogs('rehome-bot', 'INFO') as logs:
                    tracker.run_once()
                reason = 'marked the pet as failed' if pet == THIRD else 'renderer heartbeat'
                self.assertTrue(any(reason in line and pet in line for line in logs.output))
                self.assertEqual(self.shown(self.stored_state()[pet]['message']), (SAVED, []))
                self.assertEqual(self.stored_state()[pet]['pictures'], 0)

    def test_a_set_that_fails_a_check_is_logged_once_and_the_saved_picture_posted(self):
        self.beat()
        self.draw(FIRST, version=2)
        with self.assertLogs('rehome-bot', 'WARNING') as logs:
            tracker = self.posted()
        self.assertIn(FIRST, logs.output[0])
        self.assertEqual(self.shown(), (SAVED, []))
        with self.assertNoLogs('rehome-bot', 'WARNING'):
            tracker.run_once()

    def test_the_text_alone_is_posted_when_pictures_are_not_attached(self):
        self.beat()
        self.draw(FIRST)
        self.posted(ATTACH_PICTURE='false')
        self.assertEqual(self.shown(), ([], []))
        self.assertNotIn('pictures', self.stored_state()[FIRST])

    def test_without_pictures_dir_a_drawn_set_is_not_looked_at(self):
        self.beat()
        self.draw(FIRST)
        self.posted(PICTURES_DIR='')
        self.assertEqual(self.shown(), (SAVED, []))
        self.assertNotIn('pictures', self.stored_state()[FIRST])


class UpgradeTests(Drawing):
    def test_a_still_gets_its_buttons_when_gifs_arrive_or_buttons_are_enabled(self):
        self.draw(FIRST, count=0)
        self.draw(SECOND)
        self.offer(FIRST)
        self.offer(SECOND, offered=OFFERED + 1)
        self.tracker(POST_EXISTING='true', PICTURE_BUTTONS='false').run_once()
        tracker = self.tracker()
        tracker.run_once()
        self.assertEqual(self.shown('1001')[1], components(SECOND, 0, 3))
        self.assertEqual(self.shown('1000')[1], [])
        self.draw(FIRST)
        tracker.run_once()
        self.assertEqual(self.shown('1000')[1], components(FIRST, 0, 3))
        self.tracker().run_once()
        self.assertEqual(self.discord.calls, ['post', 'post', 'edit', 'edit'])

    def test_a_pet_posted_with_its_saved_picture_gets_its_drawing_by_one_edit_a_pass(self):
        tracker = self.tracker()
        tracker.run_once()
        self.offer(FIRST)
        self.offer(SECOND, offered=OFFERED + 1)
        tracker.run_once()
        self.draw(FIRST)
        self.draw(SECOND)
        tracker.run_once()
        self.assertEqual(self.discord.calls, ['post', 'post', 'edit'])
        tracker.run_once()
        tracker.run_once()
        self.assertEqual(self.discord.calls, ['post', 'post', 'edit', 'edit'])
        for message, pet in (('1000', FIRST), ('1001', SECOND)):
            self.assertEqual(self.shown(message), ([('pet.png', png())], components(pet, 0, 3)))
        self.assertEqual({pet: record['pictures'] for pet, record in self.stored_state().items()}, {FIRST: 3, SECOND: 3})
        self.assertIn('is looking for a home', self.discord.contents()[0])

    def test_a_message_posted_before_drawn_pictures_were_set_up_gets_them_too(self):
        self.offer(FIRST)
        self.tracker(PICTURES_DIR='', POST_EXISTING='true').run_once()
        self.draw(FIRST)
        self.tracker().run_once()
        self.assertEqual(self.discord.calls, ['post', 'edit'])
        self.assertEqual((label(self.shown()[1]), self.stored_state()[FIRST]['pictures']), ('1 / 3', 3))

    def test_a_rate_limit_is_waited_out_and_a_deleted_message_is_left_alone(self):
        tracker = self.tracker()
        tracker.run_once()
        self.offer(FIRST)
        self.offer(SECOND, offered=OFFERED + 1)
        tracker.run_once()
        self.draw(FIRST)
        self.draw(SECOND)
        self.discord.failures = [DiscordError(429, 'Discord answered 429', 2.0)]
        with self.assertLogs('rehome-bot', 'WARNING'):
            tracker.run_once()
        self.assertEqual((self.slept, self.stored_state()[FIRST]['pictures']), ([2.0], 0))
        del self.discord.messages['1000']  # A moderator deleted the first pet's message.
        for _ in range(4):
            tracker.run_once()
        self.assertEqual(self.discord.calls, ['post', 'post', 'edit', 'edit', 'edit'])
        self.assertEqual(label(self.shown('1001')[1]), '1 / 3')

    def test_a_pet_that_leaves_loses_its_buttons_and_shows_its_still_again(self):
        tracker = self.tracker(POST_EXISTING='true')
        self.draw(FIRST)
        self.draw(SECOND)
        self.offer(FIRST)
        self.offer(SECOND, offered=OFFERED + 1)
        tracker.run_once()
        for message in ('1000', '1001'):
            self.discord.change(message, components(FIRST, 2, 3), [('pet-2.gif', gif(mark=2))])  # Pressed meanwhile.
        shutil.rmtree(self.pictures / SECOND)  # The renderer has already cleared the second pet's folder.
        self.delete(FIRST)
        self.delete(SECOND)
        tracker.run_once()
        self.assertEqual(self.shown('1000'), ([('pet.png', png())], []))
        self.assertEqual(self.shown('1001'), ([('pet-2.gif', gif(mark=2))], []))
        self.assertTrue(all('no longer at the Adoption Center' in text for text in self.discord.contents()))
        self.assertEqual(self.stored_state(), {})


class ButtonTests(Drawing):
    def setUp(self):
        super().setUp()
        self.beat()
        self.draw(FIRST)
        self.offer(FIRST)
        self.bot = self.tracker(POST_EXISTING='true')
        self.bot.run_once()
        self.clock, self.number, self.press_slept = [0.0], 0, []
        self.buttons = Buttons(self.config(), self.bot, answer=self.discord.answer, edit=self.discord.edit_original,
                               monotonic=lambda: self.clock[0], sleep=self.press_slept.append)

    def press(self, custom_id, message='1000', **changes):
        """A press as the gateway hands it over."""
        self.number += 1
        token = f'press-token.{self.number}'
        self.discord.tokens[token] = message
        self.buttons.receive({'type': 3, 'id': str(5000 + self.number), 'application_id': '424242', 'token': token,
                              'channel_id': ENV['DISCORD_CHANNEL_ID'], 'message': {'id': message},
                              'data': {'component_type': 2, 'custom_id': custom_id}, **changes})

    def serve(self):
        """Answers every press taken, then makes every edit owed."""
        while self.buttons.answer_next(wait=False):
            pass
        while self.buttons.edit_next(wait=False):
            pass

    def test_next_and_previous_step_through_the_set_and_go_round(self):
        for custom_id, file, index in ((f'rehome:next:{FIRST}:1', ('pet-1.gif', gif(mark=1)), 1),
                                       (f'rehome:next:{FIRST}:2', ('pet-2.gif', gif(mark=2)), 2),
                                       (f'rehome:next:{FIRST}:0', ('pet.png', png()), 0),
                                       (f'rehome:prev:{FIRST}:2', ('pet-2.gif', gif(mark=2)), 2),
                                       (f'rehome:prev:{FIRST}:1', ('pet-1.gif', gif(mark=1)), 1)):
            with self.subTest(custom_id):
                self.press(custom_id)
                self.serve()
                self.assertEqual(self.shown(), ([file], components(FIRST, index, 3)))
        self.assertEqual(self.discord.answers, [DEFER] * 5)
        self.assertEqual(self.discord.calls, ['post'] + ['answer', 'edit_original'] * 5)
        self.assertEqual(label(self.shown()[1]), '2 / 3')
        # The presses changed the picture and the buttons, never the text.
        self.assertEqual(self.discord.contents(), [message_text(self.stored_state()[FIRST])])

    def test_presses_that_are_not_on_the_bots_buttons_are_not_answered(self):
        for label_, custom_id, changes in (
                ('another prefix', f'other:next:{FIRST}:1', {}),
                ('the position', f'rehome:at:{FIRST}:0', {}),
                ('not a pet ID', 'rehome:next:../../../webhooks:1', {}),
                ('an index past nine', f'rehome:next:{FIRST}:10', {}),
                ('another channel', f'rehome:next:{FIRST}:1', {'channel_id': '999999999999999999'}),
                ('not a button', f'rehome:next:{FIRST}:1', {'data': {'component_type': 3,
                                                                    'custom_id': f'rehome:next:{FIRST}:1'}}),
                ('a command', f'rehome:next:{FIRST}:1', {'type': 2}),
                ('a token that does not fit a URL', f'rehome:next:{FIRST}:1', {'token': 'a/../b'}),
                ('a message ID that is not one', f'rehome:next:{FIRST}:1', {'message': {'id': '1000/x'}}),
                ('no message', f'rehome:next:{FIRST}:1', {'message': None})):
            with self.subTest(label_):
                self.press(custom_id, **changes)
        self.serve()
        self.assertEqual(self.discord.calls, ['post'])

    def test_a_stale_or_forged_press_on_the_bots_message_gets_a_note_and_changes_nothing(self):
        self.press(f'rehome:next:{FIRST}:3')  # past the end of the set
        self.press(f'rehome:next:{SECOND}:1')  # a pet with no message
        self.press(f'rehome:next:{FIRST}:1', message='1234')  # not the pet's message
        self.serve()
        self.assertEqual(self.discord.answers, [note(UNAVAILABLE), note(GONE), note(GONE)])
        self.assertNotIn('edit_original', self.discord.calls)
        # A note is shown to the presser alone, and mentions nobody.
        self.assertEqual((note(GONE)['type'], note(GONE)['data']['flags'], note(GONE)['data']['allowed_mentions']),
                         (4, 64, {'parse': []}))

    def test_a_press_on_a_pet_that_has_left_gets_a_note_and_its_message_keeps_no_buttons(self):
        self.press(f'rehome:next:{FIRST}:1')
        self.buttons.answer_next(wait=False)
        # The pet leaves before the picture of that press is shown: the tracker's edit wins.
        self.delete(FIRST)
        self.bot.run_once()
        self.buttons.edit_next(wait=False)
        self.assertEqual(self.shown(), ([('pet.png', png())], []))
        self.press(f'rehome:next:{FIRST}:1')
        self.serve()
        self.assertEqual(self.discord.answers, [DEFER, note(GONE)])
        self.assertNotIn('edit_original', self.discord.calls)

    def test_a_burst_of_presses_on_one_message_is_shown_by_one_edit(self):
        for _ in range(5):
            self.press(f'rehome:next:{FIRST}:1')
        self.press(f'rehome:prev:{FIRST}:2')
        self.serve()
        self.assertEqual((self.discord.answers, self.discord.calls.count('edit_original')), ([DEFER] * 6, 1))
        self.assertEqual(self.shown()[0][0][0], 'pet-2.gif')  # The newest press is the one shown.

    def test_a_press_that_waited_too_long_is_not_answered_and_a_flood_is_cut_short(self):
        self.press(f'rehome:next:{FIRST}:1')
        self.clock[0] += ANSWER_WITHIN + 0.1
        self.serve()
        self.assertEqual(self.discord.calls, ['post'])
        for _ in range(BACKLOG + 5):
            self.press(f'rehome:next:{FIRST}:1')
        self.assertEqual(self.buttons.presses.qsize(), BACKLOG)

    def test_a_rate_limit_on_a_press_is_waited_out_by_its_own_thread_and_posting_goes_on(self):
        self.press(f'rehome:next:{FIRST}:1')
        self.buttons.answer_next(wait=False)
        self.discord.failures = [DiscordError(429, 'Discord answered 429', 3.0)]
        with self.assertLogs('rehome-bot', 'WARNING'):
            self.buttons.edit_next(wait=False)
        self.assertEqual(self.press_slept, [3.0])
        self.buttons.edit_next(wait=False)  # The same press, served now.
        self.assertEqual(self.shown()[0][0][0], 'pet-1.gif')
        # The tracker did not wait: a pet offered now is posted on its next look.
        self.draw(SECOND)
        self.offer(SECOND, offered=self.now - 5)
        self.bot.run_once()
        self.assertEqual((self.slept, self.discord.calls[-1]), ([], 'post'))

    def test_an_answer_discord_does_not_take_leaves_nothing_to_show(self):
        self.press(f'rehome:next:{FIRST}:1')
        self.discord.failures = [DiscordError(404, 'Discord answered 404: Unknown interaction', code=10062)]
        with self.assertLogs('rehome-bot', 'INFO'):
            self.serve()
        self.assertEqual(self.discord.calls, ['post', 'answer'])


class SettingsTests(unittest.TestCase):
    def test_drawn_pictures_are_off_unless_their_folder_is_set(self):
        config = load_config(ENV)
        self.assertEqual((config.pictures_dir, config.picture_wait, config.picture_buttons), (None, 60, True))
        config = load_config({**ENV, 'PICTURES_DIR': '/pictures', 'PICTURE_WAIT_SECONDS': '0',
                              'PICTURE_BUTTONS': 'false'})
        self.assertEqual((config.pictures_dir, config.picture_wait, config.picture_buttons),
                         (Path('/pictures'), 0, False))
        self.assertIsNone(load_config({**ENV, 'PICTURES_DIR': ' '}).pictures_dir)
        for changed, word in (({'PICTURE_WAIT_SECONDS': '601'}, 'PICTURE_WAIT_SECONDS'),
                              ({'PICTURE_WAIT_SECONDS': '-1'}, 'PICTURE_WAIT_SECONDS'),
                              ({'PICTURE_WAIT_SECONDS': 'soon'}, 'PICTURE_WAIT_SECONDS'),
                              ({'PICTURE_BUTTONS': 'yes'}, 'PICTURE_BUTTONS')):
            with self.subTest(changed=changed), self.assertRaises(ValueError) as raised:
                load_config({**ENV, **changed})
            self.assertIn(word, str(raised.exception))


class InteractionCallTests(unittest.TestCase):
    def capture(self, answer=b''):
        seen = {}

        def opener(request, timeout):
            seen.update(url=request.full_url, headers=dict(request.header_items()), body=request.data,
                        method=request.get_method(), timeout=timeout)
            return Answer(answer)
        return seen, opener

    @staticmethod
    def parts(seen):
        """The JSON payload and the file parts of a multipart body."""
        boundary = seen['headers']['Content-type'].split('boundary=')[1].encode()
        pieces = seen['body'].split(b'--' + boundary)
        return json.loads(pieces[1].split(b'\r\n\r\n', 1)[1]), pieces[2:-1]

    def test_a_press_is_answered_with_its_own_token_and_never_the_bots(self):
        seen, opener = self.capture()  # Discord answers 204, without a body.
        answer_interaction('5001', 'press-token.1', DEFER, opener=opener)
        self.assertEqual((seen['method'], seen['url']),
                         ('POST', 'https://discord.com/api/v10/interactions/5001/press-token.1/callback'))
        self.assertNotIn('Authorization', seen['headers'])
        self.assertEqual((json.loads(seen['body']), seen['timeout']), ({'type': 6}, 5))

    def test_the_pressed_message_is_edited_with_the_presss_token_and_keeps_its_text(self):
        seen, opener = self.capture(b'{"id": "1000"}')
        edit_original('424242', 'press-token.1', [('pet-1.gif', b'GIF89a')], components(FIRST, 1, 3), opener=opener)
        self.assertEqual((seen['method'], seen['url']),
                         ('PATCH', 'https://discord.com/api/v10/webhooks/424242/press-token.1/messages/@original'))
        self.assertNotIn('Authorization', seen['headers'])
        payload, files = self.parts(seen)
        self.assertEqual(payload, {'components': components(FIRST, 1, 3),
                                   'attachments': [{'id': 0, 'filename': 'pet-1.gif'}]})
        self.assertIn(b'name="files[0]"; filename="pet-1.gif"', files[0])

    def test_a_channel_message_can_get_buttons_new_files_or_lose_its_buttons(self):
        seen, opener = self.capture(b'{"id": "42"}')
        post_message('secret-token', '1', 'x', [('pet.png', b'\x89PNG')], 'n', components=components(FIRST, 0, 2),
                     opener=opener)
        self.assertEqual(self.parts(seen)[0]['components'], components(FIRST, 0, 2))
        edit_message('secret-token', '1', '42', 'x', components=[], files=[('pet.png', b'\x89PNG')], opener=opener)
        payload, files = self.parts(seen)
        self.assertEqual((payload['components'], payload['attachments'], len(files)),
                         ([], [{'id': 0, 'filename': 'pet.png'}], 1))
        edit_message('secret-token', '1', '42', 'x', components=[], opener=opener)
        self.assertEqual(json.loads(seen['body']), {'content': 'x', 'allowed_mentions': {'parse': []}, 'components': []})
        self.assertEqual(seen['headers']['Authorization'], 'Bot secret-token')

    def test_the_gateways_address_and_the_sessions_left_are_read(self):
        seen, opener = self.capture(b'{"url": "wss://gateway.discord.gg", "shards": 1, "session_start_limit": '
                                    b'{"total": 1000, "remaining": 997, "reset_after": 14400000, "max_concurrency": 1}}')
        self.assertEqual(gateway_bot('secret-token', opener=opener), ('wss://gateway.discord.gg', 997, 14400.0))
        self.assertEqual((seen['method'], seen['url'], seen['headers']['Authorization']),
                         ('GET', 'https://discord.com/api/v10/gateway/bot', 'Bot secret-token'))
        for body in (b'{}', b'[]', b'', b'{"url": "wss://gateway.discord.gg", "session_start_limit": {"remaining": "9"}}'):
            with self.subTest(body=body), self.assertRaises(DiscordError):
                gateway_bot('secret-token', opener=self.capture(body)[1])


if __name__ == '__main__':
    unittest.main()
