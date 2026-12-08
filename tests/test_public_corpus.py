import httpx
import pytest

from tests.pdf_factory import make_pdf
from tools.build_public_course_suite import exact_page_quote
from tools import prepare_public_corpus as public


def client_for(payload, status=200):
    return httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(status, content=payload)))


def test_download_accepts_actual_pdf_text_and_expected_page_count():
    payload = make_pdf(["TEXT"])
    with client_for(payload) as client:
        assert public.fetch_pdf(client, public.BASE + "04.pdf", 1) == payload


@pytest.mark.parametrize("payload,pages", [
    (b"<html>Not a PDF</html>", 1),
    (make_pdf(["TEXT"]), 2),
    (make_pdf(["__IMAGE_ONLY__"]), 1),
])
def test_rejects_non_pdf_changed_page_count_and_image_only(payload, pages):
    with client_for(payload) as client, pytest.raises(ValueError):
        public.fetch_pdf(client, public.BASE + "04.pdf", pages)


def test_download_does_not_follow_redirects():
    with client_for(b"", status=302) as client, pytest.raises(httpx.HTTPStatusError):
        public.fetch_pdf(client, public.BASE + "04.pdf", 9)


def test_download_size_is_bounded(monkeypatch):
    monkeypatch.setattr(public, "LIMIT", 8)
    with client_for(b"%PDF-" + b"0" * 20) as client, pytest.raises(ValueError, match="50 MB"):
        public.fetch_pdf(client, public.BASE + "04.pdf", 9)


def test_binding_keeps_original_whitespace_and_negation():
    text = "页眉\n自旋锁 不提供\n公平性保证。\n页脚"
    assert exact_page_quote(text, "自旋锁不提供公平性保证。") == "自旋锁 不提供\n公平性保证。"
    with pytest.raises(ValueError):
        exact_page_quote(text, "自旋锁提供公平性保证。")


@pytest.mark.parametrize("text,quote", [
    ("原句。原句。", "原句。"),
    ("真正的原文。", "不存在的答案。"),
    ("真正的原文。", " "),
])
def test_binding_rejects_ambiguous_missing_or_empty_quotes(text, quote):
    with pytest.raises(ValueError):
        exact_page_quote(text, quote)
