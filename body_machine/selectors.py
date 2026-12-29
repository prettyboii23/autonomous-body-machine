"""Playwright 1.66 self-healing selectors, ARIA snapshots, link ranking, and scoring."""

from __future__ import annotations

import re
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from playwright.async_api import Page, async_playwright

from .config import BodyConfig
from .contracts import LinkCandidate, SelectorBlock, SelectorHealth

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/161.0.0.0 Safari/537.36"
)

_STOPWORDS = frozenset(
    """
    a an and are as at be by for from has have how in into is it its of on or our page pages
    that the their them then they this to was were what when where which who will with your you
    find discover collect gather search scout navigate open read extract summarize sumarise
    compare watch monitor track show list give about over more most very can all out up use
    using new top best latest high signal down across through per via not but also any each
    other such than there these those i we he she his her do does did done if else so no yes
    me my us am http https www com org net html index www
    """.split()
)

_WORD_RE = re.compile(r"[a-z0-9][a-z0-9._-]+")
_TAG_RE = re.compile(r"^([A-Za-z][\w-]*)")
_CLASS_RE = re.compile(r"\.([A-Za-z_][\w-]*)")
_ATTR_RE = re.compile(r"\[[^\]]+\]")
_ID_NAME_RE = re.compile(r"#([A-Za-z_][\w-]*)")
_PSEUDO_RE = re.compile(r"::?[A-Za-z-]+(?:\([^()]*\))?")
_ID_RE = re.compile(r"#[A-Za-z_][\w-]*")

_LINK_JS = (
    "els => els.map(e => ({ text: (e.innerText || e.textContent || '').trim().slice(0, 140), "
    "href: e.href || '' }))"
)


# ---------------------------------------------------------------------------
# Scoring helpers
# ---------------------------------------------------------------------------

def objective_keywords(objective: str, extra: list[str] | None = None) -> list[str]:
    """Extract up to 12 topic keywords from an objective, dropping instructions and filler."""
    text = " ".join([objective, *(extra or [])]).lower()
    keywords: list[str] = []
    for raw in _WORD_RE.findall(text):
        word = raw.strip("._-")
        if len(word) < 2 or word in _STOPWORDS or word in keywords:
            continue
        keywords.append(word)
        if len(keywords) >= 12:
            break
    return keywords


def keyword_score(text: str, keywords: list[str]) -> float:
    """Share of objective keywords present in text, normalized to 0.0-1.0."""
    if not keywords:
        return 0.0
    haystack = text.lower()
    hits = sum(1 for keyword in keywords if keyword in haystack)
    return round(min(1.0, hits / max(1, min(len(keywords), 4))), 3)


def signal_from_relevance(relevance: float) -> float:
    """Map relevance 0..1 to a Hop signal score in 0.35..1.0."""
    return round(min(1.0, 0.35 + 0.65 * max(0.0, min(1.0, relevance))), 3)


def is_link_selector(selector: str) -> bool:
    return "a[href]" in selector.replace(" ", "").lower()


def normalize_url(url: str) -> str:
    return url.strip().split("#", 1)[0]


def is_http_url(url: str) -> bool:
    return url.startswith("http://") or url.startswith("https://")


def rank_links(
    links: list[dict[str, str]],
    keywords: list[str],
    exclude: set[str] | None = None,
) -> list[LinkCandidate]:
    """Rank http(s) links by objective relevance, keeping DOM order for ties."""
    blocked = exclude or set()
    scored: list[tuple[float, int, LinkCandidate]] = []
    for position, link in enumerate(links):
        href = normalize_url(str(link.get("href") or ""))
        if not href or not is_http_url(href) or href in blocked:
            continue
        text = " ".join(str(link.get("text") or "").split())[:140]
        if not text:
            text = href[:140]
        relevance = keyword_score(f"{text} {href}", keywords)
        scored.append((relevance, position, LinkCandidate(text=text, href=href, score=relevance)))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [candidate for _, _, candidate in scored]


# ---------------------------------------------------------------------------
# Selector healing (static candidate generation)
# ---------------------------------------------------------------------------

def _split_top_level(text: str, separators: str) -> list[str]:
    """Split on separators that are outside brackets, parentheses, and quotes."""
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    quote: str | None = None
    for ch in text:
        if quote is not None:
            buf.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in "\"'":
            quote = ch
            buf.append(ch)
            continue
        if ch in "[(":
            depth += 1
            buf.append(ch)
            continue
        if ch in "])":
            depth = max(0, depth - 1)
            buf.append(ch)
            continue
        if depth == 0 and ch in separators:
            piece = "".join(buf).strip()
            if piece:
                parts.append(piece)
            buf = []
            continue
        buf.append(ch)
    piece = "".join(buf).strip()
    if piece:
        parts.append(piece)
    return parts


def _tokenize_compound(compound: str) -> list[tuple[bool, str]]:
    """Split a compound selector into (is_attribute, text) pieces."""
    tokens: list[tuple[bool, str]] = []
    buf: list[str] = []
    i = 0
    length = len(compound)
    while i < length:
        ch = compound[i]
        if ch == "[":
            if buf:
                tokens.append((False, "".join(buf)))
                buf = []
            j = i + 1
            quote: str | None = None
            while j < length:
                current = compound[j]
                if quote is not None:
                    if current == quote:
                        quote = None
                elif current in "\"'":
                    quote = current
                elif current == "]":
                    break
                j += 1
            tokens.append((True, compound[i : j + 1]))
            i = j + 1
        else:
            buf.append(ch)
            i += 1
    if buf:
        tokens.append((False, "".join(buf)))
    return tokens


def _strip_fragile(compound: str) -> str:
    """Remove IDs and pseudo-classes while preserving tag, classes, and attributes."""
    pieces: list[str] = []
    for is_attr, token in _tokenize_compound(compound):
        if is_attr:
            pieces.append(token)
        else:
            cleaned = _PSEUDO_RE.sub("", token)
            cleaned = _ID_RE.sub("", cleaned)
            pieces.append(cleaned)
    return "".join(pieces).strip()


def _compound_relaxations(compound: str) -> list[str]:
    """Build simpler selectors from one compound, from precise to broad."""
    tokens = _tokenize_compound(compound)
    plain = "".join(token for is_attr, token in tokens if not is_attr)
    attrs = [token for is_attr, token in tokens if is_attr]

    tag_match = _TAG_RE.match(plain)
    tag = tag_match.group(1) if tag_match else ""
    classes = _CLASS_RE.findall(plain)
    ids = _ID_NAME_RE.findall(plain)

    out: list[str] = []

    def add(value: str) -> None:
        value = value.strip()
        if value and value not in ("*",) and value not in out:
            out.append(value)

    if attrs:
        add(f"{tag}{''.join(attrs)}")
        add("".join(attrs))
    if classes:
        class_chain = "".join(f".{name}" for name in classes)
        add(f"{tag}{class_chain}")
        for name in classes:
            add(f".{name}")
    for attr in attrs:
        add(attr)
    for name in classes:
        add(f'[class*="{name}"]')
    for name in ids:
        add(f'[id*="{name}"]')
    return out


def selector_variants(selector: str) -> list[str]:
    """Generate repaired selector candidates without touching the page."""
    variants: list[str] = []
    original = selector.strip()

    def add(value: str) -> None:
        value = " ".join(value.split())
        if value and value != original and value not in variants:
            variants.append(value)

    for group in _split_top_level(selector, ","):
        compounds = _split_top_level(group, " \t\r\n>+~")
        if not compounds:
            continue
        # 1) Drop leading compounds and fragile parts (#id, :pseudo) progressively.
        for start in range(len(compounds)):
            cleaned = [_strip_fragile(part) for part in compounds[start:]]
            candidate = " ".join(part for part in cleaned if part)
            if candidate:
                add(candidate)
        # 2) Keep a stripped prefix and relax the compound at each position.
        for index in range(len(compounds) - 1, -1, -1):
            prefix_parts = [_strip_fragile(part) for part in compounds[:index]]
            prefix = " ".join(part for part in prefix_parts if part)
            for relaxed in _compound_relaxations(compounds[index]):
                add(f"{prefix} {relaxed}".strip())
                add(relaxed)
    return variants[:16]


def semantic_fallbacks(selector: str) -> list[str]:
    """Intent-level fallbacks used only after structural repairs fail."""
    lowered = selector.lower()
    if is_link_selector(selector) or re.search(r"(^|[\s>+~])a([.#\[:\s>+~]|$)", lowered):
        return ["main a[href]", 'nav a[href]', '[role="main"] a[href]', "a[href]"]
    if re.search(r"\bh[1-6]\b", lowered) or "heading" in lowered:
        return ["main h2", "main h1", "h1, h2", '[role="heading"]', "h2"]
    if any(token in lowered for token in ("main", "article", "content", "body")):
        return ["main", '[role="main"]', "article", "body"]
    return ["main", "article", '[role="main"]', "body"]


def candidate_selectors(selector: str) -> list[str]:
    """Ordered, de-duplicated repair candidates for a broken selector."""
    original = selector.strip()
    candidates: list[str] = []
    for candidate in [*selector_variants(selector), *semantic_fallbacks(selector)]:
        candidate = candidate.strip()
        if not candidate or candidate == original or candidate in candidates:
            continue
        candidates.append(candidate)
    return candidates[:20]


# ---------------------------------------------------------------------------
# Playwright page helpers
# ---------------------------------------------------------------------------

@asynccontextmanager
async def open_browser_page(config: BodyConfig) -> AsyncIterator[Page]:
    """Launch headless Chromium and yield one page, always closing the browser."""
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"]
        )
        try:
            context = await browser.new_context(
                viewport={"width": 1280, "height": 800},
                user_agent=DEFAULT_USER_AGENT,
                locale="en-US",
            )
            page = await context.new_page()
            page.set_default_timeout(min(config.playwright_timeout_ms, 10_000))
            yield page
        finally:
            await browser.close()


async def selector_matches(page: Page, selector: str) -> int:
    """Count matches for a selector; invalid or unsupported selectors count as zero."""
    try:
        return await page.locator(selector).count()
    except Exception:
        return 0


async def heal_selector(
    page: Page, selector: str, *, allow_semantic: bool = True
) -> tuple[str | None, int, str | None]:
    """Find the first repair candidate that matches.

    Returns (selector, matches, repair_kind). Structural repairs are derived from the original
    selector's own tokens; semantic fallbacks are generic containers used only at runtime.
    """
    original = selector.strip()
    for candidate in selector_variants(selector):
        if candidate == original:
            continue
        matches = await selector_matches(page, candidate)
        if matches > 0:
            return candidate, matches, "structural"
    if allow_semantic:
        for candidate in semantic_fallbacks(selector):
            candidate = candidate.strip()
            if not candidate or candidate == original:
                continue
            matches = await selector_matches(page, candidate)
            if matches > 0:
                return candidate, matches, "semantic"
    return None, 0, None


async def resolve_selector(
    page: Page, selector: str, settle_ms: int = 1500
) -> tuple[str | None, SelectorHealth]:
    """Return the working selector (original or healed) and its health record."""
    matches = await selector_matches(page, selector)
    if matches == 0 and settle_ms > 0:
        try:
            await page.locator(selector).first.wait_for(state="attached", timeout=settle_ms)
            matches = await selector_matches(page, selector)
        except Exception:
            matches = 0
    if matches > 0:
        return selector, SelectorHealth(selector=selector, matched=True, matches=matches)

    healed, healed_matches, repair_kind = await heal_selector(page, selector)
    if healed is not None:
        return healed, SelectorHealth(
            selector=selector,
            matched=False,
            healed_selector=healed,
            matches=healed_matches,
            repair_kind=repair_kind,
        )
    return None, SelectorHealth(selector=selector, matched=False, healed_selector=None, matches=0)


async def page_aria_snapshot(page: Page, max_chars: int = 6000) -> str:
    """Capture the ARIA accessibility tree as compact YAML text for the Brain."""
    snapshot = ""
    try:
        snapshot = await page.locator("body").aria_snapshot()
    except Exception:
        try:
            snapshot = await page.aria_snapshot()
        except Exception:
            snapshot = ""
    return (snapshot or "").strip()[:max_chars]


async def extract_content_blocks(
    page: Page,
    selectors: list[str],
    *,
    settle_ms: int = 1500,
    max_blocks: int = 8,
    max_matches: int = 2,
    max_chars: int = 420,
    snapshot_chars: int = 1500,
) -> tuple[list[SelectorBlock], list[SelectorHealth]]:
    """Extract text + ARIA snapshots for content selectors, healing broken ones on the fly.

    Every content selector is always checked so telemetry (and therefore SelectorHealerBot)
    sees late or newly added selectors even after the block budget is full.
    """
    blocks: list[SelectorBlock] = []
    checks: list[SelectorHealth] = []

    for selector in [s for s in selectors if not is_link_selector(s)]:
        effective, check = await resolve_selector(page, selector, settle_ms)
        checks.append(check)
        if effective is None or len(blocks) >= max_blocks:
            continue
        try:
            locator = page.locator(effective)
            total = await locator.count()
        except Exception:
            continue
        for index in range(min(total, max_matches)):
            item = locator.nth(index)
            try:
                text = " ".join((await item.inner_text(timeout=1500)).split())[:max_chars]
            except Exception:
                text = ""
            try:
                snapshot = ((await item.aria_snapshot()) or "").strip()[:snapshot_chars]
            except Exception:
                snapshot = ""
            if not text and not snapshot:
                continue
            blocks.append(
                SelectorBlock(
                    selector=effective,
                    original_selector=selector,
                    healed=not check.matched,
                    text=text,
                    aria_snapshot=snapshot,
                )
            )
            if len(blocks) >= max_blocks:
                break
    return blocks, checks


async def _links_for_selector(page: Page, selector: str, limit: int) -> list[dict[str, str]]:
    try:
        raw: list[dict[str, Any]] = await page.locator(selector).evaluate_all(_LINK_JS)
    except Exception:
        return []
    links: list[dict[str, str]] = []
    for item in raw or []:
        href = normalize_url(str(item.get("href") or ""))
        if not is_http_url(href):
            continue
        text = " ".join(str(item.get("text") or "").split())[:140]
        links.append({"text": text, "href": href})
        if len(links) >= limit:
            break
    return links


async def extract_links(
    page: Page, selectors: list[str], *, settle_ms: int = 1500, limit: int = 40
) -> tuple[list[dict[str, str]], list[SelectorHealth]]:
    """Collect http(s) links through link selectors, healing broken ones; fall back to a[href]."""
    checks: list[SelectorHealth] = []
    merged: list[dict[str, str]] = []
    seen: set[str] = set()

    for selector in [s for s in selectors if is_link_selector(s)]:
        effective, check = await resolve_selector(page, selector, settle_ms)
        checks.append(check)
        if effective is None:
            continue
        for link in await _links_for_selector(page, effective, limit):
            if link["href"] in seen:
                continue
            seen.add(link["href"])
            merged.append(link)
            if len(merged) >= limit:
                return merged, checks

    if not merged:
        merged = await _links_for_selector(page, "a[href]", limit)
    return merged, checks


def snapshot_gist(snapshot: str, fallback: str = "", max_chars: int = 160) -> str:
    """A compact one-line gist of an ARIA snapshot for Hop insights."""
    lines: list[str] = []
    for raw_line in (snapshot or "").splitlines():
        line = raw_line.strip().lstrip("-").strip()
        line = re.sub(r"\[ref=[^\]]+\]", "", line)
        line = " ".join(line.split())
        if not line or line.startswith("/url"):
            continue
        lines.append(line)
        if len(lines) >= 3:
            break
    gist = " | ".join(lines) if lines else " ".join((fallback or "").split())
    return gist[:max_chars]
