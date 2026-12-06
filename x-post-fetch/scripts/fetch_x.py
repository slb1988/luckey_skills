#!/usr/bin/env python3
"""Fetch an X/Twitter post (incl. long-form X Articles) via the FxTwitter API and print Markdown.

x.com blocks non-browser clients (HTTP 402/login wall). api.fxtwitter.com returns the full
post as JSON, including X Articles as Draft.js blocks, which this script renders verbatim.

Usage:
  python fetch_x.py <url-or-id> [--parents N] [--no-quote] [--json-out FILE] [-o FILE]

Exit codes: 0 ok, 1 network/parse error, 2 post not found / private / suspended.
Standard library only.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.error
import urllib.request
from typing import Any

API_HOSTS = ("https://api.fxtwitter.com", "https://api.vxtwitter.com")
USER_AGENT = "x-post-fetch/1.0"
URL_RE = re.compile(
    r"(?:https?://)?(?:www\.|mobile\.)?"
    r"(?:x|twitter|fxtwitter|fixupx|vxtwitter|fixvx|nitter\.[\w.]+)\.com/"
    r"(?:(?P<user>[A-Za-z0-9_]{1,15})|i(?:/web)?)/status(?:es)?/(?P<id>\d+)"
)


class FetchError(Exception):
    def __init__(self, message: str, code: int = 1):
        super().__init__(message)
        self.code = code


def parse_target(target: str) -> tuple[str | None, str]:
    target = target.strip()
    if target.isdigit():
        return None, target
    match = URL_RE.search(target)
    if not match:
        raise FetchError(f"not an X/Twitter status URL or numeric id: {target}", 1)
    return match.group("user"), match.group("id")


def _brief(body: str) -> str:
    if body.lstrip().lower().startswith(("<!doctype", "<html")):
        return "HTML page instead of JSON"
    return " ".join(body.split())[:200]


def http_json(url: str) -> dict[str, Any]:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            body = response.read().decode("utf-8", "replace")
            status = response.status
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        try:
            return json.loads(body)
        except ValueError:
            raise FetchError(f"HTTP {exc.code} from {url}: {_brief(body)}", 2 if exc.code == 404 else 1)
    except (urllib.error.URLError, TimeoutError) as exc:
        raise FetchError(f"request failed for {url}: {exc}", 1)
    try:
        return json.loads(body)
    except ValueError:
        # FxTwitter answers unknown/deleted/private ids with HTTP 200 + its HTML landing page.
        raise FetchError(f"HTTP {status} from {url}: {_brief(body)} (post missing/private, or API down)", 2)


def fetch_status(user: str | None, status_id: str) -> tuple[dict[str, Any], str]:
    """Return (tweet, provider). FxTwitter first (has articles); vxTwitter as fallback."""
    errors: list[str] = []
    path = f"{user}/status/{status_id}" if user else f"status/{status_id}"
    try:
        data = http_json(f"{API_HOSTS[0]}/{path}")
        if data.get("code") == 200 and isinstance(data.get("tweet"), dict):
            return data["tweet"], "fxtwitter"
        errors.append(f"fxtwitter code={data.get('code')} message={data.get('message')}")
    except FetchError as exc:
        errors.append(str(exc))
    if user:  # vxTwitter requires a screen name; it has no article support
        try:
            data = http_json(f"{API_HOSTS[1]}/{user}/status/{status_id}")
            if data.get("tweetID") or data.get("text"):
                return _from_vx(data), "vxtwitter"
            errors.append(f"vxtwitter: {str(data)[:200]}")
        except FetchError as exc:
            errors.append(str(exc))
    not_found = any("404" in e or "NOT_FOUND" in e.upper() or "PRIVATE" in e.upper() for e in errors)
    raise FetchError("; ".join(errors), 2 if not_found else 1)


def _from_vx(data: dict[str, Any]) -> dict[str, Any]:
    media = [{"type": m.get("type"), "url": m.get("url")} for m in data.get("media_extended") or []]
    return {
        "url": data.get("tweetURL"),
        "id": data.get("tweetID"),
        "text": data.get("text", ""),
        "created_at": data.get("date"),
        "author": {"name": data.get("user_name"), "screen_name": data.get("user_screen_name")},
        "likes": data.get("likes"),
        "retweets": data.get("retweets"),
        "replies": data.get("replies"),
        "media": {"all": media} if media else None,
        "replying_to_status": data.get("replyingToID"),
        "replying_to": data.get("replyingTo"),
        "_vx_note": "vxTwitter fallback: X Articles and quote tweets are not available",
    }


# ---------------------------------------------------------------- Draft.js → Markdown

INLINE = {"Bold": "**", "BOLD": "**", "Italic": "*", "ITALIC": "*",
          "Strikethrough": "~~", "STRIKETHROUGH": "~~", "Code": "`", "CODE": "`"}


def _utf16_index_map(text: str) -> dict[int, int]:
    """Draft.js offsets are UTF-16 code units; map them to Python str indices."""
    mapping, unit = {}, 0
    for index, char in enumerate(text):
        mapping[unit] = index
        unit += 2 if ord(char) > 0xFFFF else 1
    mapping[unit] = len(text)
    return mapping


def render_inline(block: dict[str, Any], entities: dict[str, dict[str, Any]]) -> str:
    text = block.get("text", "")
    if not text:
        return ""
    umap = _utf16_index_map(text)
    spans: list[tuple[int, int, str, str]] = []  # start, end, open, close
    for rng in block.get("inlineStyleRanges") or []:
        marker = INLINE.get(rng.get("style", ""))
        if marker:
            spans.append((rng["offset"], rng["offset"] + rng["length"], marker, marker))
    for rng in block.get("entityRanges") or []:
        entity = entities.get(str(rng.get("key")))
        if entity and entity.get("type") == "LINK" and entity.get("data", {}).get("url"):
            spans.append((rng["offset"], rng["offset"] + rng["length"], "[", f"]({entity['data']['url']})"))
    opens: dict[int, list[tuple[int, str, str]]] = {}
    closes: dict[int, list[tuple[int, str]]] = {}
    for n, (start, end, op, cl) in enumerate(spans):
        s, e = umap.get(start), umap.get(end)
        if s is None or e is None or s >= e:
            continue
        # Markdown emphasis cannot hug whitespace: shrink the span to its non-space core.
        while s < e and text[s].isspace():
            s += 1
        while e > s and text[e - 1].isspace():
            e -= 1
        # X sometimes ends a LINK range one char short (e.g. "@huggingfac" + "e"); finish the word.
        if op == "[":
            while e < len(text) and (text[e].isalnum() or text[e] == "_") and e > s and text[e - 1].isalnum():
                e += 1
        if s < e:
            opens.setdefault(s, []).append((n, op, cl))
            closes.setdefault(e, []).append((n, cl))
    out: list[str] = []
    stack: list[int] = []
    for i in range(len(text) + 1):
        for n, cl in sorted(closes.get(i, []), key=lambda item: -stack.index(item[0]) if item[0] in stack else 0):
            out.append(cl)
            if n in stack:
                stack.remove(n)
        for n, op, _ in opens.get(i, []):
            out.append(op)
            stack.append(n)
        if i < len(text):
            out.append(text[i])
    return "".join(out)


def _media_url(item: dict[str, Any] | None) -> str | None:
    info = (item or {}).get("media_info") or {}
    if info.get("original_img_url"):
        return info["original_img_url"]
    variants = sorted(((v.get("bit_rate") or 0, v.get("url")) for v in info.get("variants") or []
                       if v.get("url")), reverse=True)
    return variants[0][1] if variants else None


def render_article(article: dict[str, Any]) -> str:
    content = article.get("content") or {}
    raw_map = content.get("entityMap") or {}
    entities = ({str(e.get("key")): e.get("value", {}) for e in raw_map} if isinstance(raw_map, list)
                else {str(k): v for k, v in raw_map.items()})
    media_by_id = {str(m.get("media_id")): m for m in article.get("media_entities") or []}
    lines: list[str] = [f"## {article.get('title') or '(untitled article)'}", ""]
    cover = _media_url(article.get("cover_media"))
    if cover:
        lines += [f"![cover]({cover})", ""]
    ordered = 0
    for block in content.get("blocks") or []:
        kind = block.get("type", "unstyled")
        ordered = ordered + 1 if kind == "ordered-list-item" else 0
        if kind == "atomic":
            for rng in block.get("entityRanges") or []:
                entity = entities.get(str(rng.get("key"))) or {}
                data = entity.get("data") or {}
                for media in data.get("mediaItems") or []:
                    url = _media_url(media_by_id.get(str(media.get("mediaId"))))
                    lines += [f"![media]({url})" if url else f"[media {media.get('mediaId')}]", ""]
                if entity.get("type") in ("TWEET", "EMBEDDED_TWEET") or data.get("tweetId"):
                    lines += [f"> Embedded post: https://x.com/i/status/{data.get('tweetId')}", ""]
                elif entity.get("type") == "LINK" and data.get("url"):
                    lines += [data["url"], ""]
                elif entity.get("type") == "MARKDOWN" and data.get("markdown"):
                    lines += [data["markdown"], ""]
            continue
        text = render_inline(block, entities)
        if kind == "header-one":
            lines += [f"### {text}", ""]
        elif kind == "header-two":
            lines += [f"#### {text}", ""]
        elif kind in ("header-three", "header-four"):
            lines += [f"##### {text}", ""]
        elif kind == "unordered-list-item":
            lines.append(f"- {text}")
        elif kind == "ordered-list-item":
            lines.append(f"{ordered}. {text}")
        elif kind == "blockquote":
            lines += [f"> {line}" for line in text.splitlines() or [""]] + [""]
        elif kind == "code-block":
            lines += ["```", block.get("text", ""), "```", ""]
        else:
            if lines and re.match(r"^(- |\d+\. )", lines[-1]):
                lines.append("")
            lines += [text, ""]
    return "\n".join(lines).rstrip() + "\n"


# ---------------------------------------------------------------- tweet → Markdown

def render_tweet(tweet: dict[str, Any], provider: str, heading: str = "#", with_quote: bool = True,
                 label: str = "") -> str:
    author = tweet.get("author") or {}
    lines = [
        f"{heading} {label}{author.get('name', '?')} (@{author.get('screen_name', '?')})",
        "",
        f"- URL: {tweet.get('url')}",
        f"- Date: {tweet.get('created_at')}",
        "- Stats: " + ", ".join(f"{k}={tweet.get(k)}" for k in ("likes", "retweets", "replies", "quotes", "views")
                                if tweet.get(k) is not None),
        f"- Source: {provider} API",
    ]
    if tweet.get("_vx_note"):
        lines.append(f"- Note: {tweet['_vx_note']}")
    if tweet.get("replying_to_status"):
        lines.append(f"- Replying to: https://x.com/{tweet.get('replying_to') or 'i'}/status/{tweet['replying_to_status']}")
    lines += ["", tweet.get("text", ""), ""]
    for item in (tweet.get("media") or {}).get("all") or []:
        lines.append(f"- [{item.get('type', 'media')}]({item.get('url')})")
    if (tweet.get("media") or {}).get("all"):
        lines.append("")
    note = (tweet.get("community_note") or {}).get("text") if isinstance(tweet.get("community_note"), dict) else None
    if note:
        lines += ["**Community note:** " + note, ""]
    article = tweet.get("article")
    if isinstance(article, dict) and article.get("content"):
        lines += ["---", "", f"Article id: {article.get('id')}  created: {article.get('created_at')}", "",
                  render_article(article)]
    quote = tweet.get("quote")
    if with_quote and isinstance(quote, dict):
        lines += ["---", "", render_tweet(quote, provider, heading + "#", with_quote=False, label="Quoted post: ")]
    return "\n".join(lines).rstrip() + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("target", help="x.com/twitter.com status URL, or numeric status id")
    parser.add_argument("--parents", type=int, default=0,
                        help="also fetch up to N ancestor posts (reply chain / self-thread), oldest first")
    parser.add_argument("--no-quote", action="store_true", help="do not render the quoted post")
    parser.add_argument("--json-out", help="save raw API JSON (list: ancestors..., target) to this file")
    parser.add_argument("-o", "--output", help="write Markdown to this file instead of stdout")
    args = parser.parse_args(argv)
    try:
        user, status_id = parse_target(args.target)
        tweet, provider = fetch_status(user, status_id)
        chain = [(tweet, provider)]
        parent_id, parent_user = tweet.get("replying_to_status"), tweet.get("replying_to")
        while parent_id and len(chain) <= args.parents:
            parent, parent_provider = fetch_status(parent_user, str(parent_id))
            chain.insert(0, (parent, parent_provider))
            parent_id, parent_user = parent.get("replying_to_status"), parent.get("replying_to")
    except FetchError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return exc.code
    parts = [render_tweet(t, p, with_quote=not args.no_quote) for t, p in chain]
    markdown = "\n---\n\n".join(parts)
    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as fh:
            json.dump([t for t, _ in chain], fh, ensure_ascii=False, indent=2)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write(markdown)
        print(f"wrote {args.output} ({len(markdown)} chars, {len(chain)} post(s))", file=sys.stderr)
    else:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stdout.write(markdown)
    return 0


if __name__ == "__main__":
    sys.exit(main())
