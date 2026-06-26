import re
from html import escape


def normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def extract_index_fields(raw_html: str) -> tuple[str, str]:
    """Second-pass cleaning for index build: return (title, cleaned_text)."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(raw_html, "html.parser")

    for tag in soup(["script", "style", "noscript", "svg", "canvas", "iframe"]):
        tag.decompose()

    body = soup.body or soup

    title = ""
    h1 = body.find("h1")
    if h1:
        title = normalize_text(h1.get_text(" ", strip=True))
    elif soup.title:
        title = normalize_text(soup.title.get_text(" ", strip=True))
    if not title:
        title = "untitled"

    text = normalize_text(body.get_text(" ", strip=True))
    return title, text


def render_index_html(title: str, text: str) -> str:
    """Render second-pass cleaned HTML for persisted index corpus files."""
    safe_title = escape(title or "untitled")
    safe_text = escape(text or "")
    return (
        "<!doctype html>\n"
        "<html lang=\"zh-CN\">\n"
        "<head>\n"
        "  <meta charset=\"utf-8\">\n"
        f"  <title>{safe_title}</title>\n"
        "</head>\n"
        "<body>\n"
        f"<h1>{safe_title}</h1>\n"
        f"<p>{safe_text}</p>\n"
        "</body>\n"
        "</html>\n"
    )
