"""No-network regression coverage for caption overflow and Telegram HTML safety."""
import html
import json
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

import main
from post_format import build_post_plan, visible_length, CAPTION_BUDGET, MESSAGE_BUDGET


def row(serial, size=48, kind="vless", extra="", ping=None):
    value = f"{kind}://example.net:443?security=tls&tag=<edge>&serial={serial}&id=" + ("a" * size) + extra
    return {"serial": serial, "label": "اول", "config": value, "ping": ping}


def response(ok=True, message_id=4321, description=""):
    r = Mock(status_code=200 if ok else 400)
    r.json.return_value = {"ok": ok, "result": {"message_id": message_id},
                           "description": description}
    return r


class PostFormatTests(unittest.TestCase):
    def test_normal_three_configs_stay_in_photo_caption(self):
        records = [row(100), row(101), row(102)]
        plan = build_post_plan(records)
        self.assertFalse(plan["compact"])
        self.assertEqual(plan["parts"], [])
        self.assertLessEqual(visible_length(plan["anchor_text"]), 1024)
        for record in records:
            self.assertIn(html.escape(record["config"], quote=False), plan["anchor_text"])

    def test_oversized_caption_keeps_full_urls_in_replies(self):
        records = [row(110, 340, extra="&bad=<tag>"), row(111, 340), row(112, 340)]
        plan = build_post_plan(records)
        self.assertTrue(plan["compact"])
        self.assertLessEqual(visible_length(plan["anchor_text"]), CAPTION_BUDGET)
        self.assertGreaterEqual(len(plan["parts"]), 1)
        full_markup = "\n".join(p.get("text", "") for p in plan["parts"])
        for record in records:
            self.assertEqual(full_markup.count(html.escape(record["config"], quote=False)), 1)
        self.assertIn("&lt;tag&gt;", full_markup)
        self.assertIn("&amp;bad=", full_markup)

    def test_long_configs_use_multiple_messages_not_broken_urls(self):
        records = [row(120, 2800), row(121, 2800), row(122, 2800)]
        plan = build_post_plan(records)
        texts = [p["text"] for p in plan["parts"] if p["kind"] == "message"]
        self.assertGreaterEqual(len(texts), 3)
        for text in texts:
            self.assertLessEqual(visible_length(text), MESSAGE_BUDGET)
        for record in records:
            count = sum(record["config"] in html.unescape(t) for t in texts)
            self.assertEqual(count, 1, record["serial"])

    def test_extremely_long_single_config_becomes_text_document(self):
        record = row(140, 4500)
        plan = build_post_plan([record])
        docs = [p for p in plan["parts"] if p["kind"] == "document"]
        self.assertEqual(len(docs), 1)
        self.assertEqual(docs[0]["content"], record["config"])
        self.assertEqual(docs[0]["filename"], "freenettir-140.txt")
        self.assertLessEqual(visible_length(docs[0]["caption"]), CAPTION_BUDGET)

    def test_angle_quotes_ampersands_and_ping_escaped_and_restored(self):
        value = 'vless://host?key=<x>&q="quote"&other=1'
        r = {"serial": 12, "label": "اول", "config": value, "ping": "<5&ms>"}
        plan = build_post_plan([r])
        text = plan["anchor_text"]
        self.assertIn("&lt;x&gt;", text)
        self.assertIn("&amp;q=", text)
        self.assertIn("&lt;5&amp;ms&gt;", text)
        self.assertIn(value, html.unescape(text))

    def test_emoji_length_uses_utf16_units(self):
        self.assertEqual(visible_length("<b>🚀</b>"), 2)
        self.assertEqual(visible_length("<code>&lt;&amp;&gt;</code>"), 3)

    def test_text_fallback_also_obeys_4096_limit(self):
        plan = build_post_plan([row(201, 1400), row(202, 1400), row(203, 1400)], has_photo=False)
        self.assertTrue(plan["compact"])
        self.assertLessEqual(visible_length(plan["anchor_text"]), MESSAGE_BUDGET)
        self.assertTrue(plan["parts"])

    def test_empty_batch_is_invalid(self):
        with self.assertRaises(ValueError):
            build_post_plan([])


class TelegramPostDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.image = os.path.join(self.temp.name, "logo.jpg")
        with open(self.image, "wb") as file:
            file.write(b"\xff\xd8\xff\xd9")
        self.keyboard = {"inline_keyboard": [[{"text": "🚀 اتصال به پروکسی", "url": "https://t.me/proxy?server=x&port=1&secret=a"}]]}
        self.tkn = patch.object(main, "TOKEN", "dummy")
        self.tkn.start()

    def tearDown(self):
        self.tkn.stop()
        self.temp.cleanup()

    def test_photo_and_linked_reply_success(self):
        plan = build_post_plan([row(1, 600), row(2, 600), row(3, 600)])
        with patch.object(main, "send_telegram_with_retry", side_effect=[response(), response()]) as sender:
            ok = main.send_formatted_post("@fake", plan, self.image, self.keyboard, 1)
        self.assertTrue(ok)
        self.assertEqual(sender.call_count, 2)
        first = sender.call_args_list[0]
        self.assertTrue(first.args[0].endswith("/sendPhoto"))
        self.assertEqual(json.loads(first.kwargs["data"]["reply_markup"]), self.keyboard)
        self.assertLessEqual(visible_length(first.kwargs["data"]["caption"]), CAPTION_BUDGET)
        second = sender.call_args_list[1]
        self.assertTrue(second.args[0].endswith("/sendMessage"))
        self.assertEqual(json.loads(second.kwargs["data"]["reply_parameters"]), {"message_id": 4321})
        self.assertLessEqual(visible_length(second.kwargs["data"]["text"]), MESSAGE_BUDGET)

    def test_short_caption_only_one_telegram_call(self):
        plan = build_post_plan([row(1, 10), row(2, 10)])
        with patch.object(main, "send_telegram_with_retry", return_value=response()) as sender:
            ok = main.send_formatted_post("@fake", plan, self.image, self.keyboard, 1)
        self.assertTrue(ok)
        sender.assert_called_once()

    def test_photo_sent_followup_failed_does_not_duplicate_photo(self):
        plan = build_post_plan([row(1, 600), row(2, 600), row(3, 600)])
        with patch.object(main, "send_telegram_with_retry", side_effect=[
            response(), response(ok=False, description="Bad Request: can't parse entities"),
        ]) as sender:
            ok = main.send_formatted_post("@fake", plan, self.image, self.keyboard, 1)
        self.assertFalse(ok)
        self.assertEqual(sum(call.args[0].endswith("/sendPhoto") for call in sender.call_args_list), 1)

    def test_no_logo_uses_text_anchor_with_keyboard(self):
        plan = build_post_plan([row(1, 1500), row(2, 1500), row(3, 1500)], has_photo=False)
        with patch.object(main, "send_telegram_with_retry", return_value=response()) as sender:
            ok = main.send_formatted_post("@fake", plan, None, self.keyboard, 1)
        self.assertTrue(ok)
        self.assertTrue(sender.call_args_list[0].args[0].endswith("/sendMessage"))
        self.assertIn("reply_markup", sender.call_args_list[0].kwargs["data"])

    def test_reply_not_supported_falls_back_to_unlinked_complete_text(self):
        plan = build_post_plan([row(1, 600), row(2, 600), row(3, 600)])
        with patch.object(main, "send_telegram_with_retry", side_effect=[
            response(), response(ok=False, description="Bad Request: message to be replied not found"), response()
        ]) as sender:
            ok = main.send_formatted_post("@fake", plan, self.image, self.keyboard, 1)
        self.assertTrue(ok)
        self.assertEqual(sender.call_count, 3)
        self.assertNotIn("reply_parameters", sender.call_args_list[-1].kwargs["data"])

    def test_document_uses_unmodified_config_bytes(self):
        record = row(900, 5000)
        plan = build_post_plan([record])
        calls = []
        def mocked_send(url, data=None, files=None):
            if url.endswith("/sendDocument"):
                calls.append((url, files["document"][1].read()))
            return response()
        with patch.object(main, "send_telegram_with_retry", side_effect=mocked_send):
            ok = main.send_formatted_post("@fake", plan, self.image, self.keyboard, 1)
        self.assertTrue(ok)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1].decode("utf-8"), record["config"])


if __name__ == "__main__":
    unittest.main()
