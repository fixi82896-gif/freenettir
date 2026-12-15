"""Safe Telegram post formatting. No network calls, source changes, or history mutations.

Telegram's Bot API caps photo captions at 1024 and messages at 4096 characters
after entities are parsed. Keep a conservative margin and never truncate URLs.
"""
import html
from html.parser import HTMLParser

CAPTION_BUDGET = 960
MESSAGE_BUDGET = 3900
FOOTER = "<b>🌐 @freenettir  مخزن اصلی سرورها</b>\n\n🔹 #v2ray #vpn #proxy"


class _DisplayedText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def visible_length(markup):
    """Count UTF-16 units after HTML entity parsing (conservative for emoji)."""
    parser = _DisplayedText()
    parser.feed(markup)
    parser.close()
    return len("".join(parser.parts).encode("utf-16-le")) // 2


def render_server(record):
    label = html.escape(str(record["label"]), quote=False)
    config = html.escape(str(record["config"]), quote=False)
    ping = record.get("ping")
    ping_line = (
        f" (⚡️ پینگ: <code>{html.escape(str(ping), quote=False)}</code>)"
        if ping else ""
    )
    return f"<b>📌 سرور {label} :</b>{ping_line}\n\n<code>{config}</code>"


def compact_header(records):
    first, last = records[0]["serial"], records[-1]["serial"]
    return (
        "🚀 <b>سرورهای جدید Freenettir</b>\n"
        f"📦 تعداد کانفیگ: {len(records)}\n"
        f"🔢 شماره سریال: {first} تا {last}\n"
        "📌 کانفیگ‌های کامل در پیام‌های پاسخ به این پست\n"
        "🌐 @freenettir"
    )


def build_post_plan(records, has_photo=True):
    """Return one safe photo/message body and the complete follow-up messages.

    The output contains intact copyable config links. If a single config exceeds
    the safe text-message capacity, attach it as a TXT file instead of breaking
    the URL across messages.
    """
    if not records:
        raise ValueError("A post must contain at least one config")

    rows = [render_server(record) for record in records]
    full = "\n\n".join(rows) + "\n\n" + FOOTER
    anchor_budget = CAPTION_BUDGET if has_photo else MESSAGE_BUDGET
    if visible_length(full) <= anchor_budget:
        return {"anchor_text": full, "parts": [], "compact": False}

    header = compact_header(records)
    if visible_length(header) > anchor_budget:
        raise ValueError("Short post header is unexpectedly too long")

    parts = []
    current = []

    def flush():
        if current:
            parts.append({"kind": "message", "text": "\n\n".join(current)})
            current.clear()

    for record, row in zip(records, rows):
        if visible_length(row) > MESSAGE_BUDGET:
            flush()
            # A giant config must remain intact, rather than a broken link.
            label = html.escape(str(record["label"]), quote=False)
            parts.append({
                "kind": "document",
                "filename": f"freenettir-{int(record['serial'])}.txt",
                "caption": f"📌 <b>سرور {label}</b> — کانفیگ کامل در فایل",
                "content": str(record["config"]),
            })
            continue
        proposed = "\n\n".join(current + [row])
        if current and visible_length(proposed) > MESSAGE_BUDGET:
            flush()
        current.append(row)

    proposed = "\n\n".join(current + [FOOTER])
    if visible_length(proposed) > MESSAGE_BUDGET:
        flush()
    current.append(FOOTER)
    flush()

    assert all(
        visible_length(part["text"]) <= MESSAGE_BUDGET
        if part["kind"] == "message" else visible_length(part["caption"]) <= CAPTION_BUDGET
        for part in parts
    )
    return {"anchor_text": header, "parts": parts, "compact": True}


def pack_self_contained_posts(records, has_photo=True, max_per_post=3):
    """Make independent posts with 1–3 intact configs instead of caption+replies.

    When a single config cannot fit a photo caption, send it as a separate
    text post (or TXT document when even a message cannot hold it), always
    retaining the post's proxy/ad buttons. Do not truncate links.
    """
    if not 1 <= max_per_post <= 3:
        raise ValueError("Maximum server count per post must be from 1 to 3")

    labels = ("اول", "دوم", "سوم")
    photo_limit = CAPTION_BUDGET if has_photo else MESSAGE_BUDGET
    posts = []
    current = []

    def make_caption(items):
        named = [dict(record, label=labels[index]) for index, record in enumerate(items)]
        caption = "\n\n".join(render_server(record) for record in named)
        caption += "\n\n" + FOOTER
        return caption, named

    def flush():
        if current:
            caption, named = make_caption(current)
            posts.append({
                "kind": "photo" if has_photo else "message",
                "anchor_text": caption,
                "records": named,
                "parts": [],
                "compact": False,
            })
            current.clear()

    for record in records:
        proposed = current + [record]
        # Never render an over-capacity group: its labels exist only up to 3.
        if len(proposed) <= max_per_post:
            caption, named = make_caption(proposed)
            if visible_length(caption) <= photo_limit:
                current.append(record)
                continue

        flush()
        caption, named = make_caption([record])
        if visible_length(caption) <= photo_limit:
            current.append(record)
        elif has_photo and visible_length(caption) <= MESSAGE_BUDGET:
            posts.append({
                "kind": "message",
                "anchor_text": caption,
                "records": named,
                "parts": [],
                "compact": False,
            })
        else:
            # A single unusually long config must remain copyable in full.
            label = html.escape(str(named[0]["label"]), quote=False)
            caption = (
                f"📌 <b>سرور {label}</b> — شماره {int(record['serial'])}\n"
                "📥 کانفیگ کامل در فایل متنی\n🌐 @freenettir"
            )
            posts.append({
                "kind": "document",
                "anchor_text": caption,
                "records": named,
                "filename": f"freenettir-{int(record['serial'])}.txt",
                "content": str(record["config"]),
                "parts": [],
                "compact": False,
            })

    flush()
    for post in posts:
        limit = (CAPTION_BUDGET if post["kind"] in ("photo", "document")
                 else MESSAGE_BUDGET)
        assert visible_length(post["anchor_text"]) <= limit
        assert 1 <= len(post["records"]) <= max_per_post
    return posts
