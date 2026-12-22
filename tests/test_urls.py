from app_intel.urls import UrlHit, find_urls, host_of, scan_urls


def test_finds_web_and_websocket_urls_in_code():
    code = '''
        String api = "https://chat.signal.org/v1/messages";
        String socket = "wss://chat.signal.org/v1/websocket/";
        String plain = "http://example.com";
    '''

    assert find_urls(code) == [
        "https://chat.signal.org/v1/messages",
        "wss://chat.signal.org/v1/websocket/",
        "http://example.com",
    ]


def test_drops_punctuation_that_follows_a_url():
    assert find_urls("// See https://signal.org/help. Then (https://signal.org/a), ok") == [
        "https://signal.org/help",
        "https://signal.org/a",
    ]


def test_ignores_xml_namespace_urls():
    code = 'xmlns:android="http://schemas.android.com/apk/res/android" "http://www.w3.org/2000/svg"'

    assert find_urls(code) == []


def test_ignores_urls_whose_host_is_filled_in_at_runtime():
    assert find_urls('String.format("https://%s/api", host); "http://" + host') == []


def test_host_of_a_url():
    assert host_of("https://Chat.Signal.org:443/v1/messages?x=1") == "chat.signal.org"


def test_scan_reports_each_url_once_with_where_it_first_appears(tmp_path):
    (tmp_path / "org" / "app").mkdir(parents=True)
    (tmp_path / "org" / "app" / "A.java").write_text(
        'class A {\n  String u = "https://a.example.com/x";\n}\n', encoding="utf-8"
    )
    (tmp_path / "org" / "app" / "B.java").write_text(
        'class B {\n\n  String u = "https://a.example.com/x";\n  String v = "https://b.example.com";\n}\n',
        encoding="utf-8",
    )

    assert scan_urls(tmp_path) == [
        UrlHit("https://a.example.com/x", "a.example.com", "org/app/A.java", 2),
        UrlHit("https://b.example.com", "b.example.com", "org/app/B.java", 4),
    ]
