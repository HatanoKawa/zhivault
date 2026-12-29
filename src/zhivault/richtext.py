"""Expose Zhihu's attribute-only citations and card covers to the offline readers."""

from collections.abc import Callable

from bs4 import BeautifulSoup


def expand(soup: BeautifulSoup, safe_url: Callable[[str | None], str]) -> None:
    """Expand a parsed working copy before sanitisation, leaving the raw snapshot intact."""
    for card in soup.find_all("a", attrs={"data-draft-type": "link-card"}):
        cover = safe_url(card.get("data-draft-cover"))
        if cover and not card.find("img"):
            image = soup.new_tag("img", src=cover, alt="链接封面", attrs={"data-card-cover": "1"})
            card.insert(0, image)

    references = {}
    for ref in soup.find_all("sup", attrs={"data-draft-type": "reference"}):
        text = ref.get("data-text", "").strip()
        url = safe_url(ref.get("data-url"))
        number = ref.get("data-numero", "").strip()
        marker = ref.get_text(strip=True)
        if not marker and number.isascii() and number.isdigit():
            marker = f"[{number}]"
            ref.string = marker
        if text or url:
            # Keep different citations even if the source reused a number.
            references[marker, text, url] = None
        del ref["data-draft-type"]

    if not references:
        return
    root = soup.body or soup
    heading = soup.new_tag("h2")
    heading.string = "参考文献"
    root.append(heading)
    for marker, text, url in references:
        paragraph = soup.new_tag("p")
        root.append(paragraph)
        if marker:
            paragraph.append(marker + " ")
        if not url:
            paragraph.append(text)
            continue
        # Preserve the URL in plain text as well as the HTML/Markdown link.
        before, found, after = text.partition(url)
        paragraph.append(before + (" " if before and not found else ""))
        link = soup.new_tag("a", href=url, attrs={"data-reference-url": "1"})
        link.string = url
        paragraph.append(link)
        paragraph.append(after)
