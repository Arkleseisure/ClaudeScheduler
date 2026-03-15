"""
Daily reading digest system.
Fetches recent high-quality posts from LessWrong and Alignment Forum,
formats a morning reading list, and sends it via Telegram.
"""

import json
import requests
from datetime import datetime, timedelta, timezone
from pathlib import Path

GRAPHQL_ENDPOINT = "https://www.lesswrong.com/graphql"
CONFIG_FILE = Path(__file__).parent / "digest_config.json"
STATE_FILE = Path(__file__).parent / ".digest_state.json"
BACKLOG_FILE = Path(__file__).parent / "reading_backlog.json"

# Tags/authors that map to Sean's interests
INTEREST_TAGS = [
    "AI", "AI Alignment", "Alignment", "Interpretability",
    "Mechanistic Interpretability", "Agent Foundations",
    "Instrumental Convergence", "AI Governance", "AI Strategy",
    "Forecasting", "Prediction Markets",
    "Effective Altruism", "Rationality",
    "Simulator Theory", "Simulacra",
]

PRIORITY_AUTHORS = [
    "Zvi",  # Zvi Mowshowitz
    "daniel_kokotajlo",  # AI2027 team
    "aogara",  # AI2027 team
    "Scott Alexander",
    "Eliezer Yudkowsky",
    "Paul Christiano",
    "John Wentworth",
    "Neel Nanda",  # Interp
]


def _gql_request(query, variables=None):
    """Make a GraphQL request to LessWrong."""
    payload = {"query": query}
    if variables:
        payload["variables"] = variables
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "DailyDigest/1.0"
    }
    resp = requests.post(GRAPHQL_ENDPOINT, json=payload, headers=headers)
    resp.raise_for_status()
    return resp.json()


def fetch_recent_posts(days=2, min_karma=30):
    """Fetch recent posts above a karma threshold."""
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()

    query = """
    query GetRecentPosts($limit: Int!, $after: Date) {
      posts(input: {
        terms: {
          view: "new"
          limit: $limit
          after: $after
        }
      }) {
        results {
          _id
          title
          slug
          author
          postedAt
          baseScore
          commentCount
          wordCount
          readTimeMinutes
          url
          pageUrl
          af
          tags { name }
          user { displayName username }
        }
      }
    }
    """
    result = _gql_request(query, {"limit": 100, "after": since})
    posts = result.get("data", {}).get("posts", {}).get("results", [])

    # Filter by karma
    posts = [p for p in posts if (p.get("baseScore") or 0) >= min_karma]

    return posts


def fetch_alignment_forum_posts(days=3, min_karma=10):
    """Fetch recent Alignment Forum posts."""
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()

    query = """
    query GetAFPosts($limit: Int!, $after: Date) {
      posts(input: {
        terms: {
          view: "new"
          limit: $limit
          after: $after
          af: true
        }
      }) {
        results {
          _id
          title
          slug
          author
          postedAt
          baseScore
          afBaseScore
          commentCount
          wordCount
          readTimeMinutes
          url
          pageUrl
          af
          tags { name }
          user { displayName username }
        }
      }
    }
    """
    result = _gql_request(query, {"limit": 50, "after": since})
    posts = result.get("data", {}).get("posts", {}).get("results", [])

    posts = [p for p in posts if (p.get("baseScore") or 0) >= min_karma]

    return posts


def score_post(post):
    """Score a post based on Sean's interests. Higher = more relevant."""
    score = 0
    karma = post.get("baseScore", 0) or 0

    # Base karma score (log scale)
    score += min(karma / 20, 10)

    # Bonus for high karma (>=100 is must-read tier)
    if karma >= 100:
        score += 15
    elif karma >= 50:
        score += 5

    # Tag matching
    post_tags = [t.get("name", "") for t in (post.get("tags") or [])]
    for tag in post_tags:
        for interest in INTEREST_TAGS:
            if interest.lower() in tag.lower():
                score += 3
                break

    # Priority author bonus
    author_name = post.get("author", "")
    username = (post.get("user") or {}).get("username", "")
    display_name = (post.get("user") or {}).get("displayName", "")
    for priority_author in PRIORITY_AUTHORS:
        if (priority_author.lower() in (author_name or "").lower() or
            priority_author.lower() in (username or "").lower() or
            priority_author.lower() in (display_name or "").lower()):
            score += 10
            break

    # AF posts get a boost
    if post.get("af"):
        score += 5

    # Curated/frontpage boost
    if post.get("curatedDate"):
        score += 8

    return score


def _load_state():
    """Load digest state (seen post IDs, feedback history)."""
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {"seen_ids": [], "feedback": [], "rolled_forward": []}


def _save_state(state):
    STATE_FILE.write_text(json.dumps(state, indent=2))


def _load_backlog():
    """Load reading backlog."""
    if BACKLOG_FILE.exists():
        return json.loads(BACKLOG_FILE.read_text())
    return {"items": []}


def _save_backlog(backlog):
    BACKLOG_FILE.write_text(json.dumps(backlog, indent=2))


def _get_reading_budget_mins():
    """Check today's calendar and estimate available reading time.

    Default reading slot is 10:30-12:30 (120 mins). Meetings during
    that window reduce the budget. On very busy days (>4 meetings total),
    reduce recommendations further.
    """
    try:
        from google_calendar import authenticate as gc_auth, list_events
        service = gc_auth()
        today = datetime.now().replace(hour=0, minute=0, second=0)
        tomorrow = today + timedelta(days=1)
        events = list_events(service, today, tomorrow, max_results=30)

        reading_start = today.replace(hour=10, minute=30)
        reading_end = today.replace(hour=12, minute=30)
        blocked_mins = 0
        total_meetings = 0

        for e in events:
            start_str = e["start"].get("dateTime", "")
            end_str = e["end"].get("dateTime", "")
            if not start_str or not end_str:
                continue

            e_start = datetime.fromisoformat(start_str.replace("Z", "+00:00")).replace(tzinfo=None)
            e_end = datetime.fromisoformat(end_str.replace("Z", "+00:00")).replace(tzinfo=None)

            # Skip the reading block itself and other template blocks
            transparency = e.get("transparency", "opaque")
            if transparency != "opaque":
                continue  # Free/transparent events don't block reading time

            total_meetings += 1

            # Check overlap with reading window
            overlap_start = max(e_start, reading_start)
            overlap_end = min(e_end, reading_end)
            if overlap_start < overlap_end:
                blocked_mins += (overlap_end - overlap_start).total_seconds() / 60

        budget = max(0, 120 - blocked_mins)

        # Very busy day (4+ real meetings): halve remaining budget
        if total_meetings >= 4:
            budget = budget * 0.5

        return int(budget), total_meetings
    except Exception:
        return 120, 0  # Default: full reading window


def generate_digest():
    """Generate the daily reading digest."""
    state = _load_state()
    seen_ids = set(state.get("seen_ids", []))
    rolled_forward = state.get("rolled_forward", [])

    # Check schedule for reading budget
    budget_mins, n_meetings = _get_reading_budget_mins()

    # Fetch fresh posts
    lw_posts = fetch_recent_posts(days=2, min_karma=30)
    af_posts = fetch_alignment_forum_posts(days=3, min_karma=10)

    # Merge and deduplicate
    all_posts = {}
    for post in lw_posts + af_posts:
        pid = post.get("_id")
        if pid and pid not in seen_ids:
            all_posts[pid] = post

    # Score and sort
    scored = [(score_post(p), p) for p in all_posts.values()]
    scored.sort(key=lambda x: x[0], reverse=True)

    # Categorise with reading time budget
    must_read = []
    recommended = []
    skimmable = []
    total_read_time = 0

    for score, post in scored:
        karma = post.get("baseScore", 0) or 0
        read_time = _adjusted_read_time(post)

        if karma >= 100 or score >= 20:
            must_read.append(post)
            total_read_time += read_time
        elif total_read_time + read_time <= budget_mins and len(recommended) < 5:
            recommended.append(post)
            total_read_time += read_time
        elif score >= 8 and len(skimmable) < 5:
            # Relevant but didn't fit in budget — list so Sean knows they exist
            skimmable.append(post)

    # Get backlog items (only if we have time left)
    backlog = _load_backlog()
    backlog_count = 2 if total_read_time < budget_mins * 0.7 else 0
    backlog_items = backlog.get("items", [])[:backlog_count]

    # Format digest
    digest = _format_digest(must_read, recommended, rolled_forward, backlog_items,
                            budget_mins, total_read_time, skimmable)

    # Update state — only mark shown posts as seen (so unseen posts can appear tomorrow)
    shown_posts = must_read + recommended + (skimmable or [])
    new_seen = [p.get("_id") for p in shown_posts if p.get("_id")]
    state["seen_ids"] = list(seen_ids | set(new_seen))
    # Keep only last 500 seen IDs to prevent file bloat
    state["seen_ids"] = state["seen_ids"][-500:]
    state["rolled_forward"] = []
    _save_state(state)

    return digest, must_read + recommended


def _format_digest(must_read, recommended, rolled_forward, backlog_items,
                    budget_mins=120, total_read_time=0, skimmable=None):
    """Format the digest as a Telegram-friendly message."""
    lines = []
    lines.append(f"📖 *Daily Reading Digest* — {datetime.now().strftime('%A %d %B')}")
    lines.append(f"⏱ Reading budget: ~{budget_mins} min | Selected: ~{total_read_time} min")
    lines.append("")

    if rolled_forward:
        lines.append("🔄 *Rolled forward from yesterday:*")
        for item in rolled_forward:
            title = item.get("title", "Untitled")
            url = _post_url(item)
            lines.append(f"  • [{title}]({url})")
        lines.append("")

    if must_read:
        lines.append("🔥 *Must-read* (≥100 karma or highly relevant):")
        for post in must_read:
            title = post.get("title", "Untitled")
            author = (post.get("user") or {}).get("displayName", post.get("author", "?"))
            karma = post.get("baseScore", 0)
            read_time = _adjusted_read_time(post)
            url = _post_url(post)
            lines.append(f"  • [{title}]({url})")
            lines.append(f"    by {author} | {karma}↑ | ~{read_time} min")
        lines.append("")

    if recommended:
        lines.append("📌 *Recommended:*")
        for post in recommended:
            title = post.get("title", "Untitled")
            author = (post.get("user") or {}).get("displayName", post.get("author", "?"))
            karma = post.get("baseScore", 0)
            read_time = _adjusted_read_time(post)
            url = _post_url(post)
            lines.append(f"  • [{title}]({url})")
            lines.append(f"    by {author} | {karma}↑ | ~{read_time} min")
        lines.append("")

    if skimmable:
        lines.append("👀 *Skimmable* (relevant but didn't fit budget — ask me to summarise):")
        for post in skimmable:
            title = post.get("title", "Untitled")
            author = (post.get("user") or {}).get("displayName", post.get("author", "?"))
            karma = post.get("baseScore", 0)
            read_time = _adjusted_read_time(post)
            url = _post_url(post)
            lines.append(f"  • [{title}]({url})")
            lines.append(f"    by {author} | {karma}↑ | ~{read_time} min")
        lines.append("")

    if backlog_items:
        lines.append("📚 *From your backlog:*")
        for item in backlog_items:
            title = item.get("title", "Untitled")
            url = item.get("url", "")
            lines.append(f"  • [{title}]({url})")
        lines.append("")

    if not must_read and not recommended and not rolled_forward:
        lines.append("_Quiet day — nothing new above threshold. Backlog time!_")

    lines.append("Reply with your thoughts, or say 'skip [title]' to roll forward.")

    return "\n".join(lines)


TECHNICAL_TAGS = [
    "AI Alignment", "Alignment", "Interpretability",
    "Mechanistic Interpretability", "Agent Foundations",
    "Decision Theory", "Game Theory", "Mathematics",
    "Instrumental Convergence", "Formal Verification",
]


def _adjusted_read_time(post):
    """LessWrong read times are optimistic. Adjust: 1.5x normal, 2x technical."""
    raw = post.get("readTimeMinutes") or 5
    post_tags = [t.get("name", "") for t in (post.get("tags") or [])]
    is_technical = any(
        tag.lower() in t.lower()
        for t in post_tags
        for tag in TECHNICAL_TAGS
    )
    multiplier = 2.0 if is_technical else 1.5
    return int(raw * multiplier)


def _post_url(post):
    """Get the URL for a post."""
    if post.get("pageUrl"):
        return post["pageUrl"]
    slug = post.get("slug", "")
    pid = post.get("_id", "")
    return f"https://www.lesswrong.com/posts/{pid}/{slug}"


# ========== Telegram Integration ==========

def load_telegram_config():
    """Load Telegram bot token and chat ID."""
    if CONFIG_FILE.exists():
        config = json.loads(CONFIG_FILE.read_text())
        return config.get("telegram_token"), config.get("telegram_chat_id")
    return None, None


def save_telegram_config(token, chat_id=None):
    """Save Telegram config."""
    config = {}
    if CONFIG_FILE.exists():
        config = json.loads(CONFIG_FILE.read_text())
    config["telegram_token"] = token
    if chat_id:
        config["telegram_chat_id"] = chat_id
    CONFIG_FILE.write_text(json.dumps(config, indent=2))


def send_telegram_message(text, token=None, chat_id=None):
    """Send a message via Telegram bot.

    Kept for backwards compatibility. Prefer importing from tg_send directly.
    """
    try:
        from tg_send import send_message
        send_message(text)
        return True
    except Exception:
        # Fallback to direct send if tg_send not available
        if token is None or chat_id is None:
            t, c = load_telegram_config()
            token = token or t
            chat_id = chat_id or c

        if not token or not chat_id:
            print("Error: Telegram not configured. Run setup first.")
            return None

        url = f"https://api.telegram.org/bot{token}/sendMessage"
        resp = requests.post(url, json={
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "Markdown",
            "disable_web_page_preview": True,
        })
        return resp.json() if resp.status_code == 200 else None


def setup_telegram(token):
    """Set up Telegram bot -- saves token and discovers chat ID."""
    save_telegram_config(token)
    print(f"Token saved.")
    print(f"\nNow send any message to your bot in Telegram.")
    print("Then run: python daily_digest.py discover")


def discover_chat_id(token=None):
    """Discover the chat ID from incoming messages."""
    if token is None:
        token, _ = load_telegram_config()

    updates = get_telegram_updates(token)
    if not updates:
        print("No messages found. Send a message to your bot first!")
        return None

    chat_id = updates[-1]["message"]["chat"]["id"]
    save_telegram_config(token, chat_id)
    print(f"Chat ID discovered: {chat_id}")
    print("Setup complete! You can now send digests.")
    return chat_id


def _claude_session_active():
    """Check if a Claude Code session is actively listening."""
    lock_file = Path(__file__).parent / "tg_session.lock"
    if not lock_file.exists():
        return False
    try:
        lock = json.loads(lock_file.read_text())
        created = datetime.fromisoformat(lock.get("created", "2000-01-01"))
        return (datetime.now() - created).total_seconds() < 900
    except Exception:
        return False


def _write_to_inbox(text):
    """Write a message to the Claude session inbox."""
    inbox_file = Path(__file__).parent / "tg_inbox.json"
    inbox = []
    if inbox_file.exists():
        try:
            inbox = json.loads(inbox_file.read_text())
        except (json.JSONDecodeError, ValueError):
            inbox = []
    inbox.append({
        "text": text,
        "time": datetime.now().strftime("%H:%M:%S"),
        "read": False,
    })
    inbox_file.write_text(json.dumps(inbox, indent=2))


def send_digest():
    """Generate and send the daily digest.

    If Claude is online, sends a curation request to the inbox instead
    of sending the algorithmic digest directly. Claude reviews and curates.
    If Claude is offline, sends the algorithmic version to Telegram.
    """
    import sys as _sys
    _sys.stdout.reconfigure(encoding="utf-8")
    print("Generating digest...")
    digest_text, posts = generate_digest()

    print("\n--- DIGEST PREVIEW ---")
    print(digest_text)
    print("--- END PREVIEW ---\n")

    token, chat_id = load_telegram_config()
    if not token or not chat_id:
        print("Telegram not configured. Preview only.")
        return digest_text

    if _claude_session_active():
        # Claude is online — send curation request to inbox
        print("Claude session active — sending curation request...")
        _write_to_inbox(
            "[DIGEST CURATION REQUEST]\n"
            "The daily digest has been generated. Please review the articles below, "
            "curate based on Sean's current priorities (IC research, AISC, BlueDot), "
            "and send a personalised version via Telegram.\n\n"
            f"{digest_text}"
        )
        print("Curation request sent to inbox.")
    else:
        # Claude is offline — send algorithmic version directly
        print("Claude offline — sending algorithmic digest...")
        result = send_telegram_message(digest_text)
        if result:
            print("Sent!")

    return digest_text


def process_feedback():
    """DEPRECATED: Feedback processing is now handled by tg_router.py.

    Kept as a no-op for backwards compatibility.
    """
    print("Feedback processing has moved to tg_router.py.")


# ========== Backlog Management ==========

def add_to_backlog(title, url, source="manual"):
    """Add an item to the reading backlog."""
    backlog = _load_backlog()
    backlog["items"].append({
        "title": title,
        "url": url,
        "source": source,
        "added": datetime.now().isoformat(),
    })
    _save_backlog(backlog)
    print(f"Added to backlog: {title}")


def list_backlog():
    """Show the current reading backlog."""
    backlog = _load_backlog()
    items = backlog.get("items", [])
    if not items:
        print("Backlog is empty.")
        return
    print(f"\nReading backlog ({len(items)} items):\n")
    for i, item in enumerate(items, 1):
        print(f"  {i}. {item['title']}")
        print(f"     {item['url']}")
    print()


if __name__ == "__main__":
    import sys

    if len(sys.argv) < 2:
        print("Usage:")
        print("  python daily_digest.py setup <telegram_token>")
        print("  python daily_digest.py discover")
        print("  python daily_digest.py send")
        print("  python daily_digest.py preview")
        print("  python daily_digest.py feedback")
        print("  python daily_digest.py backlog")
        print("  python daily_digest.py add-backlog <title> <url>")
        sys.exit(0)

    cmd = sys.argv[1]

    if cmd == "setup" and len(sys.argv) >= 3:
        setup_telegram(sys.argv[2])
    elif cmd == "discover":
        discover_chat_id()
    elif cmd == "send":
        send_digest()
    elif cmd == "preview":
        digest, _ = generate_digest()
        import sys as _sys
        _sys.stdout.reconfigure(encoding="utf-8")
        print(digest)
    elif cmd == "feedback":
        process_feedback()
    elif cmd == "backlog":
        list_backlog()
    elif cmd == "add-backlog" and len(sys.argv) >= 4:
        add_to_backlog(sys.argv[2], sys.argv[3])
    else:
        print(f"Unknown command: {cmd}")
