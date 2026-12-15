"""Fair per-source proxy sampling and local-runner diagnostics.

Does not fetch anything or modify admin source lists. "verified" measures only
MTProto reachability from the executing GitHub runner, not from end-user ISPs.
"""
from collections import deque

from proxy_utils import normalize_proxy_link


def is_mtproto_url(value):
    """Identify normalized MTProto links, as opposed to SOCKS links."""
    return isinstance(value, str) and value.startswith("https://t.me/proxy?")


def interleave_proxy_sources(source_groups, max_items=180, start_offset=0):
    """Sample each source in rounds, deduplicate and preserve URL provenance.

    source_groups: ordered [(source_url, [normalized_proxy_urls]), ...].
    A per-cycle start_offset avoids persistent bias if max_items < source count.
    Returns (unique_urls, {url: source_url}) without testing connectivity.
    """
    if max_items < 0:
        raise ValueError("max_items must be nonnegative")
    groups = [(src, deque(urls)) for src, urls in source_groups]
    if not groups or not max_items:
        return [], {}

    rotation = start_offset % len(groups)
    groups = groups[rotation:] + groups[:rotation]
    ordered, origins, seen = [], {}, set()
    while len(ordered) < max_items and any(queue for _, queue in groups):
        for source, queue in groups:
            while queue:
                normalized = normalize_proxy_link(queue.popleft())
                if normalized and is_mtproto_url(normalized) and normalized not in seen:
                    seen.add(normalized)
                    ordered.append(normalized)
                    origins[normalized] = source
                    break
            if len(ordered) >= max_items:
                break
    return ordered, origins


def source_check_report(source_rows, origins, checked_urls, valid_urls):
    """Associate runner-side check results with their source, without secrets."""
    checked = set(checked_urls)
    valid = set(valid_urls)
    reports = []
    for row in source_rows:
        src = row["source"]
        mine = [url for url, origin in origins.items() if origin == src]
        reports.append({
            "source": src,
            "http_status": row["http_status"],
            "extracted": row["extracted"],
            "offered": len(mine),
            "checked_runner": sum(link in checked for link in mine),
            "verified_runner": sum(link in valid for link in mine),
            "verification_scope": "github_runner_only",
            "target_network": "not_tested",
        })
    return reports
