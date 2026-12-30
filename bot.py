"""LootLynk deal bot: reads public deal channels, makes YOUR affiliate links, posts to YOUR channel.

Settings come from environment variables (GitHub: Settings > Secrets and variables > Actions).
Secrets:   TELEGRAM_BOT_TOKEN, EARNKARO_TOKEN, AMAZON_TAG (optional; Amazon deals are skipped without it)
Variables: SOURCES, TARGET, MAX_POSTS (all optional)
With no TELEGRAM_BOT_TOKEN it only prints what it would post.
"""
import html, json, os, re, sys, time
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlsplit, urlunsplit

import requests
from bs4 import BeautifulSoup

env = lambda k, d="": (os.environ.get(k) or d).strip()
SOURCES = [s.strip().lstrip("@") for s in env("SOURCES", "onlinebiglootdeals,pfnrls").split(",") if s.strip()]
TARGET = env("TARGET", "@LootLynkIndia")
MAX_POSTS = int(env("MAX_POSTS", "4"))
BOT_TOKEN, EK_TOKEN, AMAZON_TAG = env("TELEGRAM_BOT_TOKEN"), env("EARNKARO_TOKEN"), env("AMAZON_TAG")
STATE = Path(__file__).with_name("state.json")

SHORT = {"amzn.to", "amzn.in", "fktr.in", "fkrt.cc", "fkrt.it", "fkrt.co", "fkrt.to", "myntr.it", "myntr.in", "ajiio.in", "bitli.in", "bitlli.in"}
STORES = {"flipkart.com": "Flipkart", "myntra.com": "Myntra", "ajio.com": "AJIO", "amazon.in": "Amazon"}
BLOCK = re.compile(r"credit card|debit card|\bcc\b|\bapply (now|here)\b|\bloan\b|\brefer\b|referral|demat|trading|betting|casino|\bover\b|expired|out of stock", re.I)
URL = re.compile(r"https?://[^\s<>\"]+")
DROP = re.compile(r"^(aff|utm_|tag$|cmpid|linkcode|linkid|ref|ascsubtag|camp|creative|sms_|smid)", re.I)


class SetupError(Exception):
    """A wrong token or permission: stop and show it."""


def store_of(url):
    host = (urlsplit(url).hostname or "").lower()
    return next((n for d, n in STORES.items() if host == d or host.endswith("." + d)), None)


def expand(url, get=requests.get):
    """Follow known short links only, and stop on reaching a store (its page is never opened)."""
    for _ in range(6):
        if store_of(url):
            return url
        if (urlsplit(url).hostname or "").lower() not in SHORT:
            return None
        r = get(url, allow_redirects=False, timeout=20, headers={"User-Agent": "Mozilla/5.0"})
        if not r.headers.get("Location"):
            return None
        url = urljoin(url, r.headers["Location"])
    return None


def clean(url):
    p = urlsplit(url)
    q = [(k, v) for k, v in parse_qsl(p.query) if not DROP.match(k)]
    host = (p.hostname or "").replace("dl.flipkart.com", "www.flipkart.com")
    path = p.path[3:] if p.hostname == "dl.flipkart.com" and p.path.startswith("/dl/") else p.path
    return urlunsplit(("https", host, path, urlencode(q), ""))


def my_link(url, post=requests.post):
    if store_of(url) == "Amazon":
        m = re.search(r"/(?:dp|gp/product|gp/aw/d)/([A-Z0-9]{10})", url)
        return f"https://www.amazon.in/dp/{m[1]}?tag={AMAZON_TAG}" if m and AMAZON_TAG else None
    if not EK_TOKEN:
        return None
    r = post("https://ekaro-api.affiliaters.in/api/converter/public", timeout=30,
             headers={"Authorization": f"Bearer {EK_TOKEN}"}, json={"deal": url, "convert_option": "convert_only"})
    if r.status_code in (401, 403):
        raise SetupError("EarnKaro rejected EARNKARO_TOKEN. Copy a fresh token from your EarnKaro account.")
    r.raise_for_status()
    body = r.json()
    if not body.get("success"):
        return None
    m = URL.search(str(body.get("data", "")))
    # An unchanged link would earn nothing, so it is not posted.
    return m[0] if m and m[0].rstrip("/") != url.rstrip("/") else None


def title_from(url):
    parts = [unquote(x) for x in urlsplit(url).path.split("/") if x]
    for mark in ("p", "dp"):
        if mark in parts and parts.index(mark) > 0:
            words = parts[parts.index(mark) - 1].replace("-", " ").strip()
            return words.title()[:110] if len(words) > 5 else ""
    return ""


def facts(text):
    num = r"(?:₹|rs\.?|inr)?\s*([\d,]*\d)"
    price = re.search(r"(?:sale price|deal price|price)\s*[:\-@]*\s*" + num, text, re.I) or re.search(r"@\s*" + num, text) or re.search(r"₹\s*([\d,]*\d)", text)
    mrp = re.search(r"\bmrp\s*[:\-@]*\s*" + num, text, re.I)
    pct = re.search(r"(up\s?to\s*)?(\d{1,2})\s*%\s*off", text, re.I)
    return (price and price[1], mrp and mrp[1], pct and (("Up to " if pct[1] else "") + pct[2] + "% off"))


def items(text):
    """Split a post into (surrounding text, link) pairs."""
    found = list(URL.finditer(text))
    if len(found) == 1:
        return [(URL.sub("", text), found[0][0])]
    out, start = [], 0
    for m in found:
        out.append((text[start:m.start()], m[0])); start = m.end()
    return out


def compose(text, store_url, link):
    store = store_of(store_url)
    price, mrp, pct = facts(text)
    out = ["🛍 <b>" + html.escape(title_from(store_url) or f"{store} deal") + "</b>"]
    if price:
        out.append(f"💰 Price: ₹{price}" + (f" (MRP ₹{mrp})" if mrp else ""))
    if pct:
        out.append(f"🏷 {pct}")
    out += ["", f"👉 <a href=\"{html.escape(link)}\">Buy on {store}</a>", "", "<i>#ad Affiliate link. Prices can change, so check before you buy.</i>"]
    return "\n".join(out)


def parse(page):
    posts = []
    for m in BeautifulSoup(page, "html.parser").select(".tgme_widget_message[data-post]"):
        body = m.select(".js-message_text")
        if not body:
            continue
        for br in body[-1].find_all("br"):
            br.replace_with("\n")
        posts.append((int(m["data-post"].split("/")[-1]), body[-1].get_text()))
    return sorted(posts)


def send(text):
    if not BOT_TOKEN:
        print("--- TEST MODE, not posted ---\n" + text); return
    for _ in range(2):
        r = requests.post(f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage", timeout=30,
                          json={"chat_id": TARGET, "text": text, "parse_mode": "HTML"})
        if r.ok:
            return
        if r.status_code != 429:
            break
        time.sleep(min(r.json().get("parameters", {}).get("retry_after", 5), 60))
    raise SetupError(f"Telegram refused the post: {r.json().get('description')}. Check the bot token and that the bot is an admin of {TARGET}.")


def run():
    state = json.loads(STATE.read_text()) if STATE.exists() else {"last": {}, "seen": []}
    sent = 0
    try:
        for src in SOURCES:
            try:
                r = requests.get(f"https://t.me/s/{src}", timeout=30, headers={"User-Agent": "Mozilla/5.0"})
                r.raise_for_status()
                posts = parse(r.text)
            except requests.RequestException as e:
                print(f"{src}: could not read ({type(e).__name__})"); continue
            if not posts:
                print(f"{src}: no public posts found"); continue
            # First run: start from the newest 3 posts instead of the whole page.
            last = state["last"].get(src, posts[-4][0] if len(posts) > 3 else 0)
            for pid, text in posts:
                if pid <= last:
                    continue
                if sent >= MAX_POSTS:
                    break
                if not BLOCK.search(text):
                    for chunk, raw in items(text):
                        if sent >= MAX_POSTS:
                            break
                        try:
                            full = expand(raw)
                            url = clean(full) if full else None
                            if not url or url in state["seen"]:
                                continue
                            link = my_link(url)
                        except (requests.RequestException, ValueError) as e:
                            print(f"{src}/{pid}: skipped a link ({type(e).__name__})"); continue
                        if not link:
                            print(f"{src}/{pid}: skipped, no affiliate link for {store_of(url)}"); continue
                        send(compose(chunk, url, link))
                        sent += 1
                        state["seen"] = (state["seen"] + [url])[-500:]
                        time.sleep(3 if BOT_TOKEN else 0)
                state["last"][src] = pid
    finally:
        if BOT_TOKEN:
            STATE.write_text(json.dumps(state, indent=1))
    print(f"Done: {sent} deal(s)")


if __name__ == "__main__":
    try:
        run()
    except SetupError as e:
        sys.exit(f"SETUP PROBLEM: {e}")
    except requests.RequestException as e:
        # Never print the exception text: it can contain the bot token.
        sys.exit(f"Network problem: {type(e).__name__}")
