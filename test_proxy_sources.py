"""Isolated fairness and health diagnostics tests, no network and no Telegram sends."""
import unittest
from unittest.mock import Mock, patch

import main
from proxy_sources import interleave_proxy_sources, source_check_report


def proxy(i):
    return f"https://t.me/proxy?server=host{i}.example.org&port=443&secret=dd0123456789abcdef0123456789abcdef"


class FairSourceSelectionTests(unittest.TestCase):
    def test_round_robin_prevents_late_source_starvation(self):
        groups = [
            ("first", [proxy(i) for i in range(90)]),
            ("second", [proxy(i) for i in range(90, 180)]),
            ("last", [proxy(i) for i in range(180, 270)]),
        ]
        pool, mapping = interleave_proxy_sources(groups, max_items=120)
        self.assertEqual(len(pool), 120)
        self.assertEqual({s: sum(v == s for v in mapping.values()) for s in ("first", "second", "last")},
                         {"first": 40, "second": 40, "last": 40})
        self.assertEqual([mapping[p] for p in pool[:6]], ["first", "second", "last"] * 2)

    def test_source_rotation_changes_priority_with_small_limit(self):
        groups = [("a", [proxy(1)]), ("b", [proxy(2)]), ("c", [proxy(3)])]
        x, omap = interleave_proxy_sources(groups, max_items=1, start_offset=2)
        self.assertEqual(x, [proxy(3)])
        self.assertEqual(omap[x[0]], "c")

    def test_shared_duplicate_is_verified_once_and_attributed_once(self):
        groups = [("a", [proxy(1), proxy(2)]), ("b", [proxy(1), proxy(3)])]
        candidates, origins = interleave_proxy_sources(groups)
        self.assertEqual(len(candidates), 3)
        self.assertEqual(len(origins), 3)
        self.assertIn(proxy(3), candidates)

    def test_reports_never_claim_iran_reachability(self):
        src = [{"source": "a", "http_status": 200, "extracted": 10},
               {"source": "b", "http_status": 404, "extracted": 0}]
        report = source_check_report(src, {proxy(1): "a", proxy(2): "a"},
                                     [proxy(1), proxy(2)], [proxy(1)])
        self.assertEqual(report[0]["verified_runner"], 1)
        self.assertEqual(report[0]["checked_runner"], 2)
        self.assertEqual(report[0]["target_network"], "not_tested")
        self.assertEqual(report[1]["checked_runner"], 0)

    def test_collect_proxies_uses_all_sources_before_verifying(self):
        sources = [f"https://sample{i}.test/list" for i in range(11)]
        histories = {"custom_proxy_sources": sources, "leftover_proxies": [],
                     "recent_proxy_pool": []}
        def fetch_source(url, *args, **kwargs):
            i = sources.index(url)
            links = "\n".join(proxy(i * 16 + k) for k in range(16))
            return Mock(status_code=200, text=links)
        verified_arg = []
        def check(candidates):
            verified_arg.extend(candidates[:120])
            return candidates[:120]
        with patch.object(main.HTTP_SESSION, "get", side_effect=fetch_source), \
             patch.object(main, "record_source_status"), \
             patch.object(main, "verify_mtproto_pool", side_effect=check):
            actual = main.collect_proxies(histories, set())
        self.assertEqual(len(verified_arg), 120)
        self.assertTrue(any("host160." in link for link in verified_arg),
                        "The eleventh source must not be excluded by the 120 cap")
        self.assertEqual(len(actual), 120)
        reports = histories["last_proxy_source_report"]["sources"]
        self.assertEqual(len(reports), 11)
        self.assertTrue(all(x["checked_runner"] >= 10 for x in reports))
        self.assertEqual(histories["last_proxy_source_report"]["target_network"], "not_tested")
        self.assertEqual(histories["custom_proxy_sources"], sources)


if __name__ == "__main__":
    unittest.main()
