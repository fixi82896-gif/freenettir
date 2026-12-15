"""Tests for independent variable-sized Telegram posts. Never use live API."""
import html
import json
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

import main
from post_format import pack_self_contained_posts, visible_length, CAPTION_BUDGET, MESSAGE_BUDGET


def make_record(i, size=50, ping=None):
    raw = f"vless://host.example:443?serial={i}&tag=<test>&id=" + "X" * size
    return {"serial": i, "label": "اول", "config": raw, "ping": ping,
            "original_config": raw, "original_item": (raw, ping)}


def ok_reply(ok=True):
    r = Mock(status_code=200 if ok else 400)
    r.json.return_value = {"ok": ok, "result": {"message_id": 101},
                           "description": "error" if not ok else ""}
    return r


class SmartPostPackingTests(unittest.TestCase):
    def test_short_configs_stay_in_groups_of_three(self):
        records = [make_record(i, 30) for i in range(8)]
        batches = pack_self_contained_posts(records)
        self.assertEqual([len(x["records"]) for x in batches], [3, 3, 2])
        self.assertTrue(all(b["kind"] == "photo" for b in batches))
        self.assertTrue(all(b["parts"] == [] for b in batches))
        self.assertEqual([r["serial"] for b in batches for r in b["records"]], list(range(8)))

    def test_medium_configs_split_into_two_and_one(self):
        records = [make_record(i, 370) for i in range(3)]
        batches = pack_self_contained_posts(records)
        self.assertEqual([len(b["records"]) for b in batches], [2, 1])
        self.assertTrue(all(b["kind"] == "photo" for b in batches))
        self.assertEqual([b["records"][0]["label"] for b in batches], ["اول", "اول"])
        self.assertIn("سرور دوم", batches[0]["anchor_text"])
        self.assertNotIn("سرور دوم", batches[1]["anchor_text"])

    def test_single_too_large_for_photo_is_own_text_post_with_buttons(self):
        records = [make_record(1, 1500), make_record(2, 60), make_record(3, 60)]
        batches = pack_self_contained_posts(records)
        self.assertEqual([p["kind"] for p in batches], ["message", "photo"])
        self.assertEqual([len(p["records"]) for p in batches], [1, 2])
        self.assertLessEqual(visible_length(batches[0]["anchor_text"]), MESSAGE_BUDGET)

    def test_giant_config_is_its_own_document_post(self):
        record = make_record(900, 6000)
        batches = pack_self_contained_posts([record])
        self.assertEqual(len(batches), 1)
        self.assertEqual(batches[0]["kind"], "document")
        self.assertEqual(batches[0]["content"], record["config"])
        self.assertEqual(batches[0]["filename"], "freenettir-900.txt")

    def test_never_truncate_or_repeat_any_config(self):
        sizes = [40, 100, 440, 900, 20, 2000, 5500, 160, 330, 70]
        records = [make_record(i+100, size, ping="<5&ms>") for i, size in enumerate(sizes)]
        batches = pack_self_contained_posts(records)
        flattened = [r for b in batches for r in b["records"]]
        self.assertEqual([r["serial"] for r in flattened], [r["serial"] for r in records])
        self.assertEqual([r["config"] for r in flattened], [r["config"] for r in records])
        for plan in batches:
            self.assertEqual(plan["parts"], [])
            self.assertLessEqual(len(plan["records"]), 3)
            if plan["kind"] == "document":
                self.assertEqual(plan["content"], plan["records"][0]["config"])
                self.assertLessEqual(visible_length(plan["anchor_text"]), CAPTION_BUDGET)
            else:
                cap = CAPTION_BUDGET if plan["kind"] == "photo" else MESSAGE_BUDGET
                self.assertLessEqual(visible_length(plan["anchor_text"]), cap)
                for record in plan["records"]:
                    self.assertIn(html.escape(record["config"], quote=False), plan["anchor_text"])

    def test_no_photo_uses_text_limit_without_replies(self):
        records = [make_record(i, 1500) for i in range(3)]
        batches = pack_self_contained_posts(records, has_photo=False)
        self.assertTrue(all(batch["kind"] == "message" for batch in batches))
        self.assertTrue(all(batch["parts"] == [] for batch in batches))
        self.assertTrue(all(visible_length(x["anchor_text"]) <= MESSAGE_BUDGET for x in batches))

    def test_emoji_and_html_overhead_are_counted(self):
        records = [make_record(i, 340, ping="🚀 <12ms>") for i in range(6)]
        batches = pack_self_contained_posts(records)
        self.assertEqual(sum(len(x["records"]) for x in batches), 6)
        for plan in batches:
            self.assertNotIn("<12ms>", plan["anchor_text"])
            self.assertIn("&lt;12ms&gt;", plan["anchor_text"])

    def test_invalid_max_count_rejected(self):
        for count in (0, 4, -1):
            with self.subTest(count=count):
                with self.assertRaises(ValueError):
                    pack_self_contained_posts([make_record(1)], max_per_post=count)


class IndependentDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.image = os.path.join(self.temp.name, "photo.jpg")
        with open(self.image, "wb") as fh:
            fh.write(b"\xff\xd8\xff\xd9")
        self.token = patch.object(main, "TOKEN", "dummy")
        self.token.start()
        self.buttons = {"inline_keyboard": [
            [{"text": "🚀 اتصال", "url": "https://t.me/proxy?server=host&port=443&secret=a"}],
            [{"text": "🏛️ حمایت", "url": "https://t.me/freenettir"}],
        ]}

    def tearDown(self):
        self.token.stop()
        self.temp.cleanup()

    def test_one_photo_one_request_with_proxy_and_ad_buttons(self):
        plan = pack_self_contained_posts([make_record(1), make_record(2)])[0]
        with patch.object(main, "send_telegram_with_retry", return_value=ok_reply()) as send:
            result = main.send_independent_post("@fake", plan, self.image, self.buttons, 1)
        self.assertTrue(result)
        send.assert_called_once()
        self.assertTrue(send.call_args.args[0].endswith("/sendPhoto"))
        self.assertEqual(json.loads(send.call_args.kwargs["data"]["reply_markup"]), self.buttons)
        self.assertNotIn("reply_parameters", send.call_args.kwargs["data"])

    def test_long_config_uses_exactly_one_standalone_message(self):
        plan = pack_self_contained_posts([make_record(3, 1600)])[0]
        with patch.object(main, "send_telegram_with_retry", return_value=ok_reply()) as send:
            result = main.send_independent_post("@fake", plan, self.image, self.buttons, 1)
        self.assertTrue(result)
        send.assert_called_once()
        self.assertTrue(send.call_args.args[0].endswith("/sendMessage"))
        self.assertIn("reply_markup", send.call_args.kwargs["data"])
        self.assertNotIn("reply_parameters", send.call_args.kwargs["data"])

    def test_giant_document_one_request_and_exact_bytes(self):
        record = make_record(8, 6000)
        plan = pack_self_contained_posts([record])[0]
        sent_bytes = []
        def sender(url, data=None, files=None):
            sent_bytes.append(files["document"][1].read())
            self.assertIn("reply_markup", data)
            self.assertNotIn("reply_parameters", data)
            return ok_reply()
        with patch.object(main, "send_telegram_with_retry", side_effect=sender):
            self.assertTrue(main.send_independent_post("@fake", plan, self.image, self.buttons, 1))
        self.assertEqual(sent_bytes, [record["config"].encode("utf-8")])

    def test_rejected_post_returns_false(self):
        plan = pack_self_contained_posts([make_record(9)])[0]
        with patch.object(main, "send_telegram_with_retry", return_value=ok_reply(False)) as send:
            result = main.send_independent_post("@fake", plan, self.image, self.buttons, 1)
        self.assertFalse(result)
        send.assert_called_once()


class CycleDistributionTests(unittest.TestCase):
    def test_main_schedules_actual_variable_post_count_and_requeues_failed(self):
        records = [(f"vless://host{i}.example:443?id=" + "X" * (370 if i < 10 else 40), None)
                   for i in range(30)]
        proxies = [
            "https://t.me/proxy?server=host1.example&port=443&secret=dd0123456789abcdef0123456789abcdef",
            "https://t.me/proxy?server=host2.example&port=443&secret=dd0123456789abcdef0123456789abcdef",
        ]
        history = {"last_serial": 0, "sent_hashes": [], "sent_ip_ports": [], "sent_proxies_hashes": [],
                   "leftover_configs": [], "leftover_proxies": [], "proxy_rotation_offset": 0}
        sent = []
        def deliver(channel, plan, logo, buttons, part_number):
            sent.append(plan)
            return part_number != 1
        patchers = [
            patch.object(main, "TOKEN", "dummy"),
            patch.object(main, "CHANNELS", ["@fake"]),
            patch.object(main, "load_history", return_value=history),
            patch.object(main, "save_history"),
            patch.object(main, "send_admin_keyboard"),
            patch.object(main, "process_admin_updates"),
            patch.object(main, "collect_configs", return_value=records),
            patch.object(main, "collect_proxies", return_value=proxies),
            patch.object(main, "verified_buttons_for_post", side_effect=lambda preferred, pool, checked: preferred),
            patch.object(main, "get_country_info", return_value=("Germany", "🇩🇪")),
            patch.object(main, "smart_sleep"),
            patch.object(main, "send_independent_post", side_effect=deliver),
            patch.object(main, "send_telegram_with_retry", return_value=ok_reply()),
        ]
        for p in patchers: p.start()
        try:
            main.main()
        finally:
            for p in reversed(patchers): p.stop()
        self.assertGreater(len(sent), 10)
        self.assertTrue(all(1 <= len(plan["records"]) <= 3 for plan in sent))
        self.assertTrue(all(plan["parts"] == [] for plan in sent))
        self.assertEqual([rec["serial"] for plan in sent for rec in plan["records"]], list(range(1, 31)))
        self.assertEqual(history["last_cycle_summary"]["planned_posts"], len(sent))
        self.assertEqual(history["last_cycle_summary"]["confirmed_posts"], len(sent)-1)
        self.assertEqual(history["last_cycle_summary"]["failed_posts"], 1)
        self.assertEqual(len(history["leftover_configs"]), len(sent[0]["records"]))
        failed = {main.get_md5(x["original_config"]) for x in sent[0]["records"]}
        self.assertFalse(failed.intersection(history["sent_hashes"]))


if __name__ == "__main__":
    unittest.main()
