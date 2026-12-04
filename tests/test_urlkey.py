from app.urlkey import make_url_key, normalize_title, normalize_url


def test_url_key_ignores_tracking_and_scheme():
    a = make_url_key("openai", "https://openai.com/index/foo/?utm_source=rss#x", "Foo")
    b = make_url_key("openai", "http://www.openai.com/index/foo", "Foo")
    assert a == b == "openai:openai.com/index/foo"


def test_url_key_falls_back_to_title():
    assert make_url_key("xai", None, "Introducing Grok 4.7!") == "xai:title:introducing-grok-4-7"


def test_same_url_different_source_is_different_key():
    assert make_url_key("openai", "https://x.com/a", "t") != make_url_key("anthropic", "https://x.com/a", "t")


def test_normalize_url_lowercases_host_only():
    assert normalize_url("https://OpenAI.com/Index/Foo") == "openai.com/Index/Foo"


def test_normalize_url_strips_only_trailing_slashes():
    assert normalize_url("https://openai.com/") == "openai.com"
    assert normalize_url("https://openai.com/a/b//") == "openai.com/a/b"


def test_normalize_url_without_scheme():
    assert normalize_url("www.openai.com/index/foo?x=1") == "openai.com/index/foo"


def test_normalize_title_keeps_unicode_letters():
    assert normalize_title("새 모델 출시!") == "새-모델-출시"


def test_normalize_title_collapses_and_trims_separators():
    assert normalize_title("  --Hello,   World__2026--  ") == "hello-world-2026"
